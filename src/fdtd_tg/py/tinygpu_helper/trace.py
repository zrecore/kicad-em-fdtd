"""An opt-in synced trace of the helper's phases, for finding where a host froze (EMFDTD_TINYGPU_TRACE=FILE).

Why: on the Intel Mac a GSP start froze the whole machine, and a frozen Mac keeps no log: the helper's stderr
goes with it. With the variable set, the helper appends one JSON line per phase to FILE and makes each one
durable before going on, so the last line on disk after the reboot names the last phase reached. On macOS
fsync() only hands the data to the drive, which may still hold it in its cache when the power goes; fcntl
F_FULLFSYNC asks the drive to write it out (Apple's fsync(2) and fcntl(2) man pages), so that is used, with
os.fsync where the system has no F_FULLFSYNC.

What: the phases, each with "ms" (monotonic milliseconds since the trace started), "pid" and, with
guard_card_access on, the guard's counters under "guard": start; driver_instances (the TinyGPU driver's
running processes and registered IOUserServer objects, or "unknown": devices.trace_driver_instances);
open_begin (immediately before the card open)
and open_done or open_failed; each boot override applied (sysmem_flush_page, pcie_link_pin with old and new
values, refuse_warm_open, flush_cleared, and the refusals); quiesce_done; first_submit (immediately before the
first kernel submission), first_launch and first_result; quit, eof or device_error; unload_begin (immediately
before tinygrad's GSP unload) and unload_done or unload_failed (the guard's counters then include the unload's
requests); guard_stats and exit (atexit, after tinygrad's own teardown, which registers later and so runs
first). A freeze therefore falls between two synced lines. Phase lines only, never one per request: each costs
one write and one sync.

A trace that cannot be opened or written is said once on stderr and then ignored: it must never stop a run.
"""

import atexit
import contextlib
import datetime
import fcntl
import json
import os
import sys
import time

from . import access_guard

ENV = "EMFDTD_TINYGPU_TRACE"
_ACTIVE = None  # the open trace of this process, or None
# Between open_begin and open_done (or open_failed): boot_trace writes a line per host buffer only then and
# counts the ones after.
_BOOT = {"window": False, "late_allocs": 0}


def full_sync(fd):
    """Makes what was written to `fd` durable: fcntl F_FULLFSYNC (macOS: out of the drive's cache too), or
    os.fsync where fcntl has no F_FULLFSYNC or the file system refuses it."""
    op = getattr(fcntl, "F_FULLFSYNC", None)
    if op is not None:
        try:
            fcntl.fcntl(fd, op)
            return
        except OSError:
            pass  # e.g. a file system without it: fsync is the best there is
    os.fsync(fd)


def _stderr(text):
    """One `tinygpu_helper: ...` line on stderr (a closed stderr is ignored)."""
    with contextlib.suppress(OSError, ValueError):
        print(f"tinygpu_helper: {text}", file=sys.stderr)


class Trace:
    """An open trace file: appends one synced JSON line per phase."""

    def __init__(self, path, sync=None, say=None, clock=None):
        """Opens `path` for appending (created 0644; raises OSError); `sync(fd)` makes a line durable (default
        full_sync), `say(text)` reports a failure, `clock()` gives seconds (monotonic)."""
        self.fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        self.sync, self.say, self.clock = sync or full_sync, say or _stderr, clock or time.monotonic
        self.t0, self.failed, self.last = self.clock(), False, {}

    def write(self, phase, fields):
        """Appends {"phase", "ms", "wall" (local ISO time with its offset, to match other logs), "pid",
        fields..., "guard"} and syncs it; a failure is said once, then the trace stays quiet."""
        rec = {
            "phase": phase,
            "ms": round((self.clock() - self.t0) * 1000.0, 3),
            "wall": datetime.datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "pid": os.getpid(),
        }
        rec.update(fields)
        guard = access_guard.CURRENT
        if guard is not None:
            rec["guard"] = guard.stats()
        line = (json.dumps(rec, default=str) + "\n").encode()
        try:
            os.write(self.fd, line)
            self.sync(self.fd)
        except OSError as e:
            if not self.failed:
                self.failed = True
                self.say(f"the trace could not be written ({type(e).__name__}: {e}); going on without it")

    def close(self):
        """Closes the file."""
        with contextlib.suppress(OSError):
            os.close(self.fd)


def start(environ=None, sync=None, say=None, at_exit=True, clock=None, **fields):
    """Opens the trace named by EMFDTD_TINYGPU_TRACE in `environ` (default os.environ) and writes the start
    line with `fields`; returns the Trace, or None when the variable is unset or the file cannot be opened
    (said once through `say`). With `at_exit`, finish() runs when the process exits; `clock()` (seconds,
    default time.monotonic) is for tests."""
    global _ACTIVE
    env = os.environ if environ is None else environ
    path = env.get(ENV)
    if not path:
        return None
    try:
        _ACTIVE = Trace(path, sync=sync, say=say, clock=clock)
        _BOOT.update(window=False, late_allocs=0)
    except OSError as e:
        (say or _stderr)(
            f"the trace {path} could not be opened ({type(e).__name__}: {e}); going on without it"
        )
        return None
    phase("start", **fields)
    if at_exit:
        atexit.register(finish)
    return _ACTIVE


def phase(name, **fields):
    """One synced line for phase `name` with `fields`; nothing when no trace is open."""
    if _ACTIVE is not None:
        _ACTIVE.write(name, fields)


def active():
    """Whether a trace is open."""
    return _ACTIVE is not None


def boot_window(on):
    """Marks the card open as running (True: open_begin) or over (False: open_done, open_failed)."""
    _BOOT["window"] = bool(on)


def in_boot_window():
    """Whether the card open is running (boot_trace writes a line per host buffer only then)."""
    return _BOOT["window"]


def count_late_alloc():
    """Counts a host buffer allocated after the open (written in the exit line, not one line each)."""
    _BOOT["late_allocs"] += 1


def periodic(name, interval_s, **fields):
    """A line for phase `name` when at least `interval_s` seconds of the trace's clock have passed since the
    last one (the first call only starts the count): checked by the caller once per request, so no thread."""
    if _ACTIVE is None:
        return
    now = _ACTIVE.clock()
    last = _ACTIVE.last.get(name)
    if last is None:
        _ACTIVE.last[name] = now
    elif now - last >= interval_s:
        _ACTIVE.last[name] = now
        phase(name, **fields)


# Checks that must write their lines before the trace closes at exit (before_finish): power_page's exit check
# after tinygrad's unload, whose atexit backstop is registered before the trace starts and so runs after
# finish() (atexit runs the last registered first; the review of round 4, finding 3).
_BEFORE_FINISH = []


def before_finish(check):
    """Registers `check()` to run at the start of finish(), while the trace is still open."""
    _BEFORE_FINISH.append(check)


def finish():
    """At exit: the before_finish checks, the guard's counters (when guard_card_access is on), the exit line,
    then the file closed. A check that raises is ignored (the trace must never stop a run)."""
    global _ACTIVE
    if _ACTIVE is None:
        return
    for check in list(_BEFORE_FINISH):
        with contextlib.suppress(Exception):
            check()
    guard = access_guard.CURRENT
    if guard is not None:
        phase("guard_stats", **guard.stats())
    phase("exit", sysmem_allocs_after_open=_BOOT["late_allocs"])
    stop()


def stop():
    """Closes the trace without writing (tests, and finish())."""
    global _ACTIVE
    if _ACTIVE is not None:
        _ACTIVE.close()
    _ACTIVE = None
