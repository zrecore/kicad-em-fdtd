// What the simulation driver needs from a backend (CPU reference or GPU): advance steps, and the voltage
// (E * edge length, unsigned) of every lumped-port edge after each step so far.
#pragma once
#include <complex>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <span>
#include <stdexcept>
#include <string>
#include <vector>

#include "core/bytes.hpp"
#include "fdtd/phasor_bank.hpp"
#include "fdtd/solver.hpp"

namespace sim {

// An alarm from the device itself: the TinyGPU card guard, which watches an eGPU's power and temperature
// (docs/tinygpu.md, "Card guard"; tinygpu_helper/guard.py). Integers only, as the helper sends them
// (docs/lessons.md 63): the rule, whether it stops the run, and the readings behind it in tenths.
struct DeviceAlarm {
  int rule = 0;      // 0..5: R0 the guard cannot watch the card, R1 power, R2 temperature, R3 thermal clock
                     // cut, R4 readings stale or missing, R5 power collapse
  bool stop = false; // true: STOP (the run ends at its next quiet point); false: a warning (the run goes on)
  std::optional<int> wattsX10,
      degcX10; // the average power (W x 10) and GPU temperature (degC x 10), when read
  // The guard watches temperature only (card_temp_control: no power page), so R1, R3 and R5 cannot be judged;
  // every alarm then says so (app::cardGuardText).
  bool temperatureOnly = false;
  // A refusal before the card was opened (R0: no data for its model; R4: its record has no sensor switch):
  // the person must set the card up, and there is no card to switch off (app::cardGuardText).
  bool beforeOpen = false;
  // With beforeOpen: the card's sensor switch to set up is card_power_page (an Ada card: the full guard), not
  // card_temp_control (a GB20x card: there the page needs bus_master_off_at_exit and is not yet proven).
  bool pageHint = false;
  // With beforeOpen and rule R0, the cause: the data file failed its validation (fix it), or none was given
  // (reinstall emfdtd); neither: the card's model has no entry.
  bool fixData = false, reinstall = false;
  // With fixData: the file to fix is the card guard's TEST data file, not the installed one (it failed its
  // checks or is looser than the installed file in a value: tinygpu_helper/guard.py, load_test_data).
  bool testDataFile = false;
};

// A device that refuses to go on for its card guard where no quiet point can be reached (building the engine,
// or a step the helper refused): emfdtd exits with app::kExitCardGuard and the alarm's marker line, never 1.
struct DeviceStop : std::runtime_error {
  // The alarm (a STOP) and a message for people.
  DeviceStop(DeviceAlarm a, const std::string& what) : std::runtime_error(what), alarm(a) {}
  DeviceAlarm alarm;
  // A refusal of the run's set-up (the helper's HELLO or INIT): no step ran. Set by the thrower; false for a
  // stop after steps (a STEP refused after its grace, a sweep point), whose words must never say "no step
  // ran".
  bool setUp = false;
  // The steps the run had made when it stopped, when the thrower knows them (a sweep point); empty otherwise.
  std::optional<std::size_t> steps;
  // The sweep points that finished before the stopped one (each wrote its results folder; set by the sweep):
  // a set-up refusal of point 2 or later must not read as a run that saved nothing.
  std::size_t pointsBefore = 0;
};

class Engine {
public:
  virtual ~Engine() = default;
  virtual void advance(std::uint32_t steps) = 0;
  virtual const std::vector<double>& edgeVoltage(std::size_t edge) const = 0;
  // Node-sized field array (grid.hpp layout), valid between advance() calls; time of E after the last step.
  virtual std::span<const float> field(fdtd::Kind kind, fdtd::Axis component) const = 0;
  virtual double time() const = 0;
  // Running DFT of a list of field samples at N frequencies, on the backend (GPU: one kernel for every list,
  // docs/PLAN.md Next steps 11). accumulate() adds the current fields, `weight` seconds long; X_k then
  // approximates the Fourier integral. phasor() may be read between advance() calls.
  virtual std::size_t addPhasorList(std::vector<fdtd::PhasorChannel> channels,
                                    std::vector<double> frequenciesHz) = 0;
  virtual void accumulate(std::size_t list, double weight) = 0;
  virtual std::complex<double> phasor(std::size_t list, std::size_t frequency, std::size_t channel) const = 0;
  // Every phasor of a list as floats, index frequency * channels + channel; re and im each N * channels long.
  virtual void copyPhasors(std::size_t list, std::span<float> re, std::span<float> im) const = 0;
  // Checkpoint: the backend's whole run state as bytes, and back (docs/checkpoint.md). Only between advance()
  // calls, on the same machine, device and binary. A backend that holds phasor lists refuses (the lists are
  // not part of the checkpoint and a silent loss would corrupt the animation); restoreState throws if the
  // bytes do not fit this engine.
  virtual void saveState(core::ByteWriter& w) const = 0;
  virtual void restoreState(core::ByteReader& r) = 0;
  // True if the backend runs the wideband dielectric model's pole update (fdtd::Solver::dispersive): the CPU
  // reference, the Vulkan GPU and the TinyGPU back end do (out/dispersion-plan-20261225/PLAN.md); runOnePort
  // refuses a dispersive run on a backend that does not.
  virtual bool runsDispersion() const { return false; }
  // Lines for the run summary from the device itself (the TinyGPU card sensors: P-state, peak power and
  // temperature), asked once at the end of a run; none by default. Never throws: a device that cannot say
  // gives no lines.
  virtual std::vector<std::string> deviceNotes() { return {}; }
  // The device's alarms raised since the last call (each once), asked after every advance at a quiet point:
  // the TinyGPU card guard's warnings and its STOP; none by default.
  virtual std::vector<DeviceAlarm> takeDeviceAlarms() { return {}; }
};

} // namespace sim
