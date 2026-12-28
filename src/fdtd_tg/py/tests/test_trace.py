"""Step definitions for features/trace.feature: the helper's synced phase trace (tinygpu_helper/trace.py),
with a recording sync (it notes how many bytes the file held at each sync) and, for the run scenarios, the
real EngineServer over real pipes on a fake device. No card, GPU or tinygrad is needed."""

import datetime
import json
import os
import struct
import types

import numpy as np
import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from tinygpu_helper import access_guard as G
from tinygpu_helper import devices as D
from tinygpu_helper import protocol as P
from tinygpu_helper import server as S
from tinygpu_helper import trace as T

from support import Run

scenarios("features/trace.feature")


@pytest.fixture
def st(tmp_path, monkeypatch):
    """The scenario's state; no guard installed unless the scenario says so, and the trace closed after."""
    monkeypatch.setattr(G, "CURRENT", None)
    s = {"tmp": tmp_path, "env": {}, "syncs": [], "stderr": []}
    yield s
    T.stop()


def _sync(st):
    """A sync that records the file's size when it is called (what was durable by then)."""

    def sync(fd):
        """Records os.fstat(fd).st_size."""
        st["syncs"].append(os.fstat(fd).st_size)

    return sync


def _start(st):
    """trace.start with the scenario's environment, the recording sync, the scenario's clock (if any) and no
    atexit hook."""
    return T.start(
        environ=st["env"],
        sync=_sync(st),
        say=st["stderr"].append,
        at_exit=False,
        clock=st.get("clock"),
        mode="test",
    )


def _lines(st):
    """The trace file's lines as dicts."""
    return [json.loads(line) for line in st["path"].read_text().splitlines()]


def _phases_after_start(st):
    """The phases after the start line."""
    return [r["phase"] for r in _lines(st)][1:]


# ---- givens --------------------------------------------------------------------------------
@given("EMFDTD_TINYGPU_TRACE is unset")
def _g_unset(st):
    """An environment without it."""
    st["path"] = st["tmp"] / "trace.jsonl"


@given("EMFDTD_TINYGPU_TRACE names a file in the scenario's folder")
def _g_set(st):
    """FILE in the scenario's folder."""
    st["path"] = st["tmp"] / "trace.jsonl"
    st["env"] = {T.ENV: str(st["path"])}


@given("EMFDTD_TINYGPU_TRACE names a file in the scenario's folder, on a clock each STEP moves by 2 seconds")
def _g_clock(st):
    """FILE, and a clock the fake device moves by 2 s per submission."""
    _g_set(st)
    st["now"] = [100.0]
    st["clock"] = lambda: st["now"][0]
    st["tick"] = 2.0


@given("EMFDTD_TINYGPU_TRACE names a file whose writes fail")
def _g_bad(st):
    """A file in a folder that does not exist."""
    st["path"] = st["tmp"] / "missing" / "trace.jsonl"
    st["env"] = {T.ENV: str(st["path"])}


@given(parsers.parse("a card-access guard that has passed {requests:d} requests and added {checks:d} checks"))
def _g_guard(st, monkeypatch, requests, checks):
    """access_guard.CURRENT with those counters."""
    guard = G.AccessGuard((6, 7))
    guard.requests, guard.checks = requests, checks
    monkeypatch.setattr(G, "CURRENT", guard)


# ---- whens ---------------------------------------------------------------------------------
@when("the helper starts its trace and passes three phases")
def _w_three(st):
    """start, then phases a, b and c."""
    st["started"] = _start(st)
    for name in ("a", "b", "c"):
        T.phase(name, n=name)


@when("the helper's trace finishes at exit")
def _w_finish(st):
    """What the atexit hook runs."""
    T.finish()


class FakeCardDevice(D.Device):
    """A helper device for EngineServer: host buffers; run() notes what the trace file held, and raises at the
    `fail_at`-th call."""

    backend = "fake"

    def __init__(self, st, fail_at=None):
        """Run number `fail_at` (1-based) raises a device fault."""
        self.st, self.fail_at, self.runs = st, fail_at, 0

    def alloc(self, nbytes, host=False):
        """A zeroed bytearray."""
        return bytearray(max(int(nbytes), 4))

    def write(self, handle, data, offset=0):
        """Copies bytes in."""
        b = bytes(memoryview(data).cast("B"))
        handle[offset : offset + len(b)] = b

    def read(self, handle, nbytes):
        """The first nbytes."""
        return bytes(handle[: int(nbytes)])

    def run(self, launches):
        """Counts the submission; keeps the trace's phases and synced size at the first one."""
        self.runs += 1
        if "tick" in self.st:
            self.st["now"][0] += self.st["tick"]
        if self.runs == 1:
            self.st["at_first_run"] = ([r["phase"] for r in _lines(self.st)], list(self.st["syncs"]))
        if self.runs == self.fail_at:
            raise RuntimeError("Device fault detected")


def _requests(steps):
    """HELLO, INIT of a small synthetic run (no CPML) and `steps` STEPs."""
    run = Run(nn=(6, 5, 4), pml=0)
    words = run.port_table()
    out = [(P.HELLO, b""), (P.INIT, run.init_payload())]
    for s in range(steps):
        out.append((P.STEP, struct.pack("<I", 1) + run.waveform(words, s, 1).astype(np.float32).tobytes()))
    return out


def _serve(st, requests, fail_at=None):
    """One EngineServer on the fake device over real pipes, `requests` written first and the pipe then
    closed."""
    _start(st)
    c2h_r, c2h_w = os.pipe()
    h2c_r, h2c_w = os.pipe()
    for code, payload in requests:
        P.write_request(c2h_w, code, 0, payload)
    os.close(c2h_w)
    try:
        S.EngineServer(FakeCardDevice(st, fail_at)).serve(c2h_r, h2c_w)
    finally:
        os.close(h2c_w)
        while True:
            try:
                P.read_frame(h2c_r)
            except EOFError:
                break
        os.close(c2h_r)
        os.close(h2c_r)


@when("a helper serves a run of two STEPs and emfdtd sends QUIT")
def _w_run_ok(st):
    """HELLO, INIT, two STEPs, QUIT."""
    _serve(st, _requests(2) + [(P.QUIT, b"")])


@when("a helper serves a run of eight STEPs and emfdtd sends QUIT")
def _w_run_eight(st):
    """HELLO, INIT, eight one-step STEPs, QUIT."""
    _serve(st, _requests(8) + [(P.QUIT, b"")])


@when(parsers.parse('a helper serves a run whose first STEP fails on the card with "{message}"'))
def _w_run_fails(st, message):
    """HELLO, INIT, one STEP whose submission raises."""
    _serve(st, _requests(1), fail_at=1)


@when("a helper's request pipe is closed with no request")
def _w_eof(st):
    """The client goes away."""
    _serve(st, [])


# ---- thens ---------------------------------------------------------------------------------
@then("no trace file was created and no sync was made")
def _t_nothing(st):
    """Unset: nothing at all."""
    assert st["started"] is None and not st["path"].exists() and st["syncs"] == []


@then("the file holds the lines start, a, b, c and exit, in that order, each a JSON object")
def _t_order(st):
    """In order."""
    assert [r["phase"] for r in _lines(st)] == ["start", "a", "b", "c", "exit"]


@then("each line was synced as soon as it was written")
def _t_synced(st):
    """One sync per line, each when the file ended with that line."""
    text = st["path"].read_bytes()
    ends = [i + 1 for i, ch in enumerate(text) if ch == ord("\n")]
    assert st["syncs"] == ends, (st["syncs"], ends)


@then("the milliseconds since start never go down and the start line names the helper's pid")
def _t_ms(st):
    """Monotonic, from 0."""
    rows = _lines(st)
    ms = [r["ms"] for r in rows]
    assert ms == sorted(ms) and ms[0] >= 0, ms
    assert rows[0]["pid"] == os.getpid() and rows[0]["mode"] == "test"


@then("every line has a local ISO wall-clock time with its UTC offset")
def _t_wall(st):
    """ "wall" parses as an ISO time with an offset (local time, so a freeze can be matched to other logs)."""
    for r in _lines(st):
        when_ = datetime.datetime.fromisoformat(r["wall"])
        assert when_.utcoffset() is not None, r


@then(parsers.parse("the progress lines count {a:d} and {b:d} steps"))
def _t_progress(st, a, b):
    """Steps submitted before each progress line."""
    assert [r["steps"] for r in _lines(st) if r["phase"] == "progress"] == [a, b], _lines(st)


@then("a full sync of that file uses F_FULLFSYNC when fcntl has it, and os.fsync when it does not")
def _t_full_sync(st, monkeypatch):
    """Both branches, with recorders standing in for the system calls."""
    calls = []
    fd = os.open(st["path"], os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        fake = types.SimpleNamespace(F_FULLFSYNC=51, fcntl=lambda f, op: calls.append(("fcntl", op)))
        monkeypatch.setattr(T, "fcntl", fake)
        monkeypatch.setattr(T.os, "fsync", lambda f: calls.append(("fsync",)))
        T.full_sync(fd)
        monkeypatch.setattr(T, "fcntl", types.SimpleNamespace(fcntl=fake.fcntl))  # no F_FULLFSYNC
        T.full_sync(fd)
    finally:
        os.close(fd)
    assert calls == [("fcntl", 51), ("fsync",)], calls


@then("every line carries the guard's counters")
def _t_guard_every(st):
    """The counters under "guard"."""
    assert all(r["guard"]["requests"] == 7 and r["guard"]["checks"] == 3 for r in _lines(st)), _lines(st)


@then(parsers.parse("the line before exit is guard_stats with {requests:d} requests and {checks:d} checks"))
def _t_guard_stats(st, requests, checks):
    """The exit's own counters line."""
    rows = _lines(st)
    assert [r["phase"] for r in rows][-2:] == ["guard_stats", "exit"]
    assert rows[-2]["requests"] == requests and rows[-2]["checks"] == checks


@then(parsers.parse("the trace's phases after start are {names}"))
def _t_phases(st, names):
    """The phases after start, in order ("a, b and c")."""
    want = [n.strip() for n in names.replace(" and ", ", ").split(",")]
    assert _phases_after_start(st) == want, _lines(st)


@then("first_submit was synced before the device was asked to run anything")
def _t_before_run(st):
    """At the first run() the file already ended with first_submit, synced."""
    phases, syncs = st["at_first_run"]
    assert phases[-1] == "first_submit", phases
    lines = st["path"].read_bytes().splitlines(keepends=True)
    assert syncs[-1] == sum(len(line) for line in lines[: len(phases)]), (syncs, phases)


@then(parsers.parse('the device_error line names the request and "{text}"'))
def _t_device_error(st, text):
    """The request and the error."""
    row = _lines(st)[-1]
    assert row["phase"] == "device_error" and row["request"] == "STEP" and text in row["error"], row


@then("the helper went on, and said once on stderr that the trace could not be written")
def _t_bad(st):
    """No exception; one line."""
    assert st["started"] is None
    assert len(st["stderr"]) == 1 and "trace" in st["stderr"][0], st["stderr"]
