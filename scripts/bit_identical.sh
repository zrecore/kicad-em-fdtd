#!/usr/bin/env bash
# Are two solver binaries bit-identical in what they compute? Runs the same small public cases on both and compares,
# byte for byte, the S11 file, mesh.json and every file of fields/: the far-field recording ntff_time.f16 ends
# with the port voltage, source and strip voltage histories as doubles, so a one-bit change in the run shows. A change
# meant to leave the numbers alone (memory, speed, instruments) must pass this against the pinned build before it is
# merged (docs/PLAN.md, "Gate").
# Usage: scripts/bit_identical.sh OLD_BIN NEW_BIN OUT_DIR [--gpu|--gpu-only]
#   OUT_DIR must not exist (a new folder per comparison). --gpu runs the GPU cases too, --gpu-only only them: both
#   only under the GPU lock.
#   Run OLD_BIN against itself first: if that differs, the comparison proves nothing.
# Exit 0 identical, 1 a difference (named), 2 a usage or run error.
set -euo pipefail

if [ $# -lt 3 ]; then
  sed -n '2,9p' "$0" >&2
  exit 2
fi
OLD=$1 NEW=$2 OUT=$3
GPU=${4:-}
ROOT=$(cd "$(dirname "$0")/.." && pwd)
if [ -e "$OUT" ]; then
  echo "bit_identical: $OUT exists; give a new folder" >&2
  exit 2
fi
mkdir -p "$OUT"

# Each case: name, sample (synthetic boards in tests/data/bit_identical/, so the script runs on a fresh clone),
# then the extra flags. The grid is coarse so a CPU run takes seconds, and max_steps is long
# enough for the pulse to cross the board into the CPML and back to the ports (psi and the port terms both act).
COMMON=(--set cells_per_wavelength=20 --set refine_copper_edges_mm=0 --set max_steps=3000
        --keep-fields --far-field record)
CASES=(
  "patch|patch_2g45.json|"
  "parts_slab|parts_demo.json|--set copper_model=slab --set copper_outer_um=35"
  "two_port_wide|microstrip_matched.json|"
  "port_pads|port_pads.json|" # the only in-plane driven port (the port strip check runs on it, 2026-12-25)
)

# run_case BIN TAG NAME SAMPLE BACKEND FLAGS...: one run into OUT/TAG/NAME-BACKEND; prints the run folder.
run_case() {
  local bin=$1 tag=$2 name=$3 sample=$4 backend=$5
  shift 5
  local dir="$OUT/$tag/$name-$backend"
  mkdir -p "$dir"
  cp "$ROOT/tests/data/bit_identical/$sample" "$dir/board.json"
  local extra=()
  [ "$backend" = cpu ] && extra=(--cpu)
  if ! "$bin" "$dir/board.json" "${COMMON[@]}" "$@" ${extra[@]+"${extra[@]}"} --json >"$dir/run.json" \
    2>"$dir/run.err"; then
    echo "bit_identical: $tag $name $backend failed (see $dir/run.err)" >&2
    exit 2
  fi
  "${PYTHON:-python3}" -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["results_dir"])' "$dir/run.json"
}

# The recording's header holds the box plan as raw structs whose padding bytes are not set, so two runs of one binary
# differ there (found 2026-12-13); compare from the end of the header (magic, version, body length, body).
SAME_AFTER_HEADER='
import struct, sys
a, b = (open(p, "rb").read() for p in sys.argv[1:3])
end = 16 + struct.unpack_from("<Q", a, 8)[0]
sys.exit(0 if len(a) == len(b) and a[end:] == b[end:] else 1)'

status=0
case "$GPU" in
  --gpu) backends=(cpu gpu) ;;
  --gpu-only) backends=(gpu) ;;
  *) backends=(cpu) ;;
esac
for c in "${CASES[@]}"; do
  IFS='|' read -r name sample flags <<<"$c"
  for b in "${backends[@]}"; do
    # shellcheck disable=SC2086  # flags is a list of words on purpose
    a=$(run_case "$OLD" old "$name" "$sample" "$b" $flags)
    # shellcheck disable=SC2086
    n=$(run_case "$NEW" new "$name" "$sample" "$b" $flags)
    files=(s11.s1p mesh.json)
    for f in "$a"/fields/*; do files+=("fields/$(basename "$f")"); done
    for f in "${files[@]}"; do
      if [ ! -f "$a/$f" ] || [ ! -f "$n/$f" ]; then
        echo "MISSING $name $b: $f"
        status=1
      elif [ "$(basename "$f")" = ntff_time.f16 ] && "${PYTHON:-python3}" -I -c "$SAME_AFTER_HEADER" "$a/$f" "$n/$f"; then
        echo "same    $name $b: $f (after its header)"
      elif cmp -s "$a/$f" "$n/$f"; then
        echo "same    $name $b: $f"
      else
        echo "DIFFER  $name $b: $f"
        status=1
      fi
    done
    sa=$(grep '^steps:' "$a/summary.txt" | cut -d, -f1) sn=$(grep '^steps:' "$n/summary.txt" | cut -d, -f1)
    if [ "$sa" = "$sn" ]; then echo "same    $name $b: $sa"; else echo "DIFFER  $name $b: $sa vs $sn"; status=1; fi
  done
done
[ $status -eq 0 ] && echo "bit_identical: identical" || echo "bit_identical: DIFFERENT"
exit $status
