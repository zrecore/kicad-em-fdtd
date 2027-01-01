"""The `emfdtd-farm` command line. For now: switch roles on and off and show the state; the coordinator,
worker and job commands arrive with the scheduler (docs/PLAN.md, GPU farm). Nothing here starts a process
or opens a port."""

import argparse
import asyncio
import contextlib
import json
import shlex
import signal
import ssl
import sys
import tempfile
from pathlib import Path

from . import (
    agent,
    client,
    config,
    enroll,
    estimate,
    jobs,
    local_worker,
    memguard,
    pki,
    policy,
    preflight,
    solver_rev,
    tasks,
)

CONSEQUENCE = {
    "client": (
        "This machine may send simulation jobs to a farm coordinator you enrol it with. Your board snapshot "
        "is uploaded to that coordinator and its workers; results come back to you."
    ),
    "coordinator": (
        "This machine may act as the farm coordinator: it will be able to create invitations, keep a "
        "private certificate authority in {home}, and (once the scheduler exists) listen on one LAN port "
        "for enrolled devices and send them jobs."
    ),
    "worker": (
        "This machine may act as a farm worker: it will be able to connect OUT to a coordinator you enrol "
        "it with (it never listens) and run the solver on this machine's GPU for jobs that coordinator sends."
    ),
}


def state():
    return {role: config.enabled(role) for role in config.ROLES}


def _hostport(text):
    host, _, port = text.rpartition(":")
    if not host or not port.isdigit():
        raise SystemExit(f"expected HOST:PORT, got {text!r}")
    return host, int(port)


def _connection():
    try:
        c = json.loads((config.home() / "coordinator.json").read_text())
        return c["host"], int(c["port"])
    except (OSError, ValueError, KeyError):
        raise SystemExit(
            "this machine has no coordinator address: enrol it first (emfdtd-farm enroll ...)"
        ) from None


class GatesError(ValueError):
    pass


def read_gates():
    """gates.json in the farm folder: {"worker-name": {"hold": [command...], "release": [command...]}} or
    {"worker-name[:GPU]": {"lock": "name"}} (the farm's own lock). The coordinator then holds that GPU's turn
    for every job it offers there (see docs/farm.md). Raises
    GatesError for a file that is not usable; a missing file means no gates."""
    try:
        gates = json.loads((config.home() / "gates.json").read_text())
    except OSError:
        return {}
    except ValueError:
        raise GatesError("gates.json is not valid JSON") from None
    if not isinstance(gates, dict):
        raise GatesError("gates.json must be an object of worker names")
    for name, gate in gates.items():
        own = isinstance(gate, dict) and isinstance(gate.get("lock"), str) and bool(gate["lock"])
        cmds = (
            isinstance(gate, dict)
            and isinstance(gate.get("hold"), list)
            and isinstance(gate.get("release"), list)
        )
        if own == cmds:  # exactly one of: the farm's own lock, or a hold and a release command
            raise GatesError(
                f"gates.json: {name} needs either a lock name or a hold and a release command list"
            )
    return gates


def _load_gates():
    """At start-up a broken gates.json stops the coordinator with a message (a running coordinator keeps the
    last good gates instead: see Coordinator.gates_loader)."""
    try:
        return read_gates()
    except GatesError as e:
        raise SystemExit(str(e)) from None


def _low_disk_note(folder):
    """A warning line when the disk that holds the farm folder (on the boot disk by default; the job store
    lives in it) has less than twice diskspace.MIN_FREE_BYTES free, else "": received files are refused below
    the floor, so the owner should hear of it before then (the 2026-12-28 resource audit, 3.3)."""
    from . import diskspace

    free = diskspace.free_bytes(folder)
    if free is None or free >= 2 * diskspace.MIN_FREE_BYTES:
        return ""
    return (
        f"warning: the disk of the farm folder {folder} has {diskspace.gib(free)} free; files are refused "
        f"below {diskspace.gib(diskspace.MIN_FREE_BYTES)}: free some space or move the farm folder "
        "(EMFDTD_FARM_HOME)"
    )


def _need(role):
    try:
        config.require_enabled(role)
    except config.FarmDisabled as e:
        raise SystemExit(str(e)) from None


def _parser():
    p = argparse.ArgumentParser(prog="emfdtd-farm", description="GPU job farm (off by default).")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("gui", help="open the agent window (tkinter): status, start/stop, settings, set-up")
    # listed for --help only: main() hands `guard ...` to memguard.main before this parser runs
    sub.add_parser(
        "guard",
        help="run a command under the memory rule (refused at warn or critical, stopped at critical); "
        "`guard jobs --per-job-gib G` prints how many such jobs fit; see `guard --help`",
    )
    for name in ("enable", "disable"):
        s = sub.add_parser(name, help=name + " a role on this machine")
        s.add_argument("role", choices=config.ROLES)
        if name == "enable":
            s.add_argument("--yes", action="store_true", help="confirm without asking")
    st = sub.add_parser("status", help="show which roles are on")
    st.add_argument("--json", action="store_true")

    s = sub.add_parser(
        "init", help="coordinator: create the farm's certificate authority and server identity"
    )
    s.add_argument("--host", action="append", required=True, help="a name or IP address workers will use")
    s = sub.add_parser("invite", help="coordinator: let one new device join (prints a code and fingerprint)")
    s.add_argument("name")
    s.add_argument("--role", choices=("worker", "client"), default="worker")
    s.add_argument("--listen", required=True, help="LAN address to listen on while the invitation is open")
    s.add_argument("--port", type=int, default=0)
    s.add_argument("--minutes", type=int, default=10)
    s = sub.add_parser("serve", help="coordinator: run the farm")
    s.add_argument("--listen", required=True, help="the one LAN address to listen on")
    s.add_argument("--port", type=int, default=7420)
    s.add_argument(
        "--checkpoint-every", type=float, default=300.0, metavar="SECONDS",
        help="how often workers that can checkpoint write one (default 300)",
    )  # fmt: skip
    s.add_argument(
        "--hold-minutes", type=float, default=60.0,
        help="how long a job whose worker went away waits for it (and its checkpoint) before starting "
        "again from step 0 on any worker (default 60; 0 = never wait)",
    )  # fmt: skip
    s.add_argument(
        "--quick-minutes", type=float, default=15.0,
        help="a job expected to need at most this long on the fastest device it may use is a quick check "
        "and goes ahead of its owner's longer jobs (default 15; 0 = none)",
    )  # fmt: skip
    s.add_argument(
        "--long-wait-minutes", type=float, default=120.0,
        help="a longer job that has waited this long keeps its place ahead of later quick checks "
        "(default 120)",
    )  # fmt: skip
    s.add_argument(
        "--max-slowdown", type=float, default=4.0,
        help="a job without an estimate waits for a busy device rather than take an idle one more than this "
        "many times slower (default 4; 0: the fastest idle device, the old rule)",
    )  # fmt: skip
    s.add_argument(
        "--assume-host-gib", type=float, default=2.0,
        help="the host memory a solve sent without an estimate is counted as needing when it is placed "
        "(default 2; 0: not counted, the rule before 2026-12-29)",
    )  # fmt: skip
    s.add_argument(
        "--max-store-gib", type=float, default=20.0,
        help="the most the job store (inputs and results in the farm folder) may hold: a submission whose "
        "input would pass it is refused (default 20; 0: no cap)",
    )  # fmt: skip
    sub.add_parser("members", help="coordinator: list enrolled devices").add_argument(
        "--json", action="store_true"
    )
    s = sub.add_parser("revoke", help="coordinator: remove a device for good")
    s.add_argument("role", choices=("worker", "client"))
    s.add_argument("name")

    s = sub.add_parser("enroll", help="this device: join a farm with the code from `invite`")
    s.add_argument("enrolment", help="HOST:PORT of the invitation")
    s.add_argument("--fingerprint", required=True, help="the coordinator's fingerprint from its screen")
    s.add_argument("--code", required=True)
    s.add_argument("--coordinator", required=True, help="HOST:PORT of the running coordinator (serve)")
    s = sub.add_parser("devices", help="worker: list this machine's GPUs as the solver sees them")
    s.add_argument("--solver", required=True)
    s.add_argument("--lock-command", nargs="+", default=[], help="wraps the Vulkan call (your GPU turn)")
    s.add_argument("--no-lock", action="store_true", help="nobody else uses this GPU (you hold the turn now)")
    s.add_argument(
        "--save",
        action="store_true",
        help="record the devices a worker on this machine offers when it connects (needed once, in every "
        "turn mode: a worker makes no Vulkan call to connect)",
    )
    s.add_argument("--device", action="append", default=[], help="with --save: the GPUs to record")
    s.add_argument("--work", help="with --save: the worker's job folder (default: inside the farm folder)")
    s = sub.add_parser("worker", help="worker: offer GPUs and run jobs (connects out; never listens)")
    s.add_argument("--solver", help="the emfdtd binary")
    s.add_argument(
        "--from-agent",
        action="store_true",
        help="take every setting from `agent configure` (this is how `agent start` runs the worker)",
    )
    s.add_argument(
        "--device", action="append", default=[], help="UUID prefix or part of the name; repeatable"
    )
    s.add_argument(
        "--lock-command",
        nargs="+",
        default=[],
        help="a command that wraps every GPU use, e.g. a script that waits for your GPU turn (put in front "
        "of the solver: COMMAND SOLVER ARGS...)",
    )
    s.add_argument(
        "--no-lock", action="store_true", help="nobody else uses this GPU: run without a lock command"
    )
    s.add_argument(
        "--turn-from-coordinator",
        action="store_true",
        help="the coordinator holds this GPU's turn for each job (gates.json) and says so in the offer",
    )
    s.add_argument(
        "--device-lock",
        action="append",
        default=[],
        metavar="PREFIX=COMMAND",
        help="a turn of its own for the GPU whose uuid starts with PREFIX (none: an eGPU, emfdtd takes its "
        "own "
        "TinyGPU lock); repeatable",
    )
    s.add_argument(
        "--max-minutes",
        type=float,
        help="this worker's own ceiling per job (a coordinator may only lower it)",
    )
    s.add_argument(
        "--watchdog",
        type=float,
        default=20.0,
        help="seconds of silence from the coordinator after which the solver is killed (default 20)",
    )
    s.add_argument("--max-steps", type=int, help="this worker's own ceiling on max_steps")
    s.add_argument("--max-input-mb", type=int, help="this worker's own ceiling on the snapshot size")
    s.add_argument("--max-tier", choices=jobs.TIERS, help="highest settings tier this worker accepts")
    s.add_argument("--work", help="folder for job files (default: inside the farm folder)")
    s.add_argument(
        "--cpu-slot",
        action="store_true",
        help="also offer this machine's CPU as one job slot, for jobs submitted with --cpu (docs/farm.md)",
    )
    s.add_argument(
        "--cpu-lock-command",
        nargs="+",
        default=[],
        help="with --cpu-slot: a command that waits for this machine's CPU queue and runs what follows it "
        "({job} is replaced by the job id); the wait does not count against a job's ceiling",
    )
    s.add_argument(
        "--cpu-threads",
        type=int,
        default=None,
        help="with --cpu-slot: cores each CPU job may use (the solver's --threads; default: the solver's "
        "auto)",
    )
    s.add_argument(
        "--task-jobs",
        action="store_true",
        help="with --cpu-slot: also run task jobs (commands from a submitter's source tree; docs/farm.md, "
        "Task jobs); off unless given",
    )
    s.add_argument(
        "--task-commands",
        default="",
        metavar="LIST",
        help="with --task-jobs: the programs a task job may start, comma-separated bare names (cmake,ctest,"
        "python3)",
    )
    s.add_argument(
        "--task-capabilities",
        default="",
        metavar="LIST",
        help="with --task-jobs: more to offer (msvc,openems)",
    )
    s.add_argument(
        "--task-wrapper",
        nargs="+",
        default=[],
        help="with --task-jobs: a command put in front of a task job's commands (e.g. one that enters MSVC's "
        "developer shell and runs what follows it)",
    )

    s = sub.add_parser(
        "task",
        help="client: run commands in a copy of this checkout (HEAD, your edits and new files) on a worker's "
        "CPU slot and bring back their log and outputs (needs the 'task' grant; docs/farm.md, Task jobs)",
    )
    s.add_argument("--device", metavar="WORKER", help="send the job only to this worker")
    s.add_argument(
        "--needs",
        default="",
        metavar="LIST",
        help="what the worker must have, comma-separated (msvc,os:windows)",
    )
    s.add_argument(
        "--output",
        action="append",
        default=[],
        metavar="PATH",
        help="a file, folder or glob (relative to the checkout's top) to bring back; repeatable",
    )
    s.add_argument(
        "--build",
        metavar="NAME",
        help="run in this build's tree on the worker, whose build/ folder is kept between jobs of the same "
        "name (incremental builds)",
    )
    s.add_argument(
        "--build-dir", metavar="DIR", help="with --build: the top-level folder kept instead of build/"
    )
    s.add_argument(
        "--step",
        action="append",
        default=[],
        metavar="'PROGRAM ARGS'",
        help="one command, split into words like a POSIX shell would (never run by one); repeatable: run in "
        "order, stopping at the first that fails; the command after -- runs last",
    )
    s.add_argument("--source", default=".", help="a folder inside the checkout to send (default: here)")
    s.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="PATH",
        help="never send this path (a trailing / means a folder; globs allowed), on top of the defaults",
    )
    s.add_argument("--max-file-mb", type=float, default=tasks.MAX_FILE_BYTES / (1 << 20))
    s.add_argument("--label", default="")
    s.add_argument(
        "--list-files", action="store_true", help="print the files that would be sent, and send nothing"
    )
    s.add_argument("--json", action="store_true")
    s.add_argument(
        "--wait", metavar="DEST", help="wait for the job and save its log, record and outputs in DEST"
    )

    s = sub.add_parser("submit", help="client: send a snapshot to the farm")
    s.add_argument("snapshot")
    s.add_argument("--profile")
    s.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")
    s.add_argument("--sweep", metavar="KEY=a,b,c", help="one job per value, all on one kind of device")
    s.add_argument("--refine", action="append", default=[], nargs=5, type=float, metavar="MM")
    s.add_argument(
        "--fixed-lines",
        action="append",
        default=[],
        metavar="FILE",
        help="the solver's --fixed-lines file (an experiment option): its numbers go in the job and the "
        "worker "
        "writes them to a file of its own (the solver takes one box)",
    )
    s.add_argument("--part", action="append", default=[], metavar="REF=TREATMENT")
    s.add_argument("--body", action="append", default=[], metavar="REF=TREATMENT")
    s.add_argument("--nets")
    s.add_argument("--ground-nets")
    s.add_argument("--label", default="")
    s.add_argument(
        "--device",
        metavar="WORKER[:GPU]",
        help="send the job only to this worker (and a GPU whose name contains GPU), for example mac-m1",
    )
    s.add_argument(
        "--allow-old-solver",
        action="store_true",
        help="send the job even to a pinned device whose solver is not the build of this checkout "
        "(or does not report its build)",
    )
    s.add_argument(
        "--no-estimate",
        action="store_true",
        help="do not ask the local solver for a dry run (the estimate keeps a long job off a worker "
        "whose time ceiling it would outrun)",
    )
    s.add_argument(
        "--strict",
        action="store_true",
        help="refuse the job when the local dry run finds the model is not the board (a break, a bridge, "
        "a short, "
        "a part that covers no cell; not the antenna warning) or was made with a solver that is not the "
        "current clean build",
    )
    s.add_argument(
        "--far-field",
        metavar="MODE[:GHZ,...]",
        help="where the far field is recorded, as the solver's --far-field: shorthand for the settings "
        "far_field_mode and far_field_ghz (channels, list, even, resonance, record); needs --keep-fields",
    )
    s.add_argument(
        "--keep-fields",
        action="store_true",
        help="also bring back the field data (3D view, slice, current, power, far field) so "
        "`emfdtd --open-run` can show the job; tens to hundreds of MB, refused if it would not fit the "
        "result limit; off unless you ask",
    )
    s.add_argument(
        "--cpu",
        action="store_true",
        help="run the job on a worker's CPU slot (the solver's --cpu), never on a GPU",
    )
    s.add_argument(
        "--dry-run",
        action="store_true",
        help="a CPU dry run instead of a solve (implies --cpu): the result is the solver's dry_run.json and "
        "its notes (run.log)",
    )
    s.add_argument(
        "--mesh-edges",
        action="store_true",
        help="with --dry-run: also bring back the model's conductor edges (mesh.edges; the worker chooses "
        "where it writes them)",
    )
    s.add_argument("--json", action="store_true", help='print {"jobs": [ids]} instead of one id per line')
    s.add_argument("--wait", metavar="DEST", help="wait for the jobs and save their results in DEST")
    sub.add_parser("queue", help="client: my jobs and the farm's devices").add_argument(
        "--json", action="store_true"
    )
    s = sub.add_parser("resume", help="client: continue a paused job from its checkpoint")
    s.add_argument("job")
    s.add_argument(
        "--max-minutes",
        type=float,
        help="stop this run after this long (at most what the worker allows); it pauses again if needed",
    )
    s.add_argument("--json", action="store_true")
    s = sub.add_parser(
        "restart", help="client: drop a paused job's checkpoint and start it again from step 0"
    )
    s.add_argument("job")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser(
        "lock",
        help="wait for a farm lock (cpu:MACHINE or gpu:MACHINE[:GPU]) and run a command inside the turn",
    )
    s.add_argument("name", help="lock name, e.g. cpu:mac-m1 or gpu:win-egpu:radeon")
    s.add_argument("--max-minutes", type=float, default=60, help="the turn ends after this long (default 60)")
    s.add_argument("--label", default="", help="who is waiting, shown in `queue` (default: the command)")
    s.add_argument(
        "--hold", action="store_true", help="no command: print HOLDING, keep the turn until stdin closes"
    )
    s = sub.add_parser("cancel", help="client: cancel one of my jobs")
    s.add_argument("job")
    s = sub.add_parser("results", help="client: download a finished job's results")
    s.add_argument("job")
    s.add_argument("--dest", required=True)
    agent.add_parsers(sub)
    local_worker.add_parsers(sub)
    return p


def _num(text):
    try:
        return float(text) if any(c in text for c in ".eE") else int(text)
    except ValueError:
        return text


def _spec(args):
    spec = {"sets": {}, "geoms": {}, "parts": {}, "bodies": {}, "refine": [list(r) for r in args.refine]}
    if args.profile:
        spec["profile"] = args.profile
    for item in args.set:
        k, _, v = item.partition("=")
        spec["sets"][k] = _num(v)
    for item in args.part:
        k, _, v = item.partition("=")
        spec["parts"][k] = v
    for item in args.body:
        k, _, v = item.partition("=")
        spec["bodies"][k] = v
    if args.nets:
        spec["nets"] = args.nets.split(",")
    if args.ground_nets:
        spec["ground_nets"] = args.ground_nets.split(",")
    if getattr(args, "device", None):
        spec["pin"] = args.device
    # MODE[:GHZ,...], split as the solver splits it (apps/emfdtd/main.cpp)
    if getattr(args, "far_field", None):
        mode, colon, ghz = args.far_field.partition(":")
        spec["sets"]["far_field_mode"] = mode
        if colon:
            spec["sets"]["far_field_ghz"] = ghz
    if getattr(args, "keep_fields", False):
        spec["keep_fields"] = True
    # CPU fields only when asked: a GPU job's record stays exactly what it was (an older worker refuses them)
    if getattr(args, "cpu", False) or getattr(args, "dry_run", False):
        spec["cpu"] = True
    if getattr(args, "dry_run", False):
        spec["dry_run"] = True
    if getattr(args, "mesh_edges", False):
        spec["mesh_edges"] = True
    for path in getattr(args, "fixed_lines", None) or []:  # the numbers travel, never the local path
        spec.setdefault("fixed_lines", []).append(_read_fixed_lines(path))
    return spec


def _read_fixed_lines(path):
    """One --fixed-lines file (the solver's JSON: box_mm plus x_m/x_mm and y_m/y_mm) as a dict of its
    numbers, for the job record; SystemExit with the reason if it cannot be read or is not a JSON object
    (jobs.validate checks the numbers)."""
    try:
        with open(path, encoding="utf-8") as f:
            box = json.load(f)
    except (OSError, ValueError) as e:
        raise SystemExit(f"--fixed-lines {path}: {e}") from e
    if not isinstance(box, dict):
        raise SystemExit(f"--fixed-lines {path}: not a JSON object")
    return box


def _local_build_problem(solver):
    """Why the solver that made the dry run is not the current clean build, or "" (a dirty build always
    counts;
    a stale one only where this checkout can tell)."""
    rev, dirty = solver_rev.solver_build(solver)
    if rev is None:
        return f"{solver} has no build info"
    if dirty:
        return f"{solver} was built with uncommitted edits (rev {rev})"
    repo = solver_rev.default_repo()
    latest = solver_rev.latest_solver_commit(repo) if repo else None
    if latest is None:
        return ""
    judged = solver_rev.assess(rev, dirty, latest, repo=str(repo), where=str(solver))
    return "" if judged.ok else judged.reason


def _show_dry_run(doc, solver, args):
    """Prints the dry run's notes on stderr, the --strict findings marked, and says when the dry run came
    from a
    solver that is not the current clean build. Returns (notes, strict notes, refused under --strict)."""
    notes = [n for n in doc.get("notes") or [] if isinstance(n, str)]
    found = preflight.strict_findings(notes)
    marked = {n for _, n in found}
    if notes:
        print(
            f"the local dry run's notes on this job ({len(notes)}; {len(found)} that --strict refuses, "
            "marked !):",
            file=sys.stderr,
        )
        for n in notes:
            print(("  ! " if n in marked else "  - ") + n, file=sys.stderr)
    problem = _local_build_problem(solver) if solver else ""
    if problem:
        print(f"warning: the dry run's solver is not the current clean build: {problem}", file=sys.stderr)
    refused = args.strict and bool(found or problem)
    if refused:
        whys = sorted({what for what, _ in found}) + (["not the current clean build"] if problem else [])
        print("error: not sent (--strict): " + "; ".join(whys), file=sys.stderr)
    return notes, [n for _, n in found], refused


def _solver_gate(bundle, host, port, args):
    """Before a submit: compare the online devices with the last solver change of this checkout. Returns
    (exit code, solver_revs): a job pinned to a device whose solver is not current is refused (unless
    --allow-old-solver), and so is an unpinned job when no online device is current; otherwise solver_revs
    is the list of revisions the scheduler may use for the job (None: send no hint). Skipped silently where
    there is no checkout, no git or no status."""
    repo = solver_rev.default_repo()
    latest = solver_rev.latest_solver_commit(repo) if repo else None
    if latest is None:
        return 0, None
    try:
        st = _run(client.status(bundle, host, port))
        devices = st["devices"]
    except (client.ClientError, OSError, KeyError):
        return 0, None  # the submit itself reports a farm that cannot be reached
    stale = solver_rev.coordinator_warning(st)
    if stale:
        print(stale, file=sys.stderr)
    pin = getattr(args, "device", None)
    allow = args.allow_old_solver
    cpu = bool(getattr(args, "cpu", False) or getattr(args, "dry_run", False))
    devices = [d for d in devices if jobs.is_cpu_device(d.get("uuid")) == cpu]  # only the job's own backend
    refusals, warnings, accepted = solver_rev.judge_devices(
        devices, pin, latest, repo=str(repo), allow_old=allow
    )
    for text in warnings + solver_rev.judge_agents(
        devices, solver_rev.latest_agent_commit(repo), repo=str(repo)
    ):
        print(text, file=sys.stderr)
    if refusals and allow:
        for text in refusals:
            print(f"warning: {text} (sent anyway: --allow-old-solver)", file=sys.stderr)
        return 0, None
    for text in refusals:
        print(f"error: {text}; or send it anyway with --allow-old-solver", file=sys.stderr)
    if refusals:
        return 1, None
    return 0, (None if allow else accepted or None)


def _cpu_flags_problem(args):
    """Why the CPU flags of a submit do not go together, or "" (a dry run is its own check and keeps no
    field data; the edges file belongs to a dry run)."""
    if args.mesh_edges and not args.dry_run:
        return "--mesh-edges is for a --dry-run job"
    if args.dry_run and args.keep_fields:
        return "a --dry-run job has no field data to keep"
    if args.dry_run and args.strict:
        return "--strict checks the local dry run; a --dry-run job is one: leave out --strict"
    return ""


def _far_field_problem(args):
    """Why submit's --far-field cannot be sent as given, or "": the solver's own rule (a far field is field
    data, so a headless run needs --keep-fields; a dry run records nothing) and one answer per setting."""
    if not getattr(args, "far_field", None):
        return ""
    if any(item.partition("=")[0] in ("far_field_mode", "far_field_ghz") for item in args.set):
        return (
            "--far-field and --set far_field_mode/far_field_ghz both say where the far field goes: give one"
        )
    if not args.keep_fields and not args.dry_run:
        return "--far-field needs --keep-fields (a far field is field data, as the solver says)"
    return ""


def _run(coro):
    try:
        return asyncio.run(coro)
    except client.ClientError as e:
        raise SystemExit(f"error: {e}") from None


def _split_command(argv):
    """(arguments, command): for `lock` and `task`, everything after the first -- is the command, options and
    all (argparse's REMAINDER would swallow them: docs/lessons.md, 6)."""
    if argv[:1] in (["lock"], ["task"]) and "--" in argv:
        cut = argv.index("--")
        return argv[:cut], argv[cut + 1 :]
    return argv, []


def _parse_args(argv):
    """The parsed command line; `lock` and `task` get the words after -- as `command`."""
    argv, command = _split_command(argv)
    args = _parser().parse_args(argv)
    if args.cmd in ("lock", "task"):
        args.command = command
    return args


def main(argv=None, stdin=None, out=None):
    """The farm tool's entry: `guard ...` goes to the memory guard (its own arguments, `--` and all, and no
    farm state), everything else to the farm commands. Returns the exit status."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["guard"]:
        return memguard.main(argv[1:])
    return _main(argv, stdin, out)


def _main(argv, stdin=None, out=None):
    """The farm commands (everything but `guard`); returns the exit status."""
    out = out or sys.stdout
    stdin = stdin or sys.stdin
    args = _parse_args(argv)
    if args.cmd == "gui":  # the window runs this tool as child processes; it needs no TLS itself
        from .gui import main as gui_main

        return gui_main()

    def say(text=""):
        print(text, file=out, flush=True)

    if args.cmd == "status":
        s = state()
        if args.json:
            say(json.dumps({"home": str(config.home()), "enabled": s}))
        else:
            say(f"farm state folder: {config.home()}")
            for role in config.ROLES:
                say(f"  {role:<12} {'on' if s[role] else 'off'}")
        return 0
    if args.cmd == "disable":
        config.set_enabled(args.role, False)
        say(f"farm {args.role} is off")
        return 0
    if args.cmd == "enable":
        say(CONSEQUENCE[args.role].format(home=config.home()))
        if not pki.tls13_available():
            say(
                "cannot enable: this Python has no TLS 1.3 ("
                + ssl.OPENSSL_VERSION
                + "); the farm requires it. "
                "Use a Python built with OpenSSL 1.1.1 or newer."
            )
            return 1
        if not args.yes:
            print(f"Type 'enable {args.role}' to confirm: ", end="", file=out)
            out.flush()
            if stdin.readline().strip() != "enable " + args.role:
                say("not enabled")
                return 1
        config.set_enabled(args.role, True)
        config.remember_python()
        say(f"farm {args.role} is on")
        return 0
    if args.cmd in ("agent", "setup"):  # they report a missing TLS 1.3 themselves, as a failed check
        return agent.run(args, out, stdin)
    if args.cmd == "local-worker":
        return local_worker.run(args, out, stdin)
    try:
        pki.min_tls()  # every other command talks TLS: stop early if this Python cannot do 1.3
    except pki.PkiError as e:
        raise SystemExit(f"error: {e}") from None
    try:
        return _farm_command(args, say)
    except pki.PkiError as e:  # a missing identity, no TLS 1.3, no openssl: one plain line, not a traceback
        raise SystemExit(f"error: {e}") from None


def _args_from_agent(args):
    """The `worker` arguments as `agent configure` saved them."""
    import types

    cfg = agent.load()
    if cfg is None:
        raise SystemExit("no agent configuration: run `emfdtd_farm.py agent configure ...` first")
    try:
        cfg = agent.validate(cfg)
    except agent.AgentError as e:
        raise SystemExit(f"the agent configuration is not valid: {e}") from None
    turn = cfg["turn"]
    ns = types.SimpleNamespace(**vars(args))
    ns.solver, ns.device = cfg["solver"], cfg["devices"]
    ns.lock_command = turn["lock_command"] if turn["mode"] == "lock" else []
    ns.no_lock = turn["mode"] == "none"
    ns.turn_from_coordinator = turn["mode"] == "coordinator"
    ns.max_minutes, ns.max_steps = cfg["max_minutes"], cfg["max_steps"]
    ns.max_input_mb, ns.max_tier = cfg["max_input_mb"], cfg["max_tier"]
    ns.watchdog, ns.work = cfg["watchdog"], cfg["work"]
    ns.cpu_slot = bool(cfg.get("cpu_slot"))
    ns.cpu_lock_command = list(cfg.get("cpu_lock_command") or [])
    ns.cpu_threads = cfg.get("cpu_threads")  # absent: the solver's own auto
    ns.task_jobs = bool(cfg.get("task_jobs"))  # task jobs: docs/farm.md, "Task jobs" (absent: off)
    ns.task_commands = ",".join(cfg.get("task_commands") or [])
    ns.task_capabilities = ",".join(cfg.get("task_capabilities") or [])
    ns.task_wrapper = list(cfg.get("task_wrapper") or [])
    ns.task_env = dict(cfg.get("task_env") or {})
    ns.device_locks = dict(cfg.get("device_locks") or {})  # docs/farm.md, "An eGPU on a Mac"
    # docs/farm.md, "A failed run's whole output" (absent: the worker's defaults)
    ns.failed_log_kb, ns.failed_log_keep = cfg.get("failed_log_kb"), cfg.get("failed_log_keep")
    ns.rerecord_kinds = cfg.get(
        "rerecord_kinds"
    )  # docs/farm.md, "A Vulkan GPU whose uuid changed" (absent: default)
    return ns


def _failed_log_args(args):
    """The Worker arguments for a failed run's kept output from the agent settings failed_log_kb (KiB) and
    failed_log_keep; {} for each one not set (the worker's defaults, FAILED_LOG_BYTES and FAILED_LOG_KEEP)."""
    out = {}
    if getattr(args, "failed_log_kb", None):
        out["failed_log_bytes"] = int(args.failed_log_kb) * 1024
    if getattr(args, "failed_log_keep", None):
        out["failed_log_keep"] = int(args.failed_log_keep)
    return out


def _rerecord_args(args):
    """The Worker's rerecord_kinds from the agent setting of that name ({} when it is not set: the
    default)."""
    kinds = getattr(args, "rerecord_kinds", None)
    return {} if kinds is None else {"rerecord_kinds": kinds}


def _names(text):
    """A comma-separated list as a list of words (blanks dropped)."""
    return [x.strip() for x in (text or "").split(",") if x.strip()]


def _agent_solver():
    """The solver path agent.json names now (validated as `agent configure` does); raises if unreadable."""
    cfg = agent.load()
    if cfg is None:
        raise RuntimeError("no agent configuration")
    return agent.validate(cfg)["solver"]


def _task_steps(args):
    """The task job's commands: each --step split into words as a POSIX shell would (never run by one), then
    the command after --. SystemExit when there is none or a --step cannot be split."""
    steps = []
    for text in args.step:
        try:
            words = shlex.split(text)
        except ValueError as e:
            raise SystemExit(f"error: --step {text!r}: {e}") from None
        if words:
            steps.append(words)
    if args.command:
        steps.append(list(args.command))
    if not steps:
        raise SystemExit("error: give the command after --, or --step 'PROGRAM ARGS'")
    return steps


def _task_spec(args, steps, info):
    """The task job's record from the command line and the packed source's hashes (validated here, so a bad
    output path or command is refused before anything is sent)."""
    task = {
        "steps": steps, "outputs": list(args.output), "needs": _names(args.needs),
        "base": info["base"], "tree": info["tree"], "patch_sha256": info["patch_sha256"],
    }  # fmt: skip
    if args.build_dir and not args.build:
        raise SystemExit("error: --build-dir needs --build")
    if args.build:
        task["build"] = args.build
        if args.build_dir:
            task["build_dir"] = args.build_dir
    spec = {"task": task, "cpu": True}
    if args.device:
        spec["pin"] = args.device
    try:
        jobs.validate_task(spec)
    except jobs.JobError as e:
        raise SystemExit(f"error: {e}") from None
    return spec


def _pack_task_source(args, dest):
    """(checkout, info) after writing the source archive to `dest` (tasks.pack_source), or SystemExit with
    what is wrong (a file over the size limit, no commit, not a checkout). The source summary goes to
    stderr: what is sent, its hashes, and what the exclude list kept out."""
    try:
        repo = tasks.find_repo(args.source)
        info = tasks.pack_source(
            repo, dest, tasks.excludes(args.exclude), int(args.max_file_mb * (1 << 20)),
            policy.DEFAULT_LIMITS["max_input_bytes"],
        )  # fmt: skip
    except tasks.SourceError as e:
        raise SystemExit(f"error: {e}") from None
    clean = info["patch_sha256"] == tasks.EMPTY_SHA256
    print(
        f"source: {repo} at {info['base'][:12]} + patch {info['patch_sha256'][:12]}"
        f"{' (no local changes)' if clean else ''}: {info['files']} files, "
        f"{info['bytes'] / (1 << 20):.1f} MB ({Path(dest).stat().st_size / (1 << 20):.1f} MB compressed)",
        file=sys.stderr,
    )
    if info["excluded"]:
        print("not sent (excluded): " + ", ".join(info["excluded"]), file=sys.stderr)
    return repo, info


def _task(args, say, bundle, host, port):
    """`task`: pack the checkout, send the job, and with --wait bring its results back. The exit code is the
    commands' own exit status under --wait (1 for a job that failed or was cancelled), else 0."""
    steps = _task_steps(args)
    config.ensure_home()  # the archive is private until it is sent: it is made in the farm folder (mode 0700)
    with tempfile.TemporaryDirectory(prefix="task-", dir=str(config.home())) as tmp:
        archive = Path(tmp) / jobs.TASK_INPUT
        _, info = _pack_task_source(args, archive)
        spec = _task_spec(args, steps, info)
        label = (args.label or "task: " + " ".join(steps[-1]))[:80]
        job = _run(client.submit(bundle, host, port, spec, str(archive), label, input_name=jobs.TASK_INPUT))
    if args.json:
        say(json.dumps({"jobs": [job], **{k: info[k] for k in ("base", "tree", "patch_sha256")}}))
    else:
        say(job)
    if not args.wait:
        return 0
    return _wait_task(bundle, host, port, job, Path(args.wait) / job, say)


def _wait_task(bundle, host, port, job, dest, say):
    """Wait for a task job, fetch its results into `dest` and print one line about it. Returns the commands'
    exit status (1 when it is not a small non-negative number, or the job failed or was cancelled)."""
    import time

    while True:
        info = next((j for j in _run(client.status(bundle, host, port))["jobs"] if j["job"] == job), None)
        if info is None:
            say(f"{job} is no longer known to the coordinator")
            return 1
        if info["state"] in ("done", "failed", "cancelled"):
            break
        time.sleep(2)
    if info["state"] != "done":
        say(f"{job} {info['state']} {info['reason']}")
        return 1
    _run(client.fetch(bundle, host, port, job, str(dest)))
    try:
        record = json.loads((dest / "task.json").read_text())
    except (OSError, ValueError):
        record = {}
    say(f"{job} done: {tasks.summary_text(record)}; results in {dest}")
    code = record.get("exit_status")
    return code if isinstance(code, int) and not isinstance(code, bool) and 0 <= code <= 255 else 1


def _task_list_files(args, say):
    """`task --list-files`: pack the source exactly as a submit would and print the files it holds; nothing
    is sent and no farm is needed."""
    with tempfile.TemporaryDirectory(prefix="task-list-") as tmp:
        _, info = _pack_task_source(args, Path(tmp) / jobs.TASK_INPUT)
    for path in info["paths"]:
        say(path)
    return 0


def _farm_command(args, say):  # noqa: C901  (complexity ratchet: split when next touched)
    cmd = args.cmd
    if cmd == "task" and args.list_files:  # local only: what would be sent
        return _task_list_files(args, say)
    if cmd in ("init", "invite", "serve", "members", "revoke"):
        _need("coordinator")
    elif cmd == "enroll":
        if not (config.enabled("worker") or config.enabled("client")):
            raise SystemExit("turn on the worker or client role first: emfdtd-farm enable worker|client")
    elif cmd in ("devices", "worker"):
        _need("worker")
    elif cmd == "lock":
        if not (config.enabled("worker") or config.enabled("client")):
            raise SystemExit("turn on the worker or client role first: emfdtd-farm enable worker|client")
    else:
        _need("client")

    if cmd == "init":
        if not pki.ca_exists():
            pki.init_ca()
        bundle = pki.issue("coordinator", "main", hosts=args.host)
        pki.save_identity("coordinator", bundle)
        say("farm certificate authority ready.")
        fp = pki.show_fingerprint(pki.fingerprint(bundle["cert"]))
        say("coordinator fingerprint (give it to every device you enrol): " + fp)
        return 0
    if cmd == "members":
        policy_devices = policy.load()["devices"]
        rows = [
            {
                "key": key,
                "fingerprint": info["fingerprint"],
                "may": policy_devices.get(key, {}).get("may", []),
                "revoked": info["fingerprint"] in pki.revoked(),
            }
            for key, info in sorted(pki.members().items())
        ]
        if args.json:
            say(json.dumps({"members": rows}))
            return 0
        for row in rows:
            granted = ",".join(row["may"]) or "(removed)"
            say(f"{row['key']:<28} {row['fingerprint'][:16]}...  may: {granted}")
        return 0
    if cmd == "revoke":
        key = f"{args.role}:{args.name}"
        member = pki.members().get(key)
        if not member:
            raise SystemExit(f"{key} is not an enrolled device")
        pki.revoke(member["fingerprint"], f"{key} revoked by the user")
        policy.remove_device(args.role, args.name)
        say(f"{key} revoked: its certificate no longer works and its grants are gone")
        return 0
    if cmd == "invite":
        bundle = pki.load_identity("coordinator")
        code = enroll.create_invite(args.name, args.role, args.minutes)
        say(f"invitation for {args.role} {args.name!r}, valid {args.minutes} minutes, one use.")
        say(f"  code:        {code}")
        say(f"  fingerprint: {pki.show_fingerprint(pki.fingerprint(bundle['cert']))}")

        async def go():
            server = await enroll.serve(args.listen, args.port, bundle)
            say(f"  listening on {args.listen}:{server.sockets[0].getsockname()[1]} until it is used")
            while enroll.invite_active():
                await asyncio.sleep(0.5)
            server.close()
            await server.wait_closed()

        asyncio.run(go())
        say("invitation closed" + (": the device joined" if args.name in "".join(pki.members()) else ""))
        return 0
    if cmd == "serve":
        from .coordinator import Coordinator

        bundle = pki.load_identity("coordinator")

        async def go():
            c = Coordinator(
                bundle, args.listen, args.port, gates=_load_gates(), gates_loader=read_gates,
                checkpoint_every_s=args.checkpoint_every, hold_s=args.hold_minutes * 60,
                quick_minutes=args.quick_minutes, long_wait_minutes=args.long_wait_minutes,
                max_slowdown=args.max_slowdown, assume_host_gib=args.assume_host_gib,
                max_store_bytes=int(args.max_store_gib * (1 << 30)),
            )  # fmt: skip
            await c.start()
            say(f"farm coordinator listening on {args.listen}:{c.port} (Ctrl-C or SIGTERM to stop)")
            low = _low_disk_note(config.home())
            if low:
                say(low)
            stop = asyncio.Event()
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGINT, signal.SIGTERM):
                with contextlib.suppress(NotImplementedError, ValueError):  # not on Windows loops
                    loop.add_signal_handler(sig, stop.set)
            await stop.wait()
            say("stopping: giving back any GPU turn")
            await c.stop()  # releases held turns and closes the listeners

        with contextlib.suppress(KeyboardInterrupt):
            asyncio.run(go())
        return 0
    if cmd == "enroll":
        host, port = _hostport(args.enrolment)
        chost, cport = _hostport(args.coordinator)
        try:
            bundle = asyncio.run(enroll.enroll(host, port, args.fingerprint, args.code))
        except enroll.EnrollError as e:
            raise SystemExit(f"enrolment failed: {e}") from None
        role = bundle.get("role", "worker")
        pki.save_identity(role, bundle)
        (config.home() / "coordinator.json").write_text(json.dumps({"host": chost, "port": cport}))
        nxt = "worker --solver PATH --device NAME" if role == "worker" else "queue"
        say(f"enrolled as {role} {bundle.get('name', '')}. Next: emfdtd-farm {nxt}")
        return 0
    if cmd == "devices":
        from .worker import Worker

        async def go():
            w = Worker(
                {},
                "",
                0,
                args.solver,
                Path(args.work) if args.work else config.home() / "work",
                [],
                lock_command=args.lock_command,
                no_lock=args.no_lock,
            )
            return w, await w.list_devices()

        worker, found = asyncio.run(go())
        if args.save:
            from .worker import choose

            if not args.device:
                raise SystemExit("--save needs --device (the GPUs to record)")
            chosen = choose(found, args.device)
            worker.work_root.mkdir(parents=True, exist_ok=True)
            worker.save_devices(chosen)
            say(f"recorded {len(chosen)} device(s) in {worker._devices_file()}")
        for d in found:
            gib = d["memory_bytes"] / (1 << 30)
            how = "tinygpu" if d.get("backend") == "tinygpu" else f"vulkan {d['vulkan'][0]}.{d['vulkan'][1]}"
            note = "" if d["usable"] else "  (not usable)"
            say(f"{d['uuid']}  {d['name']}  {gib:.1f} GiB  {how}  {d['driver']}{note}")
        return 0
    if cmd == "worker":
        from .worker import Worker

        if args.from_agent:
            args = _args_from_agent(args)
        if not args.solver:
            raise SystemExit("give --solver (the emfdtd binary), or --from-agent")
        if not args.device:
            raise SystemExit(
                "choose the GPUs to offer with --device (see `emfdtd-farm devices --solver ...`)"
            )
        if sum([bool(args.lock_command), args.no_lock, args.turn_from_coordinator]) != 1:
            raise SystemExit(
                "give exactly one of: --lock-command (a command that waits for this GPU's turn and runs what "
                "follows it), --turn-from-coordinator (the coordinator holds the turn per job), or, only if "
                "nobody else uses this GPU, --no-lock"
            )
        caps = {}
        for key, value in (
            ("max_minutes", args.max_minutes),
            ("max_steps", args.max_steps),
            ("max_input_bytes", args.max_input_mb * policy.MIB if args.max_input_mb else None),
            ("max_tier", args.max_tier),
        ):
            if value is not None:
                caps[key] = value
        host, port = _connection()
        try:
            locks = getattr(args, "device_locks", None) or agent.parse_device_locks(args.device_lock)
        except agent.AgentError as e:
            raise SystemExit(f"error: {e}") from None
        if args.cpu_lock_command and not args.cpu_slot:
            raise SystemExit("--cpu-lock-command is for a worker with --cpu-slot")
        try:
            w = Worker(
                pki.load_identity("worker"), host, port, args.solver,
                Path(args.work) if args.work else config.home() / "work", args.device, args.lock_command,
                caps=caps, no_lock=args.no_lock, turn_from_coordinator=args.turn_from_coordinator,
                watchdog_s=args.watchdog, status_file=agent.status_file(),
                solver_source=_agent_solver if args.from_agent else None,
                cpu_slot=args.cpu_slot, cpu_lock_command=args.cpu_lock_command,
                cpu_threads=getattr(args, "cpu_threads", None),
                task_jobs=args.task_jobs, task_commands=_names(args.task_commands),
                task_capabilities=_names(args.task_capabilities), task_wrapper=args.task_wrapper,
                task_env=getattr(args, "task_env", None), device_locks=locks,
                **_failed_log_args(args),
                **_rerecord_args(args),
                # a GPU recorded again under a new uuid is written into agent.json too (docs/farm.md)
                config_update=agent.update_saved if args.from_agent else None,
            )  # fmt: skip
        except ValueError as e:
            raise SystemExit(f"error: {e}") from None
        if args.from_agent:  # its stdout is agent.log (agent start): rotated by size while it runs
            w.log_file = agent.log_path()
        try:
            w.recorded_devices()  # fail now, with the way to fix it, not as a traceback after connecting
        except RuntimeError as e:
            raise SystemExit(str(e)) from None
        say(f"worker connecting out to {host}:{port} (Ctrl-C or SIGTERM to stop)")

        async def run_worker():
            task = asyncio.ensure_future(w.run_forever())
            loop = asyncio.get_running_loop()

            stopping = []

            async def graceful():
                await w.graceful_stop()  # a solver that can checkpoint writes one and leaves: the job pauses
                task.cancel()

            def stop_now():
                if stopping:  # a second signal: no more waiting
                    w.stop()
                    task.cancel()
                    return
                stopping.append(True)
                asyncio.ensure_future(graceful())

            for sig in (signal.SIGINT, signal.SIGTERM):
                with contextlib.suppress(NotImplementedError, ValueError):  # not on Windows loops
                    loop.add_signal_handler(sig, stop_now)

            async def watch_stop_file():
                while not task.done():
                    if agent.stop_file().exists():
                        stop_now()
                        return
                    await asyncio.sleep(0.5)

            watcher = asyncio.ensure_future(watch_stop_file()) if args.from_agent else None
            with contextlib.suppress(asyncio.CancelledError):
                await task
            if watcher:
                watcher.cancel()
            # each run's cleanup reaps its solver and judges its end (a lost eGPU) before the loop closes:
            # asyncio.run would cancel it, and a card left open is otherwise only found at the next start
            await w.wait_cleanups()

        asyncio.run(run_worker())
        w.stop()
        return 0

    # client commands
    host, port = _connection()
    try:
        bundle = pki.load_identity("client")
    except pki.PkiError:
        if cmd != "lock":
            raise
        bundle = pki.load_identity("worker")  # a worker-only machine may queue for its own CPU too
    if cmd == "queue":
        st = _run(client.status(bundle, host, port))
        stale = solver_rev.coordinator_warning(st)
        if stale:
            print(stale, file=sys.stderr)
        if args.json:
            say(json.dumps(st))
            return 0
        say("devices:")
        for d in st["devices"]:
            build = solver_rev.label(d.get("solver_rev"), d.get("solver_dirty"))
            tasks_note = ("  task jobs: " + ", ".join(d.get("capabilities") or [])) if d.get("task") else ""
            how = {"vulkan": "Vulkan", "tinygpu": "TinyGPU"}.get(d.get("backend") or "", "")
            say(  # a CPU slot's name says so: "CPU (10 cores)"
                f"  {d['worker']:<14} {d['name']:<28} {how:<8} {d['state']:<8}"
                f" {d['mcells_per_s']:.0f} Mcells/s"
                f"  {build}  {solver_rev.agent_label(d.get('agent_rev'), d.get('agent_dirty'))}{tasks_note}"
            )
            if d.get("stood_down"):  # kept out until a person re-enables it: say why and how
                say(f"    STOOD DOWN: {d['stood_down']}")
        for lk in st.get("locks", []):
            waiting = f", {len(lk['waiting'])} waiting" if lk["waiting"] else ""
            say(f"  lock {lk['lock']}: held by {lk['holder'] or 'nobody'} for {lk['held_s']:.0f} s{waiting}")
        say("your jobs:")
        for j in st["jobs"]:
            pct = f"{j['percent']:>3}%" if j.get("percent") is not None else "    "
            note = (
                j["reason"]
                if j["state"] in ("paused", "failed", "cancelled")
                else (j["progress"] or j["reason"])
            )
            say(f"  {j['job']}  {j['state']:<10} {pct} {j['label']}  {note}")
        return 0
    if cmd == "lock":
        command = args.command
        if bool(command) == bool(args.hold):
            raise SystemExit("give a command after --, or --hold")
        try:
            label = args.label or (command[0] if command else "hold")
            # the memory guard (memguard.py; docs/farm.md "Memory pressure"): refused at warn or critical
            # before the turn is asked for (a turn is never held waiting for memory), stopped at critical
            # inside it
            why = memguard.short_reason(memguard.Readings(), 0.0) if command else ""
            if why:
                print(f"error: not asking for {args.name}: {why}", file=sys.stderr)
                return memguard.EXIT_REFUSED
            guarded = memguard.guarded_argv(command, label, stop_only=True) if command else None
            return _run(
                client.lock(bundle, host, port, args.name, label, args.max_minutes, guarded, say)
            )  # fmt: skip
        except client.ClientError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
    if cmd == "cancel":
        _run(client.cancel(bundle, host, port, args.job))
        say("cancel requested")
        return 0
    if cmd in ("resume", "restart"):
        try:
            if cmd == "resume":
                _run(client.resume(bundle, host, port, args.job, args.max_minutes))
            else:
                _run(client.restart(bundle, host, port, args.job))
        except client.ClientError as e:
            if args.json:
                say(json.dumps({"ok": False, "error": str(e)}))
            else:
                print(f"error: {e}", file=sys.stderr)
            return 1
        say(
            json.dumps({"ok": True, "job": args.job})
            if args.json
            else (
                "resume requested: it continues on the worker that holds its checkpoint"
                if cmd == "resume"
                else "restart requested: it starts again from step 0"
            )
        )
        return 0
    if cmd == "results":
        got = _run(client.fetch(bundle, host, port, args.job, args.dest))
        for _, path in sorted(got.items()):
            say(path)
        return 0
    if cmd == "task":
        return _task(args, say, bundle, host, port)
    # submit
    why = _cpu_flags_problem(args) or _far_field_problem(args)
    if why:
        print(f"error: {why}", file=sys.stderr)
        return 1
    if args.dry_run:
        args.no_estimate = True  # the job is the dry run: no local one, no estimate, no fingerprint
    refused, revs = _solver_gate(bundle, host, port, args)
    if refused:
        return 1
    spec = _spec(args)
    if revs:
        spec["solver_revs"] = revs
    specs, group = [spec], None
    if args.sweep:
        key, _, values = args.sweep.partition("=")
        specs = jobs.expand_sweep(spec, key, [_num(v) for v in values.split(",")])
        group = "sweep-" + Path(args.snapshot).stem[:20]
    if args.strict and args.no_estimate:
        print("error: --strict needs the local dry run: leave out --no-estimate", file=sys.stderr)
        return 1
    notes, strict = [], []
    if not args.no_estimate:
        try:
            solver = estimate.default_solver()
            doc, why = estimate.dry_run(solver, args.snapshot, specs[0])
        except RuntimeError as e:
            solver, doc, why = None, None, str(e)
        if doc is None and args.strict:
            print(f"error: not sent (--strict): the local dry run could not be made: {why}", file=sys.stderr)
            return 1
        est, why = estimate.estimate_from(doc) if doc is not None else (None, why)
        if est:  # the first point stands for a sweep: its points differ little in size
            for sp in specs:
                sp["estimate"] = est
        else:
            print(f"no time estimate for the job ({why}); it is placed without one", file=sys.stderr)
            if spec.get("keep_fields"):
                print("the size of the field data was not checked against the result limit", file=sys.stderr)
        if doc is not None:
            notes, strict, refused = _show_dry_run(doc, solver, args)
            why = estimate.cannot_end(doc, specs[0])
            if why and not refused:  # docs/lessons.md 36: refused whatever --strict says
                print("error: not sent: " + why, file=sys.stderr)
                refused = True
            if refused:
                if args.json:
                    say(json.dumps({"jobs": [], "notes": notes, "strict": strict, "refused": True}))
                return 1
            fp = preflight.fingerprint(doc)
            if fp and len(specs) == 1 and not args.allow_old_solver:  # a sweep point has its own grid
                specs[0]["fingerprint"] = fp
    ids = []
    for sp in specs:
        ids.append(_run(client.submit(bundle, host, port, sp, args.snapshot, args.label, group)))
        if not args.json:
            say(ids[-1])
    if args.json:
        say(json.dumps({"jobs": ids, "notes": notes, "strict": strict}))
    if args.wait:
        import time

        pending = set(ids)
        while pending:
            st = _run(client.status(bundle, host, port))
            for j in st["jobs"]:
                if j["job"] in pending and j["state"] in ("done", "failed", "cancelled"):
                    pending.discard(j["job"])
                    if j["state"] == "done":
                        _run(client.fetch(bundle, host, port, j["job"], str(Path(args.wait) / j["job"])))
                    say(f"{j['job']} {j['state']} {j['reason']}")
            if pending:
                time.sleep(2)
    return 0
