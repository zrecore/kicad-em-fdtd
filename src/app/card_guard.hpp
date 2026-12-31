// The card guard's words for people and its marker line for programs (docs/tinygpu.md, "Card guard"): one
// function each, used by the headless run's stderr, the --json document and the window, so every path says
// the same thing. The guard itself runs in the TinyGPU helper (tinygpu_helper/guard.py); its alarms reach the
// solver as sim::DeviceAlarm.
#pragma once
#include <cstddef>
#include <filesystem>
#include <optional>
#include <string>

#include "sim/engine.hpp"

namespace app {

// What every alarm tells the person: a stop does not remove power from the card, only the enclosure's switch
// does, and software cannot see a power connector that is melting (docs/hazards.md, H6).
inline constexpr const char* kCardGuardAdvice = "switch the enclosure OFF and check the power plug";

// The marker line on stderr, integers only (docs/lessons.md 63): "emfdtd card-guard: rule=R1 watts_x10=3412
// degc_x10=671" for a STOP, "emfdtd card-guard-warning: ..." for a warning; a reading that was not read is
// left out, never written as 0; " temp_only=1" ends it when the guard watches temperature only.
std::string cardGuardMarker(const sim::DeviceAlarm& alarm);

// One line for people: "CARD GUARD STOP (R2): GPU temperature 88.0 degC, at or above the card's maximum. The
// run stopped, but a stop does not remove power from the card: switch the enclosure OFF and check the power
// plug." (a warning: "CARD GUARD WARNING (R2): ... The run goes on; if this persists, switch ..."); with
// "(temperature only, no power reading)" after what it saw when the guard has no power page. Plain ASCII: it
// goes to logs.
// A refusal before the card was opened (alarm.beforeOpen) says instead what to set up, first (a farm keeps a
// failed job's last 200 characters): "CARD GUARD REFUSED (R4) before the card was opened: run
// scripts/tinygpu/setup.sh --card <card> --override card_temp_control=on ...", and nothing about switching
// the enclosure off (the card was never opened). `card` is the card's uuid ("UUID" when empty). An R0
// refusal of the TEST data file (alarm.testDataFile) names `testData`, its path, as the file to fix.
std::string cardGuardText(const sim::DeviceAlarm& alarm, const std::string& card = "",
                          const std::string& testData = "");

// The line saying what became of a stopped run's state, for stdout after the alarm. `state` is "written" (a
// checkpoint at the stop, in `checkpointDir`), "kept" (an earlier checkpoint left as it was), "failed: WHY",
// or anything else for nothing saved; `steps` is the step the run stopped at (0: no step ran; empty: not
// known, some steps ran); `checkpointDirGiven` says whether --checkpoint-dir was on the command line. Nothing
// saved before the first step says "no step ran, so nothing was saved", and --checkpoint-dir is named only
// when it was absent (the 2026-12-30 card session: an INIT refusal blamed a missing --checkpoint-dir that had
// been given).
// What finished before the stopped solve: sweep points (each wrote its results folder), or the far field's
// first solve (its result lives in memory until the second solve ends, so nothing of it is on disk).
struct EarlierWork {
  std::size_t sweepPoints = 0; // sweep points before this one that finished with results (no error)
  bool firstSolve = false;
  bool setUp = false; // the stop refused this solve's set-up (sim::DeviceStop::setUp): only then is it named
};
// `earlier` says what finished before the stopped solve: a set-up refusal after it says this solve's set-up
// was refused and what the earlier work left (never "no step ran, so nothing was saved"); a stop after steps
// adds the earlier sweep points kept to the usual line (the 2026-12-30 delta review: each solve and sweep
// point sends its own INIT).
std::string cardGuardStateLine(const std::string& state, std::optional<std::size_t> steps,
                               const std::string& checkpointDir, bool checkpointDirGiven,
                               EarlierWork earlier = {});

// The step count a device stop that reached emfdtd's last catch stands for: 0 for a refusal of the run's
// set-up (HELLO or INIT: no step ran), the count it carries for a stop after steps (a sweep point), else
// empty (a STEP refused after its grace: some steps ran, how many is not known there).
std::optional<std::size_t> stepsAtStop(const sim::DeviceStop& stop);

// The variable naming a TEST copy of the card guard's data file, for an attended forced STOP (a lowered
// maximum temperature makes R2 stop on an ordinary warm-up); honoured only with EMFDTD_TINYGPU_TESTING=1,
// and used by the helper only when it is no looser than the installed file in every value.
inline constexpr const char* kGuardTestDataVar = "EMFDTD_CARD_GUARD_TEST_DATA";

// Which data file the card guard reads, and what to say about it.
struct GuardDataChoice {
  std::filesystem::path path;     // the installed data file, always (the helper's --guard-data)
  std::filesystem::path testPath; // the TEST data file beside it, empty when none is honoured
  bool test = false;              // a TEST data file: every output of the run names it
  std::string note;               // one line for stderr ("" when there is nothing to say)
};
// The installed `normal` (data/card_guard.json) as the data, and `testData` (kGuardTestDataVar's value, may
// be null) as the TEST file beside it when set and `testing` (EMFDTD_TINYGPU_TESTING's value, may be null) is
// exactly "1", with the note "card guard: TEST data file: <path> ...". The helper loads both and uses the
// TEST copy only when it is no looser in every value (the 2026-12-30 review: a copy alone could loosen the
// guard). Set without the opt-in it is ignored, with a note saying so.
GuardDataChoice chooseGuardData(const std::filesystem::path& normal, const char* testData,
                                const char* testing);

} // namespace app
