// Host (system) memory: this process's peak and the machine's RAM. The one platform file for it is
// host_memory.cpp; nothing else asks the operating system about memory.
#pragma once
#include <cstdint>
#include <string>

namespace app {

// This process's host memory peak, in bytes; 0 where the system does not say.
// peakBytes is what the system charges the process at its peak: the commit (private bytes) on Windows, the
// physical footprint on macOS (what Activity Monitor shows, compressed pages included), the resident peak on
// Linux. peakResidentBytes is the peak of what was in RAM (working set, resident set). On Windows a discrete
// GPU's buffers count in the commit but not in the working set (out/host-mem-20261213, measured on the PC).
struct HostMemory {
  std::uint64_t peakBytes = 0;
  std::uint64_t peakResidentBytes = 0;
};
// Reads this process's peak from the operating system (both counters 0 where it does not say).
HostMemory hostMemoryPeak();

// The run summary's line: "host memory: peak X GiB, Y GiB resident" (or that it is not known).
std::string hostMemoryLine(const HostMemory& m);

// The machine's RAM in bytes. availableBytes is what a new process can take without pushing others out:
// MemAvailable on Linux, total minus app, wired and compressed memory on macOS (free pages alone are near 0
// on a healthy Mac: the system keeps files cached), the available physical memory on Windows.
// commitAvailableBytes is Windows only (commit limit minus commit charge, the limit a failed large run hit
// there); 0 elsewhere.
struct HostRam {
  std::uint64_t totalBytes = 0, availableBytes = 0, commitAvailableBytes = 0;
};
// Reads the machine's RAM now (zeros where the system does not say).
HostRam hostRam();

// The available figure, in bytes: the available RAM, on Windows the smaller of it and the available commit; 0
// when the machine did not say. It moves with what other programs run, so it only ever warns: a refusal on it
// would pass or refuse the same command by chance on a shared machine (the coordinator's decision for the
// resource-safety change, 2026-12-28). Refusals compare with the total (HostRam::totalBytes), which is fixed.
double hostAvailableBytes(const HostRam& ram);

// What to do about a run that needs `needBytes` of host memory at its peak (app::hostBytesFor), plus about
// 0.5 GiB for the process itself (the CLI, a sweep's point and the window ask the same question).
struct HostMemoryVerdict {
  bool refuse = false; // do not start the run: `text` is the refusal
  std::string text;    // the refusal or the warning; empty when the run fits or the machine did not say
};
// Refused when the need is above the machine's total memory: fixed for a machine, so a command is refused on
// every attempt or on none (the estimate is within 0.12 GiB of measured peaks, out/host-mem-20261213). With
// `allowOverTotal` (host_memory_check = warn, a personal setting) that becomes a warning. A need above what
// is available now (hostAvailableBytes) is only a warning, naming both figures: that figure moves with other
// programs (docs/PLAN.md, the 2026-12-13 gate; the resource-safety change of 2026-12-28 added the refusal).
HostMemoryVerdict hostMemoryVerdict(double needBytes, const HostRam& ram, bool allowOverTotal);

} // namespace app
