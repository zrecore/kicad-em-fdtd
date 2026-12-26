// BDD scenarios for the part and port strips: a fitted part's strips span its pads' bounding boxes, and a
// driven port's span its width (the plugin's two-pad port: the pads' overlap), so a strip whose end does not
// reach the pad's copper (a rounded or cut corner the grid leaves off) carries no current. It used to count
// in the per-edge share anyway, so the model held R n / n_live (docs/trust.md, Established 2026-12-05) and a
// port read Z n / n_live; the voxelizer now leaves such strips out and spreads the part or port over the live
// ones, and says so.
#include <catch2/catch_test_macros.hpp>

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdio>
#include <stdexcept>
#include <string>
#include <vector>

#include "board/snapshot.hpp"
#include "board/voxelize.hpp"
#include "sim/simulation.hpp"

namespace {

// A snapshot of a 10 mm box on one 0.8 mm FR-4 core (F.Cu on top, no ground) named `name`, with the items of
// its copper, components and ports arrays as given (JSON text, metres).
board::Snapshot boxSnapshot(const std::string& name, const std::string& copper, const std::string& components,
                            const std::string& ports) {
  const std::string json = R"({"format":"kicad-em-fdtd.snapshot","version":1,
      "board":{"name":")" + name +
                           R"("},
      "outline":[[0,0],[0.01,0],[0.01,0.01],[0,0.01]],
      "stackup":[{"name":"F.Cu","kind":"copper"},
                 {"name":"core","kind":"dielectric","thickness":0.0008,"epsilon_r":4.4,"loss_tangent":0.0}],
      "copper":[)" + copper +
                           R"(],
      "vias":[],
      "components":[)" + components +
                           R"(],
      "ports":[)" + ports + R"(]})";
  return board::parseSnapshot(json);
}

// The small pads of partOnPad and portOnPads: pad 1 x 2.5-2.9 mm, y 6.6-7.4 mm, its corners cut by 0.17 mm
// (an octagon, like a rounded pad) when `cut`; pad 2 x 5.1-5.5 mm, the same y. Box pad i is {x0, y0, x1, y1}.
const std::array<double, 4> kSmallPad1{0.0025, 0.0066, 0.0029, 0.0074},
    kSmallPad2{0.0051, 0.0066, 0.0055, 0.0074};
// Small pad 1's polygon as JSON (metres): the octagon when `cut`, else the rectangle.
std::string smallPad1(bool cut) {
  return cut ? "[[0.00267,0.0066],[0.00273,0.0066],[0.0029,0.00677],[0.0029,0.00723],"
               "[0.00273,0.0074],[0.00267,0.0074],[0.0025,0.00723],[0.0025,0.00677]]"
             : "[[0.0025,0.0066],[0.0029,0.0066],[0.0029,0.0074],[0.0025,0.0074]]";
}
// The copper of the small-pad box: net A (x 1.2-2.9 mm, y 1.2-6.0 mm) with a track that covers only pad 1's
// lower-left part, so pad 1's right corners are its own, and net B's solid copper (x 5.1-8.8 mm) under pad 2.
const std::string kSmallPadNets =
    R"({"layer":"F.Cu","owner":"","net":"A","polygon":[[0.0012,0.0012],[0.0029,0.0012],[0.0029,0.006],[0.0012,0.006]]},
       {"layer":"F.Cu","owner":"","net":"A","polygon":[[0.002,0.0059],[0.0027,0.0059],[0.0027,0.007],[0.002,0.007]]},
       {"layer":"F.Cu","owner":"","net":"B","polygon":[[0.0051,0.0012],[0.0088,0.0012],[0.0088,0.0088],[0.0051,0.0088]]})";

// The big pads of bigPads and bigPortOnPads: pad 1 x 2.1-2.9 mm, y 6.2-7.8 mm, its corners cut by 0.34 mm
// when `cut`; pad 2 x 5.1-5.9 mm, the same y.
const std::array<double, 4> kBigPad1{0.0021, 0.0062, 0.0029, 0.0078},
    kBigPad2{0.0051, 0.0062, 0.0059, 0.0078};
// Big pad 1's polygon as JSON (metres): the octagon when `cut`, else the rectangle.
std::string bigPad1(bool cut) {
  return cut ? "[[0.00244,0.0062],[0.00256,0.0062],[0.0029,0.00654],[0.0029,0.00746],"
               "[0.00256,0.0078],[0.00244,0.0078],[0.0021,0.00746],[0.0021,0.00654]]"
             : "[[0.0021,0.0062],[0.0029,0.0062],[0.0029,0.0078],[0.0021,0.0078]]";
}
// The copper of the big-pad box: net A (x 1.2-2.9 mm, y 1.2-5.6 mm) with a track over pad 1's lower-left
// part, and net B's solid copper (x 5.1-8.8 mm) under pad 2.
const std::string kBigPadNets =
    R"({"layer":"F.Cu","owner":"","net":"A","polygon":[[0.0012,0.0012],[0.0029,0.0012],[0.0029,0.0056],[0.0012,0.0056]]},
       {"layer":"F.Cu","owner":"","net":"A","polygon":[[0.0016,0.0055],[0.0025,0.0055],[0.0025,0.007],[0.0016,0.007]]},
       {"layer":"F.Cu","owner":"","net":"B","polygon":[[0.0051,0.0012],[0.0088,0.0012],[0.0088,0.0088],[0.0051,0.0088]]})";

// The 50 ohm port of the part boxes: across the 2.2 mm gap at y 4 mm, 0.1 mm short of the copper at each end
// (the strip check finds it touches neither side and leaves it as it was).
const std::string kGapPort =
    R"({"name":"P1","layer":"F.Cu","a":[0.003,0.004],"b":[0.005,0.004],"width":0.0022,"impedance":50})";

// A 10 mm box with a fitted 100 ohm part R1 across the gap x 2.9-5.1 mm between the small pads (owned by R1):
// pad 2 sits on net B's solid copper, pad 1 is fed by a track that covers only its lower-left part. `cut`
// true cuts pad 1's corners; false leaves it a plain rectangle.
board::Snapshot partOnPad(bool cut) {
  return boxSnapshot(
      "strips",
      kSmallPadNets + R"(,{"layer":"F.Cu","owner":"R1","net":"A","polygon":)" + smallPad1(cut) +
          R"(},{"layer":"F.Cu","owner":"R1","net":"B","polygon":[[0.0051,0.0066],[0.0055,0.0066],[0.0055,0.0074],[0.0051,0.0074]]})",
      R"({"ref":"R1","value":"100","layer":"F.Cu","x":0.004,"y":0.007,
          "pads":[{"number":"1","net":"A","x":0.0027,"y":0.007},{"number":"2","net":"B","x":0.0053,"y":0.007}]})",
      kGapPort);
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

// The bigger-pad box of the regression below, coarser so a solve is cheap: the big pads (owned by R1), pad
// 1's corners cut when `cut`; its track covers only its lower-left part.
board::Snapshot bigPads(bool cut) {
  return boxSnapshot(
      "bigpads",
      kBigPadNets + R"(,{"layer":"F.Cu","owner":"R1","net":"A","polygon":)" + bigPad1(cut) +
          R"(},{"layer":"F.Cu","owner":"R1","net":"B","polygon":[[0.0051,0.0062],[0.0059,0.0062],[0.0059,0.0078],[0.0051,0.0078]]})",
      R"({"ref":"R1","value":"100","layer":"F.Cu","x":0.004,"y":0.007,
          "pads":[{"number":"1","net":"A","x":0.0025,"y":0.007},{"number":"2","net":"B","x":0.0055,"y":0.007}]})",
      kGapPort);
}

// The port the plugin's two-pad flow makes between pad boxes `a` and `b` ({x0, y0, x1, y1}, metres), as JSON:
// port_between in plugin/src/emfdtd_plugin/geometry.py for pads that face each other (along the axis of the
// larger centre distance, from a's facing edge to b's, as wide as the pads overlap across the gap).
std::string portBetween(const std::array<double, 4>& a, const std::array<double, 4>& b) {
  const bool alongX = std::abs(b[0] + b[2] - a[0] - a[2]) >= std::abs(b[1] + b[3] - a[1] - a[3]);
  const int i0 = alongX ? 0 : 1, i1 = alongX ? 2 : 3, t0 = alongX ? 1 : 0, t1 = alongX ? 3 : 2;
  const bool aFirst = a[i0] <= b[i0];
  const double start = aFirst ? a[i1] : a[i0], end = aFirst ? b[i0] : b[i1];
  const double lo = std::max(a[t0], b[t0]), hi = std::min(a[t1], b[t1]), centre = 0.5 * (lo + hi);
  char buf[240];
  std::snprintf(
      buf, sizeof buf,
      R"({"name":"P1","layer":"F.Cu","a":[%.17g,%.17g],"b":[%.17g,%.17g],"width":%.17g,"impedance":50})",
      alongX ? start : centre, alongX ? centre : start, alongX ? end : centre, alongX ? centre : end,
      hi - lo);
  return buf;
}

// The small-pad box with no part: the pads are plain copper (no owner), pad 1's polygon `pad1` (JSON, within
// kSmallPad1's box), and the driven 50 ohm port P1 spans them as the plugin's two-pad flow makes it
// (portBetween).
board::Snapshot portOnPadsWith(const std::string& pad1) {
  return boxSnapshot(
      "portstrips",
      kSmallPadNets + R"(,{"layer":"F.Cu","owner":"","net":"A","polygon":)" + pad1 +
          R"(},{"layer":"F.Cu","owner":"","net":"B","polygon":[[0.0051,0.0066],[0.0055,0.0066],[0.0055,0.0074],[0.0051,0.0074]]})",
      "", portBetween(kSmallPad1, kSmallPad2));
}

// portOnPadsWith with small pad 1, its corners cut when `cut`.
board::Snapshot portOnPads(bool cut) {
  return portOnPadsWith(smallPad1(cut));
}

// The big-pad box with the driven 50 ohm port P1 across the big pads (portBetween; pad 1's corners cut when
// `cut`) and a known load: a fitted 100 ohm R2 on square pads inside the solid copper of nets A and B
// (x 2.5-2.9 and 5.1-5.5 mm, y 3.0-3.8 mm), so every strip of R2 is live and only the port differs between
// the two.
board::Snapshot bigPortOnPads(bool cut) {
  return boxSnapshot(
      "bigportstrips",
      kBigPadNets + R"(,{"layer":"F.Cu","owner":"","net":"A","polygon":)" + bigPad1(cut) +
          R"(},{"layer":"F.Cu","owner":"","net":"B","polygon":[[0.0051,0.0062],[0.0059,0.0062],[0.0059,0.0078],[0.0051,0.0078]]},
          {"layer":"F.Cu","owner":"R2","net":"A","polygon":[[0.0025,0.003],[0.0029,0.003],[0.0029,0.0038],[0.0025,0.0038]]},
          {"layer":"F.Cu","owner":"R2","net":"B","polygon":[[0.0051,0.003],[0.0055,0.003],[0.0055,0.0038],[0.0051,0.0038]]})",
      R"({"ref":"R2","value":"100","layer":"F.Cu","x":0.004,"y":0.0034,
          "pads":[{"number":"1","net":"A","x":0.0027,"y":0.0034},{"number":"2","net":"B","x":0.0053,"y":0.0034}]})",
      portBetween(kBigPad1, kBigPad2));
}

// Sum of the source shares of each strip of plan `p` (sim::buildSolver drives edge e with e.sign * e.share
// * Vs, so every strip should total 1).
std::vector<double> stripShares(const board::PortPlan& p) {
  std::vector<double> sum(p.parallel, 0.0);
  for (const auto& e : p.edges)
    sum.at(e.strip) += e.share;
  return sum;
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

SCENARIO("A driven port's dead strips are left out and its source and impedance spread over the live ones") {
  const board::GridPlan plan{
      .lateralCell = 0.1e-3, .maxDielectricCell = 0.4e-3, .airMargin = 2e-3, .airCell = 1e-3};
  GIVEN("a 50 ohm port across two pads as the plugin makes it, pad 1's corners cut, on 0.1 mm cells") {
    const auto m = board::voxelize(portOnPads(true), board::Selection{}, plan, 1e9);
    const auto& p = planOf(m, "P1");
    REQUIRE(m.portStrips.count("P1") == 1);
    const auto [live, all] = m.portStrips.at("P1");
    THEN("some strips were dead, and the plan keeps exactly the live ones, numbered from 0") {
      INFO("live " << live << " of " << all << ", plan " << p.parallel << " x " << p.series);
      REQUIRE(live > 0);
      REQUIRE(live < all);
      REQUIRE(p.parallel == live);
      REQUIRE(p.edges.size() == p.series * live);
    }
    THEN("the plan presents the port's 50 ohm, to 1e-9, and every kept strip carries the whole source") {
      REQUIRE(std::abs(planOhms(p) - 50.0) < 1e-9);
      for (double s : stripShares(p))
        REQUIRE(std::abs(s - 1.0) < 1e-12);
    }
    THEN("a note (not a warning) says how many strips were left out") {
      const std::string note = noteFor(m, "CHECK port strips: P1: ");
      INFO(note);
      REQUIRE(note.rfind("CHECK port strips: P1: " + std::to_string(all - live) + " of its " +
                             std::to_string(all) + " strips",
                         0) == 0);
    }
  }
  GIVEN("the same port across a rectangular pad 1") {
    const auto m = board::voxelize(portOnPads(false), board::Selection{}, plan, 1e9);
    const auto& p = planOf(m, "P1");
    THEN("every strip is kept, each edge holds Z n share as before, and there is no port-strips note") {
      REQUIRE(m.portStrips.at("P1").first == m.portStrips.at("P1").second);
      REQUIRE(p.parallel == m.portStrips.at("P1").second);
      REQUIRE(p.parallel > 1);
      for (const auto& e : p.edges)
        REQUIRE(std::abs(e.edge.resistance - 50.0 * static_cast<double>(p.parallel) * e.share) < 1e-9);
      REQUIRE(noteFor(m, "CHECK port strips: P1: ").empty());
    }
  }
  GIVEN("the port across a square pad 1 with a notch (y 6.875-7.125 mm, 0.2 mm deep) in the middle of its "
        "facing edge") {
    // the middle strip of the list ends in the notch, so it is dead while the others reach the pad
    const auto m = board::voxelize(
        portOnPadsWith(
            "[[0.0025,0.0066],[0.0029,0.0066],[0.0029,0.006875],[0.0027,0.006875],[0.0027,0.007125],"
            "[0.0029,0.007125],[0.0029,0.0074],[0.0025,0.0074]]"),
        board::Selection{}, plan, 1e9);
    const auto& p = planOf(m, "P1");
    const auto [live, all] = m.portStrips.at("P1");
    THEN("only the notch's strips are left out, not the whole port, and the plan presents 50 ohm") {
      INFO("live " << live << " of " << all << "; " << noteFor(m, "CHECK port strips: P1: "));
      REQUIRE(live < all);
      REQUIRE(live + 3 >= all);
      REQUIRE(noteFor(m, "CHECK port strips: P1: ").rfind("WARNING: ", 0) != 0);
      REQUIRE(std::abs(planOhms(p) - 50.0) < 1e-9);
    }
  }
  GIVEN("a port whose ends are a cell short of the copper on both sides, so no strip reaches it") {
    // the part boxes' P1: x 3.0-5.0 mm while the copper ends at 2.9 and starts at 5.1 mm
    const auto m = board::voxelize(partOnPad(false), board::Selection{}, plan, 1e9);
    const auto& p = planOf(m, "P1");
    THEN("a WARNING says the port drives only its own gap, and the plan is left as it was") {
      const std::string note = noteFor(m, "CHECK port strips: P1: ");
      INFO(note);
      REQUIRE(note.rfind("WARNING: CHECK port strips: P1: none of its ", 0) == 0);
      REQUIRE(m.portStrips.at("P1").first == 0);
      REQUIRE(p.parallel == m.portStrips.at("P1").second);
      for (const auto& e : p.edges)
        REQUIRE(std::abs(e.edge.resistance - 50.0 * static_cast<double>(p.parallel) * e.share) < 1e-9);
    }
  }
}

SCENARIO(
    "A port with few strips on cut-corner pads keeps every strip that reaches the pads' straight edges") {
  // On coarse cells the port has 2 to 4 strips and rounding can leave one pad edge out, so the strip in the
  // middle of the list can be a dead corner strip. Strips whose y lies on the straight part of pad 1's facing
  // edge (y 6.77 to 7.23 mm, past the 0.17 mm cuts) end on pad 1 and on net B's solid copper: they are live
  // whatever the mesh, so the check must keep at least those, and never call such a port dead.
  for (const double cell : {0.4e-3, 0.3e-3, 0.27e-3, 0.2e-3, 0.16e-3, 0.13e-3}) {
    GIVEN("the plugin's port across the small pads, pad 1's corners cut, on " << cell * 1e3 << " mm cells") {
      const board::GridPlan plan{
          .lateralCell = cell, .maxDielectricCell = 0.4e-3, .airMargin = 2e-3, .airCell = 1e-3};
      const auto m = board::voxelize(portOnPads(true), board::Selection{}, plan, 1e9);
      const auto& p = planOf(m, "P1");
      std::vector<std::size_t> straight; // across-gap nodes of the strips on the straight part of the edge
      for (const auto& e : p.edges) {
        const double y = m.originY + m.grid.edge(fdtd::Y, e.edge.j);
        if (y > 0.00677 + 1e-9 && y < 0.00723 - 1e-9 &&
            std::find(straight.begin(), straight.end(), e.edge.j) == straight.end())
          straight.push_back(e.edge.j);
      }
      THEN("the plan keeps at least the strips on the straight edge, presents 50 ohm, and gives no warning") {
        const auto counts =
            m.portStrips.count("P1") ? m.portStrips.at("P1") : std::pair{p.parallel, p.parallel};
        INFO("strips on the straight edge " << straight.size() << ", live " << counts.first << " of "
                                            << counts.second << "; "
                                            << noteFor(m, "CHECK port strips: P1: "));
        REQUIRE(counts.first >= straight.size());
        REQUIRE(p.parallel == counts.first);
        REQUIRE(std::abs(planOhms(p) - 50.0) < 1e-9);
        if (!straight.empty())
          REQUIRE(noteFor(m, "CHECK port strips: P1: ").rfind("WARNING: ", 0) != 0);
      }
    }
  }
}

SCENARIO("A port on cut-corner pads reads what the same port on square pads reads", "[slow]") {
  GIVEN("a 50 ohm port across the big pads into a fitted 100 ohm part on 0.2 mm cells, 1-3 GHz, pad 1 cut or "
        "square") {
    const board::GridPlan plan{
        .lateralCell = 0.2e-3, .maxDielectricCell = 0.4e-3, .airMargin = 8e-3, .airCell = 1e-3};
    sim::RunOptions opt;
    opt.fMinHz = 1e9;
    opt.fMaxHz = 3e9;
    opt.points = 5;
    opt.cpmlCells = 6;
    const auto cut = board::voxelize(bigPortOnPads(true), board::Selection{}, plan, 2e9);
    const auto square = board::voxelize(bigPortOnPads(false), board::Selection{}, plan, 2e9);
    INFO("cut: " << cut.portStrips.at("P1").first << " of " << cut.portStrips.at("P1").second << " live");
    REQUIRE(cut.portStrips.at("P1").first < cut.portStrips.at("P1").second); // the cut pad has dead strips
    REQUIRE(square.portStrips.at("P1").first == square.portStrips.at("P1").second);
    REQUIRE(cut.partStrips.at("R2").first == cut.partStrips.at("R2").second); // the load is whole in both
    WHEN("both are solved") {
      const auto a = sim::runOnePort(cut, opt, sim::makeCpuEngine).s.s11;
      const auto b = sim::runOnePort(square, opt, sim::makeCpuEngine).s.s11;
      THEN("S11 agrees within 0.02 at every frequency (before the fix the cut pad's port read 50 n / n_live "
           "ohm)") {
        for (std::size_t k = 0; k < a.size(); ++k) {
          INFO("k " << k << ": cut " << a[k] << ", square " << b[k] << ", |diff| " << std::abs(a[k] - b[k]));
          CHECK(std::abs(a[k] - b[k]) < 0.02);
        }
      }
    }
  }
}
