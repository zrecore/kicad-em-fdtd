#!/bin/sh
# End to end, on the CPU backend, for the setting port_record (src/app/port_record.hpp), which must be output
# only. With it on, a run also writes port_record.f64 and nothing it computes changes: s11.s1p, mesh.json,
# board.json and every field file (ntff_time.f16 after its header, whose padding bytes are not set) are
# byte-identical to the same run with it off, the step count is the same, settings.json differs only by the
# setting and summary.txt only by the setting's lines. With it off the folder holds exactly the files it held
# before the setting existed. S11 recomputed from the record by an independent reader (scripts/port_record.py
# check) matches s11.s1p; a run paused at a checkpoint and resumed writes the same record, byte for byte, as
# one left alone; the JSON document says what was written.
# Usage: port_record_check.sh EMFDTD SCRATCH_DIR (ctest runs it; the scratch folder is recreated).
# PYTHON names the Python to use (default python3; ctest sets it on Windows, where python3 is a Store stub).
set -eu
BIN=$1
T=$2
ROOT=$(cd "$(dirname "$0")/.." && pwd)
PY=${PYTHON:-python3}
rm -rf "$T"
mkdir -p "$T"
fail() { echo "port_record_check: $*" >&2; exit 1; }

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
# the field files carry the port histories too (ntff_time.f16 ends with them), as in scripts/bit_identical.sh
FIELDS="--keep-fields --far-field record"
for d in off on ck; do mkdir -p "$T/$d"; write_board "$T/$d"; done

# 1. The same run with the setting off and on.
"$BIN" "$T/off/snap.json" $FLAGS $FIELDS --json > "$T/off.json" 2> "$T/off.err" || fail "the run with it off failed: $(tail -3 "$T/off.err")"
"$BIN" "$T/on/snap.json" $FLAGS $FIELDS --set port_record=on --json > "$T/on.json" 2> "$T/on.err" || fail "the run with it on failed: $(tail -3 "$T/on.err")"
OFF=$(ls -d "$T"/off/em-fdtd/results/run-*)
ON=$(ls -d "$T"/on/em-fdtd/results/run-*)

# 2. Off: the files a --keep-fields run has always written, and no record. On: the same plus the record.
[ "$(ls "$OFF" | tr '\n' ' ')" = "board.json fields mesh.json run.json s11.s1p settings.json summary.txt " ] ||
  fail "the run with it off wrote: $(ls "$OFF" | tr '\n' ' ')"
[ "$(ls "$ON" | tr '\n' ' ')" = "board.json fields mesh.json port_record.f64 run.json s11.s1p settings.json summary.txt " ] ||
  fail "the run with it on wrote: $(ls "$ON" | tr '\n' ' ')"
grep -q "port record" "$OFF/summary.txt" && fail "the run with it off mentions a port record in summary.txt"

# 3. What the run computed is byte-identical.
SAME_AFTER_HEADER='
import struct, sys
a, b = (open(p, "rb").read() for p in sys.argv[1:3])
end = 16 + struct.unpack_from("<Q", a, 8)[0]
sys.exit(0 if len(a) == len(b) and a[end:] == b[end:] else 1)'
files="s11.s1p mesh.json board.json"
for f in "$OFF"/fields/*; do files="$files fields/$(basename "$f")"; done
[ -f "$OFF/fields/ntff_time.f16" ] || fail "the run wrote no ntff_time.f16: the port histories in the field files are not compared"
for f in $files; do
  [ -f "$ON/$f" ] || fail "the run with it on has no $f"
  if [ "$(basename "$f")" = ntff_time.f16 ]; then
    "$PY" -I -c "$SAME_AFTER_HEADER" "$OFF/$f" "$ON/$f" || fail "$f differs (after its header) with the setting on"
  else
    cmp -s "$OFF/$f" "$ON/$f" || fail "$f differs with the setting on"
  fi
done
[ "$(grep '^steps:' "$OFF/summary.txt")" = "$(grep '^steps:' "$ON/summary.txt")" ] || fail "the step count differs"
# summary.txt: the same apart from the setting's own lines and the host memory peak (it varies run to run);
# carriage returns stripped first, so the anchored patterns also hold for the CRLF a Windows solver writes
# (docs/lessons.md 46)
tr -d '\r' < "$OFF/summary.txt" | grep -v -e '^host memory:' > "$T/sum_off.txt"
tr -d '\r' < "$ON/summary.txt" | grep -v -e '^host memory:' -e '^changed from default: port_record$' -e '^port record: ' > "$T/sum_on.txt"
cmp -s "$T/sum_off.txt" "$T/sum_on.txt" || fail "summary.txt differs beyond the setting's lines: $(diff "$T/sum_off.txt" "$T/sum_on.txt" | head -5)"
tr -d '\r' < "$ON/summary.txt" | grep -q "^changed from default: port_record$" || fail "summary.txt does not list the setting as changed"
grep -q "^port record: port_record.f64, [0-9]* bytes (800 steps" "$ON/summary.txt" || fail "summary.txt has no port record line"
grep -q "^port record: port_record.f64" "$T/on.err" || fail "the log does not print the port record line"
"$PY" -I - "$OFF/settings.json" "$ON/settings.json" <<'PY' || fail "settings.json differs beyond the setting"
import json, sys
off, on = (json.load(open(p)) for p in sys.argv[1:3])
assert on["values"].pop("port_record") == "on", on
assert off == on, (off, on)
PY

# 4. The record is the series S11 came from (an independent reader), and the JSON documents say what happened.
"$PY" -I "$ROOT/scripts/port_record.py" check "$ON" > "$T/check.out" 2>&1 || fail "S11 from the record differs: $(cat "$T/check.out")"
"$PY" -I "$ROOT/scripts/port_record.py" info "$ON" > "$T/info.out" 2>&1 || fail "port_record.py info failed: $(cat "$T/info.out")"
grep -q "800 steps" "$T/info.out" || fail "port_record.py info does not say 800 steps: $(cat "$T/info.out")"
"$PY" -I - "$T/off.json" "$T/on.json" "$ON/port_record.f64" <<'PY' || fail "the JSON documents are wrong"
import json, os, sys
off, on, rec = json.load(open(sys.argv[1])), json.load(open(sys.argv[2])), sys.argv[3]
assert off["port_record"] is None, off["port_record"]
p = on["port_record"]
assert p["written"] is True and p["file"] == "port_record.f64" and p["note"] == "", p
assert p["bytes"] == os.path.getsize(rec), (p, os.path.getsize(rec))
PY

# 5. Paused at a checkpoint and resumed: the record holds the whole run, the same bytes as the run left alone.
mkdir -p "$T/ck/ck"
( sleep 1; touch "$T/ck/ck/stop" ) &
set +e
"$BIN" "$T/ck/snap.json" $FLAGS --set port_record=on --checkpoint-dir "$T/ck/ck" --checkpoint-every 0.05 > "$T/pause.out" 2>&1
code=$?
set -e
wait
[ "$code" = 75 ] || fail "the paused run exited $code, not 75: $(tail -3 "$T/pause.out")"
CK=$(ls -d "$T"/ck/em-fdtd/results/run-*)
[ -f "$CK/port_record.f64" ] && fail "a paused run wrote a port record"
"$BIN" "$T/ck/snap.json" $FLAGS --set port_record=on --checkpoint-dir "$T/ck/ck" --resume > "$T/resume.out" 2>&1 ||
  fail "the resume failed: $(tail -3 "$T/resume.out")"
grep -q "^resuming from the checkpoint at step " "$T/resume.out" || fail "the second run did not resume"
cmp -s "$ON/port_record.f64" "$CK/port_record.f64" || fail "the resumed run's record differs from the run left alone"
echo "port_record_check: ok"
