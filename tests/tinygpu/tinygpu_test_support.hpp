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
// Python is available for it.
inline fdtd_tg::HelperConfig testConfig() {
  fdtd_tg::HelperConfig c;
  const char* backend = std::getenv("EMFDTD_TINYGPU_BACKEND");
  c.backend = backend && *backend ? backend : "reference";
  const char* py =
      std::getenv(c.backend == "tinygpu" ? "EMFDTD_TINYGPU_PYTHON" : "EMFDTD_TINYGPU_TEST_PYTHON");
  if (c.backend == "tinygpu" && !(py && *py)) // CMake's Python has no tinygrad: the card needs the setup's
    SKIP("no eGPU configured: set EMFDTD_TINYGPU_PYTHON and EMFDTD_TINYGPU_CACHE (docs/tinygpu.md)");
  c.python = py && *py ? py : FDTD_TINYGPU_TEST_PYTHON;
  if (c.python.empty())
    SKIP("no Python for the TinyGPU helper (set EMFDTD_TINYGPU_TEST_PYTHON)");
  c.package = FDTD_TINYGPU_PACKAGE;
  const char* cache = std::getenv("EMFDTD_TINYGPU_CACHE");
  c.cache =
      cache && *cache ? std::filesystem::path(cache) : std::filesystem::path(FDTD_TEST_TMP) / "tinygpu-cache";
  return c;
}

} // namespace tg_test
