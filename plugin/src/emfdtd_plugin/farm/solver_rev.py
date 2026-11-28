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

import re
import subprocess
from pathlib import Path
from typing import NamedTuple, Optional

SOLVER_PATHS = ("src", "apps", "data", "shaders", "cmake", "CMakeLists.txt", "VERSION")
BUILD_INFO = re.compile(r"^rev=([0-9a-f]{4,40}|unknown) dirty=([01])\s*$", re.MULTILINE)
REV_WIRE = re.compile(r"^([0-9a-f]{4,40}|unknown)$")
FIX_REBUILD = "rebuild it (cmake --build --preset release)"
FIX_AGENT = (
    "then copy it over {where} and restart the agent: python3 plugin/tools/emfdtd_farm.py agent restart"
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


def clean_wire(rev, dirty):
    """A revision as a worker reports it and the coordinator keeps it: (str, bool). Anything that is not 4 to
    40 hex digits or "unknown" counts as "unknown"."""
    rev = rev if isinstance(rev, str) and len(rev) <= 40 and REV_WIRE.match(rev) else "unknown"
    return rev, dirty is True


def _pin_matches(dev, pin):
    worker, _, gpu = pin.partition(":")
    if dev.get("worker") != worker:
        return False
    gpu = gpu.lower()
    return not gpu or gpu in dev.get("name", "").lower() or dev.get("uuid", "").startswith(gpu)


def judge_devices(devices, pin, latest, run=run_git, repo="."):
    """For `submit`: (refusals, warnings) over the online devices the job could run on (all, or the pinned
    ones). Each device dict is a row of the farm's device listing. A device that does not report a build
    (an older worker) has solver_rev missing."""
    refusals, warnings = [], []
    seen = set()
    for d in devices:
        if d.get("state") == "offline" or (pin and not _pin_matches(d, pin)):
            continue
        rev = d.get("solver_rev")
        key = (d.get("worker"), rev, d.get("solver_dirty"))
        if key in seen:
            continue
        seen.add(key)
        who = d.get("worker", "?")
        if rev is None:
            r = Assessment(
                False,
                "missing",
                f"{who}'s solver does not report its build (an older worker or solver): update and restart "
                "it, with a rebuilt solver",
            )
        else:
            r = assess(rev, d.get("solver_dirty") is True, latest, run, repo, True, f"{who}'s solver")
        if r.ok:
            continue
        if pin:
            refusals.append(r.reason)
        elif r.state == "stale":
            warnings.append(
                f"warning: {who}'s solver {rev} predates the last solver change {latest[:12]}; "
                "it may get this job"
            )
        else:
            warnings.append(f"warning: {r.reason}; it may get this job")
    return refusals, warnings


def label(rev: Optional[str], dirty) -> str:
    """The text `queue` prints next to a device."""
    if not rev or rev == "unknown":
        return "solver unknown"
    return f"solver {rev}" + (" (dirty)" if dirty else "")
