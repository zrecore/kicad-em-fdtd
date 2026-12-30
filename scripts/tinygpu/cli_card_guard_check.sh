#!/bin/sh
# End-to-end check of the card guard's stop through emfdtd itself (docs/tinygpu.md, "Card guard"): a stand-in for
# the helper's Python lists one synthetic card and starts the real helper on its reference device, whose fake page
# (the test hook EMFDTD_TINYGPU_TEST_SENSORS, with EMFDTD_TINYGPU_TESTING=1) reads 90 degC at its fifth sample. The
# run must stop at a quiet point and exit 77 with the integer marker line, leave a checkpoint and the run folder's
# card_sensors.jsonl, say the same in its --json document, refuse a card with no sensor source with exit 77 before
# any run, and resume from the checkpoint once the readings are normal. No card, no GPU. Usage:
#   scripts/tinygpu/cli_card_guard_check.sh PATH/TO/emfdtd SCRATCH_DIR
set -eu
EMFDTD=${1:?path to emfdtd}
SCRATCH=${2:?scratch folder}
HERE=$(cd "$(dirname "$0")" && pwd)
BOARD="$HERE/../../tests/data/bit_identical/patch_2g45.json"
PY=$(command -v python3)
rm -rf "$SCRATCH"
mkdir -p "$SCRATCH/cache" "$SCRATCH/project" "$SCRATCH/ckpt" "$SCRATCH/ckpt2"
# The stand-in "python": --probe lists one set-up card (a synthetic uuid); --serve runs the real helper with
# --backend reference instead of tinygpu and without --card (the reference device has no card record).
cat > "$SCRATCH/python" <<EOF
#!/bin/sh
case " \$* " in
*" --probe "*)
  echo '[{"uuid":"746710de2c05cccc","vendor":"10de","device":"2c05","name":"NVIDIA GB203 (TinyGPU)","arch":"sm_120","vram_bytes":17179869184,"root_name":"Slot-0","enclosure_name":"Box C","note":"","needs_setup":false}]' ;;
*" --serve "*)
  n=\$#; i=0; skip=0; prev=""
  while [ \$i -lt \$n ]; do
    a=\$1; shift; i=\$((i + 1))
    if [ \$skip = 1 ]; then skip=0; continue; fi
    if [ "\$a" = --card ]; then skip=1; continue; fi
    if [ "\$a" = tinygpu ] && [ "\$prev" = --backend ]; then a=reference; fi
    prev=\$a
    set -- "\$@" "\$a"
  done
  exec "$PY" "\$@" ;;
*) exit 2 ;;
esac
EOF
chmod +x "$SCRATCH/python"
export EMFDTD_TINYGPU_PYTHON="$SCRATCH/python" EMFDTD_TINYGPU_CACHE="$SCRATCH/cache" EMFDTD_TINYGPU_TESTING=1
fail() { echo "cli_card_guard_check: $*" >&2; exit 1; }
normal='{"power_w": 100.0, "temperature_c": 50.0, "pstate": "P0", "clocks_cut": []}'
hot='{"power_w": 100.0, "temperature_c": 90.0, "pstate": "P0", "clocks_cut": []}'
hook() { # file overrides samples
  echo "{\"pci_device\": \"10de:2c05\", \"overrides\": $2, \"tick_s\": 1.0, \"samples\": [$3]}" > "$1"
}
run() { # name hook-file extra-args...: emfdtd on the board, its exit status in $SCRATCH/NAME.code
  name=$1; export EMFDTD_TINYGPU_TEST_SENSORS=$2; shift 2
  set +e
  "$EMFDTD" "$BOARD" --gpu --device 746710de2c05cccc --project-dir "$SCRATCH/project" --set mesh_preset=coarse --set max_steps=200 \
    "$@" > "$SCRATCH/$name.out" 2> "$SCRATCH/$name.err"
  echo $? > "$SCRATCH/$name.code"
  set -e
}

# 1. a STOP by R2 at 90.0 degC: exit 77, the marker, the advice, a checkpoint, the samples in the run folder
hook "$SCRATCH/hot.json" '{"card_power_page": true}' "$normal, $normal, $normal, $normal, $hot"
run stop "$SCRATCH/hot.json" --checkpoint-dir "$SCRATCH/ckpt"
[ "$(cat "$SCRATCH/stop.code")" = 77 ] || fail "the stop exited $(cat "$SCRATCH/stop.code"), not 77: $(tail -5 "$SCRATCH/stop.err")"
grep -q "^emfdtd card-guard: rule=R2 watts_x10=1000 degc_x10=900$" "$SCRATCH/stop.err" ||
  fail "no marker line: $(cat "$SCRATCH/stop.err")"
grep -q "switch the enclosure OFF and check the power plug" "$SCRATCH/stop.err" || fail "no advice in the alarm"
ls "$SCRATCH/ckpt"/ckpt* > /dev/null 2>&1 || fail "no checkpoint in $SCRATCH/ckpt: $(ls "$SCRATCH/ckpt")"
RUNDIR=$(sed -n 's/^results: //p' "$SCRATCH/stop.out")
grep -q '"degc": 90.0' "$RUNDIR/card_sensors.jsonl" || fail "no samples in $RUNDIR/card_sensors.jsonl"
[ ! -e "$RUNDIR/s11.s1p" ] || fail "a stopped run published an S11"

# 2. the same with --json: one document with exit status 77 and the rule
run stopjson "$SCRATCH/hot.json" --checkpoint-dir "$SCRATCH/ckpt2" --json
[ "$(cat "$SCRATCH/stopjson.code")" = 77 ] || fail "--json exited $(cat "$SCRATCH/stopjson.code")"
grep -q '"exit_status": 77' "$SCRATCH/stopjson.out" && grep -q '"rule": "R2"' "$SCRATCH/stopjson.out" ||
  fail "the --json document: $(cat "$SCRATCH/stopjson.out")"

# 3. a card with no sensor source: refused before it is opened, exit 77, rule R4; the text says what to set up
#    first (the farm keeps a failed job's last 200 characters) and nothing about switching the enclosure off
hook "$SCRATCH/none.json" '{}' "$normal"
run none "$SCRATCH/none.json"
[ "$(cat "$SCRATCH/none.code")" = 77 ] || fail "a card with no sensor source exited $(cat "$SCRATCH/none.code")"
grep -q "^emfdtd card-guard: rule=R4 before_open=1$" "$SCRATCH/none.err" || fail "no R4 marker: $(cat "$SCRATCH/none.err")"
grep -q "^CARD GUARD REFUSED (R4) before the card was opened: run scripts/tinygpu/setup.sh --card 746710de2c05cccc --override card_temp_control=on" "$SCRATCH/none.err" ||
  fail "the refusal does not lead with the setup command: $(cat "$SCRATCH/none.err")"
! grep -q "switch the enclosure OFF" "$SCRATCH/none.err" || fail "a refusal before the open says to switch the enclosure off"

# 3b. a resume whose card gives no readings: refused at INIT (R4), exit 77, and the saved state is kept and named
echo "{\"pci_device\": \"10de:2c05\", \"overrides\": {\"card_power_page\": true}, \"tick_s\": 1.0, \"samples\": [], \"empty\": true}" > "$SCRATCH/empty.json"
run resumenone "$SCRATCH/empty.json" --checkpoint-dir "$SCRATCH/ckpt" --resume
[ "$(cat "$SCRATCH/resumenone.code")" = 77 ] || fail "a resume with no readings exited $(cat "$SCRATCH/resumenone.code")"
grep -q "its saved state in $SCRATCH/ckpt is kept" "$SCRATCH/resumenone.out" ||
  fail "the kept state is not named: $(cat "$SCRATCH/resumenone.out")"
ls "$SCRATCH/ckpt"/ckpt.[ab] > /dev/null 2>&1 || fail "the checkpoint is gone after a refused resume"

# 4. the stopped run resumes from its checkpoint once the readings are normal (a short run: max_steps)
hook "$SCRATCH/ok.json" '{"card_power_page": true}' "$normal"
run resume "$SCRATCH/ok.json" --checkpoint-dir "$SCRATCH/ckpt" --resume
code=$(cat "$SCRATCH/resume.code")
[ "$code" = 0 ] || fail "the resume exited $code: $(tail -5 "$SCRATCH/resume.err")"
grep -q "resuming from the checkpoint at step" "$SCRATCH/resume.out" || fail "the resume did not resume"

# 5. a card whose record says guard_unwatched runs, and its summary and --json say it ran unwatched
hook "$SCRATCH/off.json" '{"guard_unwatched": true}' "$normal"
run off "$SCRATCH/off.json" --json
[ "$(cat "$SCRATCH/off.code")" = 0 ] || fail "an unwatched run exited $(cat "$SCRATCH/off.code"): $(tail -5 "$SCRATCH/off.err")"
OFFDIR=$(sed -n 's/^results: //p' "$SCRATCH/off.err")
grep -q "card guard: OFF (guard_unwatched)" "$OFFDIR/summary.txt" || fail "summary.txt does not say the card ran unwatched"
grep -q "card guard: OFF (guard_unwatched)" "$SCRATCH/off.out" || fail "the --json document does not say it: $(cat "$SCRATCH/off.out")"
echo "cli_card_guard_check: ok"
