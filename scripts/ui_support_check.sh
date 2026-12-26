#!/bin/sh
# The "Support this project" link at the end of the Preview tab (docs/ux.md; the user's request of 2026-12-26):
# it must be in what a screen reader is told, named, with the address in its help; a screenshot run without a press
# must open nothing; a press (as a screen reader asks, --ui-a11y-act) must hand exactly the donation URL to the
# opener, recorded through EMFDTD_OPEN_URL_LOG instead of starting a browser; a screenshot run that presses it with
# no log must open nothing and say so. At 720x520 in both themes and at 150 % text, every control still named
# (emfdtd exits 1 otherwise). The pictures are kept in out/ui-support/ for a human to look at.
#   scripts/ui_support_check.sh [path/to/emfdtd]
set -eu
cd "$(dirname "$0")/.."
BIN=${1:-build/release/apps/emfdtd/emfdtd}
OUT=out/ui-support
mkdir -p "$OUT/project"
python3 plugin/tools/make_patch_snapshot.py "$OUT/patch.json" >/dev/null
# The address from the usage text (emfdtd with no arguments prints it on stderr and exits 2), so the one copy in
# src/app/support.hpp is the only one and the usage line is checked too.
URL=$("$BIN" 2>&1 >/dev/null | sed -n 's/^Support this project: //p' || true)
case "$URL" in https://?*) ;; *) echo "ui_support_check: the usage text names no support address" >&2; exit 1 ;; esac
NAME="Support this project (Ko-fi)"
LOG="$OUT/opened.txt"
EMFDTD_OPEN_URL_LOG="$PWD/$LOG" # every run records a press here instead of opening a browser
export EMFDTD_OPEN_URL_LOG
run() { # name size extra-args...
  name=$1; size=$2; shift 2
  "$BIN" "$OUT/patch.json" --project-dir "$OUT/project" --profile wifi --set mesh_preset=coarse --cpu \
    --ui-tab Preview --ui-size "$size" --ui-screenshot "$OUT/$name.png" --ui-a11y-dump "$OUT/$name.txt" "$@" \
    >"$OUT/$name.log"
}
need() { # file pattern what
  grep -q "$2" "$OUT/$1.txt" || { echo "ui_support_check: missing in the accessibility dump of $1: $3" >&2; exit 1; }
}
fail() { echo "ui_support_check: $1" >&2; exit 1; }

# No press: the link is there and nothing is opened.
: >"$LOG"
run idle 720x520
need idle "button \"$NAME\"" "the link"
need idle "Opens $URL in your web browser" "the address in the link's help"
need idle 'text "Donations help cover equipment, development tools and testing."' "the note beside the link"
[ ! -s "$LOG" ] || fail "something was opened although nothing was pressed"

# A press, as a screen reader asks: the URL is recorded once and the window says it was opened. Focus first, so the
# screenshot shows the link (it sits below the fold) in both themes.
for theme in dark light; do
  : >"$LOG"
  run "press_$theme" 720x520 --set "ui_theme=$theme" --ui-a11y-act "click:$NAME"
  grep -q "a11y-act click \"$NAME\"" "$OUT/press_$theme.log" || fail "the press did not reach the link ($theme)"
  [ "$(cat "$LOG")" = "$URL" ] || fail "the press recorded \"$(cat "$LOG")\", not exactly $URL ($theme)"
  need "press_$theme" "Opened $URL in your browser" "the result of the press ($theme)"
done

# A screenshot run that presses it with no log: nothing opens, and the window says so.
(unset EMFDTD_OPEN_URL_LOG; run press_nolog 720x520 --ui-a11y-act "click:$NAME")
need press_nolog "Not opened in a screenshot run: $URL" "the refusal to open a browser in a screenshot run"

# Larger text and a larger window: still there, still named.
: >"$LOG"
run big_text 720x520 --set text_scale=150% --ui-a11y-act "focus:$NAME"
need big_text "button\*\{0,1\} \"$NAME\"" "the link at 150 % text"
[ ! -s "$LOG" ] || fail "a focus opened the page"
run wide 1024x640 --ui-a11y-act "focus:$NAME"
need wide "button\*\{0,1\} \"$NAME\"" "the link at 1024x640"
echo "ui_support_check: ok"
