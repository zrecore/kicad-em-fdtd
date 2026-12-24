#include "fdtd_vk/gpu_solver.hpp"

#include <algorithm>
#include <array>
#include <cstring>
#include <map>
#include <span>
#include <stdexcept>
#include <utility>

#include "core/dispatch.hpp"
#include "core/resources.hpp"

namespace fdtd_vk {
namespace {
constexpr std::size_t kMaxPalette = 256;
// Invocations per workgroup: local_size_x of shaders/fdtd_step.comp.
constexpr std::uint32_t kLocalSize = 256;

template <class T> void upload(vkcore::Buffer& b, std::size_t floatOffset, std::span<const T> src) {
  std::copy(src.begin(), src.end(), b.as<float>().begin() + static_cast<std::ptrdiff_t>(floatOffset));
}

// Elements of the CPML slab for derivative axis d: 2 * pml layers across the two other axes' nodes (the
// `slab` of cpml() in shaders/fdtd_step.comp).
std::uint64_t cpmlSlabElements(std::uint32_t d, std::size_t pml, const std::size_t (&nn)[3]) {
  const std::uint32_t u = d == 0 ? 1 : 0, v = d == 2 ? 1 : 2;
  return 2ULL * pml * nn[u] * nn[v];
}

// The two other axes of a derivative axis, in increasing order (matches the shader).
std::array<fdtd::Axis, 2> otherAxes(fdtd::Axis d) {
  return {d == fdtd::X ? fdtd::Y : fdtd::X, d == fdtd::Z ? fdtd::Y : fdtd::Z};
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
  const fdtd::Grid& g = init.grid();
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

  // 7: tables: 1/cell and 1/dual sizes, then (with CPML) b and a at cells (H) and at nodes (E), per axis.
  // Keep one submit near 25 ms (macOS GPU watchdog) at the measured ~2000 Mcells/s: steps = 5e7 / nodes.
  stepsPerSubmit_ = static_cast<std::uint32_t>(
      std::clamp<std::size_t>(50'000'000 / std::max<std::size_t>(nodeCount_, 1), 1, kMaxStepsPerSubmit));
  const std::size_t pml = init.cpmlCells();
  std::size_t tableFloats = 0;
  for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z})
    tableFloats += g.cells(a) + g.nodes(a) + (pml ? 2 * (g.cells(a) + g.nodes(a)) : 0);
  buffers_.push_back(std::make_unique<vkcore::Buffer>(ctx, tableFloats * sizeof(float), resident, onDemand));
  buffers_[7]->ensureStaging();

  // Edge coefficients depend only on (ca, cb), and few distinct pairs exist: store a 1-byte palette index per
  // edge (3 per node, packed in one word) instead of six floats per node.
  // Two passes, so the host never reads the staging copy: on a discrete GPU it is uncached memory, and the
  // read of a read-modify-write (`|=` once per axis) cost about 0.1 us per word: 26 s of the 92 s setup of an
  // 89 M-cell run on the RTX, measured (out/prof-20261213/NOTES.md, docs/lessons.md 47).
  // Pass 1 numbers the pairs in the old order (X, then Y, then Z, by first appearance), so the indices and
  // the buffer are unchanged; pass 2 writes each node's word once. Neighboring nodes mostly share a
  // material, so the last pair found is tried before the map.
  std::map<std::pair<float, float>, std::uint32_t> palette;
  std::vector<std::array<float, 2>> paletteData;
  const std::array<std::span<const float>, 3> ca{init.ca(fdtd::X), init.ca(fdtd::Y), init.ca(fdtd::Z)};
  const std::array<std::span<const float>, 3> cb{init.cb(fdtd::X), init.cb(fdtd::Y), init.cb(fdtd::Z)};
  std::pair<float, float> lastKey{};
  std::uint32_t lastIndex = 0;
  bool haveLast = false;
  // The palette index of (ca, cb), adding the pair if `add` (throws past kMaxPalette pairs).
  auto indexOf = [&](float a, float b, bool add) -> std::uint32_t {
    const std::pair<float, float> key{a, b};
    if (haveLast && key == lastKey)
      return lastIndex;
    auto it = palette.find(key);
    if (it == palette.end()) {
      if (!add)
        throw std::logic_error("GpuSolver: an edge material missing from the palette");
      if (palette.size() == kMaxPalette)
        throw std::runtime_error("more than 256 distinct edge materials; widen the material index");
      it = palette.emplace(key, static_cast<std::uint32_t>(palette.size())).first;
      paletteData.push_back({a, b});
    }
    lastKey = key;
    lastIndex = it->second;
    haveLast = true;
    return lastIndex;
  };
  for (std::size_t a = 0; a < 3; ++a)
    for (std::size_t n = 0; n < nodeCount_; ++n)
      indexOf(ca[a][n], cb[a][n], true);
  auto* mat = reinterpret_cast<std::uint32_t*>(buffers_[6]->as<float>().data());
  for (std::size_t n = 0; n < nodeCount_; ++n)
    mat[n] = indexOf(ca[0][n], cb[0][n], false) | (indexOf(ca[1][n], cb[1][n], false) << 8U) |
             (indexOf(ca[2][n], cb[2][n], false) << 16U);
  paletteMaterials_ = palette.size();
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

  std::array<std::uint32_t, 3> cellOff{}, dualOff{};
  std::size_t off = 0;
  for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z}) {
    cellOff[a] = static_cast<std::uint32_t>(off);
    upload<float>(*buffers_[7], off, init.invCell(a));
    off += g.cells(a);
  }
  for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z}) {
    dualOff[a] = static_cast<std::uint32_t>(off);
    upload<float>(*buffers_[7], off, init.invDual(a));
    off += g.nodes(a);
  }
  fdtd_gpu::StepParams base{static_cast<std::uint32_t>(g.nodes(fdtd::X)),
                            static_cast<std::uint32_t>(g.nodes(fdtd::Y)),
                            static_cast<std::uint32_t>(g.nodes(fdtd::Z)),
                            fdtd_gpu::kPhaseH,
                            static_cast<float>(init.dt() / fdtd::units::kMu0),
                            cellOff[0],
                            cellOff[1],
                            cellOff[2],
                            dualOff[0],
                            dualOff[1],
                            dualOff[2]};
  base.pmlCells = static_cast<std::uint32_t>(pml);
  if (pml) {
    for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z}) {
      base.pmlBH[a] = static_cast<std::uint32_t>(off);
      upload<float>(*buffers_[7], off, init.cpmlBH(a));
      off += g.cells(a);
      base.pmlAH[a] = static_cast<std::uint32_t>(off);
      upload<float>(*buffers_[7], off, init.cpmlAH(a));
      off += g.cells(a);
      base.pmlBE[a] = static_cast<std::uint32_t>(off);
      upload<float>(*buffers_[7], off, init.cpmlBE(a));
      off += g.nodes(a);
      base.pmlAE[a] = static_cast<std::uint32_t>(off);
      upload<float>(*buffers_[7], off, init.cpmlAE(a));
      off += g.nodes(a);
    }
  }

  buffers_.push_back(std::make_unique<vkcore::Buffer>(ctx, kMaxPalette * 2 * sizeof(float), resident,
                                                      onDemand)); // 8: palette
  buffers_[8]->ensureStaging();
  std::copy(&paletteData[0][0], &paletteData[0][0] + 2 * paletteData.size(),
            buffers_[8]->as<float>().begin());

  // 9: CPML psi, only on the 2*pml layers next to the walls (H terms then E terms, two per derivative axis).
  std::size_t psiFloats = 1;
  if (pml) {
    psiFloats = 0;
    for (fdtd::Axis d : {fdtd::X, fdtd::Y, fdtd::Z}) {
      const auto [u, v] = otherAxes(d);
      psiFloats += 4 * 2 * pml * g.nodes(u) * g.nodes(v); // (H + E) * 2 terms * 2*pml layers
    }
  }
  buffers_.push_back(std::make_unique<vkcore::Buffer>(ctx, psiFloats * sizeof(float), resident, onDemand));
  buffers_[9]->fill(0u);

  // 10: ports: counter header, port table, then the per-submit waveform and E log.
  const std::size_t portCount = ports_.size();
  base.portCount = static_cast<std::uint32_t>(portCount);
  base.maxSteps = kMaxStepsPerSubmit;
  const std::size_t portWords = 4 + 8 * portCount + 2 * kMaxStepsPerSubmit * portCount;
  buffers_.push_back(std::make_unique<vkcore::Buffer>(ctx, portWords * sizeof(float), resident));
  auto words = buffers_[10]->as<float>();
  std::fill(words.begin(), words.end(), 0.0f);
  for (std::size_t p = 0; p < portCount; ++p) {
    const fdtd::LumpedPort& port = ports_[p];
    const std::array<std::size_t, 3> idx{port.i, port.j, port.k};
    const std::uint32_t node = static_cast<std::uint32_t>(g.nodeIndex(port.i, port.j, port.k));
    const std::uint32_t comp = static_cast<std::uint32_t>(port.component);
    const float coupling = static_cast<float>(1.0 / (port.resistance * init.portArea(port)));
    std::memcpy(&words[4 + 8 * p], &node, 4);
    std::memcpy(&words[4 + 8 * p + 1], &comp, 4);
    words[4 + 8 * p + 2] = coupling;
    const double dlEdge = g.cellSize(port.component, idx[port.component]);
    words[4 + 8 * p + 4] =
        port.inductance > 0 ? static_cast<float>(init.dt() * dlEdge / (2 * port.inductance)) : 0.0f;
    words[4 + 8 * p + 5] = static_cast<float>(1.0 / init.portArea(port));
    portDl_.push_back(g.cellSize(port.component, idx[port.component]));
  }
  portV_.resize(portCount);
  portVs_.resize(portCount);

  // The dispatch order of one leapfrog step. A folded kernel adds the CPML terms inside the H and E phases,
  // so only the two-pass kernels dispatch the six CPML phases.
  const bool fold = kernel == StepKernel::Fold || kernel == StepKernel::PreciseFold;
  auto add = [&](std::uint32_t phase) {
    sequence_.push_back(base);
    sequence_.back().phase = phase;
  };
  add(fdtd_gpu::kPhaseH);
  if (pml && !fold)
    for (std::uint32_t d = 0; d < 3; ++d)
      add(fdtd_gpu::kPhaseCpmlH + d);
  add(fdtd_gpu::kPhaseE);
  if (pml && !fold)
    for (std::uint32_t d = 0; d < 3; ++d)
      add(fdtd_gpu::kPhaseCpmlE + d);
  if (portCount) {
    add(fdtd_gpu::kPhasePorts);
    add(fdtd_gpu::kPhaseCounter);
  }
  for (const auto& s : sequence_)
    pushes_.push_back(&s);
  // One invocation per element of each phase (the nodes for H and E, the slab of each CPML axis, the ports,
  // one for the counter), capped at the device limit; the shader loops grid-stride past the cap. A fixed 8192
  // made the Apple GPU up to 4.8x slower on some grid shapes (docs/PLAN.md, "Dispatch size", 2026-12-15).
  const std::uint32_t groupLimit = ctx.properties().limits.maxComputeWorkGroupCount[0];
  const std::size_t nn[3] = {g.nodes(fdtd::X), g.nodes(fdtd::Y), g.nodes(fdtd::Z)};
  for (const auto& s : sequence_) {
    std::uint64_t elements = 1; // the counter
    if (s.phase == fdtd_gpu::kPhaseH || s.phase == fdtd_gpu::kPhaseE)
      elements = nodeCount_;
    else if (s.phase >= fdtd_gpu::kPhaseCpmlH && s.phase < fdtd_gpu::kPhaseCpmlH + 3)
      elements = cpmlSlabElements(s.phase - fdtd_gpu::kPhaseCpmlH, pml, nn);
    else if (s.phase >= fdtd_gpu::kPhaseCpmlE && s.phase < fdtd_gpu::kPhaseCpmlE + 3)
      elements = cpmlSlabElements(s.phase - fdtd_gpu::kPhaseCpmlE, pml, nn);
    else if (s.phase == fdtd_gpu::kPhasePorts)
      elements = portCount;
    groups_.push_back(core::dispatchGroups(elements, kLocalSize, groupLimit));
  }

  for (auto& b : buffers_) {
    if (b->hasHostView())
      b->upload();       // staged buffers still holding a copy (tables, palette, ports) send it to VRAM once
    b->releaseStaging(); // and every on-demand one gives its copy back
    bound_.push_back(b.get());
  }
  const char* shader = kernel == StepKernel::Fold             ? "/fdtd_step.comp.spv"
                       : kernel == StepKernel::TwoPass        ? "/fdtd_step_twopass.comp.spv"
                       : kernel == StepKernel::PreciseTwoPass ? "/fdtd_step_precise.comp.spv"
                                                              : "/fdtd_step_fold_precise.comp.spv";
  pipeline_ =
      std::make_unique<vkcore::ComputePipeline>(ctx, core::resourceDir("shaders", FDTD_SHADER_DIR) + shader,
                                                11, static_cast<std::uint32_t>(sizeof(fdtd_gpu::StepParams)));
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
    if (portCount) {
      std::memset(&words[0], 0, sizeof(std::uint32_t)); // device step counter back to 0
      float* wave = &words[4 + 8 * portCount];
      for (std::uint32_t s = 0; s < chunk; ++s)
        for (std::size_t p = 0; p < portCount; ++p) {
          if (!ports_[p].record) { // a passive load: no source, no history
            wave[s * portCount + p] = 0.0f;
            continue;
          }
          const double vs = ports_[p].voltage((static_cast<double>(stepsDone_ + s) + 0.5) * dt_);
          wave[s * portCount + p] = static_cast<float>(vs);
          portVs_[p].push_back(vs);
        }
    }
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
    if (portCount) { // the E log of this submit, downloaded with it
      const float* log = &words[4 + 8 * portCount + kMaxStepsPerSubmit * portCount];
      for (std::uint32_t s = 0; s < chunk; ++s)
        for (std::size_t p = 0; p < portCount; ++p)
          if (ports_[p].record)
            portV_[p].push_back(static_cast<double>(log[s * portCount + p]) * portDl_[p]);
    }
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

namespace {
constexpr std::uint32_t kGpuTag = 0x53'55'50'47; // "GPUS"
// 2: passive loads keep no voltage history; 3: the x slab's CPML psi in layer order (shaders/fdtd_step.comp),
// so a format-2 checkpoint would resume with psi scrambled and is refused instead.
constexpr std::uint32_t kGpuVersion = 3;
} // namespace

void GpuSolver::saveState(core::ByteWriter& w) const {
  if (!lists_.empty())
    throw std::runtime_error("checkpoints do not cover phasor lists (animation views)");
  w.put(kGpuTag);
  w.put(kGpuVersion);
  w.put<std::uint64_t>(nodeCount_);
  w.put<std::uint64_t>(ports_.size());
  w.put<std::uint64_t>(buffers_[9]->size() / sizeof(float));
  w.put<std::uint64_t>(stepsDone_);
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
  buffers_[10]->download();
  const auto words = buffers_[10]->as<float>();
  for (std::size_t p = 0; p < ports_.size(); ++p) {
    w.put(words[4 + 8 * p + 6]); // inductor current
    w.put(words[4 + 8 * p + 7]); // E at the end of the previous step
  }
  for (std::size_t p = 0; p < ports_.size(); ++p)
    if (ports_[p].record)
      w.putArray(portV_[p]);
  for (std::size_t p = 0; p < ports_.size(); ++p)
    if (ports_[p].record)
      w.putArray(portVs_[p]);
}

// Reads what saveState wrote, after the same checks of size, ports and CPML.
void GpuSolver::restoreState(core::ByteReader& r) {
  if (!lists_.empty())
    throw std::runtime_error("checkpoints do not cover phasor lists (animation views)");
  if (r.get<std::uint32_t>() != kGpuTag || r.get<std::uint32_t>() != kGpuVersion)
    throw std::runtime_error("the checkpoint's GPU state has another format");
  if (r.get<std::uint64_t>() != nodeCount_)
    throw std::runtime_error("the checkpoint was written for a grid of another size");
  if (r.get<std::uint64_t>() != ports_.size())
    throw std::runtime_error("the checkpoint was written for another number of ports");
  if (r.get<std::uint64_t>() != buffers_[9]->size() / sizeof(float))
    throw std::runtime_error("the checkpoint was written with another number of CPML layers");
  const std::uint64_t steps = r.get<std::uint64_t>();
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
  auto words = buffers_[10]->as<float>();
  for (std::size_t p = 0; p < ports_.size(); ++p) {
    words[4 + 8 * p + 6] = r.get<float>();
    words[4 + 8 * p + 7] = r.get<float>();
  }
  buffers_[10]->upload();
  for (std::size_t p = 0; p < ports_.size(); ++p)
    if (ports_[p].record)
      r.getArray(portV_[p], steps);
  for (std::size_t p = 0; p < ports_.size(); ++p)
    if (ports_[p].record)
      r.getArray(portVs_[p], steps);
  stepsDone_ = steps;
  fieldSynced_.fill(~0ull); // the host views of the fields are stale now
}

} // namespace fdtd_vk
