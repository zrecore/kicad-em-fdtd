// BDD scenarios for the 1D graded mesher.
#include <algorithm>
#include <catch2/catch_test_macros.hpp>
#include <cmath>
#include <limits>
#include <random>
#include <vector>

#include "board/mesh.hpp"

SCENARIO("A graded mesh is fine where asked and coarse elsewhere") {
  GIVEN("a 40 mm line, 1 mm coarse cells and a 0.1 mm refinement over 10 to 12 mm") {
    const auto edges = board::gradedEdges(0, 0.040, 1e-3, {{0.010, 0.012, 0.1e-3}}, 1.3);
    THEN("the mesh spans the line exactly and increases strictly") {
      REQUIRE(edges.front() == 0.0);
      REQUIRE(edges.back() == 0.040);
      for (std::size_t i = 1; i < edges.size(); ++i)
        REQUIRE(edges[i] > edges[i - 1]);
    }
    THEN("cells inside the refinement are at most 0.1 mm and no cell exceeds 1.5 mm (the last may stretch)") {
      for (std::size_t i = 1; i < edges.size(); ++i) {
        const double h = edges[i] - edges[i - 1], mid = 0.5 * (edges[i] + edges[i - 1]);
        REQUIRE(h <= 1.5e-3 * (1 + 1e-9));
        if (mid > 0.010 && mid < 0.012)
          REQUIRE(h <= 0.1e-3 * (1 + 1e-9));
      }
    }
    THEN("neighbouring cells differ by at most 1.35 (smooth grading)") {
      for (std::size_t i = 2; i < edges.size() - 1; ++i) { // the last cell absorbs the rounding
        const double a = edges[i - 1] - edges[i - 2], b = edges[i] - edges[i - 1];
        REQUIRE(std::max(a / b, b / a) <= 1.35);
      }
    }
    THEN("it needs far fewer cells than a uniform 0.1 mm mesh (400): under 120") {
      REQUIRE(edges.size() - 1 < 120);
    }
  }
}

SCENARIO("Grid lines can be snapped onto geometry edges") {
  GIVEN("a 40 mm line with 1 mm cells and copper edges at 10.37 mm and 25.81 mm") {
    const auto base = board::gradedEdges(0, 0.040, 1e-3, {}, 1.3);
    const auto snapped = board::gradedEdges(0, 0.040, 1e-3, {}, 1.3, {10.37e-3, 25.81e-3});
    THEN("an edge lies exactly on each position") {
      for (double target : {10.37e-3, 25.81e-3}) {
        double best = 1;
        for (double e : snapped)
          best = std::min(best, std::abs(e - target));
        REQUIRE(best < 1e-12);
      }
    }
    THEN("the mesh still spans the line, increases strictly, keeps the cell count, and no cell shrinks below "
         "40 % of the original") {
      REQUIRE(snapped.front() == 0.0);
      REQUIRE(snapped.back() == 0.040);
      REQUIRE(snapped.size() == base.size());
      for (std::size_t i = 1; i < snapped.size(); ++i) {
        REQUIRE(snapped[i] > snapped[i - 1]);
        REQUIRE(snapped[i] - snapped[i - 1] >= 0.4 * (base[i] - base[i - 1]));
      }
    }
    THEN("cells far from the snapped positions are unchanged") {
      REQUIRE(snapped[2] == base[2]);
      REQUIRE(snapped[snapped.size() - 3] == base[base.size() - 3]);
    }
  }
}

SCENARIO("Two snap positions closer than a cell both become grid lines") {
  GIVEN("0.05 cells and snap targets 0.04 apart, as the two sides of a 0.04 mm gap") {
    const auto edges = board::gradedEdges(0.0, 1.0, 0.05, {}, 1.3, {0.523, 0.563});
    THEN("both positions are grid lines, one cell of 0.04 apart") {
      bool a = false, b = false;
      for (double e : edges) {
        a = a || std::abs(e - 0.523) < 1e-12;
        b = b || std::abs(e - 0.563) < 1e-12;
      }
      REQUIRE(a);
      REQUIRE(b);
    }
  }
}

namespace {

// The largest cell relative to what is allowed where its middle lies: the smallest box cell there, else hMax.
double worstCell(const std::vector<double>& edges, double hMax, const std::vector<board::Refinement>& fine) {
  double worst = 0;
  for (std::size_t i = 1; i < edges.size(); ++i) {
    const double h = edges[i] - edges[i - 1], middle = 0.5 * (edges[i] + edges[i - 1]);
    double limit = hMax;
    for (const board::Refinement& r : fine)
      if (middle >= r.lo && middle <= r.hi)
        limit = std::min(limit, r.cell);
    worst = std::max(worst, h / limit);
  }
  return worst;
}

// Distance from a position to the nearest grid line.
double toLine(const std::vector<double>& edges, double x) {
  double best = std::numeric_limits<double>::max();
  for (double e : edges)
    best = std::min(best, std::abs(e - x));
  return best;
}

// Cells may be this much over their limit: the size field is sampled, so it is not exact at a box's border.
constexpr double kLimitTolerance = 1e-3;

} // namespace

SCENARIO("With the hard cell limit no cell is larger than its box asks, however the lines were snapped") {
  GIVEN("a 0.4 mm box from 10 to 20 mm and copper edges 0.55 mm apart with a third one between them") {
    // the third edge cannot get a line of its own (a cell would shrink under 60 %), so the two others leave
    // one cell of 0.55 mm between them: what TI's antenna has at x 69.124 to 69.674 mm
    const std::vector<board::Refinement> fine{{0.010, 0.020, 0.4e-3}};
    const std::vector<double> snap{0.015124, 0.015324, 0.015674};
    const auto off = board::gradedEdges(0, 0.030, 1e-3, fine, 1.3, snap);
    const auto on = board::gradedEdges(0, 0.030, 1e-3, fine, 1.3, snap, true);
    THEN("without the limit a cell in the box is over 1.3 times what was asked (the defect)") {
      REQUIRE(worstCell(off, 1e-3, fine) > 1.3);
    }
    THEN("with it none is over") {
      REQUIRE(worstCell(on, 1e-3, fine) <= 1 + kLimitTolerance);
    }
    THEN("the two copper edges that had a line keep it, and the ends are exact") {
      REQUIRE(toLine(on, 0.015124) < 1e-12);
      REQUIRE(toLine(on, 0.015674) < 1e-12);
      REQUIRE(on.front() == 0.0);
      REQUIRE(on.back() == 0.030);
    }
  }
  GIVEN("300 random sets of copper edges over a line with two nested boxes and 1 mm coarse cells") {
    std::mt19937 rng(20261201);
    std::uniform_real_distribution<double> at(0.001, 0.039);
    const std::vector<board::Refinement> fine{{0.010, 0.026, 0.4e-3}, {0.015, 0.018, 0.12e-3}};
    double worstOff = 0, worstOn = 0, furthest = 0, smallest = 1, wrongOrder = 0;
    std::size_t setsOver = 0, cellsOff = 0, cellsOn = 0;
    for (int set = 0; set < 300; ++set) {
      std::vector<double> snap(25);
      for (double& t : snap)
        t = at(rng);
      const double ratio = set % 2 == 0 ? 1.1 : 1.3;
      const auto off = board::gradedEdges(0, 0.040, 1e-3, fine, ratio, snap);
      const auto on = board::gradedEdges(0, 0.040, 1e-3, fine, ratio, snap, true);
      worstOff = std::max(worstOff, worstCell(off, 1e-3, fine));
      setsOver += worstCell(off, 1e-3, fine) > 1.1;
      worstOn = std::max(worstOn, worstCell(on, 1e-3, fine));
      cellsOff += off.size() - 1;
      cellsOn += on.size() - 1;
      for (double t : snap) // a copper edge that had a line without the limit has one with it
        if (toLine(off, t) < 1e-12)
          furthest = std::max(furthest, toLine(on, t));
      double offSmallest = 1;
      for (std::size_t i = 1; i < off.size(); ++i)
        offSmallest = std::min(offSmallest, off[i] - off[i - 1]);
      for (std::size_t i = 1; i < on.size(); ++i) {
        wrongOrder += on[i] > on[i - 1] ? 0 : 1;
        // no cell smaller than 0.45 of the finest box, unless one was there already (it sets the time step)
        smallest = std::min(smallest, (on[i] - on[i - 1]) / std::min(0.12e-3, offSmallest / 0.45));
      }
    }
    THEN("the sets do stress it: without the limit nearly all have a cell over 1.1 times its limit") {
      REQUIRE(setsOver > 290);
      REQUIRE(worstOff > 1.5);
    }
    THEN("with it none of the 300 grids has one over") {
      REQUIRE(worstOn <= 1 + kLimitTolerance);
    }
    THEN("every copper edge that had a line still has it") {
      REQUIRE(furthest < 1e-12);
    }
    THEN("the lines stay in order, and no cell is under 0.45 of the finest box or of what was there") {
      REQUIRE(wrongOrder == 0);
      REQUIRE(smallest >= 0.45);
    }
    THEN("it costs cells, but under 25 percent") {
      REQUIRE(cellsOn > cellsOff);
      REQUIRE(cellsOn < 1.25 * static_cast<double>(cellsOff));
    }
  }
}

SCENARIO("The hard cell limit leaves the lines alone where no cell is over its limit") {
  GIVEN("a line of 40 whole cells, so that even the last is not over") {
    THEN("the lines are the same, bit for bit") {
      REQUIRE(board::gradedEdges(0, 0.040, 1e-3, {}, 1.3) ==
              board::gradedEdges(0, 0.040, 1e-3, {}, 1.3, {}, true));
    }
  }
  GIVEN("1 mm cells over 40 mm and three copper edges about 30 mm that leave one cell over its limit") {
    const std::vector<double> snap{0.030124, 0.030624, 0.031374};
    const auto off = board::gradedEdges(0, 0.040, 1e-3, {}, 1.3, snap);
    const auto on = board::gradedEdges(0, 0.040, 1e-3, {}, 1.3, snap, true);
    std::size_t head = 0, tail = 0; // equal lines counted from each end
    while (head < off.size() && head < on.size() && off[head] == on[head])
      ++head;
    while (tail < off.size() && tail < on.size() && off[off.size() - 1 - tail] == on[on.size() - 1 - tail])
      ++tail;
    THEN("some lines change, all of them between two copper edges that have a line, and the others do not "
         "move") {
      REQUIRE(worstCell(off, 1e-3, {}) > 1.1);
      REQUIRE(on != off);
      const double from = on[head - 1], to = on[on.size() - tail];
      CAPTURE(from, to);
      REQUIRE(std::min({std::abs(from - snap[0]), std::abs(from - snap[1]), from - 0.0}) < 1e-12);
      REQUIRE(std::min({std::abs(to - snap[1]), std::abs(to - snap[2]), 0.040 - to}) < 1e-12);
    }
    THEN("the part whose lines are the same from the end holds at least eight of them") {
      REQUIRE(std::max(head, tail) >= 8);
    }
  }
}

SCENARIO("The hard cell limit also holds for the coarse cells and the last cell") {
  GIVEN("a 10.4 mm line with 1 mm cells, whose last cell is stretched to 1.4 mm without the limit") {
    const auto off = board::gradedEdges(0, 0.0104, 1e-3, {}, 1.3);
    const auto on = board::gradedEdges(0, 0.0104, 1e-3, {}, 1.3, {}, true);
    THEN("without it the last cell is over, with it none is") {
      REQUIRE(worstCell(off, 1e-3, {}) > 1.3);
      REQUIRE(worstCell(on, 1e-3, {}) <= 1 + kLimitTolerance);
    }
  }
}

SCENARIO(
    "The hard cell limit keeps the growth away from a box, and lays cells by the size asked, not evenly") {
  const std::vector<board::Refinement> fine{{0.010, 0.012, 0.1e-3}};
  // what the growth asks for at x: the box's cell plus 0.6 (ratio - 1) of the distance to it, at most hMax
  auto asked = [](double x) {
    return std::min(1e-3, 0.1e-3 + 0.6 * 0.3 * std::max({0.010 - x, x - 0.012, 0.0}));
  };
  // the largest cell relative to the larger of what is asked at its two ends
  auto worstGrowth = [&](const std::vector<double>& e) {
    double worst = 0;
    for (std::size_t i = 1; i < e.size(); ++i)
      worst = std::max(worst, (e[i] - e[i - 1]) / std::max(asked(e[i]), asked(e[i - 1])));
    return worst;
  };
  GIVEN("copper edges at 13.0, 13.2 and 13.55 mm, where the cells have grown to 0.3 mm of the 1 mm allowed") {
    const std::vector<double> snap{0.01300, 0.01320, 0.01360};
    const auto off = board::gradedEdges(0, 0.040, 1e-3, fine, 1.3, snap);
    const auto on = board::gradedEdges(0, 0.040, 1e-3, fine, 1.3, snap, true);
    THEN("without the limit a cell there is over what the growth asks, with it none is") {
      REQUIRE(worstGrowth(off) > 1.2);
      REQUIRE(worstGrowth(on) <= 1 + kLimitTolerance);
    }
  }
  GIVEN(
      "no copper edge and a last cell over its limit, so that the whole line is laid again across the box") {
    const auto on = board::gradedEdges(0, 0.0401, 1e-3, fine, 1.3, {}, true);
    THEN("it takes far fewer cells than 0.1 mm everywhere (401), and neighboring cells differ by at most "
         "1.35") {
      REQUIRE(worstCell(board::gradedEdges(0, 0.0401, 1e-3, fine, 1.3), 1e-3, fine) > 1.1);
      REQUIRE(worstCell(on, 1e-3, fine) <= 1 + kLimitTolerance);
      REQUIRE(on.size() - 1 < 120);
      double jump = 1;
      for (std::size_t i = 2; i < on.size(); ++i) {
        const double a = on[i - 1] - on[i - 2], b = on[i] - on[i - 1];
        jump = std::max({jump, a / b, b / a});
      }
      REQUIRE(jump <= 1.35);
    }
  }
}

SCENARIO("A line that lay on a copper edge before any was moved stays there under the hard cell limit") {
  GIVEN("1 mm cells over 20.4 mm, a copper edge on the line at 18 mm, and a last cell over its limit") {
    const auto on = board::gradedEdges(0, 0.0204, 1e-3, {}, 1.3, {0.018}, true);
    THEN("the edge at 18 mm is still a line: the stretch that is laid again ends there") {
      REQUIRE(toLine(on, 0.018) < 1e-12);
      REQUIRE(worstCell(on, 1e-3, {}) <= 1 + kLimitTolerance);
    }
  }
}
