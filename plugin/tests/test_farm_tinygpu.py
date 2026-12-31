"""Step definitions for features/farm_tinygpu.feature: an NVIDIA eGPU on a Mac (TinyGPU) as a farm device
with its
own turn. Everything here runs the stub solver (tests/farm_stub): never the real card, whose tinygrad would
miss
its caches under the tests' temporary HOME (docs/tinygpu.md)."""

import asyncio
import contextlib
import fcntl
import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from emfdtd_plugin.farm import agent, autostart, client, pki, policy, procs
from emfdtd_plugin.farm import worker as worker_mod
from emfdtd_plugin.farm.coordinator import Coordinator
from emfdtd_plugin.farm.gui.controller import Settings
from emfdtd_plugin.farm.worker import Worker, device_backend
from farm_stub.paths import FILELOCK, STUB
from test_farm_agent import _cli, _json

scenarios("features/farm_tinygpu.feature")

EGPU = "746710de28030000"
GPU_A = "aaaa1111bbbb2222cccc3333dddd4444"


@pytest.fixture
def tg():
    """The scenario's state; every lock file it holds is released at the end."""
    c = {"held": []}
    yield c
    for fd in c["held"]:
        with contextlib.suppress(OSError):
            os.close(fd)


def _hold(path):
    """Takes an exclusive flock on `path` in this process (someone else has that GPU) and returns the fd."""
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def _lock(tmp, name):
    """A FILELOCK command for one GPU: [python, filelock.py, LOCKFILE, LOG]; returns (command, lockfile,
    log)."""
    lockfile, log = tmp / f"{name}.lock", tmp / f"{name}.log"
    return [sys.executable, FILELOCK, str(lockfile), str(log)], lockfile, log


def _work(tmp, name, tinygpu="ready"):
    """A worker's folder whose stub solver lists the eGPU too (the stub reads ./stub-tinygpu)."""
    work = tmp / ("work-" + name)
    work.mkdir(parents=True, exist_ok=True)
    if tinygpu:
        (work / "stub-tinygpu").write_text(tinygpu)
    return work


def _record(work, allow):
    """What `devices --save` records for this worker: the live JSON listing, allow list applied."""
    w = Worker({}, "", 0, STUB, work, allow, no_lock=True)
    devs = asyncio.run(w.devices())
    w.save_devices(devs)
    return devs


def _mac_worker(farm, name, allow, **kw):
    """A worker on the farm's loop with the stub solver, offering `allow` (recorded first, as setup does)."""
    work = _work(farm.tmp, name)
    _record(work, allow)
    policy.add_device("worker", name)
    bundle = pki.issue("worker", name)
    kw.setdefault("checkpoint_wait_s", 1.0)

    async def make():
        w = Worker(bundle, "127.0.0.1", farm.coord.port, STUB, work, allow, **{"heartbeat": 0.3, **kw})
        farm.workers[name] = w
        farm.worker_tasks[name] = asyncio.ensure_future(w.run_forever())
        await asyncio.wait_for(w.connected.wait(), 15)
        return w

    return farm.run(make())


# --- the device list ---------------------------------------------------------------------------------------


@given("the stub solver lists a TinyGPU eGPU beside its Vulkan GPUs")
def _g_list(tg, tmp_path):
    """The eGPU is ready (setup compiled its kernels)."""
    tg["work"] = _work(tmp_path, "list")


@given("the stub solver lists a TinyGPU eGPU that setup has not prepared")
def _g_list_unprepared(tg, tmp_path):
    """The eGPU is attached but setup has not run."""
    tg["work"] = _work(tmp_path, "list", "unprepared")


@when("the worker lists the devices through a lock command that prints its own lines first")
def _w_list(tg, tmp_path):
    """list_devices through a FILELOCK command (it prints a line on stdout before the solver's document)."""
    cmd, _, tg["lock_log"] = _lock(tmp_path, "gpu")
    w = Worker({}, "", 0, STUB, tg["work"], ["stub", "7467"], lock_command=cmd)
    tg["found"] = asyncio.run(w.list_devices())


def _found(tg, name):
    """The listed device of that name."""
    return next(d for d in tg["found"] if d["name"] == name)


@then(
    parsers.parse(
        'the eGPU "{name}" is listed as a discrete {gib:f} GiB device with backend "{backend}" and usable'
    )
)
def _t_egpu(tg, name, gib, backend):
    """The TinyGPU row with its backend and memory."""
    d = _found(tg, name)
    assert d["backend"] == backend and d["discrete"] and d["usable"], d
    assert abs(d["memory_bytes"] / (1 << 30) - gib) < 1e-9 and d["uuid"] == EGPU, d


@then(parsers.parse('the device "{name}" has backend "{backend}"'))
def _t_backend(tg, name, backend):
    """A Vulkan row says so."""
    assert _found(tg, name)["backend"] == backend


@then(parsers.parse('the device "{name}" is not usable'))
def _t_unusable(tg, name):
    """Below Vulkan 1.2."""
    assert _found(tg, name)["usable"] is False


@then(parsers.parse('the eGPU "{name}" is listed but not usable'))
def _t_listed_unusable(tg, name):
    """Before setup: listed, not usable."""
    assert _found(tg, name)["usable"] is False


@then(parsers.parse('a worker allowed "{allow}" offers no device'))
def _t_none(tg, allow):
    """choose() drops it."""
    w = Worker({}, "", 0, STUB, tg["work"], [allow], no_lock=True)
    assert asyncio.run(w.devices()) == []


@given("a devices.json recorded by an older agent, with no backend")
def _g_old_record(tg, tmp_path):
    """The shape devices.json had before 2026-12-26."""
    work = tmp_path / "work-old"
    work.mkdir()
    old = {"name": "Stub GPU A", "uuid": GPU_A, "discrete": True, "memory_bytes": 8 << 30, "vulkan": [1, 4]}
    (work / "devices.json").write_text(json.dumps([{**old, "driver": "Stub", "usable": True}]))
    tg["work"] = work


@then(parsers.parse('the recorded device "{name}" has backend "{backend}" when the worker offers it'))
def _t_old_record(tg, name, backend):
    """The hello says vulkan for it."""
    w = Worker({}, "", 0, STUB, tg["work"], ["stub gpu a"], no_lock=True)
    wire = w._wire_devices(w.recorded_devices())
    assert [d["backend"] for d in wire if d["name"] == name] == [backend], wire


# --- the coordinator ---------------------------------------------------------------------------------------


@given('a worker "mac" offering the stub Vulkan GPU A and the eGPU, with no lock')
def _g_mac_nolock(farm):
    """Both devices, nobody else's."""
    _mac_worker(farm, "mac", ["stub gpu a", "7467"], no_lock=True)


def _listing(farm):
    """The coordinator's device rows (what `queue --json` and the Farm tab get)."""
    return farm.call(client.status, "alice")["devices"]


@then(parsers.parse('the coordinator lists "{name}" of "{worker}" with backend "{backend}"'))
def _t_listing(farm, name, worker, backend):
    """The row keeps the backend the worker sent."""
    rows = [d for d in _listing(farm) if d["worker"] == worker and d["name"] == name]
    assert [d["backend"] for d in rows] == [backend], rows


@then(parsers.parse('the queue text names the backend of every device of "{worker}"'))
def _t_queue_text(farm, worker, monkeypatch, capsys):
    """`queue` prints Vulkan or TinyGPU on each GPU row."""
    from emfdtd_plugin.farm import cli

    st = farm.call(client.status, "alice")
    monkeypatch.setattr(cli, "_connection", lambda: ("127.0.0.1", farm.coord.port))
    monkeypatch.setattr(cli, "_run", lambda coro: (coro.close(), st)[1])
    pki.save_identity("client", farm.clients["alice"])
    from emfdtd_plugin.farm import config

    config.set_enabled("client", True)
    cli.main(["queue"])
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.strip().startswith(worker)]
    assert any("TinyGPU" in ln and "NVIDIA AD106" in ln for ln in lines), lines
    assert any("Vulkan" in ln and "Stub GPU A" in ln for ln in lines), lines


@then(parsers.parse("a device sent with backend {sent} is kept with backend {kept}"))
def _t_clean(sent, kept):
    """_clean_devices keeps vulkan, tinygpu and cpu, and drops anything else."""
    d = {"uuid": EGPU, "name": "x"}
    if sent != "absent":
        d["backend"] = json.loads(sent)
    out = Coordinator._clean_devices([d])[0]
    assert out.get("backend") == (None if kept == "none" else kept), out


# --- per-device turns --------------------------------------------------------------------------------------


@given(
    'a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose GPU lock is held by someone else and '
    "whose eGPU takes its own turn"
)
def _g_mac_gpu_held(farm, tg):
    """The worker's lock command (the Apple GPU's) waits on a file this test holds; the eGPU has [] (none)."""
    cmd, lockfile, tg["gpu_log"] = _lock(farm.tmp, "apple")
    tg["held"].append(_hold(lockfile))
    _mac_worker(farm, "mac", ["stub gpu a", "7467"], lock_command=cmd, device_locks={"7467": []})


@given(
    'a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose eGPU\'s own lock is held by someone '
    "else"
)
def _g_mac_egpu_held(farm, tg):
    """The eGPU's own lock command waits on a file this test holds; the Apple GPU's lock is free."""
    cmd, _, tg["gpu_log"] = _lock(farm.tmp, "apple")
    ecmd, elock, tg["egpu_log"] = _lock(farm.tmp, "egpu")
    tg["held"].append(_hold(elock))
    _mac_worker(farm, "mac", ["stub gpu a", "7467"], lock_command=cmd, device_locks={"7467": ecmd})


@given('a worker "mac" offering the stub Vulkan GPU A and the eGPU, each with a lock command of its own')
def _g_mac_both(farm, tg):
    """Two free locks, one per GPU."""
    cmd, _, tg["gpu_log"] = _lock(farm.tmp, "apple")
    ecmd, _, tg["egpu_log"] = _lock(farm.tmp, "egpu")
    _mac_worker(farm, "mac", ["stub gpu a", "7467"], lock_command=cmd, device_locks={"7467": ecmd})


@given(
    'a worker "mac" offering the eGPU that relies on the coordinator\'s turn and gives the eGPU its own turn'
)
def _g_mac_coord(farm):
    """No gate holds a turn for "mac": only the eGPU's own turn can let a job run."""
    _mac_worker(farm, "mac", ["7467"], turn_from_coordinator=True, device_locks={"7467": []})


def _submit(farm, pin, **stub):
    """Alice submits a job pinned to a device of "mac"."""
    farm.who = "alice"
    return farm.submit("alice", {"profile": "bluetooth", "sets": {}, "pin": pin}, **stub)


@when('"alice" submits a job pinned to the eGPU')
def _w_pin_egpu(farm):
    """Pinned to mac:7467."""
    _submit(farm, "mac:7467")


@when('"alice" submits a job pinned to the Apple GPU')
def _w_pin_apple(farm):
    """Pinned to mac:aaaa (the stub's Vulkan GPU A)."""
    _submit(farm, "mac:aaaa")


@given(
    'a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose eGPU is offered again 3 seconds '
    "after a failed open"
)
def _g_mac_wedge(farm):
    """A short wedge wait, so the scenario sees the device come back."""
    w = _mac_worker(farm, "mac", ["stub gpu a", "7467"], no_lock=True, device_locks={"7467": []})
    w.wedge_retry_s = 3.0


@when('"alice" submits a job pinned to the eGPU whose card will not open the first time')
def _w_open_fail(farm):
    """The stub prints tinygrad's "No interface for NV:0" and exits 1, once."""
    _submit(farm, "mac:7467", open_fail_once=str(farm.tmp / "opened-once"))


@given(
    parsers.parse(
        'a worker "mac" offering the eGPU with a ceiling of {m:f} minutes, back {s:d} s after a failed open'
    )
)
def _g_mac_ceiling(farm, m, s):
    """An eGPU-only worker whose jobs pause at a short ceiling, with a short wedge wait."""
    w = _mac_worker(farm, "mac", ["7467"], no_lock=True, device_locks={"7467": []}, caps={"max_minutes": m})
    w.wedge_retry_s = float(s)


@when('"alice" submits a two-run eGPU job whose card will not open on its first resume')
def _w_two_runs_wedge(farm):
    """Two runs (a pause at the ceiling, then the rest); the first resume fails to open once, as a wedge."""
    _submit(
        farm, "mac:7467", lines=60, sleep=0.05, checkpoint_lines=5,
        open_fail_on_resume_once=str(farm.tmp / "resume-opened-once"),
    )  # fmt: skip


@when("the eGPU job pauses at a checkpoint")
def _w_paused(farm):
    """Waits for the job to pause at its ceiling with a checkpoint step."""
    farm.paused = farm.wait_state("alice", farm.jobs[0], ("paused",))
    assert farm.paused["checkpoint_step"], farm.paused


@when('"alice" resumes the eGPU job')
def _w_resume(farm):
    """emfdtd-farm resume JOB."""
    farm.call(client.resume, "alice", farm.jobs[0])


@then("the eGPU job finishes within 25 seconds, resumed at its checkpoint step")
def _t_resumed(farm):
    """It ends done, and its summary says it resumed (its checkpoint survived the failed open)."""
    info = farm.wait_state("alice", farm.jobs[0], ("done", "failed"), timeout=25)
    assert info["state"] == "done", info
    got = farm.call(client.fetch, "alice", farm.jobs[0], str(farm.tmp / "got-resumed"))
    text = Path(got["summary.txt"]).read_text()
    assert "resumed at step" in text, text


@then(
    parsers.parse(
        'within {n:d} seconds the coordinator shows the eGPU of "{worker}" not ok and the job queued again'
    )
)
def _t_offline(farm, n, worker):
    """The device row says not ok and the job has had one attempt and waits."""
    end = time.time() + n
    seen = None
    while time.time() < end:
        st = farm.call(client.status, "alice")
        dev = next(d for d in st["devices"] if d["worker"] == worker and d["uuid"] == EGPU)
        job = next(j for j in st["jobs"] if j["job"] == farm.jobs[0])
        seen = (dev.get("ok"), job["state"], job.get("attempts"))
        if dev.get("ok") is False and job["state"] == "queued" and job.get("attempts") == 1:
            return
        time.sleep(0.05)
    raise AssertionError(seen)


@given(
    'a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose eGPU is offered again 1 second after '
    "a failed open"
)
def _g_mac_wedge_short(farm):
    """A one-second wedge wait, so the second failed open comes quickly."""
    w = _mac_worker(farm, "mac", ["stub gpu a", "7467"], no_lock=True, device_locks={"7467": []})
    w.wedge_retry_s = 1.0


@when('"alice" submits a job pinned to the eGPU whose card will not open until it is power-cycled')
def _w_open_fail_always(farm):
    """The stub fails every open while the file "wedged-card" exists, and counts the attempts in it."""
    farm.wedged = farm.tmp / "wedged-card"
    farm.wedged.write_text("")
    _submit(farm, "mac:7467", open_fail_file=str(farm.wedged))


def _egpu_row(farm, worker="mac"):
    """The coordinator's row of the eGPU of `worker`."""
    st = farm.call(client.status, "alice")
    return next(d for d in st["devices"] if d["worker"] == worker and d["uuid"] == EGPU), st


@then(
    parsers.parse(
        'within {n:d} seconds the coordinator shows the eGPU of "{worker}" stood down, '
        "saying how to re-enable it"
    )
)
def _t_stood_down(farm, n, worker):
    """The row is not ok and carries the reason with the re-enable command."""
    end, seen = time.time() + n, None
    while time.time() < end:
        dev, _ = _egpu_row(farm, worker)
        seen = dev
        if dev.get("ok") is False and "--enable-device " + EGPU in (dev.get("stood_down") or ""):
            return
        time.sleep(0.05)
    raise AssertionError(seen)


@then(parsers.parse('the queue text says "{a}" and "{b}" for the eGPU'))
def _t_queue_stood(farm, a, b, monkeypatch, capsys):
    """`queue` prints the stand-down under the eGPU's row."""
    from emfdtd_plugin.farm import cli, config

    _, st = _egpu_row(farm)
    monkeypatch.setattr(cli, "_connection", lambda: ("127.0.0.1", farm.coord.port))
    monkeypatch.setattr(cli, "_run", lambda coro: (coro.close(), st)[1])
    pki.save_identity("client", farm.clients["alice"])
    config.set_enabled("client", True)
    cli.main(["queue"])
    out = capsys.readouterr().out
    line = next(ln for ln in out.splitlines() if a in ln)
    assert b in line, out


@then(
    parsers.parse("no third open of the card is tried within {n:d} seconds, though another job waits for it")
)
def _t_no_third(farm, n):
    """Two attempts, then none: another job pinned to the eGPU stays queued (the wedge wait is 1 s, so without
    the stand-down it would have been tried), and the card was opened twice in all."""
    job = _submit(farm, "mac:7467", open_fail_file=str(farm.wedged))
    time.sleep(n)
    assert farm.wedged.read_text().count("open failed") == 2, farm.wedged.read_text()
    info = next(j for j in farm.call(client.status, "alice")["jobs"] if j["job"] == job)
    assert info["state"] == "queued" and not info.get("attempts"), info


@then("a worker started again on the same folder keeps the eGPU stood down")
def _t_restart_keeps(farm):
    """A new Worker on the folder reads the record and reports the device stood down at once."""
    w0 = farm.workers["mac"]
    w = Worker({}, "", 0, STUB, w0.work_root, ["7467"], no_lock=True)

    async def beat():
        """The first heartbeat a restarted worker would send."""
        w._reload_stand_downs()
        return w._heartbeat_message()

    msg = asyncio.run(beat())
    row = next(d for d in msg["devices"] if d["uuid"] == EGPU)
    assert row["ok"] is False and "--enable-device" in row["stood_down"], msg


@when('the card is power-cycled and the eGPU is re-enabled as "agent configure --enable-device" does')
def _w_reenable(farm):
    """The card opens again; the person's re-enable drops the record (worker.enable_device)."""
    farm.wedged.unlink()
    assert worker_mod.enable_device(farm.workers["mac"].work_root, EGPU)


WEDGE_RECORD = "wedged.json"  # the work folder's record of each eGPU's wait after a failed open (worker.py)
MAC_ALLOW = ["stub gpu a", "7467"]


@given(
    'a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose eGPU is offered again 15 seconds '
    "after a failed open"
)
def _g_mac_wedge_15(farm):
    """A wait long enough for the failed open's detection, an agent restart and a 2 s watch to fall inside it
    on a loaded machine, short enough for the scenario to see it end."""
    w = _mac_worker(farm, "mac", MAC_ALLOW, no_lock=True, device_locks={"7467": []})
    w.wedge_retry_s = 15.0


@given("a farm with a coordinator from before devices could be sent not ok in a hello")
def _g_old_coordinator(farm, monkeypatch):
    """The coordinator takes every device of a hello as ok, as it did before 2026-12-29 (so it offers a job to
    a device the worker said was not ok, until the worker's first heartbeat)."""
    clean = Coordinator._clean_devices

    def as_before(raw, agent=(None, None)):
        """The devices as this coordinator keeps them, each forced ok."""
        return [dict(d, ok=True) for d in clean(raw, agent)]

    monkeypatch.setattr(Coordinator, "_clean_devices", staticmethod(as_before))


@when('the agent of "mac" is restarted on the same work folder')
def _w_restart_agent(farm):
    """The worker process ends (its memory goes with it) and a new one starts on the same folder, as `agent
    stop` and `agent start` do; the scenario's clock starts at its hello."""
    farm.kill_worker("mac")
    _mac_worker(farm, "mac", MAC_ALLOW, no_lock=True, device_locks={"7467": []})
    farm.hello_at = time.time()


@when('the agent of "mac" is restarted on the same work folder, with its heartbeats 30 seconds apart')
def _w_restart_agent_slow_beats(farm):
    """As the restart above, but the new worker's heartbeats are 30 s apart: within the scenario only the
    worker's own refusal can tell the coordinator the eGPU is not ok."""
    farm.kill_worker("mac")
    _mac_worker(farm, "mac", MAC_ALLOW, no_lock=True, device_locks={"7467": []}, heartbeat=30.0)
    farm.hello_at = time.time()


@then("for 2 more seconds the newest job is never failed, its card opened only once in all")
def _t_waiting_job_kept(farm):
    """The worker's refusal of the first job told the coordinator the eGPU is not ok before the failure,
    so the older coordinator does not offer the waiting job to it at once (which would burn both its
    attempts)."""
    end = time.time() + 2
    while time.time() < end:
        info = farm.job_info("alice", farm.jobs[-1])
        seen = (info["state"], info.get("attempts") or 0, _opens(farm))
        assert info["state"] != "failed" and _opens(farm) == 1, seen
        time.sleep(0.05)


def _opens(farm):
    """How many times the stub tried to open the card that will not open."""
    return farm.wedged.read_text().count("open failed")


@then(
    parsers.parse(
        'for {n:d} seconds after the new worker\'s hello the eGPU of "{worker}" stays not ok, the job stays '
        "queued and the card is not opened again"
    )
)
def _t_kept_out(farm, n, worker):
    """Polled for `n` seconds: the coordinator's row for the eGPU is never ok, the job is never offered (one
    attempt, the failed open) and the stub saw a single open."""
    end = farm.hello_at + n
    while time.time() < end:
        dev, st = _egpu_row(farm, worker)
        job = next(j for j in st["jobs"] if j["job"] == farm.jobs[0])
        seen = (dev.get("ok"), job["state"], job.get("attempts"), _opens(farm))
        assert seen == (False, "queued", 1, 1), seen
        time.sleep(0.05)


@when("the card is power-cycled")
def _w_power_cycle(farm):
    """The card opens again (the stub fails only while its file exists)."""
    farm.wedged.unlink()


@then(
    parsers.parse(
        "within {n:d} seconds the job has been offered again and refused by the worker, the card opened only "
        "once"
    )
)
def _t_refused_by_worker(farm, n):
    """The older coordinator offers it (a second attempt); the worker refuses before any open: the job's
    reason says the eGPU is waiting after a failed open, and the stub saw a single open."""
    end, seen = time.time() + n, None
    while time.time() < end:
        job = farm.job_info("alice", farm.jobs[0])
        seen = (job["state"], job.get("attempts"), job.get("reason"), _opens(farm))
        if (
            job.get("attempts") == 2
            and job["state"] != "running"
            and "after a failed open" in (job["reason"] or "")
        ):
            break
        time.sleep(0.05)
    else:
        raise AssertionError(seen)
    assert _opens(farm) == 1, seen


@given("a work folder whose record says the eGPU's wait after a failed open ended a minute ago")
def _g_wedge_ended(farm):
    """The record as a worker stopped during the wait leaves it, read after the wait is over."""
    work = _work(farm.tmp, "mac")
    (work / WEDGE_RECORD).write_text(json.dumps({EGPU: time.time() - 60}))
    farm.record = work / WEDGE_RECORD


DAMAGED_RECORDS = {
    "not JSON": '{"746710de2803',  # cut short (a full disk, a crash in the middle of a write by hand)
    "a time that is a 400-digit whole number": '{"' + EGPU + '": ' + "9" * 400 + "}",  # float() overflows
    "JSON nested 100000 levels deep": "[" * 100000 + "]" * 100000,  # json raises RecursionError
}


@given(parsers.parse("a work folder whose record of the eGPU's wait after a failed open is {damage}"))
def _g_wedge_damaged(farm, damage):
    """A record the worker cannot use (DAMAGED_RECORDS)."""
    work = _work(farm.tmp, "mac")
    (work / WEDGE_RECORD).write_text(DAMAGED_RECORDS[damage])
    farm.record = work / WEDGE_RECORD


@when('a worker "mac" offering the stub Vulkan GPU A and the eGPU starts on that folder')
def _w_start_on_folder(farm, capsys):
    """A worker started on the folder connects; what it printed while starting is kept, and so is any
    error that stopped it from connecting (a start that raises would leave launchd restarting the agent in a
    loop)."""
    farm.start_error = None
    try:
        _mac_worker(farm, "mac", MAC_ALLOW, no_lock=True, device_locks={"7467": []})
    except Exception as e:  # asserted in the Then: the scenario says what went wrong, not a timeout here
        task = farm.worker_tasks.get("mac")
        farm.start_error = (task.exception() if task is not None and task.done() else None) or e
    farm.started_out = capsys.readouterr().out


@then("its hello and its first heartbeat offer the eGPU as ok")
def _t_offered_ok(farm):
    """The worker started without an error; right after the hello the coordinator's row is ok, and still ok
    after a few heartbeats (0.3 s each)."""
    assert farm.start_error is None, repr(farm.start_error)[:300]
    dev, _ = _egpu_row(farm)
    assert dev.get("ok") is True, dev
    time.sleep(1.0)
    dev, _ = _egpu_row(farm)
    assert dev.get("ok") is True, dev


@then("the record no longer lists the eGPU")
def _t_record_dropped(farm):
    """The ended wait is gone from the file (or the file is gone)."""
    data = json.loads(farm.record.read_text()) if farm.record.exists() else {}
    assert EGPU not in data, data


@then("the worker's log names the damaged record")
def _t_log_names_record(farm):
    """One line in the worker's output names the record and says it was ignored."""
    lines = [ln for ln in farm.started_out.splitlines() if WEDGE_RECORD in ln]
    assert lines and "ignored" in lines[0], farm.started_out


@when('"alice" submits another job pinned to the eGPU, which waits for it')
def _w_another_waits(farm):
    """A second job pinned to the stood-down eGPU (whose card still will not open); it stays queued."""
    _submit(farm, "mac:7467", open_fail_file=str(farm.wedged))
    time.sleep(0.5)
    info = farm.job_info("alice", farm.jobs[-1])
    assert info["state"] == "queued" and not info.get("attempts"), info


@then(
    parsers.parse(
        'for {n:d} seconds after the new worker\'s hello the eGPU of "{worker}" stays not ok, the newest job '
        "is never offered and the card was opened twice in all"
    )
)
def _t_stood_down_kept_out(farm, n, worker):
    """Polled for `n` seconds from the restarted worker's hello: the row is never ok, the waiting job
    never gets an attempt (an offer would cost one, refused as stood down), and the stub saw the two failed
    opens."""
    end = farm.hello_at + n
    while time.time() < end:
        dev, st = _egpu_row(farm, worker)
        job = next(j for j in st["jobs"] if j["job"] == farm.jobs[-1])
        seen = (dev.get("ok"), job["state"], job.get("attempts") or 0, _opens(farm))
        assert seen == (False, "queued", 0, 2), seen
        time.sleep(0.05)


@when('"alice" submits two more jobs pinned to the eGPU, which wait for it')
def _w_two_wait(farm):
    """Two jobs pinned to the stood-down eGPU (whose card still will not open); both stay queued."""
    for _ in range(2):
        _submit(farm, "mac:7467", open_fail_file=str(farm.wedged))
    time.sleep(0.5)
    for job in farm.jobs[-2:]:
        info = farm.job_info("alice", job)
        assert info["state"] == "queued" and not info.get("attempts"), info


def _waiting_jobs(farm):
    """The coordinator's rows of the two jobs submitted last."""
    return [farm.job_info("alice", j) for j in farm.jobs[-2:]]


@then("within 5 seconds one of the waiting jobs has been offered and refused, the card not opened")
def _t_refused_stood_down(farm):
    """The older coordinator took the restarted worker's hello as ok and offered a waiting job; the worker
    refused it before any open (the job has an attempt; its reason is the scheduler's own once it is queued
    again, so the attempt is what shows the offer)."""
    end, seen = time.time() + 5, None
    while time.time() < end:
        seen = _waiting_jobs(farm)
        if any(j.get("attempts") for j in seen):
            assert _opens(farm) == 2, (seen, _opens(farm))
            return
        time.sleep(0.05)
    raise AssertionError(seen)


@then(
    "for 2 more seconds no waiting job is failed, one attempt was made in all and the card was opened twice "
    "in all"
)
def _t_one_attempt_stood_down(farm):
    """Polled for 2 s: the heartbeat the worker sent with its refusal told the coordinator the eGPU is not
    ok, so it was not offered again (each offer would cost an attempt, and two fail a job); the card was
    only ever opened by the first job's two failed opens."""
    end = time.time() + 2
    while time.time() < end:
        seen = [(j["state"], j.get("attempts") or 0) for j in _waiting_jobs(farm)]
        assert all(s != "failed" for s, _ in seen) and sum(a for _, a in seen) == 1, (seen, _opens(farm))
        assert _opens(farm) == 2, (seen, _opens(farm))
        time.sleep(0.05)


class _SetBackClock:
    """The time module as the worker sees it, with time() a fixed offset behind the real clock."""

    def __init__(self, behind_s):
        """`behind_s` seconds behind."""
        self.behind_s = behind_s

    def time(self):
        """The set-back wall clock (seconds since the epoch)."""
        return time.time() - self.behind_s

    def __getattr__(self, name):
        """Everything else is the real time module's."""
        return getattr(time, name)


@given(parsers.parse("a worker whose eGPU waits {m:d} minutes after a failed open"))
def _g_worker_waiting(tg, tmp_path, m):
    """A worker on a folder with the eGPU recorded, whose wait after a failed open ends in `m` minutes (as
    _wedge_check leaves it)."""
    work = _work(tmp_path, "clock")
    _record(work, MAC_ALLOW)
    w = Worker({}, "", 0, STUB, work, MAC_ALLOW, no_lock=True)
    w.wedge_retry_s = m * 60.0
    w._wedged[EGPU] = time.time() + w.wedge_retry_s
    w.bad_devices.add(EGPU)
    w._save_wedged()
    tg["w"], tg["wait_s"] = w, m * 60.0


@when("the wall clock is set back by a day")
def _w_clock_back(tg, monkeypatch):
    """time.time() as the worker module reads it is now 24 h behind."""
    monkeypatch.setattr(worker_mod, "time", _SetBackClock(86400.0))
    tg["clock"] = worker_mod.time


@then("its next heartbeat keeps the eGPU out at most 15 minutes from the new time, and the record says so")
def _t_clamped(tg):
    """The heartbeat still says not ok, and the wait in memory and in the record ends no later than the wait's
    length after the set-back clock (it would otherwise last a day and 15 minutes)."""
    w = tg["w"]

    async def beat():
        """One heartbeat, on a running loop as the worker builds them."""
        return w._heartbeat_message()

    msg = asyncio.run(beat())
    assert next(d for d in msg["devices"] if d["uuid"] == EGPU)["ok"] is False, msg
    limit = tg["clock"].time() + tg["wait_s"] + 1
    assert w._wedged[EGPU] <= limit, (w._wedged, limit)
    saved = json.loads((w.work_root / WEDGE_RECORD).read_text())
    assert saved[EGPU] <= limit, saved


@given("the agent's worker has stood the eGPU down")
def _g_agent_stood_down(tg):
    """The work folder's record, as the worker writes it after two failed opens."""
    worker_mod.write_stand_downs(
        agent.work_dir({}) / worker_mod.STAND_DOWN_FILE,
        {EGPU: {"failures": 2, "stood_down": True, "reason": "failed to open 2 times in a row"}},
    )
    tg["cfg"] = agent.load()


def _agent_worker(tg):
    """A worker on the agent's work folder and status file (never connected), with a solver that has the
    card guard; kept in tg["worker"]."""
    w = Worker(
        {}, "", 0, STUB, agent.work_dir({}), ["stub gpu a", "7467"], no_lock=True,
        status_file=agent.status_file(), device_locks={"7467": []},
    )  # fmt: skip
    w.solver_exits = frozenset({65, 73, 75, 77})
    tg["worker"] = w
    return w


GUARD_WHY = "card guard STOP R2 in job abcdef01: emfdtd card-guard: rule=R2 degc_x10=881"
OTHER_EGPU = "746710de2803aaaa"  # a synthetic second eGPU in the stand-down record


@given("the agent's worker cannot write its stand-down record")
def _g_unwritable(tg, monkeypatch):
    """Every write of stood_down.json fails as on a full disk (other records are written as usual)."""
    real = worker_mod.write_record

    def full(path, data):
        """Raises for the stand-down record, writes anything else."""
        if Path(path).name == worker_mod.STAND_DOWN_FILE:
            raise OSError(28, "No space left on device")
        real(path, data)

    monkeypatch.setattr(worker_mod, "write_record", full)
    tg["cfg"] = agent.load()


@given("the agent's stand-down record is damaged")
def _g_damaged(tg):
    """stood_down.json holds text that is not JSON."""
    path = agent.work_dir({}) / worker_mod.STAND_DOWN_FILE
    path.write_text('{"746710de28030000": {"stood_down": tr')
    tg["cfg"] = agent.load()


@given(parsers.parse("the agent's record has another eGPU {other} stood down"))
def _g_other_down(tg, other):
    """The record as the worker writes it, for a second eGPU."""
    worker_mod.write_stand_downs(
        agent.work_dir({}) / worker_mod.STAND_DOWN_FILE,
        {other: {"failures": 2, "stood_down": True, "reason": "failed to open 2 times in a row"}},
    )
    tg["cfg"] = agent.load()


@when("the agent's worker stands the eGPU down for a card guard STOP")
def _w_stand_down(tg, capsys):
    """The worker's stand-down after a STOP marker; its log lines are kept in tg["log"]."""
    w = _agent_worker(tg)
    w._reload_stand_downs()
    w._stand_down(EGPU, GUARD_WHY, worker_mod.GUARD_HOW)
    tg["log"] = capsys.readouterr().out


@when("a worker starts on the agent's work folder")
def _w_worker_starts(tg):
    """A worker reads the record as run_forever does at start."""
    _agent_worker(tg)._reload_stand_downs()


def _hello_and_beat(w):
    """The device rows of the worker's hello and of its heartbeat, by uuid."""

    async def both():
        """Both messages, on a running loop as the worker builds them."""
        return w.hello(w.recorded_devices()), w._heartbeat_message()

    hello, beat = asyncio.run(both())
    return {d["uuid"]: d for d in hello["devices"]}, {d["uuid"]: d for d in beat["devices"]}


@then("the worker sends the eGPU not ok in its hello and its heartbeat")
def _t_egpu_out(tg):
    """Not ok in both, and the heartbeat says why."""
    hello, beat = _hello_and_beat(tg["worker"])
    assert hello[EGPU].get("ok") is False, hello
    assert beat[EGPU]["ok"] is False and beat[EGPU].get("stood_down"), beat


@then("the worker sends the Apple GPU ok in its hello")
def _t_apple_ok(tg):
    """Only eGPUs are kept out by a damaged record."""
    hello, _ = _hello_and_beat(tg["worker"])
    assert hello[GPU_A].get("ok") is not False, hello


@then("the worker's log and status say the stand-down was not recorded")
def _t_unrecorded(tg):
    """A loud log line, and the status file lists the stand-down kept only in memory."""
    assert "NOT RECORDED" in tg["log"], tg["log"]
    status = json.loads(agent.status_file().read_text())
    assert EGPU in (status.get("stand_down_unsaved") or {}), status


@when(
    parsers.parse(
        "a person re-enables {other} while the agent's worker stands the eGPU down for a card guard STOP"
    )
)
def _w_race(tg, other, monkeypatch):
    """The person's re-enable reads the record, then stalls 0.5 s before writing it (inside its lock, when
    there is one); the worker's stand-down of the eGPU comes during that stall."""
    w = _agent_worker(tg)
    w._reload_stand_downs()  # the worker read the record before the person's re-enable
    real = worker_mod.load_stand_downs
    stalled = threading.Event()

    def slow(path):
        """The record, read; the person's thread then stalls."""
        got = real(path)
        if threading.current_thread().name == "person":
            stalled.set()
            time.sleep(0.5)
        return got

    monkeypatch.setattr(worker_mod, "load_stand_downs", slow)
    t = threading.Thread(target=worker_mod.enable_device, args=(agent.work_dir({}), other), name="person")
    t.start()
    assert stalled.wait(5)
    w._stand_down(EGPU, GUARD_WHY, worker_mod.GUARD_HOW)
    t.join(5)


@then(parsers.parse("the record has the eGPU stood down by the card guard and {other} no longer stood down"))
def _t_race_record(other):
    """The file on disk: the STOP survived the re-enable, and the re-enable took effect."""
    data = worker_mod.read_stand_downs(agent.work_dir({}) / worker_mod.STAND_DOWN_FILE)
    assert data.get(EGPU, {}).get("stood_down") and "card guard" in data[EGPU]["reason"], data
    assert other not in data, data


@then("the eGPU is no longer stood down and the saved configuration is unchanged")
def _t_reenabled(tg):
    """The record is gone, agent.json untouched, and --json says what was re-enabled."""
    assert tg["code"] == 0, tg
    assert worker_mod.read_stand_downs(agent.work_dir({}) / worker_mod.STAND_DOWN_FILE) == {}
    assert agent.load() == tg["cfg"]
    assert _json(tg["out"])["enabled"] == [EGPU]


@then(parsers.parse('the command fails saying "{text}" with the configuration kept'))
def _t_fails_kept(tg, text):
    """A refusal with a reason; agent.json untouched."""
    assert tg["code"] != 0 and text in tg["out"] + tg["err"], tg
    assert agent.load() == tg["cfg"]


@given(parsers.parse("a worker's speed history with {old} at {mcells:d} Mcells/s"), target_fixture="speeds")
def _g_speeds(old, mcells):
    """speed.json's two maps."""
    return {"speed": {old: float(mcells)}, "rates": {old: [float(mcells)]}}


@when(parsers.parse("the recorded devices are {recorded}"))
def _w_carry(speeds, recorded):
    """carry_speeds against those uuids."""
    worker_mod.carry_speeds(speeds["speed"], speeds["rates"], {u.strip() for u in recorded.split(",")})


@then(parsers.parse("the speed history holds {uuid_} at {mcells:d}"))
def _t_speeds(speeds, uuid_, mcells):
    """Exactly one entry, under that uuid, rates moved with it."""
    assert speeds["speed"] == {uuid_: float(mcells)}, speeds
    assert speeds["rates"] == {uuid_: [float(mcells)]}, speeds


@then("a solver child marked for an eGPU gets SIGTERM, and SIGKILL only once the grace period has passed")
def _t_grace():
    """procs.Running.kill_tree with grace_s: a child that traps SIGTERM is still alive just after the call and
    dead after the grace."""
    from emfdtd_plugin.farm import procs as P

    code = (
        "import signal, time; signal.signal(signal.SIGTERM, lambda *a: print('TERM', flush=True)); "
        "print('up', flush=True); time.sleep(60)"
    )

    async def go():
        r = await P.start([sys.executable, "-c", code], cwd=".")
        assert (await r.stream.readline()).strip() == b"up"
        r.grace_s = 1.0
        t0 = time.monotonic()
        r.kill_tree()
        assert (await asyncio.wait_for(r.stream.readline(), 5)).strip() == b"TERM"
        assert r.proc.returncode is None  # SIGTERM only: still running
        await asyncio.wait_for(r.proc.wait(), 5)
        took = time.monotonic() - t0
        assert 0.9 <= took < 3.0, took  # killed at the end of the 1 s grace
        assert r.proc.returncode == -9

    asyncio.run(go())


@when('"alice" submits a job pinned to the eGPU whose solver hangs')
def _w_pin_hang(farm):
    """A stub solve that never ends (it writes its pid)."""
    farm.pid = str(farm.tmp / "solver.pid")
    _submit(farm, "mac:7467", hang=True, pid_file=farm.pid)


@when('"alice" submits a slow job pinned to the eGPU that notes how it stopped')
def _w_pin_slow_marker(farm):
    """A stub solve of about 30 s that writes a marker when it stops at its stop file (and its pid)."""
    farm.pid = str(farm.tmp / "solver.pid")
    farm.marker = farm.tmp / "stopped.txt"
    _submit(farm, "mac:7467", lines=300, sleep=0.1, pid_file=farm.pid, stop_marker=str(farm.marker))


@then(parsers.parse("the job is cancelled within {n:d} seconds"))
def _t_cancelled(farm, n):
    """Cancelled, not failed or paused."""
    info = farm.wait_state("alice", farm.jobs[0], ("cancelled", "failed", "done", "paused"), timeout=n)
    assert info["state"] == "cancelled", info


@then("no kill timer of that cancel is left on the worker")
def _t_no_timer(farm):
    """The attempt has ended, so its SIGKILL timer was cancelled (it must not stop a later attempt)."""
    end = time.time() + 5
    while farm.workers["mac"]._gentle_timers and time.time() < end:
        time.sleep(0.1)
    assert farm.workers["mac"]._gentle_timers == {}


@then("the solver stopped by itself at its stop file, not by a kill")
def _t_stopped_itself(farm):
    """The stub wrote its marker (it reached its stop-file branch) and its process is gone."""
    end = time.time() + 5
    while not farm.marker.exists() and time.time() < end:
        time.sleep(0.1)
    assert farm.marker.exists() and "stopped at step" in farm.marker.read_text(), sorted(
        p.name for p in farm.tmp.iterdir()
    )
    end = time.time() + 5
    pid = int(Path(farm.pid).read_text())
    while time.time() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)
    raise AssertionError("the solver is still alive")


@when('"alice" submits a slow job pinned to the eGPU and a slow job pinned to the Apple GPU')
def _w_two_slow(farm):
    """Two jobs of about 4 s each."""
    _submit(farm, "mac:7467", lines=40, sleep=0.1)
    _submit(farm, "mac:aaaa", lines=40, sleep=0.1)


@when("the job is running")
def _w_running(farm):
    """The hanging solver has started."""
    farm.wait_state("alice", farm.jobs[0], ("running",))
    end = time.time() + 10
    while not Path(farm.pid).exists() and time.time() < end:
        time.sleep(0.1)
    time.sleep(0.3)


def _finished_on(farm, job, device, seconds):
    """The job ended done within `seconds`, on that device."""
    info = farm.wait_state("alice", job, ("done", "failed", "cancelled"), timeout=seconds)
    assert info["state"] == "done", info
    assert info.get("device") == device, info


@then(parsers.parse("the job finishes within {n:d} seconds on the eGPU"))
def _t_done_egpu(farm, n):
    """Done on the eGPU."""
    _finished_on(farm, farm.jobs[0], EGPU, n)


@then(parsers.parse("the newest job finishes within {n:d} seconds on the eGPU"))
def _t_newest_done_egpu(farm, n):
    """The job after the cancelled one is done on the eGPU."""
    _finished_on(farm, farm.jobs[-1], EGPU, n)


@then(parsers.parse("the job finishes within {n:d} seconds on the Apple GPU"))
def _t_done_apple(farm, n):
    """Done on GPU A."""
    _finished_on(farm, farm.jobs[0], GPU_A, n)


def _log_lines(path):
    """The commands a FILELOCK lock ran ([] when it never ran)."""
    return path.read_text().splitlines() if path.exists() else []


@then("the Apple GPU's lock command was never used")
def _t_apple_unused(tg):
    """Nothing went through the held lock (the worker connects with no GPU call)."""
    assert _log_lines(tg["gpu_log"]) == []


@then("the eGPU's lock command was never used")
def _t_egpu_unused(tg):
    """Nothing went through the eGPU's held lock."""
    assert _log_lines(tg["egpu_log"]) == []


@then("the job's device check asked the solver for TinyGPU devices only")
def _t_check_tinygpu(farm):
    """The stub logs each JSON listing's filter: the job's check was --backend tinygpu (no Vulkan call); the
    recording before the worker started is the only unfiltered one."""
    calls = (farm.tmp / "work-mac" / "stub-list-calls").read_text().split()
    assert calls == ["all", "tinygpu"], calls


@then(parsers.parse('both jobs are running at the same time on "{worker}"'))
def _t_both(farm, worker):
    """Two running jobs on the one worker, one per GPU."""
    end = time.time() + 15
    while time.time() < end:
        st = farm.call(client.status, "alice")["jobs"]
        running = [j for j in st if j["state"] == "running" and j["worker"] == worker]
        if len(running) == 2:
            assert {j["device"] for j in running} == {EGPU, GPU_A}, running
            return
        time.sleep(0.05)
    raise AssertionError("the two jobs never ran together")


@then("each job's solve went through its own device's lock command only")
def _t_each_own(farm, tg):
    """The Apple lock ran only GPU A's commands and the eGPU's lock only the eGPU's."""
    for job in farm.jobs:
        farm.wait_state("alice", job, ("done",), timeout=20)
    apple, egpu = _log_lines(tg["gpu_log"]), _log_lines(tg["egpu_log"])
    assert apple and all(EGPU not in x and "--backend tinygpu" not in x for x in apple), apple
    assert egpu and all(GPU_A not in x and "--backend vulkan" not in x for x in egpu), egpu
    assert any(f"--device {EGPU}" in x for x in egpu) and any(f"--device {GPU_A}" in x for x in apple)


# --- the agent setting --------------------------------------------------------------------------------------


@given("a clean farm home")
def _g_clean(monkeypatch, tmp_path):
    """A farm folder and HOME of this test's own; nothing external is run."""
    monkeypatch.setenv("EMFDTD_FARM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HOME", str(tmp_path / "userhome"))
    monkeypatch.setattr(autostart, "_run", lambda argv: (0, ""))


@when(
    parsers.parse(
        "the user configures the agent with the stub solver, two devices, a lock command and {locks}"
    )
)
def _w_configure(tg, locks):
    """agent configure with the given --device-lock flags."""
    _cli(
        tg,
        f'agent configure --solver {STUB} --device "stub gpu a" --device 7467 --lock-command "sh /x/lock.sh" '
        + locks,
    )


@when(parsers.parse('the user runs "{command}"'))
def _w_run(tg, command):
    """An `emfdtd_farm.py` command, in this process."""
    _cli(tg, command)


@then(parsers.parse("the saved device_locks are {expected}"))
def _t_saved(tg, expected):
    """agent.json holds exactly that map."""
    assert tg["code"] == 0, tg
    assert agent.load()["device_locks"] == json.loads(expected)


@then(parsers.parse('the command fails saying "{text}"'))
def _t_fails(tg, text):
    """A refusal with a reason; nothing saved."""
    assert tg["code"] != 0 and text in tg["out"] + tg["err"], tg
    assert agent.load() is None


@then(parsers.parse('"{command}" prints device_locks {expected}'))
def _t_show(tg, command, expected):
    """--show --json has the map."""
    _cli(tg, command)
    assert _json(tg["out"])["device_locks"] == json.loads(expected)


@then("the saved configuration has no device_locks")
def _t_cleared(tg):
    """--no-device-locks removed it."""
    assert tg["code"] == 0 and "device_locks" not in agent.load(), tg


@then("a configuration with device_locks read into the agent window's settings and saved keeps them")
def _t_window():
    """Settings.from_json then to_json (what the window's Save sends to `configure --json-in`)."""
    cfg = {"solver": STUB, "devices": ["a"], "turn": {"mode": "lock", "lock_command": ["x"]}}
    cfg["device_locks"] = {"7467": []}
    assert Settings.from_json(cfg).to_json()["device_locks"] == {"7467": []}


# --- the doctor
# ----------------------------------------------------------------------------------------------


def _configure_agent(allow, tinygpu):
    """agent.json and devices.json for these devices (the eGPU listed when `tinygpu`)."""
    work = agent.work_dir({})
    work.mkdir(parents=True, exist_ok=True)
    if tinygpu:
        (work / "stub-tinygpu").write_text("ready")
    _record(work, allow)
    agent.save(
        {"solver": STUB, "devices": allow, "turn": {"mode": "none", "lock_command": []}, "watchdog": 5}
    )


@given("an agent configured for the stub GPU A only")
def _g_agent_a():
    """No eGPU offered."""
    _configure_agent(["stub gpu a"], False)


@given("an agent configured for the stub GPU A and the eGPU")
def _g_agent_egpu():
    """The eGPU offered too."""
    _configure_agent(["stub gpu a", "7467"], True)


@given("the solver's TinyGPU check passes")
def _g_check_ok(monkeypatch):
    """The stub's --tinygpu-check document says every check passed."""
    monkeypatch.setenv("STUB_TINYGPU_CHECK", "ok")
    monkeypatch.setattr(procs, "ENV_KEEP_EXACT", procs.ENV_KEEP_EXACT | {"STUB_TINYGPU_CHECK"})


@then(parsers.parse('the check "{cid}" does not block a start'))
def _t_not_blocking(tg, cid):
    """The failed check is marked so `agent start` only warns (the worker keeps such an eGPU out itself)."""
    check = _check(tg, cid)
    assert check["ok"] is False and check.get("blocks_start") is False, check


@given("the solver names exits 65,73,75 only")
def _g_old_exits(monkeypatch):
    """The stub's --build-info says a build from before the card guard: its second line has no 77."""
    monkeypatch.setenv("STUB_BUILD_INFO", "rev=0123456789ab dirty=0\nexits=65,73,75")
    monkeypatch.setattr(procs, "ENV_KEEP_EXACT", procs.ENV_KEEP_EXACT | {"STUB_BUILD_INFO"})


@given("the solver's TinyGPU check passes on an Intel Mac")
def _g_check_intel(monkeypatch):
    """The stub's document passes and ends with the intel_mac row."""
    monkeypatch.setenv("STUB_TINYGPU_CHECK", "intel")
    monkeypatch.setattr(procs, "ENV_KEEP_EXACT", procs.ENV_KEEP_EXACT | {"STUB_TINYGPU_CHECK"})


@given(
    parsers.parse(
        "the solver's TinyGPU check passes with a resident Blackwell card whose bus mastering {state} "
        "at close"
    )
)
def _g_check_bus_master(monkeypatch, state):
    """The stub's document passes with the helper's bus_master row (a GB20x card with its GSP resident):
    bus_master_off_at_exit off ("stays on") or on ("goes off")."""
    monkeypatch.setenv("STUB_TINYGPU_CHECK", "bus_master:" + ("off" if state == "stays on" else "on"))
    monkeypatch.setattr(procs, "ENV_KEEP_EXACT", procs.ENV_KEEP_EXACT | {"STUB_TINYGPU_CHECK"})


@given(
    "the solver's TinyGPU check passes on an Intel Mac with a resident Blackwell card whose bus mastering "
    "stays on at close"
)
def _g_check_intel_and_bus_master(monkeypatch):
    """The stub's document passes with both relayed rows: bus_master (switch off) and intel_mac."""
    monkeypatch.setenv("STUB_TINYGPU_CHECK", "intel+bus_master:off")
    monkeypatch.setattr(procs, "ENV_KEEP_EXACT", procs.ENV_KEEP_EXACT | {"STUB_TINYGPU_CHECK"})


@given(parsers.parse('the solver\'s TinyGPU check fails at "{cid}"'))
def _g_check_fail(monkeypatch, cid):
    """The stub's document fails that one check."""
    monkeypatch.setenv("STUB_TINYGPU_CHECK", "fail:" + cid)
    monkeypatch.setattr(procs, "ENV_KEEP_EXACT", procs.ENV_KEEP_EXACT | {"STUB_TINYGPU_CHECK"})


def _check(tg, cid):
    """One check of the doctor's report."""
    return {c["id"]: c for c in _json(tg["out"])["checks"]}[cid]


@then(parsers.parse('the doctor\'s last check is "{cid}"'))
def _t_last(tg, cid):
    """New ids go at the end."""
    assert _json(tg["out"])["checks"][-1]["id"] == cid


@then(parsers.parse('the check "{cid}" passes saying "{text}"'))
def _t_passes(tg, cid, text):
    """Passed, with that detail."""
    c = _check(tg, cid)
    assert c["ok"] is True and text in c["detail"], c


@then(parsers.parse('the check "{cid}" fails saying "{text}"'))
def _t_check_fails(tg, cid, text):
    """Failed, with that detail."""
    c = _check(tg, cid)
    assert c["ok"] is False and text in c["detail"], c


@then(parsers.parse('the check "{cid}" has a fix saying "{text}"'))
def _t_fix(tg, cid, text):
    """The fix names what to do."""
    assert text in _check(tg, cid)["fix"]


# --- setup
# ---------------------------------------------------------------------------------------------------


@given("the stub solver lists a TinyGPU eGPU beside its Vulkan GPUs, for setup")
def _g_setup_list(tg):
    """The agent's work folder lists the eGPU."""
    work = agent.work_dir({})
    work.mkdir(parents=True, exist_ok=True)
    (work / "stub-tinygpu").write_text("ready")


@when(parsers.parse('the devices are recorded for an agent offering "{a}" and "{b}" behind a lock command'))
def _w_setup_record(tg, tmp_path, a, b):
    """setup's step 5 and 6: record the devices, then give each new eGPU its own turn."""
    cmd, _, _ = _lock(tmp_path, "apple")
    cfg = agent.validate(
        {"solver": STUB, "devices": [a, b], "turn": {"mode": "lock", "lock_command": cmd}, "watchdog": 5}
    )
    tg["chosen"] = agent.record_devices(cfg)
    tg["cfg"], tg["added"] = agent.egpu_turns(cfg, tg["chosen"])


@then(parsers.parse('the recorded devices are "{a}" with backend "{ba}" and "{b}" with backend "{bb}"'))
def _t_recorded(tg, a, ba, b, bb):
    """devices.json keeps each device's backend."""
    saved = json.loads((agent.work_dir({}) / "devices.json").read_text())
    assert [(d["name"], device_backend(d)) for d in saved] == [(a, ba), (b, bb)], saved


@then(parsers.parse('the configuration gives "{uuid}" its own turn'))
def _t_own_turn(tg, uuid):
    """device_locks has [] for it, and the configuration is valid."""
    assert agent.validate(tg["cfg"])["device_locks"] == {uuid: []}


@then("setup said the eGPU takes emfdtd's own TinyGPU lock")
def _t_said(tg):
    """The eGPU's name is reported (setup prints it with the reason)."""
    assert tg["added"] == ["NVIDIA AD106 (TinyGPU)"]


# --- the job's environment
# -----------------------------------------------------------------------------------


@then("the environment a job's solver gets keeps EMFDTD_TINYGPU_PYTHON and EMFDTD_TINYGPU_CACHE")
def _t_env_keeps(tg):
    """Where the helper is: a hand-started worker passes it on (a launchd agent uses tinygpu.json)."""
    env = {
        "EMFDTD_TINYGPU_PYTHON": "/v/bin/python",
        "EMFDTD_TINYGPU_CACHE": "/c",
        "EMFDTD_TINYGPU_TEST_HOOK": "hang:STEP",
        "EMFDTD_TINYGPU_TESTING": "1",
        "SECRET_TOKEN": "x",
    }
    tg["env"] = procs.scrubbed_env(env)
    assert tg["env"]["EMFDTD_TINYGPU_PYTHON"] == "/v/bin/python" and tg["env"]["EMFDTD_TINYGPU_CACHE"] == "/c"


@then("it drops EMFDTD_TINYGPU_TEST_HOOK and EMFDTD_TINYGPU_TESTING")
def _t_env_drops(tg):
    """The helper's test hook never reaches a farm job."""
    assert not {"EMFDTD_TINYGPU_TEST_HOOK", "EMFDTD_TINYGPU_TESTING", "SECRET_TOKEN"} & set(tg["env"])


@given("a checkout whose last commit changes only the TinyGPU helper's Python")
def _g_helper_commit(tg, tmp_path):
    """A scratch git repository: a C++ commit, then one that touches only src/fdtd_tg/py."""
    import subprocess as sp

    repo = tmp_path / "repo"
    repo.mkdir()
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@example.com")  # fmt: skip

    def git(*argv):
        """git in the scratch repository; returns its output."""
        r = sp.run(
            ["git", "-c", "commit.gpgsign=false", *argv], cwd=repo, env=env, capture_output=True, text=True
        )
        assert r.returncode == 0, r.stderr
        return r.stdout.strip()

    git("init", "-q", "-b", "main")
    for name in ("src/fdtd/solver.cpp", "src/fdtd_tg/py/tinygpu_helper/server.py"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(name)
        git("add", name)
        git("commit", "-q", "-m", name)
    tg["repo"], tg["head"] = repo, git("rev-parse", "HEAD")


@then("the last solver change of that checkout is that commit")
def _t_helper_commit(tg):
    """solver_rev.latest_solver_commit sees src/fdtd_tg/py as part of the solver (SOLVER_PATHS has src)."""
    from emfdtd_plugin.farm import solver_rev

    assert solver_rev.latest_solver_commit(tg["repo"]) == tg["head"]


@pytest.fixture
def _agent_cleanup():
    """Stops an agent a scenario started (never the real one: the farm home is this test's own)."""
    from conftest import real_farm_home
    from emfdtd_plugin.farm import config

    yield
    assert config.home().resolve() != real_farm_home(), "a test was about to stop the real farm agent"
    with contextlib.suppress(Exception):
        agent.stop(15)


@given(
    parsers.parse(
        'this machine is enrolled as the worker "{name}", configured for the stub GPU A and the eGPU with '
        "--device-lock 7467=none and a GPU lock held by someone else"
    )
)
def _g_agent_enrolled(farm, tg, name, _agent_cleanup):
    """What `setup` leaves: identity, coordinator address, recorded devices (the eGPU too) and agent.json with
    a lock command for the worker and device_locks {"7467": []}; the lock's file is held by this test."""
    from emfdtd_plugin.farm import config

    policy.add_device("worker", name)
    pki.save_identity("worker", pki.issue("worker", name))
    config.set_enabled("worker", True)
    (config.home() / "coordinator.json").write_text(
        json.dumps({"host": "127.0.0.1", "port": farm.coord.port})
    )
    cmd, lockfile, tg["gpu_log"] = _lock(farm.tmp, "apple")
    tg["held"].append(_hold(lockfile))
    work = agent.work_dir({})
    work.mkdir(parents=True, exist_ok=True)
    (work / "stub-tinygpu").write_text("ready")
    _record(work, ["stub gpu a", "7467"])
    agent.save(
        agent.validate(
            {"solver": STUB, "devices": ["stub gpu a", "7467"], "turn": {"mode": "lock", "lock_command": cmd},
             "watchdog": 5, "device_locks": agent.parse_device_locks(["7467=none"])}
        )
    )  # fmt: skip
    tg["agent_worker"] = name


@when("the agent is started")
def _w_agent_start(farm, tg):
    """`agent start` (the doctor, then `worker --from-agent` detached), until the worker is online."""
    agent.start()
    end = time.time() + 30
    while time.time() < end and not farm.coord.sched.workers.get(tg["agent_worker"], {}).get("online"):
        time.sleep(0.1)
    assert farm.coord.sched.workers.get(tg["agent_worker"], {}).get("online"), (
        "the agent's worker never connected"
    )


@when(parsers.parse('"alice" submits a job pinned to "{pin}"'))
def _w_pin_any(farm, pin):
    """A job pinned to `pin`."""
    _submit(farm, pin)


@then(parsers.parse("that job finishes within {n:d} seconds on the eGPU"))
def _t_that_done(farm, n):
    """The job is done on the eGPU."""
    _finished_on(farm, farm.jobs[-1], EGPU, n)
