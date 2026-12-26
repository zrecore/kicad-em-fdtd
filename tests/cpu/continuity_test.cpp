// BDD scenarios for the board's own connectivity (board/continuity.hpp): which copper is joined, from shapes
// and vias alone.
#include <algorithm>
#include <catch2/catch_test_macros.hpp>
#include <cmath>
#include <set>
#include <string>
#include <tuple>

#include "board/continuity.hpp"
#include "board/parts.hpp"
#include "board/snapshot.hpp"

namespace {
constexpr double mm = 1e-3;

// A four-layer board without copper: F.Cu, In1.Cu, In2.Cu, B.Cu.
board::Snapshot fourLayers() {
  return board::parseSnapshot(R"({"format":"kicad-em-fdtd.snapshot","version":1,"board":{"name":"b"},
    "outline":[[0,0],[0.04,0],[0.04,0.04],[0,0.04]],
    "stackup":[{"name":"F.Cu","kind":"copper"},{"name":"d1","kind":"dielectric","thickness":0.0002,"epsilon_r":4.4,"loss_tangent":0.0},
               {"name":"In1.Cu","kind":"copper"},{"name":"d2","kind":"dielectric","thickness":0.001,"epsilon_r":4.4,"loss_tangent":0.0},
               {"name":"In2.Cu","kind":"copper"},{"name":"d3","kind":"dielectric","thickness":0.0002,"epsilon_r":4.4,"loss_tangent":0.0},
               {"name":"B.Cu","kind":"copper"}],
    "copper":[],"vias":[],"components":[],"ports":[]})");
}

// A rectangle's ring, corners in mm.
board::Ring rect(double x0, double y0, double x1, double y1) {
  return {{x0 * mm, y0 * mm}, {x1 * mm, y0 * mm}, {x1 * mm, y1 * mm}, {x0 * mm, y1 * mm}};
}

// Adds a rectangle of copper (mm) and returns its index.
std::size_t add(board::Snapshot& s, const std::string& layer, double x0, double y0, double x1, double y1,
                const std::string& owner = "") {
  board::CopperShape c;
  c.layer = layer;
  c.owner = owner;
  c.outer = rect(x0, y0, x1, y1);
  s.copper.push_back(c);
  return s.copper.size() - 1;
}

// Adds a via (mm); from and to empty: through all layers.
void via(board::Snapshot& s, double x, double y, double d, const std::string& from = "",
         const std::string& to = "") {
  board::Via v{};
  v.x = x * mm, v.y = y * mm, v.diameter = d * mm, v.drill = d * mm / 2;
  v.from = from, v.to = to;
  s.vias.push_back(v);
}
} // namespace

SCENARIO("Shapes of one layer are one piece when they overlap or touch, and two when a gap parts them") {
  GIVEN("a crossing pair with no corner of either inside the other, an abutting pair, a pair 1 um apart and "
        "one on another layer") {
    auto s = fourLayers();
    const auto a = add(s, "F.Cu", 0, 5, 10, 6), b = add(s, "F.Cu", 4, 0, 5, 10);    // a plus sign
    const auto c = add(s, "F.Cu", 10, 5, 12, 6);                                    // shares a's right edge
    const auto d = add(s, "F.Cu", 12.001, 5, 14, 6);                                // 1 um from c
    const auto e = add(s, "B.Cu", 0, 0, 14, 10);                                    // under all of them
    const auto f = add(s, "F.Cu", 20, 0, 30, 10), g = add(s, "F.Cu", 22, 2, 23, 3); // g wholly inside f
    const auto p = board::boardPieces(s, board::Selection{});
    THEN("the crossing, the abutting and the enclosed shapes are joined, the gap and the other layer are "
         "not") {
      REQUIRE(p.ofShape[a] == p.ofShape[b]);
      REQUIRE(p.ofShape[a] == p.ofShape[c]);
      REQUIRE(p.ofShape[f] == p.ofShape[g]);
      REQUIRE(p.ofShape[d] != p.ofShape[c]);
      REQUIRE(p.ofShape[e] != p.ofShape[a]);
      REQUIRE(p.count == 4);
    }
  }
}

SCENARIO("Shapes that meet along part of an edge are joined, whichever of the two is the wider") {
  GIVEN("a 1 mm wide bar and, on each of its ends, a bar that ends on it: one narrower, one wider") {
    for (const bool first : {true, false}) {
      auto s = fourLayers();
      const auto extra = first ? add(s, "F.Cu", 0, 0, 1, 1) : 0; // shifts the order of the pairs
      const auto bar = add(s, "F.Cu", 10, 5, 12, 6);
      const auto narrow = add(s, "F.Cu", 12, 5.3, 14, 5.7), wide = add(s, "F.Cu", 8, 4, 10, 7);
      const auto left = add(s, "F.Cu", 18, 5.3, 20, 5.7),
                 right = add(s, "F.Cu", 20, 5, 22, 6); // the narrow one first
      // the rings start at a corner that does not touch, so that only the borders can tell that they do
      for (const auto n : {narrow, wide})
        std::rotate(s.copper[n].outer.begin(), s.copper[n].outer.begin() + (n == narrow ? 1 : 3),
                    s.copper[n].outer.end());
      const auto p = board::boardPieces(s, board::Selection{});
      THEN(std::string("both are joined to it, with ") +
           (first ? "another shape first" : "no shape before them")) {
        REQUIRE(p.ofShape[bar] == p.ofShape[narrow]);
        REQUIRE(p.ofShape[bar] == p.ofShape[wide]);
        REQUIRE(p.ofShape[left] == p.ofShape[right]);
        REQUIRE((!first || p.ofShape[extra] != p.ofShape[bar]));
      }
    }
  }
}

SCENARIO("Copper in the hole of a pour is not joined to the pour") {
  GIVEN("a pour with a 4 mm hole, a pad inside the hole, and a pad that bridges the hole's edge") {
    auto s = fourLayers();
    const auto pour = add(s, "F.Cu", 0, 0, 20, 20);
    s.copper[pour].holes.push_back(rect(8, 8, 12, 12));
    const auto pad = add(s, "F.Cu", 9, 9, 11, 11);
    WHEN("the pad keeps its clearance") {
      const auto p = board::boardPieces(s, board::Selection{});
      THEN("they are two pieces") {
        REQUIRE(p.ofShape[pour] != p.ofShape[pad]);
        REQUIRE(p.count == 2);
      }
    }
    WHEN("a spoke crosses the clearance") {
      add(s, "F.Cu", 10.5, 9.9, 12.5, 10.1);
      const auto p = board::boardPieces(s, board::Selection{});
      THEN("they are one piece") {
        REQUIRE(p.ofShape[pour] == p.ofShape[pad]);
        REQUIRE(p.count == 1);
      }
    }
  }
}

SCENARIO("A via joins the copper it lands in, on the layers it spans, whatever the size of the copper") {
  GIVEN("a 1 mm2 pad and a 10 mm2 plate on F.Cu, planes on In1.Cu and B.Cu") {
    auto s = fourLayers();
    const auto small = add(s, "F.Cu", 1, 1, 2, 2), plate = add(s, "F.Cu", 5, 5, 10, 7);
    const auto in1 = add(s, "In1.Cu", 0, 0, 30, 30), back = add(s, "B.Cu", 0, 0, 30, 30);
    WHEN("there are no vias") {
      THEN("nothing is joined") {
        REQUIRE(board::boardPieces(s, board::Selection{}).count == 4);
      }
    }
    WHEN("a blind via from F.Cu to In1.Cu stands in the small pad") {
      via(s, 1.5, 1.5, 0.3, "F.Cu", "In1.Cu");
      const auto p = board::boardPieces(s, board::Selection{});
      THEN("it joins those two and not the back") {
        REQUIRE(p.ofShape[small] == p.ofShape[in1]);
        REQUIRE(p.ofVia[0] == p.ofShape[small]);
        REQUIRE(p.ofShape[back] != p.ofShape[in1]);
        REQUIRE(p.ofShape[plate] != p.ofShape[in1]);
      }
    }
    WHEN("a through via stands in the plate, and In1.Cu has a clearance hole around it") {
      s.copper[in1].holes.push_back(rect(7, 5.5, 8, 6.5));
      via(s, 7.5, 6, 0.3);
      const auto p = board::boardPieces(s, board::Selection{});
      THEN("it joins the plate and the back, and passes through In1.Cu") {
        REQUIRE(p.ofShape[plate] == p.ofShape[back]);
        REQUIRE(p.ofShape[plate] != p.ofShape[in1]);
      }
    }
    WHEN("a via's pad only reaches the plate's edge") {
      via(s, 10.1, 6, 0.3); // its center is 0.1 mm outside, its pad 0.05 mm inside
      const auto p = board::boardPieces(s, board::Selection{});
      THEN("it is joined") {
        REQUIRE(p.ofShape[plate] == p.ofShape[back]);
      }
    }
    WHEN("a via stands clear of the plate") {
      via(s, 10.2, 6, 0.3);
      const auto p = board::boardPieces(s, board::Selection{});
      THEN("it is not") {
        REQUIRE(p.ofShape[plate] != p.ofShape[back]);
      }
    }
  }
}

SCENARIO("Copper the selection leaves out joins nothing") {
  GIVEN("two traces joined only by the pad of a part that is left out") {
    auto s = fourLayers();
    const auto a = add(s, "F.Cu", 0, 0, 5, 1), b = add(s, "F.Cu", 6, 0, 11, 1),
               pad = add(s, "F.Cu", 4.5, 0, 6.5, 1, "R1");
    board::Selection sel;
    WHEN("the part is in the model") {
      const auto p = board::boardPieces(s, sel);
      THEN("they are one piece") {
        REQUIRE(p.ofShape[a] == p.ofShape[b]);
      }
    }
    WHEN("the part is left out") {
      sel.all = false;
      const auto p = board::boardPieces(s, sel);
      THEN("they are two pieces and the pad has none") {
        REQUIRE(p.ofShape[a] != p.ofShape[b]);
        REQUIRE(p.ofShape[pad] == -1);
        REQUIRE(p.count == 2);
      }
    }
  }
}

namespace {
// A two-layer board with a ground plane on B.Cu, uniform 0.5 mm cells and the checks on (pieces from 2 mm,
// floating copper from 6 mm within 60 mm of a port).
board::GridPlan checkedPlan(double cell = 0.5) {
  board::GridPlan plan{
      .lateralCell = cell * mm, .maxDielectricCell = 0.4 * mm, .airMargin = 3 * mm, .airCell = 1 * mm};
  plan.checks = {.minExtent = 2 * mm, .floatExtent = 6 * mm, .floatReach = 60 * mm};
  return plan;
}

// The notes of the checks alone, whatever their severity: a filter that missed the warnings would let every
// "nothing is said" below pass on a board that is warned about.
std::vector<std::string> checks(const board::Snapshot& s, const board::GridPlan& plan) {
  std::vector<std::string> out;
  for (const auto& n : board::voxelize(s, board::Selection{}, plan, 2.45e9).notes)
    if (n.rfind("CHECK ", 0) == 0 || n.rfind("WARNING: CHECK ", 0) == 0)
      out.push_back(n);
  return out;
}

// How many of the notes begin with `kind` ("CHECK break" ...).
int count(const std::vector<std::string>& notes, const std::string& kind) {
  return static_cast<int>(
      std::count_if(notes.begin(), notes.end(), [&](const std::string& n) { return n.rfind(kind, 0) == 0; }));
}

// A feed strip on F.Cu over a ground plane on In1.Cu, with a vertical port at the strip's start; named nets.
board::Snapshot fedStrip() {
  auto s = fourLayers();
  s.copper[add(s, "F.Cu", 5, 20, 20, 22)].net = "ANT";
  s.copper[add(s, "In1.Cu", 0, 0, 40, 40)].net = "GND";
  board::PortDef p;
  p.name = "P1", p.layer = "F.Cu", p.layerB = "In1.Cu";
  p.a = {6 * mm, 21 * mm}, p.b = {6 * mm, 21 * mm};
  s.ports.push_back(p);
  return s;
}
} // namespace

SCENARIO("A healthy board gets no line from the checks, and the checks change nothing in the model") {
  GIVEN("a feed strip over ground, one piece") {
    const auto s = fedStrip();
    auto off = checkedPlan();
    off.checks = {};
    THEN("no check has anything to say") {
      REQUIRE(checks(s, checkedPlan()).empty());
    }
    THEN("the edges are the same with and without them") {
      const auto a = board::voxelize(s, board::Selection{}, checkedPlan(), 2.45e9),
                 b = board::voxelize(s, board::Selection{}, off, 2.45e9);
      REQUIRE(a.pecEdges.size() == b.pecEdges.size());
      REQUIRE(std::equal(a.pecEdges.begin(), a.pecEdges.end(), b.pecEdges.begin(),
                         [](const auto& x, const auto& y) { return x.axis == y.axis && x.node == y.node; }));
    }
  }
}

SCENARIO("A neck the grid loses is a mesh break: one conductor on the board, two in the model") {
  GIVEN("two strips joined by a neck 0.1 mm wide and 1.2 mm long between the grid's lines") {
    auto s = fedStrip();
    s.copper[add(s, "F.Cu", 20, 20.83, 21.2, 20.93)].net = "ANT";
    s.copper[add(s, "F.Cu", 21.2, 20, 35, 22)].net = "ANT";
    WHEN("the cells are 0.5 mm") {
      const auto n = checks(s, checkedPlan(0.5));
      THEN("one break is named, at the neck") {
        REQUIRE(n.size() == 1);
        REQUIRE(count(n, "CHECK break") == 1);
        REQUIRE(n[0].find("F.Cu") != std::string::npos);
        REQUIRE((n[0].find("(20.") != std::string::npos ||
                 n[0].find("(21.") != std::string::npos)); // the neck: x 20 to 21.2
      }
    }
    WHEN("the cells are 0.04 mm") {
      auto plan = checkedPlan(0.5);
      plan.refine.push_back({19.5 * mm, 20.5 * mm, 21.7 * mm, 21.3 * mm, 0.04 * mm});
      THEN("the neck is there and nothing is said") {
        REQUIRE(checks(s, plan).empty());
      }
    }
  }
}

SCENARIO("A gap the grid closes is a mesh bridge: two conductors on the board, one in the model") {
  GIVEN("a second strip of another net beside the feed strip, on a uniform 0.5 mm grid") {
    auto s = fedStrip();
    const auto second = add(s, "F.Cu", 5, 22.1, 20, 24);
    s.copper[second].net = "B";
    WHEN("the gap, 22.0 to 22.1 mm, holds no cell center") {
      const auto n = checks(s, checkedPlan(0.5));
      THEN("the bridge is named once, with both nets and the distance that parts them on the board") {
        REQUIRE(count(n, "CHECK bridge") == 1);
        REQUIRE(n[0].find("'ANT'") != std::string::npos);
        REQUIRE(n[0].find("'B'") != std::string::npos);
        REQUIRE(n[0].find("0.10 mm") != std::string::npos);
        REQUIRE(n[0].find("near (6.00, 22.00)") !=
                std::string::npos); // of the 15 mm bridged, the place nearest the port
      }
    }
    WHEN("the gap, 22.1 to 22.4 mm, holds the cell center at 22.25") {
      s.copper[0].outer = rect(5, 20, 20, 22.1);
      s.copper[second].outer = rect(5, 22.4, 20, 24);
      THEN("the strips keep their own nodes: the second is only floating copper, which it is") {
        const auto n = checks(s, checkedPlan(0.5));
        REQUIRE(n.size() == 1);
        REQUIRE(count(n, "CHECK floating") == 1);
      }
    }
    WHEN("the cells in the gap are 0.04 mm") {
      auto plan = checkedPlan(0.5);
      plan.refine.push_back({4 * mm, 21.8 * mm, 21 * mm, 22.3 * mm, 0.04 * mm});
      plan.snapToGeometry = true;
      THEN("there is no bridge") {
        const auto n = checks(s, plan);
        REQUIRE(n.size() == 1);
        REQUIRE(count(n, "CHECK floating") == 1);
      }
    }
  }
}

SCENARIO("A port's own gap is neither a break nor a bridge") {
  GIVEN("a strip cut by a 0.1 mm gap that holds the port, narrower than a cell") {
    auto s = fedStrip();
    s.ports[0].layerB.clear();
    s.copper[0].outer = rect(5, 20, 12.0, 22);
    s.copper[add(s, "F.Cu", 12.1, 20, 35, 22)].net = "OTHER";
    s.ports[0].a = {12.0 * mm, 21 * mm}, s.ports[0].b = {12.1 * mm, 21 * mm};
    s.ports[0].width = 2.2 * mm; // all the strips of nodes across the copper
    THEN("the port's edges were opened on purpose, so nothing is called a bridge") {
      REQUIRE(count(checks(s, checkedPlan(0.5)), "CHECK bridge") == 0);
      REQUIRE(count(checks(s, checkedPlan(0.5)), "CHECK break") == 0);
    }
  }
}

SCENARIO(
    "Copper of the port's net that the port does not reach is a layout break, without any grid involved") {
  GIVEN("a feed strip cut by a 0.5 mm gap") {
    auto s = fedStrip();
    s.copper[0].outer = rect(5, 20, 14, 22);
    s.copper[add(s, "F.Cu", 14.5, 20, 35, 22)].net = "ANT";
    const auto n = checks(s, checkedPlan(0.5));
    THEN("the cut is named once, with the net and the place") {
      REQUIRE(count(n, "WARNING: CHECK layout break") == 1);
      REQUIRE(n[0].find("ANT") != std::string::npos);
      REQUIRE(n[0].find("(14.") != std::string::npos);
    }
    THEN("it is not also reported as floating copper") {
      REQUIRE(count(n, "CHECK floating") == 0);
    }
  }
  GIVEN("the same cut on a board without net names") {
    auto s = fedStrip();
    s.copper[0].outer = rect(5, 20, 14, 22);
    s.copper[add(s, "F.Cu", 14.5, 20, 35, 22)].net = "";
    for (auto& c : s.copper)
      c.net.clear();
    const auto n = checks(s, checkedPlan(0.5));
    THEN("the check says that it could not run, and the far piece is reported as floating copper") {
      REQUIRE(count(n, "CHECK not done: layout break") == 1);
      REQUIRE(count(n, "CHECK floating") == 1);
    }
  }
}

SCENARIO("Large copper joined to nothing near the port is named; small or far copper is not") {
  GIVEN("a 10 x 10 mm plate on F.Cu near the port") {
    auto s = fedStrip();
    s.copper[add(s, "F.Cu", 10, 25, 20, 35)].net = "X";
    THEN("it is named with its size, until 1 via ties it to ground") {
      const auto n = checks(s, checkedPlan(0.5));
      REQUIRE(count(n, "CHECK floating") == 1);
      REQUIRE(n[0].find("10.0 x 10.0 mm") != std::string::npos);
      s.vias.push_back({15 * mm, 30 * mm, 0.6 * mm, 0.3 * mm, "GND", "", "", ""});
      REQUIRE(checks(s, checkedPlan(0.5)).empty());
    }
    THEN("a plate shorter than the limit is not named, nor one beyond the reach") {
      auto plan = checkedPlan(0.5);
      plan.checks.floatExtent = 11 * mm;
      REQUIRE(count(checks(s, plan), "CHECK floating") == 0);
      plan = checkedPlan(0.5);
      plan.checks.floatReach = 3 * mm;
      REQUIRE(count(checks(s, plan), "CHECK floating") == 0);
    }
  }
}

SCENARIO("A long list is cut short and says how much was cut") {
  GIVEN("eight floating plates near the port") {
    auto s = fedStrip();
    for (int k = 0; k < 8; ++k)
      s.copper[add(s, "B.Cu", 1 + 4.5 * k, 2, 4 + 4.5 * k, 10)].net = "N" + std::to_string(k);
    const auto n = checks(s, checkedPlan(0.5));
    THEN("three are named, the largest first, and the last of them counts the rest") {
      REQUIRE(count(n, "CHECK floating") ==
              3); // the count of the rest is part of the last line, not a line of its own
      REQUIRE(n[0].find("more)") == std::string::npos);
      REQUIRE(n[2].find("(and 5 more)") != std::string::npos);
    }
    THEN("with the limit at 0 (check_lines_per_kind) all eight are named and nothing is counted as more") {
      auto plan = checkedPlan(0.5);
      plan.checks.shown = 0;
      const auto all = checks(s, plan);
      REQUIRE(count(all, "CHECK floating") == 8);
      REQUIRE(std::none_of(all.begin(), all.end(),
                           [](const std::string& l) { return l.find("more)") != std::string::npos; }));
    }
    THEN("with the limit at 5, five are named and the fifth counts three more") {
      auto plan = checkedPlan(0.5);
      plan.checks.shown = 5;
      const auto five = checks(s, plan);
      REQUIRE(count(five, "CHECK floating") == 5);
      REQUIRE(five[4].find("(and 3 more)") != std::string::npos);
    }
  }
}

SCENARIO("A piece the grid cuts off is a break only if it is long enough to matter") {
  GIVEN("a neck lost by the grid with a 1.5 mm stub of copper behind it, and breaks from 2 mm up") {
    auto s = fedStrip();
    s.copper[add(s, "F.Cu", 20, 20.83, 21.2, 20.93)].net = "ANT";
    s.copper[add(s, "F.Cu", 21.2, 20.3, 22.7, 21.5)].net = "ANT"; // 1.5 x 1.2 mm
    THEN("nothing is said") {
      REQUIRE(count(checks(s, checkedPlan(0.5)), "CHECK break") == 0);
    }
    THEN("it is said when the limit is 1 mm") {
      auto plan = checkedPlan(0.5);
      plan.checks.minExtent = 1 * mm;
      REQUIRE(count(checks(s, plan), "CHECK break") == 1);
    }
  }
}

SCENARIO("The largest piece comes first in a list that is cut short") {
  GIVEN("a small, a large and a medium plate, in that order in the file") {
    auto s = fedStrip();
    s.copper[add(s, "B.Cu", 1, 2, 4, 9)].net = "SMALL";
    s.copper[add(s, "B.Cu", 6, 2, 16, 12)].net = "LARGE";
    s.copper[add(s, "B.Cu", 18, 2, 24, 10)].net = "MEDIUM";
    const auto n = checks(s, checkedPlan(0.5));
    THEN("the order is by area") {
      REQUIRE(n.size() == 3);
      REQUIRE(n[0].find("LARGE") != std::string::npos);
      REQUIRE(n[1].find("MEDIUM") != std::string::npos);
      REQUIRE(n[2].find("SMALL") != std::string::npos);
    }
  }
}

SCENARIO("A via's column and the inside of solid copper are part of the conductor") {
  GIVEN("two strips on two layers joined by one via, clear of the ground between them") {
    auto s = fedStrip();
    s.copper[1].holes.push_back(rect(17, 19, 20, 23));
    s.copper[add(s, "B.Cu", 18, 20, 36, 22)].net = "ANT";
    s.vias.push_back({19 * mm, 21 * mm, 0.6 * mm, 0.3 * mm, "ANT", "", "", ""});
    THEN("there is nothing to say: the via joins them in both worlds") {
      REQUIRE(checks(s, checkedPlan(0.5)).empty());
    }
    WHEN("the copper is solid, 35 um thick") {
      for (auto& l : s.stackup)
        if (l.copper)
          l.thickness = 35e-6;
      auto plan = checkedPlan(0.5);
      plan.copperSlab = true;
      THEN("there is still nothing to say") {
        REQUIRE(checks(s, plan).empty());
      }
    }
  }
}

SCENARIO("What is said about a fault is right: which pieces count, their order and the distances") {
  GIVEN("a 1 mm pad bridged to the feed strip by the grid, and bridges from 2 mm up") {
    auto s = fedStrip();
    s.copper[add(s, "F.Cu", 10, 22.1, 11, 23.1)].net = "B";
    THEN("the pad is too small to be named") {
      REQUIRE(count(checks(s, checkedPlan(0.5)), "CHECK bridge") == 0);
    }
    THEN("it is named when the limit is 0.5 mm") {
      auto plan = checkedPlan(0.5);
      plan.checks.minExtent = 0.5 * mm;
      REQUIRE(count(checks(s, plan), "CHECK bridge") == 1);
    }
  }
  GIVEN("two cut-off pieces of the port's net, the shorter one first in the file and 0.5 mm and 1 mm away") {
    auto s = fedStrip();
    s.copper[0].outer = rect(5, 20, 14, 22);
    s.copper[add(s, "F.Cu", 14.5, 20, 20, 22)].net = "ANT";
    s.copper[add(s, "F.Cu", 5, 23, 14, 25)].net = "ANT";
    const auto n = checks(s, checkedPlan(0.5));
    THEN("the longer comes first, and each says how far away it is") {
      REQUIRE(n.size() == 2);
      REQUIRE(n[0].find("9.0 x 2.0 mm") != std::string::npos);
      REQUIRE(n[0].find("(1.00 mm away)") != std::string::npos);
      REQUIRE(n[1].find("5.5 x 2.0 mm") != std::string::npos);
      REQUIRE(n[1].find("(0.50 mm away)") != std::string::npos);
    }
  }
  GIVEN("a neck lost by the grid, from x = 20 to 21.2 mm, on 0.5 mm cells") {
    auto s = fedStrip();
    s.copper[add(s, "F.Cu", 20, 20.83, 21.2, 20.93)].net = "ANT";
    s.copper[add(s, "F.Cu", 21.2, 20, 35, 22)].net = "ANT";
    const auto n = checks(s, checkedPlan(0.5));
    THEN("it says how much of the conductor the grid has lost: 1.0 to 1.5 mm, between the nodes on each "
         "side") {
      REQUIRE(n.size() == 1);
      const auto at = n[0].find("loses ");
      REQUIRE(at != std::string::npos);
      const double lost = std::stod(n[0].substr(at + 6));
      REQUIRE(lost >= 1.0);
      REQUIRE(lost <= 1.5);
    }
  }
}

SCENARIO("A fault near the port comes before a longer one far from it") {
  GIVEN(
      "a 6 mm strip bridged to the feed strip 2 mm from the port, and two 12 mm strips bridged 16 mm away") {
    auto s = fedStrip();
    s.copper[add(s, "F.Cu", 4, 22.1, 10, 23)].net = "NEAR";
    s.copper[add(s, "B.Cu", 5, 1, 17, 3)].net = "FAR1";
    s.copper[add(s, "B.Cu", 5, 3.1, 17, 5)].net = "FAR2";
    const auto n = checks(s, checkedPlan(0.5));
    THEN("the near one is first") {
      REQUIRE(count(n, "CHECK bridge") == 2);
      REQUIRE(n[0].find("NEAR") != std::string::npos);
      REQUIRE(n[1].find("FAR1") != std::string::npos);
    }
  }
  GIVEN("a 6 mm plate close to the port and a 20 mm plate at the far end of the reach") {
    auto s = fedStrip();
    s.copper[add(s, "B.Cu", 4, 18, 10, 24)].net = "NEAR"; // under the port
    s.copper[add(s, "B.Cu", 20, 1, 39, 3)].net = "FAR";   // 38 mm2 against 36, 22 mm away
    const auto n = checks(s, checkedPlan(0.5));
    THEN("the near one is first") {
      REQUIRE(count(n, "CHECK floating") == 2);
      REQUIRE(n[0].find("NEAR") != std::string::npos);
    }
  }
}

SCENARIO("A piece joined to the ground only through other copper is named as joined to it") {
  GIVEN("a plate near the port, a small strip 0.1 mm beside it and the pour 0.1 mm beside the strip, all on "
        "one layer") {
    auto s = fedStrip();
    s.copper[add(s, "B.Cu", 0, 0, 40, 10)].net = "GND";      // the largest piece of the group
    s.copper[add(s, "B.Cu", 8, 10.1, 24, 11)].net = "MID";   // bridged to the pour by the grid
    s.copper[add(s, "B.Cu", 8, 11.1, 24, 19)].net = "PLATE"; // bridged to the strip only
    auto plan = checkedPlan(0.5);
    plan.checks.floatExtent = 0; // the bridges alone
    std::vector<std::string>
        n; // the bridges; the pour is also reported as a layout break, the port's net being in pieces
    for (const auto& t : checks(s, plan))
      if (t.rfind("CHECK bridge", 0) == 0)
        n.push_back(t);
    THEN("each piece apart from the pour is named once, and the plate is first, as the nearer and larger of "
         "the two") {
      REQUIRE(n.size() == 2);
      REQUIRE(n[0].find("net 'PLATE'") != std::string::npos);
      REQUIRE(n[0].find("net 'GND'") != std::string::npos);
      REQUIRE(n[0].find("through other copper") != std::string::npos);
      REQUIRE(n[0].find("0.10 mm") != std::string::npos);
      REQUIRE(n[1].find("net 'MID'") != std::string::npos);
      REQUIRE(n[1].find("through other copper") == std::string::npos);
    }
  }
}

SCENARIO("A bridge does not carry on through a conductor the grid has broken") {
  GIVEN("a pour, a strip the grid breaks in two, and a plate; the pour touches one half and the plate the "
        "other") {
    auto s = fedStrip();
    s.copper[add(s, "B.Cu", 0, 0, 16, 10)].net = "POUR";
    s.copper[add(s, "B.Cu", 2, 10.1, 18, 12)].net = "MID";        // bridged to the pour
    s.copper[add(s, "B.Cu", 18, 10.83, 19.2, 10.93)].net = "MID"; // a neck the grid loses
    s.copper[add(s, "B.Cu", 19.2, 10.1, 36, 12)].net = "MID";
    s.copper[add(s, "B.Cu", 20, 12.1, 36, 20)].net = "PLATE"; // bridged to the far half only
    auto plan = checkedPlan(0.5);
    plan.checks.floatExtent = 0;
    std::vector<std::string> plate, mid;
    int breaks = 0;
    for (const auto& t : checks(s, plan)) {
      breaks += t.rfind("CHECK break", 0) == 0;
      if (t.rfind("CHECK bridge: net 'PLATE'", 0) == 0)
        plate.push_back(t);
      if (t.rfind("CHECK bridge: net 'MID'", 0) == 0)
        mid.push_back(t);
    }
    THEN("the strip is broken, each half is named with what it is joined to, and the plate with neither") {
      REQUIRE(breaks == 1);
      REQUIRE(mid.size() == 2);
      REQUIRE(plate.empty()); // the largest piece of its conductor: the strip's half is joined to it, not it
                              // to the pour
      REQUIRE((mid[0].find("joined in the model to net 'POUR'") != std::string::npos) !=
              (mid[1].find("joined in the model to net 'POUR'") != std::string::npos));
      REQUIRE((mid[0].find("joined in the model to net 'PLATE'") != std::string::npos) !=
              (mid[1].find("joined in the model to net 'PLATE'") != std::string::npos));
    }
  }
}

SCENARIO("A bridge is named by the copper that is in it, not by another part of the same piece") {
  GIVEN("a plate the grid splits from a strip of its own piece, and a pour bridged to the strip alone") {
    auto s = fedStrip();
    s.copper[add(s, "B.Cu", 0, 0, 20, 12)].net = "POUR";
    s.copper[add(s, "B.Cu", 2, 12.1, 18, 13)].net = "STRIP";        // bridged to the pour
    s.copper[add(s, "B.Cu", 18, 12.63, 19.2, 12.73)].net = "STRIP"; // a neck the grid loses
    s.copper[add(s, "B.Cu", 19.2, 12.3, 36, 30)].net =
        "STRIP"; // the piece's largest shape, in a conductor of its own
    auto plan = checkedPlan(0.5);
    plan.checks.floatExtent = 0;
    std::vector<std::string> n;
    for (const auto& t : checks(s, plan))
      if (t.rfind("CHECK bridge", 0) == 0)
        n.push_back(t);
    THEN("the one bridge is named by the strip, whose place it is") {
      REQUIRE(n.size() == 1);
      REQUIRE(n[0].find("net 'STRIP' on B.Cu is joined in the model to net 'POUR'") != std::string::npos);
    }
  }
}

SCENARIO("Copper without a net is named by its largest shape in the conductor") {
  GIVEN("a piece of a small and a large shape, the small one first in the file, bridged to a larger pour; no "
        "net names") {
    auto s = fedStrip();
    const auto pour = add(s, "B.Cu", 0, 0, 30, 12);
    add(s, "B.Cu", 3, 12.1, 5, 13);
    const auto large = add(s, "B.Cu", 5, 12.1, 20, 16);
    for (auto& c : s.copper)
      c.net.clear();
    auto plan = checkedPlan(0.5);
    plan.checks.floatExtent = 0;
    const auto n = checks(s, plan);
    THEN("the bridge names the large shape and the pour") {
      const std::string want = "shape " + std::to_string(large) +
                               " on B.Cu is joined in the model to shape " + std::to_string(pour);
      REQUIRE(count(n, "CHECK bridge") == 1);
      REQUIRE(std::any_of(n.begin(), n.end(),
                          [&](const std::string& t) { return t.find(want) != std::string::npos; }));
    }
  }
}

SCENARIO("A break is found even when every node of the cut-off part is shared with other copper") {
  for (const bool pourFirst : {false, true}) {
    GIVEN(std::string("a thin trace on one grid line, a neck the grid loses, a strip, and a pour bridged to "
                      "the whole trace; the pour is ") +
          (pourFirst ? "before" : "after") + " the trace in the file") {
      auto s = fedStrip();
      if (pourFirst)
        s.copper[add(s, "B.Cu", 5, 22.7, 15, 24)].net = "POUR";
      s.copper[add(s, "B.Cu", 5, 22.4, 15, 22.6)].net = "T";        // one line of edges at y = 22.5
      s.copper[add(s, "B.Cu", 14.9, 22.55, 16.3, 22.65)].net = "T"; // between the lines: lost
      s.copper[add(s, "B.Cu", 16.2, 22.55, 30, 24)].net = "T";
      if (!pourFirst)
        s.copper[add(s, "B.Cu", 5, 22.7, 15, 24)].net =
            "POUR"; // takes the cell above the line: shares every node of the trace
      auto plan = checkedPlan(0.5);
      plan.checks.floatExtent = 0;
      const auto n = checks(s, plan);
      THEN("the trace's piece is said to be broken") {
        REQUIRE(count(n, "CHECK break") == 1);
        REQUIRE(n[0].find("net 'T'") != std::string::npos);
      }
    }
  }
}

namespace {
// Adds a two-terminal part with a pad on each of two nets (pads 1 x 1 mm, centers in mm) and returns its
// reference's index.
void part(board::Snapshot& s, const std::string& ref, const std::string& value, const std::string& netA,
          const std::string& netB, double x0, double y0, double x1, double y1) {
  board::Component c;
  c.ref = ref, c.value = value, c.layer = "F.Cu", c.x = x0 * mm, c.y = y0 * mm, c.mounting = "smd";
  c.pads.push_back({"1", netA, x0 * mm, y0 * mm});
  c.pads.push_back({"2", netB, x1 * mm, y1 * mm});
  s.components.push_back(c);
  for (const auto& [x, y, net] : {std::tuple{x0, y0, netA}, std::tuple{x1, y1, netB}}) {
    const std::size_t n = add(s, "F.Cu", x - 0.5, y - 0.5, x + 0.5, y + 0.5, ref);
    s.copper[n].net = net;
  }
}

// A feed strip, a 0 ohm link (R1) at its end and a 15 mm strip behind it, the antenna: net ANT behind a part.
// The feed ends at pad 1's inner edge (x 14.5 mm): until 2026-12-26 it ran on to 15 mm, half a millimetre
// into the part's gap, which the shorted-cell check now reports (CHECK part strips).
board::Snapshot behindPart(const std::string& value, const std::string& ref = "R1") {
  auto s = fedStrip();
  s.copper[0].outer = rect(5, 20, 14.5, 22);
  s.copper[0].net = "FEED";
  part(s, ref, value, "FEED", "ANT", 14, 21, 18, 21); // pads on the two strips, 4 mm apart
  s.copper[add(s, "F.Cu", 17.5, 20.3, 35, 21.7)].net = "ANT";
  return s;
}
} // namespace

SCENARIO("Copper behind a fitted two-terminal part is joined to the port") {
  GIVEN("an antenna strip behind a series part") {
    for (const std::string value : {"0R", "2.2nH", "1pF"}) {
      WHEN("the part is " + value) {
        THEN("the antenna is neither floating copper nor a layout break") {
          REQUIRE(checks(behindPart(value), checkedPlan(0.5)).empty());
        }
      }
    }
    WHEN("the part is not fitted") {
      auto s = behindPart("0R");
      s.components[0].dnp = true;
      THEN("the antenna is floating copper") {
        REQUIRE(count(checks(s, checkedPlan(0.5)), "CHECK floating") == 1);
      }
    }
    WHEN("the part is one the model cannot read (a switch)") {
      THEN("the antenna is not judged: the part may join it, or not") {
        const auto n = checks(behindPart("SW_SPST", "SW1"), checkedPlan(0.5));
        REQUIRE(count(n, "CHECK floating") == 0);
        REQUIRE(count(n, "CHECK not done: floating copper: 1 piece") == 1);
      }
    }
  }
}

SCENARIO("A cut in the antenna behind a series part is a layout break of that net") {
  GIVEN("the antenna strip in two pieces, only the first behind the part") {
    auto s = behindPart("0R");
    s.copper.pop_back(); // the whole strip
    s.copper[add(s, "F.Cu", 17.5, 20.3, 24, 21.7)].net = "ANT";
    s.copper[add(s, "F.Cu", 24.5, 20.3, 36, 21.7)].net = "ANT"; // cut away from the part, 0.5 mm
    const auto n = checks(s, checkedPlan(0.5));
    THEN("it is named with the net, and not also as floating") {
      REQUIRE(count(n, "WARNING: CHECK layout break") == 1);
      REQUIRE(n[0].find("net 'ANT'") != std::string::npos);
      REQUIRE(count(n, "CHECK floating") == 0);
    }
  }
}

SCENARIO("A supply plane on decoupling capacitors is not floating, and a bare one is") {
  GIVEN("a plane on B.Cu joined to ground by a capacitor on F.Cu through a via, and a plane on no part at "
        "all") {
    auto s = fedStrip();
    s.copper[add(s, "B.Cu", 2, 2, 16, 12)].net = "VDD";
    s.vias.push_back({9 * mm, 8 * mm, 0.6 * mm, 0.3 * mm, "VDD", "", "", ""});
    s.copper[1].holes.push_back(rect(8, 7, 10, 9)); // In1 clears the via
    part(s, "C1", "100nF", "VDD", "GND", 9, 8, 13, 8);
    s.vias.push_back({13 * mm, 8 * mm, 0.6 * mm, 0.3 * mm, "GND", "", "F.Cu",
                      "In1.Cu"}); // the capacitor's ground pad reaches the plane
    s.copper[add(s, "B.Cu", 20, 24, 38, 38)].net = "IO";
    auto plan = checkedPlan(0.5);
    const auto n = checks(s, plan);
    THEN("only the bare plane is named") {
      REQUIRE(count(n, "CHECK floating") == 1);
      REQUIRE(n[0].find("IO") != std::string::npos);
    }
  }
}

SCENARIO("A chain of parts is followed to its end, whatever the order they are listed in") {
  GIVEN(
      "a feed strip, R1 to a middle strip and R2 from it to the antenna, with R2 listed first in the file") {
    auto s = fedStrip();
    s.copper[0].outer = rect(5, 20, 11, 22);
    s.copper[0].net = "FEED";
    s.copper[add(s, "F.Cu", 13.5, 20.3, 21, 21.7)].net = "MID";
    s.copper[add(s, "F.Cu", 23.5, 20.3, 37, 21.7)].net = "ANT";
    part(s, "R2", "0R", "MID", "ANT", 20, 21, 24, 21);
    part(s, "R1", "0R", "FEED", "MID", 10, 21, 14, 21);
    THEN("nothing floats") {
      REQUIRE(checks(s, checkedPlan(0.5)).empty());
    }
    WHEN("the selection leaves R2 out") {
      board::Selection sel;
      sel.all = false;
      sel.owners = {"R1"};
      const auto n = board::voxelize(s, sel, checkedPlan(0.5), 2.45e9).notes;
      THEN("the antenna is floating copper") {
        REQUIRE(std::any_of(n.begin(), n.end(),
                            [](const std::string& t) { return t.rfind("CHECK floating", 0) == 0; }));
      }
    }
  }
}

SCENARIO("Copper that ends on a part the model does not follow is counted, not called floating") {
  GIVEN("a 12 mm plate with one pad of a chip on it, a 12 mm bare plate and a strip on a chip's pin, near "
        "the port") {
    auto s = fedStrip();
    s.copper[add(s, "B.Cu", 20, 2, 32, 12)].net = "BARE";
    s.copper[add(s, "B.Cu", 2, 2, 14, 12)].net = "IO";
    s.copper[add(s, "B.Cu", 6, 6, 7, 7, "U1")].net = "IO"; // a pad of the chip on the plate
    board::Component u;
    u.ref = "U1", u.value = "nRF52840", u.layer = "B.Cu", u.x = 6.5 * mm, u.y = 6.5 * mm;
    for (int k = 0; k < 4; ++k)
      u.pads.push_back({std::to_string(k), "IO", (6.5 + k) * mm, 6.5 * mm});
    s.components.push_back(u);
    const auto n = checks(s, checkedPlan(0.5));
    THEN("the bare plate is named, the chip's is not, and one line says how many were not judged") {
      REQUIRE(count(n, "CHECK floating") == 1);
      REQUIRE(n[0].find("BARE") != std::string::npos);
      REQUIRE(count(n, "CHECK not done: floating copper: 1 piece near the port ends on an IC") == 1);
    }
    WHEN("there are two such pieces") {
      s.copper[add(s, "B.Cu", 2, 26, 14, 36)].net = "IO2";
      s.copper[add(s, "B.Cu", 6, 30, 7, 31, "U1")].net = "IO2";
      THEN("the line counts them") {
        REQUIRE(count(checks(s, checkedPlan(0.5)),
                      "CHECK not done: floating copper: 2 pieces near the port end on an IC") == 1);
      }
    }
  }
}

SCENARIO("Copper that has no edge in the model is named: silence would mean that it is there") {
  GIVEN("a 15 mm trace 0.1 mm wide between two grid lines, a piece of its own") {
    auto s = fedStrip();
    s.copper[add(s, "B.Cu", 5, 10.1, 20, 10.2)].net = "THIN";
    auto plan = checkedPlan(0.5);
    plan.checks.floatExtent = 0;
    THEN("it is named as not in the model, with its size and place") {
      const auto n = checks(s, plan);
      REQUIRE(n.size() == 1);
      REQUIRE(n[0].find("CHECK break: copper of net 'THIN' on B.Cu") == 0);
      REQUIRE(n[0].find("is not in the model") != std::string::npos);
      REQUIRE(n[0].find("15.00 x 0.10 mm") != std::string::npos);
      REQUIRE(n[0].find("(12.50, 10.15)") != std::string::npos);
    }
    THEN("it is not named when a grid line runs through it, or when it is shorter than the limit") {
      auto fine = plan;
      fine.refine.push_back({4 * mm, 9.9 * mm, 21 * mm, 10.5 * mm, 0.04 * mm});
      REQUIRE(checks(s, fine).empty());
      s.copper.back().outer = rect(5, 10.1, 6.9, 10.2);
      REQUIRE(checks(s, plan).empty());
    }
  }
  GIVEN("a trace drawn as one shape with a 0.6 mm pad at each end, its 14 mm body between two grid lines") {
    auto s = fedStrip();
    board::CopperShape c;
    c.layer = "B.Cu", c.net = "DUMBBELL";
    for (const auto& [x, y] : {std::pair{5.0, 9.9},
                               {5.6, 9.9},
                               {5.6, 10.1},
                               {19.4, 10.1},
                               {19.4, 9.9},
                               {20.0, 9.9},
                               {20.0, 10.5},
                               {19.4, 10.5},
                               {19.4, 10.2},
                               {5.6, 10.2},
                               {5.6, 10.5},
                               {5.0, 10.5}})
      c.outer.push_back({x * mm, y * mm});
    s.copper.push_back(c);
    auto plan = checkedPlan(0.5);
    plan.checks.floatExtent = 0;
    const auto n = checks(s, plan);
    THEN("it is named, although what is left of it is two stubs shorter than the limit") {
      REQUIRE(n.size() == 1);
      REQUIRE(n[0].find("net 'DUMBBELL'") != std::string::npos);
      REQUIRE(n[0].find("only 0.") != std::string::npos); // of 15.00 mm, what is left in one part
    }
  }
  GIVEN("a strip on a 2.88 mm grid (lines at 5.63 ... 20.00, 22.88) whose end cells have their centers "
        "beyond its ends: it loses 2.6 mm, and pieces count from 1 mm") {
    auto s = fedStrip();
    const auto strip = add(s, "B.Cu", 4.3, 4.6, 21.3, 10.4);
    s.copper[strip].net = "WIDE";
    auto plan = checkedPlan(3.0);
    plan.checks.floatExtent = 0;
    plan.checks.minExtent = 1 * mm;
    THEN("that is rounding, two cells of it are allowed for, and nothing is said") {
      REQUIRE(count(checks(s, plan), "CHECK break: copper of net 'WIDE'") == 0);
    }
    THEN("the cells that count are those along the strip, not the fine ones across it") {
      // a fine box far to the right: where the strip is, y has 0.25 mm cells and x has lines at 3, 6 ...
      // 21, 23.6
      plan.refine.push_back({37 * mm, 3 * mm, 39 * mm, 11 * mm, 0.25 * mm});
      s.copper[strip].outer = rect(4.6, 4.6, 22.2, 10.4);
      REQUIRE(count(checks(s, plan), "CHECK break: copper of net 'WIDE'") == 0);
    }
  }
}

SCENARIO("The place of a break is on one layer, not across the dielectric to the next") {
  GIVEN("a pour on F.Cu whose far part hangs on a neck the grid loses, over a plane 0.2 mm below that a via "
        "ties to the near part") {
    auto s = fourLayers();
    s.copper[add(s, "F.Cu", 5, 20, 20, 22)].net = "GND";
    s.copper[add(s, "F.Cu", 20, 20.83, 21.2, 20.93)].net = "GND";
    s.copper[add(s, "F.Cu", 21.2, 20, 35, 22)].net = "GND";
    s.copper[add(s, "In1.Cu", 0, 0, 40, 40)].net = "GND";
    s.vias.push_back({6 * mm, 21 * mm, 0.6 * mm, 0.3 * mm, "GND", "", "", ""});
    auto plan = checkedPlan(0.5);
    plan.checks.floatExtent = 0;
    const auto n = checks(s, plan);
    THEN("it says where the neck was and what is missing there, at least 1 mm") {
      REQUIRE(count(n, "CHECK break") == 1);
      const auto at = n[0].find("loses ");
      REQUIRE(at != std::string::npos);
      REQUIRE(std::stod(n[0].substr(at + 6)) >= 1.0);
      REQUIRE((n[0].find("near (20.") != std::string::npos || n[0].find("near (21.") != std::string::npos));
    }
  }
}

SCENARIO("A port that ends at the edge of a pour's clearance hole stands on the pour") {
  GIVEN("a pin's pad in a hole of a 40 mm pour on one layer, and a port from the pad to the pour across the "
        "gap") {
    auto s = fourLayers();
    const auto pour = add(s, "B.Cu", 0, 0, 40, 40);
    s.copper[pour].net = "GND";
    s.copper[pour].holes.push_back(rect(18, 18, 22, 22));
    s.copper[add(s, "B.Cu", 19, 19, 21, 21)].net = "RF";
    board::PortDef p;
    p.name = "SMA", p.layer = "B.Cu";
    p.a = {21 * mm, 20 * mm},
    p.b = {21.99 * mm, 20 * mm}; // its end is inside the hole, 0.01 mm from the copper
    s.ports.push_back(p);
    THEN("the pour is the port's other side and not floating copper") {
      REQUIRE(checks(s, checkedPlan(0.5)).empty());
    }
  }
}

namespace {
// An inverted F: the feed strip (net ANT) from the port to the antenna's arm, whose other end is grounded:
// the arm is one piece with a ground pour on its layer, and a via ties that pour to the plane the port's
// other terminal stands on.
board::Snapshot invertedF() {
  auto s = fedStrip();
  s.copper[0].outer = rect(5, 20, 14, 22);
  s.copper[add(s, "F.Cu", 14, 20, 16, 30)].net = "ANT";   // the leg
  s.copper[add(s, "F.Cu", 14, 30, 36, 32)].net = "ANT";   // the arm
  s.copper[add(s, "F.Cu", 34, 24, 36, 30)].net = "GND";   // the grounded leg overlaps the arm's end
  s.copper[add(s, "F.Cu", 28, 14, 38, 24.5)].net = "GND"; // the pour on F.Cu
  s.vias.push_back({30 * mm, 16 * mm, 0.6 * mm, 0.3 * mm, "GND", "", "", ""});
  return s;
}
} // namespace

SCENARIO(
    "A cut in the feed of a grounded antenna is a layout break, although the ground reaches the antenna") {
  auto plan = checkedPlan(0.5);
  plan.checks.floatExtent = 0;
  GIVEN("an inverted F as drawn") {
    THEN("nothing is said") {
      REQUIRE(checks(invertedF(), plan).empty());
    }
  }
  GIVEN("the same without the leg between the feed strip and the arm") {
    auto s = invertedF();
    s.copper.erase(s.copper.begin() + 2);
    const auto n = checks(s, plan);
    THEN("the antenna's net is said to be in two pieces") {
      REQUIRE(count(n, "WARNING: CHECK layout break: net 'ANT'") == 1);
      REQUIRE(n.size() == 1);
      // of the net's own copper, not of the ground it hangs on: the arm's size, and the missing leg's 8 mm
      REQUIRE(n[0].find("22.0 x 2.0 mm is not joined") != std::string::npos);
      REQUIRE(n[0].find("(8.00 mm away)") != std::string::npos);
      REQUIRE(n[0].find("is in 2 pieces and the port reaches 1 of them") != std::string::npos);
    }
  }
  GIVEN("the same cut behind a series part and with a capacitor from the feed to ground") {
    auto s = invertedF();
    s.copper.erase(s.copper.begin() + 2);
    s.copper[0].outer = rect(5, 20, 8, 22);
    s.copper[0].net = "FEED";
    s.copper[add(s, "F.Cu", 10.5, 20, 14, 22)].net = "ANT";
    part(s, "R1", "0R", "FEED", "ANT", 7.5, 21, 11, 21);
    part(s, "C1", "1pF", "FEED", "GND", 6, 20.5, 6, 17);
    s.vias.push_back({6 * mm, 17 * mm, 0.6 * mm, 0.3 * mm, "GND", "", "F.Cu", "In1.Cu"});
    THEN("it is still found: the capacitor leads to the ground, and the ground is where the walk stops") {
      REQUIRE(count(checks(s, plan), "WARNING: CHECK layout break: net 'ANT'") == 1);
    }
  }
}

SCENARIO("A missing track is a layout break even when all that is left beyond it is a pad") {
  GIVEN("a feed strip that stops 2 mm before the pad of the part that leads to the antenna") {
    auto s = fedStrip();
    s.copper[0].outer = rect(5, 20, 11.5, 22);
    s.copper[0].net = "FEED";
    part(s, "R1", "0R", "FEED", "ANT", 14, 21, 18,
         21); // its pad 1 is 1 mm wide, under the limit, and 2 mm from the strip
    s.copper[add(s, "F.Cu", 17.5, 20.3, 35, 21.7)].net = "ANT";
    auto plan = checkedPlan(0.5);
    plan.checks.floatExtent = 0;
    const auto n = checks(s, plan);
    THEN("the feed's net is said to be in two pieces, and the pad's part is named") {
      REQUIRE(count(n, "WARNING: CHECK layout break: net 'FEED'") == 1);
      REQUIRE(n[0].find("R1") != std::string::npos);
    }
  }
  GIVEN("a bare 1 mm speck of the feed's net beside the strip") {
    auto s = fedStrip();
    s.copper[add(s, "F.Cu", 25, 20, 26, 21)].net = "ANT";
    THEN("it leads nowhere and is under the limit: nothing is said") {
      REQUIRE(checks(s, checkedPlan(0.5)).empty());
    }
  }
}

SCENARIO("The model keeps every bridge, not only the three the notes show") {
  GIVEN("five strips of five nets, each 0.1 mm beside the feed strip, on a uniform 0.5 mm grid") {
    auto s = fedStrip();
    for (int k = 0; k < 5; ++k) // 1 mm apart from each other: those gaps hold cell centers, so stay open
      s.copper[add(s, "F.Cu", 5 + 3 * k, 22.1, 7 + 3 * k, 24.6)].net = "B" + std::to_string(k);
    const board::Model m = board::voxelize(s, board::Selection{}, checkedPlan(0.5), 2.45e9);
    std::vector<std::string> n;
    for (const auto& note : m.notes)
      if (note.rfind("CHECK bridge", 0) == 0)
        n.push_back(note);
    THEN("the notes show three and count two more; the model lists all five, the shown ones first") {
      REQUIRE(n.size() == 3);
      REQUIRE(n[2].find("(and 2 more)") != std::string::npos);
      REQUIRE(m.bridges.size() == 5);
      for (std::size_t k = 0; k < 3; ++k)
        REQUIRE(n[k].rfind("CHECK bridge: " + m.bridges[k].label + " is joined", 0) == 0);
      std::set<std::string> nets;
      for (const auto& w : m.bridges) {
        nets.insert(w.label);
        REQUIRE(w.joinedLabel == "net 'ANT' on F.Cu");
        REQUIRE(w.direct);
        REQUIRE(w.nodes > 0);
        REQUIRE(std::abs(w.y - 22 * mm) < 1e-9); // the contact is on the line between the strips
      }
      REQUIRE(nets.size() == 5);
    }
  }
  GIVEN("the feed strip alone") {
    THEN("the list is empty, with the checks on and with them off") {
      auto off = checkedPlan(0.5);
      off.checks = {};
      REQUIRE(board::voxelize(fedStrip(), board::Selection{}, checkedPlan(0.5), 2.45e9).bridges.empty());
      REQUIRE(board::voxelize(fedStrip(), board::Selection{}, off, 2.45e9).bridges.empty());
    }
  }
}

namespace {
// A planar port between a feed strip (net FEED, F.Cu, y 20 to 21 mm) and a ground plate (net GND, y 0 to 18
// mm), and a three-pad chip ANT1 standing across them: one pad on the strip, two on the plate, as a chip
// antenna sits.
board::Snapshot chipAcrossPort(const std::string& value = "W3008") {
  auto s = fourLayers();
  s.copper[add(s, "F.Cu", 5, 20, 20, 21)].net = "FEED";
  s.copper[add(s, "F.Cu", 5, 0, 20, 18)].net = "GND";
  board::PortDef p;
  p.name = "P1", p.layer = "F.Cu";
  p.a = {10 * mm, 20.5 * mm}, p.b = {10 * mm, 17.5 * mm};
  s.ports.push_back(p);
  board::Component c;
  c.ref = "ANT1", c.value = value, c.layer = "F.Cu", c.x = 18 * mm, c.y = 19 * mm, c.mounting = "smd";
  c.pads = {
      {"1", "FEED", 18 * mm, 20.5 * mm}, {"2", "GND", 17 * mm, 17.5 * mm}, {"3", "GND", 19 * mm, 17.5 * mm}};
  s.components.push_back(c);
  for (const auto& pad : c.pads)
    s.copper[add(s, "F.Cu", pad.x / mm - 0.3, pad.y / mm - 0.3, pad.x / mm + 0.3, pad.y / mm + 0.3, "ANT1")]
        .net = pad.net;
  return s;
}

// The "antenna not in the model" lines of a model made with this selection.
std::vector<std::string> antennaLines(const board::Snapshot& s, const board::Selection& sel = {}) {
  std::vector<std::string> out;
  for (const auto& n : board::voxelize(s, sel, checkedPlan(0.5), 2.45e9).notes)
    if (n.find("CHECK antenna not in the model") != std::string::npos)
      out.push_back(n);
  return out;
}
} // namespace

SCENARIO("A part whose inside is not modelled, standing across a port, is named as a missing antenna") {
  GIVEN(
      "a three-pad chip with one pad on the feed strip and two on the ground plate, its body not modelled") {
    const auto s = chipAcrossPort();
    THEN("one warning names it and says that nothing may radiate") {
      const auto n = antennaLines(s);
      REQUIRE(n.size() == 1);
      REQUIRE(n[0].rfind("WARNING: CHECK antenna not in the model: part ANT1 (W3008, 3 pads)", 0) == 0);
      REQUIRE(n[0].find("port 'P1'") != std::string::npos);
    }
    WHEN("the port is drawn the other way round (either pad may feed)") {
      auto t = s;
      std::swap(t.ports[0].a, t.ports[0].b);
      THEN("it is named all the same") {
        REQUIRE(antennaLines(t).size() == 1);
      }
    }
    WHEN("its body is modelled as metal") {
      board::Selection sel;
      sel.bodies["ANT1"].kind = board::BodyKind::Metal;
      THEN("nothing is said") {
        REQUIRE(antennaLines(s, sel).empty());
      }
    }
    WHEN("the part is left out of the model") {
      board::Selection sel;
      sel.all = false;
      THEN("nothing is said") {
        REQUIRE(antennaLines(s, sel).empty());
      }
    }
  }
  GIVEN("the same chip with its third pad on copper of another net (as an IC's pins are)") {
    auto s = chipAcrossPort();
    s.copper[add(s, "F.Cu", 25, 15, 30, 20)].net = "IO";
    s.components[0].pads[2] = {"3", "IO", 27 * mm, 17.5 * mm};
    s.copper[add(s, "F.Cu", 26.7, 17.2, 27.3, 17.8, "ANT1")].net = "IO";
    THEN("nothing is said: it does not stand only across the port") {
      REQUIRE(antennaLines(s).empty());
    }
  }
  GIVEN("a fitted 1 pF capacitor across the port, and the same two-pad part with a part number for a value") {
    auto s = chipAcrossPort();
    s.components.clear();
    part(s, "C1", "1pF", "FEED", "GND", 12, 20.5, 12, 17.5);
    THEN("the capacitor is followed, so nothing is said") {
      REQUIRE(antennaLines(s).empty());
    }
    WHEN("its value is a part number the model cannot use") {
      s.components[0].value = "W3008";
      THEN("it is named") {
        REQUIRE(antennaLines(s).size() == 1);
      }
    }
  }
  GIVEN("a feed strip with no part on it at all (a printed antenna)") {
    THEN("nothing is said") {
      REQUIRE(antennaLines(fedStrip()).empty());
    }
  }
}

SCENARIO("A footprint's paste openings are not pads of the part") {
  GIVEN("a 0402 capacitor exported with two numbered pads and two openings with neither number nor net") {
    const auto s =
        board::parseSnapshot(R"({"format":"kicad-em-fdtd.snapshot","version":1,"board":{"name":"b"},
      "outline":[[0,0],[0.01,0],[0.01,0.01],[0,0.01]],
      "stackup":[{"name":"F.Cu","kind":"copper"},{"name":"d","kind":"dielectric","thickness":0.0008,"epsilon_r":4.5,"loss_tangent":0.0},{"name":"B.Cu","kind":"copper"}],
      "copper":[],"vias":[],"ports":[],
      "components":[{"ref":"C1","value":"1pF","layer":"F.Cu","x":0.005,"y":0.005,
        "pads":[{"number":"","net":"","x":0.0049,"y":0.005},{"number":"","net":"","x":0.0051,"y":0.005},
                {"number":"1","net":"A","x":0.0048,"y":0.005},{"number":"2","net":"B","x":0.0052,"y":0.005},
                {"number":"","net":"B","x":0.0053,"y":0.005}]}]})");
    THEN("the openings are dropped and a pad with a net but no number is kept") {
      REQUIRE(s.components[0].pads.size() == 3);
      REQUIRE(s.components[0].pads[0].number == "1");
      REQUIRE(s.components[0].pads[2].net == "B");
    }
    THEN("without the kept unnumbered pad it is a two-terminal part, so its value is modelled") {
      auto c = s.components[0];
      c.pads.pop_back();
      REQUIRE(board::isTwoTerminal(c));
    }
  }
}
