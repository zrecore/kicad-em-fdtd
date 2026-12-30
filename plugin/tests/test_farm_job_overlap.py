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
        """Returns when the process has exited."""
        await self.dead.wait()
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


def _offer(job, lease):
    """A CPU offer of `job` under `lease`, with checkpoints."""
    return {
        "job": job, "lease": lease, "device": "cpu", "spec": {"cpu": True}, "limits": {},
        "checkpoint": {"every": 300, "resume": False}, "input_sha256": "0" * 64, "input_bytes": 1,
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

L1, L2 = "1" * 32, "2" * 32  # the leases of the earlier and the later run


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
        """Registers this run's fake solver and waits until the run is stopped."""
        run = _FakeRun(len(d["runs"]) + 1, slow=not d["runs"])
        d["runs"][lease] = run
        w._track(job_, run)
        await asyncio.Event().wait()

    monkeypatch.setattr(w, "_send", send)
    monkeypatch.setattr(w, "_fetch_input", fetch)
    monkeypatch.setattr(w, "tiers", tiers)
    monkeypatch.setattr(w, "_solve", solve)
    monkeypatch.setattr(jobs, "validate", lambda spec, tiers, limits: dict(spec))
    monkeypatch.setattr(jobs, "build_argv", lambda *a, **k: ["solver"])
    _run(d, lambda: setattr(w, "_heard", asyncio.get_running_loop().time()))
    return w


@given("a worker with a CPU slot and stand-ins for its slow parts")
def _g_direct(tmp_path, monkeypatch, direct):
    """The worker only; no run yet."""
    _direct_worker(tmp_path, monkeypatch, direct)


@given("a worker with a CPU slot whose first run of a job is ending, its solver slow to exit")
def _g_first_ending(tmp_path, monkeypatch, direct):
    """Run 1, started as the session starts an offer, reaches its solve; then its session ends (its task is
    cancelled) and its cleanup waits for the slow solver."""
    d = direct
    w = _direct_worker(tmp_path, monkeypatch, d)
    _run(d, lambda: w._start_offer(_offer(d["job"], L1), None))
    d["t1"] = w.tasks[d["job"]]
    _spin(d, lambda: L1 in d["runs"], "run 1 reached its solve")
    _run(d, d["t1"].cancel)
    _spin(d, lambda: d["runs"][L1].killed, "run 1's cleanup stopped its solver")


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
    _run(d, lambda: d["w"]._start_offer(_offer(d["job"], L2), None))
    d["t2"] = d["w"].tasks[d["job"]]
    _spin(d, lambda: _sent(d, L2), "run 2 said something")
    _pause(d, 0.1)


@when("the coordinator cancels the job")
def _w_cancel(direct):
    """The cancel message, as the session hands it to the worker."""
    _run(direct, lambda: direct["w"]._cancel(direct["job"]))
    _pause(direct, 0.1)


@when("the later run's session ends")
def _w_session_ends(direct):
    """Run 2's task is cancelled, as at the end of its session."""
    d = direct
    _run(d, d["t2"].cancel)
    _spin(d, d["t2"].done, "run 2 ended")


@when("the earlier run's solver exits")
def _w_first_exits(direct):
    """Run 1's slow solver exits; every run of the job is let finish."""
    d = direct
    d["runs"][L1].proc.dead.set()
    _spin(d, lambda: d["t1"].done() and d["t2"].done(), "both runs ended")
    _pause(d, 0.05)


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


@then(
    "within 2 seconds the later run has failed with retry under its own lease without starting, and the "
    "earlier run still holds the job"
)
def _t_timed_out(direct):
    """Run 2 gave up waiting: one fail with retry under its lease, nothing fetched or solved; run 1 is still
    in its cleanup, holds the job and is its task entry again."""
    d = direct
    w, job = d["w"], d["job"]
    _spin(d, d["t2"].done, "run 2 gave up", seconds=2.0)
    fails = [m for m in d["sent"] if m.get("lease") == L2 and m["type"] == "fail"]
    assert len(fails) == 1 and fails[0]["retry"] is True, d["sent"]
    seen = (L2 in d["runs"], L2 in d["fetched"], d["t1"].done(), w._owners.get(job) is d["t1"])
    assert seen == (False, False, False, True), seen
    assert w.tasks.get(job) is d["t1"]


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
