#!/usr/bin/env python3
"""The plan of `scripts/check.sh --changed`: which suites the changed files can affect (the user, 2026-12-30:
"Full testing should be done when we are going to push to github ... not while we are iterating quickly").

STUB: the self-test is written first and must fail against this file (BDD, red first).
"""

import json
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
MAPPING = HERE / "check_changed.json"
CHECK_SH = HERE / "check.sh"


def load_mapping(path=MAPPING):
    """The rules, suites and gate parts of scripts/check_changed.json, as a dict."""
    return json.loads(pathlib.Path(path).read_text())


def glob_matches(glob, path):
    """Whether `path` (relative, '/'-separated) matches `glob`. Stub."""
    raise NotImplementedError


def matching_rules(path, mapping):
    """The rules of `mapping` that `path` matches. Stub."""
    raise NotImplementedError


def changed_files(repo=ROOT):
    """The changed files of `repo` against its base, or None without a base. Stub."""
    raise NotImplementedError


def make_plan(files, mapping, gpu=False, root=ROOT, exists=None):
    """The plan for these changed files. Stub."""
    raise NotImplementedError


def final_line(plan, mapping, skipped_suites=()):
    """The last line of a passing --changed run. Stub."""
    raise NotImplementedError


def main(argv):
    """Command line. Stub."""
    if argv[:1] == ["--selftest"]:
        return selftest()
    raise NotImplementedError


def selftest():
    """Planted file lists against their expected suites, a scratch git repository for the changed-file rules,
    and the mapping against check.sh and the tracked files. Returns 0 when every case holds."""
    mapping = load_mapping()
    failures = []

    def plan(files, **kw):
        """make_plan with every planted file taken to exist unless `exists` says otherwise."""
        kw.setdefault("exists", lambda p: True)
        return make_plan(files, mapping, **kw)

    def suites(p):
        """The set of suites a plan runs."""
        return set(p["suites"])

    def case_globs():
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
        p = plan(["src/fdtd_tg/py/tinygpu_helper/server.py"])
        assert "ctest_cpu" not in suites(p), "the C++ rule's except should leave the helper package out"

    def case_every_rule():
        """Each rule: a reason, known suites, and its example matches it and plans its suites (with --gpu)."""
        for r in mapping["rules"]:
            assert r.get("reason"), f"rule {r['name']} has no reason"
            for s in r["suites"]:
                assert s in mapping["suites"], f"rule {r['name']}: unknown suite {s}"
            assert r in matching_rules(r["example"], mapping), f"{r['example']} should match rule {r['name']}"
            p = make_plan([r["example"]], mapping, gpu=True)
            missing = [s for s in r["suites"] if s not in suites(p) and s != "full"]
            assert not missing or p["full"], f"rule {r['name']} ({r['example']}): {missing} not planned"

    def case_solver_cpp():
        """A solver source: build, CPU and tg_ref ctest, window checks, tidy, format; GPU only with --gpu."""
        p = plan(["src/fdtd/solver.cpp"])
        assert not p["full"]
        need = {"build", "ctest_cpu", "ctest_tg_ref", "ui", "tidy", "format"}
        assert need <= suites(p), f"missing {need - suites(p)}"
        assert not {"plugin", "helper", "gpu"} & suites(p), suites(p)
        assert p["ctest_labels"] == ["cpu", "tg_ref"], p["ctest_labels"]
        assert p["format_files"] == ["src/fdtd/solver.cpp"], p["format_files"]
        assert "gpu" in plan(["src/fdtd/solver.cpp"], gpu=True)["steps"]

    def case_test_cpp():
        """A C++ test: build, ctest, format; no tidy (not under src/ or apps/), no window checks."""
        p = plan(["tests/cpu/build_info_test.cpp"])
        assert {"build", "ctest_cpu", "format"} <= suites(p), suites(p)
        assert not {"tidy", "ui"} & suites(p), suites(p)

    def case_helper():
        """The helper package: its suite, the build and tg_ref ctest; not tests_cpu, the window or C++ lints."""
        p = plan(["src/fdtd_tg/py/tinygpu_helper/server.py"])
        assert {"helper", "build", "ctest_tg_ref"} <= suites(p), suites(p)
        assert not {"ctest_cpu", "ui", "format", "tidy"} & suites(p), suites(p)
        assert p["ctest_labels"] == ["tg_ref"], p["ctest_labels"]

    def case_plugin():
        """A plugin file: the plugin suite and the Linux container reminder; no C++ build."""
        p = plan(["plugin/src/emfdtd_plugin/geometry.py"])
        assert "plugin" in suites(p) and "build" not in suites(p), suites(p)
        assert any("plugin_linux_check.sh" in m for m in p["reminders"]), p["reminders"]

    def case_data():
        """data/: the solver, the window, the plugin and the helper all read it."""
        p = plan(["data/fab_profiles.json"])
        assert {"build", "ctest_cpu", "ui", "plugin", "helper"} <= suites(p), suites(p)

    def case_window_check():
        """A window check script: the release build and window checks, not the ci build."""
        p = plan(["scripts/ui_farm_check.sh"])
        assert "ui" in suites(p) and p["release"] and not p["build"], (suites(p), p["release"], p["build"])

    def case_shell():
        """A shell script nothing else runs: the always-on lints only (shell_lint among them)."""
        p = plan(["scripts/fuzz.sh"])
        assert suites(p) == set(mapping["always"]), suites(p)

    def case_script_selftest():
        """A changed script with a --selftest runs it; one without does not."""
        assert plan(["scripts/mesh_compare.py"])["selftest_scripts"] == ["scripts/mesh_compare.py"]
        p = plan(["scripts/make_golden.py"])
        assert p["selftest_scripts"] == [] and "script_selftest" not in suites(p), p["selftest_scripts"]

    def case_unknown():
        """A path no rule knows runs everything, named in the reason; so does .gitignore."""
        for f in ("mystery/new.txt", ".gitignore"):
            p = plan(["docs/PLAN.md", f])
            assert p["full"] and f in p["full_why"], (f, p["full"], p["full_why"])

    def case_no_base():
        """No merge base: everything."""
        p = make_plan(None, mapping)
        assert p["full"] and "merge base" in p["full_why"], p["full_why"]

    def case_nothing_changed():
        """No change at all: the always-on steps, in check.sh's order."""
        p = plan([])
        assert not p["full"] and suites(p) == set(mapping["always"]), suites(p)
        order = [mapping["suites"][s]["step"] for s in mapping["suites"]]
        assert p["steps"] == sorted(p["steps"], key=order.index), p["steps"]

    def case_docs_only():
        """Docs only: the always-on lints and nothing else."""
        p = plan(["docs/PLAN.md", "README.md", ".claude/skills/antenna-debug/SKILL.md"])
        assert not p["full"] and suites(p) == set(mapping["always"]), suites(p)

    def case_changelog():
        """CHANGELOG.md names version.sh check among its triggers."""
        p = plan(["CHANGELOG.md"])
        assert any(t["file"] == "CHANGELOG.md" for t in p["suites"]["version"]), p["suites"]["version"]

    def case_mapping_files():
        """The check's own files run its self-tests."""
        for f in ("scripts/check_changed.json", "scripts/check_plan.py", "scripts/check.sh", "scripts/check_env.sh",
                  "scripts/test_counts.py"):
            assert "selftests" in suites(plan([f])), f

    def case_deleted():
        """A deleted C++ file still counts (build and tests) but is not handed to clang-format."""
        p = plan(["src/fdtd/gone.cpp"], exists=lambda f: False)
        assert "build" in suites(p) and "format" not in suites(p) and p["format_files"] == [], suites(p)

    def case_final_line():
        """The final line says what changed, what was skipped and that it is not the merge gate."""
        p = plan(["plugin/src/emfdtd_plugin/geometry.py", "scripts/fuzz.sh"])
        want = (
            "check: ok (changed: plugin, scripts; skipped: C++ build, CPU ctest, TinyGPU reference ctest, release "
            "build and window checks, slow suite, GPU, clang-tidy, clang-format, helper suite, tool self-tests) "
            "— not a merge gate; run scripts/check.sh [--gpu] before merging"
        )
        got = final_line(p, mapping)
        assert got == want, f"\n got: {got}\nwant: {want}"
        got = final_line(p, mapping, skipped_suites={"plugin"})
        assert "SKIPPED: plugin suite" in got and "not a merge gate" in got, got

    def case_fast_refused():
        """--changed --fast is refused by the planner and by check.sh itself, before anything runs."""
        err = subprocess.run(
            [sys.executable, "-I", str(HERE / "check_plan.py"), "plan", "--fast"], capture_output=True, text=True
        )
        assert err.returncode == 2 and "--changed and --fast" in err.stderr, (err.returncode, err.stderr)
        r = subprocess.run(["sh", str(CHECK_SH), "--changed", "--fast"], capture_output=True, text=True)
        assert r.returncode == 2 and "--changed and --fast" in r.stderr, (r.returncode, r.stderr)
        r = subprocess.run(["sh", str(CHECK_SH), "--dry-run"], capture_output=True, text=True)
        assert r.returncode == 2 and "--dry-run needs --changed" in r.stderr, (r.returncode, r.stderr)

    def git(repo, *args):
        """Runs git in the scratch repository with a fixed identity and no hooks or signing; its stdout."""
        cfg = ["-c", "user.name=selftest", "-c", "user.email=selftest@example.invalid", "-c", "commit.gpgsign=false",
               "-c", "core.hooksPath=/dev/null", "-c", "init.defaultBranch=work"]
        return subprocess.run(["git", *cfg, *args], cwd=repo, capture_output=True, text=True, check=True).stdout

    def case_git():
        """Committed, uncommitted, untracked, deleted and renamed (both paths) files count; ignored ones and
        files unchanged since the merge base do not; no origin/develop or origin/main means no base (None)."""
        import shutil

        work = ROOT / "build" / "check-plan-selftest"
        shutil.rmtree(work, ignore_errors=True)  # this function's own folder, made fresh each run
        repo = work / "repo"
        repo.mkdir(parents=True)
        git(repo, "init", "-q")
        files = {".gitignore": "ignored.txt\n", "a.txt": "a\n", "src/old.cpp": "int x;\n", "docs/x.md": "x\n",
                 "same.txt": "s\n"}
        for name, text in files.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(text)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "base")
        assert changed_files(repo) is None, "a repository with no origin/develop or origin/main has no base"
        git(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")
        git(repo, "mv", "src/old.cpp", "src/new.cpp")
        git(repo, "commit", "-q", "-m", "rename")
        (repo / "a.txt").unlink()  # deleted, not staged
        (repo / "docs/x.md").write_text("changed\n")  # uncommitted
        (repo / "plugin").mkdir()
        (repo / "plugin/new.py").write_text("x = 1\n")  # untracked
        (repo / "ignored.txt").write_text("i\n")
        got = changed_files(repo)
        want = ["a.txt", "docs/x.md", "plugin/new.py", "src/new.cpp", "src/old.cpp"]
        assert got == want, f"got {got}, want {want}"

    def case_steps_match_check_sh():
        """Every step the mapping names has an arm in check.sh's --changed runner, and every arm a step."""
        text = CHECK_SH.read_text()
        start, end = text.index("# --changed steps: begin"), text.index("# --changed steps: end")
        import re

        arms = set(re.findall(r"^\s+([a-z_0-9]+)\)", text[start:end], re.M))
        steps = {s["step"] for s in mapping["suites"].values()} - {"full"}
        assert arms == steps, f"arms without a step: {arms - steps}; steps without an arm: {steps - arms}"

    def case_tracked_unmatched():
        """The tracked files no rule knows are exactly the ones the mapping lists as running the full check."""
        r = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True)
        if r.returncode != 0:
            print("check_plan selftest: not a git checkout, the tracked-file case is skipped")
            return
        unknown = {f for f in r.stdout.split("\0") if f and not any(x.get("known", True)
                                                                   for x in matching_rules(f, mapping))}
        want = set(mapping["unmatched_expected"])
        assert unknown == want, f"unexpected: {sorted(unknown - want)}; listed but known: {sorted(want - unknown)}"

    cases = [v for k, v in locals().items() if k.startswith("case_")]
    for c in cases:
        try:
            c()
        except Exception as e:  # noqa: BLE001 - a stub's NotImplementedError is a failure of that case
            failures.append(f"{c.__name__}: {type(e).__name__}: {e}")
    for f in failures:
        print(f"check_plan selftest: FAIL {f}")
    print(f"check_plan selftest: {len(cases)} cases, {len(failures)} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
