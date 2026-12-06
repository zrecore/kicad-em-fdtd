"""Soonest-finish placement and quick checks first (docs/farm.md, "Jobs that would not fit" and "Fairness and
sharing"), on the pure scheduler with an injected clock."""

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from emfdtd_plugin.farm import cli, jobs
from emfdtd_plugin.farm.coordinator import Coordinator
from emfdtd_plugin.farm.scheduler import Scheduler

scenarios("features/farm_placement.feature")

RTX, RADEON = "u-rtx", "u-radeon"


def dev(uuid, name, mcells):
    """A GPU as the scheduler stores it (speed in Mcells/s)."""
    return {"uuid": uuid, "name": name, "driver": "drv", "mcells_per_s": float(mcells), "ok": True}


@pytest.fixture
def ctx():
    """A scheduler at t = 100000 s and the jobs of the scenario, in submission order."""
    return {"s": Scheduler(), "now": 100000.0, "jobs": []}


def _estimate(cell_steps):
    """An estimate of `cell_steps` cells x steps."""
    return {"cells": 1e6, "steps": cell_steps / 1e6}


def _submit(ctx, owner, spec, created=None):
    """Submit one job, let its input arrive; `created` back-dates it (seconds since the epoch)."""
    job = ctx["s"].submit(owner, spec, "0" * 64, 10, "t", ctx["now"])
    if created is not None:
        job.created = created
    ctx["s"].input_received(job.id)
    ctx["jobs"].append(job)
    return job


def _seconds_on_rtx(cell_steps):
    """Expected seconds of a job on the RTX (2000 Mcells/s) with the scheduler's margin."""
    return cell_steps / 2000e6 * Scheduler.TIME_MARGIN


@given(
    parsers.parse(
        'a scheduler with a worker "{name}" offering an RTX at {a:d} Mcells/s and a Radeon at {b:d} Mcells/s'
    )
)
def _worker(ctx, name, a, b):
    ctx["s"].worker_hello(name, [dev(RTX, "RTX 4060 Ti", a), dev(RADEON, "Radeon Pro 555X", b)], ctx["now"])


def _busy_rtx(ctx, spec, started):
    """Put a job of client:bob on the RTX (the Radeon is kept out of the way while it is offered)."""
    radeon = ctx["s"].workers["win"]["devices"][RADEON]
    radeon["busy"] = "someone"
    job = ctx["s"].submit("client:bob", spec, "0" * 64, 10, "busy", ctx["now"])
    ctx["s"].input_received(job.id)
    ctx["s"].next_offers(ctx["now"])
    radeon["busy"] = None
    assert job.device == RTX
    job.started = started
    ctx["busy"] = job


@given(parsers.parse("the RTX runs a job that needs about {m:d} more minutes"))
def _rtx_busy_for(ctx, m):
    hour = 3600 / Scheduler.TIME_MARGIN * 2000e6  # cell-steps of one hour on the RTX
    _busy_rtx(ctx, {"estimate": _estimate(hour)}, ctx["now"] - (60 - m) * 60)


@given("the RTX runs a job without an estimate")
def _rtx_busy_unknown(ctx):
    _busy_rtx(ctx, {}, ctx["now"])


@given(parsers.parse("the RTX runs a job without an estimate that started {m:d} minutes ago"))
def _rtx_busy_unknown_since(ctx, m):
    """The RTX runs a job of client:bob without an estimate, started m minutes ago."""
    _busy_rtx(ctx, {}, ctx["now"] - m * 60)


@given(parsers.parse('the worker "{name}" allows jobs of at most {m:d} minutes'))
def _ceiling(ctx, name, m):
    """The worker's time ceiling, in minutes, as its agent reports it."""
    ctx["s"].set_ceiling(name, m)


@given(parsers.parse("a job without an estimate may take a device up to {k:d} times slower"))
def _slowdown(ctx, k):
    """serve --max-slowdown k."""
    ctx["s"].max_slowdown = float(k)


@given(parsers.parse("the RTX runs a job estimated at {e:d} minutes that started {m:d} minutes ago"))
def _rtx_busy_overdue(ctx, e, m):
    """The RTX runs a job of client:bob expected to take e minutes there, started m minutes ago."""
    _busy_rtx(ctx, {"estimate": _estimate(e * 60 / Scheduler.TIME_MARGIN * 2000e6)}, ctx["now"] - m * 60)


@given(parsers.parse('CPU slots on "{a}" at {sa:d} Mcells/s, busy, and on "{b}" at {sb:d} Mcells/s, idle'))
def _two_cpus(ctx, a, sa, b, sb):
    """Two workers that each offer only a CPU slot and take task jobs; the first slot is busy."""
    ctx["s"].workers.clear()
    for name, speed in ((a, sa), (b, sb)):
        cpu = {"uuid": "cpu", "name": "CPU", "driver": "", "mcells_per_s": float(speed), "ok": True}
        ctx["s"].worker_hello(name, [cpu], ctx["now"], features=["task"], capabilities=["os:test", "cmake"])
    ctx["s"].workers[a]["devices"]["cpu"]["busy"] = "someone"


@when(parsers.parse('"{owner}" submits a task job and its input arrives'))
def _task(ctx, owner):
    """A task job running cmake, validated as the coordinator would."""
    task = {"steps": [["cmake", "--version"]], "outputs": [], "needs": [], "base": "a" * 40, "tree": "b" * 40,
            "patch_sha256": "c" * 64}  # fmt: skip
    limits = {"max_steps": 10**6, "max_tier": "advanced"}
    _submit(ctx, owner, jobs.validate({"task": task, "cpu": True}, None, limits))


@when(parsers.parse('"{owner}" submits a CPU job without an estimate and its input arrives'))
def _cpu_unsized(ctx, owner):
    """A CPU solve sent with --no-estimate."""
    _submit(ctx, owner, {"cpu": True})


@when(parsers.parse("{m:d} minutes later the RTX job pauses at its ceiling and its owner resumes it"))
def _pause_resume(ctx, m):
    """The clock moves m minutes; the RTX job writes its checkpoint at the ceiling, and bob resumes it."""
    ctx["now"] += m * 60
    busy = ctx["busy"]
    assert ctx["s"].pause(busy.id, busy.lease, 1000, "ceiling", ctx["now"])
    ctx["s"].resume(busy.id, "client:bob", None, ctx["now"])


@then(parsers.parse('the job runs on the CPU slot of "{name}"'))
def _on_cpu_of(ctx, name):
    """The first job of the scenario runs on that worker's CPU slot."""
    job = ctx["jobs"][0]
    assert job.state == "running" and (job.worker, job.device) == (name, "cpu"), (job.state, job.reason)


@then("the resumed job waits for the RTX")
def _resumed_waits(ctx):
    """bob's resumed job is queued for the worker that holds its checkpoint."""
    assert ctx["busy"].state == "queued" and ctx["busy"].hold_worker == "win", (ctx["busy"].state,)


@given(parsers.parse('the worker "{name}" writes checkpoints'))
def _checkpoints(ctx, name):
    """The worker said "checkpoint" in its hello."""
    ctx["s"].workers[name]["features"] = {"checkpoint"}


@when(
    parsers.parse('"{owner}" submits a job of {n:g} cell-steps that keeps its fields and its input arrives')
)
def _keep(ctx, owner, n):
    """A job sent with --keep-fields: the solver writes no checkpoints for it."""
    _submit(ctx, owner, {"estimate": _estimate(n), "keep_fields": True})


@then(parsers.parse('its reason says "{text}"'))
def _reason_says(ctx, text):
    """The first job's reason holds `text`."""
    assert text in ctx["jobs"][0].reason, ctx["jobs"][0].reason


@given("the RTX is gone")
def _rtx_gone(ctx):
    """The worker no longer offers its RTX: the Radeon is the only device."""
    del ctx["s"].workers["win"]["devices"][RTX]


@given(parsers.parse('a job of "{owner}" holds a checkpoint on the RTX of "{name}"'))
def _held(ctx, owner, name):
    job = _submit(ctx, owner, {"estimate": _estimate(1e10)})
    job.ckpt = {"worker": name, "device": RTX, "step": 500}
    job.hold_worker, job.resume = name, True


@given(parsers.parse("quick checks are jobs of at most {m:d} minutes"))
def _quick(ctx, m):
    ctx["s"].quick_s = m * 60.0


@when(parsers.parse('"{owner}" submits a job of {n:g} cell-steps and its input arrives'))
def _sized(ctx, owner, n):
    _submit(ctx, owner, {"estimate": _estimate(n)})


@when(
    parsers.parse(
        '"{owner}" submits a job of {n:g} cell-steps submitted {h:d} hours ago and its input arrives'
    )
)
def _old(ctx, owner, n, h):
    _submit(ctx, owner, {"estimate": _estimate(n)}, created=ctx["now"] - h * 3600)


@when(parsers.parse('"{owner}" submits {k:d} jobs of {n:g} cell-steps and their inputs arrive'))
def _many(ctx, owner, k, n):
    for _ in range(k):
        _submit(ctx, owner, {"estimate": _estimate(n)})


@when(parsers.parse('"{owner}" submits a dry-run job and its input arrives'))
def _dry(ctx, owner):
    _submit(ctx, owner, {"cpu": True, "dry_run": True})


@given(parsers.parse('the worker "{name}" offers only a CPU slot at {c:d} Mcells/s'))
def _cpu_only(ctx, name, c):
    cpu = {"uuid": "cpu", "name": "CPU (10 cores)", "driver": "", "mcells_per_s": float(c), "ok": True}
    ctx["s"].worker_hello(name, [cpu], ctx["now"])


@when(parsers.parse('"{owner}" submits a CPU job of {n:g} cell-steps and its input arrives'))
def _cpu_sized(ctx, owner, n):
    _submit(ctx, owner, {"cpu": True, "estimate": _estimate(n)})


@when("the job finishes")
def _done(ctx):
    job = ctx["jobs"][0]
    assert ctx["s"].finish(job.id, job.lease, {"s11.s1p": {}}, ctx["now"] + 60)


@then("its reason is empty")
def _empty(ctx):
    assert ctx["jobs"][0].state == "done" and ctx["jobs"][0].reason == "", ctx["jobs"][0].reason


@then("3 jobs wait for the RTX and the last one runs on the Radeon")
def _three_wait(ctx):
    states = [(j.state, j.device) for j in ctx["jobs"]]
    assert states == [("queued", None)] * 3 + [("running", RADEON)], states
    # (with both devices busy now, their reason is the plain one: "waiting for win (busy)")
    assert all(j.reason for j in ctx["jobs"][:3]), [j.reason for j in ctx["jobs"]]


@when(parsers.parse('"{owner}" submits a job without an estimate and its input arrives'))
def _unsized(ctx, owner):
    _submit(ctx, owner, {})


@when(parsers.parse('"{owner}" submits a job without an estimate pinned to "{pin}" and its input arrives'))
def _unsized_pinned(ctx, owner, pin):
    """A job without an estimate, pinned with --device `pin`."""
    _submit(ctx, owner, {"pin": pin})


@when("offers are made")
def _offers(ctx):
    ctx["s"].next_offers(ctx["now"])


@when("the RTX is the only device and offers are made")
def _rtx_only(ctx):
    del ctx["s"].workers["win"]["devices"][RADEON]
    ctx["s"].next_offers(ctx["now"])


@then("the job runs on the Radeon")
def _on_radeon(ctx):
    job = ctx["jobs"][0]
    assert job.state == "running" and job.device == RADEON, (job.state, job.device, job.reason)


@then("the job runs on the RTX")
def _on_rtx(ctx):
    """The first job of the scenario runs on the RTX."""
    job = ctx["jobs"][0]
    assert job.state == "running" and job.device == RTX, (job.state, job.device, job.reason)


@then("its reason names the RTX, the Radeon and both ways out")
def _unsized_reason(ctx):
    """The wait reason names both devices, the slowdown and the two ways out."""
    reason = ctx["jobs"][0].reason
    for part in ("RTX 4060 Ti", "Radeon Pro 555X", "10 times slower", "--no-estimate", "--device"):
        assert part in reason, (part, reason)


@then("its reason says it finishes soonest there")
def _soonest_reason(ctx):
    assert "finishes soonest" in ctx["jobs"][0].reason, ctx["jobs"][0].reason


@then(parsers.parse('the job is queued with a reason saying "{text}"'))
def _queued(ctx, text):
    job = ctx["jobs"][0]
    assert job.state == "queued" and text in job.reason, (job.state, job.reason)


@then("the Radeon is idle")
def _radeon_idle(ctx):
    assert ctx["s"].workers["win"]["devices"][RADEON]["busy"] is None


@then("the held job is still queued and the Radeon is idle")
def _held_stays(ctx):
    job = ctx["jobs"][0]
    assert job.state == "queued" and job.hold_worker == "win", (job.state, job.reason)
    assert ctx["s"].workers["win"]["devices"][RADEON]["busy"] is None


@then("the second job runs and the first is queued")
def _second_first(ctx):
    first, second = ctx["jobs"]
    assert (first.state, second.state) == ("queued", "running"), (first.reason, second.reason)
    assert _seconds_on_rtx(1e10) < 15 * 60 < _seconds_on_rtx(2e13)  # the premise: one quick, one long


@then(parsers.parse('the second job\'s reason says "{text}"'))
def _second_reason(ctx, text):
    assert text in ctx["jobs"][1].reason, ctx["jobs"][1].reason


@then("the first job runs and the second is queued")
def _first_second(ctx):
    first, second = ctx["jobs"]
    assert (first.state, second.state) == ("running", "queued"), (first.reason, second.reason)


@then("serve's --quick-minutes, --long-wait-minutes and --max-slowdown reach the scheduler")
def _serve_settings():
    args = cli._parser().parse_args(["serve", "--listen", "127.0.0.1"])
    assert (args.quick_minutes, args.long_wait_minutes, args.max_slowdown) == (15.0, 120.0, 4.0)
    coord = Coordinator({}, "127.0.0.1", quick_minutes=5, long_wait_minutes=30, max_slowdown=8)
    assert (coord.sched.quick_s, coord.sched.long_wait_s, coord.sched.max_slowdown) == (300.0, 1800.0, 8.0)
    plain = Coordinator({}, "127.0.0.1")
    assert (plain.sched.quick_s, plain.sched.long_wait_s, plain.sched.max_slowdown) == (900.0, 7200.0, 4.0)


@then(
    "for a plain job, one that keeps its fields, a dry run and a task, can_pause agrees with the worker's "
    "checkpoint plan"
)
def _same_rule():
    """jobs.can_pause (the scheduler) and Worker._checkpoint_plan (the worker) say the same for each kind."""
    from emfdtd_plugin.farm.worker import Worker

    task = {"steps": [["cmake", "--version"]], "outputs": [], "needs": [], "base": "a" * 40, "tree": "b" * 40,
            "patch_sha256": "c" * 64}  # fmt: skip
    kinds = [{"profile": "wifi"}, {"profile": "wifi", "keep_fields": True}, {"cpu": True, "dry_run": True},
             {"task": task, "cpu": True}]  # fmt: skip
    for spec in kinds:
        plan = Worker._checkpoint_plan(
            None, {"spec": spec, "checkpoint": {"every": 60, "resume": False}}, None
        )
        assert jobs.can_pause(spec) == (plan is not None), spec
