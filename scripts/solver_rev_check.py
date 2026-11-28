#!/usr/bin/env python3
"""Is each emfdtd binary built from the current solver sources?

  solver_rev_check.py [--repo DIR] [--allow-dirty] BIN [BIN...]   check these binaries
  solver_rev_check.py --agent                                      check the farm agent's pinned solver

A binary is current when its `--build-info` revision is the last commit that changed the solver
(src apps data shaders cmake CMakeLists.txt VERSION) or a descendant of it. A dirty build (uncommitted edits)
passes for local binaries with --allow-dirty and never for the farm agent's solver. Exit 1 if any fails.
Standard library only: the logic is plugin/src/emfdtd_plugin/farm/solver_rev.py, loaded by path.
"""

import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_module():
    path = ROOT / "plugin" / "src" / "emfdtd_plugin" / "farm" / "solver_rev.py"
    spec = importlib.util.spec_from_file_location("solver_rev", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["solver_rev"] = mod
    spec.loader.exec_module(mod)
    return mod


def farm_home():
    override = os.environ.get("EMFDTD_FARM_HOME")
    if override:
        return Path(override)
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", str(Path.home()))) / "emfdtd" / "farm"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "emfdtd" / "farm"
    return Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "emfdtd" / "farm"


def check_one(sr, binary, latest, repo, farm):
    if not Path(binary).is_file():
        return False, f"MISSING {binary}: no such file (build it first)"
    rev, dirty = sr.solver_build(binary)
    a = sr.assess(rev, dirty, latest, repo=str(repo), farm=farm, where=str(binary))
    if not a.ok:
        return False, f"{a.state.upper()} {a.reason}"
    return True, f"{'ok (dirty)' if a.warning else 'ok'} {a.reason}"


def agent_solver():
    """The solver pinned in agent.json, or None when the agent is not configured here."""
    path = farm_home() / "agent.json"
    if not path.is_file():
        return None, path
    try:
        solver = json.loads(path.read_text()).get("solver")
    except (OSError, ValueError, AttributeError):
        return "", path
    return solver or "", path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--repo", default=str(ROOT), help="the git checkout to compare with (default: this one)")
    ap.add_argument("--allow-dirty", action="store_true", help="a build with uncommitted edits is ok")
    ap.add_argument("--agent", action="store_true", help="check the farm agent's pinned solver (agent.json)")
    ap.add_argument("binaries", nargs="*", metavar="BIN")
    args = ap.parse_args(argv)
    if not args.binaries and not args.agent:
        ap.error("give one or more binaries, or --agent")
    sr = load_module()
    latest = sr.latest_solver_commit(args.repo)
    if latest is None:
        print(f"solver_rev_check: cannot read the git history of {args.repo}", file=sys.stderr)
        return 1
    targets = [(b, args.allow_dirty) for b in args.binaries]
    if args.agent:
        solver, path = agent_solver()
        if solver is None:
            print(f"skipped: no farm agent is configured here ({path} does not exist)")
        elif not solver:
            print(f"agent.json has no solver ({path}): run python3 plugin/tools/emfdtd_farm.py agent configure")
            return 1
        else:
            targets.append((solver, False))
    failed = False
    for binary, allow_dirty in targets:
        ok, line = check_one(sr, binary, latest, args.repo, farm=not allow_dirty)
        print(line)
        failed = failed or not ok
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
