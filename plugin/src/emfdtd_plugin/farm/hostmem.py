"""This machine's RAM as a farm worker reports it: total and available bytes, from the standard library only
(the plugin runs on KiCad's Python 3.9, no psutil). The one place the farm asks the operating system about
memory; the solver has its own in src/app/host_memory.cpp, with the same rules:
- Windows: the smaller of the available physical memory and the available commit (a large GPU job there once
  failed on the commit limit with RAM to spare: out/host-mem-20261213);
- macOS: total minus app (anonymous, not purgeable), wired and compressed memory, as Activity Monitor counts
  it
  (free pages alone are near zero on a healthy Mac);
- Linux: MemAvailable.
"""

import re
import subprocess
import sys


def available():
    """{"total_bytes": int, "available_bytes": int}, or {} when this system did not say."""
    try:
        if sys.platform == "win32":
            return _windows()
        if sys.platform == "darwin":
            return _macos()
        return _linux()
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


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
