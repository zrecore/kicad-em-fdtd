"""The farm agent: a worker that a person can configure, check, start and stop without an assistant.

`agent configure` saves the worker's settings (agent.json in the farm folder); `agent doctor` checks that
everything the worker needs is there, with a one-line fix for each problem; `agent start` runs the same
checks,
then starts `emfdtd_farm.py worker --from-agent` detached from the terminal; `agent stop` ends it and its
solver for good; `agent status` and `agent logs` say what it is doing. Autostart (autostart.py) is a separate,
explicit opt-in. Every status-like command has a `--json` form with a fixed shape, for the window.
"""

import asyncio
import contextlib
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import ssl
import subprocess
import sys
import time
from pathlib import Path

from . import autostart, config, diskspace, enroll, jobs, netdiag, pki, policy, procs, solver_rev

TOOL = Path(__file__).resolve().parents[3] / "tools" / "emfdtd_farm.py"
STATUS_FRESH_S = 45.0  # a worker that has not touched its status file for this long is hung or gone
LOG_ROTATE_BYTES = diskspace.LOG_ROTATE_BYTES
MIN_FREE_BYTES = diskspace.MIN_FREE_BYTES
CONFIG_KEYS = (
    "solver",
    "devices",
    "turn",
    "max_minutes",
    "max_steps",
    "max_input_mb",
    "max_tier",
    "watchdog",
    "work",
    "log",
    "cpu_slot",  # offer this machine's CPU as one more job slot (docs/farm.md, "CPU jobs"); off by default
    "cpu_lock_command",  # this machine's own CPU queue for those jobs, e.g. with_cpu_lock.sh -l farm_{job}
    "cpu_threads",  # cores each of those jobs may use (the solver's --threads); absent: the solver's own auto
    # task jobs (docs/farm.md, "Task jobs"): off unless task_jobs is true; then only the programs on
    # task_commands start; task_capabilities, task_wrapper and task_env are the owner's, never a job's
    "task_jobs",
    "task_commands",
    "task_capabilities",
    "task_wrapper",
    "task_env",
    # the Python the worker runs on (docs/farm.md, "The agent's Python"); unset: the one running
    # `agent start`.
    # Task jobs' python3 is this Python, so the packages they need are installed here (a venv, say).
    "python",
    # a turn of its own for some GPUs (docs/farm.md, "An eGPU on a Mac"): {uuid prefix: lock command}, [] for
    # no outside command (an eGPU: emfdtd takes its own TinyGPU lock); absent: every GPU takes `turn`
    "device_locks",
    # a failed or unusual run's output kept in the work folder (docs/farm.md, "A failed run's whole output"):
    # the last failed_log_kb KiB of it, in at most failed_log_keep files; absent: worker.FAILED_LOG_BYTES and
    # worker.FAILED_LOG_KEEP
    "failed_log_kb",
    "failed_log_keep",
    # the kinds of Vulkan GPU the worker records again when its uuid changed (docs/farm.md, "A Vulkan GPU
    # whose uuid changed"): a list of worker.REKEY_KINDS, [] for none; absent: worker.REKEY_KINDS_DEFAULT
    "rerecord_kinds",
)
# The ranges those two take: at least 1, at most 64 MiB of output per run (run.log itself is capped at
# 5 MiB, worker.MAX_LOG_BYTES, and a failed run's cause is within its last few KB) and 10 000 files (the work
# folder's disk is checked by `agent doctor`, MIN_FREE_BYTES).
FAILED_LOG_KB_RANGE = (1, 64 * 1024)
FAILED_LOG_KEEP_RANGE = (1, 10000)
CHECK_TITLES = {
    "tls13": "Python has TLS 1.3",
    "python": "The agent's Python runs and has TLS 1.3",
    "role": "The worker role is on",
    "identity": "This machine is enrolled as a worker",
    "coordinator": "The coordinator is reachable",
    "certificate": "The coordinator accepts our certificate",
    "solver": "The solver runs",
    "build": "The solver says which build it is",
    "settings": "The solver lists its settings",
    "devices": "The GPUs to offer are recorded",
    "workdir": "The work folder is writable and has room",
    "farmdisk": "The farm folder's disk has room",
    "config": "The agent is configured",
    "tinygpu": "The eGPU's TinyGPU helper is ready",
}
# The word `--device-lock PREFIX=none` uses for a device with no outside lock command (its own lock: for an
# eGPU,
# the TinyGPU lock emfdtd takes itself; a wrapper taking that same file would deadlock the solver it starts).
NO_LOCK_WORD = "none"
HEX_PREFIX = re.compile(r"^[0-9a-f]{4,32}$")


class AgentError(Exception):
    """An expected failure: reported with a message and exit code 1, never a traceback."""


# ---- files -------------------------------------------------------------------------------------------------


def config_file():
    return config.home() / "agent.json"


def pid_file():
    return config.home() / "agent.pid"


def status_file():
    return config.home() / "agent.status.json"


def stop_file():
    """Windows has no SIGTERM for a detached process: `agent stop` drops this file and the worker leaves."""
    return config.home() / "agent.stop"


def _read_json(path):
    try:
        data = json.loads(Path(path).read_text())
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_json(path, data, private=True):
    config.ensure_home()
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    if private:
        config.restrict(tmp)
    os.replace(str(tmp), str(path))


def work_dir(cfg=None):
    cfg = cfg or load() or {}
    return Path(cfg["work"]) if cfg.get("work") else config.home() / "work"


def log_path(cfg=None):
    cfg = cfg or load() or {}
    return Path(cfg["log"]) if cfg.get("log") else config.home() / "agent.log"


# ---- configuration -----------------------------------------------------------------------------------------


def _number(cfg, key, kind=float, low=0):
    v = cfg.get(key)
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not v > low:
        raise AgentError(f"{key} must be a number greater than {low}")
    if kind is int and int(v) != v:
        raise AgentError(f"{key} must be a whole number")
    return kind(v)


def validate(cfg):
    """The normalised configuration, or AgentError. Used by the flags, by --json-in, and again by doctor."""
    if not isinstance(cfg, dict):
        raise AgentError("the configuration must be a JSON object")
    extra = sorted(set(cfg) - set(CONFIG_KEYS))
    if extra:
        raise AgentError("unknown setting(s): " + ", ".join(extra))
    solver = cfg.get("solver")
    if not isinstance(solver, str) or not solver:
        raise AgentError("solver is required (the path of the emfdtd program)")
    if not Path(solver).is_file():
        raise AgentError(f"the solver {solver} does not exist")
    devices = cfg.get("devices")
    if not isinstance(devices, list) or not devices or not all(isinstance(d, str) and d for d in devices):
        raise AgentError("devices must list the GPUs to offer (a UUID prefix or part of the name)")
    turn = cfg.get("turn")
    if not isinstance(turn, dict) or turn.get("mode") not in ("lock", "coordinator", "none"):
        raise AgentError("turn.mode must be exactly one of: lock, coordinator, none")
    lock = turn.get("lock_command") or []
    if turn["mode"] == "lock":
        if not (isinstance(lock, list) and lock and all(isinstance(a, str) and a for a in lock)):
            raise AgentError(
                "turn.mode lock needs a lock_command (the command that waits for the GPU's turn)"
            )
    elif lock:
        raise AgentError("a lock_command is only for turn.mode lock")
    tier = cfg.get("max_tier")
    if tier is not None and tier not in jobs.TIERS:
        raise AgentError("max_tier must be one of: " + ", ".join(jobs.TIERS))
    watchdog = cfg.get("watchdog", 20.0)
    if isinstance(watchdog, bool) or not isinstance(watchdog, (int, float)) or not 1 <= watchdog <= 600:
        raise AgentError("watchdog must be between 1 and 600 seconds")
    for key in ("work", "log"):
        if cfg.get(key) is not None and not (isinstance(cfg[key], str) and cfg[key]):
            raise AgentError(f"{key} must be a path")
    cpu = _cpu_settings(cfg)
    task = _task_settings(cfg, bool(cpu))
    py = _python_setting(cfg)
    locks = _device_locks_setting(cfg)
    failed = _failed_log_settings(cfg)
    kinds = _rerecord_kinds_setting(cfg)
    return {
        "solver": str(Path(solver)),
        "devices": list(devices),
        "turn": {"mode": turn["mode"], "lock_command": list(lock) if turn["mode"] == "lock" else []},
        "max_minutes": _number(cfg, "max_minutes"),
        "max_steps": _number(cfg, "max_steps", int),
        "max_input_mb": _number(cfg, "max_input_mb", int),
        "max_tier": tier,
        "watchdog": float(watchdog),
        "work": cfg.get("work"),
        "log": cfg.get("log"),
        **cpu,
        **task,
        **(
            {"python": py} if py else {}
        ),  # left out when unset: an older configuration reads exactly as before
        **({"device_locks": locks} if locks else {}),
        **failed,
        **kinds,
    }


def _device_locks_setting(cfg):
    """agent.json's `device_locks` normalised ({prefix: [words]}), {} when unset; AgentError when a prefix is
    not 4 to 32 hex digits or a command is not a list of words."""
    locks = cfg.get("device_locks")
    if locks is None:
        return {}
    if not isinstance(locks, dict):
        raise AgentError("device_locks must map GPU uuid prefixes to lock commands")
    out = {}
    for prefix, command in locks.items():
        if not (isinstance(prefix, str) and HEX_PREFIX.match(prefix.lower())):
            raise AgentError(f"device_locks: {prefix!r} must be a GPU uuid prefix of 4 to 32 hex digits")
        if not (isinstance(command, list) and all(isinstance(a, str) and a for a in command)):
            raise AgentError(
                f"device_locks: the lock command of {prefix} must be a list of words ([] for none)"
            )
        out[prefix.lower()] = list(command)
    return out


def parse_device_locks(items):
    """`--device-lock PREFIX=COMMAND` flags as {prefix: [words]} (COMMAND `none`: [], the device's own lock);
    AgentError for a flag without "=", a bad prefix or one prefix given twice."""
    out = {}
    for item in items or []:
        prefix, eq, command = item.partition("=")
        prefix = prefix.strip().lower()
        if not eq:
            raise AgentError(f"--device-lock takes PREFIX=COMMAND (or PREFIX={NO_LOCK_WORD}), not {item!r}")
        if not HEX_PREFIX.match(prefix):
            raise AgentError(f"--device-lock: {prefix!r} must be a GPU uuid prefix of 4 to 32 hex digits")
        if prefix in out:
            raise AgentError(f"--device-lock: {prefix} is given twice")
        out[prefix] = [] if command.strip() == NO_LOCK_WORD else _words(command)
        if not out[prefix] and command.strip() != NO_LOCK_WORD:
            raise AgentError(f"--device-lock {prefix}= needs a command, or {NO_LOCK_WORD}")
    return out


def egpu_turns(cfg, chosen):
    """(cfg with a turn of its own for every recorded TinyGPU device that device_locks does not cover yet,
    the names of those devices). An eGPU is used only through emfdtd, which takes its own TinyGPU lock, so it
    needs no outside lock command; behind the worker's lock command it would wait for the Apple GPU."""
    from .worker import device_backend, device_lock_for

    locks = dict(cfg.get("device_locks") or {})
    added = []
    for d in chosen:
        if device_backend(d) == "tinygpu" and device_lock_for(locks, d["uuid"]) is None:
            locks[d["uuid"]] = []
            added.append(d["name"])
    return ({**cfg, "device_locks": locks} if locks else cfg), added


def _python_setting(cfg):
    """agent.json's `python` (the worker's interpreter), or None when unset. AgentError when it is not a path
    or names no file."""
    py = cfg.get("python")
    if py is not None and not (isinstance(py, str) and py):
        raise AgentError("python must be the path of a Python program")
    if py and not Path(py).is_file():
        raise AgentError(
            f"the Python {py} does not exist (python in agent.json, or agent configure --python)"
        )
    return py or None


def _task_settings(cfg, cpu_slot):
    """{"task_jobs": True, "task_commands": [...], "task_capabilities": [...], "task_wrapper": [...],
    "task_env": {...}} when task jobs are on, else {} (the keys are left out, so a configuration without them
    reads exactly as before task jobs existed). AgentError when they do not go together (worker.py's one
    check: the CPU slot, a non-empty allow-list of bare names)."""
    from .worker import task_settings_problem  # the worker module is heavier; only needed here

    on = cfg.get("task_jobs")
    if on is not None and not isinstance(on, bool):
        raise AgentError("task_jobs must be true or false")
    values = {
        "task_commands": cfg.get("task_commands") or [],
        "task_capabilities": cfg.get("task_capabilities") or [],
        "task_wrapper": cfg.get("task_wrapper") or [],
        "task_env": cfg.get("task_env") or {},
    }
    problem = task_settings_problem(bool(on), cpu_slot, *values.values())
    if problem:
        raise AgentError(problem)
    if not on:
        return {}
    return {
        "task_jobs": True,
        **{k: (dict(v) if isinstance(v, dict) else list(v)) for k, v in values.items()},
    }


def _cpu_settings(cfg):
    """{"cpu_slot": True, "cpu_lock_command": [...], "cpu_threads": N} when the CPU slot is on
    (cpu_threads only when set), else {} (the keys are left out, so a configuration without the slot reads
    exactly as before CPU jobs existed). AgentError for a lock command or thread count without the slot, a
    lock command that is not a list of words, or a thread count that is not a whole number from 1 to 1024."""
    slot = cfg.get("cpu_slot")
    if slot is not None and not isinstance(slot, bool):
        raise AgentError("cpu_slot must be true or false")
    lock = cfg.get("cpu_lock_command") or []
    if not (isinstance(lock, list) and all(isinstance(a, str) and a for a in lock)):
        raise AgentError("cpu_lock_command must be a list of words (the command that waits for the CPU)")
    if lock and not slot:
        raise AgentError("a cpu_lock_command is only for a worker with cpu_slot on")
    threads = cfg.get("cpu_threads")
    if threads is not None and (
        isinstance(threads, bool) or not isinstance(threads, int) or not 1 <= threads <= 1024
    ):
        raise AgentError("cpu_threads must be a whole number of cores from 1 to 1024 (or left out for auto)")
    if threads is not None and not slot:
        raise AgentError("cpu_threads is only for a worker with cpu_slot on")
    if not slot:
        return {}
    return {"cpu_slot": True, "cpu_lock_command": list(lock), **({"cpu_threads": threads} if threads else {})}


def _failed_log_settings(cfg):
    """{"failed_log_kb": N, "failed_log_keep": M} with the ones that are set (absent ones are left out, so a
    configuration without them reads exactly as before); AgentError for a value that is not a whole number in
    FAILED_LOG_KB_RANGE or FAILED_LOG_KEEP_RANGE."""
    out = {}
    for key, (low, high) in (
        ("failed_log_kb", FAILED_LOG_KB_RANGE),
        ("failed_log_keep", FAILED_LOG_KEEP_RANGE),
    ):
        v = cfg.get(key)
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, int) or not low <= v <= high:
            raise AgentError(
                f"{key} must be a whole number from {low} to {high} (or left out for the default)"
            )
        out[key] = v
    return out


def _rerecord_kinds_setting(cfg):
    """{"rerecord_kinds": [...]} when set (a list of worker.REKEY_KINDS, no repeats; [] turns re-recording
    off), else {}; AgentError for anything else."""
    from .worker import REKEY_KINDS

    kinds = cfg.get("rerecord_kinds")
    if kinds is None:
        return {}
    if not (
        isinstance(kinds, list)
        and all(isinstance(k, str) and k in REKEY_KINDS for k in kinds)
        and len(set(kinds)) == len(kinds)
    ):
        raise AgentError(f"rerecord_kinds must be a list of: {', '.join(REKEY_KINDS)} (or [] for none)")
    return {"rerecord_kinds": list(kinds)}


def parse_rerecord_kinds(text):
    """`--rerecord-kinds` as a list: comma-separated kinds, or `none` for []; AgentError for an unknown
    kind."""
    from .worker import REKEY_KINDS

    words = [] if text.strip() == NO_LOCK_WORD else [w.strip() for w in text.split(",") if w.strip()]
    bad = [w for w in words if w not in REKEY_KINDS]
    if bad:
        raise AgentError(
            f"--rerecord-kinds takes {', '.join(REKEY_KINDS)} or {NO_LOCK_WORD}, not {', '.join(bad)}"
        )
    return list(dict.fromkeys(words))


@contextlib.contextmanager
def config_lock():
    """Serializes the read-change-write of agent.json between `agent configure` and the worker (which writes a
    GPU's new uuid, update_saved): an flock on agent.json.lock beside it, so neither overwrites a change the
    other made at the same moment. Where there is no fcntl (Windows) it takes no lock: each write is still
    atomic (a temporary file renamed over agent.json, _write_json), and the window is a person's command
    against a worker's write of a few milliseconds; the later of the two then wins whole."""
    try:
        import fcntl
    except ImportError:
        yield
        return
    config.ensure_home()
    fd = os.open(str(config_file()) + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def update_saved(change):
    """Applies `change` (a function from the raw saved configuration to a new one) to agent.json, read again
    under config_lock, validates the result and saves it atomically (_write_json: a temporary file renamed
    over it); AgentError when there is no configuration or the result is not valid. The worker uses it to
    write a GPU's new uuid (worker.rekey_config)."""
    with config_lock():
        cfg = load()
        if cfg is None:
            raise AgentError("no agent configuration")
        return save(change(dict(cfg)))


def load():
    """The saved configuration as written, or None."""
    return _read_json(config_file())


def save(cfg):
    cfg = validate(cfg)
    _write_json(config_file(), cfg)
    return cfg


def _cpu_threads_arg(value):
    """The --cpu-threads value as a number of cores, None for "auto" or not given. AgentError for anything
    else."""
    if value is None or value == "auto":
        return None
    if not (isinstance(value, str) and value.isdigit() and 1 <= int(value) <= 1024):
        raise AgentError(f"--cpu-threads takes auto or a whole number of cores from 1 to 1024, not {value!r}")
    return int(value)


def config_from_args(args):
    """The configuration the `agent configure` flags describe (before validation)."""
    modes = [bool(args.lock_command), bool(args.no_lock), bool(args.turn_from_coordinator)]
    if sum(modes) != 1:
        raise AgentError(
            "give exactly one of --lock-command, --turn-from-coordinator, --no-lock (how this worker "
            "takes its "
            "GPU's turn)"
        )
    if args.lock_command:
        turn = {"mode": "lock", "lock_command": shlex.split(args.lock_command, posix=os.name != "nt")}
    else:
        turn = {"mode": "coordinator" if args.turn_from_coordinator else "none", "lock_command": []}
    cpu_lock = getattr(args, "cpu_lock_command", None)
    cpu = {}
    threads = _cpu_threads_arg(getattr(args, "cpu_threads", None))
    if getattr(args, "cpu_slot", False) or cpu_lock or threads:
        cpu = {
            "cpu_slot": bool(getattr(args, "cpu_slot", False)),
            "cpu_lock_command": shlex.split(cpu_lock, posix=os.name != "nt") if cpu_lock else [],
            **({"cpu_threads": threads} if threads else {}),
        }
    task = {}
    if getattr(args, "task_jobs", False) or getattr(args, "task_commands", None):
        names = [x.strip() for x in (getattr(args, "task_commands", None) or "").split(",") if x.strip()]
        caps = [x.strip() for x in (getattr(args, "task_capabilities", None) or "").split(",") if x.strip()]
        wrapper = getattr(args, "task_wrapper", None)
        task = {
            "task_jobs": bool(getattr(args, "task_jobs", False)),
            "task_commands": names,
            "task_capabilities": caps,
            "task_wrapper": shlex.split(wrapper, posix=os.name != "nt") if wrapper else [],
        }
        saved_env = (load() or {}).get("task_env")  # no flag sets it: kept from agent.json, not dropped
        if task["task_jobs"] and isinstance(saved_env, dict) and saved_env:
            task["task_env"] = saved_env
    py = getattr(args, "python", None)
    if py is None:  # no flag: the saved choice is kept, as task_env is ("" clears it)
        py = (load() or {}).get("python")
    locks = parse_device_locks(getattr(args, "device_lock", None))
    failed = {
        k: getattr(args, k)
        for k in ("failed_log_kb", "failed_log_keep")
        if getattr(args, k, None) is not None
    }
    if getattr(args, "rerecord_kinds", None) is not None:
        failed["rerecord_kinds"] = parse_rerecord_kinds(args.rerecord_kinds)
    return {
        **failed,
        **cpu,
        **task,
        **({"python": py} if py else {}),
        **({"device_locks": locks} if locks else {}),
        "solver": args.solver,
        "devices": args.device,
        "turn": turn,
        "max_minutes": args.max_minutes,
        "max_steps": args.max_steps,
        "max_input_mb": args.max_input_mb,
        "max_tier": args.max_tier,
        "watchdog": args.watchdog if args.watchdog is not None else 20.0,
        "work": args.work,
        "log": args.log,
    }


def _words(text):
    """A command given as one quoted string, as a list of words ("" gives [])."""
    return shlex.split(text, posix=os.name != "nt") if text else []


def _merge_turn(cfg, args):
    """Apply --lock-command / --no-lock / --turn-from-coordinator to cfg when one is given; AgentError for
    two of them (none keeps the saved turn)."""
    modes = [bool(args.lock_command), bool(args.no_lock), bool(args.turn_from_coordinator)]
    if sum(modes) > 1:
        raise AgentError(
            "give at most one of --lock-command, --turn-from-coordinator, --no-lock (how this worker takes "
            "its GPU's turn)"
        )
    if args.lock_command:
        cfg["turn"] = {"mode": "lock", "lock_command": _words(args.lock_command)}
    elif args.no_lock or args.turn_from_coordinator:
        cfg["turn"] = {"mode": "coordinator" if args.turn_from_coordinator else "none", "lock_command": []}


def _merge_cpu_and_tasks(cfg, args):
    """Apply the CPU-slot and task-job flags to cfg: --no-cpu-slot and --no-task-jobs drop their whole group
    (validate then refuses task jobs left without the slot); a given list replaces the saved one."""
    if args.cpu_slot is False:
        cfg.pop("cpu_slot", None)
        cfg.pop("cpu_lock_command", None)
        cfg.pop("cpu_threads", None)
    elif args.cpu_slot:
        cfg["cpu_slot"] = True
    if args.cpu_lock_command is not None:
        cfg["cpu_lock_command"] = _words(args.cpu_lock_command)
    if getattr(args, "cpu_threads", None) is not None:  # "auto" removes the number: the solver decides
        threads = _cpu_threads_arg(args.cpu_threads)
        if threads:
            cfg["cpu_threads"] = threads
        else:
            cfg.pop("cpu_threads", None)
    if args.task_jobs is False:
        for key in ("task_jobs", "task_commands", "task_capabilities", "task_wrapper", "task_env"):
            cfg.pop(key, None)
    elif args.task_jobs:
        cfg["task_jobs"] = True
    for key in ("task_commands", "task_capabilities"):
        if getattr(args, key) is not None:
            cfg[key] = [x.strip() for x in getattr(args, key).split(",") if x.strip()]
    if args.task_wrapper is not None:
        cfg["task_wrapper"] = _words(args.task_wrapper)


def merge_args(saved, args):
    """The saved configuration with only the `agent configure` flags that were given applied (before
    validation): leaving a flag out keeps its setting, so one setting can change without repeating the rest
    (the PC's update of 2026-12-07 had to edit agent.json by hand). AgentError for two ways of taking the
    GPU's turn. --device replaces the whole list; --no-cpu-slot and --no-task-jobs drop their groups."""
    cfg = dict(saved)
    _merge_turn(cfg, args)
    if args.solver is not None:
        cfg["solver"] = args.solver
    if args.device:
        cfg["devices"] = list(args.device)
    for key in ("max_minutes", "max_steps", "max_input_mb", "max_tier", "watchdog", "work", "log"):
        if getattr(args, key) is not None:
            cfg[key] = getattr(args, key)
    _merge_cpu_and_tasks(cfg, args)
    if getattr(args, "no_device_locks", False):
        cfg.pop("device_locks", None)
    if getattr(args, "device_lock", None):  # replaces the whole map, as --device replaces the list
        cfg["device_locks"] = parse_device_locks(args.device_lock)
    if args.python is not None:  # "" clears it
        if args.python:
            cfg["python"] = args.python
        else:
            cfg.pop("python", None)
    for key in ("failed_log_kb", "failed_log_keep"):
        if getattr(args, key, None) is not None:
            cfg[key] = getattr(args, key)
    if getattr(args, "rerecord_kinds", None) is not None:
        cfg["rerecord_kinds"] = parse_rerecord_kinds(args.rerecord_kinds)
    return cfg


# ---- processes ---------------------------------------------------------------------------------------------


def _run(argv, timeout=15):
    """The one place the agent runs a short external command (ps, tasklist, taskkill, powershell)."""
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


_spawned = {}  # pid -> Popen of agents started by THIS process (so a finished one is reaped, not a zombie)


def pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    proc = _spawned.get(pid)
    if proc is not None:
        if proc.poll() is None:
            return True
        del _spawned[pid]  # reaped by poll(): it has ended
        return False
    if sys.platform == "win32":
        code, out = _run(["tasklist", "/FI", f"PID eq {pid}", "/NH"])
        return code == 0 and str(pid) in out
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def cmdline(pid):
    """The command line of a process, or None when it cannot be read."""
    if sys.platform == "win32":
        ps = f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"
        code, out = _run(["powershell", "-NoProfile", "-Command", ps])
    else:
        # -ww: no width limit. Linux's ps cuts the line to $COLUMNS when it is set (80 on the CI runner),
        # which cut a launcher's path and could hide "emfdtd_farm.py ... --from-agent" behind a long path
        # (2026-12-07)
        code, out = _run(["ps", "-ww", "-o", "command=", "-p", str(pid)])
    return out.strip() if code == 0 and out.strip() else None


# start() hands the worker a token in this variable; the worker writes it back into its status file. That, and
# not a pid, says which worker this agent started: the process start() launches may be a launcher whose child
# is the worker (a Windows venv's python.exe is one), so the two pids differ.
TOKEN_ENV = "EMFDTD_AGENT_TOKEN"


def _matches(info, state):
    """Is the status file the one written by the worker the pid file's start launched? By its token; a pid
    file without one (written by an older agent) matches by pid."""
    if not (info and state):
        return False
    token = info.get("token")
    return state.get("token") == token if token else state.get("pid") == info.get("pid")


def _pids(info, state):
    """(launched pid, worker pid) of the agent the pid file names; equal unless its Python is a launcher."""
    launched = info.get("pid")
    worker = state.get("pid") if _matches(info, state) else info.get("worker_pid")
    return launched, worker if isinstance(worker, int) else launched


def _is_ours(info, state):
    """Is the agent the pid file names alive, and not an unrelated process given a recycled pid? A worker
    proves itself by a fresh status file with its token; a hung one (stale file) is recognised by its
    command."""
    launched, worker = _pids(info, state)
    alive = [p for p in dict.fromkeys((worker, launched)) if pid_alive(p)]
    if not alive:
        return False
    if _matches(info, state) and time.time() - state.get("updated", 0) < STATUS_FRESH_S:
        return True
    for pid in alive:
        line = cmdline(pid)
        if line and "emfdtd_farm.py" in line and "--from-agent" in line:
            return True
    return False


def _coordinator_address():
    c = _read_json(config.home() / "coordinator.json")
    return f"{c['host']}:{c['port']}" if c and "host" in c and "port" in c else None


def status():
    """The agent's state, in the shape `agent status --json` prints."""
    cfg = load()
    info = _read_json(pid_file()) or {}
    state = _read_json(status_file())
    running = _is_ours(info, state)
    mine = state if running and _matches(info, state) else None
    launched, worker = _pids(info, state)
    started = (mine or {}).get("started") or info.get("started") if running else None
    fresh = bool(mine and time.time() - mine.get("updated", 0) < STATUS_FRESH_S)
    return {
        "running": running,
        "pid": worker if running else None,  # the worker's own pid (its status file's)
        # the process agent start launched, when it is not the worker (a launcher such as a Windows venv's
        # python.exe): stopping ends both
        "launcher_pid": launched if running and launched != worker else None,
        "python": (mine or {}).get("python"),  # the interpreter the worker runs on
        "started": started,
        "uptime_s": round(time.time() - started, 1) if started else None,
        "connected": bool(fresh and mine.get("connected")),
        "coordinator": (mine or {}).get("coordinator") or _coordinator_address(),
        "job": mine.get("job") if mine else None,
        "device": mine.get("device") if mine else None,
        "last_error": mine.get("last_error") if mine else None,
        "log": str(log_path(cfg)),
        "cpu_slot": bool((cfg or {}).get("cpu_slot")),  # it offers its CPU too (docs/farm.md, CPU jobs)
    }


def _rotate(path):
    with contextlib.suppress(OSError):
        if path.stat().st_size > LOG_ROTATE_BYTES:
            os.replace(str(path), str(path) + ".1")


# The checks a start with wait_for_coordinator may pass over: the coordinator was probed and did not answer,
# and so the certificate could not be checked. Anything else (no address, a rejected certificate, the solver,
# the settings) does not fix itself by waiting.
WAITABLE_CHECKS = {"coordinator", "certificate"}


def start(wait_s=10.0, wait_for_coordinator=False, notes=None):
    """Check everything, then start the agent detached. Returns the status. AgentError says why not. A
    failed check marked `blocks_start: False` (a configured device not recorded, while others are) does not
    stop the start: its message is appended to `notes` as a warning.

    wait_for_coordinator (`agent start --wait-for-coordinator`, what every autostart entry runs): a
    coordinator that is only not reachable now (the probe ran and failed: Wi-Fi not up yet at login, the
    coordinator off) does not stop the start; the worker starts and keeps trying by itself (worker.Backoff),
    and a line saying so is appended to `notes`. Without it (a start from a terminal) that refuses at once, as
    before. Why: a start at login on mbp-intel (2026-12-26) exited 1 when the coordinator was not reachable
    at that moment, and nothing tried again, so the worker stayed offline until someone started it by hand."""
    st = status()
    if st["running"]:
        raise AgentError(f"the agent is already running (pid {st['pid']}); stop it first or use restart")
    report, reach = _doctor()
    failed = [c for c in report["checks"] if not c["ok"]]
    for c in [c for c in failed if c.get("blocks_start") is False]:
        if notes is not None:
            notes.append(f"warning: {c['title']}: {c['detail']}. Fix: {c['fix']}")
    failed = [c for c in failed if c.get("blocks_start") is not False]
    if wait_for_coordinator and reach == "unreachable" and {c["id"] for c in failed} <= WAITABLE_CHECKS:
        from .worker import RECONNECT_CAP_S, RECONNECT_FIRST_S

        coord = next(c for c in failed if c["id"] == "coordinator")
        if notes is not None:
            notes.append(
                f"the coordinator is not reachable yet ({coord['detail']}): starting the agent anyway; it "
                f"keeps trying, with pauses growing from {RECONNECT_FIRST_S:g} s to {RECONNECT_CAP_S:g} s, "
                f"one log line per try. If it never connects: {coord['fix']}"
            )
        failed = []
    if wait_for_coordinator:
        # name first what waiting cannot fix: that is why this start refuses (a stable sort keeps the order)
        failed.sort(key=lambda c: c["id"] in WAITABLE_CHECKS)
    if failed:
        first = failed[0]
        more = f" (and {len(failed) - 1} more: run `agent doctor`)" if len(failed) > 1 else ""
        raise AgentError(f"cannot start: {first['title']}: {first['detail']}. Fix: {first['fix']}{more}")
    cfg = load()
    with contextlib.suppress(OSError):  # a stale pid file of a dead agent
        pid_file().unlink()
    with contextlib.suppress(OSError):
        status_file().unlink()
    with contextlib.suppress(OSError):
        stop_file().unlink()
    log = log_path(cfg)
    log.parent.mkdir(parents=True, exist_ok=True)
    _rotate(log)
    token = secrets.token_hex(16)
    argv = [
        worker_python(cfg),
        "-u",
        str(TOOL),
        "worker",
        "--from-agent",
    ]  # -u: the log shows lines as they happen
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    with open(log, "ab") as out:
        proc = subprocess.Popen(
            argv,
            cwd=str(config.home()),
            env={**os.environ, TOKEN_ENV: token},
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            close_fds=True,
            **kwargs,
        )
    _spawned[proc.pid] = proc
    info = {"pid": proc.pid, "token": token, "started": time.time()}
    _write_json(pid_file(), info)
    end = time.time() + wait_s
    while time.time() < end:
        state = _read_json(status_file())
        if _matches(info, state):  # it is alive and has said so; whether it is connected yet is in the status
            if state.get("pid") != proc.pid:  # launched through a launcher: remember the worker's own pid
                _write_json(pid_file(), {**info, "worker_pid": state.get("pid")})
            return status()
        if proc.poll() is not None:
            break
        time.sleep(0.1)
    if proc.poll() is not None:
        tail = "\n".join(_tail(log, 5))
        with contextlib.suppress(OSError):
            pid_file().unlink()
        raise AgentError(
            f"the agent stopped right after starting (exit {proc.returncode}). Last log lines:\n{tail}"
        )
    return status()


def _solver_is_ours(pid, starts, work):
    """(verdict, why) for listed solver `pid`: "ours" when it is still the process the worker started
    (its start time is the one the worker recorded in `solver_starts`, procs.start_time; or, in a status file
    from a worker before 2026-12-29 that recorded none, its command line names the work folder, as every
    solver and task command the worker starts has a path in it); "other" when it is proven another process
    (another start time, or a readable command line without the work folder); "unknown" when the check could
    not run (the start time or the command line could not be read). Only "ours" is signalled (the 2026-12-28
    resource audit, 4.1: only liveness was checked); the others are named to the person."""
    recorded = (starts or {}).get(str(pid))
    if recorded:
        now = procs.start_time(pid)
        if now is None:
            return "unknown", "its start time could not be read (ps or PowerShell failed)"
        if now != recorded:
            return "other", f"it started at {now}, not at {recorded} as the worker recorded: another process"
        return "ours", ""
    line = cmdline(pid)
    if not line:
        return "unknown", "the worker recorded no start time and its command line could not be read"
    if not (work and str(work) in line):
        return (
            "other",
            f"the worker recorded no start time and its command line does not name the work folder {work}",
        )
    return "ours", ""


def _kill_pids(pids, force):
    for pid in pids:
        if not pid_alive(pid):
            continue
        if sys.platform == "win32":
            _run(["taskkill", "/PID", str(pid), "/T"] + (["/F"] if force else []))
        else:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(pid, signal.SIGKILL if force else signal.SIGTERM)  # a session leader: its group


def _stop_listed_solvers(state):
    """Stop the solvers our own worker's status file (`state`, None when the file is not its: stop()) lists
    that are still that worker's (_solver_is_ours); returns the ones left alone, [{"pid", "why"}], which
    `agent stop` names to the person. The list in the status file is cleared, as before 2026-12-29 (the worker
    writes a fresh one when it starts)."""
    starts = (state or {}).get("solver_starts")
    work = work_dir()
    left, ours = [], []
    for p in list((state or {}).get("solver_pids") or []):
        if not pid_alive(p):
            continue
        verdict, why = _solver_is_ours(p, starts, work)
        if verdict == "ours":
            ours.append(p)
        else:
            left.append({"pid": p, "why": why})
    _kill_pids(ours, force=True)
    for p in ours:
        for _ in range(20):
            if not pid_alive(p):
                break
            time.sleep(0.1)
    if state:
        _write_json(
            status_file(),
            {**state, "connected": False, "job": None, "solver_pids": [], "solver_starts": {}},
        )
    return left


def _stop_result(was_running, agent_gone, forced, left):
    """stop()'s answer: `stopped` says whether the agent is gone (as before 2026-12-29: the window, the GUI
    controller and a systemd ExecStop read it, and the exit status, as the stop's success); "solvers_left",
    the listed solvers it did not signal, with why, only when there are some (`agent stop --json` keeps its
    fixed shape otherwise, docs/farm.md)."""
    out = {"was_running": was_running, "stopped": agent_gone, "forced": forced}
    if left:
        out["solvers_left"] = left
    return out


def stop(timeout=90.0):
    """End the agent and its solver. Returns {"was_running", "stopped", "forced"}, plus "solvers_left":
    [{"pid", "why"}] when it left listed solvers alone (_stop_listed_solvers). The worker first asks a
    running solver to write a checkpoint and leave (up to about 75 s); an idle agent leaves at once. With no
    agent of its own running it touches nothing: the status file may be a worker's started by hand, whose live
    solvers are not this command's to stop (the review of 2c48975)."""
    info = _read_json(pid_file()) or {}
    state = _read_json(status_file())
    if not _is_ours(info, state):
        with contextlib.suppress(OSError):
            pid_file().unlink()
        return _stop_result(False, True, False, [])
    launched, worker = _pids(info, state)
    procs = list(dict.fromkeys((worker, launched)))  # one pid, or the worker and the launcher that started it
    forced = False
    if sys.platform == "win32":
        # a plain `taskkill /T` cannot end a console-less process, so ask through a file the worker watches
        with contextlib.suppress(OSError):
            stop_file().write_text("stop\n")
    else:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            # the worker itself: a launcher that does not exec would not pass the signal on, and would leave
            # the worker running when it died
            os.kill(worker, signal.SIGTERM)  # the worker ends its solver and exits
    end = time.time() + timeout
    while time.time() < end and any(pid_alive(p) for p in procs):
        time.sleep(0.1)
    if any(pid_alive(p) for p in procs):
        forced = True
        # the launched process leads the group (POSIX: start_new_session) and its tree (Windows): the worker
        # too
        _kill_pids([launched], force=True)
        _kill_pids([worker], force=True)
        time.sleep(0.3)
    # a solver left behind by a killed worker, if it is still that process; only from the status file of the
    # worker this agent started (its token): a worker started by hand writes the same file, and the agent can
    # be found alive by its command line while the hand-run one wrote last (the review of 8a9ea75)
    left = _stop_listed_solvers(state if _matches(info, state) else None)
    with contextlib.suppress(OSError):
        pid_file().unlink()
    with contextlib.suppress(OSError):
        stop_file().unlink()
    return _stop_result(True, not any(pid_alive(p) for p in procs), forced, left)


def _tail(path, n):
    try:
        lines = Path(path).read_text(errors="replace").splitlines()
    except OSError:
        return []
    return lines[-n:] if n > 0 else lines


def logs(n=50, follow=False, out=None, poll=0.5, iterations=None):
    """Print the last n lines; with follow, keep printing new ones until interrupted."""
    out = out or sys.stdout
    path = log_path()
    for line in _tail(path, n):
        print(line, file=out)
    if not follow:
        return
    try:
        pos = path.stat().st_size
    except OSError:
        pos = 0
    count = 0
    with contextlib.suppress(KeyboardInterrupt):
        while iterations is None or count < iterations:
            time.sleep(poll)
            count += 1
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size < pos:
                pos = 0  # rotated
            if size > pos:
                with open(path, "rb") as f:
                    f.seek(pos)
                    print(f.read().decode("utf-8", "replace"), end="", file=out)
                    pos = f.tell()
                out.flush()


# ---- doctor ------------------------------------------------------------------------------------------------


def _check(cid, ok, detail, fix=""):
    return {"id": cid, "title": CHECK_TITLES[cid], "ok": bool(ok), "detail": detail, "fix": "" if ok else fix}


def _cert_days_left(pem):
    """Days until the certificate expires, or None if it cannot be read (no openssl on this machine)."""
    exe = shutil.which("openssl")
    if not exe:
        return None
    try:
        r = subprocess.run(
            [exe, "x509", "-noout", "-enddate"], input=pem, capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.SubprocessError):
        return None
    text = r.stdout.strip()
    if r.returncode != 0 or not text.startswith("notAfter="):
        return None
    try:
        return (ssl.cert_time_to_seconds(text.split("=", 1)[1]) - time.time()) / 86400.0
    except ValueError:
        return None


async def _probe(host, port, bundle, timeout=5.0):
    """("ok"|"unreachable"|"rejected", detail, errno): can we connect, and does the coordinator take our
    certificate? errno is the failed connection's (netdiag.errno_of; None for a timeout or when the connect
    worked): the doctor's fix depends on it (macOS Local Network permission, netdiag)."""
    try:
        ctx = pki.client_context(bundle)
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port, ssl=ctx), timeout)
    except ssl.SSLError as e:
        return (
            "rejected",
            "rejected: the TLS handshake failed (this machine's certificate authority does not match the "
            f"coordinator's, or our certificate was refused): {e}",
            None,
        )
    except (OSError, asyncio.TimeoutError) as e:
        detail = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
        return "unreachable", detail, netdiag.errno_of(e)
    try:
        ident = pki.peer_identity(writer.get_extra_info("ssl_object"))
        if ident is None or ident[0] != "coordinator":
            return "rejected", "rejected: the server is not a coordinator of this farm", None
        # TLS 1.3 reports a rejected client certificate when we first read: wait briefly for an alert
        with contextlib.suppress(asyncio.TimeoutError):
            data = await asyncio.wait_for(reader.read(1), 0.5)
            if data == b"":
                return "rejected", "rejected: the coordinator closed the connection after the handshake", None
        return "ok", f"connected to the coordinator as {ident[0]}:{ident[1]}", None
    except ssl.SSLError as e:
        return "rejected", f"rejected: the coordinator refused our certificate: {e}", None
    except ConnectionError as e:
        return "rejected", f"rejected: the coordinator dropped the connection: {e}", None
    finally:
        writer.close()


def _build_check(solver):
    """The solver must identify its build (`--build-info`). The agent has no git checkout, so it cannot judge
    whether it is current: `scripts/solver_rev_check.py --agent` and `submit` do (they have the repo)."""
    code, out = _solver_check(solver, "--build-info")
    rev, dirty = solver_rev.parse_build_info(out) if code == 0 else (None, None)
    if rev is None:
        return _check(
            "build",
            False,
            "the solver has no build info (older than the build-info flag): rebuild it",
            "rebuild emfdtd from the current sources and point `agent configure --solver` at it",
        )
    text = f"rev={rev} dirty={int(dirty)}"
    if dirty:
        text += " (warning: built with uncommitted edits; farm results cannot be traced to a commit)"
    return _check("build", True, text, "")


def _solver_check(solver, flag):
    """Run `solver FLAG` (never a Vulkan call): (exit code, output)."""
    return _run([solver, flag], timeout=30)


# What the agent asks a configured Python: its version, whether its ssl has TLS 1.3 (the farm has no fallback)
PYTHON_PROBE = (
    "import json, ssl, sys; print(json.dumps({'version': list(sys.version_info[:3]), "
    "'tls13': bool(ssl.HAS_TLSv1_3), 'openssl': ssl.OPENSSL_VERSION, 'executable': sys.executable}))"
)


def worker_python(cfg):
    """The Python the worker runs on: agent.json's `python`, else the one running this command."""
    return (cfg or {}).get("python") or sys.executable


def _python_check(py):
    """The doctor's check of the configured Python (passes, naming this Python, when none is configured)."""
    if not py:
        return _check("python", True, f"not set: the worker runs on {sys.executable}")
    fix = (
        "point python at a Python 3.9 or newer whose ssl has TLS 1.3 (agent configure --python PATH), "
        'or go back to this one with --python ""'
    )
    if not Path(py).is_file():
        return _check("python", False, f"{py} does not exist", fix)
    code, out = _run([py, "-c", PYTHON_PROBE], timeout=60)
    try:
        info = json.loads(out.strip().splitlines()[-1])
        version = tuple(int(v) for v in info["version"])
    except (ValueError, KeyError, IndexError, TypeError):
        return _check("python", False, f"{py} did not answer (exit {code}): {out.strip()[-200:]}", fix)
    name = f"{py} (Python {'.'.join(map(str, version))}, {info.get('openssl', '?')})"
    if version < (3, 9):
        return _check("python", False, f"{name} is older than 3.9", fix)
    if not info.get("tls13"):
        return _check("python", False, f"{name} has no TLS 1.3", fix)
    return _check("python", True, name)


def doctor():
    """Every check, in the shape `agent doctor --json` prints: {"ok": bool, "checks": [...]}."""
    return _doctor()[0]


def _doctor():
    """(the doctor's report, how the coordinator probe went: "ok", "unreachable", "rejected", or None when it
    could not run). start() tells a coordinator that is only not reachable yet from every other failure by
    it."""
    checks = []
    tls = pki.tls13_available()
    checks.append(
        _check(
            "tls13",
            tls,
            ssl.OPENSSL_VERSION if tls else f"{ssl.OPENSSL_VERSION} has no TLS 1.3",
            "use a Python built with OpenSSL 1.1.1 or newer (the farm has no fallback)",
        )
    )
    checks.append(_python_check((load() or {}).get("python")))
    role = config.enabled("worker")
    checks.append(_check("role", role, "on" if role else "off", "run: emfdtd_farm.py enable worker"))
    bundle = None
    try:
        bundle = pki.load_identity("worker")
        days = _cert_days_left(bundle["cert"])
        if days is not None and days < 0:
            checks.append(
                _check("identity", False, "the worker certificate has expired", "enrol this machine again")
            )
        else:
            note = "" if days is None else f", {days:.0f} days left"
            checks.append(_check("identity", True, f"identity/worker.json present{note}", ""))
    except pki.PkiError:
        checks.append(
            _check("identity", False, "no worker identity", "run: emfdtd_farm.py enroll ... (or setup)")
        )
    addr = _coordinator_address()
    reach, detail = None, ""
    if not addr:
        checks.append(
            _check("coordinator", False, "no coordinator address is stored", "run: emfdtd_farm.py enroll ...")
        )
    elif not (tls and bundle):
        checks.append(
            _check(
                "coordinator",
                False,
                f"{addr}: not checked (needs TLS 1.3 and an identity)",
                "fix the checks above",
            )
        )
    else:
        host, _, port = addr.rpartition(":")
        reach, detail, err = asyncio.run(_probe(host, int(port), bundle))
        pythons = [worker_python(load()), sys.executable]  # the worker's, then the one running this check
        checks.append(
            _check(
                "coordinator",
                reach != "unreachable",
                f"{addr}: {'reachable' if reach != 'unreachable' else detail}",
                netdiag.unreachable_fix(err, pythons),
            )
        )
    if reach is None or reach == "unreachable":
        checks.append(
            _check(
                "certificate",
                False,
                "not checked: the coordinator is not reachable",
                "fix the coordinator check first",
            )
        )
    else:
        checks.append(
            _check(
                "certificate",
                reach == "ok",
                detail,
                "enrol this machine again (the certificate may be revoked or expired)",
            )
        )
    saved = load()
    cfg, cfg_error = None, ""
    if saved is None:
        cfg_error = "no saved configuration"
    else:
        try:
            cfg = validate(saved)
        except AgentError as e:
            cfg_error = str(e)
    fix_cfg = (
        "run: emfdtd_farm.py agent configure --solver PATH --device NAME "
        "(--no-lock | --lock-command CMD | --turn-from-coordinator)"
    )
    if cfg is None:
        for cid in ("solver", "build", "settings", "devices", "workdir"):
            checks.append(_check(cid, False, f"not checked: {cfg_error}", fix_cfg))
        checks.append(_farmdisk_check(config.home()))  # needs no configuration
        checks.append(_check("config", False, cfg_error, fix_cfg))
        checks.append(_check("tinygpu", False, f"not checked: {cfg_error}", fix_cfg))
        return {"ok": False, "checks": checks}, reach
    code, out = _solver_check(cfg["solver"], "--version")
    checks.append(
        _check(
            "solver",
            code == 0,
            out.strip().splitlines()[0]
            if code == 0 and out.strip()
            else f"{cfg['solver']}: {out.strip()[:120] or 'did not run'}",
            "build or install emfdtd for this machine and point `agent configure --solver` at it",
        )
    )
    checks.append(_build_check(cfg["solver"]))
    code, out = _solver_check(cfg["solver"], "--list-settings")
    names = jobs.parse_list_settings(out) if code == 0 else {}
    checks.append(
        _check(
            "settings",
            bool(names),
            f"{len(names)} settings" if names else "the solver printed no settings",
            "the solver must be a build of this project (emfdtd --list-settings)",
        )
    )
    work = work_dir(cfg)
    devs_file = work / "devices.json"
    recorded = _read_json_list(devs_file)
    if recorded is None:
        checks.append(
            _check(
                "devices",
                False,
                f"no recorded devices in {devs_file}",
                "run: emfdtd_farm.py devices --solver PATH --save --device NAME "
                "(once, while you hold the GPU's turn)",
            )
        )
    else:
        from .worker import choose

        picked = choose(recorded, cfg["devices"])
        names = ", ".join(d["name"] for d in picked)
        # every configured entry must match a recorded device: `agent configure --device` alone does not
        # record a new GPU, and the worker offers only recorded ones (seen 2026-12-28: an eGPU added on an
        # Intel Mac stayed unoffered while this check passed on the other device)
        missing = [a for a in cfg["devices"] if not choose(recorded, [a])]
        if not picked:
            detail = f"none of {cfg['devices']} match the recorded devices"
        elif missing:
            detail = f"{names}; configured but not in the recorded devices: {', '.join(missing)}"
        else:
            detail = names
        check = _check(
            "devices",
            bool(picked) and not missing,
            detail,
            "run `devices --solver PATH --save --device NAME ...` with every device, then "
            "`agent restart`; or change the device names in `agent configure`",
        )
        if picked and missing:
            # the doctor fails, but a start still offers the recorded GPUs and says what is missing: refusing
            # would take a working worker (and its autostart at login) off the farm for one unrecorded entry
            check["blocks_start"] = False
        checks.append(check)
    checks.append(_workdir_check(work))
    checks.append(_farmdisk_check(config.home()))
    checks.append(
        _check("config", True, f"turn: {cfg['turn']['mode']}, devices: {', '.join(cfg['devices'])}")
    )
    checks.append(_tinygpu_check(cfg, recorded))
    order = list(CHECK_TITLES)
    checks.sort(key=lambda c: order.index(c["id"]))
    return {"ok": all(c["ok"] for c in checks), "checks": checks}, reach


def _tinygpu_check(cfg, recorded):
    """The eGPU check: passes as not offered when no recorded TinyGPU device is offered (every Linux and
    Windows
    worker); otherwise asks the solver (`--tinygpu-check --json`, which asks the helper's own Python; nothing
    opens the card) in the environment a job's solver gets, so it finds the helper exactly as a job would."""
    from .worker import choose, device_backend

    egpus = [d for d in choose(recorded or [], cfg["devices"]) if device_backend(d) == "tinygpu"]
    if not egpus:
        return _check("tinygpu", True, "no eGPU is offered")
    from .worker import STAND_DOWN_FILE, load_stand_downs

    # an eGPU the worker stood down (it failed to open twice in a row) waits for a person: say so first
    path = work_dir(cfg) / STAND_DOWN_FILE
    downs, problem = load_stand_downs(path)
    unsaved = _unsaved_stand_downs()
    # A record that cannot be read, or a stand-down the worker could not write, keeps the eGPUs out (the
    # worker fails closed: a card guard stop may be in it); neither blocks a start, as below.
    if problem or unsaved:
        check = _check(
            "tinygpu",
            False,
            (
                f"{path} {problem}: the worker keeps every eGPU out"
                if problem
                else "the worker could not record a stand-down on disk (kept in memory only, lost if the "
                f"agent restarts): {'; '.join(f'{u}: {r}' for u, r in unsaved.items())}"
            )[:300],
            "check every eGPU (a card guard stop may be recorded there), then repair or remove the file"
            if problem
            else "free disk space in the work folder: the worker writes the record again at each heartbeat",
        )
        check["blocks_start"] = False
        return check
    down = [d for d in egpus if downs.get(d["uuid"], {}).get("stood_down")]
    # Neither of the two results below blocks `agent start` (2026-12-30): the worker keeps such an eGPU out by
    # itself, and a refused start would also take the Apple GPU and the CPU slot out of the farm, as after an
    # agent restart right after a card guard stop.
    if down:
        d = down[0]
        check = _check(
            "tinygpu",
            False,
            f"{d['name']} ({d['uuid']}) is stood down: {downs[d['uuid']].get('reason', '')}"[:300],
            "do what the reason says (a failed open or a stuck solver: switch its enclosure off and on; "
            "a card guard STOP: switch it OFF and check the power plug; a card lost while a run had it "
            "open: check the enclosure's power and cable), then: emfdtd-farm agent "
            f"configure --enable-device {d['uuid']}",
        )
        check["blocks_start"] = False
        return check
    # an eGPU runs only on a solver with the card guard (exit 77): the worker offers none otherwise
    code, out = _solver_check(cfg["solver"], "--build-info")
    exits = solver_rev.parse_exits(out) if code == 0 else frozenset()
    if solver_rev.EXIT_CARD_GUARD not in exits:
        said = next((ln for ln in out.splitlines() if ln.startswith("exits=")), "no exits line")
        said = said if code == 0 else "no build info"
        detail = f"the solver has no card guard ({said}; no exit 77): the worker offers no eGPU"
        check = _check(
            "tinygpu",
            False,
            detail[:300],
            "pin a solver built with the card guard (docs/tinygpu.md, Card guard): install the current "
            "build and run emfdtd-farm agent configure --solver PATH",
        )
        check["blocks_start"] = False
        return check
    fix = "run scripts/tinygpu/setup.sh on this Mac (docs/tinygpu.md, Setup), then the doctor again"
    try:
        r = subprocess.run(
            [cfg["solver"], "--tinygpu-check", "--json"],
            capture_output=True, text=True, timeout=180, check=False, env=procs.scrubbed_env(),
        )  # fmt: skip
        out = r.stdout
    except (OSError, subprocess.SubprocessError) as e:
        return _check("tinygpu", False, f"the solver could not check the TinyGPU helper: {e}", fix)
    from .worker import _last_document

    doc = _last_document(out) or {}
    report = doc.get("tinygpu") if isinstance(doc.get("tinygpu"), dict) else None
    if report is None:
        why = str(doc.get("error") or out.strip()[-200:] or "no answer")
        return _check("tinygpu", False, f"the solver did not check the TinyGPU helper: {why}", fix)
    rows = [c for c in report.get("checks", []) if isinstance(c, dict)]
    bad = [c for c in rows if not c.get("ok")]
    names = ", ".join(d["name"] for d in egpus)
    if bad or not rows:
        first = bad[0] if bad else {"id": "helper", "detail": "no checks", "fix": fix}
        detail = f"{names}: {first.get('id')}: {first.get('detail')}"
        more = f" (and {len(bad) - 1} more)" if len(bad) > 1 else ""
        return _check("tinygpu", False, (detail + more)[:300], str(first.get("fix") or fix))
    ids = ", ".join(str(c.get("id")) for c in rows if c.get("id") != "config")
    # Rows whose detail stays visible even when every check passes (tinygpu.md), relayed as the helper wrote
    # them (the helper decides them with its own card detection; nothing is decided here): bus_master (a
    # GB20x card whose GSP stays resident: is bus mastering turned off at close?) and an Intel Mac's
    # experimental path.
    # Each relayed row is cut on its own (TINYGPU_RELAYED_MAX) and kept whole otherwise; only the summary in
    # front is shortened to fit, so one warning can never push another out (an Intel Mac with a resident RTX
    # 50 card measured 443 characters, the review of 2026-12-30).
    relayed = [c for rid in ("intel_mac", "bus_master") for c in rows if c.get("id") == rid]
    warn = "".join(f"; {str(c.get('detail'))[:TINYGPU_RELAYED_MAX]}" for c in relayed)
    summary = f"{names}: {ids} pass (python {report.get('python', '?')})"
    room = max(TINYGPU_DETAIL_MAX - len(warn), TINYGPU_SUMMARY_MIN)
    if len(summary) > room:
        summary = summary[: room - 3] + "..."
    return _check("tinygpu", True, summary + warn)


# The eGPU check's passing detail: the length the doctor aims for (its other details are cut at 300 to 400),
# the most one relayed helper row may take (the longest today, bus_master's warning, is about 230), and the
# least the summary in front keeps (the eGPU's name and the start of the row list).
TINYGPU_DETAIL_MAX = 400
TINYGPU_RELAYED_MAX = 300
TINYGPU_SUMMARY_MIN = 60


def _unsaved_stand_downs():
    """{device: reason} of the stand-downs the running worker holds in memory only (its status file's
    stand_down_unsaved: a write of stood_down.json failed); {} when there are none or no status is read."""
    with contextlib.suppress(OSError, ValueError, TypeError, AttributeError):
        data = json.loads(status_file().read_text()).get("stand_down_unsaved")
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items()}
    return {}


def _read_json_list(path):
    try:
        data = json.loads(Path(path).read_text())
        return data if isinstance(data, list) else None
    except (OSError, ValueError):
        return None


def _workdir_check(work):
    try:
        work.mkdir(parents=True, exist_ok=True)
        probe = work / ".write-test"
        probe.write_text("x")
        probe.unlink()
        free = shutil.disk_usage(str(work)).free
    except OSError as e:
        return _check(
            "workdir", False, f"{work}: {e}", "choose a writable folder with `agent configure --work`"
        )
    gib = free / (1 << 30)
    # What one job may write in the work folder at most: the largest input this worker accepts, its results at
    # the default limit and a checkpoint (the doctor's 2 + 2 GiB since 2026-11-26, plus those two), with
    # diskspace.MIN_FREE_BYTES kept free. The worker does not check it per job (that is split out:
    # DISK-GATING-DESIGN.md); the doctor says so before a start instead of the solver refusing a run later.
    lim = policy.DEFAULT_LIMITS
    mb = (load() or {}).get("max_input_mb")  # the worker's own input limit, as it uses it (cli: caps)
    largest = int(mb * policy.MIB) if isinstance(mb, (int, float)) and mb > 0 else lim["max_input_bytes"]
    floor = diskspace.worker_floor(lim["max_result_bytes"], largest)
    return _check(
        "workdir",
        free >= floor,
        f"{work}: {gib:.1f} GiB free ({floor / (1 << 30):.2f} needed: room to work, a job's results and its "
        "checkpoint)",
        "free some disk space or choose another folder with `agent configure --work`",
    )


def _farmdisk_check(folder):
    """Whether the disk of the farm folder (keys, agent.log; on a coordinator the job store; on the boot disk
    by default) has twice MIN_FREE_BYTES free. A warning only: it never blocks a start (`blocks_start`
    False), since nothing a worker runs is written there unless the work folder is inside it, which
    `workdir` checks (the 2026-12-28 resource audit, 3.3)."""
    free = diskspace.free_bytes(folder)
    want = 2 * MIN_FREE_BYTES
    if free is None:
        return _check("farmdisk", True, f"{folder}: free space unknown")
    check = _check(
        "farmdisk",
        free >= want,
        f"{folder}: {diskspace.gib(free)} free ({diskspace.gib(want)} wanted; files are refused below "
        f"{diskspace.gib(MIN_FREE_BYTES)})",
        "free some space on that disk, or move the farm folder (EMFDTD_FARM_HOME) and the work folder "
        "(`agent configure --work`) to a larger one",
    )
    if not check["ok"]:
        check["blocks_start"] = False
    return check


# ---- the command line --------------------------------------------------------------------------------------


def add_parsers(sub):
    """The `agent` and `setup` sub-commands (called by cli._parser)."""
    import argparse

    p = sub.add_parser("agent", help="a worker you can configure, check, start and stop")
    a = p.add_subparsers(dest="agent_cmd", required=True)
    s = a.add_parser(
        "configure",
        help="save this machine's worker settings; with a saved configuration, only the flags given change",
    )
    s.add_argument("--solver")
    s.add_argument(
        "--device",
        action="append",
        default=[],
        help="UUID prefix or part of a GPU's name; repeatable; when given, the whole list is replaced",
    )
    s.add_argument("--lock-command", help="the command that waits for your GPU's turn, as one quoted string")
    s.add_argument("--no-lock", action="store_true")
    s.add_argument("--turn-from-coordinator", action="store_true")
    s.add_argument("--max-minutes", type=float)
    s.add_argument("--max-steps", type=int)
    s.add_argument("--max-input-mb", type=int)
    s.add_argument("--max-tier", choices=jobs.TIERS)
    s.add_argument("--watchdog", type=float)
    s.add_argument("--work")
    s.add_argument("--log")
    # On/off pairs with default None, not store_true: with a saved configuration, "not given" must keep the
    # setting, so "off" needs its own flag (argparse.BooleanOptionalAction would print "(default: None)")
    s.add_argument(
        "--cpu-slot",
        dest="cpu_slot",
        action="store_const",
        const=True,
        default=None,
        help="also offer this machine's CPU as one job slot (CPU jobs)",
    )
    s.add_argument(
        "--no-cpu-slot", dest="cpu_slot", action="store_const", const=False, help="stop offering it"
    )
    s.add_argument(
        "--cpu-lock-command",
        help="with --cpu-slot: this machine's own CPU queue for CPU jobs, as one quoted string ({job} is "
        "replaced by the job id)",
    )
    s.add_argument(
        "--cpu-threads",
        metavar="N|auto",
        help="with the CPU slot: cores each CPU job may use (passed to the solver as --threads); auto (the "
        "default) lets the solver choose: 75 to 80 %% of this machine's processor threads, or fewer if the "
        "CPU queue grants fewer",
    )
    s.add_argument(
        "--task-jobs",
        dest="task_jobs",
        action="store_const",
        const=True,
        default=None,
        help="with the CPU slot: also run task jobs (commands from a submitter's source tree: docs/farm.md, "
        "Task jobs); off unless turned on",
    )
    s.add_argument(
        "--no-task-jobs",
        dest="task_jobs",
        action="store_const",
        const=False,
        help="stop running task jobs (their commands, capabilities, wrapper and environment are dropped)",
    )
    s.add_argument(
        "--task-commands", metavar="LIST", help="the programs a task job may start: cmake,ctest,python3"
    )
    s.add_argument("--task-capabilities", metavar="LIST", help="more this worker offers: msvc,openems")
    s.add_argument(
        "--task-wrapper",
        help="a command put in front of every task job's commands, as one quoted string (e.g. one that "
        "enters an MSVC developer shell and runs what follows it)",
    )
    s.add_argument(
        "--python",
        metavar="PATH",
        help="the Python the worker runs on, e.g. a venv's (task jobs' python3 is this one); "
        '--python "" goes back to the Python that runs agent start',
    )
    s.add_argument(
        "--device-lock",
        action="append",
        default=[],
        metavar="PREFIX=COMMAND",
        help="a turn of its own for the GPU whose uuid starts with PREFIX: its lock command as one quoted "
        f"string, or {NO_LOCK_WORD} for an eGPU (emfdtd takes its own TinyGPU lock); repeatable; when given, "
        "the whole map is replaced",
    )
    s.add_argument("--no-device-locks", action="store_true", help="every GPU takes the worker's turn again")
    s.add_argument(
        "--failed-log-kb",
        type=int,
        metavar="N",
        help="how much of a failed or unusual run's output the worker keeps in its work folder "
        "(failed-runs/JOB.log), in KiB; default 256",
    )
    s.add_argument(
        "--rerecord-kinds",
        metavar="LIST",
        help="the kinds of Vulkan GPU the worker records again by itself when its uuid changed after a "
        "restart: integrated (the default), discrete (only if no two of your cards are alike), or none",
    )
    s.add_argument(
        "--failed-log-keep",
        type=int,
        metavar="N",
        help="how many failed-run files the worker keeps; default 50",
    )
    s.add_argument(
        "--enable-device",
        action="append",
        default=[],
        metavar="UUID",
        help="offer again an eGPU the worker stood down (it failed to open twice in a row, a solver of it "
        "outlived SIGKILL, the card guard stopped a run, or the card was lost while a run had it open: do "
        "what its reason says first, for a card guard STOP switch the enclosure OFF and check the power "
        "plug); done on its own, the saved configuration is not changed; repeatable",
    )
    s.add_argument("--show", action="store_true", help="print the saved configuration")
    s.add_argument("--json-in", action="store_true", help="read the new configuration as JSON on stdin")
    s.add_argument("--json", action="store_true")
    for name in ("start", "restart"):
        s = a.add_parser(name)
        s.add_argument("--json", action="store_true")
        if name == "start":
            s.add_argument(
                "--wait-for-coordinator",
                action="store_true",
                help="start even if the coordinator is not reachable yet; the worker keeps trying "
                "(what autostart runs at login)",
            )
    s = a.add_parser("stop")
    s.add_argument("--timeout", type=float, default=90.0)
    s.add_argument("--json", action="store_true")
    a.add_parser("status").add_argument("--json", action="store_true")
    a.add_parser("doctor").add_argument("--json", action="store_true")
    s = a.add_parser("logs")
    s.add_argument("-n", type=int, default=50)
    s.add_argument("--follow", action="store_true")
    s = a.add_parser("autostart", help="start the agent when you log in (off unless you turn it on)")
    s.add_argument("action", choices=("on", "off", "status"))
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("setup", help="walk a new machine through becoming a worker")
    s.add_argument("--yes", action="store_true", help="do not ask for confirmations")
    s.add_argument("--invitation", help="HOST:PORT of the invitation (from `invite` on the coordinator)")
    s.add_argument("--fingerprint")
    s.add_argument("--code")
    s.add_argument("--coordinator", help="HOST:PORT of the running coordinator")
    s.add_argument("--solver")
    s.add_argument("--device", action="append", default=[])
    s.add_argument("--lock-command")
    s.add_argument("--no-lock", action="store_true")
    s.add_argument("--turn-from-coordinator", action="store_true")
    s.add_argument("--max-minutes", type=float)
    s.add_argument("--max-steps", type=int)
    s.add_argument("--max-input-mb", type=int)
    s.add_argument("--max-tier", choices=jobs.TIERS)
    s.add_argument("--watchdog", type=float)
    s.add_argument("--work")
    s.add_argument("--log")
    s.add_argument("--device-lock", action="append", default=[], metavar="PREFIX=COMMAND")
    s.add_argument("--start", action="store_true", help="start the agent at the end")
    del argparse


def _emit(args, out, data, text):
    if getattr(args, "json", False):
        print(json.dumps(data), file=out)
    else:
        print(text, file=out)


def _doctor_text(report):
    lines = []
    for c in report["checks"]:
        lines.append(f"{'ok  ' if c['ok'] else 'FAIL'} {c['title']}: {c['detail']}")
        if not c["ok"]:
            lines.append(f"       fix: {c['fix']}")
    lines.append("all checks passed" if report["ok"] else "some checks failed")
    return "\n".join(lines)


def run(args, out, stdin, err=None):
    """Run an `agent` or `setup` command. Returns the exit code: 0 success, 1 an expected failure (the message
    goes to stderr, or to stdout as {"error": ...} with --json)."""
    err = err or sys.stderr
    as_json = getattr(args, "json", False)
    try:
        if args.cmd == "setup":
            return _setup(args, out, stdin)
        return _agent(args, out, stdin)
    except AgentError as e:
        if as_json:
            print(json.dumps({"error": str(e)}), file=out)
        else:
            print(f"error: {e}", file=err)
        return 1


def _configure_document(args):
    """The configuration `agent configure FLAGS` asks for: the flags merged onto the saved agent.json (the raw
    file, validated only after the merge, so --solver NEW can repair a gone solver), or, with nothing saved,
    the flags alone. AgentError whose text says when nothing is saved yet (a reader of the docs' one-flag
    examples on a machine never configured would otherwise see only the turn-flag rule)."""
    saved = load()
    if saved is not None:
        return merge_args(saved, args)
    try:
        return config_from_args(args)
    except AgentError as e:
        raise AgentError(
            f"no configuration is saved yet, so this first one needs --solver, --device and a turn mode: {e}"
        ) from None


def _stop_command(args, out):
    """`agent stop`: stop(), its text or JSON, exit 0; AgentError (exit 1) only when the agent outlived its
    kill.
    Listed solvers it left alone are named in the text and in `solvers_left`, but are no failure of the stop:
    the window, the GUI controller and a systemd ExecStop read a nonzero exit as a failed stop."""
    r = stop(args.timeout)
    if r["was_running"] and not r["stopped"]:
        raise AgentError("the agent is still running after being killed: check pid " + str(status()["pid"]))
    _emit(args, out, r, _stop_text(r))
    return 0


def _stop_text(r):
    """What `agent stop` prints for stop()'s result, with a line for each listed solver it left alone (the
    person checks those by hand: the start-time check could not run, or the pid is another process now)."""
    text = (
        "the agent was not running"
        if not r["was_running"]
        else "the agent stopped" + (" (it had to be killed)" if r["forced"] else "")
    )
    for s in r.get("solvers_left", []):
        text += f"\nsolver pid {s['pid']} was not stopped: {s['why']}; check it by hand"
    return text


def _agent(args, out, stdin):
    cmd = args.agent_cmd
    if cmd == "configure":
        if args.show:
            cfg = load()
            if cfg is None:
                raise AgentError("no saved configuration")
            _emit(args, out, cfg, json.dumps(cfg, indent=2))
            return 0
        if args.enable_device:
            return _enable_devices(args, out)
        if args.json_in:
            try:
                new = json.loads(stdin.read())
            except ValueError as e:
                raise AgentError(f"stdin is not JSON: {e}") from None
            with config_lock():
                cfg = save(new)
        else:
            with config_lock():  # read, merge and save in one turn against the worker's own writes
                cfg = save(_configure_document(args))
        _emit(args, out, cfg, "saved " + str(config_file()))
        return 0
    if cmd == "doctor":
        report = doctor()
        _emit(args, out, report, _doctor_text(report))
        return 0 if report["ok"] else 1
    if cmd == "status":
        st = status()
        text = (
            f"running (pid {st['pid']}, up {st['uptime_s']:.0f} s), "
            f"{'connected to ' + str(st['coordinator']) if st['connected'] else 'not connected'}"
            + (f", job {st['job']['id'][:8]}: {st['job']['phase']}" if st["job"] else "")
            if st["running"]
            else "not running"
        )
        _emit(args, out, st, text + (f". Last error: {st['last_error']}" if st["last_error"] else ""))
        return 0
    if cmd == "logs":
        logs(args.n, args.follow, out)
        return 0
    if cmd == "start":
        notes = []
        st = start(wait_for_coordinator=getattr(args, "wait_for_coordinator", False), notes=notes)
        _emit(args, out, st, "\n".join(notes + [f"agent started (pid {st['pid']}); log: {st['log']}"]))
        return 0
    if cmd == "stop":
        return _stop_command(args, out)
    if cmd == "restart":
        stop()
        st = start()
        _emit(args, out, st, f"agent restarted (pid {st['pid']})")
        return 0
    if cmd == "autostart":
        return _autostart(args, out)
    raise AgentError(f"unknown agent command {cmd}")


def _enable_devices(args, out):
    """`agent configure --enable-device UUID`: drops each device's stand-down record from the worker's work
    folder (worker.enable_device); a running worker offers it again at its next heartbeat. Raises AgentError
    for a device that was not stood down (a mistyped uuid must not read as done)."""
    from .worker import StandDownsUnreadable, enable_device

    work = work_dir()
    done, unknown = [], []
    for uuid_ in args.enable_device:
        try:
            (done if enable_device(work, uuid_.lower()) else unknown).append(uuid_.lower())
        except StandDownsUnreadable as e:
            raise AgentError(str(e)) from None
    if unknown:
        raise AgentError(f"not stood down (nothing to re-enable) in {work}: {', '.join(unknown)}")
    _emit(
        args,
        out,
        {"enabled": done, "work": str(work)},
        "re-enabled " + ", ".join(done) + ": the agent offers it again at its next heartbeat",
    )
    return 0


def _autostart(args, out):
    cfg = load()
    if args.action == "status":
        st = autostart.status()
        _emit(
            args,
            out,
            st,
            f"autostart is {'on' if st['enabled'] else 'off'} ({st['mechanism']}: {st['detail']})",
        )
        return 0
    if args.action == "on":
        if cfg is None:
            raise AgentError(
                "configure the agent first (autostart would only start something that cannot run)"
            )
        try:
            detail = autostart.on(sys.executable, TOOL, log_path(cfg))
        except RuntimeError as e:
            raise AgentError(str(e)) from None
    else:
        detail = autostart.off()
    st = autostart.status()
    _emit(args, out, st, detail)
    return 0


# ---- setup -------------------------------------------------------------------------------------------------


def _ask(stdin, out, prompt, yes):
    if yes:
        raise AgentError(f"missing value: {prompt.strip().rstrip(':')} (give it as a flag; --yes never asks)")
    print(prompt, end="", file=out)
    out.flush()
    return stdin.readline().strip()


def _hostport(text):
    host, _, port = (text or "").rpartition(":")
    if not host or not port.isdigit():
        raise AgentError(f"expected HOST:PORT, got {text!r}")
    return host, int(port)


def record_devices(cfg):
    """`devices --save` for this configuration: one Vulkan call (through the lock command if there is one)."""
    from .worker import Worker, choose

    turn = cfg["turn"]

    async def go():
        w = Worker(
            {},
            "",
            0,
            cfg["solver"],
            work_dir(cfg),
            [],
            lock_command=turn["lock_command"],
            no_lock=turn["mode"] in ("none", "coordinator"),
        )
        return w, await w.list_devices()

    w, found = asyncio.run(go())
    chosen = choose(found, cfg["devices"])
    if not chosen:
        raise AgentError(
            "none of the GPUs matches "
            + ", ".join(cfg["devices"])
            + "; the solver sees: "
            + ", ".join(d["name"] for d in found)
        )
    w.work_root.mkdir(parents=True, exist_ok=True)
    w.save_devices(chosen)
    return chosen


def _setup(args, out, stdin):  # noqa: C901  (complexity ratchet: split when next touched)
    def say(text=""):
        print(text, file=out)

    say("1. Python: " + ssl.OPENSSL_VERSION)
    if not pki.tls13_available():
        raise AgentError(
            "this Python has no TLS 1.3; the farm requires it. Use a Python built with OpenSSL 1.1.1+"
        )
    if not config.enabled("worker"):
        say(
            "2. Turning on the worker role. This machine will connect OUT to a coordinator you enrol it with "
            "and run "
            "the solver on its GPU for that coordinator's jobs. It opens no port."
        )
        if not args.yes and _ask(stdin, out, "Type 'enable worker' to confirm: ", False) != "enable worker":
            raise AgentError("not enabled")
        config.set_enabled("worker", True)
    else:
        say("2. The worker role is already on.")
    config.remember_python()
    try:
        pki.load_identity("worker")
        say("3. Already enrolled as a worker.")
    except pki.PkiError:
        inv = args.invitation or _ask(
            stdin, out, "3. Invitation address (HOST:PORT from `invite`): ", args.yes
        )
        fp = args.fingerprint or _ask(stdin, out, "   The coordinator's fingerprint: ", args.yes)
        code = args.code or _ask(stdin, out, "   The one-time code: ", args.yes)
        coord = args.coordinator or _ask(
            stdin, out, "   The coordinator's address (HOST:PORT of `serve`): ", args.yes
        )
        host, port = _hostport(inv)
        chost, cport = _hostport(coord)
        try:
            bundle = asyncio.run(enroll.enroll(host, port, fp, code))
        except enroll.EnrollError as e:
            raise AgentError(f"enrolment failed: {e}") from None
        if bundle.get("role") != "worker":
            raise AgentError(f"that invitation is for a {bundle.get('role')}, not a worker") from None
        pki.save_identity("worker", bundle)
        _write_json(config.home() / "coordinator.json", {"host": chost, "port": cport}, private=False)
        say(f"   enrolled as worker {bundle.get('name', '')}")
    solver = args.solver or _ask(stdin, out, "4. Path of the emfdtd program: ", args.yes)
    devices = args.device or _ask(stdin, out, "   GPU(s) to offer (a name or UUID prefix): ", args.yes).split(
        ","
    )
    args.solver, args.device = solver, [d.strip() for d in devices if d.strip()]
    if not (args.lock_command or args.no_lock or args.turn_from_coordinator):
        if args.yes:
            raise AgentError("give one of --lock-command, --turn-from-coordinator, --no-lock")
        answer = _ask(stdin, out, "   Does anyone else use this GPU? [y/N]: ", False).lower()
        if answer.startswith("y"):
            args.lock_command = _ask(stdin, out, "   The command that waits for the GPU's turn: ", False)
        else:
            args.no_lock = True
    cfg = validate(config_from_args(args))
    say(
        "5. Recording the GPUs. This makes ONE call to the GPU driver (a Vulkan device listing)"
        + (
            "; it goes through your lock command, so it waits for the GPU's turn."
            if cfg["turn"]["mode"] == "lock"
            else "."
            if cfg["turn"]["mode"] == "none"
            else ". The coordinator holds this GPU's turn for jobs: do this only while you hold it yourself."
        )
    )
    if cfg["turn"]["mode"] == "coordinator" and not args.yes:
        holding = _ask(stdin, out, "   Do you hold the GPU's turn right now? [y/N]: ", False)
        if not holding.lower().startswith("y"):
            raise AgentError("get the GPU's turn first, then run setup again")
    chosen = record_devices(cfg)
    say("   recorded: " + ", ".join(f"{d['name']} ({d.get('backend', 'vulkan')})" for d in chosen))
    cfg, added = egpu_turns(cfg, chosen)
    for name in added:
        say(
            f"   {name} is an eGPU (TinyGPU): it takes its own turn, emfdtd's own TinyGPU lock, so its jobs "
            "never "
            'wait for the other GPU\'s lock (docs/farm.md, "An eGPU on a Mac")'
        )
    cfg = validate(cfg)
    save(cfg)
    say("6. Saved " + str(config_file()))
    report = doctor()
    say("7. Checks:\n" + _doctor_text(report))
    if not report["ok"]:
        return 1
    if args.start or (
        not args.yes and _ask(stdin, out, "Start the agent now? [y/N]: ", False).lower().startswith("y")
    ):
        st = start()
        say(f"agent started (pid {st['pid']}); log: {st['log']}")
    else:
        say("Done. Start it with: emfdtd_farm.py agent start")
    return 0
