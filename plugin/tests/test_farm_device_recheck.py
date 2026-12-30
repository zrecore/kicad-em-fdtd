"""Steps for features/farm_device_recheck.feature: a Vulkan GPU the stub's live listing leaves out (its work
folder's "stub-hide" file), then lists again, across a reconnect of the same worker process."""

import time

from pytest_bdd import given, parsers, scenarios, then, when

from conftest import spec
from emfdtd_plugin.farm import client

scenarios("features/farm_device_recheck.feature")
GPU_A = "aaaa1111bbbb2222cccc3333dddd4444"


def _hide_file(farm, worker):
    """The worker's work folder's stub-hide file (farm_stub/stub_solver.py)."""
    return farm.tmp / f"work-{worker}" / "stub-hide"


def _gpu_row(farm, worker):
    """The coordinator's row of GPU A of `worker`."""
    st = farm.call(client.status, farm.who)
    return next(d for d in st["devices"] if d["worker"] == worker and d["uuid"] == GPU_A)


@when(parsers.parse('the GPU of "{worker}" is not listed any more'))
def _unplug(farm, worker):
    """The next live listing (the pre-job check) does not find GPU A; the recorded devices are unchanged."""
    _hide_file(farm, worker).write_text(GPU_A + "\n")


@when(parsers.parse('"{who}" submits a plain job'))
def _submit_plain(farm, who):
    """A short job with default settings."""
    farm.who = who
    farm.submit(who, spec())


@then(parsers.parse('within {n:d} seconds the coordinator shows the GPU of "{worker}" not ok'))
def _not_ok(farm, n, worker):
    """The pre-job check missed the GPU and the worker's heartbeats say so."""
    end, seen = time.time() + n, None
    while time.time() < end:
        seen = _gpu_row(farm, worker)
        if seen.get("ok") is False:
            return
        time.sleep(0.05)
    raise AssertionError(seen)


@when(parsers.parse('"{who}" submits a plain job, which waits'))
def _submit_waiting(farm, who):
    """A second job, queued: the only GPU is not ok."""
    _submit_plain(farm, who)
    time.sleep(0.5)
    info = farm.job_info(who, farm.jobs[-1])
    assert info["state"] == "queued" and not info.get("attempts"), info


@when(parsers.parse('the GPU of "{worker}" is listed again and "{w}" reconnects without an agent restart'))
def _replug_reconnect(farm, worker, w):
    """GPU A is listed again, and the coordinator drops the worker's connection: the same worker process
    connects again (its backoff starts at about 1 s) and sends a new hello."""
    _hide_file(farm, worker).unlink()

    async def drop():
        """Closes the coordinator's side of the worker's session."""
        farm.coord.sessions[w].close()

    farm.run(drop())


@then(parsers.parse("the newest job finishes within {n:d} seconds"))
def _newest_finishes(farm, n):
    """The reconnect's hello offered GPU A again, so the waiting job's offer was the GPU's live check, which
    passed this time."""
    info = farm.wait_state(farm.who, farm.jobs[-1], ("done", "failed"), timeout=n)
    assert info["state"] == "done", info


@given(parsers.parse('a worker "{name}" offering "{allow}", with its heartbeats {n:d} seconds apart'))
def _worker_slow_beats(farm, name, allow, n):
    """A worker whose periodic heartbeat does not come within the scenario: only a heartbeat the worker sends
    with a refusal can tell the coordinator its GPU is not ok."""
    farm.add_worker(name, allow, heartbeat=float(n))


@when(parsers.parse('"{who}" submits two plain jobs'))
def _submit_two(farm, who):
    """Two short jobs with default settings, one after the other."""
    _submit_plain(farm, who)
    _submit_plain(farm, who)


def _jobs_of(farm, ids):
    """The coordinator's rows of the jobs `ids`, in that order."""
    st = farm.call(client.status, farm.who)
    return [next(j for j in st["jobs"] if j["job"] == i) for i in ids]


@then(parsers.parse('within {n:d} seconds one of the jobs has been offered to "{worker}" and refused'))
def _refused_missing(farm, n, worker):
    """The coordinator offered one of the two jobs and the worker's live check did not find the GPU: the job
    has an attempt and is no longer running (its reason may be the scheduler's own once it is queued
    again)."""
    end, seen = time.time() + n, None
    while time.time() < end:
        seen = _jobs_of(farm, farm.jobs[-2:])
        if any(j.get("attempts") and j["state"] != "running" for j in seen):
            return
        time.sleep(0.05)
    raise AssertionError(seen)


@then("for 2 more seconds no job is failed and only one attempt was made in all")
def _one_attempt(farm):
    """Polled for 2 s: neither job is failed and their attempts add up to one (the refused offer); the
    heartbeat that came with the refusal kept the coordinator from offering the missing GPU again."""
    end = time.time() + 2
    while time.time() < end:
        seen = [(j["state"], j.get("attempts") or 0) for j in _jobs_of(farm, farm.jobs[-2:])]
        assert all(s != "failed" for s, _ in seen) and sum(a for _, a in seen) == 1, seen
        time.sleep(0.05)


@then(parsers.parse('the coordinator shows the GPU of "{worker}" not ok'))
def _not_ok_now(farm, worker):
    """The coordinator's row of GPU A says not ok."""
    row = _gpu_row(farm, worker)
    assert row.get("ok") is False, row
