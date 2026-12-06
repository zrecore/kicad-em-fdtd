// BDD scenarios for the part-strips check: a fitted part's strips span its pads' bounding boxes, and a strip
// whose end does not reach the pad's copper (a rounded or cut corner the grid leaves off) carries no current
// while still counting in the per-edge share, so the model holds R n / n_live (docs/trust.md, Established
// 2026-12-05). The check only reports: it drops no strip and changes no edge.
#include <catch2/catch_test_macros.hpp>

#include <cstdio>
#include <stdexcept>
#include <string>

#include "board/snapshot.hpp"
#include "board/voxelize.hpp"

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

} // namespace

SCENARIO(
    "A fitted part whose strips do not all reach its pads is named with the value the model really holds") {
  const board::GridPlan plan{
      .lateralCell = 0.1e-3, .maxDielectricCell = 0.4e-3, .airMargin = 2e-3, .airCell = 1e-3};
  GIVEN("a 100 ohm part whose pad 1 has its corners cut, on 0.1 mm cells") {
    const auto m = board::voxelize(partOnPad(true), board::Selection{}, plan, 1e9);
    const auto& p = planOf(m, "R1");
    REQUIRE(m.partStrips.count("R1") == 1);
    const auto [live, all] = m.partStrips.at("R1");
    THEN("some strips are dead, and the check dropped none: the plan keeps all n strips and edges") {
      INFO("live " << live << " of " << all << ", plan " << p.parallel << " x " << p.series);
      REQUIRE(all == p.parallel);
      REQUIRE(p.edges.size() == p.series * p.parallel);
      REQUIRE(live > 0);
      REQUIRE(live < all);
    }
    THEN("a WARNING names the part, the count and the value the model holds, 100 n / n_live ohm") {
      const std::string note = noteFor(m, "CHECK part strips: R1: ");
      INFO(note);
      REQUIRE(note.rfind("WARNING: ", 0) == 0);
      REQUIRE(note.find(std::to_string(live) + " of " + std::to_string(all) + " strips") !=
              std::string::npos);
      char held[32];
      std::snprintf(held, sizeof held, "%.4g ohm",
                    100.0 * static_cast<double>(all) / static_cast<double>(live));
      REQUIRE(note.find(held) != std::string::npos);
    }
  }
  GIVEN("the same part with a rectangular pad 1") {
    const auto m = board::voxelize(partOnPad(false), board::Selection{}, plan, 1e9);
    THEN("every strip reaches both pads and there is no part-strips note") {
      REQUIRE(m.partStrips.count("R1") == 1);
      REQUIRE(m.partStrips.at("R1").first == m.partStrips.at("R1").second);
      REQUIRE(noteFor(m, "CHECK part strips: R1: ").empty());
    }
  }
}
