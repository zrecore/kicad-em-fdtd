"""Steps for features/farm_gpu_uuid_change.feature: a Vulkan GPU the stub lists under a new uuid (its work
folder's "stub-relist" file, farm_stub/stub_solver.py), recorded again by the worker's pre-job check. Every
uuid is synthetic."""

import asyncio
import json
from pathlib import Path

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from conftest import spec
from emfdtd_plugin.farm import agent, client
from emfdtd_plugin.farm.worker import REKEY_BY_HAND, Worker
from farm_stub.paths import STUB
from test_farm_tinygpu import EGPU, GPU_A, _record, _work

scenarios("features/farm_gpu_uuid_change.feature")

GPU_B = "eeee5555ffff6666aaaa7777bbbb8888"  # the stub's second Vulkan GPU
NEW_A = "9f0e1d2c3b4a59687766554433221100"  # GPU A's uuid after a "restart" (synthetic)
NEW_A2 = "8e1d2c3b4a5968778899aabbccddeeff"  # a second look-alike's uuid (synthetic)
NEW_EGPU = "746710de2803abcd"  # an eGPU uuid with the same vendor and device (synthetic)
SPEED_A = 123.0  # GPU A's recorded speed history, Mcells/s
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
        )  # fmt: skip
        w._load_speed()
        rk["worker"] = w
    return rk["worker"]


def _list_calls(work):
    """How many device listings the stub has answered in this folder."""
    path = Path(work) / "stub-list-calls"
    return len(path.read_text().splitlines()) if path.exists() else 0


# --- end to end ------------------------------------------------------------------------------------------


@given('a worker "w1" offering the stub GPU A by its uuid prefix')
def _g_w1(farm, rk, capsys):
    """GPU A is offered by the prefix "aaaa" (as a real configuration names a GPU by its uuid's start). capsys
    is asked for here, so it captures the worker's stdout (the agent's log) from the start."""
    farm.add_worker("w1", "aaaa")
    rk["work"] = farm.tmp / "work-w1"
    rk["farm_worker"] = farm.workers["w1"]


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
    assert f"device {NEW_A}" in Path(got["summary.txt"]).read_text()


@then('the coordinator shows GPU A of "w1" under the new uuid only')
def _t_coord_new(farm):
    """The reconnect's hello offered the new uuid; the old one is not a device of w1 any more."""
    uuids = {d["uuid"] for d in farm.call(client.status, "alice")["devices"] if d["worker"] == "w1"}
    assert NEW_A in uuids and GPU_A not in uuids, uuids


@then('the recorded devices of "w1" name the new uuid and not the old one')
def _t_recorded_w1(rk):
    """devices.json moved the row to the new uuid."""
    uuids = [d["uuid"] for d in json.loads((rk["work"] / "devices.json").read_text())]
    assert NEW_A in uuids and GPU_A not in uuids, uuids


@then("the worker's log says GPU A changed uuid after a restart and was recorded again")
def _t_log(capsys):
    """One line in the agent's log (the worker's stdout)."""
    out = capsys.readouterr().out
    line = f"GPU Stub GPU A (Stub 1.0) changed uuid {GPU_A[:4]}... -> {NEW_A[:4]}... after a restart; "
    line += "re-recorded"
    assert line in out, out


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
    "GPU A"
)
def _g_agent(rk):
    """agent.json in the test's own farm folder (the autouse fixture), and the worker an agent start makes
    from it: config_update writes agent.json."""
    cfg = {
        "solver": STUB, "devices": ["aaaa", "Stub GPU B"], "turn": {"mode": "none", "lock_command": []},
        "device_locks": {"aaaa": []}, "work": str(rk["work"]),
    }  # fmt: skip
    agent.save(cfg)
    rk.update(allow=["aaaa", "Stub GPU B"], locks={"aaaa": []}, config_update=agent.update_saved)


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
    rk["device"] = EGPU if what == "the eGPU" else GPU_A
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
    "uuid"
)
def _t_agent(rk):
    """agent.json: the entry that named GPU A by prefix names NEW_A's start; the name entry stays; the
    device_locks key moved; the worker's own allow list and locks changed the same way."""
    cfg = agent.load()
    assert cfg["devices"] == [NEW_A[:4], "Stub GPU B"], cfg
    assert cfg["device_locks"] == {NEW_A[:4]: []}, cfg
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
