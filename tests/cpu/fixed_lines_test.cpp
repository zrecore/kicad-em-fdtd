// BDD scenarios for fixed grid lines (board::spliceFixedLines, GridPlan::fixedLines): an experiment option
// that takes a box's x and y lines verbatim, exempt from snap-target merging and the 0.6-neighbour drop rule
// (docs/PLAN.md item 3, 2026-12-23), so a mesh series can hold one region's lines identical.
#include <algorithm>
#include <catch2/catch_test_macros.hpp>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include "app/mesh_report.hpp"
#include "board/mesh.hpp"
#include "board/snapshot.hpp"
#include "board/voxelize.hpp"

namespace {
constexpr double kMm = 1e-3;

// The distance (metres) from x to the nearest of `lines`.
double nearest(const std::vector<double>& lines, double x) {
  double best = 1;
  for (double e : lines)
    best = std::min(best, std::abs(e - x));
  return best;
}

// A 20 x 16 mm one-layer board with one rectangle of copper (corners at 5.13/8.71 mm in x, 6.07/9.33 mm in
// y), for the voxelizer scenarios.
board::Snapshot rectangleBoard() {
  auto s = board::parseSnapshot(R"({"format":"kicad-em-fdtd.snapshot","version":1,"board":{"name":"b"},
    "outline":[[0,0],[0.02,0],[0.02,0.016],[0,0.016]],
    "stackup":[{"name":"F.Cu","kind":"copper"},{"name":"core","kind":"dielectric","thickness":0.0008,"epsilon_r":4.4,"loss_tangent":0.0}],
    "copper":[],"vias":[],"components":[],"ports":[]})");
  board::CopperShape c;
  c.layer = "F.Cu";
  c.net = "A";
  c.outer = {
      {5.13 * kMm, 6.07 * kMm}, {8.71 * kMm, 6.07 * kMm}, {8.71 * kMm, 9.33 * kMm}, {5.13 * kMm, 9.33 * kMm}};
  s.copper.push_back(c);
  return s;
}

// A graded, snapped plan with a 0.2 mm box over the rectangle (x 4-10 mm, y 5-11 mm).
board::GridPlan boxPlan() {
  board::GridPlan plan{
      .lateralCell = 1 * kMm, .maxDielectricCell = 0.4 * kMm, .airMargin = 3 * kMm, .airCell = 1 * kMm};
  plan.refine = {{4 * kMm, 5 * kMm, 10 * kMm, 11 * kMm, 0.2 * kMm}};
  plan.snapToGeometry = true;
  return plan;
}

// Lines from a to b (metres) at the given spacing, both ends included.
std::vector<double> lineSet(double a, double b, double step) {
  std::vector<double> v;
  for (double x = a; x <= b + 1e-12; x += step)
    v.push_back(x);
  return v;
}
} // namespace

SCENARIO("Fixed lines replace a graded mesh's lines inside their span and nothing outside it") {
  GIVEN("a 40 mm graded line with a 0.1 mm box over 10-16 mm, and fixed lines 10.03..15.97 mm at an uneven "
        "spacing") {
    const auto base = board::gradedEdges(0, 0.040, 1e-3, {{0.010, 0.016, 0.1e-3}}, 1.3);
    std::vector<double> fixedSet;
    for (double x = 10.03e-3; x < 15.98e-3; x += (fixedSet.size() % 2 ? 0.0913e-3 : 0.1171e-3))
      fixedSet.push_back(x);
    const auto out = board::spliceFixedLines(base, fixedSet);
    THEN("every fixed line is a grid line to 1 nm") {
      for (double x : fixedSet)
        REQUIRE(nearest(out, x) < 1e-9);
    }
    THEN("the line still spans 0-40 mm and increases strictly") {
      REQUIRE(out.front() == base.front());
      REQUIRE(out.back() == base.back());
      for (std::size_t i = 1; i < out.size(); ++i)
        REQUIRE(out[i] > out[i - 1]);
    }
    THEN("no line of the graded mesh is left between the first and last fixed line") {
      for (double e : out)
        if (e > fixedSet.front() + 1e-12 && e < fixedSet.back() - 1e-12)
          REQUIRE(nearest(fixedSet, e) < 1e-12);
    }
    THEN("lines farther than one end spacing from the fixed span are the graded mesh's, unchanged") {
      const double lo = fixedSet.front() - (fixedSet[1] - fixedSet[0]);
      const double hi = fixedSet.back() + (fixedSet.back() - fixedSet[fixedSet.size() - 2]);
      for (double e : base)
        if (e < lo || e > hi)
          REQUIRE(nearest(out, e) == 0.0);
    }
    THEN("the cells where the two meet are at least half the fixed end spacing") {
      const double minEnd =
          std::min(fixedSet[1] - fixedSet[0], fixedSet.back() - fixedSet[fixedSet.size() - 2]);
      for (std::size_t i = 1; i < out.size(); ++i)
        REQUIRE(out[i] - out[i - 1] >= 0.5 * minEnd * (1 - 1e-9));
    }
  }
  GIVEN("a fixed set that is not strictly increasing, too short, or outside the line") {
    const auto base = board::gradedEdges(0, 0.040, 1e-3, {}, 1.3);
    THEN("it is refused with std::invalid_argument") {
      REQUIRE_THROWS_AS(board::spliceFixedLines(base, {0.01, 0.01}), std::invalid_argument);
      REQUIRE_THROWS_AS(board::spliceFixedLines(base, {0.01}), std::invalid_argument);
      REQUIRE_THROWS_AS(board::spliceFixedLines(base, {0.039, 0.0405}), std::invalid_argument);
    }
  }
}

SCENARIO("A voxelized board takes a box's fixed lines verbatim and says so in its notes") {
  GIVEN("a board with a copper rectangle under a 0.2 mm refinement box") {
    const auto s = rectangleBoard();
    WHEN("the box carries fixed lines every 0.25 mm that miss the rectangle's edges") {
      auto plan = boxPlan();
      const auto xs = lineSet(4.1 * kMm, 9.9 * kMm, 0.25 * kMm),
                 ys = lineSet(5.1 * kMm, 10.9 * kMm, 0.25 * kMm);
      plan.fixedLines = {{4 * kMm, 5 * kMm, 10 * kMm, 11 * kMm, xs, ys}};
      const auto m = board::voxelize(s, board::Selection{}, plan, 1e9);
      std::vector<double> gx, gy; // grid lines in board coordinates
      for (std::size_t i = 0; i < m.grid.nodes(fdtd::X); ++i)
        gx.push_back(m.grid.edge(fdtd::X, i) + m.originX);
      for (std::size_t j = 0; j < m.grid.nodes(fdtd::Y); ++j)
        gy.push_back(m.grid.edge(fdtd::Y, j) + m.originY);
      THEN("every fixed line is a grid line to 1 nm") {
        for (double x : xs)
          REQUIRE(nearest(gx, x) < 1e-9);
        for (double y : ys)
          REQUIRE(nearest(gy, y) < 1e-9);
      }
      THEN(
          "a note names the fixed lines and counts the rectangle's four edge positions that sit off a line") {
        bool found = false;
        for (const std::string& n : m.notes)
          if (n.find("fixed lines") != std::string::npos) {
            found = true;
            REQUIRE(n.find("24 x and 24 y lines") != std::string::npos);
            REQUIRE(n.find("4 copper-edge positions inside sit off a line") != std::string::npos);
          }
        REQUIRE(found);
      }
    }
    WHEN("the fixed lines include the rectangle's edges") {
      auto plan = boxPlan();
      auto xs = lineSet(4.1 * kMm, 9.9 * kMm, 0.25 * kMm), ys = lineSet(5.1 * kMm, 10.9 * kMm, 0.25 * kMm);
      for (double x : {5.13 * kMm, 8.71 * kMm})
        xs.push_back(x);
      for (double y : {6.07 * kMm, 9.33 * kMm})
        ys.push_back(y);
      std::sort(xs.begin(), xs.end());
      std::sort(ys.begin(), ys.end());
      plan.fixedLines = {{4 * kMm, 5 * kMm, 10 * kMm, 11 * kMm, xs, ys}};
      const auto m = board::voxelize(s, board::Selection{}, plan, 1e9);
      THEN("the note counts no copper-edge position off a line") {
        bool found = false;
        for (const std::string& n : m.notes)
          if (n.find("fixed lines") != std::string::npos) {
            found = true;
            REQUIRE(n.find("0 copper-edge positions inside sit off a line") != std::string::npos);
          }
        REQUIRE(found);
      }
    }
  }
}

SCENARIO("A grid-lines dump reads back as fixed lines to the bit") {
  GIVEN("a voxelized board whose lines are written by writeGridLines") {
    const auto m = board::voxelize(rectangleBoard(), board::Selection{}, boxPlan(), 1e9);
    const std::filesystem::path dir = std::filesystem::path(FDTD_TEST_TMP) / "fixed_lines_roundtrip";
    std::filesystem::create_directories(dir);
    app::writeGridLines(dir / "lines.json", m);
    WHEN("a box file is made from the dump's metres and read with readFixedLines") {
      std::ifstream in(dir / "lines.json");
      const nlohmann::json d = nlohmann::json::parse(in);
      nlohmann::json box = {{"box_mm", {-100, -100, 100, 100}}, {"x_m", d["x_m"]}, {"y_m", d["y_m"]}};
      std::ofstream(dir / "box.json") << box.dump();
      const board::FixedLines f = app::readFixedLines(dir / "box.json");
      THEN("every line equals the model's board-coordinate line exactly") {
        REQUIRE(f.xs == m.boardX);
        REQUIRE(f.ys == m.boardY);
      }
    }
    WHEN("a file lacks a field") {
      std::ofstream(dir / "bad.json") << R"({"box_mm":[0,0,1,1],"x_mm":[0.1,0.2]})";
      THEN("it is refused with std::runtime_error") {
        REQUIRE_THROWS_AS(app::readFixedLines(dir / "bad.json"), std::runtime_error);
      }
    }
  }
}
