#!/bin/sh
# End-to-end check of the card guard's stop through emfdtd itself (docs/tinygpu.md, "Card guard"): a stand-in for
# the helper's Python lists one synthetic card and starts the real helper on its reference device, whose fake page
# (the test hook EMFDTD_TINYGPU_TEST_SENSORS, with EMFDTD_TINYGPU_TESTING=1) reads 90 degC at its fifth sample. The
# run must stop at a quiet point and exit 77 with the integer marker line, leave a checkpoint and the run folder's
# card_sensors.jsonl, say the same in its --json document, refuse a card with no sensor source with exit 77 before
# any run, and resume from the checkpoint once the readings are normal. A TEST data file may only tighten the
# installed one, is named everywhere, never resumes as a normal run and refuses --sweep. A run says the card is
# open (the farm's card-open line, src/fdtd_tg/helper_process.hpp) once, before its card guard marker, and closed
# once after it; a refusal before the open says neither. No card, no GPU. Usage:
#   scripts/tinygpu/cli_card_guard_check.sh PATH/TO/emfdtd SCRATCH_DIR
set -eu
EMFDTD=${1:?path to emfdtd}
SCRATCH=${2:?scratch folder}
HERE=$(cd "$(dirname "$0")" && pwd)
BOARD="$HERE/../../tests/data/bit_identical/patch_2g45.json"
PY=$(command -v python3)
rm -rf "$SCRATCH"
mkdir -p "$SCRATCH/cache" "$SCRATCH/project" "$SCRATCH/ckpt" "$SCRATCH/ckpt2" "$SCRATCH/ckpt4"
# The stand-in "python": --probe lists one set-up card (a synthetic uuid); --serve runs the real helper with
# --backend reference instead of tinygpu and without --card (the reference device has no card record). With
# $SCRATCH/serve_hooks present, the Nth --serve (counted in $SCRATCH/serve_count) reads the hook file on its Nth
# line, so a later solve of one run (a sweep point, the far field's second solve) can see another page.
cat > "$SCRATCH/python" <<EOF
#!/bin/sh
case " \$* " in
*" --probe "*)
  echo '[{"uuid":"746710de2c05cccc","vendor":"10de","device":"2c05","name":"NVIDIA GB203 (TinyGPU)","arch":"sm_120","vram_bytes":17179869184,"root_name":"Slot-0","enclosure_name":"Box C","note":"","needs_setup":false}]' ;;
*" --serve "*)
  if [ -f "$SCRATCH/serve_hooks" ]; then
    k=\$(( \$(cat "$SCRATCH/serve_count" 2>/dev/null || echo 0) + 1 ))
    echo "\$k" > "$SCRATCH/serve_count"
    h=\$(sed -n "\${k}p" "$SCRATCH/serve_hooks")
    if [ -n "\$h" ]; then EMFDTD_TINYGPU_TEST_SENSORS=\$h; export EMFDTD_TINYGPU_TEST_SENSORS; fi
  fi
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
  name=$1; export EMFDTD_TINYGPU_TEST_SENSORS="$2"; shift 2 # quoted: an older dash splits an unquoted export argument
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
# the card-open line (the farm counts the eGPU open from it): exactly once, a whole line, before the STOP marker
OPEN_LINE="emfdtd tinygpu: card open"
[ "$(grep -c -x "$OPEN_LINE" "$SCRATCH/stop.err")" = 1 ] || fail "the card-open line is not there once: $(cat "$SCRATCH/stop.err")"
open_at=$(grep -n -x "$OPEN_LINE" "$SCRATCH/stop.err" | cut -d: -f1)
marker_at=$(grep -n "^emfdtd card-guard: rule=R2" "$SCRATCH/stop.err" | cut -d: -f1)
[ "$open_at" -lt "$marker_at" ] || fail "the card-open line comes after the STOP marker"
# the card-closed line (the helper quit cleanly and gave the card back): once, after the open line
CLOSED_LINE="emfdtd tinygpu: card closed"
[ "$(grep -c -x "$CLOSED_LINE" "$SCRATCH/stop.err")" = 1 ] || fail "the card-closed line is not there once: $(cat "$SCRATCH/stop.err")"
closed_at=$(grep -n -x "$CLOSED_LINE" "$SCRATCH/stop.err" | cut -d: -f1)
[ "$open_at" -lt "$closed_at" ] || fail "the card-closed line comes before the card-open line"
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
! grep -q -x "$OPEN_LINE" "$SCRATCH/none.err" || fail "a refusal before the open says the card is open"
! grep -q -x "$CLOSED_LINE" "$SCRATCH/none.err" || fail "a refusal before the open says the card was closed"

# 3b. a resume whose card gives no readings: refused at INIT (R4), exit 77, and the saved state is kept and named
echo "{\"pci_device\": \"10de:2c05\", \"overrides\": {\"card_power_page\": true}, \"tick_s\": 1.0, \"samples\": [], \"empty\": true}" > "$SCRATCH/empty.json"
run resumenone "$SCRATCH/empty.json" --checkpoint-dir "$SCRATCH/ckpt" --resume
[ "$(cat "$SCRATCH/resumenone.code")" = 77 ] || fail "a resume with no readings exited $(cat "$SCRATCH/resumenone.code")"
grep -q "its saved state in $SCRATCH/ckpt is kept" "$SCRATCH/resumenone.out" ||
  fail "the kept state is not named: $(cat "$SCRATCH/resumenone.out")"
ls "$SCRATCH/ckpt"/ckpt.[ab] > /dev/null 2>&1 || fail "the checkpoint is gone after a refused resume"

# 3c. what an INIT refusal says of the saved state (the 2026-12-30 card session): with --checkpoint-dir given and
#     nothing in it, "no step ran, so nothing was saved" and the flag is not blamed; without it (run 3 above) the
#     line names the missing flag
run initnone "$SCRATCH/empty.json" --checkpoint-dir "$SCRATCH/ckpt4"
[ "$(cat "$SCRATCH/initnone.code")" = 77 ] || fail "an INIT refusal exited $(cat "$SCRATCH/initnone.code")"
grep -q "no step ran, so nothing was saved$" "$SCRATCH/initnone.out" ||
  fail "the INIT refusal's state line: $(cat "$SCRATCH/initnone.out")"
! grep -q -e "--checkpoint-dir" "$SCRATCH/initnone.out" || fail "an INIT refusal blamed a --checkpoint-dir that was given"
grep -q "no step ran, so nothing was saved (no --checkpoint-dir)$" "$SCRATCH/none.out" ||
  fail "a refusal without --checkpoint-dir does not name it: $(cat "$SCRATCH/none.out")"

# 3d. a sweep whose point the guard stops after some steps: exit 77, and never "no step ran" (a stop with steps
#     behind it is not a set-up refusal)
run sweepstop "$SCRATCH/hot.json" --sweep sweep_points=11,21
[ "$(cat "$SCRATCH/sweepstop.code")" = 77 ] || fail "the stopped sweep exited $(cat "$SCRATCH/sweepstop.code")"
grep -q "^card guard: the run stopped" "$SCRATCH/sweepstop.out" || fail "no state line: $(cat "$SCRATCH/sweepstop.out")"
! grep -q "no step ran" "$SCRATCH/sweepstop.out" || fail "a sweep stopped after its steps says no step ran"

# 3e. a sweep whose second point is refused at INIT (no readings): its words keep the first point's results
hook "$SCRATCH/ok.json" '{"card_power_page": true}' "$normal"
printf '%s\n%s\n' "$SCRATCH/ok.json" "$SCRATCH/empty.json" > "$SCRATCH/serve_hooks"
rm -f "$SCRATCH/serve_count"
run sweepinit "$SCRATCH/ok.json" --sweep sweep_points=11,21
[ "$(cat "$SCRATCH/sweepinit.code")" = 77 ] || fail "a sweep refused at point 2 exited $(cat "$SCRATCH/sweepinit.code")"
grep -q "1 earlier sweep point finished and its results are kept" "$SCRATCH/sweepinit.out" ||
  fail "the point-2 refusal does not keep point 1: $(cat "$SCRATCH/sweepinit.out")"
! grep -q "no step ran" "$SCRATCH/sweepinit.out" || fail "a point-2 refusal says no step ran"

# 3f. a far-field run whose second solve is refused at INIT: its words say the first solve finished
rm -f "$SCRATCH/serve_count"
run ffinit "$SCRATCH/ok.json" --keep-fields --far-field resonance
rm -f "$SCRATCH/serve_hooks" "$SCRATCH/serve_count"
[ "$(cat "$SCRATCH/ffinit.code")" = 77 ] || fail "a far field refused at its second solve exited $(cat "$SCRATCH/ffinit.code"): $(tail -3 "$SCRATCH/ffinit.err")"
grep -q "second solve's set-up was refused" "$SCRATCH/ffinit.out" ||
  fail "the second-solve refusal's line: $(cat "$SCRATCH/ffinit.out")"
! grep -q "no step ran" "$SCRATCH/ffinit.out" || fail "a second-solve refusal says no step ran"

# 4. the stopped run resumes from its checkpoint once the readings are normal (a short run: max_steps)
hook "$SCRATCH/ok.json" '{"card_power_page": true}' "$normal"
run resume "$SCRATCH/ok.json" --checkpoint-dir "$SCRATCH/ckpt" --resume
code=$(cat "$SCRATCH/resume.code")
[ "$code" = 0 ] || fail "the resume exited $code: $(tail -5 "$SCRATCH/resume.err")"
grep -q "resuming from the checkpoint at step" "$SCRATCH/resume.out" || fail "the resume did not resume"
if ! grep -q -x "$OPEN_LINE" "$SCRATCH/resume.err" || ! grep -q -x "$CLOSED_LINE" "$SCRATCH/resume.err"; then
  fail "a finished resume does not say the card was opened and closed: $(tail -5 "$SCRATCH/resume.err")"
fi

# 5. a card whose record says guard_unwatched runs, and its summary and --json say it ran unwatched
hook "$SCRATCH/off.json" '{"guard_unwatched": true}' "$normal"
run off "$SCRATCH/off.json" --json
[ "$(cat "$SCRATCH/off.code")" = 0 ] || fail "an unwatched run exited $(cat "$SCRATCH/off.code"): $(tail -5 "$SCRATCH/off.err")"
OFFDIR=$(sed -n 's/^results: //p' "$SCRATCH/off.err")
grep -q "card guard: OFF (guard_unwatched)" "$OFFDIR/summary.txt" || fail "summary.txt does not say the card ran unwatched"
grep -q "card guard: OFF (guard_unwatched)" "$SCRATCH/off.out" || fail "the --json document does not say it: $(cat "$SCRATCH/off.out")"
# 6. a TEST data file (EMFDTD_CARD_GUARD_TEST_DATA, honoured only with EMFDTD_TINYGPU_TESTING=1): a forced STOP on
#    an ordinary warm-up for the attended sessions, always named so its result never passes for a normal run
DATA="$HERE/../../data/card_guard.json"
testdata() { # file max_degc [rule value]: a copy of the data file with the RTX 5070 Ti's maximum set; "loose"
             # as the rule: every value of the 2026-12-30 review's loose example instead
  "$PY" -I - "$DATA" "$1" "$2" "${3:-}" "${4:-}" <<'PYEOF'
import json, sys
src, dst, top, rule, value = sys.argv[1:6]
d = json.load(open(src))
d["cards"]["10de:2c05"]["max_gpu_temp_c"]["value"] = float(top)
if rule == "loose":
    for card in d["cards"].values():
        card["board_power_w"]["value"], card["max_gpu_temp_c"]["value"] = 2000, 130
    for name, v in {"stale_stop_s": 600, "stop_grace_s": 600, "power_over_limit_factor": 3,
                    "power_over_limit_samples": 60, "sample_period_s": 60,
                    "temperature_plausible_c": [-1e9, 1e9], "required_sections": ["pstate"]}.items():
        d["rules"][name]["value"] = v
elif rule:
    d["rules"][rule]["value"] = json.loads(value)
json.dump(d, open(dst, "w"))
PYEOF
}
cool='{"power_w": 100.0, "temperature_c": 30.0, "pstate": "P0", "clocks_cut": []}'
warm='{"power_w": 100.0, "temperature_c": 45.0, "pstate": "P0", "clocks_cut": []}'
# 6a. a STOP from the test file: R2 at 45.0 degC over its 40 degC, exit 77 with a checkpoint, the file named
testdata "$SCRATCH/low.json" 40
hook "$SCRATCH/warmup.json" '{"card_power_page": true}' "$cool, $cool, $cool, $cool, $warm"
EMFDTD_CARD_GUARD_TEST_DATA="$SCRATCH/low.json" run teststop "$SCRATCH/warmup.json" --checkpoint-dir "$SCRATCH/ckpt3"
[ "$(cat "$SCRATCH/teststop.code")" = 77 ] || fail "the test-file STOP exited $(cat "$SCRATCH/teststop.code"): $(tail -5 "$SCRATCH/teststop.err")"
grep -q "^emfdtd card-guard: rule=R2 watts_x10=1000 degc_x10=450$" "$SCRATCH/teststop.err" || fail "no R2 marker: $(cat "$SCRATCH/teststop.err")"
grep -q "TEST data file: $SCRATCH/low.json" "$SCRATCH/teststop.err" || fail "the stop does not name the TEST data file"
ls "$SCRATCH/ckpt3"/ckpt.[ab] > /dev/null 2>&1 || fail "no checkpoint after the test-file STOP"
# 6b. honoured with the opt-in and named in the summary and the --json document (a normal run with a copy)
testdata "$SCRATCH/same.json" 88
EMFDTD_CARD_GUARD_TEST_DATA="$SCRATCH/same.json" run testok "$SCRATCH/ok.json" --json
[ "$(cat "$SCRATCH/testok.code")" = 0 ] || fail "a run with a valid test file exited $(cat "$SCRATCH/testok.code")"
TESTDIR=$(sed -n 's/^results: //p' "$SCRATCH/testok.err")
grep -q "card guard: TEST data file: $SCRATCH/same.json" "$TESTDIR/summary.txt" || fail "summary.txt does not name the TEST data file"
grep -q "\"card_guard_test_data\": \"$SCRATCH/same.json\"" "$SCRATCH/testok.out" || fail "the --json document does not name it"
# 6c. an invalid test file goes through the same validation: refused before the card opens (R0), naming it
testdata "$SCRATCH/bad.json" 40 stale_stop_s null
EMFDTD_CARD_GUARD_TEST_DATA="$SCRATCH/bad.json" run testbad "$SCRATCH/ok.json"
[ "$(cat "$SCRATCH/testbad.code")" = 77 ] || fail "an invalid test file exited $(cat "$SCRATCH/testbad.code")"
grep -q "^emfdtd card-guard: rule=R0 before_open=1$" "$SCRATCH/testbad.err" || fail "no R0 refusal: $(cat "$SCRATCH/testbad.err")"
grep -q "^CARD GUARD REFUSED (R0) before the card was opened: fix the TEST data file $SCRATCH/bad.json" \
  "$SCRATCH/testbad.err" || fail "the R0 text does not name the TEST data file: $(cat "$SCRATCH/testbad.err")"
# 6e. a TEST file looser than the installed one (the RTX 5070 Ti's maximum raised to 95 degC) is refused (R0)
testdata "$SCRATCH/hotter.json" 95
EMFDTD_CARD_GUARD_TEST_DATA="$SCRATCH/hotter.json" run testloose "$SCRATCH/ok.json"
[ "$(cat "$SCRATCH/testloose.code")" = 77 ] || fail "a looser test file exited $(cat "$SCRATCH/testloose.code")"
grep -q "^emfdtd card-guard: rule=R0 before_open=1$" "$SCRATCH/testloose.err" || fail "no R0 for a looser file"
grep -q "max_gpu_temp_c is 95.0, above the installed 88" "$SCRATCH/testloose.err" ||
  fail "the helper does not name the looser value: $(cat "$SCRATCH/testloose.err")"
grep -q "fix the TEST data file $SCRATCH/hotter.json" "$SCRATCH/testloose.err" || fail "the looser file is not named"
# 6f. the 2026-12-30 review's loose example (2000 W, 130 degC, R4 on the P-state only, ...) is refused (R0)
testdata "$SCRATCH/loose.json" 130 loose
EMFDTD_CARD_GUARD_TEST_DATA="$SCRATCH/loose.json" run testreview "$SCRATCH/ok.json"
[ "$(cat "$SCRATCH/testreview.code")" = 77 ] || fail "the review's loose file exited $(cat "$SCRATCH/testreview.code")"
grep -q "^emfdtd card-guard: rule=R0 before_open=1$" "$SCRATCH/testreview.err" || fail "no R0 for the loose file"
# 6g. the checkpoint of the TEST-file STOP (6a) never resumes as a normal run (exit 65, the farm's line), and
#     resumes with the same TEST file once the readings are normal (the checkpoint itself is good)
run resumeplain "$SCRATCH/ok.json" --checkpoint-dir "$SCRATCH/ckpt3" --resume
[ "$(cat "$SCRATCH/resumeplain.code")" = 65 ] ||
  fail "a normal resume of a TEST-file checkpoint exited $(cat "$SCRATCH/resumeplain.code"): $(tail -3 "$SCRATCH/resumeplain.err")"
grep -q "^emfdtd: checkpoint refused: .*TEST data file $SCRATCH/low.json" "$SCRATCH/resumeplain.err" ||
  fail "the refusal does not name the TEST data file: $(cat "$SCRATCH/resumeplain.err")"
hook "$SCRATCH/cooldown.json" '{"card_power_page": true}' "$cool, $cool, $cool, $cool, $cool, $cool, $cool, $cool"
EMFDTD_CARD_GUARD_TEST_DATA="$SCRATCH/low.json" run resumetest "$SCRATCH/cooldown.json" --checkpoint-dir "$SCRATCH/ckpt3" --resume
[ "$(cat "$SCRATCH/resumetest.code")" = 0 ] ||
  fail "the resume with the same TEST file exited $(cat "$SCRATCH/resumetest.code"): $(tail -5 "$SCRATCH/resumetest.err")"
grep -q "resuming from the checkpoint at step" "$SCRATCH/resumetest.out" || fail "the TEST-file resume did not resume"
# 6h. --sweep is refused while a TEST file is honoured (its outputs would not all name it)
EMFDTD_CARD_GUARD_TEST_DATA="$SCRATCH/low.json" run testsweep "$SCRATCH/ok.json" --sweep mesh_preset=coarse,medium
[ "$(cat "$SCRATCH/testsweep.code")" = 2 ] || fail "a sweep with a TEST file exited $(cat "$SCRATCH/testsweep.code")"
grep -q "sweep is refused while a card guard TEST data file is honoured" "$SCRATCH/testsweep.err" ||
  fail "the sweep refusal does not say why: $(cat "$SCRATCH/testsweep.err")"
# 6d. without the opt-in the variable is ignored, and said (no fake page either: the reference device unwatched)
set +e
env -u EMFDTD_TINYGPU_TESTING -u EMFDTD_TINYGPU_TEST_SENSORS EMFDTD_CARD_GUARD_TEST_DATA="$SCRATCH/low.json" "$EMFDTD" \
  "$BOARD" --gpu --device 746710de2c05cccc --project-dir "$SCRATCH/project" --set mesh_preset=coarse \
  --set max_steps=200 > "$SCRATCH/testoff.out" 2> "$SCRATCH/testoff.err"
code=$?
set -e
[ "$code" = 0 ] || fail "the run without the opt-in exited $code: $(tail -5 "$SCRATCH/testoff.err")"
grep -q "EMFDTD_CARD_GUARD_TEST_DATA is ignored" "$SCRATCH/testoff.err" || fail "the ignored variable is not said"
! grep -q "TEST data file:" "$SCRATCH/testoff.err" || fail "an ignored test file is named as used"
echo "cli_card_guard_check: ok"
