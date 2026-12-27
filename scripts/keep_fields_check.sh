#!/bin/sh
# End to end, on the CPU backend, for `emfdtd --keep-fields` (docs/ux.md, "Saved runs"): a run without the flag
# leaves exactly the files it always left; a run with it also leaves the field data and a manifest, with the
# same S11 to the byte; the saved run reopens; a run resumed from a checkpoint keeps none and says why.
# Usage: keep_fields_check.sh EMFDTD SCRATCH_DIR (ctest runs it; the scratch folder is recreated).
# PYTHON names the Python to use (default python3; ctest sets it on Windows, where python3 is a Store stub).
set -eu
BIN=$1
T=$2
rm -rf "$T"
mkdir -p "$T"
fail() { echo "keep_fields_check: $*" >&2; exit 1; }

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
for d in plain kept ck js; do mkdir -p "$T/$d"; write_board "$T/$d"; done

# 1. Without the flag: the files a headless run has always written, and nothing else.
"$BIN" "$T/plain/snap.json" $FLAGS > "$T/plain.out" 2>&1 || fail "the plain run failed: $(tail -3 "$T/plain.out")"
PLAIN=$(ls -d "$T"/plain/em-fdtd/results/run-*)
[ "$(ls "$PLAIN" | tr '\n' ' ')" = "board.json mesh.json s11.s1p settings.json summary.txt " ] ||
  fail "a run without --keep-fields wrote: $(ls "$PLAIN" | tr '\n' ' ')"
grep -q "fields" "$PLAIN/summary.txt" && fail "a run without --keep-fields mentions fields in summary.txt"

# 2. With the flag: the same S11, plus the field files and a manifest that says so.
"$BIN" "$T/kept/snap.json" $FLAGS --keep-fields > "$T/kept.out" 2>&1 || fail "the --keep-fields run failed: $(tail -3 "$T/kept.out")"
KEPT=$(ls -d "$T"/kept/em-fdtd/results/run-*)
cmp "$PLAIN/s11.s1p" "$KEPT/s11.s1p" || fail "--keep-fields changed the S11"
for f in slice_e volume_e power_eh; do [ -s "$KEPT/fields/$f.f16" ] || fail "missing fields/$f.f16"; done
grep -q '"fields": true' "$KEPT/run.json" || fail "run.json does not say fields: true"
grep -q "^fields: kept, " "$KEPT/summary.txt" || fail "summary.txt does not say the fields were kept"
grep -q "^fields: kept" "$T/kept.out" || fail "the log does not say the fields were kept"
"$BIN" --run-info "$KEPT" --json > "$T/info.json" || fail "--run-info failed on the kept run"
# the kept run reopens without solving (a window screenshot on the CPU path; exit 1 if a control is unnamed)
"$BIN" "$T/kept/snap.json" --cpu --open-run "$KEPT" --ui-screenshot "$T/open.png" --ui-a11y-dump "$T/open.txt" \
  > "$T/open.out" 2>&1 || fail "--open-run failed on the kept run: $(tail -3 "$T/open.out")"
[ -s "$T/open.png" ] || fail "--open-run wrote no screenshot"
# --ui-phase: a colour-map still at a set phase shows the instantaneous field, so two phases differ (a still
# without it shows the peak, the same at any phase), and the same phase twice gives the same image (loops)
for p in 0 45 45b; do
  "$BIN" "$T/kept/snap.json" --cpu --open-run "$KEPT" --set volume_colour_map=magma --ui-tab "3D volume" \
    --ui-phase "${p%b}" --ui-screenshot "$T/phase$p.png" > "$T/phase$p.out" 2>&1 ||
    fail "--ui-phase $p failed: $(tail -3 "$T/phase$p.out")"
done
cmp -s "$T/phase0.png" "$T/phase45.png" && fail "a magma still at --ui-phase 0 and 45 is the same image"
cmp -s "$T/phase45.png" "$T/phase45b.png" || fail "two magma stills at --ui-phase 45 differ"

# 3. The dry run says how big the field data would be, and the run's JSON says what happened.
"$BIN" "$T/js/snap.json" $FLAGS --dry-run --json > "$T/dry.json" 2> /dev/null || fail "the dry run failed"
"$BIN" "$T/js/snap.json" $FLAGS --keep-fields --json > "$T/run.json" 2> /dev/null || fail "the JSON run failed"
"${PYTHON:-python3}" -I - "$T/dry.json" "$T/run.json" "$T/js/em-fdtd/results" <<'PY' || fail "the JSON documents are wrong"
import glob, json, os, sys
dry, run, results = (json.load(open(sys.argv[1])), json.load(open(sys.argv[2])), sys.argv[3])
size = dry["estimate"]["field_bytes"]
assert size > 0, dry
folder = glob.glob(os.path.join(results, "run-*", "fields"))[0]
real = sum(os.path.getsize(os.path.join(folder, f)) for f in os.listdir(folder))
assert 0.9 * real - 1e6 <= size <= 1.1 * real + 1e6, (size, real)
assert run["fields"]["kept"] is True and run["fields"]["bytes"] == real, run["fields"]
PY
"$BIN" "$T/js/snap.json" $FLAGS --json > "$T/run2.json" 2> /dev/null || fail "the second JSON run failed"
"${PYTHON:-python3}" -I -c "import json,sys; assert json.load(open(sys.argv[1]))['fields'] is None" "$T/run2.json" ||
  fail "a run without the flag reports fields"

# 4. Checkpoints and field accumulators exclude each other (the solver refuses phasor lists with a checkpoint):
# a run with --checkpoint-dir keeps no fields and says so, fresh or resumed; it must not write a wrong file.
mkdir -p "$T/ck/ck"
( sleep 1; touch "$T/ck/ck/stop" ) &
set +e
"$BIN" "$T/ck/snap.json" $FLAGS --keep-fields --checkpoint-dir "$T/ck/ck" --checkpoint-every 0.05 > "$T/pause.out" 2>&1
code=$?
set -e
wait
[ "$code" = 75 ] || fail "the paused run exited $code, not 75: $(tail -3 "$T/pause.out")"
"$BIN" "$T/ck/snap.json" $FLAGS --keep-fields --checkpoint-dir "$T/ck/ck" --resume > "$T/resume.out" 2>&1 ||
  fail "the resume failed: $(tail -3 "$T/resume.out")"
RES=$(ls -d "$T"/ck/em-fdtd/results/run-*)
[ ! -e "$RES/fields" ] || fail "a resumed run wrote field files"
grep -q '"fields": false' "$RES/run.json" || fail "the resumed run's manifest does not say fields: false"
grep -q "fields requested but not kept: the run was resumed" "$RES/summary.txt" || fail "no note in summary.txt"

# 5. The far-field modes (docs/far-field.md) on a dipole in air: each records where it says, the solve is the same
# to the byte, a recorded run answers at a frequency nobody asked for, and the summary names the solver build.
DIPOLE='--cpu --profile custom --set band_min_ghz=3.5 --set band_max_ghz=5.5 --set mesh_preset=coarse
  --set sweep_points=201 --set volume_resolution=16 --set animation_frequencies=3 --set refine_copper_edges_mm=0'
for m in list:4.2 even resonance record:4.5; do
  d="$T/ff_${m%%:*}"
  mkdir -p "$d"
  cat > "$d/snap.json" <<'J'
{"format":"kicad-em-fdtd.snapshot","version":1,"board":{"name":"dipole"},
 "outline":[[0,0],[0.04,0],[0.04,0.01],[0,0.01]],
 "stackup":[{"name":"F.Cu","kind":"copper"},
            {"name":"core","kind":"dielectric","thickness":0.0008,"epsilon_r":1.0,"loss_tangent":0.0}],
 "copper":[{"layer":"F.Cu","owner":"","net":"A","polygon":[[0.005,0.0035],[0.019,0.0035],[0.019,0.0065],[0.005,0.0065]]},
           {"layer":"F.Cu","owner":"","net":"B","polygon":[[0.021,0.0035],[0.035,0.0035],[0.035,0.0065],[0.021,0.0065]]}],
 "vias":[],"components":[],
 "ports":[{"name":"P1","layer":"F.Cu","a":[0.019,0.005],"b":[0.021,0.005],"width":0.003,"impedance":50}]}
J
  # shellcheck disable=SC2086
  "$BIN" "$d/snap.json" $DIPOLE --keep-fields --far-field "$m" > "$d/log" 2>&1 || fail "far field $m: $(tail -3 "$d/log")"
  cmp "$T"/ff_list/em-fdtd/results/run-*/s11.s1p "$d"/em-fdtd/results/run-*/s11.s1p || fail "far field $m changed the S11"
  grep -q "^solver build: rev=" "$d"/em-fdtd/results/run-*/summary.txt || fail "summary.txt does not name the solver build"
done
# progress never goes back, across both solves of resonance (the farm shows it as one bar)
sed -n 's/^progress: .* about \([0-9]*\)%.*/\1/p' "$T/ff_resonance/log" | sort -n -c 2>/dev/null || fail "progress went back"
[ "$(grep -c '^far field at ' "$T/ff_even/log")" = 5 ] || fail "even did not give 5 far fields"
[ "$(grep -c '^far field at ' "$T/ff_resonance/log")" = 1 ] || fail "resonance did not give the one dip"
grep '^far field at 4.2 GHz' "$T/ff_list/log" > "$T/want.txt" || fail "list did not give 4.2 GHz"
"$BIN" --far-field-at "$T"/ff_record/em-fdtd/results/run-* 4.2 > "$T/got.txt" || fail "--far-field-at failed"
# Compared without carriage returns: on Windows the solver's stdout ends lines in CRLF while the line grep took
# from the log may not (seen on the PC 2026-12-12: the same text, 126 against 127 bytes); the numbers must match.
tr -d '\r' < "$T/want.txt" > "$T/want.lf"; tr -d '\r' < "$T/got.txt" > "$T/got.lf"
cmp "$T/want.lf" "$T/got.lf" || fail "the recorded far field differs: $(cat "$T/want.lf" "$T/got.lf")"
"$BIN" "$T/ff_list/snap.json" $DIPOLE --dry-run --far-field list:9 > "$T/ff9.out" 2>&1 && fail "9 GHz was not refused"
grep -q "outside the band the source covers" "$T/ff9.out" || fail "the refusal does not give the reason"
"$BIN" "$T/ff_list/snap.json" $DIPOLE --far-field even > "$T/ffk.out" 2>&1 && fail "--far-field without --keep-fields ran"
grep -q "needs --keep-fields" "$T/ffk.out" || fail "the refusal does not name --keep-fields"

# a recording's size limit is nothing to a run that records nothing: the same S11 to the byte, and complete
mkdir -p "$T/ff_small"; cp "$T/ff_list/snap.json" "$T/ff_small/snap.json"
"$BIN" "$T/ff_small/snap.json" $DIPOLE --set far_field_max_mb=1 --keep-fields --far-field list:4.2 > "$T/ff_small/log" 2>&1 || fail "a limit on recordings failed a run that records nothing: $(tail -3 "$T/ff_small/log")"
cmp "$T"/ff_list/em-fdtd/results/run-*/s11.s1p "$T"/ff_small/em-fdtd/results/run-*/s11.s1p || fail "far_field_max_mb changed the S11 of a run that records nothing"
grep -q "^ended: complete" "$T"/ff_small/em-fdtd/results/run-*/summary.txt || fail "the summary does not say that the run is complete"
"$BIN" --run-info "$T"/ff_small/em-fdtd/results/run-* --json > "$T/info.json"
grep -q '"complete": true' "$T/info.json" || fail "--run-info does not say that the run is complete"
# and a run that records is refused if it cannot fit, by the dry run too; one that outgrows its limit says which
"$BIN" "$T/ff_small/snap.json" $DIPOLE --set far_field_max_mb=1 --keep-fields --far-field record:4.5 > "$T/ffr.out" 2>&1 && fail "a recording that cannot fit ran"
grep -q "far_field_max_mb" "$T/ffr.out" || fail "the refusal does not name far_field_max_mb"
"$BIN" "$T/ff_small/snap.json" $DIPOLE --set far_field_max_mb=1 --keep-fields --far-field record:4.5 --dry-run > "$T/ffd.out" 2>&1 && fail "the dry run does not refuse a recording that cannot fit"
mkdir -p "$T/short"; cp "$T/ff_list/snap.json" "$T/short/snap.json"
"$BIN" "$T/short/snap.json" $DIPOLE --set max_steps=320 --json > "$T/short.json" 2> "$T/short.err" || fail "a short run failed"
grep -q '"complete": false' "$T/short.json" || fail "--json calls a run complete that the step limit ended"
"$BIN" --run-info "$T"/short/em-fdtd/results/run-* --json | grep -q '"complete": false' || fail "--run-info calls a cut-short run complete"

# 6. Refusals: the window and sweeps have their own rules.
set +e
"$BIN" "$T/plain/snap.json" $FLAGS --keep-fields --sweep sweep_points=11,21 > "$T/sweep.out" 2>&1
[ $? = 2 ] || { set -e; fail "--keep-fields with --sweep was not exit 2"; }
set -e
grep -q "a sweep does not keep fields" "$T/sweep.out" || fail "the refusal of --sweep says nothing"
"$BIN" --far-field-at "$T"/ff_record/em-fdtd/results/run-* 9 > "$T/ffat.out" 2>&1 && fail "--far-field-at 9 GHz ran"
grep -q "outside the sweep the run reported" "$T/ffat.out" || fail "--far-field-at refuses without a reason"
echo "keep_fields_check: ok (plain run unchanged, same S11 with fields, resumed run keeps none)"
