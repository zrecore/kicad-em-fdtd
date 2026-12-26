// Boards shared by the TinyGPU back end's tests and the watchdog's stand-in for emfdtd
// (tinygpu_watchdog_driver.cpp), which has no Catch2: grids, the GPU scenarios' pulse, and the watchdog's
// run.
#pragma once
#include <array>
#include <cmath>
#include <cstddef>
#include <memory>
#include <vector>

#include "fdtd/solver.hpp"

namespace tg_test {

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

// The watchdog scenarios' run: a graded 16-cell box with a 4-cell CPML and a 50 ohm port driven by the pulse
// (small, so a step chunk takes milliseconds and the card's GSP boot dominates).
inline std::unique_ptr<fdtd::Solver<float>> watchdogBoard() {
  auto s = std::make_unique<fdtd::Solver<float>>(fdtd::Grid(gradedEdges(16, 1.02)), 0.95);
  s->enableCpml({.cells = 4});
  s->addLumpedPort({8, 8, 7, fdtd::Z, 50.0, pulse});
  return s;
}

} // namespace tg_test
