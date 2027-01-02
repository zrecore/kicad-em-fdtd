"""Steps for features/farm_card_guard.feature: the farm worker's side of the eGPU card guard (exit 77 and its
marker line, docs/tinygpu.md "Card guard"). Every solver here is the stub (tests/farm_stub): no card is
opened, and the eGPU's uuid is the stub's synthetic one."""

import asyncio
import importlib.util
import json
import re
import threading
import time
from pathlib import Path

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from emfdtd_plugin.farm import client, config, pki
from emfdtd_plugin.farm import worker as worker_mod
from emfdtd_plugin.farm.worker import Worker
from farm_stub.paths import STUB
from test_farm_job_overlap import EGPU as DIRECT_EGPU
from test_farm_job_overlap import _direct_worker, _offer, _run, _spin
from test_farm_tinygpu import EGPU, GPU_A, MAC_ALLOW, _mac_worker, _submit

scenarios("features/farm_card_guard.feature")

REPO = Path(__file__).resolve().parents[2]
OLD_EXITS = "rev=0123456789ab dirty=0\nexits=65,73,75"  # a solver from before the card guard (no 77)
LONG = {"lines": 200, "sleep": 0.02, "checkpoint_lines": 5}  # about 4 s of steps, a checkpoint every 5
MARKERS = {  # the stub's marker line for each Examples row ("" prints none)
    "no marker line": "",
    "a marker with no rule number": "emfdtd card-guard: rule=R degc_x10=881",
    "the STOP marker for R2": "emfdtd card-guard: rule=R2 degc_x10=881",
}


def _life(farm):
    """The stub's life log as [(word, pid)], oldest first ([] before the first solve)."""
    path = farm.tmp / "life.log"
    if not path.exists():
        return []
    return [(ln.split()[0], int(ln.split()[1])) for ln in path.read_text().splitlines() if ln.strip()]


def _solves(farm):
    """How many solves of the stub have started."""
    return sum(1 for w, _ in _life(farm) if w == "start")


def _egpu_job(farm, **stub):
    """Alice submits a job pinned to the eGPU of "mac", whose stub solves log their lives."""
    _submit(farm, "mac:7467", life_log=str(farm.tmp / "life.log"), **stub)


def _egpu_row(farm, worker="mac"):
    """The coordinator's row of the eGPU of `worker`."""
    st = farm.call(client.status, "alice")
    return next(d for d in st["devices"] if d["worker"] == worker and d["uuid"] == EGPU)


def _records(farm):
    """The work folder's stand-down records of "mac" (stood_down.json)."""
    return worker_mod.read_stand_downs(farm.workers["mac"].work_root / worker_mod.STAND_DOWN_FILE)


# --- workers
# ----------------------------------------------------------------------------------------------------


@given('a worker "mac" offering the stub Vulkan GPU A and the eGPU, with its own turn for the eGPU')
def _g_mac(farm):
    """The eGPU's turn is emfdtd's own TinyGPU lock (device_locks "7467" none); GPU A needs none here."""
    _mac_worker(farm, "mac", MAC_ALLOW, no_lock=True, device_locks={"7467": []})


@given(
    parsers.parse(
        'a worker "mac" offering the eGPU with a ceiling of {m:f} minutes, with its own turn for the eGPU'
    )
)
def _g_mac_ceiling(farm, m):
    """An eGPU-only worker whose runs pause at a short ceiling."""
    _mac_worker(farm, "mac", ["7467"], no_lock=True, device_locks={"7467": []}, caps={"max_minutes": m})


@given('a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose solver names exits 65,73,75')
def _g_mac_old_exits(farm):
    """The stub's --build-info says a build from before the card guard (the stub reads ./stub-build-info in
    the worker's work folder, written before the worker starts)."""
    work = farm.tmp / "work-mac"
    work.mkdir(parents=True, exist_ok=True)
    (work / "stub-build-info").write_text(OLD_EXITS)
    _mac_worker(farm, "mac", MAC_ALLOW, no_lock=True, device_locks={"7467": []})


@given("a worker offering the eGPU whose solver names exits 65,73,75, and stand-ins for its slow parts")
def _g_direct_old_exits(tmp_path, monkeypatch, direct):
    """The overlap scenarios' worker (never connects; its input, settings and solve stood in) whose solver's
    build said exits 65,73,75 when it was probed."""
    w = _direct_worker(tmp_path, monkeypatch, direct)
    w.solver_exits = worker_mod.solver_rev.parse_exits(OLD_EXITS)


@pytest.fixture
def direct():
    """One event loop for the direct scenario; what is still pending at the end is cancelled."""
    loop = asyncio.new_event_loop()
    d = {"loop": loop}
    yield d
    pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
    for t in pending:
        t.cancel()
    if pending:
        loop.run_until_complete(asyncio.wait(pending, timeout=5))
    loop.close()


# --- submissions
# ------------------------------------------------------------------------------------------------


@when(parsers.parse('"alice" submits an eGPU job whose card guard stops it with R{rule:d} at step {n:d}'))
def _w_stop(farm, rule, n):
    """A STOP at line n: the stub writes its checkpoint, prints the marker and exits 77."""
    _egpu_job(farm, guard_at=n, guard_rule=rule, **LONG)


@when(
    parsers.parse(
        '"alice" submits an eGPU job whose card guard stops it with R{rule:d} at step {n:d} and whose solver '
        "then takes {s:d} seconds to exit"
    )
)
def _w_stop_slow_exit(farm, rule, n, s):
    """As above, with `s` seconds between the marker line and the exit."""
    _egpu_job(farm, guard_at=n, guard_rule=rule, guard_exit_wait=s, **LONG)


@when(
    parsers.parse(
        '"alice" submits an eGPU job whose card guard warns with R2 at step {n:d} and which then finishes'
    )
)
def _w_warn(farm, n):
    """A warning line at step n; the run goes on and finishes (exit 0)."""
    _egpu_job(farm, lines=30, sleep=0.01, guard_warn_at=n)


@when(
    parsers.re(
        r'"alice" submits an eGPU job (?P<ck>with|without) checkpoints that finishes after the card opened, '
        r"its TinyGPU helper's close printing the close marker for close (?P<code>\d+) (?P<times>\d+) times, "
        r"(?P<closed>with no card-closed line|and then the card-closed line all the same)$"
    )
)
def _w_close_marker(farm, ck, code, times, closed):
    """A run that finishes (results written, exit 0; with checkpoints, one every 5 of its 30 steps) after the
    card-open line, whose helper's close prints the R7 close marker and its line for people `times` times, as
    tinygpu_helper/power_page.py close_alarm prints them during the close; then no card-closed line (the
    helper exited 71: the real order since the review's D1) or, which should no longer happen, the line all
    the same."""
    marker = f"emfdtd card-guard: rule=R{worker_mod.GUARD_CLOSE_RULE} close={int(code)}"
    _egpu_job(
        farm, lines=30, sleep=0.01, checkpoint_lines=5 if ck == "with" else 0, card_open=True,
        close_marker=marker, close_markers=int(times), no_close=closed.startswith("with no"),
    )  # fmt: skip


@when(
    '"alice" submits a two-engine eGPU job with checkpoints whose first engine\'s TinyGPU helper close '
    "prints the close marker for close 1, with no card-closed line"
)
def _w_two_engine_marker(farm):
    """A far-field run (two engines, apps/emfdtd/main.cpp) whose first engine's helper prints the R7 marker at
    its close and exits 71 (no card-closed line); the stub then refuses the second engine's open and exits 1,
    as the real solver does since the second review's finding 2."""
    marker = f"emfdtd card-guard: rule=R{worker_mod.GUARD_CLOSE_RULE} close=1"
    _egpu_job(
        farm, lines=30, sleep=0.01, checkpoint_lines=5, card_open=True, engines=2, closes=[False, True],
        close_marker=marker,
    )  # fmt: skip


@then(parsers.parse('the job\'s reason names "{text}"'))
def _t_reason_names(farm, text):
    """The job's reason has `text`."""
    info = farm.job_info("alice", farm.jobs[0])
    assert text in info["reason"], info


@then("the worker's GUARD_CLOSE_RULE equals the helper's power_page.CLOSE_RULE")
def _t_close_rule_pinned():
    """The helper's CLOSE_RULE, read from its source (the plugin cannot import the helper: one definition per
    side, pinned here, so a change on one side fails this)."""
    text = (REPO / "src" / "fdtd_tg" / "py" / "tinygpu_helper" / "power_page.py").read_text()
    m = re.search(r"^CLOSE_RULE = (\d+)$", text, re.MULTILINE)
    assert m and int(m.group(1)) == worker_mod.GUARD_CLOSE_RULE, m


@then("the helper's power_page.CLOSE_SEVERITY lists its close codes in rising number order")
def _t_severity_order():
    """CLOSE_SEVERITY's names, read from the helper's source with each name's value: strictly rising, so the
    worker's highest close number is the helper's most serious part."""
    text = (REPO / "src" / "fdtd_tg" / "py" / "tinygpu_helper" / "power_page.py").read_text()
    m = re.search(r"^CLOSE_SEVERITY = \(([^)]*)\)$", text, re.MULTILINE)
    assert m, "no CLOSE_SEVERITY line"
    names = [n.strip() for n in m.group(1).split(",") if n.strip()]
    values = []
    for name in names:
        v = re.search(rf"^{name} = (\d+)", text, re.MULTILINE)
        assert v, name
        values.append(int(v.group(1)))
    assert len(values) >= 2 and values == sorted(set(values)), (names, values)


@then("a worker fed close markers 1, 3, 2 keeps close 3")
def _t_keeps_worst(tmp_path):
    """_watch_guard keeps the highest close number of the markers it sees."""
    w = Worker.__new__(Worker)
    state = {"guard": None, "close": None}
    for code in (1, 3, 2):
        line = f"emfdtd card-guard: rule=R{worker_mod.GUARD_CLOSE_RULE} close={code}"
        w._watch_guard(state, line, "j" * 32, EGPU, None, None)
    assert state["close"].endswith("close=3"), state


@then(
    "a worker fed a well-formed close marker for close 3 longer than 500 characters, then close 1, keeps "
    "close 3"
)
def _t_long_marker(tmp_path):
    """A marker with many integer fields after close=3 (well formed, over 500 characters: the stored copy is
    cut there and would not parse), then a close=1 marker: no error, close 3 kept by its number."""
    w = Worker.__new__(Worker)
    state = {"guard": None, "close": None, "close_code": None}
    rule = worker_mod.GUARD_CLOSE_RULE
    long_line = f"emfdtd card-guard: rule=R{rule} close=3" + "".join(f" f{i}=1" for i in range(120))
    assert len(long_line) > 500 and worker_mod._is_close_marker(long_line)
    w._watch_guard(state, long_line, "j" * 32, EGPU, None, None)
    w._watch_guard(state, f"emfdtd card-guard: rule=R{rule} close=1", "j" * 32, EGPU, None, None)
    assert state["close_code"] == 3 and state["close"] == long_line[:500], state


@then(parsers.re(r'the line "(?P<line>[^"]+)" (?P<verdict>is|is not) the TinyGPU helper\'s close marker'))
def _t_close_marker_form(line, verdict):
    """worker._is_close_marker on the line."""
    assert worker_mod._is_close_marker(line) is (verdict == "is"), line


@when(parsers.parse('"alice" submits an eGPU job that stops at step {n:d} with exit {code:d} and {marker}'))
def _w_malformed(farm, n, code, marker):
    """A stop whose report is not exactly the card guard's: exit `code` with the marker of the Examples row;
    a stop with exit 0 also wrote its results (s11.s1p), which must not be delivered."""
    _egpu_job(
        farm, guard_at=n, guard_code=code, guard_marker=MARKERS[marker], guard_results=code == 0, **LONG
    )


@when(
    parsers.parse(
        '"alice" submits an eGPU job whose first checkpoint cannot be written and that stops at step {n:d} '
        "with exit {code:d} and {marker}"
    )
)
def _w_no_checkpoint(farm, n, code, marker):
    """No periodic checkpoints, and the STOP's own checkpoint fails (a full disk): nothing to pause at."""
    _egpu_job(
        farm, lines=200, sleep=0.02, guard_at=n, guard_code=code, guard_marker=MARKERS[marker],
        guard_ckpt_fails=True,
    )  # fmt: skip


@when('"alice" submits an eGPU job whose card guard refuses it with R0 before the card opens')
def _w_r0(farm):
    """The stub refuses before the card is opened: R0, before_open=1, exit 77, no checkpoint."""
    _egpu_job(farm, guard_before_open=0, **LONG)


@when('"alice" submits a two-run eGPU job whose card guard refuses its resume with R0 before the card opens')
def _w_r0_resume(farm):
    """About 3 s of steps: a pause at the ceiling first, then the resume is refused before the card opens."""
    _egpu_job(farm, lines=60, sleep=0.05, checkpoint_lines=5, guard_before_open=0, guard_on_resume=True)


@when("the job pauses at its ceiling")
def _w_ceiling(farm):
    """Waits for the pause at the ceiling and keeps its step."""
    info = farm.wait_state("alice", farm.jobs[0], ("paused",))
    assert info["checkpoint_step"], info
    farm.ceiling_step = info["checkpoint_step"]


@when('"alice" resumes the job')
def _w_resume(farm):
    """emfdtd-farm resume JOB."""
    farm.call(client.resume, "alice", farm.jobs[0])


@when(parsers.parse('"alice" submits a job pinned to the eGPU of "{worker}"'))
def _w_pinned(farm, worker):
    """A plain job pinned to that eGPU."""
    _egpu_job(farm, lines=10)


@when('the eGPU is re-enabled as "agent configure --enable-device" does')
def _w_reenable(farm):
    """The person's re-enable drops the record (worker.enable_device)."""
    assert worker_mod.enable_device(farm.workers["mac"].work_root, EGPU)


@when("the eGPU is offered a job")
def _w_offer_direct(direct):
    """A job offered for the eGPU, as an older coordinator that ignores ok false would offer it."""
    d = direct
    _run(d, lambda: d["w"]._start_offer(_offer(d["job"], "1" * 32, DIRECT_EGPU), None))
    d["t1"] = d["w"].tasks[d["job"]]
    _spin(d, d["t1"].done, "the run ended")


# --- outcomes
# ---------------------------------------------------------------------------------------------------


@then(
    parsers.parse(
        'within {n:d} seconds the job is paused at step {step:d}, its reason naming "{a}" and "{b}"'
    )
)
def _t_paused_at(farm, n, step, a, b):
    """Paused (never failed or queued again) at that checkpoint step, its reason naming both texts."""
    info = farm.wait_state("alice", farm.jobs[0], ("paused", "failed", "done", "queued"), timeout=n)
    if info["state"] == "queued":  # still waiting for its first offer
        info = farm.wait_state("alice", farm.jobs[0], ("paused", "failed", "done"), timeout=n)
    assert info["state"] == "paused" and info["checkpoint_step"] == step, info
    assert a in info["reason"] and b in info["reason"], info


@then(
    parsers.parse(
        'within {n:d} seconds the job is paused at its ceiling\'s step, its reason naming "{a}" and "{b}"'
    )
)
def _t_paused_at_ceiling(farm, n, a, b):
    """The refused resume left the job paused at the step its ceiling pause wrote."""
    time.sleep(0.5)  # the resume is queued, offered and refused
    info = farm.wait_state("alice", farm.jobs[0], ("paused", "failed", "done"), timeout=n)
    assert info["state"] == "paused" and info["checkpoint_step"] == farm.ceiling_step, info
    assert a in info["reason"] and b in info["reason"], info


@then(parsers.parse('within {n:d} seconds the job fails without a retry, its reason naming "{a}" and "{b}"'))
def _t_failed(farm, n, a, b):
    """Failed after its one attempt (not queued again), its reason naming both texts."""
    info = farm.wait_state("alice", farm.jobs[0], ("failed", "done", "paused"), timeout=n)
    assert info["state"] == "failed" and info.get("attempts") == 1, info
    assert a in info["reason"] and b in info["reason"] and "gave up" not in info["reason"], info


@then(
    parsers.parse(
        'the coordinator shows the eGPU of "{worker}" stood down by the card guard, '
        "saying how to re-enable it"
    )
)
def _t_stood_down(farm, worker):
    """The coordinator's row: not ok, and the stand-down's reason names the card guard and the re-enable."""
    end, row = time.time() + 5, None
    while time.time() < end:
        row = _egpu_row(farm, worker)
        why = row.get("stood_down") or ""
        if row.get("ok") is False and "card guard" in why and "--enable-device " + EGPU in why:
            return
        time.sleep(0.05)
    raise AssertionError(row)


@then("the work folder's stand-down record names the card guard and rule R2")
def _t_record_r2(farm):
    """stood_down.json: the eGPU stood down, the reason naming the card guard and R2."""
    entry = _records(farm).get(EGPU) or {}
    assert entry.get("stood_down") and "card guard" in entry["reason"] and "R2" in entry["reason"], entry


@then(parsers.parse('the work folder\'s stand-down record names "{text}"'))
def _t_record_names(farm, text):
    """stood_down.json: the eGPU stood down, the reason naming `text`."""
    entry = _records(farm).get(EGPU) or {}
    assert entry.get("stood_down") and text in entry["reason"], entry


@then("the job's solver ran once")
def _t_once(farm):
    """One solve in the life log, and none starts in the next half second."""
    time.sleep(0.5)
    assert _solves(farm) == 1, _life(farm)


def _farm_wait():
    """scripts/farm_wait.py as a module (it runs without the plugin installed)."""
    spec = importlib.util.spec_from_file_location("farm_wait", str(REPO / "scripts" / "farm_wait.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@then("a wait on the job with farm_wait.py ends with status 3")
def _t_farm_wait(farm):
    """farm_wait.wait on the coordinator's own audit log returns 3 (a pause) for the job."""
    import io

    mod = _farm_wait()
    result = {}
    log = config.home() / "audit.log"
    t = threading.Thread(
        target=lambda: result.setdefault("rc", mod.wait(farm.jobs[0], str(log), 0.05, io.StringIO()))
    )
    t.daemon = True
    t.start()
    t.join(10)
    assert result.get("rc") == 3, (result, log.read_text())


@then("the queue text shows the job paused by the card guard")
def _t_queue_text(farm, monkeypatch, capsys):
    """`emfdtd-farm queue` prints the job's row with its state and the card guard's reason."""
    from emfdtd_plugin.farm import cli

    st = farm.call(client.status, "alice")
    monkeypatch.setattr(cli, "_connection", lambda: ("127.0.0.1", farm.coord.port))
    monkeypatch.setattr(cli, "_run", lambda coro: (coro.close(), st)[1])
    pki.save_identity("client", farm.clients["alice"])
    config.set_enabled("client", True)
    cli.main(["queue"])
    out = capsys.readouterr().out
    # the job's own row starts with its id (the eGPU's stand-down line names the job's failed-run file too)
    line = next(ln for ln in out.splitlines() if ln.strip().startswith(farm.jobs[0]))
    assert "paused" in line and "card guard" in line and "rule=R2" in line, out


@then("asking for the job's results says it is paused, with the reason")
def _t_results(farm):
    """`results` of a paused job is refused with its state and the card guard's reason."""
    with pytest.raises(client.ClientError) as e:
        farm.call(client.fetch, "alice", farm.jobs[0], str(farm.tmp / "got"))
    assert "paused" in str(e.value) and "card guard" in str(e.value), str(e.value)


@then(parsers.parse("for {n:d} seconds the job stays paused and its solver is not started again"))
def _t_stays_paused(farm, n):
    """Re-enabling the device does not resume the job: it waits for its owner."""
    end = time.time() + n
    while time.time() < end:
        info = farm.job_info("alice", farm.jobs[0])
        assert info["state"] == "paused" and _solves(farm) == 1, (info, _life(farm))
        time.sleep(0.1)


@then(parsers.parse("the job finishes within {n:d} seconds, resumed at step {step:d}"))
def _t_resumed(farm, n, step):
    """Done; its summary says it resumed at that step."""
    info = farm.wait_state("alice", farm.jobs[0], ("done", "failed"), timeout=n)
    assert info["state"] == "done", info
    got = farm.call(client.fetch, "alice", farm.jobs[0], str(farm.tmp / "got-resumed"))
    text = Path(got["summary.txt"]).read_text()
    assert f"resumed at step {step}" in text, text


@then(
    parsers.parse(
        "within {n:d} seconds the work folder's stand-down record names the card guard, while the solver is "
        "still running"
    )
)
def _t_early_record(farm, n):
    """stood_down.json names the card guard while the solve has not yet logged its end."""
    end = time.time() + n
    while time.time() < end:
        entry = _records(farm).get(EGPU) or {}
        if entry.get("stood_down") and "card guard" in entry.get("reason", ""):
            assert not [w for w, _ in _life(farm) if w == "end"], _life(farm)
            return
        time.sleep(0.05)
    raise AssertionError((_records(farm), _life(farm)))


@then("a worker started again on the same folder sends the eGPU not ok in its hello and its first heartbeat")
def _t_restart_keeps(farm):
    """A new Worker on the folder (as an agent restart makes) probes its solver, reads the record, and sends
    the eGPU not ok in its hello and as stood down by the card guard in its first heartbeat."""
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
    assert row["ok"] is False and "card guard" in row.get("stood_down", ""), beat


@then(parsers.parse("the job finishes within {n:d} seconds on the eGPU"))
def _t_done(farm, n):
    """Done, on the eGPU."""
    info = farm.wait_state("alice", farm.jobs[0], ("done", "failed", "paused"), timeout=n)
    assert info["state"] == "done" and info.get("device") == EGPU, info


@then(parsers.parse('the eGPU of "{worker}" is not stood down'))
def _t_not_stood_down(farm, worker):
    """The coordinator's row is ok with no stand-down, and the work folder has no record of it."""
    row = _egpu_row(farm, worker)
    assert row.get("ok") is not False and not row.get("stood_down"), row
    assert EGPU not in _records(farm), _records(farm)


@then("the worker's hello and heartbeats send the eGPU not ok and the Apple GPU ok")
def _t_old_exits_out(farm):
    """The coordinator keeps the eGPU not ok and GPU A ok, through a few heartbeats."""
    time.sleep(1.0)  # past three heartbeats (0.3 s apart)
    st = farm.call(client.status, "alice")
    rows = {d["uuid"]: d for d in st["devices"] if d["worker"] == "mac"}
    assert rows[EGPU].get("ok") is False and rows[GPU_A].get("ok") is True, rows


@then(parsers.parse("for {n:d} seconds the job stays queued and no solver is started"))
def _t_stays_queued(farm, n):
    """The job is never offered to the eGPU: queued, no solve."""
    end = time.time() + n
    while time.time() < end:
        info = farm.job_info("alice", farm.jobs[0])
        assert info["state"] == "queued" and _solves(farm) == 0, (info, _life(farm))
        time.sleep(0.1)


@pytest.fixture
def sched_ctx():
    """The direct scheduler scenario's state."""
    return {}


def _offer_once(s, now):
    """The one offer the scheduler makes now: (job, lease)."""
    offers = s.next_offers(now)
    assert len(offers) == 1, offers
    return offers[0][0], offers[0][0].lease


@given(
    parsers.parse(
        'a scheduler whose job, resumed on the eGPU of "{name}" from a checkpoint at step {step:d}, had its '
        "card guard stop reported"
    )
)
def _g_sched_guarded(sched_ctx, name, step):
    """A worker with the eGPU; a job paused at its ceiling at `step`, resumed by its owner and offered again;
    then the worker's early report of a card guard STOP in that run (Scheduler.guard)."""
    from emfdtd_plugin.farm.scheduler import Scheduler

    s, now, owner = Scheduler(), 1000.0, "client:alice"
    device = {"uuid": EGPU, "name": "eGPU", "driver": "tinygrad", "mcells_per_s": 1000.0, "ok": True}
    s.worker_hello(name, [device], now, features=["checkpoint"])
    job = s.submit(owner, {}, "0" * 64, 10, "t", now)
    s.input_received(job.id)
    _, lease = _offer_once(s, now)
    assert s.pause(job.id, lease, step, "ceiling", now)
    s.resume(job.id, owner, None, now)
    _, lease = _offer_once(s, now)
    assert job.resume and s.guard(job.id, lease, "stood down (...); emfdtd card-guard: rule=R2 degc_x10=881")
    sched_ctx.update(s=s, job=job, lease=lease, now=now)


@when("the worker reports that the job's checkpoint was refused")
def _w_refused(sched_ctx):
    """The worker's failure of the resumed run with a refused checkpoint (it restarts a job from step 0)."""
    c = sched_ctx
    reason = "checkpoint refused: ckpt.a was written for other inputs"
    assert c["s"].fail(c["job"].id, c["lease"], reason, c["now"], retry=False)


@then(parsers.parse("the scheduler has the job paused at step {step:d} by the card guard, not queued again"))
def _t_sched_paused(sched_ctx, step):
    """Paused at its checkpoint by the card guard, its checkpoint kept, not queued from step 0."""
    job = sched_ctx["job"]
    seen = (job.state, (job.ckpt or {}).get("step"), "card guard" in job.reason, job.resume)
    assert seen == ("paused", step, True, False), (seen, job.reason)


@given(parsers.parse('the early card guard reports of "{name}" {fate}'))
def _g_early_report(farm, name, fate):
    """`fate` "reach the coordinator": as sent. "never reach the coordinator": the worker's progress line with
    the guard's reason (sent when the marker appears) is dropped, as a session that hiccups would lose it;
    the worker's own report at the run's end and the hello's checkpoint mark are then what decide."""
    if fate == "reach the coordinator":
        return
    assert fate == "never reach the coordinator", fate
    w = farm.workers[name]
    real = w._send_quietly

    async def drop_guard(writer, message):
        """Sends everything but the early guard report."""
        if isinstance(message, dict) and message.get("guard"):
            return
        await real(writer, message)

    w._send_quietly = drop_guard


@given(parsers.parse("the coordinator holds a lost worker's job for its checkpoint for {n:d} seconds"))
def _g_hold(farm, n):
    """The coordinator's hold time (serve --hold-minutes; 0: a lost worker's job is not held)."""
    farm.coord.sched.hold_s = float(n)


@when(
    parsers.parse(
        '"alice" submits an eGPU job with no checkpoint whose card guard stops it with R{rule:d} at step '
        "{n:d} and whose solver then takes {s:d} seconds to exit"
    )
)
def _w_stop_no_ckpt_slow(farm, rule, n, s):
    """No periodic checkpoints and the STOP's own fails, with `s` seconds between the marker and the exit."""
    _egpu_job(
        farm, lines=200, sleep=0.02, guard_at=n, guard_rule=rule, guard_exit_wait=s, guard_ckpt_fails=True
    )


@when("the coordinator has heard of the card guard's stop")
def _w_coord_heard(farm):
    """The coordinator has recorded the guard's stop on the job (the worker's progress line with it)."""
    end = time.time() + 5
    while time.time() < end:
        job = farm.coord.sched.jobs.get(farm.jobs[0])
        if job is not None and getattr(job, "guard", None):
            return
        time.sleep(0.05)
    raise AssertionError("the coordinator never recorded the card guard's stop")


@when(parsers.parse('the worker "{name}" is lost for good'))
def _w_lost(farm, name):
    """The worker goes away with its report unsent (switched off) and does not come back."""
    farm.kill_worker(name)


@then(
    "a job folder whose checkpoint carries the card guard's mark keeps it when the worker records a later "
    "checkpoint"
)
def _t_mark_kept(tmp_path):
    """_write_sidecar after _mark_guard: the new step is recorded, and the guard's mark stays."""
    work, job = tmp_path / "job", "c" * 32
    work.mkdir()
    Worker._write_sidecar(work, job, 10, EGPU)
    Worker._mark_guard(work, job, "stood down (...); emfdtd card-guard: rule=R2 degc_x10=881")
    Worker._write_sidecar(work, job, 15, EGPU)
    data = json.loads((work / "checkpoint.json").read_text())
    assert data["step"] == 15 and "rule=R2" in data.get("guard", ""), data


@when("the work folder's stand-down record names the card guard within 4 seconds")
def _w_record_appears(farm):
    """Waits for stood_down.json to name the card guard (the marker line has been read)."""
    end = time.time() + 4
    while time.time() < end:
        entry = _records(farm).get(EGPU) or {}
        if entry.get("stood_down") and "card guard" in entry.get("reason", ""):
            return
        time.sleep(0.05)
    raise AssertionError(_records(farm))


@when('the agent of "mac" is restarted on the same work folder before the solver exits')
def _w_restart_early(farm):
    """The worker process ends with its report unsent (its solver goes with it) and a new one starts on the
    same folder, as `agent stop` and `agent start` do."""
    assert not [w for w, _ in _life(farm) if w == "end"], _life(farm)
    farm.kill_worker("mac")
    _mac_worker(farm, "mac", MAC_ALLOW, no_lock=True, device_locks={"7467": []})


@then(
    parsers.parse(
        'a STOP with a full-length marker, paused at step {step:d} on a worker named "{name}", keeps the '
        'marker, "{enable}" and "{resume}" in its reason'
    )
)
def _t_long_reason(step, name, enable, resume, tmp_path):
    """The worker's reason for a STOP with the longest marker a real solver prints, through the scheduler's
    pause head, still holds the whole marker, the re-enable command and the resume command within the
    coordinator's 300 characters."""
    from emfdtd_plugin.farm.scheduler import Scheduler

    marker = "emfdtd card-guard: rule=R1 watts_x10=33412 degc_x10=1001 temp_only=1"
    device = enable.split()[-1]
    w = Worker(None, "127.0.0.1", 1, STUB, tmp_path / "work", ["x"], no_lock=True)
    v = w._guard_verdict(77, {"guard": marker, "guard_text": None}, "a" * 32, device)

    class Job:
        """What the reason needs of a job: its id."""

        id = "b" * 32

    reason = Scheduler._guard_reason(Job, name, step, v["job"][:300])
    assert len(reason) <= 300 and marker in reason and enable in reason, reason
    assert f"{resume} {Job.id}" in reason and f"step {step}" in reason, reason


@then("the job is refused with retry before it starts, saying the solver has no card guard")
def _t_refused_direct(direct):
    """One fail with retry under the offer's lease, naming the missing card guard; nothing was fetched or
    solved."""
    d = direct
    fails = [m for m in d["sent"] if m["type"] == "fail"]
    assert len(fails) == 1 and fails[0]["retry"] is True and "no card guard" in fails[0]["reason"], d["sent"]
    assert not d["runs"], d["runs"]


@then("a heartbeat saying the eGPU is not ok went before the refusal")
def _t_beat_first(direct):
    """The last heartbeat before the fail lists the eGPU not ok."""
    sent = direct["sent"]
    fail = next(i for i, m in enumerate(sent) if m["type"] == "fail")
    beats = [m for m in sent[:fail] if m["type"] == "heartbeat"]
    assert beats, sent
    row = next(x for x in beats[-1]["devices"] if x["uuid"] == DIRECT_EGPU)
    assert row["ok"] is False, beats[-1]
