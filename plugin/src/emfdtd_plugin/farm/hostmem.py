"""This machine's RAM as a farm worker reports it: total and available bytes, from the standard library only
(the plugin runs on KiCad's Python 3.9, no psutil). The one place the farm asks the operating system about
memory; the solver has its own in src/app/host_memory.cpp, with the same rules:
- Windows: the smaller of the available physical memory and the available commit (a large GPU job there once
  failed on the commit limit with RAM to spare: out/host-mem-20261213);
- macOS: total minus app (anonymous, not purgeable), wired and compressed memory, as Activity Monitor counts
  it
  (free pages alone are near zero on a healthy Mac);
- Linux: MemAvailable.

The memory pressure level (pressure(); "normal", "warn", "critical", or None where the system gives none) is
the system's own judgment, not a threshold of ours: macOS kern.memorystatus_vm_pressure_level (1, 2, 4: the
levels the libdispatch memory-pressure source reports, memguard.py), Windows the low-memory resource
notification (low is "critical"; Windows has no warn), Linux none yet (PSI is the candidate). The farm's rule
on it is in docs/farm.md "Memory pressure" (the user's decision, 2026-12-22).
"""

import os
import re
import subprocess
import sys

PRESSURE_LEVELS = ("normal", "warn", "critical")
DARWIN_LEVELS = {
    1: "normal",
    2: "warn",
    4: "critical",
}  # kern.memorystatus_vm_pressure_level, dispatch's data
_win_low = []  # the Windows low-memory notification handle, made once


def available():
    """{"total_bytes": int, "available_bytes": int, "pressure": str} (pressure only where the system has a
    level), or {} when this system did not say. The test aid EMFDTD_TEST_HOST_RAM="TOTAL,AVAILABLE" (bytes,
    the solver's own aid of that name) stands in for the system's figures, so the farm's scenarios do not
    depend on how busy the machine that runs them is (a solve without an estimate is placed by RAM since
    2026-12-29)."""
    fake = os.environ.get("EMFDTD_TEST_HOST_RAM")
    if fake:
        try:
            total, avail = (int(x) for x in fake.split(","))
        except ValueError:
            return {}
        out = {"total_bytes": total, "available_bytes": avail}
        level = pressure()
        return {**out, "pressure": level} if level else out
    try:
        if sys.platform == "win32":
            out = _windows()
        elif sys.platform == "darwin":
            out = _macos()
        else:
            out = _linux()
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    level = pressure()
    if out and level:
        out["pressure"] = level
    return out


def pressure():
    """The system's memory pressure now: "normal", "warn" or "critical", or None where it gives no level.
    EMFDTD_MEMORY_PRESSURE set to one of the three replaces the system's reading (the tests pin it to normal,
    so a busy machine does not change their outcome; it also tries the farm's rule by hand)."""
    forced = os.environ.get("EMFDTD_MEMORY_PRESSURE")
    if forced in PRESSURE_LEVELS:
        return forced
    try:
        if sys.platform == "darwin":
            return _darwin_pressure()
        if sys.platform == "win32":
            return _windows_pressure()
    except (OSError, AttributeError, ValueError):
        return None
    return None


def _darwin_pressure():
    """kern.memorystatus_vm_pressure_level through sysctlbyname (no subprocess: memguard reads it on each
    event)."""
    import ctypes

    libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    value, size = ctypes.c_int(0), ctypes.c_size_t(ctypes.sizeof(ctypes.c_int))
    rc = libc.sysctlbyname(
        b"kern.memorystatus_vm_pressure_level",
        ctypes.byref(value),
        ctypes.byref(size),
        None,
        ctypes.c_size_t(0),
    )
    return DARWIN_LEVELS.get(value.value) if rc == 0 else None


def windows_low_memory_handle():
    """The handle of Windows' low-memory resource notification (CreateMemoryResourceNotification), made once;
    signaled while the system is low on memory. Raises OSError when it cannot be made."""
    import ctypes

    if not _win_low:
        k32 = ctypes.windll.kernel32
        k32.CreateMemoryResourceNotification.restype = ctypes.c_void_p
        handle = k32.CreateMemoryResourceNotification(0)  # 0: LowMemoryResourceNotification
        if not handle:
            raise OSError("CreateMemoryResourceNotification failed")
        _win_low.append(handle)
    return _win_low[0]


def _windows_pressure():
    """ "critical" while Windows signals low memory, else "normal" (QueryMemoryResourceNotification)."""
    import ctypes
    from ctypes import wintypes

    low = wintypes.BOOL(False)
    k32 = ctypes.windll.kernel32
    k32.QueryMemoryResourceNotification.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL)]
    if not k32.QueryMemoryResourceNotification(windows_low_memory_handle(), ctypes.byref(low)):
        return None
    return "critical" if low.value else "normal"


def _windows():
    """GlobalMemoryStatusEx through ctypes."""
    import ctypes
    from ctypes import wintypes

    class MemoryStatusEx(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    s = MemoryStatusEx()
    s.dwLength = ctypes.sizeof(MemoryStatusEx)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s)):
        return {}
    # ullAvailPageFile is the commit limit minus the commit charge, despite its name
    return {
        "total_bytes": int(s.ullTotalPhys),
        "available_bytes": int(min(s.ullAvailPhys, s.ullAvailPageFile)),
    }


def parse_vm_stat(text, total):
    """Available bytes from `vm_stat` output and the total RAM (hw.memsize); raises ValueError if a line is
    missing."""
    page = int(re.search(r"page size of (\d+) bytes", text).group(1))

    def pages(label):
        m = re.search(r"^" + re.escape(label) + r":\s+(\d+)\.", text, re.M)
        if not m:
            raise ValueError("vm_stat has no line " + label)
        return int(m.group(1))

    app = max(pages("Anonymous pages") - pages("Pages purgeable"), 0)
    used = (app + pages("Pages wired down") + pages("Pages occupied by compressor")) * page
    return max(total - used, 0)


def _macos():
    """sysctl hw.memsize and vm_stat (both in every macOS)."""
    total = int(
        subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=5).stdout
    )
    text = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=5).stdout
    return {"total_bytes": total, "available_bytes": parse_vm_stat(text, total)}


def _linux():
    """/proc/meminfo."""
    info = {}
    with open("/proc/meminfo") as f:
        for line in f:
            key, _, rest = line.partition(":")
            info[key] = int(rest.split()[0]) * 1024
    return {"total_bytes": info["MemTotal"], "available_bytes": info["MemAvailable"]}
