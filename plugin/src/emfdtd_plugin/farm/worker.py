"""The worker: dials out to the coordinator (it never listens), offers the GPUs the user chose, and runs jobs.

It runs one fixed solver binary with an argument list it builds itself from a validated job record
(jobs.py), in a private folder per job, with a time limit, a scrubbed environment and a process group it can
kill. Files go over their own connections. If the coordinator or the network goes away it reconnects with
backoff; any job it was running is the coordinator's to requeue.
"""

import asyncio
import collections
import concurrent.futures
import contextlib
import json
import os
import random
import re
import shutil
import signal
import ssl
import stat
import statistics
import subprocess
import sys
import time
import uuid
from pathlib import Path

from . import (
    audit,
    config,
    diskspace,
    hostmem,
    jobs,
    memguard,
    netdiag,
    pki,
    policy,
    preflight,
    procs,
    protocol,
    solver_rev,
    store,
    tasks,
)

# A row of `emfdtd --list-devices` as text: a Vulkan version, or "backend tinygpu" for an NVIDIA eGPU on a Mac
# (docs/tinygpu.md). The worker itself reads the JSON form (list_devices); this reads the text a person
# pastes,
# and the stub solver's text in the tests.
DEVICE_LINE = re.compile(
    r"^(?P<index>\d+|-)\s{2}(?P<name>.+?)\s{2}uuid (?P<uuid>[0-9a-f]*)\s{2}(?P<kind>\S+)\s{2}"
    r"(?P<mem>[\d.]+) GiB\s{2}(?:vulkan (?P<major>\d+)\.(?P<minor>\d+)|backend (?P<backend>tinygpu))"
    r"\s{2}driver (?P<driver>.*?)"
    r"(?P<unusable>\s{2}\((?:below Vulkan 1\.2: not usable|run the TinyGPU setup first)\))?$"
)
# How a worker runs a device: the solver's Vulkan back end, the TinyGPU back end (an NVIDIA eGPU on a Mac), or
# the CPU slot. Anything else a worker or a solver sends is not one of these and is dropped.
BACKENDS = ("vulkan", "tinygpu", "cpu")
PROGRESS_PERCENT = re.compile(r"^progress: \d+ steps, about (\d{1,3})%")
SPEED = re.compile(r"in ([\d.]+) s \(([\d.]+) Mcells/s\)")  # the solver's end-of-run line
MIN_RATE_RUN_S = 180.0  # a shorter run is mostly setup: it does not say how fast the device is
RATE_HISTORY = 5  # the device speed is the median of this many recent full runs
ESTIMATE_MB = re.compile(r"estimate:.*?(\d+(?:\.\d+)?) (MB|GB)")
CKPT_LINE = re.compile(r"^checkpoint: step (\d+) written")  # the solver's line after each checkpoint
PAUSED_LINE = re.compile(r"^paused: checkpoint at step (\d+)")
MAX_LOG_BYTES = 5 * 1024 * 1024
# A failed or unusual run's output, kept on the worker (docs/farm.md, "A failed run's whole output"): the
# job's reason carries about 200 characters and its folder (run.log, which keeps the first MAX_LOG_BYTES, not
# the last) is removed after a failure, which on 2027-01-01 hid the real error of an eGPU that would not open
# (a GSP "Timeout waiting for RPC response" and the card leaving the bus, some KB before the last line). The
# last FAILED_LOG_BYTES of the output go to FAILED_RUNS_DIR/<job>.log in the work folder, mode 0600 (it may
# name the card), never returned with results; only the newest FAILED_LOG_KEEP such files stay. 256 KiB is
# thousands of solver lines (a helper traceback is a few KB), and 50 files are at most 12.5 MiB of the work
# folder's disk; the agent settings failed_log_kb and failed_log_keep change them.
FAILED_RUNS_DIR = "failed-runs"
FAILED_LOG_BYTES = 256 * 1024
FAILED_LOG_KEEP = 50
WEDGE_SAID_WITH_NOTE = 60  # the helper's words in a failed open's reason when the note to its file follows
FAILED_LOG_NAME = re.compile(r"^[0-9a-f]{32}\.log$")  # a job id (store.JOB_ID) + .log: the only files pruned
MAX_TASK_LOG_BYTES = (
    16 * 1024 * 1024
)  # a task job's log (a whole build's output); task.json says if it was cut
PROGRESS_EVERY = 2.0
CHECKPOINT_WAIT_S = 60.0  # how long a solver asked to pause gets to write its checkpoint before it is killed
REAP_WAIT_S = 10.0  # how long a run's cleanup waits for each killed process, on top of its grace (_reap)
# A new run of a job whose earlier run on this worker is still ending waits this much longer than the
# cleanup's own bound (REAP_WAIT_S plus the eGPU's grace) before it gives up: the margin covers the earlier
# run's last messages (to a closed connection, which fail at once) and the removal of its folder
# (_earlier_runs_wait_s).
EARLIER_RUN_MARGIN_S = 15.0
CHECKPOINT_EVERY_RANGE = (10.0, 3600.0)  # seconds between checkpoints: the offer's value is clamped to this
RETENTION_S = 7 * 24 * 3600  # job folders (and so checkpoints) are kept this long
MAX_CHECKPOINTS_IN_HELLO = 64
EXIT_PAUSED = 75  # the solver's exit status after it wrote a checkpoint at a pause request
# An eGPU that will not open (docs/tinygpu.md, "Recovering a card that will not open"): tinygrad's words when
# a TinyGPU card is wedged, which the device check (an IOKit scan that opens nothing) cannot see. The first
# time, the worker takes the device offline for WEDGE_RETRY_S and the job goes back to the queue. Measured
# 2026-12-26: a helper killed mid-kernel left the RTX unopenable for 4.3 to 6.3 min
# (out/tinygpu-phase6-20261226) and up to 656 s (out/tinygpu-watchdog-20261226/recovery.log); 15 minutes
# covers both with room.
WEDGE_MARKERS = ("No interface for NV",)
WEDGE_RETRY_S = 15 * 60.0
# That wait is kept in the work folder ({device uuid: epoch seconds when it is offered again}), beside
# STAND_DOWN_FILE: a worker that reconnects or an agent that restarts inside it would otherwise offer the card
# at once (its hello listed every recorded device as ok and the coordinator places jobs right after a hello),
# and a second failed open stands the card down, which then needs a power cycle
# (out/resource-audit-20261228/pr-c/DISK-GATING-DESIGN.md, D15).
WEDGE_FILE = "wedged.json"
# The second failed open in a row stands the device down until a person re-enables it (STAND_DOWN_HOW), with
# no timer: every failed open leaves one more TinyGPU driver process behind, and a Blackwell card left unable
# to reopen did not recover by waiting, only by a power cycle of its enclosure (reported: tinygrad PR 18199
# and the deacix field notes, out/tinygpu-multi-20261226/PLAN.md, A4). Kept in the work folder (not the agent
# configuration), so an agent restart does not offer the card again.
STAND_DOWN_AFTER = 2
STAND_DOWN_FILE = "stood_down.json"
STAND_DOWN_LOCK = (
    "stood_down.json.lock"  # stand_down_lock: the worker's and enable_device's changes, one at a time
)
STAND_DOWN_HOW = (
    "switch its enclosure off and on, then re-enable it: emfdtd-farm agent configure --enable-device {uuid}"
)
# The card guard (docs/tinygpu.md, "Card guard"; the solver's src/app/card_guard.cpp): a run it stops ends
# with exit 77 and, on stderr, the marker line "emfdtd card-guard: rule=R<n> [watts_x10=N] [degc_x10=N]
# [temp_only=1] [before_open=1]" (integers only, docs/lessons.md 63), then one line for people starting "CARD
# GUARD ". The worker decides from the exit status and the marker's integers only; the people's line is
# carried as text (an R0 refusal's cause is in it). A warning's marker starts "emfdtd card-guard-warning:" and
# changes nothing. Any other report (exit 77 with no well-formed marker, or a marker with another exit status)
# is a STOP too: the guard fails closed, so the farm does as well.
EXIT_CARD_GUARD = solver_rev.EXIT_CARD_GUARD
GUARD_PREFIX = "emfdtd card-guard:"
GUARD_MARKER = re.compile(r"^emfdtd card-guard: rule=R(\d{1,3})((?: [a-z_][a-z0-9_]{0,31}=-?\d{1,12})*)\s*$")
GUARD_TEXT_PREFIX = "CARD GUARD "
GUARD_MARKER_CHARS = 80  # a real marker is at most about 80 characters; a longer line is cut in reasons
# What a stood-down device needs before a person re-enables it: after a STOP (or a malformed report, taken as
# one) the card may still be powered, and software cannot see a melting plug (docs/hazards.md, H6a); after a
# refusal before the card opened, only the cause the solver named.
GUARD_HOW = (
    "switch the enclosure OFF and check the power plug, then re-enable it: emfdtd-farm agent configure "
    "--enable-device {uuid}"
)
GUARD_REFUSED_HOW = "fix that, then re-enable it: emfdtd-farm agent configure --enable-device {uuid}"
# The TinyGPU helper's own marker at its close (rule R7, tinygpu_helper/power_page.py close_alarm;
# docs/tinygpu.md "Card sensors"): on a GB20x card whose GSP stays running at exit, the shared data page was
# not confirmed stopped, or bus mastering not confirmed off, at the close. That fails the card's close: the
# helper exits 71, so emfdtd prints no card-closed line (its own exit status stays 0 for a finished run).
# The worker judges such a run a lost card whatever its exit status and card lines, even with no card-open
# line (fail closed; the 2026-12-31 review, D2): stood down by the lost-card path (_card_lost,
# _note_card_lost) with R7's advice (GUARD_CLOSE_HOW) instead of LOST_HOW, and the job pauses at its
# checkpoint or goes to another device (_lost_end), its results not delivered. Only a well-formed marker with
# rule R7 and a "close" integer is this; any other R7 line is an ordinary report. The number is the helper's
# power_page.CLOSE_RULE (a plugin scenario pins the two).
GUARD_CLOSE_RULE = 7
GUARD_CLOSE_HOW = (
    "its GSP stays running and its shared data page may still be written: switch the enclosure OFF, then "
    "re-enable it: emfdtd-farm agent configure --enable-device {uuid}"
)


def _is_close_marker(line):
    """Whether `line` is the TinyGPU helper's close marker: GUARD_MARKER with rule GUARD_CLOSE_RULE and a
    close=N field (integers only, docs/lessons.md 63)."""
    m = GUARD_MARKER.match(line)
    if not m or int(m.group(1)) != GUARD_CLOSE_RULE:
        return False
    return any(t.partition("=")[0] == "close" for t in m.group(2).split())


def _close_code(line):
    """The close=N integer of a close marker `line` (_is_close_marker), the part of the close that failed."""
    fields = dict(t.partition("=")[::2] for t in GUARD_MARKER.match(line).group(2).split())
    return int(fields["close"])


# Why a worker whose solver does not name exit 77 on its `--build-info` line offers no eGPU: such a solver has
# no card guard, so nothing would stop a run on a card that draws too much or overheats (docs/hazards.md,
# H6b).
NO_GUARD_WHY = (
    "the pinned solver has no card guard (its --build-info names no exit 77): this worker offers no eGPU "
    "until it runs a solver built with the card guard (docs/tinygpu.md, Card guard)"
)
# An eGPU lost while a run had it open (the user's decision, 2026-12-30; docs/farm.md, "An eGPU lost while
# open"): a power cut, a brownout, the enclosure switched off or a card that stopped answering. A run has the
# card open from the solver's CARD_OPEN_LINE, printed on stderr the moment its TinyGPU helper has accepted
# HELLO, before the engine's setup upload or a checkpoint restore (src/fdtd_tg/helper_process.hpp,
# kCardOpenLine; a plugin scenario checks the two texts are the same), so a loss at any point after it is a
# lost card. Before it, a failure is a failed open (_wedge_check), as before.
CARD_OPEN_LINE = "emfdtd tinygpu: card open"
# The solver's line once its helper acknowledged QUIT and exited with status 0 (kCardClosedLine): after the
# card-open line, no end of the run is clean without it (0, 75, 65, 73 and 143 included), since a card lost
# while the helper gives it back (QUIT, the GSP unload) leaves the solver's exit status as it was.
CARD_CLOSED_LINE = "emfdtd tinygpu: card closed"
# Each eGPU a run has open now, {device uuid: {"job", "pid", "start", "since"}}, written in the work folder
# the moment the card-open line arrives and dropped only once that run's end was judged (_note_card_lost, the
# card guard's end, a solver held after SIGKILL): a worker that exits before judging it (a stop that does not
# wait for a slow solver, a crash) finds it at its next start and stands the device down
# (_stand_down_journaled).
CARDS_OPEN_FILE = "cards_open.json"
# A solver pinned from before that line never prints it: for it, the first line only a stepping engine prints
# counts instead (a fallback, with a window: the engine's setup, a restore and at least 5 s of stepping), in
# the solver's own format: its progress line (every 5 s of stepping, apps/emfdtd/main.cpp), a checkpoint line,
# the TinyGPU wideband kernel line (printed once the engine is built) or a card guard warning.
OPENED_LINES = (
    PROGRESS_PERCENT,
    CKPT_LINE,
    re.compile(r"^GPU step kernel: fdtd_e_disp "),
    re.compile(r"^emfdtd card-guard-warning: "),
)
# The ends that are not a loss once the card is open: finished, paused (a checkpoint), a refused checkpoint,
# no disk room, the card guard (its own path), and 143, the solver's answer to a SIGTERM with no checkpoint
# folder once its helper has closed the card (docs/tinygpu.md, "The eGPU on the farm"). Any other end (a
# failed exit, a signal, a solver that vanished) is the card lost or failed while open: the decision is the
# exit status only, never words in the output (docs/lessons.md 63), whose last lines only name the cause.
EXIT_CHECKPOINT_REFUSED = 65  # RESUME_REFUSED_EXIT below
EXIT_NO_DISK_ROOM = 73
EXIT_SIGTERM_ANSWERED = 143
CLEAN_OPEN_EXITS = (
    0, EXIT_PAUSED, EXIT_CHECKPOINT_REFUSED, EXIT_NO_DISK_ROOM, EXIT_CARD_GUARD, EXIT_SIGTERM_ANSWERED,
)  # fmt: skip
# Why a worker whose solver names only some of the card lines offers no eGPU (_half_card_lines)
HALF_CARD_LINES_WHY = (
    "the pinned solver names only some of the TinyGPU card lines on its --build-info (card_lines=...): a "
    "card lost while it is closed could pass, so this worker offers no eGPU until it runs a solver that "
    "names both (card_lines=open,closed; docs/farm.md, An eGPU lost while open)"
)
# Every TinyGPU card's uuid starts so ("7467" + PCI vendor + device + 4 hex: docs/tinygpu.md, "Which card is
# which"; kCardUuidPrefix in src/fdtd_tg/helper_process.hpp): a corrupt open journal keeps such a device out
# even when devices.json cannot say which devices are eGPUs (_is_egpu)
TINYGPU_UUID_PREFIX = "7467"
# The marker a corrupt open journal leaves (its JSON says why and where the journal was moved): while it is
# there every eGPU is kept out, until a person runs `agent configure --enable-device` (enable_device removes
# it)
JOURNAL_BLOCK_FILE = "cards_open.blocked"
# Why an eGPU behind a lock command is never offered (_tinygpu_wrapped)
TINYGPU_WRAPPED_WHY = (
    "the eGPU has a lock command (device_locks or the worker's lock mode), which would turn the solver's "
    "signals into exit statuses and hide a lost card: give it its own turn, agent configure --device-lock "
    "UUID=none (docs/tinygpu.md, The eGPU on the farm)"
)
# The stand-down record's words; false positives (a solver bug on the eGPU) are accepted: fail closed, and a
# person re-enables the card
LOST_WHY = "lost or failed while a run had it open"
LOST_HOW = (
    "check the enclosure's power and its cable (a power cut, a brownout or the enclosure switched off loses "
    "the card), then re-enable it: emfdtd-farm agent configure --enable-device {uuid}"
)
# Lines that name the cause best, newest first (the helper's and the TinyGPU engine's words): reason only
LOST_CAUSE_HINTS = ("left the bus", "0xffff", "TinyGPU helper", "TinyGPU: ", "tinygpu_helper")


def read_stand_downs(path):
    """{device uuid: {"failures": n, "stood_down": bool, "reason": text, "since": epoch}} from the work
    folder's stood_down.json ({} when missing or unreadable: callers that act on the record use
    load_stand_downs, which says when it cannot be read)."""
    return load_stand_downs(path)[0]


def load_stand_downs(path):
    """(records, problem): the record as read_stand_downs gives it and None, or ({}, why) when the file exists
    but cannot be read, is not JSON, or is not an object of objects ("cannot be read (...)"). A missing file
    is ({}, None). Since the card guard a STOP may be in it, so a caller keeps every eGPU out on a problem
    rather than reading it as empty (fail closed)."""
    try:
        text = Path(path).read_text()
    except FileNotFoundError:
        return {}, None
    except OSError as e:
        return {}, f"cannot be read ({e.strerror or e})"
    try:
        data = json.loads(text)
    except (ValueError, RecursionError) as e:
        return {}, f"cannot be read (not JSON: {str(e)[:80]})"
    if not isinstance(data, dict) or not all(isinstance(v, dict) for v in data.values()):
        return {}, "cannot be read (not a JSON object of device records)"
    return {str(k): dict(v) for k, v in data.items()}, None


class StandDownsUnreadable(Exception):
    """stood_down.json exists but cannot be read (load_stand_downs's problem): it is left as it is, since a
    rewrite would drop the records it may hold."""


class JournalBlockUnrecorded(Exception):
    """A corrupt open journal's block marker (JOURNAL_BLOCK_FILE) could not be written
    (Worker._journal_corrupt): raised out of the worker's start, which then stops, since a block held in
    memory only would be gone at the next start."""


@contextlib.contextmanager
def stand_down_lock(work_root):
    """Serializes the read-merge-write of stood_down.json between the worker and `agent configure
    --enable-device` (an flock on stood_down.json.lock beside it), so neither overwrites a change the other
    made at the same moment (a STOP, a re-enable). Where there is no fcntl (Windows) it takes no lock: the
    writes are still atomic, and the window is a person's command against a worker's write."""
    try:
        import fcntl
    except ImportError:
        yield
        return
    Path(work_root).mkdir(parents=True, exist_ok=True)
    fd = os.open(str(Path(work_root) / STAND_DOWN_LOCK), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def update_stand_downs(work_root, uuid_, entry):
    """Under stand_down_lock: re-reads stood_down.json, sets `uuid_`'s record to `entry` (or drops it for
    None) and writes the file atomically. Returns the records now on disk. Raises StandDownsUnreadable when
    the file cannot be read (left untouched) and OSError when it cannot be written."""
    path = Path(work_root) / STAND_DOWN_FILE
    with stand_down_lock(work_root):
        records, problem = load_stand_downs(path)
        if problem:
            raise StandDownsUnreadable(f"{path} {problem}")
        if entry is None:
            if uuid_ not in records:
                return records
            del records[uuid_]
        else:
            records[uuid_] = dict(entry)
        write_stand_downs(path, records)
        return records


def write_stand_downs(path, data):
    """Writes the record atomically (a worker and `agent configure --enable-device` may both write it: they
    do it through update_stand_downs and enable_device, under stand_down_lock)."""
    write_record(path, data)


def write_record(path, data):
    """Writes `data` as JSON to `path` atomically (a temporary file renamed over it): a reader never sees half
    a file. Raises OSError."""
    path = Path(path)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        with open(str(tmp), "w") as f:
            f.write(json.dumps(data, indent=1, sort_keys=True))
            f.flush()
            _sync(f.fileno())  # the data reaches the disk before the name points at it
        os.replace(str(tmp), str(path))
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()  # a failed write leaves no stray temporary file beside the record
        raise
    # the rename itself, where a folder can be opened (not on Windows, whose os.open refuses a folder)
    with contextlib.suppress(OSError, AttributeError):
        fd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _sync(fd):
    """Asks the system to put the open file's data on the disk. On macOS fsync() only hands it to the drive,
    whose cache can still lose it in a power cut; F_FULLFSYNC asks the drive to write it out (fcntl(2)). Where
    there is no such call (Linux, Windows) it is fsync()."""
    try:
        import fcntl  # not on Windows

        if hasattr(fcntl, "F_FULLFSYNC"):
            fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
            return
    except (ImportError, OSError):
        pass  # a file system without F_FULLFSYNC: fsync below
    os.fsync(fd)


def enable_device(work_root, uuid_):
    """A person's re-enable of a stood-down device: drops its record (its failure count too) from the work
    folder's stood_down.json; the running worker offers it again at its next heartbeat. Returns True when
    there was a record. Under stand_down_lock (a STOP the worker records at the same moment is kept). Raises
    StandDownsUnreadable when the file cannot be read: nothing is re-enabled then (it may hold a STOP)."""
    path = Path(work_root) / STAND_DOWN_FILE
    with stand_down_lock(work_root):
        data, problem = load_stand_downs(path)
        if problem:
            raise StandDownsUnreadable(
                f"{path} {problem}: check every eGPU (a card guard stop may be recorded in it), then repair "
                "or remove the file"
            )
        marker = Path(work_root) / JOURNAL_BLOCK_FILE
        unblocked = False
        if marker.exists():  # a person acted after a corrupt open journal: every eGPU may be offered again
            marker.unlink()
            unblocked = True
        if uuid_ not in data:
            return unblocked
        del data[uuid_]
        write_stand_downs(path, data)
        return True


# A CPU job behind a local CPU queue (cpu_lock_command, e.g. with_cpu_lock.sh) may wait hours for its turn.
# That wait must not count against the job's ceiling, so the queue runs this small launcher, which prints the
# marker (on stderr: a dry run's stdout is its JSON) and then becomes the solver (execv; on Windows it runs it
# and passes its exit status on): the
# ceiling's clock starts at the marker (procs.pump). The worker's own Python runs it, wherever that is.
# Inside the queue's turn it also lowers the solver's --threads (the owner's cpu_threads) to the cores the
# queue granted (EMFDTD_CPU_CORES_GRANTED, which with_cpu_lock.sh sets on every turn: the -c count, or the
# whole budget without -c): a solver built before 2026-12-29 takes an explicit --threads over the grant, and a
# queue shared by core count would then run more threads than it gave out (the 2026-12-28 resource audit,
# 5.1). Only the queue knows the grant, and only once the turn has come. A newer solver caps every request at
# the grant itself (core::resolveThreads; the user's decision, 2026-12-29, option A), so for it this is belt
# and braces; it stays for workers pinned to an older solver. Since this lowers first, that solver sees
# --threads already at the grant and prints no "CPU threads:" line (its summary reads "(--threads)").
CPU_TURN_MARKER = "emfdtd-farm: the CPU queue let this job start"
CPU_TURN_LAUNCHER = (
    "import os, subprocess, sys\n"
    "print(sys.argv[1], file=sys.stderr, flush=True)\n"
    "argv = sys.argv[2:]\n"
    "g = os.environ.get('EMFDTD_CPU_CORES_GRANTED', '')\n"
    "if g.isdigit() and int(g) > 0 and '--threads' in argv:\n"
    "    i = len(argv) - argv[::-1].index('--threads')\n"
    "    if i < len(argv) and argv[i].isdigit() and int(argv[i]) > int(g):\n"
    "        argv[i] = str(int(g))\n"
    "if os.name == 'nt':\n"
    "    sys.exit(subprocess.call(argv))\n"
    "os.execv(argv[0], argv)\n"
)


class WorkerRefused(Exception):
    pass


def _pid_alive(pid):
    """Whether a process `pid` exists (signal 0); a process of another user counts as alive."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def last_words(lines, n=3, limit=200):
    """A failed process's last `n` output lines for a reason, newest first and cut at `limit` characters:
    the solver prints its refusal last (`emfdtd: ...`), after notes that can each be longer than the limit,
    and oldest first the cut fell on the refusal (a wideband job on a GPU worker, 2026-12-26)."""
    return " | ".join(reversed(lines[-n:]))[:limit]


class OutputTail:
    """The last `max_bytes` (UTF-8) of a run's output lines, whole lines only, newest last: what a failed run
    keeps (FAILED_LOG_BYTES). It sees every line, also those past run.log's cap."""

    def __init__(self, max_bytes):
        self.max_bytes = int(max_bytes)
        self.lines = collections.deque()
        self.size = 0
        self.dropped = 0  # lines that fell out at the front

    def add(self, line):
        """Adds one line (its newline counted), dropping the oldest lines while the total is over the cap."""
        n = len(line.encode("utf-8", "replace")) + 1
        self.lines.append(line)
        self.size += n
        while self.size > self.max_bytes and len(self.lines) > 1:
            self.size -= len(self.lines.popleft().encode("utf-8", "replace")) + 1
            self.dropped += 1
        if self.size > self.max_bytes:  # one line longer than the cap: its end is kept
            last = self.lines[-1].encode("utf-8", "replace")[-(self.max_bytes - 1) :]
            self.lines[-1] = last.decode("utf-8", "replace")
            self.size = len(self.lines[-1].encode("utf-8", "replace")) + 1

    def text(self):
        """The kept lines, one per line."""
        return "".join(x + "\n" for x in self.lines)


def failed_log_note(name):
    """What a job's reason or a stand-down record says to point at a failed run's file `name` (relative: the
    worker's folder is not told to the coordinator's clients)."""
    return f" [full output: {FAILED_RUNS_DIR}/{name} on the worker]"


def with_note(reason, note, limit=300):
    """`reason` cut so that it and `note` fit in `limit` characters, `note` last: the cut falls on the end of
    the reason, the solver's cause, which the file `note` names holds in full. No note: the reason cut at
    `limit`, as before."""
    if not note:
        return reason[:limit]
    return reason[: max(0, limit - len(note))] + note


def prune_failed_logs(folder, keep):
    """Removes the oldest failed-run files in `folder` (by modification time) so that at most `keep` remain;
    only files named like a job id + .log (FAILED_LOG_NAME) are counted or removed. Errors are ignored."""
    files = []
    with contextlib.suppress(OSError):
        for p in Path(folder).iterdir():
            if FAILED_LOG_NAME.match(p.name) and p.is_file():
                with contextlib.suppress(OSError):
                    files.append((p.stat().st_mtime_ns, p.name, p))
    files.sort()
    for _, _, p in files[: max(0, len(files) - int(keep))]:
        with contextlib.suppress(OSError):
            p.unlink()


def clamp_limits(offered, caps):
    """The limits a job runs under: the coordinator may tighten the worker's ceilings, never raise them."""
    out = dict(caps)
    for key, cap in caps.items():
        if key == "max_tier":
            want = offered.get(key)
            if want in jobs.TIERS and jobs.TIERS.index(want) < jobs.TIERS.index(cap):
                out[key] = want
        elif key in offered:
            value = offered[key]
            if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value < cap:
                out[key] = value
    return out


def task_settings_problem(on, cpu_slot, commands, capabilities=(), wrapper=(), env=None):
    """Why a worker's task-job settings do not go together, or "" (the agent's settings and the worker use
    this one check): task jobs run on the CPU slot, need a non-empty allow-list of bare program names, and
    nothing of it may be set while task jobs are off."""
    lists = (list, tuple)
    if not isinstance(commands, lists) or not all(
        isinstance(c, str) and jobs.COMMAND.match(c) for c in commands
    ):
        return "task_commands must list bare program names (cmake, ctest, python3), no folders"
    if not isinstance(capabilities, lists) or not all(
        isinstance(c, str) and jobs.CAPABILITY.match(c.lower()) for c in capabilities
    ):
        return "task_capabilities must list short names (msvc, openems, os:windows)"
    if not isinstance(wrapper, lists) or not all(isinstance(a, str) and a for a in wrapper):
        return "task_wrapper must be a list of words (a command that runs what follows it)"
    if env is not None and not (
        isinstance(env, dict) and all(isinstance(k, str) and k and isinstance(v, str) for k, v in env.items())
    ):
        return "task_env must map variable names to text"
    if not on:
        return (
            "task_commands, task_capabilities, task_wrapper and task_env are for a worker with task_jobs on"
            if (commands or capabilities or wrapper or env)
            else ""
        )
    if not cpu_slot:
        return "task jobs run on the CPU slot: turn on cpu_slot too"
    if not commands:
        return "task jobs need task_commands: the programs a job may start (an empty list would allow none)"
    return ""


CHECKPOINT_REFUSED = (
    "checkpoint refused:"  # scheduler.CHECKPOINT_REFUSED: the coordinator starts the job again
)
# How the solver refuses a checkpoint it cannot use (since 2026-12-29; docs/checkpoint.md): exit status 65
# and this line. Before, the worker took any failure of a resume with the word "checkpoint" in its last three
# lines for a refusal and started the job again from step 0, and a disk refusal ("checkpoints 3 x ...") or
# the solver's own "resuming from the checkpoint at step N" line read that way too (the 2026-12-28 resource
# audit).
RESUME_REFUSED_EXIT = 65
RESUME_REFUSED_LINE = "emfdtd: checkpoint refused: "
# A solver from before that refused with exit status 1 and this line (Store::load's text, the only refusal
# that names itself): such a solver is still pinned on a worker until its next build.
OLD_RESUME_REFUSED_LINE = "emfdtd: no checkpoint can be resumed in "


def resume_refusal(code, lines):
    """The solver's refusal line when a resumed run ended because the solver refused its checkpoint (exit 65
    and RESUME_REFUSED_LINE; an older solver's exit 1 and OLD_RESUME_REFUSED_LINE), else None: any other
    failure of a resume (a full disk, a lost device) is a failure, not a reason to start again from step 0. An
    older solver's refusal from inside the restore (another grid, CPML or format) is then a failure as well:
    the job fails, and `emfdtd-farm restart JOB` starts it again."""
    want = {RESUME_REFUSED_EXIT: RESUME_REFUSED_LINE, 1: OLD_RESUME_REFUSED_LINE}.get(code)
    if want is None:
        return None
    return next((x for x in reversed(lines[-6:]) if x.startswith(want)), None)


# The farm's file work (unpacking a source archive, packing outputs) runs on a pool of its own this size, not
# on Python's default pool (up to 32 threads): two jobs' file work at once is enough, and more only competes
# for the disk with the solver (the 2026-12-28 resource audit, 5.2).
FILE_THREADS = 2
# A task job's build tree (builds/NAME: the source and its kept build folder) not used for this long is
# removed when the worker connects; the next job of that build starts from a clean tree. Before 2026-12-29
# none was ever removed (the 2026-12-28 resource audit, 3.4).
BUILD_RETENTION_S = 14 * 24 * 3600


def rotate_log(path, stream, limit=None):
    """Rotate the agent's log while the worker writes it: when the file `stream` writes to is `path` and is
    over `limit` bytes (default diskspace.LOG_ROTATE_BYTES), copy it to PATH.1 and empty it in place. In
    place, not by a rename: the worker's stdout and stderr are the descriptor `agent start` opened, so a
    renamed file would go on growing. After the truncation the descriptor is moved to the start (POSIX opens
    it in append mode, so that changes nothing there; Windows hands a child no append flag, so without it the
    next line would land at the old size, after a hole). Returns True when it rotated. Before 2026-12-29 the
    log was rotated only at `agent start` (the 2026-12-28 resource audit, 3.3)."""
    limit = diskspace.LOG_ROTATE_BYTES if limit is None else limit
    try:
        fd = stream.fileno()
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size <= limit:
            return False
        disk = os.stat(str(path))
        if (disk.st_dev, disk.st_ino) != (st.st_dev, st.st_ino):
            return False  # stdout is not that file (a worker started by hand)
        stream.flush()
        # A line written between the copy and the truncation is lost: only this worker writes the log, from
        # its event loop, which runs nothing else meanwhile; a thread's print in that window (rare: file work
        # does not print) would be the one loss. There is no log lock to take.
        shutil.copyfile(str(path), str(path) + ".1")
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        return True
    except (OSError, ValueError, AttributeError):
        return False


class DeviceGone(Exception):
    pass


def _report_sweep(task):
    """The build sweep's task ended: a failure is a log line (the sweep is housekeeping; the worker goes on),
    not an exception nobody retrieves."""
    if not task.cancelled() and task.exception() is not None:
        print(f"worker: removing old build trees failed: {task.exception()!r}", flush=True)


class JobCancelled(Exception):
    pass


def parse_devices(text):
    """Devices from the text of `emfdtd --list-devices` (each with its backend; a TinyGPU row has Vulkan
    0.0)."""
    out = []
    for line in text.splitlines():
        m = DEVICE_LINE.match(line.strip())
        if not m:
            continue
        tinygpu = m["backend"] == "tinygpu"
        out.append(
            {
                "name": m["name"],
                "uuid": m["uuid"],
                "discrete": m["kind"] == "discrete",
                "memory_bytes": int(float(m["mem"]) * (1 << 30)),
                "vulkan": (0, 0) if tinygpu else (int(m["major"]), int(m["minor"])),
                "driver": m["driver"],
                "usable": m["unusable"] is None and m["uuid"] != "",
                "backend": "tinygpu" if tinygpu else "vulkan",
            }
        )
    return out


def _last_document(text):
    """The JSON object the solver printed last in `text` (a lock command may print its own lines first, on the
    same stdout: with_gpu_lock.sh does), or None. The solver's document starts with a line that is "{"."""
    lines = text.splitlines()
    for i in range(len(lines) - 1, -1, -1):
        if not lines[i].startswith("{"):
            continue
        try:
            doc = json.loads("\n".join(lines[i:]))
        except ValueError:
            continue
        if isinstance(doc, dict):
            return doc
    return None


def parse_device_document(text):
    """Devices from `emfdtd --list-devices --json` (docs/cli-json.md), in the shape devices.json keeps:
    {name, uuid, discrete, memory_bytes, vulkan [major, minor], driver, usable, backend}. A row without a
    backend is a Vulkan one (a solver older than the field); a backend this worker does not know is dropped.
    Raises ValueError when there is no device document in `text` (the error document's message is kept)."""
    doc = _last_document(text)
    if doc is None:
        raise ValueError("the solver printed no device list: " + text.strip()[-200:])
    if not isinstance(doc.get("devices"), list):
        raise ValueError("the solver could not list devices: " + str(doc.get("error", doc))[:200])
    out = []
    for row in doc["devices"]:
        if not isinstance(row, dict):
            continue
        backend = row.get("backend") or "vulkan"
        if backend not in ("vulkan", "tinygpu"):
            continue
        vk = row.get("vulkan") if isinstance(row.get("vulkan"), list) and len(row["vulkan"]) == 2 else [0, 0]
        uuid_ = str(row.get("uuid") or "").lower()
        mem = row.get("memory_bytes")
        out.append(
            {
                "name": str(row.get("name") or ""),
                "uuid": uuid_,
                "discrete": row.get("discrete") is True,
                "memory_bytes": int(mem)
                if isinstance(mem, (int, float)) and not isinstance(mem, bool)
                else 0,
                "vulkan": [int(vk[0]), int(vk[1])],
                "driver": str(row.get("driver") or ""),
                "usable": row.get("usable") is True and uuid_ != "",
                "backend": backend,
            }
        )
    return out


def device_backend(device):
    """A recorded device's backend: what it says, else "vulkan" (devices.json recorded before backends)."""
    backend = device.get("backend") if isinstance(device, dict) else None
    return backend if backend in BACKENDS else "vulkan"


def carry_speeds(speed, rates, recorded):
    """Moves (in place) each TinyGPU speed and its rates from an old-scheme uuid ("7467" + vendor + device +
    "0000", none of `recorded`) to the single recorded uuid with the same first 12 hex digits that has no
    speed yet; returns {old: new} for what moved."""
    moved = {}
    for old in [u for u in speed if u.startswith("7467") and len(u) == 16 and u.endswith("0000")]:
        if old in recorded:
            continue
        new = [u for u in recorded if u[:12] == old[:12] and u != old and u not in speed]
        if len(new) == 1:
            speed[new[0]] = speed.pop(old)
            if old in rates:
                rates[new[0]] = rates.pop(old)
            moved[old] = new[0]
    return moved


# The fields of a device record (parse_device_document's shape) that a GPU recorded again under a new uuid
# takes from the live listing (_rekey); anything else in its row stays.
DEVICE_RECORD_KEYS = ("uuid", "name", "discrete", "memory_bytes", "vulkan", "driver", "usable", "backend")
REKEY_BY_HAND = 'docs/farm.md, "A Vulkan GPU whose uuid changed"'
# The kinds of Vulkan GPU the worker may record again by look (agent setting rerecord_kinds): "integrated" is
# any GPU that is not discrete (the M1 Pro's KosmicKrisp device, whose uuid changed at each of three reboots
# on 2027-01-01), "discrete" a card. Only integrated by default: a machine has one integrated GPU, while two
# identical cards (one offered, one left out on purpose) look the same, so a lost card would be replaced by
# its twin; discrete cards are assumed to keep their uuid across restarts (not checked on the Intel Mac's
# Radeon).
REKEY_KINDS = ("integrated", "discrete")
REKEY_KINDS_DEFAULT = ("integrated",)


def device_kind(device):
    """ "discrete" for a discrete GPU, else "integrated" (any other kind: integrated, virtual, CPU-like)."""
    return "discrete" if device.get("discrete") else "integrated"


def rekey_candidates(recorded, live, recorded_uuids, kinds=REKEY_KINDS_DEFAULT):
    """The live devices that may be the recorded Vulkan GPU `recorded` under a new uuid (a driver that gives a
    GPU another uuid at each boot: docs/farm.md, "A Vulkan GPU whose uuid changed"): usable, backend vulkan,
    the same name, driver text and kind (discrete or not) as the record, and a uuid that no recorded device
    has (`recorded_uuids`: a device recorded under its own uuid is that device, not this one). [] for a
    recorded row that is not a Vulkan GPU: an eGPU's uuid comes from its hardware identity, so it is never
    matched by look (docs/tinygpu.md, "Which card is which"), and for a kind not in `kinds` (REKEY_KINDS: a
    discrete card only when the owner allows it, since two identical cards look the same)."""
    if device_backend(recorded) != "vulkan" or device_kind(recorded) not in kinds:
        return []
    return [
        d
        for d in live
        if d.get("usable")
        and device_backend(d) == "vulkan"
        and d.get("uuid")
        and d["uuid"] not in recorded_uuids
        and d.get("name") == recorded.get("name")
        and d.get("driver") == recorded.get("driver")
        and bool(d.get("discrete")) == bool(recorded.get("discrete"))
    ]


def rekey_prefix(new, length, others):
    """The first `length` hex digits of the new uuid `new`, made longer while one of `others` (the other
    recorded uuids) starts with it, so an allow entry or a device_locks key written for the new uuid never
    covers another device."""
    n = max(1, min(length, len(new)))
    while n < len(new) and any(o.startswith(new[:n]) for o in others):
        n += 1
    return new[:n]


def rekey_config(cfg, old, new, name, others, keep_old):
    """The agent configuration `cfg` (a raw agent.json dict, not changed) with the entries that named the old
    uuid `old` by prefix also naming `new`: each `devices` entry that `old` starts with (and that is not part
    of the GPU's `name`) and each `device_locks` key that `old` starts with get a new-uuid entry
    (rekey_prefix, against `others`); with keep_old False the old entries go, unless another of `others`
    starts with them too. Returns the new dict."""
    out = dict(cfg)
    devices = []
    for entry in cfg.get("devices") or []:
        low = str(entry).lower()
        by_uuid = old.startswith(low) and low not in str(name).lower()
        if by_uuid:
            fresh = rekey_prefix(new, len(low), others)
            if fresh not in devices:
                devices.append(fresh)
            if not keep_old and not any(o.startswith(low) for o in others):
                continue
        if entry not in devices:
            devices.append(entry)
    if "devices" in cfg:
        out["devices"] = devices
    locks = cfg.get("device_locks")
    if isinstance(locks, dict):
        new_locks = {}
        for key, command in locks.items():
            low = str(key).lower()
            if old.startswith(low):
                new_locks.setdefault(rekey_prefix(new, len(low), others), list(command))
                if not keep_old and not any(o.startswith(low) for o in others):
                    continue
            new_locks.setdefault(key, command)
        out["device_locks"] = new_locks
    return out


def device_lock_for(device_locks, uuid_):
    """The lock command of the longest prefix in `device_locks` that `uuid_` starts with ([] is a turn of its
    own with no outside command), or None when no entry covers the device (it then takes the worker's own
    turn)."""
    best = None
    for prefix, command in (device_locks or {}).items():
        if uuid_.startswith(prefix) and (best is None or len(prefix) > len(best[0])):
            best = (prefix, command)
    return None if best is None else list(best[1])


def choose(devices, allow):
    """The devices this worker offers: usable, matching an allow entry (a UUID prefix or part of the name,
    any case), one entry per physical GPU (an Apple GPU is listed once per Vulkan driver: keep the newest)."""
    allow = [a.lower() for a in allow]
    picked = []
    for d in devices:
        if not d["usable"]:
            continue
        if any(d["uuid"].startswith(a) or a in d["name"].lower() for a in allow):
            picked.append(d)
    best = {}
    keep = []
    for d in picked:
        if d["discrete"]:
            keep.append(d)
            continue
        key = d["name"]
        if key not in best or d["vulkan"] > best[key]["vulkan"]:
            best[key] = d
    return keep + list(best.values())


# Pauses between tries to reach the coordinator: 1 s doubling to 30 s. The cap stays at 30 s, not minutes:
# the status file is rewritten once per try and `agent status` trusts it only while it is younger than
# agent.STATUS_FRESH_S (45 s; a try that times out adds up to 15 s, and an older file falls back to the
# command-line match), and coordinator restarts are routine (a worker should be back within half a minute of
# one, with checkpointed jobs waiting for it).
RECONNECT_FIRST_S = 1.0
RECONNECT_CAP_S = 30.0
RECONNECT_JITTER = 0.2  # each pause is shortened by up to this fraction, at random


class Backoff:
    """The pause before the next try to reach the coordinator, in seconds: `first` doubling to `cap`, each
    shortened by a random fraction of up to `jitter` (`rng` returns a number in [0, 1)) so that workers that
    lost the same coordinator do not all knock at the same moment. Never longer than `cap`."""

    def __init__(self, first=RECONNECT_FIRST_S, cap=RECONNECT_CAP_S, jitter=RECONNECT_JITTER, rng=None):
        self.first, self.cap, self.jitter = float(first), float(cap), float(jitter)
        self.rng = rng or random.random
        self._step = self.first

    def reset(self):
        """Back to the shortest pause (after a session that had connected)."""
        self._step = self.first

    def longest(self):
        """Jump to the longest pause (the coordinator refused this worker: trying again soon cannot help)."""
        self._step = self.cap

    def next(self):
        """The pause to take now; the one after it is twice as long, up to the cap."""
        step = self._step
        self._step = min(self.cap, self._step * 2)
        return step * (1.0 - self.jitter * self.rng())


class Worker:
    def __init__(
        self,
        bundle,
        host,
        port,
        solver,
        work_root,
        allow,
        lock_command=(),
        heartbeat=10.0,
        caps=None,
        no_lock=False,
        turn_from_coordinator=False,
        watchdog_s=20.0,
        lock_wait_s=6 * 3600.0,
        status_file=None,
        checkpoint_wait_s=CHECKPOINT_WAIT_S,
        checkpoint=True,
        fingerprint_check=True,
        solver_source=None,
        cpu_slot=False,
        cpu_lock_command=(),
        cpu_threads=None,
        cpu_wait_s=None,
        task_jobs=False,
        task_commands=(),
        task_capabilities=(),
        task_wrapper=(),
        task_env=None,
        device_locks=None,
        failed_log_bytes=FAILED_LOG_BYTES,
        failed_log_keep=FAILED_LOG_KEEP,
        config_update=None,
        rerecord_kinds=REKEY_KINDS_DEFAULT,
    ):
        modes = [bool(lock_command), bool(no_lock), bool(turn_from_coordinator)]
        if sum(modes) != 1:
            raise ValueError(
                "a worker needs exactly one way to take its GPU turn: a lock command wrapping every GPU use, "
                "or turn_from_coordinator (the coordinator holds the turn and says so in each offer), or an "
                "explicit no_lock for a GPU nobody else shares"
            )
        self.mode = "lock" if lock_command else "coordinator" if turn_from_coordinator else "none"
        # If nothing authenticated arrives from the coordinator for this long, the solver is killed and the
        # connection dropped: a partitioned worker must not keep using a GPU whose turn the coordinator has
        # (rightly) given back. The coordinator pings far more often than this.
        self.watchdog_s = float(watchdog_s)
        # How long a call that goes through the lock command may wait for its turn (a long run on a shared GPU
        # holds the lock for an hour or more). Not a limit on the solver: that is the job's own time limit.
        self.lock_wait_s = float(lock_wait_s)
        self._heard = None
        # A small JSON file the agent commands read (agent.status.json): who we are, whether we are connected,
        # what we are doing. Written atomically; never on the job's critical path (errors are ignored).
        self.status_file = Path(status_file) if status_file else None
        self._state = {
            "pid": os.getpid(), "started": time.time(), "updated": time.time(), "connected": False,
            "coordinator": f"{host}:{port}", "job": None, "device": None, "last_error": None,
            "solver_pids": [],
            # agent start's token, echoed so the agent knows this is the worker it started even when the
            # process it launched is a launcher (agent.TOKEN_ENV); taken out of the environment, so no solver
            # or task job inherits it
            "token": os.environ.pop("EMFDTD_AGENT_TOKEN", None),
            "python": sys.executable,  # the interpreter this worker (and a task job's python3) runs on
        }  # fmt: skip
        self.caps = {**policy.DEFAULT_LIMITS, **(caps or {})}
        self.bad_devices = set()  # devices the last pre-job check did not find
        self._wedged = {}  # eGPU uuid -> epoch seconds when it is offered again (WEDGE_MARKERS, WEDGE_FILE)
        self._stand_downs = {}  # eGPU uuid -> its failed opens in a row, and whether it is stood down
        self._stand_down_stamp = None  # (mtime_ns, size) of stood_down.json when last read
        # Fail closed (the card guard's STOP is in this record): why stood_down.json cannot be read (every
        # recorded eGPU is then kept out), and the stand-downs not yet on disk (a failed write: kept in
        # memory, in the status file for the doctor, written again at each heartbeat)
        self._stand_downs_problem = None
        self._unsaved_downs = {}
        self._gentle_timers = {}  # job id -> the SIGKILL timer of a cancel that asked an eGPU solve to stop
        self.wedge_retry_s = WEDGE_RETRY_S
        self.bundle, self.host, self.port = bundle, host, port
        self.solver = str(solver)
        self.build = ("unknown", False)  # (rev, dirty) of the solver, set by probe_build
        # The exit statuses the solver names on its `--build-info` line (probe_build); empty until probed, and
        # for a solver from before 2026-12-29. Without 77 (the card guard's STOP) no eGPU is offered.
        self.solver_exits = frozenset()
        self.solver_card_lines = frozenset()  # the solver's card_lines= words (probe_build)
        self.agent = solver_rev.agent_build()  # (rev, dirty) of this agent bundle ("source": a checkout)
        self._solver_stamp = None  # (mtime_ns, size) of the solver file when its settings were last read
        self.work_root = Path(work_root)
        self.allow = list(allow)
        self.lock_command = list(lock_command)
        # A turn of its own for some GPUs (docs/farm.md, "An eGPU on a Mac"): uuid prefix -> lock command, []
        # for none (the solver takes the device's own lock: emfdtd's TinyGPU lock for an eGPU). A covered
        # device never waits for the worker's lock command or the coordinator's turn, and the other GPUs never
        # wait for its lock.
        self.device_locks = {str(k).lower(): [str(a) for a in v] for k, v in (device_locks or {}).items()}
        self.heartbeat = heartbeat
        self.running = {}  # job id -> procs.Running (the solve)
        self._children = {}  # job id or None -> other solver children (device listing)
        self.cancelled = set()  # jobs the coordinator told us to stop
        self.tasks = {}  # job id -> the newest run of the job (the one a cancel is meant for)
        # Runs of one job never overlap (docs/farm.md, "A job offered again while its run is ending"): every
        # run of a job not yet ended, oldest first (_start_offer); the run that holds the job's state (its
        # solver, child processes, checkpoint folder, status entry, cancel mark, folder), which a run takes
        # only when every earlier run of the job has ended; and the runs a cancel reached before they held the
        # job.
        self._job_runs = {}
        self._owners = {}
        self._early_cancels = set()
        # device -> (job id, why) while a process of that job is still alive after SIGKILL (_hold_stuck): no
        # other job is started on the device until it exits
        self._stuck_devices = {}
        # job id -> the GPU of the run whose cleanup is under way (_end_run): from its start until the job's
        # state is dropped or held (_hold_stuck), the GPU is kept out of hellos and heartbeats. Recorded here,
        # not read from _job_devices, which run_forever clears when a session ends, long before a slow reap is
        # over.
        self._ending = {}
        # the GPUs a hello or heartbeat sent not ok for that reason: a heartbeat lists them again at its end
        self._said_ending = set()
        # job id -> its solve's {"running", "state", "device", "work", "judged"} (_solve): a solve cut short
        # by this worker (a session end, a cancel) is judged for a lost eGPU once its solver has exited, in
        # its cleanup (_judge_unwound); "judged" once _solve itself has read the exit status
        self._solves = {}
        self._journal_blocked = None  # why every eGPU is kept out when the block marker could not be written
        self._was_blocked = False  # the block was on at the last heartbeat (_heartbeat_message)
        self._cleanups = (
            set()
        )  # the runs' cleanups under way (_end_run), which a stop waits for (wait_cleanups)
        self._jobs = {}  # job id -> its status entry: two GPUs of this machine may each run a job
        self._job_devices = {}  # job id -> the device it runs on (a GPU uuid or "cpu"), for the status file
        self._lock = None  # asyncio objects are created inside the running loop (Python 3.9 binds them early)
        self._connected = None
        self._tiers = None
        self._speed = {}
        self._rates = {}  # device uuid -> the last full-run rates (the speed is their median)
        self._stop = False
        self.checkpoint_wait_s = float(checkpoint_wait_s)
        self._probed = False
        self.checkpoint = bool(checkpoint)  # False behaves like a worker from before checkpoints existed
        # False behaves like a worker from before fingerprints existed: it never says it checks one
        self.fingerprint_check = bool(fingerprint_check)
        self._ckpt_dirs = {}  # job id -> the checkpoint folder of a running job (where its stop file goes)
        self._ctl_writer = None  # the control connection of the current session
        # Memory pressure (docs/farm.md "Memory pressure", the user's rule of 2026-12-22): the level the
        # watch last reported; the jobs stopped at critical, by how (a checkpoint and a pause, or a kill and a
        # retry)
        self._pressure = None
        self._memory_paused = set()
        self._memory_killed = set()
        self._memory_watch = None
        # A function returning the solver path the agent configuration names now (`worker --from-agent`);
        # None: the path never changes. Read between jobs, so a new build is picked up without a restart
        # (before 2026-12-02 the agent read agent.json once; every solver commit needed the user's restart).
        self.solver_source = solver_source
        self._declined = None  # (path, stamp) of a named solver that did not report a build: not probed again
        # The CPU slot (docs/farm.md, "CPU jobs"): one more device, "cpu", offered next to the GPUs if asked.
        # Its jobs never use the GPU's lock command or turn; `cpu_lock_command` (with "{job}" replaced by the
        # job id) is this machine's own CPU queue, and the wait in it may last `cpu_wait_s` seconds (default:
        # as long as a GPU lock may) without counting against the job's ceiling.
        self.cpu_slot = bool(cpu_slot)
        self.cpu_lock_command = list(cpu_lock_command or [])
        if self.cpu_lock_command and not self.cpu_slot:
            raise ValueError("a CPU lock command needs the CPU slot (cpu_slot)")
        self.cpu_wait_s = self.lock_wait_s if cpu_wait_s is None else float(cpu_wait_s)
        # Cores each CPU job may use, passed as the solver's --threads; None leaves it to the solver (75 to
        # 80 % of the processor threads, capped by what a CPU queue such as with_cpu_lock.sh -c grants). A
        # solver older than --threads (2026-12-20) refuses the flag, so it is only passed when the owner set a
        # number.
        if cpu_threads is not None and (isinstance(cpu_threads, bool) or int(cpu_threads) < 1):
            raise ValueError("cpu_threads must be a whole number of at least 1")
        self.cpu_threads = int(cpu_threads) if cpu_threads is not None else None
        # Task jobs (docs/farm.md, "Task jobs"): commands from the submitter's tree on the CPU slot. Off
        # unless the owner turns them on; only programs named in task_commands start (bare names, checked here
        # for every job whatever the coordinator offers). task_wrapper (the owner's, never the job's) goes in
        # front of the commands, e.g. a script that enters an MSVC developer shell; task_env sets variables.
        self.task_jobs = bool(task_jobs)
        self.task_commands = [str(c) for c in task_commands or []]
        self.task_extra = [str(c).lower() for c in task_capabilities or []]
        self.task_wrapper = [str(a) for a in task_wrapper or []]
        self.task_env = dict(task_env or {})
        problem = task_settings_problem(
            self.task_jobs,
            self.cpu_slot,
            self.task_commands,
            self.task_extra,
            self.task_wrapper,
            self.task_env,
        )
        if problem:
            raise ValueError(problem)
        self._build_locks = {}  # build name -> asyncio.Lock: one job at a time in a build's tree
        self._pool = None  # the file work's own threads (FILE_THREADS), made at first use
        self._starts = {}  # solver pid -> its start time (procs.start_time), for `agent stop` (solver_starts)
        # jobs whose discard came while their run still had the folder: its cleanup removes the folder even
        # when the run would keep it (a checkpoint the coordinator no longer wants)
        self._discarded = set()
        # The agent's log (agent.log), when this worker writes it through stdout (`worker --from-agent`):
        # rotated by size at each heartbeat (rotate_log)
        self.log_file = None
        # Reconnecting (run_forever): the pauses, how to wait (a test gives a fake clock) and the platform the
        # connection-error hints are judged for (None: this one; netdiag)
        self.backoff = Backoff()
        self._sleep = asyncio.sleep
        self.platform = None
        # A failed or unusual run's output kept in the work folder (FAILED_LOG_BYTES, FAILED_LOG_KEEP)
        if isinstance(failed_log_bytes, bool) or int(failed_log_bytes) < 1:
            raise ValueError("failed_log_bytes must be a whole number of at least 1")
        if isinstance(failed_log_keep, bool) or int(failed_log_keep) < 1:
            raise ValueError("failed_log_keep must be a whole number of at least 1")
        self.failed_log_bytes = int(failed_log_bytes)
        self.failed_log_keep = int(failed_log_keep)
        # A Vulkan GPU recorded again under a new uuid (docs/farm.md, "A Vulkan GPU whose uuid changed"):
        # `config_update` (`worker --from-agent`: a function taking a function that maps the raw agent.json
        # dict to a new one, validated and saved) writes the new uuid into the agent settings too; None: only
        # this process's allow list and device_locks change. _rekeyed maps each old uuid to its new one for
        # this process (a later offer for the old uuid is refused at once); _rehello asks for a new session,
        # once nothing runs, so the hello offers the new uuid (a heartbeat cannot add a device).
        self.config_update = config_update
        bad = sorted(set(rerecord_kinds) - set(REKEY_KINDS))
        if bad:
            raise ValueError(f"rerecord_kinds takes {', '.join(REKEY_KINDS)}, not {', '.join(bad)}")
        self.rerecord_kinds = tuple(rerecord_kinds)  # the kinds recorded again by look (REKEY_KINDS)
        self._rekeyed = {}
        self._rehello = False

    @property
    def connected(self):
        if self._connected is None:
            self._connected = asyncio.Event()
        return self._connected

    def _status(self, **fields):
        """Merge fields into the status and write the file (when one is configured)."""
        self._state.update(fields)
        self._state["updated"] = time.time()
        if self.status_file is None:
            return
        with contextlib.suppress(OSError):
            tmp = self.status_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._state))
            os.replace(str(tmp), str(self.status_file))

    def _job_status(self, job, device=None, **fields):
        """Update one job's entry; `job` in the status file is the newest, `jobs` lists all of them. A GPU job
        and a CPU job can run at once: `job_devices` maps each job to its device (kept beside the entries,
        whose shape `agent status --json` documents as fixed)."""
        entry = self._jobs.setdefault(job, {"id": job, "label": None, "phase": "starting", "percent": None})
        entry.update(fields)
        if device is not None:
            self._job_devices[job] = device
        self._status(job=entry, jobs=list(self._jobs.values()), job_devices=dict(self._job_devices))

    def _job_done(self, job):
        """Drop a finished job from the status file; the newest remaining one becomes `job`."""
        self._jobs.pop(job, None)
        self._job_devices.pop(job, None)
        newest = list(self._jobs.values())[-1] if self._jobs else None
        self._status(
            job=newest, jobs=list(self._jobs.values()), job_devices=dict(self._job_devices),
            solver_pids=self._pids(), solver_starts=self._live_starts(),
        )  # fmt: skip

    def _pids(self):
        return sorted(r.proc.pid for r in self.running.values())

    def _note_solver(self, running):
        """List a solver (or a task job's commands) that has just started in the status file, and its start
        time once read, so `agent stop` signals it only while it is still that process (agent._solver_is_ours;
        the 2026-12-28 resource audit, 4.1). The time is read in a thread: `ps` (PowerShell on Windows) must
        not hold up the event loop."""
        pid = running.proc.pid
        self._status(solver_pids=sorted({*self._pids(), pid}))

        async def record():
            """Read the start time and write it to the status file while the process is still listed."""
            start = await asyncio.get_running_loop().run_in_executor(None, procs.start_time, pid)
            if start and pid in self._pids():
                self._starts[pid] = start
                self._status(solver_starts=self._live_starts())

        asyncio.ensure_future(record())

    def _live_starts(self):
        """{pid: start time} of the solvers running now, for the status file (the others are forgotten)."""
        live = set(self._pids())
        self._starts = {p: t for p, t in self._starts.items() if p in live}
        return {str(p): t for p, t in sorted(self._starts.items())}

    def _fresh(self):
        loop = asyncio.get_running_loop()
        return self._heard is not None and loop.time() - self._heard <= self.watchdog_s

    def _kill_everything(self):
        for r in list(self.running.values()):
            r.kill_tree()
        for rs in list(self._children.values()):
            for r in list(rs):
                r.kill_tree()

    async def _child(self, job, argv, cwd, timeout, stdout_path=None):
        """Run a short solver child (device listing) to completion. It is registered so a cancel, the
        watchdog or a timeout kills it, and it is always dead when this returns or raises. With `stdout_path`
        its stdout goes to that file and the text returned is its stderr."""
        running = await procs.start(argv, cwd=cwd, stdout_path=stdout_path)
        self._children.setdefault(job, []).append(running)
        try:
            out, err = await asyncio.wait_for(running.proc.communicate(), timeout)
            text = err if stdout_path else out
            return running.proc.returncode, (text or b"").decode("utf-8", "replace")
        finally:
            if running.proc.returncode is None:
                running.kill_tree()
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(running.proc.wait(), 10)
            if running in self._children.get(job, []):
                self._children[job].remove(running)

    async def _reap(self, job):
        """Kill the job's solve and any child, and wait for each: REAP_WAIT_S plus its grace (an eGPU solve
        gets its grace to close the card, and its kill turns into SIGKILL after it). Returns the processes
        still alive after that wait, so past SIGKILL (a process stuck in the kernel, as on a wedged card)."""
        procs_ = [r for r in [self.running.get(job)] if r] + list(self._children.get(job, []))
        for r in procs_:
            r.kill_tree()
        stuck = []
        for r in procs_:
            try:
                await asyncio.wait_for(r.proc.wait(), REAP_WAIT_S + (r.grace_s or 0))
            except asyncio.TimeoutError:
                stuck.append(r)
            except Exception:  # noqa: BLE001  a process that cannot be waited for is gone
                pass
        return stuck

    def _check_cancelled(self, job):
        if job in self.cancelled:
            raise JobCancelled()

    async def _watchdog(self, writer):
        while True:
            await asyncio.sleep(min(0.25, self.watchdog_s / 4))
            if not self._fresh():
                self._kill_everything()  # first the solver, then the connection
                for t in list(self.tasks.values()):
                    t.cancel()
                with contextlib.suppress(Exception):
                    writer.close()
                return

    def _write_lock(self):
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    # --- the solver ---------------------------------------------------------------------------

    def _own_lock(self, device):
        """The device's own lock command from device_locks ([]: none needed), or None when it has no entry."""
        return device_lock_for(self.device_locks, device) if device else None

    def _gpu_prefix(self, device=None):
        """What goes in front of a solver call that uses a GPU: the device's own lock command when
        device_locks
        covers it, else the worker's lock command (the turn)."""
        own = self._own_lock(device)
        if own is not None:
            return own
        return self.lock_command if self.mode == "lock" else []

    async def _capture(self, *args, gpu=False, device=None, stdout_path=None):
        """Run the solver for its text output. gpu=True for anything that uses a GPU (device listing, a
        solve):
        it goes through the turn of `device` (the worker's lock command when None), like every other use of
        the GPU. With `stdout_path` the solver's stdout goes to that file and the text returned is its
        stderr."""
        self.work_root.mkdir(parents=True, exist_ok=True)
        prefix = self._gpu_prefix(device) if gpu else []
        waits_for_turn = gpu and bool(prefix)
        timeout = self.lock_wait_s + 60 if waits_for_turn else 60
        argv = [*prefix, self.solver, *args]
        return await self._child(None, argv, str(self.work_root), timeout, stdout_path=stdout_path)

    async def list_devices(self, backend=None, device=None):
        """Every device the solver sees (`--list-devices --json`, docs/cli-json.md), each with its backend.
        `backend` "tinygpu" asks for the TinyGPU cards only, which makes no Vulkan call (an eGPU job's check
        must not touch the Apple GPU), "vulkan" for the Vulkan devices only. It goes through the turn of
        `device` (None: the worker's lock command). The document is read from stdout alone, in a file of its
        own (two jobs may check at once), after any lines the lock command printed there first."""
        args = ["--list-devices", "--json"] + (["--backend", backend] if backend else [])
        out = self.work_root / f"devices-{uuid.uuid4().hex[:12]}.json"
        try:
            code, err = await self._capture(*args, gpu=True, device=device, stdout_path=str(out))
            text = out.read_text(encoding="utf-8", errors="replace") if out.exists() else ""
        finally:
            with contextlib.suppress(OSError):
                out.unlink()
        try:
            return parse_device_document(text)
        except ValueError as e:
            raise RuntimeError(f"{e} (exit {code}; {err.strip()[-200:]})") from None

    async def devices(self, backend=None, device=None):
        """The usable devices this worker may offer, listed live (see list_devices)."""
        return choose(await self.list_devices(backend, device), self.allow)

    def recorded_backend(self, device):
        """The backend recorded for one of this worker's GPUs ("vulkan" when it is not recorded)."""
        with contextlib.suppress(OSError, ValueError, TypeError):
            for d in json.loads(self._devices_file().read_text()):
                if d.get("uuid") == device:
                    return device_backend(d)
        return "vulkan"

    def _recorded_egpus(self):
        """The uuids of the recorded TinyGPU devices (eGPUs), from devices.json (empty when it cannot be
        read)."""
        with contextlib.suppress(OSError, ValueError, TypeError, AttributeError):
            rows = json.loads(self._devices_file().read_text())
            return {
                d["uuid"]
                for d in rows
                if isinstance(d, dict) and "uuid" in d and device_backend(d) == "tinygpu"
            }
        return set()

    def _no_card_guard(self, device):
        """True for an eGPU while the solver does not name exit 77 on its --build-info line (NO_GUARD_WHY):
        such a device is sent not ok in hellos and heartbeats and refused if offered."""
        return EXIT_CARD_GUARD not in self.solver_exits and self.recorded_backend(device) == "tinygpu"

    def _tinygpu_wrapped(self, device):
        """Whether an eGPU's solver would run behind a lock command (its device_locks entry, or the worker's
        lock command in lock mode): such a wrapper turns the solver's signals into exit statuses, so a lost
        card could pass for a clean end. Such an eGPU is never offered (the farm's eGPU uses device_locks
        `none`: emfdtd's own TinyGPU lock is its turn, CLAUDE.md)."""
        return self.recorded_backend(device) == "tinygpu" and bool(self._gpu_prefix(device))

    def _devices_file(self):
        return self.work_root / "devices.json"

    def save_devices(self, devs):
        """Writes the recorded devices (devices.json) atomically: a worker that re-records a GPU (_rekey)
        while an agent start reads the file must never leave it half written."""
        path = self._devices_file()
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(devs))
        os.replace(str(tmp), str(path))

    def _recorded_rows(self):
        """Every row of devices.json that is a device with a uuid ([] when the file cannot be read)."""
        with contextlib.suppress(OSError, ValueError, TypeError):
            rows = json.loads(self._devices_file().read_text())
            if isinstance(rows, list):
                return [d for d in rows if isinstance(d, dict) and isinstance(d.get("uuid"), str)]
        return []

    async def devices_for_hello(self):
        """The devices offered at connect time, in every turn mode: the ones recorded earlier with
        `devices --save` (taken once, under a free lock or a held turn), and the CPU slot when it is on. A
        worker makes no Vulkan call to connect, so a GPU that someone else is using for the next hour (a long
        run holding the shared lock) never stops it from joining; the live check that the GPU is still there
        happens before each job, inside the turn."""
        return self.recorded_devices() + ([self.cpu_device()] if self.cpu_slot else [])

    @staticmethod
    def cpu_device():
        """The CPU slot as a device. No Vulkan call and no file: it is never in devices.json, so choose()'s
        Apple-driver rule and the pre-job GPU check never see it. No memory figure is sent (the scheduler does
        not judge the CPU slot's memory); the CPU solver itself runs on one core (src/fdtd/solver.cpp)."""
        return {
            "name": f"CPU ({os.cpu_count() or 1} cores)",
            "uuid": jobs.CPU_DEVICE,
            "discrete": False,
            "memory_bytes": 0,
            "vulkan": [0, 0],
            "driver": "",
            "usable": True,
            "kind": "cpu",
            "backend": "cpu",
        }

    def recorded_devices(self):
        """The saved devices this worker offers (allow list applied), or RuntimeError saying how to save."""
        try:
            return choose(json.loads(self._devices_file().read_text()), self.allow)
        except (OSError, ValueError):
            raise RuntimeError(
                f"no recorded devices in {self._devices_file()}: run `emfdtd-farm devices --solver "
                f"{self.solver} --save --device NAME` first, with --lock-command (it waits for your turn) "
                "or --no-lock (you hold the turn now)"
            ) from None

    async def probe_checkpoint(self):
        """A solver built before checkpoints existed would fail every job on the unknown flag, so a worker
        offers the feature only if the solver's usage text names it (no GPU call; empty text keeps it)."""
        if not self.checkpoint or self._probed:
            return
        self._probed = True
        code, text = await self._capture()  # no arguments: the solver prints its usage (it has no --help)
        if text.strip() and "--checkpoint-dir" not in text:
            self.checkpoint = False
            self._status(last_error="the solver has no --checkpoint-dir: jobs run without checkpoints")

    async def probe_build(self):
        """Which build the solver is (`--build-info`, no GPU call): reported with every device so that a stale
        solver shows in `queue` and `submit`. An older solver has no such flag: it reports "unknown"."""
        self._solver_stamp = self._stat_solver()
        code, text = await self._capture("--build-info")
        rev, dirty = solver_rev.parse_build_info(text) if code == 0 else (None, None)
        self.build = (rev or "unknown", bool(dirty))
        self.solver_exits = solver_rev.parse_exits(text) if code == 0 else frozenset()
        self.solver_card_lines = solver_rev.parse_card_lines(text) if code == 0 else frozenset()
        if self._half_card_lines() and self._recorded_egpus():
            self._status(last_error=HALF_CARD_LINES_WHY)
        if EXIT_CARD_GUARD not in self.solver_exits and self._recorded_egpus():
            self._status(last_error=NO_GUARD_WHY)

    def _stat_solver(self):
        try:
            st = os.stat(self.solver)
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    async def _refresh_if_replaced(self):
        """A solver binary replaced while the agent runs knows other settings and says another build: forget
        what was read from the old one (one stat per job)."""
        stamp = self._stat_solver()
        if stamp == self._solver_stamp:
            return
        replaced = self._solver_stamp is not None
        self._tiers = None
        self._solver_stamp = stamp
        if replaced:
            await self.probe_build()

    async def tiers(self):
        await self._refresh_if_replaced()
        if self._tiers is None:
            code, text = await self._capture("--list-settings")
            if code != 0:
                raise RuntimeError("the solver could not list its settings")
            self._tiers = jobs.parse_list_settings(text)
        return self._tiers

    def _speed_file(self):
        return self.work_root / "speed.json"

    def _load_speed(self):
        with contextlib.suppress(OSError, ValueError, TypeError):
            data = json.loads(self._speed_file().read_text())
            if isinstance(data.get("speed"), dict):
                self._speed = {k: float(v) for k, v in data["speed"].items()}
                self._rates = {k: [float(x) for x in v] for k, v in (data.get("rates") or {}).items()}
            else:  # the older format: {device uuid: speed}
                self._speed = {k: float(v) for k, v in data.items()}
                self._rates = {k: [v] for k, v in self._speed.items()}

    def _carry_speed_to_new_uuids(self):
        """The one-time move of a TinyGPU card's speed history to its new uuid (2026-12-26: "7467" + vendor +
        device + "0000" became + 4 hex digits of its enclosure, docs/tinygpu.md): a speed kept under an old
        uuid that no recorded device has goes to the one recorded TinyGPU device with the same vendor and
        device and no speed of its own. Saved when it moved anything."""
        try:
            recorded = {d["uuid"] for d in json.loads(self._devices_file().read_text()) if "uuid" in d}
        except (OSError, ValueError, TypeError, KeyError):
            return
        moved = carry_speeds(self._speed, self._rates, recorded)
        if moved:
            with contextlib.suppress(OSError):
                self._speed_file().write_text(json.dumps({"speed": self._speed, "rates": self._rates}))
            self._status(speed_moved=moved)

    def _note_speed(self, uuid, mcells, seconds=None, resumed=False):
        """Record what a run says about the device. The speed is the median of the last few whole runs:
        a resumed run's end line covers only its last segment, and a run of a few minutes or less is mostly
        setup, so neither counts (unless the device has no figure at all yet)."""
        if resumed:
            return
        if seconds is not None and seconds < MIN_RATE_RUN_S and uuid in self._speed:
            return
        rates = self._rates.setdefault(uuid, [])
        rates.append(float(mcells))
        del rates[:-RATE_HISTORY]
        self._speed[uuid] = float(statistics.median(rates))
        with contextlib.suppress(OSError):
            self._speed_file().write_text(json.dumps({"speed": self._speed, "rates": self._rates}))

    def _wire_devices(self, devs):
        """The devices as the hello sends them. The CPU slot also says how long a job may wait in this
        machine's CPU queue (`queue_wait_s`), so the coordinator holds the farm's cpu lock that long too. An
        eGPU waiting after a failed open, or stood down, is sent with ok false (absent for every other
        device): the coordinator places jobs right after a hello, before the first heartbeat could say so. A
        device the last pre-job check did not find is sent as it is recorded: a connect makes no device call,
        and the next job's live check is how such a device comes back without an agent restart."""
        out = []
        for d in devs:
            wire = {
                "uuid": d["uuid"],
                "name": d["name"],
                "driver": d["driver"],
                "memory_bytes": d["memory_bytes"],
                # a discrete GPU's buffers count twice in host memory (staging copy + device charge)
                "discrete": bool(d.get("discrete", False)),
                "mcells_per_s": self._speed.get(d["uuid"], 0.0),
                "solver_rev": self.build[0],
                "solver_dirty": self.build[1],
                # how this worker runs it (the Farm tab and `queue` show it): vulkan, tinygpu or cpu
                "backend": "cpu" if jobs.is_cpu_device(d["uuid"]) else device_backend(d),
            }
            if jobs.is_cpu_device(d["uuid"]):
                wire["queue_wait_s"] = self.cpu_wait_s if self.cpu_lock_command else 0.0
            if self._kept_out(d["uuid"]):
                wire["ok"] = False
                if d["uuid"] in self._ending.values():
                    self._said_ending.add(d["uuid"])
            out.append(wire)
        return out

    def _kept_out(self, uuid_):
        """Whether the device is kept out of the farm whatever the last live check found, so hellos and
        heartbeats send it not ok (one rule for both: a heartbeat that said ok would undo the hello): an eGPU
        stood down, waiting after a failed open, or with a solver that has no card guard (_no_card_guard); a
        GPU with a process still alive after SIGKILL (_hold_stuck), or whose run's cleanup is still under way
        (_ending: a reconnect inside a dropped run's reap must not offer it, since the coordinator places jobs
        right after a hello; the review of PR #32)."""
        return (
            self._stood_down(uuid_)
            or self._wedge_left(uuid_) > 0
            or uuid_ in self._stuck_devices
            or uuid_ in self._ending.values()
            or self._no_card_guard(uuid_)
            or self._tinygpu_wrapped(uuid_)
            or (self._half_card_lines() and self.recorded_backend(uuid_) == "tinygpu")
        )

    # --- connection ---------------------------------------------------------------------------

    async def _connect(self):
        ctx = pki.client_context(self.bundle)
        reader, writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port, ssl=ctx), 15)
        ident = pki.peer_identity(writer.get_extra_info("ssl_object"))
        if ident is None or ident[0] != "coordinator":
            writer.close()
            raise WorkerRefused("the server is not a coordinator of this farm")
        return reader, writer

    async def _send(self, writer, message):
        async with self._write_lock():
            writer.write(protocol.encode(message))
            await writer.drain()

    async def run_forever(self, data_hash="", solver_version=""):
        self.work_root.mkdir(parents=True, exist_ok=True)
        self.watch_memory(asyncio.get_running_loop())
        self._load_speed()
        self._reload_stand_downs()  # a device stood down before a restart stays down
        self._stand_down_journaled()  # and one a run had open when this worker last stopped is stood down
        self._load_wedged()  # and one waiting after a failed open waits out the rest of its time
        self._carry_speed_to_new_uuids()
        self._jobs.clear()
        self._job_devices.clear()
        self._status(
            connected=False,
            last_error=None,
            job=None,
            jobs=[],
            job_devices={},
            solver_pids=[],
            solver_starts={},
        )
        while not self._stop:
            why = "closed by the coordinator"
            refused = False
            try:
                await self._session(data_hash, solver_version)
                self.backoff.reset()
            except WorkerRefused as e:
                refused = True  # it comes after the hello: not a session that worked
                self.backoff.longest()
                why = f"the coordinator refused this worker: {e}"
                self._status(last_error=why)
            except (
                OSError,
                ssl.SSLError,
                protocol.ProtocolError,
                asyncio.TimeoutError,
                ConnectionError,
            ) as e:
                why = self._connection_error(e)
                self._status(last_error=why)
            had_connected = self.connected.is_set()
            if had_connected and not refused:
                # a session that had connected: start again from the shortest pause (before 2026-12-26 only a
                # session that ended without an error did, so a drop after a slow first connect waited long)
                self.backoff.reset()
            self.connected.clear()
            self._jobs.clear()
            self._job_devices.clear()
            self._status(connected=False, job=None, jobs=[], job_devices={}, solver_pids=[], solver_starts={})
            if self._stop:
                break
            delay = self.backoff.next()
            # one line per try in the agent's log (2026-12-26: a worker that never connected said nothing)
            what = "the connection to" if had_connected else "cannot reach"
            print(
                f"{time.strftime('%Y-%m-%d %H:%M:%S')} {what} the coordinator {self.host}:{self.port}"
                f"{' ended' if had_connected else ''}: {why}; next try in {delay:.1f} s",
                flush=True,
            )
            await self._sleep(delay)

    def _connection_error(self, e):
        """The last error for a failed connection or session, cut to 300 characters; on macOS, for the errnos
        its Local Network permission gives, the error cut to 120 and the whole short hint naming this worker's
        Python after it (netdiag), so a long path never cuts the hint off."""
        text = f"{type(e).__name__}: {e}"
        hint = netdiag.short_hint(netdiag.errno_of(e), sys.executable, self.platform)
        return f"{text[:120]} ({hint})" if hint else text[:300]

    def stop(self):
        """Stops the worker: every running solver is killed, and the memory watch is stopped so it cannot call
        into an event loop that has closed."""
        self._stop = True
        if self._memory_watch is not None:
            self._memory_watch.stop()
            self._memory_watch.on_change = lambda _lvl: None
        for r in list(self.running.values()):
            r.kill_tree()
        self.close_pool()

    def close_pool(self):
        """Let the file work's threads end once their work is done (a new pool is made if more comes)."""
        if self._pool is not None:
            self._pool.shutdown(wait=False)
            self._pool = None

    async def graceful_stop(self, wait=None):
        """Stop the worker politely: every running solver that can checkpoint is asked to write one and leave
        (the job is reported paused and continues when this worker is back); whatever is left after `wait`
        seconds is killed. The connection stays up meanwhile so the coordinator hears about it."""
        self._stop = True
        wait = self.checkpoint_wait_s + 15.0 if wait is None else wait
        await (
            self._say_unavailable()
        )  # first: the paused job must not be offered back to this stopping worker
        for job in list(self.running):
            folder = self._ckpt_dirs.get(job)
            if folder is not None:
                with contextlib.suppress(OSError):
                    (folder / "stop").write_text("stop\n")
        loop = asyncio.get_running_loop()
        end = loop.time() + wait
        while self.running and loop.time() < end:
            await asyncio.sleep(0.1)
        self.stop()

    async def wait_cleanups(self, wait=None):
        """Waits (up to `wait` seconds: by default an eGPU solve's grace, the reap's wait and a margin) for
        the runs' cleanups under way, so each run's end is judged and its solver reaped before the worker's
        loop ends; a cleanup still going after that is left to the open journal at the next start."""
        wait = self.checkpoint_wait_s + REAP_WAIT_S + EARLIER_RUN_MARGIN_S if wait is None else wait
        pending = [t for t in self._cleanups if not t.done()]
        if pending:
            await asyncio.wait(pending, timeout=wait)

    async def _say_unavailable(self):
        """Tell the coordinator every device of this worker is out (an immediate heartbeat with ok false): the
        GPUs and the CPU slot, so a job this stopping worker just paused is not offered back to it."""
        try:
            uuids = [d["uuid"] for d in self.recorded_devices()]
        except RuntimeError:
            return
        if self.cpu_slot:
            uuids.append(jobs.CPU_DEVICE)
        self.bad_devices.update(uuids)
        if self._ctl_writer is not None:
            payload = [{"uuid": u, "ok": False, "mcells_per_s": self._speed.get(u, 0.0)} for u in uuids]
            with contextlib.suppress(Exception):
                await self._send(self._ctl_writer, {"type": "heartbeat", "devices": payload})

    # --- checkpoints held on this machine ---------------------------------------------------------

    def _job_folder(self, job):
        return self.work_root / "jobs" / store.job_dir(job).name

    @staticmethod
    def _write_sidecar(work, job, step, device):
        """What `hello` reports: the newest checkpoint of this job (the solver's own files are binary). The
        card guard's mark of the job's earlier record (`guard`, _mark_guard) and a lost card's (`lost`,
        _mark_lost) are kept: a checkpoint line after them must not erase them (an owner's resume clears them
        on purpose)."""
        record = {"job": job, "step": int(step), "device": device, "written": time.time()}
        with contextlib.suppress(OSError, ValueError, TypeError, AttributeError):
            old = json.loads((work / "checkpoint.json").read_text())
            for key in ("guard", "lost"):
                if old.get("job") == job and isinstance(old.get(key), str) and old[key]:
                    record[key] = old[key]
        with contextlib.suppress(OSError):
            tmp = work / "checkpoint.tmp"
            tmp.write_text(json.dumps(record))
            os.replace(str(tmp), str(work / "checkpoint.json"))

    @staticmethod
    def _mark_guard(work, job, reason):
        """Marks the job's checkpoint (its sidecar, when the folder holds one) as stopped by the card guard,
        with `reason` (the job's reason), or clears the mark when `reason` is None. A worker that lists the
        checkpoint in its hello says so (held_checkpoints), so a job whose report was lost (the session
        dropped, the worker or agent restarted between the marker and the report) is paused by the coordinator
        instead of resumed by itself (Scheduler._reconcile_checkpoints). Written atomically; errors are
        ignored (the stand-down still keeps the device out)."""
        Worker._mark_checkpoint(work, job, "guard", reason)

    @staticmethod
    def _mark_lost(work, job, reason):
        """As _mark_guard, for a run that lost its eGPU while it had it open (key "lost"): a hello after a
        lost report turns the coordinator's hold for the checkpoint into the same pause for its owner."""
        Worker._mark_checkpoint(work, job, "lost", reason)

    @staticmethod
    def _mark_checkpoint(work, job, key, reason):
        """Sets `key` to `reason` (cut at 300 characters) in the job's checkpoint.json, or drops it when
        `reason` is None; nothing when the folder holds no checkpoint of the job. Written atomically; errors
        are ignored."""
        path = work / "checkpoint.json"
        with contextlib.suppress(OSError, ValueError, TypeError, AttributeError):
            data = json.loads(path.read_text())
            if data.get("job") != job:
                return
            if reason is None:
                if data.pop(key, None) is None:
                    return
            else:
                data[key] = str(reason)[:300]
            tmp = work / "checkpoint.tmp"
            tmp.write_text(json.dumps(data))
            os.replace(str(tmp), str(path))

    def held_checkpoints(self):
        """[{"job", "step", "device"}] for the job folders that hold a checkpoint (validated, capped); with
        "guard" (the job's reason) for one the card guard stopped (_mark_guard), "lost" for one whose run lost
        its eGPU while it had it open (_mark_lost)."""
        out = []
        for side in sorted((self.work_root / "jobs").glob("*/checkpoint.json")):
            try:
                data = json.loads(side.read_text())
                job, step, dev = data["job"], data["step"], data.get("device")
                if (
                    not (isinstance(job, str) and re.match(r"^[0-9a-f]{32}$", job))
                    or isinstance(step, bool)
                    or not isinstance(step, int)
                    or step < 0
                    or store.job_dir(job).name != side.parent.name
                    or job in self.running
                ):
                    continue
            except (OSError, ValueError, KeyError, TypeError):
                continue
            entry = {"job": job, "step": step, "device": dev if isinstance(dev, str) else None}
            for key in ("guard", "lost"):
                if isinstance(data.get(key), str) and data[key]:
                    entry[key] = data[key][:300]
            out.append(entry)
        return out[:MAX_CHECKPOINTS_IN_HELLO]

    def sweep_jobs(self, now=None):
        """Remove job folders nobody can use: leftovers without a checkpoint, and checkpoints older than the
        retention time (7 days). A folder of a job that is running now is never touched."""
        now = time.time() if now is None else now
        for folder in list((self.work_root / "jobs").glob("*")):
            if not folder.is_dir() or any(self._job_folder(j) == folder for j in self.running):
                continue
            keep = False
            with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
                written = json.loads((folder / "checkpoint.json").read_text())["written"]
                keep = now - float(written) < RETENTION_S
            if not keep:
                shutil.rmtree(str(folder), ignore_errors=True)
        for src in list((self.work_root / "builds").glob("*/src")):  # a task job cut off by a crash
            lock = self._build_locks.get(src.parent.name)
            if lock is not None and lock.locked():
                continue
            build_dir, _ = tasks.read_manifest(src.parent)
            tasks.clear_tree(src, build_dir or jobs.DEFAULT_BUILD_DIR)

    async def sweep_builds(self, now=None):
        """Remove the build trees (builds/NAME) no task job has used for BUILD_RETENTION_S: the newest time
        stamp of the folder, its manifest and its source tree (each job of the build changes them) says when.
        A tree is removed holding its build lock, in the file pool (a large tree must not hold up the event
        loop, whose watchdog would kill a running solve), and never while a job has the lock; a job that wants
        that build meanwhile waits for the lock and then starts from a clean tree."""
        now = time.time() if now is None else now
        for folder in sorted((self.work_root / "builds").glob("*")):
            if not folder.is_dir():
                continue
            used = 0.0
            for p in (folder, folder / tasks.MANIFEST, folder / "src"):
                with contextlib.suppress(OSError):
                    used = max(used, p.stat().st_mtime)
            lock = self._build_lock(folder.name)
            if now - used < BUILD_RETENTION_S or lock.locked():
                continue
            async with lock:
                await self._in_thread(shutil.rmtree, str(folder), True)

    def _discard(self, job):
        """The coordinator does not need this job's checkpoint any more (cancelled, restarted, abandoned).
        While a run of the job still has the folder, the run's own cleanup removes it, kept or not
        (_run_offer); before 2026-12-29 a discard in that window was lost when the run kept its folder (the
        review of 8a9ea75)."""
        if job in self.tasks or job in self.running:
            self._discarded.add(job)
            return
        if isinstance(job, str) and re.match(r"^[0-9a-f]{32}$", job):
            shutil.rmtree(str(self._job_folder(job)), ignore_errors=True)

    async def _session(self, data_hash, solver_version):
        reader, writer = await self._connect()
        self._ctl_writer = writer
        beat = dog = None
        try:
            await self.probe_checkpoint()
            await self.probe_build()
            devs = await self.devices_for_hello()
            # what the hello says about each device is current: a stand-down or re-enable recorded since the
            # last heartbeat, a wait after a failed open that ended (a reconnect in the same process)
            self._reload_stand_downs()
            self._expire_wedged()
            self.sweep_jobs()  # before the hello lists what is held: nothing past its retention is reported
            await self._send(writer, self.hello(devs, data_hash, solver_version))
            self._rehello = False  # this hello offers every re-recorded GPU's new uuid already (_rekey)
            # after the hello: a large tree's removal must not hold it past the coordinator's 30 s wait
            asyncio.ensure_future(self.sweep_builds()).add_done_callback(_report_sweep)
            self._heard = asyncio.get_running_loop().time()
            self.connected.set()
            self._status(connected=True, last_error=None, device=devs[0]["name"] if devs else None)
            beat = asyncio.ensure_future(self._beat(writer))
            dog = asyncio.ensure_future(self._watchdog(writer))
            while True:
                msg = await protocol.read_message(reader)
                if msg is None:
                    return
                self._heard = asyncio.get_running_loop().time()
                kind = msg["type"]
                if kind == "offer":
                    self._start_offer(msg, writer)
                elif kind == "cancel":
                    self._cancel(msg["job"])
                elif kind == "discard":
                    self._discard(msg["job"])
                elif kind == "refused":
                    raise WorkerRefused(msg["reason"])
        finally:
            if beat:
                beat.cancel()
            if dog:
                dog.cancel()
            self._on_session_end()
            with contextlib.suppress(Exception):
                writer.close()

    def _on_session_end(self):
        """The end of a session for its runs: the GPU of every running solve is kept out of hellos and
        heartbeats from now (_ending), every running solver is killed (the coordinator requeues; no orphans
        are left running) and every run's task is cancelled. The GPU is recorded here, not when the run's
        cleanup starts: that waits until the cancelled solve has unwound, and procs.pump holds the cancel
        until the solver's output closes, seconds later for an eGPU solver writing its checkpoint, while a
        reconnect's hello comes about a second after the end (the review of 1c024da). Recorded from
        _job_devices, which run_forever clears just after; a job held for a process that outlived SIGKILL is
        kept out already (_stuck_devices). The run's cleanup (or the hold's end) drops the entry."""
        for job in list(self.running):
            device = self._job_devices.get(job)
            stuck = (self._stuck_devices.get(device) or (None,))[0] == job
            if device and not jobs.is_cpu_device(device) and not stuck:
                self._ending[job] = device
        for r in list(self.running.values()):
            r.kill_tree()
        for t in list(self.tasks.values()):
            t.cancel()

    def _start_offer(self, msg, writer):
        """Starts the run of an offer as a task. A discard still pending for the job was meant for an earlier
        run's folder (it came while that run was ending): the new run starts from what the offer says, and its
        own pause must keep its folder. The run is listed among the job's runs not yet ended, so it waits for
        any earlier one (_run_offer)."""
        job = msg["job"]
        self._discarded.discard(job)
        task = asyncio.ensure_future(self._run_offer(msg, writer))
        self._job_runs.setdefault(job, []).append(task)
        task.add_done_callback(lambda t: self._run_ended(job, t))
        self.tasks[job] = task

    def _run_ended(self, job, task):
        """A run of `job` has ended (its task is done): it is no longer one of the job's runs."""
        runs = self._job_runs.get(job, [])
        if task in runs:
            runs.remove(task)
        if not runs:
            self._job_runs.pop(job, None)
        self._early_cancels.discard(task)

    def _blockers(self, job, me):
        """What run `me` must see end before it takes `job` (the take-over guard), as (tasks, processes,
        stale): the runs of the job started before it that have not ended, and the run or hold that holds the
        job if that is not `me` (tasks); every process of the job still alive (processes); and stale, True
        when the job is held by a task that has ended (no path leaves one; the job's state is then not free
        and the run counts the earlier run as not ended)."""
        runs = self._job_runs.get(job, [])
        tasks_ = [t for t in runs[: runs.index(me)] if not t.done()] if me in runs else []
        holder, stale = self._owners.get(job), False
        if holder is not None and holder is not me:
            if not holder.done():
                tasks_ += [] if holder in tasks_ else [holder]
            else:
                stale = True
        alive = [self.running.get(job), *self._children.get(job, [])]
        procs_ = [r for r in alive if r is not None and r.proc.returncode is None]
        return tasks_, procs_, stale

    def _earlier_runs_wait_s(self):
        """How long a run waits for the earlier runs of its job to end: their cleanup waits for each killed
        process REAP_WAIT_S plus its grace (an eGPU solve's is checkpoint_wait_s, and its kill turns into
        SIGKILL after that grace), and EARLIER_RUN_MARGIN_S covers the rest of that cleanup."""
        return REAP_WAIT_S + self.checkpoint_wait_s + EARLIER_RUN_MARGIN_S

    def _hold_job(self, job, me, device):
        """`me` now holds the job's state (every earlier run of it has ended): its status entry, and a cancel
        that reached it while it waited becomes its cancel mark."""
        self._owners[job] = me
        self._job_status(job, device=device)
        if me in self._early_cancels:
            self._early_cancels.discard(me)
            self.cancelled.add(job)

    def _drop_job_state(self, job, work, keep):
        """The end of the hold on `job` by the run (or hold) that held it: its solver, children, checkpoint
        folder, holder and status entry are dropped, and its folder too unless `keep` (a discard that came
        meanwhile overrules `keep`)."""
        self.running.pop(job, None)
        self._children.pop(job, None)
        self._ckpt_dirs.pop(job, None)
        self._solves.pop(job, None)
        self._owners.pop(job, None)
        self._ending.pop(job, None)  # its GPU is no longer kept out for this job's cleanup
        self._job_done(job)
        if job in self._discarded:  # the coordinator discarded its checkpoint meanwhile
            self._discarded.discard(job)
            keep = False
        if not keep:
            shutil.rmtree(str(work), ignore_errors=True)

    def _cancel_gentle(self, job):
        """Cancels the kill timer of a gentle stop of `job` (_stop_gently), if one is armed."""
        timer = self._gentle_timers.pop(job, None)
        if timer is not None:
            timer.cancel()

    def _stand_down(self, device, why, how=STAND_DOWN_HOW):
        """Stands `device` down until a person re-enables it, recorded in stood_down.json as after a second
        failed open (_wedge_check), with `why` and `how` (a format with {uuid}: what to do, then the re-enable
        command) as the reason. The record is written before this returns, so a worker or agent restarted
        right after keeps the device out."""
        self._reload_stand_downs()
        entry = dict(self._stand_downs.get(device) or {"failures": 0})
        entry.update(stood_down=True, since=time.time(), reason=f"{why}; " + how.format(uuid=device))
        self.bad_devices.add(device)
        self._set_stand_down(device, entry)

    def _drop_task(self, job, me):
        """`me` has ended: if it is the job's entry in `tasks`, the entry goes back to the newest earlier run
        still ending (a run that ended while it waited for it), or away. Another run's entry is left alone."""
        if self.tasks.get(job) is not me:
            return
        left = [t for t in self._job_runs.get(job, []) if t is not me and not t.done()]
        if left:
            self.tasks[job] = left[-1]
        else:
            self.tasks.pop(job, None)

    def hello(self, devs, data_hash="", solver_version=""):
        """The hello this worker sends when it connects. A worker with task jobs on also says "task" in its
        features and lists its capabilities; any other worker's hello is exactly what it was before."""
        hello = {
            "type": "hello",
            "protocol": protocol.PROTOCOL_VERSION,
            "name": "worker",
            "devices": self._wire_devices(devs),
            "solver_version": solver_version,
            "data_hash": data_hash,
            "watchdog_s": self.watchdog_s,
            # the longest job this worker will run: lets the coordinator keep a longer job away from it
            "limits": {"max_minutes": self.caps["max_minutes"]},
            "agent_rev": self.agent[0],
            "agent_dirty": self.agent[1],
            # this worker can pause a job at a checkpoint and resume it (an older worker says nothing)
            # and it compares the real run's grid with a job's fingerprint (preflight.py)
            "features": (["checkpoint"] if self.checkpoint else [])
            + (["fingerprint"] if self.fingerprint_check else [])
            + (["task"] if self.task_jobs else []),
            "checkpoints": self.held_checkpoints() if self.checkpoint else [],
            # the RAM available now, so a job too big for it waits (hostmem.py; {}: the system did not say)
            "host": hostmem.available(),
        }
        if self.task_jobs:
            hello["capabilities"] = self.task_capabilities()
        return hello

    def task_capabilities(self):
        """What this worker offers task jobs: its operating system (os:macos, os:windows, os:linux), every
        program on its task_commands, and what its owner added (task_capabilities: msvc, openems), lowercase.
        The owner vouches for them: nothing is probed (on the PC, cmake is only on PATH inside the developer
        shell its task_wrapper enters)."""
        return sorted({tasks.os_capability(), *(c.lower() for c in self.task_commands), *self.task_extra})

    def task_refusal(self, spec):
        """Why this worker will not run the task job `spec`, or "": task jobs off, a command whose program is
        not on task_commands, or a need it does not have. Checked by the worker itself for every offer: the
        coordinator's routing is not trusted to have done it."""
        if not self.task_jobs:
            return "this worker does not take task jobs (task_jobs is off in its agent settings)"
        allowed = {c.lower() for c in self.task_commands}
        for argv in spec["task"]["steps"]:
            if argv[0].lower() not in allowed:
                return (
                    f"{argv[0]!r} is not on this worker's task_commands ({', '.join(self.task_commands)}): "
                    "it starts only the programs its owner listed"
                )
        missing = sorted(set(jobs.task_needs(spec)) - set(self.task_capabilities()))
        if missing:
            return "this worker does not have: " + ", ".join(missing)
        return ""

    async def _beat(self, writer):
        """Liveness only. No Vulkan call (that would be GPU use outside a turn): device health is what
        the pre-job check last found, speeds are what finished jobs measured."""
        while True:
            await asyncio.sleep(self.heartbeat)
            msg = self._heartbeat_message()
            await self._send(writer, msg)
            self._heartbeat_level(msg)
            self._status()  # the file's "updated" time is the agent's proof of life
            if self.log_file is not None:
                rotate_log(self.log_file, sys.stdout)
            if not await self._maybe_switch_solver(writer):
                self._maybe_rehello(writer)

    def _heartbeat_message(self, also=()):
        """A heartbeat: each known device's health and speed (and, for a stood-down device, why and how to
        re-enable it), and this machine's RAM and memory pressure. The devices in `also` are listed even when
        nothing else would list them (a device back in service after a stuck process exited)."""
        back = self._reload_stand_downs() | self._expire_wedged()
        # a corrupt open journal's block that a person lifted (enable_device): every eGPU is listed again once
        blocked = bool(self._journal_block_reason())
        if self._was_blocked and not blocked:
            back |= self._recorded_egpus()
        self._was_blocked = blocked
        down = self._down_set()
        # an eGPU kept out for want of a card guard, and a GPU whose run is still ending, are listed even when
        # nothing else names them
        guardless = self._recorded_egpus() if EXIT_CARD_GUARD not in self.solver_exits else set()
        known = (
            set(self._speed)
            | self.bad_devices
            | back
            | down
            | set(also)
            | guardless
            | set(self._ending.values())
        )
        payload = []
        for u in known:
            ok = u not in self.bad_devices and not self._kept_out(u)
            if u in self._ending.values():
                self._said_ending.add(u)
            d = {"uuid": u, "ok": ok, "mcells_per_s": self._speed.get(u, 0.0)}
            if u in down:
                d["stood_down"] = self._stand_down_reason(u)
            payload.append(d)
        return {"type": "heartbeat", "devices": payload, "host": hostmem.available()}

    def _expire_wedged(self):
        """Ends the waits after a failed open whose time is up (the device is offered again, unless it is
        stood down) and cuts a wait that ends further ahead than wedge_retry_s to that (a wall clock set back
        while it waited); the record is rewritten when anything changed. Returns the uuids offered again."""
        now = time.time()
        back, changed = set(), False
        for uuid_, until in list(self._wedged.items()):
            if now >= until and not self._stood_down(uuid_):
                del self._wedged[uuid_]
                self.bad_devices.discard(uuid_)
                back.add(uuid_)  # said ok once, even with no speed measured yet
                changed = True
            elif until > now + self.wedge_retry_s:
                self._wedged[uuid_] = now + self.wedge_retry_s
                changed = True
        if changed:
            self._save_wedged()
        return back

    def _stand_down_file(self):
        """The work folder's record of failed opens and stand-downs (STAND_DOWN_FILE)."""
        return self.work_root / STAND_DOWN_FILE

    def _stand_down_reason(self, uuid_):
        """Why the device is stood down and what to do (its record's reason), or the failed-open advice when
        the record has none."""
        reason = self._stand_downs.get(uuid_, {}).get("reason")
        if not reason and self._journal_block_reason() and self._is_egpu(uuid_):
            return self._journal_block_reason()
        if not reason and self._stand_downs_problem:
            return self._unreadable_why()
        return reason or STAND_DOWN_HOW.format(uuid=uuid_)

    def _unreadable_why(self):
        """What a stood-down eGPU says while stood_down.json cannot be read."""
        return (
            f"{STAND_DOWN_FILE} {self._stand_downs_problem}: every eGPU is kept out; check each card (a card "
            "guard stop may be recorded there), then repair or remove the file"
        )

    def _stood_down(self, uuid_):
        """Whether the device is stood down until a person re-enables it: its record says so, or the record
        cannot be read and it is an eGPU (fail closed)."""
        if self._stand_downs.get(uuid_, {}).get("stood_down"):
            return True
        if self._journal_block_reason() and self._is_egpu(uuid_):  # a corrupt open journal: fail closed
            return True
        return bool(self._stand_downs_problem) and self.recorded_backend(uuid_) == "tinygpu"

    def _reload_stand_downs(self):
        """Re-reads stood_down.json when it changed (one stat per heartbeat; `agent configure --enable-device`
        edits it); stood-down devices are kept out (bad_devices), and the ones a person re-enabled come back.
        Returns the uuids that came back."""
        self._flush_unsaved_downs()
        try:
            st = self._stand_down_file().stat()
            stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = None
        if stamp == self._stand_down_stamp:
            return set()
        self._stand_down_stamp = stamp
        old = self._down_set()
        records, problem = load_stand_downs(self._stand_down_file())
        if problem and problem != self._stand_downs_problem:
            print(f"worker: {self._unreadable_why_for(problem)}", flush=True)
            self._status(last_error=self._unreadable_why_for(problem)[:300])
        self._stand_downs_problem = problem
        # on a problem the records held in memory stay (a non-eGPU stood down, too); stand-downs not yet
        # written stay in any case
        self._stand_downs = {**(self._stand_downs if problem else records), **self._unsaved_downs}
        now = self._down_set()
        self.bad_devices.update(now)
        back = old - now
        for u in back:
            self.bad_devices.discard(u)
            if self._wedged.pop(u, None) is not None:
                self._save_wedged()
        return back

    def _unreadable_why_for(self, problem):
        """The log line for a stood_down.json that cannot be read (`problem`)."""
        return (
            f"{self._stand_down_file()} {problem}: every recorded eGPU is kept out until it is repaired or "
            "removed (check each card first: a card guard stop may be recorded in it)"
        )

    def _down_set(self):
        """The devices stood down now: by their record, and every recorded eGPU while the record cannot be
        read."""
        down = {u for u in self._stand_downs if self._stood_down(u)}
        if self._stand_downs_problem or self._journal_block_reason():
            down |= self._recorded_egpus()
        return down

    def _set_stand_down(self, device, entry):
        """Records `device`'s stand-down `entry` (None: drops its record, a run that opened the card) in
        memory at once and on disk under the lock (update_stand_downs), merging what the file holds now (a
        person's re-enable of another device is kept). A failed write (a full disk, a record that cannot be
        read) keeps a stand-down in memory, says so loudly (the log, the status file's stand_down_unsaved,
        which the doctor reads) and is written again at each heartbeat (_flush_unsaved_downs)."""
        if entry is None:
            self._stand_downs.pop(device, None)
            self._unsaved_downs.pop(device, None)
        else:
            self._stand_downs[device] = dict(entry)
        try:
            records = update_stand_downs(self.work_root, device, entry)
        except (OSError, StandDownsUnreadable) as e:
            if entry is not None:
                self._unsaved_downs[device] = dict(entry)
                why = (
                    f"the stand-down of {device} is NOT RECORDED on disk ({e}); it is kept out in memory only"
                )
                print(f"worker: {why}", flush=True)
                self._status(last_error=why[:300])
            self._status_unsaved()
            return
        self._unsaved_downs.pop(device, None)
        self._stand_downs = {**records, **self._unsaved_downs}
        with contextlib.suppress(OSError):
            st = self._stand_down_file().stat()
            self._stand_down_stamp = (st.st_mtime_ns, st.st_size)
        self._status_unsaved()

    def _journal_file(self):
        """The work folder's open journal (CARDS_OPEN_FILE)."""
        return self.work_root / CARDS_OPEN_FILE

    def _read_journal(self):
        """(entries, problem): the open journal's {device uuid: entry} and None, ({}, None) when there is no
        file, or ({}, why) when it exists but cannot be used (_journal_corrupt then fails closed): unreadable,
        not JSON, nested too deeply for the parser (RecursionError, not a ValueError), not an object, or with
        an entry that is not an object (_journal_open writes only objects, so such an entry is damage, and
        dropping it would forget the device it names: the 2026-12-31 review)."""
        path = self._journal_file()
        try:
            data = json.loads(path.read_text())
        except FileNotFoundError:
            return {}, None
        except (OSError, ValueError, RecursionError) as e:
            return {}, f"cannot be read ({type(e).__name__})"
        if not isinstance(data, dict):
            return {}, "is not a JSON object"
        if not all(isinstance(v, dict) for v in data.values()):  # JSON keys are always text
            return {}, "has an entry that is not an object"
        return data, None

    def _journal_corrupt(self, problem):
        """A journal that cannot be read (`problem`) may name an eGPU a run had open: it is moved aside (to a
        new name beside it, never overwritten) and the block marker (JOURNAL_BLOCK_FILE) keeps every eGPU out
        until a person re-enables one (enable_device removes the marker). Errors are logged; the marker is
        written even when the move fails. When the marker cannot be written, the block is kept in memory, the
        moved journal is put back (so the next start meets it again) and JournalBlockUnrecorded is raised: an
        in-memory block alone ends with this worker, and its next start would offer every eGPU (the
        2026-12-31 review)."""
        path = self._journal_file()
        stem, n = f"{path.name}.corrupt-{int(time.time())}-{os.getpid()}", 0
        moved = path.with_name(stem)
        while (
            moved.exists()
        ):  # an earlier corrupt journal moved aside in the same second is never overwritten
            n += 1
            moved = path.with_name(f"{stem}-{n}")
        try:
            os.replace(str(path), str(moved))
        except OSError as e:
            moved = None
            print(f"worker: {path} could not be moved aside ({e})", flush=True)
        why = (
            f"{CARDS_OPEN_FILE} {problem} (moved to "
            f"{moved.name if moved else 'nowhere: it is still there'}): "
            "an eGPU a run had open may be named in it, so every eGPU is kept out; check the cards, then: "
            "emfdtd-farm agent configure --enable-device UUID"
        )
        try:
            write_record(self.work_root / JOURNAL_BLOCK_FILE, {"reason": why, "since": time.time()})
        except OSError as e:  # kept in memory, the journal put back, then raised (see above)
            self._journal_blocked = why
            back = moved is None  # a journal that could not be moved is still in place
            if moved is not None:
                try:
                    os.replace(str(moved), str(path))
                    back = True
                except OSError as e2:
                    print(f"worker: {moved} could not be put back as {path} ({e2})", flush=True)
            on_disk = f"{CARDS_OPEN_FILE} is in place for the next start" if back else "NOTHING on disk does"
            failed = (
                f"{JOURNAL_BLOCK_FILE} NOT RECORDED ({e}); every eGPU is kept out in memory, and {on_disk}"
            )
            print(f"worker: {failed}", flush=True)
            print(f"worker: {why}", flush=True)
            self._status(last_error=failed[:300])
            raise JournalBlockUnrecorded(failed) from e
        print(f"worker: {why}", flush=True)
        self._status(last_error=why[:300])

    def _journal_block_reason(self):
        """Why every eGPU is kept out after a corrupt open journal (the marker's reason, or the one recorded
        in memory when the marker could not be written), or None."""
        marker = self.work_root / JOURNAL_BLOCK_FILE
        if marker.exists():
            try:
                data = json.loads(marker.read_text())
                return str(data.get("reason") or "") or f"{JOURNAL_BLOCK_FILE} is there"
            except (OSError, ValueError, AttributeError):
                return f"{JOURNAL_BLOCK_FILE} is there (unreadable)"
        return self._journal_blocked

    def _is_egpu(self, uuid_):
        """Whether `uuid_` is a TinyGPU card: recorded so, or (when devices.json cannot say) by its uuid's
        prefix (TINYGPU_UUID_PREFIX)."""
        return self.recorded_backend(uuid_) == "tinygpu" or str(uuid_).startswith(TINYGPU_UUID_PREFIX)

    def _journal_open(self, device, job, running):
        """Records in the open journal that the run of `job` has `device` open (its solver's pid and start
        time when known), written before this returns. A journal that cannot be read is moved aside first
        (_journal_corrupt: never overwritten with only this entry). A failed write is said in the log and the
        status file (the run itself is judged as usual). When the corrupt journal's block marker cannot be
        written either, this returns without writing (the journal is back in place, so overwriting it would
        lose it) and without raising: it is called while the run's output is read, and a raise would stop that
        reading with the solver holding the card; every eGPU stays kept out in memory and, once put back, the
        journal keeps them out at the next start."""
        if not device or jobs.is_cpu_device(device):
            return
        entries, problem = self._read_journal()
        if problem:
            try:
                self._journal_corrupt(problem)
            except JournalBlockUnrecorded:
                return  # said and kept in memory by _journal_corrupt; the run is judged as usual
            entries = {}
        pid = running.proc.pid
        entries[device] = {"job": job, "pid": pid, "start": self._starts.get(pid), "since": time.time()}
        try:
            write_record(self._journal_file(), entries)
        except OSError as e:
            why = f"{CARDS_OPEN_FILE} NOT RECORDED ({type(e).__name__}: {e})"
            print(f"worker: {why}", flush=True)
            self._status(last_error=why[:300])

    def _journal_close(self, device, job):
        """Drops `device`'s entry from the open journal if it is `job`'s (its end has been judged), unless the
        device's stand-down is held in memory only (_unsaved_downs: the journal still stands it down at the
        next start, until the record is written)."""
        if device in self._unsaved_downs:
            return
        entries, problem = self._read_journal()
        if problem or (entries.get(device) or {}).get("job") != job:
            return
        entries.pop(device)
        with contextlib.suppress(OSError):
            write_record(self._journal_file(), entries)

    def _journal_drop_device(self, device):
        """Drops `device`'s entry from the open journal, whoever's (its stand-down has just been written)."""
        entries, problem = self._read_journal()
        if problem or device not in entries:
            return
        entries.pop(device)
        with contextlib.suppress(OSError):
            write_record(self._journal_file(), entries)

    def _stand_down_journaled(self):
        """At start: every eGPU the open journal still names had a run whose end was never judged (the
        worker exited first: a stop that did not wait for a slow solver, a crash), so it is stood down until a
        person re-enables it, the reason naming the job and whether its solver is still alive (a solver still
        running past its worker is one that also outlived the kill). A journal that cannot be read is moved
        aside and every eGPU kept out (_journal_corrupt). The journal then keeps only the entries whose
        stand-down could not be written (_unsaved_downs), so a next start still sees them."""
        entries, problem = self._read_journal()
        if problem:
            self._journal_corrupt(problem)
            return
        for device, entry in entries.items():
            job, pid, start = str(entry.get("job") or "?"), entry.get("pid"), entry.get("start")
            alive = isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 and (
                procs.start_time(pid) == start if start else _pid_alive(pid)
            )  # fmt: skip
            state = "still running" if alive else "gone"
            self._stand_down(
                device,
                f"{LOST_WHY} and its end was never judged: the worker stopped first (job {job[:8]}, solver "
                f"pid {pid} {state})",
                LOST_HOW,
            )
        if entries:
            keep = {d: e for d, e in entries.items() if d in self._unsaved_downs}
            with contextlib.suppress(OSError):
                write_record(self._journal_file(), keep)

    def _flush_unsaved_downs(self):
        """Writes again the stand-downs a failed write kept in memory (at each heartbeat and reload)."""
        for device, entry in list(self._unsaved_downs.items()):
            try:
                update_stand_downs(self.work_root, device, entry)
            except (OSError, StandDownsUnreadable):
                return
            del self._unsaved_downs[device]
            self._journal_drop_device(
                device
            )  # the record keeps it out now: the journal's entry is not needed
            print(f"worker: the stand-down of {device} is recorded on disk now", flush=True)
            self._status_unsaved()

    def _status_unsaved(self):
        """The status file's stand_down_unsaved: {device: reason} of the stand-downs held in memory only."""
        self._status(stand_down_unsaved={u: e.get("reason", "") for u, e in self._unsaved_downs.items()})

    def _wedge_file(self):
        """The work folder's record of each eGPU's wait after a failed open (WEDGE_FILE)."""
        return self.work_root / WEDGE_FILE

    def _wedge_left(self, uuid_):
        """Seconds until a device that failed to open is offered again (0: it is not waiting)."""
        return max(0.0, self._wedged.get(uuid_, 0.0) - time.time())

    def _load_wedged(self):
        """Reads WEDGE_FILE at start: each device still inside its wait is kept out (bad_devices, and not ok
        in the hello) until its time; an ended wait is dropped. A time further ahead than wedge_retry_s (a
        clock set back, a file edited by hand) is cut to that, so nothing keeps a card out for ever. A damaged
        file is ignored with a line in the worker's log, and rewritten without what could not be used."""
        path = self._wedge_file()
        try:
            data = json.loads(path.read_text())
            if not isinstance(data, dict):
                raise ValueError("not a JSON object")
        except FileNotFoundError:
            return
        except Exception as e:  # any damage (deep nesting raises RecursionError): never stop the start
            print(f"worker: {path} ignored (the eGPU wait it records cannot be read: {e!r:.200})", flush=True)
            data = None
        now = time.time()
        kept = {}
        for uuid_, until in (data or {}).items():
            try:
                if isinstance(until, bool) or not isinstance(until, (int, float)):
                    raise TypeError(f"{type(until).__name__}, not a time")
                until = float(until)  # a huge whole number raises OverflowError
            except Exception as e:
                print(f"worker: {path}: the entry for {str(uuid_)[:40]!r} ignored ({e!r:.200})", flush=True)
                continue
            if until > now:
                kept[str(uuid_)] = min(until, now + self.wedge_retry_s)
        self._wedged = kept
        self.bad_devices.update(kept)
        if kept != data:
            self._save_wedged()

    def _save_wedged(self):
        """Writes WEDGE_FILE (errors are reported in the status file, not raised: the wait in memory still
        holds for this process)."""
        try:
            write_record(self._wedge_file(), self._wedged)
        except OSError as e:
            self._status(last_error=f"could not record the eGPU's wait after a failed open: {e}"[:300])

    def _opened(self, device):
        """A run on the device got past opening it (it finished or paused): its failed opens count from 0."""
        if device in self._stand_downs and not self._stood_down(device):
            self._set_stand_down(device, None)

    def watch_memory(self, loop):
        """Starts the memory watch once (memguard.Watch: events where the system has them); each level change
        is handled by _on_pressure on `loop`."""
        if self._memory_watch is None:
            self._memory_watch = memguard.Watch(lambda lvl: loop.call_soon_threadsafe(self._on_pressure, lvl))
            self._memory_watch.start()

    def _heartbeat_level(self, msg):
        """Hands the level a heartbeat read to _on_pressure when it differs from the one the worker last acted
        on. Why (2026-12-24 test): macOS delivers memory-pressure events to selected processes only, so a
        missed "normal" would leave the worker at critical, stopping every solver it starts, and a missed
        "critical" would go unanswered; the heartbeat reads the level anyway, so this needs no timer."""
        level = msg.get("host", {}).get("pressure")
        if level is not None and level != self._pressure:
            self._on_pressure(level)

    def _on_pressure(self, level):
        """A new memory level: the coordinator hears it at once (an extra heartbeat; at warn and critical it
        offers this worker nothing new). At critical every running solver that writes checkpoints gets its
        stop file (it saves one, exits, and the job is reported paused "memory", held here until the level is
        normal); any other running solver is killed and its job sent back to the queue."""
        previous, self._pressure = self._pressure, level
        if level == previous:
            return
        if self._ctl_writer is not None:
            asyncio.ensure_future(self._send(self._ctl_writer, self._heartbeat_message()))
        if level != "critical":
            return
        loop = asyncio.get_running_loop()
        for job, running in list(self.running.items()):
            folder = self._ckpt_dirs.get(job)
            if folder is not None:
                self._memory_paused.add(job)
                with contextlib.suppress(OSError):
                    (folder / "stop").write_text("stop\n")
                # as graceful_stop: a solver that does not checkpoint and leave in time is killed
                loop.call_later(self.checkpoint_wait_s + 15.0, self._kill_if_running, job, running)
            else:
                self._memory_killed.add(job)
                running.kill_tree()

    def _killed_message(self, job, lease):
        """What the coordinator hears about a solver this worker killed: a retry for one stopped at critical
        memory pressure (it writes no checkpoint, so it starts again from step 0, wherever there is room);
        otherwise "stopped" (a cancel: the solver is dead and the GPU turn can go)."""
        if job in self._memory_killed:
            self._memory_killed.discard(job)
            return {
                "type": "fail", "job": job, "lease": lease, "retry": True, "memory": True,
                "reason": "stopped at critical memory pressure on this worker (no checkpoint to pause at); "
                "queued again",
            }  # fmt: skip
        return {"type": "stopped", "job": job, "lease": lease}

    @staticmethod
    def _pause_why(memory, timed_out):
        """Why a solver left at a checkpoint: "memory" (critical pressure), "ceiling" or "stopped"."""
        if memory:
            return "memory"
        return "ceiling" if timed_out else "stopped"

    def _kill_if_running(self, job, running):
        """Kills `running` if it is still job `job`'s solver (a memory stop that did not end in time); the job
        is then reported as a memory retry, not as a cancel (_killed_message)."""
        if self.running.get(job) is running:
            self._memory_paused.discard(job)
            self._memory_killed.add(job)
            running.kill_tree()

    def _track(self, job, running):
        """Registers a solver that has just started. If the machine is already at critical memory pressure (it
        changed while the job was being set up) the solver is stopped at once and the job queued again."""
        self.running[job] = running
        if hostmem.pressure() == "critical":  # read now: a missed "normal" event must not kill every new job
            self._memory_killed.add(job)
            running.kill_tree()

    async def _maybe_switch_solver(self, writer):
        """Between jobs only: if the agent configuration now names another solver, and it reports a build,
        use it and end the session; the reconnect's hello then reports the new build, as a restart would.
        Kept back while this worker holds a paused job's checkpoint: a checkpoint resumes only on the binary
        that wrote it (docs/checkpoint.md). Returns True when it switched."""
        if self.solver_source is None or self.tasks or self.running:
            return False
        try:
            new = str(self.solver_source())
        except Exception as e:  # noqa: BLE001  a bad or half-written agent.json must not stop a working worker
            self._status(last_error=f"agent configuration not read, solver kept: {e}"[:300])
            return False
        if new == self.solver:
            return False
        stamp = None
        with contextlib.suppress(OSError):
            st = os.stat(new)
            stamp = (st.st_mtime_ns, st.st_size)
        if self._declined == (new, stamp):
            return False
        if self.checkpoint and self.held_checkpoints():
            self._status(
                last_error=f"agent configuration names {new}; {self.solver} is kept while a paused job's "
                "checkpoint needs it"
            )
            return False
        try:
            code, text = await self._child(None, [new, "--build-info"], str(self.work_root), 30.0)
        except (OSError, asyncio.TimeoutError):
            code, text = 1, ""
        rev, _ = solver_rev.parse_build_info(text) if code == 0 else (None, None)
        if not rev:
            self._declined = (new, stamp)
            self._status(
                last_error=f"agent configuration names {new}, which reports no build: {self.solver} kept"
            )
            return False
        if self.tasks or self.running:  # an offer came while the new solver was asked: try at the next beat
            return False
        old, self.solver, self._tiers, self._solver_stamp = self.solver, new, None, None
        self._status(last_error=None, solver=new, previous_solver=old)
        writer.close()  # the session ends; run_forever reconnects and probes the new build before its hello
        return True

    # --- one job ------------------------------------------------------------------------------

    async def _transfer(self, job, what):
        ctx = pki.client_context(self.bundle)
        reader, writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port, ssl=ctx), 15)
        writer.write(protocol.encode({"type": "transfer_open", "job": job, "what": what}))
        await writer.drain()
        return reader, writer

    async def _run_offer(self, offer, ctl):  # noqa: C901  (complexity ratchet: split when next touched)
        job, lease, device = offer["job"], offer["lease"], offer["device"]
        cpu = jobs.is_cpu_device(device)  # the CPU slot: no GPU turn, no GPU check, its own queue
        work = self.work_root / "jobs" / store.job_dir(job).name
        fail = {"type": "fail", "job": job, "lease": lease, "retry": False}
        keep = False  # a paused job keeps its folder: the checkpoint is in it
        ckpt = self._checkpoint_plan(offer, work)
        me = asyncio.current_task()
        earlier = any(self._blockers(job, me))
        if not earlier:
            self._hold_job(job, me, device)
        try:
            if not earlier:  # a cancel that came before this run's first step: nothing is touched
                self._check_cancelled(job)
            if cpu and not self.cpu_slot:
                raise jobs.JobError("this worker offers no CPU slot")
            if cpu != jobs.wants_cpu(offer.get("spec")):
                raise jobs.JobError("this job and the device it was offered disagree on CPU or GPU")
            if not cpu and device in self._rekeyed:  # recorded again under a new uuid (_rekey): no GPU call
                await self._refuse_device(ctl, device, self._rekeyed_why(device))
            own_turn = not cpu and self._own_lock(device) is not None  # device_locks: its own turn
            if not cpu and not own_turn and self.mode == "coordinator" and offer.get("turn") is not True:
                raise jobs.JobError("this worker only runs jobs while the coordinator holds the GPU turn")
            await self._send(ctl, {"type": "accept", "job": job, "lease": lease})
            if earlier:
                # An earlier run of this job is still ending here (an eGPU solve whose session dropped has its
                # grace to checkpoint and close the card, and the coordinator offered the job again after the
                # reconnect). This run waits for it rather than refusing: a refusal costs the job one of its
                # two attempts (the scheduler gives one back only for memory pressure or a refused
                # checkpoint), and the coordinator would offer the job straight back to this same device.
                # Nothing of the job is touched before the earlier run's cleanup is over, and every message
                # sent carries this offer's lease (the coordinator ignores a late one from the earlier lease).
                if not await self._wait_for_earlier(ctl, job, lease, me):
                    # still not over at the bound: the earlier run's cleanup, or a hold on a process of it
                    # that outlived SIGKILL (_hold_stuck), which lasts until that process exits. Refused,
                    # costing an attempt. A cancel that reached this run gets no "stopped": that frees the
                    # device, and the earlier run's process is still on it
                    self._early_cancels.discard(me)
                    await self._send(
                        ctl,
                        {
                            **fail, "retry": True,
                            "reason": "an earlier run of this job on this worker has not ended after "
                            f"{self._earlier_runs_wait_s():.0f} s (its cleanup, or a process of it still "
                            "alive after SIGKILL); queued again",
                        },
                    )  # fmt: skip
                    return
                if self._stop:  # the worker began to stop meanwhile: nothing new starts
                    self._early_cancels.discard(me)
                    await self._send(
                        ctl, {**fail, "retry": True, "reason": "the worker is stopping; queued again"}
                    )
                    return
                self._hold_job(job, me, device)
                self._check_cancelled(job)
            if jobs.is_task(offer.get("spec")):  # commands, not the solver: before anything asks the solver
                await self._run_task(job, lease, offer, work, ctl)
                return
            await self._phase(ctl, job, lease, "fetching the input")
            if ckpt and ckpt["resume"]:
                if not (work / "ckpt").is_dir() or not (work / "run").is_dir():
                    raise jobs.JobError(
                        f"{CHECKPOINT_REFUSED} this worker has no checkpoint of the job (it was removed)"
                    )
                shutil.rmtree(
                    str(work / "in"), ignore_errors=True
                )  # the input is fetched again; the rest stays
                (work / "in").mkdir(parents=True)
            else:
                shutil.rmtree(str(work), ignore_errors=True)
                (work / "in").mkdir(parents=True)
                (work / "run").mkdir()
                if ckpt:
                    (work / "ckpt").mkdir()
            limits = clamp_limits(offer.get("limits") or {}, self.caps)
            await self._fetch_input(job, work / "in", offer, limits)
            spec = jobs.validate(offer["spec"], await self.tiers(), limits)
            if spec.get("dry_run"):
                self._check_cancelled(job)
                await self._dry_run(job, lease, spec, work, limits, ctl)
                return
            stuck = self._stuck_devices.get(device)
            if not cpu and stuck:  # a process of another job is still alive on it after SIGKILL
                await self._refuse_device(
                    ctl, device, f"{stuck[1]}; this device is offered again once that process has exited"
                )
            if not cpu and self._stood_down(device):  # offered before the coordinator heard: never open it
                await self._refuse_device(
                    ctl, device, "the eGPU is stood down: " + self._stand_down_reason(device)
                )
            if not cpu and self._tinygpu_wrapped(device):  # its solver's signals would read as exit statuses
                await self._refuse_device(ctl, device, TINYGPU_WRAPPED_WHY)
            if not cpu and self._half_card_lines() and self.recorded_backend(device) == "tinygpu":
                with contextlib.suppress(
                    Exception
                ):  # not marked bad: a solver with both lines brings it back
                    await self._send(ctl, self._heartbeat_message(also=[device]))
                raise DeviceGone(HALF_CARD_LINES_WHY)
            if not cpu and self._no_card_guard(device):  # never open an eGPU that nothing would stop
                # not marked bad (that outlives a switch to a solver with the guard): the heartbeat names it
                # not ok by _kept_out
                with contextlib.suppress(Exception):
                    await self._send(ctl, self._heartbeat_message(also=[device]))
                raise DeviceGone(NO_GUARD_WHY)
            if not cpu and self._wedge_left(device) > 0:  # an older coordinator ignores ok false in a hello
                await self._refuse_device(
                    ctl,
                    device,
                    f"the eGPU waits {self._wedge_left(device) / 60:.1f} more min after a failed open "
                    "(docs/tinygpu.md, recovering a card); it is offered again then",
                )
            if not cpu:  # a live check, inside this device's turn; the CPU slot needs none
                await self._phase(ctl, job, lease, "checking that the GPU is present")
                why = await self._check_present(device)
                if why:
                    await self._refuse_device(ctl, device, why)
                self.bad_devices.discard(device)
            if ckpt and ckpt["resume"]:
                # its owner resumed it and the device passed every check above: the card guard's mark and a
                # lost card's have done their job (a refusal above keeps them, so a hello after it still says)
                self._mark_guard(work, job, None)
                self._mark_lost(work, job, None)
            argv = jobs.build_argv(
                self.solver,
                work / "in" / "input.json",
                spec,
                work / "run",
                device,
                checkpoint=(work / "ckpt", ckpt["every"], ckpt["resume"]) if ckpt else None,
            )
            if not self._fresh():
                raise ConnectionError("the coordinator has gone quiet: not starting the solver")
            self._check_cancelled(job)
            if ckpt:
                self._ckpt_dirs[job] = work / "ckpt"
            check = preflight.ModelCheck(spec["fingerprint"], work / "run") if "fingerprint" in spec else None
            ended = await self._solve(job, lease, argv, work, device, limits, ctl, ckpt, check)
            # paused: the checkpoint is the job's; wedged (an eGPU that would not open): the scheduler holds
            # the job for this worker, so a checkpoint it already has must still be here for that resume
            keep = ended == "paused" or (ended == "wedged" and (work / "checkpoint.json").exists())
        except jobs.JobError as e:
            await self._send(ctl, {**fail, "reason": str(e)[:300]})
        except DeviceGone as e:
            keep = (work / "checkpoint.json").exists()  # a retry may still resume from an earlier checkpoint
            await self._send(ctl, {**fail, "reason": str(e), "retry": True})
        except (protocol.ProtocolError, OSError, asyncio.TimeoutError, ssl.SSLError, RuntimeError) as e:
            keep = (work / "checkpoint.json").exists()
            with contextlib.suppress(Exception):
                reason = f"worker error: {type(e).__name__}: {e}"[:300]
                await self._send(ctl, {**fail, "reason": reason, "retry": True})
        except JobCancelled:
            pass
        except asyncio.CancelledError:
            if self._owners.get(job) is not me or job not in self.cancelled:
                # the session ended or the watchdog fired: nobody to report to. The solver is dead, but a
                # checkpoint it wrote stays: the job waits for this worker (docs/farm.md)
                keep = (work / "checkpoint.json").exists()
                raise
        finally:
            # The cleanup runs to its end even when this task is cancelled again meanwhile: a second
            # session end or coordinator restart (docs/lessons.md 41), the watchdog, or a session end that
            # reaches this run through the tasks entry a waiting later run handed back. Before, a second
            # cancel inside the reap (CancelledError passes contextlib.suppress(Exception)) ended this task
            # with the job's state left, and the next run, seeing no earlier one, started beside the solver.
            # Only a cancel of the cleanup itself (the loop shutting down) ends it early.
            cleanup = self._end_run(job, lease, ctl, work, me, keep, device)
            try:
                end = asyncio.ensure_future(cleanup)
            except RuntimeError:  # no loop any more (this coroutine was closed at shutdown): nothing can run,
                cleanup.close()  # and a card it had open is in the open journal for the next start (M3)
                raise
            self._cleanups.add(end)
            end.add_done_callback(self._cleanups.discard)
            while not end.done():
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.shield(end)

    async def _end_run(self, job, lease, ctl, work, me, keep, device):
        """The cleanup of run `me` of `job` on `device` (_run_offer's last step): it removes only what it
        still holds. A run that held the job reaps its processes first; if it still holds the job then (the
        take-over guard lets no other run take it meanwhile) it says "stopped" for a cancel and drops the
        job's entries, status and, unless `keep`, its folder; if a process outlived SIGKILL, the job stays
        held instead (_hold_stuck). A run that ended while it waited for an earlier one holds nothing but its
        own task entry, and says "stopped" if a cancel reached it (no process of its lease ever started)."""
        early = me in self._early_cancels
        self._early_cancels.discard(me)
        if self._owners.get(job) is me:
            ending = bool(device) and not jobs.is_cpu_device(device)
            if ending:  # its GPU stays out of hellos and heartbeats until this cleanup is over (_kept_out)
                self._ending[job] = device
            try:
                await self._end_held_run(job, lease, ctl, work, me, keep, device, early)
            finally:
                if ending:
                    self._ending.pop(job, None)  # (also dropped with the job's state: _drop_job_state)
                    if device in self._said_ending and device not in self._ending.values():
                        self._said_ending.discard(device)
                        await self._offer_again_after_cleanup(device)
            return
        if early:
            with contextlib.suppress(Exception):
                await self._send(ctl, {"type": "stopped", "job": job, "lease": lease})
        self._drop_task(job, me)

    async def _offer_again_after_cleanup(self, device):
        """The cleanup that kept `device` out is over: a heartbeat lists it (a device with no speed recorded
        is otherwise never named again), ok unless something else keeps it out (a process held after SIGKILL,
        a stand-down, a stopping worker). Sent to the session of the moment (a failed send is left to the next
        heartbeat, which lists the device too while it has a speed)."""
        with contextlib.suppress(Exception):
            await self._send(self._ctl_writer, self._heartbeat_message(also=[device]))

    async def _end_held_run(self, job, lease, ctl, work, me, keep, device, early):
        """_end_run for a run that held the job when its cleanup began: reaps its processes, then, if it still
        holds the job, holds it on (_hold_stuck) or drops it as _end_run says (`early`: a cancel reached it
        before it held the job)."""
        # this attempt has ended: its cancel's kill timer must not hit a later one
        self._cancel_gentle(job)
        stuck = await self._reap(job)
        if not stuck and self._owners.get(job) is me:  # (a process past SIGKILL: _hold_stuck stands it down)
            await self._judge_unwound(job)
        if self._owners.get(job) is me:
            # (a cancel that came during the reap may have armed the kill timer again: it acts only while this
            # run holds the job, _gentle_kill)
            if stuck:
                await self._hold_stuck(job, me, work, keep, stuck, lease, device)
                return
            if job in self.cancelled:
                self.cancelled.discard(job)
                with contextlib.suppress(Exception):
                    await self._send(ctl, {"type": "stopped", "job": job, "lease": lease})
            self._drop_task(job, me)
            self._drop_job_state(job, work, keep)
            return
        if early:
            with contextlib.suppress(Exception):
                await self._send(ctl, {"type": "stopped", "job": job, "lease": lease})
        self._drop_task(job, me)

    async def _hold_stuck(self, job, me, work, keep, stuck, lease, device):
        """A process of run `me` of `job` (`stuck`) is still alive after SIGKILL: a process stuck in the
        kernel, as on a wedged card (docs/hazards.md H1). The job stays held, by a task that waits for those
        processes to exit (_release_when_gone), with its solver entry and its folder (which the process may
        still write): no later run of the job starts meanwhile (_blockers), and nothing says "stopped" until
        they have exited (it frees the device). Its device (`device`, the offer's: not read from the status
        maps, which run_forever clears when a session ends, before a slow reap is over) is kept out (a
        GPU's: not ok, a heartbeat first, no other job on it, not ok in a hello either; an eGPU is stood down
        as after a second failed open, so a person re-enables it); a CPU slot's job is only held. A cancel of
        run `me` (lease `lease`) gets its "stopped" when the processes have exited."""
        pids = ", ".join(str(r.proc.pid) for r in stuck)
        why = f"a process of job {job[:8]} (pid {pids}) was still alive {REAP_WAIT_S:g} s after it was killed"
        stopped_for = lease if job in self.cancelled else None
        self.cancelled.discard(job)
        self._owners[job] = asyncio.ensure_future(
            self._release_when_gone(job, work, keep, stuck, device, stopped_for)
        )
        self._drop_task(job, me)
        self._status(last_error=why[:300])
        if not device or jobs.is_cpu_device(device):
            return
        self._stuck_devices[device] = (job, why)
        self.bad_devices.add(device)
        if self.recorded_backend(device) == "tinygpu":
            self._stand_down(device, why)
            self._journal_close(device, job)  # judged: stood down while its process is held
        with contextlib.suppress(Exception):
            await self._send(self._ctl_writer, self._heartbeat_message())

    async def _release_when_gone(self, job, work, keep, stuck, device, stopped_for=None):
        """The hold of _hold_stuck: waits (no bound) until every process in `stuck` has exited, then drops the
        job's state and folder as the run's cleanup would have, says "stopped" under lease `stopped_for` when
        the run was cancelled (so the coordinator frees the device), and lets the device be offered again (a
        GPU at once, with a heartbeat, unless the worker is stopping; a stood-down eGPU only when a person
        re-enables it). Messages go to the session of the moment."""
        for r in stuck:
            with contextlib.suppress(Exception):
                await r.proc.wait()
        if self._owners.get(job) is asyncio.current_task():
            self._drop_job_state(job, work, keep)
        if stopped_for is not None:
            with contextlib.suppress(Exception):
                await self._send(self._ctl_writer, {"type": "stopped", "job": job, "lease": stopped_for})
        if device is None or (self._stuck_devices.get(device) or (None,))[0] != job:
            return
        del self._stuck_devices[device]
        # a stopping worker has said every device is out (_say_unavailable): that stays so
        if self.recorded_backend(device) != "tinygpu" and not self._stop:
            self.bad_devices.discard(device)
            with contextlib.suppress(Exception):
                await self._send(self._ctl_writer, self._heartbeat_message(also=[device]))

    async def _wait_for_earlier(self, ctl, job, lease, me):
        """Waits (bounded by _earlier_runs_wait_s) until nothing blocks run `me` from taking `job` (_blockers:
        earlier runs, the run or hold that holds it, its live processes), saying so in the job's progress;
        True when nothing does. asyncio.wait, not wait_for: a timeout or this run's own cancel must not cancel
        an earlier run in the middle of its cleanup, and an earlier run that ends by re-raising its cancel is
        not this run's cancel. Only this wait's own waits on processes are cancelled."""
        with contextlib.suppress(Exception):  # the status entry is still the earlier run's: only the message
            line = "waiting for an earlier run of this job on this worker to end"
            await self._send(ctl, {"type": "progress", "job": job, "lease": lease, "line": line})
        loop = asyncio.get_running_loop()
        end = loop.time() + self._earlier_runs_wait_s()
        while True:
            tasks_, procs_, stale = self._blockers(job, me)
            if stale or not (tasks_ or procs_):
                return not stale
            left = end - loop.time()
            if left <= 0:
                return False
            waits = [asyncio.ensure_future(r.proc.wait()) for r in procs_]
            try:
                await asyncio.wait([*tasks_, *waits], timeout=left, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for w in waits:
                    w.cancel()

    async def _refuse_device(self, ctl, device, reason):
        """Refuses a job on `device` (stood down, waiting after a failed open, missing at the live check):
        the device is marked not ok and a heartbeat saying so goes before the failure, as in _wedge_check.
        Told only of the failure, the coordinator (an older one that took the hello as ok, too) would offer
        the next job for this device, or the same one, at once, and two refusals fail a job after both its
        attempts. Raises DeviceGone(reason)."""
        self.bad_devices.add(device)
        with contextlib.suppress(Exception):
            await self._send(ctl, self._heartbeat_message())
        raise DeviceGone(reason)

    async def _check_present(self, device):
        """The pre-job live check of the GPU `device`, inside its turn, listing only its kind (an eGPU's check
        makes no Vulkan call: the Apple GPU is another turn): "" when the solver lists it, else why the job is
        refused. A recorded Vulkan GPU that is missing while exactly one current device looks like it
        (rekey_candidates) is recorded again under that device's uuid first (_rekey); the job is refused all
        the same (it was offered for the old uuid, which the solver no longer knows) and goes back to the
        queue, and the worker connects again once nothing runs here (_maybe_rehello), so its hello offers the
        new uuid. No look-alike, or more than one, is refused as before, naming them and the fix by hand. An
        old uuid already recorded again is refused at once, with no GPU call."""
        if device in self._rekeyed:
            return self._rekeyed_why(device)
        kind = self.recorded_backend(device)
        if device in {d["uuid"] for d in await self.devices(kind, device)}:
            return ""
        gone = "the GPU is not present any more"
        row = next((d for d in self._recorded_rows() if d["uuid"] == device), None)
        if row is None or kind != "vulkan" or self._is_egpu(device):
            return gone  # an eGPU that is missing stays missing (its uuid is its hardware identity)
        if (
            device_kind(row) not in self.rerecord_kinds
        ):  # a twin card would look the same (REKEY_KINDS_DEFAULT)
            return (
                f"{gone}: a {device_kind(row)} GPU is not recorded again by look (agent setting "
                f"rerecord_kinds), so if its uuid changed, record it by hand ({REKEY_BY_HAND})"
            )
        # every Vulkan device this time, the allow list not applied (it may name only the old uuid's prefix):
        # one more listing, made only when a recorded GPU is missing
        live = await self.list_devices(kind, device)
        found = rekey_candidates(row, live, {d["uuid"] for d in self._recorded_rows()}, self.rerecord_kinds)
        if len(found) == 1:
            self._rekey(row, found[0])
            return self._rekeyed_why(device)
        named = ", ".join(f"{d['name']} ({d['uuid'][:8]}...)" for d in found[:4])
        looks = (
            f"{len(found)} devices look like it ({named}), so none is taken for it"
            if found
            else "no device with its name, driver and kind is listed"
        )
        return f"{gone}: {looks}; if its uuid changed, record it by hand ({REKEY_BY_HAND})"

    def _rekeyed_why(self, device):
        """The reason a job offered for the old uuid `device` of a GPU recorded again (_rekey) is refused."""
        return (
            f"the GPU is not present any more under uuid {device[:4]}...: recorded again as "
            f"{self._rekeyed[device][:4]}... (its uuid changed after a restart); this worker offers it "
            "under the new uuid once it has reconnected, and the job goes back to the queue"
        )

    def _rekey(self, row, new):
        """Records the Vulkan GPU of devices.json row `row` under the uuid of the live device `new` (the same
        GPU: rekey_candidates): its speed history, its row, this process's allow list and device_locks, and,
        through config_update, the agent settings (`devices` and `device_locks` entries that named the old
        uuid by prefix); then logs one line and asks for a new session (_maybe_rehello). No await inside, so
        two checks cannot interleave. The order keeps a worker stopped half way working: the settings first
        name both uuids, then the speed and devices.json move, then the settings drop the old uuid; stopped
        before the row moved, the old row is still offered and the next job's check records it again."""
        old, fresh, name = row["uuid"], new["uuid"], row.get("name", "")
        rows = self._recorded_rows()
        others = [d["uuid"] for d in rows if d["uuid"] not in (old, fresh)]
        self._rekey_settings(old, fresh, name, others, keep_old=True)
        if old in self._speed and fresh not in self._speed:
            self._speed[fresh] = self._speed.pop(old)
            if old in self._rates:
                self._rates[fresh] = self._rates.pop(old)
            with contextlib.suppress(OSError):
                self._speed_file().write_text(json.dumps({"speed": self._speed, "rates": self._rates}))
        record = {**row, **{k: new[k] for k in DEVICE_RECORD_KEYS if k in new}}
        self.save_devices([record if d["uuid"] == old else d for d in rows])
        self._move_checkpoints(old, fresh)
        self._rekey_settings(old, fresh, name, others, keep_old=False)
        self._rekeyed[old] = fresh
        self._rehello = True
        line = (
            f"GPU {name} ({row.get('driver', '')}) changed uuid {old[:4]}... -> {fresh[:4]}... after a "
            "restart; re-recorded"
        )
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}", flush=True)
        self._status(uuid_changed={"old": old, "new": fresh, "name": name, "at": time.time()})

    def _move_checkpoints(self, old, fresh):
        """Rewrites `device` from `old` to `fresh` in every job folder's checkpoint.json (the sidecar the
        hello reports, _write_sidecar), so the coordinator's hold or pause for such a checkpoint names the
        GPU's new uuid after the reconnect (Scheduler._reconcile_checkpoints) instead of waiting for a device
        that is gone. The solver itself refuses a checkpoint written under another device uuid
        (docs/checkpoint.md, exit 65): the resume then starts the job again from step 0, as after any refused
        checkpoint. Written atomically; errors are ignored (the job then waits out its hold, as before)."""
        for side in sorted((self.work_root / "jobs").glob("*/checkpoint.json")):
            with contextlib.suppress(OSError, ValueError, TypeError, AttributeError):
                data = json.loads(side.read_text())
                if data.get("device") != old:
                    continue
                data["device"] = fresh
                tmp = side.with_name("checkpoint.tmp")
                tmp.write_text(json.dumps(data))
                os.replace(str(tmp), str(side))

    def _rekey_settings(self, old, fresh, name, others, keep_old):
        """rekey_config applied to this process's allow list and device_locks, and to the agent settings when
        the worker has config_update (a failure there is put in the status, not raised: the recorded devices
        and this process already use the new uuid, and `agent doctor` names what the settings lack)."""
        self.allow = rekey_config({"devices": self.allow}, old, fresh, name, others, keep_old)["devices"]
        locks = rekey_config({"device_locks": self.device_locks}, old, fresh, name, others, keep_old)
        self.device_locks = locks["device_locks"]
        if self.config_update is None:
            return
        try:
            self.config_update(lambda cfg: rekey_config(cfg, old, fresh, name, others, keep_old))
        except Exception as e:  # noqa: BLE001  a bad agent.json must not stop a working worker
            self._status(last_error=f"agent settings not updated for the GPU's new uuid: {e}"[:300])

    def _maybe_rehello(self, writer):
        """Between jobs only: after a GPU was recorded again under a new uuid (_rekey), ends the session once
        nothing runs or is being cleaned up here, so the reconnect's hello offers the new uuid (a coordinator
        learns a worker's devices only from its hello; a heartbeat naming an unknown uuid is ignored). Never
        while a run goes on: a session end kills every running solver (_on_session_end). Returns True when it
        ended the session."""
        if not self._rehello or self.tasks or self.running or self._cleanups:
            return False
        self._rehello = False
        for old in self._rekeyed:
            self.bad_devices.discard(old)  # the old uuid is not a device any more: no heartbeat names it
        writer.close()  # the session ends; run_forever reconnects and sends the hello with the new uuid
        return True

    def _checkpoint_plan(self, offer, work):
        """{"every", "resume"} when the coordinator offered checkpointing (only to a worker that said
        it can), else None: the job then runs as it always did."""
        plan = offer.get("checkpoint")
        if not isinstance(plan, dict):
            return None
        if (offer.get("spec") or {}).get("keep_fields") is True:
            return None  # field accumulators are not in a checkpoint: the solver refuses the two together
        if (offer.get("spec") or {}).get("dry_run") is True:
            return None  # the solver refuses checkpoint flags with --dry-run; a dry run never pauses
        if jobs.is_task(offer.get("spec")):
            return None  # a task job's commands have no checkpoint: it runs to the end or its ceiling
        every = plan.get("every")
        if isinstance(every, bool) or not isinstance(every, (int, float)):
            every = 300.0
        low, high = CHECKPOINT_EVERY_RANGE
        return {"every": min(high, max(low, float(every))), "resume": plan.get("resume") is True}

    async def _phase(self, ctl, job, lease, text):
        """Tell the coordinator what this job is doing, so 'running' is never silent."""
        if job in self._jobs:
            self._job_status(job, phase=text)
        with contextlib.suppress(Exception):
            await self._send(ctl, {"type": "progress", "job": job, "lease": lease, "line": text})

    def _cancel(self, job):
        """The coordinator wants this job stopped, wherever it is: fetching input, checking the device, in the
        the solve. Mark it, kill what is running, and cancel the task so nothing new starts. A solve on an
        eGPU
        (TinyGPU) is asked to stop instead (_stop_gently): a killed TinyGPU helper can leave the card
        unusable."""
        task = self.tasks.get(job)
        if task is None:
            return
        if self._owners.get(job) is not task:
            # the run does not hold the job yet (it waits for an earlier run to end): that run's solver, stop
            # file and cancel mark are not this cancel's. The run stops where it would start (_hold_job), and
            # its "stopped" then is true: nothing of its lease has run, and the earlier run has ended.
            self._early_cancels.add(task)
            return
        self.cancelled.add(job)
        if self._stop_gently(job):
            return
        self._cancel_now(job)

    def _stop_gently(self, job):
        """For a running eGPU solve with a checkpoint folder: write its stop file, so emfdtd writes a
        checkpoint, ends with status 75 and its TinyGPU helper gives the card back as it exits; if it is still
        running after checkpoint_wait_s, it is killed (_cancel_now). True when that was started. Found
        2026-12-26: a cancel that SIGKILLed emfdtd's process group, then the helper's watcher the helper, left
        the RTX answering "No interface for NV:0 is available" (out/tinygpu-phase6-20261226)."""
        folder, running = self._ckpt_dirs.get(job), self.running.get(job)
        device = self._job_devices.get(job)
        if folder is None or running is None or not device or jobs.is_cpu_device(device):
            return False
        if self.recorded_backend(device) != "tinygpu":
            return False
        try:
            (folder / "stop").write_text("stop\n")
        except OSError:
            return False
        # bound to this run: its cleanup cancels it (before and after its reap), and when it fires it acts
        # only while the run that held the job then still holds it, so a later run of the job is never stopped
        # (a cancel that came during the reap armed one that nothing cancelled, found in review 2026-12-29)
        self._gentle_timers[job] = asyncio.get_running_loop().call_later(
            self.checkpoint_wait_s, self._gentle_kill, job, self._owners.get(job)
        )
        return True

    def _gentle_kill(self, job, holder):
        """The kill at the end of a gentle stop's wait: only while `holder` (the run the stop was for) still
        holds the job."""
        if holder is not None and self._owners.get(job) is holder:
            self._cancel_now(job)

    def _cancel_now(self, job):
        """Kill what is running of the job and cancel the run that holds it (a no-op once the job has ended).
        That run, not the newest in `tasks`, which may be a later run waiting for it."""
        task = self._owners.get(job)
        if task is None:
            return
        r = self.running.get(job)
        if r:
            r.kill_tree()
        for c in list(self._children.get(job, [])):
            c.kill_tree()
        task.cancel()

    async def _fetch_input(self, job, dest, offer, limits, name=jobs.SOLVER_INPUT):
        """Fetch the job's input blob (`name`: the snapshot, or a task job's source archive) into `dest` and
        check it is the one the offer announced (size and SHA-256)."""
        reader, writer = await self._transfer(job, "input_out")
        try:
            _, size, sha = await protocol.recv_blob(reader, str(dest), limits["max_input_bytes"], name)
            if sha != offer["input_sha256"] or size != offer["input_bytes"]:
                raise protocol.ProtocolError("the input is not the one that was announced")
            writer.write(protocol.encode({"type": "blob_ack", "ok": True, "reason": ""}))
            await writer.drain()
        finally:
            writer.close()

    @staticmethod
    def _watch_model(check, state, running, line):
        """Feeds one line of the run to the model check; stops the solver at once when the model differs (the
        reason goes in state["differs"]). Nothing to do without a check or once it has spoken."""
        if check is None or state["differs"] is not None:
            return
        state["differs"] = check.feed(line)
        if state["differs"]:
            running.kill_tree()  # before the solve: nothing of a different model is worth running

    async def _model_verdict(self, check, state, log, ctl, job, lease):
        """After the run: True when the job was failed (sent, not to be retried) because its model differs
        from the submitter's; otherwise the run's log gets one line saying what was compared."""
        if check is None:
            return False
        if state["differs"]:
            reason = state["differs"][:300]
            fail = {"type": "fail", "job": job, "lease": lease, "retry": False, "reason": reason}
            await self._send(ctl, fail)
            return True
        with contextlib.suppress(OSError), open(log, "a") as f:
            f.write(check.summary() + "\n")
        return False

    async def _solve(self, job, lease, argv, work, device, limits, ctl, ckpt=None, check=None):  # noqa: C901
        """Run the solver and report. Returns "paused" when it left a checkpoint (the folder is kept),
        "wedged" when an eGPU would not open (_wedge_check: the job goes back to the queue if it has an
        attempt left, and the folder is kept when it holds a checkpoint), else None. `check`
        (preflight.ModelCheck) compares the run's grid with the submitter's as the solver prints it, and stops
        a run whose model differs before it solves."""
        self._check_cancelled(job)
        if not self._fresh():
            raise ConnectionError("the coordinator has gone quiet: not starting the solver")
        cmd, marker = self._wrap(job, device, argv)
        await self._phase(
            ctl, job, lease,
            "waiting for this machine's CPU queue, then preparing the model and solving"
            if marker else "starting the solver (preparing the model, then solving)",
        )  # fmt: skip
        running = await procs.start(cmd, cwd=str(work / "run"))
        if self.recorded_backend(device) == "tinygpu":  # every kill of it: SIGTERM, a grace, then SIGKILL
            running.grace_s = self.checkpoint_wait_s
        self._track(job, running)
        self._note_solver(running)
        loop = asyncio.get_running_loop()
        state = {"last": 0.0, "speed": None, "seconds": None, "ckpt_step": None, "differs": None}
        state.update(guard=None, guard_text=None)  # the card guard's STOP marker and its line for people
        # how the run got past opening the card: None, "line" (CARD_OPEN_LINE) or "fallback" (OPENED_LINES, a
        # solver from before that line); how many CARD_OPEN_LINEs and CARD_CLOSED_LINEs came (a far-field run
        # opens the card once per engine: apps/emfdtd/main.cpp); the last lines, for a lost card's cause
        state.update(opened=None, opens=0, closes=0, tail=[])
        # the TinyGPU helper's close marker (GUARD_CLOSE_RULE), kept apart from a STOP, and its close number
        state.update(close=None, close_code=None)
        # the last part of the output, for a failed or unusual run's file (FAILED_LOG_BYTES), and the note
        # that points at that file in reasons ("" when none was written)
        state.update(out=OutputTail(self.failed_log_bytes), note="")
        self._solves[job] = {"running": running, "state": state, "device": device, "work": work}
        self._solves[job]["judged"] = False
        resumed = bool(ckpt and ckpt["resume"])
        stop_file = work / "ckpt" / "stop"

        def on_line(line):
            self._watch_model(check, state, running, line)
            self._watch_guard(state, line, job, device, ctl, lease)
            self._watch_card(state, line, job, device, running)
            state["tail"].append(line)
            del state["tail"][:-20]
            state["out"].add(line)
            c = CKPT_LINE.match(line)
            if c:
                state["ckpt_step"] = int(c.group(1))
                self._write_sidecar(work, job, state["ckpt_step"], device)
                asyncio.ensure_future(
                    self._send(
                        ctl, {"type": "checkpointed", "job": job, "lease": lease, "step": state["ckpt_step"]}
                    )
                )
            m = SPEED.search(line)
            if m:
                state["seconds"], state["speed"] = float(m.group(1)), float(m.group(2))
            p = PROGRESS_PERCENT.match(line)
            if p and job in self._jobs:
                self._job_status(job, phase=line[:120], percent=min(100, int(p.group(1))))
            now = loop.time()
            if now - state["last"] >= PROGRESS_EVERY:
                state["last"] = now
                asyncio.ensure_future(
                    self._send(ctl, {"type": "progress", "job": job, "lease": lease, "line": line[:200]})
                )

        log = work / "run.log"
        code, timed_out, last = await procs.pump(
            running,
            str(log),
            on_line,
            MAX_LOG_BYTES,
            limits["max_minutes"] * 60,
            # at the ceiling: ask for a checkpoint and a clean exit first, kill only if it does not come
            soft_stop=(lambda: stop_file.write_text("stop\n")) if ckpt else None,
            soft_wait=self.checkpoint_wait_s,
            **self._turn_args(marker, ctl, job, lease, "starting the solver (preparing the model, solving)"),
            # a cancel (a session end, the watchdog, a cancel) still reads what the solver prints while it
            # stops, up to its grace and the reap's wait: a card-open line among it means the card was open
            cancel_wait=REAP_WAIT_S + (running.grace_s or 0.0),
        )
        self._solves[job]["judged"] = True  # the exit status is read here, not in the cleanup
        # before any verdict is sent: a failed or unusual run's output goes to the worker's own file first
        unusual = self._unusual_end(job, device, code, timed_out, state, running)
        if unusual:
            state["note"] = self._keep_failed_run(job, device, code, unusual, state["out"])
        note = state["note"]
        if await self._turn_never_came(running, ctl, job, lease, marker, code, last):
            return
        if code == EXIT_CARD_GUARD or state["guard"] is not None:
            # the card guard stopped the run, or something looks like it did: before a cancel, a pause, a
            # kill, a time limit or a result (the solver itself lets a STOP win over a pause, and a STOP in
            # the run's last chunk over its result)
            return await self._guard_end(job, lease, ctl, work, device, code, state)
        # an eGPU lost while open: stood down (and the checkpoint marked) before anything is sent, whoever
        # ended the run; the job's own report comes below, unless this worker stopped it (a cancel, memory, a
        # time limit: their reports stay theirs)
        lost = await self._note_card_lost(job, ctl, work, device, code, state, last, running.output_complete)
        if (
            job in self.cancelled
        ):  # stopped gently for a cancel (_stop_gently): "stopped" is sent, not "paused"
            return
        if await self._model_verdict(check, state, log, ctl, job, lease):
            return
        memory_paused = job in self._memory_paused
        self._memory_paused.discard(job)
        # an eGPU solve answered a memory kill gracefully, with a checkpoint: a memory pause
        if code == EXIT_PAUSED and job in self._memory_killed:
            self._memory_killed.discard(job)
            memory_paused = True
        if code in (0, EXIT_PAUSED) and not jobs.is_cpu_device(device):
            self._opened(device)  # it opened, so the count of failed opens restarts
        if ckpt and code == EXIT_PAUSED:
            paused = next((PAUSED_LINE.match(x) for x in reversed(last) if PAUSED_LINE.match(x)), None)
            step = int(paused.group(1)) if paused else state["ckpt_step"] or 0
            self._write_sidecar(work, job, step, device)
            msg = {"type": "paused", "job": job, "lease": lease, "step": step}
            if lost is not None:  # a pause without the card-closed line: its owner resumes it (card_lost)
                await self._send(ctl, {**msg, "why": "card_lost", "reason": lost["job"]})
                return "paused"
            await self._send(ctl, {**msg, "why": self._pause_why(memory_paused, timed_out)})
            return "paused"
        if running.killed and not timed_out:
            # cancelled by the coordinator (say the solver is dead, so the GPU turn can be given back), or
            # stopped at critical memory pressure (_killed_message)
            with contextlib.suppress(Exception):
                await self._send(ctl, self._killed_message(job, lease))
            return
        fail = {"type": "fail", "job": job, "lease": lease, "retry": False}
        if timed_out:
            reason = f"over the time limit of {limits['max_minutes']} minutes"
            await self._send(ctl, {**fail, "reason": with_note(reason, note)})
            return
        if lost is not None and (code not in CLEAN_OPEN_EXITS or state.get("close") is not None):
            # a failed end, or any end with the TinyGPU helper's R7 close marker (its close was not confirmed:
            # the job pauses at its checkpoint or goes elsewhere, its results not delivered; the 2026-12-31
            # review, D2). Any other clean end without the card-closed line keeps its own path: 0 delivers its
            # results, 65 and 73 report as they do; the card is stood down either way
            return await self._lost_end(job, lease, ctl, work, device, lost)
        if code != 0:
            refusal = resume_refusal(code, last) if ckpt and ckpt["resume"] else None
            if refusal:
                why = refusal.split(":", 1)[1].strip()  # the reason, after "emfdtd:"
                if why.startswith(CHECKPOINT_REFUSED):
                    why = why[len(CHECKPOINT_REFUSED) :].strip()
                reason = with_note(f"{CHECKPOINT_REFUSED} {why}", note, audit.REASON_CHARS if note else 300)
                await self._send(ctl, {**fail, "reason": reason})
                return
            if await self._wedge_check(ctl, job, lease, device, last, note):
                return "wedged"  # the job goes back to the queue, held for this worker's checkpoint
            head = f"the solver exited with {code}: "
            # with a failed run's file, the last words are cut so the note fits in the audit's line too
            room = audit.REASON_CHARS - len(head) - len(note)
            reason = head + (last_words(last, 3, max(room, 0)) + note if note else last_words(last))
            await self._send(ctl, {**fail, "reason": reason[:300]})
            return
        await self._deliver(job, lease, ctl, work, "--keep-fields" in argv, limits)
        if state["speed"]:
            self._note_speed(device, state["speed"], state["seconds"], resumed)

    async def _wedge_check(self, ctl, job, lease, device, last, note=""):
        """True when an eGPU run failed because the card would not open (WEDGE_MARKERS in its last lines): the
        device is reported not ok at once (a heartbeat before the failure, so the job is not offered straight
        back to it) and the job goes back to the queue. The first failed open offers it again after
        wedge_retry_s; the second in a row (STAND_DOWN_AFTER) stands it down until a person re-enables it,
        recorded in the work folder. `note` (failed_log_note) points the reasons at the run's whole output."""
        if self.recorded_backend(device) != "tinygpu" or not any(
            m in x for x in last[-6:] for m in WEDGE_MARKERS
        ):
            return False
        self._reload_stand_downs()
        entry = dict(self._stand_downs.get(device) or {"failures": 0})
        entry["failures"] = int(entry.get("failures", 0)) + 1
        self.bad_devices.add(device)
        # with a failed run's file (`note`), the helper's words are cut shorter and the note follows them, so
        # it is inside the coordinator's audit line (audit.REASON_CHARS) as well as the job's reason
        said = last_words(last, 1, 120) if not note else last_words(last, 1, WEDGE_SAID_WITH_NOTE) + note
        if entry["failures"] >= STAND_DOWN_AFTER:
            entry.update(
                stood_down=True,
                since=time.time(),
                reason=(
                    f"failed to open {entry['failures']} times in a row (TinyGPU: {said}); "
                    + STAND_DOWN_HOW.format(uuid=device)
                ),
            )
            self._wedged.pop(device, None)
            self._save_wedged()
            reason = (
                f"the eGPU would not open again{note}; this worker STANDS IT DOWN (no more attempts): "
                f"{STAND_DOWN_HOW.format(uuid=device)}; the job goes back to the queue if it has an attempt "
                "left (after two, it fails and its checkpoint is dropped)"
            )
        else:
            self._wedged[device] = time.time() + self.wedge_retry_s
            self._save_wedged()
            minutes = self.wedge_retry_s / 60
            reason = (
                f"the eGPU would not open (TinyGPU: {said}); this worker offers it again in "
                f"{minutes:g} min (docs/tinygpu.md, recovering a card), stands it down if that fails too, "
                "and the job goes back to the queue if it has an attempt left (after two, it fails and its "
                "checkpoint is dropped)"
            )
        self._set_stand_down(device, entry)
        with contextlib.suppress(Exception):
            await self._send(ctl, self._heartbeat_message())
        reason = reason[:300]
        await self._send(ctl, {"type": "fail", "job": job, "lease": lease, "retry": True, "reason": reason})
        self._status(last_error=reason)
        return True

    def _watch_guard(self, state, line, job, device, ctl, lease):
        """Feeds one line of a run to the card guard watch: the first STOP marker line (GUARD_PREFIX: a
        warning's does not match) goes in state["guard"] and stands the device down at once, before the solver
        has exited (it may still be writing its checkpoint), so a worker or agent restarted meanwhile keeps it
        out, and the job's checkpoint is marked (_mark_guard), so a report lost to a dropped session or a
        restart still leaves the job paused; the first line for people after it goes in state["guard_text"].
        The stand-down is rewritten with the final verdict when the run has ended (_guard_end). The TinyGPU
        helper's close marker (rule GUARD_CLOSE_RULE, well formed) is not a STOP of the run: it goes in
        state["close"] (the most serious one seen: the highest close number, since the helper ranks its
        close's parts in number order, power_page.CLOSE_SEVERITY, pinned by a plugin scenario; a run with two
        helpers may print a lesser one later), and the run's end is then judged a lost card (_card_lost) with
        R7's advice."""
        if _is_close_marker(line):
            # the number is read from the whole line when it comes and kept: the stored line is cut to 500
            # characters and may no longer parse (the review of round 4, finding 4)
            code = _close_code(line)
            if state.get("close_code") is None or code > state["close_code"]:
                state["close"], state["close_code"] = line[:500], code
            return
        if state["guard"] is None and line.startswith(GUARD_PREFIX):
            state["guard"] = line[:500]
            v = self._guard_verdict(EXIT_CARD_GUARD, state, job, device)
            if device and not jobs.is_cpu_device(device):
                self._stand_down(device, v["why"], v["how"])
                asyncio.ensure_future(self._send_quietly(ctl, self._heartbeat_message()))
            self._mark_guard(self._job_folder(job), job, v["job"])
            # the coordinator keeps the stop on the job at once (a progress line under this run's lease, with
            # the guard's reason; an older coordinator reads only the line): a worker lost before its report
            # then never sends the job back to the queue (Scheduler.guard)
            report = {"type": "progress", "job": job, "lease": lease, "line": line[:200]}
            asyncio.ensure_future(self._send_quietly(ctl, {**report, "guard": v["job"][:300]}))
        elif (
            state["guard"] is not None and state["guard_text"] is None and line.startswith(GUARD_TEXT_PREFIX)
        ):
            state["guard_text"] = line[:500]

    async def _send_quietly(self, writer, message):
        """Sends `message`, ignoring a failure (a closed session: the next heartbeat says the same)."""
        with contextlib.suppress(Exception):
            await self._send(writer, message)

    def _guard_verdict(self, code, state, job, device):
        """What a run's card guard report says, from the exit status `code` and the marker in state["guard"]:
        {"kind": "stop" | "refused" (before the card was opened) | "malformed", "why" (for the stand-down
        record), "how" (its format with {uuid}), "job" (the job's reason, with the re-enable command before
        the details, so a 300-character cut keeps it)}. Only exit 77 with a well-formed marker is a "stop" or
        a "refused"; anything else is "malformed", handled as a STOP (fail closed)."""
        line = state["guard"] or ""
        m = GUARD_MARKER.match(line) if code == EXIT_CARD_GUARD else None
        fields = {}
        if m:
            for token in m.group(2).split():
                key, _, value = token.partition("=")
                fields[key] = int(value)
        marker = line[:GUARD_MARKER_CHARS]
        down = bool(device) and not jobs.is_cpu_device(device)
        enable = f"emfdtd-farm agent configure --enable-device {device}"
        if m and fields.get("before_open") == 1:
            rule = f"R{int(m.group(1))}"
            text = state["guard_text"] or ""
            cause = text.split(": ", 1)[1] if text.startswith(GUARD_TEXT_PREFIX) and ": " in text else text
            cause = cause or "the solver named no cause (see the job's run.log)"
            head = f"card guard refused {rule} before the card was opened"
            held = f"; stood down (fix the cause, then {enable})" if down else ""
            return {
                "kind": "refused", "why": f"{head} (job {job[:8]}): {cause[:160]}", "how": GUARD_REFUSED_HOW,
                "job": f"{head}{held}: {cause}",
            }  # fmt: skip
        held = f"stood down (enclosure OFF, check the power plug; {enable}); " if down else ""
        if m:
            rule = f"R{int(m.group(1))}"
            return {
                "kind": "stop", "why": f"card guard STOP {rule} in job {job[:8]}: {marker}", "how": GUARD_HOW,
                "job": f"{held}{marker}",
            }  # fmt: skip
        if not line:
            what = f"exit {code} with no marker line"
        elif code != EXIT_CARD_GUARD:
            what = f"a STOP marker with exit {code}: {marker}"
        else:
            what = f"exit 77 with a marker not in the expected form: {marker}"
        return {
            "kind": "malformed", "how": GUARD_HOW,
            "why": f"card guard report malformed in job {job[:8]} ({what}), treated as a STOP",
            "job": f"malformed card guard report, treated as a STOP; {held}{what}",
        }  # fmt: skip

    def _sidecar_step(self, work, job):
        """The step of the checkpoint the job's folder holds (its checkpoint.json, written at each checkpoint
        line and kept from an earlier run of a resumed job), or None when there is none to pause at."""
        with contextlib.suppress(OSError, ValueError, TypeError, AttributeError):
            data = json.loads((work / "checkpoint.json").read_text())
            step = data.get("step")
            if data.get("job") == job and isinstance(step, int) and not isinstance(step, bool) and step >= 0:
                return step
        return None

    async def _guard_end(self, job, lease, ctl, work, device, code, state):
        """The end of a run the card guard stopped (exit 77 and its marker), or whose report looks like one
        but is not well formed (exit 77 without the marker, or the marker with another exit status: handled as
        a STOP). The device (a GPU: the CPU slot has no card) is stood down as after a second failed open, the
        record written before anything is sent, then a heartbeat says it is not ok. A cancelled job gets its
        "stopped" from the cleanup. Otherwise, with a checkpoint to pause at (the STOP's own, or the earlier
        one a refusal before the card opened leaves), the job is reported paused "guard" with the reason, and
        waits for its owner (`emfdtd-farm resume`), never resumed by itself; with none it fails without a
        retry (a paused job needs its checkpoint: a resume asks for one, and a hello without it fails the
        job). Returns "paused" (the folder is kept) or None."""
        v = self._guard_verdict(code, state, job, device)
        note = state.get("note") or ""
        v = {**v, "why": v["why"] + note, "job": with_note(v["job"], note)}
        if device and not jobs.is_cpu_device(device):
            self._stand_down(device, v["why"], v["how"])
            self._journal_close(device, job)  # its end is judged: the guard's stand-down is recorded
            await self._send_quietly(ctl, self._heartbeat_message())
        self._status(last_error=v["why"][:300])
        self._memory_paused.discard(job)
        self._memory_killed.discard(job)
        if job in self.cancelled:
            return None
        step = self._sidecar_step(work, job)
        if step is not None:
            self._mark_guard(work, job, v["job"])  # the final verdict, for a hello after a lost report
            msg = {"type": "paused", "job": job, "lease": lease, "step": step, "why": "guard"}
            await self._send(ctl, {**msg, "reason": v["job"][:300]})
            return "paused"
        # a refusal's reason already says what to fix; after a STOP a run was lost, with no checkpoint
        lost = "card guard: no checkpoint to pause at, so the job fails (resubmit once the card is checked); "
        reason = (v["job"] if v["kind"] == "refused" else lost + v["job"])[:300]
        await self._send(ctl, {"type": "fail", "job": job, "lease": lease, "retry": False, "reason": reason})
        return None

    def _card_lines_rules(self):
        """Whether the solver names both card lines on its `--build-info` (`card_lines=open,closed`): only
        then are its runs judged by them; a solver without that line is judged the older way (OPENED_LINES
        and the exit status), and one that names only some of them gets no eGPU work (_half_card_lines)."""
        return {"open", "closed"} <= set(self.solver_card_lines)

    def _half_card_lines(self):
        """Whether the solver names some card lines but not both: it could not be judged by them (a card lost
        while closing would pass), so its worker offers no eGPU (HALF_CARD_LINES_WHY)."""
        return bool(self.solver_card_lines) and not self._card_lines_rules()

    def _watch_card(self, state, line, job, device, running):
        """Feeds one line of a run to the card watch. For a solver that names both card lines
        (_card_lines_rules): each CARD_OPEN_LINE counts in state["opens"], the first also setting
        state["opened"] to "line" and writing the open journal (CARDS_OPEN_FILE) at once, so a worker that
        exits before judging the run stands the card down at its next start; each CARD_CLOSED_LINE counts in
        state["closes"] (a far-field run opens and closes the card once per engine, apps/emfdtd/main.cpp, so a
        single closed line proves only one close: the 2026-12-31 review). For any other solver the card lines
        are not read (it may print the open line without the closed one): the first of OPENED_LINES sets
        state["opened"] to "fallback" (journaled too)."""
        if self._card_lines_rules():
            if line == CARD_OPEN_LINE:
                state["opens"] += 1
                if state["opened"] is None:
                    state["opened"] = "line"
                    self._journal_open(device, job, running)
            elif line == CARD_CLOSED_LINE:
                state["closes"] += 1
        elif state["opened"] is None and any(p.match(line) for p in OPENED_LINES):
            state["opened"] = "fallback"
            self._journal_open(device, job, running)

    def _card_lost(self, device, code, state, complete=True):
        """Whether a solve on `device` that ended with exit status `code` (None: no status, a solver that
        vanished) lost its eGPU while it had it open. Only a TinyGPU device (Vulkan GPUs and the CPU slot
        never), and never a run whose card guard STOP marker came (state["guard"]: the guard stood the card
        down already, with its own advice, enclosure OFF and check the power plug, which a lost verdict must
        not replace; a STOP's solver killed after a dropped session's grace ends with a signal, not 77).
        A run that printed the TinyGPU helper's R7 close marker (state["close"]) is lost whatever its exit
        status and card lines, even with no card-open line: its close was not confirmed (fail closed; the
        helper also exits 71, so the card-closed line should be missing anyway).
        For a solver that names both card lines (_card_lines_rules):
        - opened (CARD_OPEN_LINE), or not seen open with the output cut short (`complete` False: a cancel
          whose reading ended before the solver did, so the open is unknown): lost unless the end is in
          CLEAN_OPEN_EXITS and a CARD_CLOSED_LINE came for every CARD_OPEN_LINE (at least one: a run with
          more opens than closes left a card open; a card lost while the helper gives it back leaves the
          exit status as it was; the review's L4: 75 and 143 need the closed line too, and a double
          Ctrl-C's false stand-down is accepted, fail closed);
        - not seen open with the output read to its end: a failed open, _wedge_check's.
        For any other solver (from before the card lines): opened by OPENED_LINES, or unknown, is lost on an
        end not in CLEAN_OPEN_EXITS; never seen open with the output read to its end is a failed open."""
        if not device or jobs.is_cpu_device(device) or self.recorded_backend(device) != "tinygpu":
            return False
        if state.get("guard") is not None:
            return False
        if state.get("close") is not None:
            return True
        opened = state.get("opened")
        if opened is None and complete:
            return False
        if self._card_lines_rules():
            closes = state.get("closes", 0)
            return not (code in CLEAN_OPEN_EXITS and closes >= max(state.get("opens", 0), 1))
        return code not in CLEAN_OPEN_EXITS

    @staticmethod
    def _lost_verdict(code, last, job, device, close=None):
        """What a lost card's end says, from the exit status `code` (negative: the signal that killed the
        solver; None: no status) and the run's last lines `last` (only for the cause: the line naming the
        helper or the card, newest first, else the last line): {"why" (the stand-down record's, with
        LOST_WHY), "how" (LOST_HOW), "job" (the job's reason: the stand-down and its re-enable command before
        the cause, so a 300-character cut keeps them)}. With `close` (the TinyGPU helper's R7 close marker)
        R7's words take the place of the lost card's: the record names the card guard's R7 and its marker,
        "how" is GUARD_CLOSE_HOW, and the job's reason says to switch the enclosure OFF."""
        if code is None:
            what = "the solver vanished, no exit status"
        elif code < 0:
            name = next((s.name for s in signal.Signals if s.value == -code), "")
            what = f"killed by signal {-code}" + (f" ({name})" if name else "")
        else:
            what = f"exit {code}"
        if code in CLEAN_OPEN_EXITS:  # a clean status with no card-closed line: the card was not given back
            what += " without the card-closed line"
        enable = f"emfdtd-farm agent configure --enable-device {device}"
        if close is not None:
            marker = close[:GUARD_MARKER_CHARS]
            head = f"card guard STOP R{GUARD_CLOSE_RULE} at the close"
            why = f"{head} (job {job[:8]}, {what}): {marker}; the eGPU's close was not confirmed"
            reason = f"{head} ({what}); stood down: switch the enclosure OFF, then {enable}; {marker}"
            return {"why": why, "how": GUARD_CLOSE_HOW, "job": reason[:300]}
        hinted = [x for x in reversed(last) if any(h in x for h in LOST_CAUSE_HINTS)]
        cause = (hinted[0] if hinted else last_words(last, 1)) or "no output"
        why = (
            f"{LOST_WHY} (job {job[:8]}, {what}): {cause[:120]}; a solver fault on the eGPU stands it "
            "down too (fail closed)"
        )
        reason = f"eGPU lost ({what}); stood down, check its power, then: {enable}; {cause}"
        return {"why": why, "how": LOST_HOW, "job": reason[:300]}

    async def _note_card_lost(self, job, ctl, work, device, code, state, last, complete=True):
        """Judges a solve's end for a lost eGPU (_card_lost, with `complete`: whether its output was read to
        the end). When lost: stands the card down (stood_down.json written before this returns, so a worker or
        agent restarted right after keeps it out), marks the job's checkpoint (_mark_lost: a hello after a
        lost report then leaves the job paused, not resumed by itself; not for a cancelled job, whose folder
        goes), then says in a heartbeat that the card is not ok. Either way the run's open journal entry is
        dropped afterwards: its end has been judged and recorded. Returns the verdict (_lost_verdict) or None
        when the card was not lost."""
        if not self._card_lost(device, code, state, complete):
            self._journal_close(device, job)
            return None
        v = self._lost_verdict(code, last, job, device, close=state.get("close"))
        note = state.get("note") or ""
        v = {**v, "why": v["why"] + note, "job": with_note(v["job"], note)}
        self._stand_down(device, v["why"], v["how"])
        self._journal_close(device, job)
        self._wedged.pop(device, None)  # a person's re-enable offers it again at once, as after a stand-down
        if job not in self.cancelled:
            self._mark_lost(work, job, v["job"])
        self._status(last_error=v["why"][:300])
        await self._send_quietly(ctl, self._heartbeat_message())
        return v

    async def _lost_end(self, job, lease, ctl, work, device, v):
        """The job's report after its run lost the eGPU while it had it open (the card already stood down:
        _note_card_lost). With a checkpoint in its folder (this run's, or the earlier one a resumed run
        started from), it is paused "card_lost" for its owner (never resumed by itself; the checkpoint resumes
        only on that card). With none, it fails with a retry and the card named (`card_lost`): the
        coordinator queues it for another device that fits and never for that card, or fails it when nothing
        else fits (Scheduler._fail_card_lost). Returns "paused" (the folder is kept) or None."""
        step = self._sidecar_step(work, job)
        if step is not None:
            msg = {"type": "paused", "job": job, "lease": lease, "step": step, "why": "card_lost"}
            await self._send(ctl, {**msg, "reason": v["job"]})
            return "paused"
        msg = {"type": "fail", "job": job, "lease": lease, "retry": True, "card_lost": device}
        await self._send(ctl, {**msg, "reason": v["job"]})
        return None

    async def _judge_unwound(self, job):
        """A solve this worker cut short (its session ended, a cancel), judged in the run's cleanup once its
        solver has exited: _solve never read the exit status (its pump was cancelled), so a solver that could
        not answer the SIGTERM cleanly on a card it had open (a failed exit, a kill after the grace) stands
        the card down here (_note_card_lost; its heartbeat goes to the session of the moment). There is nobody
        to report the job to: the coordinator holds it for this worker, and the card stays out."""
        run = self._solves.get(job)
        if not run or run["judged"]:
            return
        run["judged"] = True
        running = run["running"]
        tail = list(run["state"].get("tail") or [])
        state, code = run["state"], running.proc.returncode
        if state.get("out") and self._card_lost(run["device"], code, state, running.output_complete):
            why = "the eGPU was lost while the run had it open (a run this worker cut short)"
            state["note"] = self._keep_failed_run(job, run["device"], code, why, state["out"])
        await self._note_card_lost(
            job, self._ctl_writer, run["work"], run["device"], running.proc.returncode, run["state"], tail,
            running.output_complete,
        )  # fmt: skip

    def _unusual_end(self, job, device, code, timed_out, state, running):
        """Why a solve's end is failed or unusual, so its output is kept (_keep_failed_run), or None: a card
        guard report, the TinyGPU helper's close marker, an eGPU lost while open (_card_lost), or an exit
        status other than 0 and 75 that this worker did not cause (a cancel, a memory or model stop, a CPU
        queue that never let it start are its own doing: their output says nothing about the device)."""
        if state.get("guard") is not None:
            return "a card guard report"
        if state.get("close") is not None:
            return "the TinyGPU helper's close marker"
        if self._card_lost(device, code, state, running.output_complete):
            return "the eGPU was lost while the run had it open"
        stopped_here = job in self.cancelled or (running.killed and not timed_out) or running.turn_timed_out
        if code not in (0, EXIT_PAUSED) and not stopped_here:
            return f"exit {code}" + (" at the time limit" if timed_out else "")
        return None

    def _keep_failed_run(self, job, device, code, why, out):
        """Appends a run's kept output (`out`, an OutputTail) to FAILED_RUNS_DIR/<job>.log in the work folder,
        after a header (time, job, device, exit status, `why`, solver build), creating the file readable by
        this user only (it may name the card; it is never returned with results), then keeps only the newest
        failed_log_keep such files. Returns the note for reasons (failed_log_note), or "" when nothing could
        be written (an OSError is put in the status, never raised: the job's report must still go)."""
        name = store.job_dir(job).name + ".log"  # a scheduler job id (store.JOB_ID), or ValueError
        folder = self.work_root / FAILED_RUNS_DIR
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        cut = ""
        if out.dropped:
            cut = f"[{out.dropped} earlier lines not kept: the last {out.max_bytes} bytes follow]\n"
        dirty = " dirty" if self.build[1] else ""
        head = (
            f"===== {stamp} job {job} on {device}: {why} (exit {code}); build {self.build[0]}{dirty} =====\n"
        )
        try:
            fresh = not folder.exists()
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            if fresh:
                config.restrict(folder, directory=True)  # the repo's helper: mode bits, or ACLs on Windows
            path = folder / name
            fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8", errors="replace") as f:
                f.write(head + cut + out.text())
            config.restrict(path)  # a file made before (or under another umask) is made private too
        except (OSError, subprocess.SubprocessError) as e:
            self._status(last_error=f"a failed run's output was not kept: {e}"[:300])
            return ""
        prune_failed_logs(folder, self.failed_log_keep)
        return failed_log_note(name)

    def _wrap(self, job, device, argv):
        """(command, start marker or None) for a solver run on `device`. A GPU run goes behind the GPU's lock
        command (lock mode); a CPU run never does: it goes behind this machine's CPU queue when one is set,
        through the launcher that prints the marker once the queue lets it start, with --threads when the
        owner set cpu_threads."""
        if not jobs.is_cpu_device(device):
            return self._gpu_prefix(device) + argv, None
        if self.cpu_threads:
            argv = list(argv) + ["--threads", str(self.cpu_threads)]
        if not self.cpu_lock_command:
            return list(argv), None
        queue = [a.replace("{job}", job[:12]) for a in self.cpu_lock_command]  # replace, not format: braces
        return queue + [sys.executable, "-I", "-c", CPU_TURN_LAUNCHER, CPU_TURN_MARKER] + list(argv), (
            CPU_TURN_MARKER
        )

    def _turn_args(self, marker, ctl, job, lease, started_phase):
        """The pump arguments for a run that may wait in the CPU queue first (none for any other run)."""
        if marker is None:
            return {}

        def on_start():
            asyncio.ensure_future(self._phase(ctl, job, lease, started_phase))

        return {"start_marker": marker, "start_wait": self.cpu_wait_s, "on_start": on_start}

    async def _turn_never_came(self, running, ctl, job, lease, marker=None, code=None, last=(), what=None):
        """True when the job was failed because the CPU queue never let the solver start: within its allowance
        it did not (the job goes back to the farm's queue: retry), or the queue command itself ended first
        (a broken cpu_lock_command: not retried, the reason names it with its last words). `what` names the
        program that ended first when there is no queue command (a task job's runner or wrapper)."""
        if marker and not running.turn_timed_out and not running.turn_started and not running.killed:
            name = os.path.basename(self.cpu_lock_command[0]) if self.cpu_lock_command else "?"
            head = f"this machine's CPU queue command ({name}) exited with {code} before the solver started: "
            if what:
                head = f"{what} exited with {code} before the commands started: "
            reason = (head + " | ".join(last[-3:]))[:300]
            await self._send(
                ctl, {"type": "fail", "job": job, "lease": lease, "retry": False, "reason": reason}
            )
            return True
        if not running.turn_timed_out:
            return False
        hours = self.cpu_wait_s / 3600
        reason = f"this machine's CPU queue did not let the job start within {hours:g} h"
        await self._send(ctl, {"type": "fail", "job": job, "lease": lease, "retry": True, "reason": reason})
        return True

    async def _dry_run(self, job, lease, spec, work, limits, ctl):
        """A dry-run job on the CPU slot: the solver's `--cpu --dry-run --json` (stdout is one JSON document,
        written straight to dry_run.json; the notes on stderr are run.log, the local CPU queue's own lines
        left out) with, if asked, the conductor edges written to a path chosen here (mesh.edges in the
        job folder). Results go back like a run's; a solver that fails or prints no JSON fails the job, not
        to be retried."""
        self._check_cancelled(job)
        if not self._fresh():
            raise ConnectionError("the coordinator has gone quiet: not starting the solver")
        out = work / "run" / "dry_run.json"
        edges = work / "run" / jobs.DRY_RUN_EDGES
        argv = jobs.build_dry_run_argv(self.solver, work / "in" / "input.json", spec, work / "run", edges)
        cmd, marker = self._wrap(job, jobs.CPU_DEVICE, argv)
        await self._phase(
            ctl, job, lease, "waiting for this machine's CPU queue, then the dry run" if marker else "dry run"
        )
        running = await procs.start(cmd, cwd=str(work / "run"), stdout_path=str(out))
        self._track(job, running)
        self._note_solver(running)
        limit = limits["max_result_bytes"]
        code, timed_out, last = await procs.pump(
            running, str(work / "run.log"), lambda line: None, MAX_LOG_BYTES, limits["max_minutes"] * 60,
            **self._turn_args(marker, ctl, job, lease, "dry run"),
        )  # fmt: skip
        if await self._turn_never_came(running, ctl, job, lease, marker, code, last):
            return
        if running.killed and not timed_out:  # a cancel, or a stop at critical memory pressure
            with contextlib.suppress(Exception):
                await self._send(ctl, self._killed_message(job, lease))
            return
        fail = {"type": "fail", "job": job, "lease": lease, "retry": False}
        if timed_out:
            reason = f"over the time limit of {limits['max_minutes']} minutes"
            await self._send(ctl, {**fail, "reason": reason})
            return
        if code != 0:
            tail = self._tail(work / "run.log", 3)
            await self._send(ctl, {**fail, "reason": f"the dry run exited with {code}: {tail}"[:300]})
            return
        if out.stat().st_size > limit:
            await self._send(ctl, {**fail, "reason": "the dry run's JSON is over this worker's size limit"})
            return
        try:
            if not isinstance(json.loads(out.read_text()), dict):
                raise ValueError("not an object")
        except ValueError:
            await self._send(ctl, {**fail, "reason": "the dry run did not print the expected JSON"})
            return
        files = {"dry_run.json": out, "run.log": work / "run.log"}
        if edges.exists():
            files[jobs.DRY_RUN_EDGES] = edges
        if sum(Path(p).stat().st_size for p in files.values()) > limit:
            await self._send(ctl, {**fail, "reason": "the results are over this worker's size limit"})
            return
        await self._upload(job, lease, files, ctl)

    @staticmethod
    def _tail(path, n):
        """The last `n` non-empty lines of a text file, joined with " | " ("" if it cannot be read)."""
        with contextlib.suppress(OSError):
            lines = [x for x in Path(path).read_text(errors="replace").splitlines() if x.strip()]
            return " | ".join(lines[-n:])
        return ""

    async def _deliver(self, job, lease, ctl, work, keep_fields, limits):
        """A run that ended well: upload its results, or fail the job (not to be retried) when there are none
        or they are over this worker's size limit."""
        fail = {"type": "fail", "job": job, "lease": lease, "retry": False}
        files = self._collect(work, keep_fields)
        if not files:
            await self._send(ctl, {**fail, "reason": "the solver finished but wrote no results"})
            return
        files = self._fit_fields(files, limits["max_result_bytes"])
        if sum(Path(p).stat().st_size for p in files.values()) > limits["max_result_bytes"]:
            await self._send(ctl, {**fail, "reason": "the results are over this worker's size limit"})
            return
        await self._upload(job, lease, files, ctl)

    @staticmethod
    def _collect(work, keep_fields=False):
        runs = sorted((work / "run" / "em-fdtd" / "results").glob("run-*"))
        files = {}
        if runs:
            # mesh.json: written by solvers since 2026-12-02 (an older one has none, and none is sent)
            for name in ("s11.s1p", "summary.txt", "settings.json", "mesh.json"):
                if (runs[-1] / name).exists():
                    files[name] = runs[-1] / name
            if keep_fields:  # what makes the folder a saved run: the manifest, the board and the field files
                for name in store.FIELD_RESULT_NAMES:
                    if (runs[-1] / name).exists():
                        files[name] = runs[-1] / name
                for f in sorted((runs[-1] / "fields").glob("*")) if (runs[-1] / "fields").is_dir() else []:
                    if store.is_result_name("fields." + f.name):
                        files["fields." + f.name] = f
        if (work / "run.log").exists():
            files["run.log"] = work / "run.log"
        return files if "s11.s1p" in files else {}

    @staticmethod
    def _fit_fields(files, limit):
        """The field data was asked for, so it is never dropped silently: when the whole result is over the
        limit the S11 is still delivered and summary.txt says what was not kept and why."""
        extra = [n for n in files if n.startswith("fields.") or n in store.FIELD_RESULT_NAMES]
        total = sum(Path(p).stat().st_size for p in files.values())
        if not extra or total <= limit:
            return files
        kept = {n: p for n, p in files.items() if n not in extra}
        if "summary.txt" in kept:
            text = Path(kept["summary.txt"]).read_text()
            text = "".join(x for x in text.splitlines(True) if not x.startswith("fields: kept"))
            with open(kept["summary.txt"], "w") as f:
                f.write(text)
                f.write(
                    f"note: fields requested but not kept: {jobs.megabytes(total)} over the result limit of "
                    f"{jobs.megabytes(limit)}\n"
                )
        return kept

    async def _upload(self, job, lease, files, ctl, extra=None):
        """Send the result files on their own connection, then the result message (with `extra` fields, e.g. a
        task job's exit_status, which an older coordinator ignores)."""
        reader, writer = await self._transfer(job, "result_in")
        try:
            for name, path in files.items():
                await protocol.send_blob(writer, name, str(path))
            writer.write(protocol.encode({"type": "blob_end"}))
            await writer.drain()
            ack = await asyncio.wait_for(protocol.read_message(reader), 60)
            if not ack or ack["type"] != "blob_ack" or not ack["ok"]:
                raise protocol.ProtocolError("the coordinator did not accept the result")
        finally:
            writer.close()
        info = {
            n: {"bytes": Path(p).stat().st_size, "sha256": protocol.file_sha256(str(p))}
            for n, p in files.items()
        }
        await self._send(ctl, {"type": "result", "job": job, "lease": lease, "files": info, **(extra or {})})

    # --- task jobs (docs/farm.md, "Task jobs") ------------------------------------------------------------

    def _build_lock(self, name):
        """The lock that keeps one job at a time in a build's tree (a result is sent before the tree is
        cleaned, so the next job of that build could otherwise start while it is)."""
        if name not in self._build_locks:
            self._build_locks[name] = asyncio.Lock()
        return self._build_locks[name]

    def _file_pool(self):
        """The file work's own pool of FILE_THREADS threads (made at first use: a worker that never unpacks
        starts none)."""
        if self._pool is None:
            self._pool = concurrent.futures.ThreadPoolExecutor(FILE_THREADS, thread_name_prefix="farm-files")
        return self._pool

    async def _in_thread(self, fn, *args):
        """Run file work (unpacking, packing, removing a tree) on the worker's file pool. A cancel waits for
        the thread to finish before it goes on, so the tree is never cleaned while the thread still writes
        into it."""
        fut = asyncio.get_running_loop().run_in_executor(self._file_pool(), fn, *args)
        try:
            return await asyncio.shield(fut)
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                await fut
            raise

    def _task_env(self):
        """The environment of a task job's commands: the solver's scrubbed one (no tokens or credentials),
        then the owner's task_env. On Windows, cmd.exe and shutil.which must not look for a program in the
        job's tree first (NoDefaultCurrentDirectoryInExePath)."""
        env = procs.scrubbed_env()
        env.update(self.task_env)
        if sys.platform == "win32":
            env["NoDefaultCurrentDirectoryInExePath"] = "1"
        return env

    def _task_command(self, job, work):
        """The command line of a task job: this machine's CPU queue (cpu_lock_command), the owner's
        task_wrapper (its program found now, as a path: a queue that execs what follows does not search PATH),
        then the runner with the start marker and the commands file. No shell anywhere; the job's words are
        only in that file."""
        queue = [a.replace("{job}", job[:12]) for a in self.cpu_lock_command]  # replace, not format: braces
        wrapper = list(self.task_wrapper)
        if wrapper:
            exe = (
                wrapper[0]
                if os.path.isabs(wrapper[0])
                else shutil.which(wrapper[0], path=self._task_env().get("PATH"))
            )
            if not exe or not os.path.exists(exe):
                raise jobs.JobError(f"this worker's task_wrapper program {wrapper[0]!r} was not found")
            wrapper[0] = exe
        runner = [sys.executable, "-I", str(work / "runner.py"), CPU_TURN_MARKER, str(work / "steps.json")]
        return queue + wrapper + runner

    async def _run_task(self, job, lease, offer, work, ctl):
        """A task job: check it against this worker's own settings (whatever the coordinator offered), fetch
        the source, run the commands in the job's tree, send back task.json, task.log and the declared
        outputs. A job with a build name runs in that build's tree (a fixed path, its build folder kept);
        everything else of the tree is removed afterwards, whatever happened (untracked files may be
        private)."""
        limits = clamp_limits(offer.get("limits") or {}, self.caps)
        spec = jobs.validate(offer["spec"], None, limits)
        refusal = self.task_refusal(spec)
        if refusal:
            raise jobs.JobError(refusal)
        task = spec["task"]
        shutil.rmtree(str(work), ignore_errors=True)
        (work / "in").mkdir(parents=True)
        await self._phase(ctl, job, lease, "fetching the source")
        await self._fetch_input(job, work / "in", offer, limits, jobs.TASK_INPUT)
        build = task.get("build")
        keep = task.get("build_dir") if build else None
        tree = self.work_root / "builds" / build / "src" if build else work / "src"
        async with self._build_lock(build) if build else contextlib.AsyncExitStack():
            try:
                await self._task_in_tree(job, lease, task, work, tree, keep, limits, ctl)
            finally:
                tasks.clear_tree(tree, keep)

    async def _task_in_tree(self, job, lease, task, work, tree, keep, limits, ctl):  # noqa: C901  (one job's steps, in order)
        """Unpack the source into `tree` (time stamps of unchanged files restored from the build's manifest),
        run the commands through the runner (behind this machine's CPU queue; the ceiling counts from the
        runner's start marker), and deliver. A nonzero exit is a result, not a failure: the log is what the
        submitter needs. The ceiling fails the job (not retried), a cancel says the commands are dead."""
        self._check_cancelled(job)
        tree.mkdir(parents=True, exist_ok=True)
        tasks.clear_tree(tree, keep)  # a crash may have left the previous job's files
        folder = tree.parent
        old_dir, manifest = tasks.read_manifest(folder) if keep else (None, {})
        await self._phase(ctl, job, lease, "unpacking the source")
        loop = asyncio.get_running_loop()
        try:
            files = await self._in_thread(
                tasks.extract_source,
                work / "in" / jobs.TASK_INPUT,
                tree,
                keep,
                manifest if old_dir == keep else {},
            )
        except (tasks.SourceError, OSError) as e:
            raise jobs.JobError(f"the source could not be unpacked: {e}") from None
        if keep:
            tasks.write_manifest(folder, keep, files)
        (work / "runner.py").write_text(tasks.RUNNER)
        (work / "steps.json").write_text(json.dumps(task["steps"]))
        cmd = self._task_command(job, work)
        if not self._fresh():
            raise ConnectionError("the coordinator has gone quiet: not starting the commands")
        self._check_cancelled(job)
        await self._phase(
            ctl, job, lease,
            "waiting for this machine's CPU queue, then running the commands"
            if self.cpu_lock_command else "running the commands",
        )  # fmt: skip
        running = await procs.start(cmd, cwd=str(tree), env=self._task_env())
        self._track(job, running)
        self._note_solver(running)
        state = {"started": None, "last": 0.0}

        def on_start():
            state["started"] = time.time()
            asyncio.ensure_future(self._phase(ctl, job, lease, "running the commands"))

        def on_line(line):
            now = loop.time()
            if line.startswith(tasks.STEP_LINE) or now - state["last"] >= PROGRESS_EVERY:
                state["last"] = now
                if job in self._jobs:
                    self._job_status(job, phase=line[:120])
                asyncio.ensure_future(
                    self._send(ctl, {"type": "progress", "job": job, "lease": lease, "line": line[:200]})
                )

        log = work / "task.log"
        code, timed_out, last = await procs.pump(
            running, str(log), on_line, MAX_TASK_LOG_BYTES, limits["max_minutes"] * 60,
            start_marker=CPU_TURN_MARKER, start_wait=self.cpu_wait_s, on_start=on_start,
        )  # fmt: skip
        what = None if self.cpu_lock_command else "the task runner"
        if await self._turn_never_came(running, ctl, job, lease, CPU_TURN_MARKER, code, last, what):
            return
        if running.killed and not timed_out:  # a cancel, or a stop at critical memory pressure
            with contextlib.suppress(Exception):
                await self._send(ctl, self._killed_message(job, lease))
            return
        if timed_out:
            reason = f"over the time limit of {limits['max_minutes']} minutes: " + " | ".join(last[-2:])
            await self._send(
                ctl, {"type": "fail", "job": job, "lease": lease, "retry": False, "reason": reason[:300]}
            )
            return
        await self._phase(ctl, job, lease, "packing the outputs")
        room = limits["max_result_bytes"] - log.stat().st_size - (1 << 16)
        info = await self._in_thread(
            tasks.collect_outputs, tree, task["outputs"], work / "outputs.tar.gz", max(0, room)
        )
        record = {
            "job": job, "exit_status": code, "failed_step": tasks.failed_step(last) if code else None,
            "steps": task["steps"], "base": task["base"], "tree": task["tree"],
            "patch_sha256": task["patch_sha256"], "build": task.get("build"), "build_dir": keep,
            "capabilities": self.task_capabilities(),
            "seconds": round(time.time() - state["started"], 1) if state["started"] else None,
            "outputs": info["outputs"], "missing": info["missing"], "refused": info["refused"],
            "outputs_dropped": info["dropped"], "log_truncated": log.stat().st_size >= MAX_TASK_LOG_BYTES,
        }  # fmt: skip
        (work / "task.json").write_text(json.dumps(record, indent=2))
        files = {"task.json": work / "task.json", "task.log": log}
        if (work / "outputs.tar.gz").exists():
            files["outputs.tar.gz"] = work / "outputs.tar.gz"
        await self._upload(job, lease, files, ctl, {"exit_status": code})
