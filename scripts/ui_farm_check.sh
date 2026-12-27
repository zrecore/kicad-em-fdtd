#!/bin/sh
# The Farm tab and the "Run on" choice against a stand-in for the farm tool (tests/farm_stub/farm_ui_stub.sh):
# at 720x520 they must render, every control must have a name (emfdtd exits 1 otherwise), and the jobs, progress
# bars, elapsed time, Fetch button, members and the Run-on choice must be in what a screen reader is told. Also the
# two-step confirmation when a role is turned on, the cap on the jobs list, and showing a fetched result.
#   scripts/ui_farm_check.sh [path/to/emfdtd]
set -eu
cd "$(dirname "$0")/.."
BIN=${1:-build/release/apps/emfdtd/emfdtd}
OUT=out/ui-farm
rm -rf "$OUT/farm-home" "$OUT/project"
mkdir -p "$OUT/project" "$OUT/farm-home"
python3 plugin/tools/make_patch_snapshot.py "$OUT/patch.json" >/dev/null
export EMFDTD_UI_FONT=builtin # click positions below were measured with the built-in font
export EMFDTD_FARM_COMMAND="$PWD/tests/farm_stub/farm_ui_stub.sh"
# The window reads the client role from the farm folder (no tool run) to decide whether to offer "Run on".
export EMFDTD_FARM_HOME="$PWD/$OUT/farm-home"
echo '{"enabled":{"coordinator":true,"worker":false,"client":true}}' > "$OUT/farm-home/farm.json"
run() { # name tab size extra-args...
  name=$1; tab=$2; size=$3; shift 3
  "$BIN" "$OUT/patch.json" --project-dir "$OUT/project" --profile wifi --set mesh_preset=coarse --cpu \
    --ui-tab "$tab" --ui-size "$size" --ui-screenshot "$OUT/$name.png" --ui-a11y-dump "$OUT/$name.txt" "$@" >/dev/null
}
need() { # file pattern what
  grep -q "$2" "$OUT/$1.txt" || { echo "ui_farm_check: missing in the accessibility dump of $1: $3" >&2; exit 1; }
}
run farm Farm 720x1100
need farm 'tab "Farm"' "the Farm tab"
need farm 'checkbox \[x\] "Coordinator"' "role switches"
need farm 'checkbox \[ \] "Worker"' "role switches"
need farm 'progressbar "Progress of nd_med_01-on-RTX" = "about 37 %"' "a progress bar"
need farm 'text "nd_med_01-on-RTX: running on win-egpu for 6 min"' "elapsed time"
need farm 'button "Cancel nd_med_01-on-RTX"' "Cancel"
need farm 'text "step 41200, 312 s so far"' "phase text"
need farm 'text "Solved on win-egpu (NVIDIA GeForce RTX 4060 Ti)."' "where a done job ran"
need farm 'button "Fetch and open the results of patch-farm-1"' "the Fetch button"
need farm 'button "Revoke worker:win-egpu"' "Revoke"
need farm 'textinput "Name of the new device"' "the invitation form"
# This computer's GPU (coordinator only): off but available shows the button, a click asks first, on shows state
# and Stop, unavailable shows why.
need farm 'group "This computer.s GPU"' "the section for this computer's GPU"
need farm 'button "Also use this computer.s GPU for the farm"' "the one-click option"
run local_confirm Farm 720x1100 --ui-click 150,427
need local_confirm 'button "Use this GPU"' "the confirmation for this computer's GPU"
need local_confirm 'button "Keep it off"' "the confirmation for this computer's GPU"
(EMFDTD_FARM_STUB_LOCAL=on; export EMFDTD_FARM_STUB_LOCAL; run local_on Farm 720x1100)
need local_on 'Apple M1 Pro is offered to the farm. The Agent section below starts and stops it.' "the enabled state (the Agent section shows the process state)"
need local_on 'button "Stop using this computer.s GPU"' "the Stop button"
(EMFDTD_FARM_STUB_LOCAL=unavailable; export EMFDTD_FARM_STUB_LOCAL; run local_unavailable Farm 720x1100)
need local_unavailable 'no Vulkan GPU that the solver can use' "why this computer's GPU cannot be offered"
if grep -q 'button "Also use this computer' "$OUT/local_unavailable.txt"; then echo "ui_farm_check: the button is shown although the GPU is unavailable" >&2; exit 1; fi
# The Agent section (worker role on; the stand-in's status says so with EMFDTD_FARM_STUB_WORKER_JSON). The role off
# shows none. Each state, the confirmation before stopping a busy agent, Start held back with the reason when a
# doctor check fails, and the checks and the log behind their buttons.
if grep -q 'group "Agent"' "$OUT/farm.txt"; then echo "ui_farm_check: the Agent section is shown with the worker role off" >&2; exit 1; fi
agent() { # name state extra-args...
  name=$1; state=$2; shift 2
  (EMFDTD_FARM_STUB_WORKER_JSON=true; EMFDTD_FARM_STUB_AGENT=$state; export EMFDTD_FARM_STUB_WORKER_JSON EMFDTD_FARM_STUB_AGENT
   run "$name" Farm 720x1100 "$@")
}
agent agent_stopped stopped
need agent_stopped 'group "Agent"' "the Agent section"
need agent_stopped 'text "Stopped."' "the stopped state"
need agent_stopped 'button "Start"' "Start"
need agent_stopped 'button "Show checks"' "the checks button"
need agent_stopped 'button "Show log"' "the log button"
agent agent_running running
need agent_running 'text "Running, connecting to the coordinator..."' "running, not yet connected"
need agent_running 'text "Last error: connection refused, retrying"' "the agent's last error"
agent agent_connected connected
need agent_connected 'text "Running, connected to 192.0.2.1:7420."' "connected"
agent agent_busy busy
need agent_busy 'text "Job 9cf37054 on Apple M1 Pro: step 41200, 312 s so far"' "the job the agent is running"
agent agent_busy_stop busy --ui-click 88,527 # Stop while a job runs: it asks first
need agent_busy_stop 'text "A job is running on this GPU; stopping cancels it and it goes back to the queue."' "the confirmation"
need agent_busy_stop 'button "Stop anyway"' "the confirmation"
need agent_busy_stop 'button "Keep it running"' "the confirmation"
agent agent_doctor_fail doctor_fail
need agent_doctor_fail 'text "The solver runs: /stub/emfdtd: No such file or directory. Fix: point `agent configure --solver` at the emfdtd program"' "why Start is held back, and the fix"
agent agent_checks doctor_fail --ui-click 60,571
need agent_checks 'text "FAIL: The solver runs: /stub/emfdtd: No such file or directory"' "the list of checks"
need agent_checks 'text "ok: Python has TLS 1.3: OpenSSL 3.5"' "the list of checks"
agent agent_log connected --ui-click 148,533
need agent_log 'connected as worker:mac-m1' "the agent's log"
agent agent_big_text busy --set text_scale=150% # the section at 150 % text: every control still has a name
need agent_big_text 'button "Restart"' "Restart at 150 % text"
(EMFDTD_FARM_STUB_MANY=25; export EMFDTD_FARM_STUB_MANY; run farm_many Farm 720x520) # a subshell: the variable must not leak
need farm_many 'older finished jobs are not listed' "the cap on the jobs list"
run farm_confirm Farm 720x700 --ui-click 20,229 # the Worker checkbox
need farm_confirm 'button "Turn on"' "a confirmation step"
need farm_confirm 'button "Keep it off"' "a confirmation step"
# Clicking "Fetch and open" on the done job: the tool fetches into <project>/em-fdtd/results/run-farm-<id8> and the
# window shows the S11 and says it came from the farm.
run fetch_click Farm 720x1100 --ui-click 70,777
need fetch_click 'Fetched from the farm' "the window shows a fetched farm result"
[ -f "$OUT/project/em-fdtd/results/run-farm-d0d0d0d0/s11.s1p" ] || { echo "ui_farm_check: the results were not fetched into the project's results folder" >&2; exit 1; }
run preview Preview 720x520
need preview 'combobox "Where the run goes" = "this GPU"' "the Run-on choice (default this GPU)"
need preview 'button "Run simulation"' "the Run button"
echo '{"run_on":"farm"}' > "$OUT/farm-home/window.json"
run preview_farm Preview 720x520
need preview_farm 'combobox "Where the run goes" = "the farm"' "the Run-on choice remembered as the farm"
need preview_farm 'button "Run on the farm"' "the Run button names where it goes"
echo '{"run_on":"farm-cpu"}' > "$OUT/farm-home/window.json"
run preview_farm_cpu Preview 720x520
need preview_farm_cpu 'combobox "Where the run goes" = "a farm CPU"' "the Run-on choice remembered as a farm CPU"
need preview_farm_cpu 'button "Run on the farm"' "the Run button names where it goes"
# The wideband dielectric runs on the CPU, Vulkan and TinyGPU (2026-12-26), so neither a farm CPU slot nor the
# farm's GPUs block it: Run stays enabled with no refusal for both (a worker whose pinned solver predates the GPU
# path fails the job with its own refusal; docs/ux.md).
run preview_farm_cpu_wb Preview 720x520 --set dielectric_model=wideband
if grep -q "dielectric_model = wideband does not run" "$OUT/preview_farm_cpu_wb.txt"; then
  echo "ui_farm_check: a wideband run to a farm CPU was refused" >&2; exit 1
fi
need preview_farm_cpu_wb 'button "Run on the farm"' "Run on the farm offered for a wideband run to a farm CPU"
echo '{"run_on":"farm"}' > "$OUT/farm-home/window.json"
run preview_farm_wb Preview 720x520 --set dielectric_model=wideband
if grep -q "dielectric_model = wideband does not run" "$OUT/preview_farm_wb.txt"; then
  echo "ui_farm_check: a wideband run to the farm's GPUs was refused" >&2; exit 1
fi
need preview_farm_wb 'button "Run on the farm"' "Run on the farm offered for a wideband run to the farm's GPUs"
need preview_farm_wb 'status "Ready."' "no blocked reason for a wideband run to the farm's GPUs"
rm -f "$OUT/farm-home/window.json"
# A worker's CPU slot (docs/farm.md): the device row, a CPU run and a finished dry run, and the Agent section.
(EMFDTD_FARM_STUB_CPU=1; export EMFDTD_FARM_STUB_CPU; run farm_cpu Farm 720x1400)
need farm_cpu 'text "win-egpu: CPU slot (CPU (16 threads)), idle, 80 Mcells/s"' "a CPU slot in the device list"
need farm_cpu 'box-control (on a CPU)' "a CPU run in the jobs list"
need farm_cpu "Checked on win-egpu's CPU" "a finished dry run, with no S11 to open"
(EMFDTD_FARM_STUB_WORKER_JSON=true; EMFDTD_FARM_STUB_AGENT=cpu_slot; export EMFDTD_FARM_STUB_WORKER_JSON EMFDTD_FARM_STUB_AGENT
 run agent_cpu_slot Farm 720x1400)
need agent_cpu_slot "This computer's CPU is also offered to the farm" "the Agent section names the CPU slot"
# A worker that offers an eGPU through TinyGPU beside its Apple GPU (docs/tinygpu.md): each row names its backend,
# at the smallest window size (the rows wrap, nothing runs off the edge).
(EMFDTD_FARM_STUB_TINYGPU=1; export EMFDTD_FARM_STUB_TINYGPU; run farm_tinygpu Farm 720x520)
need farm_tinygpu 'text "mac-studio: NVIDIA AD106 (TinyGPU), TinyGPU eGPU, busy, 3075 Mcells/s"' "an eGPU row with its backend"
need farm_tinygpu 'text "mac-studio: Apple M1 Pro, Vulkan, idle, 1200 Mcells/s"' "a Vulkan row with its backend"
# An eGPU its worker stood down (it failed to open twice in a row): the row says so and how to re-enable it.
(EMFDTD_FARM_STUB_TINYGPU=stood; export EMFDTD_FARM_STUB_TINYGPU; run farm_tinygpu_down Farm 720x520)
need farm_tinygpu_down 'Stood down: failed to open 2 times in a row' "a stood-down eGPU's reason"
need farm_tinygpu_down 'agent configure --enable-device 746710de2803abcd' "how to re-enable a stood-down eGPU"
# A fetched farm result shows its S11 and says where it came from.
mkdir -p "$OUT/fetched"
printf '# Hz S RI R 50\n2.4e9 -0.3 0.1\n2.45e9 -0.4 0.2\n2.5e9 -0.5 0.2\n' > "$OUT/fetched/s11.s1p"
run fetched "S11 plot" 720x520 --ui-farm-result "$OUT/fetched"
need fetched 'Fetched from the farm' "the farm-result status"
echo "ui_farm_check: ok"
