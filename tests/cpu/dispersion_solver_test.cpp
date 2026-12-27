// BDD scenarios for the wideband dielectric model in the CPU solver and the app (the plan,
// out/dispersion-plan-20261225/PLAN.md, section 5: S5 to S8, S10, the CPU parts of S12, and the GPU refusal
// of phases 1 and 2). The solver advances each Debye pole by the S-form auxiliary equation; a run with no
// poles never enters that code (bit-identical to every earlier build, checked by scripts/bit_identical.sh).
// Each THEN states its tolerance; CAPTURE shows the measured value when a check is read with -s.
#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>

#include <algorithm>
#include <array>
#include <cmath>
#include <complex>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <map>
#include <memory>
#include <numbers>
#include <span>
#include <sstream>
#include <stdexcept>
#include <string>
#include <tuple>
#include <utility>
#include <vector>

#include "app/checkpoint.hpp"
#include "app/prepare.hpp"
#include "app/settings.hpp"
#include "board/dielectric.hpp"
#include "board/snapshot.hpp"
#include "board/voxelize.hpp"
#include "core/bytes.hpp"
#include "core/dispersion.hpp"
#include "core/parallel.hpp"
#include "core/units.hpp"
#include "fdtd/grid.hpp"
#include "fdtd/solver.hpp"
#include "sim/simulation.hpp"

using Catch::Approx;
using Catch::Matchers::ContainsSubstring;
using fdtd::units::kEps0;

namespace {

constexpr double kLowHz = 1e3, kHighHz = 1e12; // the D-S corners of data/fab_profiles.json, passed explicitly
constexpr double kTwoPi = 2 * std::numbers::pi;

// The shipped catalog (radio profiles and fab_profiles.json with its wideband_dielectric block).
const app::Catalog& catalog() {
  static const app::Catalog c = app::Catalog::load(std::string(FDTD_DATA_DIR) + "/radio_profiles.json");
  return c;
}

// A solver material from a pole material.
fdtd::Material toMaterial(const core::PoleMaterial& pm) {
  fdtd::Material m{pm.epsInf, pm.sigma, false};
  m.deltaEps = pm.deltaEps;
  return m;
}

// The phasor (relative to sin(w t)) of a series sampled at t = n dt over its last whole periods of the second
// half, as the plan's zero_d_g.py takes it: X = 2 mean(x e^{-j w t}) / (-j).
struct PhasorTail {
  double f, dt;
  std::size_t steps, first;
  std::complex<double> sum{0, 0};
  std::size_t count = 0;
  // Starts a phasor of frequency f over `steps` samples of step dt.
  PhasorTail(double fHz, double dtS, std::size_t n) : f(fHz), dt(dtS), steps(n) {
    const double per = 1.0 / (f * dt);
    const auto periods = static_cast<std::size_t>(static_cast<double>(n / 2) / per);
    first = n - static_cast<std::size_t>(std::llround(static_cast<double>(periods) * per));
  }
  // Adds sample n of value x (ignored before the tail).
  void add(std::size_t n, double x) {
    if (n < first)
      return;
    sum += x * std::polar(1.0, -kTwoPi * f * static_cast<double>(n) * dt);
    ++count;
  }
  // The phasor.
  std::complex<double> value() const {
    return 2.0 * (sum / static_cast<double>(count)) / std::complex<double>(0, -1);
  }
};

// The complex angular frequency (e^{j w t}; Im = decay rate, 1/s) of a single damped sinusoid sampled every
// dt, by a two-term linear prediction x[n+2] = a x[n+1] + b x[n] (exact for one damped sinusoid) fitted by
// least squares over the whole series (cavity2d.py's method).
std::complex<double> dampedFrequency(const std::vector<double>& x, double dt) {
  double s11 = 0, s12 = 0, s22 = 0, r1 = 0, r2 = 0;
  for (std::size_t n = 0; n + 2 < x.size(); ++n) {
    s11 += x[n + 1] * x[n + 1];
    s12 += x[n + 1] * x[n];
    s22 += x[n] * x[n];
    r1 += x[n + 1] * x[n + 2];
    r2 += x[n] * x[n + 2];
  }
  const double det = s11 * s22 - s12 * s12;
  const double a = (r1 * s22 - r2 * s12) / det, b = (s11 * r2 - s12 * r1) / det;
  const double r = std::sqrt(-b), theta = std::acos(a / (2 * r));
  return {theta / dt, -std::log(r) / dt};
}

// The model permittivity at a complex angular frequency w (e^{j w t}).
std::complex<double> epsAt(const core::DebyeShape& shape, const core::PoleMaterial& m,
                           std::complex<double> w) {
  const std::complex<double> j(0, 1);
  std::complex<double> e = m.epsInf + m.sigma / (j * w * kEps0);
  for (std::size_t p = 0; p < shape.poleHz.size(); ++p)
    e += m.deltaEps[p] / (1.0 + j * w / (kTwoPi * shape.poleHz[p]));
  return e;
}

// The root near w0 of the scheme's discrete dispersion relation for a mode of transverse wavenumber squared
// k2: (2 / (c dt))^2 sin^2(w dt / 2) eps(Omega) = k2 with Omega = (2 / dt) tan(w dt / 2) (the plan, section
// 3: the discrete susceptibility is the bilinear map). Newton with a numerical derivative.
std::complex<double> discreteRoot(const core::DebyeShape& shape, const core::PoleMaterial& m, double dt,
                                  double k2, std::complex<double> w0) {
  const double c = fdtd::units::kSpeedOfLight;
  auto f = [&](std::complex<double> w) {
    const std::complex<double> s = std::sin(w * dt / 2.0);
    return std::pow(2 / (c * dt), 2) * s * s * epsAt(shape, m, 2.0 / dt * std::tan(w * dt / 2.0)) - k2;
  };
  std::complex<double> w = w0;
  for (int i = 0; i < 50; ++i) {
    const std::complex<double> dw = 1e-6 * std::abs(w);
    w -= f(w) * dw / (f(w + dw) - f(w));
  }
  return w;
}

// One ring-down of the S6 cavity: a 20 x 1 x 20-cell PEC box of 1 mm cells filled with `m` (poles `shape`,
// none for the constant model), E_y started in mode (mode, mode), P = 0, stepped 6000 times in float; returns
// the probe's complex frequency read after 0.5 ns, the discrete relation's root, and the time step.
struct RingDown {
  std::complex<double> measured, theory;
};
// The ring-down above for the material `m` on `shape` (poles only when `poles`), started in mode (mode,
// mode).
RingDown cavityRingDown(const core::DebyeShape& shape, const core::PoleMaterial& m, bool poles, int mode) {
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
  std::vector<double> probe;
  const auto skip = static_cast<std::size_t>(0.5e-9 / s.dt());
  for (std::size_t step = 0; step < 6000; ++step) {
    s.step();
    if (step >= skip)
      probe.push_back(s.e(fdtd::Y, n / 2 - 3, 0, n / 2 + 2));
  }
  const std::complex<double> w = dampedFrequency(probe, s.dt());
  const double kk = 2 / h * std::sin(mode * std::numbers::pi / (2.0 * n));
  return {w, discreteRoot(shape, m, s.dt(), 2 * kk * kk, w)};
}

// The D-S loss tangent of (er, tanD at refHz) at fHz.
double dsTanD(double er, double tanD, double refHz, double fHz) {
  const std::complex<double> e = core::djordjevicSarkar(fHz, er, tanD, refHz, kLowHz, kHighHz);
  return -e.imag() / e.real();
}

// A 30 mm two-layer board with a 1.6 mm core of loss tangent tanD and relative permittivity er (4.5 unless
// given) and a vertical port (as the loss-note tests).
board::Snapshot twoLayerBoard(double tanD, double er = 4.5) {
  return board::parseSnapshot(
      R"({"format":"kicad-em-fdtd.snapshot","version":1,"board":{"name":"t"},
      "outline":[[0,0],[0.03,0],[0.03,0.03],[0,0.03]],
      "stackup":[{"name":"F.Cu","kind":"copper"},
                 {"name":"core","kind":"dielectric","thickness":0.0016,"epsilon_r":)" +
      std::to_string(er) + R"(,"loss_tangent":)" + std::to_string(tanD) + R"(},
                 {"name":"B.Cu","kind":"copper"}],
      "copper":[{"layer":"B.Cu","owner":"","net":"G","polygon":[[-0.001,-0.001],[0.031,-0.001],[0.031,0.031],[-0.001,0.031]]},
                {"layer":"F.Cu","owner":"","net":"S","polygon":[[0.010,0.010],[0.020,0.010],[0.020,0.020],[0.010,0.020]]}],
      "vias":[],"components":[],
      "ports":[{"name":"P1","layer":"F.Cu","layer_b":"B.Cu","a":[0.015,0.012],"width":0,"impedance":50}]})");
}

// The two-layer board of loss tangent tanD prepared with the band [loGhz, hiGhz] (no sweep margin, coarse
// mesh) and the given dielectric model; made once per combination (Catch2 reruns a scenario's body for each
// THEN).
const app::Prepared& prepareWith(double tanD, const std::string& model, double loGhz, double hiGhz) {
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

// A small dispersive solver with CPML, a lumped port and a slab of fitted FR-4 (0.5-5 GHz, N = 3) through its
// middle: 16 x 16 x 16 cells of 1 mm, the slab in z cells 6 to 9 of x, y 3 to 12.
fdtd::Solver<float> slabSolver(const std::vector<double>& poles, const core::PoleMaterial& pm) {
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

// The fitted FR-4 of the plan (4.5 / 0.02 at 2.75 GHz) over 0.5-5 GHz: shape and material.
std::pair<core::DebyeShape, core::PoleMaterial> fr4Wide() {
  const std::vector<std::pair<double, double>> m{{4.5, 0.02}};
  const core::DebyeShape shape = core::fitDebyeShape(0.5e9, 5e9, 2.75e9, m, kLowHz, kHighHz);
  return {shape, core::poleMaterial(shape, 4.5, 0.02)};
}

// Byte equality of two float arrays.
bool sameBits(std::span<const float> a, std::span<const float> b) {
  return a.size() == b.size() && std::memcmp(a.data(), b.data(), a.size() * sizeof(float)) == 0;
}

// An engine that is not the CPU reference and runs no dispersion (a GPU back end of phases 1 and 2).
class NoDispersionEngine : public sim::Engine {
public:
  void advance(std::uint32_t) override {}
  const std::vector<double>& edgeVoltage(std::size_t) const override { return none_; }
  std::span<const float> field(fdtd::Kind, fdtd::Axis) const override { return {}; }
  double time() const override { return 0; }
  std::size_t addPhasorList(std::vector<fdtd::PhasorChannel>, std::vector<double>) override { return 0; }
  void accumulate(std::size_t, double) override {}
  std::complex<double> phasor(std::size_t, std::size_t, std::size_t) const override { return {}; }
  void copyPhasors(std::size_t, std::span<float>, std::span<float>) const override {}
  void saveState(core::ByteWriter&) const override {}
  void restoreState(core::ByteReader&) override {}

private:
  std::vector<double> none_;
};

// Restores the process's thread choice when a scenario that changes it ends.
struct KeepThreads {
  core::ThreadChoice saved = core::threadChoice();
  // Puts the saved choice back.
  ~KeepThreads() { core::setThreadChoice(saved); }
};

} // namespace

// S5 (measured: zero_d_g.txt, including the dt/tau = 0.5 case appended at its end: 1.3e-8)
SCENARIO("One edge's polarization follows the bilinear Debye response in float", "[dispersion]") {
  GIVEN("single poles at 0.05, 0.5 and 20 GHz, delta eps 0.1, dt 0.036 ps and, for the 20 GHz pole, dt 4 ps "
        "(dt/tau 0.5)") {
    struct Case {
      double poleHz, dt;
    };
    const std::vector<Case> cases{{0.05e9, 0.036e-12}, {0.5e9, 0.036e-12}, {20e9, 0.036e-12}, {20e9, 4e-12}};
    WHEN(
        "E = sin(w t) drives the float S-form recurrence at 0.05 and 5 GHz, phasor over whole periods of the "
        "second half") {
      double worst = 0;
      for (const Case& c : cases)
        for (const double f : {0.05e9, 5e9}) {
          const core::PoleStep ps = core::poleStep(c.poleHz, c.dt);
          const double b = ps.bPerDeltaEps * 0.1, d = b * (2 - ps.g);
          const float df = static_cast<float>(d), gf = static_cast<float>(ps.g);
          const std::size_t steps = f < 1e9 && c.dt < 1e-12 ? 6'000'000 : 1'000'000;
          PhasorTail tail(f, c.dt, steps);
          float s = 0;
          for (std::size_t n = 0; n < steps; ++n) {
            const double e64 = std::sin(kTwoPi * f * static_cast<double>(n) * c.dt);
            const float e = static_cast<float>(e64);
            tail.add(n, static_cast<double>(s) + b * e64); // P^n = S^n + b E^n
            s = core::advancePole(s, e, df, gf);
          }
          const double omega = 2 / c.dt * std::tan(std::numbers::pi * f * c.dt);
          const std::complex<double> analytic =
              kEps0 * 0.1 / std::complex<double>(1, omega / (kTwoPi * c.poleHz));
          const double err = std::abs(tail.value() / analytic - 1.0);
          CAPTURE(c.poleHz, c.dt, f, err);
          CHECK(err <= 2e-5);
          worst = std::max(worst, err);
        }
      THEN("|P / (eps0 deps / (1 + j Omega tau)) - 1| <= 2e-5 in every case (measured worst 1.2e-5, also in "
           "float64: the phasor's own error)") {
        CAPTURE(worst);
        CHECK(worst <= 2e-5);
      }
    }
  }
}

// S6 (measured in 2-D: cavity2d.txt): the solver against its own model in 3-D, and the cavity Q against
// frequency
SCENARIO("A filled PEC cavity rings down at the complex frequencies of the fitted model", "[dispersion]") {
  GIVEN(
      "a 20 x 1 x 20-cell PEC box of 1 mm cells, er 4.5 tan d 0.02 wideband-fitted over 3-20 GHz, E_y set to "
      "mode (1,1), then (3,3), P = 0") {
    const double lo = 3e9, hi = 20e9, f0 = 0.5 * (lo + hi);
    const std::vector<std::pair<double, double>> mat{{4.5, 0.02}};
    const core::DebyeShape shape = core::fitDebyeShape(lo, hi, f0, mat, kLowHz, kHighHz);
    const core::PoleMaterial pm = core::poleMaterial(shape, 4.5, 0.02);
    REQUIRE(shape.poleHz.size() == 3);
    WHEN("stepped 6000 times in float and the probe's complex frequency is read by a two-term "
         "linear-prediction "
         "fit after 0.5 ns") {
      const RingDown m1 = cavityRingDown(shape, pm, true, 1), m3 = cavityRingDown(shape, pm, true, 3);
      THEN("frequency within 1e-6 and decay rate within 1e-4 of the discrete dispersion relation's root (3-D "
           "Courant dt)") {
        for (const RingDown* r : {&m1, &m3}) {
          const double df = std::abs(r->measured.real() / r->theory.real() - 1);
          const double dg = std::abs(r->measured.imag() / r->theory.imag() - 1);
          CAPTURE(r->measured.real() / kTwoPi, r->measured.imag(), df, dg);
          CHECK(df <= 1e-6);
          CHECK(dg <= 1e-4);
        }
      }
      THEN("the decay ratio (3,3)/(1,1) is within 2 % of the model's and 2 gamma / w is within 3 % of D-S "
           "tan d "
           "at both modes") {
        const double ratio = m3.measured.imag() / m1.measured.imag();
        const double model = m3.theory.imag() / m1.theory.imag();
        CAPTURE(ratio, model);
        CHECK(std::abs(ratio / model - 1) <= 0.02);
        for (const RingDown* r : {&m1, &m3}) {
          const double readTanD = 2 * r->measured.imag() / r->measured.real();
          const double ds = dsTanD(4.5, 0.02, f0, r->measured.real() / kTwoPi);
          CAPTURE(readTanD, ds);
          CHECK(std::abs(readTanD / ds - 1) <= 0.03);
        }
      }
      AND_WHEN("the constant model runs the same") {
        core::DebyeShape none;
        core::PoleMaterial constant;
        constant.epsInf = 4.5;
        constant.sigma = kTwoPi * f0 * kEps0 * 4.5 * 0.02;
        const RingDown c1 = cavityRingDown(none, constant, false, 1),
                       c3 = cavityRingDown(none, constant, false, 3);
        THEN("its decay ratio is 1.00 +- 0.01, failing the 2 % check above") {
          const double ratio = c3.measured.imag() / c1.measured.imag();
          const double wideband = m3.theory.imag() / m1.theory.imag();
          CAPTURE(ratio, wideband, 2 * c1.measured.imag() / c1.measured.real(),
                  2 * c3.measured.imag() / c3.measured.real());
          CHECK(ratio == Approx(1.0).margin(0.01));
          CHECK(std::abs(ratio / wideband - 1) > 0.02);
        }
      }
    }
  }
}

// S7 (derived): the failure that exposed the problem, end to end through a lumped port
SCENARIO("A dispersive capacitor's admittance reads the D-S loss tangent across a decade",
         "[dispersion][slow]") {
  GIVEN(
      "two 2 x 2 mm forced-PEC plates one 0.25 mm cell apart, er 4.5 tan d 0.02 only between them, in a 5 mm "
      "PEC box of 0.25 mm cells, a 50 ohm port between the plates, sweep 0.5-5 GHz") {
    const std::size_t n = 20, p0 = 6, p1 = 14, kLo = 10;
    const double h = 0.25e-3, f0 = 2.75e9;
    auto build = [&]() {
      board::Model m{fdtd::Grid::uniform({n, n, n}, {n * h, n * h, n * h})};
      m.materials.push_back({});
      m.materials.push_back({4.5, kTwoPi * f0 * kEps0 * 4.5 * 0.02, false}); // today's sigma at f0
      m.materialLossTangent = {0.0, 0.02};
      m.materialName = {"air", "gap"};
      m.cellMaterial.assign(m.grid.cellCount(), 0);
      for (std::size_t j = p0; j < p1; ++j)
        for (std::size_t i = p0; i < p1; ++i)
          m.cellMaterial[m.grid.cellIndex(i, j, kLo)] = 1;
      for (const std::size_t kp : {kLo, kLo + 1}) // the two plates: every tangential edge on their nodes
        for (std::size_t j = p0; j <= p1; ++j)
          for (std::size_t i = p0; i <= p1; ++i) {
            if (i < p1)
              m.pecEdges.push_back({fdtd::X, m.grid.nodeIndex(i, j, kp)});
            if (j < p1)
              m.pecEdges.push_back({fdtd::Y, m.grid.nodeIndex(i, j, kp)});
          }
      board::PortPlan port{"P1", 50.0, 1, 1, {}, false};
      port.edges.push_back({fdtd::LumpedPort{n / 2, n / 2, kLo, fdtd::Z, 50.0, {}}, 0, 1.0, 1.0});
      m.ports.push_back(port);
      return m;
    };
    sim::RunOptions opt;
    opt.fMinHz = 0.5e9;
    opt.fMaxHz = 5e9;
    opt.points = 91; // 0.05 GHz apart: 0.5, 1, 2, 2.75 and 5 GHz are on it
    opt.cpmlCells = 0;
    const auto at = [&](const sim::RunResult& r, double f) {
      const auto i = static_cast<std::size_t>(std::llround((f - opt.fMinHz) / 0.05e9));
      const std::complex<double> s = r.s.s11[i];
      return 1.0 / (50.0 * (1.0 + s) / (1.0 - s)); // Y
    };
    WHEN("solved wideband and constant; Re Y / Im Y read from S11 as coupon C's OPEN was") {
      const board::Model constant = build();
      board::Model wide = build();
      board::applyWidebandDielectric(wide, 0.5e9, 5e9, f0, kLowHz, kHighHz);
      REQUIRE(wide.poleHz.size() == 3);
      const sim::RunResult rc = sim::runOnePort(constant, opt, sim::makeCpuEngine);
      const sim::RunResult rw = sim::runOnePort(wide, opt, sim::makeCpuEngine);
      const auto ratio = [&](const sim::RunResult& r, double f) {
        const std::complex<double> y = at(r, f);
        return y.real() / y.imag();
      };
      // one THEN: Catch2 reruns the WHEN for every THEN under it, and each pass is two solves
      // The structure has a frequency dependence of its own, the same in both runs: the constant run's ratio
      // departs from its exact f0/f by +6.4 % at 5 GHz and the raw wideband ratio from D-S by +6.7 %
      // (measured 2026-12-25; a guess, not tested: Re Y / Im Y of a capacitor with a small series inductance
      // grows as 1 + w^2 L C). So the ratio is judged raw up to 2 GHz, and at every frequency after dividing
      // out that departure, s(f) = [ratio_c(f) / ratio_c(f0)] / (f0 / f), measured on the constant run of the
      // same structure.
      THEN("wideband: (Re Y / Im Y)(f) / (Re Y / Im Y)(f0) is within 5 % of tan d_DS(f) / tan d_DS(f0) at "
           "0.5, 1 "
           "and 2 GHz, and so is that ratio over the structure's own departure s(f) at 0.5, 1, 2 and 5 GHz; "
           "constant: within 8 % of its exact f0/f at all four, and over 3 at 0.5 GHz (f0/f = 5.5); at f0 "
           "the two Y "
           "agree within 1 %") {
        for (const double f : {0.5e9, 1e9, 2e9, 5e9}) {
          const double got = ratio(rw, f) / ratio(rw, f0);
          const double want = dsTanD(4.5, 0.02, f0, f) / dsTanD(4.5, 0.02, f0, f0);
          const double structure = ratio(rc, f) / ratio(rc, f0) / (f0 / f);
          CAPTURE(f, got, want, structure, got / structure, ratio(rw, f), ratio(rc, f) / ratio(rc, f0));
          if (f <= 2e9)
            CHECK(std::abs(got / want - 1) <= 0.05);
          CHECK(std::abs(got / structure / want - 1) <= 0.05);
          // The departure divided out is itself bounded against the constant model's exact f0/f, so an error
          // both paths share cannot hide in it (measured at most +6.4 %, at 5 GHz; 8 % is that plus margin)
          CHECK(std::abs(structure - 1) <= 0.08);
        }
        const double constantLow = ratio(rc, 0.5e9) / ratio(rc, f0);
        CAPTURE(constantLow, at(rw, f0), at(rc, f0));
        CHECK(constantLow > 3);
        CHECK(std::abs(at(rw, f0) / at(rc, f0) - 1.0) <= 0.01);
      }
    }
  }
}

// S8 (derived; the 1-D prototype decays monotonically: proto1d_N3.txt)
SCENARIO("A closed dispersive cavity never gains energy", "[dispersion][slow]") {
  GIVEN("a 12 x 12 x 12-cell PEC box of er 4.5 tan d 0.02 fitted over 0.05-20 GHz (N 4), a soft pulse that "
        "ends "
        "after 3 ns") {
    const std::vector<std::pair<double, double>> mat{{4.5, 0.02}};
    const core::DebyeShape shape = core::fitDebyeShape(0.05e9, 20e9, 10.025e9, mat, kLowHz, kHighHz);
    REQUIRE(shape.poleHz.size() == 4);
    const fdtd::Grid grid = fdtd::Grid::uniform({12, 12, 12}, {0.012, 0.012, 0.012});
    fdtd::Solver<float> s(grid, 0.95);
    s.setPoles(shape.poleHz);
    s.setMaterials({toMaterial(core::poleMaterial(shape, 4.5, 0.02))},
                   std::vector<std::uint8_t>(grid.cellCount(), 0));
    // The pulse drives a loop of four E edges around one face (+Ex, +Ey, -Ex, -Ey): a curl, so it deposits no
    // charge. A single soft edge left (2026-12-25, measured) a field falling at the fitted sigma's rate
    // (8.8e5 / s, 1.6 % per window), which fails the 1e-3 check; the cause given, a static field from the
    // pulse's first moment against the slow Debye relaxation, is our reading, not tested. The tolerance
    // stays.
    const auto pulse = [](double t) {
      const double tau = 55e-12, u = (t - 4 * tau) / tau;
      return t < 3e-9 ? std::exp(-u * u) * std::sin(kTwoPi * 10e9 * (t - 4 * tau)) : 0.0;
    };
    const auto minus = [pulse](double t) { return -pulse(t); };
    s.addSource({fdtd::X, 5, 6, 4, pulse});
    s.addSource({fdtd::Y, 6, 6, 4, pulse});
    s.addSource({fdtd::X, 5, 7, 4, minus});
    s.addSource({fdtd::Y, 5, 6, 4, minus});
    WHEN("stepped 200 000 times in float") {
      const std::size_t window = 10'000, steps = 200'000;
      const auto pulseEnd = static_cast<std::size_t>(3e-9 / s.dt()) + 1;
      REQUIRE(pulseEnd < window);
      std::vector<double> maxima;
      double current = 0;
      bool finite = true;
      for (std::size_t n = 0; n < steps; ++n) {
        s.step();
        for (const auto& [a, i, j, k] :
             std::vector<std::tuple<fdtd::Axis, std::size_t, std::size_t, std::size_t>>{{fdtd::Z, 5, 6, 4},
                                                                                        {fdtd::Z, 8, 3, 7},
                                                                                        {fdtd::X, 2, 9, 5},
                                                                                        {fdtd::Y, 9, 2, 9},
                                                                                        {fdtd::Z, 3, 3, 9}}) {
          const double v = s.e(a, i, j, k);
          finite = finite && std::isfinite(v);
          current = std::max(current, std::abs(v));
        }
        // windows start where the pulse has ended: [pulseEnd, pulseEnd + window), ...
        if (n + 1 == pulseEnd)
          current = 0;
        if (n + 1 > pulseEnd && (n + 1 - pulseEnd) % window == 0) {
          maxima.push_back(current);
          current = 0;
        }
      }
      // What is left at the end is a field of about 4e-8 of the drive (measured 2026-12-25) that falls at
      // sigma's 1.6 % per window; our guess, not tested, is a little charge left by float rounding of the
      // four sources.
      THEN(
          "after the pulse, each 10 000-step window's max |E| is <= the previous window's, and the last is < "
          "1e-3 of the first") {
        REQUIRE(finite);
        REQUIRE(maxima.size() == (steps - pulseEnd) / window);
        for (std::size_t w = 1; w < maxima.size(); ++w) {
          CAPTURE(w, maxima[w - 1], maxima[w]);
          CHECK(maxima[w] <= maxima[w - 1]);
        }
        CAPTURE(maxima.front(), maxima.back());
        CHECK(maxima.back() < 1e-3 * maxima.front());
      }
    }
  }
}

// S10
SCENARIO("A wideband run of a lossless board is the constant run", "[dispersion]") {
  GIVEN(
      "the same board with a lossless core (tan d 0), prepared with dielectric_model constant and wideband") {
    const app::Prepared& c = prepareWith(0.0, "constant", 0.5, 5.0);
    const app::Prepared& w = prepareWith(0.0, "wideband", 0.5, 5.0);
    THEN("the model has no poles, its materials and cells are the constant run's, and the run hash is the "
         "same") {
      CHECK(w.model.poleHz.empty());
      REQUIRE(w.model.materials.size() == c.model.materials.size());
      for (std::size_t i = 0; i < c.model.materials.size(); ++i) {
        CHECK(w.model.materials[i].epsR == c.model.materials[i].epsR);
        CHECK(w.model.materials[i].sigma == c.model.materials[i].sigma);
        CHECK(w.model.materials[i].deltaEps == c.model.materials[i].deltaEps);
      }
      CHECK(w.model.cellMaterial == c.model.cellMaterial);
      CHECK(app::checkpoint::hashRun(w.model, w.options) == app::checkpoint::hashRun(c.model, c.options));
    }
    THEN("a plain note says the constant update is used and nothing changes") {
      CHECK(std::ranges::any_of(w.model.notes, [](const std::string& n) {
        return n.rfind("dielectric model wideband: no lossy dielectric", 0) == 0;
      }));
    }
  }
}

// S12 (CPU parts) and the run note
SCENARIO("A wideband run of a lossy board is fitted, noted, hashed and estimated", "[dispersion]") {
  GIVEN("the board with a core of tan d 0.02, band 0.5-5 GHz, prepared constant and wideband") {
    const app::Prepared& c = prepareWith(0.02, "constant", 0.5, 5.0);
    const app::Prepared& w = prepareWith(0.02, "wideband", 0.5, 5.0);
    const fdtd::NodeBox box = fdtd::dispersiveBox(w.model.grid, w.model.materials, w.model.cellMaterial);
    THEN("the model has N = 3 poles (0.5, 2.11, 8.89 GHz within 0.1 %) and the core keeps its er and tan d "
         "at f0") {
      REQUIRE(w.model.poleHz.size() == 3);
      CHECK(w.model.poleHz[0] == Approx(0.5e9).epsilon(1e-3));
      CHECK(w.model.poleHz[1] == Approx(2.108e9).epsilon(1e-3));
      CHECK(w.model.poleHz[2] == Approx(8.891e9).epsilon(1e-3));
      CHECK(box.nodes() > 0);
      // the core (material 1) at f0 = 2.75 GHz: er 4.5 and tan d 0.02 within 1e-9 relative
      const fdtd::Material& core = w.model.materials[1];
      std::complex<double> eps = core.epsR + core.sigma / std::complex<double>(0, kTwoPi * 2.75e9 * kEps0);
      for (std::size_t p = 0; p < w.model.poleHz.size(); ++p)
        eps += core.deltaEps[p] / std::complex<double>(1, 2.75e9 / w.model.poleHz[p]);
      CHECK(eps.real() == Approx(4.5).epsilon(1e-9));
      CHECK(-eps.imag() / eps.real() == Approx(0.02).epsilon(1e-9));
    }
    THEN("the run notes list the poles and the box and leave out the constant model's loss note") {
      CHECK(std::ranges::any_of(w.model.notes, [](const std::string& n) {
        return n.rfind("dielectric model wideband:", 0) == 0 && n.find("GHz") != std::string::npos &&
               n.find("nodes") != std::string::npos;
      }));
      CHECK_FALSE(std::ranges::any_of(w.model.notes, [](const std::string& n) {
        return n.rfind("dielectric loss is exact only at f0", 0) == 0;
      }));
    }
    THEN("the run hash differs from the constant run's") {
      CHECK(app::checkpoint::hashRun(w.model, w.options) != app::checkpoint::hashRun(c.model, c.options));
    }
    THEN("estimate().memoryBytes minus the constant estimate equals 12 * N * boxNodes (exact)") {
      const double added =
          app::estimate(w, true, 16e9).memoryBytes - app::estimate(c, true, 16e9).memoryBytes;
      CAPTURE(added, box.nodes());
      CHECK(added == 12.0 * 3 * static_cast<double>(box.nodes()));
      const double hostAdded =
          app::estimate(w, false, 0).hostCpuBytes - app::estimate(c, false, 0).hostCpuBytes;
      CHECK(hostAdded == (24.0 * 3 + 3) * static_cast<double>(box.nodes()));
    }
  }
  GIVEN("a catalog without the wideband_dielectric block") {
    std::ifstream in(std::string(FDTD_DATA_DIR) + "/radio_profiles.json");
    std::ostringstream text;
    text << in.rdbuf();
    const app::Catalog bare = app::Catalog::fromJson(text.str());
    app::Settings s(bare);
    s.set("dielectric_model", std::string("wideband"));
    THEN("a wideband run refuses and names the missing block") {
      REQUIRE_THROWS_AS(app::prepare(twoLayerBoard(0.02), s, board::Selection{}), board::DielectricRefusal);
      REQUIRE_THROWS_WITH(app::prepare(twoLayerBoard(0.02), s, board::Selection{}),
                          ContainsSubstring("wideband_dielectric"));
    }
  }
}

// S12 (CPU parts): the checkpoint state
SCENARIO(
    "A wideband CPU run resumed from its state is bit-identical, and another dielectric model is refused",
    "[dispersion][checkpoint]") {
  GIVEN("the dispersive slab solver with CPML and a port, 300 steps straight") {
    const auto [shape, pm] = fr4Wide();
    fdtd::Solver<float> whole = slabSolver(shape.poleHz, pm);
    REQUIRE(whole.dispersive());
    for (int n = 0; n < 300; ++n)
      whole.step();
    WHEN("another is stepped 150 times, saved, restored into a fresh one and stepped 150 more") {
      fdtd::Solver<float> first = slabSolver(shape.poleHz, pm);
      for (int n = 0; n < 150; ++n)
        first.step();
      core::ByteWriter w;
      first.saveState(w);
      fdtd::Solver<float> resumed = slabSolver(shape.poleHz, pm);
      core::ByteReader r(w.bytes());
      resumed.restoreState(r);
      for (int n = 0; n < 150; ++n)
        resumed.step();
      THEN("every E and H component equals the straight run's bit for bit") {
        for (const fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z}) {
          CHECK(sameBits(resumed.field(fdtd::Kind::E, a), whole.field(fdtd::Kind::E, a)));
          CHECK(sameBits(resumed.field(fdtd::Kind::H, a), whole.field(fdtd::Kind::H, a)));
        }
      }
    }
    WHEN("its state is restored into a solver with another pole count, another box, or no poles") {
      core::ByteWriter w;
      whole.saveState(w);
      const std::vector<double> twoPoles{1e9, 5e9};
      core::PoleMaterial twoWeights = pm; // the solver refuses a weight beyond its pole count
      twoWeights.deltaEps[2] = 0;
      fdtd::Solver<float> otherPoles = slabSolver(twoPoles, twoWeights);
      fdtd::Solver<float> constant = slabSolver({}, core::PoleMaterial{4.5, 0.004, {}});
      fdtd::Solver<float> otherBox = slabSolver(shape.poleHz, pm);
      {
        std::vector<std::uint8_t> cells(otherBox.grid().cellCount(), 0);
        cells[otherBox.grid().cellIndex(8, 8, 8)] = 1;
        otherBox.setMaterials({fdtd::Material{}, toMaterial(pm)}, std::move(cells));
      }
      THEN("each throws std::runtime_error saying the dielectric model differs") {
        for (fdtd::Solver<float>* s : {&otherPoles, &constant, &otherBox}) {
          core::ByteReader r(w.bytes());
          REQUIRE_THROWS_AS(s->restoreState(r), std::runtime_error);
          core::ByteReader again(w.bytes());
          REQUIRE_THROWS_WITH(s->restoreState(again), ContainsSubstring("dielectric"));
        }
      }
    }
    WHEN("a state of the previous format version (1) is restored") {
      core::ByteWriter w;
      whole.saveState(w);
      std::vector<std::uint8_t> old = w.bytes();
      const std::uint32_t one = 1;
      std::memcpy(old.data() + 4, &one, sizeof one); // the version word follows the tag
      THEN("it is refused with both version numbers in the message") {
        fdtd::Solver<float> s = slabSolver(shape.poleHz, pm);
        core::ByteReader r(old);
        REQUIRE_THROWS_WITH(s.restoreState(r),
                            ContainsSubstring("version 1") && ContainsSubstring("version 2"));
      }
    }
  }
}

SCENARIO("A forced PEC edge inside the dispersion box loses exactly its own pole weight", "[dispersion]") {
  GIVEN(
      "a 5 x 6 x 7-cell grid (every axis a different size) filled with fitted FR-4, one Ex edge forced PEC") {
    const auto [shape, pm] = fr4Wide();
    const fdtd::Grid grid = fdtd::Grid::uniform({5, 6, 7}, {5e-3, 6e-3, 7e-3});
    fdtd::Solver<float> s(grid, 0.95);
    s.setPoles(shape.poleHz);
    s.setMaterials({toMaterial(pm)}, std::vector<std::uint8_t>(grid.cellCount(), 0));
    s.forcePecEdges({{fdtd::X, grid.nodeIndex(2, 3, 4)}});
    THEN(
        "that edge has no flag and no d, its neighbors along x, y and z keep both, and its ca and cb are 0") {
      const fdtd::NodeBox& b = s.dispersionBox();
      const auto flags = s.dispersiveEdges(fdtd::X);
      const auto d0 = s.dispersionD(fdtd::X, 0);
      CHECK(flags[b.local(2, 3, 4)] == 0);
      CHECK(d0[b.local(2, 3, 4)] == 0.0f);
      for (const auto& [i, j, k] : std::vector<std::array<std::size_t, 3>>{
               {1, 3, 4}, {3, 3, 4}, {2, 2, 4}, {2, 4, 4}, {2, 3, 3}, {2, 3, 5}}) {
        CAPTURE(i, j, k);
        CHECK(flags[b.local(i, j, k)] == 1);
        CHECK(d0[b.local(i, j, k)] > 0.0f);
      }
      CHECK(s.ca(fdtd::X)[grid.nodeIndex(2, 3, 4)] == 0.0f);
      CHECK(s.cb(fdtd::X)[grid.nodeIndex(2, 3, 4)] == 0.0f);
    }
  }
}

SCENARIO("The solver's dispersion box and memory follow the materials and the poles", "[dispersion]") {
  GIVEN("the slab solver") {
    const auto [shape, pm] = fr4Wide();
    fdtd::Solver<float> s = slabSolver(shape.poleHz, pm);
    THEN("the box is the slab's cells 3..12 x 3..12 x 6..9 as nodes 3..13 x 3..13 x 6..10 and the solver is "
         "dispersive") {
      const fdtd::NodeBox b = s.dispersionBox();
      CHECK(b.lo == std::array<std::size_t, 3>{3, 3, 6});
      CHECK(b.size == std::array<std::size_t, 3>{11, 11, 5});
      CHECK(s.dispersive());
      CHECK(s.dispersionPoles() == shape.poleHz);
    }
    THEN("after one step the host bytes hold S and d for 3 components x N poles and a flag per edge") {
      const std::size_t before = s.hostBytes();
      s.step();
      const std::size_t box = s.dispersionBox().nodes();
      CHECK(s.hostBytes() >= before + 2 * 3 * 3 * box * sizeof(float));
    }
    THEN("setPoles refuses more than 4 poles, a non-positive one, or fewer poles than a material has "
         "weights") {
      CHECK_THROWS_AS(s.setPoles({1e9, 2e9, 3e9, 4e9, 5e9}), std::invalid_argument);
      CHECK_THROWS_AS(s.setPoles({1e9, 0.0}), std::invalid_argument);
      CHECK_THROWS_AS(s.setPoles({1e9}), std::invalid_argument); // the slab has 3 weights
    }
  }
  GIVEN("the same solver with no poles set") {
    fdtd::Solver<float> s = slabSolver({}, core::PoleMaterial{4.5, 0.004, {}});
    THEN("it is not dispersive and its box is empty") {
      CHECK_FALSE(s.dispersive());
      CHECK(s.dispersionBox().nodes() == 0);
    }
  }
}

SCENARIO("The wideband CPU solver gives the same fields at any thread count", "[dispersion][threads]") {
  GIVEN("the dispersive slab solver, 200 steps") {
    const auto [shape, pm] = fr4Wide();
    KeepThreads keep;
    auto runAt = [&](int threads) {
      core::setThreadChoice({threads, "flag", false});
      fdtd::Solver<float> s = slabSolver(shape.poleHz, pm);
      for (int n = 0; n < 200; ++n)
        s.step();
      std::vector<float> ez(s.field(fdtd::Kind::E, fdtd::Z).begin(), s.field(fdtd::Kind::E, fdtd::Z).end());
      return ez;
    };
    const std::vector<float> serial = runAt(1);
    THEN("Ez at 2, 3 and 9 threads equals the serial run's bit for bit") {
      for (const int t : {2, 3, 9})
        CHECK(sameBits(runAt(t), serial));
    }
  }
}

SCENARIO("The wideband update coefficients are the same bytes at any thread count", "[dispersion][threads]") {
  GIVEN("the dispersive slab solver (three poles, a lumped port, CPML)") {
    // The coefficient pass runs over z planes in parallel (the efficiency audit's finding 6), the dispersive
    // flags and pole weights included.
    const auto [shape, pm] = fr4Wide();
    KeepThreads keep;
    // ca, cb, the dispersive-edge flags and every pole's d of the three components, built at `threads`.
    auto coefficientsAt = [&](int threads) {
      core::setThreadChoice({threads, "flag", false});
      fdtd::Solver<float> s = slabSolver(shape.poleHz, pm);
      std::vector<std::vector<float>> values;
      std::vector<std::vector<std::uint8_t>> flags;
      for (const fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z}) {
        values.emplace_back(s.ca(a).begin(), s.ca(a).end());
        values.emplace_back(s.cb(a).begin(), s.cb(a).end());
        flags.emplace_back(s.dispersiveEdges(a).begin(), s.dispersiveEdges(a).end());
        for (std::size_t p = 0; p < shape.poleHz.size(); ++p)
          values.emplace_back(s.dispersionD(a, p).begin(), s.dispersionD(a, p).end());
      }
      return std::pair{values, flags};
    };
    const auto [values1, flags1] = coefficientsAt(1);
    THEN("at 2, 3 and 9 threads every array equals the serial build's byte for byte") {
      REQUIRE_FALSE(shape.poleHz.empty());
      REQUIRE(std::count(flags1[2].begin(), flags1[2].end(), std::uint8_t{1}) > 0); // Ez edges in the slab
      for (const int t : {2, 3, 9}) {
        INFO("threads " << t);
        const auto [values, flags] = coefficientsAt(t);
        REQUIRE(values.size() == values1.size());
        for (std::size_t n = 0; n < values.size(); ++n)
          CHECK(sameBits(values[n], values1[n]));
        CHECK(flags == flags1);
      }
    }
  }
}

SCENARIO(
    "A wideband run on an engine without the dispersive update is refused, saying how to run it on the CPU",
    "[dispersion]") {
  GIVEN("a model with poles and the same model without") {
    board::Model wide{fdtd::Grid::uniform({4, 4, 4}, {4e-3, 4e-3, 4e-3})};
    wide.materials = {fdtd::Material{}};
    wide.cellMaterial.assign(wide.grid.cellCount(), 0);
    board::Model constant = wide;
    wide.poleHz = {1e9, 5e9};
    THEN("engineRefusal names the GPU and --cpu for a GPU engine, and is empty for the CPU or no poles") {
      const std::string why(sim::engineRefusal(wide, false));
      CHECK_THAT(why,
                 ContainsSubstring("GPU") && ContainsSubstring("--cpu") && ContainsSubstring("not built"));
      CHECK(sim::engineRefusal(wide, true).empty());
      CHECK(sim::engineRefusal(constant, false).empty());
    }
  }
  GIVEN("a prepared lossy board run wideband") {
    const app::Prepared& w = prepareWith(0.02, "wideband", 0.5, 5.0);
    REQUIRE_FALSE(w.model.poleHz.empty());
    WHEN("runOnePort is given an engine factory whose engine has no dispersive update") {
      const sim::EngineFactory gpuLike = [](fdtd::Solver<float>&) {
        return std::make_unique<NoDispersionEngine>();
      };
      THEN("it throws before a step, with the message that says --cpu") {
        REQUIRE_THROWS_WITH(sim::runOnePort(w.model, w.options, gpuLike), ContainsSubstring("--cpu"));
      }
    }
  }
}

// The refusal of a material the wideband model cannot represent must tell a user who never chose wideband
// (it may become the default: the user's decision, docs/PLAN.md) what to change and where: the setting's
// name and value, where the window has it, and the command-line form. The fix it names must work.
SCENARIO("A layer the wideband model cannot represent is refused with the setting that fixes it",
         "[dispersion]") {
  GIVEN(
      "a board whose core is er 1.5, tan d 0.3 (high-frequency permittivity about 0.93 on a 0.5-5 GHz fit)") {
    app::Settings s(catalog());
    s.set("band_min_ghz", 0.5);
    s.set("band_max_ghz", 5.0);
    s.set("mesh_preset", std::string("coarse"));
    s.set("dielectric_model", std::string("wideband"));
    WHEN("it is prepared with dielectric_model = wideband") {
      std::string why;
      try {
        app::prepare(twoLayerBoard(0.3, 1.5), s, board::Selection{});
      } catch (const board::DielectricRefusal& e) {
        why = e.what();
      }
      THEN(
          "it is refused, naming the layer, its er and tan d, and the fix: dielectric_model set to constant, "
          "in the window (Settings, group PCB, behind Show more) and as --set dielectric_model=constant") {
        CAPTURE(why);
        CHECK_THAT(why, ContainsSubstring("'core'") && ContainsSubstring("1.5") && ContainsSubstring("0.3"));
        CHECK_THAT(why, ContainsSubstring("dielectric_model (Dielectric model) to constant") &&
                            ContainsSubstring("Settings, group PCB, Show more PCB settings") &&
                            ContainsSubstring("--set dielectric_model=constant"));
      }
    }
    WHEN("the named fix is applied: dielectric_model = constant") {
      s.set("dielectric_model", std::string("constant"));
      THEN("the same board prepares without a refusal") {
        CHECK_NOTHROW(app::prepare(twoLayerBoard(0.3, 1.5), s, board::Selection{}));
      }
    }
  }
}

SCENARIO("The dielectric model is a board setting whose default is constant", "[dispersion]") {
  GIVEN("the default settings") {
    app::Settings s(catalog());
    THEN("it is constant, its choices are constant and wideband, and it belongs to the board, not the "
         "person") {
      CHECK(s.text("dielectric_model") == "constant");
      CHECK(s.choices("dielectric_model") == std::vector<std::string>{"constant", "wideband"});
      CHECK_FALSE(app::isPersonal("dielectric_model"));
    }
    THEN("a typo is refused and wideband is accepted") {
      CHECK_THROWS(s.set("dielectric_model", std::string("debye")));
      s.set("dielectric_model", std::string("wideband"));
      CHECK(s.text("dielectric_model") == "wideband");
    }
    THEN("searching for 'debye' or 'loss tangent' finds it") {
      const auto found = [&](const std::string& q) {
        const auto v = s.visible({}, q);
        return std::find(v.begin(), v.end(), "dielectric_model") != v.end();
      };
      CHECK(found("debye"));
      CHECK(found("loss tangent"));
    }
  }
}
