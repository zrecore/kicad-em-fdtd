#!/bin/sh
# The EXPERIMENTAL TinyGPU path on an Intel Mac (docs/tinygpu.md, "Intel Mac (experimental)"). It checks; it does not
# install. It never changes SIP, VT-d, Startup Security or System Settings, never installs or approves a driver,
# never opens the card and never runs anything with sudo: those steps stay the user's, by hand.
#
#   scripts/tinygpu/intel-setup.sh --i-accept-the-risks ACTION [options]
#   scripts/tinygpu/intel-setup.sh undo                 # print the removal and undo steps (no checks, no flag needed)
#
# Every ACTION first prints the warning, then refuses unless --i-accept-the-risks is given, then checks that this is
# an Intel Mac (Darwin, x86_64, not Apple silicon under Rosetta), that SIP is disabled (csrutil status; it refuses
# with the steps when SIP is on and never changes it), that no value in provenance.json starts with PLACEHOLDER, and
# that every patch in scripts/tinygpu/intel/patches/ matches its SHA-256 there.
#
# ACTION
#   verify-source --tinygrad DIR --work DIR
#            copies DIR/extra/usbgpu/tbgpu (a tinygrad checkout at PR 17776's commit 4ccc1000e, or v0.14.0 with that
#            PR's diff applied) into a new folder under --work, checks every file against provenance.json
#            (source_pr17776), applies the three patches there (dry run first) and checks every file again
#            (source_as_built); then prints the build and install steps for the user to run by hand
#   record-build --source DIR
#            (DIR: the folder verify-source made and printed) after the user built that folder's driver and
#            installed it: checks that the installed app and driver extension are the ones built in DIR (CDHash),
#            that macOS runs version (1.0.0/4) enabled and that the copy it runs from /Library/SystemExtensions has
#            the same CDHash, then records their CDHashes in the record file. Rebuilds are not byte-reproducible, so a user's own build is checked
#            by its source and by these recorded CDHashes, not by the hashes of the build tested here
#   check    the gate before any card run (read-only): everything above, plus the installed app and driver extension
#            and the driver extension macOS runs (/Library/SystemExtensions) still match the recorded CDHashes (tinygrad reinstalls its signed release app when its cached zip is
#            missing, which would put the vendor-neutral release driver back), /Applications/TinyGPU.app present,
#            the driver extension [activated enabled], and tinygrad's TinyGPU zip in its download cache
#   configure --card UUID
#            check, then the card must be listed (the helper's --probe; no card is opened), then its overrides are
#            recorded through the helper: guard_card_access=on (mandatory: the helper refuses an Intel Mac card
#            without it), sysmem_flush_page=on, pcie_link_pin=on, refuse_warm_open=off (on with --refuse-warm-open:
#            94 of 94 warm starts passed on the Intel Mac with 75009c9, docs/tinygpu.md), then the helper's own checks
# options
#   --manifest FILE   provenance.json (default: the one next to this script)
#   --record FILE     the record of this Mac's own build (default ~/Library/Application Support/kicad-em-fdtd/
#                     tinygpu-intel-build.json)
#   --python PY       the venv Python setup.sh made (default: "python" in tinygpu.json, else ~/emfdtd-tinygpu-venv)
#   --cache DIR       the kernel cache (default: "cache" in tinygpu.json, else ~/Library/Caches/emfdtd/tinygpu)
#   --package DIR     the folder holding tinygpu_helper (default: this source tree's src/fdtd_tg/py)
#   --patches DIR, --app PATH, --sysext-dir DIR   other patches, app path or system extension folder than
#                     intel/patches, /Applications/TinyGPU.app and /Library/SystemExtensions
#                     (for this script's own tests: src/fdtd_tg/py/tests/features/intel_setup.feature)
# Exit status: 0 done; 2 bad arguments or the risks not accepted; 3 a manual step is missing (the message says
# which); 4 refused by a safety check (not an Intel Mac, SIP on, a placeholder, a hash or CDHash that does not
# match); 1 a step failed.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
MANIFEST="$HERE/intel/provenance.json"
PATCHES="$HERE/intel/patches"
CONFIG_DIR="$HOME/Library/Application Support/kicad-em-fdtd"
RECORD="$CONFIG_DIR/tinygpu-intel-build.json"
APP=/Applications/TinyGPU.app
DEXT_REL=Contents/Library/SystemExtensions/org.tinygrad.tinygpu.driver2.dext
# where macOS keeps the driver extensions it runs (one folder per installed copy; readable without sudo)
SYSEXT=/Library/SystemExtensions
# tinygrad 0.14.0's pinned TinyGPU.app zip, by the commit that names it in tinygrad's download cache
# (tinygpu_helper/checks.py APP_COMMIT; without it tinygrad's ensure_app() reinstalls the signed release app)
APP_ZIP="${XDG_CACHE_HOME:-$HOME/Library/Caches}/tinygrad/downloads/TinyGPU_c0d024f9ff0e1dc8fdf217f255da7101d91e8323.zip"

# The warning, on stderr, before anything else an ACTION does (the user's rule: a big warning and disclaimer first)
warning() {
  cat >&2 <<'EOF'
==============================================================================================================
  WARNING: EXPERIMENTAL. TinyGPU on an Intel Mac is NOT SUPPORTED (supported: Apple silicon only).
  DISCLAIMER: if you choose this route, you do so entirely AT YOUR OWN RISK. It weakens your Mac's security,
  it crashed the test Mac before the fixes, and it was tested on one Intel Mac, one card and one box only.
  Use a machine you can afford to lose data on, keep backups, and expect no support or warranty.
  INDEPENDENT: not affiliated with or supported by tinygrad; report problems to kicad-em-fdtd, not to tinygrad.
  Keep the Mac awake while the card is in use: on power, automatic sleep off (docs/tinygpu.md, "Keep the Mac
  awake"; e.g. you run: sudo pmset -c sleep 0 disksleep 0). Sleep with this card attached is untested.
  What this path weakens on your Mac:
    - System Integrity Protection (SIP) must be OFF for the whole time the driver is installed;
    - the driver is a self-built, ad hoc signed DriverKit extension whose development entitlements let any
      local process open it (allow-any-userclient-access).
  What was observed (Intel MacBook Pro 2018, RTX 4060 Ti, 2026-12-27):
    - before the current fixes, three GSP starts each crashed the Mac (fatal CPU error, "x86 CPU CATERR");
      host memory corruption after a failed start was not ruled out;
    - after the first two fixes the card still left the bus at 2 of 3 warm starts; with the close fix
      (75009c9) 0 of 94 warm starts lost it (sessions 10 and 11; 95 % upper bound 3.1 % per warm start; one
      Mac, one card, one box). Measured, not promised.
    - with guard_card_access on, the Mac did not freeze in 2 of 2 card losses; the guard cannot stop a request
      already in flight when the card leaves, so a freeze is not ruled out.
  Use only a machine you can afford to lose data on. Make a backup first.
  Removal and undo: scripts/tinygpu/intel-setup.sh undo
==============================================================================================================
EOF
}

# The removal, lost-card and undo steps, on stdout, in the order docs/tinygpu.md gives them
undo_steps() {
  cat <<'EOF'
Removing the eGPU (the card idle: no helper running and the TinyGPU server stopped):
  1. wait until no emfdtd or tinygpu_helper process is left, then stop the TinyGPU server
     (the pid of "/Applications/TinyGPU.app/Contents/MacOS/TinyGPU server ...", checked with lsof $TMPDIR/tinygpu.sock);
  2. switch the box off; 3. unplug the Thunderbolt cable.
A lost card (runs fail, its config space reads all ones): same order (wait for the helper to exit AND stop the
TinyGPU server), then switch the box off and on; the Mac may stay running (4 of 4 hot power-offs were clean: one lost
card, three healthy idle cards; with the server running or mid-job it is untested).
Undoing everything (UNTESTED: neither this order nor another has been tried on the Intel Mac), all of 1-3 while
SIP is still off:
  1. /Applications/TinyGPU.app/Contents/MacOS/TinyGPU uninstall   (removes the driver extension);
  2. check that `systemextensionsctl list` no longer shows org.tinygrad.tinygpu.driver2 as [activated enabled];
  3. delete /Applications/TinyGPU.app, this Mac's build record
     (~/Library/Application Support/kicad-em-fdtd/tinygpu-intel-build.json) and the folder verify-source made;
  4. only then turn SIP back on: start up in macOS Recovery (hold Cmd-R at start-up), open Terminal, run
     `csrutil enable`, restart.
EOF
}

# say TEXT: progress; refuse TEXT: a safety check failed (exit 4); manual TEXT: the user's step is missing (exit 3);
# usage TEXT: bad arguments (exit 2)
say() { echo "tinygpu intel setup: $*"; }
refuse() { echo "tinygpu intel setup: REFUSED: $*" >&2; exit 4; }
manual() { echo "tinygpu intel setup: MANUAL STEP: $*" >&2; exit 3; }
usage() { echo "intel-setup.sh: $* (see the comment at the top of this script)" >&2; exit 2; }

ACCEPT=0
ACTION=""
TINYGRAD=""
WORK=""
SRC=""
CARD=""
PY=""
CACHE=""
PACKAGE=""
WARM=1  # refuse_warm_open off by default: 94 of 94 warm starts passed with 75009c9 (sessions 10-11)
while [ $# -gt 0 ]; do
  case "$1" in
  --i-accept-the-risks) ACCEPT=1; shift ;;
  --tinygrad) TINYGRAD=$2; shift 2 ;;
  --work) WORK=$2; shift 2 ;;
  --source) SRC=$2; shift 2 ;;
  --card) CARD=$2; shift 2 ;;
  --manifest) MANIFEST=$2; shift 2 ;;
  --record) RECORD=$2; shift 2 ;;
  --python) PY=$2; shift 2 ;;
  --cache) CACHE=$2; shift 2 ;;
  --package) PACKAGE=$2; shift 2 ;;
  --patches) PATCHES=$2; shift 2 ;;
  --app) APP=$2; shift 2 ;;
  --sysext-dir) SYSEXT=$2; shift 2 ;;
  --allow-warm-open) WARM=1; shift ;;  # the default since session 11; kept as a no-op spelling
  --refuse-warm-open) WARM=0; shift ;;
  verify-source | record-build | check | configure | undo)
    [ -z "$ACTION" ] || usage "one action at a time"
    ACTION=$1; shift ;;
  *) usage "unknown option $1" ;;
  esac
done
if [ "$ACTION" = undo ]; then undo_steps; exit 0; fi
warning
[ -n "$ACTION" ] || usage "no action given (verify-source, record-build, check, configure or undo)"
[ "$ACCEPT" = 1 ] || { echo "tinygpu intel setup: not run: read the warning above, then add --i-accept-the-risks" >&2; exit 2; }

# The Python that reads the manifest and hashes files: any python3 (Xcode's, needed to build the driver anyway)
PYTHON3=$(command -v python3 || true)
[ -n "$PYTHON3" ] || manual "install Xcode (its command line tools give python3 and the build tools)"
# pyrun CODE ARGS...: python3 in isolated mode (no user site, no current folder on the path)
pyrun() { "$PYTHON3" -I -c "$@"; }

# 1. an Intel Mac, really: uname says x86_64 under Rosetta too, so Apple silicon is asked of sysctl as well
[ "$(uname -s)" = Darwin ] || refuse "this is not macOS"
[ "$(uname -m)" = x86_64 ] || refuse "this is not an Intel Mac ($(uname -m)); on Apple silicon use scripts/tinygpu/setup.sh"
[ "$(sysctl -n hw.optional.arm64 2>/dev/null || echo 0)" != 1 ] ||
  refuse "this is an Apple silicon Mac (a shell under Rosetta says x86_64); use scripts/tinygpu/setup.sh"
say "an Intel Mac"

# 2. SIP off (the self-built ad hoc driver extension loads only then); this script never changes it
SIP=$(csrutil status 2>&1 || true)
case "$SIP" in
*"status: disabled"*) say "SIP: disabled" ;;
*)
  echo "tinygpu intel setup: csrutil status: $SIP" >&2
  refuse "SIP is not disabled. To turn it off yourself: back up first, start up in macOS Recovery (hold Cmd-R at
start-up), open Terminal from the Utilities menu, run \`csrutil disable\`, restart. Leave VT-d and Startup Security as
they are. Undo later with \`csrutil enable\` the same way (scripts/tinygpu/intel-setup.sh undo)." ;;
esac

# 3. the manifest: no placeholder left, and every patch file matches its SHA-256
[ -f "$MANIFEST" ] || refuse "no provenance manifest at $MANIFEST"
pyrun 'import hashlib, json, os, sys
path, patches = sys.argv[1], sys.argv[2]
doc = json.load(open(path))
def values(node):
    if isinstance(node, dict):
        for v in node.values():
            yield from values(v)
    elif isinstance(node, list):
        for v in node:
            yield from values(v)
    else:
        yield node
if any(isinstance(v, str) and v.startswith("PLACEHOLDER") for v in values(doc)):
    sys.exit("provenance.json still has PLACEHOLDER values (fill them from the tested build first): " + path)
for p in doc["patches"]:
    f = os.path.join(patches, os.path.basename(p["file"]))
    got = hashlib.sha256(open(f, "rb").read()).hexdigest() if os.path.isfile(f) else "missing"
    if got != p["sha256"]:
        sys.exit("patch %s: sha256 %s, provenance.json says %s" % (f, got, p["sha256"]))' "$MANIFEST" "$PATCHES" ||
  refuse "the provenance manifest or a patch does not check out (above)"
say "provenance manifest and patches: checked"

# cdhash PATH: the code directory hash codesign reports for a bundle (empty when it reports none)
cdhash() { codesign -dvvv "$1" 2>&1 | sed -n 's/^CDHash=//p' | head -1; }

# running_dext CDHASH: every copy of the driver extension macOS keeps in $SYSEXT (the one it runs, and older ones
# it removes at the next restart) has that CDHash; refuses otherwise. The app on disk says nothing about which driver
# macOS is running (the mbp-intel review).
running_dext() {
  FOUND=0
  for D in "$SYSEXT"/*/org.tinygrad.tinygpu.driver2.dext; do
    [ -d "$D" ] || continue
    FOUND=$((FOUND + 1))
    GOT=$(cdhash "$D")
    [ "$GOT" = "$1" ] || refuse "the driver extension macOS keeps at $D has CDHash ${GOT:-none}, not $1 (your recorded
build): if you reinstalled, restart so macOS removes the old copy, then check again"
  done
  [ "$FOUND" -gt 0 ] || manual "macOS keeps no TinyGPU driver extension in $SYSEXT: approve TinyGPU in System Settings >
General > Login Items & Extensions > Driver Extensions"
  say "the driver extension macOS runs: CDHash $1 (copies kept in $SYSEXT: $FOUND)"
}

# The gate before a card run: the installed build is the one recorded on this Mac, and nothing will replace it
gate() {
  [ -d "$APP" ] || manual "install your own build of TinyGPU.app (docs/tinygpu.md, Intel Mac (experimental), steps 4-6)"
  [ -f "$RECORD" ] || manual "record your build first: intel-setup.sh --i-accept-the-risks record-build --source DIR"
  APP_CD=$(cdhash "$APP")
  DEXT_CD=$(cdhash "$APP/$DEXT_REL")
  pyrun 'import json, sys
rec = json.load(open(sys.argv[1]))
want = (rec.get("app_cdhash"), rec.get("dext_cdhash"))
got = (sys.argv[2], sys.argv[3])
if want != got:
    sys.exit("installed app/driver CDHash %s/%s, recorded %s/%s" % (got + want))' "$RECORD" "$APP_CD" "$DEXT_CD" ||
    refuse "the installed TinyGPU.app is not the build recorded on this Mac (tinygrad may have reinstalled its signed
release app, whose driver matches any display controller): reinstall your own build and record it again"
  say "installed TinyGPU.app and driver extension: the recorded build (CDHash $APP_CD / $DEXT_CD)"
  # the enabled driver must be this build's version (1.0.0/4, dext-version-4.patch): an app on disk that matches the
  # record says nothing about which driver extension macOS is running
  SEXT=$(systemextensionsctl list 2>/dev/null | grep -i "org.tinygrad.tinygpu.driver2" || true)
  if ! printf '%s\n' "$SEXT" | grep -F "(1.0.0/4)" | grep -q "\[activated enabled\]"; then
    if printf '%s\n' "$SEXT" | grep -q "\[activated enabled\]"; then
      refuse "the enabled TinyGPU driver extension is not version 1.0.0/4 (your patched build): $SEXT"
    fi
    manual "turn TinyGPU on in System Settings > General > Login Items & Extensions > Driver Extensions
(systemextensionsctl list must show org.tinygrad.tinygpu.driver2 (1.0.0/4) [activated enabled])"
  fi
  say "driver extension (1.0.0/4) enabled"
  running_dext "$DEXT_CD"
  [ -f "$APP_ZIP" ] || manual "tinygrad's TinyGPU zip is missing from its download cache ($APP_ZIP): without it tinygrad
replaces your build with its signed release app at the next card open. Seed it with scripts/tinygpu/setup.sh (its
prefetch step) before any card run"
  say "tinygrad's TinyGPU zip is cached: tinygrad will not reinstall the app"
}

# the venv Python, the cache and the helper package (as setup.sh made them)
find_helper() {
  CONFIG="$CONFIG_DIR/tinygpu.json"
  if [ -z "$PY" ] && [ -f "$CONFIG" ]; then PY=$(pyrun 'import json, sys; print(json.load(open(sys.argv[1])).get("python", ""))' "$CONFIG"); fi
  if [ -z "$CACHE" ] && [ -f "$CONFIG" ]; then CACHE=$(pyrun 'import json, sys; print(json.load(open(sys.argv[1])).get("cache", ""))' "$CONFIG"); fi
  [ -n "$PY" ] || PY="$HOME/emfdtd-tinygpu-venv/bin/python"
  [ -n "$CACHE" ] || CACHE="$HOME/Library/Caches/emfdtd/tinygpu"
  [ -x "$PY" ] || manual "make the helper's venv first: scripts/tinygpu/setup.sh --python /usr/local/opt/python@3.12/bin/python3.12 --skip-compile"
  if [ -z "$PACKAGE" ]; then
    [ -d "$HERE/../../src/fdtd_tg/py/tinygpu_helper" ] || usage "no tinygpu_helper package found; give --package DIR"
    PACKAGE=$(cd "$HERE/../../src/fdtd_tg/py" && pwd)
  fi
  RUN=$(mktemp -d "${TMPDIR:-/tmp}/emfdtd-tinygpu-intel.XXXXXX")
  trap 'rmdir "$RUN" 2>/dev/null || true' EXIT
}
# helper ARGS...: python -m tinygpu_helper in an empty folder of its own (a folder named tinygrad would shadow the
# package: docs/tinygpu.md, Things that bite)
helper() { (cd "$RUN" && PYTHONPATH="$PACKAGE" PYTHONNOUSERSITE=1 "$PY" -m tinygpu_helper "$@"); }

case "$ACTION" in
verify-source)
  [ -n "$TINYGRAD" ] && [ -n "$WORK" ] || usage "verify-source needs --tinygrad DIR and --work DIR"
  [ -d "$TINYGRAD/extra/usbgpu/tbgpu" ] || refuse "$TINYGRAD has no extra/usbgpu/tbgpu (a tinygrad checkout?)"
  DEST="$WORK/tinygrad-src-$(date +%Y%m%d-%H%M%S)-$$"
  [ ! -e "$DEST" ] || refuse "$DEST exists already"
  # a build folder in the checkout would be copied along, and record-build would then compare against a build of
  # unchecked source
  [ ! -e "$TINYGRAD/extra/usbgpu/tbgpu/installer/build" ] ||
    refuse "$TINYGRAD/extra/usbgpu/tbgpu/installer/build exists: use a clean checkout (no earlier build in it)"
  mkdir -p "$DEST/extra/usbgpu"
  cp -R "$TINYGRAD/extra/usbgpu/tbgpu" "$DEST/extra/usbgpu/tbgpu"
  # tree_check KEY: every file under the copied tbgpu matches provenance.json's KEY map, no file more or less
  tree_check() {
    pyrun 'import hashlib, json, os, sys
root, key = sys.argv[1], sys.argv[3]
want = json.load(open(sys.argv[2]))[key]
got = {}
for d, _dirs, files in os.walk(root):
    for f in files:
        if f != ".DS_Store":
            p = os.path.join(d, f)
            got[os.path.relpath(p, root)] = hashlib.sha256(open(p, "rb").read()).hexdigest()
bad = sorted(set(want) ^ set(got)) + sorted(f for f in want if f in got and got[f] != want[f])
if bad:
    sys.exit("%s: %d files differ from provenance.json %s, first: %s" % (root, len(bad), key, ", ".join(bad[:5])))' \
      "$DEST/extra/usbgpu/tbgpu" "$MANIFEST" "$1"
  }
  tree_check source_pr17776 || refuse "the source is not tinygrad PR 17776's driver tree (check out 4ccc1000e, or
v0.14.0 with \`gh pr diff 17776 -R tinygrad/tinygrad | patch -p1\`); nothing was patched"
  say "the copied source is PR 17776's driver tree, file for file"
  # each patch: its folder and strip level from the manifest, a dry run first
  pyrun 'import json, sys
for p in json.load(open(sys.argv[1]))["patches"]:
    print(p["apply_in"], p["strip"], p["file"].rsplit("/", 1)[-1])' "$MANIFEST" | while read -r IN STRIP FILE; do
    (cd "$DEST/$IN" && patch -s --no-backup-if-mismatch -p"$STRIP" --dry-run < "$PATCHES/$FILE" &&
      patch -s --no-backup-if-mismatch -p"$STRIP" < "$PATCHES/$FILE") ||
      { echo "tinygpu intel setup: $FILE does not apply" >&2; exit 1; }
    say "applied $FILE"
  done
  tree_check source_as_built || refuse "the patched source differs from the source the tested build was made from"
  pyrun 'import hashlib, json, sys, time
m = open(sys.argv[1], "rb").read()
json.dump({"verified": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "manifest_sha256": hashlib.sha256(m).hexdigest(),
           "source": sys.argv[2]}, open(sys.argv[3], "w"), indent=1)' "$MANIFEST" "$TINYGRAD" "$DEST/SOURCE-VERIFIED.json"
  say "patched source checked, file for file: $DEST"
  cat <<EOF
Next, by hand (this script builds and installs nothing):
  1. build:   cd "$DEST/extra/usbgpu/tbgpu/installer" && ./install_nosip.sh --build
  2. if tinygrad's signed TinyGPU.app is installed, turn its driver off and delete /Applications/TinyGPU.app first
  3. install: cp -R "$DEST/extra/usbgpu/tbgpu/installer/build/Debug/TinyGPU.app" /Applications/ &&
              /Applications/TinyGPU.app/Contents/MacOS/TinyGPU install
  4. approve: System Settings > General > Login Items & Extensions > Driver Extensions: turn TinyGPU on
  5. record:  scripts/tinygpu/intel-setup.sh --i-accept-the-risks record-build --source "$DEST"
EOF
  ;;
record-build)
  [ -n "$SRC" ] || usage "record-build needs --source DIR (the folder verify-source printed)"
  [ -f "$SRC/SOURCE-VERIFIED.json" ] || refuse "$SRC was not made by verify-source (no SOURCE-VERIFIED.json)"
  BUILT="$SRC/extra/usbgpu/tbgpu/installer/build/Debug/TinyGPU.app"
  [ -d "$BUILT" ] || manual "build it first: cd $SRC/extra/usbgpu/tbgpu/installer && ./install_nosip.sh --build"
  [ -d "$APP" ] || manual "install it: cp -R $BUILT /Applications/ && /Applications/TinyGPU.app/Contents/MacOS/TinyGPU install"
  APP_CD=$(cdhash "$APP")
  DEXT_CD=$(cdhash "$APP/$DEXT_REL")
  [ -n "$APP_CD" ] && [ -n "$DEXT_CD" ] || refuse "codesign gives no CDHash for $APP or its driver extension"
  [ "$APP_CD" = "$(cdhash "$BUILT")" ] && [ "$DEXT_CD" = "$(cdhash "$BUILT/$DEXT_REL")" ] ||
    refuse "the installed TinyGPU.app is not the one built in $SRC (CDHash differs): install that build"
  LINE=$(systemextensionsctl list 2>/dev/null | grep -i "org.tinygrad.tinygpu.driver2" | grep -F "(1.0.0/4)" | grep "\[activated enabled\]" || true)
  [ -n "$LINE" ] || manual "macOS does not run driver version 1.0.0/4 enabled yet: approve TinyGPU in System Settings >
General > Login Items & Extensions > Driver Extensions (systemextensionsctl list must show 1.0.0/4 [activated enabled])"
  running_dext "$DEXT_CD"
  mkdir -p "$(dirname "$RECORD")"
  pyrun 'import json, os, sys, time
rec = {"app_cdhash": sys.argv[2], "dext_cdhash": sys.argv[3], "systemextension": sys.argv[4].strip(),
       "source_verified": json.load(open(sys.argv[5])), "source": sys.argv[6],
       "recorded": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
tmp = sys.argv[1] + ".tmp"
json.dump(rec, open(tmp, "w"), indent=1)
os.replace(tmp, sys.argv[1])' "$RECORD" "$APP_CD" "$DEXT_CD" "$LINE" "$SRC/SOURCE-VERIFIED.json" "$SRC"
  say "recorded this Mac's build in $RECORD (app $APP_CD, driver extension $DEXT_CD)"
  ;;
check)
  gate
  say "ready for a card run as far as this script can tell; emfdtd --tinygpu-check checks the rest"
  ;;
configure)
  [ -n "$CARD" ] || usage "configure needs --card UUID (emfdtd --list-devices)"
  gate
  find_helper
  helper --probe --cache "$CACHE" | pyrun 'import json, sys
cards = json.loads(sys.stdin.read().strip().splitlines()[-1])
if sys.argv[1] not in [c.get("uuid") for c in cards]:
    sys.exit("card %s is not listed; listed: %s" % (sys.argv[1], ", ".join(c.get("uuid", "?") for c in cards) or "none"))' "$CARD" ||
    refuse "give the uuid emfdtd --list-devices shows for the attached card"
  WARM_VALUE=on
  [ "$WARM" = 1 ] && WARM_VALUE=off
  helper --override guard_card_access=on --override sysmem_flush_page=on --override pcie_link_pin=on \
    --override refuse_warm_open=$WARM_VALUE --card "$CARD" --cache "$CACHE" >/dev/null ||
    { echo "tinygpu intel setup: setting the overrides failed (see above)" >&2; exit 1; }
  say "card $CARD: guard_card_access on, sysmem_flush_page on, pcie_link_pin on, refuse_warm_open $WARM_VALUE"
  helper --check --cache "$CACHE" | pyrun 'import json, sys
for c in json.loads(sys.stdin.read().strip().splitlines()[-1])["checks"]:
    print(("OK      " if c["ok"] else "PROBLEM ") + c["id"] + ": " + c["detail"] + ("" if c["ok"] else "\n        what to do: " + c["fix"]))' || true
  ;;
esac
echo
undo_steps
