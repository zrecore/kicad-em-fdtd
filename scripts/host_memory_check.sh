#!/bin/sh
# The host memory decision end to end (out/resource-audit-20261228/REPORT.md, 2.1): a CPU run larger than the
# machine's memory is refused by the command line (exit 1, as the device memory refusal; both figures named,
# no solver built) and by the window's Run button (the status line a screen reader is told), a run between
# available and total memory is only warned about, and host_memory_check = warn starts the refused run. The
# machine's RAM is the test aid
# EMFDTD_TEST_HOST_RAM="TOTAL,AVAILABLE" (bytes, apps/emfdtd/main.cpp), so this runs the same on any machine.
# No GPU. Usage:
#   scripts/host_memory_check.sh PATH/TO/emfdtd SCRATCH_DIR
set -eu
EMFDTD=${1:?path to emfdtd}
SCRATCH=${2:?scratch folder}
rm -rf "$SCRATCH"
mkdir -p "$SCRATCH/project"
# a 10 mm board with a 50 ohm port: a small grid, so the run that is let through ends in moments
cat > "$SCRATCH/board.json" <<'EOF'
{"format":"kicad-em-fdtd.snapshot","version":1,"board":{"name":"memory"},
 "outline":[[0,0],[0.01,0],[0.01,0.01],[0,0.01]],
 "stackup":[{"name":"F.Cu","kind":"copper"},
            {"name":"core","kind":"dielectric","thickness":0.0008,"epsilon_r":4.4,"loss_tangent":0.0}],
 "copper":[{"layer":"F.Cu","owner":"","net":"A","polygon":[[0.0012,0.0012],[0.0029,0.0012],[0.0029,0.0088],[0.0012,0.0088]]},
           {"layer":"F.Cu","owner":"","net":"B","polygon":[[0.0051,0.0012],[0.0088,0.0012],[0.0088,0.0088],[0.0051,0.0088]]}],
 "vias":[],"components":[],
 "ports":[{"name":"P1","layer":"F.Cu","a":[0.003,0.004],"b":[0.005,0.004],"width":0.0022,"impedance":50}]}
EOF
fail() { echo "host_memory_check: $1" >&2; exit 1; }
# run NAME extra-args...: the command line on the board, small and cut short; output in NAME.log, status in $code
run() {
  name=$1; shift
  set +e
  "$EMFDTD" "$SCRATCH/board.json" --project-dir "$SCRATCH/project" --profile wifi --cpu \
    --set boundary_distance_wavelengths=0.05 --set refine_copper_edges_mm=0 --set max_steps=100 "$@" \
    >"$SCRATCH/$name.log" 2>&1
  code=$?
  set -e
}
MIB=1048576
GIB=1073741824

# 1 MiB in all: refused before any solver is built, with both figures and the setting that lets it run
EMFDTD_TEST_HOST_RAM="$MIB,$MIB" run refused
[ "$code" = 1 ] || fail "a run larger than the machine exited $code, not 1, the error exit of the device memory refusal too (see $SCRATCH/refused.log)"
grep -q "refused: this run needs about .* GiB of host memory at its peak and this computer has 0.0 GiB in all" \
  "$SCRATCH/refused.log" || fail "the refusal does not name both figures"
grep -q "host_memory_check" "$SCRATCH/refused.log" || fail "the refusal does not name the setting"
! grep -q "^backend:" "$SCRATCH/refused.log" || fail "the refused run went on to choose a solver"

# a dry run says the same and still exits 0: it builds nothing (a farm submission makes one first)
EMFDTD_TEST_HOST_RAM="$MIB,$MIB" run dry --dry-run
[ "$code" = 0 ] || fail "a dry run exited $code"
grep -q "^refused: " "$SCRATCH/dry.log" || fail "the dry run does not show the refusal"

# 64 GiB in all, 1 MiB available: a warning, and the run goes on (available memory moves with other programs)
EMFDTD_TEST_HOST_RAM="$((64 * GIB)),$MIB" run warned
[ "$code" = 0 ] || fail "a run below the total but above what is available exited $code (see $SCRATCH/warned.log)"
grep -q "^warning: this run needs about .* GiB is available now" "$SCRATCH/warned.log" ||
  fail "the run above what is available was not warned about"

# the override: host_memory_check = warn starts the run larger than the machine, with a warning
EMFDTD_TEST_HOST_RAM="$MIB,$MIB" run override --set host_memory_check=warn
[ "$code" = 0 ] || fail "host_memory_check = warn did not let the run start (exit $code; see $SCRATCH/override.log)"
grep -q "^warning: .* in all; it runs because host_memory_check is warn" "$SCRATCH/override.log" ||
  fail "the overridden run does not say why it runs"

# window FARM_HOME NAME: a screenshot of the Preview tab on the board said to be on a 1 MiB machine, with the farm
# folder FARM_HOME (an empty one: the farm client is off, so Run solves here); its tree in NAME.txt
window() {
  set +e
  EMFDTD_FARM_HOME="$1" EMFDTD_TEST_HOST_RAM="$MIB,$MIB" "$EMFDTD" "$SCRATCH/board.json" \
    --project-dir "$SCRATCH/project" --profile wifi --cpu --set boundary_distance_wavelengths=0.05 \
    --set refine_copper_edges_mm=0 --ui-tab Preview --ui-size 720x520 --ui-screenshot "$SCRATCH/$2.png" \
    --ui-a11y-dump "$SCRATCH/$2.txt" >"$SCRATCH/$2.log" 2>&1
  code=$?
  set -e
  [ "$code" = 0 ] || fail "the window screenshot exited $code (see $SCRATCH/$2.log)"
}
# the Run button is held back with the refusal as its status, read out to a screen reader, and the estimate says it
mkdir -p "$SCRATCH/farm"
window "$SCRATCH/farm" window
grep -q '^ *status "refused: this run needs about' "$SCRATCH/window.txt" ||
  fail "the window's run status is not the refusal (see $SCRATCH/window.txt)"
grep -q '^ *text "refused: this run needs about' "$SCRATCH/window.txt" ||
  fail "the window's estimate does not say the run is refused (see $SCRATCH/window.txt)"
echo "host_memory_check: ok"
