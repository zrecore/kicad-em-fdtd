"""Steps for features/farm_host_memory.feature: the scheduler's host-memory rule."""

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from emfdtd_plugin.farm.scheduler import Scheduler

scenarios("features/farm_host_memory.feature")
GIB = 1 << 30


def _dev(uuid, discrete):
    """A GPU of 16 GiB as a hello lists it; `discrete` False is a unified-memory GPU."""
    return {
        "uuid": uuid, "name": "GPU " + uuid, "driver": "d", "mcells_per_s": 1000.0, "ok": True,
        "memory_bytes": 16 * GIB, "discrete": discrete,
    }  # fmt: skip


@pytest.fixture
def ctx():
    """The scheduler under test and its clock."""
    return {"s": Scheduler(), "now": 1000.0}


def _hello(ctx, devs, available_gib):
    """Registers worker "box" with `devs` and, unless None, that much RAM available."""
    host = (
        None
        if available_gib is None
        else {"available_bytes": int(available_gib * GIB), "total_bytes": 32 * GIB}
    )
    ctx["s"].worker_hello("box", devs, ctx["now"], host=host)


@given(parsers.parse("a worker with a discrete GPU of 16 GiB and {gib:d} GiB of RAM available"))
def _discrete(ctx, gib):
    _hello(ctx, [_dev("g1", True)], gib)


@given(parsers.parse("a worker with a unified GPU of 16 GiB and {gib:d} GiB of RAM available"))
def _unified(ctx, gib):
    _hello(ctx, [_dev("g1", False)], gib)


@given("a worker with a discrete GPU of 16 GiB that reports no RAM")
def _no_ram(ctx):
    _hello(ctx, [_dev("g1", True)], None)


@given(parsers.parse("a worker with two discrete GPUs of 16 GiB and {gib:d} GiB of RAM available"))
def _two(ctx, gib):
    _hello(ctx, [_dev("g1", True), _dev("g2", True)], gib)


def _submit(ctx, host_gib):
    """Submits one job whose host need is `host_gib` on a discrete GPU (a tenth of it on unified memory)."""
    spec = {
        "estimate": {
            "cells": 1e6, "steps": 1000, "memory_bytes": 2 * GIB,
            "host_bytes": {
                "cpu": 4 * GIB, "gpu_unified": host_gib * GIB / 10, "gpu_discrete": host_gib * GIB,
            },
        }
    }  # fmt: skip
    job = ctx["s"].submit("alice", spec, "0" * 64, 10, "t", ctx["now"])
    ctx["s"].input_received(job.id)
    ctx.setdefault("jobs", []).append(job)


@when(
    parsers.parse(
        "a job that needs 2 GiB of GPU memory and {gib:d} GiB of host memory on a discrete GPU is submitted"
    )
)
def _one(ctx, gib):
    _submit(ctx, gib)
    ctx["offers"] = ctx["s"].next_offers(ctx["now"])


@when(
    parsers.parse(
        "two jobs that each need 2 GiB of GPU memory and {gib:d} GiB of host memory on a discrete GPU "
        "are submitted"
    )
)
def _pair(ctx, gib):
    _submit(ctx, gib)
    _submit(ctx, gib)
    ctx["offers"] = ctx["s"].next_offers(ctx["now"])


@when(parsers.parse("the worker's heartbeat says {gib:d} GiB of RAM is available"))
def _beat(ctx, gib):
    ctx["now"] += 10
    ctx["s"].heartbeat("box", [], ctx["now"], host={"available_bytes": gib * GIB, "total_bytes": 64 * GIB})
    ctx["offers"] = ctx["s"].next_offers(ctx["now"])


@then("the job is offered to the GPU")
def _offered(ctx):
    assert [d for _, _, d in ctx["offers"]] == ["g1"]


@then(
    parsers.parse(
        "the job is not offered and its reason names {need} GiB of host memory and {have} GiB available"
    )
)
def _refused(ctx, need, have):
    assert ctx["offers"] == []
    why = ctx["s"]._wait_reason(ctx["jobs"][0])
    assert f"{need} GiB of host memory" in why and f"{have} GiB" in why, why


@then("only one job is offered and the other's reason names host memory")
def _only_one(ctx):
    assert len(ctx["offers"]) == 1
    waiting = [j for j in ctx["jobs"] if j.state == "queued"]
    assert len(waiting) == 1
    why = ctx["s"]._wait_reason(waiting[0])
    assert "host memory" in why, why


@when("the running job prints its first step line")
def _steps(ctx):
    job = next(j for j in ctx["jobs"] if j.state == "running")
    assert ctx["s"].progress(job.id, job.lease, "progress: 1000 steps, about 1%")


@then("the second job is offered too")
def _second(ctx):
    assert len(ctx["offers"]) == 1
    assert all(j.state == "running" for j in ctx["jobs"])


@given(
    parsers.parse(
        "a worker that writes checkpoints, with a discrete GPU of 16 GiB and {gib:d} GiB of RAM available"
    )
)
def _ckpt_worker(ctx, gib):
    host = {"available_bytes": gib * GIB, "total_bytes": 32 * GIB}
    ctx["s"].worker_hello("box", [_dev("g1", True)], ctx["now"], features=["checkpoint"], host=host)


@when(
    parsers.parse(
        "a pausable job that needs {gib:d} GiB of host memory and {ck:d} GiB more while it writes a "
        "checkpoint is submitted"
    )
)
def _pausable(ctx, gib, ck):
    spec = {
        "estimate": {
            "cells": 1e6, "steps": 1000, "memory_bytes": 2 * GIB,
            "host_bytes": {"gpu_discrete": gib * GIB, "checkpoint_gpu": ck * GIB},
        }
    }  # fmt: skip
    job = ctx["s"].submit("alice", spec, "0" * 64, 10, "t", ctx["now"])
    ctx["s"].input_received(job.id)
    ctx.setdefault("jobs", []).append(job)
    ctx["offers"] = ctx["s"].next_offers(ctx["now"])
