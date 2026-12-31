#include "app/card_guard.hpp"

#include <cstdio>

namespace app {
namespace {

// A reading in tenths as "341.2" (the sign kept: a temperature may be below 0).
std::string tenths(int x10) {
  char buf[32];
  std::snprintf(buf, sizeof buf, "%s%d.%d", x10 < 0 ? "-" : "", (x10 < 0 ? -x10 : x10) / 10,
                (x10 < 0 ? -x10 : x10) % 10);
  return buf;
}

// What rule `rule` saw, for people (the helper's own log says it with the limits: guard.py).
std::string what(const sim::DeviceAlarm& a) {
  const std::string watts = a.wattsX10 ? tenths(*a.wattsX10) + " W" : std::string("power not read");
  const std::string degc = a.degcX10 ? tenths(*a.degcX10) + " degC" : std::string("temperature not read");
  switch (a.rule) {
  case 0:
    return "the card guard cannot watch this card (no data for its model, or no data file)";
  case 1:
    return "average board power " + watts + ", above the card's power limit";
  case 2:
    return "GPU temperature " + degc +
           (a.stop ? ", at or above the card's maximum" : ", near the card's maximum");
  case 3:
    return a.stop ? "the card's firmware has cut its clocks for heat for too long"
                  : "the card's firmware cut its clocks for heat";
  case 4:
    return "the card's power and temperature readings stopped or never came (the card was unwatched)";
  case 5:
    return "board power fell to " + watts +
           " while the solver ran (an enclosure supply sag, or the card leaving "
           "the bus?)";
  default:
    return "rule " + std::to_string(a.rule);
  }
}

} // namespace

// See the header.
GuardDataChoice chooseGuardData(const std::filesystem::path& normal, const char* testData,
                                const char* testing) {
  GuardDataChoice c;
  c.path = normal;
  if (!testData || !*testData)
    return c;
  if (!testing || std::string(testing) != "1") {
    c.note = std::string(kGuardTestDataVar) +
             " is ignored: a TEST data file needs EMFDTD_TINYGPU_TESTING=1 too (the card guard uses " +
             normal.string() + ")";
    return c;
  }
  c.testPath = testData;
  c.test = true;
  c.note = std::string("card guard: TEST data file: ") + testData +
           " (a test run: its limits may only tighten the installed file's; never a normal result)";
  return c;
}

// See the header.
std::string cardGuardMarker(const sim::DeviceAlarm& a) {
  std::string line = std::string(a.stop ? "emfdtd card-guard:" : "emfdtd card-guard-warning:") + " rule=R" +
                     std::to_string(a.rule);
  if (a.wattsX10)
    line += " watts_x10=" + std::to_string(*a.wattsX10);
  if (a.degcX10)
    line += " degc_x10=" + std::to_string(*a.degcX10);
  if (a.temperatureOnly)
    line += " temp_only=1";
  if (a.beforeOpen)
    line += " before_open=1";
  return line;
}

// See the header.
std::string cardGuardText(const sim::DeviceAlarm& a, const std::string& card, const std::string& testData) {
  if (a.beforeOpen) {
    const std::string uuid = card.empty() ? std::string("UUID") : card;
    const std::string head =
        "CARD GUARD REFUSED (R" + std::to_string(a.rule) + ") before the card was opened: ";
    if (a.rule == 0 && a.reinstall)
      return head +
             "reinstall emfdtd, then run again; the card guard's data file was not given to the helper.";
    if (a.rule == 0 && a.fixData && a.testDataFile)
      return head + "fix the TEST data file " +
             (testData.empty() ? std::string("(EMFDTD_CARD_GUARD_TEST_DATA)") : testData) +
             ", then run again; it failed the card guard's checks or is looser than the installed "
             "data/card_guard.json in a value (a TEST file may only tighten; the helper's line above names "
             "it).";
    if (a.rule == 0 && a.fixData)
      return head +
             "fix data/card_guard.json, then run again; a value in it failed the card guard's validation "
             "(the helper's line above names it).";
    if (a.rule == 0)
      return head + "add the card's model to data/card_guard.json (its board power and maximum temperature "
                    "from NVIDIA's spec page), then run again; the card guard has no data for it.";
    const std::string sw = a.pageHint ? "card_power_page" : "card_temp_control";
    const std::string what = a.pageHint
                                 ? " (the full guard: power and temperature)"
                                 : " (temperature only: the power page on this card's resident GSP needs "
                                   "bus_master_off_at_exit and is not yet proven on a card)";
    return head + "run scripts/tinygpu/setup.sh --card " + uuid + " --override " + sw + "=on" + what +
           ", then run again; its record has no power or temperature sensor switch. Only for a card with no "
           "sensors at all: --override guard_unwatched=on, the last resort.";
  }
  const std::string head = std::string(a.stop ? "CARD GUARD STOP" : "CARD GUARD WARNING") + " (R" +
                           std::to_string(a.rule) + "): " + what(a) +
                           (a.temperatureOnly ? " (temperature only, no power reading)" : "") + ". ";
  if (a.stop)
    return head + "The run stopped, but a stop does not remove power from the card: " + kCardGuardAdvice +
           ".";
  return head + "The run goes on; if this persists, " + kCardGuardAdvice + ".";
}

// See the header.
std::optional<std::size_t> stepsAtStop(const sim::DeviceStop& stop) {
  if (stop.setUp)
    return 0;
  return stop.steps;
}

namespace {

// The line for the stopped solve alone: cardGuardStateLine without the earlier work.
std::string stateLineAlone(const std::string& state, std::optional<std::size_t> steps,
                           const std::string& checkpointDir, bool checkpointDirGiven) {
  const std::string at = steps ? "card guard: the run stopped at step " + std::to_string(*steps)
                               : std::string("card guard: the run stopped after some steps");
  if (state == "written")
    return at + "; its state is saved in " + checkpointDir + " (--resume once the card is checked)";
  if (state == "kept")
    return "card guard: the run stopped before a quiet point; its saved state in " + checkpointDir +
           " is kept (--resume once the card is checked)";
  if (state.starts_with("failed: "))
    return at + "; checkpoint failed: " + state.substr(8) + " (nothing new was saved)";
  const std::string absent = checkpointDirGiven ? "" : " (no --checkpoint-dir)";
  if (!steps) // a STEP refused after its grace: steps ran, and nothing new was saved by this stop
    return at + ", with no new saved state" + absent;
  if (*steps == 0)
    return "card guard: the run stopped before its first step; no step ran, so nothing was saved" + absent;
  if (checkpointDirGiven) // e.g. the far-field run's first solve, which writes no checkpoint
    return at + ", with no saved state";
  return "card guard: the run stopped, with no saved state" + absent;
}

// "N earlier sweep point(s) finished and its/their results are kept"; "" for none.
std::string pointsKept(std::size_t n) {
  if (n == 0)
    return "";
  return std::to_string(n) + (n == 1 ? " earlier sweep point finished and its results are kept"
                                     : " earlier sweep points finished and their results are kept");
}

} // namespace

// See the header.
std::string cardGuardStateLine(const std::string& state, std::optional<std::size_t> steps,
                               const std::string& checkpointDir, bool checkpointDirGiven,
                               EarlierWork earlier) {
  // the stage is named only for a set-up refusal; a STEP stop before the first step finished just ran no step
  const std::string how = earlier.setUp ? "'s set-up was refused, so it ran no step"
                                        : " stopped before its first step finished, so it ran no step";
  if (steps && *steps == 0 && earlier.sweepPoints > 0)
    return "card guard: this sweep point" + how + "; " + pointsKept(earlier.sweepPoints);
  if (steps && *steps == 0 && earlier.firstSolve)
    return "card guard: the far field's second solve" + how +
           "; the first solve finished, but a far-field run saves its results only when both solves end";
  const std::string line = stateLineAlone(state, steps, checkpointDir, checkpointDirGiven);
  return earlier.sweepPoints > 0 ? line + "; " + pointsKept(earlier.sweepPoints) : line;
}
} // namespace app
