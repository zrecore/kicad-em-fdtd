"""KiCad's own checks before a simulation (docs/PLAN.md 2b): runs kicad-cli on a copy of the saved files and
writes <project>/em-fdtd/drc/<key>.json. Only collects: the solver window decides what stops a run, because it
knows the ports.

Never touches the user's files: kicad-cli leaves lock and preference files next to the board it opens, so it
gets a copy. Standard library only (the worker process has no KiCad). Findings are told by type, item and
place; their text is KiCad's, in the user's language, and is used for one number (the gap) at most."""

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

SCHEMA = 1
START_S = 30  # how long the worker may take to say that it runs: it does so first of all
KEEP = 5  # results of earlier states of the board that are kept
TIMEOUT_S = 600  # the biggest board measured takes 45 s (113 s with a refill, which is never done)
# About the footprint libraries and not the board; the copy has none of the project's own, so KiCad reports
# every footprint of them (StickHub: 94 on the copy, 0 in place).
LIBRARY_TYPES = ("lib_footprint_issues", "lib_footprint_mismatch")
REPORT_LISTS = ("violations", "unconnected_items", "schematic_parity")


class CheckError(RuntimeError):
    """The check could not run; the message is shown to the user as the reason."""


def unexpected(error):
    """What the user reads for an error this code does not know: words first, then Python's own."""
    return f"it could not be started or read: {type(error).__name__}: {error}"


def project_files(board_path):
    """The files a check reads, as paths relative to the board's folder, sorted: the board, its project file
    and its rules, its schematic and the sheets that one names, and theirs. By name, not by walking the
    folder, which may hold other projects; a sheet outside it is left out (the copy has no place for it). A
    link is read under the name the project uses for it."""
    board_path = Path(board_path)
    root, stem = board_path.parent, board_path.stem
    names = [board_path.name, stem + ".kicad_pro", stem + ".kicad_dru"]
    found = {Path(n) for n in names if (root / n).is_file()}
    todo = [stem + ".kicad_sch"]
    while todo:
        rel = Path(os.path.normpath(todo.pop()))
        if rel.is_absolute() or rel.parts[:1] == ("..",) or rel in found or not (root / rel).is_file():
            continue
        found.add(rel)
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        # "Sheet file" until KiCad 6, "Sheetfile" since
        todo += [
            os.path.join(rel.parent, re.sub(r"\\(.)", r"\1", n))
            for n in re.findall(r'\(property\s+"Sheet ?file"\s+"((?:[^"\\]|\\.)*)"', text)
        ]
    return sorted(found)


def files_key(board_path):
    """A hash of the files the check depends on: the names and contents of `project_files`."""
    digest = hashlib.sha256()
    for rel in project_files(board_path):
        data = (Path(board_path).parent / rel).read_bytes()
        digest.update(f"{rel.as_posix()}\0{len(data)}\0".encode())
        digest.update(data)
    return digest.hexdigest()


def result_key(files, nets, tool):
    """Which result belongs to a board: its files (`files_key`), the nets of the open board (a net that was
    renamed and not saved names other findings), and the KiCad that checks (`tool`: its place and version)."""
    parts = [files, json.dumps(nets, sort_keys=True), tool]
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:24]


def gap_mm(text):
    """The last length in a finding's text, mm: the measured gap of a clearance finding in every language
    KiCad is translated to (the required one comes first), with either decimal sign. None if there is no
    length."""
    lengths = re.findall(r"(-?\d+(?:[.,]\d+)?)\s*mm", text)
    return float(lengths[-1].replace(",", ".")) if lengths else None


def read_report(report, nets):
    """(findings, switched-off checks) of kicad-cli's JSON report. `nets` maps an item's id in the open
    board to its net; an item that is not in it has no net. Places in metres, as in the snapshot."""
    findings = []
    for group in REPORT_LISTS:
        for v in report.get(group, []):
            if v["type"] in LIBRARY_TYPES:
                continue
            items = v.get("items", [])
            findings.append(
                {
                    "type": v["type"],
                    "nets": sorted({nets[i["uuid"]] for i in items if nets.get(i.get("uuid"))}),
                    "places": [[i["pos"]["x"] * 1e-3, i["pos"]["y"] * 1e-3] for i in items if "pos" in i],
                    "gap_mm": gap_mm(v.get("description", "")) if v["type"] == "clearance" else None,
                    "excluded": bool(v.get("excluded", False)),
                }
            )
    return findings, sorted(c["key"] for c in report.get("ignored_checks", []))


def load(path):
    """The result file's content, or {} if there is none that can be read."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) and data.get("schema") == SCHEMA else {}


def write(path, data, tries=40, wait=0.05):
    """Replaces a file in one step, so that nobody reads half of it. On Windows that fails while the window
    has it open, so it is tried for two seconds; nothing is left behind if it cannot be done (OSError)."""
    path = Path(path)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(json.dumps(data), encoding="utf-8")
        for left in range(tries, -1, -1):
            try:
                os.replace(temporary, path)
                return
            except PermissionError:
                if left == 0:
                    raise
                time.sleep(wait)
    except OSError:
        with contextlib.suppress(OSError):
            temporary.unlink()
        raise


def result(key, state, **more):
    """A result file's content; `state` is running, done or failed."""
    return {"schema": SCHEMA, "key": key, "state": state, "started": time.time(), **more}


def result_path(work, key):
    """Where the result for one state of the board's files is; `work` is <project>/em-fdtd. One file per
    state, written by whoever starts its check and then only by that check: no check spoils another's."""
    return Path(work) / "drc" / f"{key}.json"


def failed(work, problem):
    """Writes down that there was no check and why, under a key of its own (an override of it must not hold
    for another export). Returns the key, also if it cannot be written: the window then finds no result."""
    key = "none-" + uuid.uuid4().hex[:16]
    with contextlib.suppress(OSError):
        result_path(work, key).parent.mkdir(parents=True, exist_ok=True)
        write(result_path(work, key), result(key, "failed", problem=problem))
        prune(result_path(work, key).parent, KEEP)
    return key


def alive(pid):
    """Whether a process runs on this machine. Always true on Windows, where asking (os.kill) would end it."""
    if os.name == "nt":
        return True
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def under_way(found, now):
    """Whether a result says that its check still runs: its process lives, or it began moments ago and has not
    said which process it is yet. A time in the future (the clock was set back) is not moments ago."""
    age = now - found.get("started", 0)
    if found.get("state") != "running" or not 0 <= age < TIMEOUT_S:
        return False
    return alive(found["pid"]) if found.get("pid") else age < START_S


def _age(path):
    """When a file was last written; 0 if it is gone by now."""
    try:
        return path.stat().st_mtime
    except OSError:
        return 0


def prune(folder, keep):
    """Removes our own results of earlier states of the board, all but the newest, and the job files of
    workers that never began; nothing else is touched."""
    name = re.compile(r"([0-9a-f]{24}|none-[0-9a-f]{16})\.json")
    job = re.compile(r"[0-9a-f]{24}\.job\.json")
    files = list(Path(folder).iterdir())
    old = sorted((p for p in files if name.fullmatch(p.name)), key=_age, reverse=True)[keep:]
    old += [p for p in files if job.fullmatch(p.name) and time.time() - _age(p) > TIMEOUT_S]
    for path in old:
        with contextlib.suppress(OSError):
            path.unlink()


def _report(cli, board, output, run, timeout):
    """kicad-cli's report on `board` (a copy), parsed. Raises CheckError with the reason. Never refills or
    saves.

    Severity "all": a finding the project calls a warning may still be one that changes the copper, and what
    KiCad excludes is marked so. The exit code is 0 with findings (no --exit-code-violations)."""
    command = [cli, "pcb", "drc", "--format", "json", "--units", "mm", "--severity-all", "--schematic-parity"]
    command += ["--output", str(output), str(board)]
    try:
        done = run(command, cwd=str(board.parent), timeout=timeout, capture_output=True, check=False)
    except subprocess.TimeoutExpired as e:
        raise CheckError(f"it took longer than {timeout:g} s") from e
    except FileNotFoundError as e:
        raise CheckError("kicad-cli was not found") from e
    if done.returncode != 0:
        raise CheckError(f"kicad-cli ended with code {done.returncode}")
    if not output.is_file():
        raise CheckError("kicad-cli wrote no report")
    try:
        report = json.loads(output.read_text(encoding="utf-8"))
        report["violations"], report["unconnected_items"]
    except (ValueError, KeyError, TypeError) as e:
        raise CheckError("kicad-cli's report could not be read") from e
    return report


def check(board_path, cli, nets, files, run=subprocess.run, timeout=TIMEOUT_S):
    """Runs the check on a copy; returns the part of the result that depends on it: state and findings, or
    why not."""
    board_path = Path(board_path)
    try:
        if not cli:
            raise CheckError("kicad-cli was not found")
        with tempfile.TemporaryDirectory(prefix="emfdtd-drc-") as folder:
            for rel in project_files(board_path):
                target = Path(folder) / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(board_path.parent / rel, target)
            copy = Path(folder) / board_path.name
            if files_key(copy) != files:
                raise CheckError("the files changed while they were copied")
            report = _report(cli, copy, Path(folder) / "emfdtd-report.json", run, timeout)
        findings, off = read_report(report, nets)
        return {
            "state": "done",
            "findings": findings,
            "off": off,
            "off_known": "ignored_checks" in report,
            "schematic": board_path.with_suffix(".kicad_sch").is_file(),
            "kicad": report.get("kicad_version", ""),
        }
    except CheckError as e:
        return {"state": "failed", "problem": str(e)}
    except (OSError, KeyError, TypeError, ValueError) as e:  # a disk error or a report of an unknown shape
        return {"state": "failed", "problem": unexpected(e)}


def start(board_path, work, cli, nets, worker, spawn=subprocess.Popen, tool=""):
    """Starts the check in a process of its own unless the result of these very files is there or under way.
    Returns the key of the result the window must look at. `work` is <project>/em-fdtd, `worker` a script."""
    board_path = Path(board_path)
    if not board_path.is_file():
        return failed(work, "the board has not been saved")
    files = files_key(board_path)  # once: the board may be saved again at any moment
    key = result_key(files, nets, f"{cli}\0{tool}")
    out = result_path(work, key)
    out.parent.mkdir(parents=True, exist_ok=True)
    old = load(out)
    if old.get("key") == key and (old.get("state") == "done" or under_way(old, time.time())):
        return key
    write(out, result(key, "running"))
    prune(out.parent, KEEP)
    job = out.with_name(f"{key}.job.json")
    what = {"board": str(board_path), "cli": cli, "nets": nets, "key": key, "files": files}
    write(job, {"schema": SCHEMA, **what})
    quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    # a session of its own: the action's process ends long before the check does
    try:
        spawn([sys.executable, str(worker), str(job)], start_new_session=True, **quiet)
    except OSError:
        for path in (job, out):  # nobody will take it away, and it names folders of the user's
            with contextlib.suppress(OSError):
                path.unlink()
        raise
    return key


def work_on(job_path, run=subprocess.run, timeout=TIMEOUT_S):
    """The worker process: takes the job file away (it names folders of the user's), says that it runs,
    checks, and writes the result of this job's state of the board, and of no other."""
    job_path = Path(job_path)
    job = load(job_path)
    if not job:  # another worker of the same state has taken it
        return
    job_path.unlink()
    out = job_path.with_name(job["key"] + ".json")
    begun = result(job["key"], "running", pid=os.getpid())
    write(out, begun)
    write(out, {**begun, **check(job["board"], job["cli"], job["nets"], job["files"], run, timeout)})
