// BDD scenarios for the part of the grid each copper shape is tested against (board/voxelize.cpp): a shape is
// only looked for inside its own bounding box, and the model must be the one a search of the whole grid
// gives.
#include <catch2/catch_test_macros.hpp>
#include <cmath>
#include <set>
#include <tuple>

#include "board/snapshot.hpp"
#include "board/voxelize.hpp"

namespace {
using Edge = std::tuple<int, std::size_t, std::size_t>; // axis, i, j: the planar edges of the top copper

// Even-odd point in polygon or within 0.1 um of its border, written here so that it is not the voxelizer's
// own test.
bool inRing(const std::vector<board::Point>& r, double x, double y, bool border) {
  bool in = false;
  for (std::size_t a = 0, b = r.size() - 1; a < r.size(); b = a++) {
    const double ex = r[a].x - r[b].x, ey = r[a].y - r[b].y, len2 = ex * ex + ey * ey;
    const double t =
        len2 > 0 ? std::min(1.0, std::max(0.0, ((x - r[b].x) * ex + (y - r[b].y) * ey) / len2)) : 0;
    if (std::hypot(x - r[b].x - t * ex, y - r[b].y - t * ey) <= 1e-7)
      return border;
    if ((r[a].y > y) != (r[b].y > y) && x < ex * (y - r[b].y) / ey + r[b].x)
      in = !in;
  }
  return in;
}

// A shape on F.Cu; a hole's border belongs to the copper.
board::CopperShape shape(std::vector<board::Point> outer, std::vector<std::vector<board::Point>> holes = {}) {
  board::CopperShape s;
  s.layer = "F.Cu";
  s.net = "A";
  s.outer = std::move(outer);
  s.holes = std::move(holes);
  return s;
}

// A regular polygon of n corners.
std::vector<board::Point> round(double x, double y, double r, int n) {
  std::vector<board::Point> out;
  for (int k = 0; k < n; ++k)
    out.push_back(
        {x + r * std::cos(2 * std::acos(-1.0) * k / n), y + r * std::sin(2 * std::acos(-1.0) * k / n)});
  return out;
}
} // namespace

SCENARIO("A shape is found by looking only inside its bounding box, and nothing is lost at the box's edges") {
  GIVEN("a 20 x 16 mm board with shapes on grid lines, between them, across the board's edge, thinner than a "
        "cell, with holes, "
        "and far outside the grid") {
    auto s = board::parseSnapshot(R"({"format":"kicad-em-fdtd.snapshot","version":1,"board":{"name":"b"},
      "outline":[[0,0],[0.02,0],[0.02,0.016],[0,0.016]],
      "stackup":[{"name":"F.Cu","kind":"copper"},{"name":"core","kind":"dielectric","thickness":0.0008,"epsilon_r":4.4,"loss_tangent":0.0}],
      "copper":[],"vias":[],"components":[],"ports":[]})");
    const double mm = 1e-3;
    s.copper.push_back(
        shape({{2 * mm, 2 * mm}, {6 * mm, 2 * mm}, {6 * mm, 5 * mm}, {2 * mm, 5 * mm}})); // on grid lines
    s.copper.push_back(
        shape({{7.3 * mm, 2.2 * mm}, {9.1 * mm, 2.2 * mm}, {9.1 * mm, 4.9 * mm}, {7.3 * mm, 4.9 * mm}}));
    s.copper.push_back(shape(
        {{-3 * mm, 7 * mm}, {1.5 * mm, 7 * mm}, {1.5 * mm, 9 * mm}, {-3 * mm, 9 * mm}})); // over the edge
    s.copper.push_back(shape(
        {{3 * mm, 7 * mm}, {18 * mm, 7 * mm}, {18 * mm, 7 * mm + 1e-5}, {3 * mm, 7 * mm + 1e-5}})); // thin
    s.copper.push_back(
        shape(round(12 * mm, 11.5 * mm, 3.2 * mm, 40), {round(12 * mm, 11.5 * mm, 1.4 * mm, 24)}));
    s.copper.push_back(
        shape({{4.5 * mm, 12 * mm}, {7 * mm, 14.5 * mm}, {2 * mm, 14.5 * mm}})); // a slanted triangle
    s.copper.push_back(shape(
        {{500 * mm, 2 * mm}, {600 * mm, 2 * mm}, {600 * mm, 5 * mm}, {500 * mm, 5 * mm}})); // off the grid
    board::GridPlan plan{
        .lateralCell = 0.5 * mm, .maxDielectricCell = 0.4 * mm, .airMargin = 3 * mm, .airCell = 1 * mm};
    plan.snapToGeometry = false; // a uniform grid: the shapes' edges fall where they fall
    const auto m = board::voxelize(s, board::Selection{}, plan, 1e9);
    const auto& g = m.grid;
    const std::size_t nx = g.nodes(fdtd::X), ny = g.nodes(fdtd::Y), top = m.copperPlaneNode[0];
    THEN("the top copper's edges are exactly those of a search of the whole grid") {
      std::set<Edge> got, want;
      for (const auto& e : m.pecEdges)
        if (e.axis != fdtd::Z && e.node / (nx * ny) == top)
          got.insert({static_cast<int>(e.axis), e.node % nx, (e.node / nx) % ny});
      for (std::size_t j = 0; j < ny; ++j)
        for (std::size_t i = 0; i < nx; ++i)
          for (int axis : {0, 1}) {
            if ((axis == 0 && i + 1 == nx) || (axis == 1 && j + 1 == ny))
              continue;
            const double x = g.edge(fdtd::X, i) + (axis == 0 ? 0.5 * g.cellSize(fdtd::X, i) : 0) + m.originX;
            const double y = g.edge(fdtd::Y, j) + (axis == 1 ? 0.5 * g.cellSize(fdtd::Y, j) : 0) + m.originY;
            for (const auto& c : s.copper) {
              bool in = inRing(c.outer, x, y, true);
              for (const auto& h : c.holes)
                in = in && !inRing(h, x, y, false);
              if (in)
                want.insert({axis, i, j});
            }
          }
      REQUIRE(want.size() > 300); // the board has copper to find
      REQUIRE(got == want);
    }
    THEN("the shape far outside the grid adds nothing") {
      auto without = s;
      without.copper.pop_back();
      REQUIRE(board::voxelize(without, board::Selection{}, plan, 1e9).pecEdges.size() == m.pecEdges.size());
    }
  }
}

SCENARIO("A via narrower than the grid still joins its layers at the nearest node") {
  GIVEN("a two-layer board with a 0.2 mm via between the nodes of a 0.5 mm grid, and one far outside") {
    auto s = board::parseSnapshot(R"({"format":"kicad-em-fdtd.snapshot","version":1,"board":{"name":"b"},
      "outline":[[0,0],[0.02,0],[0.02,0.016],[0,0.016]],
      "stackup":[{"name":"F.Cu","kind":"copper"},{"name":"core","kind":"dielectric","thickness":0.0008,"epsilon_r":4.4,"loss_tangent":0.0},
                 {"name":"B.Cu","kind":"copper"}],
      "copper":[],"vias":[{"x":0.00712,"y":0.00531,"diameter":0.0002,"drill":0.0001,"net":"A","owner":""},
                          {"x":0.00512,"y":0.00812,"diameter":0.0017,"drill":0.001,"net":"A","owner":""}],
      "components":[],"ports":[]})");
    board::GridPlan plan{
        .lateralCell = 0.5e-3, .maxDielectricCell = 0.4e-3, .airMargin = 3e-3, .airCell = 1e-3};
    plan.snapToGeometry = false;
    const auto m = board::voxelize(s, board::Selection{}, plan, 1e9);
    const auto& g = m.grid;
    const std::size_t nx = g.nodes(fdtd::X), ny = g.nodes(fdtd::Y);
    THEN("the columns are the nodes inside each barrel, or the one nearest to a barrel that holds none") {
      std::set<std::pair<std::size_t, std::size_t>> got, want;
      for (const auto& e : m.pecEdges)
        if (e.axis == fdtd::Z)
          got.insert({e.node % nx, (e.node / nx) % ny});
      for (const auto& v : s.vias) {
        double best = 1e9;
        std::pair<std::size_t, std::size_t> nearest;
        bool any = false;
        for (std::size_t j = 0; j < ny; ++j)
          for (std::size_t i = 0; i < nx; ++i) {
            const double d =
                std::hypot(g.edge(fdtd::X, i) + m.originX - v.x, g.edge(fdtd::Y, j) + m.originY - v.y);
            if (d <= v.diameter / 2)
              want.insert({i, j}), any = true;
            if (d < best)
              best = d, nearest = {i, j};
          }
        if (!any)
          want.insert(nearest);
      }
      REQUIRE(want.size() > 5);
      REQUIRE(got == want);
    }
  }
}
