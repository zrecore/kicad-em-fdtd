#!/bin/sh
# One command for "is the tree healthy": build, CPU tests, formatting, Python lint and tests. The builds and
# tests take a slot of the CPU queue (scripts/with_cpu_lock.sh).
#   scripts/check.sh          CPU tests only (runs anywhere)
#   scripts/check.sh --gpu    also GPU tests, under the shared GPU lock
#   scripts/check.sh --fast   skip the [slow] solver suite (about 6 minutes), and clang-tidy unless a C++ file under
#                             src/ or apps/ differs from the branch's base on develop: for changes that do not touch the solver
#                             (UI, farm, plugin, docs, CLI output). Everything else still runs. The flags can
#                             be combined; the default, CI and releases run everything.
#   scripts/check.sh --changed [--gpu] [--dry-run]   only the suites the changed files can affect (against the
#                             merge base with origin/develop, plus uncommitted and untracked files), the cheap lints
#                             always; never the [slow] suite. scripts/check_plan.py plans it from
#                             scripts/check_changed.json; a file no rule knows, or no merge base, runs the full check.
#                             For a hand-back or review while iterating, NEVER a merge gate (CLAUDE.md, "Test
#                             tiers"); --dry-run prints the plan only; --fast cannot be combined with it.
set -eu
GPU=0
FAST=0
CHANGED=0
DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --gpu) GPU=1 ;;
    --fast) FAST=1 ;;
    --changed) CHANGED=1 ;;
    --dry-run) DRY_RUN=1 ;;
    *) echo "check.sh: unknown option $arg (use --gpu, --fast, --changed, --dry-run)" >&2; exit 2 ;;
  esac
done
# refused before anything runs (the same text as scripts/check_plan.py FAST_REFUSED; its self-test runs this line)
if [ "$CHANGED" = 1 ] && [ "$FAST" = 1 ]; then
  echo "check.sh: --changed and --fast cannot be combined: --changed already leaves out the slow suite and every suite the changes cannot affect (use one or the other)" >&2
  exit 2
fi
if [ "$DRY_RUN" = 1 ] && [ "$CHANGED" = 0 ]; then
  echo "check.sh: --dry-run needs --changed (it prints the plan of a --changed run)" >&2
  exit 2
fi
export FAST
# A clean environment first (scripts/check_env.sh: what it removes, forces and keeps, and why; proved by
# scripts/check_env_selftest.sh, ctest check_env, label cpu): the caller's variables must not weaken the verdict
# or reach a TinyGPU card (docs/lessons.md 65).
cd "$(dirname "$0")/.."
. scripts/check_env.sh
check_env_clean
# every SKIPPED line repeated at the end comes from this run: the suites write build/*-skipped.txt afresh
rm -f build/*-skipped.txt
FMT=${CLANG_FORMAT:-/opt/homebrew/opt/llvm/bin/clang-format}
LOCK=/Volumes/CrucialX9/Projects/mongo/poc/gpu/tools/with_gpu_lock.sh
# The memory guard (the farm's, plugin/src/emfdtd_plugin/farm/memguard.py; docs/farm.md "Memory pressure"): each
# heavy phase waits, before it queues for a lock, until the system's memory pressure is normal (`-- true`), and
# once it holds the lock runs under the guard's stop at critical (exit 76; --stop-only, so a long wait in the
# queue neither leaves a stale check nor gets a queued job stopped). The locks decide when a job starts and how
# many cores it gets, never how much memory it takes; this Mac's WindowServer was killed on 2026-12-22 while heavy
# jobs ran (docs/lessons.md 53).
GUARD="python3 -I scripts/guard.py"

# The --changed path (the user, 2026-12-30: full testing before a push, not while iterating). scripts/check_plan.py
# reads the changed files and scripts/check_changed.json and prints the plan as shell assignments; each step below
# runs a suite as the full path does (the same locks, memory guard, clean HOME and reference TinyGPU device). It
# ends with its own last line, which says it is not the merge gate; a full plan (a file no rule knows, or no merge
# base) falls through to the full path instead, which then runs everything.
PLAN_FULL=0
if [ "$CHANGED" = 1 ]; then
  PLAN_FILE=build/check-changed/plan.json
  if [ "$GPU" = 1 ]; then
    PLAN_VARS=$(python3 -I scripts/check_plan.py plan --gpu --out "$PLAN_FILE")
  else
    PLAN_VARS=$(python3 -I scripts/check_plan.py plan --out "$PLAN_FILE")
  fi
  # sets PLAN_FULL, PLAN_STEPS, PLAN_BUILD, PLAN_RELEASE, PLAN_CTEST_LABELS, PLAN_SELFTESTS (values shell-quoted)
  eval "$PLAN_VARS"
  if [ "$DRY_RUN" = 1 ]; then
    echo "check.sh --changed --dry-run: the plan only, nothing was run"
    exit 0
  fi
fi
if [ "$CHANGED" = 1 ] && [ "$PLAN_FULL" = 1 ]; then
  echo "check.sh --changed: running the full check (the reason is above)"
elif [ "$CHANGED" = 1 ]; then
  AGENT_STALE=0
  PLUGIN_SKIPPED=0
  HELPER_SKIPPED=0
  PREFLIGHT_SKIPPED=0
  SKIPPED_LINES=""

  # Records a SKIPPED line ($1), repeated before the last line so it cannot be missed.
  changed_skip() {
    echo "$1"
    SKIPPED_LINES="${SKIPPED_LINES:+$SKIPPED_LINES
}$1"
  }

  # The builds, the CPU ctest and the window checks, in one hold of the CPU queue as on the full path: the ci build
  # when PLAN_BUILD, the ctest labels in PLAN_CTEST_LABELS (through scripts/test_counts.py, reference TinyGPU
  # device), the release build and the window checks when PLAN_RELEASE; then the binaries it built must be current.
  changed_cpp() {
    if [ -z "${EMFDTD_NO_CCACHE:-}" ] && command -v ccache >/dev/null 2>&1; then
      FDTD_CCACHE=ON
      echo "check.sh: ccache is on ($(command -v ccache); EMFDTD_NO_CCACHE=1 turns it off)"
    else
      FDTD_CCACHE=OFF
      echo "check.sh: ccache is off (not installed, or EMFDTD_NO_CCACHE is set)"
    fi
    export FDTD_CCACHE PLAN_BUILD PLAN_RELEASE PLAN_CTEST_LABELS
    python3 -I scripts/guard.py --wait --label "check.sh --changed: builds and CPU tests" -- true
    scripts/with_cpu_lock.sh -l "check.sh --changed: builds and CPU tests" python3 -I scripts/guard.py --stop-only --label "check.sh --changed: builds and CPU tests" -- sh -ec '
      # compiles at once: as many as fit the memory available now, as on the full path
      CMAKE_BUILD_PARALLEL_LEVEL=${CMAKE_BUILD_PARALLEL_LEVEL:-$(python3 -I scripts/guard.py jobs --per-job-gib 1.0)}
      export CMAKE_BUILD_PARALLEL_LEVEL
      echo "check.sh: $CMAKE_BUILD_PARALLEL_LEVEL compiles at once (memory guard)"
      if [ "$PLAN_BUILD" = 1 ]; then
        cmake --preset ci -DFDTD_CCACHE="$FDTD_CCACHE" >/dev/null
        cmake --build --preset ci
      fi
      if [ -n "$PLAN_CTEST_LABELS" ]; then
        env EMFDTD_TINYGPU_BACKEND=reference python3 -I scripts/test_counts.py ctest --preset ci -L "^($PLAN_CTEST_LABELS)$"
      fi
      if [ "$PLAN_RELEASE" = 1 ]; then
        cmake --preset release -DFDTD_CCACHE="$FDTD_CCACHE" >/dev/null
        cmake --build --preset release
        scripts/ui_farm_check.sh
        scripts/ui_drc_check.sh
        scripts/ui_font_check.sh
        scripts/ui_support_check.sh
        scripts/ui_card_guard_check.sh
      fi
      if [ "$FDTD_CCACHE" = ON ]; then ccache -s; fi
    '
    if [ "$PLAN_BUILD" = 1 ]; then python3 scripts/solver_rev_check.py --allow-dirty build/ci/apps/emfdtd/emfdtd; fi
    if [ "$PLAN_RELEASE" = 1 ]; then python3 scripts/solver_rev_check.py --allow-dirty build/release/apps/emfdtd/emfdtd; fi
  }

  # The GPU suites under the shared GPU lock, the reference TinyGPU device forced (docs/lessons.md 65).
  changed_gpu() {
    python3 -I scripts/guard.py --wait --label "check.sh --changed: GPU tests" -- true
    "$LOCK" nice -n 10 python3 -I scripts/guard.py --stop-only --label "check.sh --changed: GPU tests" -- env EMFDTD_TINYGPU_BACKEND=reference python3 -I scripts/test_counts.py ctest --preset ci -L "^(gpu|tg_cross)$"
  }

  # The plugin suite as on the full path (ruff, pytest with an empty HOME, its floor), or a SKIPPED line. The full
  # path builds build/release before it, so the preflight scenario (it dry-runs that solver) always runs there; here
  # it skips where no release build exists, which the floor need not catch: named SKIPPED at the end, or a failure
  # when this run built build/release itself.
  changed_plugin() {
    if [ ! -x plugin/.venv/bin/pytest ]; then
      PLUGIN_SKIPPED=1
      changed_skip "check.sh: the plugin suite (ruff, pytest) is SKIPPED: no plugin/.venv in this checkout"
      return 0
    fi
    CLEAN_HOME="$PWD/out/cleanhome"; mkdir -p "$CLEAN_HOME"
    (cd plugin && .venv/bin/ruff check . && .venv/bin/ruff format --check . && HOME="$CLEAN_HOME" env -u EMFDTD_FARM_HOME .venv/bin/pytest -q --cov=emfdtd_plugin --cov-fail-under=72 --junitxml=../build/plugin-junit.xml)
    python3 -I scripts/test_counts.py pytest build/plugin-junit.xml --suite plugin # its floor (docs/lessons.md 66)
    if [ "$PLAN_RELEASE" = 1 ]; then
      # this run built build/release (the cpp step comes first), so the scenario must have run, as the
      # plugin_solver step requires
      python3 -I scripts/check_plan.py junit-ran build/plugin-junit.xml plugin_solver
    elif ! python3 -I scripts/check_plan.py junit-ran build/plugin-junit.xml plugin_solver 2>/dev/null; then
      PREFLIGHT_SKIPPED=1
      changed_skip "check.sh: the plugin preflight test is SKIPPED: its scenario did not run (no build/release in this checkout; the full check builds one)"
    else
      echo "check.sh: the plugin preflight test ran against the build/release already in this checkout (this run did not rebuild it)"
    fi
  }

  # The TinyGPU helper: its ruff (the plugin venv's, from its own folder, as on the full path) and its suite in a
  # slot of the CPU queue (scripts/helper_suite.py writes its own SKIPPED line when it finds no Python).
  changed_helper() {
    if [ -x plugin/.venv/bin/ruff ]; then
      (cd src/fdtd_tg/py && ../../../plugin/.venv/bin/ruff check --config ../../../plugin/pyproject.toml . && ../../../plugin/.venv/bin/ruff format --config ../../../plugin/pyproject.toml --check .)
    else
      HELPER_SKIPPED=1
      changed_skip "check.sh: the TinyGPU helper's ruff is SKIPPED: no plugin/.venv in this checkout"
    fi
    scripts/with_cpu_lock.sh -l "check.sh --changed: TinyGPU helper suite" python3 -I scripts/helper_suite.py
  }

  for step in $PLAN_STEPS; do
    case "$step" in
      # --changed steps: begin (scripts/check_plan.py --selftest checks these arms against check_changed.json)
      version) scripts/version.sh check ;;
      cpu_lock_selftest) sh scripts/with_cpu_lock_selftest.sh >/dev/null ;;
      cpp) changed_cpp ;;
      gpu) changed_gpu ;;
      agent_pin) python3 scripts/solver_rev_check.py --agent || AGENT_STALE=1 ;;
      tidy)
        python3 -I scripts/guard.py --wait --label "check.sh --changed: clang-tidy" -- true
        scripts/with_cpu_lock.sh -l "check.sh --changed: clang-tidy" python3 -I scripts/guard.py --stop-only --label "check.sh --changed: clang-tidy" -- scripts/tidy.sh
        ;;
      format)
        # the list in a file first: a planner failure (or an empty list) stops here under set -e, which a pipe
        # into xargs would hide behind the status of xargs
        python3 -I scripts/check_plan.py files "$PLAN_FILE" format >build/check-changed/format-files
        xargs -0 "$FMT" --dry-run --Werror <build/check-changed/format-files
        ;;
      format_all) find src apps tests fuzz \( -name '*.cpp' -o -name '*.hpp' \) -print0 | xargs -0 "$FMT" --dry-run --Werror ;;
      plugin) changed_plugin ;;
      plugin_solver)
        # the one plugin test that runs the release solver just built (the whole suite replaces this step)
        if [ -x plugin/.venv/bin/pytest ]; then
          CLEAN_HOME="$PWD/out/cleanhome"; mkdir -p "$CLEAN_HOME"
          (cd plugin && HOME="$CLEAN_HOME" env -u EMFDTD_FARM_HOME .venv/bin/pytest -q tests/test_farm_preflight.py --junitxml=../build/check-changed/preflight-junit.xml)
          # its scenario must have run, not skipped for a missing build/release (the mapping names it)
          python3 -I scripts/check_plan.py junit-ran build/check-changed/preflight-junit.xml plugin_solver
        else
          PREFLIGHT_SKIPPED=1
          changed_skip "check.sh: the plugin preflight test is SKIPPED: no plugin/.venv in this checkout"
        fi
        ;;
      helper) changed_helper ;;
      doc_check) python3 scripts/doc_check.py --changed ;; # the changed files only: cheap, so outside the CPU queue
      doc_check_full) scripts/with_cpu_lock.sh -l "check.sh --changed: doc_check" python3 scripts/doc_check.py ;;
      a11y_lint) python3 scripts/a11y_lint.py ;;
      thread_lint) python3 scripts/thread_lint.py ;;
      bdd_check) python3 scripts/bdd_check.py ;;
      catch2_loop_lint)
        python3 scripts/catch2_loop_lint.py --selftest
        python3 scripts/catch2_loop_lint.py
        ;;
      standards_copy)
        # the shared standard copied unchanged: the same two lines as the full path (cheap, so always on)
        python3 -I scripts/standards_copy_check.py --selftest >/dev/null
        python3 -I scripts/standards_copy_check.py
        ;;
      selftests)
        sh scripts/check_env_selftest.sh
        python3 -I scripts/test_counts.py --selftest >/dev/null
        python3 -I scripts/check_plan.py --selftest
        ;;
      shell_lint)
        python3 -I scripts/shell_lint.py --selftest >/dev/null
        python3 -I scripts/shell_lint.py --require-version # as the full path: no shellcheck, or another version, fails
        ;;
      script_selftest)
        # plain python3, as the full path runs these: a script may import its neighbors
        for s in $PLAN_SELFTESTS; do python3 "$s" --selftest >/dev/null; done
        ;;
      antenna_selftest) python3 scripts/antenna/selftest.py >/dev/null ;;
      gerber_selftest)
        python3 scripts/gerber/selftest.py >/dev/null
        python3 scripts/gerber/fab_check_selftest.py >/dev/null
        ;;
      eagle_selftest)
        if [ -x .venv/bin/python ]; then .venv/bin/python scripts/eagle/selftest.py >/dev/null; else python3 scripts/eagle/selftest.py >/dev/null; fi
        ;;
      vna_selftest) python3 scripts/vna/nanovna_selftest.py >/dev/null ;;
      # --changed steps: end
      *) echo "check.sh --changed: unknown step $step in the plan" >&2; exit 2 ;;
    esac
  done
  # every skipped suite again at the end (helper suite, shell lint, each ctest line's allowed skips), then the plan
  for f in build/*-skipped.txt; do
    if [ -f "$f" ]; then
      SKIPPED_LINES="${SKIPPED_LINES:+$SKIPPED_LINES
}$(cat "$f")"
    fi
  done
  if [ -n "$SKIPPED_LINES" ]; then echo "$SKIPPED_LINES"; fi
  python3 -I scripts/check_plan.py report "$PLAN_FILE"
  if [ "$AGENT_STALE" = 1 ]; then
    echo "check --changed: FAILED: the farm agent's pinned solver is stale (the STALE line above says how to fix it); every other step passed"
    exit 1
  fi
  set --
  if [ "$PLUGIN_SKIPPED" = 1 ]; then set -- "$@" --skipped plugin; fi
  if [ "$PREFLIGHT_SKIPPED" = 1 ]; then set -- "$@" --skipped "plugin preflight test"; fi
  if [ "$HELPER_SKIPPED" = 1 ]; then set -- "$@" --skipped "helper ruff"; fi
  if [ -f build/helper-suite-skipped.txt ]; then set -- "$@" --skipped helper; fi
  python3 -I scripts/check_plan.py final "$PLAN_FILE" "$@"
  exit 0
fi

scripts/version.sh check
sh scripts/with_cpu_lock_selftest.sh >/dev/null # the CPU queue itself
# ccache (a compiler cache shared by every worktree on this machine; CMakeLists.txt, FDTD_CCACHE): on when it is
# installed, off with EMFDTD_NO_CCACHE=1. Always passed explicitly, ON or OFF: a value left in an existing build
# folder would otherwise stick. The trial that checked it is in out/ccache-trial-20261226/.
if [ -z "${EMFDTD_NO_CCACHE:-}" ] && command -v ccache >/dev/null 2>&1; then
  FDTD_CCACHE=ON
  echo "check.sh: ccache is on ($(command -v ccache); EMFDTD_NO_CCACHE=1 turns it off)"
else
  FDTD_CCACHE=OFF
  echo "check.sh: ccache is off (not installed, or EMFDTD_NO_CCACHE is set)"
fi
export FDTD_CCACHE
# The heavy CPU phases take a slot of the CPU queue (scripts/with_cpu_lock.sh), held for the whole phase and
# released before the GPU tests wait for their own lock.
$GUARD --wait --label "check.sh: builds and CPU tests" -- true
scripts/with_cpu_lock.sh -l "check.sh: builds and CPU tests" $GUARD --stop-only --label "check.sh: builds and CPU tests" -- sh -ec '
  # compiles at once: as many as fit the memory available now, 1.0 GiB each (of five large ci compiles
  # measured one at a time, ASan and UBSan on, the largest peaked at 0.85 GiB, 2026-12-22:
  # out/memguard-20261222/peaks-compile.txt; not every file was measured), at most the CPUs; Ninja would
  # otherwise start CPUs + 2 whatever the memory
  CMAKE_BUILD_PARALLEL_LEVEL=${CMAKE_BUILD_PARALLEL_LEVEL:-$(python3 -I scripts/guard.py jobs --per-job-gib 1.0)}
  export CMAKE_BUILD_PARALLEL_LEVEL
  echo "check.sh: $CMAKE_BUILD_PARALLEL_LEVEL compiles at once (memory guard)"
  cmake --preset ci -DFDTD_CCACHE="$FDTD_CCACHE" >/dev/null
  cmake --build --preset ci
  # through scripts/test_counts.py: ctest itself, then each Catch2 entry must have run every case its filter lists, and at least one (docs/lessons.md 66)
  env EMFDTD_TINYGPU_BACKEND=reference python3 -I scripts/test_counts.py ctest --preset ci -L "^(cpu|tg_ref)$" # anchored: -L is a regex and would also match cpu_slow (minutes under ASan); tg_ref: the TinyGPU engine on its reference device (macOS only, no GPU)
  cmake --preset release -DFDTD_CCACHE="$FDTD_CCACHE" >/dev/null
  cmake --build --preset release
  # hit counts since the last ccache -z, all worktrees on this machine together (the cache is shared)
  if [ "$FDTD_CCACHE" = ON ]; then ccache -s; fi
  if [ "$FAST" = 1 ]; then echo "check.sh --fast: the [slow] suite is skipped"; else env EMFDTD_TINYGPU_BACKEND=reference python3 -I scripts/test_counts.py ctest --preset release -L cpu_slow; fi
  scripts/ui_farm_check.sh # the Farm tab renders against a stand-in tool, every control named
  scripts/ui_drc_check.sh # the dialog on the DRC result: what it stops, waits for and writes down (no apostrophe here: this block is quoted)
  scripts/ui_font_check.sh # the same tabs with the system font at 100 % and 150 % text size
  scripts/ui_support_check.sh # the Support this project link: named, and a press records the URL instead of opening a browser
  scripts/ui_card_guard_check.sh # the card guard alarm in the window: its text, its advice, read out as a status line
'
if [ "$GPU" = 1 ]; then
  $GUARD --wait --label "check.sh: GPU tests" -- true
  # tg_cross: the TinyGPU engine on its reference device against the Vulkan engine (macOS; needs this GPU, no eGPU).
  # Its ctest entry sets no device (a hand run with EMFDTD_TINYGPU_BACKEND=tinygpu compares the card), so this line
  # forces the reference device itself, besides the cleaning above: check.sh never opens a card (docs/lessons.md 65)
  "$LOCK" nice -n 10 $GUARD --stop-only --label "check.sh: GPU tests" -- env EMFDTD_TINYGPU_BACKEND=reference python3 -I scripts/test_counts.py ctest --preset ci -L "^(gpu|tg_cross)$"
fi

# A binary built from older sources than the last solver change must not pass for a healthy tree (a stale pinned
# farm solver once ran jobs for a day). The local binaries may be dirty (uncommitted edits are being tested); the
# farm agent's pinned solver may not, and a stale one fails with the command that fixes it. Cheap: runs under
# --fast too. See scripts/solver_rev_check.py. A stale farm solver fails the check at the end, not here: stopping here
# skipped every later step (tidy, ruff, pytest, doc_check) after each solver commit until the farm was re-pinned
# (2026-12-10), so a change was tested on less than it seemed.
python3 scripts/solver_rev_check.py --allow-dirty build/ci/apps/emfdtd/emfdtd build/release/apps/emfdtd/emfdtd
AGENT_STALE=0
python3 scripts/solver_rev_check.py --agent || AGENT_STALE=1

# clang-tidy: always, except in --fast when no C++ file under src/ or apps/ differs from the branch's base (committed,
# uncommitted or new): a push that adds a tidy finding fails CI (the ratchet), and --fast hid it once. The base is the
# merge base with origin/develop (work happens on develop; main holds releases only, 2026-12-26), else with
# origin/main; with neither (a shallow clone) tidy runs. The merge base, not the branch tip: once develop moves on,
# diffing against its tip would count develop's newer commits as this branch's changes.
TIDY=1
if [ "$FAST" = 1 ]; then
  BASE=$(git merge-base HEAD origin/develop 2>/dev/null || git merge-base HEAD origin/main 2>/dev/null || true)
  CPP_CHANGED=$( { { [ -n "$BASE" ] && git diff --name-only "$BASE"; } 2>/dev/null || echo src/unknown.cpp; git ls-files --others --exclude-standard; } | grep -E '^(src|apps)/.*\.(cpp|hpp|mm)$' || true)
  if [ -z "$CPP_CHANGED" ]; then TIDY=0; echo "check.sh --fast: clang-tidy is skipped (no C++ under src/ or apps/ changed)"; fi
fi
if [ "$TIDY" = 1 ]; then
  $GUARD --wait --label "check.sh: clang-tidy" -- true
  scripts/with_cpu_lock.sh -l "check.sh: clang-tidy" $GUARD --stop-only --label "check.sh: clang-tidy" -- scripts/tidy.sh # needs build/ci
fi

find src apps tests fuzz -name '*.cpp' -o -name '*.hpp' | xargs "$FMT" --dry-run --Werror

SKIPPED_LINES=""
if [ ! -x plugin/.venv/bin/pytest ]; then
  # a worktree has no venv of its own: say so, so a skipped suite is never read as a passed one
  SKIPPED_LINES="check.sh: the plugin suite (ruff, pytest) is SKIPPED: no plugin/.venv in this checkout"
  echo "$SKIPPED_LINES"
fi
if [ -x plugin/.venv/bin/pytest ]; then
  # pytest runs with an empty HOME and no farm home variable, as on CI: a test that reads the farm state of the
  # machine it runs on (the farm enabled here, not on CI) passed locally and failed on CI once
  CLEAN_HOME="$PWD/out/cleanhome"; mkdir -p "$CLEAN_HOME"
  (cd plugin && .venv/bin/ruff check . && .venv/bin/ruff format --check . && HOME="$CLEAN_HOME" env -u EMFDTD_FARM_HOME .venv/bin/pytest -q --cov=emfdtd_plugin --cov-fail-under=72 --junitxml=../build/plugin-junit.xml)
  python3 -I scripts/test_counts.py pytest build/plugin-junit.xml --suite plugin # its floor (docs/lessons.md 66)
  # the TinyGPU helper lints as the plugin (Python 3.9), from its own folder as CI does (import sorting depends on
  # the folder ruff runs in)
  (cd src/fdtd_tg/py && ../../../plugin/.venv/bin/ruff check --config ../../../plugin/pyproject.toml . && ../../../plugin/.venv/bin/ruff format --config ../../../plugin/pyproject.toml --check .)
fi
# The TinyGPU helper's scenarios (the card guard's revert checks among them; fakes and the reference device, no
# card), hermetic, in a slot of the CPU queue: scripts/helper_suite.py says which Python it found, or a loud
# SKIPPED line (EMFDTD_HELPER_VENV_ROOT borrows another checkout's venvs, e.g. from a worktree)
scripts/with_cpu_lock.sh -l "check.sh: TinyGPU helper suite" python3 -I scripts/helper_suite.py
# Every function has a comment (ratchet). After the build: it needs build/ci/compile_commands.json. Parsing every
# file takes about 75 s of CPU time, so it is in --fast too.
scripts/with_cpu_lock.sh -l "check.sh: doc_check" python3 scripts/doc_check.py
python3 scripts/a11y_lint.py # every control the window draws is told to a screen reader (cheap)
python3 scripts/thread_lint.py # threads start only through core::parallelFor (cheap)
python3 scripts/bdd_check.py # BDD conformance: every scenario has a Then, no new bare tests (ratchet)
# two lines, not `a && b`: under set -e a failing `a` in an && list does not stop the script (lessons 64)
python3 scripts/catch2_loop_lint.py --selftest # the lint's own examples and gates (cheap)
python3 scripts/catch2_loop_lint.py # a section in a loop names the loop's value (cheap; docs/lessons.md 64)
# CODING-STANDARDS.md is the shared standard copied unchanged: its SHA-256 must be the one pinned in
# docs/standards-enforcement.md (an edit goes to the shared draft first); the self-test plants an edited copy (cheap)
python3 -I scripts/standards_copy_check.py --selftest >/dev/null
python3 -I scripts/standards_copy_check.py
# Test counts and shell scripts (docs/lessons.md 66), each on its own line: the count check's planted mismatches
# must fail; every shell script parses with its shebang's shell (/bin/bash is bash 3.2 on macOS), then the ratchet
# of shellcheck findings (scripts/shellcheck_baseline.json). --require-version: while GitHub CI is paused this run
# is the gate, so a missing shellcheck or another version than the baseline's fails here too (cheap)
python3 -I scripts/test_counts.py --selftest >/dev/null
python3 -I scripts/shell_lint.py --selftest >/dev/null
python3 -I scripts/shell_lint.py --require-version
python3 scripts/antenna/selftest.py >/dev/null # closed-form checks of the antenna helper scripts
python3 scripts/gerber/selftest.py >/dev/null # Gerber and Excellon tools (skipped without numpy)
python3 scripts/gerber/fab_check_selftest.py >/dev/null # the fab files against the model (skipped without numpy)
# the Eagle board converter (skipped without shapely; it lives in the root .venv when installed there)
if [ -x .venv/bin/python ]; then .venv/bin/python scripts/eagle/selftest.py >/dev/null; else python3 scripts/eagle/selftest.py >/dev/null; fi
python3 scripts/vna/nanovna_selftest.py >/dev/null # the NanoVNA V2 reader against a fake device (POSIX)
python3 scripts/port_record.py --selftest >/dev/null # the port voltage record reader (scan skipped without numpy)
# every skipped suite again at the end, so it cannot be missed in the last lines of the output
for f in build/*-skipped.txt; do # helper suite, shell lint, each ctest line's allowed skips
  if [ -f "$f" ]; then
    SKIPPED_LINES="${SKIPPED_LINES:+$SKIPPED_LINES
}$(cat "$f")"
  fi
done
if [ -n "$SKIPPED_LINES" ]; then echo "$SKIPPED_LINES"; fi
if [ "$AGENT_STALE" = 1 ]; then
  echo "check: FAILED: the farm agent's pinned solver is stale (the STALE line above says how to fix it); every other step passed"
  exit 1
fi
if [ "$FAST" = 1 ]; then echo "check: ok (fast: the [slow] solver suite was not run)"; else echo "check: ok"; fi
