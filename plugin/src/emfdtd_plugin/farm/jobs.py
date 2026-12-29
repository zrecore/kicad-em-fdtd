"""A job is data, never a command line. The worker builds the solver's argv itself from a validated record:
a fixed binary, allow-listed settings, nothing that reaches outside the job directory."""

import json
import math
import re
from pathlib import Path

from . import preflight

TIERS = ("essential", "common", "advanced", "expert")
# Settings a submitted job may not set, whatever their tier: the worker's machine decides them, not the job.
DENIED_SETTINGS = {
    "backend",  # the worker sets the backend itself (--gpu, or --cpu on a CPU slot)
    "host_memory_check",  # a run above this machine's RAM is refused: not for a job to undo (audit 2.1)
    "disk_space_check",  # likewise a run its disk cannot hold (audit 3.2): the worker's disk, not the job's
    "disk_free_margin_mb",  # the free space the worker keeps on its disk
    "cpu_threads",  # the worker's owner sets it (agent configure --cpu-threads), within its CPU queue's grant
}
SAFE_WORD = re.compile(r"^[A-Za-z0-9_.+:-]{1,64}$")
# A text setting that is a list of numbers (far_field_ghz): digits, points and commas, nothing else.
# It has a pattern of its own because SAFE_WORD has no comma, and adding one there would let a comma
# into every setting of a job.
NUMBER_LIST = re.compile(r"^[0-9][0-9.,]{0,255}$")
LIST_SETTINGS = {"far_field_ghz"}
PROFILE = re.compile(r"^[a-z0-9_]{1,32}(:[a-z0-9_]{1,32})?$")
REF = re.compile(r"^[A-Za-z0-9_.]{1,32}$")
GEOM_KEY = re.compile(r"^[A-Za-z0-9_.+/-]{1,64}\.[xy]$")
PART_TREATMENT = re.compile(r"^[a-z0-9.,]{1,40}$")
BODY_TREATMENT = re.compile(r"^(ignore|metal|dielectric:[0-9.]+(:[0-9.]+)?)$")
DEVICE = re.compile(r"^[0-9a-fA-F]{4,32}$|^[0-9]{1,3}$")
# The device id of a worker's CPU slot (docs/farm.md, "CPU jobs"). A Vulkan uuid is hex: never this.
CPU_DEVICE = "cpu"
# Job fields of a CPU job, recorded only when true: a GPU job carries none of them, so its record is exactly
# what it was before CPU jobs existed (an older worker refuses an unknown field; it never gets a CPU job).
CPU_FIELDS = ("cpu", "dry_run", "mesh_edges")
# The solver's --fixed-lines (an experiment option, docs/PLAN.md item 3): a job carries each box as numbers
# and the worker writes it to a file it names in the project folder (never a path from the submitter). The
# solver takes one box (a second --fixed-lines is refused at run time), so a job with more is refused here,
# at submit; the field stays a list so it need not change if the solver grows. 20000 lines is far above a real
# box (the TI antenna region has about 140 x and 80 y lines) and keeps a job record small.
MAX_FIXED_LINE_BOXES = 1
MAX_FIXED_LINES = 20000
FIXED_LINES_FILE = "fixed_lines_{}.json"  # the worker's file name for box i, inside the project folder
DRY_RUN_EDGES = "mesh.edges"  # the file name a dry-run job's --mesh-edges writes, chosen by the worker
PIN = re.compile(r"^[A-Za-z0-9_.-]{1,40}(:[A-Za-z0-9 _.+-]{1,60})?$")
# Fields the scheduler uses and the worker never sees (an older worker would refuse an unknown field)
SCHEDULING_HINTS = ("estimate", "pin", "solver_revs")
# The solver's default max_steps (src/sim/simulation.hpp, RunOptions::maxSteps): a dry run caps its step
# estimate there; submit refuses a run whose floor is over it (estimate.cannot_end)
SOLVER_MAX_STEPS = 1_000_000
REV = re.compile(r"^[0-9a-f]{4,40}$")
MAX_SOLVER_REVS = 16
MAX_CELLS = 5e9
MAX_ESTIMATE_STEPS = 1e8

# --- task jobs (docs/farm.md, "Task jobs") ---------------------------------------------------------------
# A task job is a list of commands (argv lists, no shell) run one after the other in the job's own copy of the
# submitter's source tree, on a worker's CPU slot. It is the one kind of job that is not "the pinned solver
# with validated arguments", so it needs the submitter's "task" grant (policy.py: in no role's defaults), a
# worker that opted in (agent.json task_jobs, which makes it say "task" in its hello) and a first word that is
# on that worker's own task_commands. The record carries cpu: true, so it takes the CPU slot's turn.
SOLVER_INPUT = "input.json"  # the input blob of every other job: the board snapshot
TASK_INPUT = "source.tar.gz"  # the input blob of a task job: the submitter's tree (farm/tasks.py)
COMMAND = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.+-]{0,63}$")  # a bare program name: no folder, no option
CAPABILITY = re.compile(r"^[a-z0-9_][a-z0-9_.+:-]{0,39}$")  # "cmake", "msvc", "os:windows", "openems"
BUILD_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,39}$")  # a persistent build folder on the worker
SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
GIT_ID = re.compile(r"^[0-9a-f]{40}$|^[0-9a-f]{64}$")  # a commit or tree id (SHA-1 or SHA-256 repository)
TASK_FIELDS = ("steps", "outputs", "needs", "build", "build_dir", "base", "tree", "patch_sha256")
MAX_TASK_STEPS = 8
MAX_TASK_ARGS = 128  # words per command
MAX_TASK_ARG_CHARS = 4096
MAX_TASK_OUTPUTS = 64
MAX_TASK_NEEDS = 16
DEFAULT_BUILD_DIR = (
    "build"  # the tree-relative folder kept between jobs of one build (CMakePresets binaryDir)
)


class JobError(Exception):
    pass


def megabytes(n):
    """A size for a message, in MB of 2^20 bytes (the unit of the policy's limits): 256 MB, 0.2 MB."""
    mb = n / (1 << 20)
    return f"{mb:.1f} MB" if mb < 10 else f"{mb:.0f} MB"


def parse_list_settings(text):
    """{key: tier} from the solver's own `--list-settings` (the allow-list cannot drift from the solver)."""
    out = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] in TIERS:
            out[parts[0]] = parts[1]
    return out


def _number(value, what):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise JobError(f"{what} must be a finite number")
    return value


def _fixed_axis(box, unit_keys):
    """The one line list of a fixed-lines box on one axis: (key, numbers) for whichever of `unit_keys` (metres
    first, millimetres second) is present. JobError unless exactly one is, with 2 to MAX_FIXED_LINES finite,
    strictly increasing numbers."""
    present = [k for k in unit_keys if k in box]
    if len(present) != 1:
        raise JobError(f"fixed lines need exactly one of {' or '.join(unit_keys)}")
    key = present[0]
    lines = box[key]
    if not isinstance(lines, list) or not 2 <= len(lines) <= MAX_FIXED_LINES:
        raise JobError(f"fixed lines {key} must be a list of 2 to {MAX_FIXED_LINES} numbers")
    out = [_number(x, f"fixed lines {key}") for x in lines]
    if any(b <= a for a, b in zip(out, out[1:])):
        raise JobError(f"fixed lines {key} must increase strictly")
    return key, out


def _fixed_lines(value):
    """A validated fixed_lines field: a list of 1 to MAX_FIXED_LINE_BOXES boxes, each {"box_mm": [x0, y0, x1,
    y1]} plus x_m or x_mm and y_m or y_mm (the solver's --fixed-lines file, docs/PLAN.md item 3), numbers
    kept exactly as given. JobError, naming the fixed lines, for anything else."""
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_FIXED_LINE_BOXES:
        raise JobError(f"fixed lines must be a list of 1 to {MAX_FIXED_LINE_BOXES} boxes")
    boxes = []
    for box in value:
        if not isinstance(box, dict):
            raise JobError("a fixed lines box must be an object")
        extra = set(box) - {"box_mm", "x_m", "x_mm", "y_m", "y_mm"}
        if extra:
            raise JobError("fixed lines box has unknown key(s): {}".format(", ".join(sorted(extra))))
        corners = box.get("box_mm")
        if not isinstance(corners, list) or len(corners) != 4:
            raise JobError("fixed lines box_mm must be four numbers [x0, y0, x1, y1]")
        corners = [_number(x, "fixed lines box_mm") for x in corners]
        if not (corners[2] > corners[0] and corners[3] > corners[1]):
            raise JobError("fixed lines box_mm needs x1 > x0 and y1 > y0")
        xk, xs = _fixed_axis(box, ("x_m", "x_mm"))
        yk, ys = _fixed_axis(box, ("y_m", "y_mm"))
        boxes.append({"box_mm": corners, xk: xs, yk: ys})
    return boxes


def write_fixed_lines(job, folder):
    """Writes each of a validated job's fixed-lines boxes to its own file in `folder` (the run's project
    folder, chosen by the caller) as JSON whose numbers read back to the same bits (json.dumps writes every
    float's shortest round-trip form), and returns the paths, one per box. No field: nothing written, []."""
    paths = []
    for i, box in enumerate(job.get("fixed_lines") or []):
        path = Path(folder) / FIXED_LINES_FILE.format(i)
        path.write_text(json.dumps(box), encoding="utf-8")
        paths.append(path)
    return paths


def _word(value, what, pattern=SAFE_WORD):
    if not isinstance(value, str) or not pattern.match(value) or value.startswith("-"):
        raise JobError(f"{what} has a value that is not allowed")
    return value


def _net(value):
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 128
        or value.startswith("-")
        or "," in value
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        raise JobError("a net name is not allowed")
    return value


def validate(spec, tiers, limits):  # noqa: C901  (complexity ratchet: split when next touched)
    """The normalised job, or JobError. `tiers` is parse_list_settings() of the worker's solver. A task job
    (it has "task") has its own record and never reaches the solver's checks (validate_task)."""
    if not isinstance(spec, dict):
        raise JobError("a job must be an object")
    if "task" in spec:
        return validate_task(spec)
    known = {"profile", "sets", "geoms", "refine", "parts", "bodies", "nets", "ground_nets", "keep_fields"}
    known.add("fixed_lines")  # the solver's --fixed-lines as numbers (write_fixed_lines)
    known.add("fingerprint")  # the submitter's dry-run grid, for a worker that checks it (preflight.py)
    known |= set(CPU_FIELDS)
    known |= set(SCHEDULING_HINTS)
    extra = set(spec) - known
    if extra:
        raise JobError("unknown job field(s): {}".format(", ".join(sorted(extra))))
    out = {}
    if "profile" in spec:
        out["profile"] = _word(spec["profile"], "profile", PROFILE)
    cap = TIERS.index(limits.get("max_tier", "advanced"))
    sets = {}
    for k, v in (spec.get("sets") or {}).items():
        if k in DENIED_SETTINGS or not SAFE_WORD.match(k):
            raise JobError(f"setting {k!r} is not allowed")
        if tiers is not None:  # the worker checks against its own solver; the coordinator only the shape
            if k not in tiers:
                raise JobError(f"setting {k!r} is not allowed")
            if TIERS.index(tiers[k]) > cap:
                raise JobError(f"setting {k!r} is above this device's tier")
        if isinstance(v, str):
            sets[k] = _word(v, "setting " + k, NUMBER_LIST if k in LIST_SETTINGS else SAFE_WORD)
        else:
            sets[k] = _number(v, "setting " + k)
    if (
        "max_steps" in sets
        and not isinstance(sets["max_steps"], str)
        and sets["max_steps"] > limits["max_steps"]
    ):
        # Whose limit it is: the farm's policy for the submitting device, not the solver (whose setting allows
        # up to 1e8). Three high-Q runs were refused here and taken for a solver limit (docs/PLAN.md,
        # "Reliability findings", 2026-12-22).
        raise JobError(
            f"max_steps {int(sets['max_steps'])} is over this farm's limit of {int(limits['max_steps'])} for "
            "this device (the solver itself allows up to 1e8): the limit is set in the coordinator's "
            "policy.json, under the device's \"limits\" (default 1000000); ask the farm's owner to raise it "
            "there, or shorten the run (a higher decay_threshold or a narrower band)"
        )
    out["sets"] = sets
    out["geoms"] = {}
    for k, v in (spec.get("geoms") or {}).items():
        if not GEOM_KEY.match(k) or k.startswith("-"):
            raise JobError("a geometry key is not allowed")
        out["geoms"][k] = _number(v, "geometry " + k)
    out["refine"] = []
    for box in spec.get("refine") or []:
        if not isinstance(box, list) or len(box) != 5:
            raise JobError("a refine box is five numbers")
        out["refine"].append([_number(x, "refine box") for x in box])
    if "fixed_lines" in spec:  # recorded only when given: a job without it is exactly what it was
        out["fixed_lines"] = _fixed_lines(spec["fixed_lines"])
    out["parts"] = {
        _word(r, "part reference", REF): _word(t, "part treatment", PART_TREATMENT)
        for r, t in (spec.get("parts") or {}).items()
    }
    out["bodies"] = {
        _word(r, "body reference", REF): _word(t, "body treatment", BODY_TREATMENT)
        for r, t in (spec.get("bodies") or {}).items()
    }
    out["nets"] = [_net(n) for n in spec.get("nets") or []]
    out["ground_nets"] = [_net(n) for n in spec.get("ground_nets") or []]
    if "keep_fields" in spec:  # asked for per job: the field data comes back with the result (docs/farm.md)
        if not isinstance(spec["keep_fields"], bool):
            raise JobError("keep_fields must be true or false")
        if spec["keep_fields"]:  # false is the default and is not recorded: a job without it is unchanged
            out["keep_fields"] = True
    out.update(_cpu_fields(spec))
    if "fingerprint" in spec:
        try:
            out["fingerprint"] = preflight.validate(spec["fingerprint"])
        except ValueError as e:
            raise JobError(str(e)) from None
    if "estimate" in spec:
        out["estimate"] = _estimate(spec["estimate"])
    if "pin" in spec:
        out["pin"] = _word(spec["pin"], "pin", PIN)
    if "solver_revs" in spec:
        out["solver_revs"] = _solver_revs(spec["solver_revs"])
    return out


def _cpu_fields(spec):
    """The CPU fields of a job ({"cpu": True, "dry_run": True, "mesh_edges": True}, each only when true),
    or JobError: a dry run is a CPU job, the edges file belongs to a dry run, and a dry run keeps no field
    data."""
    out = {}
    for key in CPU_FIELDS:
        if key in spec:
            if not isinstance(spec[key], bool):
                raise JobError(f"{key} must be true or false")
            if spec[key]:
                out[key] = True
    if out.get("dry_run") and not out.get("cpu"):
        raise JobError("a dry-run job runs on the CPU: it needs cpu")
    if out.get("mesh_edges") and not out.get("dry_run"):
        raise JobError("mesh_edges is for a dry-run job")
    if out.get("dry_run") and spec.get("keep_fields"):
        raise JobError("a dry run has no field data to keep")
    return out


def wants_cpu(spec):
    """True when the job runs on a CPU slot (the one test the scheduler, coordinator and worker use)."""
    return bool((spec or {}).get("cpu"))


def is_task(spec):
    """True for a task job (docs/farm.md, "Task jobs"): a command list, not a solver run."""
    return isinstance((spec or {}).get("task"), dict)


def can_pause(spec):
    """True when the job's run writes checkpoints on a worker that offers them, so at the worker's time
    ceiling it pauses (and its owner resumes it) instead of failing. The worker's own rule
    (Worker._checkpoint_plan): not a job that keeps its fields (the accumulators are not in a checkpoint),
    not a dry run, not a task; a test keeps the two in step."""
    spec = spec or {}
    return not (spec.get("keep_fields") is True or spec.get("dry_run") is True or is_task(spec))


def why_no_pause(spec):
    """Why the job's run cannot pause at a checkpoint (can_pause is False), in words, or ""."""
    spec = spec or {}
    if spec.get("keep_fields") is True:
        return "it keeps its fields, which a checkpoint does not hold"
    if spec.get("dry_run") is True or is_task(spec):
        return "a dry run or a task has no checkpoint"
    return ""


def input_name(spec):
    """The file name of the job's input blob: the source archive of a task job, the snapshot otherwise."""
    return TASK_INPUT if is_task(spec) else SOLVER_INPUT


def safe_relative(path, what="a path"):
    """`path` as a relative path inside the job's tree ("a/b/c", forward slashes), or JobError: no absolute
    path, no drive or colon (C:, NTFS streams), no backslash, no "." or ".." part, no empty part, no control
    character, at most 256 characters. Glob characters (* ? [ ]) are allowed: the worker matches them inside
    the tree only."""
    if not isinstance(path, str) or not 1 <= len(path) <= 256:
        raise JobError(f"{what} must be a relative path of 1 to 256 characters")
    if "\\" in path or ":" in path or any(ord(c) < 32 or ord(c) == 127 for c in path):
        raise JobError(f"{what} {path!r} is not allowed (no backslash, colon or control character)")
    parts = path.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise JobError(f"{what} {path!r} must stay inside the job's tree (no leading /, no . or .. parts)")
    return path


def _task_steps(value):
    """The commands of a task job: 1 to 8 argv lists whose first word is a bare program name."""
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_TASK_STEPS:
        raise JobError(f"a task job has 1 to {MAX_TASK_STEPS} commands")
    steps = []
    for argv in value:
        if not isinstance(argv, list) or not 1 <= len(argv) <= MAX_TASK_ARGS:
            raise JobError(f"a command is a list of 1 to {MAX_TASK_ARGS} words")
        for word in argv:
            if not isinstance(word, str) or not 0 < len(word) <= MAX_TASK_ARG_CHARS or "\0" in word:
                raise JobError("a command word must be text of 1 to 4096 characters without NUL")
        if not COMMAND.match(argv[0]):
            raise JobError(
                f"a command starts with a bare program name (no folder, no option), not {argv[0][:60]!r}"
            )
        steps.append(list(argv))
    return steps


def _task_names(value, what, pattern, limit):
    """A list of short names (needs), each matching `pattern`, at most `limit` of them, lowercased."""
    if not isinstance(value, list) or len(value) > limit:
        raise JobError(f"{what} is a list of at most {limit} names")
    out = []
    for v in value:
        if not isinstance(v, str) or not pattern.match(v.lower()):
            raise JobError(f"{what} holds a name that is not allowed: {str(v)[:40]!r}")
        if v.lower() not in out:
            out.append(v.lower())
    return out


def validate_task(spec):
    """The normalised task job, or JobError: {"task": {steps, outputs, needs, base, tree, patch_sha256[,
    build, build_dir]}, "cpu": True[, "pin"]}. The base revision, the tree id and the patch hash say exactly
    which source the job ran (farm/tasks.py makes them); every output is a relative path inside the tree."""
    extra = set(spec) - {"task", "cpu", "pin"}
    if extra:
        raise JobError("unknown field(s) in a task job: {}".format(", ".join(sorted(extra))))
    task = spec["task"]
    if not isinstance(task, dict):
        raise JobError("task must be an object")
    extra = set(task) - set(TASK_FIELDS)
    if extra:
        raise JobError("unknown task field(s): {}".format(", ".join(sorted(extra))))
    if "cpu" in spec and spec["cpu"] is not True:
        raise JobError("a task job runs on a CPU slot: cpu must be true")
    out = {"steps": _task_steps(task.get("steps"))}
    outputs = task.get("outputs") or []
    if not isinstance(outputs, list) or len(outputs) > MAX_TASK_OUTPUTS:
        raise JobError(f"outputs is a list of at most {MAX_TASK_OUTPUTS} paths")
    out["outputs"] = [safe_relative(p, "an output") for p in outputs]
    out["needs"] = _task_names(task.get("needs") or [], "needs", CAPABILITY, MAX_TASK_NEEDS)
    for key, pattern in (("base", GIT_ID), ("tree", GIT_ID), ("patch_sha256", SHA256_HEX)):
        if not isinstance(task.get(key), str) or not pattern.match(task[key]):
            raise JobError(f"a task job records its source: {key} is missing or not a hash")
        out[key] = task[key]
    if "build" in task:
        if not isinstance(task["build"], str) or not BUILD_NAME.match(task["build"]):
            raise JobError("build is a name of letters, digits, _ . - (at most 40, not starting with .)")
        out["build"] = task["build"]
        out["build_dir"] = task.get("build_dir", DEFAULT_BUILD_DIR)
        if not isinstance(out["build_dir"], str) or not BUILD_NAME.match(out["build_dir"]):
            raise JobError("build_dir is one folder name at the top of the tree (e.g. build)")
    elif "build_dir" in task:
        raise JobError("build_dir belongs to a job with a build name")
    result = {"task": out, "cpu": True}
    if "pin" in spec:
        result["pin"] = _word(spec["pin"], "pin", PIN)
    return result


def task_needs(spec):
    """What a worker must have for this task job: its stated needs plus every command's program name (a
    worker offers what is on its task_commands), sorted. Empty for any other job."""
    if not is_task(spec):
        return []
    task = spec["task"]
    return sorted(set(task.get("needs") or []) | {argv[0].lower() for argv in task["steps"]})


def is_cpu_device(device):
    """True for the id of a worker's CPU slot."""
    return device == CPU_DEVICE


def _solver_revs(value):
    """The solver revisions the job may run on (a scheduling hint): 1 to 16 hex revisions, 4 to 40 digits."""
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_SOLVER_REVS:
        raise JobError(f"solver_revs is a list of 1 to {MAX_SOLVER_REVS} revisions")
    if not all(isinstance(r, str) and REV.match(r) for r in value):
        raise JobError("solver_revs holds a value that is not a revision")
    return list(value)


def _estimate(value):
    """{"cells", "steps"}: how big the job is expected to be, for placement only (the worker enforces its own
    ceilings whatever this says)."""
    if not isinstance(value, dict) or set(value) - {
        "cells",
        "steps",
        "bound_steps",
        "memory_bytes",
        "host_bytes",
        "field_bytes",
    }:
        raise JobError("an estimate is {cells, steps}")
    out = {}
    if "host_bytes" in value:  # host memory at the peak per backend (the solver's dry run): a placement hint
        host = value["host_bytes"]
        keys = {"cpu", "gpu_unified", "gpu_discrete", "checkpoint_cpu", "checkpoint_gpu"}
        if not isinstance(host, dict) or not host or set(host) - keys:
            raise JobError(
                "estimate host_bytes is {cpu, gpu_unified, gpu_discrete, checkpoint_cpu, checkpoint_gpu}"
            )
        out["host_bytes"] = {}
        for k, v in host.items():
            n = _number(v, "estimate host_bytes " + k)
            if not 0 < n <= 1 << 46:
                raise JobError(f"estimate host_bytes {k} is outside the allowed range")
            out["host_bytes"][k] = n
    for key, cap in (
        ("cells", MAX_CELLS),
        ("steps", MAX_ESTIMATE_STEPS),
        ("bound_steps", MAX_ESTIMATE_STEPS),
        ("memory_bytes", 1 << 46),
        ("field_bytes", 1 << 46),
    ):
        if key in value:
            n = _number(value[key], "estimate " + key)
            if not 0 < n <= cap:
                raise JobError(f"estimate {key} is outside the allowed range")
            out[key] = n
    if "cells" not in out or "steps" not in out:
        raise JobError("an estimate is {cells, steps}")
    return out


def worker_spec(spec, features=()):
    """The job as the worker gets it: without the hints only the scheduler reads, and without the fingerprint
    unless the worker said it checks one (`features: ["fingerprint"]`: an older worker refuses a field it
    does not
    know)."""
    drop = set(SCHEDULING_HINTS) | (set() if "fingerprint" in features else {"fingerprint"})
    return {k: v for k, v in spec.items() if k not in drop}


def model_args(job, folder=None):
    """The model's flags of a validated job: the one list both the submitter's dry run and the worker's run
    use,
    so the two build the same model (the GPU, project and checkpoint flags are each caller's own). A job with
    fixed lines has them written to files in `folder` (the run's project folder, chosen by the caller, never
    the job) and passed as --fixed-lines; JobError if such a job comes without a folder."""
    argv = []
    if "profile" in job:
        argv += ["--profile", job["profile"]]
    for k, v in sorted(job["sets"].items()):
        argv += ["--set", f"{k}={v}"]
    for k, v in sorted(job["geoms"].items()):
        argv += ["--geom", f"{k}={v}"]
    for box in job["refine"]:
        argv += ["--refine"] + [f"{x:g}" for x in box]
    for r, t in sorted(job["parts"].items()):
        argv += ["--part", f"{r}={t}"]
    for r, t in sorted(job["bodies"].items()):
        argv += ["--body", f"{r}={t}"]
    if job["nets"]:
        argv += ["--nets", ",".join(job["nets"])]
    if job["ground_nets"]:
        argv += ["--ground-nets", ",".join(job["ground_nets"])]
    if job.get("fixed_lines"):
        if folder is None:
            raise JobError("fixed lines need a folder chosen by the caller to write their files in")
        for path in write_fixed_lines(job, folder):
            argv += ["--fixed-lines", str(path)]
    return argv


def build_argv(solver, snapshot, job, project_dir, device, checkpoint=None):
    """The full command line. Every element is its own argv entry (no shell). The job is validated first.
    `checkpoint` is (folder, seconds between checkpoints, resume?) chosen by the worker, never by the job.
    On the CPU slot (`device` "cpu") the solver gets --cpu and no GPU flags; JobError when the job and the
    device disagree on the backend, or for a dry-run job (build_dry_run_argv)."""
    if is_task(job):
        raise JobError("a task job has no solver command line")
    cpu = is_cpu_device(device)
    if not cpu and not DEVICE.match(str(device)):
        raise JobError("the device selector is not allowed")
    if cpu != wants_cpu(job):
        raise JobError("this job and the device it was offered disagree on CPU or GPU")
    if job.get("dry_run"):
        raise JobError("a dry-run job has its own command line")
    argv = [solver, str(snapshot)] + model_args(job, project_dir)
    if job.get("keep_fields"):
        argv.append("--keep-fields")
    argv += ["--cpu"] if cpu else ["--gpu", "--device", str(device)]
    argv += ["--project-dir", str(project_dir)]
    if checkpoint:
        folder, every, resume = checkpoint
        argv += ["--checkpoint-dir", str(folder), "--checkpoint-every", f"{every:g}"]
        if resume:
            argv.append("--resume")
    return argv


def build_dry_run_argv(solver, snapshot, job, project_dir, edges=None):
    """The command line of a dry-run job: the model's flags, then `--cpu --dry-run --json` (stdout is one JSON
    document, the notes go to stderr) and, when the job asks for them, `--mesh-edges EDGES`, a path the worker
    chooses inside the job folder (never the submitter). No checkpoint flags: the solver refuses them with
    --dry-run, and a dry run has no ceiling to pause at."""
    if not job.get("dry_run") or not wants_cpu(job):
        raise JobError("not a dry-run job")
    argv = [solver, str(snapshot)] + model_args(job, project_dir) + ["--cpu", "--dry-run", "--json"]
    if job.get("mesh_edges"):
        if edges is None:
            raise JobError("the worker gives the edges file's path")
        argv += ["--mesh-edges", str(edges)]
    return argv + ["--project-dir", str(project_dir)]


def expand_sweep(job, key, values):
    """One single-point job per value (a settings key, or `geom.NET.x` for a geometry stretch)."""
    points = []
    for v in values:
        p = {**job, "sets": dict(job.get("sets", {})), "geoms": dict(job.get("geoms", {}))}
        if key.startswith("geom."):
            p["geoms"][key[5:]] = v
        else:
            p["sets"][key] = v
        points.append(p)
    return points
