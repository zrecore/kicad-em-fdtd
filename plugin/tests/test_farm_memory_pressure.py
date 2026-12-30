"""Steps for features/farm_memory_pressure.feature: the scheduler's memory-pressure rule and the memory guard
(memguard.py), with the system's readings replaced by values the scenario sets."""

import io
import sys
import threading

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from emfdtd_plugin.farm import memguard
from emfdtd_plugin.farm.scheduler import Scheduler

scenarios("features/farm_memory_pressure.feature")
GIB = 1 << 30
DEV = {"uuid": "g1", "name": "GPU g1", "driver": "d", "mcells_per_s": 1000.0, "ok": True}


class FakeReadings(memguard.Readings):
    """Readings the scenario sets: `lvl` (a level word) and `gib` (available GiB)."""

    def __init__(self, lvl, gib):
        """Starts at level `lvl` with `gib` GiB available."""
        super().__init__(level=lambda: self.lvl, available=lambda: self.gib * GIB)
        self.lvl, self.gib = lvl, gib


class FakeWatch:
    """A watch the scenario drives: `armed` is set each time the guard installs its listener."""

    def __init__(self):
        """No listener yet."""
        self._on_change = lambda _lvl: None
        self.armed = threading.Event()
        self.arms = 0

    @property
    def on_change(self):
        """The guard's listener."""
        return self._on_change

    @on_change.setter
    def on_change(self, fn):
        """The guard installs a listener: count it and wake the scenario's driver."""
        self._on_change = fn
        self.arms += 1
        self.armed.set()

    def stop(self):
        """Nothing to stop."""


@pytest.fixture
def ctx():
    """The scheduler under test, its clock, and what the guard scenarios record."""
    return {"s": Scheduler(), "now": 1000.0}


def _hello(ctx, level):
    """Worker "box": one GPU, checkpoints, 20 GiB of RAM available and `level` (None: no level)."""
    host = {"available_bytes": 20 * GIB, "total_bytes": 32 * GIB}
    if level is not None:
        host["pressure"] = level
    ctx["s"].worker_hello("box", [dict(DEV)], ctx["now"], max_minutes=45, features=("checkpoint",), host=host)


@given(parsers.parse("a worker with a GPU and 20 GiB of RAM available at memory pressure {level}"))
def _worker_at(ctx, level):
    _hello(ctx, level)


@given("a worker with a GPU and 20 GiB of RAM available that reports no pressure level")
def _worker_no_level(ctx):
    _hello(ctx, None)


@when("a job is submitted")
def _submit(ctx):
    job = ctx["s"].submit("client:alice", {}, "0" * 64, 10, "j", ctx["now"])
    ctx["s"].input_received(job.id)
    ctx["job"] = job
    ctx["offers"] = ctx["s"].next_offers(ctx["now"])


@when(parsers.parse("the worker's heartbeat says memory pressure {level}"))
def _heartbeat(ctx, level):
    ctx["now"] += 1
    host = {"available_bytes": 20 * GIB, "total_bytes": 32 * GIB, "pressure": level}
    ctx["s"].heartbeat("box", [dict(DEV)], ctx["now"], host=host)
    ctx["offers"] = ctx["s"].next_offers(ctx["now"])


@when("the job is running on the worker")
def _running(ctx):
    assert [o[0] for o in ctx["offers"]] == [ctx["job"]]
    assert ctx["job"].attempts == 1


@when(parsers.parse("the worker pauses it at step {step:d} for memory pressure"))
def _pause(ctx, step):
    ctx["now"] += 1
    assert ctx["s"].pause(ctx["job"].id, ctx["job"].lease, step, "memory", ctx["now"])


@then(parsers.parse("the job is not offered and its reason names memory pressure {level} on box"))
def _not_offered_reason(ctx, level):
    assert ctx["offers"] == []
    reason = ctx["s"]._wait_reason(ctx["job"])  # as `queue` shows it
    assert f"memory pressure {level} on box" in reason, reason


@then("the job is not offered")
def _not_offered(ctx):
    assert ctx["offers"] == []


@then("the job is offered to the GPU")
def _offered(ctx):
    assert [(o[0], o[1]) for o in ctx["offers"]] == [(ctx["job"], "box")]


@then(parsers.parse("the job is offered to the GPU to resume from step {step:d}"))
def _offered_resume(ctx, step):
    _offered(ctx)
    assert ctx["job"].resume and ctx["job"].ckpt["step"] == step


@then("the job is queued, held on box, its attempts are 0 and its reason names memory pressure")
def _held(ctx):
    job = ctx["job"]
    assert job.state == "queued" and job.hold_worker == "box" and job.attempts == 0
    assert "memory pressure" in job.reason and "box" in job.reason, job.reason


# --- the guard ---------------------------------------------------------------------------------------------


@given(parsers.parse("the guard reads memory pressure {level} with {gib:g} GiB available"))
def _guard_reads(ctx, level, gib):
    ctx["readings"] = FakeReadings(level, gib)
    ctx["watch"] = FakeWatch()
    ctx["out"] = io.StringIO()


def _py(code):
    """A command that runs `code` in this Python."""
    return [sys.executable, "-c", code]


def _guard(ctx, argv, drive=None):
    """Runs the guard's main on `argv`; `drive(ctx)` runs on a thread once the guard has armed its watch."""
    if drive:
        threading.Thread(target=drive, args=(ctx,), daemon=True).start()
    ctx["rc"] = memguard.main(argv, readings=ctx["readings"], watch=ctx["watch"], out=ctx["out"])


def _level_after_arming(level, arms=1):
    """A driver that sets the level and tells the guard once it has installed its `arms`-th listener."""

    def drive(ctx):
        """Waits for the listener, then changes the level."""
        w = ctx["watch"]
        while w.arms < arms:
            w.armed.wait(5)
            w.armed.clear()
        threading.Event().wait(0.3)  # the command is running by now
        ctx["readings"].lvl = level
        w.on_change(level)

    return drive


@when(parsers.parse("the guard runs a command that exits with {code:d}"))
def _exits(ctx, code):
    _guard(ctx, ["--", *_py(f"import sys; sys.exit({code})")])


@when("the guard is asked to start a command")
def _ask(ctx, tmp_path):
    ctx["marker"] = tmp_path / "started"
    _guard(ctx, ["--", *_py(f"open({str(ctx['marker'])!r}, 'w').close()")])


@when(parsers.parse("the guard is asked to start a command that needs {gib:g} GiB"))
def _ask_needs(ctx, tmp_path, gib):
    ctx["marker"] = tmp_path / "started"
    _guard(ctx, ["--min-available-gib", str(gib), "--", *_py(f"open({str(ctx['marker'])!r}, 'w').close()")])


@when(parsers.parse("the guard runs a command that sleeps while the level goes to {level}"))
def _sleeps(ctx, tmp_path, level):
    ctx["marker"] = tmp_path / "terminated"
    # like the solver: on SIGTERM it leaves a mark and exits 75; left alone it ends by itself after 2 s
    mark = f"open({str(ctx['marker'])!r}, 'w').close()"
    code = (
        "import signal, sys, time\n"
        f"signal.signal(signal.SIGTERM, lambda *_: ({mark}, sys.exit(75)))\n"
        "time.sleep(2)\n"
    )
    _guard(ctx, ["--grace", "10", "--", *_py(code)], _level_after_arming(level))


@when("a waiting guard is asked to start a command and the level goes to normal")
def _waiting(ctx, tmp_path):
    ctx["marker"] = tmp_path / "started"
    _guard(
        ctx,
        ["--wait", "--", *_py(f"open({str(ctx['marker'])!r}, 'w').close()")],
        _level_after_arming("normal"),
    )


@then(parsers.parse("the guard returns {code:d} and printed no stop"))
def _returns(ctx, code):
    assert ctx["rc"] == code
    assert "stopping" not in ctx["out"].getvalue()


@then(parsers.parse("the guard returns 3 without starting it, naming {what}"))
def _refused(ctx, what):
    assert ctx["rc"] == memguard.EXIT_REFUSED
    assert not ctx["marker"].exists()
    assert what in ctx["out"].getvalue(), ctx["out"].getvalue()


@then("the command finishes on its own and the guard printed a warning")
def _finished(ctx):
    assert ctx["rc"] == 0 and not ctx["marker"].exists()
    assert "memory pressure warn" in ctx["out"].getvalue()


@then("the command was stopped by SIGTERM and the guard returns 76")
def _stopped(ctx):
    assert ctx["marker"].exists()
    assert ctx["rc"] == memguard.EXIT_STOPPED
    assert "memory pressure critical" in ctx["out"].getvalue()


@then("the guard returns 0 after starting it")
def _started(ctx):
    assert ctx["rc"] == 0 and ctx["marker"].exists()


@then(parsers.parse("{jobs:d} jobs of 1.5 GiB fit with 2 GiB kept back and at most 8"))
def _jobs(ctx, jobs):
    assert memguard.job_count(ctx["readings"], 1.5, 2.0, 8) == jobs


# --- the worker --------------------------------------------------------------------------------------------


class FakeSolver:
    """A running solver as the worker holds it: records a kill."""

    def __init__(self):
        """Not killed yet."""
        self.killed = False

    def kill_tree(self):
        """Records the kill."""
        self.killed = True


@given("a worker running job A, which writes checkpoints, and job B, which does not")
def _worker_two_jobs(ctx, tmp_path):
    from emfdtd_plugin.farm.worker import Worker

    w = Worker({}, "", 0, sys.executable, tmp_path / "work", [], no_lock=True)
    (tmp_path / "ckpt-a").mkdir()
    w.running = {"A": FakeSolver(), "B": FakeSolver()}
    w._ckpt_dirs = {"A": tmp_path / "ckpt-a"}
    sent = []

    async def send(_writer, msg):
        """Records what the worker would send the coordinator."""
        sent.append(msg)

    w._send = send
    w._ctl_writer = object()
    ctx.update(worker=w, ckpt_a=tmp_path / "ckpt-a", sent=sent)


@when(parsers.parse("the worker's memory watch reports {level}"))
def _worker_level(ctx, level):
    import asyncio

    async def go():
        """Hands the level to the worker inside a loop, as the watch does, and lets its sends run."""
        ctx["worker"]._on_pressure(level)
        await asyncio.sleep(0)

    asyncio.run(go())


@then("job A's stop file is written and the job will be reported paused for memory")
def _a_paused(ctx):
    w = ctx["worker"]
    assert (ctx["ckpt_a"] / "stop").read_text() == "stop\n"
    assert not w.running["A"].killed
    assert w._pause_why("A" in w._memory_paused, False) == "memory"


@then("job B's solver is killed and the job will be reported for a retry, naming memory pressure")
def _b_retried(ctx):
    w = ctx["worker"]
    assert w.running["B"].killed
    msg = w._killed_message("B", "lease-b")
    assert msg["type"] == "fail" and msg["retry"] is True and "memory pressure" in msg["reason"]
    assert w._killed_message("B", "lease-b")["type"] == "stopped"  # only once: a later kill is a cancel


@then("no stop file is written, no solver is killed, and a heartbeat went out at once")
def _warn_nothing(ctx):
    w = ctx["worker"]
    assert not (ctx["ckpt_a"] / "stop").exists()
    assert not w.running["A"].killed and not w.running["B"].killed
    assert [m["type"] for m in ctx["sent"]] == ["heartbeat"]


# --- the fixes of 2026-12-22 (advisor review) --------------------------------------------------------------


@when("the worker stops it twice for memory pressure without a checkpoint")
def _stopped_twice(ctx):
    _stop_n(ctx, 2)


@when(parsers.parse("the worker stops it {n:d} times for memory pressure without a checkpoint"))
def _stopped_n(ctx, n):
    _stop_n(ctx, n)


def _stop_n(ctx, n):
    """The worker stops the running job `n` times at critical (no checkpoint); each time it is offered again
    unless the scheduler gave up on it."""
    s = ctx["s"]
    assert [o[0] for o in ctx["offers"]] == [ctx["job"]]  # running since the submit
    for i in range(n):
        if i:  # queued again after the first stop: offered again
            ((job, _w, _d),) = s.next_offers(ctx["now"])
            assert job is ctx["job"]
        job = ctx["job"]
        ctx["now"] += 1
        reason = "stopped at critical memory pressure on this worker (it writes no checkpoint); queued again"
        assert s.fail(job.id, job.lease, reason, ctx["now"], retry=True, memory=True)


@then("the job is queued, not failed, and its attempts are 0")
def _queued_not_failed(ctx):
    assert ctx["job"].state == "queued" and ctx["job"].attempts == 0, (ctx["job"].state, ctx["job"].reason)


@when("the hold time passes while the worker keeps reporting critical")
def _hold_passes(ctx):
    s = ctx["s"]
    ctx["now"] += s.hold_s + 10
    host = {"available_bytes": 20 * GIB, "total_bytes": 32 * GIB, "pressure": "critical"}
    s.heartbeat("box", [dict(DEV)], ctx["now"], host=host)
    s.expire(ctx["now"])
    ctx["offers"] = s.next_offers(ctx["now"])
    assert ctx["offers"] == []


def _tick_at(ctx, t):
    """Moves the clock to `t`; box, when online, says it is alive (at normal pressure, its GPU as busy as it
    is); then one expire pass."""
    s = ctx["s"]
    ctx["now"] = t
    if (s.workers.get("box") or {}).get("online"):
        _beat(ctx, "normal")
    s.expire(t)


def _beat(ctx, level):
    """box says it is alive at `level`, its GPU ok unless the scenario made it unavailable."""
    host = {"available_bytes": 20 * GIB, "total_bytes": 32 * GIB, "pressure": level}
    ctx["s"].heartbeat("box", [dict(DEV, ok=ctx.get("dev_ok", True))], ctx["now"], host=host)


@then(
    parsers.parse(
        "the job is still held on box with its checkpoint at step {step:d} just before the hold time passes "
        "again"
    )
)
def _held_before_bound(ctx, step):
    """One second before the hold time has passed since the pressure stopped protecting the hold (a blip or
    the level falling): still held for box, its checkpoint kept and no discard sent. When bob's job runs,
    it still has the GPU (so the held job could not have resumed in the meantime)."""
    s, job = ctx["s"], ctx["job"]
    _tick_at(ctx, ctx["since"] + s.hold_s - 1)
    if "other" in ctx:
        assert ctx["other"].state == "running"
        assert s.workers["box"]["devices"]["g1"]["busy"] == ctx["other"].id
    assert job.state == "queued" and job.hold_worker == "box" and job.resume, job.reason
    assert job.ckpt and job.ckpt["step"] == step, job.ckpt
    assert ("box", job.id) not in s.take_discards()


@when(parsers.parse("the worker comes back at memory pressure normal with its checkpoint at step {step:d}"))
def _worker_back(ctx, step):
    """box connects again, normal pressure, listing the job's checkpoint; then a placement pass."""
    s = ctx["s"]
    ctx["now"] += 1
    host = {"available_bytes": 20 * GIB, "total_bytes": 32 * GIB, "pressure": "normal"}
    held = [{"job": ctx["job"].id, "step": step, "device": "g1"}]
    s.worker_hello(
        "box", [dict(DEV)], ctx["now"], max_minutes=45, features=("checkpoint",), checkpoints=held, host=host
    )
    ctx["offers"] = s.next_offers(ctx["now"])


@when("the coordinator restarts and its first check runs before the worker reconnects")
def _coordinator_restart(ctx):
    """The queue goes through snapshot() and restore() into a new scheduler (as jobs.json does), which knows
    no worker yet; its first expire() pass runs at once."""
    rows = ctx["s"].snapshot()
    ctx["now"] += 5
    again = Scheduler()
    again.restore(rows, ctx["now"])
    ctx["s"], ctx["job"] = again, again.jobs[ctx["job"].id]
    again.expire(ctx["now"])
    ctx["since"] = ctx["now"]


@when("the macOS memory event arrives with the flags of warn and critical together")
def _coalesced(ctx):
    seen = []
    watch = memguard.Watch(seen.append, ctx["readings"])
    watch._dispatch_event(0x2 | 0x4)  # DISPATCH_MEMORYPRESSURE_WARN | CRITICAL: a mask, not a level
    ctx["seen"] = seen


@then("the watch reports critical")
def _reports_critical(ctx):
    assert ctx["seen"] == ["critical"]


@then("the watch reports critical, then normal")
def _reports_critical_then_normal(ctx):
    assert ctx["seen"] == ["critical", "normal"]


@given("a watch whose macOS source was armed and then stopped")
def _armed_then_stopped(ctx, monkeypatch):
    seen = []
    watch = memguard.Watch(seen.append, FakeReadings("critical", 8))
    tokens = []

    def fake_arm(on_mask):
        """Registers the watch's handler under a token as _darwin_arm does, without a real source."""
        with memguard._DarwinSources.lock:
            token = next(memguard._DarwinSources.tokens)
            memguard._DarwinSources.entries[token] = (None, on_mask)
        tokens.append(token)
        return token

    monkeypatch.setattr(memguard, "_darwin_arm", fake_arm)
    monkeypatch.delenv("EMFDTD_MEMORY_PRESSURE")
    monkeypatch.setattr(memguard.sys, "platform", "darwin")
    assert watch.start().startswith("macOS memory-pressure events")
    watch.stop()
    assert tokens and tokens[0] not in memguard._DarwinSources.entries  # forgotten at stop
    watch.emit("critical")  # after stop: nothing is passed on
    ctx.update(seen=seen, token=tokens[0])


@when("a late event for that source arrives after a garbage collection")
def _late_event(ctx):
    import gc

    gc.collect()
    memguard._darwin_event(ctx["token"])  # what the shared trampoline does for a cancelled source


@then("the watch reports nothing")
def _reports_nothing(ctx):
    assert ctx["seen"] == []


@given("a watch that last passed on normal")
def _watch_at_normal(ctx):
    seen = []
    readings = FakeReadings("normal", 8)
    watch = memguard.Watch(seen.append, readings)
    watch._last = "normal"  # what start() records before the backstop runs
    ctx.update(watch=watch, readings=readings, seen=seen)


@when("the level becomes critical with no event and the backstop reads it twice")
def _backstop_critical(ctx):
    ctx["readings"].lvl = "critical"
    ctx["watch"]._backstop_once()
    ctx["watch"]._backstop_once()


@when("the level becomes normal with no event and the backstop reads it")
def _backstop_normal(ctx):
    ctx["readings"].lvl = "normal"
    ctx["watch"]._backstop_once()


@when("the macOS memory event for warn arrives while the level is warn")
def _event_warn(ctx):
    ctx["readings"].lvl = "warn"
    ctx["watch"]._dispatch_event(0x2)


@when("the backstop reads the level")
def _backstop_read(ctx):
    ctx["watch"]._backstop_once()


@then("the watch reports warn")
def _reports_warn(ctx):
    assert ctx["seen"] == ["warn"]


@given("a macOS watch started at memory pressure normal, reading the level every 0.05 s")
def _started_watch(ctx, monkeypatch):
    seen, got = [], threading.Event()
    readings = FakeReadings("normal", 8)

    def on_change(level):
        """Records a level and wakes the scenario."""
        seen.append(level)
        got.set()

    def fake_arm(on_mask):
        """Registers the handler under a token as _darwin_arm does, without a real source."""
        with memguard._DarwinSources.lock:
            token = next(memguard._DarwinSources.tokens)
            memguard._DarwinSources.entries[token] = (None, on_mask)
        return token

    monkeypatch.setattr(memguard, "_darwin_arm", fake_arm)
    monkeypatch.setattr(memguard, "BACKSTOP_SECONDS", 0.05)
    monkeypatch.delenv("EMFDTD_MEMORY_PRESSURE")
    monkeypatch.setattr(memguard.sys, "platform", "darwin")
    watch = memguard.Watch(on_change, readings)
    assert "every 0.05 s" in watch.start()
    ctx.update(watch=watch, readings=readings, seen=seen, got=got)


@when("the level becomes critical with no event")
def _critical_no_event(ctx):
    ctx["readings"].lvl = "critical"


@then("the started watch reports critical within 2 s")
def _started_reports(ctx):
    try:
        assert ctx["got"].wait(2.0), "the backstop thread passed nothing on"
        assert ctx["seen"] == ["critical"], ctx["seen"]
    finally:
        ctx["watch"].stop()


@when("a watch is started")
def _start_watch(ctx):
    ctx["how"] = memguard.Watch(lambda _lvl: None).start()  # conftest makes a real arm fail the test


@then("it says the level is fixed and no source was armed")
def _fixed_level(ctx):
    assert ctx["how"] == "nothing: EMFDTD_MEMORY_PRESSURE fixes the level", ctx["how"]


@when(parsers.parse("the worker's next heartbeat reads memory pressure {level}"))
def _next_heartbeat(ctx, monkeypatch, level):
    import asyncio

    monkeypatch.setenv("EMFDTD_MEMORY_PRESSURE", level)

    async def go():
        """One heartbeat's level handling inside a loop, as _beat does, and lets its sends run."""
        w = ctx["worker"]
        msg = w._heartbeat_message()
        assert msg["host"].get("pressure") == level, msg["host"]
        w._heartbeat_level(msg)
        await asyncio.sleep(0)

    asyncio.run(go())


@when("job A's stop file is removed")
def _remove_stop(ctx):
    (ctx["ckpt_a"] / "stop").unlink()


@when("job A's solver has not left when its time is up")
def _a_overstays(ctx):
    w = ctx["worker"]
    w._kill_if_running("A", w.running["A"])


@then("job A's solver is killed and the job will be reported for a retry for memory")
def _a_retried(ctx):
    _retried(ctx, "A")


def _retried(ctx, job):
    """Job `job`'s solver was killed and the coordinator will hear a retry that refunds the attempt."""
    w = ctx["worker"]
    assert w.running[job].killed
    msg = w._killed_message(job, "lease")
    assert msg["type"] == "fail" and msg["retry"] is True and msg["memory"] is True, msg


@when("job C's solver starts")
def _c_starts(ctx, monkeypatch):
    monkeypatch.setenv("EMFDTD_MEMORY_PRESSURE", "critical")  # the level read at that moment, not a cache
    ctx["worker"]._track("C", FakeSolver())


@then("job C's solver is killed and the job will be reported for a retry for memory")
def _c_retried(ctx):
    _retried(ctx, "C")


@given(parsers.parse("this machine reports memory pressure {level}"))
def _machine_level(ctx, monkeypatch, level):
    monkeypatch.setenv("EMFDTD_MEMORY_PRESSURE", level)


@when(parsers.parse('"{line}" is run'))
def _run_line(ctx, monkeypatch, line):
    from emfdtd_plugin.farm import cli

    asked = []

    async def fake(*args, **kwargs):
        """Stands in for client.lock: records that the turn was asked for."""
        asked.append(args)
        return 0

    monkeypatch.setattr(cli.pki, "min_tls", lambda: None)
    monkeypatch.setattr(cli.pki, "load_identity", lambda role: {})
    monkeypatch.setattr(cli.client, "lock", fake)
    monkeypatch.setattr(cli, "_connection", lambda: ("127.0.0.1", 1))
    monkeypatch.setattr(cli.config, "enabled", lambda role: True)
    ctx["rc"] = cli.main(line.split())
    ctx["asked"] = asked


@then("it returns 3 without asking the coordinator for the turn")
def _refused_before_turn(ctx):
    assert ctx["rc"] == memguard.EXIT_REFUSED and ctx["asked"] == []


@then(
    parsers.parse(
        "the job failed and its reason says it was stopped {n:d} times at critical memory pressure on box"
    )
)
def _failed_after_n(ctx, n):
    job = ctx["job"]
    assert job.state == "failed", (job.state, job.reason)
    assert f"stopped {n} times at critical memory pressure on box" in job.reason, job.reason


@then("every solver path reports job B's kill as a retry for memory")
def _all_paths(ctx):
    import inspect

    from emfdtd_plugin.farm import worker as worker_mod

    src = inspect.getsource(worker_mod.Worker)
    # the solve, the dry run and the task each answer a kill with _killed_message, never a bare "stopped"
    assert src.count("self._killed_message(job, lease)") == 3, src.count("self._killed_message(job, lease)")
    _retried(ctx, "B")
