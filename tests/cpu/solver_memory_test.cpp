// Host memory of the CPU solver (out/host-mem-20261213): the CPML psi arrays exist only once the CPU steps,
// and a solver whose run another engine (the GPU) took over can give its node-sized arrays back.
#include <algorithm>
#include <array>
#include <catch2/catch_test_macros.hpp>
#include <stdexcept>
#include <vector>

#include "core/bytes.hpp"
#include "fdtd/solver.hpp"

namespace {
// A 20-cell cube of 1 mm cells with CPML and a seeded Ez pulse in the middle: small, but the pulse reaches
// the CPML within the steps the scenarios take.
fdtd::Solver<float> cube() {
  std::array<std::vector<double>, 3> edges;
  for (auto& e : edges)
    for (int i = 0; i <= 20; ++i)
      e.push_back(1e-3 * i);
  fdtd::Solver<float> s(fdtd::Grid(edges), 0.95);
  s.enableCpml({.cells = 4});
  s.mutableField(fdtd::Kind::E, fdtd::Z)[s.grid().nodeIndex(10, 10, 10)] = 1.0f;
  return s;
}

// Bytes per node of a solver's arrays.
double perNode(const fdtd::Solver<float>& s) {
  return static_cast<double>(s.hostBytes()) / static_cast<double>(s.grid().nodeCount());
}
} // namespace

SCENARIO("The CPU solver allocates its CPML arrays when it first steps, not when CPML is switched on",
         "[solver][memory]") {
  GIVEN("a solver with CPML that has not stepped") {
    auto s = cube();
    THEN("it holds its fields (24 bytes per node), but no coefficients until they are read (another 24) "
         "and no psi arrays (another 48)") {
      REQUIRE(perNode(s) >= 24.0);
      REQUIRE(perNode(s) < 36.0);
    }
    WHEN("its coefficients are read") {
      (void)s.ca(fdtd::X);
      THEN("they exist: fields and coefficients, 48 bytes per node, still no psi arrays") {
        REQUIRE(perNode(s) >= 48.0);
        REQUIRE(perNode(s) < 60.0);
      }
    }
    WHEN("it steps once") {
      s.step();
      THEN("the 12 psi arrays exist: about 96 bytes per node") {
        REQUIRE(perNode(s) >= 96.0);
        REQUIRE(perNode(s) < 108.0);
      }
    }
    WHEN("its state is saved before the first step and restored into a twin, and both run 200 steps") {
      core::ByteWriter w;
      s.saveState(w);
      auto twin = cube();
      core::ByteReader r(w.bytes());
      twin.restoreState(r);
      for (int n = 0; n < 200; ++n) {
        s.step();
        twin.step();
      }
      THEN("the checkpoint held full-size psi arrays and the two runs are identical, bit for bit") {
        REQUIRE(r.atEnd());
        for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z}) {
          const auto x = s.field(fdtd::Kind::E, a), y = twin.field(fdtd::Kind::E, a);
          REQUIRE(std::equal(x.begin(), x.end(), y.begin()));
        }
      }
    }
  }
}

SCENARIO("A solver whose run another engine took over gives its node-sized arrays back", "[solver][memory]") {
  GIVEN("a solver with CPML that has stepped") {
    auto s = cube();
    s.step();
    const double dt = s.dt(), t = s.time();
    WHEN("it releases its host state") {
      s.releaseHostState();
      THEN("it holds under 1 byte per node, and its time step, time, grid and ports still answer") {
        REQUIRE(s.released());
        REQUIRE(perNode(s) < 1.0);
        REQUIRE(s.dt() == dt);
        REQUIRE(s.time() == t);
        REQUIRE(s.grid().nodeCount() == 21u * 21u * 21u);
        REQUIRE(s.ports().empty());
      }
      AND_THEN("stepping, reading a field or a coefficient, and saving or restoring state throw") {
        REQUIRE_THROWS_AS(s.step(), std::logic_error);
        REQUIRE_THROWS_AS(s.field(fdtd::Kind::E, fdtd::Z), std::logic_error);
        REQUIRE_THROWS_AS(s.mutableField(fdtd::Kind::H, fdtd::X), std::logic_error);
        REQUIRE_THROWS_AS(s.ca(fdtd::X), std::logic_error);
        REQUIRE_THROWS_AS(s.cb(fdtd::Y), std::logic_error);
        REQUIRE_THROWS_AS(s.e(fdtd::Z, 10, 10, 10), std::logic_error);
        core::ByteWriter w;
        REQUIRE_THROWS_AS(s.saveState(w), std::logic_error);
      }
    }
  }
}

SCENARIO("A solver nobody has written to holds no field arrays until a field is read", "[solver][memory]") {
  GIVEN("a fresh solver with CPML on the 20-cell cube") {
    std::array<std::vector<double>, 3> edges;
    for (auto& e : edges)
      for (int i = 0; i <= 20; ++i)
        e.push_back(1e-3 * i);
    fdtd::Solver<float> s(fdtd::Grid(edges), 0.95);
    s.enableCpml({.cells = 4});
    THEN("it holds only the material ids: under 6 bytes per node, no fields and no coefficients (built when "
         "first read)") {
      REQUIRE_FALSE(s.hasFields());
      REQUIRE(perNode(s) < 6.0);
    }
    WHEN("a field is read") {
      const auto ez = s.field(fdtd::Kind::E, fdtd::Z);
      THEN("all six arrays exist and are zero, still without coefficients: 24 to 30 bytes per node") {
        REQUIRE(s.hasFields());
        REQUIRE(ez.size() == s.grid().nodeCount());
        REQUIRE(std::all_of(ez.begin(), ez.end(), [](float v) { return v == 0.0f; }));
        REQUIRE(perNode(s) >= 24.0);
        REQUIRE(perNode(s) < 30.0);
      }
    }
    WHEN("the coefficients are released") {
      s.releaseCoefficients();
      THEN("stepping and the coefficient accessors throw, but the fields can still be read") {
        REQUIRE_THROWS_AS(s.step(), std::logic_error);
        REQUIRE_THROWS_AS(s.ca(fdtd::Z), std::logic_error);
        REQUIRE(s.field(fdtd::Kind::H, fdtd::Y).size() == s.grid().nodeCount());
      }
    }
  }
}
