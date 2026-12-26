// Helpers shared by the TinyGPU back end's test files (tests/tinygpu): which device the helper runs on, and
// the boards of the Vulkan back end's scenarios. See tinygpu_engine_test.cpp for the environment variables.
#pragma once
#include <array>
#include <catch2/catch_test_macros.hpp>
#include <cmath>
#include <cstdlib>
#include <filesystem>
#include <vector>

#include "fdtd/solver.hpp"
#include "fdtd_tg/helper_process.hpp"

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

// A pulse in Ez at node (i, j, k) of a solver (the GPU scenarios' seed).
inline void seedPulse(fdtd::Solver<float>& s, std::size_t i, std::size_t j, std::size_t k) {
  s.mutableField(fdtd::Kind::E, fdtd::Z)[s.grid().nodeIndex(i, j, k)] = 1.0f;
}

// Graded edges: `cells` cells starting at 1 mm, each `ratio` times the last.
inline std::array<std::vector<double>, 3> gradedEdges(int cells, double ratio) {
  std::array<std::vector<double>, 3> edges;
  for (auto& e : edges) {
    double x = 0;
    e.push_back(x);
    for (int i = 0; i < cells; ++i)
      e.push_back(x += 1e-3 * std::pow(ratio, i));
  }
  return edges;
}

// A 50 ohm port's pulse (the GPU scenarios' waveform).
inline double pulse(double t) {
  const double tau = 2e-11, u = (t - 4 * tau) / tau;
  return -u * std::exp(-u * u);
}

} // namespace tg_test
