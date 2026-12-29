// Where files live. Per project (the folder holding the .kicad_pro): <project>/em-fdtd/ with settings.json
// (this board's saved settings), selection.json (component choices), antenna_rules.json (the project's own
// antenna rules, optional) and results/run-<time>/ for each run. Per user: saved radio profiles in the user's
// configuration directory. Nothing is written inside the KiCAD design files, and never under *-backups
// folders.
#pragma once
#include <cstdint>
#include <filesystem>
#include <string>

namespace app {

std::filesystem::path userConfigDir(); // created on demand by the caller

struct ProjectPaths {
  explicit ProjectPaths(
      const std::filesystem::path& projectDir); // throws SettingsError if it is not a directory
  std::filesystem::path root, settingsFile, selectionFile, resultsRoot, antennaRulesFile;
  // Creates results/run-<stamp>, or run-<stamp>-2, -3, ... if that name exists, and returns it: a folder no
  // other run (in this or another process) was given. Throws std::filesystem::filesystem_error if it cannot.
  std::filesystem::path newRunDir(const std::string& stamp) const;
};

std::string timestamp(); // local time, "YYYYMMDD-HHMMSS"

// The largest text file read whole (a snapshot, a run's board.json and run.json, settings, preferences): 1
// GiB, ten times the largest snapshot made in this project (a 103 MB stress board of 102400 shapes,
// out/validation/bbox-20261129-223612), so a wrong or hostile path to a huge file is refused before it is
// read into memory (out/resource-audit-20261228/REPORT.md, 1.7).
inline constexpr std::uintmax_t kMaxTextFileBytes = std::uintmax_t{1024} * 1024 * 1024;
// The whole file as text. Throws std::runtime_error naming the file when it cannot be opened, is not a
// regular file (a FIFO or a device has no size to check), or is larger than `maxBytes` (checked by its size
// before reading, and again while reading).
std::string readTextFile(const std::filesystem::path& file, std::uintmax_t maxBytes = kMaxTextFileBytes);
// The same in binary mode (a port record): the bytes as they are on every system.
std::string readBinaryFile(const std::filesystem::path& file, std::uintmax_t maxBytes = kMaxTextFileBytes);

} // namespace app
