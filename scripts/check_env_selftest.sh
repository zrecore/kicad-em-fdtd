#!/bin/sh
# Self-test of scripts/check_env.sh, the environment cleaning scripts/check.sh does before anything else: plants
# the dangerous values a caller could have exported (a real eGPU as the TinyGPU device, the card test opt-in, a
# card guard TEST data file, a Vulkan or TinyGPU device selector, sanitizer options that turn a finding into exit
# 0, compiler flags, a Python path) and proves each one is gone, or forced to its safe value, in what a child of
# check.sh would see; also that the queue's and check.sh's own variables survive and that check.sh calls the
# cleaner first and forces the reference device on every ctest line. No build, no test run, no GPU: env only, a
# fraction of a second. Run by ctest (label cpu) and by hand: sh scripts/check_env_selftest.sh. Exit 0 when every
# assertion holds, 1 otherwise (each failure named).
set -u
cd "$(dirname "$0")/.." || exit 1 # no set -e here: a failed cd would check whatever folder it was run from
FAILS=0

# Prints one failure line and counts it; $1 is what was expected.
fail() {
  echo "check_env_selftest: FAIL: $1"
  FAILS=$((FAILS + 1))
}

# The environment a child process of check.sh sees after the cleaning, one NAME=VALUE per line, with the planted
# values below set first. env(1), not `VAR=x function`: macOS /bin/sh keeps such a VAR set after the function
# returns (CLAUDE.md, "Clean tests, no contamination"). The planted multi-line value checks that a value line
# shaped like NAME=VALUE does not break the cleaning.
AFTER=$(env \
  EMFDTD_TINYGPU_BACKEND=tinygpu \
  EMFDTD_TINYGPU_TESTING=1 \
  EMFDTD_TINYGPU_TESTS=1 \
  EMFDTD_TINYGPU_TEST_SENSORS=/planted/sensors.json \
  EMFDTD_TINYGPU_TEST_HOOK=hang:STEP:3 \
  EMFDTD_TINYGPU_TRACE=/planted/trace.jsonl \
  EMFDTD_TINYGPU_CACHE=/planted/cache \
  EMFDTD_TINYGPU_PYTHON=/planted/python \
  EMFDTD_TINYGPU_RUSD_ORDER=unlink-first \
  EMFDTD_CARD_GUARD_TEST_DATA=/planted/low.json \
  EMFDTD_DEVICE=planted-egpu-uuid \
  EMFDTD_THREADS=1 \
  EMFDTD_STAGED_BUFFERS=1 \
  EMFDTD_VALIDATE=1 \
  EMFDTD_MEMORY_PRESSURE=normal \
  EMFDTD_TEST_HOST_RAM=1,1 \
  EMFDTD_TEST_CARD_ALARM=2,stop,-,880 \
  EMFDTD_FARM_STUB_LOG=/planted/stub.log \
  EMFDTD_FARM_COMMAND=/planted/farm \
  EMFDTD_PYTHON=/planted/python \
  EMFDTD_OPEN_URL_LOG=/planted/url.log \
  EMFDTD_UI_FONT=system \
  EMFDTD_DRC_CALLS=/planted/drc.calls \
  EMFDTD_BIN=/planted/emfdtd \
  ASAN_OPTIONS=exitcode=0:halt_on_error=0 \
  UBSAN_OPTIONS=exitcode=0 \
  LSAN_OPTIONS=exitcode=0 \
  TSAN_OPTIONS=exitcode=0 \
  CC=/planted/cc CXX=/planted/c++ CFLAGS=-O0 CXXFLAGS=-fsanitize-recover=all CPPFLAGS=-UNDEBUG \
  OBJCXXFLAGS=-O0 LDFLAGS=-L/planted CMAKE_TOOLCHAIN_FILE=/planted/toolchain.cmake \
  PYTHONPATH=/planted/py PYTHONHOME=/planted/home PYTHONUSERBASE=/planted/user \
  GIT_DIR=/planted/git GIT_WORK_TREE=/planted \
  EMFDTD_CPU_HELD=1 EMFDTD_CPU_CORES=8 EMFDTD_CPU_CORES_GRANTED=4 EMFDTD_CPU_LOCK=/tmp/emfdtd_cpu.lock \
  EMFDTD_NO_CCACHE=1 EMFDTD_HELPER_VENV_ROOT=/kept/root EMFDTD_FARM_HOME=/kept/farm \
  VK_ICD_FILENAMES=/kept/icd.json \
  PLANTED_MULTILINE="first
EMFDTD_CPU_CORES_GRANTED=from-a-value-line" \
  sh -c '. scripts/check_env.sh && check_env_clean >/dev/null && env')

# Fails unless no line of $AFTER names the variable $1.
absent() {
  if printf '%s\n' "$AFTER" | grep -q "^$1="; then fail "$1 should be removed"; fi
}

# Fails unless $AFTER has exactly the line $1=$2.
present() {
  if ! printf "%s\n" "$AFTER" | grep -qxF "$1=$2"; then fail "$1 should be $2"; fi
}

# removed: the card's paths first, then everything else that weakens or changes what check.sh tests
for v in EMFDTD_TINYGPU_TESTING EMFDTD_TINYGPU_TESTS EMFDTD_TINYGPU_TEST_SENSORS EMFDTD_TINYGPU_TEST_HOOK \
  EMFDTD_TINYGPU_TRACE EMFDTD_TINYGPU_CACHE EMFDTD_TINYGPU_PYTHON EMFDTD_TINYGPU_RUSD_ORDER \
  EMFDTD_CARD_GUARD_TEST_DATA EMFDTD_DEVICE EMFDTD_THREADS EMFDTD_STAGED_BUFFERS EMFDTD_VALIDATE \
  EMFDTD_MEMORY_PRESSURE EMFDTD_TEST_HOST_RAM EMFDTD_TEST_CARD_ALARM EMFDTD_FARM_STUB_LOG EMFDTD_FARM_COMMAND \
  EMFDTD_PYTHON EMFDTD_OPEN_URL_LOG EMFDTD_UI_FONT EMFDTD_DRC_CALLS EMFDTD_BIN ASAN_OPTIONS UBSAN_OPTIONS \
  LSAN_OPTIONS TSAN_OPTIONS CC CXX CFLAGS CXXFLAGS CPPFLAGS OBJCXXFLAGS LDFLAGS \
  CMAKE_TOOLCHAIN_FILE PYTHONPATH PYTHONHOME PYTHONUSERBASE GIT_DIR GIT_WORK_TREE; do
  absent "$v"
done
# forced: the TinyGPU side of every test is the reference device, never a card
present EMFDTD_TINYGPU_BACKEND reference
# kept: the CPU queue's variables (it sets and reads them), check.sh's own switches, the farm folder the stale-pin
# check reads, the Vulkan driver choice (the gpu-driver-check skill sets it on purpose), and the toolchain's PATH
present EMFDTD_CPU_HELD 1
present EMFDTD_CPU_CORES 8
present EMFDTD_CPU_CORES_GRANTED 4
present EMFDTD_CPU_LOCK /tmp/emfdtd_cpu.lock
present EMFDTD_NO_CCACHE 1
present EMFDTD_HELPER_VENV_ROOT /kept/root
present EMFDTD_FARM_HOME /kept/farm
present VK_ICD_FILENAMES /kept/icd.json
present PATH "$PATH"

# The kept names are printed (names only: a value can be a secret), so a run's log shows what came through.
REPORT=$(env EMFDTD_HELPER_VENV_ROOT=/kept/root EMFDTD_TINYGPU_TESTING=1 \
  sh -c '. scripts/check_env.sh && check_env_clean')
case "$REPORT" in
  *EMFDTD_HELPER_VENV_ROOT*) ;;
  *) fail "the report should name the kept EMFDTD_HELPER_VENV_ROOT (got: $REPORT)" ;;
esac
case "$REPORT" in
  *EMFDTD_TINYGPU_TESTING*) fail "the report should not name a removed variable (got: $REPORT)" ;;
esac

# check.sh itself: the cleaner runs before the first command after the cd, and every ctest line forces the
# reference device on its own as well (a second guard should the cleaning ever be skipped or reordered)
FIRST=$(sed -n '/^cd "\$(dirname "\$0")\/\.\."/,$p' scripts/check.sh | grep -v '^ *#' | sed -n '2,3p')
case "$FIRST" in
  ". scripts/check_env.sh
check_env_clean") ;;
  *) fail "check.sh should source scripts/check_env.sh and call check_env_clean right after its cd (got: $FIRST)" ;;
esac
CTEST_LINES=$(grep -c 'ctest --preset' scripts/check.sh)
# the prefix may sit before scripts/test_counts.py, which runs ctest with its environment (docs/lessons.md 66)
FORCED_LINES=$(grep -cE 'env EMFDTD_TINYGPU_BACKEND=reference (python3 -I scripts/test_counts\.py )?ctest --preset' scripts/check.sh)
if [ "$CTEST_LINES" -eq 0 ] || [ "$CTEST_LINES" -ne "$FORCED_LINES" ]; then
  fail "every ctest line in check.sh should start with env EMFDTD_TINYGPU_BACKEND=reference ($FORCED_LINES of $CTEST_LINES do)"
fi

if [ "$FAILS" -ne 0 ]; then
  echo "check_env_selftest: $FAILS failure(s)"
  exit 1
fi
echo "check_env_selftest: ok"
