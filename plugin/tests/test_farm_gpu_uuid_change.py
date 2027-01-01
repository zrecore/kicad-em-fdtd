"""Steps for features/farm_gpu_uuid_change.feature: a Vulkan GPU the stub lists under a new uuid (its work
folder's "stub-relist" file, farm_stub/stub_solver.py), recorded again by the worker's pre-job check. Every
uuid is synthetic."""

import asyncio
import json
import time
from pathlib import Path

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from conftest import spec
from emfdtd_plugin.farm import agent, cli, client, pki, policy
from emfdtd_plugin.farm.worker import REKEY_BY_HAND, REKEY_KINDS_DEFAULT, Worker
from farm_stub.paths import STUB
from test_farm_tinygpu import EGPU, GPU_A, _record, _work

scenarios("features/farm_gpu_uuid_change.feature")

GPU_B = "eeee5555ffff6666aaaa7777bbbb8888"  # the stub's second Vulkan GPU
NEW_A = "9f0e1d2c3b4a59687766554433221100"  # GPU A's uuid after a "restart" (synthetic)
NEW_A2 = "8e1d2c3b4a5968778899aabbccddeeff"  # a second look-alike's uuid (synthetic)
NEW_EGPU = "746710de2803abcd"  # an eGPU uuid with the same vendor and device (synthetic)
SPEED_A = 123.0  # GPU A's recorded speed history, Mcells/s
APPLE = "a1e0a1e0a1e0a1e0a1e0a1e0a1e0a1e0"  # the stub's Apple GPU under KosmicKrisp (synthetic; stub-apple)
NEW_APPLE = "7c3b5a6d4e2f10987766554433221100"  # its uuid after a "restart" (synthetic)
BOTH_KINDS = ["integrated", "discrete"]  # rerecord_kinds that allows discrete cards too
CHANGES = {  # the Examples rows: the look-alike's row besides its new uuid
    'the name "Stub GPU C"': {"name": "Stub GPU C"},
    'the driver "Stub 2.0"': {"driver": "Stub 2.0"},
    "an integrated kind": {"discrete": False},
    "the TinyGPU backend": {"backend": "tinygpu"},
}


@pytest.fixture
def rk():
    """The scenario's state: the work folder, the worker, what the check said, the files before it."""
    return {}


def _relist(work, changes):
    """Writes the stub's relist file: {uuid: [changes, ...]} (farm_stub/stub_solver.py)."""
    (Path(work) / "stub-relist").write_text(json.dumps(changes))


def _files(work):
    """The recorded devices and speed history as text (None for a missing file), to see that nothing moved."""
    return {
        n: (work / n).read_text() if (work / n).exists() else None for n in ("devices.json", "speed.json")
    }


def _worker(rk):
    """The scenario's worker on its folder (made at first use, so an agent configuration step may come
    first), with the speed history loaded as run_forever loads it."""
    if "worker" not in rk:
        w = Worker(
            {}, "", 0, STUB, rk["work"], rk.get("allow", ["aaaa", "eeee"]), no_lock=True,
            device_locks=rk.get("locks"), config_update=rk.get("config_update"),
            rerecord_kinds=rk.get("kinds", REKEY_KINDS_DEFAULT),
        )  # fmt: skip
        w._load_speed()
        rk["worker"] = w
    return rk["worker"]


def _list_calls(work):
    """How many device listings the stub has answered in this folder."""
    path = Path(work) / "stub-list-calls"
    return len(path.read_text().splitlines()) if path.exists() else 0


# --- end to end ------------------------------------------------------------------------------------------


def _apple_worker(farm, rk, limits=None, record=True, **kw):
    """Worker "w1" on the farm's loop offering the stub's Apple GPU by its uuid prefix, recorded first (unless
    `record` is False: a worker started again on its folder) as `devices --save` records it: the live JSON
    listing with stub-apple in the folder, where choose keeps KosmicKrisp, the newer Vulkan driver of the one
    integrated GPU. `limits` are the coordinator's policy limits for w1."""
    work = _work(farm.tmp, "w1", tinygpu="")
    (work / "stub-apple").write_text("on\n")
    if record:
        _record(work, [APPLE[:4]])
    policy.add_device("worker", "w1", limits=limits)
    bundle = pki.issue("worker", "w1")

    async def make():
        """The worker, connected."""
        w = Worker(
            bundle, "127.0.0.1", farm.coord.port, STUB, work, [APPLE[:4]], no_lock=True, heartbeat=0.3,
            checkpoint_wait_s=1.0, **kw,
        )  # fmt: skip
        farm.workers["w1"] = w
        farm.worker_tasks["w1"] = asyncio.ensure_future(w.run_forever())
        await asyncio.wait_for(w.connected.wait(), 15)
        return w

    rk["work"] = work
    return farm.run(make())


@given('a worker "w1" offering the Apple GPU by its uuid prefix')
def _g_w1(farm, rk, capsys):
    """The Apple GPU is offered by its uuid prefix (as the M1's agent.json names it). capsys is asked for
    here, so it captures the worker's stdout (the agent's log) from the start."""
    _apple_worker(farm, rk)


@when('"alice" submits a plain job')
def _w_submit(farm):
    """A short job with default settings, not pinned (a pin by the old uuid's prefix would follow the old
    uuid)."""
    farm.who = "alice"
    farm.submit("alice", spec())


@then("the job finishes within 20 seconds on the new uuid")
def _t_done_new(farm):
    """The first offer was refused (it named the old uuid), the worker connected again and the retry ran on
    the new uuid: the stub's summary names the device it was given."""
    info = farm.wait_state("alice", farm.jobs[-1], ("done", "failed"), timeout=20)
    assert info["state"] == "done", info
    got = farm.call(client.fetch, "alice", farm.jobs[-1], str(farm.tmp / "got"))
    assert f"device {NEW_APPLE}" in Path(got["summary.txt"]).read_text()


@then('the coordinator shows the Apple GPU of "w1" under the new uuid only')
def _t_coord_new(farm):
    """The reconnect's hello offered the new uuid; the old one is not a device of w1 any more."""
    uuids = {d["uuid"] for d in farm.call(client.status, "alice")["devices"] if d["worker"] == "w1"}
    assert uuids == {NEW_APPLE}, uuids


@then('the recorded devices of "w1" name the new uuid and not the old one')
def _t_recorded_w1(rk):
    """devices.json moved the row to the new uuid."""
    uuids = [d["uuid"] for d in json.loads((rk["work"] / "devices.json").read_text())]
    assert uuids == [NEW_APPLE], uuids


@then("the worker's log says the Apple GPU changed uuid after a restart and was recorded again")
def _t_log(capsys):
    """One line in the agent's log (the worker's stdout)."""
    out = capsys.readouterr().out
    line = f"GPU Apple M1 Pro (KosmicKrisp stub) changed uuid {APPLE[:4]}... -> {NEW_APPLE[:4]}... after a "
    line += "restart; re-recorded"
    assert line in out, out


@given("a worker folder that records the Apple GPU")
def _g_apple_folder(rk, tmp_path):
    """devices.json as `devices --save` writes it on a Mac that lists its GPU under two drivers."""
    rk["work"] = _work(tmp_path, "rk-apple", tinygpu="")
    (rk["work"] / "stub-apple").write_text("on\n")
    _record(rk["work"], [APPLE[:4]])
    rk["allow"] = [APPLE[:4]]


@then(parsers.parse("the recorded devices hold the Apple GPU {how}, with its KosmicKrisp driver"))
def _t_apple_rows(rk, how):
    """One row: the KosmicKrisp device (MoltenVK's row of the same GPU is not recorded), under the uuid
    named."""
    rows = json.loads((rk["work"] / "devices.json").read_text())
    want = NEW_APPLE if "new uuid" in how else APPLE
    assert [(d["uuid"], d["name"], d["driver"]) for d in rows] == [(want, "Apple M1 Pro", "KosmicKrisp stub")]


@when("the stub lists the Apple GPU under a new uuid, as after a restart")
def _w_apple_new(rk):
    """The KosmicKrisp device under NEW_APPLE; the MoltenVK device (same name, all-zero uuid) is still
    listed."""
    _relist(rk["work"], {APPLE: [{"uuid": NEW_APPLE}]})


@then("the check refuses the job, saying the Apple GPU was recorded again under the new uuid")
def _t_apple_why(rk):
    """Recorded again under NEW_APPLE, not under MoltenVK's uuid."""
    assert "recorded again" in rk["why"] and NEW_APPLE[:4] in rk["why"], rk["why"]


@given("a worker folder that records only the stub GPU A of two identical cards")
def _g_twin(rk, tmp_path):
    """Only GPU A is recorded (the allow list), as on a machine whose second, identical card is left out."""
    rk["work"] = _work(tmp_path, "rk-twin", tinygpu="")
    _record(rk["work"], ["aaaa"])
    rk["allow"] = ["aaaa"]


@given("the worker records discrete GPUs again too")
def _g_both_kinds(rk):
    """rerecord_kinds integrated and discrete (the stub's GPUs A and B are discrete)."""
    rk["kinds"] = BOTH_KINDS


@then("the check refuses the job as not present, saying a discrete GPU is not recorded again by look")
def _t_twin_why(rk):
    """The default kinds: no discrete card is taken for another, and the fix by hand is named."""
    why = rk["why"]
    assert why.startswith("the GPU is not present any more"), why
    assert "a discrete GPU is not recorded again by look" in why and REKEY_BY_HAND in why, why


# --- the check itself --------------------------------------------------------------------------------------


@given("a worker folder that records the stub GPUs A and B, with a speed history for GPU A")
def _g_folder(rk, tmp_path):
    """devices.json as `devices --save` writes it (the live JSON listing), and speed.json with GPU A's."""
    rk["work"] = _work(tmp_path, "rk", tinygpu="")
    _record(rk["work"], ["aaaa", "eeee"])
    speed = {"speed": {GPU_A: SPEED_A}, "rates": {GPU_A: [SPEED_A]}}
    (rk["work"] / "speed.json").write_text(json.dumps(speed))


@given(
    "an agent configuration offering GPU A by its uuid prefix and GPU B by its name, with its own turn for "
    "GPU A, and discrete GPUs recorded again"
)
def _g_agent(rk):
    """agent.json in the test's own farm folder (the autouse fixture), and the worker an agent start makes
    from it (`worker --from-agent`: config_update writes agent.json, rerecord_kinds comes from it)."""
    cfg = {
        "solver": STUB, "devices": ["aaaa", "Stub GPU B"], "turn": {"mode": "none", "lock_command": []},
        "device_locks": {"aaaa": []}, "work": str(rk["work"]), "rerecord_kinds": BOTH_KINDS,
    }  # fmt: skip
    agent.save(cfg)
    ns = cli._args_from_agent(__import__("argparse").Namespace())
    rk.update(
        allow=ns.device, locks=ns.device_locks, kinds=ns.rerecord_kinds, config_update=agent.update_saved
    )


@when("the stub lists GPU A under a new uuid, as after a restart")
def _w_new_uuid(rk):
    """The live listing has GPU A, with the same name, driver and kind, under NEW_A only."""
    _relist(rk["work"], {GPU_A: [{"uuid": NEW_A}]})


@when("the stub lists two devices that look like GPU A, under two new uuids")
def _w_two(rk):
    """Two look-alikes: no way to tell which is GPU A."""
    _relist(rk["work"], {GPU_A: [{"uuid": NEW_A}, {"uuid": NEW_A2}]})


@when(parsers.parse("the stub lists GPU A under a new uuid with {change}"))
def _w_changed(rk, change):
    """One device under a new uuid that differs from GPU A's record in one field."""
    _relist(rk["work"], {GPU_A: [{"uuid": NEW_A, **CHANGES[change]}]})


@when("the stub lists GPU A under the uuid of a recorded GPU with GPU A's name")
def _w_recorded_uuid(rk):
    """A row named like GPU A under GPU B's uuid (GPU B is listed too): a recorded uuid is its own device."""
    _relist(rk["work"], {GPU_A: [{"uuid": GPU_B}]})


@given("a worker folder that records the stub eGPU beside GPU A")
def _g_egpu_folder(rk, tmp_path):
    """The stub lists its TinyGPU eGPU (stub-tinygpu ready); GPU A and the eGPU are recorded."""
    rk["work"] = _work(tmp_path, "rk-egpu")
    _record(rk["work"], ["aaaa", "7467"])
    rk.update(allow=["aaaa", "7467"], locks={"7467": []})


@when("the stub lists the eGPU under a new uuid with the same name and driver")
def _w_egpu_new(rk):
    """Exactly one TinyGPU row that looks like the eGPU, under another uuid."""
    _relist(rk["work"], {EGPU: [{"uuid": NEW_EGPU}]})


@when(parsers.parse("the worker checks {what} before a job"))
def _w_check(rk, what):
    """The pre-job live check (_check_present) of GPU A or the eGPU, as _run_offer makes it."""
    w = _worker(rk)
    rk["before"] = _files(rk["work"])
    rk["device"] = {"the eGPU": EGPU, "the Apple GPU": APPLE}.get(what, GPU_A)
    rk["why"] = asyncio.run(w._check_present(rk["device"]))


@then("the check refuses the job, saying GPU A was recorded again under the new uuid")
def _t_rekeyed_why(rk):
    """A refusal (the job was offered for the old uuid) that names both uuids' starts."""
    why = rk["why"]
    assert why.startswith("the GPU is not present any more") and "recorded again" in why, why
    assert GPU_A[:4] in why and NEW_A[:4] in why, why


@then("the recorded devices name the new uuid for GPU A and keep GPU B")
def _t_rows(rk):
    """devices.json: GPU A's row under NEW_A (name and driver kept), GPU B's row untouched."""
    rows = {d["uuid"]: d for d in json.loads((rk["work"] / "devices.json").read_text())}
    assert set(rows) == {NEW_A, GPU_B}, rows
    assert rows[NEW_A]["name"] == "Stub GPU A" and rows[NEW_A]["driver"] == "Stub 1.0", rows


@then("the speed history of GPU A is under the new uuid only")
def _t_speed(rk):
    """speed.json and the worker's memory carry GPU A's figure over."""
    data = json.loads((rk["work"] / "speed.json").read_text())
    assert data["speed"] == {NEW_A: SPEED_A} and data["rates"] == {NEW_A: [SPEED_A]}, data
    assert rk["worker"]._speed == {NEW_A: SPEED_A}


@then(
    "the agent configuration offers the new uuid prefix and GPU B by its name, with its own turn for the new "
    "uuid, and keeps rerecord_kinds"
)
def _t_agent(rk):
    """agent.json: the entry that named GPU A by prefix names NEW_A's start; the name entry stays; the
    device_locks key moved; rerecord_kinds is kept; the worker's own allow list and locks changed the same
    way."""
    cfg = agent.load()
    assert cfg["devices"] == [NEW_A[:4], "Stub GPU B"], cfg
    assert cfg["device_locks"] == {NEW_A[:4]: []}, cfg
    assert cfg["rerecord_kinds"] == BOTH_KINDS, cfg
    w = rk["worker"]
    assert w.allow == [NEW_A[:4], "Stub GPU B"] and w.device_locks == {NEW_A[:4]: []}, (
        w.allow,
        w.device_locks,
    )


@then("the worker offers GPU A under the new uuid when it next connects")
def _t_hello(rk):
    """The hello's devices (made from devices.json, allow list applied) name NEW_A with GPU A's speed, and the
    worker asks for that new session."""
    w = rk["worker"]
    wire = {d["uuid"]: d for d in w.hello(w.recorded_devices())["devices"]}
    assert set(wire) == {NEW_A, GPU_B}, wire
    assert wire[NEW_A]["mcells_per_s"] == SPEED_A
    assert w._rehello is True


@when("the worker checks the old uuid again")
def _w_again(rk):
    """A later offer for the old uuid, before the new session."""
    rk["calls"] = _list_calls(rk["work"])
    rk["why"] = asyncio.run(rk["worker"]._check_present(GPU_A))


@then("the check refuses it without listing the GPUs again")
def _t_no_list(rk):
    """Answered from the worker's memory of the change: no GPU call."""
    assert "recorded again" in rk["why"], rk["why"]
    assert _list_calls(rk["work"]) == rk["calls"]


@then("the check refuses the job as not present, naming both new uuids and the fix by hand")
def _t_two_named(rk):
    """Both look-alikes by their uuid's first 8 digits, and the section of docs/farm.md."""
    why = rk["why"]
    assert why.startswith("the GPU is not present any more"), why
    assert NEW_A[:8] in why and NEW_A2[:8] in why and REKEY_BY_HAND in why, why


@then("the check refuses the job as not present, naming the fix by hand")
def _t_fix_named(rk):
    """Not present, and the fix by hand."""
    why = rk["why"]
    assert why.startswith("the GPU is not present any more") and REKEY_BY_HAND in why, why


@then("the check refuses the job as not present")
def _t_not_present(rk):
    """The plain refusal of a missing device (an eGPU: no advice about a uuid change)."""
    assert rk["why"] == "the GPU is not present any more", rk["why"]


@then("nothing was recorded again")
def _t_nothing(rk):
    """devices.json and speed.json unchanged, no change remembered, no new session asked for."""
    _t_nothing_egpu(rk)


@then("nothing was recorded again for the eGPU")
def _t_nothing_egpu(rk):
    """As above, for the eGPU's folder."""
    w = rk["worker"]
    assert _files(rk["work"]) == rk["before"]
    assert w._rekeyed == {} and w._rehello is False
    assert "uuid_changed" not in w._state


# --- checkpoints that were written on the old uuid ----------------------------------------------------------

SEVERAL_SECONDS = {"lines": 80, "sleep": 0.1, "checkpoint_lines": 5}  # a stub solve of about 8 s
TWO_RUNS = {"lines": 60, "sleep": 0.05, "checkpoint_lines": 5}  # about 3 s: one pause at a 2.4 s ceiling
JOB = "0123456789abcdef0123456789abcdef"  # a job id as the scheduler makes them


@given('a worker "w1" offering the Apple GPU by its uuid prefix, with a time limit of 0.04 minutes')
def _g_w1_ceiling(farm, rk):
    """A 2.4 s ceiling: a longer job pauses at a checkpoint for its owner."""
    _apple_worker(farm, rk, limits={"max_minutes": 0.04})


@when('"alice" submits a job that runs for a few seconds and writes checkpoints')
def _w_few(farm):
    """About 8 s of stub steps with a checkpoint every 5."""
    farm.who = "alice"
    farm.submit("alice", spec(), **SEVERAL_SECONDS)


@when('"alice" submits a job that needs two runs')
def _w_two(farm):
    """About 3 s of stub steps: one pause at the ceiling."""
    farm.who = "alice"
    farm.submit("alice", spec(), **TWO_RUNS)


def _wait(check, what, seconds=15.0):
    """Waits until `check()` is true (polling the coordinator from the test thread); returns its value."""
    end = time.time() + seconds
    while time.time() < end:
        got = check()
        if got:
            return got
        time.sleep(0.1)
    raise AssertionError(what)


@when("the job has written its first checkpoint")
def _w_first_ckpt(farm):
    """The coordinator knows a checkpoint step of the first job."""
    _wait(lambda: (farm.job_info("alice", farm.jobs[0]) or {}).get("checkpoint_step"), "a first checkpoint")


@when('the worker "w1" stops politely')
def _w_polite(farm):
    """As `agent stop` (or a reboot's logout) does: the solve pauses at a checkpoint and the worker leaves;
    the coordinator holds the job for w1."""
    farm.run(farm.workers["w1"].graceful_stop(), 30)
    farm.worker_tasks["w1"].cancel()


@when('the worker "w1" starts again on the same folder')
def _w_again(farm, rk):
    """A new worker process on w1's folder, devices.json as recorded before the restart (the old uuid), as an
    agent started at login after a reboot."""
    _apple_worker(farm, rk, record=False)


@when("the job is paused at a checkpoint")
def _w_paused(farm):
    """The first job paused at the ceiling, with a checkpoint step."""
    info = farm.wait_state("alice", farm.jobs[0], ("paused",))
    assert info["checkpoint_step"], info


@then("the coordinator keeps the paused job's checkpoint on the new uuid")
def _t_ckpt_device(farm):
    """The reconnect's hello reported the checkpoint on NEW_APPLE, and the paused job took it."""
    job = farm.coord.sched.jobs[farm.jobs[0]]
    assert job.state == "paused" and job.ckpt["device"] == NEW_APPLE, (job.state, job.ckpt)


@when('"alice" resumes the paused job')
def _w_resume(farm):
    """The owner's resume."""
    farm.call(client.resume, "alice", farm.jobs[0])


@then("the checkpointed job finishes within 30 seconds on the new uuid, resumed at its checkpoint step")
def _t_resumed_new(farm):
    """It ran on NEW_APPLE from its checkpoint. The stub resumes a checkpoint on any device; the real solver
    refuses one written under another device uuid (exit 65, docs/checkpoint.md), and the farm then starts the
    job again from step 0 (farm_checkpoint.feature): either way it is no longer held for a gone device."""
    info = farm.wait_state("alice", farm.jobs[0], ("done", "failed"), timeout=30)
    assert info["state"] == "done", info
    got = farm.call(client.fetch, "alice", farm.jobs[0], str(farm.tmp / "got0"))
    text = Path(got["summary.txt"]).read_text()
    assert f"device {NEW_APPLE}" in text and "resumed at step" in text, text


@given("a job folder holding a checkpoint written on GPU A")
def _g_ckpt(rk):
    """A checkpoint sidecar (what the hello reports) naming GPU A's old uuid."""
    folder = rk["work"] / "jobs" / JOB
    folder.mkdir(parents=True)
    side = {"job": JOB, "step": 20, "device": GPU_A, "written": 0}
    (folder / "checkpoint.json").write_text(json.dumps(side))


@then("the job's checkpoint record names the new uuid")
def _t_ckpt_moved(rk):
    """The sidecar's device moved; the rest stayed."""
    data = json.loads((rk["work"] / "jobs" / JOB / "checkpoint.json").read_text())
    assert data == {"job": JOB, "step": 20, "device": NEW_A, "written": 0}, data


# --- the reconnect ---------------------------------------------------------------------------------------


class _Writer:
    """A session's writer that only counts closes."""

    def __init__(self):
        self.closes = 0

    def close(self):
        """Counts one close (an end of the session)."""
        self.closes += 1


@when(parsers.parse("{what} is still going on at a heartbeat"))
def _w_busy(rk, what):
    """Something runs on the worker: a solve (running) or a run's cleanup (_cleanups)."""
    w = rk["worker"]
    if "solve" in what:
        w.running["f" * 32] = object()
    else:
        w._cleanups.add("a cleanup")
    rk["writer"] = _Writer()
    rk["ended"] = w._maybe_rehello(rk["writer"])


@then("the worker keeps its session")
def _t_kept(rk):
    """No close while anything runs (a session end would stop every running solver)."""
    assert rk["ended"] is False and rk["writer"].closes == 0 and rk["worker"]._rehello is True


@when("nothing runs any more at the next heartbeat")
def _w_idle(rk):
    """The solve or cleanup is over."""
    w = rk["worker"]
    w.running.clear()
    w._cleanups.clear()
    rk["ended"] = w._maybe_rehello(rk["writer"])


@then("the worker ends its session once, to connect again")
def _t_ended(rk):
    """One close; a later heartbeat does not close again."""
    w = rk["worker"]
    assert rk["ended"] is True and rk["writer"].closes == 1 and w._rehello is False
    assert w._maybe_rehello(rk["writer"]) is False and rk["writer"].closes == 1


# --- the setting -------------------------------------------------------------------------------------------

BASE = {"solver": STUB, "devices": ["stub gpu a"], "turn": {"mode": "none", "lock_command": []}}


@then("an agent configuration without rerecord_kinds records only integrated GPUs again")
def _t_kinds_default(tmp_path):
    """Absent: left out of the validated configuration; the worker's default is integrated only."""
    assert "rerecord_kinds" not in agent.validate(BASE)
    w = Worker({}, "", 0, STUB, tmp_path / "w", ["aaaa"], no_lock=True)
    assert w.rerecord_kinds == ("integrated",) == REKEY_KINDS_DEFAULT


@then("an agent configuration with rerecord_kinds integrated and discrete reaches the worker")
def _t_kinds_set(tmp_path):
    """Saved, then read back as `worker --from-agent` reads it."""
    agent.save({**BASE, "rerecord_kinds": BOTH_KINDS})
    ns = cli._args_from_agent(__import__("argparse").Namespace())
    w = Worker({}, "", 0, STUB, tmp_path / "w", ns.device, no_lock=True, rerecord_kinds=ns.rerecord_kinds)
    assert w.rerecord_kinds == tuple(BOTH_KINDS)


@then("rerecord_kinds with an unknown kind, or a kind twice, is refused")
def _t_kinds_bad():
    """Only worker.REKEY_KINDS, each once, in a list."""
    for bad in (["virtual"], ["discrete", "discrete"], "discrete", [True]):
        with pytest.raises(agent.AgentError):
            agent.validate({**BASE, "rerecord_kinds": bad})


@then('"--rerecord-kinds none" turns it off')
def _t_kinds_none():
    """The flag: none gives [], a list its kinds; an unknown kind is refused."""
    assert agent.parse_rerecord_kinds("none") == []
    assert agent.parse_rerecord_kinds("integrated, discrete") == BOTH_KINDS
    assert agent.validate({**BASE, "rerecord_kinds": []})["rerecord_kinds"] == []
    with pytest.raises(agent.AgentError):
        agent.parse_rerecord_kinds("integrated,card")
