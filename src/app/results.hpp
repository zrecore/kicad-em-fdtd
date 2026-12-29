// What a finished run leaves in its folder (<project>/em-fdtd/results/run-<time>/): the S11 as Touchstone,
// the settings actually used, a copy of the board snapshot, and a plain-text summary of every assumption.
#pragma once
#include <filesystem>
#include <optional>
#include <ostream>
#include <string>

#include "app/prepare.hpp"
#include "app/settings.hpp"
#include "board/snapshot.hpp"
#include "fdtd/sparam.hpp"

namespace app {

// `boardText` is the text of the snapshot the run was made of, kept since it was read: the file it came from
// is KiCad's latest export and may hold another board by the time a run ends. Every file is written whole or
// not at all, and s11.s1p appears last: a failure throws (app::WriteError naming the file) and leaves no
// s11.s1p, so the folder never looks like a finished run.
void writeResults(const std::filesystem::path& runDir, const std::string& boardText,
                  const board::Snapshot& snapshot, const Settings& settings, const Prepared& prepared,
                  const Estimate& estimate, const sim::RunResult& result, const std::string& backendName);

// The warning of a run that did not end by itself, or that saw nothing, for its summary and its window; empty
// if there is nothing to warn of.
std::string limitWarning(const sim::RunResult& result);
// The line of a run's summary that says how it ended: complete, with the level its signal was at, or the
// warning.
std::string endLine(const sim::RunResult& result);

// Writes the device's own summary lines (RunResult::deviceNotes, e.g. the TinyGPU card sensors' line), one
// per line, for both summary writers (writeResults and emfdtd's single-run summary), so neither can drop
// them.
void writeDeviceNotes(std::ostream& out, const sim::RunResult& result);
// A check of the S11 itself, after the run: a line when nothing in the model resonates in the sweep, empty
// otherwise. It fires when |S11| stays above -1 dB at every point (almost all power returns), or when the
// reactance never crosses zero and |S11| is deepest at an end of the sweep. Rule chosen by replaying 1715
// stored runs (out/validation/sanity-radiator-20261202): two runs of the example board with no antenna in the
// model (-0.09 dB, the chip antenna's interior was not in the board file) passed every other check. Open and
// shorted controls and line tests fire by design, so it is worded as a check, and it never changes `complete`
// or the exit status.
std::string resonanceCheck(const fdtd::SParam1& s);
// Whether a saved run was complete, from its summary: nothing if that does not say (builds before 2026-11-30
// wrote no such line, and their runs ended too early without knowing it).
std::optional<bool> savedComplete(const std::filesystem::path& runDir);
// The same of a saved run, from its summary.
std::string savedWarning(const std::filesystem::path& runDir);

// Writes a file whole (binary, temporary name then rename: app::writeFileAtomic) or throws app::WriteError: a
// board.json that is cut off must not look like a run's board.
void writeText(const std::filesystem::path& file, const std::string& text);
// The text of a run's s11.s1p (fdtd::writeTouchstone), with the comment line naming the board and profile.
std::string touchstoneText(const fdtd::SParam1& s, const std::string& boardName, const std::string& profile);

// Opens a folder in the system file manager (best effort; returns false if the command failed).
bool openFolder(const std::filesystem::path& dir);

} // namespace app
