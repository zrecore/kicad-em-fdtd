#!/bin/sh
# End-to-end check of `emfdtd --json` against the built binary (docs/cli-json.md): the list commands, a saved
# run folder made in the scratch folder, and the error documents. No GPU, no window. Usage:
#   scripts/cli_json_check.sh PATH/TO/emfdtd SCRATCH_DIR
# PYTHON names the Python to use (default python3; ctest sets it on Windows, where python3 is a Store stub).
# Needs the repository's plugin/src (the farm's own --build-info reader, farm/solver_rev.py; standard library only).
set -eu
EMFDTD=${1:?path to emfdtd}
SCRATCH=${2:?scratch folder}
ROOT=$(cd "$(dirname "$0")/.." && pwd)
rm -rf "$SCRATCH"
mkdir -p "$SCRATCH/run" "$SCRATCH/grant"
# a small synthetic board for the dry runs below (tests/data/bit_identical: public, in every clone)
cp "$ROOT/tests/data/bit_identical/patch_2g45.json" "$SCRATCH/grant/board.json"
cat > "$SCRATCH/run/summary.txt" <<'EOF'
kicad-em-fdtd run summary
board: fixture
profile: wifi / Wi-Fi 2.4 GHz [verified]
grid: 10 x 10 x 10 cells, smallest cell 0.5 mm
steps: 100, dt 1 ps, backend CPU
changed from default: mesh_preset
note: fixture
card sensors: P-state P0 at the open; peak 104.7 W average power (the card firmware's own figures)
EOF
cat > "$SCRATCH/run/s11.s1p" <<'EOF'
! fixture
# Hz S RI R 50
2.0e9 -0.5 0
2.2e9 -0.2 0
2.4e9 -0.1 0
2.6e9 -0.3 0
2.8e9 -0.6 0
EOF
# the repository, for the farm's own reader of --build-info (a path as ctest passed the script, which Windows'
# Python also reads)
ROOT=$(dirname "$0")/..
EMFDTD="$EMFDTD" SCRATCH="$SCRATCH" ROOT="$ROOT" "${PYTHON:-python3}" -I - <<'EOF'
import json, os, subprocess, sys

exe, scratch = os.environ["EMFDTD"], os.environ["SCRATCH"]

def run(*args, code=0):
    p = subprocess.run([exe, *args], capture_output=True, text=True)
    assert code is None or p.returncode == code, (args, p.returncode, p.stderr)
    doc = json.loads(p.stdout)  # stdout is exactly one document
    assert doc["schema"] == 1 and doc["tool"] == "emfdtd" and doc["version"], doc
    return doc

settings = run("--list-settings", "--json")["settings"]
text = subprocess.run([exe, "--list-settings"], capture_output=True, text=True, check=True).stdout
assert len(settings) == len(text.strip().splitlines()), "one JSON entry per text line"
assert all("key" in s and "kind" in s and "default" in s for s in settings)

# A machine with no Vulkan loader (CI) answers with an error document: still exactly one JSON document.
doc = run("--list-devices", "--json", code=None)
assert isinstance(doc.get("devices"), list) or "error" in doc, doc

info = run("--run-info", os.path.join(scratch, "run"), "--json", "--s11")
assert info["board"] == "fixture" and info["steps"] == 100 and info["backend"] == "cpu"
s = info["s11"]
assert s["points"] == 5 and len(s["table"]) == 5
assert abs(s["best"]["freq_hz"] - 2.4e9) < 1 and abs(s["best"]["db"] + 20.0) < 1e-6
assert s["band_10db"] is None or s["band_10db"]["low_hz"] < 2.4e9 < s["band_10db"]["high_hz"]

# The build identity a farm checks (scripts/solver_rev_check.py): the first line is rev (12 hex or unknown) and
# dirty, exactly as before (the farm's regex reads it per line: farm/solver_rev.py, BUILD_INFO); the second names
# the exit statuses a caller may act on (65 checkpoint refused, 73 no disk room, 75 paused, 77 card guard), the
# third the TinyGPU card lines it prints (card_lines=open,closed), and nothing follows.
import re
out = subprocess.run([exe, "--build-info"], capture_output=True, text=True, check=True).stdout
assert re.fullmatch(r"rev=([0-9a-f]{12}|unknown) dirty=[01]\nexits=65,73,75,77\ncard_lines=open,closed\n", out), repr(out)
# the farm's own reader (worker, doctor, solver_rev_check.py) still finds the identity in the two lines
sys.path.insert(0, os.path.join(os.environ["ROOT"], "plugin", "src"))
from emfdtd_plugin.farm.solver_rev import parse_build_info
rev, dirty = parse_build_info(out)
assert rev == out.split()[0][len("rev="):] and dirty == (out.split()[1] == "dirty=1"), (rev, dirty, repr(out))

assert "error" in run("--run-info", os.path.join(scratch, "nope"), "--json", code=1)
assert "error" in run(os.path.join(scratch, "no-such-snapshot.json"), "--json", code=1)

# A CPU-queue grant (EMFDTD_CPU_CORES_GRANTED) below an explicit --threads lowers it and says so in one stderr
# line, while stdout stays one JSON document (the user's decision, 2026-12-29, option A; src/core/parallel.hpp).
# The request is at most this machine's logical processors (a larger one is refused), so a small CI runner works.
n = min(8, os.cpu_count() or 1)
if n >= 2:
    g = min(2, n - 1)
    board = os.path.join(scratch, "grant", "board.json")

    def dry_run(grant):
        """The stderr of a CPU dry run with --threads n under `grant` (None: no grant); stdout must be JSON."""
        env = {k: v for k, v in os.environ.items() if k not in ("EMFDTD_CPU_CORES_GRANTED", "EMFDTD_THREADS")}
        if grant is not None:
            env["EMFDTD_CPU_CORES_GRANTED"] = str(grant)
        p = subprocess.run([exe, board, "--cpu", "--dry-run", "--json", "--threads", str(n)],
                           capture_output=True, text=True, env=env)
        assert p.returncode == 0, (grant, p.returncode, p.stderr)
        doc = json.loads(p.stdout)  # one document, nothing else on stdout
        assert doc["schema"] == 1 and doc["tool"] == "emfdtd", doc
        return p.stderr

    line = (f"CPU threads: --threads asked for {n}, but the CPU queue granted {g} cores "
            f"(EMFDTD_CPU_CORES_GRANTED), so this run uses {g}")
    err = dry_run(g)
    assert line in err.splitlines(), err
    err = dry_run(None)
    assert "CPU threads:" not in err, err
print("cli_json_check: ok")
EOF
