import asyncio
import time
from pathlib import Path

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from conftest import spec
from emfdtd_plugin.farm import client, store
from emfdtd_plugin.farm.worker import Worker
from farm_stub.paths import STUB

scenarios("features/farm_checkpoint.feature")

# The stub writes a checkpoint every `checkpoint_lines` lines and ends when DIR/stop appears (exit 75).
LONG = {"lines": 400, "sleep": 0.05, "checkpoint_lines": 5}  # runs far past the ceiling
TWO_RUNS = {
    "lines": 60,
    "sleep": 0.05,
    "checkpoint_lines": 5,
}  # about 3 s: one pause at a 2.4 s ceiling, then done
TWENTY_SECONDS = {"lines": 200, "sleep": 0.1, "checkpoint_lines": 5}  # outlives three restarts
SEVERAL_SECONDS = {"lines": 80, "sleep": 0.1, "checkpoint_lines": 5}


def folder(farm, name="w1"):
    return farm.tmp / f"work-{name}" / "jobs" / store.job_dir(farm.jobs[0]).name


def wait(check, seconds=15.0, what="the condition"):
    end = time.time() + seconds
    while time.time() < end:
        got = check()
        if got:
            return got
        time.sleep(0.1)
    raise AssertionError(f"timed out waiting for {what}")


def submit(farm, who, stub):
    farm.who = who
    farm.submit(who, spec(), **stub)


@given(parsers.parse('the worker "{name}" has no time limit'))
@when(parsers.parse('the worker "{name}" has no time limit'))
def _unlimited(farm, name):
    farm.kill_worker(name)
    farm.add_worker(name, "stub gpu a")


@given(parsers.parse('the worker "{name}" is replaced by one without checkpoint support'))
def _old_worker(farm, name):
    farm.kill_worker(name)
    farm.add_worker(name, "stub gpu a", limits={"max_minutes": 0.04}, checkpoint=False)


@given(parsers.parse("the coordinator waits only {n:d} seconds for a worker's checkpoint"))
def _short_hold(farm, n):
    farm.coord.sched.hold_s = float(n)


@when(parsers.parse('"{who}" submits a long job that writes checkpoints'))
def _long(farm, who):
    submit(farm, who, LONG)


@when(parsers.parse('"{who}" submits a job that needs two runs'))
def _two(farm, who):
    submit(farm, who, TWO_RUNS)


# a failure after the checkpoint was read whose last lines name checkpoints (a skipped checkpoint just before
# an unrelated error, a disk refusal that names them): not a refusal of the checkpoint
DISK_REFUSAL = (
    "checkpoint: skipped at step 40: it needs about 1.1 GB and /w has 0.9 GB free\n"
    "emfdtd: not enough free disk space: /w has 1.0 GB free and the run needs about 3.4 GB there "
    "(checkpoints 3 x 1.1 GB, margin 0.1 GB)"
)


@when(parsers.parse('"{who}" submits a job that needs two runs and fails on resume with a disk refusal'))
def _two_disk(farm, who):
    """TWO_RUNS whose resumed run reads its checkpoint and then fails for want of disk space."""
    submit(farm, who, {**TWO_RUNS, "fail_on_resume": DISK_REFUSAL})


# PR B's disk refusal names the folder and nothing else of checkpoints; the folder is the worker's work
# folder, whose path the owner chooses (agent configure --work) and may contain the word
FOLDER_REFUSAL = (
    "emfdtd: not enough free disk space: {cwd} has 1.0 GB free and the run needs about 3.4 GB there "
    "(fields 3.3 GB, margin 0.1 GB)"
)


@given(parsers.parse('the worker "{old}" is replaced by "{new}" with a time limit of {m:f} minutes'))
def _renamed(farm, old, new, m):
    """Worker `new` (its work folder is work-NEW, so its path holds the name) takes the place of `old`."""
    farm.kill_worker(old)
    farm.add_worker(new, "stub gpu a", limits={"max_minutes": m})


@when(
    parsers.parse(
        '"{who}" submits a job that needs two runs and fails on resume with a disk refusal naming its folder'
    )
)
def _two_folder(farm, who):
    """TWO_RUNS whose resumed run fails with a disk refusal that names the run's folder (the work folder)."""
    submit(farm, who, {**TWO_RUNS, "fail_on_resume": FOLDER_REFUSAL})


# The real solver's disk refusal since 2026-12-29: exit 73, the marker line on stderr first, then the refusal
# (docs/cli-json.md, "disk"). Today's worker has no rule for 73, so it must fail the job exactly as for exit 1
# (PR 2 of out/resource-audit-20261228/pr-c/DISK-GATING-DESIGN.md makes it a held pause).
DISK_REFUSAL_73 = (
    "emfdtd disk-refused: need_bytes=3400000000 free_bytes=1000000000\n"
    "emfdtd: not enough free disk space: {cwd} has 1.0 GB free and the run needs about 3.4 GB there "
    "(saved run state 3 x 1.1 GB, margin 0.1 GB)"
)


@when(parsers.parse('"{who}" submits a job that needs two runs and is refused on resume with exit 73'))
def _two_disk_73(farm, who):
    """TWO_RUNS whose resumed run is refused for disk space as the solver does since 2026-12-29: exit 73 with
    the marker line."""
    submit(farm, who, {**TWO_RUNS, "fail_on_resume": DISK_REFUSAL_73, "fail_on_resume_code": 73})


# what a solver prints when its GPU is lost while a checkpoint's state goes back in (exit 1, not 65)
DEVICE_LOST = "emfdtd: vkQueueSubmit failed: VK_ERROR_DEVICE_LOST (src/vkcore/vk_check.hpp)"


@when(parsers.parse('"{who}" submits a job that needs two runs and loses its device on resume'))
def _two_lost(farm, who):
    """TWO_RUNS whose resumed run reads its checkpoint and then fails as a lost GPU would."""
    submit(farm, who, {**TWO_RUNS, "fail_on_resume": DEVICE_LOST})


@then("the job was not started again from step 0")
def _no_restart(farm):
    """The job did not start again from step 0: it failed (no second run from the start), with no checkpoint
    left and no "starting again from step 0" in its reason."""
    info = farm.job_info(farm.who, farm.jobs[0])
    assert info["state"] == "failed" and info["checkpoint_step"] is None, info
    assert "starting again from step 0" not in info["reason"], info


@when(parsers.parse('"{who}" submits a job that needs two runs on an older solver'))
def _two_old(farm, who):
    """TWO_RUNS on a solver from before 2026-12-29: a refused checkpoint is exit 1 and bare text."""
    submit(farm, who, {**TWO_RUNS, "old_refusal": True})


@given(parsers.parse('the worker "{name}" has a measured speed of {s:d} Mcells/s'))
def _speed(farm, name, s):
    """The worker's measured GPU speed, as it reports it in its heartbeats (a stub run measures none)."""
    w = farm.workers[name]
    for uuid_ in farm.coord.sched.workers[name]["devices"]:
        w._speed[uuid_] = float(s)
    wait(
        lambda: all(d.get("mcells_per_s") == s for d in farm.coord.sched.workers[name]["devices"].values()),
        what="the coordinator to hear the speed",
    )


@given(parsers.parse('the coordinator knows the ceiling of "{name}" as {m:f} minutes'))
def _known_ceiling(farm, name, m):
    """The scheduler's record of the worker's ceiling (a real worker states it in its hello)."""
    farm.coord.sched.workers[name]["ceiling"] = m


@when(parsers.parse('"{who}" submits a job that needs two runs with an estimate of {m:d} minutes'))
def _two_estimated(farm, who, m):
    """TWO_RUNS with an estimate of m minutes at 1 Mcells/s: over the 0.04 minute ceiling."""
    farm.who = who
    farm.submit(who, {**spec(), "estimate": {"cells": 1e6, "steps": m * 60.0}}, **TWO_RUNS)


@when(parsers.parse('"{who}" submits a job that runs for a few seconds and writes checkpoints'))
def _few(farm, who):
    submit(farm, who, SEVERAL_SECONDS)


@when(parsers.parse('"{who}" submits a job that runs for twenty seconds and writes checkpoints'))
def _twenty(farm, who):
    """A stub run of about twenty seconds with a checkpoint every five lines."""
    submit(farm, who, TWENTY_SECONDS)


@when("the coordinator is restarted")
def _coord_restart(farm):
    """Stop the coordinator and start a new one on the same port and folder, as `serve` run again would; the
    checkpoint step seen before is kept, to wait for a later one."""
    farm.ckpt_seen = (farm.job_info(farm.who, farm.jobs[0]) or {}).get("checkpoint_step") or 0
    farm.restart_coordinator()


@when("the job is running again with a later checkpoint")
def _later(farm):
    """The new coordinator gave the job back to its worker, which wrote a checkpoint past the one before."""
    wait(
        lambda: (
            lambda i: i and i["state"] == "running" and (i.get("checkpoint_step") or 0) > farm.ckpt_seen
        )(farm.job_info(farm.who, farm.jobs[0])),
        seconds=20.0,
        what=f"the job to run again past checkpoint step {farm.ckpt_seen}",
    )


@when("the job is paused with a checkpoint step")
@then("the job is paused with a checkpoint step")
def _paused(farm):
    farm.paused = farm.wait_state(farm.who, farm.jobs[0], ("paused",))
    assert farm.paused["checkpoint_step"] and farm.paused["checkpoint_step"] > 0, farm.paused


@then(parsers.parse('the reason says "{text}" and how to resume it'))
def _reason(farm, text):
    reason = farm.paused["reason"]
    assert text in reason and f"emfdtd-farm resume {farm.jobs[0]} [--max-minutes N]" in reason, reason
    assert reason.startswith(f"paused at step {farm.paused['checkpoint_step']} on w1"), reason


@then("the job is paused again with a checkpoint step, after a fresh run")
def _paused_again_fresh(farm):
    """The refused resume restarts the job from step 0 on w1 (the only worker), and that run pauses at the
    ceiling too; the step waits until the worker's run of the job has ended, so its cleanup (which would apply
    a discard that came during the run) is over before the folder is looked at."""
    farm.paused = farm.wait_state(farm.who, farm.jobs[0], ("paused",))
    assert farm.paused["checkpoint_step"] and farm.paused["checkpoint_step"] > 0, farm.paused
    w = farm.workers["w1"]
    wait(lambda: farm.jobs[0] not in w.tasks and farm.jobs[0] not in w.running, what="the run's cleanup")


@pytest.fixture
def ending():
    """The worker and job of the "still ending" scenario."""
    return {}


@given("a worker on which a run of a job is still ending")
def _run_ending(tmp_path, ending):
    """A worker (never connected) whose earlier run of a job is still registered as a task."""
    w = Worker({}, "127.0.0.1", 1, STUB, tmp_path / "work-ending", ["stub gpu a"], no_lock=True)
    job = "c" * 32
    w.tasks[job] = object()  # the earlier run, not yet through its cleanup
    ending["w"], ending["job"] = w, job


@when("the coordinator's discard of that job's checkpoint arrives")
def _discard_arrives(ending):
    """The discard is held for the run's cleanup, as for any discard during a run."""
    w, job = ending["w"], ending["job"]
    w._discard(job)
    assert job in w._discarded


@when("a new offer of the same job starts on the worker")
def _new_offer_starts(monkeypatch, ending):
    """The session starts the offer's run (the run itself is replaced by one that does nothing)."""
    w, job = ending["w"], ending["job"]

    async def run(msg, writer):
        """Stands in for _run_offer."""

    monkeypatch.setattr(w, "_run_offer", run)

    async def start():
        """Starts the offer on a running loop, as the session does, and lets the stand-in finish."""
        w._start_offer({"type": "offer", "job": job}, None)
        await w.tasks[job]

    asyncio.run(start())


@then("no discard is pending for the job")
def _no_pending_discard(ending):
    """The pending discard was the earlier run's; the new run's cleanup will not see it (that cleanup
    itself is not run here)."""
    assert ending["job"] not in ending["w"]._discarded


@then("the worker still holds the checkpoint folder")
def _holds(farm):
    assert (folder(farm) / "ckpt").is_dir() and (folder(farm) / "checkpoint.json").exists()


@when("the job has written its first checkpoint")
def _first(farm):
    wait(
        lambda: (farm.job_info(farm.who, farm.jobs[0]) or {}).get("checkpoint_step"),
        what="the first checkpoint",
    )


@when(parsers.parse('"{who}" resumes it'))
def _resume(farm, who):
    farm.call(client.resume, who, farm.jobs[0])


@when(parsers.parse('"{who}" restarts it'))
def _restart(farm, who):
    farm.call(client.restart, who, farm.jobs[0])
    farm.after_restart = farm.coord.sched.jobs[farm.jobs[0]]


@when(parsers.parse('"{who}" cancels it'))
def _cancel_paused(farm, who):
    farm.call(client.cancel, who, farm.jobs[0])


@then(parsers.parse('"{who}" is refused when resuming it with "{text}"'))
def _refused_resume(farm, who, text):
    try:
        farm.call(client.resume, who, farm.jobs[0])
    except client.ClientError as e:
        assert text in str(e), str(e)
        return
    raise AssertionError("the resume was accepted")


@then(parsers.parse('resuming it with a ceiling of {n:d} minutes is refused with "{text}"'))
def _refused_ceiling(farm, n, text):
    try:
        farm.call(client.resume, farm.who, farm.jobs[0], n)
    except client.ClientError as e:
        assert text in str(e), str(e)
        return
    raise AssertionError("the resume was accepted")


@then("the coordinator has dropped the job's checkpoint")
def _dropped(farm):
    job = farm.after_restart
    assert job.ckpt is None and job.hold_worker is None and job.resume is False


@then("the worker no longer holds the checkpoint folder")
def _gone(farm):
    wait(lambda: not folder(farm).exists(), what="the checkpoint folder to be removed")


@when("the checkpoint files on the worker are damaged")
def _damage(farm):
    for name in ("ckpt.a", "ckpt.b"):
        path = folder(farm) / "ckpt" / name
        if path.exists():
            path.write_text("garbage")


def summary(farm):
    got = farm.call(client.fetch, farm.who, farm.jobs[0], str(farm.tmp / "got"))
    return Path(got["summary.txt"]).read_text()


@then("the summary says the run was resumed at the checkpoint step")
def _resumed(farm):
    text = summary(farm)
    assert "resumed at step" in text, text
    assert int(text.split("resumed at step")[1].split()[0]) > 0


@then("the summary does not say the run was resumed")
def _not_resumed(farm):
    assert "resumed at step" not in summary(farm)


@then("the worker reports one held checkpoint for the job")
def _reports(farm):
    held = farm.workers["w1"].held_checkpoints()
    assert [h["job"] for h in held] == [farm.jobs[0]] and held[0]["step"] > 0, held


@then("the worker removes it when it is older than seven days")
def _retention(farm):
    w = farm.workers["w1"]
    w.sweep_jobs(now=time.time() + 6 * 24 * 3600)
    assert w.held_checkpoints(), "kept at six days"
    w.sweep_jobs(now=time.time() + 8 * 24 * 3600)
    assert w.held_checkpoints() == [] and not folder(farm).exists()


@then(parsers.parse('the job fails saying "{text}"'))
def _fails(farm, text):
    info = farm.wait_state(farm.who, farm.jobs[0], ("failed", "paused"))
    assert info["state"] == "failed" and text in info["reason"], info


@when(parsers.parse('the worker "{name}" stops politely'))
def _polite(farm, name):
    farm.run(farm.workers[name].graceful_stop(), 30)
    farm.worker_tasks[name].cancel()


@then(parsers.parse('the job waits for "{name}" and says it holds the checkpoint'))
def _waits(farm, name):
    info = wait(
        lambda: (lambda i: i if i and i["state"] == "queued" and name in i["reason"] else None)(
            farm.job_info(farm.who, farm.jobs[0])
        ),
        what="the job to wait for its worker",
    )
    assert "checkpoint" in info["reason"] and info["checkpoint_step"] > 0, info


@when(parsers.parse('the worker "{name}" connects again'))
def _again(farm, name):
    farm.add_worker(name, "stub gpu a")


@then(parsers.parse('the job stays waiting for "{name}" while "{other}" is idle'))
def _stays(farm, name, other):
    wait(
        lambda: (farm.job_info(farm.who, farm.jobs[0]) or {}).get("state") == "queued",
        what="the job to be queued",
    )
    time.sleep(1.5)
    info = farm.job_info(farm.who, farm.jobs[0])
    assert info["state"] == "queued" and f"waiting for {name} to come back" in info["reason"], info
    idle = [d for d in farm.call(client.status, farm.who)["devices"] if d["worker"] == other]
    assert idle and idle[0]["state"] == "idle", idle


@then(parsers.parse('the job finishes on "{name}"'))
def _finishes_on(farm, name):
    farm.final = farm.wait_state(farm.who, farm.jobs[0], ("done", "failed"), timeout=40)
    assert farm.final["state"] == "done" and farm.final["worker"] == name, farm.final
