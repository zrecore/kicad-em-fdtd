#!/usr/bin/env python3
"""The plan of `scripts/check.sh --changed`: which suites the changed files can affect (the user, 2026-12-30:
"Full testing should be done when we are going to push to github ... not while we are iterating quickly").
It is never a merge gate: the full `scripts/check.sh [--gpu]` runs once per pull request before it merges, and
for releases and solver re-pins (CLAUDE.md, Coding standards, "Test tiers").

Changed files: everything that differs from the merge base with origin/develop (else origin/main),
committed or not, plus untracked files that are not ignored; a deleted file counts, a rename counts both
paths. No merge base, or a git failure, means everything changed. Each file adds the suites of every rule
in scripts/check_changed.json that it matches (data, not code: the project's no-hard-coding rule); a file
that no rule knows runs the full check, so a missing rule costs time and never hides a failure.

  check_plan.py plan [--gpu] [--out PLAN.json]   the plan: shell assignments on stdout (check.sh evals
                                                 them), the report on stderr, the whole plan in PLAN.json
  check_plan.py report PLAN.json                 the report again (check.sh prints it before its last line)
  check_plan.py files PLAN.json format           the changed C++ files to format, NUL-separated
  check_plan.py final PLAN.json [--skipped SUITE]...   the last line of a passing run
  check_plan.py --selftest                       planted file lists against the suites they must run
Exit status: 0, 1 when the self-test fails, 2 for a usage error (--fast with --changed among them).
Python 3.9 compatible, standard library only, run with python3 -I.
"""

import argparse
import functools
import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
MAPPING = HERE / "check_changed.json"
CHECK_SH = HERE / "check.sh"
# The bases tried in order, as check.sh --fast and scripts/doc_check.py --changed do: work happens on develop,
# main holds releases only (the user, 2026-12-26)
BASES = ("origin/develop", "origin/main")
# The same refusal text in check.sh and here; the self-test looks for this phrase in both
FAST_REFUSED = (
    "--changed and --fast cannot be combined: --changed already leaves out the slow suite and every suite "
    "the changes cannot affect (use one or the other)"
)
NOT_A_GATE = "not a merge gate; run scripts/check.sh [--gpu] before merging"
# The first words of a passing --changed run's last line. Never "check: ok": the full gate's lines are "check:
# ok" and "check: ok (fast: ...)", and a merge command that looks for either (exactly or as a prefix) must not
# accept a --changed run; the self-test runs check.sh in a sandbox and compares the real lines
CHANGED_OK = "check --changed: ok"
# How many triggering files the report names per suite before it says "and N more"
REPORT_TRIGGERS = 3
# How many files no rule matches the full-check line names (the coordinator, 2026-12-30: "first few")
UNKNOWN_SHOWN = 5


def load_mapping(path=MAPPING):
    """The rules, suites and gate parts of scripts/check_changed.json, as a dict."""
    return json.loads(pathlib.Path(path).read_text())


@functools.cache
def glob_regex(glob):
    """The compiled regular expression of a mapping glob: '*' and '?' stay inside one folder, '**/' is any
    number of folders (none included), a trailing '/**' is everything below, a bare '**' is everything.
    fnmatch is not used because its '*' crosses '/' and it has no '**'."""
    out, i = [], 0
    while i < len(glob):
        if glob == "**":
            out.append(".*")
            i = len(glob)
        elif glob.startswith("**/", i):
            out.append("(?:[^/]+/)*")
            i += 3
        elif glob.startswith("/**", i) and i + 3 == len(glob):
            out.append("/.+")
            i += 3
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        elif glob[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    return re.compile("".join(out))


def glob_matches(glob, path):
    """Whether `path` (relative to the checkout, '/'-separated) matches `glob` as a whole."""
    return glob_regex(glob).fullmatch(path) is not None


def matching_rules(path, mapping):
    """The rules of `mapping` that `path` matches (a glob and no except), in mapping order."""
    return [
        r
        for r in mapping["rules"]
        if any(glob_matches(g, path) for g in r["globs"])
        and not any(glob_matches(g, path) for g in r.get("except", []))
    ]


def _git(repo, *args):
    """git in `repo` with no GIT_* variable of the caller (one could point it at another tree); a
    CompletedProcess, never raises for git's own status."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, env=env)


def merge_base(repo=ROOT):
    """The merge base of HEAD with the first of BASES that has one, or None (a shallow clone, no remote)."""
    for ref in BASES:
        r = _git(repo, "merge-base", "HEAD", ref)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    return None


def changed_files(repo=ROOT):
    """The sorted changed files of `repo`: differing from the merge base (committed, staged or not, deleted;
    --no-renames so a rename gives both paths) plus untracked files that are not ignored. None when there is
    no merge base or git fails, which the plan reads as "everything changed"."""
    base = merge_base(repo)
    if base is None:
        return None
    diff = _git(repo, "diff", "--name-only", "--no-renames", "-z", base, "--")
    others = _git(repo, "ls-files", "--others", "--exclude-standard", "-z")
    if diff.returncode != 0 or others.returncode != 0:
        return None
    return sorted({f for f in (diff.stdout + "\0" + others.stdout).split("\0") if f})


def _has_marker(root, path, marker):
    """Whether the file `path` under `root` contains `marker` (False when it cannot be read)."""
    try:
        return marker in (root / path).read_text(errors="replace")
    except OSError:
        return False


def _per_file(spec, path, root, exists):
    """Whether a per-file suite applies to this file: format needs the file to exist; a self-test needs the
    file, its marker, and no other step already running it."""
    kind = spec["per_file"]
    if kind == "format":
        return exists(path)
    if kind == "selftest_marker":
        covered = spec.get("covered_elsewhere", [])
        return path not in covered and exists(path) and _has_marker(root, path, spec["marker"])
    raise ValueError(f"unknown per_file kind {kind!r} in the mapping")


def _new_plan(files, gpu):
    """An empty plan for these files."""
    return {
        "full": False,
        "full_why": "",
        "files": files,
        "gpu": gpu,
        "gpu_left_out": False,
        "suites": {},
        "steps": [],
        "ctest_labels": [],
        "build": False,
        "release": False,
        "format_files": [],
        "selftest_scripts": [],
        "changed": [],
        "unknown": [],
        "reminders": [],
    }


def _apply_rules(plan, files, mapping, root, exists):
    """Adds the suites of every rule each file matches; returns the files no known rule matches. A path with
    white space is unknown: check.sh hands per-file lists over as words."""
    catalog, unknown, names = mapping["suites"], [], set()
    for f in files:
        rules = matching_rules(f, mapping)
        if re.search(r"\s", f) or not any(r.get("known", True) for r in rules):
            unknown.append(f)
            continue
        for r in rules:
            if r.get("known", True):
                names.add(r["name"])
            if r.get("reminder") and r["reminder"] not in plan["reminders"]:
                plan["reminders"].append(r["reminder"])
            gpu_note = r.get("reminder_unless_gpu")
            if gpu_note and not plan["gpu"] and gpu_note not in plan["reminders"]:
                plan["reminders"].append(gpu_note)
            for s in r["suites"]:
                spec = catalog[s]
                if "per_file" in spec:
                    if not _per_file(spec, f, root, exists):
                        continue
                    key = "format_files" if spec["per_file"] == "format" else "selftest_scripts"
                    if f not in plan[key]:
                        plan[key].append(f)
                if spec.get("gpu_only") and not plan["gpu"]:
                    plan["gpu_left_out"] = True
                    continue
                plan["suites"].setdefault(s, []).append({"file": f, "rule": r["name"], "reason": r["reason"]})
    plan["changed"] = [n for n in dict.fromkeys(r["name"] for r in mapping["rules"]) if n in names]
    return unknown


def _close(plan, mapping):
    """Adds what the planned suites need, drops what a planned suite replaces, and derives the steps and the
    cpp step's parameters, all in the mapping's order (check.sh's)."""
    catalog = mapping["suites"]
    todo = list(plan["suites"])
    while todo:
        s = todo.pop()
        for n in catalog[s].get("needs", []):
            if n not in plan["suites"]:
                plan["suites"][n] = [{"file": "", "rule": f"needed by {s}", "reason": catalog[s]["what"]}]
                todo.append(n)
    for s in list(plan["suites"]):
        plan["suites"].pop(catalog[s].get("replaces", ""), None)
    plan["suites"] = {s: plan["suites"][s] for s in catalog if s in plan["suites"]}
    plan["steps"] = list(dict.fromkeys(catalog[s]["step"] for s in plan["suites"]))
    plan["ctest_labels"] = [catalog[s]["ctest_label"] for s in plan["suites"] if "ctest_label" in catalog[s]]
    plan["build"] = "build" in plan["suites"]
    plan["release"] = any(catalog[s].get("release") for s in plan["suites"])
    plan["format_files"].sort()
    plan["selftest_scripts"].sort()


def make_plan(files, mapping, gpu=False, root=ROOT, exists=None):
    """The plan for these changed files (None: no merge base, so everything): which suites run, each with the
    files and rules that triggered it, the steps check.sh runs, and their parameters. `exists(path)` tells a
    deleted file from a present one (default: under `root`). A file no rule knows, or a rule naming the suite
    "full", makes the plan full: check.sh then runs its full path."""
    exists = exists or (lambda p: (root / p).is_file())
    plan = _new_plan(files, gpu)
    if files is None:
        plan["full"] = True
        plan["full_why"] = (
            f"no merge base with {' or '.join(BASES)} (or git failed): every file counts as changed"
        )
        return plan
    for s in mapping["always"]:
        plan["suites"][s] = [{"file": "", "rule": "always on", "reason": mapping["suites"][s]["what"]}]
    unknown = _apply_rules(plan, files, mapping, root, exists)
    plan["unknown"] = unknown
    if unknown:
        plan["full"] = True
        plan["full_why"] = (
            f"{len(unknown)} file(s) match no rule in scripts/check_changed.json (first few: "
            f"{', '.join(unknown[:UNKNOWN_SHOWN])}): running the full check. "
            "Add a rule to make --changed cheaper."
        )
    elif "full" in plan["suites"]:
        t = plan["suites"]["full"][0]
        plan["full"] = True
        plan["full_why"] = f"{t['file']} runs the full check (rule {t['rule']}: {t['reason']})"
    _close(plan, mapping)
    return plan


def _part_ran(part, plan):
    """Whether a gate part ran: one of its suites is planned and, for a part that names one script
    ("selftest_script"), that script's own self-test is among the planned ones (another script's does not
    stand in for it)."""
    if not set(part["suites"]) & set(plan["suites"]):
        return False
    script = part.get("selftest_script")
    return script is None or script in plan["selftest_scripts"]


def final_line(plan, mapping, skipped_suites=()):
    """The last line of a passing --changed run: what changed, which parts of the full gate did not run, what
    was SKIPPED at run time, and that it is not the merge gate. `skipped_suites` names planned suites that
    skipped whole (shown by their gate part, e.g. "plugin" as "plugin suite") or, for a part of a suite, a
    label shown as given (check.sh passes "helper ruff" when only the helper's lint had no venv: its pytest
    still ran)."""
    ran = set(plan["suites"])
    gone = [g["name"] for g in mapping["gate_parts"] if not _part_ran(g, plan)]
    skipped = []
    for s in dict.fromkeys(skipped_suites):
        if s in mapping["suites"]:
            skipped += [g["name"] for g in mapping["gate_parts"] if s in g["suites"] and s in ran]
        else:
            skipped.append(s)
    changed = ", ".join(plan["changed"]) or "nothing"
    text = f"{CHANGED_OK} (changed: {changed}; skipped: {', '.join(gone) or 'nothing'}"
    if skipped:
        text += f"; SKIPPED: {', '.join(skipped)}"
    return text + ") — " + NOT_A_GATE


def report(plan, mapping):
    """The human plan: each suite that runs with the files and rules that triggered it, what is left out, and
    any reminder."""
    if plan["full"] and plan.get("unknown"):
        return plan["full_why"]  # the line for files no rule matches, as it stands
    if plan["full"]:
        return f"check.sh --changed: the FULL check runs: {plan['full_why']}"
    lines = [f"check.sh --changed: {len(plan['files'])} changed file(s); suites that run, and why:"]
    for s, why in plan["suites"].items():
        lines.append(f"  {s}: {mapping['suites'][s]['what']}")
        for t in why[:REPORT_TRIGGERS]:
            src = f"{t['file']} (rule {t['rule']}: {t['reason']})" if t["file"] else f"{t['rule']}"
            lines.append(f"      because {src}")
        if len(why) > REPORT_TRIGGERS:
            lines.append(f"      and {len(why) - REPORT_TRIGGERS} more")
    if plan["gpu_left_out"]:
        lines.append("  the GPU suite would run with --gpu")
    gone = [g["name"] for g in mapping["gate_parts"] if not _part_ran(g, plan)]
    lines.append(f"  not run (the full check runs them): {', '.join(gone) or 'nothing'}")
    lines.extend(f"  reminder: {m}" for m in plan["reminders"])
    return "\n".join(lines)


def junit_ran(junit, name_part):
    """Whether the junit XML file `junit` has a test case whose name contains `name_part` and that ran and
    passed (no skipped, failure or error child). False for a missing or unreadable file: a scenario that skips
    where no solver is built must not pass for one that ran."""
    import xml.etree.ElementTree as ET

    try:
        cases = ET.parse(junit).getroot().iter("testcase")
    except (OSError, ET.ParseError):
        return False
    bad = ("skipped", "failure", "error")
    return any(name_part in c.get("name", "") and not any(c.find(b) is not None for b in bad) for c in cases)


def shell_assignments(plan):
    """The variables check.sh evals: PLAN_FULL, PLAN_STEPS, PLAN_BUILD, PLAN_RELEASE, PLAN_CTEST_LABELS (an
    alternation for ctest -L) and PLAN_SELFTESTS, each value quoted for the shell."""
    values = {
        "PLAN_FULL": "1" if plan["full"] else "0",
        "PLAN_STEPS": " ".join(plan["steps"]),
        "PLAN_BUILD": "1" if plan["build"] else "0",
        "PLAN_RELEASE": "1" if plan["release"] else "0",
        "PLAN_CTEST_LABELS": "|".join(plan["ctest_labels"]),
        "PLAN_SELFTESTS": " ".join(plan["selftest_scripts"]),
    }
    return "".join(f"{k}={shlex.quote(v)}\n" for k, v in values.items())


def main(argv):
    """Command line (see the module docstring); returns the exit status."""
    if argv[:1] == ["--selftest"]:
        return selftest()
    ap = argparse.ArgumentParser(prog="check_plan.py", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--gpu", action="store_true")
    p.add_argument("--fast", action="store_true", help="refused: --changed and --fast cannot be combined")
    p.add_argument("--out")
    sub.add_parser("report").add_argument("plan_file")
    f = sub.add_parser("files")
    f.add_argument("plan_file")
    f.add_argument("kind", choices=["format"])
    j = sub.add_parser("junit-ran")
    j.add_argument("junit")
    j.add_argument("suite")
    fl = sub.add_parser("final")
    fl.add_argument("plan_file")
    fl.add_argument("--skipped", action="append", default=[])
    a = ap.parse_args(argv)
    mapping = load_mapping()
    if a.cmd == "plan":
        if a.fast:
            print(f"check_plan: {FAST_REFUSED}", file=sys.stderr)
            return 2
        plan = make_plan(changed_files(ROOT), mapping, gpu=a.gpu)
        if a.out:
            pathlib.Path(a.out).parent.mkdir(parents=True, exist_ok=True)
            pathlib.Path(a.out).write_text(json.dumps(plan, indent=1) + "\n")
        print(report(plan, mapping), file=sys.stderr)
        sys.stdout.write(shell_assignments(plan))
        return 0
    if a.cmd == "junit-ran":
        name = mapping["suites"][a.suite]["must_run"]
        if junit_ran(a.junit, name):
            return 0
        print(
            f"check_plan: {a.junit} shows no test case {name}* that ran and passed (skipped?)",
            file=sys.stderr,
        )
        return 1
    plan = json.loads(pathlib.Path(a.plan_file).read_text())
    if a.cmd == "report":
        print(report(plan, mapping))
    elif a.cmd == "files":
        if not plan["format_files"]:
            print(
                "check_plan: format was planned but no file is listed: nothing would be checked",
                file=sys.stderr,
            )
            return 1
        sys.stdout.write("".join(p + "\0" for p in plan["format_files"]))
    else:
        print(final_line(plan, mapping, a.skipped))
    return 0


def _plan(m, files, **kw):
    """make_plan with every planted file taken to exist unless `exists` says otherwise."""
    kw.setdefault("exists", lambda p: True)
    return make_plan(files, m, **kw)


def _suites(p):
    """The set of suites a plan runs."""
    return set(p["suites"])


def _case_globs(m):
    """'*' stays in one folder, '**/' spans any number (none included), a trailing '/**' is all below."""
    yes = [
        ("scripts/**/*.sh", "scripts/check.sh"),
        ("scripts/**/*.sh", "scripts/tinygpu/setup.sh"),
        ("**/*.md", "README.md"),
        ("**/*.md", "docs/a/b.md"),
        ("src/**", "src/a/b.cpp"),
        ("scripts/ui_*_check.sh", "scripts/ui_farm_check.sh"),
        ("VERSION", "VERSION"),
    ]
    no = [
        ("scripts/*.py", "scripts/gerber/gerber.py"),
        ("src/**", "srcx/a.cpp"),
        ("VERSION", "plugin/VERSION"),
        ("docs/**", "docs"),
        ("*.md", "docs/a.md"),
        ("scripts/ui_*_check.sh", "scripts/ui/x_check.sh"),
    ]
    for g, p in yes:
        assert glob_matches(g, p), f"{g} should match {p}"
    for g, p in no:
        assert not glob_matches(g, p), f"{g} should not match {p}"
    p = _plan(m, ["src/fdtd_tg/py/tinygpu_helper/server.py"])
    assert "ctest_cpu" not in _suites(p), "the C++ rule's except should leave the helper package out"


def _case_every_rule(m):
    """Each rule: a reason, known suites, and its example matches it and plans its suites (with --gpu)."""
    for r in m["rules"]:
        assert r.get("reason"), f"rule {r['name']} has no reason"
        for s in r["suites"]:
            assert s in m["suites"], f"rule {r['name']}: unknown suite {s}"
        assert r in matching_rules(r["example"], m), f"{r['example']} should match rule {r['name']}"
        p = make_plan([r["example"]], m, gpu=True)
        missing = [s for s in r["suites"] if s not in _suites(p) and s != "full"]
        assert not missing or p["full"], f"rule {r['name']} ({r['example']}): {missing} not planned"


def _case_solver_cpp(m):
    """A solver source: build, CPU and tg_ref ctest, window checks, the plugin test that dry-runs the release
    solver (test_farm_preflight.py), tidy, format; GPU only with --gpu; not the whole plugin suite."""
    p = _plan(m, ["src/fdtd/solver.cpp"])
    assert not p["full"]
    need = {"build", "ctest_cpu", "ctest_tg_ref", "ui", "plugin_solver", "tidy", "format"}
    assert need <= _suites(p), f"missing {need - _suites(p)}"
    assert not {"plugin", "helper", "gpu"} & _suites(p), _suites(p)
    assert p["ctest_labels"] == ["cpu", "tg_ref"], p["ctest_labels"]
    assert p["format_files"] == ["src/fdtd/solver.cpp"], p["format_files"]
    assert "gpu" in _plan(m, ["src/fdtd/solver.cpp"], gpu=True)["steps"]


def _case_test_cpp(m):
    """A C++ test: build, ctest, format; no tidy (not under src/ or apps/), no window checks."""
    p = _plan(m, ["tests/cpu/build_info_test.cpp"])
    assert {"build", "ctest_cpu", "format"} <= _suites(p), _suites(p)
    assert not {"tidy", "ui"} & _suites(p), _suites(p)


def _case_helper(m):
    """The helper package: its suite, the build and tg_ref ctest; not tests_cpu, the window or C++ lints."""
    p = _plan(m, ["src/fdtd_tg/py/tinygpu_helper/server.py"])
    assert {"helper", "build", "ctest_tg_ref"} <= _suites(p), _suites(p)
    assert not {"ctest_cpu", "ui", "format", "tidy"} & _suites(p), _suites(p)
    assert p["ctest_labels"] == ["tg_ref"], p["ctest_labels"]


def _case_plugin(m):
    """A plugin file: the plugin suite and the Linux container reminder; no C++ build."""
    p = _plan(m, ["plugin/src/emfdtd_plugin/geometry.py"])
    assert "plugin" in _suites(p) and "build" not in _suites(p), _suites(p)
    assert any("plugin_linux_check.sh" in m for m in p["reminders"]), p["reminders"]


def _case_data(m):
    """data/: the solver, the window, the plugin and the helper all read it."""
    p = _plan(m, ["data/fab_profiles.json"])
    assert {"build", "ctest_cpu", "ui", "plugin", "helper"} <= _suites(p), _suites(p)
    assert "plugin_solver" not in _suites(p), "the whole plugin suite already runs test_farm_preflight.py"


def _case_window_check(m):
    """A window check script: the release build and window checks, not the ci build."""
    p = _plan(m, ["scripts/ui_farm_check.sh"])
    assert "ui" in _suites(p) and p["release"] and not p["build"], (_suites(p), p["release"], p["build"])


def _case_shell(m):
    """A shell script nothing else runs: the always-on lints only (shell_lint among them)."""
    p = _plan(m, ["scripts/fuzz.sh"])
    assert _suites(p) == set(m["always"]), _suites(p)


def _case_script_selftest(m):
    """A changed script with a --selftest runs it; one without does not."""
    assert _plan(m, ["scripts/mesh_compare.py"])["selftest_scripts"] == ["scripts/mesh_compare.py"]
    p = _plan(m, ["scripts/make_golden.py"])
    assert p["selftest_scripts"] == [] and "script_selftest" not in _suites(p), p["selftest_scripts"]


def _case_unknown(m):
    """A path no rule knows runs everything, named in the reason; so does .gitignore. The report's first line
    says how many files no rule matches, names the first few and asks for a rule (a missing rule costs time,
    never safety, so it is a line, not a failure)."""
    for f in ("mystery/new.txt", ".gitignore"):
        p = _plan(m, ["docs/PLAN.md", f])
        assert p["full"] and f in p["full_why"], (f, p["full"], p["full_why"])
    files = [f"mystery/{i}.txt" for i in range(7)]
    got = report(_plan(m, ["docs/PLAN.md", *files]), m).split("\n")[0]
    want = (
        "7 file(s) match no rule in scripts/check_changed.json (first few: mystery/0.txt, mystery/1.txt, "
        "mystery/2.txt, mystery/3.txt, mystery/4.txt): running the full check. Add a rule to make --changed "
        "cheaper."
    )
    assert got == want, f"\n got: {got}\nwant: {want}"


def _case_no_base(m):
    """No merge base: everything."""
    p = make_plan(None, m)
    assert p["full"] and "merge base" in p["full_why"], p["full_why"]


def _case_nothing_changed(m):
    """No change at all: the always-on steps, in check.sh's order."""
    p = _plan(m, [])
    assert not p["full"] and _suites(p) == set(m["always"]), _suites(p)
    order = [m["suites"][s]["step"] for s in m["suites"]]
    assert p["steps"] == sorted(p["steps"], key=order.index), p["steps"]


def _case_docs_only(m):
    """Docs only: the always-on lints and nothing else."""
    p = _plan(m, ["docs/PLAN.md", "README.md", ".claude/skills/antenna-debug/SKILL.md"])
    assert not p["full"] and _suites(p) == set(m["always"]), _suites(p)


def _case_standards_copy(m):
    """The shared standard (CODING-STANDARDS.md G-5): the copy, its enforcement map and the copy check each
    plan the copy check with that file named among its triggers, never the full check; the check is always on
    too, so a docs-only run still compares the copy with its pinned SHA-256; and its self-test runs in that
    step only, not a second time as a changed script's."""
    for f in ("CODING-STANDARDS.md", "docs/standards-enforcement.md", "scripts/standards_copy_check.py"):
        p = _plan(m, [f])
        assert not p["full"], (f, p["full_why"])
        assert any(t["file"] == f for t in p["suites"].get("standards_copy", [])), (f, p["suites"])
        assert p["selftest_scripts"] == [], (f, p["selftest_scripts"])
    assert "standards_copy" in m["always"], m["always"]


def _case_changelog(m):
    """CHANGELOG.md names version.sh check among its triggers."""
    p = _plan(m, ["CHANGELOG.md"])
    assert any(t["file"] == "CHANGELOG.md" for t in p["suites"]["version"]), p["suites"]["version"]


def _case_mapping_files(m):
    """The check's own files run its self-tests; the two that decide every suite's verdict and environment
    (test_counts.py, check_env.sh) run the full check."""
    for f in ("scripts/check_changed.json", "scripts/check_plan.py", "scripts/check.sh"):
        assert "selftests" in _suites(_plan(m, [f])), f
    for f in ("scripts/test_counts.py", "scripts/check_env.sh"):
        assert _plan(m, [f])["full"], f


def _case_review_rules(m):
    """The review's rules (2026-12-30): the helper builds the TinyGPU kernels and their shared header; the
    build files change compile_commands.json, so tidy; test_counts.json's allowed skips cover the GPU labels;
    the plugin package's __init__ files load with solver_rev.py; a shader change without --gpu reminds."""
    for f in ("src/fdtd_tg/kernels/fdtd_step.cu", "src/shared/fdtd_params.h"):
        assert {"helper", "ctest_tg_ref"} <= _suites(_plan(m, [f])), f
    for f in ("CMakeLists.txt", "cmake/BuildRev.cmake", "CMakePresets.json"):
        assert "tidy" in _suites(_plan(m, [f])), f
    assert "gpu" in _suites(_plan(m, ["scripts/test_counts.json"], gpu=True))
    for f in ("plugin/src/emfdtd_plugin/__init__.py", "plugin/src/emfdtd_plugin/farm/__init__.py"):
        assert "ctest_cpu" in _suites(_plan(m, [f])), f
    want = "shaders changed: run --changed --gpu, or the full gate, to execute them"
    assert want in _plan(m, ["shaders/copy.comp"])["reminders"]
    assert want not in _plan(m, ["shaders/copy.comp"], gpu=True)["reminders"]


def _case_deleted(m):
    """A deleted C++ file still counts (build and tests) but is not handed to clang-format."""
    p = _plan(m, ["src/fdtd/gone.cpp"], exists=lambda f: False)
    assert "build" in _suites(p) and "format" not in _suites(p) and p["format_files"] == [], _suites(p)


def _case_final_line(m):
    """The final line says what changed, what was skipped and that it is not the merge gate."""
    p = _plan(m, ["plugin/src/emfdtd_plugin/geometry.py", "scripts/fuzz.sh"])
    want = (
        "check --changed: ok (changed: plugin, scripts; skipped: C++ build, CPU ctest, TinyGPU reference "
        "ctest, release build and window checks, slow suite, GPU, clang-tidy, clang-format, doc_check of "
        "every file, revision check of build/ci, revision check of build/release, test_counts --selftest, "
        "helper suite, antenna self-test, Gerber self-tests, Eagle self-test, NanoVNA self-test, "
        "port_record self-test) — not a merge gate; run scripts/check.sh [--gpu] before merging"
    )
    got = final_line(p, m)
    assert got == want, f"\n got: {got}\nwant: {want}"
    got = final_line(p, m, skipped_suites=["plugin", "helper ruff"])
    assert "SKIPPED: plugin suite, helper ruff)" in got and "not a merge gate" in got, got
    p = _plan(m, ["src/fdtd_tg/py/tinygpu_helper/server.py"])
    got = final_line(p, m, skipped_suites=["helper ruff"])
    assert "SKIPPED: helper ruff)" in got and "helper suite" not in got, got
    got = final_line(_plan(m, ["scripts/mesh_compare.py"]), m)
    assert "port_record self-test" in got, "another script's self-test does not stand in for port_record's"
    got = final_line(_plan(m, ["scripts/port_record.py"]), m)
    assert "port_record self-test" not in got and "antenna self-test" in got, got


def _case_fast_refused(m):
    """--changed --fast is refused by the planner and by check.sh itself, before anything runs."""
    err = subprocess.run(
        [sys.executable, "-I", str(HERE / "check_plan.py"), "plan", "--fast"],
        capture_output=True,
        text=True,
    )
    assert err.returncode == 2 and "--changed and --fast" in err.stderr, (err.returncode, err.stderr)
    r = subprocess.run(["sh", str(CHECK_SH), "--changed", "--fast"], capture_output=True, text=True)
    assert r.returncode == 2 and "--changed and --fast" in r.stderr, (r.returncode, r.stderr)
    r = subprocess.run(["sh", str(CHECK_SH), "--dry-run"], capture_output=True, text=True)
    assert r.returncode == 2 and "--dry-run needs --changed" in r.stderr, (r.returncode, r.stderr)


def _scratch_git(repo, *args):
    """Runs git in the scratch repository with a fixed identity, no hooks or signing, and none of the caller's
    GIT_* variables (a GIT_DIR from a git hook would point every scratch commit at that repository); its
    stdout."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    cfg = [
        "-c",
        "user.name=selftest",
        "-c",
        "user.email=selftest@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "init.defaultBranch=work",
    ]
    return subprocess.run(
        ["git", *cfg, *args], cwd=repo, capture_output=True, text=True, check=True, env=env
    ).stdout


def _case_git(m):
    """Committed, uncommitted, untracked, deleted and renamed (both paths) files count; ignored ones and
    files unchanged since the merge base do not; no origin/develop or origin/main means no base (None)."""
    work = ROOT / "build" / "check-plan-selftest"
    shutil.rmtree(work, ignore_errors=True)  # this function's own folder, made fresh each run
    repo = work / "repo"
    repo.mkdir(parents=True)
    _scratch_git(repo, "init", "-q")
    files = {
        ".gitignore": "ignored.txt\n",
        "a.txt": "a\n",
        "src/old.cpp": "int x;\n",
        "docs/x.md": "x\n",
        "same.txt": "s\n",
    }
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    _scratch_git(repo, "add", "-A")
    _scratch_git(repo, "commit", "-q", "-m", "base")
    assert changed_files(repo) is None, "a repository with no origin/develop or origin/main has no base"
    _scratch_git(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")
    _scratch_git(repo, "mv", "src/old.cpp", "src/new.cpp")
    _scratch_git(repo, "commit", "-q", "-m", "rename")
    (repo / "a.txt").unlink()  # deleted, not staged
    (repo / "docs/x.md").write_text("changed\n")  # uncommitted
    (repo / "plugin").mkdir()
    (repo / "plugin/new.py").write_text("x = 1\n")  # untracked
    (repo / "ignored.txt").write_text("i\n")
    got = changed_files(repo)
    want = ["a.txt", "docs/x.md", "plugin/new.py", "src/new.cpp", "src/old.cpp"]
    assert got == want, f"got {got}, want {want}"


def _case_steps_match_check_sh(m):
    """Every step the mapping names has an arm in check.sh's --changed runner, and every arm a step."""
    text = CHECK_SH.read_text()
    start, end = text.index("# --changed steps: begin"), text.index("# --changed steps: end")
    arms = set(re.findall(r"^\s+([a-z_0-9]+)\)", text[start:end], re.M))
    steps = {s["step"] for s in m["suites"].values()} - {"full"}
    assert arms == steps, f"arms without a step: {arms - steps}; steps without an arm: {steps - arms}"


def _case_ctest_label_forms(m):
    """Every ctest -L check.sh's --changed arms can pass is a form scripts/test_counts.py accepts (^(a|b)$;
    PR #36 refuses others): each non-empty set of the mapping's ctest labels, and the GPU arm's literal, read
    from check.sh itself."""
    import itertools

    sys.path.insert(0, str(HERE))
    import test_counts

    labels = [s["ctest_label"] for s in m["suites"].values() if "ctest_label" in s]
    for n in range(1, len(labels) + 1):
        for combo in itertools.combinations(labels, n):
            got = [a for a, _ in test_counts.label_alternatives(["-L", "^(" + "|".join(combo) + ")$"])]
            assert got == list(combo), (combo, got)
    text = CHECK_SH.read_text()
    block = text[text.index("# The --changed path") : text.index("# --changed steps: end")]
    literal = re.findall(r'-L "(\^\([a-z_|]+\)\$)"', block)
    assert literal, "the GPU arm's -L literal should be found in check.sh's --changed block"
    for regex in literal:
        test_counts.label_alternatives(["-L", regex])


def _case_git_env_planted(m):
    """The scratch-repository case leaves a repository named by a caller's GIT_DIR (or GIT_WORK_TREE) alone:
    ctest check_plan run from a git hook inherits them, and they would point every scratch commit at it."""
    victim = ROOT / "build" / "check-plan-selftest-victim"
    shutil.rmtree(victim, ignore_errors=True)  # this function's own folder, made fresh each run
    victim.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    cfg = ["-c", "user.name=v", "-c", "user.email=v@example.invalid", "-c", "commit.gpgsign=false"]
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "victim"]):
        subprocess.run(["git", *cfg, *args], cwd=victim, env=env, check=True, capture_output=True)

    def refs():
        """The victim's refs and HEAD, as git prints them."""
        r = subprocess.run(["git", "show-ref", "--head"], cwd=victim, env=env, capture_output=True, text=True)
        return r.stdout

    before = refs()
    saved = {k: os.environ.get(k) for k in ("GIT_DIR", "GIT_WORK_TREE")}
    os.environ["GIT_DIR"] = str(victim / ".git")
    os.environ["GIT_WORK_TREE"] = str(victim)
    try:
        _case_git(m)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    assert refs() == before, f"the victim repository's refs moved:\n{before}->\n{refs()}"


def _case_junit_ran(m):
    """The plugin preflight step passes only when its scenario ran: a junit file where it was skipped (no
    build/release), failed, or is missing does not count."""
    work = ROOT / "build" / "check-plan-selftest-junit"
    shutil.rmtree(work, ignore_errors=True)  # this function's own folder, made fresh each run
    work.mkdir(parents=True)
    name = m["suites"]["plugin_solver"]["must_run"]

    def junit(body):
        """A junit file with one test case `name` whose children are `body`; its path."""
        f = work / f"j{len(list(work.iterdir()))}.xml"
        f.write_text(
            f'<testsuites><testsuite><testcase classname="t" name="{name}_x">{body}</testcase>'
            '<testcase classname="t" name="test_other"/></testsuite></testsuites>'
        )
        return str(f)

    assert junit_ran(junit(""), name)
    for body in ("<skipped/>", "<failure/>", "<error/>"):
        assert not junit_ran(junit(body), name), body
    assert not junit_ran(str(work / "missing.xml"), name)


def _case_format_list(m):
    """`files PLAN format` fails (status 1) when format was planned but the list is empty, and writes the
    files NUL-separated otherwise, so check.sh never formats nothing and calls it a pass."""
    work = ROOT / "build" / "check-plan-selftest-format"
    shutil.rmtree(work, ignore_errors=True)  # this function's own folder, made fresh each run
    work.mkdir(parents=True)
    for files, status in ((["src/a.cpp", "src/b.hpp"], 0), ([], 1)):
        plan = work / "plan.json"
        plan.write_text(json.dumps({"suites": {"format": []}, "format_files": files}))
        r = subprocess.run(
            [sys.executable, "-I", str(HERE / "check_plan.py"), "files", str(plan), "format"],
            capture_output=True,
            text=True,
        )
        assert r.returncode == status, (files, r.returncode, r.stderr)
        if status == 0:
            assert r.stdout == "src/a.cpp\0src/b.hpp\0", repr(r.stdout)


def _case_format_arm(m):
    """check.sh's format arm writes the list to a file first (a planner failure stops it under set -e) and
    never pipes the planner into xargs, whose status would hide that failure."""
    text = CHECK_SH.read_text()
    arm = text[text.index("      format)") : text.index("      format_all)")]
    assert "check_plan.py files" in arm and "| xargs" not in arm, arm
    assert "xargs -0" in arm and "<" in arm, arm


# The files of the check itself the sandbox copies unchanged; every other scripts/ path check.sh names becomes
# a stub that logs its arguments (and runs the command after "--" for guard.py, after the options for
# with_cpu_lock.sh)
SANDBOX_REAL = (
    "scripts/check.sh",
    "scripts/check_env.sh",
    "scripts/check_plan.py",
    "scripts/check_changed.json",
)
# A Python stub: logs "NAME ARGS" to the sandbox's stub.log; exits with the number in stubfail/NAME (with "/"
# as "_") when that file exists; guard.py answers `jobs` with 1 and runs the command after "--"; the plugin's
# pytest writes its --junitxml with the preflight scenario skipped, as where no build/release exists
_PY_STUB = """import pathlib, subprocess, sys
WORK = pathlib.Path({work!r})
NAME = {name!r}
argv = sys.argv[1:]
with open(WORK / "stub.log", "a") as f:
    f.write(NAME + " " + " ".join(argv) + "\\n")
fail = WORK / "stubfail" / NAME.replace("/", "_")
if fail.exists():
    sys.exit(int(fail.read_text() or "1"))
if NAME == "scripts/guard.py":
    if argv[:1] == ["jobs"]:
        print(1)
        sys.exit(0)
    if "--" in argv:
        sys.exit(subprocess.run(argv[argv.index("--") + 1 :]).returncode)
if NAME == "plugin/.venv/bin/pytest":
    out = [a.split("=", 1)[1] for a in argv if a.startswith("--junitxml=")][0]
    pathlib.Path(out).parent.mkdir(parents=True, exist_ok=True)
    pathlib.Path(out).write_text(
        '<testsuites><testsuite><testcase classname="t" name="{must_run}"><skipped/></testcase>'
        '<testcase classname="t" name="test_other"/></testsuite></testsuites>'
    )
"""
# A shell stub: logs "NAME ARGS" to stub.log, fails as the Python stub does; with_cpu_lock.sh drops its
# options and runs the rest (the real queue is never reached: the self-test runs as a ctest inside check.sh's
# own hold)
_SH_STUB = """#!/bin/sh
echo "{name} $*" >>'{work}/stub.log'
if [ -f '{work}/stubfail/{flat}' ]; then exit 1; fi
if [ '{name}' = scripts/with_cpu_lock.sh ]; then
  while [ $# -gt 0 ]; do case "$1" in -l|-c|-p) shift 2 ;; *) break ;; esac; done
  exec "$@"
fi
exit 0
"""


def _write_stub(path, work, name, python=None):
    """Writes an executable stub at `path` that logs under `work` as `name`: a Python one (with `python` as
    its interpreter) for a .py name or the plugin's pytest, a shell one otherwise."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if name.endswith(".py") or name.endswith("/pytest"):
        must_run = load_mapping()["suites"]["plugin_solver"]["must_run"] + "_x"
        body = _PY_STUB.format(work=str(work), name=name, must_run=must_run)
        path.write_text(f"#!{python or sys.executable}\n" + body)
    else:
        path.write_text(_SH_STUB.format(work=str(work), name=name, flat=name.replace("/", "_")))
    path.chmod(0o755)


def _sandbox(name, base_files=(), venv=False):
    """A scratch checkout under build/check-plan-sandbox/NAME for running the real check.sh: the files of
    SANDBOX_REAL copied, a stub for every other scripts/ path check.sh names (and cmake, clang-format, the
    plugin's ruff and pytest when `venv`), the folders its format step lists, `base_files` ({path: text}), all
    committed as origin/develop. Returns (work, repo); stub.log and stubfail/ live in work, outside the
    repo."""
    work = ROOT / "build" / "check-plan-sandbox" / name
    shutil.rmtree(work, ignore_errors=True)  # this function's own folder, made fresh each run
    repo = work / "repo"
    (repo / "scripts").mkdir(parents=True)
    for d in ("home", "tmp", "stubfail"):
        (work / d).mkdir()
    for rel in SANDBOX_REAL:
        shutil.copy2(ROOT / rel, repo / rel)
    names = set(re.findall(r"scripts/[A-Za-z0-9_./-]+\.(?:sh|py)", CHECK_SH.read_text())) - set(SANDBOX_REAL)
    for n in sorted(names):
        _write_stub(repo / n, work, n)
    for tool in ("cmake", "clang-format"):
        _write_stub(work / "bin" / tool, work, tool)
    (work / "bin" / "python3").symlink_to(sys.executable)
    if venv:
        for tool in ("pytest", "ruff"):
            _write_stub(repo / "plugin" / ".venv" / "bin" / tool, work, f"plugin/.venv/bin/{tool}")
    for d in ("src", "apps", "tests", "fuzz"):
        (repo / d).mkdir(exist_ok=True)
        (repo / d / ".keep").write_text("")
    (repo / ".gitignore").write_text("build/\nout/\nplugin/.venv/\n")
    for rel, text in dict(base_files).items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    _scratch_git(repo, "init", "-q")
    _scratch_git(repo, "add", "-A")
    _scratch_git(repo, "commit", "-q", "-m", "base")
    _scratch_git(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")
    return work, repo


def _run_check(work, repo, *args):
    """Runs the sandbox's check.sh with `args` in an environment built here (no caller variable reaches it:
    PATH is the stubs, then the system's and git's folders; HOME and TMPDIR are the sandbox's); the
    CompletedProcess, stdout and stderr as text."""
    git_dir = os.path.dirname(shutil.which("git") or "/usr/bin/git")
    env = {
        "PATH": f"{work / 'bin'}:/usr/bin:/bin:{git_dir}",
        "HOME": str(work / "home"),
        "TMPDIR": str(work / "tmp"),
        "EMFDTD_NO_CCACHE": "1",
        "CLANG_FORMAT": str(work / "bin" / "clang-format"),
        "LC_ALL": "C",
    }
    return subprocess.run(
        ["sh", str(repo / "scripts" / "check.sh"), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )


def _stub_log(work):
    """The lines the stubs logged so far ("NAME ARGS" each, stripped: a stub given no argument logs "NAME "),
    or [] before the first."""
    f = work / "stub.log"
    return [x.strip() for x in f.read_text().splitlines()] if f.exists() else []


def _full_gate_lines():
    """The full gate's passing last lines, read from check.sh's echo commands ("check: ok" and the --fast
    one)."""
    lines = re.findall(r'echo "(check: ok[^"]*)"', CHECK_SH.read_text())
    assert sorted(lines) == ["check: ok", "check: ok (fast: the [slow] solver suite was not run)"], lines
    return lines


def _case_sandbox_unknown_runs_everything(m):
    """Proof (a): a changed file no rule knows makes the real check.sh --changed run the FULL path to its end,
    not only print a line: the full path's own lock labels, the slow suite (so not --fast), tidy, the window
    checks, the helper suite and doc_check of every file all run, and the last line is the full gate's
    "check: ok", which is right: everything ran."""
    work, repo = _sandbox("unknown")
    (repo / "mystery").mkdir()
    (repo / "mystery" / "new.txt").write_text("no rule knows this folder\n")
    r = _run_check(work, repo, "--changed")
    assert r.returncode == 0, (r.returncode, r.stdout[-2000:], r.stderr[-2000:])
    assert r.stdout.strip().splitlines()[-1] == "check: ok", r.stdout[-500:]
    assert "check.sh --changed: running the full check" in r.stdout, r.stdout[:1000]
    assert "mystery/new.txt" in r.stderr, r.stderr[-1000:]  # the planner names the file
    log = _stub_log(work)
    for want in (
        "scripts/guard.py --wait --label check.sh: builds and CPU tests -- true",
        "scripts/test_counts.py ctest --preset ci -L ^(cpu|tg_ref)$",
        "scripts/test_counts.py ctest --preset release -L cpu_slow",
        "scripts/tidy.sh",
        "scripts/ui_farm_check.sh",
        "scripts/ui_card_guard_check.sh",
        "scripts/helper_suite.py",
        "scripts/doc_check.py",
        "scripts/port_record.py --selftest",
    ):
        assert want in log, f"{want!r} did not run; the stubs logged:\n" + "\n".join(log)
    assert not any("check.sh --changed:" in line for line in log), "a --changed step ran: " + "\n".join(log)


def _case_sandbox_changed_line(m):
    """Proof (c): the last line of a passing --changed run (and of --dry-run) cannot be taken for the full
    gate's: it is never either of check.sh's full lines, starts with neither, does not contain "check: ok",
    and ends saying it is not a merge gate; none of the full path's steps ran."""
    work, repo = _sandbox("docs", base_files={"docs/x.md": "x\n"})
    (repo / "docs" / "x.md").write_text("changed\n")
    r = _run_check(work, repo, "--changed")
    assert r.returncode == 0, (r.returncode, r.stdout[-2000:], r.stderr[-2000:])
    last = r.stdout.strip().splitlines()[-1]
    full = _full_gate_lines()
    for line in r.stdout.splitlines():
        assert line not in full and not any(line.startswith(f) for f in full), f"a full gate line: {line}"
        assert "check: ok" not in line, f"the full gate's words: {line}"
    assert last.startswith(CHANGED_OK + " (changed: docs;") and last.endswith(NOT_A_GATE), last
    log = _stub_log(work)
    assert "scripts/version.sh check" in log, log  # the always-on steps ran ...
    assert not any("check.sh: builds" in x or "cpu_slow" in x for x in log), (
        log
    )  # ... and nothing of the full path
    before = len(log)
    r = _run_check(work, repo, "--changed", "--dry-run")
    last = r.stdout.strip().splitlines()[-1]
    assert r.returncode == 0 and last == "check.sh --changed --dry-run: the plan only, nothing was run", last
    assert len(_stub_log(work)) == before, "the dry run ran a step"


def _case_sandbox_counts(m):
    """Proof (b), run for real: a solver change hands ctest to scripts/test_counts.py with the planned labels,
    and when the count check fails (a run of nothing, or fewer tests than selected) check.sh --changed fails
    with no passing line; a plugin change runs the plugin floor, and a preflight scenario that skipped (no
    build/release) is named SKIPPED in the last line rather than passing quietly, or fails the run when the
    run built build/release itself (a data change)."""
    work, repo = _sandbox("solver")
    (repo / "src" / "fdtd").mkdir()
    (repo / "src" / "fdtd" / "x.cpp").write_text("int x;\n")
    r = _run_check(work, repo, "--changed")
    assert r.returncode == 0, (r.returncode, r.stdout[-2000:], r.stderr[-2000:])
    assert "scripts/test_counts.py ctest --preset ci -L ^(cpu|tg_ref)$" in _stub_log(work), _stub_log(work)
    assert r.stdout.strip().splitlines()[-1].startswith(CHANGED_OK), r.stdout[-500:]
    (work / "stubfail" / "scripts_test_counts.py").write_text("1")
    r = _run_check(work, repo, "--changed")
    assert r.returncode != 0, "a failed count check passed"
    assert not [x for x in r.stdout.splitlines() if x.startswith("check") and ": ok" in x], r.stdout[-500:]
    work, repo = _sandbox("plugin", venv=True)
    (repo / "plugin" / "x.py").write_text("x = 1\n")
    r = _run_check(work, repo, "--changed")
    assert r.returncode == 0, (r.returncode, r.stdout[-2000:], r.stderr[-2000:])
    assert "scripts/test_counts.py pytest build/plugin-junit.xml --suite plugin" in _stub_log(work)
    last = r.stdout.strip().splitlines()[-1]
    assert "SKIPPED: plugin preflight test" in last and last.endswith(NOT_A_GATE), last
    (work / "stubfail" / "scripts_test_counts.py").write_text("1")
    r = _run_check(work, repo, "--changed")
    assert r.returncode != 0, "a plugin suite under its floor passed"
    (work / "stubfail" / "scripts_test_counts.py").unlink()
    (repo / "plugin" / "x.py").unlink()
    (repo / "data").mkdir()
    # data: the release build and the whole plugin suite both run
    (repo / "data" / "x.json").write_text("{}\n")
    r = _run_check(work, repo, "--changed")
    assert r.returncode != 0, "the preflight scenario skipped although this run built build/release"
    assert "cmake --build --preset release" in _stub_log(work), _stub_log(work)


def _case_changed_block_counts(m):
    """Proof (b), in the text: every ctest in check.sh's --changed path goes through scripts/test_counts.py
    ctest, and every pytest run is followed (within three lines) by its count check or junit-ran."""
    text = CHECK_SH.read_text()
    block = text[text.index("# The --changed path") : text.index("check_plan.py final")].splitlines()
    code = [line for line in block if not line.lstrip().startswith("#")]
    ctests = [line for line in code if re.search(r"(^|\s)ctest\s", line)]
    assert ctests and all("test_counts.py ctest" in line for line in ctests), ctests
    for i, line in enumerate(code):
        if ".venv/bin/pytest" in line and "-x " not in line and "[ " not in line:
            after = " ".join(code[i + 1 : i + 4])
            assert "test_counts.py pytest" in after or "junit-ran" in after, (line, after)


# The Python suites whose code reads other files of the checkout by a path literal ("a" / "b" chains), with
# the folders they live in: such a read must plan the suite (found missing twice by the 2027-01-01 replay)
CROSS_READERS = {"plugin": ("plugin/",), "helper": ("src/fdtd_tg/py/",)}


def _in_git_checkout():
    """Whether ROOT is a git work tree (a source archive, such as a farm task job's extracted tree, is
    not)."""
    return _git(ROOT, "rev-parse", "--is-inside-work-tree").stdout.strip() == "true"


def _tracked():
    """The tracked files of the checkout, as a set (the case fails when git cannot list them)."""
    r = _git(ROOT, "ls-files", "-z")
    assert r.returncode == 0 and r.stdout, f"git ls-files failed: {r.stderr}"
    return {f for f in r.stdout.split("\0") if f}


def _cross_reads(tracked, ignore=()):
    """(reader, suite, path) for each tracked file a Python suite's code names by a path literal: a chain of
    two or more quoted parts joined by "/" (REPO / "src" / "x.py"), or one quoted part with a "/" after a "/"
    operator (ROOT / "plugin/tests/features"). `ignore` holds (reader, path) pairs that name a path in the
    test's own scratch folder, not the checkout's file (check_changed.json, cross_read_ignore, each with
    why)."""
    chain = re.compile(
        r'"[A-Za-z0-9_.\-/]+"(?:\s*/\s*"[A-Za-z0-9_.\-/]+")+|/\s*"[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-/]+"'
    )
    out = []
    for suite, dirs in CROSS_READERS.items():
        for reader in sorted(f for f in tracked if f.endswith(".py") and f.startswith(dirs)):
            for hit in chain.findall((ROOT / reader).read_text(errors="replace")):
                path = "/".join(p.strip("/") for p in re.findall(r'"([^"]+)"', hit))
                if path in tracked and (reader, path) not in ignore:
                    out.append((reader, suite, path))
    return out


def _case_cross_reads(m):
    """Every tracked file a plugin or helper test (or module) reads by a path literal plans that suite: a
    change to it reaches the test that pins it. The scan must find the reads the replay found by hand."""
    ignore = {(x["reader"], x["path"]) for x in m["cross_read_ignore"]}
    assert all(x.get("why") for x in m["cross_read_ignore"]), "every cross_read_ignore entry says why"
    if not _in_git_checkout():
        print("check_plan selftest: the cross-read scan is SKIPPED: not a git checkout (no tracked files)")
        return
    reads = _cross_reads(_tracked(), ignore)
    found = {(s, p) for _, s, p in reads}
    for want in (
        ("plugin", "src/fdtd_tg/py/tinygpu_helper/power_page.py"),
        ("plugin", "src/fdtd_tg/helper_process.hpp"),
        ("plugin", "scripts/farm_wait.py"),
        ("helper", "data/card_guard.json"),
        ("helper", "scripts/tinygpu/setup.sh"),
    ):
        assert want in found, f"the scan no longer sees {want}"
    bad = []
    for reader, suite, path in reads:
        p = make_plan([path], m, gpu=True)
        if not p["full"] and suite not in p["suites"]:
            bad.append(f"{path} (read by {reader}) does not plan {suite}")
    assert not bad, "\n".join(bad)


def _case_replay(m):
    """Proof (d): the files the replay found mis-routed plan the suites that read them (no git needed), and
    the rules replayed over every file a commit in check_changed.json's replay range changed (develop between
    this branch's first base and the tip it was rebased onto) leave none unknown. The replay itself is
    SKIPPED, saying so, where git or the range is not at hand (a source archive, a shallow clone, rewritten
    history)."""
    pins = {
        "src/fdtd_tg/py/tinygpu_helper/power_page.py": "plugin",
        "src/fdtd_tg/helper_process.hpp": "plugin",
        "src/fdtd_tg/CMakeLists.txt": "tidy",
        "apps/emfdtd/CMakeLists.txt": "tidy",
    }
    for f, suite in pins.items():
        assert suite in _suites(_plan(m, [f])), (f, suite)
    assert _plan(m, ["plugin/src/emfdtd_plugin/farm/memguard.py"])["full"], "memguard.py runs the full check"
    rng = m["replay"]
    if not _in_git_checkout():
        print("check_plan selftest: the replay is SKIPPED: not a git checkout")
        return
    for sha in (rng["since"], rng["until"]):
        if _git(ROOT, "merge-base", "--is-ancestor", sha, "HEAD").returncode != 0:
            print(f"check_plan selftest: the replay is SKIPPED: {sha[:12]} is not an ancestor of HEAD here")
            return
    r = _git(ROOT, "log", "--no-renames", "--name-only", "--format=", f"{rng['since']}..{rng['until']}")
    files = sorted({f for f in r.stdout.splitlines() if f})
    assert r.returncode == 0 and len(files) > 100, (r.returncode, len(files))
    unknown = [f for f in files if _plan(m, [f])["unknown"]]
    assert not unknown, f"files no rule knows: {unknown}"


def selftest():
    """Planted file lists against their expected suites, scratch git repositories for the changed-file rules
    (one with a planted GIT_DIR), and the mapping against check.sh: every _case_* function above, each given
    the mapping. Returns 0 when every case holds; a case that raises (a stub's NotImplementedError too)
    fails."""
    m = load_mapping()
    cases = [f for name, f in globals().items() if name.startswith("_case_")]
    failures = []
    for c in cases:
        try:
            c(m)
        except Exception as e:  # noqa: BLE001 - any exception is that case failing, never the run stopping
            failures.append(f"{c.__name__}: {type(e).__name__}: {e}")
    for f in failures:
        print(f"check_plan selftest: FAIL {f}")
    print(f"check_plan selftest: {len(cases)} cases, {len(failures)} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
