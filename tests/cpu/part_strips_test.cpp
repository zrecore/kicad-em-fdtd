// BDD scenarios for the part strips: a fitted part's strips span its pads' bounding boxes, and a strip whose
// end does not reach the pad's copper (a rounded or cut corner the grid leaves off) carries no current. It
// used to count in the per-edge share anyway, so the model held R n / n_live (docs/trust.md, Established
// 2026-12-05); the voxelizer now leaves such strips out and spreads the part over the live ones, and says so.
#include <catch2/catch_test_macros.hpp>

#include <cmath>
#include <cstdio>
#include <stdexcept>
#include <string>
#include <vector>

#include "board/snapshot.hpp"
#include "board/voxelize.hpp"
#include "sim/simulation.hpp"

namespace {

// A 10 mm box with a fitted 100 ohm part R1 across the gap x 2.9-5.1 mm: pad 2 (x 5.1-5.5, y 6.6-7.4 mm) sits
// on net B's solid copper; pad 1 (x 2.5-2.9, same y) is fed by a track that covers only its lower-left part,
// so its right corners are its own. `cut` true gives pad 1 corners cut by 0.17 mm (an octagon, like a rounded
// pad); false a plain rectangle.
board::Snapshot partOnPad(bool cut) {
  const std::string pad1 = cut ? "[[0.00267,0.0066],[0.00273,0.0066],[0.0029,0.00677],[0.0029,0.00723],"
                                 "[0.00273,0.0074],[0.00267,0.0074],[0.0025,0.00723],[0.0025,0.00677]]"
                               : "[[0.0025,0.0066],[0.0029,0.0066],[0.0029,0.0074],[0.0025,0.0074]]";
  const std::string json = R"({"format":"kicad-em-fdtd.snapshot","version":1,
      "board":{"name":"strips"},
      "outline":[[0,0],[0.01,0],[0.01,0.01],[0,0.01]],
      "stackup":[{"name":"F.Cu","kind":"copper"},
                 {"name":"core","kind":"dielectric","thickness":0.0008,"epsilon_r":4.4,"loss_tangent":0.0}],
      "copper":[{"layer":"F.Cu","owner":"","net":"A","polygon":[[0.0012,0.0012],[0.0029,0.0012],[0.0029,0.006],[0.0012,0.006]]},
                {"layer":"F.Cu","owner":"","net":"A","polygon":[[0.002,0.0059],[0.0027,0.0059],[0.0027,0.007],[0.002,0.007]]},
                {"layer":"F.Cu","owner":"","net":"B","polygon":[[0.0051,0.0012],[0.0088,0.0012],[0.0088,0.0088],[0.0051,0.0088]]},
                {"layer":"F.Cu","owner":"R1","net":"A","polygon":)" +
                           pad1 + R"(},
                {"layer":"F.Cu","owner":"R1","net":"B","polygon":[[0.0051,0.0066],[0.0055,0.0066],[0.0055,0.0074],[0.0051,0.0074]]}],
      "vias":[],
      "components":[{"ref":"R1","value":"100","layer":"F.Cu","x":0.004,"y":0.007,
                     "pads":[{"number":"1","net":"A","x":0.0027,"y":0.007},{"number":"2","net":"B","x":0.0053,"y":0.007}]}],
      "ports":[{"name":"P1","layer":"F.Cu","a":[0.003,0.004],"b":[0.005,0.004],"width":0.0022,"impedance":50}]})";
  return board::parseSnapshot(json);
}

// The model's plan of part `ref` (throws std::out_of_range when there is none).
const board::PortPlan& planOf(const board::Model& m, const std::string& ref) {
  for (const auto& p : m.ports)
    if (p.name == ref)
      return p;
  throw std::out_of_range("no plan for " + ref);
}

// The first note that starts with `prefix` after an optional "WARNING: ", or "" when there is none.
std::string noteFor(const board::Model& m, const std::string& prefix) {
  for (const auto& n : m.notes)
    if (n.rfind(prefix, 0) == 0 || n.rfind("WARNING: " + prefix, 0) == 0)
      return n;
  return {};
}

// Ohms the plan of a part presents: each strip's series edges summed, the strips in parallel.
double planOhms(const board::PortPlan& p) {
  std::vector<double> strip(p.parallel, 0.0);
  for (const auto& e : p.edges)
    strip[e.strip] += e.edge.resistance;
  double g = 0;
  for (double r : strip)
    g += 1.0 / r;
  return 1.0 / g;
}

// The bigger-pad box of the regression below, coarser so a solve is cheap: pad 1 x 2.1-2.9, pad 2 x 5.1-5.9,
// both y 6.2-7.8 mm; pad 1's corners cut by 0.34 mm when `cut`; its track covers only its lower-left part.
board::Snapshot bigPads(bool cut) {
  const std::string pad1 = cut ? "[[0.00244,0.0062],[0.00256,0.0062],[0.0029,0.00654],[0.0029,0.00746],"
                                 "[0.00256,0.0078],[0.00244,0.0078],[0.0021,0.00746],[0.0021,0.00654]]"
                               : "[[0.0021,0.0062],[0.0029,0.0062],[0.0029,0.0078],[0.0021,0.0078]]";
  const std::string json = R"({"format":"kicad-em-fdtd.snapshot","version":1,
      "board":{"name":"bigpads"},
      "outline":[[0,0],[0.01,0],[0.01,0.01],[0,0.01]],
      "stackup":[{"name":"F.Cu","kind":"copper"},
                 {"name":"core","kind":"dielectric","thickness":0.0008,"epsilon_r":4.4,"loss_tangent":0.0}],
      "copper":[{"layer":"F.Cu","owner":"","net":"A","polygon":[[0.0012,0.0012],[0.0029,0.0012],[0.0029,0.0056],[0.0012,0.0056]]},
                {"layer":"F.Cu","owner":"","net":"A","polygon":[[0.0016,0.0055],[0.0025,0.0055],[0.0025,0.007],[0.0016,0.007]]},
                {"layer":"F.Cu","owner":"","net":"B","polygon":[[0.0051,0.0012],[0.0088,0.0012],[0.0088,0.0088],[0.0051,0.0088]]},
                {"layer":"F.Cu","owner":"R1","net":"A","polygon":)" +
                           pad1 + R"(},
                {"layer":"F.Cu","owner":"R1","net":"B","polygon":[[0.0051,0.0062],[0.0059,0.0062],[0.0059,0.0078],[0.0051,0.0078]]}],
      "vias":[],
      "components":[{"ref":"R1","value":"100","layer":"F.Cu","x":0.004,"y":0.007,
                     "pads":[{"number":"1","net":"A","x":0.0025,"y":0.007},{"number":"2","net":"B","x":0.0055,"y":0.007}]}],
      "ports":[{"name":"P1","layer":"F.Cu","a":[0.003,0.004],"b":[0.005,0.004],"width":0.0022,"impedance":50}]})";
  return board::parseSnapshot(json);
}

} // namespace

SCENARIO("A fitted part's dead strips are left out and its value is spread over the live ones") {
  const board::GridPlan plan{
      .lateralCell = 0.1e-3, .maxDielectricCell = 0.4e-3, .airMargin = 2e-3, .airCell = 1e-3};
  GIVEN("a 100 ohm part whose pad 1 has its corners cut, on 0.1 mm cells") {
    const auto m = board::voxelize(partOnPad(true), board::Selection{}, plan, 1e9);
    const auto& p = planOf(m, "R1");
    REQUIRE(m.partStrips.count("R1") == 1);
    const auto [live, all] = m.partStrips.at("R1");
    THEN("some strips were dead, and the plan keeps exactly the live ones") {
      INFO("live " << live << " of " << all << ", plan " << p.parallel << " x " << p.series);
      REQUIRE(live > 0);
      REQUIRE(live < all);
      REQUIRE(p.parallel == live);
      REQUIRE(p.edges.size() == p.series * live);
    }
    THEN("the plan presents the part's 100 ohm, to 1e-9") {
      REQUIRE(std::abs(planOhms(p) - 100.0) < 1e-9);
    }
    THEN("a note (not a warning) says how many strips were left out, and the part's note gives the live "
         "count") {
      const std::string note = noteFor(m, "CHECK part strips: R1: ");
      INFO(note);
      REQUIRE(note.rfind("CHECK part strips: R1: " + std::to_string(all - live) + " of its " +
                             std::to_string(all) + " strips",
                         0) == 0);
      REQUIRE(noteFor(m, "component R1: ").find(", " + std::to_string(live) + " strip(s);") !=
              std::string::npos);
    }
  }
  GIVEN("the same part with a rectangular pad 1") {
    const auto m = board::voxelize(partOnPad(false), board::Selection{}, plan, 1e9);
    const auto& p = planOf(m, "R1");
    THEN("every strip is kept, each edge holds R n share as before, and there is no part-strips note") {
      REQUIRE(m.partStrips.at("R1").first == m.partStrips.at("R1").second);
      REQUIRE(p.parallel == m.partStrips.at("R1").second);
      for (const auto& e : p.edges)
        REQUIRE(std::abs(e.edge.resistance - 100.0 * static_cast<double>(p.parallel) * e.share) < 1e-9);
      REQUIRE(noteFor(m, "CHECK part strips: R1: ").empty());
    }
  }
  GIVEN("a part whose pad 1 is far narrower than a cell, so no strip reaches it") {
    auto snap = partOnPad(false);
    for (auto& cs : snap.copper)
      if (cs.owner == "R1" && cs.net == "A")
        cs.outer = {{0.00288, 0.00698}, {0.0029, 0.00698}, {0.0029, 0.00702}, {0.00288, 0.00702}};
    for (auto& c : snap.components)
      if (c.ref == "R1") {
        c.pads[0].x = 0.00289;
        c.pads[0].y = 0.007;
      }
    const auto m = board::voxelize(snap, board::Selection{}, plan, 1e9);
    THEN("a WARNING says the part is open in the model") {
      const std::string note = noteFor(m, "CHECK part strips: R1: ");
      INFO(note);
      REQUIRE(note.rfind("WARNING: CHECK part strips: R1: none of its ", 0) == 0);
      REQUIRE(note.find("the part is open in the model") != std::string::npos);
    }
  }
}

SCENARIO("A part on cut-corner pads reads what the same part on square pads reads", "[slow]") {
  GIVEN("a 50 ohm port into a fitted 100 ohm part on 0.2 mm cells, 1-3 GHz, pad 1 cut or square") {
    const board::GridPlan plan{
        .lateralCell = 0.2e-3, .maxDielectricCell = 0.4e-3, .airMargin = 8e-3, .airCell = 1e-3};
    sim::RunOptions opt;
    opt.fMinHz = 1e9;
    opt.fMaxHz = 3e9;
    opt.points = 5;
    opt.cpmlCells = 6;
    const auto cut = board::voxelize(bigPads(true), board::Selection{}, plan, 2e9);
    const auto square = board::voxelize(bigPads(false), board::Selection{}, plan, 2e9);
    REQUIRE(cut.partStrips.at("R1").first < cut.partStrips.at("R1").second); // the cut pad has dead strips
    WHEN("both are solved") {
      const auto a = sim::runOnePort(cut, opt, sim::makeCpuEngine).s.s11;
      const auto b = sim::runOnePort(square, opt, sim::makeCpuEngine).s.s11;
      THEN("S11 agrees within 0.02 at every frequency (before the fix the cut pad read 100 n / n_live ohm)") {
        for (std::size_t k = 0; k < a.size(); ++k) {
          INFO("k " << k << ": cut " << a[k] << ", square " << b[k]);
          REQUIRE(std::abs(a[k] - b[k]) < 0.02);
        }
      }
    }
  }
}
