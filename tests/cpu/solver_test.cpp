// Numerical BDD scenarios for the CPU reference solver. Each states its tolerance in the THEN.
#include <algorithm>
#include <array>
#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <vector>

#include "core/units.hpp"
#include "fdtd/dft.hpp"
#include "fdtd/grid.hpp"
#include "fdtd/solver.hpp"

using Catch::Approx;
using namespace fdtd;

SCENARIO("The time step is limited by the smallest cell (CFL)") {
  GIVEN("a uniform 1 mm cubic grid") {
    const auto grid = Grid::uniform({20, 20, 20}, {0.02, 0.02, 0.02});
    THEN("the stable step is dx / (c sqrt(3))") {
      REQUIRE(maxStableDt(grid) == Approx(1e-3 / (units::kSpeedOfLight * std::sqrt(3.0))).epsilon(1e-12));
    }
  }
  GIVEN("a graded grid whose z cells are five times finer") {
    const auto grid = Grid::uniform({10, 10, 40}, {0.01, 0.01, 0.01}); // dz = 0.25 mm, dx = dy = 1 mm
    THEN("the stable step is set by the finest axis, not the coarse ones") {
      const double dt = maxStableDt(grid);
      REQUIRE(dt < 1e-3 / (units::kSpeedOfLight * std::sqrt(3.0)));
      REQUIRE(dt == Approx(1.0 / (units::kSpeedOfLight * std::sqrt(1e6 + 1e6 + 16e6))).epsilon(1e-12));
    }
  }
}

SCENARIO("The scheme is stable below the CFL limit and unstable above it", "[slow]") {
  GIVEN("a PEC box excited by a short Gaussian pulse") {
    const auto grid = Grid::uniform({16, 16, 16}, {0.016, 0.016, 0.016});
    auto pulse = [](double t) { return std::exp(-std::pow((t - 4e-11) / 1e-11, 2)); };
    const SoftSource src{Z, 8, 8, 8, pulse};
    WHEN("the time step is 99% of the limit and the run is long") {
      Solver<double> s(grid, 0.99);
      s.addSource(src);
      for (int n = 0; n < 4000; ++n)
        s.step();
      THEN("the energy stays bounded (below 1e-12 J here)") {
        REQUIRE(s.energy() < 1e-12);
      }
    }
    WHEN("the time step is 110% of the limit") {
      Solver<double> s(grid, 1.0, 1.1 * maxStableDt(grid));
      s.addSource(src);
      for (int n = 0; n < 200; ++n)
        s.step();
      THEN("the energy is no longer bounded (huge, infinite or NaN)") {
        const double e = s.energy();
        REQUIRE_FALSE((std::isfinite(e) && e < 1e-6));
      }
    }
  }
}

SCENARIO("A PEC cavity rings at its analytic resonant frequencies", "[slow]") {
  GIVEN("a 30 x 20 x 25 mm PEC cavity with 1 mm cells, excited at its centre") {
    const double a = 0.030, b = 0.020, d = 0.025;
    const auto grid = Grid::uniform({30, 20, 25}, {a, b, d});
    Solver<double> s(grid, 0.99);
    // Derivative of a Gaussian: zero mean, so the source leaves no static (DC) field to leak into the
    // spectrum.
    auto pulse = [](double t) {
      const double x = (t - 6e-11) / 1.5e-11;
      return -x * std::exp(-x * x);
    };
    s.addSource({Z, 15, 10, 12, pulse}); // exact centre: only modes with Ez nonzero there can ring
    // Analytic TE101 / TM110 frequencies: f = c/2 sqrt((m/a)^2 + (n/b)^2 + (p/d)^2)
    auto f = [&](int m, int n, int p) {
      return units::kSpeedOfLight / 2 *
             std::sqrt(std::pow(m / a, 2) + std::pow(n / b, 2) + std::pow(p / d, 2));
    };
    const double f110 = f(1, 1, 0); // dominant mode with E_z nonzero
    WHEN("the Ez time series at the centre is Fourier transformed") {
      std::vector<double> freqs;
      for (double x = 0.85 * f110; x < 1.15 * f110; x += 5e6)
        freqs.push_back(x);
      RunningDft dft(freqs);
      for (int n = 0; n < 8000; ++n) {
        s.step();
        dft.add(s.time(), s.e(Z, 15, 10, 12));
      }
      THEN("the strongest peak is within 1% of the analytic TM110 frequency") {
        std::size_t best = 0;
        for (std::size_t i = 1; i < freqs.size(); ++i)
          if (std::abs(dft.at(i)) > std::abs(dft.at(best)))
            best = i;
        REQUIRE(freqs[best] == Approx(f110).epsilon(0.01));
      }
    }
  }
}

SCENARIO("Compensated summation keeps long accumulations accurate") {
  GIVEN("a million additions of 0.1 to a large running total") {
    RunningDft<float> dft(
        {0.0}); // f = 0: the transform is the plain sum; float is the GPU accumulator's twin
    dft.add(0.0, 1e8);
    for (int i = 0; i < 1'000'000; ++i)
      dft.add(0.0, 0.1);
    THEN("the compensated float sum is within 1e-6 relative (a naive float sum would be off by 1e-3)") {
      REQUIRE(dft.at(0).real() == Approx(1e8 + 1e5).epsilon(1e-6));
    }
  }
}

SCENARIO("Adding many lumped loads costs time in proportion to the loads, and gives the same coefficients",
         "[solver][lumped]") {
  GIVEN("a 40-cell cubic vacuum grid and 200 lumped parts on distinct edges (resistors, with capacitors and "
        "inductors on some, two parts on one edge)") {
    const auto grid = Grid::uniform({40, 40, 40}, {0.04, 0.04, 0.04});
    Solver<float> s(grid, 0.9);
    const auto quiet = [](double) { return 0.0; };
    auto make = [&](std::size_t i, std::size_t j, std::size_t k, int n) {
      LumpedPort p{i, j, k, Z, 20.0 + n, quiet};
      if (n % 3 == 0)
        p.capacitance = 1e-13 * (1 + n % 5);
      if (n % 7 == 0)
        p.inductance = 2e-9 * (1 + n % 4);
      return p;
    };
    WHEN("they are added one by one to coefficients that exist") {
      (void)s.ca(X); // built now, so each part updates its own edge (before a first read, one build does all)
      const auto t0 = std::chrono::steady_clock::now();
      int n = 0;
      for (std::size_t j = 5; j < 15; ++j)
        for (std::size_t i = 5; i < 25; ++i)
          s.addLumpedPort(make(i, j, 12, n++));
      s.addLumpedPort(make(5, 5, 12, n++)); // a second part on the first edge: the contributions add up
      const double seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
      const std::array<std::vector<float>, 3> ca{{{s.ca(X).begin(), s.ca(X).end()},
                                                  {s.ca(Y).begin(), s.ca(Y).end()},
                                                  {s.ca(Z).begin(), s.ca(Z).end()}}};
      const std::array<std::vector<float>, 3> cb{{{s.cb(X).begin(), s.cb(X).end()},
                                                  {s.cb(Y).begin(), s.cb(Y).end()},
                                                  {s.cb(Z).begin(), s.cb(Z).end()}}};
      THEN("it takes under 2 s (it was a full rebuild of the coefficients per part: about 9 s in a release "
           "build)") {
        REQUIRE(seconds < 2.0);
      }
      AND_THEN("every update coefficient equals what one full rebuild gives, bit for bit") {
        s.forcePecEdges({}); // rebuilds every coefficient from the materials and all ports
        for (Axis a : {X, Y, Z}) {
          REQUIRE(std::equal(ca[a].begin(), ca[a].end(), s.ca(a).begin(), s.ca(a).end()));
          REQUIRE(std::equal(cb[a].begin(), cb[a].end(), s.cb(a).begin(), s.cb(a).end()));
        }
      }
    }
  }
}

namespace {
// A 24-cell cube with a lossy dielectric slab (k 8 to 11), a PEC block, two forced PEC edges and two ports:
// one on a plain edge, one on a forced PEC edge. `readEarly` reads the coefficients after every call, so each
// later call updates coefficients that exist; otherwise they are first read at the end.
Solver<float> layered(bool readEarly) {
  const auto grid = Grid::uniform({24, 24, 24}, {0.024, 0.024, 0.024});
  Solver<float> s(grid, 0.9);
  auto touch = [&] {
    if (readEarly)
      (void)s.ca(X);
  };
  touch();
  std::vector<std::uint8_t> cells(grid.cellCount(), 0);
  for (std::size_t k = 0; k < 24; ++k)
    for (std::size_t j = 0; j < 24; ++j)
      for (std::size_t i = 0; i < 24; ++i)
        cells[grid.cellIndex(i, j, k)] = k >= 8 && k < 11 ? 1 : (i >= 15 && j >= 15 && k >= 15 ? 2 : 0);
  s.setMaterials({Material{}, Material{4.3, 0.02}, Material{1.0, 0.0, true}}, std::move(cells));
  touch();
  s.forcePecEdges({{X, grid.nodeIndex(4, 6, 12)}, {Z, grid.nodeIndex(7, 7, 12)}});
  touch();
  const auto quiet = [](double) { return 0.0; };
  s.addLumpedPort({5, 5, 12, Z, 50.0, quiet, 1e-13, 2e-9}); // a plain edge: resistor, capacitor, inductor
  s.addLumpedPort({7, 7, 12, Z, 50.0, quiet});              // a forced PEC edge: stays zero
  return s;
}
} // namespace

SCENARIO("The update coefficients are built once, when something first reads them, and equal the ones kept "
         "up to date after every change, bit for bit",
         "[solver][coefficients]") {
  GIVEN("a solver given its materials, two forced PEC edges and two ports, nothing read yet") {
    auto lazy = layered(false);
    THEN("it holds no coefficient arrays yet: under 4 bytes per node (the six coefficient arrays are 24)") {
      REQUIRE(static_cast<double>(lazy.hostBytes()) < 4.0 * static_cast<double>(lazy.grid().nodeCount()));
    }
    WHEN("they are read, and compared with a twin that read them after every call") {
      const auto eager = layered(true);
      THEN("every coefficient is the same, bit for bit") {
        for (Axis a : {X, Y, Z}) {
          REQUIRE(std::ranges::equal(lazy.ca(a), eager.ca(a)));
          REQUIRE(std::ranges::equal(lazy.cb(a), eager.cb(a)));
        }
      }
      AND_THEN(
          "the port on a forced PEC edge stays a conductor (0, 0), the forced X edge too, and the port on "
          "the plain edge adds loss (ca below the slab-free vacuum value of 1)") {
        const auto& g = lazy.grid();
        for (const Solver<float>* s : {static_cast<const Solver<float>*>(&lazy), &eager}) {
          REQUIRE(s->ca(Z)[g.nodeIndex(7, 7, 12)] == 0.0f);
          REQUIRE(s->cb(Z)[g.nodeIndex(7, 7, 12)] == 0.0f);
          REQUIRE(s->cb(X)[g.nodeIndex(4, 6, 12)] == 0.0f);
          REQUIRE(s->ca(Z)[g.nodeIndex(5, 5, 12)] < 1.0f);
        }
      }
    }
    WHEN("the materials change after the coefficients were read") {
      (void)lazy.ca(X);
      std::vector<std::uint8_t> cells(lazy.grid().cellCount(), 1);
      lazy.setMaterials({Material{}, Material{2.0}}, cells);
      THEN("the coefficients follow: a vacuum edge's cb halves (eps 2) except at the forced and port edges") {
        const auto& g = lazy.grid();
        const std::size_t n = g.nodeIndex(12, 12, 4);
        Solver<float> twin(g, 0.9);
        REQUIRE(lazy.cb(X)[n] == Approx(twin.cb(X)[n] / 2).epsilon(1e-6));
        REQUIRE(lazy.cb(Z)[g.nodeIndex(7, 7, 12)] == 0.0f);
      }
    }
  }
}
