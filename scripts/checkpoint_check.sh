#!/bin/sh
# End to end, on the CPU backend: a run that is paused by DIR/stop, then resumed, writes exactly the S11 an
# uninterrupted run writes; and the refusals say why; and (scripts/checkpoint_kill_check.sh, at the end) a resume
# SIGKILLed twice still leaves a checkpoint the next resume finishes from. Usage: checkpoint_check.sh EMFDTD SCRATCH_DIR
# (ctest runs it; the scratch folder is recreated, and must be .../test-tmp/checkpoint... as ctest passes it, since
# the last block deletes its kill/ subfolder only under such a path). The board is the small two-pad load of the
# unit tests.
# PYTHON names the Python to use (default python3; ctest sets it on Windows, where python3 is a Store stub).
set -eu
BIN=$1
T=$2
rm -rf "$T"
mkdir -p "$T"
fail() { echo "checkpoint_check: $*" >&2; exit 1; }

# The board: two pads, a 50 ohm port and a 100 ohm load (the same JSON as tests/checkpoint_model.hpp).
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

mkdir -p "$T/ref" "$T/pr"
write_board "$T/ref"
write_board "$T/pr"
"$BIN" "$T/ref/snap.json" $FLAGS > "$T/ref.out" 2>&1 || fail "the reference run failed: $(tail -3 "$T/ref.out")"
REF=$(ls -d "$T"/ref/em-fdtd/results/run-*)/s11.s1p

# A run asked to pause by the stop file (created while it runs) writes a checkpoint and exits 75.
( sleep 1; touch "$T/pr/ck/stop" ) &
mkdir -p "$T/pr/ck"
set +e
"$BIN" "$T/pr/snap.json" $FLAGS --checkpoint-dir "$T/pr/ck" --checkpoint-every 0.05 > "$T/pause.out" 2>&1
code=$?
set -e
wait
[ "$code" = 75 ] || fail "the paused run exited $code, not 75: $(tail -3 "$T/pause.out")"
grep -q "^paused: checkpoint at step " "$T/pause.out" || fail "no 'paused:' line: $(tail -3 "$T/pause.out")"
[ -f "$T/pr/ck/ckpt.a" ] || [ -f "$T/pr/ck/ckpt.b" ] || fail "no checkpoint file was written"
STEP=$(sed -n 's/^paused: checkpoint at step \([0-9]*\).*/\1/p' "$T/pause.out")
[ "$STEP" -gt 0 ] && [ "$STEP" -lt 800 ] || fail "paused at step $STEP, expected between 1 and 799"

# Resuming finishes the run in the same results folder and gives the reference S11 exactly.
"$BIN" "$T/pr/snap.json" $FLAGS --checkpoint-dir "$T/pr/ck" --resume > "$T/resume.out" 2>&1 || fail "the resume failed: $(tail -3 "$T/resume.out")"
grep -q "^resuming from the checkpoint at step $STEP" "$T/resume.out" || fail "no 'resuming' line"
GOT=$(ls -d "$T"/pr/em-fdtd/results/run-*)/s11.s1p
[ "$(ls -d "$T"/pr/em-fdtd/results/run-* | wc -l | tr -d " ")" = 1 ] || fail "the resume made a second results folder"
cmp "$REF" "$GOT" || fail "the resumed S11 differs from the uninterrupted run's"
grep -q "^resumed at step $STEP" "$(dirname "$GOT")/summary.txt" || fail "summary.txt does not say it was resumed"

# Refusals, each with the reason.
set +e
"$BIN" "$T/pr/snap.json" $FLAGS --set max_steps=801 --checkpoint-dir "$T/pr/ck" --resume > "$T/other.out" 2>&1
[ $? = 65 ] && grep -q "^emfdtd: checkpoint refused: .*other inputs" "$T/other.out" || { set -e; fail "a changed setting was not refused: $(tail -2 "$T/other.out")"; }
"$BIN" "$T/pr/snap.json" $FLAGS --resume > "$T/nodir.out" 2>&1
[ $? = 2 ] || { set -e; fail "--resume without --checkpoint-dir was not exit 2"; }
"$BIN" "$T/pr/snap.json" $FLAGS --view --checkpoint-dir "$T/pr/ck" > "$T/view.out" 2>&1
[ $? = 2 ] || { set -e; fail "--checkpoint-dir with --view was not exit 2"; }
"$BIN" "$T/pr/snap.json" $FLAGS --checkpoint-dir "$T/empty" --resume > "$T/none.out" 2>&1
[ $? = 65 ] && grep -q "^emfdtd: checkpoint refused: no checkpoint can be resumed" "$T/none.out" || { set -e; fail "resuming from an empty folder was not refused"; }
set -e

# JSON mode: a paused run is one document with "paused": true and the exit status 75 ...
mkdir -p "$T/js/ck"
write_board "$T/js"
( sleep 1; touch "$T/js/ck/stop" ) &
set +e
"$BIN" "$T/js/snap.json" $FLAGS --json --checkpoint-dir "$T/js/ck" --checkpoint-every 0.05 > "$T/js.out" 2> "$T/js.err"
code=$?
set -e
wait
[ "$code" = 75 ] || fail "the paused JSON run exited $code, not 75"
"${PYTHON:-python3}" -c "
import json
d=json.load(open('$T/js.out'))
assert d['paused'] is True and d['exit_status']==75 and d['checkpoint_step']>0 and d['schema']==1, d
" || fail "the paused JSON document is wrong: $(head -c 300 "$T/js.out")"
# ... and the resumed run's document says where it resumed.
set +e
"$BIN" "$T/js/snap.json" $FLAGS --json --checkpoint-dir "$T/js/ck" --resume > "$T/js2.out" 2> "$T/js2.err"
code=$?
set -e
[ "$code" = 0 ] || fail "the resumed JSON run exited $code"
"${PYTHON:-python3}" -c "
import json
d=json.load(open('$T/js2.out'))
assert d['mode']=='run' and d['resumed_from_step']>0 and d['exit_status']==0, d
" || fail "the resumed JSON run document is wrong"

# A stop file left by an earlier run does not pause a fresh run: it is cleared.
touch "$T/js/ck/stop"
"$BIN" "$T/js/snap.json" $FLAGS --checkpoint-dir "$T/js/ck" > "$T/fresh.out" 2>&1 || fail "a fresh run with an old stop file did not finish: $(tail -2 "$T/fresh.out")"

# A wideband dielectric run (the same board with a lossy core, so the model has poles and the checkpoint carries
# their state) pauses and resumes to the uninterrupted run's S11 too.
mkdir -p "$T/wref" "$T/wpr/ck"
for d in wref wpr; do
  write_board "$T/$d"
  sed 's/"loss_tangent":0.0/"loss_tangent":0.02/' "$T/$d/snap.json" > "$T/$d/lossy.json"
  mv "$T/$d/lossy.json" "$T/$d/snap.json"
done
WFLAGS="$FLAGS --set dielectric_model=wideband"
"$BIN" "$T/wref/snap.json" $WFLAGS > "$T/wref.out" 2>&1 || fail "the wideband reference run failed: $(tail -3 "$T/wref.out")"
grep -q "^note: dielectric model wideband: .*Debye pole" "$T/wref.out" || fail "the wideband run has no poles: $(grep 'dielectric model' "$T/wref.out")"
WREF=$(ls -d "$T"/wref/em-fdtd/results/run-*)/s11.s1p
( sleep 1; touch "$T/wpr/ck/stop" ) &
set +e
"$BIN" "$T/wpr/snap.json" $WFLAGS --checkpoint-dir "$T/wpr/ck" --checkpoint-every 0.05 > "$T/wpause.out" 2>&1
code=$?
set -e
wait
[ "$code" = 75 ] || fail "the paused wideband run exited $code, not 75: $(tail -3 "$T/wpause.out")"
"$BIN" "$T/wpr/snap.json" $WFLAGS --checkpoint-dir "$T/wpr/ck" --resume > "$T/wresume.out" 2>&1 || fail "the wideband resume failed: $(tail -3 "$T/wresume.out")"
WGOT=$(ls -d "$T"/wpr/em-fdtd/results/run-*)/s11.s1p
cmp "$WREF" "$WGOT" || fail "the resumed wideband S11 differs from the uninterrupted run's"

# Results are whole or absent (the 2026-12-28 audit, 3.5): a resumed run whose settings.json cannot be written
# (a folder of that name is in the way) fails, and leaves no s11.s1p (the farm worker counts one as success) and
# no temporary file.
mkdir -p "$T/blk/ck"
write_board "$T/blk"
( sleep 1; touch "$T/blk/ck/stop" ) &
set +e
"$BIN" "$T/blk/snap.json" $FLAGS --checkpoint-dir "$T/blk/ck" --checkpoint-every 0.05 > "$T/blk.out" 2>&1
code=$?
set -e
wait
[ "$code" = 75 ] || fail "the run to block exited $code, not 75: $(tail -3 "$T/blk.out")"
BLK=$(ls -d "$T"/blk/em-fdtd/results/run-*)
mkdir "$BLK/settings.json"
set +e
"$BIN" "$T/blk/snap.json" $FLAGS --checkpoint-dir "$T/blk/ck" --resume > "$T/blk2.out" 2>&1
code=$?
set -e
[ "$code" = 1 ] || fail "a run whose settings.json could not be written exited $code, not 1: $(tail -3 "$T/blk2.out")"
grep -q "settings.json" "$T/blk2.out" || fail "the failure does not name the file: $(tail -3 "$T/blk2.out")"
[ -e "$BLK/s11.s1p" ] && fail "a run that could not write its results left an s11.s1p"
[ -z "$(ls "$BLK" | grep '\.tmp')" ] || fail "temporary files were left: $(ls "$BLK")"

# A resume refused for disk space keeps its checkpoint, and its last three lines never say "checkpoint": a farm
# worker from before 2026-12-29 read a failed resume with that word there as a refused checkpoint and restarted the
# job at step 0; since then it reads exit 65 with "emfdtd: checkpoint refused:" only (worker.py, resume_refusal).
# The refusal is exit 73 with the solver's marker line on stderr (docs/checkpoint.md), the outcome a farm acts on.
mkdir -p "$T/dk/ck"
write_board "$T/dk"
( sleep 1; touch "$T/dk/ck/stop" ) &
set +e
"$BIN" "$T/dk/snap.json" $FLAGS --checkpoint-dir "$T/dk/ck" --checkpoint-every 0.05 > "$T/dk.out" 2>&1
code=$?
set -e
wait
[ "$code" = 75 ] || fail "the run to refuse on resume exited $code, not 75: $(tail -3 "$T/dk.out")"
set +e
"$BIN" "$T/dk/snap.json" $FLAGS --checkpoint-dir "$T/dk/ck" --resume --set disk_free_margin_mb=1e9 > "$T/dk2.out" 2> "$T/dk2.err"
code=$?
set -e
cat "$T/dk2.err" >> "$T/dk2.out"
[ "$code" = 73 ] || fail "a resume with no disk room exited $code, not 73: $(tail -3 "$T/dk2.out")"
grep -Eq '^emfdtd disk-refused: need_bytes=[0-9]+ free_bytes=[0-9]+$' "$T/dk2.err" ||
  fail "the refused resume wrote no disk-refused marker on stderr: $(tail -3 "$T/dk2.err")"
grep -q "not enough free disk space" "$T/dk2.out" || fail "the resume was not refused for disk space: $(tail -3 "$T/dk2.out")"
# the message's own words, not the folder names in it: ctest's scratch folder is test-tmp/checkpoint_e2e (each
# word holding a / or \ is a path and is dropped; the worker side of a path with the word is the farm's to fix)
tail -3 "$T/dk2.out" | awk '{ for (i = 1; i <= NF; i++) if ($i ~ /[\/\\]/) $i = ""; print }' | grep -q checkpoint &&
  fail "the refused resume's last lines say checkpoint: $(tail -3 "$T/dk2.out")"
[ -e "$T/dk/ck/ckpt.a" ] || [ -e "$T/dk/ck/ckpt.b" ] || fail "the refused resume removed the checkpoint"

# Free space (the 2026-12-28 audit, 3.2): with a margin no disk has and the check turned off, the run goes on;
# every periodic checkpoint that would not fit is skipped with a line instead of failing the run, and the S11
# is the uninterrupted run's.
mkdir -p "$T/sk/ck"
write_board "$T/sk"
"$BIN" "$T/sk/snap.json" $FLAGS --set disk_free_margin_mb=1e9 --set disk_space_check=off \
  --checkpoint-dir "$T/sk/ck" --checkpoint-every 0.01 > "$T/sk.out" 2>&1 ||
  fail "the run with the disk check off failed: $(tail -3 "$T/sk.out")"
grep -q "^saved run state: skipped at step " "$T/sk.out" || fail "no checkpoint was skipped: $(grep -i "checkpoint\\|saved run" "$T/sk.out" | head -3)"
grep -q "^checkpoint: step .* written" "$T/sk.out" && fail "a checkpoint that could not fit was written"
[ -e "$T/sk/ck/ckpt.a" ] || [ -e "$T/sk/ck/ckpt.b" ] && fail "a checkpoint file was written"
cmp "$REF" "$(ls -d "$T"/sk/em-fdtd/results/run-*)/s11.s1p" || fail "skipping checkpoints changed the S11"

# Requirement (f) (out/resource-audit-20261228/pr-c/DISK-GATING-DESIGN.md): a resume SIGKILLed right after it read
# its checkpoint, and another inside a checkpoint write, leave one the next resume finishes from, with the
# uninterrupted run's S11. Its own script, which the gpu ctest checkpoint_kill_gpu runs on the Vulkan backend;
# SKIPPED on Windows (it says so).
set +e
sh "$(dirname "$0")/checkpoint_kill_check.sh" "$BIN" "$T/kill" cpu
code=$?
set -e
# 77: skipped (Windows, said above); the rest of this check still counts
[ "$code" = 0 ] || [ "$code" = 77 ] || fail "requirement (f) failed (above)"
echo "checkpoint_check: ok (paused at step $STEP, resumed, identical S11; the wideband dielectric case too;"
echo "  a result that cannot be written leaves no s11.s1p; a resume with no disk room keeps its checkpoint (exit"
echo "  73); a checkpoint that does not fit is skipped; two killed resumes, then the same S11)"
