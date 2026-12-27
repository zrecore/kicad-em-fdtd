// GPU FDTD backend: same scheme, storage layout and operation order as the CPU reference.
// Built from a fdtd::Solver<float> so coefficients, spacing tables and initial fields are shared, not redone.
#pragma once
#include <array>
#include <complex>
#include <cstdint>
#include <memory>
#include <vector>

#include "core/units.hpp"
#include "fdtd/device_model.hpp"
#include "fdtd/phasor_bank.hpp"
#include "fdtd/solver.hpp"
#include "shared/fdtd_params.h"
#include "vkcore/compute.hpp"

namespace fdtd_vk {

using fdtd::PhasorChannel;

// Which step kernel a GpuSolver runs (shaders/fdtd_step_body.glsl). Fold is production: the CPML terms
// computed inside the H and E updates, 13-29 % faster on small boards than TwoPass, the separate CPML
// dispatches it replaced (2026-12-24; out/cpml-fold-20261224), equal to it up to rounding (compilers contract
// the two expressions into FMAs differently). PreciseTwoPass and PreciseFold mark every update `precise`;
// they agree bit for bit, which is the fold's proof (tests/gpu/gpu_solver_test.cpp). FoldDispersive is Fold
// plus the wideband dielectric's pole terms on the dispersive E edges (shaders/fdtd_step_disp.comp): picked
// by itself for a solver with a dispersive edge (fdtd::Solver::dispersive()), never otherwise, and the only
// kernel such a run may use. Only tests choose a kernel.
enum class StepKernel : std::uint8_t { Fold, TwoPass, PreciseTwoPass, PreciseFold, FoldDispersive };

class GpuSolver {
public:
  // Copies the run from the CPU solver `init` (fields, coefficients, CPML tables, ports and, for a wideband
  // dielectric, the dispersion table; the pole state starts at zero like psi) into device buffers; `init` is
  // left as it was. `kernel` is for tests (StepKernel): Fold becomes FoldDispersive for a dispersive `init`.
  // Throws std::invalid_argument for a dispersive `init` with another kernel, or FoldDispersive without one,
  // and std::runtime_error when the device cannot bind the kernel's buffers or hold the pole state in one
  // storage buffer (fdtd_gpu::requireStorageBuffers, maxStorageBufferRange).
  GpuSolver(vkcore::Context& ctx, const fdtd::Solver<float>& init, StepKernel kernel = StepKernel::Fold);
  // The same, but `init` gives its arrays back as the GPU takes them over (GpuEngine uses this): its
  // coefficients once the material indices are packed, before the field buffers exist, and everything else at
  // the end, so the host never holds the CPU copy and the GPU buffers at once (out/host-mem-20261213). `init`
  // is released after.
  struct ReleaseHost {};
  // The releasing variant described above.
  GpuSolver(vkcore::Context& ctx, fdtd::Solver<float>& init, ReleaseHost);
  // n leapfrog steps in one submission (keep a submit to tens of ms; see docs/PLAN.md watchdog notes).
  // Ports and CPML configured on the CPU solver are carried over. Long calls are split into submits of at
  // most kMaxStepsPerSubmit steps.
  vkcore::Timing step(std::uint32_t n);
  static constexpr std::uint32_t kMaxStepsPerSubmit = fdtd_gpu::kMaxStepsPerSubmit;
  // Caps every phase's workgroups at maxGroups, as a device with a low maxComputeWorkGroupCount does (Vulkan
  // guarantees only 65535); the kernels then loop grid-stride and the results do not change. Lets the tests
  // run that path on devices whose limit is never reached. Throws std::invalid_argument for 0.
  void capWorkgroups(std::uint32_t maxGroups);
  // Port voltage (E * edge length) after each step so far, and the source voltage that drove it.
  const std::vector<double>& portVoltage(std::size_t port) const { return portV_[port]; }
  const std::vector<double>& portSourceVoltage(std::size_t port) const { return portVs_[port]; }
  std::span<const float> field(fdtd::Kind kind, fdtd::Axis component) const;
  std::size_t nodeCount() const { return nodeCount_; }
  std::uint64_t stepsDone() const { return stepsDone_; }
  std::size_t paletteMaterials() const { return paletteMaterials_; }
  // The kernel this run steps with (FoldDispersive for a wideband dielectric run).
  StepKernel kernel() const { return kernel_; }

  // Running DFT (Kahan-compensated) of a list of channels at N frequencies, accumulated on the GPU. One
  // kernel serves every list: display voxels, copper-face cells and the far-field box differ only in their
  // channels (docs/PLAN.md, Next steps 11). Returns the list's handle.
  std::size_t addPhasorList(const std::vector<PhasorChannel>& channels, std::vector<double> frequenciesHz);
  // Adds the current fields as one sample: X_k += value * weight * exp(-j 2 pi f_k t). E is at time
  // stepsDone*dt and H half a step earlier. weight is the time the sample stands for (every*dt when sampling
  // every `every` steps), so X_k approximates the Fourier integral. The dispatch is queued and recorded at
  // the start of the next step() submission (it still sees these fields: nothing runs before it), which saves
  // one submission per list and sample; phasor() and copyPhasors() run what is queued first. Bit-identical to
  // running it at once.
  void accumulate(std::size_t list, double weight);
  std::complex<double> phasor(std::size_t list, std::size_t frequency, std::size_t channel) const;
  void copyPhasors(std::size_t list, std::span<float> re, std::span<float> im) const;
  std::size_t channelCount(std::size_t list) const { return lists_[list]->channels; }

  // Checkpoint: the six fields, the CPML psi buffer, a wideband run's pole state, the ports' inductor state
  // and previous E, the step count and the port histories, only between step() calls ("GPUS" version 4,
  // src/fdtd/device_model.hpp). Refused while a phasor list exists (the lists are not
  // part of the state). The bytes are only valid for the same device, driver and binary (the caller checks).
  void saveState(core::ByteWriter& w) const;
  void restoreState(core::ByteReader& r);

private:
  // Both public constructors: `release`, if not null, is `init` itself, freed as the buffers take over.
  GpuSolver(vkcore::Context& ctx, const fdtd::Solver<float>& init, fdtd::Solver<float>* release,
            StepKernel kernel);
  struct PhasorList {
    std::size_t channels = 0;
    std::vector<double> frequencies;
    std::unique_ptr<vkcore::Buffer> list, acc, trig;
    mutable bool stale = true; // acc changed on the device since the last download (staged buffers)
    std::size_t set = 0;       // accumPipeline_'s saved descriptor set over this list's buffers
    fdtd_gpu::AccumParams params{};
    std::uint32_t groups = 1;
    mutable bool queued = false; // a sample waits for the next submission (accumulate)
  };
  // Runs every queued accumulate in one submission of its own (a read of the phasors cannot wait for a step).
  void runQueued() const;
  vkcore::Context& ctx_;
  std::vector<std::unique_ptr<PhasorList>> lists_;
  std::unique_ptr<vkcore::ComputePipeline> accumPipeline_; // created with the first list
  std::size_t nodeCount_;
  std::size_t paletteMaterials_ = 0;
  std::uint32_t stepsPerSubmit_ = 1; // sized so one submit stays near 25 ms
  // Host view of field c current as of this step count (staged buffers): the fields stay in VRAM and come
  // back only when field() asks for a component that moved.
  mutable std::array<std::uint64_t, 6> fieldSynced_{~0ull, ~0ull, ~0ull, ~0ull, ~0ull, ~0ull};
  StepKernel kernel_ = StepKernel::Fold;
  // ex ey ez hx hy hz mat tables palette psi ports, then for FoldDispersive the dispersion table and the pole
  // state (binding order)
  std::vector<std::unique_ptr<vkcore::Buffer>> buffers_;
  std::vector<vkcore::Buffer*> bound_;
  std::unique_ptr<vkcore::ComputePipeline> pipeline_;
  std::vector<fdtd_gpu::StepParams> sequence_; // one entry per dispatch of a step, in order
  std::vector<const void*> pushes_;
  std::vector<std::uint32_t> groups_; // workgroups per entry of sequence_ (one invocation per element)
  std::vector<fdtd::LumpedPort> ports_;
  std::vector<double> portDl_;
  std::vector<std::vector<double>> portV_, portVs_;
  double dt_ = 0;
  std::uint64_t stepsDone_ = 0;
  fdtd_gpu::Layout layout_; // buffer sizes, kept for the checkpoint header
};

} // namespace fdtd_vk
