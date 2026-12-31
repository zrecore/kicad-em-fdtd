#!/bin/sh
# Sets up the TinyGPU back end on a Mac (docs/tinygpu.md, Setup): a Python 3.12 venv with tinygrad 0.14.0 by hash,
# tinygrad's TinyGPU.app zip in its download cache (without it tinygrad stops a running TinyGPU server to reinstall
# the app), the kernels compiled once for the card (this opens the card, which also fetches its GSP firmware into
# tinygrad's cache, so later runs work offline), and tinygpu.json, which emfdtd and farm jobs read to find all this.
# It never installs or ships TinyGPU.app (its publisher states no license) and never approves its driver: those two
# steps stay the user's (docs/tinygpu.md, Setup step 1). Safe to run again: each step skips what is done.
#
#   scripts/tinygpu/setup.sh [--venv DIR] [--cache DIR] [--config FILE | --no-config] [--arch sm_89]
#                            [--package DIR] [--python PYTHON3.12] [--skip-compile]
#                            [--card UUID] [--adopt [--from OLD_UUID]] [--override NAME=on|off ...]
#
# --venv     the venv (default ~/emfdtd-tinygpu-venv)          --cache  the kernel cache (default
#            ~/Library/Caches/emfdtd/tinygpu)                    --config the file to write (default
#            ~/Library/Application Support/kicad-em-fdtd/tinygpu.json); --no-config writes none
# --arch     compile for this architecture without opening the card (no card record: --list-devices then
#            shows the card as needing setup)                   --package the folder holding tinygpu_helper
#            (default: this source tree's src/fdtd_tg/py; an installed emfdtd has <prefix>/share/emfdtd/tinygpu)
# --skip-compile  stop before compiling (no Docker needed); the kernels check then fails until it runs
# --card     the card to set up, by its uuid (emfdtd --list-devices); each card has its own record in the cache's
#            devices.json, so one cache serves cards of different architectures (docs/tinygpu.md, "Which card is
#            which"). Without it: the one attached card.
# --adopt    (with --card) the one-time migration of a cache set up before per-card records (2026-12-26): its
#            single record becomes that card's; nothing is compiled and the card is not opened. With --from
#            OLD_UUID: the record kept under OLD_UUID moves to --card instead (a uuid that followed the port: the
#            Intel Mac listed its card as ...cb02 before 2026-12-27, now under its enclosure's uuid; the probe's
#            note names the command; docs/tinygpu.md, "Which card is which")
# --override NAME=on|off  (with --card) the opt-in per-card overrides, all off by default, recorded for that card
#            before the compile step opens it; repeatable. gsp_fw_570_190 and gsp_resident_at_exit: only for an
#            RTX 50 card that fails its TinyGPU gates (docs/tinygpu.md, "Blackwell overrides"); sysmem_flush_page
#            and pcie_link_pin (not on RTX 50), refuse_warm_open and guard_card_access: boot changes from an
#            Intel Mac investigation, tested with fakes only (docs/tinygpu.md, "Boot overrides"); card_sensors:
#            read-only readings of the open card (its P-state at the open and the close); card_power_page:
#            the GSP's shared data page (power, temperature, P-state during runs; on an Intel Mac only with
#            the guard and the flush page, in a test run) (docs/tinygpu.md, "Card sensors"); card_temp_control:
#            the GPU temperature asked of the GSP for the card guard (temperature only; works with
#            gsp_resident_at_exit); guard_unwatched: the last resort for a card with no sensors at all, run
#            without the card guard (refused here with card_power_page or card_temp_control; a card with none
#            of the three is refused before it opens: docs/tinygpu.md, "Card guard");
#            bus_master_off_at_exit (RTX 50 only): bus mastering off at the close even with
#            gsp_resident_at_exit on (stops the IOMMU faults a resident GSP makes after every close; measured on
#            an RTX 5070 Ti, 2026-12-30). Turning gsp_resident_at_exit on (from off) for an RTX 50 card turns it
#            on too, unless this run or the card's record says bus_master_off_at_exit=off; the helper says so.
#            Refused without gsp_resident_at_exit (turning that off needs bus_master_off_at_exit=off too). A record
#            with this switch (even =off) is refused by every build older than it, the farm's pinned solver
#            included: re-pin the solvers before writing it (docs/tinygpu.md, "Blackwell overrides")
# Exit status: 0 ready; 3 a manual step is missing (the message says which); 1 a step failed.
# The card is opened only by the compile step, under emfdtd's own TinyGPU lock (the helper takes it); on a Mac
# where other work shares the GPU lock (CLAUDE.md), run this script under that lock too.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
VENV="$HOME/emfdtd-tinygpu-venv"
CACHE="$HOME/Library/Caches/emfdtd/tinygpu"
CONFIG="$HOME/Library/Application Support/kicad-em-fdtd/tinygpu.json"
ARCH=""
PACKAGE=""
PY312=/opt/homebrew/opt/python@3.12/bin/python3.12
COMPILE=1
CARD=""
ADOPT=0
ADOPT_FROM=""
OVERRIDES=""
while [ $# -gt 0 ]; do
  case "$1" in
  --venv) VENV=$2; shift 2 ;;
  --cache) CACHE=$2; shift 2 ;;
  --config) CONFIG=$2; shift 2 ;;
  --no-config) CONFIG=""; shift ;;
  --arch) ARCH=$2; shift 2 ;;
  --package) PACKAGE=$2; shift 2 ;;
  --python) PY312=$2; shift 2 ;;
  --skip-compile) COMPILE=0; shift ;;
  --card) CARD=$2; shift 2 ;;
  --adopt) ADOPT=1; shift ;;
  --from) ADOPT_FROM=$2; shift 2 ;;
  --override) OVERRIDES="$OVERRIDES --override $2"; shift 2 ;;
  *) echo "setup.sh: unknown option $1 (see the comment at the top of this script)" >&2; exit 2 ;;
  esac
done
say() { echo "tinygpu setup: $*"; }
manual() { echo "tinygpu setup: MANUAL STEP: $*" >&2; exit 3; }

# where the helper package is: this source tree's, or --package (an installed emfdtd's share/emfdtd/tinygpu; the
# script itself is not installed)
if [ -z "$PACKAGE" ]; then
  if [ -d "$HERE/../../src/fdtd_tg/py/tinygpu_helper" ]; then PACKAGE=$(cd "$HERE/../../src/fdtd_tg/py" && pwd)
  else echo "setup.sh: no tinygpu_helper package found; give --package DIR" >&2; exit 1; fi
fi
[ "$(uname -s)" = Darwin ] || { echo "setup.sh: TinyGPU is macOS only" >&2; exit 1; }

# 1. the parts only the user can do (docs/tinygpu.md, Setup step 1)
[ -d /Applications/TinyGPU.app ] || manual "install TinyGPU.app (docs/tinygpu.md, Setup step 1: download the pinned zip, check its signature, copy it to /Applications, run its install)"
systemextensionsctl list 2>/dev/null | grep -i tinygpu | grep -q "\[activated enabled\]" ||
  manual "turn TinyGPU on in System Settings > General > Login Items & Extensions > Driver Extensions"
say "TinyGPU.app and its driver extension: present and enabled"

# 2. the venv with tinygrad 0.14.0 by hash
[ -x "$PY312" ] || manual "install Homebrew's Python 3.12 (brew install python@3.12) or give --python"
if [ ! -x "$VENV/bin/python" ]; then
  say "making the venv $VENV"
  "$PY312" -m venv "$VENV"
fi
"$VENV/bin/python" -m pip install -q --require-hashes -r "$PACKAGE/requirements.txt"
say "tinygrad $("$VENV/bin/python" -c 'import importlib.metadata as m; print(m.version("tinygrad"))') in $VENV"

# Python runs from an empty folder of its own: a folder named tinygrad in the working directory would shadow the
# package (docs/tinygpu.md, Things that bite)
RUN=$(mktemp -d "${TMPDIR:-/tmp}/emfdtd-tinygpu-setup.XXXXXX")
trap 'rmdir "$RUN" 2>/dev/null || true' EXIT
helper() { (cd "$RUN" && PYTHONPATH="$PACKAGE" PYTHONNOUSERSITE=1 "$VENV/bin/python" -m tinygpu_helper "$@"); }

# 3. tinygrad's TinyGPU.app zip, through tinygrad's own fetch (its name and the pinned SHA-256)
# (assigned first: a failed command substitution inside an argument would not stop the script under set -e, and the
# compile below would then open the card without the zip, which is the pkill and reinstall this step prevents)
SEEDED=$(helper --prefetch) || { echo "setup.sh: seeding tinygrad's TinyGPU.app zip failed (see above)" >&2; exit 1; }
say "seeding tinygrad's download cache: $SEEDED"

# 4. the card's record: an adopted pre-2026-12-26 record, or its overrides (both need the card's uuid)
mkdir -p "$CACHE"
if { [ "$ADOPT" = 1 ] || [ -n "$OVERRIDES" ]; } && [ -z "$CARD" ]; then
  echo "setup.sh: --adopt and --override need --card UUID (emfdtd --list-devices)" >&2; exit 2
fi
if [ -n "$ADOPT_FROM" ] && [ "$ADOPT" != 1 ]; then
  echo "setup.sh: --from goes with --adopt" >&2; exit 2
fi
if [ "$ADOPT" = 1 ]; then
  if [ -n "$ADOPT_FROM" ]; then
    helper --adopt --card "$CARD" --from "$ADOPT_FROM" --cache "$CACHE" >/dev/null || { echo "setup.sh: moving the record of $ADOPT_FROM failed (see above)" >&2; exit 1; }
    say "card $ADOPT_FROM's record (overrides and all) is now card $CARD's"
  else
    helper --adopt --card "$CARD" --cache "$CACHE" >/dev/null || { echo "setup.sh: adopting the old record failed (see above)" >&2; exit 1; }
    say "the cache's record from before per-card records is now card $CARD's"
  fi
  COMPILE=0
fi
if [ -n "$OVERRIDES" ]; then
  # each --override NAME=VALUE is one word, so the list is split on purpose
  # shellcheck disable=SC2086
  helper $OVERRIDES --card "$CARD" --cache "$CACHE" >/dev/null || { echo "setup.sh: setting the overrides failed (see above)" >&2; exit 1; }
  say "card $CARD's overrides:$OVERRIDES"
fi
CARDARG=""
[ -n "$CARD" ] && CARDARG="--card $CARD"

# 5. the kernels, once (nvcc in Docker through tinygrad's shim), and the card's record
if [ "$COMPILE" = 1 ]; then
  [ -x "$HOME/.local/bin/nvcc" ] || manual "install tinygrad's nvcc shim (tinygrad's extra/setup_nvcc_osx.sh puts it in ~/.local/bin; it runs NVIDIA's compiler in Docker)"
  command -v docker >/dev/null 2>&1 || manual "install and start Docker Desktop (setup only: a run never compiles)"
  if [ -n "$ARCH" ]; then
    say "compiling the kernels into $CACHE for $ARCH (Docker; the card is not opened)"
    # shellcheck disable=SC2086
    (PATH="$HOME/.local/bin:$PATH" helper --setup --cache "$CACHE" --arch "$ARCH" $CARDARG)
  else
    say "compiling the kernels into $CACHE (Docker; opens the card under the TinyGPU lock emfdtd uses)"
    # shellcheck disable=SC2086
    (PATH="$HOME/.local/bin:$PATH" helper --setup --cache "$CACHE" $CARDARG)
  fi
fi

# 6. tinygpu.json: emfdtd, the window and farm jobs (whose environment is scrubbed) find the helper through it
if [ -n "$CONFIG" ]; then
  mkdir -p "$(dirname "$CONFIG")"
  "$VENV/bin/python" -I -c 'import json, os, sys
path, py, cache = sys.argv[1:4]
tmp = path + ".tmp"
with open(tmp, "w") as f:
    json.dump({"python": py, "cache": cache}, f, indent=1)
os.replace(tmp, path)' "$CONFIG" "$VENV/bin/python" "$CACHE"
  say "wrote $CONFIG"
fi

# 7. the helper's own checks (no card is opened)
helper --check --cache "$CACHE" | "$VENV/bin/python" -I -c 'import json, sys
rows = json.loads(sys.stdin.read().strip().splitlines()[-1])["checks"]
for c in rows:
    print(("OK      " if c["ok"] else "PROBLEM ") + c["id"] + ": " + c["detail"] + ("" if c["ok"] else "\n        what to do: " + c["fix"]))
sys.exit(0 if all(c["ok"] for c in rows) else 1)' || { say "not ready yet (see above)"; exit 1; }
say "ready: emfdtd --list-devices lists the card; emfdtd --tinygpu-check checks it as emfdtd finds it"
