// The exit statuses of a headless run that a caller (a farm worker, a script) may act on, beyond 0 (done), 1
// (any other failure) and 2 (a bad command line). Each is raised only where its outcome is decided, never
// inferred from a message's words (docs/lessons.md 63). `emfdtd --build-info` names them on its second line
// (exitsLine), so a farm worker can tell a solver that raises them from an older one (section 2 of
// out/resource-audit-20261228/pr-c/DISK-GATING-DESIGN.md). The numbers are sysexits.h's.
#pragma once
#include <string>
#include <string_view>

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
// A run the card guard stopped (an eGPU's power or temperature out of bounds, or its readings stale or
// missing; docs/tinygpu.md, "Card guard"), with the marker line "emfdtd card-guard: rule=R<n> [watts_x10=N]
// [degc_x10=N]" on stderr and, with --checkpoint-dir, a checkpoint written first. EX_NOPERM: the guard does
// not permit the run to go on on that card; no sysexits value means "the hardware is unsafe", and 69
// (EX_UNAVAILABLE) is kept for the planned "device unavailable" status. The card may still be powered: the
// person must switch the enclosure off (app::kCardGuardAdvice).
inline constexpr int kExitCardGuard = 77;

// The second line of `emfdtd --build-info`: "exits=" and the statuses above, ascending, comma-separated.
inline std::string exitsLine() {
  return "exits=" + std::to_string(kExitResumeRefused) + "," + std::to_string(kExitDiskRefused) + "," +
         std::to_string(kExitPaused) + "," + std::to_string(kExitCardGuard);
}

// The third line of `emfdtd --build-info`: the stderr lines this build prints around a run's use of a TinyGPU
// card (fdtd_tg::kCardOpenLine and kCardClosedLine, src/fdtd_tg/helper_process.hpp), as
// "card_lines=open,closed". A farm worker judges a lost eGPU by those lines only for a solver that names
// both; a solver without the line is judged the older way, and one that names only "open" is refused eGPU
// work (docs/farm.md, "An eGPU lost while open"). Additive: a reader of the first two lines is unaffected.
inline constexpr std::string_view cardLinesLine() {
  return "card_lines=open,closed";
}

} // namespace app
