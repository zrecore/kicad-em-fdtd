#!/bin/sh
# The gate on KiCad's checks in the window (src/app/drc_gate.hpp), end to end and without KiCad: the results are
# written by hand next to a generated board. At 720x520 the dialog must render with every control named (emfdtd
# exits 1 otherwise); "Simulate anyway" must start the run and be written into summary.txt, "Back to the board"
# and no answer must not start it; a check under way must be waited for; a clean or absent result must not ask.
#   scripts/ui_drc_check.sh [path/to/emfdtd]
set -eu
cd "$(dirname "$0")/.."
BIN=${1:-build/release/apps/emfdtd/emfdtd}
OUT=out/ui-drc/$(date +%Y%m%d-%H%M%S)-$$ # a new folder each time, so there is nothing to clear
mkdir -p "$OUT/farm-home"
export EMFDTD_UI_FONT=builtin # the click positions below were measured with the built-in font
export EMFDTD_FARM_HOME="$PWD/$OUT/farm-home" # no farm: Run solves here
python3 plugin/tools/make_patch_snapshot.py "$OUT/plain.json" >/dev/null
python3 -c "import json,sys; s=json.load(open(sys.argv[1])); s['drc_key']='k1'; json.dump(s,open(sys.argv[2],'w'))" \
  "$OUT/plain.json" "$OUT/board.json"
OPEN='[{"type":"unconnected_items","nets":["RF"],"places":[[0.03,0.026]],"gap_mm":null,"excluded":false}]'
put() { # file state findings: writes a result as the plugin does
  mkdir -p "$(dirname "$1")"
  printf '{"schema":1,"key":"k1","state":"%s","started":%s,"off":[],"findings":%s}' \
    "$2" "$(date +%s)" "$3" > "$1.part"
  mv "$1.part" "$1"
}
run() { # name board extra-args...: one window of its own project, its dump in NAME.txt
  name=$1; board=$2; shift 2
  "$BIN" "$OUT/$board.json" --project-dir "$OUT/$name" --profile wifi --set mesh_preset=coarse --cpu \
    --ui-size 720x520 --ui-screenshot "$OUT/$name.png" --ui-a11y-dump "$OUT/$name.txt" "$@" >"$OUT/$name.log"
}
fail() { echo "ui_drc_check: $1 ($OUT)" >&2; exit 1; }
need() { grep -qF -- "$2" "$OUT/$1.txt" || fail "missing in the accessibility dump of $1: $2"; }
never() { if grep -qF -- "$2" "$OUT/$1.txt"; then fail "must not be in the accessibility dump of $1: $2"; fi; }
project() { mkdir -p "$OUT/$1/em-fdtd/drc"; }
runs() { find "$OUT/$1/em-fdtd" -name summary.txt | wc -l | tr -d ' '; }

project stop; put "$OUT/stop/em-fdtd/drc/k1.json" done "$OPEN"
run stop board --ui-run
need stop 'status "Check this board before simulating"'
need stop 'text "Net RF: 1 item is not connected, near (30.0, 26.0) mm"'
need stop 'button* "Back to the board"'
need stop 'button "Simulate anyway"'
never stop 'button "Simulate without waiting"'
never stop 'DRC was overridden' # nobody has answered yet
never stop 'button "Stop"'
[ "$(runs stop)" = 0 ] || fail "a run started although the dialog was not answered"

project anyway; put "$OUT/anyway/em-fdtd/drc/k1.json" done "$OPEN"
run anyway board --ui-run --ui-click 320,284
need anyway 'button "Stop"'
never anyway 'button "Simulate anyway"'
[ "$(runs anyway)" = 1 ] || fail "Simulate anyway did not start one run"
[ "$(grep -c "note: DRC was overridden by the user: Net RF" "$OUT"/anyway/em-fdtd/results/*/summary.txt)" = 1 ] ||
  fail "the override is not once in summary.txt"
[ "$(grep -c "note: DRC ran on the saved file" "$OUT"/anyway/em-fdtd/results/*/summary.txt)" = 1 ] ||
  fail "the gate's line is not once in summary.txt"

project back; put "$OUT/back/em-fdtd/drc/k1.json" done "$OPEN"
run back board --ui-run --ui-click 165,284
never back 'button "Simulate anyway"'
need back 'button "Run simulation"'
[ "$(runs back)" = 0 ] || fail "Back to the board started a run"

project wait; put "$OUT/wait/em-fdtd/drc/k1.json" running '[]'
( sleep 4; put "$OUT/wait/em-fdtd/drc/k1.json" done "$OPEN" ) &
run wait board --ui-run
wait
need wait 'button "Simulate anyway"'
[ "$(runs wait)" = 0 ] || fail "a run started while the check was under way"

project waiting; put "$OUT/waiting/em-fdtd/drc/k1.json" running '[]'
run waiting board --ui-click 180,19 # the Run button
need waiting "Waiting for KiCad's checks of the board."
need waiting 'button "Simulate without waiting"'
[ "$(runs waiting)" = 0 ] || fail "a run started while the check was under way"

project skip; put "$OUT/skip/em-fdtd/drc/k1.json" running '[]'
run skip board --ui-click 180,19 --ui-click 525,19 # Run, then Simulate without waiting
need skip 'button "Stop"'
[ "$(runs skip)" = 1 ] || fail "Simulate without waiting did not start one run"
grep -q "note: DRC was not waited for" "$OUT"/skip/em-fdtd/results/*/summary.txt ||
  fail "that the check was not waited for is not in summary.txt"

project dead # the worker's process is gone: not waited for, and the run goes on
sh -c 'echo $$' > "$OUT/dead.pid" # a process that has ended
printf '{"schema":1,"key":"k1","state":"running","started":%s,"pid":%s}' \
  "$(date +%s)" "$(cat "$OUT/dead.pid")" > "$OUT/dead/em-fdtd/drc/k1.json"
run dead board --ui-click 180,19
need dead 'button "Stop"'
grep -q "note: DRC was not run: it ended without a result" "$OUT"/dead/em-fdtd/results/*/summary.txt ||
  fail "a dead check is not in summary.txt"

project clean; put "$OUT/clean/em-fdtd/drc/k1.json" done '[]'
run clean board --ui-click 180,19
need clean 'button "Stop"'
never clean 'button "Simulate anyway"'

# Zones filled on the check's copy (filled in the open board, not saved): a line in the notes, no dialog. A zone
# that fill reached with no copper in the open board either: a stop, its connections were not checked.
zones() { # file refilled unjudged: a finished result with no findings and these zone lists
  mkdir -p "$(dirname "$1")"
  printf '{"schema":1,"key":"k1","state":"done","started":%s,"off":[],"findings":[],"refilled":%s,"unjudged":%s}' \
    "$(date +%s)" "$2" "$3" > "$1.part"
  mv "$1.part" "$1"
}
project refilled; zones "$OUT/refilled/em-fdtd/drc/k1.json" '[{"name":"GND","layers":["F.Cu","B.Cu"]}]' '[]'
run refilled board --ui-click 180,19
need refilled 'button "Stop"'
never refilled 'button "Simulate anyway"'
grep -q "note: The saved board's zone 'GND' on F.Cu, B.Cu holds no copper: DRC filled it on a copy before checking" \
  "$OUT"/refilled/em-fdtd/results/*/summary.txt || fail "the zones filled on the copy are not in summary.txt"

project unjudged
zones "$OUT/unjudged/em-fdtd/drc/k1.json" '[{"name":"GND","layers":["F.Cu"]}]' '[{"name":"VDD","layers":["B.Cu"]}]'
run unjudged board --ui-run
need unjudged 'status "Check this board before simulating"'
need unjudged "Zone 'VDD' on B.Cu holds no copper in the open board: DRC filled it on its copy"
need unjudged 'button "Simulate anyway"'
[ "$(runs unjudged)" = 0 ] || fail "a run started although a zone's connections were not checked"

# The open board was checked (2026-12-11): a zone a refill would change is a note, and nothing is said about
# the saved file.
project stale
mkdir -p "$OUT/stale/em-fdtd/drc"
printf '{"schema":1,"key":"k1","state":"done","started":%s,"off":[],"findings":[],"source":"open",%s}' "$(date +%s)" \
  '"stale":[{"name":"GND","layers":["B.Cu"],"mm2":9.65,"of_mm2":2828.9}],"stale_problem":""' > "$OUT/stale/em-fdtd/drc/k1.json"
run stale board --ui-click 180,19
need stale 'button "Stop"'
never stale 'button "Simulate anyway"'
grep -q "note: A refill would change the copper of 'GND' on B.Cu by 9.7 of 2829 mm2; the run uses the copper the open" \
  "$OUT"/stale/em-fdtd/results/*/summary.txt || fail "the zone a refill would change is not in summary.txt"
grep -q "DRC ran on the saved file" "$OUT"/stale/em-fdtd/results/*/summary.txt &&
  fail "a check of the open board is said to be of the saved file"

project missing
run missing board --ui-click 180,19
need missing 'button "Stop"'
grep -q "note: DRC was not run: its result for this state of the board is missing" "$OUT"/missing/em-fdtd/results/*/summary.txt ||
  fail "why there was no check is not in summary.txt"

project none; put "$OUT/none/em-fdtd/drc/k1.json" done "$OPEN"
run none plain --ui-click 180,19
need none 'button "Stop"'
never none 'DRC'
# A saved run opened after the board has changed: the check is not that run's, so nothing is said of it; starting
# a run from there says it again.
project saved; put "$OUT/saved/em-fdtd/drc/k1.json" done '[]'
run saved board --ui-run --set max_steps=200
SAVED=$(find "$OUT/saved/em-fdtd/results" -name 'run-*' -type d | head -1)
grep -q "note: DRC ran on the saved file" "$SAVED/summary.txt" || fail "the run to open again has no DRC line"
rm "$OUT/saved/em-fdtd/drc/k1.json" # the board has changed: its check is another file
run savedopen board --project-dir "$OUT/saved" --open-run "$SAVED" --ui-tab Preview
never savedopen 'DRC'
run savedagain board --project-dir "$OUT/saved" --open-run "$SAVED" --ui-tab Preview --ui-size 1200x700 --ui-click 520,107 # Adjust and run again; wide, so that the path above it cannot wrap
need savedagain 'DRC was not run: its result for this state of the board is missing'

# What a run keeps as its board is the board it solved, although KiCad exported another meanwhile; and a run made
# from a saved run keeps that run's board.
cp "$OUT/board.json" "$OUT/moving.json"
project moving; put "$OUT/moving/em-fdtd/drc/k1.json" done '[]'
( sleep 5; echo '{"not":"the board solved"}' > "$OUT/moving.json" ) &
run moving moving --ui-run --set max_steps=300
wait
cmp -s "$OUT/board.json" "$OUT"/moving/em-fdtd/results/run-*/board.json || fail "board.json is not the board solved"

# A new export while a run waits for the check of the board before: that run is dropped, whatever its check says.
cp "$OUT/board.json" "$OUT/newer.json"
project newer; put "$OUT/newer/em-fdtd/drc/k1.json" running '[]'
( sleep 4; touch "$OUT/newer.json"; put "$OUT/newer/em-fdtd/drc/k1.json" done '[]' ) &
run newer newer --ui-run
wait
need newer 'button "Run simulation"'
never newer 'Waiting'
[ "$(runs newer)" = 0 ] || fail "the board before the newest export was solved"

# A new export under the open dialog closes it; nothing it asked about is carried over to the new board.
python3 -c "import json,sys; s=json.load(open(sys.argv[1])); s['drc_key']='k2'; json.dump(s,open(sys.argv[2],'w'))" \
  "$OUT/plain.json" "$OUT/board2.json"
project under; put "$OUT/under/em-fdtd/drc/k1.json" done "$OPEN"
sed 's/k1/k2/' "$OUT/under/em-fdtd/drc/k1.json" > "$OUT/under/em-fdtd/drc/k2.json"
run under board --ui-run --ui-reload "$OUT/board2.json"
never under 'button "Simulate anyway"'
need under 'button "Run simulation"'
[ "$(runs under)" = 0 ] || fail "a new export under the dialog started a run"
run under2 board --project-dir "$OUT/under" --ui-run --ui-reload "$OUT/board2.json" --ui-click 180,19
need under2 'button "Simulate anyway"'
# After a new export what a run keeps is the new board.
put "$OUT/under/em-fdtd/drc/k1.json" done '[]'; sed 's/k1/k2/' "$OUT/under/em-fdtd/drc/k1.json" > "$OUT/under/em-fdtd/drc/k2.json"
project fresh; cp "$OUT"/under/em-fdtd/drc/k*.json "$OUT/fresh/em-fdtd/drc/"
put "$OUT/fresh/em-fdtd/drc/k1.json" running '[]' # so that the first start waits and the new export comes meanwhile
run fresh board --ui-run --ui-reload "$OUT/board2.json" --ui-click 180,19
need fresh 'button "Stop"'
cmp -s "$OUT/board2.json" "$OUT"/fresh/em-fdtd/results/run-*/board.json || fail "a run after a new export kept the old board"
never under2 'button "Stop"'

# A board that cannot run is not asked about.
python3 -c "import json,sys; s=json.load(open(sys.argv[1])); s['ports']=[]; json.dump(s,open(sys.argv[2],'w'))" \
  "$OUT/board.json" "$OUT/noport.json"
OUTLINE='[{"type":"invalid_outline","nets":[],"places":[[0,0]],"gap_mm":null,"excluded":false}]' # stops without any port
project noport; put "$OUT/noport/em-fdtd/drc/k1.json" done "$OUTLINE"
run noport noport --ui-run
never noport 'button "Simulate anyway"'
need noport 'No port in the design'

# A long dialog at 150 % text in the smallest window: the lines scroll and the buttons stay in sight.
python3 - "$OUT" <<'PY'
import json, sys
s = json.load(open(sys.argv[1] + "/board.json"))
s["unfilled_zones"] = [{"name": "A_ZONE_WITH_A_LONG_NAME_%d" % n, "layers": ["In%d.Cu" % k for k in range(1, 31)]} for n in range(9)]
json.dump(s, open(sys.argv[1] + "/long.json", "w"))
PY
project long; put "$OUT/long/em-fdtd/drc/k1.json" done '[]'
run long long --ui-run --set text_scale=150%
need long 'button* "Back to the board"'
need long 'button "Simulate anyway"'
need long 'and 3 more'
run longclick long --project-dir "$OUT/long" --ui-run --set text_scale=150% --ui-click 150,455
never longclick 'button "Simulate anyway"'
need longclick 'button "Run simulation"'

# The other two ways to start a solve ask too: a sweep, and a run sent to the farm (a stand-in for its tool).
project sweep; put "$OUT/sweep/em-fdtd/drc/k1.json" done "$OPEN"
run sweep board --sweep max_steps=100,110
need sweep 'button "Simulate anyway"'
[ -z "$(find "$OUT/sweep/em-fdtd" -name 'sweep-*')" ] || fail "a sweep started although the dialog was not answered"

project sweepclean
run sweepclean board --sweep max_steps=100,110
[ "$(runs sweepclean)" = 2 ] || fail "a sweep of two points left $(runs sweepclean) summaries"
grep -q "note: DRC was not run" "$OUT"/sweepclean/em-fdtd/results/sweep-*/*/summary.txt ||
  fail "the gate's lines are not in a sweep's summaries"

# The stand-in is wrapped, so that what the window really asked it to do is on record.
printf '#!/bin/sh\necho "$*" >> "$EMFDTD_DRC_CALLS"\nexec "%s" "$@"\n' "$PWD/tests/farm_stub/farm_ui_stub.sh" > "$OUT/farm.sh"
chmod +x "$OUT/farm.sh"
export EMFDTD_FARM_COMMAND="$PWD/$OUT/farm.sh"
echo '{"enabled":{"coordinator":true,"worker":false,"client":true}}' > "$OUT/farm-home/farm.json"
echo '{"run_on":"farm"}' > "$OUT/farm-home/window.json"
project farm; put "$OUT/farm/em-fdtd/drc/k1.json" done "$OPEN"
EMFDTD_DRC_CALLS="$PWD/$OUT/farm.calls" run farm board --ui-tab Farm --ui-click 210,19
need farm 'button "Run on the farm"'
need farm 'button "Simulate anyway"'
[ -s "$OUT/farm.calls" ] || fail "the farm's stand-in was never called, so this case proves nothing"
if grep -q submit "$OUT/farm.calls"; then fail "a run was sent to the farm although the dialog was not answered"; fi
project farmclean; put "$OUT/farmclean/em-fdtd/drc/k1.json" done '[]'
EMFDTD_DRC_CALLS="$PWD/$OUT/farmclean.calls" run farmclean board --ui-tab Farm --ui-click 210,19
never farmclean 'button "Simulate anyway"'
grep -q submit "$OUT/farmclean.calls" || fail "a clean board's run was not sent to the farm"
cmp -s "$OUT/board.json" "$OUT"/farmclean/em-fdtd/farm/board-*.json || fail "the farm did not get the board shown"
grep -q "submit .*/farmclean/em-fdtd/farm/board-[0-9-]*-1.json" "$OUT/farmclean.calls" || fail "the farm got another file"
# "Simulate without waiting" is for one start: Run, skip (sent to the farm), Run again must wait again.
project once; put "$OUT/once/em-fdtd/drc/k1.json" running '[]'
EMFDTD_DRC_CALLS="$PWD/$OUT/once.calls" run once board --ui-tab Farm --ui-click 210,19 --ui-click 100,46 --ui-click 210,19
n=$(grep -c submit "$OUT/once.calls" || true)
[ "$n" = 1 ] || fail "skipping the check once sent $n runs to the farm, not 1"
need once 'button "Simulate without waiting"'
echo "ui_drc_check: ok"
