"""Steps for features/farm_device_recheck.feature: a Vulkan GPU the stub's live listing leaves out (its work
folder's "stub-hide" file), then lists again, across a reconnect of the same worker process."""

import time

from pytest_bdd import parsers, scenarios, then, when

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
