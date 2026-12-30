#!/bin/sh
# The card guard's alarm in the window (docs/tinygpu.md, "Card guard"; docs/ux.md): a stop and a warning are shown
# with the text every alarm path uses (app::cardGuardText), told to a screen reader as a status line (a stop read
# out at once), and both tell the person to switch the enclosure OFF and check the power plug. The window cannot
# run a TinyGPU card yet, so the alarm comes from the test aid EMFDTD_TEST_CARD_ALARM (apps/emfdtd/ui.cpp,
# testCardAlarm); a run without it shows none. At 720x520 in both themes, every control still named (emfdtd exits
# 1 otherwise). The pictures are kept in out/ui-card-guard/ for a human to look at.
#   scripts/ui_card_guard_check.sh [path/to/emfdtd]
set -eu
cd "$(dirname "$0")/.."
BIN=${1:-build/release/apps/emfdtd/emfdtd}
OUT=out/ui-card-guard
mkdir -p "$OUT/project"
python3 plugin/tools/make_patch_snapshot.py "$OUT/patch.json" >/dev/null
run() { # name alarm extra-args...
  name=$1; alarm=$2; shift 2
  EMFDTD_TEST_CARD_ALARM="$alarm" "$BIN" "$OUT/patch.json" --project-dir "$OUT/project" --profile wifi \
    --set mesh_preset=coarse --cpu --ui-tab Preview --ui-size 720x520 --ui-screenshot "$OUT/$name.png" \
    --ui-a11y-dump "$OUT/$name.txt" "$@" >"$OUT/$name.log"
}
need() { # file pattern what
  grep -q "$2" "$OUT/$1.txt" || { echo "ui_card_guard_check: missing in the accessibility dump of $1: $3" >&2; exit 1; }
}
ADVICE="switch the enclosure OFF and check the power plug"

for theme in dark light; do
  run "stop_$theme" "2,stop,-,880" --set "ui_theme=$theme"
  need "stop_$theme" "CARD GUARD STOP (R2): GPU temperature 88.0 degC" "the stop's text ($theme)"
  need "stop_$theme" "does not remove power from the card: $ADVICE" "the stop's advice ($theme)"
  run "warn_$theme" "2,warn,-,840" --set "ui_theme=$theme"
  need "warn_$theme" "CARD GUARD WARNING (R2): GPU temperature 84.0 degC" "the warning's text ($theme)"
  need "warn_$theme" "$ADVICE" "the warning's advice ($theme)"
done
need stop_dark "status.*CARD GUARD STOP" "the stop as a status line a screen reader reads out"

run none ""
if grep -q "CARD GUARD" "$OUT/none.txt"; then
  echo "ui_card_guard_check: an alarm is shown with no alarm" >&2
  exit 1
fi
echo "ui_card_guard_check: ok (pictures in $OUT)"
