"""Step definitions for features/watchdog.feature (the helper's watcher, request deadline and test hook,
tinygpu_helper/watchdog.py), on the reference device. A watcher is the helper's child, not ours, so its exit
is seen as end of file on the helper's stderr pipe: the watcher keeps stderr and closes it only by exiting."""

import json
import os
import select
import signal
import struct
import subprocess
import threading
import time

import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from tinygpu_helper import protocol as P
from tinygpu_helper import watchdog as W

from support import Client, Run

scenarios("features/watchdog.feature")

HANG_FIRST_STEP = {W.HOOK_VARIABLE: "hang:STEP:1", W.TESTING_VARIABLE: "1"}
SLOW_FIRST_STEP = {W.HOOK_VARIABLE: "slow:STEP:1", W.TESTING_VARIABLE: "1"}


@pytest.fixture
def ctx():
    """The scenario's state; a helper still running at the end is killed (a hung one cannot QUIT)."""
    c = {}
    yield c
    cl = c.get("a")
    if cl is not None and cl.proc.poll() is None:
        cl.proc.kill()
        cl.proc.wait(timeout=10)
    if cl is not None:
        cl.cut_lifeline()
        for fd in (cl.c2h_w, cl.h2c_r):
            if fd is not None:
                os.close(fd)
        cl.proc.stderr.close()


def _start(ctx, cache, env=None, extra_args=()):
    """A reference helper (stderr piped, read by the steps) with extra environment `env` and arguments."""
    ctx["a"] = Client("reference", cache, env=env, extra_args=extra_args)
    ctx["stderr"] = b""
    return ctx["a"]


def _read_stderr(ctx, until=None, timeout=5.0):
    """Reads the helper's stderr until `until` (bytes) appears in it, or to end of file when `until` is None;
    returns the seconds it took. Fails the test after `timeout` seconds."""
    fd = ctx["a"].proc.stderr.fileno()
    t0 = time.monotonic()
    while until is None or until not in ctx["stderr"]:
        left = timeout - (time.monotonic() - t0)
        assert left > 0, f"stderr so far: {ctx['stderr'].decode(errors='replace')}"
        ready, _, _ = select.select([fd], [], [], left)
        if not ready:
            continue
        chunk = os.read(fd, 65536)
        if not chunk:
            assert until is None, f"end of file before {until!r}: {ctx['stderr'].decode(errors='replace')}"
            break
        ctx["stderr"] += chunk
    return time.monotonic() - t0


def _open_fds(pid):
    """The descriptor numbers process `pid` has open (/proc on Linux, lsof on macOS)."""
    if os.path.isdir(f"/proc/{pid}/fd"):
        return sorted(int(n) for n in os.listdir(f"/proc/{pid}/fd"))
    out = subprocess.run(["lsof", "-a", "-p", str(pid), "-F", "f"], capture_output=True, text=True).stdout
    return sorted(int(line[1:]) for line in out.splitlines() if line.startswith("f") and line[1:].isdigit())


# ---- givens --------------------------------------------------------------------------------
@given("a helper on the reference device started with the hang hook but without the test variable")
def _g_hook_no_gate(ctx, kernel_cache):
    """The hook variable alone (the test variable removed if the environment had it)."""
    env = {W.HOOK_VARIABLE: "hang:STEP:1"}
    saved = os.environ.pop(W.TESTING_VARIABLE, None)
    try:
        _start(ctx, kernel_cache, env)
    finally:
        if saved is not None:
            os.environ[W.TESTING_VARIABLE] = saved


@given("a thread that counts while it holds the GIL")
def _g_counter(ctx):
    """A daemon thread adding 1 to a counter every millisecond (time.sleep releases the GIL between)."""
    ctx["count"] = [0]

    def spin():
        """Counts forever."""
        while True:
            ctx["count"][0] += 1
            time.sleep(0.001)

    threading.Thread(target=spin, daemon=True).start()
    time.sleep(0.05)


@given("a helper on the reference device")
def _g_ref(ctx, kernel_cache):
    """One reference helper, its HELLO kept."""
    _start(ctx, kernel_cache)
    ctx["hello"] = json.loads(ctx["a"].ok(P.HELLO).decode())


@given("a helper on the reference device with the synthetic run")
def _g_ref_run(ctx, kernel_cache):
    """A reference helper with the synthetic run, idle after INIT."""
    _g_ref(ctx, kernel_cache)
    ctx["run"] = Run()
    ctx["a"].ok(P.INIT, ctx["run"].init_payload())


@given("a helper on the reference device with the hang hook at the first STEP")
def _g_hang(ctx, kernel_cache, env=None, extra_args=()):
    """A reference helper with the synthetic run whose first STEP hangs holding the GIL."""
    _start(ctx, kernel_cache, env or HANG_FIRST_STEP, extra_args)
    ctx["hello"] = json.loads(ctx["a"].ok(P.HELLO).decode())
    ctx["run"] = Run()
    ctx["a"].ok(P.INIT, ctx["run"].init_payload())


@given("a helper on the reference device with the hang hook at the first STEP and a 1 second grace")
def _g_hang_grace(ctx, kernel_cache):
    """As above, with the watcher's orphan grace at 1 s (the default 30 s would only make the test slow)."""
    _g_hang(ctx, kernel_cache, extra_args=("--orphan-grace", "1"))


@given("a helper on the reference device with the slow hook at the first STEP")
def _g_slow(ctx, kernel_cache):
    """A reference helper with the synthetic run whose first STEP takes 3 s holding the GIL, then goes on (a
    long kernel in flight); the default grace."""
    _g_hang(ctx, kernel_cache, env=SLOW_FIRST_STEP)


@given("the helper is in that slow STEP")
def _g_in_slow(ctx):
    """Sends the STEP without waiting for its reply, then waits for the hook's message."""
    run = ctx["run"]
    words = run.waveform(run.port_table(), 0, 4).tobytes()
    P.write_request(ctx["a"].c2h_w, P.STEP, 0, struct.pack("<I", 4), words)
    _read_stderr(ctx, until=b"test hook: slow STEP 1", timeout=10)


@given("the helper is hung in that STEP")
def _g_hung(ctx):
    """Sends the STEP without waiting for its reply, then waits for the hook's message."""
    run = ctx["run"]
    words = run.waveform(run.port_table(), 0, 4).tobytes()
    P.write_request(ctx["a"].c2h_w, P.STEP, 0, struct.pack("<I", 4), words)
    _read_stderr(ctx, until=b"test hook: hanging in STEP 1", timeout=10)


# ---- whens --------------------------------------------------------------------------------
@when("it is sent HELLO")
def _w_hello(ctx):
    """HELLO, keeping the reply."""
    ctx["reply"] = ctx["a"].call(P.HELLO)


@when("the hook's GIL-holding call blocks for 1 second")
def _w_hold(ctx):
    """watchdog.hold_gil(1), counting what the thread did meanwhile."""
    before = ctx["count"][0]
    W.hold_gil(1)
    ctx["counted"] = ctx["count"][0] - before


@when("its watcher's open descriptors are listed")
def _w_fds(ctx):
    """The watcher's descriptors (its pid from HELLO)."""
    ctx["fds"] = _open_fds(ctx["hello"]["watcher"])


@when("emfdtd dies")
def _w_die(ctx):
    """Closes every pipe end emfdtd holds, as the kernel does when it dies."""
    ctx["t0"] = time.monotonic()
    ctx["a"].die()


@when("a STEP is sent with a deadline of 1 second")
def _w_deadline(ctx):
    """STEP with deadline_ms 1000; the reply pipe reaches end of file when the helper stops itself. The wait
    is bounded at 10 s, so a helper that never stops fails the test instead of hanging it."""
    run, cl = ctx["run"], ctx["a"]
    t0 = time.monotonic()
    P.write_request(
        cl.c2h_w, P.STEP, 1000, struct.pack("<I", 4), run.waveform(run.port_table(), 0, 4).tobytes()
    )
    ready, _, _ = select.select([cl.h2c_r], [], [], 10.0)
    assert ready, "no reply and no end of file within 10 s: the deadline did not fire"
    assert os.read(cl.h2c_r, 8) == b"", "a reply instead of end of file"
    ctx["elapsed"] = time.monotonic() - t0


@when("the helper is told to QUIT")
def _w_quit(ctx):
    """QUIT and its reply."""
    ctx["a"].ok(P.QUIT)


# ---- thens --------------------------------------------------------------------------------
@then("the reply is an error naming the test variable")
def _t_refused(ctx):
    """ERROR naming EMFDTD_TINYGPU_TESTING."""
    status, payload = ctx["reply"]
    assert status == P.ERROR
    assert W.TESTING_VARIABLE.encode() in payload


@then("the helper has exited within 10 seconds")
def _t_exited10(ctx):
    """The worker process ended."""
    ctx["a"].proc.wait(timeout=10)


@then("the thread counted at most 2 times during that second")
def _t_counted(ctx):
    """About 1000 counts if the GIL had been released; at most one switch interval around the call."""
    assert ctx["counted"] <= 2, ctx["counted"]


@then("they are stdin, stdout, stderr, the lifeline and one more, five in all")
def _t_five(ctx):
    """0, 1, 2, the lifeline's number (the helper's --fd-life) and the pipe from the worker."""
    fds = ctx["fds"]
    assert len(fds) == 5, fds
    assert fds[:3] == [0, 1, 2], fds
    life = int(ctx["a"].proc.args[ctx["a"].proc.args.index("--fd-life") + 1])
    assert life in fds, fds


@then("neither protocol descriptor is among them")
def _t_no_protocol(ctx):
    """The helper's --fd-in and --fd-out numbers are closed in the watcher."""
    args = ctx["a"].proc.args
    for opt in ("--fd-in", "--fd-out"):
        assert int(args[args.index(opt) + 1]) not in ctx["fds"], (opt, ctx["fds"])


@then("the helper is killed by SIGKILL between 1 and 6 seconds later")
def _t_killed(ctx):
    """The worker's status is SIGKILL, after the 1 s grace and within 5 s of it."""
    status = ctx["a"].proc.wait(timeout=6)
    after = time.monotonic() - ctx["t0"]
    assert status == -signal.SIGKILL
    assert 1.0 <= after < 6.0, after


@then("the helper has exited with status 0 within 5 seconds")
def _t_exited5(ctx):
    """The worker exited normally (by itself) within 5 s of emfdtd's death."""
    assert ctx["a"].proc.wait(timeout=5) == 0
    assert time.monotonic() - ctx["t0"] < 5.0


@then("the helper has exited with status 0 within 10 seconds")
def _t_exited10_ok(ctx):
    """The worker exited normally (by itself) within 10 s of emfdtd's death (3 s of kernel left at most)."""
    assert ctx["a"].proc.wait(timeout=10) == 0
    assert time.monotonic() - ctx["t0"] < 10.0


@then("the watcher said it killed the helper")
def _t_said_killed(ctx):
    """Its message on stderr (read to end of file by the step before)."""
    assert b"still runs after 1 s: killing it" in ctx["stderr"], ctx["stderr"]


@then("the watcher said the helper exited by itself")
def _t_said_itself(ctx):
    """Its message on stderr, and no kill."""
    assert b"exited by itself" in ctx["stderr"], ctx["stderr"]
    assert b"killing it" not in ctx["stderr"], ctx["stderr"]


@then("its watcher has exited within 5 seconds")
def _t_watcher_gone(ctx):
    """The helper's stderr reaches end of file (the watcher held it) within 5 s."""
    _read_stderr(ctx, until=None, timeout=5.0)


@then("the reply pipe closes between 1 and 5 seconds after the request")
def _t_deadline_time(ctx):
    """The deadline fired after its 1 s, and not much later."""
    assert 1.0 <= ctx["elapsed"] < 5.0, ctx["elapsed"]


@then("the helper exited with status 1 having printed the timeout and the hung call")
def _t_deadline_trace(ctx):
    """faulthandler's _exit(1), its "Timeout" line and the hook's frame on stderr."""
    assert ctx["a"].proc.wait(timeout=5) == 1
    _read_stderr(ctx, until=None, timeout=5.0)
    text = ctx["stderr"].decode(errors="replace")
    assert "Timeout (0:00:01)" in text, text
    assert "hold_gil" in text, text


# ---- the card's unload after serving (quiesce.finalize_devices) ------------------------------------


@given(parsers.parse("a helper on the reference device with the test hook {hook}"))
def _g_hook_unload(ctx, kernel_cache, hook):
    """A reference helper with the test hook `hook` ("none": no hook)."""
    env = None if hook == "none" else {W.HOOK_VARIABLE: hook, W.TESTING_VARIABLE: "1"}
    _start(ctx, kernel_cache, env)


@then(parsers.parse("the helper exited with status {status:d} within 10 seconds"))
def _t_status(ctx, status):
    """The helper's exit status (negative: the signal that ended it)."""
    assert ctx["a"].proc.wait(timeout=10) == status


class _FakeDevice:
    """A stand-in for one of tinygrad's opened devices: finalize() records its name, raising when told to."""

    def __init__(self, name, log, fails):
        """`log` collects the finalized names in order; `fails` makes finalize raise (an RPC timeout)."""
        self.name, self.log, self.fails = name, log, fails

    def finalize(self):
        """Records the call, then raises when this device was told to fail."""
        self.log.append(self.name)
        if self.fails:
            raise RuntimeError("Timeout waiting for RPC response")


class _Opened(list):
    """The opened names in a fixed order (a set's order is not), with set's discard."""

    def discard(self, x):
        """Removes `x` if present."""
        if x in self:
            self.remove(x)


class _FakeDeviceTable:
    """A stand-in for tinygrad's Device: the opened names and a lookup by name."""

    def __init__(self, devices):
        """`devices`: {name: _FakeDevice}, all opened, in sorted order."""
        self.devices = devices
        self._opened_devices = _Opened(sorted(devices))

    def __getitem__(self, name):
        """The device called `name`."""
        return self.devices[name]


@given("a stand-in for tinygrad's device module with two opened devices, the second of which fails to unload")
def _g_fake_tinygrad(ctx):
    """A module-like object whose Device holds NV:0 (unloads) and NV:1 (raises)."""
    import types

    log = []
    table = _FakeDeviceTable(
        {"NV:0": _FakeDevice("NV:0", log, False), "NV:1": _FakeDevice("NV:1", log, True)}
    )
    ctx["modules"] = {"tinygrad.device": types.SimpleNamespace(Device=table)}
    ctx["log"], ctx["table"] = log, table


@when("the helper's unload runs")
def _w_unload(ctx):
    """quiesce.finalize_devices with the stand-in modules, keeping what it said."""
    from tinygpu_helper import quiesce as Q

    ctx["said"] = []
    ctx["ok"] = Q.finalize_devices(ctx["said"].append, None, modules=ctx["modules"])


@when("the helper's unload runs with no tinygrad device module")
def _w_unload_none(ctx):
    """finalize_devices with no tinygrad module loaded (the reference device)."""
    ctx["modules"] = {}
    _w_unload(ctx)


@then("both devices were finalized, in order, and the unload says it failed")
def _t_both_finalized(ctx):
    """NV:0 then NV:1 finalized; False, with the RPC timeout logged."""
    assert ctx["log"] == ["NV:0", "NV:1"], ctx["log"]
    assert ctx["ok"] is False and any("Timeout waiting for RPC response" in s for s in ctx["said"]), ctx[
        "said"
    ]


@then("no device is left for tinygrad's atexit handler")
def _t_none_left(ctx):
    """Device._opened_devices is empty, so tinygrad's atexit lambda finalizes nothing a second time."""
    assert list(ctx["table"]._opened_devices) == [], ctx["table"]._opened_devices


@then("the unload succeeds")
def _t_unload_ok(ctx):
    """True, nothing said."""
    assert ctx["ok"] is True and ctx["said"] == [], ctx["said"]
