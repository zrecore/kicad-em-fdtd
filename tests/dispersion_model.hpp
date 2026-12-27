// Dispersive models the wideband dielectric scenarios share (CPU in tests/cpu/dispersion_solver_test.cpp, GPU
// in tests/gpu/dispersion_gpu_test.cpp and tests/gpu/checkpoint_gpu_test.cpp), so the GPU is checked on the
// very models the CPU scenarios measured.
#pragma once
#include <algorithm>
#include <cmath>
#include <complex>
#include <cstdint>
#include <map>
#include <numbers>
#include <string>
#include <tuple>
#include <utility>
#include <vector>

#include "app/prepare.hpp"
#include "app/settings.hpp"
#include "board/dielectric.hpp"
#include "board/snapshot.hpp"
#include "board/voxelize.hpp"
#include "core/dispersion.hpp"
#include "core/units.hpp"
#include "fdtd/grid.hpp"
#include "fdtd/solver.hpp"
#include "sim/simulation.hpp"

namespace dispersion_test {

constexpr double kLowHz = 1e3, kHighHz = 1e12; // the D-S corners of data/fab_profiles.json, passed explicitly

// The shipped catalog (radio profiles and fab_profiles.json with its wideband_dielectric block).
inline const app::Catalog& catalog() {
  static const app::Catalog c = app::Catalog::load(std::string(FDTD_DATA_DIR) + "/radio_profiles.json");
  return c;
}

// A solver material from a pole material.
inline fdtd::Material toMaterial(const core::PoleMaterial& pm) {
  fdtd::Material m{pm.epsInf, pm.sigma, false};
  m.deltaEps = pm.deltaEps;
  return m;
}

// The fitted FR-4 of the plan (4.5 / 0.02 at 2.75 GHz) over 0.5-5 GHz: shape and material (N = 3).
inline std::pair<core::DebyeShape, core::PoleMaterial> fr4Wide() {
  const std::vector<std::pair<double, double>> m{{4.5, 0.02}};
  const core::DebyeShape shape = core::fitDebyeShape(0.5e9, 5e9, 2.75e9, m, kLowHz, kHighHz);
  return {shape, core::poleMaterial(shape, 4.5, 0.02)};
}

// A small dispersive solver with CPML, a lumped port and a slab of `pm` (poles `poles`) through its middle:
// 16 x 16 x 16 cells of 1 mm, the slab in z cells 6 to 9 of x, y 3 to 12; the port drives a 0.5-5 GHz pulse.
inline fdtd::Solver<float> slabSolver(const std::vector<double>& poles, const core::PoleMaterial& pm) {
  const fdtd::Grid grid = fdtd::Grid::uniform({16, 16, 16}, {0.016, 0.016, 0.016});
  fdtd::Solver<float> s(grid, 0.95);
  s.setPoles(poles);
  std::vector<std::uint8_t> cells(grid.cellCount(), 0);
  for (std::size_t k = 6; k < 10; ++k)
    for (std::size_t j = 3; j < 13; ++j)
      for (std::size_t i = 3; i < 13; ++i)
        cells[grid.cellIndex(i, j, k)] = 1;
  s.setMaterials({fdtd::Material{}, toMaterial(pm)}, std::move(cells));
  s.enableCpml({.cells = 4});
  const auto pulse = sim::bandPulse(0.5e9, 5e9);
  s.addLumpedPort({8, 8, 7, fdtd::Z, 50.0, pulse});
  return s;
}

// The S6 cavity before its ring-down: a 20 x 1 x 20-cell PEC box of 1 mm cells filled with `m` (poles of
// `shape` only when `poles`), E_y set to mode (mode, mode), P = 0, Courant 0.99.
inline fdtd::Solver<float> cavitySolver(const core::DebyeShape& shape, const core::PoleMaterial& m,
                                        bool poles, int mode) {
  const std::size_t n = 20;
  const double h = 1e-3;
  const fdtd::Grid grid = fdtd::Grid::uniform({n, 1, n}, {n * h, h, n * h});
  fdtd::Solver<float> s(grid, 0.99);
  if (poles)
    s.setPoles(shape.poleHz);
  s.setMaterials({toMaterial(m)}, std::vector<std::uint8_t>(grid.cellCount(), 0));
  auto ey = s.mutableField(fdtd::Kind::E, fdtd::Y);
  for (std::size_t k = 0; k <= n; ++k)
    for (std::size_t i = 0; i <= n; ++i)
      ey[grid.nodeIndex(i, 0, k)] = static_cast<float>(std::sin(mode * std::numbers::pi * i / n) *
                                                       std::sin(mode * std::numbers::pi * k / n));
  return s;
}

// A 30 mm two-layer board with a 1.6 mm core of loss tangent tanD and relative permittivity er (4.5 unless
// given) and a vertical port (as the loss-note tests).
inline board::Snapshot twoLayerBoard(double tanD, double er = 4.5) {
  return board::parseSnapshot(
      R"({"format":"kicad-em-fdtd.snapshot","version":1,"board":{"name":"t"},
      "outline":[[0,0],[0.03,0],[0.03,0.03],[0,0.03]],
      "stackup":[{"name":"F.Cu","kind":"copper"},
                 {"name":"core","kind":"dielectric","thickness":0.0016,"epsilon_r":)" +
      std::to_string(er) + R"(,"loss_tangent":)" +
      std::to_string(tanD) + R"(},
                 {"name":"B.Cu","kind":"copper"}],
      "copper":[{"layer":"B.Cu","owner":"","net":"G","polygon":[[-0.001,-0.001],[0.031,-0.001],[0.031,0.031],[-0.001,0.031]]},
                {"layer":"F.Cu","owner":"","net":"S","polygon":[[0.010,0.010],[0.020,0.010],[0.020,0.020],[0.010,0.020]]}],
      "vias":[],"components":[],
      "ports":[{"name":"P1","layer":"F.Cu","layer_b":"B.Cu","a":[0.015,0.012],"width":0,"impedance":50}]})");
}

// The two-layer board of loss tangent tanD prepared with the band [loGhz, hiGhz] (no sweep margin, coarse
// mesh) and the given dielectric model; made once per combination (Catch2 reruns a scenario's body for each
// THEN).
inline const app::Prepared& prepareWith(double tanD, const std::string& model, double loGhz, double hiGhz) {
  static std::map<std::tuple<double, std::string, double, double>, app::Prepared> cache;
  const auto key = std::make_tuple(tanD, model, loGhz, hiGhz);
  if (const auto it = cache.find(key); it != cache.end())
    return it->second;
  app::Settings s(catalog());
  s.set("band_min_ghz", loGhz);
  s.set("band_max_ghz", hiGhz);
  s.set("sweep_margin_fraction", 0.0);
  s.set("mesh_preset", std::string("coarse"));
  s.set("dielectric_model", model);
  return cache.emplace(key, app::prepare(twoLayerBoard(tanD), s, board::Selection{})).first->second;
}

// A small lossy board for whole-run checks that must stay fast under the CI sanitizers (docs/lessons.md 17):
// the checkpoint scenarios' two pads with a 50 ohm port and a 100 ohm load, on a 0.8 mm core of er 4.4 and
// tan d 0.02, 1 mm lateral cells and 8 mm of air (about 14 000 cells), voxelized for f0 = 2.75 GHz.
// `wideband`: the core fitted over 0.5-5 GHz (N = 3, board::applyWidebandDielectric), else the constant
// model.
inline board::Model smallLossyModel(bool wideband) {
  const board::Snapshot snap = board::parseSnapshot(R"({"format":"kicad-em-fdtd.snapshot","version":1,
    "board":{"name":"load"},
    "outline":[[0,0],[0.01,0],[0.01,0.01],[0,0.01]],
    "stackup":[{"name":"F.Cu","kind":"copper"},
               {"name":"core","kind":"dielectric","thickness":0.0008,"epsilon_r":4.4,"loss_tangent":0.02}],
    "copper":[{"layer":"F.Cu","owner":"","net":"A","polygon":[[0.0012,0.0012],[0.0029,0.0012],[0.0029,0.0088],[0.0012,0.0088]]},
              {"layer":"F.Cu","owner":"","net":"B","polygon":[[0.0051,0.0012],[0.0088,0.0012],[0.0088,0.0088],[0.0051,0.0088]]}],
    "vias":[],"components":[],
    "ports":[{"name":"P1","layer":"F.Cu","a":[0.003,0.004],"b":[0.005,0.004],"width":0.0022,"impedance":50},
             {"name":"load","layer":"F.Cu","a":[0.003,0.007],"b":[0.005,0.007],"width":0.0022,"impedance":100}]})");
  const board::GridPlan plan{
      .lateralCell = 1e-3, .maxDielectricCell = 0.4e-3, .airMargin = 8e-3, .airCell = 1e-3};
  board::Model m = board::voxelize(snap, board::Selection{}, plan, 2.75e9);
  if (wideband)
    board::applyWidebandDielectric(m, 0.5e9, 5e9, 2.75e9, kLowHz, kHighHz);
  return m;
}

// Run options for smallLossyModel: S11 over 0.5-5 GHz at 11 points, a 6-cell CPML, the stop rule off so a run
// lasts exactly `steps` steps on every engine.
inline sim::RunOptions smallLossyOptions(std::size_t steps) {
  sim::RunOptions opt;
  opt.fMinHz = 0.5e9;
  opt.fMaxHz = 5e9;
  opt.points = 11;
  opt.cpmlCells = 6;
  opt.decay = 0;
  opt.maxSteps = steps;
  return opt;
}

// The S6 cavity's 3-20 GHz fit of FR-4 4.5 / 0.02 at the band centre (N = 3): shape and material.
inline std::pair<core::DebyeShape, core::PoleMaterial> s6Fit() {
  const std::vector<std::pair<double, double>> mat{{4.5, 0.02}};
  const core::DebyeShape shape = core::fitDebyeShape(3e9, 20e9, 11.5e9, mat, kLowHz, kHighHz);
  return {shape, core::poleMaterial(shape, 4.5, 0.02)};
}

// FR-4 4.5 / 0.02 as the constant model makes it at f0 (Hz): eps_r 4.5 and the band-centre conductivity.
inline core::PoleMaterial constantFr4(double f0) {
  core::PoleMaterial c;
  c.epsInf = 4.5;
  c.sigma = 2 * std::numbers::pi * f0 * fdtd::units::kEps0 * 4.5 * 0.02;
  return c;
}

// The worst S11 difference of two runs at the same frequencies: relative to |S11| where |S11| > `split`,
// absolute elsewhere (the GPU scenarios split at 0.3, the TinyGPU/Vulkan cross scenarios at 1e-3).
struct S11Gap {
  double relative = 0, absolute = 0;
};
// See S11Gap: the two worst differences of a and b.
inline S11Gap s11Gap(const fdtd::SParam1& a, const fdtd::SParam1& b, double split = 0.3) {
  S11Gap g;
  for (std::size_t i = 0; i < a.s11.size(); ++i) {
    const double mag = std::abs(a.s11[i]), d = std::abs(a.s11[i] - b.s11[i]);
    if (mag > split)
      g.relative = std::max(g.relative, d / mag);
    else
      g.absolute = std::max(g.absolute, d);
  }
  return g;
}

} // namespace dispersion_test
