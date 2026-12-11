"""KiCad's own checks before a simulation (docs/PLAN.md 2b): runs kicad-cli on a copy of the open board and
the saved project files, and writes <project>/em-fdtd/drc/<key>.json. Only collects: the solver window decides
what stops a run, because it knows the ports.

Never touches the user's files: kicad-cli leaves lock and preference files next to the board it opens, so it
gets a copy. The board is the open one as KiCad hands it over (`kipy` get_as_string: no file is written), with
its unsaved edits and its fill as they are, so the check judges the copper the run uses. A fill that is out of
date is judged as it is (a moved track through a pour is a clearance of 0, a cut a missing connection); a
second copy is refilled and saved at the same time, only to name the zones whose copper a refill would change
(KiCad's fill gives the same copper twice in a row, so a change means a stale fill or another KiCad's; only
changes of `STALE_MM2` or more are named), never to judge.

An older KiCad that cannot hand the board over gets the saved file, as before 2026-12-11. If a copper zone
holds copper in the open board and none in the saved file, the copy's zones are filled first (never saved):
KiCad saves a board as it is in memory, so one filled but not saved would otherwise report every item on those
nets as not connected (a generated coupon: 204 GND items) although the run uses the open board's copper. A
zone with no copper in the open board is not a reason to fill: the run has none there either, and its missing
connections must still stop it. The window is told which zones were filled, which ones the fill reached
without a reason (no copper anywhere: not judged), and why the open board was not read.

Standard library only (the worker process has no KiCad). Findings are told by type, item and place; their
text is KiCad's, in the user's language, and is used for one number (the gap) at most."""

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
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SCHEMA = 1
START_S = 30  # how long the worker may take to say that it runs: it does so first of all
KEEP = 5  # results of earlier states of the board that are kept
# The biggest board measured takes 45 s, 113 s with a refill; both run at once, and each has this long.
TIMEOUT_S = 600
# About the footprint libraries and not the board; the copy has none of the project's own, so KiCad reports
# every footprint of them (StickHub: 94 on the copy, 0 in place).
LIBRARY_TYPES = ("lib_footprint_issues", "lib_footprint_mismatch")
REPORT_LISTS = ("violations", "unconnected_items", "schematic_parity")
# Part of every result's key: a result made by an earlier way of checking is not used again. 2: the copy's
# zones are filled when a zone holds copper in the open board and none in the saved file (2026-12-11). 3: the
# open board is checked as it is, and compared with a refill (2026-12-11).
METHOD = "3"
# The tokens of a KiCad board file that matter for its nesting: a quoted string (which may hold parentheses)
# or a parenthesis.
_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|[()]')
# What follows the parenthesis that opens a zone.
_ZONE = re.compile(r"zone\s")
# A point of a polygon in a board file, mm.
_XY = re.compile(r"\(xy\s+([-+\d.eE]+)\s+([-+\d.eE]+)\s*\)")
# A change of a zone's copper by a refill below this, mm2 per layer, is not named: KiCad's fill moves some
# copper on nearly every board saved by an earlier KiCad (14 demo boards, 2026-12-11: StickHub at most
# 0.03 mm2, video 0.81, a mixer 0.30; the others change at least one zone by 1.1 to 192 mm2), and 1 mm2 is a
# few cells of a fine mesh. Not a measured limit of what changes a result (PLAN 2b: still to be measured).
STALE_MM2 = 1.0
# A zone's id: its uuid (tstamp until KiCad 7), the id kipy gives it (equal for every zone of the board itself
# on a live 87 MB board, 2026-12-11; kipy does not list a footprint's own zones).
_ID = r'\((?:uuid|tstamp)\s+("?[^\s()"]+"?)\s*\)'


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


def files_key(board_path, board_text=None):
    """A hash of the files the check depends on: the names and contents of `project_files`, the board's
    contents being `board_text` (the open board, UTF-8) when there is one."""
    digest = hashlib.sha256()
    for rel in project_files(board_path):
        if board_text is not None and rel == Path(Path(board_path).name):
            data = board_text.encode("utf-8")
        else:
            data = (Path(board_path).parent / rel).read_bytes()
        digest.update(f"{rel.as_posix()}\0{len(data)}\0".encode())
        digest.update(data)
    return digest.hexdigest()


def result_key(files, nets, tool, method=METHOD, filled=(), source="saved"):
    """Which result belongs to a board: its files (`files_key`), the nets of the open board (a net that was
    renamed and not saved names other findings), the KiCad that checks (`tool`: its place and version), the
    way this code checks (`method`), the ids of the zones that hold copper in the open board (`filled`: they
    decide whether a copy of the saved file is filled) and which board is judged (`source`: "open" or
    "saved"; the same text gives other results, compared with a refill or not)."""
    parts = [files, json.dumps(nets, sort_keys=True), tool]
    parts += [method, json.dumps(sorted(filled)), source] if method else []
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:24]


def _zones(text):
    """The text of every zone in a KiCad board file, at any depth (a footprint may hold zones)."""
    depth, start = 0, []
    for m in _TOKEN.finditer(text):
        if m.group() == "(":
            depth += 1
            if _ZONE.match(text, m.end()):  # not a pad's "zone_connect"
                start.append((m.start(), depth))
        elif m.group() == ")":
            if start and start[-1][1] == depth:
                yield text[start.pop()[0] : m.end()]
            depth -= 1


def _first(pattern, text):
    """The first group of the first match of `pattern` in `text`, unquoted; "" if there is none."""
    m = re.search(pattern, text)
    return m.group(1).strip('"') if m else ""


def empty_zones(text):
    """The copper zones of a saved board (KiCad's file as text) that hold no copper, each as {id, name,
    layers}: named as kicad_reader names an unfilled zone of the open board (its name, else its net). Unlike
    there, a zone flagged as filled counts too: a generator writes the flag without copper, and a file cannot
    tell that from a zone KiCad filled and found no room in (a refill of that changes nothing). A rule area
    has no fill by nature and a zone on another layer is no copper: neither counts."""
    empty = []
    for zone in _zones(text):
        if re.search(r"\(keepout\b", zone) or "(filled_polygon" in zone:
            continue
        named = _named(zone)
        if named["layers"]:
            empty.append({"id": _first(_ID, zone), **named})
    return empty


def _named(zone):
    """A zone (its text) as the window names it: {name, layers}, its name, else its net, and its copper layers
    (none for a zone on other layers)."""
    found = re.search(r"\(layers?((?:\s+(?:\"[^\"]*\"|[^\s()]+))+)\s*\)", zone)
    names = re.findall(r'"([^"]*)"|([^\s"]+)', found.group(1)) if found else []
    name = _first(r'\(name\s+("(?:[^"\\]|\\.)*")\s*\)', zone)
    if re.search(r"\(attr\s+\(teardrop\b", zone):  # KiCad makes teardrops as zones named "$teardrop_padvia$"
        name = "teardrop"
    net = _first(r'\(net_name\s+("(?:[^"\\]|\\.)*")\s*\)', zone)
    net = net or _first(r'\(net\s+("(?:[^"\\]|\\.)*")\s*\)', zone)
    return {"name": name or net, "layers": [a or b for a, b in names if (a or b).endswith(".Cu")]}


def fill_areas(text):
    """Every zone of a board file (KiCad's text) by id: the zone as `empty_zones` names it, and the area of
    its copper per layer, mm2 (none: no copper). Rule areas are left out (no fill by nature). KiCad saves a
    fill as pieces whose holes are joined to the outline by slits, so the shoelace formula gives the copper's
    area."""
    zones = {}
    for zone in _zones(text):
        if re.search(r"\(keepout\b", zone):
            continue
        areas = {}
        for piece in zone.split("(filled_polygon")[1:]:
            layer = _first(r'\(layer\s+("[^"]*"|[^\s()]+)\s*\)', piece)
            xy = [(float(x), float(y)) for x, y in _XY.findall(piece)]
            twice = sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(xy, xy[1:] + xy[:1]))
            areas[layer] = areas.get(layer, 0.0) + abs(twice) / 2
        zones[_first(_ID, zone)] = (_named(zone), areas)
    return zones


def stale_zones(before, after, least=STALE_MM2):
    """Where a refill changes the copper of a board's zones (`before`: the open board's text, `after`: the
    refill's) by `least` mm2 or more: one {name, layers: [layer], mm2: the change, of_mm2: the copper the open
    board has} per zone and layer, the biggest change first. The change of the area is a lower bound of the
    copper moved (copper that moves within a layer cancels): a track moved through a pour is a clearance of 0
    in the check itself. A zone the refill does not have counts as one with no copper."""
    old, new = fill_areas(before), fill_areas(after)
    changed = []
    for uid, (named, areas) in old.items():
        fresh = new.get(uid, (named, {}))[1]
        for layer in named["layers"]:
            had = areas.get(layer, 0.0)
            change = abs(fresh.get(layer, 0.0) - had)
            if change >= least:
                changed.append({"name": named["name"], "layers": [layer], "mm2": change, "of_mm2": had})
    return sorted(changed, key=lambda z: -z["mm2"])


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
    """Removes our own results of earlier states of the board, all but the newest, and the job files (and
    open boards) of workers that never began; nothing else is touched."""
    name = re.compile(r"([0-9a-f]{24}|none-[0-9a-f]{16})\.json")
    job = re.compile(r"[0-9a-f]{24}\.(job\.json|open\.kicad_pcb)")  # and the open board a worker never took
    files = list(Path(folder).iterdir())
    old = sorted((p for p in files if name.fullmatch(p.name)), key=_age, reverse=True)[keep:]
    old += [p for p in files if job.fullmatch(p.name) and time.time() - _age(p) > TIMEOUT_S]
    for path in old:
        with contextlib.suppress(OSError):
            path.unlink()


# Said when the fill of a copy of the saved file fails: the connections on those nets are not judged, and the
# user is told to fill and save.
FILLING = (
    " while filling the zones the saved board has no copper in (fill the zones in KiCad and save the board)"
)


def _report(cli, board, output, run, timeout, flags=(), filling=""):
    """kicad-cli's report on `board` (a copy), parsed. Raises CheckError with the reason, `filling` added to
    it. `flags`: "--refill-zones" fills the copy's zones first, and "--save-board" then saves the copy (only
    ever a copy of our own, to compare its fill).

    Severity "all": a finding the project calls a warning may still be one that changes the copper, and what
    KiCad excludes is marked so. The exit code is 0 with findings (no --exit-code-violations)."""
    command = [cli, "pcb", "drc", "--format", "json", "--units", "mm", "--severity-all", "--schematic-parity"]
    command += list(flags)
    command += ["--output", str(output), str(board)]
    try:
        done = run(command, cwd=str(board.parent), timeout=timeout, capture_output=True, check=False)
    except subprocess.TimeoutExpired as e:
        raise CheckError(f"it took longer than {timeout:g} s{filling}") from e
    except FileNotFoundError as e:
        raise CheckError("kicad-cli was not found") from e
    if done.returncode != 0:
        raise CheckError(f"kicad-cli ended with code {done.returncode}{filling}")
    if not output.is_file():
        raise CheckError("kicad-cli wrote no report")
    try:
        report = json.loads(output.read_text(encoding="utf-8"))
        report["violations"], report["unconnected_items"]
    except (ValueError, KeyError, TypeError) as e:
        raise CheckError("kicad-cli's report could not be read") from e
    return report


def _copy(board_path, folder, open_board=None):
    """Copies the project files into `folder`, the board being the open board (a file of its text) when there
    is one; returns the copy of the board."""
    for rel in project_files(board_path):
        target = Path(folder) / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(board_path.parent / rel, target)
    copy = Path(folder) / board_path.name
    if open_board:
        shutil.copyfile(open_board, copy)
    return copy


def _compare(cli, board_path, open_board, run, timeout):
    """The zones whose copper a refill of the open board would change, and why that is not known ("" if it
    is): the refill is made and saved on a copy of its own, and its findings are not read."""
    try:
        with tempfile.TemporaryDirectory(prefix="emfdtd-fill-") as folder:
            copy = _copy(board_path, folder, open_board)
            flags = ["--refill-zones", "--save-board"]
            _report(cli, copy, Path(folder) / "emfdtd-report.json", run, timeout, flags)
            before = Path(open_board).read_text(encoding="utf-8", errors="replace")
            return stale_zones(before, copy.read_text(encoding="utf-8", errors="replace")), ""
    except CheckError as e:
        return [], str(e)
    except (OSError, ValueError) as e:
        return [], unexpected(e)


def check(
    board_path,
    cli,
    nets,
    files,
    run=subprocess.run,
    timeout=TIMEOUT_S,
    filled=(),
    open_board=None,
    open_problem="",
):
    """Runs the check on a copy; returns the part of the result that depends on it: state and findings, or why
    not. `open_board`: a file of the open board's text, judged as it is, and compared at the same time with a
    refill of it (`stale` names the zones whose copper the refill changes, `stale_problem` why that is not
    known). Without one the saved file is judged (`open_problem` says why), and `filled` (the ids of the
    zones that hold copper in the open board) decides its fill: if one of them holds none in the saved file
    the copy's zones are filled; `refilled` then names those zones, and `unjudged` the zones the fill
    reached that hold no copper in the open board either (the run has none there; the window stops on them,
    since their missing connections were hidden by the fill)."""
    board_path = Path(board_path)
    try:
        if not cli:
            raise CheckError("kicad-cli was not found")
        # two blocks, not one with parentheses: the plugin runs on Python 3.9 (KiCad's)
        with ThreadPoolExecutor(max_workers=1) as pool:
            # half the limit: the window gives up on the whole result at TIMEOUT_S, and the verdicts must not
            # wait for a slow refill (113 s on the biggest board measured)
            compare = (cli, board_path, open_board, run, timeout / 2)
            compared = pool.submit(_compare, *compare) if open_board else None
            with tempfile.TemporaryDirectory(prefix="emfdtd-drc-") as folder:
                copy = _copy(board_path, folder, open_board)
                if files_key(copy) != files:
                    raise CheckError("the files changed while they were copied")
                text = copy.read_text(encoding="utf-8", errors="replace")
                empty = [] if open_board else empty_zones(text)
                stale = [z for z in empty if z["id"] in set(filled)]
                fill = (["--refill-zones"], FILLING) if stale else ((), "")
                report = _report(cli, copy, Path(folder) / "emfdtd-report.json", run, timeout, *fill)
        findings, off = read_report(report, nets)
        found = {
            "state": "done",
            "findings": findings,
            "off": off,
            "off_known": "ignored_checks" in report,
            "schematic": board_path.with_suffix(".kicad_sch").is_file(),
            "kicad": report.get("kicad_version", ""),
            "source": "open" if open_board else "saved",
        }
        if compared:
            changed, problem = compared.result()
            return {**found, "stale": changed, "stale_problem": problem}
        unjudged = (
            [{"name": z["name"], "layers": z["layers"]} for z in empty if z not in stale] if stale else []
        )
        refilled = [{"name": z["name"], "layers": z["layers"]} for z in stale]
        return {**found, "refilled": refilled, "unjudged": unjudged, "open_problem": open_problem}
    except CheckError as e:
        return {"state": "failed", "problem": str(e)}
    except (OSError, KeyError, TypeError, ValueError) as e:  # a disk error or a report of an unknown shape
        return {"state": "failed", "problem": unexpected(e)}


def start(
    board_path,
    work,
    cli,
    nets,
    worker,
    spawn=subprocess.Popen,
    tool="",
    filled=(),
    open_text=None,
    open_problem="",
):
    """Starts the check in a process of its own unless the result of this very board is there or under way.
    Returns the key of the result the window must look at. `work` is <project>/em-fdtd, `worker` a script,
    `filled` the ids of the zones that hold copper in the open board (`check`), `open_text` the open board as
    KiCad hands it over (None: the saved file is judged, and `open_problem` says why)."""
    board_path = Path(board_path)
    if not board_path.is_file():
        return failed(work, "the board has not been saved")
    files = files_key(board_path, open_text)  # once: the board may be saved again at any moment
    source = "saved" if open_text is None else "open"
    key = result_key(files, nets, f"{cli}\0{tool}", filled=filled, source=source)
    out = result_path(work, key)
    out.parent.mkdir(parents=True, exist_ok=True)
    old = load(out)
    if old.get("key") == key and (old.get("state") == "done" or under_way(old, time.time())):
        return key
    write(out, result(key, "running"))
    prune(out.parent, KEEP)
    job = out.with_name(f"{key}.job.json")
    board_copy = out.with_name(f"{key}.open.kicad_pcb") if open_text is not None else None
    if board_copy:  # bytes, not text: a newline written as two characters would be another board
        board_copy.write_bytes(open_text.encode("utf-8"))
    what = {"board": str(board_path), "cli": cli, "nets": nets, "key": key, "files": files}
    what.update(filled=sorted(filled), open_board=str(board_copy) if board_copy else None)
    what["open_problem"] = open_problem
    write(job, {"schema": SCHEMA, **what})
    quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    # a session of its own: the action's process ends long before the check does
    try:
        spawn([sys.executable, str(worker), str(job)], start_new_session=True, **quiet)
    except OSError:
        for path in (job, out, board_copy):  # nobody will take it away, and it names folders of the user's
            with contextlib.suppress(OSError, AttributeError):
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
    board = job.get("open_board")
    try:
        found = check(
            job["board"],
            job["cli"],
            job["nets"],
            job["files"],
            run,
            timeout,
            job.get("filled", []),
            board,
            job.get("open_problem", ""),
        )
    finally:
        if board:  # as big as the board (83 MB on the biggest measured): not left behind
            with contextlib.suppress(OSError):
                Path(board).unlink()
    write(out, {**begun, **found})
