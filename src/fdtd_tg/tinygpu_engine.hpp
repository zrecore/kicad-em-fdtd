// The TinyGPU back end (docs/tinygpu.md, docs/PLAN.md "TinyGPU back end"): the solver's step on an NVIDIA
// eGPU attached to a Mac, as a sim::Engine. The run is laid out by fdtd_gpu (src/fdtd/device_model.hpp), the
// same functions the Vulkan GpuSolver uses, and stepped by the helper process (src/fdtd_tg/py/tinygpu_helper)
// through tinygrad 0.14.0, in the Vulkan back end's order and chunking.
#pragma once
#include <array>
#include <complex>
#include <cstdint>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#include "fdtd/device_model.hpp"
#include "fdtd/solver.hpp"
#include "fdtd_tg/helper_process.hpp"
#include "sim/engine.hpp"

namespace fdtd_tg {

// The line emfdtd prints on stderr the moment the helper has accepted HELLO (it opens the card before it
// answers, so the card is open), before any setup upload or checkpoint restore. The farm worker counts a run
// as having its eGPU open from this line, so a card lost at any point after it is stood down until a person
// re-enables it (docs/farm.md, "An eGPU lost while open"; worker.py's CARD_OPEN_LINE, which a plugin scenario
// checks against this text). It names nothing that identifies the card (no uuid, no name). On the helper's
// reference device it marks that device opened.
inline constexpr char kCardOpenLine[] = "emfdtd tinygpu: card open";

// What HELLO says about the device.
struct DeviceInfo {
  std::string backend, name, arch, tinygrad;
  double vramBytes = 0;
  int watcherPid = -1; // the helper's watcher process (docs/PLAN.md, "Helper watchdog"); -1 if none
};

// A run on a TinyGPU card (or the helper's reference device): owns the helper, mirrors the port histories and
// the phasor sums on the host, and keeps the Vulkan back end's chunking and checkpoint format.
class TinyGpuEngine : public sim::Engine {
public:
  // Starts the helper on `config`, uploads the run `init` describes (fields, coefficients, CPML tables,
  // ports and, for a wideband dielectric, the dispersion table; the pole state starts at zero like psi) and
  // frees `init`'s node-sized arrays as the device takes them over (as GpuEngine does). A dispersive `init`
  // steps with the helper's fdtd_e_disp kernel (the Vulkan back end's FoldDispersive). Throws HelperError.
  TinyGpuEngine(const HelperConfig& config, fdtd::Solver<float>& init);
  // `steps` leapfrog steps, in submissions of at most fdtd_gpu::kMaxStepsPerSubmit.
  void advance(std::uint32_t steps) override;
  const std::vector<double>& edgeVoltage(std::size_t edge) const override { return portV_.at(edge); }
  std::span<const float> field(fdtd::Kind kind, fdtd::Axis a) const override;
  double time() const override { return static_cast<double>(stepsDone_) * dt_; }
  std::size_t addPhasorList(std::vector<fdtd::PhasorChannel> channels,
                            std::vector<double> frequenciesHz) override;
  void accumulate(std::size_t list, double weight) override;
  std::complex<double> phasor(std::size_t list, std::size_t k, std::size_t c) const override;
  void copyPhasors(std::size_t list, std::span<float> re, std::span<float> im) const override;
  void saveState(core::ByteWriter& w) const override;
  void restoreState(core::ByteReader& r) override;
  // The helper's kernels have the wideband dielectric's pole terms (fdtd_e_disp, 2026-12-26).
  bool runsDispersion() const override { return true; }
  // The card sensors' line for the run summary (the helper's SENSORS request: P-state at the open, peak power
  // and temperature), when they are on; none when they are off, when the helper does not know the request or
  // when it fails (logged on stderr). A STOP the guard found after the last STEP is queued for
  // takeDeviceAlarms; so is a STOP by R4 when the reply cannot be read and the guard watches the card
  // (parseSensorsReply). Never throws.
  std::vector<std::string> deviceNotes() override;
  // The card guard's alarms the helper's STEP replies carried since the last call (each once;
  // docs/tinygpu.md, "Card guard").
  std::vector<sim::DeviceAlarm> takeDeviceAlarms() override { return std::exchange(alarms_, {}); }
  // Whether the helper's card guard watches the card (HELLO's "guard": "off" when unwatched or with no guard;
  // a reply without the field counts as watched, so a failure never passes for an unwatched run).
  bool guardArmed() const { return guardArmed_; }
  // Whether this run steps with the pole terms (fdtd_e_disp): a solver with dispersive edges.
  bool dispersive() const { return layout_.dispStateFloats > 0; }
  // The device the helper opened.
  const DeviceInfo& device() const { return info_; }
  // The helper's process id (for tests).
  int helperPid() const { return helper_->pid(); }
  // The deadline the helper is given for a STEP of `steps` steps, in seconds: the larger of the floor and
  // the factor times the slowest time per step measured so far (HelperConfig), kept below the request
  // timeout.
  double stepDeadline(std::uint32_t steps) const;
  // Source voltage of port p at each step so far (for tests; GpuSolver::portSourceVoltage).
  const std::vector<double>& portSourceVoltage(std::size_t p) const { return portVs_.at(p); }

private:
  // A phasor list's shape and the host copy of its sums (read back when stale).
  struct PhasorList {
    std::size_t channels = 0;
    std::vector<double> frequencies;
    mutable std::vector<float> acc; // re then im, freqs x channels each
    mutable bool stale = true;      // the device's sums changed since the last read
  };
  // Reads a list's sums back when stale.
  void syncList(std::size_t list) const;
  // The deadline of the long requests (HELLO, INIT, readbacks, checkpoints), in seconds.
  double longDeadline() const;
  std::unique_ptr<HelperProcess> helper_;
  DeviceInfo info_;
  fdtd_gpu::Layout layout_;
  std::vector<fdtd::LumpedPort> ports_;
  std::vector<double> portDl_;
  std::vector<std::vector<double>> portV_, portVs_;
  std::vector<float> words_; // the ports buffer as the host last saw it (table, state, log)
  std::vector<PhasorList> lists_;
  mutable std::array<std::vector<float>, 6> fields_;
  mutable std::array<std::uint64_t, 6> fieldSynced_{~0ull, ~0ull, ~0ull, ~0ull, ~0ull, ~0ull};
  double dt_ = 0;
  std::uint64_t stepsDone_ = 0;
  HelperConfig config_;                  // the deadlines' settings
  double slowestStepSeconds_ = 0;        // the slowest STEP's wall time per step so far (its deadline's base)
  std::vector<sim::DeviceAlarm> alarms_; // the card guard's alarms not yet taken
  bool guardArmed_ = true;               // guardArmed()
};

} // namespace fdtd_tg
