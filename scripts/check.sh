#!/bin/sh
# One command for "is the tree healthy": build, CPU tests, formatting, Python lint and tests. The builds and
# tests take a slot of the CPU queue (scripts/with_cpu_lock.sh).
#   scripts/check.sh          CPU tests only (runs anywhere)
#   scripts/check.sh --gpu    also GPU tests, under the shared GPU lock
#   scripts/check.sh --fast   skip the [slow] solver suite (about 6 minutes), and clang-tidy unless a C++ file under
#                             src/ or apps/ differs from the branch's base on develop: for changes that do not touch the solver
#                             (UI, farm, plugin, docs, CLI output). Everything else still runs. The flags can
#                             be combined; the default, CI and releases run everything.
set -eu
GPU=0
FAST=0
for arg in "$@"; do
  case "$arg" in
    --gpu) GPU=1 ;;
    --fast) FAST=1 ;;
    *) echo "check.sh: unknown option $arg (use --gpu, --fast)" >&2; exit 2 ;;
  esac
done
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
