// One-port S11 run: voxelized model -> solver -> excited at port 0 -> S11 over a band.
#pragma once
#include <functional>
#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include "board/voxelize.hpp"
#include "fdtd/sparam.hpp"
#include "sim/engine.hpp"

namespace sim {

struct RunResult;

// The state of a run at a quiet point between advances, opaque outside this module: what the driver itself
// holds (step count, decay window, port histories) and what the engine holds. See docs/checkpoint.md.
struct Checkpoint {
  std::size_t steps = 0;
  std::vector<std::uint8_t> host, engine;
  // A running simulation hands over the engine's state as this writer instead of `engine`: called with a
  // byte writer, it writes the state into it, so a store streams it to disk with no full copy in memory
  // (app::checkpoint::Store::save). Valid only during onCheckpoint: it refers to the running engine.
  std::function<void(core::ByteWriter&)> writeEngine;
  // A copy that outlives the run: `engine` filled by writeEngine if it is set, and no writer.
  Checkpoint inMemory() const;
};

// A resume that cannot use the checkpoint it was given (another grid, port count, CPML, precision or
// format; bytes cut short or left over). Its own type so a caller tells it from any other failure: emfdtd
// exits 65 with "emfdtd: checkpoint refused: ..." for it, and a farm worker then starts the job again from
// step 0 rather than failing it (docs/checkpoint.md).
struct ResumeRefused : std::runtime_error {
  using std::runtime_error::runtime_error;
};

struct RunOptions {
  double fMinHz = 2.0e9, fMaxHz = 3.0e9;           // the reported S11 sweep
  double excitationMinHz = 0, excitationMaxHz = 0; // source spectrum; 0 = same as the sweep
  std::size_t points = 101;
  std::size_t cpmlCells = 8;
  double courant = 0.95;
  // A safety limit, not a way to end a run: one that reaches it is cut short and says so
  // (RunResult::atLimit).
  std::size_t maxSteps = 1000000; // the farm's own ceiling
  // The setting that would have to be raised for a longer run, for the warning of one that maxSteps cuts
  // short.
  std::string maxStepsSetting = "max_steps";
  // Steps per advance(), which is also the cadence of onSample (Nyquist: 1/(2*16*dt) is far above the band).
  std::size_t sampleEvery = 16;
  // Called after every advance with the engine, the time of E, and the time covered since the previous call.
  std::function<void(Engine&, double, double)> onSample;
  // Called once after the last sample, with the engine still alive (read accumulated phasors here).
  std::function<void(Engine&)> onFinish;
  // Called after every advance with the partial result (steps, aggregated port voltage and source so far).
  std::function<void(const RunResult&)> onProgress;
  std::function<bool()> shouldStop; // polled after every advance; true ends the run early (a closed window)
  // Stop once the port voltage over the last few periods (sim/ring_down.hpp) is below this fraction of its
  // peak. 1e-5: on the patch coupon records cut at 1e-3 by the earlier rule (the last 200 steps) moved the
  // ratio of its poles by up to 0.08 %, twice what its measurement resolves, and at 1e-5 and 1e-6 it agreed
  // within 0.0002 % (0.24 mm cells; out/validation/stop-rule, docs/trust.md).
  double decay = 1e-5;
  // Checkpoints. `resume` continues a run from a saved state (the model and options must be the ones it was
  // saved with: the caller checks that). After every advance, once the run's bookkeeping is done and it has
  // not ended, `checkpointDue(steps)` is asked, and `pauseRequested()`; if either says yes the state is
  // handed to `onCheckpoint`; a pause then ends the run at once with RunResult::paused (no onFinish, no S11).
  const Checkpoint* resume = nullptr;
  std::function<bool(std::size_t)> checkpointDue;
  std::function<bool()> pauseRequested;
  std::function<void(const Checkpoint&)> onCheckpoint;
  // Called with each of the device's own alarms as it comes (Engine::takeDeviceAlarms, after every advance):
  // the TinyGPU card guard's warnings and its STOP. A STOP then ends the run at that quiet point, before the
  // end checks (a run that ends in the same chunk is not finished): with onCheckpoint the state is handed to
  // it first, and the run returns with RunResult::deviceStop (no onFinish, no S11).
  std::function<void(const DeviceAlarm&)> onDeviceAlarm;
  // Called once a resume has restored and checked `resume`'s state: the caller may free its bytes then (the
  // engine and the driver hold their own copies; for the largest PC job they were 6 GB kept for nothing).
  std::function<void()> onResumed;
};

// The solver configured from a model: materials, PEC edges, CPML and the port-0 edges driven by `waveform`.
fdtd::Solver<float> buildSolver(const board::Model& model, const RunOptions& opt,
                                std::function<double(double)> waveform);

// Backend factory: given the configured solver, make an engine (CPU or GPU).
using EngineFactory = std::function<std::unique_ptr<Engine>(fdtd::Solver<float>&)>;
std::unique_ptr<Engine> makeCpuEngine(fdtd::Solver<float>& solver);

struct RunResult {
  fdtd::SParam1 s;
  std::size_t steps = 0;
  // How far the run is in time, 0 to 1, for a progress display (sim/ring_down.hpp, runProgress). Never goes
  // backwards. Only an estimate: how long it rings is not known in advance.
  double progress = 0;
  double dt = 0;
  std::vector<double> portVoltage, portSource; // aggregated, for plots and checks
  // The voltage of every parallel strip of the driven port after each step, [strip][step], and a strip's
  // source resistance (the port impedance times the number of strips): with them the power the port really
  // delivers is the sum over strips of V_k I_k, which stays correct when the strips see different voltages
  // (docs/PLAN.md, the wide-port finding).
  std::vector<std::vector<double>> stripVoltage;
  double stripResistance = 0;
  double level = 0;      // the signal when the run ended, as a fraction of its peak
  bool stopped = false;  // ended because it was asked to (a closed window, Stop)
  std::string limitedBy; // the setting whose value ended it, if atLimit
  bool silent = false;   // the port saw no voltage at all: a short, or a port that drives nothing
  bool atLimit = false;  // ended by maxSteps and not by itself: S11 is cut short
  bool paused = false;   // ended at a pause request after a checkpoint: s is empty
  // Ended by the device's own STOP (the TinyGPU card guard), after a checkpoint when the run writes them: s
  // is empty and the card may still be powered (docs/tinygpu.md, "Card guard").
  std::optional<DeviceAlarm> deviceStop;
  // With deviceStop and a run that writes checkpoints: why the STOP's checkpoint could not be written (empty
  // when it was); the run still ends with the alarm.
  std::string deviceStopCheckpointError;
  std::size_t resumedFromStep = 0; // 0: not a resumed run
  // If atLimit: about how many more steps its stop rule needed, from how fast the signal was still falling
  // (sim/ring_down.hpp, stepsMoreToLevel); 0 if that cannot be told, -1 if it was no longer falling.
  double stepsMore = 0;
  // The device's own lines for the run summary (Engine::deviceNotes, asked after onFinish), e.g. the TinyGPU
  // card sensors' peak power and temperature; empty for most devices.
  std::vector<std::string> deviceNotes;
};

// Modulated-Gaussian pulse covering the band; its parameters are returned through the options' band.
std::function<double(double)> bandPulse(double fMinHz, double fMaxHz);

// The run's source waveform: bandPulse over the excitation band (the sweep's when no excitation band is set).
std::function<double(double)> excitationPulse(const RunOptions& opt);

// The run's S11 frequencies (Hz): opt.points evenly from opt.fMinHz to opt.fMaxHz.
std::vector<double> sweepFrequencies(const RunOptions& opt);

RunResult runOnePort(const board::Model& model, const RunOptions& opt, const EngineFactory& makeEngine);

} // namespace sim
