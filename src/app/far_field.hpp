// Which frequencies the far field is recorded at (docs/far-field.md). One resolver for the dry run, the
// command line and the window, and the one finder of |S11| dips; pure, so every rule is a scenario in
// tests/cpu/far_field_test.cpp.
#pragma once
#include <array>
#include <string>
#include <vector>

#include "fdtd/sparam.hpp"

namespace app {

// What the settings ask for. The default is what a plan built by hand gets (the tests); the settings' own
// default is "channels".
struct FarFieldRequest {
  std::string mode = "even"; // channels, list, even, resonance or record
  std::vector<double> listHz, channelsHz;
  std::size_t points = 5; // even
  double maxBytes = 2e9;  // record
  // The frequencies are known only after a solve, so a run in these modes is laid out without them.
  bool needsS11() const { return mode == "resonance" || mode == "record"; } // known only after a solve
};

// What chooseFarField decided.
struct FarFieldChoice {
  std::vector<double> hz;         // ascending, no duplicates
  std::vector<std::string> notes; // what was dropped or replaced, for the dry run and the summary
};

// As many as the field animation keeps at most (setting animation_frequencies): a list longer than that is a
// gain sweep, which is better made from a recording.
constexpr std::size_t kMaxFarFieldPoints = 41;

// "2.402, 2.44" (GHz) to Hz. Empty text is an empty list. Throws SettingsError naming the bad entry.
std::vector<double> parseGhzList(const std::string& text);

// Local minima of |S11| at or below `thresholdDb`, the deepest `most` of them in ascending frequency; the
// global minimum when no point is that low. A minimum at an end of the sweep counts only as the global one.
std::vector<double> s11Dips(const fdtd::SParam1& s, double thresholdDb = -3, std::size_t most = 3);

// The frequencies for `req`. A frequency of the user's own list outside `excitationHz` throws SettingsError
// with the range; a channel outside `sweepHz` is dropped with a note. Modes that need the S11 throw
// SettingsError when `s11` is null or empty.
FarFieldChoice chooseFarField(const FarFieldRequest& req, const std::array<double, 2>& bandHz,
                              const std::array<double, 2>& sweepHz, const std::array<double, 2>& excitationHz,
                              const fdtd::SParam1* s11 = nullptr);

// Throws SettingsError if the request cannot work whatever the solve finds (an empty or out-of-band list, an
// unknown mode): prepare() calls it, so the preview screen and the dry run say so before any solve.
void checkFarField(const FarFieldRequest& req, const std::array<double, 2>& bandHz,
                   const std::array<double, 2>& sweepHz, const std::array<double, 2>& excitationHz);

// A warning when the |S11| minimum is not within half its -10 dB bandwidth (at least 1 %) of a recorded
// frequency, naming both; empty when it is, or when there is nothing to compare.
std::string farFieldWarning(const std::vector<double>& recordedHz, const fdtd::SParam1& s11);

} // namespace app
