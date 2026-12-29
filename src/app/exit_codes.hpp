// The exit statuses of a headless run that a caller (a farm worker, a script) may act on, beyond 0 (done), 1
// (any other failure) and 2 (a bad command line). Each is raised only where its outcome is decided, never
// inferred from a message's words (docs/lessons.md 63). `emfdtd --build-info` names them on its second line
// (exitsLine), so a farm worker can tell a solver that raises them from an older one (section 2 of
// out/resource-audit-20261228/pr-c/DISK-GATING-DESIGN.md). The numbers are sysexits.h's.
#pragma once
#include <string>

namespace app {

// A --resume whose checkpoint cannot be used (EX_DATAERR), with the line "emfdtd: checkpoint refused: ...": a
// farm starts the job again from step 0 (docs/checkpoint.md).
inline constexpr int kExitResumeRefused = 65;
// Not enough free disk space for the run (EX_CANTCREAT), refused before its solver is built
// (app::DiskRefusal), with one "emfdtd disk-refused: need_bytes=N free_bytes=M" line per volume short of room
// on stderr: a farm can hold the job, and its checkpoint, until the disk has room (docs/cli-json.md, "disk").
inline constexpr int kExitDiskRefused = 73;
// A run paused by DIR/stop or SIGTERM after writing its checkpoint (EX_TEMPFAIL): not an error; it continues
// with --resume (docs/checkpoint.md).
inline constexpr int kExitPaused = 75;

// The second line of `emfdtd --build-info`: "exits=" and the statuses above, ascending, comma-separated.
inline std::string exitsLine() {
  return "exits=" + std::to_string(kExitResumeRefused) + "," + std::to_string(kExitDiskRefused) + "," +
         std::to_string(kExitPaused);
}

} // namespace app
