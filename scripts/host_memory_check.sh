#!/bin/sh
# The host memory decision end to end (out/resource-audit-20261228/REPORT.md, 2.1): a CPU run larger than the
# machine's memory is refused by the command line (exit 1, as the device memory refusal; both figures named,
# no solver built) and by the window's Run button (the status line a screen reader is told), a run between
# available and total memory is only warned about, and host_memory_check = warn starts the refused run. The
# machine's RAM is the test aid EMFDTD_TEST_HOST_RAM="TOTAL,AVAILABLE" (bytes, apps/emfdtd/main.cpp), so this
# runs the same on any machine. Every run sees a scratch HOME and configuration folder, never the person's own:
# host_memory_check is a machine key a headless run reads from the person's preferences.json, so a computer where
# it is warn would pass the refused run (the review of PR #20). No GPU. Usage:
#   scripts/host_memory_check.sh PATH/TO/emfdtd SCRATCH_DIR
set -eu
EMFDTD=${1:?path to emfdtd}
SCRATCH=${2:?scratch folder}
rm -rf "$SCRATCH"
mkdir -p "$SCRATCH/project" "$SCRATCH/home" "$SCRATCH/config"
HOME="$SCRATCH/home"
XDG_CONFIG_HOME="$SCRATCH/config" # app::userConfigDir reads it first, on every system
export HOME XDG_CONFIG_HOME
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
# run RAM NAME extra-args...: the command line on the board, small and cut short, on a machine said to have RAM
# ("TOTAL,AVAILABLE" bytes, through env so it reaches the program in any shell); output in NAME.log, status in $code
run() {
  ram=$1; name=$2; shift 2
  set +e
  env EMFDTD_TEST_HOST_RAM="$ram" "$EMFDTD" "$SCRATCH/board.json" --project-dir "$SCRATCH/project" --profile wifi \
    --cpu --set boundary_distance_wavelengths=0.05 --set refine_copper_edges_mm=0 --set max_steps=100 "$@" \
    >"$SCRATCH/$name.log" 2>&1
  code=$?
  set -e
}
MIB=1048576
GIB=1073741824
TOO_LARGE="too large for this computer: this run needs about .* GiB of host memory at its peak and this computer has"

# 1 MiB in all: not started, before any solver is built, with both figures and the setting that lets it run
run "$MIB,$MIB" refused
[ "$code" = 1 ] ||
  fail "a run larger than the machine exited $code, not 1 (a failed run, docs/cli-json.md; see $SCRATCH/refused.log)"
grep -q "$TOO_LARGE 0.0 GiB in all" "$SCRATCH/refused.log" || fail "the refusal does not name both figures"
grep -q "host_memory_check" "$SCRATCH/refused.log" || fail "the refusal does not name the setting"
! grep -q "^backend:" "$SCRATCH/refused.log" || fail "the refused run went on to choose a solver"

# a dry run says the same and still exits 0: it builds nothing (a farm submission makes one first)
run "$MIB,$MIB" dry --dry-run
[ "$code" = 0 ] || fail "a dry run exited $code"
grep -q "^$TOO_LARGE" "$SCRATCH/dry.log" || fail "the dry run does not say the run is too large"

# 64 GiB in all, 1 MiB available: a warning, and the run goes on (available memory moves with other programs)
run "$((64 * GIB)),$MIB" warned
[ "$code" = 0 ] || fail "a run below the total but above what is available exited $code (see $SCRATCH/warned.log)"
grep -q "^warning: this run needs about .* GiB is available now" "$SCRATCH/warned.log" ||
  fail "the run above what is available was not warned about"

# the override: host_memory_check = warn starts the run larger than the machine, with a warning
run "$MIB,$MIB" override --set host_memory_check=warn
[ "$code" = 0 ] || fail "host_memory_check = warn did not let the run start (exit $code; see $SCRATCH/override.log)"
grep -q "^warning: .* in all; it runs because host_memory_check is warn" "$SCRATCH/override.log" ||
  fail "the overridden run does not say why it runs"

# a fresh run with a checkpoint folder is charged what writing checkpoints costs (streamed: nothing on the CPU),
# not what a resume costs: on a machine between the two needs it runs (89be88c refused it, the review of PR #20)
env EMFDTD_TEST_HOST_RAM="$((64 * GIB)),$((64 * GIB))" "$EMFDTD" "$SCRATCH/board.json" --project-dir "$SCRATCH/project" \
  --profile wifi --cpu --set boundary_distance_wavelengths=0.05 --set refine_copper_edges_mm=0 --dry-run --json \
  >"$SCRATCH/json.log" 2>/dev/null || fail "the dry run for the JSON estimate failed"
NEEDS=$("${PYTHON:-python3}" -I -c 'import json, sys
h = json.load(open(sys.argv[1]))["estimate"]["host_bytes"]
base = 0.5 * 1024 ** 3  # the process own base, as app::hostMemoryVerdict adds it
print(int(base + h["cpu"] + h["checkpoint_cpu"] / 2))' "$SCRATCH/json.log" 2>/dev/null) ||
  fail "no host_bytes in the dry run's JSON (see $SCRATCH/json.log)"
mkdir -p "$SCRATCH/ckpt"
run "$NEEDS,$NEEDS" fresh_ckpt --checkpoint-dir "$SCRATCH/ckpt"
[ "$code" = 0 ] || fail "a fresh run with a checkpoint folder was charged the resume (exit $code; $SCRATCH/fresh_ckpt.log)"

# the same override saved in the person's preferences (here the scratch one) reaches a headless run too: the
# machine key this check must keep away from the real preferences file
mkdir -p "$XDG_CONFIG_HOME/kicad-em-fdtd"
printf '%s\n' '{"format": "kicad-em-fdtd.preferences", "version": 1, "values": {"host_memory_check": "warn"}}' \
  >"$XDG_CONFIG_HOME/kicad-em-fdtd/preferences.json"
run "$MIB,$MIB" prefs
[ "$code" = 0 ] || fail "host_memory_check = warn in the preferences did not let the run start (exit $code)"
rm "$XDG_CONFIG_HOME/kicad-em-fdtd/preferences.json"

# the window, on a 1 MiB machine and an empty farm folder (the farm client is off, so Run solves here): Run is held
# back with the refusal as its status, read out to a screen reader, and the estimate says it too
mkdir -p "$SCRATCH/farm"
set +e
env EMFDTD_FARM_HOME="$SCRATCH/farm" EMFDTD_TEST_HOST_RAM="$MIB,$MIB" "$EMFDTD" "$SCRATCH/board.json" \
  --project-dir "$SCRATCH/project" --profile wifi --cpu --set boundary_distance_wavelengths=0.05 \
  --set refine_copper_edges_mm=0 --ui-tab Preview --ui-size 720x520 --ui-screenshot "$SCRATCH/window.png" \
  --ui-a11y-dump "$SCRATCH/window.txt" >"$SCRATCH/window.log" 2>&1
code=$?
set -e
[ "$code" = 0 ] || fail "the window screenshot exited $code (see $SCRATCH/window.log)"
grep -q "^ *status \"$TOO_LARGE" "$SCRATCH/window.txt" ||
  fail "the window's run status is not the refusal (see $SCRATCH/window.txt)"
grep -q "^ *text \"$TOO_LARGE" "$SCRATCH/window.txt" ||
  fail "the window's estimate does not say the run is too large (see $SCRATCH/window.txt)"
echo "host_memory_check: ok"
