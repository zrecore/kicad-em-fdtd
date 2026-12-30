"""Runs the TinyGPU helper's pytest suite (src/fdtd_tg/py/tests: the card guard, the quiesce, the overrides,
all against fakes and the reference device; no card is ever opened) for scripts/check.sh, which ran it on CI
only until the 2026-12-30 review (so none of the card guard's revert checks ran locally).

The suite needs pytest, pytest-bdd and numpy. The interpreter, first that works:
  1. $EMFDTD_HELPER_PYTHON, which must have all three (an explicit choice fails loudly when it cannot run);
  2. ROOT/.venv/bin/python when it has all three;
  3. ROOT/plugin/.venv/bin/python (pytest, pytest-bdd) with ROOT/.venv's site-packages appended for numpy,
     when both are the same Python minor version (a package built for another version would not load);
where ROOT is $EMFDTD_HELPER_VENV_ROOT (a checkout whose venvs to borrow, e.g. the main checkout from a
worktree, which has none) or this checkout. With none of them it prints a loud SKIPPED line and exits 0, so a
skipped suite is never read as a passed one.

Hermetic: a fresh HOME, TMPDIR and pytest temporary folder in build/helper-suite (never the real $TMPDIR,
where emfdtd's TinyGPU lock lives during a card session), every EMFDTD_TINYGPU_* and EMFDTD_CARD_GUARD_*
variable removed (no test hook, no card test opt-in, no TEST data file). A skipped run
writes its line to build/helper-suite-skipped.txt (removed at every start), which check.sh repeats at its
end. A run that collects no test (pytest's exit 5), or fewer than the floor in scripts/test_counts.json, fails
(scripts/test_counts.py reads its JUnit XML). Exit status: pytest's (1 for its 5), the floor check's when
pytest passed, 0 when skipped, 2 when $EMFDTD_HELPER_PYTHON cannot run the suite.
"""

import os
import pathlib
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent.parent
SUITE = HERE / "src" / "fdtd_tg" / "py"
NEEDS = ("pytest", "pytest_bdd", "numpy")


def has_modules(python, names, extra_site=None):
    """Whether `python` imports every module in `names` (with `extra_site` appended to its path)."""
    code = "import site, sys\n"
    if extra_site:
        code += f"site.addsitedir({str(extra_site)!r})\n"
    code += "".join(f"import {n}\n" for n in names)
    try:
        return (
            subprocess.run([str(python), "-I", "-c", code], capture_output=True, timeout=60).returncode == 0
        )
    except (OSError, subprocess.TimeoutExpired):
        return False


def minor_version(python):
    """`python`'s "3.12" (major.minor), or None when it does not run."""
    try:
        r = subprocess.run(
            [str(python), "-I", "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def site_packages(python):
    """`python`'s purelib site-packages folder, or None."""
    try:
        r = subprocess.run(
            [str(python), "-I", "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def choose(environ):
    """(python, extra site folder or None, how it was chosen), or (None, None, why none) by the order in the
    module docstring; raises SystemExit(2) when $EMFDTD_HELPER_PYTHON is set but cannot run the suite."""
    explicit = environ.get("EMFDTD_HELPER_PYTHON")
    if explicit:
        if not has_modules(explicit, NEEDS):
            print(
                f"helper_suite: EMFDTD_HELPER_PYTHON={explicit} lacks one of {', '.join(NEEDS)}",
                file=sys.stderr,
            )
            raise SystemExit(2)
        return explicit, None, "EMFDTD_HELPER_PYTHON"
    root = pathlib.Path(environ.get("EMFDTD_HELPER_VENV_ROOT") or HERE)
    full, plugin = root / ".venv" / "bin" / "python", root / "plugin" / ".venv" / "bin" / "python"
    if full.exists() and has_modules(full, NEEDS):
        return str(full), None, f"{full}"
    if plugin.exists() and full.exists() and has_modules(plugin, ("pytest", "pytest_bdd")):
        site = site_packages(full)
        if minor_version(plugin) == minor_version(full) and site and has_modules(plugin, NEEDS, site):
            return str(plugin), site, f"{plugin} with numpy from {site}"
    return (
        None,
        None,
        f"no Python with {', '.join(NEEDS)} under {root} (.venv, or plugin/.venv with .venv's numpy)",
    )


def clean_environment(environ, home, tmp):
    """`environ` without any EMFDTD_TINYGPU_*, EMFDTD_CARD_GUARD_* or PYTHON* variable, with HOME set to
    `home` and TMPDIR to `tmp`."""
    env = {
        k: v
        for k, v in environ.items()
        if not k.startswith(("EMFDTD_TINYGPU_", "EMFDTD_CARD_GUARD_", "PYTHON"))
    }
    env["HOME"], env["TMPDIR"] = str(home), str(tmp)
    return env


def main():
    """Chooses the interpreter, runs the suite hermetically, then its floor check; returns the exit status in
    the module docstring (0 when skipped)."""
    skipped = HERE / "build" / "helper-suite-skipped.txt"
    skipped.unlink(missing_ok=True)  # a line from an earlier run must not be repeated for this one
    python, extra_site, how = choose(os.environ)
    if python is None:
        line = f"check.sh: the TinyGPU helper suite (pytest) is SKIPPED: {how}"
        print(line)
        skipped.parent.mkdir(parents=True, exist_ok=True)
        skipped.write_text(line + "\n")
        return 0
    work = HERE / "build" / "helper-suite"
    shutil.rmtree(work, ignore_errors=True)  # a fixed folder of this script's own, made fresh each run
    (work / "home").mkdir(parents=True)
    (work / "tmp").mkdir()
    junit = work / "junit.xml"  # read by scripts/test_counts.py: the suite's floor (docs/lessons.md 66)
    args = ["-q", "-p", "no:cacheprovider", "--basetemp", str(work / "pytest"), "--junitxml", str(junit)]
    if extra_site:  # numpy from the other venv, appended after the interpreter's own packages
        code = (
            f"import site, sys; site.addsitedir({extra_site!r}); "
            f"import pytest; sys.exit(pytest.main({args!r}))"
        )
        cmd = [python, "-c", code]
    else:
        cmd = [python, "-m", "pytest", *args]
    print(f"check.sh: the TinyGPU helper suite runs on {how}", flush=True)
    env = clean_environment(os.environ, work / "home", work / "tmp")
    rc = subprocess.run(cmd, cwd=SUITE, env=env).returncode
    if rc == 5:  # pytest's "no tests collected": a suite that ran nothing never passes
        print("helper_suite: FAILED: pytest collected no tests (exit 5)", file=sys.stderr)
        return 1
    if rc != 0:
        return rc
    counts = HERE / "scripts" / "test_counts.py"
    return subprocess.run(
        [sys.executable, "-I", str(counts), "pytest", str(junit), "--suite", "helper"]
    ).returncode


if __name__ == "__main__":
    sys.exit(main())
