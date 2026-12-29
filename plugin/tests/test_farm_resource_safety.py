"""Steps for features/farm_resource_safety.feature: the farm part of the 2026-12-28 resource audit (members,
memory, disk, processes, threads; out/resource-audit-20261228/REPORT.md)."""

import asyncio
import io
import json
import os
import signal
import subprocess
import sys
import tarfile
import threading
import time
import tracemalloc
from collections import namedtuple
from pathlib import Path

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from emfdtd_plugin.farm import agent, client, config, jobs, policy, procs, protocol, tasks, worker
from emfdtd_plugin.farm.scheduler import Scheduler

scenarios("features/farm_resource_safety.feature")
GIB = 1 << 30
MIB = 1 << 20
Usage = namedtuple("Usage", "total used free")


@pytest.fixture
def ctx(tmp_path):
    """What one scenario keeps between its steps (and its scratch folder)."""
    return {"tmp": tmp_path}


def _fake_free(monkeypatch, free_bytes):
    """Every disk the code asks about has `free_bytes` free (shutil.disk_usage is what it asks)."""
    monkeypatch.setattr("shutil.disk_usage", lambda _p: Usage(1 << 40, (1 << 40) - free_bytes, free_bytes))


def _peak(fn):
    """(fn's result or the exception it raised, the peak of Python memory it allocated, in bytes)."""
    tracemalloc.start()
    try:
        try:
            out = fn()
        except Exception as e:  # noqa: BLE001  (the scenario judges the exception)
            out = e
        return out, tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


# ---- 1.4 archives ------------------------------------------------------------------------------------------


@given(parsers.parse("the member limit of an archive is {n:d}"))
def _member_limit(monkeypatch, n):
    monkeypatch.setattr(tasks, "MAX_UNPACKED_FILES", n)


def _unpack(ctx, archive):
    """Unpacks `archive` into a new tree, keeping the result (or the refusal), the memory peak and the most
    members tarfile held in its list at once (read at each next(): a count, not a memory figure, which the
    threads other scenarios leave behind can disturb in a full run)."""
    tree = ctx["tmp"] / "tree"
    tree.mkdir()
    real_next = tarfile.TarFile.next
    ctx["kept"] = 0

    def counting_next(self):
        """TarFile.next, noting how many members the TarFile holds before each call."""
        ctx["kept"] = max(ctx["kept"], len(self.members))
        return real_next(self)

    tarfile.TarFile.next = counting_next
    try:
        ctx["out"], ctx["peak"] = _peak(lambda: tasks.extract_source(archive, tree))
    finally:
        tarfile.TarFile.next = real_next


@when(parsers.parse("a source archive of {n:d} empty folders is unpacked"))
def _folders(ctx, n):
    path = ctx["tmp"] / "dirs.tar.gz"
    with tarfile.open(str(path), "w:gz") as t:
        for i in range(n):
            ti = tarfile.TarInfo(f"d{i:05d}")
            ti.type = tarfile.DIRTYPE
            ti.mode = 0o755
            t.addfile(ti)
    _unpack(ctx, path)


@when(parsers.parse("a source archive with a {mib:d} MiB extended header is unpacked"))
def _pax(ctx, mib):
    path = ctx["tmp"] / "pax.tar.gz"
    with tarfile.open(str(path), "w:gz", format=tarfile.PAX_FORMAT) as t:
        ti = tarfile.TarInfo("a.txt")
        ti.size = 1
        ti.pax_headers = {"comment": "x" * (mib * MIB)}
        t.addfile(ti, io.BytesIO(b"a"))
    _unpack(ctx, path)


@then(parsers.parse('the unpacking is refused with "{text}"'))
def _refused_unpack(ctx, text):
    assert isinstance(ctx["out"], tasks.SourceError) and text in str(ctx["out"]), ctx["out"]


@then(parsers.parse("tarfile kept at most {n:d} member at a time"))
def _kept_members(ctx, n):
    assert not isinstance(ctx["out"], Exception), ctx["out"]
    assert ctx["kept"] <= n, f"tarfile held {ctx['kept']} members at once"


@then(parsers.parse("the unpacking held less than {mib:d} MiB of memory at its peak"))
def _held(ctx, mib):
    assert ctx["peak"] < mib * MIB, f"peak {ctx['peak'] / MIB:.2f} MiB ({ctx['out']!r})"


# ---- 2.3 placement without an estimate ---------------------------------------------------------------------


def _gpu(uuid_):
    """A GPU of 16 GiB as a hello lists it."""
    return {
        "uuid": uuid_, "name": "GPU " + uuid_, "driver": "d", "mcells_per_s": 1000.0, "ok": True,
        "memory_bytes": 16 * GIB, "discrete": True,
    }  # fmt: skip


def _hello(ctx, devs, available_gib):
    """A scheduler with worker "box" offering `devs` and, unless None, that much RAM available."""
    ctx["s"], ctx["now"] = Scheduler(), 1000.0
    host = (
        None
        if available_gib is None
        else {"available_bytes": int(available_gib * GIB), "total_bytes": 32 * GIB}
    )
    ctx["s"].worker_hello("box", devs, ctx["now"], host=host)


@given(parsers.parse("a worker with one GPU and {gib:d} GiB of RAM available"))
def _one_gpu(ctx, gib):
    _hello(ctx, [_gpu("g1")], gib)


@given(parsers.parse("a worker with two GPUs and {gib:d} GiB of RAM available"))
def _two_gpus(ctx, gib):
    _hello(ctx, [_gpu("g1"), _gpu("g2")], gib)


@given("a worker with one GPU that reports no RAM")
def _no_ram(ctx):
    _hello(ctx, [_gpu("g1")], None)


@given(parsers.parse("a worker with a CPU slot and {gib:d} GiB of RAM available"))
def _cpu_slot(ctx, gib):
    slot = {"uuid": "cpu", "name": "CPU (10 cores)", "driver": "", "mcells_per_s": 0.0, "ok": True}
    _hello(ctx, [slot], gib)


def _queue(ctx, spec, n=1):
    """Submits `n` jobs with `spec` and asks for offers."""
    ctx["jobs"] = []
    for _ in range(n):
        job = ctx["s"].submit("alice", dict(spec), "0" * 64, 10, "t", ctx["now"])
        ctx["s"].input_received(job.id)
        ctx["jobs"].append(job)
    ctx["offers"] = ctx["s"].next_offers(ctx["now"])


@when("a solve without an estimate is submitted")
def _solve(ctx):
    _queue(ctx, {"profile": "bluetooth"})


@when("two solves without an estimate are submitted")
def _two_solves(ctx):
    _queue(ctx, {"profile": "bluetooth"}, 2)


@when("a dry run is submitted")
def _dry(ctx):
    _queue(ctx, {"cpu": True, "dry_run": True})


@then("the job is offered")
def _offered(ctx):
    assert len(ctx["offers"]) == 1, [j.reason for j in ctx["jobs"]]


@then(parsers.parse('the job is not offered and its reason says "{text}"'))
def _not_offered(ctx, text):
    job = ctx["jobs"][0]
    assert not ctx["offers"] and job.state == "queued" and text in job.reason, (ctx["offers"], job.reason)


@then(parsers.parse('one job is offered and the other\'s reason says "{text}"'))
def _one_offered(ctx, text):
    assert len(ctx["offers"]) == 1, ctx["offers"]
    other = next(j for j in ctx["jobs"] if j.state == "queued")
    assert text in other.reason, other.reason


# ---- 3.3 free disk space, the store, the log ---------------------------------------------------------------


@given(parsers.parse("the receiving disk has {gib:d} GiB free"))
def _disk_free(monkeypatch, gib):
    _fake_free(monkeypatch, gib * GIB)


def _receive(ctx, size, data=b""):
    """recv_blob of a file announced as `size` bytes followed by `data` (then the end of the stream)."""

    async def go():
        reader = asyncio.StreamReader()
        header = {"type": "blob_header", "name": "input.json", "bytes": size, "sha256": _sha(data)}
        reader.feed_data(protocol.encode(header) + data)
        reader.feed_eof()
        return await protocol.recv_blob(reader, str(ctx["tmp"] / "in"), 4 * GIB)

    try:
        ctx["out"] = asyncio.run(go())
    except protocol.ProtocolError as e:
        ctx["out"] = e


def _sha(data):
    """The SHA-256 of `data` in hex."""
    import hashlib

    return hashlib.sha256(data).hexdigest()


@when(parsers.parse("a file of {gib:f} GiB is announced"))
def _announce(ctx, gib):
    _receive(ctx, int(gib * GIB))


@when(parsers.parse("a file of {kib:d} KiB is sent"))
def _send_small(ctx, kib):
    ctx["data"] = os.urandom(kib * 1024)
    _receive(ctx, len(ctx["data"]), ctx["data"])


@then(parsers.parse('the file is refused with "{text}" and no part file is left'))
def _blob_refused(ctx, text):
    assert isinstance(ctx["out"], protocol.ProtocolError) and text in str(ctx["out"]), ctx["out"]
    assert not (ctx["tmp"] / "in" / "input.json.part").exists()


@then("the file is received whole")
def _blob_ok(ctx):
    assert ctx["out"][1] == len(ctx["data"]), ctx["out"]
    assert (ctx["tmp"] / "in" / "input.json").read_bytes() == ctx["data"]


@given(parsers.re(r"a farm whose coordinator keeps at most (?P<mib>\d+) MiB of job files, .* taken"))
def _store_cap(farm, mib):
    mib = int(mib)
    farm.coord_args = {**farm.coord_args, "max_store_bytes": mib * MIB}
    farm.restart_coordinator()
    filler = config.home() / "jobs" / ("f" * 32) / "result"
    filler.mkdir(parents=True)
    (filler / "s11.s1p").write_bytes(b"\0" * (512 * MIB // 512))  # 1 MiB of earlier results


@when(parsers.parse('"{who}" submits a job'))
def _submit_job(farm, ctx, who):
    try:
        ctx["job"] = farm.submit(who, {"profile": "bluetooth", "sets": {}})
        ctx["out"] = None
    except client.ClientError as e:
        ctx["out"] = e


@then(parsers.parse('the submission is refused with "{text}"'))
def _submit_refused(ctx, text):
    assert isinstance(ctx["out"], client.ClientError) and text in str(ctx["out"]), ctx["out"]


@then("the submission is accepted")
def _submit_ok(ctx):
    assert ctx["out"] is None and ctx.get("job"), ctx["out"]


@given(parsers.parse("a worker log of {mib:d} MiB open for appending"))
def _log(ctx, mib):
    path = ctx["tmp"] / "agent.log"
    path.write_bytes(b"x" * (mib * MIB))
    ctx["log"], ctx["mib"] = path, mib
    ctx["stream"] = open(path, "ab")  # noqa: SIM115  (closed by the last step)


@when("the worker checks its log")
def _check_log(ctx):
    ctx["rotated"] = worker.rotate_log(ctx["log"], ctx["stream"])


@then(parsers.parse("the log is empty and the previous one holds the {mib:d} MiB"))
def _rotated(ctx, mib):
    assert ctx["rotated"] is True
    assert ctx["log"].stat().st_size == 0
    assert Path(str(ctx["log"]) + ".1").stat().st_size == mib * MIB


@then("a line written afterwards starts the log")
def _starts(ctx):
    ctx["stream"].write(b"hello\n")
    ctx["stream"].flush()
    ctx["stream"].close()
    assert ctx["log"].read_bytes() == b"hello\n"


@then(parsers.parse("the log still holds its {mib:d} MiB"))
def _kept(ctx, mib):
    ctx["stream"].close()
    assert not ctx["rotated"] and ctx["log"].stat().st_size == mib * MIB
    assert not Path(str(ctx["log"]) + ".1").exists()


@given(parsers.parse("an agent configured with an input limit of {mb:d} MB"))
def _agent_input(mb):
    config.ensure_home()
    agent._write_json(agent.config_file(), {"max_input_mb": mb})


@when("the work folder is checked")
def _work_check(ctx):
    ctx["check"] = agent._workdir_check(config.home() / "work")


@then(parsers.parse("the work folder check fails and names {figure} needed"))
def _work_fails(ctx, figure):
    c = ctx["check"]
    assert c["id"] == "workdir" and not c["ok"] and f"{figure} needed" in c["detail"], c


@given("the job store holds 1 MiB of results and a 1 MiB input still arriving")
def _store_files(farm, monkeypatch, ctx):
    done = config.home() / "jobs" / ("a" * 32) / "result"
    done.mkdir(parents=True)
    (done / "s11.s1p").write_bytes(b"\0" * MIB)
    coming = config.home() / "jobs" / ("b" * 32) / "input"
    coming.mkdir(parents=True)
    (coming / "input.json.part").write_bytes(b"\0" * MIB)
    # the diskspace module the running coordinator's code holds: another scenario (test_farm_gate) removes the
    # package from sys.modules, so an import here may give a different copy from the coordinator's
    diskspace = type(farm.coord)._measure_store.__globals__["diskspace"]
    real = diskspace.tree_bytes
    ctx["walks"] = []

    def walk(root, skip_suffix=None):
        """diskspace.tree_bytes, noting the thread it ran on and its answer."""
        n = real(root, skip_suffix)
        ctx["walks"].append((threading.current_thread(), n))
        return n

    monkeypatch.setattr(diskspace, "tree_bytes", walk)


@then(parsers.parse("the store was measured off the event loop as {mib:d} MiB"))
def _measured(farm, ctx, mib):
    assert ctx["walks"], "the store was not measured"
    for thread, n in ctx["walks"]:
        assert thread is not farm.thread, "the job store was walked on the coordinator's event loop"
        assert n == mib * MIB, n


@given(parsers.parse("the farm folder's disk has {gib:d} GiB free"))
def _farm_disk(monkeypatch, gib):
    _fake_free(monkeypatch, gib * GIB)


@when("the farm folder's disk is checked")
def _farm_check(ctx):
    config.ensure_home()
    ctx["check"] = agent._farmdisk_check(config.home())


@then(parsers.parse("the check fails, does not block a start, and names {gib} GiB free"))
def _farm_warns(ctx, gib):
    c = ctx["check"]
    assert c["id"] == "farmdisk" and not c["ok"] and c.get("blocks_start") is False, c
    assert f"{gib} GiB free" in c["detail"], c
    assert "farmdisk" in agent.CHECK_TITLES


# ---- 3.4 the worker's disk ---------------------------------------------------------------------------------


@then("the job finishes")
def _finishes(farm, ctx):
    info = farm.wait_state("alice", ctx["job"], ("done", "failed"))
    assert info["state"] == "done", info


@when(parsers.parse('"{who}" submits a job that runs for two seconds'))
def _submit_slow(farm, ctx, who):
    ctx["job"] = farm.submit(who, {"profile": "bluetooth", "sets": {}}, lines=20, sleep=0.1)


def _store_disk(monkeypatch, gib):
    """The disk of the coordinator's farm folder (its job store, jobs/, included) has `gib` GiB free; every
    other disk (the worker's work folder) has 1 TiB."""
    jobs_dir = str(config.home())

    def usage(path):
        """shutil.disk_usage as the scenario wants it."""
        free = gib * GIB if str(path).startswith(jobs_dir) else 1 << 40
        return Usage(1 << 41, (1 << 41) - free, free)

    monkeypatch.setattr("shutil.disk_usage", usage)


@given(parsers.parse("the coordinator's job store disk has {gib:d} GiB free"))
def _store_disk_now(monkeypatch, gib):
    _store_disk(monkeypatch, gib)


@when(parsers.parse("the coordinator's job store disk has {gib:d} GiB free once the job runs"))
def _store_disk_later(farm, ctx, monkeypatch, gib):
    farm.wait_state("alice", ctx["job"], ("running",))
    _store_disk(monkeypatch, gib)


def _bare_worker(tmp):
    """A Worker that never connects: for its folder sweeps and its thread pool."""
    return worker.Worker(None, "127.0.0.1", 1, "solver", tmp / "work", ["x"], no_lock=True)


@given(parsers.parse('a worker with build trees "{a}" and "{b}" last used 30 days ago and "{c}" used today'))
def _builds(ctx, a, b, c):
    ctx["w"] = _bare_worker(ctx["tmp"])
    old = time.time() - 30 * 86400
    for name in (a, b, c):
        folder = ctx["tmp"] / "work" / "builds" / name
        (folder / "src").mkdir(parents=True)
        (folder / "build").mkdir()
        (folder / "build" / "obj.o").write_bytes(b"\0" * 1024)
        tasks.write_manifest(folder, "build", {})
        if name != c:
            for p in (folder / tasks.MANIFEST, folder / "src", folder / "build", folder):
                os.utime(str(p), (old, old))


@given(parsers.parse('the build "{name}" is in use'))
def _busy(ctx, name):
    ctx["busy"] = name


@when("the worker sweeps its folders")
def _sweep(ctx):
    w = ctx["w"]

    async def go():
        lock = w._build_lock(ctx["busy"])
        await lock.acquire()
        try:
            await w.sweep_builds()
        finally:
            lock.release()

    asyncio.run(go())


@then(parsers.parse('the build tree "{a}" is gone and "{b}" and "{c}" are kept'))
def _swept(ctx, a, b, c):
    builds = ctx["tmp"] / "work" / "builds"
    assert not (builds / a).exists()
    assert (builds / b / "build" / "obj.o").exists() and (builds / c / "build" / "obj.o").exists()


# ---- 4.1 agent stop ----------------------------------------------------------------------------------------


def _orphan_sleep():
    """A `sleep 60` in a session of its own whose parent has already exited (so init reaps it when it dies
    and a dead one never lingers as our zombie). Returns its pid."""
    code = (
        "import subprocess; p = subprocess.Popen(['sleep', '60'], start_new_session=True,"
        " stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); print(p.pid)"
    )
    return int(
        subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    )


def _ps_start(pid):
    """The start time `ps` gives for `pid`, read by the scenario itself (procs.start_time is under test)."""
    out = subprocess.run(
        ["ps", "-ww", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True,
        env={**os.environ, "LC_ALL": "C"}, check=False,
    ).stdout  # fmt: skip
    return " ".join(out.split())


def _alive(pid):
    """True while `pid` exists."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@pytest.fixture
def started():
    """The pids this scenario started; any left at the end are killed (each checked by its start time)."""
    mine = {}
    yield mine
    for pid, start in mine.items():
        if _alive(pid) and _ps_start(pid) == start:
            os.kill(pid, signal.SIGKILL)


@given("an agent whose status lists a solver with its real start time and one with another start time")
def _agent_status(ctx, started):
    if sys.platform == "win32":
        pytest.skip("POSIX processes and signals")
    config.ensure_home()
    agent_pid, real, other = _orphan_sleep(), _orphan_sleep(), _orphan_sleep()
    for pid in (agent_pid, real, other):
        started[pid] = _ps_start(pid)
    token = "t" * 32
    agent._write_json(agent.pid_file(), {"pid": agent_pid, "token": token, "started": time.time()})
    state = {
        "pid": agent_pid, "token": token, "updated": time.time(), "connected": True,
        "solver_pids": [real, other],
        "solver_starts": {str(real): started[real], str(other): "Thu Jan  1 00:00:00 1970"},
    }  # fmt: skip
    agent._write_json(agent.status_file(), state)
    ctx["real"], ctx["other"] = real, other


@when("the agent is stopped")
def _stop(ctx):
    ctx["stopped"] = agent.stop(timeout=5.0)


@then("the status file no longer lists the other pid, which is proven another process")
def _dropped(ctx):
    state = agent._read_json(agent.status_file())
    assert state["solver_pids"] == [] and state["solver_starts"] == {}, state


@given("an agent whose status lists a solver whose start time cannot be read")
def _unreadable(ctx, started, monkeypatch):
    if sys.platform == "win32":
        pytest.skip("POSIX processes and signals")
    config.ensure_home()
    agent_pid, solver = _orphan_sleep(), _orphan_sleep()
    for pid in (agent_pid, solver):
        started[pid] = _ps_start(pid)
    token = "u" * 32
    agent._write_json(agent.pid_file(), {"pid": agent_pid, "token": token, "started": time.time()})
    state = {
        "pid": agent_pid, "token": token, "updated": time.time(), "connected": True,
        "solver_pids": [solver], "solver_starts": {str(solver): started[solver]},
    }  # fmt: skip
    agent._write_json(agent.status_file(), state)
    real = procs.start_time
    monkeypatch.setattr(procs, "start_time", lambda pid: None if pid == solver else real(pid))
    ctx["solver"] = solver


@when('"agent stop" is run')
def _stop_cli(ctx):
    out = io.StringIO()
    args = type("Args", (), {"timeout": 5.0, "json": False})()
    ctx["code"] = agent._stop_command(args, out)
    ctx["printed"] = out.getvalue()


@then(parsers.parse('it exits 0 and prints "{text}" for that pid'))
def _printed(ctx, text):
    assert ctx["code"] == 0, ctx
    assert f"solver pid {ctx['solver']} {text}" in ctx["printed"], ctx["printed"]


def _orphan_agent():
    """A process whose command line reads as a farm agent's worker (`emfdtd_farm.py worker --from-agent`), in
    a session of its own and already orphaned (see _orphan_sleep). Returns its pid."""
    code = (
        "import subprocess, sys; p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)',"
        " 'emfdtd_farm.py', 'worker', '--from-agent'], start_new_session=True, stdin=subprocess.DEVNULL,"
        " stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); print(p.pid)"
    )
    return int(
        subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    )


@given(
    "an agent of our own running, and a status file last written by a worker started by hand with its live "
    "solver"
)
def _agent_and_hand(ctx, started):
    """agent.pid names a live agent (found by its command line: the status file is not its own), while the
    status file is a hand-run worker's (token None) listing that worker's live solver."""
    if sys.platform == "win32":
        pytest.skip("POSIX processes and signals")
    config.ensure_home()
    agent_pid, hand_pid, solver = _orphan_agent(), _orphan_sleep(), _orphan_sleep()
    for pid in (agent_pid, hand_pid, solver):
        started[pid] = _ps_start(pid)
    agent._write_json(agent.pid_file(), {"pid": agent_pid, "token": "a" * 32, "started": time.time()})
    state = {
        "pid": hand_pid, "token": None, "updated": time.time(), "connected": True,
        "solver_pids": [solver], "solver_starts": {str(solver): started[solver]},
    }  # fmt: skip
    agent._write_json(agent.status_file(), state)
    ctx["solver"], ctx["before"] = solver, agent.status_file().read_text()


@then("the hand-run worker's solver is still running and the status file is unchanged")
def _hand_alive(ctx):
    assert _alive(ctx["solver"]), "agent stop killed the solver of a worker it did not start"
    assert agent.status_file().read_text() == ctx["before"]


@given(
    "a worker with a CPU slot whose job's solve writes a checkpoint and is told to discard it as it pauses"
)
def _discard_race(ctx, monkeypatch):
    """A worker that never connects runs one offer, its slow parts stood in: the solve writes checkpoint.json,
    then the coordinator's discard of the job arrives (as after a cancel) while the run is still the worker's,
    and the solve ends paused, which would keep the folder."""
    w = worker.Worker(None, "127.0.0.1", 1, "solver", ctx["tmp"] / "work", ["x"], no_lock=True, cpu_slot=True)
    job = "c" * 32
    ctx["w"], ctx["job"] = w, job
    ctx["folder"] = ctx["tmp"] / "work" / "jobs" / job

    async def fetch(*_a, **_k):
        """No input transfer."""

    async def tiers():
        """No solver to ask for its settings."""
        return {}

    async def solve(job_, lease, argv, work, *_a, **_k):
        """The solve: a checkpoint, then the discard while the run is still this job's, then a pause."""
        (work / "checkpoint.json").write_text("{}")
        w._discard(job_)
        return "paused"

    monkeypatch.setattr(w, "_fetch_input", fetch)
    monkeypatch.setattr(w, "tiers", tiers)
    monkeypatch.setattr(w, "_solve", solve)
    monkeypatch.setattr(jobs, "validate", lambda spec, tiers, limits: dict(spec))
    monkeypatch.setattr(jobs, "build_argv", lambda *a, **k: ["solver"])


class _Writer:
    """A control connection that takes what the worker sends and keeps nothing."""

    def write(self, _data):
        """Drops the frame."""

    async def drain(self):
        """Nothing to wait for."""


@when("the job's run ends")
def _run_ends(ctx):
    w, job = ctx["w"], ctx["job"]
    offer = {
        "job": job, "lease": "l" * 32, "device": "cpu", "spec": {"cpu": True}, "limits": {},
        "checkpoint": {"every": 300, "resume": False}, "input_sha256": "0" * 64, "input_bytes": 1,
    }  # fmt: skip

    async def go():
        w._heard = asyncio.get_running_loop().time()
        task = asyncio.ensure_future(w._run_offer(offer, _Writer()))
        w.tasks[job] = task
        await task

    asyncio.run(go())


@then("the job's folder is gone")
def _folder_gone(ctx):
    assert not ctx["folder"].exists(), sorted(p.name for p in ctx["folder"].iterdir())


@given("a worker started by hand whose status lists its live solver with its real start time")
def _hand_worker(ctx, started):
    if sys.platform == "win32":
        pytest.skip("POSIX processes and signals")
    config.ensure_home()
    worker_pid, solver = _orphan_sleep(), _orphan_sleep()
    for pid in (worker_pid, solver):
        started[pid] = _ps_start(pid)
    state = {
        "pid": worker_pid, "token": None, "updated": time.time(), "connected": True,
        "solver_pids": [solver], "solver_starts": {str(solver): started[solver]},
    }  # fmt: skip
    agent._write_json(agent.status_file(), state)  # no agent.pid: nobody ran `agent start`
    ctx["solver"], ctx["before"] = solver, agent.status_file().read_text()


@then("the solver is still running and the status file is unchanged")
def _hand_left(ctx):
    assert _alive(ctx["solver"]), "agent stop killed the solver of a worker it did not start"
    assert agent.status_file().read_text() == ctx["before"]


@then("the stop names the other pid as not stopped, with why")
def _stop_names(ctx):
    left = ctx["stopped"].get("solvers_left") or []
    assert [s["pid"] for s in left] == [ctx["other"]], ctx["stopped"]
    text = agent._stop_text(ctx["stopped"])
    assert f"solver pid {ctx['other']} was not stopped: " in text and "check it by hand" in text, text


@then("the solver with the real start time is gone and the other process is still running")
def _stop_result(ctx):
    end = time.time() + 5
    while _alive(ctx["real"]) and time.time() < end:
        time.sleep(0.05)
    assert not _alive(ctx["real"]), "the listed solver with its own start time was not stopped"
    assert _alive(ctx["other"]), "a process whose start time is not the recorded one was signalled"


# ---- 4.3 lock --hold ---------------------------------------------------------------------------------------


class _Flood(io.RawIOBase):
    """stdin that sends `total` bytes and then ends: read(-1) gives them all at once, as a real stream's
    read() does (the whole input in one bytes object), read(n) and read1(n) up to n at a time."""

    def __init__(self, total):
        self.left = total

    def readable(self):
        """A stream that can be read."""
        return True

    def read(self, n=-1):
        """Up to `n` zero bytes (all that are left for n < 0), as a real stream's read does."""
        n = self.left if n is None or n < 0 else min(n, self.left)
        self.left -= n
        return b"\0" * n

    read1 = read


@when(parsers.parse('"{who}" holds the lock "{name}" while {mib:d} MiB arrive on stdin'))
def _hold(farm, ctx, monkeypatch, who, name, mib):
    monkeypatch.setattr(sys, "stdin", type("Stdin", (), {"buffer": _Flood(mib * MIB)})())
    ctx["out"], ctx["peak"] = _peak(
        lambda: farm.call(client.lock, who, name, "test", 1, None, say=lambda _t: None)
    )


@then(
    parsers.parse("the hold ends when stdin closes, having held less than {mib:d} MiB of memory at its peak")
)
def _hold_ok(ctx, mib):
    assert ctx["out"] == 0, ctx["out"]
    assert ctx["peak"] < mib * MIB, f"peak {ctx['peak'] / MIB:.1f} MiB"


# ---- 4.4 per-device caps -----------------------------------------------------------------------------------


@given(parsers.parse("a farm whose coordinator allows {n:d} connections per device"))
def _conn_cap(farm, n):
    farm.coord_args = {**farm.coord_args, "max_connections": n}
    farm.restart_coordinator()


@given(parsers.parse("a farm whose coordinator allows {n:d} lock request per device"))
def _lock_cap(farm, n):
    farm.coord_args = {**farm.coord_args, "max_lock_requests": n}
    farm.restart_coordinator()


@when(parsers.parse('"{who}" keeps {n:d} connections open'))
def _keep_open(farm, ctx, who, n):
    async def go():
        conns = []
        for _ in range(n):
            conns.append(await client._connect(farm.clients[who], "127.0.0.1", farm.coord.port))
        await asyncio.sleep(0.3)  # the coordinator has taken each one (it waits for their first message)
        return conns

    ctx["conns"] = farm.run(go())


def _status(farm, who):
    """The status call's reply, or the ClientError it raised."""
    try:
        return farm.call(client.status, who)
    except client.ClientError as e:
        return e


@then(parsers.parse('a status request from "{who}" is refused with "{text}"'))
def _status_refused(farm, who, text):
    out = _status(farm, who)
    assert isinstance(out, client.ClientError) and text in str(out), out


@then(parsers.parse('a status request from "{who}" works'))
def _status_works(farm, who):
    out = _status(farm, who)
    assert isinstance(out, dict), out


@then(parsers.parse('a status request from "{who}" works once those connections close'))
def _status_after(farm, ctx, who):
    async def close():
        for _r, w in ctx["conns"]:
            w.close()

    farm.run(close())
    end = time.time() + 5
    out = _status(farm, who)
    while isinstance(out, client.ClientError) and time.time() < end:
        time.sleep(0.1)
        out = _status(farm, who)
    assert isinstance(out, dict), out


@when(parsers.parse('"{who}" holds the lock "{name}"'))
def _holds(farm, ctx, who, name):
    cmd = [sys.executable, "-c", "import time; time.sleep(3)"]

    async def go():
        fut = asyncio.ensure_future(
            client.lock(
                farm.clients[who], "127.0.0.1", farm.coord.port, name, "a", 1, cmd, say=lambda _t: None
            )
        )
        for _ in range(50):
            if any(r.get("holder") for r in farm.coord.locks.status([name])):
                break
            await asyncio.sleep(0.1)
        return fut

    ctx["holding"] = farm.run(go())
    ctx["lock"] = name


@then("that refusal names its cap and the policy.json setting that raises it")
def _lock_text(ctx):
    text = str(ctx["lock_refusal"])
    assert "cap 1" in text and "max_lock_requests" in text and "policy.json" in text, text


@then(parsers.parse('another lock request from "{who}" is refused with "{text}"'))
def _second_lock(farm, ctx, who, text):
    try:
        out = farm.call(
            client.lock, who, ctx["lock"], "b", 1, [sys.executable, "-c", "pass"], say=lambda _t: None
        )
    except client.ClientError as e:
        out = e
    assert isinstance(out, client.ClientError) and text in str(out), out
    ctx["lock_refusal"] = out


# ---- 5.1 the CPU queue's launcher --------------------------------------------------------------------------


def _launch(ctx, grant):
    """Runs a command that prints its arguments through the launcher, with EMFDTD_CPU_CORES_GRANTED=grant."""
    env = {k: v for k, v in os.environ.items() if k != "EMFDTD_CPU_CORES_GRANTED"}
    if grant is not None:
        env["EMFDTD_CPU_CORES_GRANTED"] = str(grant)
    show = [sys.executable, "-c", "import json, sys; print(json.dumps(sys.argv[1:]))"]
    argv = [
        sys.executable,
        "-I",
        "-c",
        worker.CPU_TURN_LAUNCHER,
        worker.CPU_TURN_MARKER,
        *show,
        "x",
        "--threads",
        "8",
    ]
    out = subprocess.run(argv, capture_output=True, text=True, env=env, check=True)
    ctx["argv"] = json.loads(out.stdout.strip().splitlines()[-1])


@when(parsers.parse("the launcher runs a command with --threads 8 inside a grant of {n:d} cores"))
def _granted(ctx, n):
    _launch(ctx, n)


@when("the launcher runs a command with --threads 8 and no grant")
def _ungranted(ctx):
    _launch(ctx, None)


@then(parsers.parse("the command gets --threads {n:d}"))
def _threads(ctx, n):
    assert ctx["argv"] == ["x", "--threads", str(n)], ctx["argv"]


# ---- 5.2 the worker's file pool ----------------------------------------------------------------------------


@when(parsers.parse("a worker is given {n:d} pieces of file work at once"))
def _file_work(ctx, n):
    w = _bare_worker(ctx["tmp"])
    state = {"now": 0, "most": 0}
    guard = threading.Lock()

    def work():
        """One piece of file work: 0.2 s, counting how many run at once."""
        with guard:
            state["now"] += 1
            state["most"] = max(state["most"], state["now"])
        time.sleep(0.2)
        with guard:
            state["now"] -= 1

    async def go():
        await asyncio.gather(*(w._in_thread(work) for _ in range(n)))

    asyncio.run(go())
    getattr(w, "close_pool", lambda: None)()  # (develop had no pool of its own to close)
    ctx["most"] = state["most"]


@then(parsers.parse("at most {n:d} of them ran at the same time"))
def _most(ctx, n):
    assert 1 <= ctx["most"] <= n, ctx["most"]


# ---- a resume's ending ------------------------------------------------------------------------------------


@when(parsers.parse('a resumed run ends with status {code:d} and the last line "{line}"'))
def _resume_end(ctx, code, line):
    ctx["refusal"] = worker.resume_refusal(code, ["resuming from the checkpoint at step 40", line])


@then(parsers.parse("the worker reads it as {verdict}"))
def _resume_verdict(ctx, verdict):
    assert (ctx["refusal"] is not None) == (verdict == "a refused checkpoint"), ctx["refusal"]


# ---- settings a job may not set ----------------------------------------------------------------------------


@when(parsers.parse('a job with the setting {key} "{value}" is validated'))
def _validate(ctx, key, value):
    try:
        ctx["out"] = jobs.validate(
            {"profile": "bluetooth", "sets": {key: value}}, None, policy.DEFAULT_LIMITS
        )
    except jobs.JobError as e:
        ctx["out"] = e


@then(parsers.parse('it is refused with "{text}"'))
def _job_refused(ctx, text):
    assert isinstance(ctx["out"], jobs.JobError) and text in str(ctx["out"]), ctx["out"]
