#!/bin/sh
# End-to-end check of how emfdtd chooses a TinyGPU card (docs/tinygpu.md, "Which card is which"), against a stand-in
# for the helper's Python that lists two identical cards: `--list-devices` shows each card's own setup state, an
# ambiguous `--device` prefix is refused with exit 2 naming both (text and --json) and starts no helper, and
# `--tinygpu-check` passes the helper's "more than one card" failure through. No card, no GPU. Usage:
#   scripts/tinygpu/cli_card_check.sh PATH/TO/emfdtd SCRATCH_DIR
set -eu
EMFDTD=${1:?path to emfdtd}
SCRATCH=${2:?scratch folder}
HERE=$(cd "$(dirname "$0")" && pwd)
BOARD="$HERE/../../tests/data/bit_identical/patch_2g45.json"
rm -rf "$SCRATCH"
mkdir -p "$SCRATCH/cache" "$SCRATCH/project"
# The stand-in "python": answers `-m tinygpu_helper --probe|--check --cache DIR` with canned JSON (synthetic uuids)
# and records any `--serve` (a helper start) in a marker file.
cat > "$SCRATCH/python" <<EOF
#!/bin/sh
case " \$* " in
*" --serve "*) echo "\$*" >> "$SCRATCH/served"; exit 1 ;;
*" --probe "*)
  echo '[{"uuid":"746710de2c05aaaa","vendor":"10de","device":"2c05","name":"NVIDIA GB203 (TinyGPU)","arch":"sm_120","vram_bytes":17179869184,"root_name":"Slot-0","enclosure_name":"Box A","note":"","needs_setup":false},{"uuid":"746710de2c05bbbb","vendor":"10de","device":"2c05","root_name":"Slot-2","enclosure_name":"Box B","note":"","needs_setup":true}]' ;;
*" --check "*)
  echo '{"python":"stub","checks":[{"id":"card","ok":false,"detail":"2 TinyGPU cards attached: 746710de2c05aaaa; 746710de2c05bbbb","fix":"only the first card can be used with this TinyGPU.app (it serves one card): unplug the others"}]}' ;;
*) exit 2 ;;
esac
EOF
chmod +x "$SCRATCH/python"
export EMFDTD_TINYGPU_PYTHON="$SCRATCH/python" EMFDTD_TINYGPU_CACHE="$SCRATCH/cache"
fail() { echo "cli_card_check: $*" >&2; exit 1; }

# 1. each card's own setup state, text and JSON
"$EMFDTD" --list-devices --backend tinygpu > "$SCRATCH/list.txt"
grep -q "uuid 746710de2c05aaaa .*arch sm_120  on Slot-0 (Box A)" "$SCRATCH/list.txt" || fail "card A's row: $(cat "$SCRATCH/list.txt")"
grep -q "uuid 746710de2c05bbbb .*needs setup: scripts/tinygpu/setup.sh --card 746710de2c05bbbb" "$SCRATCH/list.txt" ||
  fail "card B's row: $(cat "$SCRATCH/list.txt")"
"$EMFDTD" --list-devices --backend tinygpu --json > "$SCRATCH/list.json"
grep -q '"needs_setup": true' "$SCRATCH/list.json" && grep -q '"arch": "sm_120"' "$SCRATCH/list.json" ||
  fail "the JSON rows: $(cat "$SCRATCH/list.json")"

# 2. an ambiguous prefix: exit 2, both uuids named, no helper started
set +e
"$EMFDTD" "$BOARD" --gpu --device 7467 --project-dir "$SCRATCH/project" > "$SCRATCH/run.out" 2> "$SCRATCH/run.err"
code=$?
"$EMFDTD" "$BOARD" --gpu --device 7467 --project-dir "$SCRATCH/project" --json > "$SCRATCH/run.json" 2> /dev/null
jcode=$?
"$EMFDTD" --tinygpu-check --json > "$SCRATCH/check.json" 2> /dev/null
ccode=$?
set -e
[ "$code" = 2 ] || fail "an ambiguous --device exited $code, not 2: $(cat "$SCRATCH/run.err")"
grep -q "matches 2 TinyGPU cards" "$SCRATCH/run.err" && grep -q 746710de2c05aaaa "$SCRATCH/run.err" &&
  grep -q 746710de2c05bbbb "$SCRATCH/run.err" || fail "the refusal does not name both cards: $(cat "$SCRATCH/run.err")"
[ "$jcode" = 2 ] && grep -q '"error"' "$SCRATCH/run.json" && grep -q 746710de2c05bbbb "$SCRATCH/run.json" ||
  fail "the --json refusal ($jcode): $(cat "$SCRATCH/run.json")"
[ ! -e "$SCRATCH/served" ] || fail "a helper was started: $(cat "$SCRATCH/served")"

# 3. the helper's "more than one card" failure reaches --tinygpu-check (exit 1)
[ "$ccode" = 1 ] && grep -q "only the first card can be used" "$SCRATCH/check.json" ||
  fail "--tinygpu-check ($ccode): $(cat "$SCRATCH/check.json")"
echo "cli_card_check: ok"
