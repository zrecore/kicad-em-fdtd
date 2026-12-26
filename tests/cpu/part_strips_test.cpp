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

// The polygon of box {x0, y0, x1, y1} (metres) as JSON.
std::string rectJson(const std::array<double, 4>& b) {
  char buf[200];
  std::snprintf(buf, sizeof buf, "[[%.17g,%.17g],[%.17g,%.17g],[%.17g,%.17g],[%.17g,%.17g]]", b[0], b[1],
                b[2], b[1], b[2], b[3], b[0], b[3]);
  return buf;
}

// One F.Cu copper item of net `net` owned by `owner` ("" for none) covering box `b`, as JSON.
std::string copperJson(const std::string& net, const std::string& owner, const std::array<double, 4>& b) {
  return R"({"layer":"F.Cu","owner":")" + owner + R"(","net":")" + net + R"(","polygon":)" + rectJson(b) +
         "}";
}

// The big-pad box with the fitted part R1 (value `value`) on its pads (owned by R1): pad 1's corners cut when
// `cut`, pad 2's copper box `pad2`, and the extra copper items `extra` (JSON, each with a leading comma, or
// ""). `port` is the driven port as JSON (kGapPort by default).
board::Snapshot bigPadsWith(bool cut, const std::array<double, 4>& pad2, const std::string& extra,
                            const std::string& value = "100", const std::string& port = kGapPort) {
  return boxSnapshot("bigpads",
                     kBigPadNets + R"(,{"layer":"F.Cu","owner":"R1","net":"A","polygon":)" + bigPad1(cut) +
                         "}," + copperJson("B", "R1", pad2) + extra,
                     R"({"ref":"R1","value":")" + value + R"(","layer":"F.Cu","x":0.004,"y":0.007,
          "pads":[{"number":"1","net":"A","x":0.0025,"y":0.007},{"number":"2","net":"B","x":0.0055,"y":0.007}]})",
                     port);
}

// The bigger-pad box of the regression below, coarser so a solve is cheap: the big pads (owned by R1), pad
// 1's corners cut when `cut`; its track covers only its lower-left part.
board::Snapshot bigPads(bool cut) {
  return bigPadsWith(cut, kBigPad2, "");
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
// kSmallPad1's box), pad 2's box `pad2`, the extra copper items `extra` (JSON, each with a leading comma, or
// ""), and the driven port `port` (JSON; by default the 50 ohm P1 across the two pads as the plugin's two-pad
// flow makes it, portBetween).
board::Snapshot portOnPadsWith(const std::string& pad1, const std::array<double, 4>& pad2 = kSmallPad2,
                               const std::string& extra = "", const std::string& port = "") {
  return boxSnapshot("portstrips",
                     kSmallPadNets + R"(,{"layer":"F.Cu","owner":"","net":"A","polygon":)" + pad1 + "}," +
                         copperJson("B", "", pad2) + extra,
                     "", port.empty() ? portBetween(kSmallPad1, pad2) : port);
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

// How many edges of plan `p` have their two nodes in one conductor of model `m`: a union-find over every PEC
// edge of the whole grid (all planes), independent of the voxelizer's own windowed check. For boxes whose
// pads are not joined anywhere, so a far loop cannot count.
std::size_t shortedEdges(const board::Model& m, const board::PortPlan& p) {
  const auto& g = m.grid;
  const std::size_t nx = g.nodes(fdtd::X), ny = g.nodes(fdtd::Y), n = nx * ny * g.nodes(fdtd::Z);
  std::vector<std::size_t> parent(n);
  for (std::size_t i = 0; i < n; ++i)
    parent[i] = i;
  auto find = [&](std::size_t a) {
    while (parent[a] != a)
      a = parent[a] = parent[parent[a]];
    return a;
  };
  auto stride = [&](fdtd::Axis a) { return a == fdtd::X ? std::size_t{1} : a == fdtd::Y ? nx : nx * ny; };
  for (const auto& e : m.pecEdges)
    parent[find(e.node)] = find(e.node + stride(e.axis));
  std::size_t count = 0;
  for (const auto& e : p.edges) {
    const std::size_t a = g.nodeIndex(e.edge.i, e.edge.j, e.edge.k);
    count += find(a) == find(a + stride(e.edge.component)) ? 1 : 0;
  }
  return count;
}

// The length (metres) of each strip of plan `p` in model `m`: its edges' cell sizes summed.
std::vector<double> stripLengths(const board::Model& m, const board::PortPlan& p) {
  std::vector<double> len(p.parallel, 0.0);
  for (const auto& e : p.edges) {
    const auto ax = e.edge.component;
    len.at(e.strip) += m.grid.cellSize(ax, ax == fdtd::X ? e.edge.i : ax == fdtd::Y ? e.edge.j : e.edge.k);
  }
  return len;
}

// Whether two models hold the same conductors and the same plan for `ref`: equal PEC edge lists, and the
// plans' edges in the same order at the same places with the same strip, sign, share and R, L, C (relative
// 1e-12). Returns the first difference in words, or "" when they are the same.
std::string planDiff(const board::Model& a, const board::Model& b, const std::string& ref) {
  if (a.pecEdges.size() != b.pecEdges.size())
    return "PEC edges " + std::to_string(a.pecEdges.size()) + " vs " + std::to_string(b.pecEdges.size());
  for (std::size_t i = 0; i < a.pecEdges.size(); ++i)
    if (a.pecEdges[i].axis != b.pecEdges[i].axis || a.pecEdges[i].node != b.pecEdges[i].node)
      return "PEC edge " + std::to_string(i) + " differs";
  const auto &p = planOf(a, ref), &q = planOf(b, ref);
  if (p.parallel != q.parallel || p.edges.size() != q.edges.size())
    return "plan " + std::to_string(p.parallel) + " strips / " + std::to_string(p.edges.size()) +
           " edges vs " + std::to_string(q.parallel) + " / " + std::to_string(q.edges.size());
  auto close = [](double x, double y) { return x == y || std::abs(x - y) <= 1e-12 * std::abs(y); };
  for (std::size_t i = 0; i < p.edges.size(); ++i) {
    const auto &e = p.edges[i], &f = q.edges[i];
    if (e.edge.i != f.edge.i || e.edge.j != f.edge.j || e.edge.k != f.edge.k ||
        e.edge.component != f.edge.component || e.strip != f.strip || e.sign != f.sign)
      return "edge " + std::to_string(i) + " at another place";
    if (!close(e.share, f.share) || !close(e.edge.resistance, f.edge.resistance) ||
        !close(e.edge.inductance, f.edge.inductance) || !close(e.edge.capacitance, f.edge.capacitance))
      return "edge " + std::to_string(i) + " holds another value";
  }
  return {};
}

// Net B copper reaching into the big-pad part's gap from pad 2's side: x 3.6-5.1 mm, wider than the pads
// (y 5.8-8.2 mm), so 1.5 of the 2.2 mm gap lies over copper that holds pad 2.
const std::array<double, 4> kPourIntoGap{0.0036, 0.0058, 0.0051, 0.0082};
// Pad 2's box for the control of the pour: pad 2 drawn out to where the pour starts (x 3.6-5.9 mm), so the
// copper is the same and the part's gap is only the open 0.7 mm.
const std::array<double, 4> kBigPad2ToPour{0.0036, 0.0062, 0.0059, 0.0078};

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

// A part whose pad sits in copper of its own conductor that reaches into the gap between its pads (a shunt
// part's ground pad in a pour, 2026-12-25): expandGap lays the series cells from pad box to pad box, so those
// over that copper had both ends in one conductor and carried no voltage, and the part read its value times
// the fraction of the gap not over copper (docs/trust.md). The voxelizer now leaves those cells out (copper
// again), spreads the part over the open length of each strip, and says so.
SCENARIO("A fitted part over copper that reaches into its gap holds its value over the open length") {
  const board::GridPlan plan{
      .lateralCell = 0.1e-3, .maxDielectricCell = 0.4e-3, .airMargin = 2e-3, .airCell = 1e-3};
  const std::string pour = "," + copperJson("B", "", kPourIntoGap);
  GIVEN(
      "a 100 ohm part whose pad 2 sits in net B copper that covers 1.5 of its 2.2 mm gap, on 0.1 mm cells") {
    const auto m = board::voxelize(bigPadsWith(false, kBigPad2, pour), board::Selection{}, plan, 1e9);
    const auto& p = planOf(m, "R1");
    THEN("no edge of the plan has its two nodes in one conductor") {
      REQUIRE(shortedEdges(m, p) == 0);
    }
    THEN("each strip keeps only the open 0.7 mm, holds R n over it, and the plan presents 100 ohm, to 1e-9") {
      const auto len = stripLengths(m, p);
      const double n = static_cast<double>(p.parallel);
      for (const double l : len) {
        INFO("strip length " << l * 1e3 << " mm");
        REQUIRE(std::abs(l - 0.7e-3) < 1e-9);
      }
      for (const auto& e : p.edges) {
        const double dl = m.grid.cellSize(fdtd::X, e.edge.i);
        REQUIRE(std::abs(e.edge.resistance - 100.0 * n * dl / len[e.strip]) < 1e-9);
      }
      REQUIRE(std::abs(planOhms(p) - 100.0) < 1e-9);
      for (double s : stripShares(p))
        REQUIRE(std::abs(s - 1.0) < 1e-12);
    }
    THEN("its conductors and plan are those of the same copper with pad 2 drawn out to where the pour "
         "starts") {
      const auto c = board::voxelize(bigPadsWith(false, kBigPad2ToPour, pour), board::Selection{}, plan, 1e9);
      REQUIRE(shortedEdges(c, planOf(c, "R1")) == 0);
      const std::string diff = planDiff(m, c, "R1");
      INFO(diff);
      REQUIRE(diff.empty());
    }
    THEN(
        "a note (not a warning) says how much of the gap lay over copper, and the part's note gives the open "
        "cells") {
      const std::string note = noteFor(m, "CHECK part strips: R1: ");
      INFO(note);
      REQUIRE(note.rfind("CHECK part strips: R1: ", 0) == 0);
      REQUIRE(note.find("1.5 of the gap's 2.2 mm") != std::string::npos);
      REQUIRE(note.find("the open 0.7 mm") != std::string::npos);
      INFO(noteFor(m, "component R1: "));
      REQUIRE(noteFor(m, "component R1: ").find(", 7 cell(s) across the gap") != std::string::npos);
    }
  }
  GIVEN("the same part and copper with R, L and C set by the user: 100 ohm || 10 nH || 1 pF") {
    board::Selection sel;
    sel.parts["R1"] = {board::PartTreatment::State::Values, false, 100.0, 10e-9, 1e-12};
    const auto m = board::voxelize(bigPadsWith(false, kBigPad2, pour), sel, plan, 1e9);
    const auto& p = planOf(m, "R1");
    THEN("each strip holds L n and C / n over its open cells, so the part is 10 nH and 1 pF, to 1e-9") {
      REQUIRE(shortedEdges(m, p) == 0);
      const double n = static_cast<double>(p.parallel);
      std::vector<double> l(p.parallel, 0.0), invC(p.parallel, 0.0);
      for (const auto& e : p.edges) {
        l[e.strip] += e.edge.inductance;
        invC[e.strip] += 1.0 / e.edge.capacitance;
      }
      for (std::size_t st = 0; st < p.parallel; ++st) {
        INFO("strip " << st << ": L " << l[st] << " H, 1/C " << invC[st] << " 1/F");
        REQUIRE(std::abs(l[st] / (10e-9 * n) - 1.0) < 1e-9);
        REQUIRE(std::abs(invC[st] * 1e-12 / n - 1.0) < 1e-9);
      }
    }
  }
  GIVEN("the box without the pour") {
    const auto m = board::voxelize(bigPads(false), board::Selection{}, plan, 1e9);
    const auto& p = planOf(m, "R1");
    THEN("every cell of the gap is kept, each edge holds R n share as before, and there is no part-strips "
         "note") {
      REQUIRE(p.edges.size() == p.series * p.parallel);
      for (const auto& e : p.edges)
        REQUIRE(std::abs(e.edge.resistance - 100.0 * static_cast<double>(p.parallel) * e.share) < 1e-9);
      REQUIRE(noteFor(m, "CHECK part strips: R1: ").empty());
    }
  }
}

SCENARIO("A part over a pour reads what the same part on a pad drawn out to the pour reads", "[slow]") {
  // The two models have the same copper; before the fix the pour's part held 100 x 0.7 / 2.2 = 32 ohm in the
  // model. After it the plans are equal by construction (the fast scenario above), so this guards the solve
  // path of a plan whose strips were shortened; the reading of a real box is in docs/trust.md.
  GIVEN("a 50 ohm port that reaches nets A and B (x 2.9-5.1 mm at y 4 mm) and the 100 ohm part, on 0.2 mm "
        "cells, 1-3 GHz, pad 2 in a pour or drawn out to it") {
    const board::GridPlan plan{
        .lateralCell = 0.2e-3, .maxDielectricCell = 0.4e-3, .airMargin = 8e-3, .airCell = 1e-3};
    sim::RunOptions opt;
    opt.fMinHz = 1e9;
    opt.fMaxHz = 3e9;
    opt.points = 5;
    opt.cpmlCells = 6;
    const std::string port =
        R"({"name":"P1","layer":"F.Cu","a":[0.0029,0.004],"b":[0.0051,0.004],"width":0.0022,"impedance":50})";
    const std::string pour = "," + copperJson("B", "", kPourIntoGap);
    const auto inPour =
        board::voxelize(bigPadsWith(false, kBigPad2, pour, "100", port), board::Selection{}, plan, 2e9);
    const auto drawnOut =
        board::voxelize(bigPadsWith(false, kBigPad2ToPour, pour, "100", port), board::Selection{}, plan, 2e9);
    WHEN("both are solved") {
      const auto a = sim::runOnePort(inPour, opt, sim::makeCpuEngine).s.s11;
      const auto b = sim::runOnePort(drawnOut, opt, sim::makeCpuEngine).s.s11;
      THEN("S11 agrees within 0.02 at every frequency") {
        for (std::size_t k = 0; k < a.size(); ++k) {
          INFO("k " << k << ": pour " << a[k] << ", drawn out " << b[k] << ", |diff| "
                    << std::abs(a[k] - b[k]));
          CHECK(std::abs(a[k] - b[k]) < 0.02);
        }
      }
    }
  }
}

SCENARIO("A fitted part whose pads copper joins is called shorted, and copper away from its gap is not") {
  const board::GridPlan plan{
      .lateralCell = 0.1e-3, .maxDielectricCell = 0.4e-3, .airMargin = 2e-3, .airCell = 1e-3};
  GIVEN("net B copper that fills the whole gap up to pad 1 (x 2.9-5.1 mm), so every cell of it is shorted") {
    const auto m = board::voxelize(
        bigPadsWith(false, kBigPad2, "," + copperJson("B", "", {0.0029, 0.0058, 0.0051, 0.0082})),
        board::Selection{}, plan, 1e9);
    const auto& p = planOf(m, "R1");
    THEN("a WARNING says the part is shorted in the model, and the plan is left as it was laid") {
      const std::string note = noteFor(m, "CHECK part strips: R1: ");
      INFO(note);
      REQUIRE(note.rfind("WARNING: CHECK part strips: R1: ", 0) == 0);
      REQUIRE(note.find("the part is shorted in the model") != std::string::npos);
      REQUIRE(p.edges.size() == p.series * p.parallel);
      for (const auto& e : p.edges)
        REQUIRE(std::abs(e.edge.resistance - 100.0 * static_cast<double>(p.parallel) * e.share) < 1e-9);
    }
  }
  GIVEN("the pads joined only by copper far from the part (a bridge between nets A and B at y 1.3-1.6 mm)") {
    const auto m = board::voxelize(
        bigPadsWith(false, kBigPad2, "," + copperJson("A", "", {0.0028, 0.0013, 0.0052, 0.0016})),
        board::Selection{}, plan, 1e9);
    const auto& p = planOf(m, "R1");
    THEN("the plan is left as it was laid and there is no part-strips note (a loop is not a short)") {
      INFO(noteFor(m, "CHECK part strips: R1: "));
      REQUIRE(noteFor(m, "CHECK part strips: R1: ").empty());
      REQUIRE(p.edges.size() == p.series * p.parallel);
      for (const auto& e : p.edges)
        REQUIRE(std::abs(e.edge.resistance - 100.0 * static_cast<double>(p.parallel) * e.share) < 1e-9);
    }
  }
  GIVEN("an island of another net in the middle of the gap (x 3.5-4.5 mm, wider than the pads)") {
    const auto m = board::voxelize(
        bigPadsWith(false, kBigPad2, "," + copperJson("C", "", {0.0035, 0.0058, 0.0045, 0.0082})),
        board::Selection{}, plan, 1e9);
    const auto& p = planOf(m, "R1");
    THEN(
        "the island's cells are left out, the part presents 100 ohm, and a WARNING says it touches copper of "
        "neither pad") {
      REQUIRE(shortedEdges(m, p) == 0);
      REQUIRE(std::abs(planOhms(p) - 100.0) < 1e-9);
      const std::string note = noteFor(m, "CHECK part strips: R1: ");
      INFO(note);
      REQUIRE(note.rfind("WARNING: CHECK part strips: R1: ", 0) == 0);
      REQUIRE(note.find("neither pad") != std::string::npos);
    }
  }
}

SCENARIO("Slab copper under a part's gap is found through the slab, even when it is no wider than the part") {
  // Net B copper exactly as wide as the pads (y 6.2-7.8 mm): on the part's own plane no row beside the strips
  // is copper, so the plane alone does not join the ends of a cell; the slab's other face and its z edges do.
  board::GridPlan plan{
      .lateralCell = 0.1e-3, .maxDielectricCell = 0.4e-3, .airMargin = 2e-3, .airCell = 1e-3};
  plan.copperSlab = true;
  GIVEN("35 um slab copper, net B x 3.6-5.1 mm and y 6.2-7.8 mm under the 100 ohm part's gap") {
    auto snap = bigPadsWith(false, kBigPad2, "," + copperJson("B", "", {0.0036, 0.0062, 0.0051, 0.0078}));
    snap.stackup.front().thickness = 35e-6;
    const auto m = board::voxelize(snap, board::Selection{}, plan, 1e9);
    const auto& p = planOf(m, "R1");
    THEN("no edge of the plan has its two nodes in one conductor and the part presents 100 ohm, to 1e-9") {
      INFO(noteFor(m, "CHECK part strips: R1: "));
      REQUIRE(shortedEdges(m, p) == 0);
      REQUIRE(std::abs(planOhms(p) - 100.0) < 1e-9);
    }
  }
}

SCENARIO("A driven port over copper that reaches into its gap spreads its source and impedance over the open "
         "length") {
  const board::GridPlan plan{
      .lateralCell = 0.1e-3, .maxDielectricCell = 0.4e-3, .airMargin = 2e-3, .airCell = 1e-3};
  // net B copper from pad 2 into the gap: x 4.0-5.1 mm, wider than the pads (y 6.3-7.7 mm)
  const std::string pour = "," + copperJson("B", "", {0.004, 0.0063, 0.0051, 0.0077});
  GIVEN("the plugin's 50 ohm port across the small pads, net B copper over 1.1 of its 2.2 mm") {
    const auto m =
        board::voxelize(portOnPadsWith(smallPad1(false), kSmallPad2, pour), board::Selection{}, plan, 1e9);
    const auto& p = planOf(m, "P1");
    THEN("no edge has its two nodes in one conductor, the plan presents 50 ohm, and every strip carries the "
         "whole source") {
      REQUIRE(shortedEdges(m, p) == 0);
      REQUIRE(std::abs(planOhms(p) - 50.0) < 1e-9);
      for (double s : stripShares(p))
        REQUIRE(std::abs(s - 1.0) < 1e-12);
    }
    THEN("its plan is that of the same copper with pad 2 drawn out to where the pour starts") {
      const auto c = board::voxelize(portOnPadsWith(smallPad1(false), {0.004, 0.0066, 0.0055, 0.0074}, pour),
                                     board::Selection{}, plan, 1e9);
      const std::string diff = planDiff(m, c, "P1");
      INFO(diff);
      REQUIRE(diff.empty());
    }
    THEN("a note (not a warning) says how much of the gap lay over copper") {
      const std::string note = noteFor(m, "CHECK port strips: P1: ");
      INFO(note);
      REQUIRE(note.rfind("CHECK port strips: P1: ", 0) == 0);
      REQUIRE(note.find("1.1 of the gap's 2.2 mm") != std::string::npos);
    }
  }
  GIVEN("a single-strip port (no width) across the same gap and copper") {
    const auto m = board::voxelize(
        portOnPadsWith(
            smallPad1(false), kSmallPad2, pour,
            R"({"name":"P1","layer":"F.Cu","a":[0.0029,0.007],"b":[0.0051,0.007],"impedance":50})"),
        board::Selection{}, plan, 1e9);
    const auto& p = planOf(m, "P1");
    THEN("its shorted cells are left out too, it presents 50 ohm with the whole source, and the strip check "
         "of "
         "wide ports does not run on it") {
      REQUIRE(p.parallel == 1);
      REQUIRE(shortedEdges(m, p) == 0);
      REQUIRE(std::abs(planOhms(p) - 50.0) < 1e-9);
      REQUIRE(std::abs(stripShares(p).at(0) - 1.0) < 1e-12);
      REQUIRE(m.portStrips.count("P1") == 0);
    }
  }
}
