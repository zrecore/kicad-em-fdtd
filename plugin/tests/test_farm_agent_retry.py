"""Steps for farm_agent_retry.feature: the doctor's fix for an unreachable coordinator (the macOS Local
Network permission) and the worker's reconnect pauses and log lines. Every errno is simulated and every pause
goes to a fake clock: nothing here touches the network or waits."""

import asyncio
import contextlib
import io
import json
import sys

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from emfdtd_plugin.farm import agent, config, netdiag, pki
from emfdtd_plugin.farm.worker import RECONNECT_CAP_S, Backoff, Worker, WorkerRefused
from farm_stub.paths import STUB

scenarios("features/farm_agent_retry.feature")

TEST_NET = "192.0.2.1"  # RFC 5737 documentation address: never contacted (the probe and session are fakes)
MESSAGES = {
    65: "No route to host",
    51: "Network is unreachable",
    64: "Host is down",
    61: "Connection refused",
}


@pytest.fixture
def ctx():
    """What one scenario's steps share."""
    return {}


def _numbers(text):
    """A comma-separated list of numbers in a step ("0.9, 1.8, 27") as floats."""
    return [float(x) for x in text.split(",")]


# --- the doctor ---------------------------------------------------------------------------------------


@given("a farm home that is enrolled with a coordinator address")
def _enrolled():
    """A worker identity, the worker role and a coordinator address in the test's own farm folder (conftest
    moved it); the address is a documentation one and the probe is replaced, so nothing connects."""
    pki.init_ca()
    pki.save_identity("worker", pki.issue("worker", "box"))
    config.set_enabled("worker", True)
    (config.home() / "coordinator.json").write_text(json.dumps({"host": TEST_NET, "port": 7420}))


@when(parsers.parse("the coordinator probe fails with errno {err:d} on {platform}"))
def _probe_fails(ctx, monkeypatch, err, platform):
    """The doctor's probe stands in for a connection that failed with `err`, and the doctor judges the fix for
    `platform`."""

    async def probe(host, port, bundle, timeout=5.0):
        """Stands in for agent._probe: unreachable with the simulated errno."""
        return "unreachable", f"OSError: [Errno {err}] {MESSAGES.get(err, 'error')}", err

    monkeypatch.setattr(agent, "_probe", probe)
    monkeypatch.setattr(netdiag, "current_platform", lambda: platform)
    ctx["report"] = agent.doctor()


def _coordinator_check(ctx):
    """The coordinator check of the doctor's report."""
    return {c["id"]: c for c in ctx["report"]["checks"]}["coordinator"]


@then(parsers.parse("the coordinator check fails and its fix {verdict} the Local Network permission"))
def _fix_verdict(ctx, verdict):
    check = _coordinator_check(ctx)
    assert check["ok"] is False, check
    assert netdiag.BASE_FIX in check["fix"], check
    assert ("Local Network" in check["fix"]) == (verdict == "names"), check


@then("the coordinator check's fix names the agent's Python")
def _fix_names_python(ctx):
    assert sys.executable in _coordinator_check(ctx)["fix"]


@then("it says where the permission is granted")
def _fix_says_where(ctx):
    assert "System Settings > Privacy & Security > Local Network" in _coordinator_check(ctx)["fix"]


@then("it says that a Terminal start working while the start at login fails is the telltale")
def _fix_telltale(ctx):
    fix = _coordinator_check(ctx)["fix"]
    assert "telltale" in fix and "Terminal" in fix and "launchd" in fix, fix


@then(
    'the errno of an OSError without one, whose message says "Multiple exceptions: [Errno 65] No route to '
    'host", is 65'
)
def _errno_from_message():
    assert netdiag.errno_of(OSError("Multiple exceptions: [Errno 65] No route to host")) == 65


@then('the errno of an OSError(65, "No route to host") is 65')
def _errno_attribute():
    assert netdiag.errno_of(OSError(65, "No route to host")) == 65


@then("the errno of a timeout is unknown")
def _errno_timeout():
    assert netdiag.errno_of(asyncio.TimeoutError()) is None


# --- the worker's reconnect loop -----------------------------------------------------------------------


def _worker(tmp_path, platform):
    """A worker with the stub solver that never connects: its session is replaced by the steps, its clock is
    fake, and its random draw is fixed at 0.5 (each pause is 90 % of its step)."""
    w = Worker(
        None,
        TEST_NET,
        7420,
        STUB,
        tmp_path / "work",
        ["stub gpu a"],
        no_lock=True,
        status_file=tmp_path / "status.json",
    )
    w.platform = platform
    w.backoff = Backoff(rng=lambda: 0.5)
    return w


def _install(ctx, w, fail):
    """Give the worker a fake session (each call takes the next behavior from ctx["plan"], else `fail`) and a
    fake sleep that records each pause and stops the loop once ctx["target"] pauses were taken."""
    ctx.update(worker=w, pauses=[], plan=[], target=0, log=io.StringIO())

    async def session(data_hash, solver_version):
        """Stands in for Worker._session."""
        behavior = ctx["plan"].pop(0) if ctx["plan"] else fail
        behavior(w)

    async def sleep(seconds):
        """Stands in for asyncio.sleep: no waiting."""
        ctx["pauses"].append(seconds)
        if len(ctx["pauses"]) >= ctx["target"]:
            w._stop = True

    w._session = session
    w._sleep = sleep


def _raise_errno(err):
    """A session behavior: the connection fails with OSError(err)."""

    def go(_w):
        raise OSError(err, MESSAGES.get(err, "error"))

    return go


def _connect_then_drop(w):
    """A session behavior: it connects (the hello went through) and then the connection breaks."""
    w.connected.set()
    raise ConnectionResetError(54, "Connection reset by peer")


def _refused(w):
    """A session behavior: the coordinator refuses this worker, as it does, after the hello went through."""
    w.connected.set()
    raise WorkerRefused("revoked")


@given(
    parsers.parse(
        "a worker whose coordinator cannot be reached with errno {err:d} on {platform}, with a fake clock"
    )
)
def _unreachable_worker(ctx, tmp_path, err, platform):
    _install(ctx, _worker(tmp_path, platform), _raise_errno(err))


@given("a worker that the coordinator refuses, with a fake clock")
def _refused_worker(ctx, tmp_path):
    _install(ctx, _worker(tmp_path, "linux"), _refused)


def _run(ctx, tries):
    """Run the worker's loop until `tries` more pauses were taken; keep what it printed (its log)."""
    w = ctx["worker"]
    ctx["target"] = len(ctx["pauses"]) + tries
    w._stop = False
    with contextlib.redirect_stdout(ctx["log"]):
        asyncio.run(w.run_forever())


@when(parsers.parse("it has tried {n:d} times"))
@when(parsers.parse("it has tried {n:d} more times"))
def _tried(ctx, n):
    _run(ctx, n)


@when("a session connects and then drops")
def _drop(ctx):
    ctx["plan"].append(_connect_then_drop)
    _run(ctx, 1)


@then(parsers.parse("the pauses were {pauses} seconds"))
def _pauses(ctx, pauses):
    assert ctx["pauses"] == pytest.approx(_numbers(pauses)), ctx["pauses"]


@then(parsers.parse("the last {n:d} pauses were {pauses} seconds"))
def _last_pauses(ctx, n, pauses):
    assert ctx["pauses"][-n:] == pytest.approx(_numbers(pauses)), ctx["pauses"]


@then("the log has one line per try naming the error and the next pause")
def _log_lines(ctx):
    lines = ctx["log"].getvalue().splitlines()
    assert len(lines) == len(ctx["pauses"]), lines
    for line, pause in zip(lines, ctx["pauses"]):
        assert f"cannot reach the coordinator {TEST_NET}:7420" in line, line
        assert "Connection refused" in line and f"next try in {pause:.1f} s" in line, line


@then("no pause is longer than 30 seconds, so agent status still sees a fresh status file")
def _capped(ctx):
    assert RECONNECT_CAP_S <= 30.0 < agent.STATUS_FRESH_S
    assert max(ctx["pauses"]) <= RECONNECT_CAP_S


@then(parsers.parse("the pauses with the random draw at 0 are {pauses} seconds"))
def _draw_zero(pauses):
    b = Backoff(rng=lambda: 0.0)
    assert [b.next() for _ in _numbers(pauses)] == pytest.approx(_numbers(pauses))


@then(
    parsers.parse(
        "the pauses with the random draw just under 1 are each more than 80 percent of {pauses} seconds"
    )
)
def _draw_one(pauses):
    b = Backoff(rng=lambda: 0.999999)
    for step in _numbers(pauses):
        got = b.next()
        assert 0.8 * step < got < step, (got, step)


def _last_error(ctx):
    """The last error the worker wrote into its status file."""
    return json.loads((ctx["worker"].status_file).read_text())["last_error"]


@then("its last error names the errno and the Local Network permission with this Python")
def _last_error_hint(ctx):
    text = _last_error(ctx)
    assert "[Errno 65]" in text and "Local Network" in text and sys.executable in text, text


@then("its log names the Local Network permission")
def _log_hint(ctx):
    assert all("Local Network" in line for line in ctx["log"].getvalue().splitlines())


@then("its last error and log do not mention the Local Network permission")
def _no_hint(ctx):
    assert "Local Network" not in _last_error(ctx)
    assert "Local Network" not in ctx["log"].getvalue()
    assert "[Errno 65]" in _last_error(ctx)
