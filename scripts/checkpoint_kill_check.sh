#!/bin/sh
# Requirement (f) of the farm's held pauses (out/resource-audit-20261228/pr-c/DISK-GATING-DESIGN.md): a resumed run
# that is killed (SIGKILL, no chance to clean up) after it has read its checkpoint leaves one the next resume can
# use, and that resume ends with the uninterrupted run's S11 byte for byte. The run is paused (exit 75), resumed
# and killed twice (right after "resuming from the checkpoint", then while a new generation's ckpt.tmp exists),
# then resumed to the end. Each kill is proven to have landed: the killed process's status is 137 (SIGKILL) and no
# s11.s1p exists yet; the second also leaves its ckpt.tmp behind, so it landed inside a checkpoint write (a kill
# that misses the write is retried, a bounded number of times). A resume that finishes before its kill proves
# nothing and fails the check.
# Usage: checkpoint_kill_check.sh EMFDTD SCRATCH_DIR cpu|gpu. The scratch folder is deleted and made again, so it
# must be .../test-tmp/checkpoint... (scripts/checkpoint_check.sh passes its own scratch folder's kill/, the gpu
# ctest test-tmp/checkpoint_kill_gpu_e2e). gpu is the Vulkan backend only, and only under the shared GPU lock (the
# ctest label gpu: check.sh --gpu takes the lock; this script does not). POSIX only: on Windows the check is
# SKIPPED with exit 77 (Git's sh has no SIGKILL of a native process with a 137 status to prove the kill by).
# The gate for gpu: the reference run (run to its end, never killed) must say "backend: GPU (", or the check
# fails before any other solver is started; each later run is checked again before it is
# stopped or killed. A gpu solver the check has to abandon (a failure, a time limit) gets SIGTERM, never SIGKILL:
# SIGTERM pauses a Vulkan run and makes a TinyGPU run close its card first (docs/tinygpu.md).
set -eu
BIN=$1
T=$2
BACKEND=$3
PID=""    # the solver this script started and has not reaped yet (ended by end_solver if the check fails)
STATUS="" # the status of the last solver reaped by reap
# Ends a solver still running when the check gives up, and only while the pid still runs this check's binary
# (a pid that is anything else gets no signal): SIGKILL on the CPU; on the GPU SIGTERM and up to 120 s for it to
# exit, after which it is left running and named (never SIGKILLed: it could hold a card).
end_solver() {
  [ -n "$PID" ] || return 0
  case "$(ps -ww -p "$PID" -o args= 2>/dev/null || true)" in
  "$BIN "*) ;;
  *) # ended already (a zombie or gone) or not ours: reap our own child if it is one, signal nothing
    wait "$PID" 2>/dev/null || true
    PID=""
    return 0
    ;;
  esac
  if [ "$BACKEND" = gpu ]; then
    kill -TERM "$PID" 2>/dev/null || true
    n=0
    while kill -0 "$PID" 2>/dev/null && [ "$n" -lt 1200 ]; do
      sleep 0.1
      n=$((n + 1))
    done
    if kill -0 "$PID" 2>/dev/null; then
      echo "checkpoint_kill_check: solver pid $PID left running: it did not exit within 120 s of SIGTERM" >&2
      PID=""
      return 0
    fi
  else
    kill -KILL "$PID" 2>/dev/null || true
  fi
  wait "$PID" 2>/dev/null || true
  PID=""
}
# Prints the reason, ends a solver still running (end_solver) and exits 1.
fail() {
  end_solver
  echo "checkpoint_kill_check: $*" >&2
  exit 1
}
# no solver outlives the check, however it ends
trap 'end_solver' EXIT
trap 'exit 1' INT TERM

case "$(uname -s)" in
MINGW* | MSYS* | CYGWIN*)
  # 77: ctest's SKIP_RETURN_CODE for this script (tests/CMakeLists.txt), so it shows as skipped, not passed
  echo "checkpoint_kill_check: SKIPPED on Windows (the kill block needs POSIX SIGKILL and its 137 status)"
  exit 77
  ;;
esac
# the folder is deleted first: refuse anything but a test scratch folder, and any path that climbs out of one
case "$T" in
*/../* | */..) fail "the scratch folder must not contain '..', not '$T' (it is deleted and made again)" ;;
*/test-tmp/checkpoint*) ;;
*) fail "the scratch folder must be .../test-tmp/checkpoint..., not '$T' (it is deleted and made again)" ;;
esac
case "$BACKEND" in
cpu) FLAGS="--cpu" ;;
# Vulkan, never a TinyGPU card: emfdtd opens a card only when --device (or EMFDTD_DEVICE) names one
# (apps/emfdtd/main.cpp, fdtd_tg::isCardSelector), and a helper must never be killed with the card open
# (docs/tinygpu.md); every run below is also checked to say "backend: GPU (" before it can be killed.
gpu) FLAGS="--gpu" ;;
*) fail "the backend must be cpu or gpu, not '$BACKEND'" ;;
esac
unset EMFDTD_DEVICE
# 4000 steps: long enough that a resume writes several checkpoints before it ends (the design's measured runs)
FLAGS="$FLAGS --set mesh_preset=coarse --set max_steps=4000"
rm -rf "$T"
mkdir -p "$T"

# The board: two pads, a 50 ohm port and a 100 ohm load (the same JSON as scripts/checkpoint_check.sh).
write_board() {
  cat > "$1/snap.json" <<'J'
{"format":"kicad-em-fdtd.snapshot","version":1,"board":{"name":"load"},
 "outline":[[0,0],[0.01,0],[0.01,0.01],[0,0.01]],
 "stackup":[{"name":"F.Cu","kind":"copper"},
            {"name":"core","kind":"dielectric","thickness":0.0008,"epsilon_r":4.4,"loss_tangent":0.0}],
 "copper":[{"layer":"F.Cu","owner":"","net":"A","polygon":[[0.0012,0.0012],[0.0029,0.0012],[0.0029,0.0088],[0.0012,0.0088]]},
           {"layer":"F.Cu","owner":"","net":"B","polygon":[[0.0051,0.0012],[0.0088,0.0012],[0.0088,0.0088],[0.0051,0.0088]]}],
 "vias":[],"components":[],
 "ports":[{"name":"P1","layer":"F.Cu","a":[0.003,0.004],"b":[0.005,0.004],"width":0.0022,"impedance":50},
          {"name":"load","layer":"F.Cu","a":[0.003,0.007],"b":[0.005,0.007],"width":0.0022,"impedance":100}]}
J
}

# Starts the solver in the background with LOG as its output and the remaining arguments: PID is its pid (a direct
# child of this shell, so wait gives its own status). Usage: start LOG ARGS...
start() {
  log=$1
  shift
  "$BIN" "$@" > "$log" 2>&1 &
  PID=$!
}

# Reaps the solver started last: STATUS is its exit status (137 when SIGKILL ended it).
reap() {
  set +e
  wait "$PID"
  STATUS=$?
  set -e
  PID=""
}

# The check's own time limits, which come before ctest's (TIMEOUT 2400 for checkpoint_kill_gpu, 3600 for
# checkpoint_cli, tests/CMakeLists.txt): WAIT_S for one line or file of a running solver, RUN_S for a whole run
# (the reference and the final resume). Worst case RUN_S + 2 x WAIT_S (the pause, the first resume) + 5 x 2 x
# WAIT_S (the retried resumes) + RUN_S = 2040 s; a whole check takes 30 to 70 s here (2026-12-29).
WAIT_S=120
RUN_S=300

# Waits until the shell test CONDITION (a string for eval) holds while the solver runs, at most WAIT_S. Returns 0
# when it holds, 1 when the solver ended first; fails the check at the time limit. Event-driven in the only sense a
# POSIX shell allows: it waits for the line or the file itself, checking every 10 ms, never a fixed delay.
# Usage: wait_until DESCRIPTION CONDITION
wait_until() {
  limit=$(($(date +%s) + WAIT_S))
  while :; do
    if eval "$2"; then return 0; fi
    kill -0 "$PID" 2>/dev/null || {
      eval "$2" && return 0 # it came true as the solver ended
      return 1
    }
    [ "$(date +%s)" -lt "$limit" ] || fail "waited $WAIT_S s for $1"
    sleep 0.01
  done
}

# Runs the solver to its end with LOG as its output, at most RUN_S (then the check fails and end_solver stops
# it): STATUS is its exit status. Usage: run_to_end LOG ARGS...
run_to_end() {
  start "$@"
  limit=$(($(date +%s) + RUN_S))
  while kill -0 "$PID" 2>/dev/null; do
    [ "$(date +%s)" -lt "$limit" ] || fail "a run took more than $RUN_S s: $(tail -3 "$log")"
    sleep 0.05
  done
  reap
}

# SIGKILLs the solver started last, after making sure the pid is still that solver: alive and running this
# script's emfdtd binary (ps's command line starts with its path). A pid that is anything else is never sent
# SIGKILL (a stray one to a TinyGPU helper is the one outcome this check must never cause): the check fails.
kill_solver() {
  args=$(ps -ww -p "$PID" -o args= 2>/dev/null || true)
  case "$args" in
  "$BIN "*) kill -KILL "$PID" ;;
  *) fail "pid $PID is not this check's live solver (ps: '${args:-gone}'; it may have ended first): not killed" ;;
  esac
}

# Fails unless LOG says the run is on the Vulkan GPU (gpu) or the CPU (cpu): printed before the solve starts and
# before "resuming", so it is checked before any kill.
require_backend() {
  case "$BACKEND" in
  cpu) grep -q "^backend: CPU reference" "$1" || fail "not on the CPU: $(grep '^backend' "$1" || tail -3 "$1")" ;;
  gpu) grep -q "^backend: GPU (" "$1" || fail "not on the Vulkan GPU (not killed: SIGTERM): $(grep '^backend' "$1" || tail -3 "$1")" ;;
  esac
}

mkdir -p "$T/ref" "$T/k/ck"
write_board "$T/ref"
write_board "$T/k"
CK="$T/k/ck"
run_to_end "$T/ref.out" "$T/ref/snap.json" $FLAGS
[ "$STATUS" = 0 ] || fail "the reference run exited $STATUS: $(tail -3 "$T/ref.out")"
require_backend "$T/ref.out"
REF=$(ls -d "$T"/ref/em-fdtd/results/run-*)/s11.s1p

# 1. Pause: the stop file once the first checkpoint is written (whatever the setup time of the backend).
start "$T/p1.out" "$T/k/snap.json" $FLAGS --checkpoint-dir "$CK" --checkpoint-every 0.05
wait_until "the first checkpoint" 'grep -q "^checkpoint: step" "$T/p1.out"' ||
  fail "the run ended before its first checkpoint: $(tail -3 "$T/p1.out")"
require_backend "$T/p1.out"
touch "$CK/stop"
reap
[ "$STATUS" = 75 ] || fail "the paused run exited $STATUS, not 75: $(tail -3 "$T/p1.out")"
PAUSE=$(sed -n 's/^paused: checkpoint at step \([0-9]*\).*/\1/p' "$T/p1.out")
[ -n "$PAUSE" ] || fail "no 'paused:' line: $(tail -3 "$T/p1.out")"
RUN=$(ls -d "$T"/k/em-fdtd/results/run-*)
[ -e "$RUN/s11.s1p" ] && fail "the paused run wrote an s11.s1p"
[ -e "$CK/ckpt.tmp" ] && fail "the pause left a ckpt.tmp"

# Proves the kill of the solver whose output is LOG landed while it ran: status 137 and no s11.s1p. Usage:
# killed LOG WHAT
killed() {
  [ "$STATUS" = 137 ] || fail "$2 exited $STATUS, not 137 (SIGKILL): the kill did not land: $(tail -3 "$1")"
  [ -e "$RUN/s11.s1p" ] && fail "$2 wrote s11.s1p before the kill: the kill did not land"
  [ -e "$CK/ckpt.a" ] || [ -e "$CK/ckpt.b" ] || fail "$2 left no checkpoint generation"
  return 0
}

# 2a. Resume, SIGKILL at its "resuming from the checkpoint" line (the state is read, no step taken yet). Its
#     checkpoint interval is 600 s (counted from the first step: docs/checkpoint.md), so no write can start before
#     the kill, however late a loaded machine lets it land: "no ckpt.tmp" below is then certain, with no retry.
start "$T/r1.out" "$T/k/snap.json" $FLAGS --checkpoint-dir "$CK" --checkpoint-every 600 --resume
wait_until "the resume's 'resuming' line" 'grep -q "^resuming from the checkpoint" "$T/r1.out"' ||
  fail "the first resume ended before it said it was resuming: $(tail -3 "$T/r1.out")"
require_backend "$T/r1.out"
kill_solver
reap
killed "$T/r1.out" "the resume killed at 'resuming'"
grep -q "^resuming from the checkpoint at step $PAUSE" "$T/r1.out" || fail "the first resume did not start at step $PAUSE"
[ -e "$CK/ckpt.tmp" ] && fail "a resume with no checkpoint due left a ckpt.tmp"
grep -q "^checkpoint: step" "$T/r1.out" && fail "the first resume wrote a checkpoint with none due"

# 2b. Resume, SIGKILL while a new generation's ckpt.tmp exists (after this resume has written one checkpoint of its
#     own, so the kill is mid-solve); the kill must leave the ckpt.tmp (it landed inside the write). The window is
#     short, so a kill that misses it is retried, at most 5 times.
attempt=0
LAST=""
while :; do
  attempt=$((attempt + 1))
  [ "$attempt" -le 5 ] || fail "5 resumes were killed and none inside a checkpoint write (no ckpt.tmp left)"
  [ -e "$CK/ckpt.tmp" ] && fail "a ckpt.tmp exists before resume $attempt starts"
  log="$T/r2-$attempt.out"
  start "$log" "$T/k/snap.json" $FLAGS --checkpoint-dir "$CK" --checkpoint-every 0.05 --resume
  wait_until "a checkpoint of resume $attempt" 'grep -q "^checkpoint: step" "$log"' ||
    fail "resume $attempt ended before it wrote a checkpoint: $(tail -3 "$log")"
  require_backend "$log"
  wait_until "a ckpt.tmp of resume $attempt" '[ -e "$CK/ckpt.tmp" ]' ||
    fail "resume $attempt ended before its next checkpoint write: $(tail -3 "$log")"
  kill_solver
  reap
  killed "$log" "resume $attempt, killed while a ckpt.tmp existed,"
  LAST=$(sed -n 's/^checkpoint: step \([0-9]*\) written.*/\1/p' "$log" | tail -1)
  if [ -e "$CK/ckpt.tmp" ]; then
    echo "checkpoint_kill_check: resume $attempt killed inside a checkpoint write (ckpt.tmp of $(wc -c < "$CK/ckpt.tmp" | tr -d ' ') bytes left; last whole one at step $LAST)"
    break
  fi
  echo "checkpoint_kill_check: resume $attempt was killed outside a checkpoint write; again"
done

# 3. Resume to the end: from the newest whole generation (the last one the killed resume wrote, not its partial
#    ckpt.tmp), in the same results folder, with the uninterrupted run's S11 byte for byte.
run_to_end "$T/final.out" "$T/k/snap.json" $FLAGS --checkpoint-dir "$CK" --resume
[ "$STATUS" = 0 ] || fail "the final resume exited $STATUS: $(tail -3 "$T/final.out")"
require_backend "$T/final.out"
grep -q "^resuming from the checkpoint at step $LAST " "$T/final.out" ||
  fail "the final resume did not start from step $LAST, the newest whole checkpoint: $(grep '^resuming' "$T/final.out")"
[ "$(ls -d "$T"/k/em-fdtd/results/run-* | wc -l | tr -d " ")" = 1 ] || fail "a resume made a second results folder"
cmp "$REF" "$RUN/s11.s1p" || fail "the S11 after two killed resumes differs from the uninterrupted run's"
echo "checkpoint_kill_check: ok ($BACKEND: paused at step $PAUSE; one resume killed at 'resuming', one inside a"
echo "  checkpoint write after $attempt attempt(s); the final resume started at step $LAST; identical S11)"
