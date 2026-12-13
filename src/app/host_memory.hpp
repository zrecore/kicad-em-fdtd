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

// A warning when a run that needs `needBytes` of host memory at its peak (app::hostBytesFor), plus about 0.5
// GiB for the process itself, is more than the machine has available now (on Windows the smaller of the
// available RAM and the available commit); empty when it fits or the machine did not say. A warning and not a
// refusal: the free figure moves with other programs, and the need is an estimate (docs/PLAN.md, the
// 2026-12-13 gate).
std::string hostMemoryWarning(double needBytes, const HostRam& ram);

} // namespace app
