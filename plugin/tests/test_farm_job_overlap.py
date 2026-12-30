"""Steps for features/farm_job_overlap.feature: a job offered again to a worker while its earlier run there
is still ending. The eGPU scenario runs the stub solver with a slow answer to SIGTERM ("term_wait") and a
life log outside the job folder; the cleanup scenario drives two runs of one offer directly, their slow parts
stood in."""

import asyncio
import time

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from emfdtd_plugin.farm import jobs, worker
from test_farm_tinygpu import MAC_ALLOW, _mac_worker, _submit

scenarios("features/farm_job_overlap.feature")
TERM_WAIT_S = 4.0  # how long the stub's eGPU solve takes to stop after SIGTERM


# --- the eGPU scenario ---------------------------------------------------------------------------------


@given('a worker "mac" offering the stub Vulkan GPU A and the eGPU, whose eGPU solves take 4 seconds to stop')
def _g_mac_slow_stop(farm):
    """The eGPU's own turn (no lock), and a grace of 8 s after SIGTERM: longer than the stub's 4 s, so the
    first run's solver leaves by itself with its checkpoint while its cleanup waits."""
    _mac_worker(farm, "mac", MAC_ALLOW, no_lock=True, device_locks={"7467": []}, checkpoint_wait_s=8.0)


@when('"alice" submits a long job pinned to the eGPU')
def _w_long_job(farm):
    """About 40 s of stub steps, no checkpoints of its own (so the coordinator offers it again from step 0),
    and a life log in the scenario's folder."""
    farm.life = farm.tmp / "life.log"
    _submit(farm, "mac:7467", lines=400, sleep=0.1, term_wait=TERM_WAIT_S, life_log=str(farm.life))


def _life(farm):
    """The life log as [(word, pid, time)], oldest first."""
    if not farm.life.exists():
        return []
    rows = [ln.split() for ln in farm.life.read_text().splitlines() if ln.strip()]
    return [(w, int(p), float(t)) for w, p, t in rows]


def _starts(farm):
    """[(pid, time)] of each solve that started."""
    return [(p, t) for w, p, t in _life(farm) if w == "start"]


def _end_of(farm, pid):
    """When solve `pid` exited by itself, or None."""
    return next((t for w, p, t in _life(farm) if w == "end" and p == pid), None)


@when('the job\'s solver is running on the eGPU of "mac"')
def _w_running(farm):
    """The job is running and its stub solve has started (and printed a few steps)."""
    farm.wait_state("alice", farm.jobs[0], ("running",))
    end = time.time() + 15
    while not _starts(farm) and time.time() < end:
        time.sleep(0.05)
    assert _starts(farm), "the solve never started"
    time.sleep(0.5)


@when('the coordinator drops the session of "mac"')
def _w_drop(farm):
    """The coordinator closes its side of the worker's session: the worker stops the solve (SIGTERM, with
    the eGPU's grace), reconnects after about a second, and is offered the job again."""

    async def drop():
        """Closes the coordinator's side of the session."""
        farm.coord.sessions["mac"].close()

    farm.run(drop())


@then(
    parsers.parse(
        "within {n:d} seconds the job's second run has started its solver, after the first one exited"
    )
)
def _t_second_after_first(farm, n):
    """Two solves in the life log; the first one's exit is logged no later than the second one's start."""
    end = time.time() + n
    while len(_starts(farm)) < 2 and time.time() < end:
        time.sleep(0.05)
    starts = _starts(farm)
    assert len(starts) == 2, _life(farm)
    (first, _), (second, began) = starts
    ended = _end_of(farm, first)
    assert ended is not None and ended <= began, _life(farm)
    farm.second = second


@then("the first run's checkpoint was written into its own folder, untouched")
def _t_intact(farm):
    """The first solve's slow checkpoint landed in the checkpoint folder it started with."""
    words = [w for w, p, _ in _life(farm) if p == _starts(farm)[0][0] and w.startswith("checkpoint")]
    assert words == ["checkpoint-intact"], _life(farm)


@then("the job's folder on \"mac\" is there and the second run's solver is the worker's")
def _t_tracked(farm):
    """After the first run's cleanup has had time to finish, the job's folder still holds the second run's
    run folder, and the worker lists the second solve as the job's (so a cancel, the watchdog and a graceful
    stop reach it)."""
    time.sleep(1.0)
    w = farm.workers["mac"]
    job = farm.jobs[0]
    assert (w._job_folder(job) / "run").is_dir(), sorted(p.name for p in w._job_folder(job).parent.iterdir())
    assert job in w.tasks and job in w.running, (list(w.tasks), list(w.running))
    assert w.running[job].proc.pid == farm.second, (w.running[job].proc.pid, farm.second)


@then(parsers.parse("within {n:d} seconds the second run's solver has stopped and the job is cancelled"))
def _t_cancelled(farm, n):
    """The cancel reached the second solve: it left at its stop file (the eGPU's gentle stop) and the job
    is cancelled."""
    info = farm.wait_state("alice", farm.jobs[0], ("cancelled",), timeout=n)
    end = time.time() + n
    while _end_of(farm, farm.second) is None and time.time() < end:
        time.sleep(0.05)
    assert _end_of(farm, farm.second) is not None, (_life(farm), info)


# --- the cleanup scenario -------------------------------------------------------------------------------


class _FakeProc:
    """A solver process: wait() returns once it is dead."""

    def __init__(self, pid):
        """`pid` only names it; it is alive until `dead` is set."""
        self.pid = pid
        self.returncode = None
        self.dead = asyncio.Event()

    async def wait(self):
        """Returns when the process has exited (its returncode is then 0, as asyncio's Process sets it)."""
        await self.dead.wait()
        self.returncode = 0
        return 0


class _FakeRun:
    """Stands in for procs.Running. A kill marks it; it dies at once unless `slow` (then the scenario sets
    `proc.dead` itself)."""

    def __init__(self, pid, slow=False):
        """A live solve of process id `pid`."""
        self.proc = _FakeProc(pid)
        self.killed = False
        self.grace_s = None
        self.slow = slow

    def kill_tree(self):
        """Marks the solve killed; a solve that is not slow exits at once."""
        self.killed = True
        if not self.slow:
            self.proc.dead.set()


class _Writer:
    """A control connection that keeps the messages the worker sends."""

    def __init__(self):
        """Nothing sent yet."""
        self.sent = []

    def write(self, data):
        """Keeps the frame."""
        self.sent.append(data)

    async def drain(self):
        """Nothing to wait for."""


@pytest.fixture
def cleanup():
    """The cleanup scenario's state."""
    return {}


@given("a worker with a CPU slot whose run of a job ends slowly")
def _g_slow_ending(tmp_path, monkeypatch, cleanup):
    """A worker that never connects; each run's solve is stood in by one that registers a fake solver and
    waits to be stopped. The first run's solver takes its time to exit after a kill."""
    w = worker.Worker(None, "127.0.0.1", 1, "solver", tmp_path / "work", ["x"], no_lock=True, cpu_slot=True)
    runs = {}

    async def fetch(*_a, **_k):
        """No input transfer."""

    async def tiers():
        """No solver to ask for its settings."""
        return {}

    async def solve(job_, lease, argv, work, *_a, **_k):
        """Registers this run's fake solver and waits until the run is stopped."""
        run = _FakeRun(len(runs) + 1, slow=not runs)
        runs[lease] = run
        w._track(job_, run)
        await asyncio.Event().wait()

    monkeypatch.setattr(w, "_fetch_input", fetch)
    monkeypatch.setattr(w, "tiers", tiers)
    monkeypatch.setattr(w, "_solve", solve)
    monkeypatch.setattr(jobs, "validate", lambda spec, tiers, limits: dict(spec))
    monkeypatch.setattr(jobs, "build_argv", lambda *a, **k: ["solver"])
    cleanup.update(w=w, job="d" * 32, runs=runs)


def _offer(job, lease, device="cpu"):
    """An offer of `job` under `lease` for `device` (the CPU slot by default), with checkpoints."""
    return {
        "job": job, "lease": lease, "device": device, "spec": {"cpu": True} if device == "cpu" else {},
        "limits": {}, "checkpoint": {"every": 300, "resume": False}, "input_sha256": "0" * 64,
        "input_bytes": 1,
    }  # fmt: skip


async def _until(test, what, seconds=5.0):
    """Waits on the running loop until `test()` is true."""
    end = asyncio.get_running_loop().time() + seconds
    while not test():
        assert asyncio.get_running_loop().time() < end, what
        await asyncio.sleep(0.01)


@when(
    "a later run of the same job starts while the earlier run's cleanup waits for its solver, and that "
    "cleanup then ends"
)
def _w_overlap(cleanup):
    """Run 1 is cancelled (its session ended) and its cleanup waits for the slow solver; run 2 of the same
    job starts and reaches its solve; then run 1's solver exits and run 1's cleanup finishes. What the worker
    holds for the job is recorded, then the job is cancelled as the coordinator would."""
    w, job, runs = cleanup["w"], cleanup["job"], cleanup["runs"]
    folder = w._job_folder(job)

    async def go():
        """The two runs, in order, on one loop."""
        w._heard = asyncio.get_running_loop().time()
        t1 = asyncio.ensure_future(w._run_offer(_offer(job, "1" * 32), _Writer()))
        w.tasks[job] = t1
        await _until(lambda: "1" * 32 in runs, "run 1 reached its solve")
        t1.cancel()
        await _until(lambda: runs["1" * 32].killed, "run 1's cleanup stopped its solver")
        w._blockers = lambda _job, _me: ([], [], False)  # run 2 goes past the take-over guard too
        t2 = asyncio.ensure_future(w._run_offer(_offer(job, "2" * 32), _Writer()))
        w.tasks[job] = t2
        await _until(lambda: "2" * 32 in runs, "run 2 reached its solve")
        runs["1" * 32].proc.dead.set()
        await asyncio.wait({t1}, timeout=5)
        cleanup["after"] = {
            "run1_done": t1.done(),
            "task": w.tasks.get(job) is t2,
            "solver": w.running.get(job) is runs["2" * 32],
            "folder": (folder / "run").is_dir(),
            "status": job in w._jobs,
        }
        w._cancel(job)
        await asyncio.wait({t2}, timeout=5)
        cleanup["cancel"] = {
            "killed": runs["2" * 32].killed,
            "run2_done": t2.done(),
            "untracked": job not in w.tasks and job not in w.running,
        }

    asyncio.run(go())


@then("the later run's folder, solver and task are still the worker's")
def _t_later_kept(cleanup):
    """Run 1 ended without taking run 2's task, solver, status entry or folder."""
    assert cleanup["after"] == {
        "run1_done": True, "task": True, "solver": True, "folder": True, "status": True,
    }, cleanup["after"]  # fmt: skip


@then("a cancel of the job stops the later run's solver and ends its run")
def _t_later_cancelled(cleanup):
    """The coordinator's cancel found run 2: its solver was killed and its run ended and was cleaned up."""
    assert cleanup["cancel"] == {"killed": True, "run2_done": True, "untracked": True}, cleanup["cancel"]


# --- runs started as the session starts them ----------------------------------------------------------------

L1, L2, L3 = "1" * 32, "2" * 32, "3" * 32  # the leases of the earlier run, the later run, another job's run
GPU, EGPU = "aaaa1111bbbb2222cccc3333dddd4444", "746710de28030000"  # a Vulkan GPU and a TinyGPU eGPU


@pytest.fixture
def direct():
    """One event loop for the whole scenario (its runs live across steps); what is still pending at the end
    is cancelled."""
    loop = asyncio.new_event_loop()
    d = {"loop": loop}
    yield d
    pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
    for t in pending:
        t.cancel()
    if pending:
        loop.run_until_complete(asyncio.wait(pending, timeout=5))
    loop.close()


def _run(d, fn):
    """Calls `fn()` inside the scenario's loop and returns what it returns."""

    async def call():
        """`fn` on the running loop."""
        return fn()

    return d["loop"].run_until_complete(call())


def _spin(d, test, what, seconds=5.0):
    """Lets the scenario's loop run until `test()` is true (AssertionError naming `what` after `seconds`)."""
    d["loop"].run_until_complete(_until(test, what, seconds))


def _pause(d, seconds):
    """Lets the scenario's loop run for `seconds`."""
    d["loop"].run_until_complete(asyncio.sleep(seconds))


def _direct_worker(tmp_path, monkeypatch, d):
    """A worker that never connects, whose input transfer, settings and solve are stood in: each solve
    registers a fake solver (the first one slow to exit) and waits to be stopped. Every message it sends is
    kept in d["sent"], every input fetch's lease in d["fetched"]."""
    w = worker.Worker(None, "127.0.0.1", 1, "solver", tmp_path / "work", ["x"], no_lock=True, cpu_slot=True)
    w.solver_exits = frozenset({65, 73, 75, 77})  # as probed from a current solver (one with the card guard)
    d.update(w=w, job="e" * 32, runs={}, sent=[], fetched=[])

    async def send(_writer, msg):
        """Keeps the message."""
        d["sent"].append(msg)

    async def fetch(_job, _dest, offer, _limits, **_k):
        """No input transfer; the run's lease is noted."""
        d["fetched"].append(offer["lease"])

    async def tiers():
        """No solver to ask for its settings."""
        return {}

    async def solve(job_, lease, argv, work, *_a, **_k):
        """Registers this run's fake solver (process id 4241 for the first, then 4242, ...) and waits until
        the run is stopped."""
        run = _FakeRun(4241 + len(d["runs"]), slow=not d["runs"])
        d["runs"][lease] = run
        w._track(job_, run)
        await asyncio.Event().wait()

    async def devices(_kind=None, _device=None):
        """The live listing: the GPU and the eGPU are there."""
        return [{"uuid": GPU}, {"uuid": EGPU}]

    monkeypatch.setattr(w, "_send", send)
    monkeypatch.setattr(w, "_fetch_input", fetch)
    monkeypatch.setattr(w, "tiers", tiers)
    monkeypatch.setattr(w, "_solve", solve)
    monkeypatch.setattr(w, "devices", devices)
    monkeypatch.setattr(w, "recorded_backend", lambda dev: "tinygpu" if dev == EGPU else "vulkan")
    monkeypatch.setattr(jobs, "validate", lambda spec, tiers, limits: dict(spec))
    monkeypatch.setattr(jobs, "build_argv", lambda *a, **k: ["solver"])
    _run(d, lambda: setattr(w, "_heard", asyncio.get_running_loop().time()))
    return w


@given("a worker with a CPU slot and stand-ins for its slow parts")
def _g_direct(tmp_path, monkeypatch, direct):
    """The worker only; no run yet."""
    _direct_worker(tmp_path, monkeypatch, direct)


DEVICES = {"a CPU slot": "cpu", "a GPU": GPU, "an eGPU": EGPU}  # what each Given's worker runs run 1 on


@given(parsers.parse("killed solvers get {s:f} seconds to exit"))
def _g_reap_short(monkeypatch, s):
    """The cleanup's wait for a killed process (REAP_WAIT_S, 10 s), cut short; set before run 1 starts."""
    monkeypatch.setattr(worker, "REAP_WAIT_S", s)


def _end_session(w, tasks_):
    """What the end of a session does to the worker: _session's finally cancels the tasks, and run_forever
    then clears the status maps at once (_jobs, _job_devices), long before a slow solver's reap is over."""
    for t in tasks_:
        t.cancel()
    w._jobs.clear()
    w._job_devices.clear()


def _first_run_ending(tmp_path, monkeypatch, d, what, session_ends):
    """Run 1 on `what` (DEVICES), started as the session starts an offer, reaches its solve; then its task is
    cancelled (with the session's end, when `session_ends`) and its cleanup waits for the slow solver."""
    d["device"] = DEVICES[what]
    w = _direct_worker(tmp_path, monkeypatch, d)
    _run(d, lambda: w._start_offer(_offer(d["job"], L1, d["device"]), None))
    d["t1"] = w.tasks[d["job"]]
    _spin(d, lambda: L1 in d["runs"], "run 1 reached its solve")
    _run(d, (lambda: _end_session(w, [d["t1"]])) if session_ends else d["t1"].cancel)
    _spin(d, lambda: d["runs"][L1].killed, "run 1's cleanup stopped its solver")


@given(parsers.parse("a worker with {what} whose first run of a job is ending, its solver slow to exit"))
def _g_first_ending(tmp_path, monkeypatch, direct, what):
    """Run 1's session ends (its task is cancelled, the status maps cleared) and its cleanup waits for the
    slow solver."""
    _first_run_ending(tmp_path, monkeypatch, direct, what, session_ends=True)


@given(
    parsers.parse(
        "a worker with {what} whose first run of a job is ending within its session, its solver slow to exit"
    )
)
def _g_first_ending_in_session(tmp_path, monkeypatch, direct, what):
    """Run 1's task is cancelled while its session goes on (as when its solver ended at its ceiling and is
    slow to exit): the status maps keep its entry, and its cleanup waits for the slow solver."""
    _first_run_ending(tmp_path, monkeypatch, direct, what, session_ends=False)


@given(parsers.parse("the worker waits at most {s:f} seconds for an earlier run"))
def _g_short_bound(direct, s):
    """The wait's bound, cut short (it is 85 s with the defaults)."""
    direct["w"]._earlier_runs_wait_s = lambda: s


def _sent(d, lease):
    """The types of the messages sent under `lease`, in order."""
    return [m["type"] for m in d["sent"] if m.get("lease") == lease]


@when("the job is offered again")
def _w_offer_again(direct):
    """Run 2 of the job, started as the session starts an offer, while run 1's cleanup still waits."""
    d = direct
    _run(d, lambda: d["w"]._start_offer(_offer(d["job"], L2, d.get("device", "cpu")), None))
    d["t2"] = d["w"].tasks[d["job"]]
    _spin(d, lambda: "progress" in _sent(d, L2) or d["t2"].done(), "run 2 waits (or ended)")


@when("the coordinator cancels the job")
def _w_cancel(direct):
    """The cancel message, as the session hands it to the worker; the step ends once the worker has marked
    the cancel (on the run that holds the job, or on a run still waiting)."""
    w = direct["w"]
    target = w.tasks.get(direct["job"])
    _run(direct, lambda: w._cancel(direct["job"]))
    _spin(direct, lambda: w.cancelled or w._early_cancels or target.done(), "the cancel is marked")


@when("the earlier run's task is cancelled again, as at the end of the next session")
def _w_cancel_again(direct):
    """The next session ends while run 1's cleanup still waits for its solver: the session cancels every task
    in `tasks`, which names run 1 (no later run, or a later run that handed the entry back)."""
    d = direct
    assert d["w"].tasks.get(d["job"]) is d["t1"], d["w"].tasks
    _run(d, lambda: _end_session(d["w"], list(d["w"].tasks.values())))
    _pause(d, 0.2)


@when("the later run's session ends")
def _w_session_ends(direct):
    """Run 2's task is cancelled, as at the end of its session (the status maps cleared too)."""
    d = direct
    _run(d, lambda: _end_session(d["w"], [d["t2"]]))
    _spin(d, d["t2"].done, "run 2 ended")


@when("the earlier run's solver exits")
def _w_first_exits(direct):
    """Run 1's slow solver exits; every run of the job is let finish, and so is any hold of the job."""
    d = direct
    w, job = d["w"], d["job"]
    d["runs"][L1].proc.dead.set()
    runs = [t for t in (d["t1"], d.get("t2")) if t is not None]
    _spin(d, lambda: all(t.done() for t in runs) and job not in w._owners, "every run of the job ended")
    _pause(d, 0.05)


@when("the earlier run's solver exits, and the later run reaches its solve")
def _w_first_exits_second_solves(direct):
    """Run 1's slow solver exits; run 2, which waited for it, then reaches its solve."""
    d = direct
    d["runs"][L1].proc.dead.set()
    _spin(d, lambda: d["t1"].done() and L2 in d["runs"], "run 1 ended and run 2 reached its solve")


@when("the earlier run's cleanup gives up on its solver")
def _w_reap_gives_up(direct):
    """Run 1's cleanup has waited REAP_WAIT_S for its killed solver, which is still alive: run 1's task ends
    (the hold, if any, goes on)."""
    d = direct
    _spin(d, d["t1"].done, "run 1's task ended")
    _pause(d, 0.05)


@when(parsers.parse("another job is offered for {what}"))
def _w_other_job(direct, what):
    """A different job, for the device run 1's solver is still on."""
    d = direct
    other = "f" * 32
    _run(d, lambda: d["w"]._start_offer(_offer(other, L3, DEVICES[what]), None))
    d["t3"] = d["w"].tasks[other]
    _spin(d, d["t3"].done, "the other job's run ended")


@when("the worker begins to stop")
def _w_stopping(direct):
    """The worker's graceful stop has begun (its flag is set)."""
    direct["w"]._stop = True


def _device_ok(d, device):
    """What the last heartbeat sent said about `device` (None when no heartbeat named it)."""
    beats = [m for m in d["sent"] if m["type"] == "heartbeat"]
    for beat in reversed(beats):
        row = next((x for x in beat["devices"] if x["uuid"] == device), None)
        if row is not None:
            return row["ok"]
    return None


@when("a job is offered and cancelled before its run's first step")
def _w_offer_cancel_at_once(direct):
    """The offer and the cancel arrive back to back: the run's task has not taken a step yet."""
    d = direct

    def both():
        """Starts the offer and cancels it at once."""
        d["w"]._start_offer(_offer(d["job"], L1), None)
        d["t1"] = d["w"].tasks[d["job"]]
        d["w"]._cancel(d["job"])

    _run(d, both)
    _spin(d, d["t1"].done, "the run ended")
    _pause(d, 0.05)


@then(
    "the later run waits without starting, having sent only its accept and its wait, and the earlier run is "
    "still in its cleanup"
)
def _t_waits(direct):
    """Run 2 fetched nothing, has no solver and sent accept and its waiting line only; run 1 is not done
    (the cancel did not reach into its cleanup) and still holds the job."""
    d = direct
    w, job = d["w"], d["job"]
    seen = (_sent(d, L2), L2 in d["runs"], L2 in d["fetched"], d["t1"].done(), w._owners.get(job) is d["t1"])
    assert seen == (["accept", "progress"], False, False, False, True), seen


@then('the later run says "stopped" with its own lease and never started')
def _t_stopped_later(direct):
    """After run 1 ended, run 2 said "stopped" under its lease and never fetched its input or solved."""
    d = direct
    seen = (_sent(d, L2), L2 in d["runs"], L2 in d["fetched"])
    assert seen == (["accept", "progress", "stopped"], False, False), seen


@then("the job's task entry names the earlier run again")
def _t_entry_back(direct):
    """Run 2 ended while it waited: the job's entry in `tasks` is run 1's again, which still holds the
    job."""
    d = direct
    seen = (d["w"].tasks.get(d["job"]) is d["t1"], d["w"]._owners.get(d["job"]) is d["t1"], d["t1"].done())
    assert seen == (True, True, False), seen


def _later_failed_unstarted(d, n):
    """Waits up to `n` s for run 2 to end; it sent one fail with retry under its lease and never fetched its
    input or solved."""
    _spin(d, d["t2"].done, "run 2 gave up", seconds=float(n))
    fails = [m for m in d["sent"] if m.get("lease") == L2 and m["type"] == "fail"]
    assert len(fails) == 1 and fails[0]["retry"] is True, d["sent"]
    assert (L2 in d["runs"], L2 in d["fetched"]) == (False, False), (d["runs"], d["fetched"])


@then(
    parsers.parse(
        "within {n:d} seconds the later run has failed with retry under its own lease without starting, "
        "and the earlier run still holds the job"
    )
)
def _t_timed_out(direct, n):
    """Run 2 gave up waiting without starting; run 1 is still in its cleanup, holds the job and is its task
    entry again."""
    d = direct
    w, job = d["w"], d["job"]
    _later_failed_unstarted(d, n)
    seen = (d["t1"].done(), w._owners.get(job) is d["t1"], w.tasks.get(job) is d["t1"])
    assert seen == (False, True, True), seen


@then(
    parsers.parse(
        "within {n:d} seconds the later run has failed with retry under its own lease without starting, "
        "and the earlier run's solver and folder are still the job's"
    )
)
def _t_timed_out_stuck(direct, n):
    """Run 2 gave up waiting for a solver that outlived SIGKILL, without starting; that solver and the job's
    folder are still the job's."""
    _later_failed_unstarted(direct, n)
    _t_solver_kept(direct)


@then("the earlier run is still in its cleanup and still holds the job")
def _t_still_cleaning(direct):
    """Run 1's task has not ended (its cleanup waits for the slow solver) and it holds the job."""
    d = direct
    seen = (d["t1"].done(), d["w"]._owners.get(d["job"]) is d["t1"], d["job"] in d["w"].running)
    assert seen == (False, True, True), seen


@then("the earlier run's solver and folder are still the job's")
def _t_solver_kept(direct):
    """The solver that outlived SIGKILL is still the job's (so nothing else of the job starts beside it) and
    the job's folder, which it may still write, is still there."""
    d = direct
    w, job = d["w"], d["job"]
    seen = (w.running.get(job) is d["runs"][L1], w._job_folder(job).is_dir(), job in w._owners)
    assert seen == (True, True, True), seen


@then(parsers.parse("within {n:d} seconds the later run has ended"))
def _t_later_ended(direct, n):
    """Run 2's task is done."""
    _spin(direct, direct["t2"].done, "run 2 ended", seconds=float(n))
    _pause(direct, 0.05)


@then(
    parsers.parse(
        "the {name} is reported not ok, and the earlier run's solver and folder are still the job's"
    )
)
def _t_reported_not_ok(direct, name):
    """A heartbeat said the device is not ok (`name`: GPU or eGPU), and the hold keeps the solver and the
    folder."""
    d = direct
    device = {"GPU": GPU, "eGPU": EGPU}[name]
    assert _device_ok(d, device) is False, [m for m in d["sent"] if m["type"] == "heartbeat"]
    _t_solver_kept(d)


@then(parsers.parse("the {name} is reported ok again"))
def _t_reported_ok(direct, name):
    """The last heartbeat says the device is ok: the process that kept it out has exited."""
    device = {"GPU": GPU, "eGPU": EGPU}[name]
    assert _device_ok(direct, device) is True, [m for m in direct["sent"] if m["type"] == "heartbeat"]


@then(
    "that job is refused with retry before it starts, naming the process that would not exit, after a "
    "heartbeat saying the device is not ok"
)
def _t_other_refused(direct):
    """The other job's run sent one fail with retry, naming process 4241, preceded by a heartbeat with the
    device not ok; it never solved."""
    d = direct
    sent = d["sent"]
    fail = next(i for i, m in enumerate(sent) if m.get("lease") == L3 and m["type"] == "fail")
    assert sent[fail]["retry"] is True and "4241" in sent[fail]["reason"], sent[fail]
    beats = [i for i, m in enumerate(sent[:fail]) if m["type"] == "heartbeat"]
    assert beats, sent
    row = next(x for x in sent[beats[-1]]["devices"] if x["uuid"] == d["device"])
    assert row["ok"] is False and L3 not in d["runs"], (row, d["runs"])


@then("the eGPU is stood down, the reason naming the solver's process")
def _t_stood_down_pid(direct):
    """The worker stood the eGPU down (recorded in stood_down.json, as after a second failed open), and the
    reason names process 4241 and how to re-enable the card."""
    w = direct["w"]
    entry = worker.read_stand_downs(w._stand_down_file()).get(EGPU) or {}
    assert w._stood_down(EGPU) and entry.get("stood_down"), entry
    assert "4241" in entry.get("reason", "") and "--enable-device " + EGPU in entry["reason"], entry


@then("the eGPU is still stood down")
def _t_still_stood_down(direct):
    """The solver's exit does not re-enable the card: a person does."""
    assert direct["w"]._stood_down(EGPU)
    assert _device_ok(direct, EGPU) is not True


@given(parsers.parse("the worker's checkpoint grace is {s:f} seconds"))
def _g_grace(direct, s):
    """How long an eGPU solve asked to stop gets before it is killed (checkpoint_wait_s)."""
    direct["w"].checkpoint_wait_s = s


@then("the later run reaches its solve and is still solving 1 second later")
def _t_still_solving(direct):
    """Run 2 reached its solve; a second later its solver was not killed and its run has not ended."""
    d = direct
    _spin(d, lambda: L2 in d["runs"], "run 2 reached its solve")
    _pause(d, 1.0)
    seen = (d["runs"][L2].killed, d["t2"].done())
    assert seen == (False, False), seen


@then("the later run ended without starting, with a retry under its own lease")
def _t_not_started_stopping(direct):
    """Run 2 ended once run 1 had: one fail with retry under its lease, no fetch, no solve."""
    _later_failed_unstarted(direct, 5)


@then(
    parsers.parse(
        "within {n:d} seconds the later run has failed with retry under its own lease without starting"
    )
)
def _t_failed_unstarted(direct, n):
    """Run 2 ended without fetching or solving: one fail with retry under its lease."""
    _later_failed_unstarted(direct, n)


@then("1 second later the later run is still waiting and the earlier run is still in its cleanup")
def _t_still_waiting(direct):
    """A second on (past the 0.3 s kill timer of run 1's gentle stop), run 2 has not ended or solved, and
    run 1's task has not ended: the timer acted on run 1, which holds the job."""
    d = direct
    _pause(d, 1.0)
    seen = (d["t2"].done(), L2 in d["runs"], d["t1"].done(), d["w"]._owners.get(d["job"]) is d["t1"])
    assert seen == (False, False, False, True), seen


@then('the earlier run has not said "stopped"')
def _t_no_stopped_yet(direct):
    """Run 1's solver is still alive after SIGKILL: "stopped" (which frees the device) is not sent yet."""
    assert "stopped" not in _sent(direct, L1), direct["sent"]


@then('the earlier run says "stopped" with its own lease')
def _t_stopped_earlier(direct):
    """Once run 1's solver has exited, its cancel is answered: one "stopped" under run 1's lease."""
    assert _sent(direct, L1).count("stopped") == 1, direct["sent"]


@then(parsers.parse("a hello now sends the {name} not ok"))
def _t_hello_not_ok(direct, name):
    """A reconnect's hello (the device rows as _wire_devices sends them) has the device not ok."""
    device = {"GPU": GPU, "eGPU": EGPU}[name]
    row = {"uuid": device, "name": "stub", "driver": "stub", "memory_bytes": 1 << 30}
    wire = _run(direct, lambda: direct["w"]._wire_devices([row]))
    assert wire[0].get("ok") is False, wire


@given(parsers.parse("a worker with {what} whose run's solve takes 2 seconds to unwind after a cancel"))
def _g_slow_unwind(tmp_path, monkeypatch, direct, what):
    """Run 1 on `what` reaches its solve, whose cancel takes 2 s to finish (as procs.pump waits for the
    solver's output to close while an eGPU solver writes its checkpoint); its solver dies at once when
    killed."""
    d = direct
    d["device"] = DEVICES[what]
    w = _direct_worker(tmp_path, monkeypatch, d)

    async def solve(job_, lease, argv, work, *_a, **_k):
        """Registers a fake solver and waits; a cancel unwinds only after 2 s."""
        run = _FakeRun(4241)
        d["runs"][lease] = run
        w._track(job_, run)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await asyncio.sleep(2.0)
            raise

    monkeypatch.setattr(w, "_solve", solve)
    _run(d, lambda: w._start_offer(_offer(d["job"], L1, d["device"]), None))
    d["t1"] = w.tasks[d["job"]]
    _spin(d, lambda: L1 in d["runs"], "run 1 reached its solve")


@when("the session ends as the worker ends it")
def _w_session_end_real(direct):
    """_session's own end (_on_session_end: solvers killed, tasks cancelled), then run_forever's clearing of
    the status maps."""
    w = direct["w"]

    def end():
        """The session's end, then run_forever's."""
        w._on_session_end()
        w._jobs.clear()
        w._job_devices.clear()

    _run(direct, end)


@then(parsers.parse("a hello while the solve unwinds sends the {name} not ok"))
def _t_hello_unwinding(direct, name):
    """Half a second after the session's end (the solve still unwinding: its run has not ended), a hello has
    the device not ok."""
    _pause(direct, 0.5)
    assert not direct["t1"].done(), "the run ended before the check"
    _t_hello_not_ok(direct, name)


@when("the run has ended")
def _w_run_ended(direct):
    """Run 1's task ends (its solve unwound and its cleanup finished)."""
    _spin(direct, direct["t1"].done, "run 1 ended", seconds=6.0)
    _pause(direct, 0.05)


@then(parsers.parse("a hello now offers the {name} as ok"))
def _t_hello_ok(direct, name):
    """A reconnect's hello offers the device: no "ok" false in its row."""
    device = {"GPU": GPU, "eGPU": EGPU}[name]
    row = {"uuid": device, "name": "stub", "driver": "stub", "memory_bytes": 1 << 30}
    wire = _run(direct, lambda: direct["w"]._wire_devices([row]))
    assert wire[0].get("ok") is not False, wire


@then(parsers.parse("a heartbeat now sends the {name} not ok"))
def _t_heartbeat_not_ok(direct, name):
    """The heartbeat the worker would send now lists the device as not ok."""
    device = {"GPU": GPU, "eGPU": EGPU}[name]
    msg = _run(direct, lambda: direct["w"]._heartbeat_message())
    row = next((x for x in msg["devices"] if x["uuid"] == device), None)
    assert row is not None and row["ok"] is False, msg


@then(parsers.parse("the {name} is still out"))
def _t_still_out(direct, name):
    """The device stays marked not ok (a stopping worker has said every device is out), and no heartbeat
    since said it is ok."""
    device = {"GPU": GPU, "eGPU": EGPU}[name]
    assert device in direct["w"].bad_devices and _device_ok(direct, device) is not True, direct["sent"]


@given("the job is held by a run that has already ended")
def _g_stale_holder(direct):
    """A leftover: the job's holder is a task that has ended (no path leaves one)."""
    d = direct
    done = d["loop"].create_task(asyncio.sleep(0))
    d["loop"].run_until_complete(done)
    d["w"]._owners[d["job"]] = done


@given("a live process of the job is left with nobody holding it")
def _g_stale_process(direct):
    """A leftover: a process of the job still alive in `running`, with no holder (no path leaves one)."""
    d = direct
    d["stale"] = _run(d, lambda: _FakeRun(4299, slow=True))
    d["w"].running[d["job"]] = d["stale"]


@then('the later run never said "stopped"')
def _t_no_stopped(direct):
    """A "stopped" frees the device in the coordinator, and run 1's solver was still on it."""
    assert "stopped" not in _sent(direct, L2), direct["sent"]


@then('the run says "stopped" with its lease without fetching the input')
def _t_stopped_first(direct):
    """The cancel stopped the run before anything: "stopped" under its lease, no accept, no fetch."""
    d = direct
    assert (_sent(d, L1), d["fetched"]) == (["stopped"], []), (d["sent"], d["fetched"])


@then("the worker holds nothing of the job any more")
def _t_nothing_left(direct):
    """No task, run, holder, cancel, solver, status entry or folder of the job is left."""
    d = direct
    w, job = d["w"], d["job"]
    held = {
        "tasks": job in w.tasks, "job_runs": job in w._job_runs, "owners": job in w._owners,
        "early": bool(w._early_cancels), "cancelled": job in w.cancelled, "running": job in w.running,
        "status": job in w._jobs, "children": job in w._children, "ckpt": job in w._ckpt_dirs,
        "folder": w._job_folder(job).exists(),
    }  # fmt: skip
    assert not any(held.values()), held
