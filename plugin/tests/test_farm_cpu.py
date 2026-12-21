"""CPU jobs on the farm (docs/farm.md, "CPU jobs"): routing, the job record, the command line, the CPU turn
and the worker's settings. Scheduler scenarios run on the pure scheduler; the end-to-end ones on the
in-process farm of conftest.py with the stub solver."""

import argparse
import asyncio
import json
import sys
import time
import types
from pathlib import Path

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from emfdtd_plugin.farm import agent, cli, client, jobs, store
from emfdtd_plugin.farm.coordinator import Coordinator
from emfdtd_plugin.farm.gui.controller import Settings
from emfdtd_plugin.farm.scheduler import Scheduler
from emfdtd_plugin.farm.worker import CPU_TURN_MARKER, Worker
from farm_stub.paths import GATE_HOLD, GATE_RELEASE, LOCKWRAP, STUB

scenarios("features/farm_cpu.feature")

GPU_UUID = "aaaa1111bbbb2222cccc3333dddd4444"  # the stub's "Stub GPU A"
# The stub writes a checkpoint every `checkpoint_lines` lines and stops at DIR/stop (exit 75): about 3 s, so
# one pause at a 2.4 s ceiling, then done (the same job as farm_checkpoint's "needs two runs")
TWO_RUNS = {"lines": 60, "sleep": 0.05, "checkpoint_lines": 5}
SLOW = {"lines": 80, "sleep": 0.1}  # about 8 s


# --- the pure scheduler ------------------------------------------------------------------------------------


def gpu(uuid, name, mcells=0.0):
    """A GPU as the scheduler stores it (speed in Mcells/s, 0: never measured)."""
    return {"uuid": uuid, "name": name, "driver": "drv", "mcells_per_s": float(mcells), "ok": True}


def cpu_slot(mcells=0.0):
    """A worker's CPU slot as the scheduler stores it."""
    return {"uuid": "cpu", "name": "CPU (10 cores)", "driver": "", "mcells_per_s": float(mcells), "ok": True}


@pytest.fixture
def ctx():
    """A scheduler, its clock and the jobs submitted in the scenario."""
    return {"s": Scheduler(), "now": 1000.0, "jobs": []}


def _submit(ctx, owner, spec, n=1):
    """Submit `n` jobs with `spec` and let their inputs arrive."""
    for _ in range(n):
        job = ctx["s"].submit(owner, dict(spec), "0" * 64, 10, "t", ctx["now"])
        ctx["s"].input_received(job.id)
        ctx["jobs"].append(job)


def _estimate(cell_steps):
    """An estimate of `cell_steps` cells x steps (1e6 cells, the rest in steps)."""
    return {"cells": 1e6, "steps": cell_steps / 1e6}


@given(parsers.parse('a scheduler with a worker "{name}" offering one GPU and a CPU slot'))
def _gpu_and_cpu(ctx, name):
    ctx["s"].worker_hello(name, [gpu("u-gpu", "Apple M1 Pro", 900), cpu_slot()], ctx["now"])


@given(parsers.parse('a scheduler with a worker "{name}" offering one GPU and no CPU slot'))
def _gpu_only(ctx, name):
    ctx["s"].worker_hello(name, [gpu("u-gpu", "RTX 4060 Ti", 1200)], ctx["now"])


@given(
    parsers.parse(
        'a scheduler with a worker "{name}" offering a GPU at {m:d} Mcells/s and a CPU slot never measured'
    )
)
def _cpu_unmeasured(ctx, name, m):
    ctx["s"].worker_hello(name, [gpu("u-gpu", "Apple M1 Pro", m), cpu_slot(0)], ctx["now"])


@given(
    parsers.parse(
        'a scheduler with a worker "{name}" offering a GPU at {m:d} Mcells/s and a CPU slot at {c:d} Mcells/s'
    )
)
def _both_measured(ctx, name, m, c):
    ctx["s"].worker_hello(name, [gpu("u-gpu", "Apple M1 Pro", m), cpu_slot(c)], ctx["now"])


@given(parsers.parse('a scheduler with a worker "{name}" offering only a CPU slot at {c:d} Mcells/s'))
def _cpu_only(ctx, name, c):
    ctx["s"].worker_hello(name, [cpu_slot(c)], ctx["now"])


@given(parsers.parse('the worker "{name}" offers a GPU never measured'))
def _new_gpu(ctx, name):
    ctx["s"].worker_hello(name, [gpu("u-new", "RTX 4060 Ti", 0)], ctx["now"])


@given(parsers.parse('"{name}" allows jobs of at most {m:d} minutes'))
def _ceiling(ctx, name, m):
    ctx["s"].set_ceiling(name, m)


@given(parsers.parse('"{name}" allows GPU jobs of at most {g:d} minutes and CPU jobs of at most {c:d}'))
def _two_ceilings(ctx, name, g, c):
    ctx["s"].set_ceiling(name, g, c)


@when(parsers.parse('"{owner}" submits a CPU job and its input arrives'))
def _cpu_job(ctx, owner):
    _submit(ctx, owner, {"cpu": True})


@when(parsers.parse('"{owner}" submits a dry-run job and its input arrives'))
def _dry_job(ctx, owner):
    _submit(ctx, owner, {"cpu": True, "dry_run": True})


@when(parsers.parse('"{owner}" submits {n:d} GPU jobs and their inputs arrive'))
def _gpu_jobs(ctx, owner, n):
    _submit(ctx, owner, {}, n)


@when(parsers.parse('"{owner}" submits {n:d} GPU jobs pinned to "{pin}" and their inputs arrive'))
def _gpu_pinned(ctx, owner, n, pin):
    _submit(ctx, owner, {"pin": pin}, n)


@when(parsers.parse('"{owner}" submits a CPU job pinned to "{pin}" and its input arrives'))
def _cpu_pinned(ctx, owner, pin):
    _submit(ctx, owner, {"cpu": True, "pin": pin})


@when(parsers.parse('"{owner}" submits a CPU job of {n:g} cell-steps and its input arrives'))
def _cpu_sized(ctx, owner, n):
    _submit(ctx, owner, {"cpu": True, "estimate": _estimate(n)})


@when(parsers.parse('"{owner}" submits a GPU job of {n:g} cell-steps and its input arrives'))
def _gpu_sized(ctx, owner, n):
    _submit(ctx, owner, {"estimate": _estimate(n)})


@when("offers are made")
def _offers(ctx):
    ctx["s"].next_offers(ctx["now"])


@then(parsers.parse('the job runs on the CPU slot of "{name}"'))
def _on_cpu(ctx, name):
    job = ctx["jobs"][0]
    assert (job.state, job.worker, job.device) == ("running", name, "cpu"), (job.state, job.reason)


@then(parsers.parse('the job runs on the GPU of "{name}"'))
def _on_gpu(ctx, name):
    job = ctx["jobs"][0]
    assert job.state == "running" and job.worker == name and job.device != "cpu", (job.state, job.reason)


@then(parsers.parse('1 job runs on the GPU of "{name}" and 1 job is queued'))
def _one_and_one(ctx, name):
    gpu_jobs = [j for j in ctx["jobs"] if not j.spec.get("cpu")]
    running = [j for j in gpu_jobs if j.state == "running"]
    assert len(running) == 1 and running[0].device == "u-gpu" and running[0].worker == name
    assert [j.state for j in gpu_jobs if j not in running] == ["queued"]


@then(parsers.parse('the CPU slot of "{name}" is idle'))
def _cpu_idle(ctx, name):
    assert ctx["s"].workers[name]["devices"]["cpu"]["busy"] is None


@then(parsers.parse('the CPU job runs on the CPU slot of "{name}"'))
def _cpu_job_on_cpu(ctx, name):
    job = next(j for j in ctx["jobs"] if j.spec.get("cpu"))
    assert (job.state, job.worker, job.device) == ("running", name, "cpu")


@then(parsers.parse('the job is queued with a reason saying "{text}"'))
def _reason(ctx, text):
    job = ctx["jobs"][0]
    assert job.state == "queued" and text in job.reason, (job.state, job.reason)


# --- the coordinator's view of a CPU slot --------------------------------------------------------------


@then('the coordinator\'s device cleaning keeps the uuid "cpu" with its queue allowance and drops "cpux"')
def _clean():
    raw = [
        {"uuid": "cpu", "name": "CPU (8 cores)", "memory_bytes": 0, "queue_wait_s": 3600},
        {"uuid": "cpux", "name": "not a device"},
        {"uuid": GPU_UUID, "name": "Stub GPU A", "memory_bytes": 8 << 30},
    ]
    out = Coordinator._clean_devices(raw)
    assert [d["uuid"] for d in out] == ["cpu", GPU_UUID]
    assert out[0]["queue_wait_s"] == 3600.0 and "queue_wait_s" not in out[1]
    assert Coordinator._clean_devices([{"uuid": "cpu", "queue_wait_s": True}])[0]["queue_wait_s"] == 0.0


def _coordinator_with(name):
    """A coordinator (not started) whose scheduler knows worker `name` with one GPU and a CPU slot."""
    coord = Coordinator({}, "127.0.0.1")
    devs = [gpu(GPU_UUID, "RTX 4060 Ti", 1000), {**cpu_slot(), "queue_wait_s": 7200.0}]
    coord.sched.worker_hello(name, devs, 0.0, max_minutes=120)
    return coord


@then(
    'the gate for the CPU slot of "win-egpu" is the farm lock "cpu:win-egpu" even with a plain gate for '
    '"win-egpu"'
)
def _cpu_gate(tmp_path, monkeypatch):
    monkeypatch.setenv("EMFDTD_FARM_HOME", str(tmp_path / "farm"))
    coord = _coordinator_with("win-egpu")
    plain = {"hold": ["hold"], "release": ["release"], "max_minutes": 30}
    coord.gates = {"win-egpu": plain}
    assert coord._gate_for("win-egpu", GPU_UUID) is plain
    gate = coord._gate_for("win-egpu", "cpu")
    assert gate == {"lock": "cpu:win-egpu", "queue_minutes": 120.0}, gate
    # the GPU gate's cap is on the GPU's ceiling only
    coord.sessions = {"win-egpu": types.SimpleNamespace(advertised_minutes=120.0)}
    coord._refresh_ceilings()
    w = coord.sched.workers["win-egpu"]
    assert (w["ceiling"], w["cpu_ceiling"]) == (30, 120.0), (w["ceiling"], w["cpu_ceiling"])


@then('a gate keyed "win-egpu:cpu" wins for the CPU slot and never guards a GPU')
def _cpu_keyed_gate(tmp_path, monkeypatch):
    monkeypatch.setenv("EMFDTD_FARM_HOME", str(tmp_path / "farm"))
    coord = _coordinator_with("win-egpu")
    coord.gates = {"win-egpu:cpu": {"lock": "cpu:shared-box", "max_minutes": 600}}
    assert coord._gate_for("win-egpu", "cpu")["lock"] == "cpu:shared-box"
    assert coord._gate_for("win-egpu", GPU_UUID) is None


# --- the job record and the command line -------------------------------------------------------------------

LIMITS = {"max_steps": 10**6, "max_tier": "advanced"}


@then(
    "a CPU job's command line has --cpu, the project folder and the checkpoint flags, and no --gpu or "
    "--device"
)
def _cpu_argv():
    job = jobs.validate(
        {"profile": "bluetooth", "sets": {"mesh_preset": "coarse"}, "cpu": True}, None, LIMITS
    )
    argv = jobs.build_argv("emfdtd", "in.json", job, "run", "cpu", checkpoint=("ck", 300, True))
    assert argv == [
        "emfdtd", "in.json", "--profile", "bluetooth", "--set", "mesh_preset=coarse", "--cpu",
        "--project-dir", "run", "--checkpoint-dir", "ck", "--checkpoint-every", "300", "--resume",
    ]  # fmt: skip


@then(
    "a dry-run job's command line has --cpu --dry-run --json, the edges file inside the job folder, and no "
    "checkpoint, --gpu or --device"
)
def _dry_argv():
    spec = {"profile": "bluetooth", "sets": {}, "cpu": True, "dry_run": True, "mesh_edges": True}
    job = jobs.validate(spec, None, LIMITS)
    argv = jobs.build_dry_run_argv("emfdtd", "in.json", job, "jobs/J/run", "jobs/J/run/mesh.edges")
    assert argv == [
        "emfdtd", "in.json", "--profile", "bluetooth", "--cpu", "--dry-run", "--json",
        "--mesh-edges", "jobs/J/run/mesh.edges", "--project-dir", "jobs/J/run",
    ]  # fmt: skip
    plain = jobs.validate({"profile": "bluetooth", "cpu": True, "dry_run": True}, None, LIMITS)
    assert "--mesh-edges" not in jobs.build_dry_run_argv("emfdtd", "in.json", plain, "run")
    with pytest.raises(jobs.JobError):  # a dry-run job never takes the solve's command line
        jobs.build_argv("emfdtd", "in.json", job, "run", "cpu")


@then(
    "the spec submit builds for a GPU job, the spec a worker gets and the command line equal the recorded "
    "ones"
)
def _gpu_unchanged():
    # recorded from the code before CPU jobs existed (2026-12-05), not from the code under test
    a = cli._parser().parse_args(
        ["submit", "b.json", "--profile", "bluetooth", "--set", "mesh_preset=medium", "--refine", "1", "2",
         "3", "4", "0.5", "--part", "R1=open", "--nets", "A,B", "--device", "mac-m1", "--label", "x"]
    )  # fmt: skip
    spec = cli._spec(a)
    assert json.dumps(spec, sort_keys=True) == (
        '{"bodies": {}, "geoms": {}, "nets": ["A", "B"], "parts": {"R1": "open"}, "pin": "mac-m1", '
        '"profile": "bluetooth", "refine": [[1.0, 2.0, 3.0, 4.0, 0.5]], "sets": {"mesh_preset": "medium"}}'
    )
    plain = cli._spec(cli._parser().parse_args(["submit", "b.json", "--profile", "wifi"]))
    assert json.dumps(plain, sort_keys=True) == (
        '{"bodies": {}, "geoms": {}, "parts": {}, "profile": "wifi", "refine": [], "sets": {}}'
    )
    valid = jobs.validate(spec, None, LIMITS)
    assert json.dumps(jobs.worker_spec(valid), sort_keys=True) == (
        '{"bodies": {}, "geoms": {}, "ground_nets": [], "nets": ["A", "B"], "parts": {"R1": "open"}, '
        '"profile": "bluetooth", "refine": [[1.0, 2.0, 3.0, 4.0, 0.5]], "sets": {"mesh_preset": "medium"}}'
    )
    assert jobs.build_argv("emfdtd", "in.json", valid, "run", "aaaa1111", checkpoint=("ck", 300, False)) == [
        "emfdtd", "in.json", "--profile", "bluetooth", "--set", "mesh_preset=medium", "--refine", "1", "2",
        "3", "4", "0.5", "--part", "R1=open", "--nets", "A,B", "--gpu", "--device", "aaaa1111",
        "--project-dir", "run", "--checkpoint-dir", "ck", "--checkpoint-every", "300",
    ]  # fmt: skip


@then(
    "a dry run without the CPU, edges without a dry run, field data with a dry run and a GPU job on the CPU "
    "slot are refused"
)
def _refusals():
    for bad in (
        {"dry_run": True},
        {"cpu": True, "mesh_edges": True},
        {"cpu": True, "dry_run": True, "keep_fields": True},
        {"cpu": "yes"},
    ):
        with pytest.raises(jobs.JobError):
            jobs.validate(bad, None, LIMITS)
    gpu_job = jobs.validate({"profile": "bluetooth"}, None, LIMITS)
    cpu_job = jobs.validate({"profile": "bluetooth", "cpu": True}, None, LIMITS)
    with pytest.raises(jobs.JobError):
        jobs.build_argv("emfdtd", "in.json", gpu_job, "run", "cpu")
    with pytest.raises(jobs.JobError):
        jobs.build_argv("emfdtd", "in.json", cpu_job, "run", "aaaa1111")
    assert "cpu" not in jobs.validate({"cpu": False}, None, LIMITS)  # false is not recorded


@then("submit with --cpu marks the job for the CPU, --dry-run implies it, and --mesh-edges needs --dry-run")
def _submit_flags():
    def parsed(*extra):
        return cli._parser().parse_args(["submit", "b.json", "--profile", "wifi", *extra])

    assert cli._spec(parsed("--cpu"))["cpu"] is True and "dry_run" not in cli._spec(parsed("--cpu"))
    dry = cli._spec(parsed("--dry-run", "--mesh-edges"))
    assert (dry["cpu"], dry["dry_run"], dry["mesh_edges"]) == (True, True, True)
    assert "--mesh-edges" in cli._cpu_flags_problem(parsed("--mesh-edges"))
    assert "field data" in cli._cpu_flags_problem(parsed("--dry-run", "--keep-fields"))
    assert "--strict" in cli._cpu_flags_problem(parsed("--dry-run", "--strict"))
    assert cli._cpu_flags_problem(parsed("--cpu", "--keep-fields")) == ""


# --- end to end ---------------------------------------------------------------------------------------------


def _log_text(path):
    """The text a lockwrap.py stand-in logged ("" before its first call)."""
    return Path(path).read_text() if Path(path).exists() else ""


@given(parsers.parse('a worker "{name}" with a GPU lock command and a CPU slot with its own lock command'))
def _two_locks(farm, name):
    farm.gpu_log, farm.cpu_log = farm.tmp / "gpu-lock.log", farm.tmp / "cpu-lock.log"
    farm.add_worker(
        name, "stub gpu a",
        lock_command=[sys.executable, LOCKWRAP, str(farm.gpu_log), "0"],
        cpu_slot=True, cpu_lock_command=[sys.executable, LOCKWRAP, str(farm.cpu_log), "0"],
    )  # fmt: skip


@given(parsers.parse('the coordinator holds the turn for the worker "{name}"'))
def _plain_gate(farm, name):
    farm.gate_log = farm.tmp / "gate.log"
    flag = str(farm.tmp / "gate.flag")
    farm.coord.gates[name] = {
        "hold": [sys.executable, GATE_HOLD, str(farm.gate_log), "{worker}-{job}", flag],
        "release": [sys.executable, GATE_RELEASE, str(farm.gate_log), "{worker}-{job}", flag],
    }
    farm.lock_names = []
    acquire = farm.coord.locks.acquire

    async def recording(lock, label, max_s):
        farm.lock_names.append((lock, max_s))
        return await acquire(lock, label, max_s)

    farm.coord.locks.acquire = recording


@given(parsers.parse('a worker "{name}" that relies on the coordinator\'s turn and offers a CPU slot'))
def _coordinator_mode(farm, name):
    farm.add_worker(name, "stub gpu a", turn_from_coordinator=True, cpu_slot=True)


@given(
    parsers.parse('a worker "{name}" with a {m:f} minute ceiling whose CPU lock command waits {n:d} seconds')
)
def _slow_cpu_queue(farm, name, m, n):
    farm.cpu_log = farm.tmp / "cpu-lock.log"
    farm.add_worker(
        name, "stub gpu a", limits={"max_minutes": m},
        cpu_slot=True, cpu_lock_command=[sys.executable, LOCKWRAP, str(farm.cpu_log), str(n)],
    )  # fmt: skip


@given(parsers.parse('a worker "{name}" whose CPU lock command prints "{text}" and exits with {code:d}'))
def _broken_queue(farm, name, text, code):
    queue = [sys.executable, "-c", f"import sys; print({text!r}, flush=True); sys.exit({code})"]
    farm.add_worker(name, "stub gpu a", cpu_slot=True, cpu_lock_command=queue)


@then(
    parsers.parse(
        "the job fails saying the CPU queue command exited with {code:d} before the solver started, "
        'with "{text}"'
    )
)
def _queue_failed(farm, code, text):
    info = farm.wait_state(farm.who, farm.jobs[0], ("failed", "done", "paused"))
    reason = info["reason"]
    assert info["state"] == "failed" and info["attempts"] == 1, info
    assert "CPU queue command (" in reason and f"exited with {code} before the solver started" in reason, (
        reason
    )
    assert text in reason, reason


@given(parsers.parse('a worker "{name}" with a {m:f} minute ceiling and a CPU slot'))
def _short_ceiling(farm, name, m):
    farm.add_worker(name, "stub gpu a", limits={"max_minutes": m}, cpu_slot=True)


@given(parsers.parse('a worker "{name}" offering one GPU and a CPU slot'))
def _e2e_gpu_cpu(farm, name):
    farm.status_path = farm.tmp / f"status-{name}.json"
    farm.add_worker(name, "stub gpu a", cpu_slot=True, status_file=farm.status_path)


@given(parsers.parse('a worker "{name}" offering one GPU and no CPU slot'))
def _e2e_old(farm, name):
    farm.add_worker(name, "stub gpu a")


def _cpu_spec(**extra):
    """A CPU job's record (the stub snapshot gives its behavior)."""
    return {"profile": "bluetooth", "sets": {}, "cpu": True, **extra}


@when(parsers.parse('"{who}" submits a CPU job'))
def _e2e_cpu_job(farm, who):
    farm.who = who
    farm.submit(who, _cpu_spec())


@when(parsers.parse('"{who}" submits a CPU job that needs two runs'))
def _e2e_two_runs(farm, who):
    farm.who = who
    farm.submit(who, _cpu_spec(), **TWO_RUNS)


@when(parsers.parse('"{who}" submits a dry-run job with mesh edges'))
def _e2e_dry(farm, who):
    farm.who = who
    farm.submit(who, _cpu_spec(dry_run=True, mesh_edges=True))


@when(parsers.parse('"{who}" submits a dry-run job with mesh edges whose JSON is one line of {n:d} kB'))
def _e2e_dry_long(farm, who, n):
    farm.who = who
    farm.pad = n * 1000
    farm.submit(who, _cpu_spec(dry_run=True, mesh_edges=True), pad=farm.pad)


@when(parsers.parse('"{who}" submits a CPU job that runs for a few seconds and writes checkpoints'))
def _e2e_few(farm, who):
    farm.who = who
    farm.submit(who, _cpu_spec(), lines=80, sleep=0.1, checkpoint_lines=5)


@when("the job has written its first checkpoint")
def _first_checkpoint(farm):
    end = time.time() + 15
    while time.time() < end and not (farm.job_info(farm.who, farm.jobs[0]) or {}).get("checkpoint_step"):
        time.sleep(0.1)
    farm.attempts = farm.job_info(farm.who, farm.jobs[0])["attempts"]
    assert farm.job_info(farm.who, farm.jobs[0])["checkpoint_step"], "no checkpoint was written"


@when(parsers.parse('the worker "{name}" stops politely'))
def _polite(farm, name):
    farm.run(farm.workers[name].graceful_stop(), 30)
    farm.worker_tasks[name].cancel()


@then(parsers.parse('the job waits for "{name}" with its checkpoint and its attempts unchanged'))
def _waits_for(farm, name):
    end = time.time() + 15
    info = None
    while time.time() < end:
        info = farm.job_info(farm.who, farm.jobs[0])
        if info and info["state"] == "queued" and name in info["reason"]:
            break
        time.sleep(0.1)
    assert info["state"] == "queued" and "checkpoint" in info["reason"], info
    time.sleep(1.0)  # the stopping worker is still connected: the job must not be offered back to it
    info = farm.job_info(farm.who, farm.jobs[0])
    # a polite stop is not a failed attempt; an offer back to the stopping worker would count one
    assert info["state"] == "queued" and info["attempts"] == farm.attempts - 1, info


@when(parsers.parse('the worker "{name}" connects again with its CPU slot'))
def _again(farm, name):
    farm.add_worker(name, "stub gpu a", cpu_slot=True)


@when(parsers.parse('"{who}" submits a slow GPU job and a slow CPU job'))
def _e2e_both(farm, who):
    farm.who = who
    farm.submit(who, {"profile": "bluetooth", "sets": {}}, **SLOW)
    farm.submit(who, _cpu_spec(), **SLOW)


@when(parsers.parse('"{who}" resumes it'))
def _resume(farm, who):
    farm.call(client.resume, who, farm.jobs[0])


def _results(farm, job=None):
    """{name: path} of the job's fetched results."""
    job = job or farm.jobs[0]
    return farm.call(client.fetch, farm.who, job, str(farm.tmp / "got" / job[:8]))


@then("the job finishes on the CPU slot")
def _finishes_on_cpu(farm):
    info = farm.wait_state(farm.who, farm.jobs[0], ("done", "failed", "cancelled", "paused"), timeout=40)
    assert info["state"] == "done" and info["device"] == "cpu", info
    got = _results(farm)
    if "summary.txt" in got:  # a solve (a dry run returns its JSON instead)
        assert "backend cpu" in Path(got["summary.txt"]).read_text()


@then("the GPU lock command was never used and the CPU lock command wrapped the solve once")
def _locks_used(farm):
    assert _log_text(farm.gpu_log) == "", _log_text(farm.gpu_log)
    text = _log_text(farm.cpu_log)
    assert text.count(CPU_TURN_MARKER) == 1 and text.count("--cpu") == 1, text
    assert "--gpu" not in text and "--device" not in text and "--list-devices" not in text, text


@then(parsers.parse('the GPU gate\'s hold command never ran and the farm lock "{lock}" was held for the job'))
def _farm_lock(farm, lock):
    assert _log_text(farm.gate_log) == "", _log_text(farm.gate_log)
    names = [n for n, _ in farm.lock_names]
    assert names == [lock], farm.lock_names
    # held for the job's limit, plus the wait the worker may spend in its own CPU queue (none here), + 10 min
    assert farm.lock_names[0][1] >= 10 * 60, farm.lock_names


@then("the job is paused at a checkpoint on the CPU slot")
def _paused_on_cpu(farm):
    info = farm.wait_state(farm.who, farm.jobs[0], ("paused", "failed", "done"))
    assert info["state"] == "paused" and info["checkpoint_step"], info
    assert farm.coord.sched.jobs[farm.jobs[0]].ckpt["device"] == "cpu"


@then("the summary says the CPU run was resumed at the checkpoint step")
def _resumed(farm):
    text = Path(_results(farm)["summary.txt"]).read_text()
    assert "backend cpu" in text and "resumed at step" in text, text
    assert int(text.split("resumed at step")[1].split()[0]) > 0


@then(parsers.parse('both jobs run at the same time on "{name}", one on the GPU and one on the CPU slot'))
def _both_running(farm, name):
    end = time.time() + 20
    while time.time() < end:
        running = [j for j in farm.call(client.status, farm.who)["jobs"] if j["state"] == "running"]
        if len(running) == 2:
            assert {j["worker"] for j in running} == {name}
            assert {j["device"] for j in running} == {GPU_UUID, "cpu"}, running
            # `queue --json` job rows: "cpu": true on a CPU job only (absent: false), for the window
            assert {j["device"]: j.get("cpu", False) for j in running} == {GPU_UUID: False, "cpu": True}
            assert not any("dry_run" in j for j in running), running
            return
        time.sleep(0.1)
    raise AssertionError("the two jobs never ran together")


@then("the worker's status file lists both jobs with their devices")
def _status_both(farm):
    end = time.time() + 10
    state = {}
    while time.time() < end:
        try:
            state = json.loads(farm.status_path.read_text())
        except (OSError, ValueError):
            state = {}
        if len(state.get("jobs") or []) == 2:
            break
        time.sleep(0.1)
    assert {j["id"] for j in state["jobs"]} == set(farm.jobs), state
    assert set(state["job_devices"].values()) == {GPU_UUID, "cpu"}, state
    assert set(state["job_devices"]) == set(farm.jobs), state
    for job in farm.jobs:  # and both finish, the status file then empty
        farm.wait_state(farm.who, job, ("done",), timeout=40)
    end = time.time() + 5
    while time.time() < end and json.loads(farm.status_path.read_text()).get("jobs"):
        time.sleep(0.1)
    final = json.loads(farm.status_path.read_text())
    assert final["jobs"] == [] and final["job_devices"] == {}, final


@then("the results hold dry_run.json, run.log with the notes and mesh.edges")
def _dry_results(farm):
    got = _results(farm)
    assert set(got) == {"dry_run.json", "run.log", "mesh.edges"}, got
    row = farm.job_info(farm.who, farm.jobs[0])
    assert row["cpu"] is True and row["dry_run"] is True, row
    doc = json.loads(Path(got["dry_run.json"]).read_text())
    assert doc["mode"] == "dry_run" and len(doc.get("pad", "")) == getattr(farm, "pad", 0)
    assert "CHECK antenna not in the model" in Path(got["run.log"]).read_text()
    assert Path(got["mesh.edges"]).read_text().startswith("#x 0")
    argv = doc["stub_argv"]  # what the worker ran: a CPU dry run, the edges path its own
    assert "--checkpoint-dir" not in argv and "--gpu" not in argv and "--device" not in argv, argv
    edges = Path(argv[argv.index("--mesh-edges") + 1])
    job_folder = farm.tmp / "work-box" / "jobs" / store.job_dir(farm.jobs[0]).name
    assert edges == job_folder / "run" / "mesh.edges", edges


@then(parsers.parse('both jobs stay queued saying "{text}" and "{name}" ran nothing'))
def _old_worker(farm, text, name):
    time.sleep(1.5)
    for job in farm.jobs:
        info = farm.job_info(farm.who, job)
        assert info["state"] == "queued" and text in info["reason"], info
    assert not farm.workers[name].tasks and not farm.workers[name].running
    jobs_dir = farm.tmp / f"work-{name}" / "jobs"
    assert not jobs_dir.exists() or not list(jobs_dir.iterdir())


@then("a worker with a CPU slot marks the GPU and the CPU slot unavailable when it stops")
def _stopping(farm):
    farm.save_devices("stopper")
    w = Worker(
        {}, "127.0.0.1", 1, STUB, farm.tmp / "work-stopper", ["stub gpu a"], no_lock=True, cpu_slot=True
    )
    sent = []

    async def capture(writer, message):
        sent.append(message)

    w._send = capture
    w._ctl_writer = object()
    asyncio.run(w._say_unavailable())
    assert sent and {d["uuid"]: d["ok"] for d in sent[0]["devices"]} == {GPU_UUID: False, "cpu": False}


# --- the worker's settings ----------------------------------------------------------------------------------


@then(
    "the agent accepts cpu_slot with a cpu_lock_command, refuses a cpu_lock_command without cpu_slot, and "
    "leaves both out when the slot is off"
)
def _agent_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("EMFDTD_FARM_HOME", str(tmp_path / "farm"))
    base = {"solver": STUB, "devices": ["stub gpu a"], "turn": {"mode": "none"}}
    agent.save(base)
    assert agent.status()["cpu_slot"] is False  # `agent status --json` says whether the CPU is offered
    agent.save({**base, "cpu_slot": True})
    assert agent.status()["cpu_slot"] is True
    on = agent.validate(
        {**base, "cpu_slot": True, "cpu_lock_command": ["with_cpu_lock.sh", "-l", "farm_{job}"]}
    )
    assert on["cpu_slot"] is True and on["cpu_lock_command"] == ["with_cpu_lock.sh", "-l", "farm_{job}"]
    with pytest.raises(agent.AgentError):
        agent.validate({**base, "cpu_lock_command": ["x"]})
    with pytest.raises(agent.AgentError):
        agent.validate({**base, "cpu_slot": "yes"})
    off = agent.validate(base)
    assert "cpu_slot" not in off and "cpu_lock_command" not in off
    assert "cpu_slot" not in agent.validate({**dict.fromkeys(agent.CONFIG_KEYS), **base, "watchdog": 20.0})
    args = argparse.Namespace(
        lock_command=None, no_lock=True, turn_from_coordinator=False, solver=STUB, device=["stub gpu a"],
        max_minutes=None, max_steps=None, max_input_mb=None, max_tier=None, watchdog=None, work=None,
        log=None, cpu_slot=True, cpu_lock_command="with_cpu_lock.sh -l farm_{job}",
    )  # fmt: skip
    cfg = agent.validate(agent.config_from_args(args))
    assert cfg["cpu_lock_command"] == ["with_cpu_lock.sh", "-l", "farm_{job}"]
    # what `worker --from-agent` takes from agent.json
    agent_load = agent.load
    try:
        agent.load = lambda: cfg
        ns = cli._args_from_agent(argparse.Namespace(cmd="worker"))
    finally:
        agent.load = agent_load
    assert ns.cpu_slot is True and ns.cpu_lock_command == ["with_cpu_lock.sh", "-l", "farm_{job}"]
    with pytest.raises(ValueError):  # a CPU queue without the slot is a mistake, said at once
        Worker({}, "127.0.0.1", 1, STUB, Path("."), [], no_lock=True, cpu_lock_command=["x"])


@then("the agent window's settings round-trip cpu_slot and cpu_lock_command")
def _window_settings():
    saved = {
        "solver": STUB, "devices": ["stub gpu a"], "turn": {"mode": "none", "lock_command": []},
        "cpu_slot": True, "cpu_lock_command": ["sh", "with_cpu_lock.sh", "-l", "farm_{job}"],
    }  # fmt: skip
    back = Settings.from_json(saved).to_json()
    assert back["cpu_slot"] is True and back["cpu_lock_command"] == saved["cpu_lock_command"]
    assert "cpu_slot" not in Settings.from_json({**saved, "cpu_slot": False}).to_json()


@then(
    "the agent accepts cpu_threads 3 with the CPU slot, drops it for auto, and refuses 0, "
    '"3", true or a count without the slot'
)
def _cpu_threads_config():
    base = {"solver": STUB, "devices": ["stub gpu a"], "turn": {"mode": "none"}}
    assert agent.validate({**base, "cpu_slot": True, "cpu_threads": 3})["cpu_threads"] == 3
    assert "cpu_threads" not in agent.validate({**base, "cpu_slot": True})
    for bad in (0, "3", True, 2000):
        with pytest.raises(agent.AgentError):
            agent.validate({**base, "cpu_slot": True, "cpu_threads": bad})
    with pytest.raises(agent.AgentError, match="cpu_slot"):
        agent.validate({**base, "cpu_threads": 3})
    # `agent configure --cpu-threads`: a number is saved, auto removes it, --no-cpu-slot drops it too
    args = argparse.Namespace(
        lock_command=None, no_lock=True, turn_from_coordinator=False, solver=STUB, device=["stub gpu a"],
        max_minutes=None, max_steps=None, max_input_mb=None, max_tier=None, watchdog=None, work=None,
        log=None, cpu_slot=True, cpu_lock_command=None, cpu_threads="3",
    )  # fmt: skip
    cfg = agent.validate(agent.config_from_args(args))
    assert cfg["cpu_threads"] == 3
    unset = dict.fromkeys(
        ("cpu_slot", "cpu_lock_command", "cpu_threads", "task_jobs", "task_commands", "task_capabilities")
    )
    unset["task_wrapper"] = None
    merged = dict(cfg)
    agent._merge_cpu_and_tasks(merged, argparse.Namespace(**{**unset, "cpu_threads": "auto"}))
    assert "cpu_threads" not in merged
    merged = dict(cfg)
    agent._merge_cpu_and_tasks(merged, argparse.Namespace(**{**unset, "cpu_slot": False}))
    assert "cpu_threads" not in merged and "cpu_slot" not in merged
    with pytest.raises(agent.AgentError, match="--cpu-threads"):
        agent.config_from_args(argparse.Namespace(**{**vars(args), "cpu_threads": "x"}))
    # what `worker --from-agent` takes from agent.json
    agent_load = agent.load
    try:
        agent.load = lambda: cfg
        ns = cli._args_from_agent(argparse.Namespace(cmd="worker"))
    finally:
        agent.load = agent_load
    assert ns.cpu_threads == 3


@then(
    "a CPU job's command line ends with --threads 3 when cpu_threads is 3, and has no --threads when it is "
    "unset or on a GPU"
)
def _cpu_threads_argv():
    argv = [STUB, "board.json", "--cpu"]
    w = Worker({}, "127.0.0.1", 1, STUB, Path("."), [], no_lock=True, cpu_slot=True, cpu_threads=3)
    cmd, marker = w._wrap("job1", jobs.CPU_DEVICE, argv)
    assert cmd[-2:] == ["--threads", "3"] and marker is None
    gpu, _ = w._wrap("job1", "stub gpu a", [STUB, "board.json", "--gpu"])
    assert "--threads" not in gpu  # a GPU job's CPU work (the far field) keeps the solver's own choice
    plain = Worker({}, "127.0.0.1", 1, STUB, Path("."), [], no_lock=True, cpu_slot=True)
    assert "--threads" not in plain._wrap("job1", jobs.CPU_DEVICE, argv)[0]
    with pytest.raises(ValueError):
        Worker({}, "127.0.0.1", 1, STUB, Path("."), [], no_lock=True, cpu_slot=True, cpu_threads=0)


@then("the agent window's settings round-trip cpu_threads")
def _window_cpu_threads():
    saved = {
        "solver": STUB, "devices": ["stub gpu a"], "turn": {"mode": "none", "lock_command": []},
        "cpu_slot": True, "cpu_lock_command": [], "cpu_threads": 3,
    }  # fmt: skip
    assert Settings.from_json(saved).to_json()["cpu_threads"] == 3
    assert "cpu_threads" not in Settings.from_json({**saved, "cpu_threads": None}).to_json()
