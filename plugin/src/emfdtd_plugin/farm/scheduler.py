"""Who runs what, where. Pure logic with an injected clock: no sockets, no files, no threads, so every rule
(fair share, leases, requeue, stale results) is tested directly.

A job moves receiving -> queued -> running -> done | failed | cancelled, or running -> paused -> queued (the
worker wrote a checkpoint at its time ceiling; the owner resumes it). A running job holds a lease that
heartbeats renew; if the worker goes quiet the lease expires and the job goes back to the queue (up to
MAX_ATTEMPTS), and a late result from the old lease is refused. Owners are served round-robin by how much
they have already been given, so one person's hundred-point sweep does not starve everyone else.
"""

import itertools
import re
import uuid

from .hostmem import PRESSURE_LEVELS
from .jobs import CPU_DEVICE, can_pause, is_task, task_needs, wants_cpu, why_no_pause

GIB = 1 << 30  # bytes

MAX_ATTEMPTS = 2
HEARTBEAT_TIMEOUT = 45.0  # seconds without a heartbeat before a worker's leases are lost
DEFAULT_MAX_QUEUED = 100
HOLD_SECONDS = 3600.0  # a job that lost its worker waits this long for it to come back with its checkpoint
RECEIVE_TIMEOUT = 3600.0  # a submission whose input never arrived is dropped after this long
STALE_BUSY_S = 120.0  # a device still marked busy for a job that ended this long ago is freed (see expire)
# What is kept across a coordinator restart (progress text and percentages are not: a job starts over)
JOB_FIELDS = (
    "id", "owner", "spec", "input_sha256", "input_bytes", "label", "group",
    "state", "attempts", "created", "finished", "reason", "files",
    "ckpt", "hold_worker", "hold_until", "resume", "run_limit", "memory_stops", "guard", "avoid",
)  # fmt: skip
# A job stopped this many times at critical memory pressure fails with the reason instead of going round for
# ever: its own peak may be what presses the machine (the advisor's review, 2026-12-22)
MAX_MEMORY_STOPS = 3
# the solver's own progress line: "progress: 41200 steps, about 37%, 312 s"
SOLVER_PROGRESS = re.compile(r"^progress: (\d+) steps, about (\d{1,3})%")
CHECKPOINT_REFUSED = "checkpoint refused:"  # a worker's fail reason when it cannot continue from a checkpoint
TIME_LIMIT = re.compile(r"^over the time limit of ([0-9.]+) minutes")
TIME_MARGIN = 1.25  # a run is slower than the speed measured at connect (a bigger grid, a shared GPU)
# A queued job expected to need at most this long on the fastest device it may use is a quick check (a sanity
# check, a small control solve): it goes ahead of its owner's longer jobs (serve --quick-minutes)
QUICK_SECONDS = 15 * 60.0
# ... unless a longer job of that owner has waited more than this: it then keeps its place (serve
# --long-wait-minutes), so quick checks can never starve it
LONG_WAIT_SECONDS = 2 * 3600.0
# A job without an estimate waits for a busy device rather than take an idle one more than this many times
# slower (serve --max-slowdown; 0: it takes the fastest idle device). 2026-12-06: seven unpinned coupon runs
# sent with --no-estimate took the idle Radeon while the RTX was busy; the same Radeon measured 96 and 226
# Mcells/s against 1200-2660 for the RTX (docs/PLAN.md), so the RTX is 5 to 28 times faster, the M1 about 2
# times slower than the RTX: 4 keeps the Radeon out and the M1 in, without fitting either figure (lesson 15)
MAX_SLOWDOWN = 4.0


class SchedulerError(Exception):
    pass


class Job:
    def __init__(self, job_id, owner, spec, input_sha256, input_bytes, label, now, group=None):
        self.id = job_id
        self.owner = owner
        self.spec = spec
        self.input_sha256 = input_sha256
        self.input_bytes = input_bytes
        self.label = label
        self.group = group
        self.state = "receiving"
        self.attempts = 0
        self.memory_stops = 0  # times a worker stopped it at critical memory pressure (MAX_MEMORY_STOPS)
        self.lease = None
        self.worker = None
        self.device = None
        self.deadline = None
        self.created = now
        self.started = None  # when the current attempt began running (for "running 6 min")
        # the worker's last RAM report time when the solver's first step line came: a later report shows the
        # job's memory (the peak is the setup, before stepping), so its reservation can end (None: not yet)
        self.stepping_host_at = None
        self.finished = None
        self.progress = ""
        self.percent = None  # from the solver's progress line when it prints one (an estimate)
        self.reason = ""
        self.files = {}
        self.cancel_requested = False
        self._waiting = ""  # the wait reason this scheduler wrote (so it can clear exactly that)
        # Checkpoints live on the worker that wrote them and resume only there (docs/checkpoint.md).
        self.ckpt = None  # {"worker", "device", "step"}: the newest checkpoint the worker reported
        self.hold_worker = None  # the job may only run on this worker (it holds the checkpoint)
        self.hold_until = (
            None  # when waiting for that worker is given up (None: for ever, an explicit resume)
        )
        self.resume = False  # the next run continues from the checkpoint
        self.run_limit = None  # minutes: a shorter ceiling for the next run only (resume --max-minutes)
        # The worker's reason when the card guard stopped this job's run (Scheduler.guard), until its owner
        # resumes or restarts it: the job is then never queued again by itself (_settle_guard)
        self.guard = None
        # "worker:uuid" of each eGPU this job lost while a run had it open, with no checkpoint to pause at
        # (Scheduler._fail_card_lost): the job is never placed there again by itself, not even once a person
        # has re-enabled the card (docs/farm.md, "An eGPU lost while open")
        self.avoid = []

    def public(self):
        return {
            "job": self.id,
            "owner": self.owner,
            "label": self.label,
            "state": self.state,
            "attempts": self.attempts,
            "worker": self.worker,
            "device": self.device,
            "progress": self.progress,
            "percent": self.percent,
            "started": self.started,
            "reason": self.reason,
            "checkpoint_step": self.ckpt["step"] if self.ckpt else None,
            # only when true (absent: false), so the window can label CPU and dry-run jobs (docs/farm.md)
            **({"cpu": True} if self.spec.get("cpu") else {}),
            **({"dry_run": True} if self.spec.get("dry_run") else {}),
            **({"task": True} if is_task(self.spec) else {}),  # a task job (docs/farm.md, "Task jobs")
        }


class Scheduler:
    TIME_MARGIN = TIME_MARGIN

    def __init__(
        self, max_attempts=MAX_ATTEMPTS, heartbeat_timeout=HEARTBEAT_TIMEOUT, hold_s=HOLD_SECONDS,
        quick_s=QUICK_SECONDS, long_wait_s=LONG_WAIT_SECONDS, max_slowdown=MAX_SLOWDOWN,
    ):  # fmt: skip
        self.quick_s = float(quick_s)  # see QUICK_SECONDS
        self.assume_host_bytes = float(self.UNKNOWN_HOST_BYTES)  # see UNKNOWN_HOST_BYTES
        self.max_slowdown = float(max_slowdown)  # see MAX_SLOWDOWN
        self.long_wait_s = float(long_wait_s)  # see LONG_WAIT_SECONDS
        self._held_back = {}  # job id -> why it waits for a busy device that finishes it sooner (this pass)
        # (worker, uuid) -> seconds of the jobs already waiting for that busy device in this pass: a later job
        # counts them before it waits too, so a queue of jobs never piles up behind one fast device while a
        # slower one sits idle
        self._behind = {}
        self.max_attempts = max_attempts
        self.heartbeat_timeout = heartbeat_timeout
        self.hold_s = hold_s
        self._discards = []  # (worker, job id): checkpoints to tell workers to delete (see take_discards)
        self.jobs = {}
        self.workers = {}  # name -> {"devices": {uuid: dict}, "last": time, "online": bool}
        self._served = {}  # owner -> jobs started so far (the fair-share counter)
        self._groups = {}  # group -> device class the group is pinned to
        self._order = itertools.count()

    # --- jobs ---------------------------------------------------------------------------------

    def submit(
        self, owner, spec, input_sha256, input_bytes, label, now, max_queued=DEFAULT_MAX_QUEUED, group=None
    ):
        open_jobs = sum(
            1 for j in self.jobs.values() if j.owner == owner and j.state in ("receiving", "queued")
        )
        if open_jobs >= max_queued:
            raise SchedulerError(f"{owner} already has {open_jobs} waiting jobs (the limit is {max_queued})")
        job = Job(uuid.uuid4().hex, owner, spec, input_sha256, input_bytes, label, now, group)
        job._seq = next(self._order)
        self.jobs[job.id] = job
        return job

    def input_received(self, job_id):
        job = self._job(job_id)
        if job.state == "receiving":
            job.state = "queued"

    def cancel(self, job_id, requester, now):
        """The owner cancels a job. Returns the (worker, job id) to tell when it was running, else None."""
        job = self._job(job_id)
        if job.owner != requester:
            raise SchedulerError("only the submitter may cancel a job")
        if job.state in ("done", "failed", "cancelled"):
            return None
        was_running = job.state == "running"
        worker = job.worker
        self._drop_checkpoint(job)
        job.state = "cancelled"
        job.reason = "cancelled by the submitter"
        job.finished = now
        job.lease = None
        return (worker, job.id) if was_running else None

    def _job(self, job_id):
        try:
            return self.jobs[job_id]
        except KeyError:
            raise SchedulerError("no such job") from None

    # --- workers ------------------------------------------------------------------------------

    def worker_hello(
        self, name, devices, now, max_minutes=None, features=(), checkpoints=(), capabilities=(), host=None
    ):
        """Register (or re-register) a worker. Jobs it held before are lost: a reconnect starts clean (a job
        with a checkpoint on this worker waits for it instead, see _requeue). `capabilities` is what a worker
        that takes task jobs says it has (os:NAME, its task_commands, what its owner added).
        `max_minutes` is the longest job the worker will run (None: it did not say, and nothing is skipped
        on its account until a time-limit failure teaches us). `checkpoints` is what the worker holds,
        [{"job", "step", "device"}]. Returns the ids of jobs whose checkpoint the worker should delete."""
        self._lose_worker_jobs(name, now, "worker reconnected")
        learned = None if max_minutes is not None else (self.workers.get(name) or {}).get("learned")
        self.workers[name] = {
            "devices": {d["uuid"]: dict(d, busy=None) for d in devices},
            "last": now,
            "online": True,
            "ceiling": max_minutes,
            "learned": learned,
            "features": set(features),
            "capabilities": set(capabilities),
            "host": None,
            "host_at": now,
        }
        self._take_host(self.workers[name], host, now)
        return self._reconcile_checkpoints(name, checkpoints, now)

    @staticmethod
    def _take_host(w, host, now):
        """Keeps a worker's report of its RAM ({"available_bytes", "total_bytes"}) and when it came; a report
        that is missing or malformed leaves the last one (an older worker never sends one). Its memory
        pressure ("normal", "warn", "critical"; hostmem.pressure) is kept from every report, None when the
        report has none (a system without a level, or an older worker)."""
        if not isinstance(host, dict):
            return
        level = host.get("pressure")
        w["pressure"] = level if level in PRESSURE_LEVELS else None
        avail = host.get("available_bytes")
        if isinstance(avail, (int, float)) and not isinstance(avail, bool) and avail > 0:
            w["host"] = {"available_bytes": float(avail), "total_bytes": float(host.get("total_bytes") or 0)}
            w["host_at"] = now

    def _reconcile_checkpoints(self, name, checkpoints, now):
        discard, wanted = [], set()
        for c in checkpoints:
            job = self.jobs.get(c["job"])
            if job is None or job.state in ("done", "failed", "cancelled", "receiving"):
                discard.append(c["job"])
            elif job.state == "paused" and job.ckpt and job.ckpt["worker"] == name:
                job.ckpt["step"] = c["step"]
                # the worker says on which of its devices the checkpoint is: a GPU it recorded again under a
                # new uuid (docs/farm.md, "A Vulkan GPU whose uuid changed") moved it, and a resume pinned to
                # the old uuid would wait for a device that is gone
                job.ckpt["device"] = c.get("device") or job.ckpt.get("device")
                wanted.add(job.id)
            elif job.state == "queued" and job.hold_worker == name and c.get("guard") and job.hold_until:
                # held only because its worker went away (a timed hold, not its owner's resume) while the card
                # guard had stopped its run: the worker's report was lost, so it is paused here as it would
                # have been, never resumed by itself
                job.ckpt = {"worker": name, "device": c.get("device") or (job.ckpt or {}).get("device"),
                            "step": c["step"]}  # fmt: skip
                job.hold_worker = job.hold_until = None
                job.resume = False
                job.state, job.lease, job.device, job.progress = "paused", None, None, ""
                job.reason = self._guard_reason(job, name, c["step"], c["guard"])
                wanted.add(job.id)
            elif job.state == "queued" and job.hold_worker == name and c.get("lost") and job.hold_until:
                # the same for a run that lost its eGPU while it had it open (the worker stood the card down
                # and marked the checkpoint before its report, which was lost): paused for its owner, never
                # resumed by itself on that card
                job.ckpt = {"worker": name, "device": c.get("device") or (job.ckpt or {}).get("device"),
                            "step": c["step"]}  # fmt: skip
                job.hold_worker = job.hold_until = None
                job.resume = False
                job.state, job.lease, job.device, job.progress = "paused", None, None, ""
                job.reason = self._lost_reason(job, name, c["step"], c["lost"])
                wanted.add(job.id)
            elif job.state == "queued" and job.hold_worker == name:
                job.ckpt = {
                    "worker": name,
                    "device": c.get("device") or (job.ckpt or {}).get("device"),
                    "step": c["step"],
                }
                job.resume = True
                wanted.add(job.id)
            else:  # it runs elsewhere, or restarts from step 0 anywhere: this checkpoint is not used
                discard.append(c["job"])
        for job in self.jobs.values():
            if job.id in wanted:
                continue
            if job.state == "queued" and job.hold_worker == name:  # the worker came back without it
                self._clear_hold(job, "the checkpoint is gone from " + name + "; starting again from step 0")
            elif job.state == "paused" and job.ckpt and job.ckpt["worker"] == name:
                job.state, job.finished = "failed", now
                job.reason = (
                    f"paused at step {job.ckpt['step']}, but {name} no longer has its checkpoint "
                    "(kept for 7 days); submit the job again"
                )
                job.ckpt = None
        return discard

    def set_ceiling(self, name, max_minutes, cpu_minutes=None):
        """The coordinator's word on the longest job `name` will run (its own, the policy's, a gate's).
        `cpu_minutes` is the same for its CPU slot, which a GPU gate's cap does not shorten (None: as the
        GPUs).
        """
        w = self.workers.get(name)
        if w:
            w["ceiling"] = max_minutes
            w["cpu_ceiling"] = cpu_minutes

    def heartbeat(self, name, devices, now, host=None):
        w = self.workers.get(name)
        if not w or not w["online"]:
            return
        w["last"] = now
        self._take_host(w, host, now)
        for d in devices:
            known = w["devices"].get(d.get("uuid"))
            if known is not None:
                known["ok"] = bool(d.get("ok", True))
                # why its worker stood it down until a person re-enables it (an eGPU that failed to open twice
                # in a row: docs/farm.md); absent from every other heartbeat
                known["stood_down"] = str(d["stood_down"]) if d.get("stood_down") else None
                speed = d.get("mcells_per_s")
                if isinstance(speed, (int, float)) and not isinstance(speed, bool) and speed > 0:
                    known["mcells_per_s"] = float(speed)
        for job in self.jobs.values():
            if job.state == "running" and job.worker == name:
                job.deadline = now + self.heartbeat_timeout

    def worker_lost(self, name, now, why="worker disconnected"):
        w = self.workers.get(name)
        if w:
            w["online"] = False
        return self._lose_worker_jobs(name, now, why)

    def _lose_worker_jobs(self, name, now, why):
        lost = []
        for job in self.jobs.values():
            if job.state == "running" and job.worker == name:
                self._requeue(job, now, why)
                lost.append(job.id)
        w = self.workers.get(name)
        if w:
            for d in w["devices"].values():
                d["busy"] = None
        return lost

    def _hold(self, job, now, why):
        """Back to the queue, for the worker that holds the job's checkpoint only, for `hold_s` seconds."""
        self._release_device(job)
        job.state, job.lease, job.worker, job.device = "queued", None, None, None
        job.hold_worker = job.ckpt["worker"]
        job.hold_until = now + self.hold_s
        job.resume = True
        job.progress = ""
        job.reason = why

    def _clear_hold(self, job, why=""):
        """Give up the checkpoint: the job may start again from step 0 on any worker."""
        worker = job.ckpt["worker"] if job.ckpt else job.hold_worker
        if worker:
            self._discards.append((worker, job.id))
        job.hold_worker = job.hold_until = None
        job.resume = False
        job.ckpt = None
        job.reason = why

    def _drop_checkpoint(self, job):
        if job.ckpt or job.hold_worker:
            self._clear_hold(job)

    def take_discards(self):
        """The (worker, job id) pairs whose checkpoint should be deleted (the coordinator tells them)."""
        out, self._discards = self._discards, []
        return out

    def checkpointed(self, job_id, lease, step):
        job = self._live(job_id, lease)
        if not job:
            return False
        job.ckpt = {"worker": job.worker, "device": job.device, "step": int(step)}
        return True

    def pause(self, job_id, lease, step, why, now, reason=""):
        """The solver wrote a checkpoint and left. At the time ceiling, or when the card guard stopped it
        ("guard", with the worker's `reason`), the job waits for its owner to resume; when the worker itself
        stopped (an agent restart) the job waits for that worker to come back."""
        job = self._live(job_id, lease)
        if not job:
            return False
        if (
            job.guard and why != "guard"
        ):  # the card guard stopped this run first: its pause, whatever came after
            why, reason = "guard", reason or job.guard
        worker = job.worker
        job.ckpt = {"worker": worker, "device": job.device, "step": int(step)}
        if why == "memory":
            if self._memory_limit(job, now):
                return True
            job.attempts = max(0, job.attempts - 1)  # the machine's memory, not the job, stopped it
            self._hold(
                job,
                now,
                f"paused at step {step} (memory pressure on {worker}); it resumes there when the level is "
                f"normal again, or from step 0 elsewhere after {self.hold_s / 3600:g} h",
            )
            return True
        if why == "guard":
            # never resumed by itself: the card may be unsafe (docs/hazards.md, H6b); the worker stood its
            # device down, and its owner resumes the job once the card is checked. Not a failed attempt, as at
            # a ceiling.
            self._release_device(job)
            job.state, job.lease, job.device, job.progress = "paused", None, None, ""
            job.reason = self._guard_reason(job, worker, step, reason)
            return True
        if why == "card_lost":
            # the run lost its eGPU while it had it open (docs/farm.md, "An eGPU lost while open"): the worker
            # stood the card down until a person re-enables it, and the checkpoint resumes only on that card,
            # so its owner resumes the job once the card is checked; never resumed by itself, as at a card
            # guard stop. Not a failed attempt.
            self._release_device(job)
            job.state, job.lease, job.device, job.progress = "paused", None, None, ""
            job.reason = self._lost_reason(job, worker, step, reason)
            return True
        if why == "ceiling":
            self._release_device(job)
            job.state, job.lease, job.device, job.progress = "paused", None, None, ""
            job.reason = (
                f"paused at step {step} on {worker} (ceiling reached); "
                f"resume with: emfdtd-farm resume {job.id} [--max-minutes N]"
            )
        else:
            job.attempts = max(0, job.attempts - 1)  # a worker that stopped politely is not a failed attempt
            self._hold(
                job, now, f"paused at step {step} (the worker stopped); it resumes when {worker} is back"
            )
        return True

    @staticmethod
    def _guard_reason(job, worker, step, reason):
        """A job paused by the card guard: where, how to resume it, then the worker's `reason` (the stand-down
        and the marker), cut at 300 characters."""
        head = f"paused at step {step} on {worker} (card guard); emfdtd-farm resume {job.id}; "
        return (head + (reason or "the card guard stopped the run"))[:300]

    @staticmethod
    def _lost_reason(job, worker, step, reason):
        """A job paused because its run lost the eGPU while it had it open: where, how to resume it, then the
        worker's `reason` (the stand-down, with the re-enable command, and the cause), cut at 300
        characters."""
        head = f"paused at step {step} on {worker} (eGPU lost); emfdtd-farm resume {job.id}; "
        return (head + (reason or "the eGPU was lost while the run had it open"))[:300]

    def resume(self, job_id, requester, max_minutes, now):
        """The owner continues a paused job. It runs again only on the worker that holds the checkpoint;
        `max_minutes` shortens that run's ceiling (never beyond what the worker itself allows)."""
        job = self._job(job_id)
        if job.owner != requester:
            raise SchedulerError("only the submitter may resume a job")
        if job.state != "paused" or not job.ckpt:
            raise SchedulerError(f"only a paused job can be resumed (this one is {job.state})")
        worker = job.ckpt["worker"]
        w = self.workers.get(worker)
        if max_minutes is not None:
            if isinstance(max_minutes, bool) or not isinstance(max_minutes, (int, float)) or max_minutes <= 0:
                raise SchedulerError("--max-minutes must be a number above 0")
            dev = w["devices"].get(job.ckpt.get("device")) if w else None
            ceiling = self._ceiling(w, dev) if w else None
            if ceiling and max_minutes > ceiling:
                raise SchedulerError(
                    f"{worker} allows at most {ceiling:g} minutes per run: resume with --max-minutes "
                    f"{ceiling:g} or less (a run that reaches its ceiling pauses again; resume it again)"
                )
            job.run_limit = float(max_minutes)
        job.state, job.resume = "queued", True
        job.guard = None  # its owner resumes it once the card is checked
        job.hold_worker, job.hold_until = worker, None
        job.attempts = max(0, job.attempts - 1)  # resuming a paused job is not a failed attempt
        job.reason = ""

    def restart(self, job_id, requester, now):
        """Drop the checkpoint of a paused (or waiting) job and start it again from step 0 on any worker."""
        job = self._job(job_id)
        if job.owner != requester:
            raise SchedulerError("only the submitter may restart a job")
        if job.state not in ("paused", "queued") or not (job.ckpt or job.hold_worker):
            raise SchedulerError("only a paused job, or one waiting for its checkpoint, can be restarted")
        self._clear_hold(job, "restarting from step 0 (the checkpoint was discarded)")
        job.guard = None  # its owner starts it again, on any worker
        job.state = "queued"
        job.attempts = max(0, job.attempts - 1)

    def guard(self, job_id, lease, reason):
        """The worker saw the card guard's STOP marker in this run (a progress line with the guard's reason,
        sent before the solver has exited): kept on the job, so a worker lost before its report (switched off,
        crashed), a hold that runs out or no hold at all never queues the job again (_settle_guard). True when
        the job is the live one of that lease."""
        job = self._live(job_id, lease)
        if not job:
            return False
        job.guard = str(reason)[:300] or "the card guard stopped the run"
        return True

    def _settle_guard(self, job, now, why):
        """A job the card guard stopped, whose run ended without the worker's report (`why`: the worker was
        lost, the coordinator restarted, the run failed): paused at its checkpoint for its owner to resume, as
        the worker's own report would have left it, or failed without a retry when there is no checkpoint to
        pause at (docs/farm.md, "A card guard stop"). Never queued again, never held."""
        self._release_device(job)
        worker = (job.ckpt or {}).get("worker") or job.worker or "its worker"
        job.lease, job.device, job.progress = None, None, ""
        job.hold_worker = job.hold_until = None
        job.resume = False
        if job.ckpt:
            job.state = "paused"
            job.reason = self._guard_reason(job, worker, job.ckpt["step"], job.guard)
            return
        job.state, job.finished = "failed", now
        job.reason = (
            f"card guard stop on {worker}, then {why}; no checkpoint to pause at, so the job fails (resubmit "
            f"it once the card is checked): {job.guard}"
        )[:300]

    def _requeue(self, job, now, why):
        if job.guard:
            self._settle_guard(job, now, why)
            return
        if (
            job.ckpt
            and job.ckpt.get("worker") == job.worker
            and self.hold_s > 0
            and job.attempts < self.max_attempts
        ):
            self._hold(
                job,
                now,
                f"{why}; waiting for {job.ckpt['worker']} to come back "
                f"(checkpoint at step {job.ckpt['step']})",
            )
            return
        self._release_device(job)
        self._drop_checkpoint(job)  # not held for a worker: any checkpoint is abandoned
        job.lease = None
        job.worker = None
        job.device = None
        if job.attempts >= self.max_attempts:
            job.state = "failed"
            job.reason = f"{why}; gave up after {job.attempts} attempts"
            job.finished = now
        else:
            job.state = "queued"
            job.reason = why

    def unoffer(self, job_id, lease):
        """The offer could not be made (the GPU turn never came): back to the queue, attempt not counted."""
        job = self._live(job_id, lease)
        if not job:
            return False
        self._release_device(job)
        job.attempts = max(0, job.attempts - 1)
        job.state, job.lease, job.worker, job.device = "queued", None, None, None
        return True

    def stopped(self, job_id, worker):
        """The worker says the solver of `job_id` is gone (after a cancel): its device is free again. A job
        that runs again (a new lease) keeps its device: only a job that is no longer running lets go."""
        job = self.jobs.get(job_id)
        if job and job.worker == worker and job.state != "running":
            self._release_device(job)

    def _release_device(self, job):
        w = self.workers.get(job.worker)
        if w and job.device in w["devices"] and w["devices"][job.device].get("busy") == job.id:
            w["devices"][job.device]["busy"] = None

    def expire(self, now):
        """Requeue the jobs of workers that went quiet. Returns the ids of the jobs affected."""
        lost = []
        for job in self.jobs.values():
            if job.state == "receiving" and now - job.created > RECEIVE_TIMEOUT:
                job.state, job.reason, job.finished = "failed", "the input never arrived", now
        for job in self.jobs.values():
            if job.state == "queued" and job.hold_until is not None and now > job.hold_until:
                if self._held_by_pressed(job):
                    continue  # its worker is there with the checkpoint, only short of memory: keep waiting
                worker = job.hold_worker
                self._clear_hold(
                    job,
                    f"gave up waiting for {worker}'s checkpoint after {self.hold_s / 60:g} min; "
                    "starting from step 0",
                )
        for name, w in self.workers.items():
            if w["online"] and now - w["last"] > self.heartbeat_timeout:
                w["online"] = False
                lost += self._lose_worker_jobs(name, now, "worker stopped answering")
        self._free_stale_devices(now)
        return lost

    def _free_stale_devices(self, now):
        """A device marked busy for a job that is no longer running (a cancel whose 'stopped' never came, or
        any path that forgot to let go) would block its queue for ever: free it STALE_BUSY_S after the job
        ended."""
        for w in self.workers.values():
            for d in w["devices"].values():
                job = self.jobs.get(d.get("busy"))
                if d.get("busy") is None or (job is not None and job.state == "running"):
                    continue
                ended = job.finished if job is not None and job.finished else None
                if ended is None or now - ended > STALE_BUSY_S:
                    d["busy"] = None

    # --- placement ----------------------------------------------------------------------------

    @staticmethod
    def device_class(dev):
        return (dev.get("name", ""), dev.get("driver", ""))

    def next_offers(self, now):
        """Start as many queued jobs as there are idle devices. Returns [(job, worker, device uuid)]."""
        offers = []
        self._held_back = {}
        while True:
            pick = self._pick_job(now)
            if pick is None:
                break
            job, slot, note = pick
            worker, uuid_ = slot
            dev = self.workers[worker]["devices"][uuid_]
            job.state = "running"
            job.attempts += 1
            job.lease = uuid.uuid4().hex
            job.worker, job.device = worker, uuid_
            job.started = now
            job.deadline = now + self.heartbeat_timeout
            if job._waiting and job.reason == job._waiting:
                job.reason = ""
            job._waiting = ""
            if note:  # why it runs there (a quick check that went ahead, a slower device that is sooner)
                job.reason = note
            job._note = note
            job.hold_worker = job.hold_until = (
                None  # it runs now; `resume` stays set for this attempt's offer
            )
            dev["busy"] = job.id
            self._served[job.owner] = self._served.get(job.owner, 0) + 1
            if job.group and job.group not in self._groups:
                self._groups[job.group] = self.device_class(dev)
            offers.append((job, worker, uuid_))
        for job in self.jobs.values():
            if job.state != "queued":
                continue
            why = self._held_back.get(job.id, "")
            if not why and (
                job.spec.get("estimate")
                or job.spec.get("pin")
                or job.spec.get("solver_revs")
                or job.hold_worker
                or wants_cpu(job.spec)  # it waits for a CPU slot: say so even without an estimate
                or self._held_by_host(job)  # a solve without an estimate, held by its assumed need
            ):
                why = self._wait_reason(job)
            ahead = self._quick_note(job, now)
            if ahead:
                why = ahead + ("; " + why if why else "")
            if why:
                job.reason = job._waiting = why
        return offers

    def _held_by_host(self, job):
        """True when an idle device the job's backend could use is kept from it by host memory alone: the job
        then says why (a solve without an estimate otherwise waits with no reason)."""
        for w in self.workers.values():
            if not w["online"]:
                continue
            for d in w["devices"].values():
                idle = d.get("busy") is None and d.get("ok", True) and self._backend_ok(job, d)
                if idle and not self._fits_host(job, w, d):
                    return True
        return False

    def _wait_reason(self, job):
        """Why a queued job with an estimate or a pin is not running, in words for the person who sent it."""
        pin_worker, pin_device = self._pin_parts(job)
        if job.hold_worker:
            return self._held_reason(job, pin_worker)
        if pin_worker:
            return self._pinned_reason(job, pin_worker, pin_device)
        online = {n: w for n, w in self.workers.items() if w["online"]}
        if not online:
            return "no worker is online"
        # only the devices of the job's own backend count, before anything else is judged
        cands = {n: [d for d in w["devices"].values() if self._backend_ok(job, d)] for n, w in online.items()}
        cands = {n: ds for n, ds in cands.items() if ds}
        if not cands:
            return self._no_backend_reason(job)
        if is_task(job.spec):
            why = self._task_reason(job, {n: online[n] for n in cands})
            if why:
                return why
            cands = {n: ds for n, ds in cands.items() if self._task_ok(job, online[n])}
        if not any(self._solver_ok(job, d) for ds in cands.values() for d in ds):
            return self._solver_reason(job)
        fitting = [n for n, ds in cands.items() if any(self._fits(job, online[n], d) for d in ds)]
        if fitting:
            return "waiting for " + " or ".join(fitting) + " (busy)"
        why = self._pressure_reason({n: online[n] for n in cands})
        if why:
            return why
        every = [d for ds in cands.values() for d in ds]
        if not any(self._fits_memory(job, d) for d in every):
            return self._memory_reason(job, every, "the largest online GPU")
        short = [n for n, ds in cands.items() if not any(self._fits_host(job, online[n], d) for d in ds)]
        if len(short) == len(cands):
            name = max(short, key=lambda n: (self._host_have(online[n], exclude=job) or (0.0,))[0])
            return self._host_reason(job, online[name], cands[name], name)
        need = min((n for d in every if (n := self._need_seconds(job, d))), default=None)
        allow = [
            f"{self._ceiling(online[n], ds[0]):g} ({n})"
            for n, ds in cands.items()
            if self._ceiling(online[n], ds[0])
        ]
        if need and allow:
            why = why_no_pause(job.spec) or "no online worker that allows it writes checkpoints"
            return (
                f"needs about {round(need / 60)} min; the online workers allow "
                + " and ".join(allow)
                + f", and it cannot pause at a checkpoint ({why})"
            )
        return ""

    def _held_reason(self, job, worker):
        """Why a job held on `worker` (the one with its checkpoint) is not running there yet."""
        step = (job.ckpt or {}).get("step")
        w = self.workers.get(worker)
        if not w or not w["online"]:
            text = f"waiting for {worker} to come back (it holds the checkpoint at step {step})"
        elif self._pressed(w):
            text = (
                f"memory pressure {self._pressed(w)} on {worker}: it resumes there from step {step} when the "
                "level is normal again"
            )
        else:
            text = f"waiting for {worker} (busy); it holds the checkpoint at step {step}"
        if job.hold_until is not None and not self._held_by_pressed(job):  # a pressed worker's hold waits
            text += f"; starts again from step 0 on any worker after {self.hold_s / 60:g} min"
        return text

    def _pinned_reason(self, job, pin_worker, pin_device):
        w = self.workers.get(pin_worker)
        if not w or not w["online"]:
            return f"waiting for {pin_worker} (not connected)"
        devs = [d for d in w["devices"].values() if self._device_matches(d, pin_device)]
        if not devs:
            return f"{pin_worker} has no device matching '{pin_device}'"
        devs = [d for d in devs if self._backend_ok(job, d)]
        if not devs:
            if wants_cpu(job.spec):
                return f"{pin_worker} offers no CPU slot"
            return f"{pin_worker} has no GPU matching '{pin_device or pin_worker}'"
        if is_task(job.spec):
            why = self._task_reason(job, {pin_worker: w})
            if why:
                return why
        if not any(self._solver_ok(job, d) for d in devs):
            return self._solver_reason(job)
        ok = [d for d in devs if self._fits(job, w, d)]
        if not ok:
            why = self._pressure_reason({pin_worker: w})
            if why:
                return why
            if not any(self._fits_memory(job, d) for d in devs):
                return self._memory_reason(job, devs, f"'{pin_device or pin_worker}'")
            if not any(self._fits_host(job, w, d) for d in devs):
                return self._host_reason(job, w, devs, pin_worker)
            need = min((n for n in (self._need_seconds(job, d) for d in devs) if n), default=None)
            ceiling = self._ceiling(w, devs[0])
            if need and ceiling:
                return f"needs about {round(need / 60)} min but {pin_worker} allows {ceiling:g}"
            return f"waiting for {pin_worker} (busy)"
        return f"waiting for {pin_worker} (busy)"

    @staticmethod
    def _is_cpu(dev):
        """True for a worker's CPU slot (its uuid is "cpu"; a Vulkan uuid is hex and never is)."""
        return dev.get("uuid") == CPU_DEVICE

    @classmethod
    def _backend_ok(cls, job, dev):
        """The one routing rule between backends: a CPU job runs only on a CPU slot, and every other job only
        on a GPU. Every walk over devices applies it (offers, fit, reasons, pins, speeds)."""
        return wants_cpu(job.spec) == cls._is_cpu(dev)

    @staticmethod
    def _task_ok(job, w):
        """The worker-level rule for task jobs (docs/farm.md, "Task jobs"): only a worker that said "task" in
        its hello (it opted in; an older worker never says it) and has everything the job needs (its stated
        needs and every command's program). Every other job: True."""
        if not is_task(job.spec):
            return True
        return "task" in w.get("features", ()) and set(task_needs(job.spec)) <= w.get("capabilities", set())

    @staticmethod
    def _task_reason(job, workers):
        """Why a task job waits among `workers` (name -> worker), or "" when one of them can take it."""
        takers = {n: w for n, w in workers.items() if "task" in w.get("features", ())}
        if not takers:
            names = " or ".join(sorted(workers)) if len(workers) <= 3 else "the online workers"
            return (
                f"no online worker takes task jobs ({names}: a worker opts in with task_jobs in its agent "
                "settings: docs/farm.md, Task jobs)"
            )
        need = set(task_needs(job.spec))
        short = {n: sorted(need - w.get("capabilities", set())) for n, w in takers.items()}
        if all(short.values()):
            lacks = "; ".join(f"{n} lacks {', '.join(m)}" for n, m in sorted(short.items()))
            need_text = ", ".join(sorted(need))
            return f"needs {need_text}: no online worker that takes task jobs has all of it ({lacks})"
        return ""

    @staticmethod
    def _no_backend_reason(job):
        """Why a job waits when no online worker has a device of its backend."""
        if is_task(job.spec):
            return (
                "no online worker takes task jobs (they run on the CPU slot of a worker with task_jobs on: "
                "docs/farm.md, Task jobs)"
            )
        if wants_cpu(job.spec):
            return (
                "no online worker offers a CPU slot (a worker offers one with cpu_slot in its agent "
                "settings: docs/farm.md, CPU jobs)"
            )
        return "no online worker offers a GPU"

    @staticmethod
    def _solver_ok(job, dev):
        """False when the job names the solver revisions it accepts and this device's solver is not one of
        them (a device that reports no revision is not). A job without the hint runs anywhere."""
        revs = job.spec.get("solver_revs")
        return not revs or dev.get("solver_rev") in revs

    @staticmethod
    def _solver_reason(job):
        return (
            "waiting for a device whose solver is one of: "
            + ", ".join(job.spec["solver_revs"])
            + " (a device that updated since you submitted needs the job submitted again, "
            "or submit with --allow-old-solver)"
        )

    @classmethod
    def _ceiling(cls, w, dev=None):
        """The longest job (minutes) a worker will take on `dev` (its GPUs when None), or None when nobody has
        said. The CPU slot has its own figure when the coordinator gave one (no GPU gate's cap is on it)."""
        if dev is not None and cls._is_cpu(dev) and w.get("cpu_ceiling"):
            return w["cpu_ceiling"]
        known = [c for c in (w.get("ceiling"), w.get("learned")) if c]
        return min(known) if known else None

    def _slowest_speed(self, cpu=False):
        """The slowest measured speed among online devices of one backend (a CPU slot is ten to a hundred
        times slower than a GPU: an unmeasured device is judged only against its own kind), or None."""
        speeds = [
            d["mcells_per_s"]
            for w in self.workers.values()
            if w["online"]
            for d in w["devices"].values()
            if d.get("mcells_per_s", 0) > 0 and self._is_cpu(d) == cpu
        ]
        return min(speeds) if speeds else None

    def _need_seconds(self, job, dev):
        """Expected seconds for the job on `dev`, or None when it has no estimate or the device's speed
        is unknown and no other is measured either."""
        est = job.spec.get("estimate")
        if not est or job.spec.get("dry_run"):  # a dry run prepares the model only: no steps to time
            return None
        speed = dev.get("mcells_per_s", 0.0) or self._slowest_speed(self._is_cpu(dev))
        if not speed:
            return None
        return est["cells"] * est["steps"] / (speed * 1e6) * self.TIME_MARGIN

    def _memory_reason(self, job, devs, who):
        need = job.spec["estimate"]["memory_bytes"]
        largest = max(d.get("memory_bytes") or 0 for d in devs)
        return (
            f"needs about {need / (1 << 30):.1f} GiB of GPU memory (the farm adds "
            f"{self.MEMORY_MARGIN - 1:.0%}); {who} has {largest / (1 << 30):.1f} GiB, "
            f"of which a job may use {self.MEMORY_BUDGET:.0%}"
        )

    HOST_BUDGET = 0.9  # the share of a worker's available RAM a job may take (the rest: the figure moves)
    HOST_BASE = (
        0.5 * GIB
    )  # the solver process itself, on top of its arrays (about 0.4 GB measured on the Mac)

    # A solve that came without the dry run's host figure (--no-estimate, a dry run that could not run, an
    # older submitter) is counted as needing this much host memory, base included, until a report after its
    # first step line shows what it took. Before 2026-12-29 it was placed as if it needed nothing, so a second
    # one could land beside the first (or beside a large job) on a worker with room for one (the 2026-12-28
    # resource audit, 2.3). 2 GiB: the solver's base (0.5 GiB) and a small board; the farm's usual boards peak
    # at 1 to 3 GiB (out/host-mem-20261213), so it keeps unknown jobs from piling onto a busy worker without
    # holding one on an idle worker. `serve --assume-host-gib` changes it (0: not counted, the old rule). A
    # larger board sent without an estimate is still refused by the solver's own check (host_memory_check)
    # when it cannot fit the machine at all.
    UNKNOWN_HOST_BYTES = 2 * GIB

    @staticmethod
    def _assumes_host(job):
        """True when a job without a host figure is counted at assume_host_bytes: a solve. A dry run (it has
        no estimate by nature and holds only the model) and a task job (commands, not the solver) are not."""
        return not job.spec.get("dry_run") and not is_task(job.spec)

    def _host_need(self, job, dev, w=None):
        """Host bytes the job needs at its peak on `dev` (the dry run's figure for that backend, plus the
        process's base, plus the checkpoint transient when worker `w` writes checkpoints and the job can pause
        at one); UNKNOWN_HOST_BYTES for a solve that did not say (_assumes_host); None for a dry run or a task
        job that did not."""
        figures = (job.spec.get("estimate") or {}).get("host_bytes")
        cpu = self._is_cpu(dev)
        key = "cpu" if cpu else ("gpu_discrete" if dev.get("discrete", True) else "gpu_unified")
        need = figures.get(key) if isinstance(figures, dict) else None
        if not isinstance(need, (int, float)) or isinstance(need, bool) or need <= 0:
            assumed = float(self.assume_host_bytes)
            return assumed if assumed > 0 and self._assumes_host(job) else None
        extra = 0.0
        if w is not None and self._can_pause(job, w):
            ckpt = figures.get("checkpoint_cpu" if cpu else "checkpoint_gpu")
            if isinstance(ckpt, (int, float)) and not isinstance(ckpt, bool) and ckpt > 0:
                extra = float(ckpt)
        return float(need) + extra + self.HOST_BASE

    def _host_have(self, w, exclude=None):
        """(available, reported, pending): the RAM worker `w` reported, less the needs of its running jobs
        whose memory that report may not show yet: every job until a report comes after its first step line
        (the setup, where the peak is, took 2 to 4 minutes on the PC: out/host-mem-20261213); None when it
        never reported."""
        host = w.get("host")
        if not host:
            return None
        pending = 0.0
        for job in self.jobs.values():
            if job is exclude or job.state != "running" or self.workers.get(job.worker) is not w:
                continue
            if job.stepping_host_at is None or w["host_at"] <= job.stepping_host_at:
                pending += self._host_need(job, w["devices"].get(job.device, {}), w) or 0.0
        return host["available_bytes"] - pending, host["available_bytes"], pending

    def _fits_host(self, job, w, dev):
        """False when the job's host need (assumed for a solve without the figure: _host_need) is over
        HOST_BUDGET of what the worker has available. A worker that did not report its RAM (an agent from
        before 2026-12-13) is not refused, nor a dry run or task job without the figure."""
        need = self._host_need(job, dev, w)
        have = self._host_have(w, exclude=job)
        return need is None or have is None or need <= self.HOST_BUDGET * have[0]

    def _host_reason(self, job, w, devs, name):
        """Why the job waits for host memory on worker `name`: its need, what is available, the budget."""
        need = min((n for d in devs if (n := self._host_need(job, d, w))), default=0.0)
        have, reported, pending = self._host_have(w, exclude=job)
        since = (
            f" ({reported / GIB:.1f} GiB reported, less {pending / GIB:.1f} GiB for jobs it started since)"
            if pending
            else ""
        )
        figures = (job.spec.get("estimate") or {}).get("host_bytes")
        what = (
            f"needs about {need / GIB:.1f} GiB of host memory"
            if isinstance(figures, dict)
            else f"no memory estimate: counted as {need / GIB:.1f} GiB of host memory (send it with an "
            "estimate, no --no-estimate, so the farm knows its real need)"
        )
        return (
            f"{what}; {name} has about {have / GIB:.1f} GiB available{since}, of which a job may use "
            f"{self.HOST_BUDGET:.0%}"
        )

    MEMORY_BUDGET = 0.8  # the share of a GPU's memory a job may need: the solver's own rule (exceedsMemory)
    MEMORY_MARGIN = 1.5  # the solver's estimate counts fields, materials and CPML only: a lower bound

    def _fits_memory(self, job, dev):
        """False when the solver's memory estimate for the job is over the budget of this device's memory.
        A job without that estimate, or a device that did not say how much it has, is not refused."""
        need = (job.spec.get("estimate") or {}).get("memory_bytes")
        have = dev.get("memory_bytes") or 0
        return not (need and have and need * self.MEMORY_MARGIN > self.MEMORY_BUDGET * have)

    @staticmethod
    def _can_pause(job, w):
        """True when the job pauses at a checkpoint on worker `w` when it reaches the ceiling: the worker
        writes checkpoints (its hello said so) and the job is one that has them (jobs.can_pause)."""
        return "checkpoint" in w.get("features", ()) and can_pause(job.spec)

    def _over_ceiling(self, job, w, dev):
        """The ceiling in minutes when the job's estimate on `dev` is over it, else None."""
        ceiling = self._ceiling(w, dev)
        need = self._need_seconds(job, dev)
        return ceiling if ceiling is not None and need is not None and need > ceiling * 60 else None

    def _fits(self, job, w, dev):
        """True when `dev` of worker `w` can take the job: its backend, its memory and its time ceiling. A
        job over the ceiling fits when it can pause there at a checkpoint (2026-12-06, the user: "build it";
        before, such a job was kept off the farm, so long series went with --no-estimate and placement went
        blind)."""
        if not self._backend_ok(job, dev):
            return False
        over = self._over_ceiling(job, w, dev) is not None
        return (
            self._fits_memory(job, dev)
            and self._fits_host(job, w, dev)
            and not self._pressed(w)
            and (not over or self._can_pause(job, w))
        )

    @staticmethod
    def _pressed(w):
        """The worker's memory pressure when it is warn or critical (it then takes no new job: the user's
        rule, 2026-12-22, docs/farm.md "Memory pressure"), else None."""
        level = w.get("pressure")
        return level if level in ("warn", "critical") else None

    def _memory_limit(self, job, now):
        """Counts one more memory stop of the job; at MAX_MEMORY_STOPS it fails with the reason (its
        checkpoint dropped) and True is returned, else False and the caller queues or holds it again."""
        job.memory_stops += 1
        if job.memory_stops < MAX_MEMORY_STOPS:
            return False
        worker = job.worker
        self._release_device(job)
        self._drop_checkpoint(job)
        job.state, job.finished, job.lease, job.resume = "failed", now, None, False
        job.reason = (
            f"stopped {job.memory_stops} times at critical memory pressure on {worker}: it may need more "
            "memory than that machine has free; send it to another worker (--device), use a coarser mesh, or "
            "submit it again when the machine is less busy"
        )
        return True

    def _held_by_pressed(self, job):
        """True when the worker that holds the job's checkpoint is online and under memory pressure: its hold
        does not run out then (it resumes there once the level is normal)."""
        w = self.workers.get(job.hold_worker) if job.hold_worker else None
        return bool(w and w["online"] and self._pressed(w))

    def _pressure_reason(self, names):
        """Why a job waits when every candidate worker in `names` (name -> worker) is under memory pressure,
        or "" when one of them is not."""
        pressed = {n: self._pressed(w) for n, w in names.items()}
        if not pressed or not all(pressed.values()):
            return ""
        what = ", ".join(f"{lvl} on {n}" for n, lvl in sorted(pressed.items()))
        return f"memory pressure {what}: a worker takes no new job until its level is normal again"

    @staticmethod
    def _pin_parts(job):
        if job.hold_worker:  # a checkpoint lives on one worker and one device
            return job.hold_worker, (job.ckpt or {}).get("device")
        pin = job.spec.get("pin")
        if not pin:
            return None, None
        worker, _, device = pin.partition(":")
        return worker, device or None

    @staticmethod
    def _device_matches(dev, part):
        if not part:
            return True
        part = part.lower()
        return part in dev.get("name", "").lower() or dev.get("uuid", "").startswith(part)

    def _allowed(self, job):
        """[(worker name, uuid, device)] the job may run on, busy or not: online and healthy, its backend, its
        pin or checkpoint, its sweep's device class, its memory and ceiling (not judged for a resume) and its
        solver revisions (not for a checkpoint, which resumes only where it was written). A worker under
        memory pressure is never allowed, a resume included (_pressed)."""
        out = []
        pinned = self._groups.get(job.group) if job.group else None
        pin_worker, pin_device = self._pin_parts(job)
        for name, w in self.workers.items():
            if not w["online"] or (pin_worker and name != pin_worker) or not self._task_ok(job, w):
                continue
            if self._pressed(w):
                continue
            for uuid_, d in w["devices"].items():
                if not d.get("ok", True) or not self._backend_ok(job, d):  # also for a resume: never crosses
                    continue
                if f"{name}:{uuid_}" in job.avoid:  # an eGPU it lost while open (_fail_card_lost)
                    continue
                if pinned is not None and self.device_class(d) != pinned:
                    continue
                if not self._device_matches(d, pin_device) or (not job.resume and not self._fits(job, w, d)):
                    continue
                if not job.hold_worker and not self._solver_ok(job, d):
                    continue
                out.append((name, uuid_, d))
        return out

    def _idle_slots(self, job):
        """[(worker, uuid)] of the idle devices the job may run on, fastest first, then by name."""
        slots = [
            (d.get("mcells_per_s", 0.0), n, u) for n, u, d in self._allowed(job) if d.get("busy") is None
        ]
        slots.sort(key=lambda s: (-s[0], s[1], s[2]))  # fastest first, then by name for a stable order
        return [(n, u) for _, n, u in slots]

    def _free_at(self, w, dev, now):
        """When busy device `dev` of worker `w` is expected to be free: the sooner of its job's start plus
        that job's expected seconds there (from its estimate and the device's speed) and its start plus the
        worker's time ceiling (the job pauses at its checkpoint or ends there: 2026-12-06, a job without an
        estimate otherwise counted as busy forever). None when neither is known or both have passed (the
        estimate was wrong, or the job is stopping): the device is then not counted on to free soon."""
        running = self.jobs.get(dev.get("busy"))
        if running is None or running.state != "running" or running.started is None:
            return None
        ends = []
        need = self._need_seconds(running, dev)
        if need is not None and running.started + need >= now:  # overdue: its estimate was wrong
            ends.append(running.started + need)
        ceiling = self._ceiling(w, dev)
        if ceiling and running.started + ceiling * 60 >= now:
            ends.append(running.started + ceiling * 60)
        return min(ends) if ends else None

    def _too_slow(self, allowed, slot):
        """Why a solve without an estimate waits instead of taking idle `slot` (worker, uuid): a device it
        may use (busy or not) is more than max_slowdown times faster (dry runs and tasks never reach here).
        "" when it may take the slot: the rule is off, a speed is unknown, or no allowed device is that much
        faster (a pin or a checkpoint already leaves only its own device; a slow device that is the only one
        online is taken)."""
        if self.max_slowdown <= 0:
            return ""
        idle = self.workers[slot[0]]["devices"][slot[1]]
        speed = idle.get("mcells_per_s", 0.0)
        fast_w, _, fast = max(allowed, key=lambda a: a[2].get("mcells_per_s", 0.0))
        top = fast.get("mcells_per_s", 0.0)
        if speed <= 0 or top <= self.max_slowdown * speed:
            return ""
        # the pin that reaches the slow device: a CPU slot by its uuid, a GPU by the first word of its name
        word = "cpu" if self._is_cpu(idle) else (idle.get("name", "").split() or [slot[1]])[0]
        return (
            f"no estimate: waiting for {fast_w} ({fast.get('name', '')}) rather than take {slot[0]} "
            f"({idle.get('name', '')}), {top / speed:.0f} times slower; send it with an estimate (no "
            f"--no-estimate, and a local dry run that works) so the farm can weigh the two, or pin it with "
            f"--device {slot[0]}:{word}"
        )

    def _place(self, job, now):
        """(slot, note) for the job now, or (None, "") when it waits. A job with an estimate goes to the idle
        device where it would finish soonest, and waits instead when a busy device it may use would free up
        and finish it sooner still (the reason is kept in _held_back). A job without an estimate (or on
        devices whose speed nobody has measured) takes the fastest idle device, as before soonest-finish,
        unless a device it may use is more than max_slowdown times faster: it then waits (_too_slow)."""
        allowed = self._allowed(job)
        idle = [(n, u, d) for n, u, d in allowed if d.get("busy") is None]
        if not idle:
            return None, ""
        need = {u + "@" + n: self._need_seconds(job, d) for n, u, d in allowed}
        if any(need[u + "@" + n] is None for n, u, _ in idle):
            slot = self._idle_slots(job)[0]
            # an estimate but no speed measured, a dry run (no steps) or a task (a build or a script, whose
            # time Mcells/s says nothing about): the fastest idle device, as before
            if job.spec.get("estimate") or job.spec.get("dry_run") or is_task(job.spec):
                return slot, ""
            why = self._too_slow(allowed, slot)
            if why:
                self._held_back[job.id] = why
                return None, ""
            return slot, ""
        finish = sorted((now + need[u + "@" + n], -d.get("mcells_per_s", 0.0), n, u, d) for n, u, d in idle)
        best_at, _, best_w, best_u, best_d = finish[0]
        sooner = None
        for n, u, d in allowed:
            free = self._free_at(self.workers[n], d, now) if d.get("busy") is not None else None
            if free is not None and need[u + "@" + n] is not None:
                free += self._behind.get((n, u), 0.0)  # after the jobs already waiting for it
                done = free + need[u + "@" + n]
                if done < best_at and (sooner is None or done < sooner[0]):
                    sooner = (done, free, n, u, d)
        if sooner is not None:
            _, free, n, u, d = sooner
            self._behind[(n, u)] = self._behind.get((n, u), 0.0) + need[u + "@" + n]
            self._held_back[job.id] = (
                f"waiting for {n} ({d.get('name', '')}), which frees in about {self._minutes(free - now)} "
                "min "
                f"and finishes it sooner than {best_w} ({best_d.get('name', '')}) would, in about "
                f"{self._minutes(best_at - now)} min"
            )
            return None, ""
        busy = [d for _, _, d in allowed if d.get("busy") is not None]
        notes = []
        if busy and any(d.get("mcells_per_s", 0.0) > best_d.get("mcells_per_s", 0.0) for d in busy):
            notes.append(
                f"on {best_w} ({best_d.get('name', '')}): finishes soonest, in about "
                f"{self._minutes(best_at - now)} min (a faster device is busy for longer)"
            )
        ceiling = self._over_ceiling(job, self.workers[best_w], best_d)
        if ceiling is not None:  # it fits only because it can pause (_fits)
            minutes = self._minutes(need[best_u + "@" + best_w])
            notes.append(
                f"needs about {minutes} min, over the ceiling of {ceiling:g} min on {best_w}: it pauses at a "
                f"checkpoint there; continue it with emfdtd-farm resume {job.id}"
            )
        return (best_w, best_u), "; ".join(notes)

    @staticmethod
    def _minutes(seconds):
        """Whole minutes for a reason text, at least 1."""
        return max(1, round(seconds / 60))

    def _expected(self, job):
        """The job's expected seconds on the fastest device it may use (busy or not), or None if unknown."""
        if job.spec.get("dry_run"):
            return 0.0  # a dry run prepares the model only: always a quick check
        needs = [n for n in (self._need_seconds(job, d) for _, _, d in self._allowed(job)) if n is not None]
        return min(needs) if needs else None

    def _early(self, job, now):
        """True when the job goes ahead of its owner's other jobs: a quick check, or a longer job that has
        waited more than long_wait_s (it keeps its place: quick checks never starve it)."""
        if now - job.created > self.long_wait_s:
            return True
        if self.quick_s <= 0:  # serve --quick-minutes 0: no quick checks at all
            return False
        need = self._expected(job)
        return need is not None and need <= self.quick_s

    def _quick_note(self, job, now):
        """'quick check: ahead of N longer jobs' for a quick check that goes ahead of older jobs of its owner
        that are not, else ""."""
        if not self._early(job, now) or now - job.created > self.long_wait_s:
            return ""
        behind = sum(
            1
            for j in self.jobs.values()
            if j.state == "queued" and j.owner == job.owner and j._seq < job._seq and not self._early(j, now)
        )
        if not behind:
            return ""
        return f"quick check: ahead of {behind} longer job" + ("s" if behind > 1 else "")

    def _pick_job(self, now=0.0):
        """(job, slot, note) for the next job to start, or None. Fair share first: the owner served least so
        far; within an owner its quick checks (and long jobs that waited past long_wait_s), then the rest,
        each oldest first."""
        queued = [j for j in self.jobs.values() if j.state == "queued"]
        self._held_back, self._behind = {}, {}  # each pass walks every queued job again
        order = sorted(
            queued, key=lambda j: (self._served.get(j.owner, 0), 0 if self._early(j, now) else 1, j._seq)
        )
        for job in order:
            slot, note = self._place(job, now)
            if slot:
                ahead = self._quick_note(job, now)
                return job, slot, "; ".join(x for x in (ahead, note) if x)
        return None

    # --- results ------------------------------------------------------------------------------

    def _live(self, job_id, lease):
        job = self.jobs.get(job_id)
        return job if job and job.state == "running" and job.lease == lease else None

    def progress(self, job_id, lease, line):
        job = self._live(job_id, lease)
        if job:
            job.progress = line[-200:]
            m = SOLVER_PROGRESS.match(line)
            if m:
                job.percent = min(100, int(m.group(2)))
                if job.stepping_host_at is None:
                    job.stepping_host_at = (self.workers.get(job.worker) or {}).get("host_at", 0.0)
        return job is not None

    def finish(self, job_id, lease, files, now):
        """Record a result. False (and nothing changes) if the lease is no longer the job's current one."""
        job = self._live(job_id, lease)
        if not job:
            return False
        self._release_device(job)
        self._drop_checkpoint(job)
        job.state, job.files, job.finished, job.lease = "done", dict(files), now, None
        job.resume = False
        if job.reason and job.reason == getattr(job, "_note", ""):
            job.reason = ""  # where and why it was placed is no news once it is done
        return True

    def fail(self, job_id, lease, reason, now, retry=False, memory=False, card_lost=False):
        """The worker reports a failed run. `retry` queues the job again (until MAX_ATTEMPTS); `memory` says
        the worker stopped it at critical memory pressure (docs/farm.md "Memory pressure"): the machine, not
        the job, failed, so the attempt is given back (two such episodes could otherwise fail it for good).
        `card_lost` says the run lost its eGPU while it had it open, with no checkpoint to pause at
        (_fail_card_lost)."""
        job = self._live(job_id, lease)
        if not job:
            return False
        if card_lost and retry and not job.guard:
            self._fail_card_lost(job, reason, now)
            return True
        if memory and retry:
            if self._memory_limit(job, now):
                return True
            job.attempts = max(0, job.attempts - 1)
        if job.guard and job.resume and reason.startswith(CHECKPOINT_REFUSED):
            # the card guard stopped this run first: a refused checkpoint would start the job again from step
            # 0 on any worker, so the guard's stop decides (paused for its owner; a resume that is refused
            # again then starts it over, its owner's call). A retry goes to _requeue, which settles it the
            # same way.
            self._settle_guard(job, now, reason)
            return True
        if job.resume and reason.startswith(CHECKPOINT_REFUSED):
            # the worker could not continue from the checkpoint (damaged, or the setup changed): start again
            self._release_device(job)
            self._drop_checkpoint(job)
            job.state, job.lease, job.worker, job.device, job.resume = "queued", None, None, None, False
            job.attempts = max(0, job.attempts - 1)
            job.reason = reason + "; starting again from step 0"
            return True
        m = TIME_LIMIT.match(reason)
        if m:
            w = self.workers.get(job.worker)
            if w and job.device != CPU_DEVICE:  # what an old GPU worker allows; a CPU slot's worker says it
                limit = float(m.group(1))
                w["learned"] = min(limit, w["learned"]) if w.get("learned") else limit
            reason = (
                f"{reason} on {job.worker} (its ceiling). Raise the ceiling on that machine "
                "(emfdtd-farm agent configure --max-minutes N) or send the job to a faster/longer-allowed "
                "worker with --device."
            )
        if retry:
            self._requeue(job, now, reason)
        else:
            self._release_device(job)
            self._drop_checkpoint(job)
            job.state, job.reason, job.finished, job.lease = "failed", reason, now, None
            job.resume = False
        return True

    def _fail_card_lost(self, job, reason, now):
        """A run that lost its eGPU while it had it open, with no checkpoint to pause at (docs/farm.md, "An
        eGPU lost while open"). That card is marked not ok here too (the worker's heartbeat said so before its
        report; this keeps it so if that heartbeat was lost), and the job never goes back to it by itself
        (job.avoid), not even after a person re-enables it. It is queued again for any other device that fits
        it now (an attempt, as any retry: a solver fault on eGPUs fails the job after MAX_ATTEMPTS and stands
        down at most one more card); with none (a job pinned to that card), it fails without a retry, saying
        so first (the worker's reason, with the re-enable command, follows)."""
        w = self.workers.get(job.worker) or {}
        dev = w.get("devices", {}).get(job.device)
        if dev is not None:
            dev["ok"] = False
        pair = f"{job.worker}:{job.device}"
        if pair not in job.avoid:
            job.avoid.append(pair)
        if self._allowed(job):
            self._requeue(job, now, reason)
            return
        self._release_device(job)
        self._drop_checkpoint(job)
        job.state, job.finished, job.lease, job.resume = "failed", now, None, False
        head = "no other device fits this job, so it fails (resubmit it once the card is checked): "
        job.reason = (head + reason)[:300]

    def snapshot(self):
        """The jobs as plain data, oldest first, for the coordinator to save."""
        return [
            {f: getattr(j, f) for f in JOB_FIELDS} for j in sorted(self.jobs.values(), key=lambda j: j._seq)
        ]

    def restore(self, rows, now):
        """Load jobs saved by snapshot(). A job that was running has lost its worker (its watchdog killed
        the solver). One that holds a checkpoint waits for that worker and continues from it, and the
        restart is not counted as one of its attempts (as a worker's polite stop is not): it keeps its
        progress, and a coordinator restart is not the job's failure (2026-12-06, two restarts failed a
        coupon run). One without a checkpoint goes back to the queue with its attempt counted, or fails when
        attempts are used up: it starts over, and a job that kept bringing the coordinator down must end.
        Fair-share counters start again from zero."""

        def created(row):
            value = row.get("created")
            return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0

        for row in sorted(
            (r for r in rows if isinstance(r, dict)), key=created
        ):  # a damaged file never stops a start
            try:
                job = Job(
                    row["id"], row["owner"], row["spec"], row["input_sha256"], row["input_bytes"],
                    row.get("label", ""), now, row.get("group"),
                )  # fmt: skip
                job.created = row.get("created", now)
                job.state = row["state"]
                job.attempts = int(row.get("attempts", 0))
                job.memory_stops = int(row.get("memory_stops", 0) or 0)
                job.finished = row.get("finished")
                job.reason = row.get("reason", "")
                job.files = row.get("files", {})
                ck = row.get("ckpt")
                if (
                    isinstance(ck, dict)
                    and isinstance(ck.get("worker"), str)
                    and isinstance(ck.get("step"), int)
                ):
                    job.ckpt = {"worker": ck["worker"], "device": ck.get("device"), "step": ck["step"]}
                hw = row.get("hold_worker")
                job.hold_worker = hw if isinstance(hw, str) and job.ckpt else None
                hu = row.get("hold_until")
                job.hold_until = hu if isinstance(hu, (int, float)) and not isinstance(hu, bool) else None
                if job.state == "queued" and job.hold_worker and job.hold_until is not None:
                    # a restart is the coordinator's absence, not the worker's: a timed hold gets hold_s from
                    # now (its worker has not reconnected yet), so a restart never costs a checkpoint
                    job.hold_until = max(job.hold_until, now + self.hold_s)
                job.resume = bool(row.get("resume")) and job.ckpt is not None
                g = row.get("guard")
                job.guard = g[:300] if isinstance(g, str) and g else None
                av = row.get("avoid")
                job.avoid = [a[:200] for a in av if isinstance(a, str)][:16] if isinstance(av, list) else []
                rl = row.get("run_limit")
                job.run_limit = (
                    rl if isinstance(rl, (int, float)) and not isinstance(rl, bool) and rl > 0 else None
                )
            except (KeyError, TypeError, ValueError):
                continue  # a damaged row is skipped, never fatal
            job._seq = next(self._order)
            if job.state == "running":
                if job.ckpt:
                    job.worker = job.ckpt[
                        "worker"
                    ]  # so _requeue can hold the job for the worker's checkpoint
                    job.attempts = max(0, job.attempts - 1)  # the restart is not the job's attempt
                self._requeue(job, now, "the coordinator restarted")
            self.jobs[job.id] = job

    def forget_finished(self, older_than, now):
        """Drop records of jobs that ended more than `older_than` seconds ago. Returns their ids."""
        old = [
            j.id
            for j in self.jobs.values()
            if j.state in ("done", "failed", "cancelled")
            and j.finished is not None
            and now - j.finished > older_than
        ]
        for job_id in old:
            del self.jobs[job_id]
        return old

    # --- views --------------------------------------------------------------------------------

    def listing(self, owner=None):
        """Jobs for status. An owner sees only their own."""
        return [j.public() for j in self.jobs.values() if owner is None or j.owner == owner]

    def device_listing(self):
        """The farm's devices for `queue` and the Farm tab. A worker's CPU slot is listed before its GPUs (the
        window's "Solved on" line takes a worker's last row: a GPU job then names the GPU)."""
        out = []
        for name, w in self.workers.items():
            for uuid_, d in sorted(w["devices"].items(), key=lambda kv: not self._is_cpu(kv[1])):
                out.append(
                    {
                        "worker": name,
                        "uuid": uuid_,
                        "name": d.get("name", ""),
                        "driver": d.get("driver", ""),
                        "mcells_per_s": d.get("mcells_per_s", 0.0),
                        # None: the worker did not say (an older worker)
                        "solver_rev": d.get("solver_rev"),
                        "solver_dirty": d.get("solver_dirty"),
                        "agent_rev": d.get("agent_rev"),
                        "agent_dirty": d.get("agent_dirty"),
                        # None: the worker has not said (an old worker)
                        "ceiling_minutes": self._ceiling(w, d),
                        "kind": "cpu" if self._is_cpu(d) else "gpu",
                        # vulkan, tinygpu (an eGPU on a Mac) or cpu; None: the worker did not say (older)
                        "backend": d.get("backend"),
                        "state": "offline" if not w["online"] else "busy" if d.get("busy") else "idle",
                        "ok": d.get("ok", True),
                        # None, or why its worker stood it down and how to re-enable it (queue, the Farm tab)
                        "stood_down": d.get("stood_down"),
                    }
                )
                if self._is_cpu(d) and "task" in w.get(
                    "features", ()
                ):  # only then: every other row unchanged
                    out[-1]["task"] = True
                    out[-1]["capabilities"] = sorted(w.get("capabilities", ()))
        return out
