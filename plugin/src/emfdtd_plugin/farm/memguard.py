"""The farm's memory guard: watches the system's memory pressure and acts on it (the levels themselves come
from hostmem.py, the one place the farm asks the operating system about memory).

- Watch: calls a function whenever the level changes. Event driven where the system has events: on macOS the
  public libdispatch memory-pressure source (DISPATCH_SOURCE_TYPE_MEMORYPRESSURE, armed through ctypes with a
  function-pointer handler, so no blocks are needed), with a read of kern.memorystatus_vm_pressure_level every
  BACKSTOP_SECONDS behind it (macOS does not promise to deliver the event to every listener); on Windows a
  thread that waits on the low-memory resource notification. Elsewhere (Linux today) a sample every
  SAMPLE_SECONDS of the available memory, called critical under `critical_gib`: there is no level to wait
  on there yet (PSI triggers are the event-driven successor).
- run_guarded: runs a command in its own process group; a notice at warn, SIGTERM to the group at critical
  (the solver checkpoints on SIGTERM and exits 75; a build just stops), SIGKILL after a grace period.
- job_count: how many parallel jobs of a given peak fit the available memory (check.sh's compiles and
  clang-tidy).
- main: `emfdtd-farm guard [--wait] [--min-available-gib G] -- COMMAND...` and `emfdtd-farm guard jobs ...`.

Why (2026-12-22): this Mac's WindowServer was killed by its watchdog while heavy jobs of several projects ran
(the cause was another project's GPU submit, docs/lessons.md 53, but memory was tight); the user decided the
guards belong in the farm and the window: warn at warn, checkpoint and pause at critical (docs/farm.md "Memory
pressure"). The CPU and GPU locks decide when a job starts, never how much memory it takes.

Exit status of a guarded run: the command's own; EXIT_REFUSED when memory is short at admission (without
--wait); EXIT_STOPPED when the guard stopped the command at critical pressure. Python 3.9, standard library.
"""

import argparse
import atexit
import contextlib
import itertools
import math
import os
import signal
import subprocess
import sys
import threading

from . import hostmem

EXIT_REFUSED = 3
EXIT_STOPPED = 76  # 75 is the solver's checkpoint-and-exit (docs/checkpoint.md); 76 says the guard stopped it
GIB = float(1 << 30)
SAMPLE_SECONDS = 5.0  # only where no pressure event exists: a sampled watch reacts within this time
# macOS: the level is also read this often behind the events (the user's choice, 2026-12-24): in one held
# simulated warn a small listener got no event at all (out/memguard-pressuretest-20261223-2347), in the next
# every listener got it within 0.15 s (out/memguard-pressuretest-20261224-notify); delivery is not promised,
# and no broadcast signal for memory exists (Darwin notify and the kernel event socket stayed silent there).
BACKSTOP_SECONDS = 2.0
WIN_RECHECK_SECONDS = 5.0  # Windows signals "low" but not its end: rechecked this often during an episode


def say(text, out=None):
    """One line on stderr (or `out`) with the guard's prefix; stdout stays the command's."""
    print("memory guard: " + text, file=out or sys.stderr, flush=True)


class Readings:
    """The level and the available bytes now, through hostmem unless `level` and `available` (functions
    returning a level word or None, and bytes or None) are given, as the tests do. `critical_gib` is the
    available memory under which a system without a level is called critical (GiB)."""

    def __init__(self, level=None, available=None, critical_gib=0.5):
        """See the class docstring."""
        self._level = level
        self._available = available
        self.critical_gib = critical_gib

    def level(self):
        """ "normal", "warn", "critical", or None when neither a level nor the available memory is known."""
        if self._level is not None:
            return self._level()
        lvl = hostmem.pressure()
        if lvl is not None:
            return lvl
        avail = self.available()
        if avail is None:
            return None
        return "critical" if avail < self.critical_gib * GIB else "normal"

    def available(self):
        """Available bytes now, or None when the system did not say."""
        if self._available is not None:
            return self._available()
        return hostmem.available().get("available_bytes")


class Watch:
    """Calls `on_change(level)` whenever the system's memory level changes, from a background thread (a
    libdispatch thread on macOS); the caller hands it over to its own loop if it needs one. `start()` returns
    a sentence saying how it watches; `stop()` ends the watch, after which nothing is passed on. Tests drive
    `emit` and `_dispatch_event` directly and never arm an operating-system source (conftest.py)."""

    def __init__(self, on_change, readings=None):
        """`readings`: where a sampled watch and an event read the level now (hostmem by default)."""
        self.on_change = on_change
        self.readings = readings or Readings()
        self._token = None  # this watch's entry in the macOS source registry (_DarwinSources)
        self._stop = threading.Event()
        self._last = None  # the last level passed on (by an event or the backstop read)

    def emit(self, level):
        """Passes a level on (None is ignored: a level the system did not name; so is anything after stop)."""
        if level is not None and not self._stop.is_set():
            self._last = level
            self.on_change(level)

    def start(self):
        """Arms the best watch this system has and says which one. Nothing is armed while
        EMFDTD_MEMORY_PRESSURE fixes the level (hostmem.pressure): no event could change it, and the tests,
        which set it for every process they start, then never hold a real source (2026-12-24: a source
        armed in a test process outlived its handler and crashed pytest on the next real event)."""
        if os.environ.get("EMFDTD_MEMORY_PRESSURE") in hostmem.PRESSURE_LEVELS:
            return "nothing: EMFDTD_MEMORY_PRESSURE fixes the level"
        if sys.platform == "darwin":
            token = _darwin_arm(self._dispatch_event)
            if token is not None:
                self._token = token
                self._last = self.readings.level()  # the backstop passes on changes from here
                threading.Thread(target=self._backstop, name="memory-guard-backstop", daemon=True).start()
                return f"macOS memory-pressure events, with a read of the level every {BACKSTOP_SECONDS:g} s"
        if sys.platform == "win32" and self._windows():
            return "the Windows low-memory notification"
        threading.Thread(target=self._sample, name="memory-guard-sample", daemon=True).start()
        return f"a sample every {SAMPLE_SECONDS:g} s (this system has no memory-pressure events here)"

    def stop(self):
        """Ends the watch: a macOS source is cancelled and forgotten at once (an event already on its way
        finds no entry and does nothing), a sampling or Windows thread ends at its next wake-up."""
        self._stop.set()
        if self._token is not None:
            _darwin_cancel(self._token)
            self._token = None

    def _backstop(self):
        """Thread body behind the macOS events: one _backstop_once every BACKSTOP_SECONDS until stopped."""
        while not self._stop.wait(BACKSTOP_SECONDS):
            self._backstop_once()

    def _backstop_once(self):
        """Reads the level and passes it on only if it differs from the last level passed on, so an event
        that did arrive is not repeated and one that did not is made up for."""
        lvl = self.readings.level()
        if lvl is not None and lvl != self._last:
            self.emit(lvl)

    def _sample(self):
        """Thread body where no event exists: reads the level every SAMPLE_SECONDS and passes on changes."""
        last = None
        while not self._stop.wait(SAMPLE_SECONDS):
            lvl = self.readings.level()
            if lvl != last:
                last = lvl
                self.emit(lvl)

    def _dispatch_event(self, mask):
        """A libdispatch memory-pressure event. Its data is a mask of the levels seen since the last event
        (1 normal, 2 warn, 4 critical; warn and critical together give 6). The highest level in the mask is
        passed on first, so a short critical is acted on even when it has ended by the time the handler runs
        (the 1 s simulation of 2026-12-24 had reset before a re-read could see it); then the level now, if
        it differs, so the end of an episode whose own event never arrives is not missed either."""
        peak = _mask_level(mask)
        self.emit(peak)
        now = self.readings.level()
        if now != peak:
            self.emit(now)

    def _windows(self):
        """Starts a thread that waits on the low-memory notification: "critical" when it is signaled, then
        "normal" once a recheck finds it cleared (Windows signals the start of low memory, not its end). True
        when the notification exists."""
        try:
            handle = hostmem.windows_low_memory_handle()
        except (OSError, AttributeError):
            return False

        def wait():
            """Thread body: blocks in WaitForSingleObject until memory is low (no timer while it is not)."""
            import ctypes

            k32 = ctypes.windll.kernel32
            k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
            while not self._stop.is_set():
                if k32.WaitForSingleObject(handle, 0xFFFFFFFF) != 0:  # INFINITE; 0 is WAIT_OBJECT_0
                    return
                self.emit("critical")
                while not self._stop.wait(WIN_RECHECK_SECONDS):
                    if hostmem.pressure() == "normal":
                        self.emit("normal")
                        break

        threading.Thread(target=wait, name="memory-guard-windows", daemon=True).start()
        return True


def _mask_level(mask):
    """The highest level in a libdispatch memory-pressure mask (DISPATCH_MEMORYPRESSURE_NORMAL 1, WARN 2,
    CRITICAL 4), or None when the mask names none of them."""
    if mask & 0x4:
        return "critical"
    if mask & 0x2:
        return "warn"
    if mask & 0x1:
        return "normal"
    return None


class _DarwinSources:
    """The macOS memory-pressure sources of this process. One ctypes trampoline, made once and never freed,
    is every source's event handler; each source's context is an integer token, looked up here at each
    event. Why (2026-12-24, crash report Python-2026-12-24-000915.ips): a handler owned by a Watch died with
    it while its source stayed armed, and the next real event called freed memory (SIGSEGV in libffi from
    _dispatch_source_invoke). Now a source's lifetime never decides a callback's: cancelling removes the
    token, and a late event finds nothing."""

    lock = threading.Lock()
    entries = {}  # token -> (source pointer, function taking the event's mask)
    tokens = itertools.count(1)
    lib = None
    trampoline = None


def _darwin_lib():
    """libSystem with the dispatch functions typed and the shared trampoline made (once). Raises OSError,
    AttributeError or ValueError where libdispatch or the memory-pressure source type is missing."""
    import ctypes

    if _DarwinSources.lib is not None:
        return _DarwinSources.lib
    lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    lib.dispatch_get_global_queue.restype = ctypes.c_void_p
    lib.dispatch_get_global_queue.argtypes = [ctypes.c_long, ctypes.c_ulong]
    lib.dispatch_source_create.restype = ctypes.c_void_p
    lib.dispatch_source_create.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p]
    lib.dispatch_source_get_data.restype = ctypes.c_ulong
    lib.dispatch_source_get_data.argtypes = [ctypes.c_void_p]
    handler_t = ctypes.CFUNCTYPE(None, ctypes.c_void_p)
    lib.dispatch_source_set_event_handler_f.argtypes = [ctypes.c_void_p, handler_t]
    lib.dispatch_set_context.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    lib.dispatch_activate.argtypes = [ctypes.c_void_p]
    lib.dispatch_source_cancel.argtypes = [ctypes.c_void_p]
    lib.dispatch_release.argtypes = [ctypes.c_void_p]
    lib.memguard_source_type = ctypes.addressof(
        ctypes.c_void_p.in_dll(lib, "_dispatch_source_type_memorypressure")
    )
    _DarwinSources.trampoline = handler_t(_darwin_event)  # module lifetime: never freed
    _DarwinSources.lib = lib
    return lib


def _darwin_event(context):
    """The shared event handler, on a libdispatch thread: passes the source's mask to the function its token
    names, or does nothing when the token was cancelled (or is unknown)."""
    with _DarwinSources.lock:
        entry = _DarwinSources.entries.get(context or 0)
    if entry is None:
        return
    src, on_mask = entry
    on_mask(int(_DarwinSources.lib.dispatch_source_get_data(src)))


def _darwin_arm(on_mask):
    """Arms a DISPATCH_SOURCE_TYPE_MEMORYPRESSURE source for normal, warn and critical on a global queue,
    whose events call `on_mask(mask)`. Returns its token, or None where it cannot be armed. Tests replace
    this function (conftest.py) so no test process holds a real source."""
    try:
        lib = _darwin_lib()
    except (OSError, AttributeError, ValueError):
        return None
    src = lib.dispatch_source_create(
        lib.memguard_source_type, 0, 0x1 | 0x2 | 0x4, lib.dispatch_get_global_queue(0, 0)
    )
    if not src:
        return None
    with _DarwinSources.lock:
        token = next(_DarwinSources.tokens)
        _DarwinSources.entries[token] = (src, on_mask)
    lib.dispatch_set_context(src, token)
    lib.dispatch_source_set_event_handler_f(src, _DarwinSources.trampoline)
    lib.dispatch_activate(src)
    return token


def _darwin_cancel(token):
    """Forgets a source's token, then cancels and releases the source (a token already gone is ignored)."""
    with _DarwinSources.lock:
        entry = _DarwinSources.entries.pop(token, None)
    if entry is None or _DarwinSources.lib is None:
        return
    _DarwinSources.lib.dispatch_source_cancel(entry[0])
    _DarwinSources.lib.dispatch_release(entry[0])  # dispatch keeps its own reference while a handler runs


@atexit.register
def _darwin_cancel_all():
    """At exit every source is cancelled, so no libdispatch thread calls into an interpreter that is
    finalizing."""
    with _DarwinSources.lock:
        tokens = list(_DarwinSources.entries)
    for token in tokens:
        _darwin_cancel(token)


def short_reason(readings, min_gib):
    """Why memory is too short to start a job now (a phrase), or "" when it may start."""
    level = readings.level()
    if level in ("warn", "critical"):
        return f"the system reports memory pressure {level}"
    avail = readings.available()
    if min_gib > 0 and avail is not None and avail < min_gib * GIB:
        return f"{avail / GIB:.1f} GiB available, under the {min_gib:.1f} GiB this job asks for"
    return ""


def job_count(readings, per_job_gib, reserve_gib=2.0, most=0):
    """Parallel jobs that fit: floor((available - reserve) / per job), at least 1 and at most `most` (the CPU
    count when 0); the CPU count when the available memory is unknown."""
    cpus = most or os.cpu_count() or 1
    avail = readings.available()
    if avail is None:
        return cpus
    return max(1, min(cpus, int(math.floor((avail / GIB - reserve_gib) / per_job_gib))))


def run_guarded(cmd, readings=None, grace=60.0, label="", watch=None, out=None):
    """Runs `cmd` in its own process group, forwarding INT, TERM and HUP to it (POSIX). At warn it says so
    once per episode; at critical it asks the group to stop (_soft_stop), then kills it after `grace` seconds
    (_hard_stop). `watch` is a Watch
    whose on_change this sets (a started one is made when None). Returns the command's exit status,
    EXIT_STOPPED when the guard stopped it, or 127 when it cannot start."""
    readings = readings or Readings()
    label = label or os.path.basename(cmd[0])
    try:
        child = subprocess.Popen(cmd, **_group_kwargs())  # its own group: the guard stops the whole tree
    except OSError as e:
        say(f"cannot start {cmd[0]}: {e}", out)
        return 127
    state = {"stopped": False, "warned": False}
    lock = threading.Lock()

    def signal_group(sig):
        """Sends `sig` to the command's process group (a group that has gone is ignored)."""
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(child.pid, sig)

    def kill_late():
        """After the grace period: the hard stop for a group that did not stop on the soft one."""
        if child.poll() is None:
            say(f"{label} did not stop within {grace:g} s: killing it", out)
            _hard_stop(child)

    def on_level(level):
        """A level change: a notice at warn (once per episode), the stop at critical."""
        with lock:
            if level == "critical" and not state["stopped"] and child.poll() is None:
                state["stopped"] = True
                say(f"memory pressure critical: stopping {label} (its whole process group)", out)
                _soft_stop(child)
                timer = threading.Timer(grace, kill_late)
                timer.daemon = True
                timer.start()
            elif level == "warn" and not state["warned"]:
                state["warned"] = True
                say(f"memory pressure warn while {label} runs (it is stopped only at critical)", out)
            elif level == "normal":
                state["warned"] = False

    previous = {}
    if threading.current_thread() is threading.main_thread() and sys.platform != "win32":
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            previous[sig] = signal.signal(sig, lambda s, _f: signal_group(s))
    if watch is None:
        watch = Watch(on_level, readings)
        watch.start()
    else:
        watch.on_change = on_level
    try:
        on_level(readings.level())  # a level reached between admission and the watch
        rc = child.wait()
    finally:
        watch.stop()
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    return EXIT_STOPPED if state["stopped"] else rc


def _group_kwargs():
    """Popen arguments that put the child in its own process group, as procs.py does for the solver: a new
    session on POSIX, a new process group on Windows."""
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def _soft_stop(child):
    """Asks the child's group to stop: SIGTERM on POSIX (the solver checkpoints on it and exits 75),
    CTRL_BREAK on Windows (untested there: the solver's Windows stop is its checkpoint folder's stop file)."""
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        if sys.platform == "win32":
            os.kill(child.pid, signal.CTRL_BREAK_EVENT)
        else:
            os.killpg(child.pid, signal.SIGTERM)


def _hard_stop(child):
    """Kills the child's whole tree: SIGKILL to its group on POSIX, `taskkill /T /F` on Windows."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(child.pid), "/T", "/F"], capture_output=True, check=False)
        return
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(child.pid, signal.SIGKILL)


def guarded_argv(cmd, label="", stop_only=False):
    """`cmd` wrapped so it runs under the guard in a child Python (the farm's `lock` uses it, with
    `stop_only`: it checked before asking for the turn): this Python, with this package's folder on its
    path, running main() on `-- cmd`."""
    src = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    boot = (
        "import sys; sys.path.insert(0, sys.argv.pop(1)); "
        "from emfdtd_plugin.farm.memguard import main; sys.exit(main(sys.argv[1:]))"
    )
    opts = (["--label", label] if label else []) + (["--stop-only"] if stop_only else [])
    return [sys.executable, "-c", boot, src, *opts, "--", *cmd]


def wait_for_normal(readings, watch):
    """Blocks until `watch` reports "normal" (or the level already is); the watch's on_change is replaced."""
    ready = threading.Event()
    watch.on_change = lambda lvl: ready.set() if lvl == "normal" else None
    if readings.level() == "normal":
        return
    ready.wait()


def main(argv, readings=None, watch=None, out=None):
    """`emfdtd-farm guard ...` (see the module docstring); returns the exit status. `readings`, `watch` and
    `out` are for tests."""
    if argv[:1] == ["jobs"]:
        p = argparse.ArgumentParser(prog="emfdtd-farm guard jobs", description="print a parallel job count")
        p.add_argument("--per-job-gib", type=float, required=True, help="peak memory of one job (GiB)")
        p.add_argument("--reserve-gib", type=float, default=2.0, help="kept for everything else (GiB)")
        p.add_argument("--max", type=int, default=0, help="upper bound (default: the CPU count)")
        a = p.parse_args(argv[1:])
        print(job_count(readings or Readings(), a.per_job_gib, a.reserve_gib, a.max), file=out or sys.stdout)
        return 0
    cut = argv.index("--") if "--" in argv else len(argv)
    opts, cmd = argv[:cut], argv[cut + 1 :]
    p = argparse.ArgumentParser(
        prog="emfdtd-farm guard",
        description="run a command under the farm's memory rule: refuse at warn or critical, stop at "
        "critical",
    )
    p.add_argument("--wait", action="store_true", help="wait for normal pressure instead of refusing")
    p.add_argument(
        "--stop-only", action="store_true", help="no check before starting: only the stop at critical"
    )
    p.add_argument("--min-available-gib", type=float, default=0.0, help="refuse under this much available")
    p.add_argument("--critical-gib", type=float, default=0.5, help="systems without a level: critical under")
    p.add_argument("--grace", type=float, default=60.0, help="seconds from SIGTERM to SIGKILL (default 60)")
    p.add_argument("--label", default="", help="the command's name in messages")
    a = p.parse_args(opts)
    if not cmd:
        p.error("no command: put it after --")
    readings = readings or Readings(critical_gib=a.critical_gib)
    label = a.label or os.path.basename(cmd[0])
    if watch is None:
        watch = Watch(lambda _lvl: None, readings)
        how = watch.start()
    else:
        how = "a test watch"
    why = "" if a.stop_only else short_reason(readings, a.min_available_gib)
    if why and a.wait:
        say(f"{why}: waiting for normal pressure before starting {label}", out)
        wait_for_normal(readings, watch)
        why = short_reason(readings, a.min_available_gib)
    if why:
        say(f"not starting {label}: {why}", out)
        watch.stop()
        return EXIT_REFUSED
    say(f"watching {label} through {how}", out)
    return run_guarded(cmd, readings, a.grace, label, watch, out)
