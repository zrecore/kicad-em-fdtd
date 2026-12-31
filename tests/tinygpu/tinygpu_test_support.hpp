// Helpers shared by the TinyGPU back end's test files (tests/tinygpu): which device the helper runs on, and
// the boards of the Vulkan back end's scenarios. See tinygpu_engine_test.cpp for the environment variables.
#pragma once
#include <catch2/catch_test_macros.hpp>
#include <cstdlib>
#include <filesystem>

#include "fdtd/solver.hpp"
#include "fdtd_tg/helper_process.hpp"
#include "tinygpu_boards.hpp"

namespace tg_test {

// The helper configuration for the device under test (see the file comment). SKIPs the scenario when no
// Python is available for it. The card takes the configuration emfdtd itself finds
// (fdtd_tg::loadHelperConfig: $EMFDTD_TINYGPU_PYTHON and $EMFDTD_TINYGPU_CACHE, else the setup's
// tinygpu.json; it throws on a broken file). Until 2026-12-27 only the variables counted: `ctest -L tg_card`
// on a set-up Mac without them reported a pass in 0.01 s with 13 of 14 scenarios skipped, the one left
// needing no card (out/repin-20261227/NOTES.md). Each scenario stands for a fresh emfdtd process, so the
// memory of an earlier failed close (a scenario that crashes its helper on purpose) is forgotten here: it
// would refuse every later scenario's engine (fdtd_tg::forgetFailedCloseForTests; clean tests, CLAUDE.md).
inline fdtd_tg::HelperConfig testConfig() {
  fdtd_tg::forgetFailedCloseForTests();
  fdtd_tg::HelperConfig c;
  const char* backend = std::getenv("EMFDTD_TINYGPU_BACKEND");
  c.backend = backend && *backend ? backend : "reference";
  if (c.backend == "tinygpu") { // CMake's Python has no tinygrad: the card needs the setup's
    const auto found = fdtd_tg::loadHelperConfig();
    if (!found)
      SKIP("no eGPU configured: run scripts/tinygpu/setup.sh, or set EMFDTD_TINYGPU_PYTHON and "
           "EMFDTD_TINYGPU_CACHE (docs/tinygpu.md)");
    c.python = found->python;
    c.cache = found->cache;
    c.package = FDTD_TINYGPU_PACKAGE;
    c.guardData = found->guardData; // the card guard's data file, as emfdtd passes it
    return c;
  }
  const char* py = std::getenv("EMFDTD_TINYGPU_TEST_PYTHON");
  c.python = py && *py ? py : FDTD_TINYGPU_TEST_PYTHON;
  if (c.python.empty())
    SKIP("no Python for the TinyGPU helper (set EMFDTD_TINYGPU_TEST_PYTHON)");
  c.package = FDTD_TINYGPU_PACKAGE;
  const char* cache = std::getenv("EMFDTD_TINYGPU_CACHE");
  c.cache =
      cache && *cache ? std::filesystem::path(cache) : std::filesystem::path(FDTD_TEST_TMP) / "tinygpu-cache";
  c.guardData = std::filesystem::path(FDTD_DATA_DIR) / "card_guard.json"; // the card guard's data file
  return c;
}

} // namespace tg_test
