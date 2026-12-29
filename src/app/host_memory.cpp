#include "app/host_memory.hpp"

#include <algorithm>
#include <cstdio>

#if defined(_WIN32)
#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
// windows.h first: psapi.h needs its types
#include <psapi.h>
#elif defined(__APPLE__)
#include <mach/mach.h>
#include <sys/resource.h>
#include <sys/sysctl.h>
#else
#include <fstream>
#include <sstream>
#endif

namespace app {

#if !defined(_WIN32) && !defined(__APPLE__)
namespace {
// The value in kB of `key` in a /proc file of "Key:   1234 kB" lines, in bytes; 0 if absent.
std::uint64_t procKb(const char* path, const std::string& key) {
  std::ifstream in(path);
  std::string line;
  while (std::getline(in, line))
    if (line.rfind(key + ":", 0) == 0) {
      std::istringstream s(line.substr(key.size() + 1));
      std::uint64_t kb = 0;
      s >> kb;
      return kb * 1024;
    }
  return 0;
}
} // namespace
#endif

// One branch per system: Windows GetProcessMemoryInfo, macOS task_info and getrusage, Linux /proc.
HostMemory hostMemoryPeak() {
  HostMemory m;
#if defined(_WIN32)
  PROCESS_MEMORY_COUNTERS c{};
  c.cb = sizeof(c);
  // K32GetProcessMemoryInfo lives in kernel32 (Windows 7 and later), so no psapi.lib is needed
  if (K32GetProcessMemoryInfo(GetCurrentProcess(), &c, sizeof(c))) {
    m.peakBytes = c.PeakPagefileUsage; // peak commit charge (private bytes)
    m.peakResidentBytes = c.PeakWorkingSetSize;
  }
#elif defined(__APPLE__)
  task_vm_info_data_t info{};
  mach_msg_type_number_t count = TASK_VM_INFO_COUNT;
  if (task_info(mach_task_self(), TASK_VM_INFO, reinterpret_cast<task_info_t>(&info), &count) == KERN_SUCCESS)
    m.peakBytes = info.ledger_phys_footprint_peak;
  rusage u{};
  if (getrusage(RUSAGE_SELF, &u) == 0)
    m.peakResidentBytes = static_cast<std::uint64_t>(u.ru_maxrss); // bytes on macOS (kB on Linux)
#else
  m.peakResidentBytes = procKb("/proc/self/status", "VmHWM");
  m.peakBytes = m.peakResidentBytes; // Linux has no per-process commit peak; the resident peak stands in
#endif
  return m;
}

std::string hostMemoryLine(const HostMemory& m) {
  if (m.peakBytes == 0 && m.peakResidentBytes == 0)
    return "host memory: peak not known on this system";
  constexpr double kGiB = 1024.0 * 1024.0 * 1024.0;
  char buf[96];
  std::snprintf(buf, sizeof buf, "host memory: peak %.2f GiB, %.2f GiB resident",
                static_cast<double>(m.peakBytes) / kGiB, static_cast<double>(m.peakResidentBytes) / kGiB);
  return buf;
}

double hostAvailableBytes(const HostRam& ram) {
  auto available = static_cast<double>(ram.availableBytes);
  if (ram.commitAvailableBytes)
    available = std::min(available, static_cast<double>(ram.commitAvailableBytes));
  return available;
}

HostMemoryVerdict hostMemoryVerdict(double needBytes, const HostRam& ram, bool allowOverTotal) {
  constexpr double kGiB = 1024.0 * 1024.0 * 1024.0;
  const double need = needBytes + 0.5 * kGiB; // the process's own base: about 0.4 GB measured on the Mac
  const auto total = static_cast<double>(ram.totalBytes);
  const double available = hostAvailableBytes(ram);
  char buf[480];
  if (total > 0 && need > total) {
    std::snprintf(
        buf, sizeof buf,
        // "too large for this computer", not "refused": a dry run prints it and the window shows it while Run
        // may go to the farm, where nothing here is refused
        "%s: this run needs about %.1f GiB of host memory at its peak and this computer has %.1f GiB "
        "in all; %s A coarser mesh or a smaller region needs less.",
        allowOverTotal ? "warning" : "too large for this computer", need / kGiB, total / kGiB,
        allowOverTotal ? "it runs because host_memory_check is warn, and will swap heavily or fail."
                       : "it is not started here: it would swap heavily or fail. (The setting "
                         "host_memory_check = warn starts it anyway.)");
    return {!allowOverTotal, buf};
  }
  if (available > 0 && need > available) {
    std::snprintf(buf, sizeof buf,
                  "warning: this run needs about %.1f GiB of host memory at its peak and about %.1f GiB is "
                  "available now; it may fail or make the computer swap. A coarser mesh or a smaller region "
                  "needs less.",
                  need / kGiB, available / kGiB);
    return {false, buf};
  }
  return {};
}

// One branch per system: Windows GlobalMemoryStatusEx, macOS sysctl and host_statistics64, Linux
// /proc/meminfo.
HostRam hostRam() {
  HostRam r;
#if defined(_WIN32)
  MEMORYSTATUSEX s{};
  s.dwLength = sizeof(s);
  if (GlobalMemoryStatusEx(&s)) {
    r.totalBytes = s.ullTotalPhys;
    r.availableBytes = s.ullAvailPhys;
    r.commitAvailableBytes = s.ullAvailPageFile; // commit limit minus commit charge, despite the name
  }
#elif defined(__APPLE__)
  std::uint64_t total = 0;
  std::size_t len = sizeof(total);
  if (sysctlbyname("hw.memsize", &total, &len, nullptr, 0) == 0)
    r.totalBytes = total;
  vm_statistics64_data_t vm{};
  mach_msg_type_number_t count = HOST_VM_INFO64_COUNT;
  vm_size_t page = 0;
  if (host_page_size(mach_host_self(), &page) == KERN_SUCCESS &&
      host_statistics64(mach_host_self(), HOST_VM_INFO64, reinterpret_cast<host_info64_t>(&vm), &count) ==
          KERN_SUCCESS) {
    // used = app memory (anonymous pages that cannot be purged) + wired + compressed, as Activity Monitor
    // counts it
    const std::uint64_t app =
        vm.internal_page_count > vm.purgeable_count ? vm.internal_page_count - vm.purgeable_count : 0;
    const std::uint64_t used = (app + vm.wire_count + vm.compressor_page_count) * page;
    r.availableBytes = used < r.totalBytes ? r.totalBytes - used : 0;
  }
#else
  r.totalBytes = procKb("/proc/meminfo", "MemTotal");
  r.availableBytes = procKb("/proc/meminfo", "MemAvailable");
#endif
  return r;
}

} // namespace app
