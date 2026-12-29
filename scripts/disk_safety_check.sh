#!/bin/sh
# End to end, on the CPU backend, the refusals that keep a run from filling a disk or treading on another run
# (docs/PLAN.md, the resource-safety audit of 2026-12-28, findings 3.2 and 6.2). Every case here refuses before
# the solve, so it is quick under the sanitizers too; the cases that solve (the override, a checkpoint that does
# not fit) are in scripts/checkpoint_check.sh. Usage: disk_safety_check.sh EMFDTD SCRATCH_DIR (ctest runs it;
# the scratch folder is recreated, so it must be a folder named disk_safety* inside a test-tmp folder, as ctest
# passes it: build/<preset>/test-tmp/disk_safety_e2e). PYTHON names the Python to use (default python3; ctest
# sets it on Windows).
set -eu
BIN=$1
T=$2
PY=${PYTHON:-python3}
fail() { echo "disk_safety_check: $*" >&2; exit 1; }
# the folder is deleted first: refuse anything but a test scratch folder (a mistyped argument must not remove a
# folder that holds work)
case "$T" in
*/test-tmp/disk_safety*) ;;
*) fail "the scratch folder must be .../test-tmp/disk_safety..., not '$T' (it is deleted and made again)" ;;
esac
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
FLAGS="--cpu --set mesh_preset=coarse --set max_steps=800"

# The marker lines a disk refusal writes on stderr (docs/cli-json.md, "disk"): exactly COUNT of them in FILE, each
# `emfdtd disk-refused: need_bytes=<integer> free_bytes=<integer>` with free below need. Usage: markers FILE COUNT
markers() {
  n=$(grep -c "^emfdtd disk-refused: " "$1" || true)
  [ "$n" = "$2" ] || fail "$1 has $n disk-refused lines, not $2: $(grep "disk-refused" "$1" | head -3)"
  grep "^emfdtd disk-refused: " "$1" > "$1.markers" || true
  while IFS= read -r line; do
    echo "$line" | grep -Eq '^emfdtd disk-refused: need_bytes=[0-9]+ free_bytes=[0-9]+$' ||
      fail "a malformed marker: $line"
    need=$(echo "$line" | sed 's/.*need_bytes=\([0-9]*\) .*/\1/')
    free=$(echo "$line" | sed 's/.*free_bytes=\([0-9]*\)$/\1/')
    "$PY" -I -c "import sys; sys.exit(0 if int(sys.argv[1]) < int(sys.argv[2]) else 1)" "$free" "$need" ||
      fail "a marker whose free space is not below its need: $line"
  done < "$1.markers"
}

# 1. A margin no disk has (1e9 MB = 1 PB, the setting's top): the run is refused before the solver is built with
#    exit 73 (sysexits EX_CANTCREAT: a farm can hold the job instead of failing it), one marker line on stderr for
#    the one volume, then the refusal naming both figures and the folder; it leaves no run folder.
mkdir -p "$T/full"
write_board "$T/full"
set +e
"$BIN" "$T/full/snap.json" $FLAGS --set disk_free_margin_mb=1e9 > "$T/full.stdout" 2> "$T/full.err"
code=$?
set -e
cat "$T/full.stdout" "$T/full.err" > "$T/full.out"
[ "$code" = 73 ] || fail "a run that cannot fit exited $code, not 73: $(tail -3 "$T/full.out")"
markers "$T/full.err" 1
grep -q "disk-refused" "$T/full.stdout" && fail "a disk-refused line went to stdout"
grep -q "^emfdtd: not enough free disk space: " "$T/full.err" || fail "the refusal is not on stderr: $(tail -3 "$T/full.err")"
# the refusal still comes last: the marker lines go before it, so a reader of the last lines sees what it saw before
tail -1 "$T/full.err" | grep -q "^emfdtd: not enough free disk space: " || fail "the refusal is not the last line"
grep -q "not enough free disk space" "$T/full.out" || fail "the refusal does not say why: $(tail -3 "$T/full.out")"
grep -q "disk_space_check=off" "$T/full.out" || fail "the refusal does not name the override: $(tail -3 "$T/full.out")"
grep -q "em-fdtd.results" "$T/full.out" || fail "the refusal does not name the folder: $(tail -3 "$T/full.out")"
grep -q "^backend:" "$T/full.out" && fail "the refused run built a solver: $(grep '^backend:' "$T/full.out")"
ls -d "$T"/full/em-fdtd/results/run-* >/dev/null 2>&1 && fail "the refused run made a results folder"

# 1b. The same with a checkpoint folder: the refusal and the disk: line never say "checkpoint" (any case). The farm
#     worker reads a resumed job that fails with that word in its last lines as a refused checkpoint, and the
#     scheduler then discards the checkpoint and starts the job at step 0 (the 2026-12-29 review of this change).
mkdir -p "$T/words/ck"
write_board "$T/words"
set +e
"$BIN" "$T/words/snap.json" $FLAGS --set disk_free_margin_mb=1e9 --checkpoint-dir "$T/words/ck" \
  > "$T/words.stdout" 2> "$T/words.err"
code=$?
set -e
cat "$T/words.stdout" "$T/words.err" > "$T/words.out"
[ "$code" = 73 ] || fail "a checkpointed run that cannot fit exited $code, not 73: $(tail -3 "$T/words.out")"
markers "$T/words.err" 1 # the checkpoint folder is on the results folder's volume: one volume, one line
grep -E "^disk:|not enough free disk space" "$T/words.out" > "$T/words.lines" || fail "no disk lines: $(tail -3 "$T/words.out")"
grep -qi "checkpoint" "$T/words.lines" && fail "a disk line says checkpoint: $(grep -i checkpoint "$T/words.lines" | head -1)"
grep -q "saved run state" "$T/words.lines" || fail "the disk lines do not count the saved run state: $(head -2 "$T/words.lines")"

# 1d. --json: stdout is still one document, the error, whose text is the refusal; the marker line goes to stderr
#     only; the status is the same 73.
set +e
"$BIN" "$T/full/snap.json" $FLAGS --set disk_free_margin_mb=1e9 --json > "$T/fulljs.out" 2> "$T/fulljs.err"
code=$?
set -e
[ "$code" = 73 ] || fail "a --json run that cannot fit exited $code, not 73: $(tail -3 "$T/fulljs.err")"
markers "$T/fulljs.err" 1
"$PY" -I - "$T/fulljs.out" "$T/full.err" <<'EOF' || fail "the --json refusal document is wrong: $(head -c 300 "$T/fulljs.out")"
import json, sys
text = open(sys.argv[1]).read()
d = json.loads(text)  # exactly one document: json.loads refuses anything after it
assert d["schema"] == 1 and d["error"].startswith("not enough free disk space: "), d
assert "disk-refused" not in text, text
# the text run's refusal, up to the free figure (which moves with every other program on the disk)
last = open(sys.argv[2]).read().splitlines()[-1]
assert last.startswith("emfdtd: not enough free disk space: "), last
assert d["error"].split(" has ")[0] == last[len("emfdtd: "):].split(" has ")[0], (last, d)
EOF

# 1e. A --sweep is refused once, for the whole sweep, before its first point (the check comes before the sweep
#     starts, so the per-point catch in app::runSweep never sees it): exit 73, one marker, no sweep folder.
mkdir -p "$T/sweep"
write_board "$T/sweep"
set +e
"$BIN" "$T/sweep/snap.json" $FLAGS --set disk_free_margin_mb=1e9 --sweep max_steps=700,800 \
  > "$T/sweep.stdout" 2> "$T/sweep.err"
code=$?
set -e
[ "$code" = 73 ] || fail "a sweep that cannot fit exited $code, not 73: $(tail -3 "$T/sweep.err")"
markers "$T/sweep.err" 1
grep -q "^sweep 1/" "$T/sweep.stdout" && fail "the refused sweep started a point: $(grep '^sweep' "$T/sweep.stdout")"
ls -d "$T"/sweep/em-fdtd/results/sweep-* >/dev/null 2>&1 && fail "the refused sweep made a sweep folder"

# 1c. --prune-runs keeps going past a run whose run.json cannot be rewritten (a folder of that name is in the way),
#     names it, prunes the others and exits 1 at the end (it stopped at the first such run, mid-way).
mkdir -p "$T/prune"
write_board "$T/prune"
R="$T/prune/em-fdtd/results"
for run in run-20260101-000001 run-20260102-000001; do
  mkdir -p "$R/$run/fields"
  echo x > "$R/$run/fields/slice_e.f16"
  echo '{"schema":1,"fields":true}' > "$R/$run/run.json"
done
rm "$R/run-20260102-000001/run.json"
mkdir "$R/run-20260102-000001/run.json" # the newest, pruned first
set +e
"$BIN" "$T/prune/snap.json" --prune-runs 0 > "$T/prune.out" 2>&1
code=$?
set -e
[ "$code" = 1 ] || fail "--prune-runs with a run it cannot mark exited $code, not 1: $(tail -3 "$T/prune.out")"
grep -q "run-20260102-000001" "$T/prune.out" || fail "the run that could not be marked is not named: $(tail -3 "$T/prune.out")"
[ -e "$R/run-20260101-000001/fields" ] && fail "the older run was not pruned after the failure"
grep -q '"fields": false' "$R/run-20260101-000001/run.json" || fail "the older run's run.json still says fields"

# 2. The dry run reports the free space and the need (docs/cli-json.md, "disk"), and does not refuse.
"$BIN" "$T/full/snap.json" $FLAGS --set disk_free_margin_mb=1e9 --dry-run --json > "$T/dry.json" 2> "$T/dry.err" ||
  fail "the dry run failed: $(tail -3 "$T/dry.err")"
"$PY" -I - "$T/dry.json" "$T/full.err" <<'EOF' || fail "the dry run's disk figures are wrong"
import json, re, sys
d = json.load(open(sys.argv[1]))["disk"]
assert d["check"] == "on" and d["fits"] is False, d
assert d["margin_bytes"] == 1e9 * 1e6 and d["need_bytes"] >= d["margin_bytes"], d
assert isinstance(d["free_bytes"], int) and d["free_bytes"] > 0, d
assert d["folder"].endswith("results"), d
assert d["checkpoint_state_bytes"] > 0, d
# one checkpoint file per backend (a farm places the job from this one document): integers, the CPU's equal to
# the run's own figure on this --cpu run, the GPU's its own (an upper bound: docs/cli-json.md)
by = d["checkpoint_state_bytes_by_backend"]
assert sorted(by) == ["cpu", "gpu"] and all(isinstance(v, int) and v > 0 for v in by.values()), by
assert by["cpu"] == d["checkpoint_state_bytes"] and by["gpu"] != by["cpu"], (by, d)
# the refused run's marker carries this need exactly (the same inputs give the same need, to the byte)
need = int(re.search(r"^emfdtd disk-refused: need_bytes=(\d+) ", open(sys.argv[2]).read(), re.M).group(1))
assert need == d["need_bytes"] == d["volumes"][0]["need_bytes"], (need, d)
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
