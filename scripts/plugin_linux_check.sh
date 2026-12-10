#!/bin/sh
# Runs the plugin's ruff and pytest in a Linux container (python:3.9), as the CI's plugin job does, so a change under
# plugin/ is tried on Linux before it merges (docs/lessons.md 43: Linux tools differ from macOS's, e.g. `ps` cuts a
# line to $COLUMNS). Needs Docker. Usage: scripts/plugin_linux_check.sh [PYTEST ARGS...] (default: the whole suite).
# Prints the FAILED lines and the summary; exits with pytest's status. Failures already recorded in docs/PLAN.md (two
# long-line farm scenarios in this aarch64 container, 2026-12-07) are not new; anything else is.
set -eu

root=$(cd "$(dirname "$0")/.." && pwd)
command -v docker >/dev/null 2>&1 || { echo "plugin_linux_check: docker is not installed" >&2; exit 2; }

# COLUMNS=80 as on the GitHub runner (procps cuts `ps` output to it); a long --basetemp like the runner's
# /tmp/pytest-of-runner/... path, which is what made a cut command line show (lesson 43). The packages are CI's
# (.github/workflows/ci.yml, plugin job); the repository is mounted read-only and copied inside the container.
exec docker run --rm -e COLUMNS=80 -v "$root":/src:ro python:3.9 sh -c '
  set -e
  cp -r /src /tmp/repo
  # the CI plugin job has no build: a macOS solver copied from build/ made the captured-dry-run scenario run a
  # Mach-O binary on Linux and fail instead of skipping (2026-12-10). Only the copy inside the container is removed.
  rm -rf /tmp/repo/build
  cd /tmp/repo/plugin
  pip install -q pytest pytest-bdd pytest-cov ruff "kicad-python==0.8.0" "numpy==2.0.2" >/dev/null 2>&1
  ruff check . && ruff format --check .
  set +e
  python -m pytest -q -p no:cacheprovider --basetemp=/tmp/pytest-of-runner-longer-path "$@" > /tmp/pytest.out 2>&1
  status=$?
  grep -E "^FAILED|passed|failed" /tmp/pytest.out | cut -c1-160
  exit $status
' plugin_linux_check "$@"
