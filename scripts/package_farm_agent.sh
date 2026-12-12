#!/bin/sh
# Builds the farm worker bundle: everything a machine needs to join the GPU farm, without this repository.
#   scripts/package_farm_agent.sh        writes out/dist/emfdtd-farm-agent-<VERSION>-<YYYYMMDD>.tar.gz (and .zip if
#                                        `zip` exists) plus its SHA256SUMS, then checks the bundle by unpacking it
#                                        and running it on its own. Exits non-zero if anything is wrong.
# The bundle holds only the Python standard-library farm package, the launchers, the docs and the licence.
set -eu
cd "$(dirname "$0")/.."
VERSION=$(head -n 1 VERSION | tr -d ' \r\n')
STAMP=$(date +%Y%m%d)
NAME=emfdtd-farm-agent-$VERSION-$STAMP
DIST=out/dist
STAGE=$DIST/stage/$NAME
fail() { echo "package_farm_agent: FAILED: $*" >&2; exit 1; }
[ -n "$VERSION" ] || fail "VERSION is empty"
mkdir -p "$DIST"
rm -rf "${DIST:?}/stage" "${DIST:?}/verify" "${DIST:?}/verify-home"
mkdir -p "$STAGE/src/emfdtd_plugin/farm" "$STAGE/tools" "$STAGE/docs"

# --- what goes in -------------------------------------------------------------------------------------------
cp plugin/src/emfdtd_plugin/__init__.py "$STAGE/src/emfdtd_plugin/"
for f in plugin/src/emfdtd_plugin/farm/*.py; do cp "$f" "$STAGE/src/emfdtd_plugin/farm/"; done
mkdir -p "$STAGE/src/emfdtd_plugin/farm/gui"
for f in plugin/src/emfdtd_plugin/farm/gui/*.py; do cp "$f" "$STAGE/src/emfdtd_plugin/farm/gui/"; done
cp plugin/tools/emfdtd_farm.py plugin/tools/emfdtd-farm "$STAGE/tools/"
# The Windows launcher needs CRLF line endings (cmd.exe mishandles labels in LF-only files).
sed 's/\r$//; s/$/\r/' plugin/tools/emfdtd-farm.cmd >"$STAGE/tools/emfdtd-farm.cmd"
cp docs/farm.md docs/farm-setup.md "$STAGE/docs/"
cp LICENSE "$STAGE/"
# Which commit the bundle was built from, so a worker can report it and `submit` can warn about an old agent.
# dirty=1: tracked changes under plugin/ or the farm docs differ from HEAD.
BUNDLE_REV=$(git rev-parse --short=12 HEAD 2>/dev/null || echo unknown)
if [ "$BUNDLE_REV" = unknown ]; then fail "cannot tell the commit (not a git checkout): the bundle must say where it came from"; fi
if git diff --quiet HEAD -- plugin docs/farm.md docs/farm-setup.md 2>/dev/null; then BUNDLE_DIRTY=0; else BUNDLE_DIRTY=1; fi
echo "rev=$BUNDLE_REV dirty=$BUNDLE_DIRTY" >"$STAGE/BUNDLE_INFO"
cat >"$STAGE/emfdtd-farm" <<'SH'
#!/bin/sh
exec "$(cd "$(dirname "$0")" && pwd)/tools/emfdtd-farm" "$@"
SH
printf '@echo off\r\ncall "%%~dp0tools\\emfdtd-farm.cmd" %%*\r\nexit /b %%ERRORLEVEL%%\r\n' >"$STAGE/emfdtd-farm.cmd"
chmod +x "$STAGE/emfdtd-farm" "$STAGE/tools/emfdtd-farm"
cat >"$STAGE/README-FIRST.txt" <<EOF
emfdtd GPU farm worker, version $VERSION ($STAMP)

This folder is everything a machine needs to take part in an emfdtd GPU farm: the farm program (plain
Python, no packages to install), the launchers, and the guide.

  1. Read docs/farm-setup.md. It lists what you need (Python with TLS 1.3, the emfdtd program for your
     machine, a Vulkan GPU) and every step, in order, with what to expect on screen.
  2. Check the files arrived intact: compare them with SHA256SUMS.
  3. Smoke test:  ./emfdtd-farm status        (Windows: emfdtd-farm.cmd status)

The farm is off until you turn it on. Nothing here runs by itself and nothing here opens a port.
EOF

# --- checksums, archives ------------------------------------------------------------------------------------
if command -v sha256sum >/dev/null 2>&1; then SUM="sha256sum"; else SUM="shasum -a 256"; fi
(cd "$STAGE" && find . -type f ! -name SHA256SUMS | sed 's#^\./##' | LC_ALL=C sort | while read -r f; do $SUM "$f"; done >SHA256SUMS)
rm -f "${DIST:?}/${NAME:?}.tar.gz" "${DIST:?}/${NAME:?}.zip" "${DIST:?}/${NAME:?}.SHA256SUMS"
(cd "$DIST/stage" && tar -czf "../$NAME.tar.gz" "$NAME")
if command -v zip >/dev/null 2>&1; then (cd "$DIST/stage" && zip -r -q "../$NAME.zip" "$NAME"); fi
(cd "$DIST" && for f in "$NAME".tar.gz "$NAME".zip; do if [ -f "$f" ]; then $SUM "$f"; fi; done >"$NAME.SHA256SUMS")

# --- verify: unpack it somewhere else and run it on its own -----------------------------------------------
VERIFY=$DIST/verify
mkdir -p "$VERIFY" "$DIST/verify-home"
tar -xzf "$DIST/$NAME.tar.gz" -C "$VERIFY"
B=$(cd "$VERIFY/$NAME" && pwd)
HOME_DIR=$(cd "$DIST/verify-home" && pwd)
# A path as the Python running the checks reads it. Under Git Bash on Windows `pwd` gives /c/..., which MSYS
# converts only when it is a whole argument, never inside the -c code below, so Windows Python could not import
# from the bundle (ModuleNotFoundError: emfdtd_plugin, seen on the PC 2026-12-11); cygpath -m gives C:/...
# there. Elsewhere (no cygpath) the path is unchanged.
pypath() { if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else printf '%s\n' "$1"; fi; }
BP=$(pypath "$B")
HOME_PY=$(pypath "$HOME_DIR")

(cd "$B" && if command -v sha256sum >/dev/null 2>&1; then sha256sum -c SHA256SUMS >/dev/null; else shasum -a 256 -c SHA256SUMS >/dev/null; fi) \
  || fail "SHA256SUMS does not match the unpacked files"
[ -f "$B/BUNDLE_INFO" ] || fail "the bundle has no BUNDLE_INFO"
grep -E -q '^rev=[0-9a-f]{4,40} dirty=[01]$' "$B/BUNDLE_INFO" || fail "BUNDLE_INFO is not 'rev=<hex> dirty=<0|1>': $(cat "$B/BUNDLE_INFO")"
# only the intended files, nothing else
EXTRA=$(cd "$B" && find . -type f | sed 's#^\./##' | grep -v -E '^(SHA256SUMS|LICENSE|BUNDLE_INFO|README-FIRST\.txt|emfdtd-farm|emfdtd-farm\.cmd|docs/farm\.md|docs/farm-setup\.md|tools/emfdtd_farm\.py|tools/emfdtd-farm|tools/emfdtd-farm\.cmd|src/emfdtd_plugin/__init__\.py|src/emfdtd_plugin/farm/[a-z_]+\.py|src/emfdtd_plugin/farm/gui/[a-z_]+\.py)$' || true)
[ -z "$EXTRA" ] || fail "unexpected files in the bundle: $EXTRA"
if find "$B" -name __pycache__ | grep -q .; then fail "the bundle contains __pycache__"; fi

PY=$(env -u PYTHONPATH "$B/tools/emfdtd-farm" --which-python) || fail "no Python with TLS 1.3 found for the check (see the launcher's message)"
# Importing the package alone: -I ignores PYTHONPATH and the user site; only the bundle's src is added.
env -u PYTHONPATH EMFDTD_FARM_HOME="$HOME_PY" "$PY" -I -c "
import os, sys, sysconfig
before = set(sys.modules)  # what the interpreter itself loaded at start-up (site .pth files): not our business
sys.path.insert(0, r'$BP/src')
import emfdtd_plugin.farm, emfdtd_plugin.farm.cli, emfdtd_plugin.farm.worker, emfdtd_plugin.farm.coordinator
bundle = os.path.realpath(r'$BP')
stdlib = {os.path.realpath(sysconfig.get_paths()[k]) for k in ('stdlib', 'platstdlib')}
# Windows keeps the standard library's compiled modules (_ssl, _socket, ...) in <base>\\DLLs, not under Lib or a
# lib-dynload folder (seen on the PC 2026-12-12: every .pyd was flagged).
stdlib.add(os.path.realpath(os.path.join(sys.base_prefix, 'DLLs')))
outside = []
for name, mod in sorted(sys.modules.items()):
    if name in before:
        continue
    f = getattr(mod, '__file__', None)
    if not f:
        continue
    f = os.path.realpath(f)
    if name.split('.')[0] == 'emfdtd_plugin':
        if not f.startswith(bundle + os.sep):
            outside.append((name, f))
    elif not any(f.startswith(s + os.sep) for s in stdlib) and 'lib-dynload' not in f:
        outside.append((name, f))
if outside:
    print('imported from outside the bundle:', outside)
    sys.exit(1)
print('imports ok: only the standard library and the bundle')
" || fail "the farm package imports something from outside the bundle"
# Every module of the package imports on its own, and the one that looks for the plugin's launcher (not in the
# bundle) fails cleanly, as a bundle-only machine would see it.
env -u PYTHONPATH -u EMFDTD_BIN EMFDTD_FARM_HOME="$HOME_PY" "$PY" -I -c "
import importlib, pkgutil, sys
sys.path.insert(0, r'$BP/src')
import emfdtd_plugin.farm as pkg
for m in pkgutil.walk_packages(pkg.__path__, 'emfdtd_plugin.farm.'):
    if not m.name.endswith('.view'):  # the tkinter window needs a display, not a bundle check
        importlib.import_module(m.name)
from emfdtd_plugin.farm import estimate, local_worker
try:
    estimate.default_solver()
except RuntimeError:
    pass  # no solver known and no launcher: a clean, catchable failure
print('every farm module imports; the bundle has no launcher and says so cleanly')
" || fail "a farm module does not import from the bundle, or default_solver crashes without the launcher"
EXPECT=$(sed 's/ dirty=.*//; s/^rev=//' "$B/BUNDLE_INFO")
GOT=$(env -u PYTHONPATH "$PY" -I -c "
import sys
sys.path.insert(0, r'$BP/src')
from emfdtd_plugin.farm import solver_rev
print(solver_rev.agent_build()[0])
") || fail "the bundle cannot read its BUNDLE_INFO"
GOT=$(printf '%s' "$GOT" | tr -d '\r')  # Windows Python ends its lines in CRLF; $(...) strips only the LF
[ "$GOT" = "$EXPECT" ] || fail "the bundle reads agent rev '$GOT', BUNDLE_INFO says '$EXPECT'"
OUT=$(env -u PYTHONPATH EMFDTD_FARM_HOME="$HOME_PY" "$B/emfdtd-farm" status) || fail "emfdtd-farm status failed"
# Windows Python prints the folder with backslashes (pathlib): compare with forward slashes, ignoring case by
# lowering both sides with tr. Not grep -i -F: Git for Windows' GNU grep 3.0 aborts (exit 134) on that pair
# (seen on the PC 2026-12-12).
WANT_HOME=$(printf '%s' "farm state folder: $HOME_PY" | tr 'A-Z' 'a-z')
echo "$OUT" | tr '\\' '/' | tr 'A-Z' 'a-z' | grep -q -F "$WANT_HOME" || fail "status did not use the scratch farm folder: $OUT"
echo "$OUT" | grep -q "worker .* off" || fail "status does not show the worker role off: $OUT"
head -c 10 "$B/emfdtd-farm.cmd" | grep -q "@echo off" || fail "the root Windows launcher is damaged"
# Counted with tr, byte for byte: as many CR as LF (the files are written by the sed above, so a CR elsewhere
# than before an LF does not occur). Not grep, whose handling of CR differs between builds (Windows ports may
# strip it before matching).
for cmdfile in "$B/tools/emfdtd-farm.cmd" "$B/emfdtd-farm.cmd"; do
  cr=$(tr -cd '\r' <"$cmdfile" | wc -c | tr -d ' ')
  lf=$(tr -cd '\n' <"$cmdfile" | wc -c | tr -d ' ')
  [ "$cr" = "$lf" ] && [ "$lf" -gt 0 ] || fail "every line of $cmdfile must end in CRLF ($cr CR, $lf LF)"
done
if [ -f "$DIST/$NAME.zip" ] && command -v unzip >/dev/null 2>&1; then
  unzip -l "$DIST/$NAME.zip" | grep -q "$NAME/tools/emfdtd-farm.cmd" || fail "the zip lacks the Windows launcher"
fi
rm -rf "${DIST:?}/verify" "${DIST:?}/verify-home" "${DIST:?}/stage"
echo "package_farm_agent: ok"
ls -l "$DIST/$NAME".* | awk '{print "  " $5 " bytes  " $NF}'
