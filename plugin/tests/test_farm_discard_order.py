"""Steps for features/farm_discard_order.feature: the order of a discard and an offer in what the coordinator
queues for a worker, with the scheduler driven directly and the worker's session replaced by a recorder (the
coordinator's handlers call the same scheduler method, then Coordinator._dispatch)."""

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from emfdtd_plugin.farm.coordinator import Coordinator

scenarios("features/farm_discard_order.feature")
DEV = {"uuid": "aaaa", "name": "GPU aaaa", "driver": "d", "mcells_per_s": 100.0, "ok": True}
HOLD_S = 3600.0


class _Outbox:
    """What the coordinator queued for the worker, in order (stands in for the session's asyncio.Queue)."""

    def __init__(self):
        """Nothing queued yet."""
        self.sent = []

    def put_nowait(self, msg):
        """Records one message."""
        self.sent.append(msg)


class _Session:
    """A connected worker as Coordinator._dispatch sees it: an outbox, its features, no limit of its own."""

    def __init__(self):
        """A worker that writes checkpoints."""
        self.outbox = _Outbox()
        self.features = {"checkpoint"}
        self.advertised_minutes = None
        self.watchdog_s = 20.0


@pytest.fixture
def ctx():
    """The coordinator (not serving), its clock, and the worker's recorder."""
    c = {"now": 1000.0}
    c["coord"] = Coordinator({}, "127.0.0.1", clock=lambda: c["now"], hold_s=HOLD_S)
    return c


def _beat(ctx):
    """w1 says it is alive now (so expire() does not lose it)."""
    ctx["coord"].sched.heartbeat("w1", [dict(DEV)], ctx["now"])


@given(
    parsers.parse('a coordinator with worker "w1" offering one GPU, and alice\'s job with a checkpoint on it')
)
def _setup(ctx):
    """w1 connected with one GPU; alice's job runs there and writes a checkpoint at step 500 (nothing queued
    for w1 yet)."""
    coord = ctx["coord"]
    s = coord.sched
    s.worker_hello("w1", [dict(DEV)], ctx["now"], max_minutes=45, features=("checkpoint",))
    coord.sessions["w1"] = _Session()
    job = s.submit("client:alice", {}, "0" * 64, 10, "a", ctx["now"])
    s.input_received(job.id)
    ((offered, worker, _),) = s.next_offers(ctx["now"])
    assert offered is job and worker == "w1"
    assert s.checkpointed(job.id, job.lease, 500)
    ctx["job"] = job


@when("the job's hold on w1 runs out while bob's job has the GPU, and bob's job ends")
def _hold_runs_out(ctx):
    """w1 stops the job politely (held for w1); bob's job, served less, takes the GPU; the hold runs out at an
    expire() pass; then bob's job ends, and the coordinator places jobs (its finish handler's _dispatch)."""
    coord, job = ctx["coord"], ctx["job"]
    s = coord.sched
    ctx["now"] += 1
    assert s.pause(job.id, job.lease, 500, "stopped", ctx["now"])
    bob = s.submit("client:bob", {}, "0" * 64, 10, "b", ctx["now"])
    s.input_received(bob.id)
    ((first, _, _),) = s.next_offers(ctx["now"])
    assert first is bob and job.hold_worker == "w1"
    ctx["now"] += HOLD_S + 10
    _beat(ctx)
    s.expire(ctx["now"])
    assert job.hold_worker is None and not job.resume  # given up: from step 0 on any worker
    assert s.finish(bob.id, bob.lease, {}, ctx["now"])
    coord.sessions["w1"].outbox.sent.clear()  # only this placement's messages are judged
    coord._dispatch()


@when("w1 reconnects without the job's checkpoint")
def _reconnect_without(ctx):
    """w1 stops the job politely (held for w1), then connects again listing no checkpoint; the hello path
    places jobs right after (Coordinator._handle: worker_hello, then _dispatch)."""
    coord, job = ctx["coord"], ctx["job"]
    s = coord.sched
    ctx["now"] += 1
    assert s.pause(job.id, job.lease, 500, "stopped", ctx["now"])
    ctx["now"] += 1
    discard = s.worker_hello("w1", [dict(DEV)], ctx["now"], max_minutes=45, features=("checkpoint",))
    assert job.hold_worker is None and not job.resume
    out = coord.sessions["w1"].outbox
    out.sent.clear()
    for job_id in discard:  # as _handle queues the hello's own list before its _dispatch
        out.put_nowait({"type": "discard", "job": job_id})
    coord._dispatch()


@when("alice restarts the job after its pause at the ceiling")
def _owner_restart(ctx):
    """The job pauses at its ceiling, alice restarts it (emfdtd-farm restart), and the coordinator places jobs
    (its restart handler's _dispatch)."""
    coord, job = ctx["coord"], ctx["job"]
    s = coord.sched
    ctx["now"] += 1
    assert s.pause(job.id, job.lease, 500, "ceiling", ctx["now"])
    s.restart(job.id, "client:alice", ctx["now"])
    coord.sessions["w1"].outbox.sent.clear()
    coord._dispatch()


@then(
    "the coordinator's next placement tells w1 to delete the job's checkpoint before it offers the job again "
    "from step 0"
)
def _discard_first(ctx):
    """Among the messages for the job, the discard comes first, then an offer that does not resume."""
    job_id = ctx["job"].id
    mine = [m for m in ctx["coord"].sessions["w1"].outbox.sent if m.get("job") == job_id]
    kinds = [m["type"] for m in mine]
    assert kinds == ["discard", "offer"], kinds
    assert mine[1]["checkpoint"]["resume"] is False, mine[1]
