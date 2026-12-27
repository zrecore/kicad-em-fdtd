#include "fdtd_vk/gpu_solver.hpp"

#include <algorithm>
#include <array>
#include <span>
#include <stdexcept>
#include <string>
#include <utility>

#include "core/dispatch.hpp"
#include "core/resources.hpp"
#include "fdtd/device_model.hpp"

namespace fdtd_vk {
namespace {
template <class T> void upload(vkcore::Buffer& b, std::size_t floatOffset, std::span<const T> src) {
  std::copy(src.begin(), src.end(), b.as<float>().begin() + static_cast<std::ptrdiff_t>(floatOffset));
}
} // namespace

// Leaves `init` untouched (tests compare against it).
GpuSolver::GpuSolver(vkcore::Context& ctx, const fdtd::Solver<float>& init, StepKernel kernel)
    : GpuSolver(ctx, init, nullptr, kernel) {}

// Frees `init`'s coefficients during the setup and the rest of its arrays after it.
GpuSolver::GpuSolver(vkcore::Context& ctx, fdtd::Solver<float>& init, ReleaseHost)
    : GpuSolver(ctx, init, &init, StepKernel::Fold) {
  init.releaseHostState();
}

// The setup itself, in an order that never holds the CPU coefficients and the field buffers at once.
GpuSolver::GpuSolver(vkcore::Context& ctx, const fdtd::Solver<float>& init, fdtd::Solver<float>* release,
                     StepKernel kernel)
    : ctx_(ctx), nodeCount_(init.grid().nodeCount()), ports_(init.ports()), dt_(init.dt()) {
  // The kernel: a run with dispersive edges must take the pole terms (nothing else knows bits 24-26 of the
  // material word), and FoldDispersive needs the dispersion table such a run alone has.
  const bool dispersive = init.dispersive();
  if (dispersive && kernel == StepKernel::Fold)
    kernel = StepKernel::FoldDispersive;
  if (dispersive != (kernel == StepKernel::FoldDispersive))
    throw std::invalid_argument(dispersive
                                    ? "a wideband dielectric run steps only with the FoldDispersive kernel"
                                    : "the FoldDispersive kernel needs a run with dispersive edges");
  kernel_ = kernel;
  // Checked before any buffer exists: the kernel's bindings (13 with the dispersion table and the pole
  // state; Vulkan promises only 4) and the pole state as one storage buffer.
  const VkPhysicalDeviceLimits& limits = ctx.properties().limits;
  fdtd_gpu::requireStorageBuffers(limits.maxPerStageDescriptorStorageBuffers, dispersive);
  const fdtd_gpu::Layout layout = fdtd_gpu::layoutOf(init);
  if (layout.dispStateFloats * sizeof(float) > limits.maxStorageBufferRange)
    throw std::runtime_error(
        "the wideband dielectric's pole state (" +
        std::to_string(layout.dispStateFloats * sizeof(float) / 1000000) +
        " MB) is larger than this GPU's largest storage buffer (" +
        std::to_string(limits.maxStorageBufferRange / 1000000) +
        " MB): run it on the CPU with --cpu, use a coarser mesh, or set dielectric_model = "
        "constant");
  const std::size_t fieldBytes = nodeCount_ * sizeof(float);
  // The simulation state is device-resident: in VRAM on a discrete GPU (a staging copy brings the initial
  // data in and the few read-backs out), the plain host-visible buffer on unified memory.
  const auto resident = vkcore::Residency::Device;
  // Buffers 0-9 keep no host copy on a discrete GPU once their data is in VRAM (the copies were the estimate
  // again in host memory: out/perf-mem-20261213); only the port buffer (10), read every submit, keeps one.
  const auto onDemand = vkcore::Staging::OnDemand;
  // Buffers 0-5 are the fields and 6 the packed material indices; 6 is made and filled first so that a
  // releasing caller's coefficients are gone before the six field buffers exist.
  buffers_.resize(7);
  buffers_[6] = std::make_unique<vkcore::Buffer>(ctx, fieldBytes, resident, onDemand);
  buffers_[6]->ensureStaging();

  // 7: tables: 1/cell and 1/dual sizes, then (with CPML) b and a at cells (H) and at nodes (E), per axis
  // (fdtd_gpu::writeTables). One submit stays near 25 ms (fdtd_gpu::layoutOf).
  stepsPerSubmit_ = layout.stepsPerSubmit;
  const std::size_t pml = layout.pml;
  buffers_.push_back(
      std::make_unique<vkcore::Buffer>(ctx, layout.tableFloats * sizeof(float), resident, onDemand));
  buffers_[7]->ensureStaging();

  // Edge coefficients depend only on (ca, cb), and few distinct pairs exist: a 1-byte palette index per edge
  // (3 per node, packed in one word) instead of six floats per node, written straight into the staging copy
  // (fdtd_gpu::packMaterials never reads it back: docs/lessons.md 47).
  // A wideband run's entries also carry d_p, and its dispersion table is written here into a host copy (1040
  // floats): the per-edge d it comes from goes with the coefficients just below.
  std::vector<std::array<float, core::kMaxPoles>> poleWeights;
  const auto paletteData = fdtd_gpu::packMaterials(
      init,
      std::span<std::uint32_t>(reinterpret_cast<std::uint32_t*>(buffers_[6]->as<float>().data()), nodeCount_),
      &poleWeights);
  paletteMaterials_ = paletteData.size();
  std::vector<float> dispCoef(layout.dispCoefFloats);
  if (dispersive)
    fdtd_gpu::writeDispersion(init, poleWeights, dispCoef);
  buffers_[6]->upload();
  buffers_[6]->releaseStaging();
  if (release)
    release->releaseCoefficients();

  // A solver that never touched its fields holds none (they are zero): fill the buffers instead of reading
  // them, which would allocate the six CPU arrays only to copy zeros.
  // Zeros are written on the device (no host copy at all); given fields go through a copy one buffer at a
  // time.
  for (int i = 0; i < 6; ++i)
    buffers_[i] = std::make_unique<vkcore::Buffer>(ctx, fieldBytes, resident, onDemand);
  for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z})
    for (fdtd::Kind kind : {fdtd::Kind::E, fdtd::Kind::H}) {
      vkcore::Buffer& b = *buffers_[(kind == fdtd::Kind::E ? 0 : 3) + a];
      if (init.hasFields()) {
        b.ensureStaging();
        upload<float>(b, 0, init.field(kind, a));
        b.upload();
        b.releaseStaging();
      } else {
        b.fill(0u); // the bit pattern of 0.0f
      }
    }

  const fdtd_gpu::StepParams base = fdtd_gpu::writeTables(init, layout, buffers_[7]->as<float>());

  buffers_.push_back(std::make_unique<vkcore::Buffer>(ctx, fdtd_gpu::kMaxPalette * 2 * sizeof(float),
                                                      resident,
                                                      onDemand)); // 8: palette
  buffers_[8]->ensureStaging();
  std::copy(&paletteData[0][0], &paletteData[0][0] + 2 * paletteData.size(),
            buffers_[8]->as<float>().begin());

  // 9: CPML psi, only on the 2*pml layers next to the walls (H terms then E terms, two per derivative axis).
  buffers_.push_back(
      std::make_unique<vkcore::Buffer>(ctx, layout.psiFloats * sizeof(float), resident, onDemand));
  buffers_[9]->fill(0u);

  // 10: ports: counter header, port table, then the per-submit waveform and E log (fdtd_gpu::kPortHeader...).
  const std::size_t portCount = ports_.size();
  buffers_.push_back(std::make_unique<vkcore::Buffer>(ctx, layout.portWords * sizeof(float), resident));
  portDl_ = fdtd_gpu::writePortTable(init, buffers_[10]->as<float>());
  portV_.resize(portCount);
  portVs_.resize(portCount);

  // 11 and 12, FoldDispersive only: the dispersion table and the pole state S, zero on the device like psi
  // (fdtd_gpu::kDispHeader has the layouts). A constant run binds neither (11 buffers, as before).
  if (dispersive) {
    buffers_.push_back(
        std::make_unique<vkcore::Buffer>(ctx, dispCoef.size() * sizeof(float), resident, onDemand));
    buffers_[11]->ensureStaging();
    upload<float>(*buffers_[11], 0, dispCoef);
    buffers_.push_back(
        std::make_unique<vkcore::Buffer>(ctx, layout.dispStateFloats * sizeof(float), resident, onDemand));
    buffers_[12]->fill(0u);
  }

  // The dispatch order of one leapfrog step. A folded kernel adds the CPML terms inside the H and E phases,
  // so only the two-pass kernels dispatch the six CPML phases.
  // FoldDispersive folds too (fdtd_step_disp.comp defines CPML_FOLD): left out, it ran the six CPML phases on
  // top of the folded terms, every psi advanced twice, and a wideband run with CPML diverged (2026-12-26).
  const bool fold =
      kernel == StepKernel::Fold || kernel == StepKernel::PreciseFold || kernel == StepKernel::FoldDispersive;
  sequence_ = fdtd_gpu::stepSequence(base, fold, pml, portCount);
  for (const auto& s : sequence_)
    pushes_.push_back(&s);
  // One invocation per element of each phase (the nodes for H and E, the slab of each CPML axis, the ports,
  // one for the counter), capped at the device limit; the shader loops grid-stride past the cap. A fixed 8192
  // made the Apple GPU up to 4.8x slower on some grid shapes (docs/PLAN.md, "Dispatch size", 2026-12-15).
  const std::uint32_t groupLimit = ctx.properties().limits.maxComputeWorkGroupCount[0];
  for (const auto& s : sequence_)
    groups_.push_back(
        core::dispatchGroups(fdtd_gpu::phaseElements(s, layout), fdtd_gpu::kLocalSize, groupLimit));
  layout_ = layout;

  for (auto& b : buffers_) {
    if (b->hasHostView())
      b->upload();       // staged buffers still holding a copy (tables, palette, ports) send it to VRAM once
    b->releaseStaging(); // and every on-demand one gives its copy back
    bound_.push_back(b.get());
  }
  const char* shader = kernel == StepKernel::Fold             ? "/fdtd_step.comp.spv"
                       : kernel == StepKernel::TwoPass        ? "/fdtd_step_twopass.comp.spv"
                       : kernel == StepKernel::PreciseTwoPass ? "/fdtd_step_precise.comp.spv"
                       : kernel == StepKernel::PreciseFold    ? "/fdtd_step_fold_precise.comp.spv"
                                                              : "/fdtd_step_disp.comp.spv";
  // Each kernel's own descriptor layout: 11 storage buffers, 13 for FoldDispersive. A shared 13-binding
  // layout with dummies would have made every constant run need 13 too (requireStorageBuffers).
  pipeline_ = std::make_unique<vkcore::ComputePipeline>(
      ctx, core::resourceDir("shaders", FDTD_SHADER_DIR) + shader, fdtd_gpu::stepStorageBuffers(dispersive),
      static_cast<std::uint32_t>(sizeof(fdtd_gpu::StepParams)));
}

// See the header; takes effect from the next step().
void GpuSolver::capWorkgroups(std::uint32_t maxGroups) {
  if (maxGroups == 0)
    throw std::invalid_argument("GpuSolver::capWorkgroups: at least one workgroup is needed");
  for (auto& g : groups_)
    g = std::min(g, maxGroups);
}

vkcore::Timing GpuSolver::step(std::uint32_t n) {
  vkcore::Timing total{};
  auto words = buffers_[10]->as<float>();
  const std::size_t portCount = ports_.size();
  while (n > 0) {
    const std::uint32_t chunk = std::min(n, stepsPerSubmit_);
    if (portCount)
      fdtd_gpu::writeWaveform(ports_, stepsDone_, dt_, chunk, words, portVs_);
    // One submission per chunk: the port buffer's counter header and source waveform (a few kB) go in, the
    // samples queued by accumulate() run first (then nothing is queued; gpu_solver.hpp), the steps, and the
    // E log comes back, so a discrete GPU waits once instead of three times plus two per sample.
    std::vector<vkcore::Prelude> prelude;
    for (const auto& l : lists_)
      if (l->queued) {
        prelude.push_back({accumPipeline_.get(), l->set, &l->params, l->groups, l->trig.get()});
        l->queued = false;
      }
    const vkcore::Buffer* port[] = {buffers_[10].get()};
    const vkcore::SubmitExtras extras{
        prelude,
        portCount ? std::span<const vkcore::Buffer* const>(port) : std::span<const vkcore::Buffer* const>{},
        portCount ? std::span<const vkcore::Buffer* const>(port) : std::span<const vkcore::Buffer* const>{}};
    const auto t =
        pipeline_->runSequence(bound_, pushes_, std::span<const std::uint32_t>(groups_), chunk, extras);
    total.gpuMs += t.gpuMs;
    total.wallMs += t.wallMs;
    if (portCount) // the E log of this submit, downloaded with it
      fdtd_gpu::readPortLog(ports_, chunk, words, portDl_, portV_);
    stepsDone_ += chunk;
    n -= chunk;
  }
  return total;
}

std::span<const float> GpuSolver::field(fdtd::Kind kind, fdtd::Axis component) const {
  const std::size_t index = (kind == fdtd::Kind::E ? 0 : 3) + component;
  if (fieldSynced_[index] != stepsDone_) { // staged buffers: bring the field back once per step count
    buffers_[index]->download();
    fieldSynced_[index] = stepsDone_;
  }
  return buffers_[index]->as<float>().first(nodeCount_);
}

void GpuSolver::saveState(core::ByteWriter& w) const {
  if (!lists_.empty())
    throw std::runtime_error("checkpoints do not cover phasor lists (animation views)");
  fdtd_gpu::writeStateHeader(w, layout_, stepsDone_);
  // One buffer at a time, each copy given back once the writer has its bytes (the writer is the only full
  // copy); a field read later brings its own copy back.
  for (int i = 0; i < 6; ++i) {
    buffers_[i]->download();
    w.putArray<float>(buffers_[i]->as<float>().first(nodeCount_));
    buffers_[i]->releaseStaging();
    if (!buffers_[i]->hasHostView())
      fieldSynced_[static_cast<std::size_t>(i)] = ~0ull;
  }
  buffers_[9]->download();
  w.putArray<float>(buffers_[9]->as<float>());
  buffers_[9]->releaseStaging();
  if (layout_.dispStateFloats) { // a wideband run's pole state
    buffers_[12]->download();
    w.putArray<float>(buffers_[12]->as<float>().first(layout_.dispStateFloats));
    buffers_[12]->releaseStaging();
  }
  buffers_[10]->download();
  fdtd_gpu::writePortState(w, ports_.size(), buffers_[10]->as<float>());
  fdtd_gpu::writeHistories(w, ports_, portV_, portVs_);
}

// Reads what saveState wrote, after the same checks of size, ports and CPML.
void GpuSolver::restoreState(core::ByteReader& r) {
  if (!lists_.empty())
    throw std::runtime_error("checkpoints do not cover phasor lists (animation views)");
  const std::uint64_t steps = fdtd_gpu::readStateHeader(r, layout_);
  // Straight from the checkpoint's bytes into each staging copy, one buffer at a time (no temporary array).
  for (int i = 0; i < 6; ++i) {
    buffers_[i]->ensureStaging();
    r.getArrayInto(buffers_[i]->as<float>().first(nodeCount_));
    buffers_[i]->upload();
    buffers_[i]->releaseStaging();
  }
  buffers_[9]->ensureStaging();
  r.getArrayInto(buffers_[9]->as<float>());
  buffers_[9]->upload();
  buffers_[9]->releaseStaging();
  if (layout_.dispStateFloats) { // the header matched, so the pole state is there and of this size
    buffers_[12]->ensureStaging();
    r.getArrayInto(buffers_[12]->as<float>().first(layout_.dispStateFloats));
    buffers_[12]->upload();
    buffers_[12]->releaseStaging();
  }
  fdtd_gpu::readPortState(r, ports_.size(), buffers_[10]->as<float>());
  buffers_[10]->upload();
  fdtd_gpu::readHistories(r, ports_, steps, portV_, portVs_);
  stepsDone_ = steps;
  fieldSynced_.fill(~0ull); // the host views of the fields are stale now
}

} // namespace fdtd_vk
