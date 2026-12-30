# shellcheck shell=sh
# The environment scripts/check.sh runs in (sourced, POSIX sh; scripts/check_env_selftest.sh proves it): check.sh
# inherits its caller's whole environment, and some variables would make a "check: ok" test less than it says or
# reach real hardware. The near miss behind it (docs/lessons.md 65): the tg_cross ctest sets no TinyGPU device, so
# a caller with EMFDTD_TINYGPU_BACKEND=tinygpu exported and an eGPU switched on got an unattended open of a real
# card from `check.sh --gpu` (cards are opened only in attended sessions or by the farm with the card guard:
# docs/hazards.md).
#
# Why a denylist with forced values and a printed remainder, not `env -i` and an allowlist: the toolchain needs
# variables we cannot list ahead (Xcode's DEVELOPER_DIR and SDKROOT, the Vulkan SDK's, ccache's, the shell's PATH,
# HOME for ccache's cache and the stale farm pin check), and the CPU queue sets EMFDTD_CPU_* for the jobs it
# grants. An allowlist would break a working toolchain for an unknown variable; a denylist removes what we know
# is harmful, and every EMFDTD_* name that comes through is printed, so a new one is seen in the log.
#
# Removed, and why:
# - EMFDTD_TINYGPU_*, EMFDTD_CARD_GUARD_*: the TinyGPU device, the card test opt-in (TESTING, TESTS), test
#   sensors, data and hooks, traces, the helper's Python and cache. The tests that need one set it themselves.
# - EMFDTD_DEVICE: emfdtd opens the device it names, a TinyGPU card included (apps/emfdtd/main.cpp).
# - EMFDTD_THREADS (would run every parallel path on fewer threads than CI), EMFDTD_STAGED_BUFFERS and
#   EMFDTD_VALIDATE (other code paths than CI's), EMFDTD_MEMORY_PRESSURE (fixes the memory guard's reading, so
#   check.sh's own guard would never stop), EMFDTD_TEST_* and EMFDTD_FARM_STUB_* (test aids), EMFDTD_FARM_COMMAND,
#   EMFDTD_PYTHON, EMFDTD_OPEN_URL_LOG, EMFDTD_UI_FONT, EMFDTD_DRC_CALLS, EMFDTD_BIN (each set by the check that
#   needs it; ui_card_guard_check.sh and the first runs of ui_drc_check.sh set no farm command or font, so a
#   caller's would reach the window there).
# - ASAN_OPTIONS, UBSAN_OPTIONS, LSAN_OPTIONS, TSAN_OPTIONS, MSAN_OPTIONS: `exitcode=0` turns a finding into a
#   pass. The ci test preset overrides ASAN_OPTIONS and VK_LAYER_PATH, but UBSAN_OPTIONS and LSAN_OPTIONS pass
#   through ctest (measured with a planted value, cmake 4.4.4, 2026-12-30), and the build/ci binary also runs
#   outside ctest (scripts/solver_rev_check.py).
# - CC, CXX, OBJC, OBJCXX, CFLAGS, CXXFLAGS, CPPFLAGS, OBJCFLAGS, OBJCXXFLAGS, LDFLAGS, CMAKE_TOOLCHAIN_FILE: a
#   fresh configure would take them (e.g. -fsanitize-recover=all, or a hardening mode undefined); the presets
#   choose the compiler and flags, as on CI.
# - PYTHON*: PYTHONPATH and PYTHONHOME change which modules every python3 step imports (several run without -I),
#   as scripts/helper_suite.py already removes them; tests that need PYTHON set it themselves.
# - GIT_DIR, GIT_WORK_TREE, GIT_INDEX_FILE: point git at another tree, so the --fast clang-tidy decision would
#   read the wrong diff.
# Forced: EMFDTD_TINYGPU_BACKEND=reference (the TinyGPU side of every ctest is the reference device; the ctest lines
# in check.sh also pass it themselves).
# Kept on purpose: EMFDTD_CPU_* (the queue's: it sets HELD and CORES_GRANTED for its jobs; LOCK, SLOTS, NICE and CORES
# are its caller settings, and a stale EMFDTD_CPU_LOCK, like PGSTROM_TEST_LOCK for the GPU lock, would take check.sh
# out of the shared queue without weakening its verdict, so both are printed), EMFDTD_NO_CCACHE, EMFDTD_HELPER_PYTHON, EMFDTD_HELPER_VENV_ROOT,
# EMFDTD_TIDY_JOBS, CLANG_FORMAT, CMAKE_BUILD_PARALLEL_LEVEL (check.sh and its steps read them as switches),
# EMFDTD_FARM_HOME (the stale-pin check must find the real farm agent wherever it was moved; the plugin suite
# removes it for its own run), VK_ICD_FILENAMES and other VK_* (the gpu-driver-check skill picks the Vulkan driver
# this way; the ci preset sets VK_LAYER_PATH itself), HOME and TMPDIR (the toolchain's; the plugin and helper suites
# get fresh ones, and emfdtd's TinyGPU lock ignores TMPDIR). DYLD_* never reaches this shell: macOS strips it when
# a protected binary such as /bin/sh starts.

# Removes the variables above from this shell's environment (the exported ones, which children inherit), exports
# EMFDTD_TINYGPU_BACKEND=reference, and prints one line naming every EMFDTD_*, VK_*, CMAKE_*, CLANG_FORMAT and PGSTROM_TEST_LOCK variable
# still set (names only: a value can be a secret). Never fails.
check_env_clean() {
  # names only: a line counts when it starts with a valid identifier and "="; a value line of a multi-line
  # variable that looks like one can only cause the unset of a name that is denied anyway
  for _ce_name in $(env | sed -n 's/^\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p'); do
    case "$_ce_name" in
      EMFDTD_TINYGPU_* | EMFDTD_CARD_GUARD_* | EMFDTD_TEST_* | EMFDTD_FARM_STUB_* | PYTHON*) unset "$_ce_name" ;;
      EMFDTD_DEVICE | EMFDTD_THREADS | EMFDTD_STAGED_BUFFERS | EMFDTD_VALIDATE | EMFDTD_MEMORY_PRESSURE) unset "$_ce_name" ;;
      EMFDTD_FARM_COMMAND | EMFDTD_PYTHON | EMFDTD_OPEN_URL_LOG | EMFDTD_UI_FONT | EMFDTD_DRC_CALLS | EMFDTD_BIN) unset "$_ce_name" ;;
      ASAN_OPTIONS | UBSAN_OPTIONS | LSAN_OPTIONS | TSAN_OPTIONS | MSAN_OPTIONS) unset "$_ce_name" ;;
      CC | CXX | OBJC | OBJCXX | CFLAGS | CXXFLAGS | CPPFLAGS | OBJCFLAGS | OBJCXXFLAGS | LDFLAGS) unset "$_ce_name" ;;
      CMAKE_TOOLCHAIN_FILE | GIT_DIR | GIT_WORK_TREE | GIT_INDEX_FILE) unset "$_ce_name" ;;
    esac
  done
  EMFDTD_TINYGPU_BACKEND=reference
  export EMFDTD_TINYGPU_BACKEND
  _ce_kept=""
  for _ce_name in $(env | sed -n 's/^\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p' | sort -u); do
    case "$_ce_name" in
      EMFDTD_TINYGPU_BACKEND) ;; # forced above, not the caller's
      EMFDTD_* | VK_* | CLANG_FORMAT | CMAKE_* | PGSTROM_TEST_LOCK)
        # set for real, not a value line of a multi-line variable (the name is an identifier: safe to expand)
        eval "_ce_set=\${$_ce_name+x}"
        if [ -n "$_ce_set" ]; then _ce_kept="$_ce_kept $_ce_name"; fi
        ;;
    esac
  done
  if [ -n "$_ce_kept" ]; then
    echo "check.sh: environment kept from the caller:$_ce_kept (scripts/check_env.sh removes the rest)"
  fi
  unset _ce_name _ce_kept _ce_set
}
