"""The helper's watchdog (docs/PLAN.md, "TinyGPU back end", "Helper watchdog"): a helper stuck inside a
tinygrad call reads no pipe, so if emfdtd dies then it would keep the card and emfdtd's TinyGPU lock forever.

- **The watcher**, a process forked by the helper before anything else is imported (start()). It keeps
  only two descriptors: the read end of emfdtd's lifeline pipe (emfdtd holds the only write end, so the
  kernel closes it when emfdtd dies in any way) and the read end of a pipe whose write end only the helper
  (the worker) holds. End of file on the lifeline: emfdtd is gone; the watcher gives the worker a grace period
  to exit by itself (a healthy one does: it sees end of file on its request pipe, or finishes the kernel in
  flight and fails to write its reply) and SIGKILLs it only if it is still running after it, saying which
  happened. End of file on the worker's pipe: the worker is gone, and the watcher exits (so it never signals a
  pid the system has reused). A process, not a thread: a thread cannot run while the main thread is
  stuck in a call that holds the GIL, and how tinygrad hangs is not known.
- **The request deadline** (arm()/disarm()): faulthandler's timer runs on its own C thread without the GIL;
  when a request is not answered in time it prints every thread's stack (where the helper hung) and calls
  _exit(1). emfdtd sees end of file and names the deadline it sent.
- **The test hook** (TestHook): makes the Nth request of a kind hang holding the GIL, or the helper die by
  itself, for the watchdog's scenarios; refused unless EMFDTD_TINYGPU_TESTING=1 is also set.

This module imports only what the interpreter has already loaded at startup (os, sys), so the fork happens
before tinygrad, ctypes or any thread exists. CLAUDE.md forbids fork() after Vulkan is initialized (Metal's
compiler cannot run in a forked process); the helper is Python and never touches Vulkan, so the rule is kept.
"""

import os
import sys

# "hang:STEP:3" or "crash:STEP:3" (the 3rd STEP request), or "fail:BOOT" (the card's boot fails on purpose,
# quiesce.force_boot_failure), or "fail:UNLOAD" / "crash:UNLOAD" (at the card's unload after serving, the
# helper's finalize_devices: the unload raises as tinygrad's does for a card gone, or the helper SIGKILLs
# itself there)
HOOK_VARIABLE = "EMFDTD_TINYGPU_TEST_HOOK"
TESTING_VARIABLE = "EMFDTD_TINYGPU_TESTING"  # must be "1" for the hook to be accepted
# How long the watcher lets a worker whose emfdtd died exit by itself before it SIGKILLs it (--orphan-grace).
# A killed worker leaves the card unopenable for a while (2026-12-26, docs/PLAN.md "Helper watchdog"), so
# only a really hung one may be killed. 30 s: emfdtd's own wait for a helper to exit after closing its pipe
# (HelperProcess::abandon), above an idle worker's exit (0.19 to 0.24 s measured) and a whole submission in
# flight on the largest grid run so far (64 steps of 81 M cells at about 3000 Mcells/s: about 1.7 s).
DEFAULT_GRACE_SECONDS = 30.0

_watcher_pid = None  # the watcher's pid in the worker, None without a lifeline
_worker_end = None  # the worker's write end of its pipe to the watcher (held open until the worker exits)


def _option(argv, name, kind=int):
    """The value of option `name` in argv ("--name N" or "--name=N") converted by `kind`, or None."""
    for i, arg in enumerate(argv):
        if arg == name and i + 1 < len(argv):
            return kind(argv[i + 1])
        if arg.startswith(name + "="):
            return kind(arg.split("=", 1)[1])
    return None


def start(argv):
    """For `--serve` with `--fd-life N`: forks the watcher and returns in the worker (the process emfdtd
    started, so emfdtd's own timeout kill and wait keep their meaning); without a lifeline it does nothing.
    Raises OSError if the pipe or the fork fails."""
    global _watcher_pid, _worker_end
    life = _option(argv, "--fd-life")
    if "--serve" not in argv or life is None:
        return
    grace = _option(argv, "--orphan-grace", float)
    grace = DEFAULT_GRACE_SECONDS if grace is None else grace
    worker_pid = os.getpid()  # saved before the fork: the watcher signals this pid, never its getppid()
    read_end, write_end = os.pipe()  # both close-on-exec (PEP 446); the helper starts no other program
    pid = os.fork()
    if pid == 0:
        try:
            _watch(life, read_end, worker_pid, grace)
        finally:
            os._exit(0)  # never return into the helper's main()
    os.close(read_end)
    os.close(life)  # only the watcher watches the lifeline
    _watcher_pid, _worker_end = pid, write_end


def watcher_pid():
    """The watcher's pid (reported in HELLO for diagnostics and tests), or None without a lifeline."""
    return _watcher_pid


def _say(message):
    """Prints one line on stderr; a closed stderr (emfdtd gone) is ignored."""
    import contextlib  # the watcher's own import, after the fork

    with contextlib.suppress(OSError):
        os.write(2, f"tinygpu_helper watcher: {message}\n".encode())


def _keep_only(keep):
    """Closes every descriptor but 2 (stderr, for its messages) and those in `keep`; 0 and 1 become /dev/null.
    So the watcher holds neither the protocol pipes (emfdtd must see end of file when the helper dies by
    itself) nor stdout nor emfdtd's lock file (the lock must free when the worker dies)."""
    import contextlib  # the watcher's own import, after the fork

    null = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1):
        os.dup2(null, fd)
    keep = set(keep) | {0, 1, 2}
    try:
        names = os.listdir("/dev/fd")  # the open descriptors (macOS and Linux), including the listing's own
    except OSError:
        names = [str(fd) for fd in range(3, 4096)]
    for name in names:
        fd = int(name)
        if fd not in keep:
            with contextlib.suppress(OSError):  # the listing's own descriptor is already closed
                os.close(fd)


def _closed(fd):
    """Whether pipe `fd` is at end of file right now (no waiting)."""
    import select

    ready, _, _ = select.select([fd], [], [], 0)
    return bool(ready) and os.read(fd, 64) == b""


def _watch(life, worker, worker_pid, grace):
    """The watcher's whole life: waits (no polling) for end of file on the lifeline or on the worker's pipe.
    After the lifeline's, waits up to `grace` seconds for the worker's (it exits by itself) and only then
    SIGKILLs it. The worker's end of file always wins, so a worker that has exited is never signalled."""
    import select  # the watcher's own imports, after the fork
    import signal
    import time

    _keep_only({life, worker})
    while True:
        ready, _, _ = select.select([life, worker], [], [])
        if worker in ready and os.read(worker, 64) == b"":
            # both in one wake-up: emfdtd died and the worker exited with it (checked in this select only:
            # after a normal QUIT emfdtd closes the lifeline once the worker is gone, which needs no message)
            if life in ready and os.read(life, 64) == b"":
                _say(f"emfdtd is gone; the helper (pid {worker_pid}) exited by itself")
            return
        if life in ready and os.read(life, 64) == b"":
            break  # emfdtd is gone
    t0 = time.monotonic()
    while True:
        left = grace - (time.monotonic() - t0)
        if left <= 0:
            break
        ready, _, _ = select.select(
            [worker], [], [], left
        )  # wakes at the worker's exit or at the grace's end
        if ready and os.read(worker, 64) == b"":
            _say(
                f"emfdtd is gone; the helper (pid {worker_pid}) exited by itself "
                f"{time.monotonic() - t0:.2f} s later"
            )
            return
    if _closed(worker):
        _say(f"emfdtd is gone; the helper (pid {worker_pid}) exited by itself as the {grace:g} s grace ended")
        return
    _say(
        f"emfdtd is gone and the helper (pid {worker_pid}) still runs after {grace:g} s: killing it (SIGKILL)"
    )
    try:
        os.kill(worker_pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    while os.read(worker, 64) != b"":  # exit once the worker has: its death closes its end
        pass


def arm(seconds):
    """Starts the deadline: unless disarm() comes first, after `seconds` the helper prints every thread's
    stack on stderr and exits with status 1 (faulthandler's timer thread; it needs no GIL). 0 or less: no
    deadline.

    This path cannot quiesce the card first (quiesce.py), on purpose: faulthandler calls _exit from its own
    C thread and runs no Python, and Python code that tried, a timer thread firing just before, would have
    to run while the main thread is stuck. Stuck holding the GIL, it never could; stuck in an RPC to the
    TinyGPU server (which releases the GIL), it would send its config and BAR writes on the one socket the
    stuck call waits on (tinygrad 0.14.0's RemotePCIDevice sends every request on self.sock,
    system.py:332-412), so the stuck call could take the quiesce's reply and the quiesce the stuck call's: a
    PCI_COMMAND written back from the wrong value. A deadline exit, like a SIGKILL, is left to the driver
    extension: a self-built driver with the Stop patch clears Bus Master Enable when the helper's connection
    ends (out/tinygpu-quiesce-20261227/README.md); the signed TinyGPU driver does not (docs/tinygpu.md)."""
    import faulthandler

    faulthandler.cancel_dump_traceback_later()
    if seconds > 0:
        faulthandler.dump_traceback_later(seconds, exit=True)


def disarm():
    """Stops the deadline (before every reply is late and before every exit: tinygrad's exit handlers give the
    card back and must not be cut short)."""
    import faulthandler

    faulthandler.cancel_dump_traceback_later()


def hold_gil(seconds):
    """Blocks in libc's sleep() for `seconds` (whole seconds) without releasing the GIL (ctypes.PyDLL calls
    keep it), as a call stuck inside tinygrad might; time.sleep() would release it and prove nothing."""
    import ctypes

    ctypes.PyDLL(None).sleep(int(seconds))


# The hooks that name a point, not a request (TestHook.__init__)
UNLOAD_OR_BOOT_HOOKS = ("fail:BOOT", "fail:UNLOAD", "crash:UNLOAD", "fail:OPEN")


def at_open(hook):
    """The test hook's point at the device's open (TestHook.at_open), when there is a hook."""
    if hook is not None:
        hook.at_open()


class HookRefused(Exception):
    """A test hook that is malformed or set without EMFDTD_TINYGPU_TESTING=1."""


class TestHook:
    """EMFDTD_TINYGPU_TEST_HOOK="ACTION:OPCODE:N": at the Nth request of OPCODE (a protocol name, e.g. STEP;
    for STEP after its kernels are queued and before they are waited for, i.e. mid-kernel) the helper hangs
    holding the GIL (ACTION hang), SIGKILLs itself (ACTION crash, a helper dying by itself), or blocks
    3 s holding the GIL and then goes on (ACTION slow: a long kernel in flight, which a healthy helper
    finishes). EMFDTD_TINYGPU_TEST_HOOK="fail:BOOT" instead makes the card's GSP boot fail after the booter
    has run (quiesce.force_boot_failure, armed by the helper before it opens the card), so the quiesce of a
    boot that did not complete can be run on a real card on purpose; fail:UNLOAD and crash:UNLOAD act at the
    unload after serving (at_unload) and fail:OPEN at the open (at_open)."""

    __test__ = False  # not a pytest test class

    def __init__(self, spec, names):
        """Parses `spec` against `names` (opcode -> name); raises HookRefused for a malformed spec."""
        if spec in UNLOAD_OR_BOOT_HOOKS:
            self.action, self.opcode = spec.split(":")
            self.count, self.seen = 1, 0
            return
        try:
            action, opcode, count = spec.split(":")
            self.count = int(count)
        except ValueError:
            raise HookRefused(f"{HOOK_VARIABLE}={spec!r}: expected ACTION:OPCODE:N") from None
        if action not in ("hang", "crash", "slow") or opcode not in names.values() or self.count < 1:
            raise HookRefused(
                f"{HOOK_VARIABLE}={spec!r}: ACTION is hang, crash or slow, OPCODE a request name "
                "(or fail:BOOT)"
            )
        self.action, self.opcode, self.seen = action, opcode, 0

    @classmethod
    def from_environment(cls, names):
        """The hook the environment asks for, or None; raises HookRefused if it is set without
        EMFDTD_TINYGPU_TESTING=1 (a stray variable must not hang a real run) or is malformed."""
        spec = os.environ.get(HOOK_VARIABLE)
        if not spec:
            return None
        if os.environ.get(TESTING_VARIABLE) != "1":
            raise HookRefused(f"{HOOK_VARIABLE} is a test hook: refused without {TESTING_VARIABLE}=1")
        return cls(spec, names)

    def at_unload(self):
        """Called just before the card's unload after serving (__main__.finalize_devices): fail:UNLOAD raises
        RuntimeError (as tinygrad's unload does when the card is gone: "Timeout waiting for RPC response"),
        crash:UNLOAD SIGKILLs the helper; any other hook does nothing here."""
        if self.opcode != "UNLOAD":
            return
        if self.action == "crash":
            import signal

            os.kill(os.getpid(), signal.SIGKILL)
        raise RuntimeError("test hook: the card's unload failed (fail:UNLOAD)")

    def at_open(self):
        """Called at the start of the device's open: fail:OPEN stands for a resident power page whose start
        failed at the open and whose bus mastering was then not confirmed off. It records that part of the
        close (power_page.close_alarm, CLOSE_BUS_MASTER: the marker on stderr) and raises RuntimeError, so the
        open fails and the helper's exit backstop ends it with 71 (power_page.exit_backstop). Any other hook
        does nothing here. Lets the reference device show what emfdtd does with a helper that exits 71 before
        HELLO was accepted (the review of round 4, finding 1)."""
        if (self.action, self.opcode) != ("fail", "OPEN"):
            return
        from . import power_page as PP  # here, not at the top: this module runs before the fork

        PP.close_alarm(PP.CLOSE_BUS_MASTER, "test hook fail:OPEN: bus mastering not confirmed off")
        raise RuntimeError("test hook: the card's open failed (fail:OPEN)")

    def reached(self, opcode):
        """Called at the hook's point in every request named `opcode`: hangs or crashes at the Nth (fail:BOOT
        acts before the open, and the UNLOAD hooks at the unload, never here)."""
        if self.action == "fail" or self.opcode == "UNLOAD" or opcode != self.opcode:
            return
        self.seen += 1
        if self.seen != self.count:
            return
        if self.action == "crash":
            import signal

            os.kill(os.getpid(), signal.SIGKILL)
        if self.action == "slow":
            print(f"tinygpu_helper: test hook: slow {opcode} {self.count} (3 s)", file=sys.stderr)
            sys.stderr.flush()
            hold_gil(3)
            return
        print(
            f"tinygpu_helper: test hook: hanging in {opcode} {self.count}, holding the GIL", file=sys.stderr
        )
        sys.stderr.flush()
        while True:
            hold_gil(3600)
