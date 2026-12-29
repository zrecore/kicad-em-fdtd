#!/bin/sh
# Runs the plugin's ruff and pytest in a Linux container (python:3.9), as the CI's plugin job does, so a change under
# plugin/ is tried on Linux before it merges (docs/lessons.md 43: Linux tools differ from macOS's, e.g. `ps` cuts a
# line to $COLUMNS). Needs Docker. Usage: scripts/plugin_linux_check.sh [--list] [PYTEST ARGS...] (default: the whole
# suite). Prints the FAILED lines and the summary; exits with pytest's status. Failures already recorded in
# docs/PLAN.md (two long-line farm scenarios in this aarch64 container, 2026-12-07) are not new; anything else is.
# --list only prints the size of the copy the container would make and its top-level entries, then exits.
set -eu

root=$(cd "$(dirname "$0")/.." && pwd)
command -v docker >/dev/null 2>&1 || { echo "plugin_linux_check: docker is not installed" >&2; exit 2; }
list=0
if [ "${1:-}" = "--list" ]; then
  list=1
  shift
fi

# The repository is mounted read-only and copied inside the container. Only the source is copied (the
# 2026-12-28 resource-safety audit, 3.1: `cp -r` of the whole tree copied out/, about 113 GiB, into the container's
# disk before anything was removed): out/ (experiment outputs), build/ (a macOS solver there made the
# captured-dry-run scenario run a Mach-O binary on Linux and fail instead of skipping, 2026-12-10; the CI plugin
# job has no build), every .venv, .git (the tests make their own repositories) and .claude (worktrees, each a
# whole tree). A copy above MAX_COPY_BYTES is refused before anything is written: the source is about 10 MB (9.3 MB
# measured 2026-12-28, `--list`), so 1 GiB means something large slipped in.
MAX_COPY_BYTES=${PLUGIN_LINUX_CHECK_MAX_BYTES:-1073741824} # 1 GiB; the variable lowers it for a test of the refusal
# COLUMNS=80 as on the GitHub runner (procps cuts `ps` output to it); a long --basetemp like the runner's
# /tmp/pytest-of-runner/... path, which is what made a cut command line show (lesson 43). The packages are CI's
# (.github/workflows/ci.yml, plugin job).
exec docker run --rm -e COLUMNS=80 -e MAX_COPY_BYTES="$MAX_COPY_BYTES" -e LIST="$list" -v "$root":/src:ro python:3.9 sh -c '
  set -e
  # GNU tar: .venv anywhere (unanchored), the rest only at the top (anchored)
  source_tar() {
    tar -C /src --exclude=.venv --anchored --exclude=./out --exclude=./build --exclude=./.git \
      --exclude=./.claude -cf - .
  }
  # counted as a stream that stops one byte past the limit, so an oversized tree is never written anywhere
  size=$(source_tar | head -c $((MAX_COPY_BYTES + 1)) | wc -c)
  if [ "$size" -gt "$MAX_COPY_BYTES" ]; then
    echo "plugin_linux_check: the copy would be over $MAX_COPY_BYTES bytes; refusing (what is large in the tree?)" >&2
    exit 2
  fi
  if [ "$LIST" = 1 ]; then
    echo "plugin_linux_check: the copy would be $size bytes; top-level entries:"
    source_tar | tar -tf - | cut -d/ -f2 | sort -u | tr "\n" " "
    echo
    exit 0
  fi
  mkdir -p /tmp/repo
  # dash has no pipefail: the creating side writes its own status, so a tar that fails part way (an unreadable
  # file) stops the check instead of leaving a silently cut copy
  set +e
  { source_tar; echo $? > /tmp/tar-create.status; } | tar -C /tmp/repo -xf -
  extract=$?
  set -e
  create=$(cat /tmp/tar-create.status)
  if [ "$create" != 0 ] || [ "$extract" != 0 ]; then
    echo "plugin_linux_check: copying the source failed (tar create $create, extract $extract)" >&2
    exit 2
  fi
  cd /tmp/repo/plugin
  pip install -q pytest pytest-bdd pytest-cov ruff "hypothesis==6.141.1" "kicad-python==0.8.0" "numpy==2.0.2" >/dev/null 2>&1
  ruff check . && ruff format --check .
  set +e
  python -m pytest -q -p no:cacheprovider --basetemp=/tmp/pytest-of-runner-longer-path "$@" > /tmp/pytest.out 2>&1
  status=$?
  grep -E "^FAILED|passed|failed" /tmp/pytest.out | cut -c1-160
  exit $status
' plugin_linux_check "$@"
