"""Steps for features/farm_failed_run_log.feature: a failed or unusual run's output kept in the worker's work
folder (failed-runs/<job>.log). Every solver is the stub; the eGPU's uuid is the stub's synthetic one."""

import argparse
import json
import os
import stat
import time

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from conftest import spec
from emfdtd_plugin.farm import agent, cli
from emfdtd_plugin.farm import worker as worker_mod
from emfdtd_plugin.farm.worker import FAILED_RUNS_DIR, OutputTail, Worker
from farm_stub.paths import STUB
from test_farm_tinygpu import GPU_A, MAC_ALLOW, _mac_worker, _submit

scenarios("features/farm_failed_run_log.feature")

GSP_LINE = "tinygpu_helper: GSP: Timeout waiting for RPC response (function 0x1a); the card has left the bus"
JOB = "0123456789abcdef0123456789abcdef"  # a job id as the scheduler makes them (32 hex digits)
BASE = {"solver": STUB, "devices": ["stub gpu a"], "turn": {"mode": "none", "lock_command": []}}


@pytest.fixture
def fl():
    """The scenario's state: the worker, the job, the file's text."""
    return {}


def _failed_dir(work):
    """The worker's failed-run folder."""
    return work / FAILED_RUNS_DIR


# --- end to end ------------------------------------------------------------------------------------------


@given('a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU')
def _g_mac(farm):
    """The eGPU's turn is emfdtd's own TinyGPU lock (device_locks "7467" none); GPU A needs none here."""
    _mac_worker(farm, "mac", MAC_ALLOW, no_lock=True, device_locks={"7467": []})


@when(
    '"alice" submits an eGPU job whose solver prints 40 KB of notes and a GSP timeout before the card will '
    "not open"
)
def _w_open_fail(farm, fl):
    """The stub prints 40 KB of note lines, the GSP line, then tinygrad's "No interface for NV:0" and exits 1
    (once): the reason's last words are the helper's, the GSP line is about 40 KB before them."""
    fl["job"] = _submit(
        farm, "mac:7467", open_fail_once=str(farm.tmp / "opened-once"), open_fail_noise_kb=40,
        open_fail_cause=GSP_LINE,
    )  # fmt: skip


@then("within 15 seconds the job has gone back to the queue with a reason naming its failed-run file")
def _t_requeued(farm, fl):
    """A failed open sends the job back to the queue (the eGPU waits 15 minutes). The worker's reason is in
    the coordinator's audit log ("job_failed", its first audit.REASON_CHARS characters: the job's own reason
    now says why it waits): it names the file, and not the GSP line, which is not among its last words."""
    audit_log = farm.tmp / "farm" / "audit.log"
    end, reasons = time.time() + 15, []
    while time.time() < end:
        lines = audit_log.read_text().splitlines() if audit_log.exists() else []
        reasons = [
            e["reason"]
            for e in map(json.loads, lines)
            if e["action"] == "job_failed" and e["job"] == fl["job"]
        ]
        if reasons:
            break
        time.sleep(0.1)
    assert reasons, reasons
    info = farm.job_info("alice", fl["job"])
    assert info and info["state"] == "queued", info
    reason = reasons[0]
    assert f"[full output: {FAILED_RUNS_DIR}/{fl['job']}.log on the worker]" in reason, reason
    assert reason.startswith("the eGPU would not open (TinyGPU: "), reason
    assert "Timeout waiting for RPC" not in reason, reason


@then("the worker's failed-run file of the job holds the GSP timeout and the solver's last line")
def _t_file(farm, fl):
    """The file holds the whole output: the GSP line, the last line, and a header with the exit status."""
    path = _failed_dir(farm.workers["mac"].work_root) / f"{fl['job']}.log"
    text = path.read_text()
    assert GSP_LINE in text
    assert text.rstrip().endswith("No interface for NV:0 is available is available (2 sub-exceptions)")
    assert f"job {fl['job']} on 746710de28030000: exit 1 (exit 1)" in text.splitlines()[0], text[:300]
    fl["path"] = path


@then("the failed-run file is readable by the worker's user only and lies outside the job's folder")
def _t_private(farm, fl):
    """Mode 0600 (it may name the card), under the work folder but not under jobs/ (where results come
    from)."""
    path = fl["path"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600, oct(path.stat().st_mode)
    work = farm.workers["mac"].work_root
    assert work in path.parents and (work / "jobs") not in path.parents


@then("the worker's status names the failed-run file")
def _t_status(farm, fl):
    """The worker's last error (agent status) carries the pointer too."""
    assert f"{FAILED_RUNS_DIR}/{fl['job']}.log" in (farm.workers["mac"]._state.get("last_error") or "")


@when('"alice" submits a plain job')
def _w_plain(farm):
    """A short job with default settings."""
    farm.who = "alice"
    farm.submit("alice", spec())


@then("the job finishes within 20 seconds on any device")
def _t_done(farm):
    """It finishes."""
    info = farm.wait_state("alice", farm.jobs[-1], ("done", "failed"), timeout=20)
    assert info["state"] == "done", info


@then(parsers.parse('the worker "{name}" has no failed-run files'))
def _t_none(farm, name):
    """A clean run keeps nothing."""
    folder = _failed_dir(farm.workers[name].work_root)
    assert not folder.exists() or not list(folder.iterdir())


# --- the file itself ---------------------------------------------------------------------------------------


def _worker(tmp_path, **kw):
    """A worker on its own folder (no coordinator: only the file is written)."""
    return Worker({}, "", 0, STUB, tmp_path / "work-fl", ["aaaa"], no_lock=True, **kw)


def _fail(w, job, lines, code):
    """A run of `job` that printed `lines` and ended with `code`, kept as _solve keeps it."""
    out = OutputTail(w.failed_log_bytes)
    for line in lines:
        out.add(line)
    return w._keep_failed_run(job, GPU_A, code, f"exit {code}", out)


@given(parsers.parse("a worker whose failed-run files keep the last {kb:d} KB of output"))
def _g_small(fl, tmp_path, kb):
    """failed_log_bytes set low."""
    fl["w"] = _worker(tmp_path, failed_log_bytes=kb * 1024)


@given(parsers.parse("a worker whose failed-run files are at most {n:d}"))
def _g_few(fl, tmp_path, n):
    """failed_log_keep set low."""
    fl["w"] = _worker(tmp_path, failed_log_keep=n)
    fl["keep"] = n


@given("a file of another kind in the failed-run folder")
def _g_other(fl):
    """A file whose name is not a job id: never counted or removed."""
    folder = _failed_dir(fl["w"].work_root)
    folder.mkdir(parents=True)
    (folder / "notes.txt").write_text("a person's notes\n")


@when(parsers.parse("a run of a job fails after printing {n:d} numbered lines"))
def _w_long(fl, n):
    """Lines "line 00001" ... "line N", exit 1."""
    fl["note"] = _fail(fl["w"], JOB, [f"line {i:05d}" for i in range(1, n + 1)], 1)


@when(parsers.parse('a second run of the job fails after printing the line "{text}"'))
def _w_second(fl, text):
    """One line, exit 3."""
    _fail(fl["w"], JOB, [text], 3)


@then("the job's failed-run file holds two runs, each with its exit status")
def _t_two(fl):
    """Two headers, appended in order."""
    text = (_failed_dir(fl["w"].work_root) / f"{JOB}.log").read_text()
    heads = [x for x in text.splitlines() if x.startswith("=====")]
    assert len(heads) == 2 and "(exit 1)" in heads[0] and "(exit 3)" in heads[1], heads
    fl["parts"] = text.split("=====")
    assert fl["note"] == f" [full output: {FAILED_RUNS_DIR}/{JOB}.log on the worker]"


@then("the first run's part holds its last line but not its first, and at most 4 KB of its output")
def _t_first(fl):
    """The tail, whole lines, within the cap; a line says how much was left out."""
    first = fl["text1"] = "=====".join(fl["parts"][1:3])
    body = first.split("\n", 1)[1]
    assert "line 02000" in body and "line 00001" not in body, body[:200]
    kept = "".join(x + "\n" for x in body.splitlines() if x.startswith("line "))
    assert len(kept.encode()) <= 4 * 1024, len(kept)
    assert "earlier lines not kept" in body


@then('the second run\'s part holds "second failure"')
def _t_second(fl):
    """The second run's text is after its own header."""
    assert "second failure" in fl["parts"][-1]


@when(parsers.parse("runs of {n:d} different jobs fail one after the other"))
def _w_many(fl, n):
    """Jobs 0..n-1; each older file is given an older modification time (the order they were written in)."""
    fl["jobs"] = [f"{i:032x}" for i in range(1, n + 1)]
    folder = _failed_dir(fl["w"].work_root)
    base = time.time() - 1000
    for i, job in enumerate(fl["jobs"]):
        _fail(fl["w"], job, [f"failure of job {i}"], 1)
        path = folder / f"{job}.log"
        if path.exists():
            os.utime(str(path), (base + i, base + i))


@then(parsers.parse("only the failed-run files of the newest {n:d} jobs remain"))
def _t_newest(fl, n):
    """The oldest files went."""
    names = {p.name for p in _failed_dir(fl["w"].work_root).iterdir() if p.name.endswith(".log")}
    assert names == {f"{j}.log" for j in fl["jobs"][-n:]}, names


@then("the file of another kind is still there")
def _t_other_kept(fl):
    """notes.txt is not a failed-run file."""
    assert (_failed_dir(fl["w"].work_root) / "notes.txt").read_text() == "a person's notes\n"


@then("an agent configuration without the failed-run settings keeps 256 KB of output in at most 50 files")
def _t_defaults(tmp_path):
    """Absent keys: left out of the validated configuration, and the worker's defaults apply."""
    cfg = agent.validate(BASE)
    assert "failed_log_kb" not in cfg and "failed_log_keep" not in cfg
    assert cli._failed_log_args(argparse.Namespace(**cfg)) == {}
    w = _worker(tmp_path)
    assert w.failed_log_bytes == 256 * 1024 == worker_mod.FAILED_LOG_BYTES
    assert w.failed_log_keep == 50 == worker_mod.FAILED_LOG_KEEP


@then(
    "an agent configuration with failed_log_kb 64 and failed_log_keep 10 is accepted and reaches the worker"
)
def _t_set(tmp_path):
    """Saved in agent.json (the test's own farm folder), read back as `worker --from-agent` reads it."""
    agent.save({**BASE, "failed_log_kb": 64, "failed_log_keep": 10})
    assert json.loads(agent.config_file().read_text())["failed_log_kb"] == 64
    ns = cli._args_from_agent(argparse.Namespace())
    args = cli._failed_log_args(ns)
    assert args == {"failed_log_bytes": 64 * 1024, "failed_log_keep": 10}, args
    w = _worker(tmp_path, **args)
    assert (w.failed_log_bytes, w.failed_log_keep) == (64 * 1024, 10)


@then('an agent configuration with failed_log_kb 0, or failed_log_keep "many", is refused')
def _t_refused():
    """Out of range, or not a whole number."""
    for bad in ({"failed_log_kb": 0}, {"failed_log_keep": "many"}, {"failed_log_kb": True}):
        with pytest.raises(agent.AgentError):
            agent.validate({**BASE, **bad})
