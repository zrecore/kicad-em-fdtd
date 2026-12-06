"""Soonest-finish placement and quick checks first (docs/farm.md, "Jobs that would not fit" and "Fairness and
sharing"), on the pure scheduler with an injected clock."""

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from emfdtd_plugin.farm import cli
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


@then("serve's --quick-minutes and --long-wait-minutes reach the scheduler")
def _serve_settings():
    args = cli._parser().parse_args(["serve", "--listen", "127.0.0.1"])
    assert (args.quick_minutes, args.long_wait_minutes) == (15.0, 120.0)
    coord = Coordinator({}, "127.0.0.1", quick_minutes=5, long_wait_minutes=30)
    assert (coord.sched.quick_s, coord.sched.long_wait_s) == (300.0, 1800.0)
    plain = Coordinator({}, "127.0.0.1")
    assert (plain.sched.quick_s, plain.sched.long_wait_s) == (900.0, 7200.0)
