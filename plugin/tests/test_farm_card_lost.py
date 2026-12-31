"""Steps for features/farm_card_lost.feature: an eGPU lost while a run had it open (a power cut, a brownout,
the enclosure switched off, a card that stopped answering) is stood down until a person re-enables it, and its
job is paused at its checkpoint or, with none, requeued elsewhere (failed when nothing else fits). Every
solver here is the stub (tests/farm_stub): no card is opened, and the eGPU's uuid is the stub's synthetic
one."""

import asyncio
import time
from pathlib import Path

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from emfdtd_plugin.farm import client
from emfdtd_plugin.farm import worker as worker_mod
from emfdtd_plugin.farm.worker import Worker
from farm_stub.paths import STUB
from test_farm_card_guard import _egpu_row, _life, _records, _solves
from test_farm_card_guard import _g_mac as _guard_g_mac
from test_farm_card_guard import _g_mac_ceiling as _guard_g_mac_ceiling
from test_farm_card_guard import _t_failed as _guard_t_failed
from test_farm_card_guard import _t_farm_wait as _guard_t_farm_wait
from test_farm_card_guard import _t_not_stood_down as _guard_t_not_stood_down
from test_farm_card_guard import _t_once as _guard_t_once
from test_farm_card_guard import _t_paused_at as _guard_t_paused_at
from test_farm_card_guard import _t_resumed as _guard_t_resumed
from test_farm_card_guard import _t_stays_paused as _guard_t_stays_paused
from test_farm_card_guard import _w_reenable as _guard_w_reenable
from test_farm_card_guard import _w_resume as _guard_w_resume
from test_farm_tinygpu import EGPU, GPU_A, MAC_ALLOW, _mac_worker, _submit

scenarios("features/farm_card_lost.feature")

LOST = "lost or failed while a run had it open"  # the stand-down record's words (worker.LOST_WHY)
# about 4 s of steps; a progress line every 2 steps (the real solver's, printed once its engine steps)
STEPS = {"lines": 200, "sleep": 0.02, "progress_every": 2}
HOW = {  # the stub's end for each Examples row: its stderr lines and its exit status
    "exits with 1 after a TinyGPU helper error": (
        ["emfdtd: TinyGPU helper: STEP: the eGPU is not answering (a timeout)"], 1,
    ),
    "is killed by SIGKILL": ([], "kill"),
    "exits with 1 after the card has left the bus": (
        [
            "tinygpu_helper: guard_card_access: the card has left the bus (its vendor ID reads 0xffff after "
            "a STEP gave 0xffffffff): no further request is sent to it",
            "emfdtd: TinyGPU helper: guard_card_access: STEP not sent: the card has left the bus",
        ],
        1,
    ),
    "exits with 3 after config reads of all ones": (
        ["tinygpu_helper: pcie_link_pin: the card does not answer config reads (status reads 0xffff)"], 3,
    ),
}  # fmt: skip


def _job(farm, pin, how, at, checkpoints=True, opened=True, card_open=True, **extra):
    """Alice submits a job pinned to `pin` whose stub solve ends at step `at` as the HOW row says, with a
    checkpoint every 5 steps (or none), progress lines (or none) and the solver's card-open line (or none: a
    solver from before it, or a run that never opened the card)."""
    lines, code = HOW[how]
    stub = dict(
        STEPS, die_at=at, die_lines=lines, die_code=code, life_log=str(farm.tmp / "life.log"), **extra
    )
    if card_open:
        stub["card_open"] = True
    if checkpoints:
        stub["checkpoint_lines"] = 5
    if not opened:
        stub.pop("progress_every")
    _submit(farm, pin, **stub)


# --- steps shared with farm_card_guard.feature (pytest-bdd finds a step only in the module that defines it)
# ------------


@given('a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU')
def _g_mac(farm):
    """The eGPU's turn is emfdtd's own TinyGPU lock (device_locks "7467" none); GPU A needs none here."""
    _guard_g_mac(farm)


@given(
    parsers.parse(
        'a worker "mac" offering the eGPU with a ceiling of {m:f} minutes, with its own turn for the eGPU'
    )
)
def _g_mac_ceiling(farm, m):
    """An eGPU-only worker whose runs pause at a short ceiling."""
    _guard_g_mac_ceiling(farm, m)


@when('the eGPU is re-enabled as "agent configure --enable-device" does')
def _w_reenable(farm):
    """The person's re-enable drops the record (worker.enable_device)."""
    _guard_w_reenable(farm)


@when('"alice" resumes the job')
def _w_resume(farm):
    """emfdtd-farm resume JOB."""
    _guard_w_resume(farm)


@then(
    parsers.parse(
        'within {n:d} seconds the job is paused at step {step:d}, its reason naming "{a}" and "{b}"'
    )
)
def _t_paused_at(farm, n, step, a, b):
    """Paused (never failed or queued again) at that checkpoint step, its reason naming both texts."""
    _guard_t_paused_at(farm, n, step, a, b)


@then(parsers.parse('within {n:d} seconds the job fails without a retry, its reason naming "{a}" and "{b}"'))
def _t_failed(farm, n, a, b):
    """Failed after its one attempt (not queued again), its reason naming both texts."""
    _guard_t_failed(farm, n, a, b)


@then("the job's solver ran once")
def _t_once(farm):
    """One solve in the life log, and none starts in the next half second."""
    _guard_t_once(farm)


@then("a wait on the job with farm_wait.py ends with status 3")
def _t_farm_wait(farm):
    """farm_wait.wait on the coordinator's own audit log returns 3 (a pause) for the job."""
    _guard_t_farm_wait(farm)


@then(parsers.parse('the eGPU of "{worker}" is not stood down'))
def _t_not_stood_down(farm, worker):
    """The coordinator's row is ok with no stand-down, and the work folder has no record of it."""
    _guard_t_not_stood_down(farm, worker)


@then(parsers.parse("for {n:d} seconds the job stays paused and its solver is not started again"))
def _t_stays_paused(farm, n):
    """Re-enabling the device does not resume the job: it waits for its owner."""
    _guard_t_stays_paused(farm, n)


@then(parsers.parse("the job finishes within {n:d} seconds, resumed at step {step:d}"))
def _t_resumed(farm, n, step):
    """Done; its summary says it resumed at that step."""
    _guard_t_resumed(farm, n, step)


# --- submissions
# ------------------------------------------------------------------------------------------------


@when(
    parsers.parse(
        '"alice" submits an eGPU job with checkpoints whose solver {how} at step {n:d}, after the card opened'
    )
)
def _w_lost(farm, how, n):
    """A loss after the open: progress lines, checkpoints every 5 steps, then the stub's end at step n."""
    _job(farm, "mac:7467", how, n)


@when(
    parsers.parse(
        '"alice" submits an eGPU job without checkpoints whose solver {how} at step {n:d}, '
        "after the card opened"
    )
)
def _w_lost_no_ckpt(farm, how, n):
    """As above, with no checkpoint line (the job's folder holds none: the solver writes none)."""
    _job(farm, "mac:7467", how, n, checkpoints=False)


@when(
    parsers.parse(
        '"alice" submits an eGPU job with checkpoints whose solver {how} at step {n:d}, '
        "before any progress line"
    )
)
def _w_before_open(farm, how, n):
    """A failure whose run printed no line of a stepping engine: the card never opened, as far as the worker
    can tell (checkpoint lines are left out too: one would say it had)."""
    _job(farm, "mac:7467", how, n, checkpoints=False, opened=False, card_open=False)


@when(
    parsers.parse(
        '"alice" submits a GPU A job with checkpoints whose solver {how} at step {n:d}, after the card opened'
    )
)
def _w_vulkan(farm, how, n):
    """The same end on the Vulkan GPU A."""
    _job(farm, "mac:aaaa", how, n)  # the stub prints the card lines here too: a Vulkan GPU ignores them


@when(parsers.parse('"alice" submits an eGPU job with checkpoints that {ends} after the card opened'))
def _w_clean(farm, ends):
    """A clean end after progress lines: a short run that finishes (exit 0), or a long one that pauses at the
    worker's ceiling (exit 75)."""
    lines = 30 if ends == "finishes" else 200
    _submit(
        farm, "mac:7467", lines=lines, sleep=0.02, progress_every=2, checkpoint_lines=5, card_open=True,
        life_log=str(farm.tmp / "life.log"),
    )  # fmt: skip


@when(
    parsers.parse(
        '"alice" submits an eGPU job with checkpoints whose solver answers a SIGTERM with exit {code:d}, '
        "after the card opened"
    )
)
def _w_term_answer(farm, code):
    """A long run with progress lines whose answer to SIGTERM is exit `code`: 1 with the helper's error (a
    solver whose card has gone cannot write its checkpoint), or 143 (the solver's clean answer with its helper
    closed, docs/tinygpu.md)."""
    lines = ["emfdtd: TinyGPU helper: the eGPU is not answering"] if code != 143 else []
    _submit(
        farm, "mac:7467", lines=2000, sleep=0.02, progress_every=2, checkpoint_lines=5, term_exit=code,
        die_lines=lines, card_open=True, life_log=str(farm.tmp / "life.log"),
    )  # fmt: skip


@when(
    parsers.parse(
        '"alice" submits an eGPU job with progress lines whose card guard stops it at step {n:d} and whose '
        "solver then takes {s:d} seconds to exit"
    )
)
def _w_guard_slow(farm, n, s):
    """A card guard STOP (R2) at step n after progress lines, the solver waiting `s` seconds before its exit
    77 (a SIGTERM meanwhile ends it with a signal: the stub has no handler)."""
    _submit(
        farm, "mac:7467", lines=200, sleep=0.02, progress_every=2, checkpoint_lines=5, guard_at=n,
        guard_exit_wait=s, card_open=True, life_log=str(farm.tmp / "life.log"),
    )  # fmt: skip


@when(
    parsers.parse(
        '"alice" submits an eGPU job whose solver says the card is open, then {how} before any progress line'
    )
)
def _w_open_then_lost(farm, how):
    """The solver's card-open line, then the end at step 0 (its engine's setup: no progress or checkpoint
    line), with no checkpoint: a loss after the open by the line alone."""
    _job(farm, "mac:7467", how, 0, checkpoints=False, opened=False)


@then("the worker's card-open and card-closed lines equal the solver's kCardOpenLine and kCardClosedLine")
def _t_card_lines_same():
    """worker.CARD_OPEN_LINE and CARD_CLOSED_LINE are the texts src/fdtd_tg/helper_process.hpp defines as
    kCardOpenLine and kCardClosedLine (one definition per language, pinned here, so a change on one side fails
    until the other follows)."""
    import re
    from pathlib import Path

    text = (Path(__file__).resolve().parents[2] / "src" / "fdtd_tg" / "helper_process.hpp").read_text()
    got = {n: re.search(n + r'\[\] = "([^"]*)";', text) for n in ("kCardOpenLine", "kCardClosedLine")}
    assert got["kCardOpenLine"] and got["kCardOpenLine"].group(1) == worker_mod.CARD_OPEN_LINE, got
    assert got["kCardClosedLine"] and got["kCardClosedLine"].group(1) == worker_mod.CARD_CLOSED_LINE, got


@when(
    parsers.parse(
        '"alice" submits an eGPU job with checkpoints whose solver from before the card lines {how} at step '
        "{n:d}"
    )
)
def _w_old_solver(farm, how, n):
    """A solver with no card lines: progress lines (the fallback's open), checkpoints, then the end."""
    _job(farm, "mac:7467", how, n, card_open=False)


@when('"alice" submits an eGPU job that finishes after the card opened, without the card-closed line')
def _w_finish_no_close(farm):
    """A short run with the card-open line that finishes (exit 0, results written) but never says closed."""
    _submit(
        farm, "mac:7467", lines=30, sleep=0.01, progress_every=2, card_open=True, no_close=True,
        life_log=str(farm.tmp / "life.log"),
    )  # fmt: skip


@when(
    '"alice" submits an eGPU job with checkpoints that pauses at its ceiling after the card opened, without '
    "the "
    "card-closed line"
)
def _w_pause_no_close(farm):
    """A long run with the card-open line that pauses at the worker's ceiling (exit 75) with no closed "
    "line."""
    _submit(
        farm, "mac:7467", lines=200, sleep=0.02, progress_every=2, checkpoint_lines=5, card_open=True,
        no_close=True, life_log=str(farm.tmp / "life.log"),
    )  # fmt: skip


@when(
    parsers.parse(
        '"alice" submits an eGPU job whose solver exits {code:d} right after the card-open line, {closed} '
        "the card-closed line"
    )
)
def _w_exit_after_open(farm, code, closed):
    """The card-open line, then (with or without) the closed line, then a refusal-like line and exit
    `code`."""
    after = {"code": code, "close": closed == "with", "line": f"emfdtd: stub refusal after the open ({code})"}
    _submit(
        farm, "mac:7467", lines=5, card_open=True, exit_after_open=after, life_log=str(farm.tmp / "life.log")
    )


@then(parsers.parse("the eGPU's verdict is {verdict}"))
def _t_verdict(farm, verdict):
    """ "not stood down": no stand-down record and the coordinator's row ok; "stood down as lost while open":
    the record names the loss."""
    if verdict == "not stood down":
        _guard_t_not_stood_down(farm, "mac")
        return
    assert verdict == "stood down as lost while open", verdict
    _t_stood_down_lost(farm, "mac")


@then(parsers.parse("the job finishes within {n:d} seconds, its results delivered"))
def _t_done_results(farm, n):
    """Done, with its S11 fetched."""
    info = farm.wait_state("alice", farm.jobs[0], ("done", "failed", "paused"), timeout=n)
    assert info["state"] == "done", info
    got = farm.call(client.fetch, "alice", farm.jobs[0], str(farm.tmp / "got-done"))
    assert "s11.s1p" in got, got


@then(parsers.parse('within {n:d} seconds the job is paused, its reason naming "{a}" and "{b}"'))
def _t_paused_any(farm, n, a, b):
    """Paused (any step), its reason naming both texts."""
    info = farm.wait_state("alice", farm.jobs[0], ("paused", "failed", "done"), timeout=n)
    assert info["state"] == "paused" and a in info["reason"] and b in info["reason"], info


@given(
    parsers.parse(
        'a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU and a '
        "grace of {s:d} seconds"
    )
)
def _g_mac_grace(farm, s):
    """The eGPU solve gets `s` seconds between SIGTERM and SIGKILL (checkpoint_wait_s)."""
    _mac_worker(farm, "mac", MAC_ALLOW, no_lock=True, device_locks={"7467": []}, checkpoint_wait_s=float(s))


@when(
    parsers.parse(
        '"alice" submits an eGPU job whose solver ignores SIGTERM, says the card is open {s:d} seconds in, '
        "then exits with 1"
    )
)
def _w_late_open(farm, s):
    """A run that ignores SIGTERM (a store run only sets a flag), prints the card-open line `s` seconds after
    its preamble, then fails at once (no progress or checkpoint line)."""
    lines, code = HOW["exits with 1 after a TinyGPU helper error"]
    _submit(
        farm, "mac:7467", lines=50, sleep=0.01, card_open=True, open_after=s, term_ignore=True, die_at=0,
        die_lines=lines, die_code=code, life_log=str(farm.tmp / "life.log"),
    )  # fmt: skip


@when("the job is running")
def _w_running(farm):
    """The job is running on its worker."""
    farm.wait_state("alice", farm.jobs[0], ("running",), timeout=15)
    time.sleep(0.5)


@then(
    "a worker judging a cut-short eGPU run with no card line seen and its output unread to the end stands "
    "the eGPU down for exit 1 but not for 75"
)
def _t_unknown_open(tmp_path):
    """_card_lost with state["opened"] None: with the output read to its end, not a loss (a failed open);
    with it cut short, the open is unknown, so exit 1 is a loss and 75 is not."""
    from test_farm_tinygpu import _record, _work

    work = _work(tmp_path, "unknown")
    _record(work, MAC_ALLOW)
    w = Worker({}, "", 0, STUB, work, MAC_ALLOW, no_lock=True, device_locks={"7467": []})
    state = {"opened": None, "opens": 0, "closes": 0, "guard": None}
    assert not w._card_lost(EGPU, 1, state, complete=True)
    assert w._card_lost(EGPU, 1, state, complete=False)
    assert w._card_lost(EGPU, -9, state, complete=False)
    assert not w._card_lost(EGPU, 75, state, complete=False)
    assert not w._card_lost(GPU_A, 1, state, complete=False)  # a Vulkan GPU never
    # a solver that names both card lines: with the reading cut short, 75 and 143 need the closed line too
    w.solver_card_lines = frozenset({"open", "closed"})
    assert w._card_lost(EGPU, 75, state, complete=False) and w._card_lost(EGPU, 143, state, complete=False)
    closed = dict(state, closes=1)
    assert not w._card_lost(EGPU, 75, closed, complete=False) and not w._card_lost(EGPU, 143, closed, False)
    assert w._card_lost(EGPU, 1, closed, complete=False)
    assert not w._card_lost(EGPU, 1, state, complete=True)  # never seen open, read to the end: a failed open


@when('"alice" submits a long eGPU job that says the card is open')
def _w_long_open(farm):
    """About 3 s of steps with the card lines (it finishes cleanly)."""
    _submit(farm, "mac:7467", lines=150, sleep=0.02, card_open=True, life_log=str(farm.tmp / "life.log"))


def _journal(farm, name="mac"):
    """The work folder's open journal ({} when there is none)."""
    import json

    path = farm.workers[name].work_root / worker_mod.CARDS_OPEN_FILE
    return json.loads(path.read_text()) if path.exists() else {}


@then(parsers.parse("within {n:d} seconds the open journal names the eGPU for the job"))
def _t_journal_names(farm, n):
    """cards_open.json has the eGPU's entry for the job, with its solver's pid."""
    end = time.time() + n
    while time.time() < end:
        entry = _journal(farm).get(EGPU) or {}
        if entry.get("job") == farm.jobs[0] and isinstance(entry.get("pid"), int):
            return
        time.sleep(0.05)
    raise AssertionError(_journal(farm))


@then("the open journal is empty")
def _t_journal_empty(farm):
    """cards_open.json has no entry."""
    assert not _journal(farm), _journal(farm)


@given(
    parsers.parse(
        'an open journal in the work folder of "{name}" left while job "{job}" had the eGPU open, its solver '
        "{state}"
    )
)
def _g_journal_left(farm, name, job, state):
    """The worker's folder (before its worker starts) with a cards_open.json entry for the eGPU: the solver's
    pid is this test process (still running) or one that cannot exist (gone)."""
    import json
    import os

    from test_farm_tinygpu import _work

    work = _work(farm.tmp, name)
    if state == "still running":
        pid = os.getpid()
        start = worker_mod.procs.start_time(pid)
    else:
        pid, start = 999999, "Thu Jan  1 00:00:00 1970"
    entry = {"job": job, "pid": pid, "start": start, "since": time.time()}
    (work / worker_mod.CARDS_OPEN_FILE).write_text(json.dumps({EGPU: entry}))


@then(parsers.parse('the coordinator shows the eGPU of "{worker}" stood down naming "{a}" and "{b}"'))
def _t_journal_start(farm, worker, a, b):
    """The coordinator's row of the eGPU (from the started worker's hello and heartbeats): not ok, stood down
    with both texts in its reason; GPU A stays ok."""
    end, row = time.time() + 5, None
    while time.time() < end:
        row = _egpu_row(farm, worker)
        why = row.get("stood_down") or ""
        if row.get("ok") is False and a in why and b in why:
            st = farm.call(client.status, "alice")
            gpu_a = next(d for d in st["devices"] if d["worker"] == worker and d["uuid"] == GPU_A)
            assert gpu_a.get("ok") is not False, gpu_a
            return
        time.sleep(0.05)
    raise AssertionError(row)


@when(
    parsers.parse(
        '"alice" submits an eGPU job whose solver ignores SIGTERM, says the card is open {s:d} seconds in, '
        "then pauses with the card-closed line"
    )
)
def _w_late_open_pause(farm, s):
    """As the late-open run above, ending with the card-closed line and exit 75 (a clean end), all printed
    after the session dropped."""
    _submit(
        farm, "mac:7467", lines=50, sleep=0.01, card_open=True, open_after=s, term_ignore=True, die_at=0,
        die_code=75, die_lines=["emfdtd tinygpu: card closed"], life_log=str(farm.tmp / "life.log"),
    )  # fmt: skip


@then(
    "a worker whose eGPU has a device_locks command sends it not ok in its hello and refuses it, saying why"
)
def _t_wrapped(tmp_path):
    """device_locks with a command for the eGPU: kept out of hellos (not ok), and _tinygpu_wrapped is true;
    GPU A, with no command of its own, stays ok."""
    from test_farm_tinygpu import _record, _work

    work = _work(tmp_path, "wrapped")
    _record(work, MAC_ALLOW)
    w = Worker(
        {}, "", 0, STUB, work, MAC_ALLOW, no_lock=True, device_locks={"7467": ["sh", "/x/egpu_lock.sh"]}
    )

    async def hello():
        """The hello's devices after the build probe."""
        await w.probe_build()
        return w.hello(w.recorded_devices())

    rows = {d["uuid"]: d for d in asyncio.run(hello())["devices"]}
    assert rows[EGPU].get("ok") is False and rows[GPU_A].get("ok") is not False, rows
    assert w._tinygpu_wrapped(EGPU) and "device-lock" in worker_mod.TINYGPU_WRAPPED_WHY


@then(parsers.parse("for {n:d} seconds the work folder has no stand-down record of the eGPU"))
def _t_no_record(farm, n):
    """stood_down.json never stands the eGPU down for `n` seconds."""
    end = time.time() + n
    while time.time() < end:
        assert not (_records(farm).get(EGPU) or {}).get("stood_down"), _records(farm)
        time.sleep(0.1)


@then(
    parsers.parse('for {n:d} seconds the work folder\'s stand-down record names "{text}" and not "{other}"')
)
def _t_record_stays(farm, n, text, other):
    """stood_down.json keeps the eGPU stood down with `text` in its reason, never `other`, for `n` seconds."""
    end = time.time() + n
    while time.time() < end:
        entry = _records(farm).get(EGPU) or {}
        assert entry.get("stood_down") and text in entry["reason"] and other not in entry["reason"], entry
        time.sleep(0.1)


@then("while the resumed run goes on, the job's checkpoint carries no lost mark")
def _t_mark_cleared(farm):
    """Once the resumed run has written a checkpoint past its start, the job's checkpoint.json has no "lost"
    mark: an owner's resume clears it (so a later lost report of that run is not read as this loss)."""
    import json

    side = farm.workers["mac"].work_root / "jobs" / farm.jobs[0] / "checkpoint.json"
    end = time.time() + 10
    while time.time() < end:
        try:
            data = json.loads(side.read_text())
        except (OSError, ValueError):
            data = {}
        if data.get("step", 0) > 20:
            assert "lost" not in data, data
            return
        time.sleep(0.02)
    raise AssertionError("the resumed run wrote no checkpoint past step 20")


@then("the job keeps the lost card on its avoid list across a coordinator restart")
def _t_avoid_restored(sched_ctx):
    """The scheduler's saved jobs, restored by a new scheduler (a coordinator restart), keep the avoid
    list."""
    from emfdtd_plugin.farm.scheduler import Scheduler

    c = sched_ctx
    s2 = Scheduler()
    s2.restore(c["s"].snapshot(), c["now"] + 10)
    assert s2.jobs[c["job"].id].avoid == [f"{c['name']}:{EGPU}"], s2.jobs[c["job"].id].avoid


@when("the job is running with the card open")
def _w_running_open(farm):
    """Running, its run log past a progress line (the worker's progress messages carry only a sample)."""
    farm.wait_state("alice", farm.jobs[0], ("running",), timeout=15)
    log = farm.workers["mac"].work_root / "jobs" / farm.jobs[0] / "run.log"
    end = time.time() + 10
    while time.time() < end:
        if log.exists() and "progress:" in log.read_text():
            return
        time.sleep(0.05)
    raise AssertionError((farm.job_info("alice", farm.jobs[0]), log))


# --- lost reports
# -----------------------------------------------------------------------------------------------


@given(parsers.parse('the reports of "{name}" after a card loss never reach the coordinator'))
def _g_drop_reports(farm, name):
    """The worker's "paused" and "fail" messages are dropped, as a session that dropped at that moment would
    lose them; everything else (heartbeats) goes."""
    w = farm.workers[name]
    real = w._send

    async def drop_report(writer, message):
        """Sends everything but a run's end report."""
        if isinstance(message, dict) and message.get("type") in ("paused", "fail"):
            return
        await real(writer, message)

    w._send = drop_report


@when(parsers.parse('the work folder\'s stand-down record names "{text}" within {n:d} seconds'))
def _w_record_appears(farm, text, n):
    """Waits for stood_down.json to stand the eGPU down with `text` in its reason."""
    end = time.time() + n
    while time.time() < end:
        entry = _records(farm).get(EGPU) or {}
        if entry.get("stood_down") and text in entry.get("reason", ""):
            return
        time.sleep(0.05)
    raise AssertionError(_records(farm))


@when(parsers.parse('the agent of "{name}" is restarted on the same work folder'))
def _w_restart(farm, name):
    """The worker process ends and a new one starts on the same folder, as `agent stop` and `agent start`
    do."""
    farm.kill_worker(name)
    _mac_worker(farm, name, MAC_ALLOW, no_lock=True, device_locks={"7467": []})


@when(parsers.parse('the session of "{name}" drops and it reconnects'))
def _w_session_drops(farm, name):
    """The worker's connection to the coordinator closes; the same worker reconnects by itself."""
    w = farm.workers[name]
    w.connected.clear()

    async def drop():
        """Closes the session's connection."""
        w._ctl_writer.close()

    farm.run(drop())
    end = time.time() + 15
    while time.time() < end and not w.connected.is_set():
        time.sleep(0.05)
    assert w.connected.is_set(), "the worker did not reconnect"


# --- outcomes
# ---------------------------------------------------------------------------------------------------


@then(parsers.parse('the job\'s reason names "{text}"'))
def _t_reason_names(farm, text):
    """The job's reason has `text`."""
    info = farm.job_info("alice", farm.jobs[0])
    assert text in info["reason"], info


@then(
    parsers.parse(
        'the coordinator shows the eGPU of "{worker}" stood down as lost while open, '
        "saying how to re-enable it"
    )
)
def _t_stood_down_lost(farm, worker):
    """The coordinator's row: not ok, its stand-down naming the loss, the enclosure and the re-enable."""
    end, row = time.time() + 5, None
    while time.time() < end:
        row = _egpu_row(farm, worker)
        why = row.get("stood_down") or ""
        if row.get("ok") is False and LOST in why and "enclosure" in why and "--enable-device " + EGPU in why:
            return
        time.sleep(0.05)
    raise AssertionError(row)


@then(parsers.parse('the work folder\'s stand-down record names "{text}"'))
def _t_record(farm, text):
    """stood_down.json: the eGPU stood down, the reason naming `text` and that a solver fault does it too."""
    entry = _records(farm).get(EGPU) or {}
    assert entry.get("stood_down") and text in entry["reason"], entry
    assert "fail closed" in entry["reason"], entry


@then(parsers.parse('within {n:d} seconds the work folder\'s stand-down record names "{text}"'))
def _t_record_within(farm, n, text):
    """As the step above, waiting up to `n` seconds."""
    _w_record_appears(farm, text, n)


@then(parsers.parse('for {n:d} seconds the eGPU of "{worker}" stays out of the farm'))
def _t_stays_out(farm, n, worker):
    """The coordinator's row stays not ok through several heartbeats."""
    end = time.time() + n
    while time.time() < end:
        row = _egpu_row(farm, worker)
        assert row.get("ok") is False and row.get("stood_down"), row
        time.sleep(0.1)


@then(parsers.parse('the eGPU of "{worker}" is offered again within {n:d} seconds'))
def _t_back(farm, worker, n):
    """After the re-enable, the coordinator's row is ok with no stand-down."""
    end, row = time.time() + n, None
    while time.time() < end:
        row = _egpu_row(farm, worker)
        if row.get("ok") is not False and not row.get("stood_down"):
            return
        time.sleep(0.05)
    raise AssertionError(row)


@then(
    "a worker started again on the same folder sends the eGPU not ok, stood down as lost, in its hello and "
    "its first heartbeat"
)
def _t_restart_keeps(farm):
    """A new Worker on the folder (as an agent restart makes) reads the record and sends the eGPU not ok in
    its hello and as stood down by the loss in its first heartbeat; GPU A stays ok."""
    w0 = farm.workers["mac"]
    w = Worker({}, "", 0, STUB, w0.work_root, MAC_ALLOW, no_lock=True, device_locks={"7467": []})

    async def connect():
        """What run_forever and _session do before the hello, then the hello and the first heartbeat."""
        await w.probe_build()
        w._reload_stand_downs()
        return w.hello(w.recorded_devices()), w._heartbeat_message()

    hello, beat = asyncio.run(connect())
    rows = {d["uuid"]: d for d in hello["devices"]}
    assert rows[EGPU].get("ok") is False and rows[GPU_A].get("ok") is not False, hello
    row = next(d for d in beat["devices"] if d["uuid"] == EGPU)
    assert row["ok"] is False and LOST in row.get("stood_down", ""), beat


@then(parsers.parse('GPU A of "{worker}" is ok and nothing is stood down'))
def _t_vulkan_ok(farm, worker):
    """GPU A's row is ok with no stand-down, and the work folder has no stand-down record."""
    time.sleep(0.7)  # past two heartbeats
    st = farm.call(client.status, "alice")
    row = next(d for d in st["devices"] if d["worker"] == worker and d["uuid"] == GPU_A)
    assert row.get("ok") is not False and not row.get("stood_down"), row
    assert not _records(farm), _records(farm)


@then(parsers.parse("within {n:d} seconds the job has {state}"))
def _t_state(farm, n, state):
    """ "finished", or "paused at its ceiling" (paused, its reason naming the ceiling)."""
    info = farm.wait_state("alice", farm.jobs[0], ("done", "failed", "paused"), timeout=n)
    if state == "finished":
        assert info["state"] == "done", info
    else:
        assert info["state"] == "paused" and "ceiling" in info["reason"], info


@then(parsers.parse("for {n:d} seconds the job is not running and its solver is not started again"))
def _t_not_again(farm, n):
    """The job is never offered to the stood-down eGPU: no second solve, and never running."""
    end = time.time() + n
    while time.time() < end:
        info = farm.job_info("alice", farm.jobs[0])
        assert info["state"] != "running" and _solves(farm) == 1, (info, _life(farm))
        time.sleep(0.1)


# --- the scheduler alone
# -----------------------------------------------------------------------------------------------


@pytest.fixture
def sched_ctx():
    """The direct scheduler scenario's state."""
    return {}


def _devices():
    """The worker's eGPU (faster, so a job goes there first) and GPU A."""
    egpu = {"uuid": EGPU, "name": "NVIDIA AD106 (TinyGPU)", "driver": "tinygrad", "mcells_per_s": 3000.0,
            "ok": True, "backend": "tinygpu"}  # fmt: skip
    gpu_a = {"uuid": GPU_A, "name": "Stub GPU A", "driver": "Stub 1.0", "mcells_per_s": 1000.0, "ok": True}
    return [egpu, gpu_a]


def _sched_on_egpu(sched_ctx, name, pin):
    """A scheduler with one worker offering the eGPU and GPU A, and a job (no checkpoint) running on the
    eGPU."""
    from emfdtd_plugin.farm.scheduler import Scheduler

    s, now = Scheduler(), 1000.0
    s.worker_hello(name, _devices(), now, features=["checkpoint"])
    spec = {"pin": pin} if pin else {}
    job = s.submit("client:alice", spec, "0" * 64, 10, "t", now)
    s.input_received(job.id)
    offers = s.next_offers(now)
    assert len(offers) == 1 and offers[0][0] is job and job.device == EGPU, (offers, job.device)
    sched_ctx.update(s=s, job=job, lease=job.lease, now=now, name=name)


@given(
    parsers.parse(
        'a scheduler whose job without a checkpoint runs on the eGPU of worker "{name}", which also has GPU A'
    )
)
def _g_sched(sched_ctx, name):
    """An unpinned job, placed on the faster eGPU."""
    _sched_on_egpu(sched_ctx, name, None)


@given(
    parsers.parse(
        "a scheduler whose job without a checkpoint, pinned to the eGPU, runs on the eGPU of worker "
        '"{name}", which also has GPU A'
    )
)
def _g_sched_pinned(sched_ctx, name):
    """A job pinned to that worker's eGPU."""
    _sched_on_egpu(sched_ctx, name, f"{name}:7467")


@when("the worker reports that the job lost its eGPU, with a retry")
def _w_sched_lost(sched_ctx):
    """The worker's failure of the run, with a retry and the card-lost mark (it stood the eGPU down)."""
    c = sched_ctx
    reason = (
        "eGPU lost while open (exit 1); stood down (...); emfdtd: TinyGPU helper: the eGPU is not answering"
    )
    assert c["s"].fail(c["job"].id, c["lease"], reason, c["now"], retry=True, card_lost=True)


@then(parsers.parse('the scheduler has the job queued with its reason naming "{text}"'))
def _t_sched_queued(sched_ctx, text):
    """Queued again (not failed), its reason naming `text`."""
    job = sched_ctx["job"]
    assert job.state == "queued" and text in job.reason, (job.state, job.reason)


@then(parsers.parse('its next offer is for GPU A of "{name}"'))
def _t_next_offer(sched_ctx, name):
    """The next offer of the job goes to GPU A, not the eGPU."""
    c = sched_ctx
    offers = c["s"].next_offers(c["now"] + 1)
    assert len(offers) == 1 and offers[0][0] is c["job"], offers
    assert (c["job"].worker, c["job"].device) == (name, GPU_A), (c["job"].worker, c["job"].device)
    c["lease"] = c["job"].lease


@then("a second job is not offered to the eGPU before the worker's next heartbeat")
def _t_second_job(sched_ctx):
    """The scheduler marked the lost card not ok itself (in case the worker's heartbeat saying so was lost): a
    second job, with GPU A busy with the first, gets no offer for the eGPU."""
    c = sched_ctx
    s = c["s"]
    other = s.submit("client:alice", {}, "1" * 64, 10, "t2", c["now"] + 1)
    s.input_received(other.id)
    offers = s.next_offers(c["now"] + 1.5)
    assert not offers and other.state == "queued", (offers, other.device)
    s.cancel(other.id, "client:alice", c["now"] + 1.6)


@then(
    "a job folder whose checkpoint carries a lost card's mark keeps it when the worker records a later "
    "checkpoint"
)
def _t_mark_kept(tmp_path):
    """_write_sidecar after _mark_lost: the new step is recorded, and the mark stays (a hello lists it)."""
    import json

    work, job = tmp_path / "job", "c" * 32
    work.mkdir()
    Worker._write_sidecar(work, job, 10, EGPU)
    Worker._mark_lost(work, job, "eGPU lost (exit 1); stood down, ...")
    Worker._write_sidecar(work, job, 15, EGPU)
    data = json.loads((work / "checkpoint.json").read_text())
    assert data["step"] == 15 and "eGPU lost" in data.get("lost", ""), data


@then("when the eGPU is ok again and GPU A is busy, the job is not offered to the eGPU")
def _t_not_back(sched_ctx):
    """Its run on GPU A is given back (the turn never came) while the eGPU is ok again (a person re-enabled
    it) and GPU A is busy with another job: the lost card is never this job's again."""
    c = sched_ctx
    s, job = c["s"], c["job"]
    assert s.unoffer(job.id, c["lease"])
    s.heartbeat(c["name"], [dict(d, ok=True) for d in _devices()], c["now"] + 2)
    s.workers[c["name"]]["devices"][GPU_A]["busy"] = "f" * 32
    offers = s.next_offers(c["now"] + 3)
    assert not offers and job.state == "queued", (offers, job.state, job.device)


@then(parsers.parse('the scheduler has the job failed without a retry, its reason naming "{text}"'))
def _t_sched_failed(sched_ctx, text):
    """Failed after its one attempt, its reason naming `text`."""
    job = sched_ctx["job"]
    assert job.state == "failed" and job.attempts == 1 and text in job.reason, (job.state, job.reason)


@then(
    parsers.parse(
        'a loss with a long helper line, paused at step {step:d} on a worker named "{name}", keeps '
        '"{enable}" and "{resume}" in its reason'
    )
)
def _t_long_reason(step, name, enable, resume, tmp_path):
    """The worker's reason for a loss whose last line is long, through the scheduler's pause head, still holds
    the re-enable command and the resume command within the coordinator's 300 characters."""
    from emfdtd_plugin.farm.scheduler import Scheduler

    device = enable.split()[-1]
    w = Worker(None, "127.0.0.1", 1, STUB, tmp_path / "work", ["x"], no_lock=True)
    last = ["emfdtd: TinyGPU helper: " + "a very long helper error " * 20]
    v = w._lost_verdict(-9, last, "a" * 32, device)

    class Job:
        """What the reason needs of a job: its id."""

        id = "b" * 32

    reason = Scheduler._lost_reason(Job, name, step, v["job"][:300])
    assert len(reason) <= 300 and enable in reason and "signal 9" in reason, reason
    assert f"{resume} {Job.id}" in reason and f"step {step}" in reason, reason
    assert worker_mod.LOST_WHY in v["why"], v


# --- round 3 of the review: the card-lines capability, the journal's unsaved stand-downs, a corrupt journal


def _build_info(card_lines):
    """The stub's --build-info text for a solver at this checkout's HEAD with exits 65,73,75,77, and the given
    card_lines= words (None: no such line, a solver from before it)."""
    import subprocess

    head = subprocess.run(
        ["git", "rev-parse", "--short=12", "HEAD"], capture_output=True, text=True, cwd=str(Path(STUB).parent)
    ).stdout.strip()
    text = f"rev={head or 'unknown'} dirty=0\nexits=65,73,75,77"
    return text + (f"\ncard_lines={card_lines}" if card_lines else "")


def _worker_with_build_info(farm, card_lines):
    """The worker "mac" (GPU A and the eGPU, its own turn) whose stub solver says `card_lines` on --build-info
    (the stub reads ./stub-build-info in the worker's folder, written before the worker starts)."""
    from test_farm_tinygpu import _work

    work = _work(farm.tmp, "mac")
    (work / "stub-build-info").write_text(_build_info(card_lines))
    _mac_worker(farm, "mac", MAC_ALLOW, no_lock=True, device_locks={"7467": []})


@given('a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose solver names card_lines=open')
def _g_half_lines(farm):
    """A solver naming only the open line (card_lines=open)."""
    _worker_with_build_info(farm, "open")


@given('a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose solver names no card lines')
def _g_no_lines(farm):
    """A solver from before the card lines (no card_lines= line)."""
    _worker_with_build_info(farm, None)


@then("the worker's hello and heartbeats send the eGPU not ok and the Apple GPU ok")
def _t_egpu_out(farm):
    """The coordinator keeps the eGPU not ok and GPU A ok, through a few heartbeats."""
    time.sleep(1.0)  # past three heartbeats (0.3 s apart)
    st = farm.call(client.status, "alice")
    rows = {d["uuid"]: d for d in st["devices"] if d["worker"] == "mac"}
    assert rows[EGPU].get("ok") is False and rows[GPU_A].get("ok") is True, rows


def _fake_running(pid=4242):
    """A stand-in for procs.Running with a pid (what _journal_open reads)."""
    import types

    return types.SimpleNamespace(proc=types.SimpleNamespace(pid=pid))


def _direct(tmp_path, name):
    """A Worker (never connected) on a fresh folder with the eGPU and GPU A recorded."""
    from test_farm_tinygpu import _record, _work

    work = _work(tmp_path, name)
    _record(work, MAC_ALLOW)
    return Worker({}, "", 0, STUB, work, MAC_ALLOW, no_lock=True, device_locks={"7467": []}), work


@then(
    "a worker whose stand-down write fails keeps the eGPU's journal entry at its start and drops it once the "
    "stand-down is written"
)
def _t_unsaved_keeps_journal(tmp_path, monkeypatch):
    """_stand_down_journaled with update_stand_downs failing keeps the stand-down in memory (_unsaved_downs)
    and the journal's entry; a later flush writes the record and drops the entry."""
    import json

    w, work = _direct(tmp_path, "unsaved")
    w._journal_open(EGPU, "a" * 32, _fake_running())
    real = worker_mod.update_stand_downs

    def failing(*args, **kw):
        """A full disk."""
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(worker_mod, "update_stand_downs", failing)
    w._stand_down_journaled()
    journal = json.loads((work / worker_mod.CARDS_OPEN_FILE).read_text())
    assert EGPU in w._unsaved_downs and EGPU in journal, (w._unsaved_downs, journal)
    w._journal_close(EGPU, "a" * 32)  # a judged end while the stand-down is still unsaved keeps the entry
    assert EGPU in json.loads((work / worker_mod.CARDS_OPEN_FILE).read_text())
    monkeypatch.setattr(worker_mod, "update_stand_downs", real)
    w._flush_unsaved_downs()
    assert EGPU not in w._unsaved_downs, w._unsaved_downs
    assert json.loads((work / worker_mod.CARDS_OPEN_FILE).read_text()) == {}


CORRUPT = '{"746710de28030000": {"job": "aaaa'  # a journal cut short in the middle of a write


@given(parsers.parse('an open journal in the work folder of "{name}" that cannot be read'))
def _g_corrupt_journal(farm, name):
    """cards_open.json cut short (before the worker starts)."""
    from test_farm_tinygpu import _work

    (_work(farm.tmp, name) / worker_mod.CARDS_OPEN_FILE).write_text(CORRUPT)


@then(
    parsers.parse('the corrupt journal of "{name}" was moved aside unchanged and the block marker is there')
)
def _t_corrupt_moved(farm, name):
    """A cards_open.json.corrupt-* file holds the corrupt text as it was; the marker (cards_open.blocked) says
    why."""
    work = farm.workers[name].work_root
    moved = list(work.glob(worker_mod.CARDS_OPEN_FILE + ".corrupt-*"))
    assert len(moved) == 1 and moved[0].read_text() == CORRUPT, moved
    assert "cannot be read" in (work / worker_mod.JOURNAL_BLOCK_FILE).read_text()


@then(
    "a worker with a corrupt open journal and a corrupt devices.json keeps the eGPU uuid out, and a new open "
    "moves the journal aside instead of overwriting it"
)
def _t_corrupt_no_devices(tmp_path):
    """With devices.json unreadable the eGPU is kept out by its uuid's prefix (GPU A is not); a card-open
    write then moves the corrupt journal aside (kept as it was) and writes its own entry in a new one; a
    person's re-enable removes the block."""
    import json

    w, work = _direct(tmp_path, "nodevices")
    (work / "devices.json").write_text("{not json")
    (work / worker_mod.CARDS_OPEN_FILE).write_text(CORRUPT)
    w._stand_down_journaled()
    assert w._stood_down(EGPU) and not w._stood_down(GPU_A)
    assert "cannot be read" in w._stand_down_reason(EGPU)
    (work / worker_mod.CARDS_OPEN_FILE).write_text(CORRUPT)  # a second corrupt journal, then a card opens
    w._journal_open(EGPU, "b" * 32, _fake_running())
    moved = sorted(work.glob(worker_mod.CARDS_OPEN_FILE + ".corrupt-*"))
    assert len(moved) == 2 and all(m.read_text() == CORRUPT for m in moved), moved
    assert json.loads((work / worker_mod.CARDS_OPEN_FILE).read_text())[EGPU]["job"] == "b" * 32
    assert worker_mod.enable_device(work, EGPU)
    assert not (work / worker_mod.JOURNAL_BLOCK_FILE).exists()
    w._journal_blocked = None  # the in-memory note (set only when the marker could not be written)
    assert not w._stood_down(EGPU)


# --- the 2026-12-31 review: a failed close, two engines, the journal's edges ------------------------------

# What the helper says on stderr when bus_master_off_at_exit cannot turn bus mastering off at the close of a
# card that has left the bus (tinygpu_helper/overrides.py bus_master_off_at_close and bm_off_at_exit_close,
# then quiesce.finalize_devices), before it exits 71 and emfdtd prints no card-closed line
CLOSE_FAILED_LINES = [
    "tinygpu_helper: bus_master_off_at_exit: bus mastering and the flush registers left as they are at "
    "close: PCI_COMMAND reads 0xffff (the card has left the bus)",
    "tinygpu_helper: bus_master_off_at_exit: FAILED at close: bus mastering NOT confirmed off (PCI_COMMAND "
    "reads 0xffff: the card has left the bus)",
    "tinygpu_helper: the card's close failed (bus_master_off_at_exit: bus mastering NOT confirmed off at "
    "close): the card may not have been given back",
]


@when(
    '"alice" submits an eGPU job that finishes after the card opened, its helper\'s close failing with bus '
    "mastering not confirmed off"
)
def _w_finish_close_failed(farm):
    """A short run with the card-open line that finishes (exit 0, results written), its one engine's close
    saying the helper's failed close instead of the card-closed line."""
    _submit(
        farm, "mac:7467", lines=30, sleep=0.01, progress_every=2, card_open=True, closes=[False],
        close_fail_lines=CLOSE_FAILED_LINES, life_log=str(farm.tmp / "life.log"),
    )  # fmt: skip


@when(parsers.parse('"alice" submits an eGPU job with two engines that finishes, {closes}'))
def _w_two_engines(farm, closes):
    """A far-field run's two engines (the stub's "engines": each opens the card), each closing as the row
    says."""
    flags = {
        "each engine saying the card is closed": [True, True],
        "the second engine not saying the card is closed": [True, False],
    }[closes]
    _submit(
        farm, "mac:7467", lines=30, sleep=0.01, progress_every=2, card_open=True, engines=2, closes=flags,
        close_fail_lines=CLOSE_FAILED_LINES, life_log=str(farm.tmp / "life.log"),
    )  # fmt: skip


@then(
    "a worker judging two card-open lines and one card-closed line stands the eGPU down for exit 0, and not "
    "with two closed lines"
)
def _t_counted(tmp_path, monkeypatch):
    """_watch_card counts each card line of a solver that names both; _card_lost compares the counts; the
    journal is written at the first open only."""
    w, _work = _direct(tmp_path, "counted")
    w.solver_card_lines = frozenset({"open", "closed"})
    journaled = []
    monkeypatch.setattr(w, "_journal_open", lambda device, job, running: journaled.append(job))
    state = {"opened": None, "opens": 0, "closes": 0, "guard": None}
    for line in (worker_mod.CARD_OPEN_LINE, worker_mod.CARD_CLOSED_LINE, worker_mod.CARD_OPEN_LINE):
        w._watch_card(state, line, "j" * 32, EGPU, _fake_running())
    assert (state["opens"], state["closes"], journaled) == (2, 1, ["j" * 32]), (state, journaled)
    assert w._card_lost(EGPU, 0, state) and w._card_lost(EGPU, 75, state)
    w._watch_card(state, worker_mod.CARD_CLOSED_LINE, "j" * 32, EGPU, _fake_running())
    assert not w._card_lost(EGPU, 0, state) and not w._card_lost(EGPU, 75, state)
    assert w._card_lost(EGPU, 1, state)  # a failed exit after the open is lost, closed lines or not


@then(
    "a worker judging the helper's R7 close marker stands the eGPU down for exit 0 with each card-closed "
    "line and with no card-open line, with R7's advice, and leaves a card guard STOP to its own path"
)
def _t_close_marker_lost(tmp_path):
    """_watch_guard keeps the marker in state["close"]; _card_lost is then true for a clean exit with every
    closed line, and with no open line at all; _lost_verdict gives R7's words and GUARD_CLOSE_HOW; a STOP
    marker (state["guard"]) still wins (_card_lost false: the guard's own stand-down)."""
    w, _work = _direct(tmp_path, "close-marker")
    w.solver_card_lines = frozenset({"open", "closed"})
    marker = f"emfdtd card-guard: rule=R{worker_mod.GUARD_CLOSE_RULE} close=1"
    closed = {"opened": "line", "opens": 1, "closes": 1, "guard": None, "close": None}
    w._watch_guard(closed, marker, "j" * 32, EGPU, None, None)
    assert closed["close"] == marker and closed["guard"] is None, closed
    assert w._card_lost(EGPU, 0, closed)
    never_open = {"opened": None, "opens": 0, "closes": 0, "guard": None, "close": marker}
    assert w._card_lost(EGPU, 0, never_open, complete=True)
    v = w._lost_verdict(0, [], "j" * 32, EGPU, close=marker)
    assert v["how"] == worker_mod.GUARD_CLOSE_HOW and marker in v["why"] and "R7" in v["why"], v
    assert "switch the enclosure OFF" in v["job"] and "--enable-device " + EGPU in v["job"], v
    assert not w._card_lost(EGPU, 0, {**closed, "guard": "emfdtd card-guard: rule=R2 degc_x10=900"})


# The journals of the Examples rows: one nested deeper than any parser's recursion limit, one whose entry is
# a string, not the {"job", "pid", ...} object _journal_open writes
JOURNALS = {
    "is nested 100000 levels deep": "[" * 100000 + "]" * 100000,
    "has an entry that is not an object": '{"746710de28030000": "aaaa"}',
}


@then(parsers.parse('a worker whose open journal {is_} keeps the eGPU out naming "{why}"'))
def _t_journal_unusable(tmp_path, is_, why):
    """At the worker's start the journal is moved aside unchanged, the block marker written, the eGPU kept
    out (GPU A not) with `why` in its reason."""
    w, work = _direct(tmp_path, "unusable")
    text = JOURNALS[is_]
    (work / worker_mod.CARDS_OPEN_FILE).write_text(text)
    w._stand_down_journaled()
    assert w._stood_down(EGPU) and not w._stood_down(GPU_A)
    assert why in w._stand_down_reason(EGPU), w._stand_down_reason(EGPU)
    moved = sorted(work.glob(worker_mod.CARDS_OPEN_FILE + ".corrupt-*"))
    assert len(moved) == 1 and moved[0].read_text() == text
    assert (work / worker_mod.JOURNAL_BLOCK_FILE).exists()


def _marker_write_fails(monkeypatch):
    """worker.write_record raises OSError for the block marker only (a full disk, a read-only folder)."""
    real = worker_mod.write_record

    def write_record(path, data):
        """The marker's write fails; any other record is written as usual."""
        if Path(path).name == worker_mod.JOURNAL_BLOCK_FILE:
            raise OSError(28, "No space left on device")
        return real(path, data)

    monkeypatch.setattr(worker_mod, "write_record", write_record)


@then(
    "a worker with a corrupt open journal whose block marker cannot be written fails to start, the journal "
    "put back unchanged"
)
def _t_marker_fails_at_start(tmp_path, monkeypatch):
    """_stand_down_journaled raises JournalBlockUnrecorded (the worker's start stops: an in-memory block alone
    would be gone at the next start); the journal is back where it was, unchanged, so the next start sees it
    again; no moved copy and no marker are left."""
    w, work = _direct(tmp_path, "nomarker")
    journal = work / worker_mod.CARDS_OPEN_FILE
    journal.write_text(CORRUPT)
    _marker_write_fails(monkeypatch)
    with pytest.raises(worker_mod.JournalBlockUnrecorded, match="No space left"):
        w._stand_down_journaled()
    assert journal.read_text() == CORRUPT
    assert not list(work.glob(worker_mod.CARDS_OPEN_FILE + ".corrupt-*"))
    assert not (work / worker_mod.JOURNAL_BLOCK_FILE).exists()
    assert w._stood_down(EGPU)  # kept out in memory too, for as long as this worker would live


@then(
    "a worker that meets a corrupt open journal at a card-open line while its block marker cannot be written "
    "keeps every eGPU out and the journal unchanged, without raising"
)
def _t_marker_fails_mid_run(tmp_path, monkeypatch):
    """_journal_open (a run's card-open line) must not stop reading the solver's output: it returns, the eGPU
    kept out in memory, the corrupt journal left in place unchanged (not overwritten with the run's entry)."""
    w, work = _direct(tmp_path, "midrun")
    journal = work / worker_mod.CARDS_OPEN_FILE
    journal.write_text(CORRUPT)
    _marker_write_fails(monkeypatch)
    w._journal_open(EGPU, "b" * 32, _fake_running())
    assert journal.read_text() == CORRUPT
    assert w._stood_down(EGPU) and not w._stood_down(GPU_A)
