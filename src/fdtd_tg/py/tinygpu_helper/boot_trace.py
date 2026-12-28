"""Synced trace lines inside tinygrad 0.14.0's boot, so a card lost mid-boot is dated to a stage (trace.py).

Why: on the Intel Mac the card appeared to leave the bus soon after the GSP started. The trace's open_begin
and open_done lines bracket the whole boot (5 s or more), so where in it the card went could only be guessed
from timing. These hooks put a synced line at the stage boundaries that matter. Each sync costs 10 to 60 ms on
that Mac and shifts the timing of the stage under study (mbp-intel review, 2026-12-27), so there are only four
lines inside the boot, and everything else rides on them:
- pci_reset_done: after tinygrad's PCI reset returns (system.py RemotePCIDevice.reset, called from
  nvdev.py:108 only on a card whose WPR2 is up);
- booter_begin, immediately before the booter, carrying every host buffer allocated so far ("buffers": size,
  the bus address ranges of its 4 KiB pages as tinygrad returns them, read from the table TinyGPU puts at the
  head of the mapping, and tinygrad's call site); booter_done right after it. The booter is NV_FLCN.execute_hs
  on the SEC2 (ip.py:203-207), the second of NV_FLCN.init_hw's two HS ucode runs (the first, ip.py:190, is
  FWSEC-FRTS on the GSP falcon and gets no line);
- gsp_status_queue_up: when NVRpcQueue.__init__ of the status queue (the one built with a completion view,
  ip.py:511) returns, i.e. the GSP has initialized it (ip.py:22).
Buffers allocated later in the open ride on open_done or open_failed (devices.traced_boot); after the open
they are only counted (trace.py writes the count at exit). The methods are replaced on tinygrad's own
classes in this process only, so the overrides' subclasses, which call super(), go through them.

Installed only while the trace is on and only on tinygrad 0.14.0's files (otherwise a boot_hooks_skipped line
says why).
"""

import os
import sys

from . import overrides as O
from . import trace as T

# Frames that are plumbing, not tinygrad's call site: tinygrad's system.py and nvdev's boot allocator, and our
# own wrappers.
_PLUMBING_FILES = ("system.py", "access_guard.py", "boot_trace.py")
_PLUMBING_FUNCS = ("_alloc_boot_mem",)
_PENDING = []  # the open's host buffers not yet written (they ride on the next stage line)


def page_ranges(pages, page=0x1000):
    """[[start, end), ...] (hex strings) of the contiguous runs in a list of page addresses."""
    out = []
    for addr in pages:
        addr = int(addr)
        if out and out[-1][1] == addr:
            out[-1][1] = addr + page
        else:
            out.append([addr, addr + page])
    return [[f"{a:#x}", f"{b:#x}"] for a, b in out]


def call_site(depth=2):
    """`function file:line` of the first frame above `depth` that is not plumbing (_PLUMBING_FILES or
    _PLUMBING_FUNCS), or "?"."""
    frame = sys._getframe(depth)
    while frame is not None:
        code = frame.f_code
        name = getattr(code, "co_qualname", code.co_name)
        base = os.path.basename(code.co_filename)
        if base not in _PLUMBING_FILES and code.co_name not in _PLUMBING_FUNCS:
            return f"{name} {base}:{frame.f_lineno}"
        frame = frame.f_back
    return "?"


def take_buffers():
    """The open's host buffers recorded since the last call (and forgets them)."""
    out = list(_PENDING)
    del _PENDING[:]
    return out


def _wrap(cls, name, make):
    """Replaces method `name` of `cls` (its own, from cls.__dict__) with make(original), once."""
    fn = cls.__dict__.get(name)
    if fn is None or getattr(fn, "emfdtd_trace", False):
        return
    new = make(fn)
    new.emfdtd_trace = True
    new.__name__ = name
    setattr(cls, name, new)


def _reset(fn):
    """RemotePCIDevice.reset, then pci_reset_done."""

    def method(self, *args, **kwargs):
        """tinygrad's card reset, then a synced line."""
        out = fn(self, *args, **kwargs)
        T.phase("pci_reset_done")
        return out

    return method


def _execute_hs(fn):
    """NV_FLCN.execute_hs: on the SEC2 (the booter) between booter_begin, carrying the buffers so far, and
    booter_done; on the GSP falcon (FWSEC-FRTS) untraced."""

    def method(self, base, *args, **kwargs):
        """tinygrad's HS ucode run; the booter between two synced lines."""
        if base != getattr(self, "sec2", None):
            return fn(self, base, *args, **kwargs)
        T.phase("booter_begin", buffers=take_buffers())
        out = fn(self, base, *args, **kwargs)
        T.phase("booter_done")
        return out

    return method


def _queue_init(fn):
    """NVRpcQueue.__init__: gsp_status_queue_up once the status queue (the one with a completion view) is up;
    the command queue passes untraced."""

    def method(self, gsp, view, completion_q_view=None):
        """tinygrad's queue setup; a synced line when the status queue is up."""
        fn(self, gsp, view, completion_q_view)
        if completion_q_view is not None:
            T.phase("gsp_status_queue_up")

    return method


def _alloc(fn):
    """alloc_sysmem: during the open, the buffer recorded in memory (size, page ranges, call site), written
    with the next stage line; after the open, counted."""

    def method(self, size, *args, **kwargs):
        """tinygrad's host-memory mapping, recorded (no line of its own)."""
        view, pages = fn(self, size, *args, **kwargs)
        if T.in_boot_window():
            _PENDING.append({"size": int(size), "ranges": page_ranges(pages), "site": call_site()})
        else:
            T.count_late_alloc()
        return view, pages

    return method


def install(ip=None, system=None, files_ok=None):
    """Puts the stage hooks on tinygrad's classes (module docstring) when a trace is open; returns whether it
    did. Nothing when no trace is open; a boot_hooks_skipped line (and nothing replaced) when tinygrad's files
    are not 0.14.0's or its modules cannot be imported. `ip`, `system` default to tinygrad's; `files_ok` to
    overrides.check_files() == [] (tests pass their own)."""
    if not T.active():
        return False
    bad = O.check_files() if files_ok is None else ([] if files_ok else [("tinygrad", "0.14.0", "other")])
    if bad:
        files = ", ".join(f for f, _w, _g in bad)
        T.phase("boot_hooks_skipped", why=f"tinygrad's files are not 0.14.0's: {files}")
        return False
    try:
        if ip is None:
            from tinygrad.runtime.support.nv import ip
        if system is None:
            from tinygrad.runtime.support import system
    except ImportError as e:
        T.phase("boot_hooks_skipped", why=f"{type(e).__name__}: {e}")
        return False
    _wrap(system.RemotePCIDevice, "reset", _reset)
    for cls in (system.RemotePCIDevice, getattr(system, "APLRemotePCIDevice", None)):
        if cls is not None:
            _wrap(cls, "alloc_sysmem", _alloc)
    _wrap(ip.NV_FLCN, "execute_hs", _execute_hs)
    _wrap(ip.NVRpcQueue, "__init__", _queue_init)
    return True
