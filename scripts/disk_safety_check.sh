#!/bin/sh
# End to end, on the CPU backend, the refusals that keep a run from filling a disk or treading on another run
# (docs/PLAN.md, the resource-safety audit of 2026-12-28, findings 3.2 and 6.2). Every case here refuses before
# the solve, so it is quick under the sanitizers too; the cases that solve (the override, a checkpoint that does
# not fit) are in scripts/checkpoint_check.sh. Usage: disk_safety_check.sh EMFDTD SCRATCH_DIR (ctest runs it;
# the scratch folder is recreated). PYTHON names the Python to use (default python3; ctest sets it on Windows).
set -eu
BIN=$1
T=$2
PY=${PYTHON:-python3}
rm -rf "$T"
mkdir -p "$T"
fail() { echo "disk_safety_check: $*" >&2; exit 1; }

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
FLAGS="--cpu --set mesh_preset=coarse --set max_steps=800"

# 1. A margin no disk has (1e9 MB = 1 PB, the setting's top): the run is refused before the solver is built,
#    naming both figures and the folder, and leaves no run folder.
mkdir -p "$T/full"
write_board "$T/full"
set +e
"$BIN" "$T/full/snap.json" $FLAGS --set disk_free_margin_mb=1e9 > "$T/full.out" 2>&1
code=$?
set -e
[ "$code" = 1 ] || fail "a run that cannot fit exited $code, not 1: $(tail -3 "$T/full.out")"
grep -q "not enough free disk space" "$T/full.out" || fail "the refusal does not say why: $(tail -3 "$T/full.out")"
grep -q "disk_space_check=off" "$T/full.out" || fail "the refusal does not name the override: $(tail -3 "$T/full.out")"
grep -q "em-fdtd.results" "$T/full.out" || fail "the refusal does not name the folder: $(tail -3 "$T/full.out")"
grep -q "^backend:" "$T/full.out" && fail "the refused run built a solver: $(grep '^backend:' "$T/full.out")"
ls -d "$T"/full/em-fdtd/results/run-* >/dev/null 2>&1 && fail "the refused run made a results folder"

# 2. The dry run reports the free space and the need (docs/cli-json.md, "disk"), and does not refuse.
"$BIN" "$T/full/snap.json" $FLAGS --set disk_free_margin_mb=1e9 --dry-run --json > "$T/dry.json" 2> "$T/dry.err" ||
  fail "the dry run failed: $(tail -3 "$T/dry.err")"
"$PY" -I - "$T/dry.json" <<'EOF' || fail "the dry run's disk figures are wrong"
import json, sys
d = json.load(open(sys.argv[1]))["disk"]
assert d["check"] == "on" and d["fits"] is False, d
assert d["margin_bytes"] == 1e9 * 1e6 and d["need_bytes"] >= d["margin_bytes"], d
assert isinstance(d["free_bytes"], int) and d["free_bytes"] > 0, d
assert d["folder"].endswith("results"), d
assert d["checkpoint_state_bytes"] > 0, d
EOF

# 3. A second run on a checkpoint folder another process holds (here a Python flock(2) holder, the call the
#    solver makes) is refused at once, and the holder's files are not touched. POSIX only: Windows' Python has no
#    fcntl, and its lock (LockFileEx) is the one tests/cpu/disk_space_test.cpp checks in-process.
if "$PY" -I -c "import fcntl" 2>/dev/null; then
  mkdir -p "$T/lock/ck"
  write_board "$T/lock"
  echo keep > "$T/lock/ck/ckpt.a"
  mkfifo "$T/held" "$T/release"
  "$PY" -I - "$T/lock/ck/lock" "$T/held" "$T/release" <<'EOF' &
import fcntl, sys
f = open(sys.argv[1], "a")
fcntl.flock(f, fcntl.LOCK_EX)
with open(sys.argv[2], "w") as held:  # tells the script the lock is held
    held.write("held\n")
with open(sys.argv[3]) as release:  # blocks until the script lets go
    release.read()
EOF
  holder=$!
  read -r _ < "$T/held"
  set +e
  "$BIN" "$T/lock/snap.json" $FLAGS --checkpoint-dir "$T/lock/ck" > "$T/lock.out" 2>&1
  code=$?
  set -e
  echo done > "$T/release"
  wait "$holder"
  [ "$code" = 1 ] || fail "a second run on a held checkpoint folder exited $code, not 1: $(tail -3 "$T/lock.out")"
  grep -q "in use by another run" "$T/lock.out" || fail "the refusal does not say why: $(tail -3 "$T/lock.out")"
  [ "$(cat "$T/lock/ck/ckpt.a")" = keep ] || fail "the refused run touched the holder's checkpoint"
else
  echo "disk_safety_check: the lock case SKIPPED (this Python has no fcntl)"
fi
echo "disk_safety_check: ok"
