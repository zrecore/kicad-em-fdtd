"""Is a solver binary the build of this checkout? A stale binary once ran farm jobs for a day with an old mesh
and a missing setting, and nothing noticed. The solver now says which commit it was built from
(`emfdtd --build-info`: one line, `rev=<12 hex or unknown> dirty=<0|1>`); this module compares that with the
last commit that changed anything the solver is built from.

Pure functions: the git runner and the solver runner are injected (`run(argv, cwd)`: exit code, output), so
tests need neither a real git nor a real solver. Standard library only (scripts/solver_rev_check.py loads this
file by path, without the plugin's virtual environment).

Policy: a farm solver must be current and not dirty; a local development binary must be current but may be
dirty (uncommitted edits are what is being tested there).
"""

import hashlib
import re
import subprocess
from pathlib import Path
from typing import NamedTuple, Optional

SOLVER_PATHS = ("src", "apps", "data", "shaders", "cmake", "CMakeLists.txt", "VERSION")
BUILD_INFO = re.compile(r"^rev=([0-9a-f]{4,40}|unknown) dirty=([01])\s*$", re.MULTILINE)
REV_WIRE = re.compile(r"^([0-9a-f]{4,40}|unknown)$")
AGENT_REV_WIRE = re.compile(r"^([0-9a-f]{4,40}|unknown|source)$")
BUNDLE_INFO = re.compile(r"^rev=([0-9a-f]{4,40}) dirty=([01])\s*$", re.MULTILINE)
AGENT_PATHS = ("plugin/src/emfdtd_plugin/farm",)
MAX_HINT_REVS = 16
FIX_REBUILD = "rebuild it (cmake --build --preset release)"
# A new path, not a copy over the pinned one: an idle worker switches only when agent.json names another file,
# so a copy over the same path left it advertising the old build while it would run the new one (2026-12-10).
FIX_AGENT = (
    "then copy it to a new path beside {where} (a name with its revision) and point the agent at it: "
    "python3 plugin/tools/emfdtd_farm.py agent configure --solver NEW_PATH (an idle worker switches and "
    "reconnects at its next heartbeat; no restart)"
)


class Assessment(NamedTuple):
    ok: bool
    state: str  # current | stale | unknown | dirty | missing
    reason: str  # one sentence, with the fix
    warning: bool = False  # ok, but worth a line (a dirty local build)


def parse_build_info(text):
    """(rev, dirty) from the output of `--build-info`; (None, None) when it is not that (an older solver
    prints its usage text). rev is "unknown" when the solver was built outside a git checkout."""
    m = BUILD_INFO.search(text or "")
    if not m:
        return None, None
    return m.group(1), m.group(2) == "1"


# The second line of `--build-info` since 2026-12-29 (src/app/exit_codes.hpp): the exit statuses beyond 0, 1
# and 2 a caller may act on, ascending, comma-separated ("exits=65,73,75,77"; 77 is the card guard's STOP).
EXITS_LINE = re.compile(r"^exits=(\d{1,3}(?:,\d{1,3})*)\s*$", re.MULTILINE)
EXIT_CARD_GUARD = 77


# The third line of `--build-info` since 2026-12-30 (src/app/exit_codes.hpp, cardLinesLine): the TinyGPU card
# lines the solver prints around a run's use of the card ("card_lines=open,closed"; docs/farm.md, "An eGPU
# lost while open").
CARD_LINES_LINE = re.compile(r"^card_lines=([a-z]{1,16}(?:,[a-z]{1,16})*)\s*$", re.MULTILINE)


def parse_card_lines(text):
    """The card lines the solver names on its `card_lines=` line, as a frozenset of words ("open", "closed");
    an empty set when the output has no such line (a solver from before 2026-12-30)."""
    m = CARD_LINES_LINE.search(text or "")
    return frozenset(m.group(1).split(",")) if m else frozenset()


def parse_exits(text):
    """The exit statuses the solver names on its `exits=` line, as a frozenset of ints; an empty set when the
    output has no such line (a solver from before 2026-12-29, or one that does not know --build-info)."""
    m = EXITS_LINE.search(text or "")
    return frozenset(int(x) for x in m.group(1).split(",")) if m else frozenset()


def run_git(argv, cwd=None):
    try:
        r = subprocess.run(["git", *argv], cwd=cwd, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def run_solver(argv, cwd=None):
    try:
        r = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def default_repo():
    """The checkout this module lives in (plugin/src/emfdtd_plugin/farm/solver_rev.py), or None."""
    repo = Path(__file__).resolve().parents[4]
    return repo if (repo / ".git").exists() and (repo / "CMakeLists.txt").is_file() else None


def latest_solver_commit(repo, run=run_git):
    """The newest commit that touched a solver-affecting path (full hash), or None when git cannot say."""
    code, out = run(["log", "-1", "--format=%H", "--", *SOLVER_PATHS], str(repo))
    out = out.strip()
    return out if code == 0 and re.fullmatch(r"[0-9a-f]{40}", out) else None


def latest_agent_commit(repo, run=run_git):
    """The newest commit that touched the farm package (full hash), or None when git cannot say."""
    code, out = run(["log", "-1", "--format=%H", "--", *AGENT_PATHS], str(repo))
    out = out.strip()
    return out if code == 0 and re.fullmatch(r"[0-9a-f]{40}", out) else None


def solver_build(solver, run=run_solver):
    """(rev, dirty) the solver reports for itself, or (None, None) when it has no build info."""
    code, out = run([str(solver), "--build-info"], None)
    if code != 0:
        return None, None
    return parse_build_info(out)


def _is_current(rev, latest, repo, run):
    """True/False, or None when the revision is not in this checkout."""
    code, full = run(["rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"], str(repo))
    full = full.strip()
    if code != 0 or not re.fullmatch(r"[0-9a-f]{40}", full):
        return None
    code, _ = run(["merge-base", "--is-ancestor", latest, full], str(repo))
    return code == 0


def assess(rev, dirty, latest, run=run_git, repo=".", farm=True, where="the solver"):
    """Judge a solver that reported (rev, dirty) against `latest` (latest_solver_commit). `farm` applies the
    farm policy (a dirty build is refused); otherwise a dirty build is ok with a warning."""
    fix = FIX_REBUILD + ((", " + FIX_AGENT.format(where=where)) if farm else "")
    if rev is None:
        return Assessment(
            False,
            "missing",
            f"{where} has no build info (older than the --build-info flag): {fix}",
        )
    if rev == "unknown":
        return Assessment(
            False,
            "unknown",
            f"{where} has no known revision (built outside git, or older than --build-info): {fix}",
        )
    if latest is None:
        return Assessment(False, "unknown", "cannot tell the last solver change here (no git checkout)")
    current = _is_current(rev, latest, repo, run)
    if current is None:
        return Assessment(
            False,
            "stale",
            f"{where} was built from a commit this checkout does not have ({rev}): pull or rebuild; {fix}",
        )
    if not current:
        return Assessment(
            False,
            "stale",
            f"{where} (rev {rev}) predates the last solver change ({latest[:12]}): {fix}",
        )
    if dirty:
        if farm:
            return Assessment(
                False,
                "dirty",
                f"{where} was built with uncommitted edits (rev {rev}): commit them, then {fix}",
            )
        return Assessment(
            True, "dirty", f"{where} is current (rev {rev}) but built with uncommitted edits", warning=True
        )
    return Assessment(True, "current", f"{where} is current (rev {rev})")


def clean_wire(rev, dirty, pattern=REV_WIRE):
    """A revision as a worker reports it and the coordinator keeps it: (str, bool). Anything that is not 4 to
    40 hex digits or "unknown" counts as "unknown"."""
    rev = rev if isinstance(rev, str) and len(rev) <= 40 and pattern.match(rev) else "unknown"
    return rev, dirty is True


def clean_agent_wire(rev, dirty):
    """The same for an agent bundle: a revision, "unknown", or "source" (run from a checkout, no bundle)."""
    return clean_wire(rev, dirty, AGENT_REV_WIRE)


def bundle_root():
    """The folder above src/ when this file is in an agent bundle (plugin/src/... in a checkout)."""
    return Path(__file__).resolve().parents[3]


def agent_build(root=None):
    """(rev, dirty) of the agent bundle this code runs from, from its BUNDLE_INFO file; ("source", False) when
    there is none (run from a checkout); ("unknown", False) when the file is not well formed."""
    path = Path(root or bundle_root()) / "BUNDLE_INFO"
    try:
        text = path.read_text()
    except OSError:
        return "source", False
    m = BUNDLE_INFO.search(text)
    return (m.group(1), m.group(2) == "1") if m else ("unknown", False)


def _pin_matches(dev, pin):
    worker, _, gpu = pin.partition(":")
    if dev.get("worker") != worker:
        return False
    gpu = gpu.lower()
    return not gpu or gpu in dev.get("name", "").lower() or dev.get("uuid", "").startswith(gpu)


def _device_assessment(d, latest, run, repo):
    rev = d.get("solver_rev")
    who = d.get("worker", "?")
    if rev is None:
        return Assessment(
            False,
            "missing",
            f"{who}'s solver does not report its build (an older worker or solver): update and restart "
            "it, with a rebuilt solver",
        )
    return assess(rev, d.get("solver_dirty") is True, latest, run, repo, True, f"{who}'s solver")


def _excluded_warning(who, rev, r, allow_old):
    tail = "it may get this job (--allow-old-solver)" if allow_old else "this job will not run there"
    if r.state == "stale":
        return f"warning: {who}'s solver {rev} is stale: {tail}"
    return f"warning: {r.reason}: {tail}"


def judge_devices(devices, pin, latest, run=run_git, repo=".", allow_old=False):
    """For `submit`: (refusals, warnings, accepted). Each device dict is a row of the farm's device listing;
    a device that does not report a build (an older worker) has solver_rev missing. `accepted` is the sorted
    list of revisions of the online devices whose solver is current and clean (what the scheduler may use as
    the job's `solver_revs`). A job pinned to devices whose solver is not good is refused; an unpinned job
    warns once per excluded device and is refused only when no online device qualifies. With `allow_old`
    nothing unpinned is refused."""
    refusals, warnings, accepted = [], [], set()
    seen = set()
    online = 0
    for d in devices:
        if d.get("state") == "offline":
            continue
        online += 1
        key = (d.get("worker"), d.get("solver_rev"), d.get("solver_dirty"))
        r = _device_assessment(d, latest, run, repo)
        if r.ok:
            accepted.add(d["solver_rev"])
            continue
        if key in seen:
            continue
        seen.add(key)
        if pin:
            if _pin_matches(d, pin):
                refusals.append(r.reason)
        else:
            warnings.append(_excluded_warning(d.get("worker", "?"), d.get("solver_rev"), r, allow_old))
    if online and not accepted and not pin and not allow_old:
        refusals.append(
            "no online device has a current, clean solver: "
            + FIX_REBUILD
            + ", copy it to the device and restart its agent"
        )
    return refusals, warnings, sorted(accepted)[:MAX_HINT_REVS]


def judge_agents(devices, latest, run=run_git, repo="."):
    """Warnings (never refusals) for each online worker whose agent bundle is older than the last change to
    the farm package, or does not say. A worker run from a checkout ("source") is not judged."""
    warnings, seen = [], set()
    for d in devices:
        who = d.get("worker", "?")
        if d.get("state") == "offline" or who in seen:
            continue
        seen.add(who)
        rev = d.get("agent_rev")
        if rev is None or rev == "unknown":
            warnings.append(f"warning: {who}'s agent bundle unknown (older than build reporting): update it")
        elif rev != "source" and latest is not None:
            current = _is_current(rev, latest, repo, run)
            if current is None or not current:
                warnings.append(
                    f"warning: {who}'s agent bundle (rev {rev}) predates the last change to the farm "
                    f"package ({latest[:12]}): update it"
                )
    return warnings


def code_digest(folder=None) -> Optional[str]:
    """sha256 (hex) of a package's Python files, names and contents in name order (default: the farm package):
    what a long-lived process loaded at start, to compare with the files on disk later (docs/lessons.md 11).
    It sees an edit, a pull and a dirty tree alike, which a commit hash does not. None when unreadable."""
    folder = Path(folder) if folder else Path(__file__).resolve().parent
    h = hashlib.sha256()
    try:
        for p in sorted(folder.glob("*.py")):
            h.update(p.name.encode() + b"\0" + p.read_bytes() + b"\0")
    except OSError:
        return None
    return h.hexdigest()


def coordinator_warning(reply) -> str:
    """The warning `queue` and `submit` print when a status reply says the coordinator's files changed after
    it started (it still runs the code it loaded then), or ""."""
    info = (reply or {}).get("coordinator") or {}
    if info.get("code_changed") is not True:
        return ""
    return (
        "warning: the coordinator runs older code than its files on disk (they changed after it started): "
        "restart it when nothing runs, or new clients and fixes do not reach it (docs/lessons.md 11)"
    )


def agent_label(rev: Optional[str], dirty) -> str:
    """The text `queue` prints for a worker's agent bundle."""
    if not rev or rev == "unknown":
        return "agent unknown"
    return f"agent {rev}" + (" (dirty)" if dirty else "")


def label(rev: Optional[str], dirty) -> str:
    """The text `queue` prints next to a device."""
    if not rev or rev == "unknown":
        return "solver unknown"
    return f"solver {rev}" + (" (dirty)" if dirty else "")
