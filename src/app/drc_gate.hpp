// The gate on KiCad's own checks before a run (docs/PLAN.md 2b, docs/sanity-checks.md). The plugin runs
// kicad-cli on a copy of the board and writes <project>/em-fdtd/drc/KEY.json, one per state of its files
// (plugin/src/emfdtd_plugin/drc.py);
// this decides what stops a run ("simulate anyway" goes on) and what is only a line. By a finding's type, net
// and place: never by KiCad's severity, which the user may set, nor by its text, which is translated.
#pragma once
#include <cstdint>
#include <filesystem>
#include <functional>
#include <optional>
#include <string>
#include <vector>

#include "board/snapshot.hpp"
#include "board/voxelize.hpp"

namespace app::drc {

// None: the snapshot asked for no check (a script, a Gerber import, an older plugin).
enum class State : std::uint8_t { None, Running, Done, Failed };

// One finding of KiCad's: places in metres (one per item it names), the measured gap in mm if it tells one
// (under zero: the copper overlaps).
struct Finding {
  std::string type;
  std::vector<std::string> nets; // empty: not known
  std::vector<board::Point> places;
  std::optional<double> gapMm;
  bool excluded = false; // by the user, in KiCad
};

// Where a refill changes a zone's copper on one layer: by `mm2` of the `ofMm2` the open board has.
struct ZoneChange {
  std::string name, layer;
  double mm2 = 0, ofMm2 = 0;
};

// A check's result as the plugin wrote it; `problem` says why a Failed one did not run.
struct Report {
  State state = State::None;
  std::string problem;
  std::vector<Finding> findings;
  std::vector<std::string> off; // checks the project switches off: they never ran
  bool offKnown = true;         // KiCad said which
  bool schematic = true;        // there was one to compare with
  // Zones that hold copper in the open board and none in the saved file, filled on the copy before the check
  // (drc.py check), and zones that fill reached that hold no copper in the open board either: their missing
  // connections were hidden by the fill, so they stop a run.
  std::vector<board::UnfilledZone> refilled, unjudged;
  // Whether the board judged was the open one as KiCad handed it over (since 2026-12-11), and if not why
  // (empty: an older result, or an older plugin). The open board is compared with a refill of it: `stale` are
  // the zones and layers whose copper the refill changes by 1 mm2 or more (drc.py STALE_MM2), the biggest
  // first, and `staleProblem` says why that is not known.
  bool openBoard = false;
  std::string openProblem, staleProblem;
  std::vector<ZoneChange> stale;
};

// What to do with a report: `stops` need the user's word before a run, `lines` go into the run's notes.
struct Verdict {
  std::vector<std::string> stops, lines;
};

// How long a check may take before it is given up, seconds: the plugin's own limit (drc.py TIMEOUT_S). And
// how long its worker may take to say that it runs (it does so first of all).
inline constexpr double kGiveUpSeconds = 600, kStartSeconds = 30;

// Whether a process runs on this machine. Always true on Windows (not looked at there yet).
bool processAlive(long pid);

// The result in `folder` for the snapshot that asked for the check `key`; `now` is seconds since the epoch. A
// missing, foreign or unreadable file is Failed with the reason, never an exception: a broken check must not
// stop a run.
Report readReport(const std::filesystem::path& folder, const std::string& key, double now,
                  const std::function<bool(long)>& alive = processAlive);

// Stops: a missing connection on a net of a port (either terminal; or on an unknown net, or on any net if a
// terminal's is not known), a zone without fill, a zone the copy's fill reached that holds no copper in the
// open board, an open outline.
Verdict judge(const Report& report, const board::Snapshot& s, const board::Selection& sel);

// The dialog's lines: at most six, then "and N more".
std::vector<std::string> dialogLines(const std::vector<std::string>& stops);

// What "simulate anyway" holds for: this state of the board, these stops, these nets of the port.
std::string overrideToken(const board::Snapshot& s, const Verdict& verdict);

// The line of the run summary when the user simulates anyway.
std::string overrideLine(const std::vector<std::string>& stops);

// The gate's lines for a run's notes. `overridden`: the user has said "simulate anyway" to these stops.
// `skipped`: the user did not wait for a check that is still under way; a stop that was known without it (a
// zone without fill) is then in the notes as it is, since nobody was asked about it.
std::vector<std::string> notes(const Report& report, const Verdict& verdict, bool overridden, bool skipped);

} // namespace app::drc
