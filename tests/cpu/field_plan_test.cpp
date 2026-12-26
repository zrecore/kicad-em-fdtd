// BDD scenarios for the two channel lists a run with fields builds, the far-field box plan
// (fdtd::makeNtffPlan) and the surface-current cells (fdtd::surfaceCurrentList), and for their counts without
// building them (out/efficiency-audit-20261225/REPORT.md, finding 3): the faster builds must give the lists
// the old ones gave, element for element, because the far-field recording stores the plan and the saved
// fields are read by channel (scripts/bit_identical.sh compares those files byte for byte).
#include <catch2/catch_test_macros.hpp>
#include <chrono>
#include <limits>
#include <map>
#include <random>
#include <set>
#include <tuple>

#include "fdtd/ntff.hpp"
#include "fdtd/surface_current.hpp"

using namespace fdtd;

namespace {

constexpr std::uint32_t kNone = std::numeric_limits<std::uint32_t>::max();

// Width of the dual cell of node n inside [lo, hi] (a copy of ntff.cpp's, for the oracle below).
double refDual(const Grid& g, Axis a, std::size_t n, std::size_t lo, std::size_t hi) {
  const double below = n > lo ? g.cellSize(a, n - 1) : 0.0, above = n < hi ? g.cellSize(a, n) : 0.0;
  return 0.5 * (below + above);
}

// Centre of a cell along an axis, metres.
double refCentre(const Grid& g, Axis a, std::size_t cell) {
  return 0.5 * (g.edge(a, cell) + g.edge(a, cell + 1));
}

// The far-field plan as makeNtffPlan built it until 2026-12-26 (channel ids from a std::map), kept verbatim
// as the oracle.
NtffPlan referencePlan(const Grid& g, std::array<std::size_t, 3> lo, std::array<std::size_t, 3> hi) {
  NtffPlan plan;
  std::map<std::tuple<int, int, std::uint32_t>, std::uint32_t> ids;
  auto get = [&](Kind kind, Axis axis, std::uint32_t node) {
    const auto key = std::make_tuple(static_cast<int>(kind), static_cast<int>(axis), node);
    const auto it = ids.find(key);
    if (it != ids.end())
      return it->second;
    const auto id = static_cast<std::uint32_t>(plan.channels.size());
    plan.channels.push_back({kind, axis, node});
    ids[key] = id;
    return id;
  };
  for (int a = 0; a < 3; ++a)
    plan.centre[static_cast<std::size_t>(a)] =
        0.5 * (g.edge(static_cast<Axis>(a), lo[static_cast<std::size_t>(a)]) +
               g.edge(static_cast<Axis>(a), hi[static_cast<std::size_t>(a)]));
  for (int ai = 0; ai < 3; ++ai) {
    const Axis A = static_cast<Axis>(ai), T1 = static_cast<Axis>((ai + 1) % 3),
               T2 = static_cast<Axis>((ai + 2) % 3);
    for (int side : {-1, 1}) {
      const double s = side;
      const std::size_t p = side < 0 ? lo[ai] : hi[ai];
      auto node = [&](std::size_t i, std::size_t j, std::size_t k) {
        std::array<std::size_t, 3> idx{};
        idx[A] = k, idx[T1] = i, idx[T2] = j;
        return static_cast<std::uint32_t>(g.nodeIndex(idx[0], idx[1], idx[2]));
      };
      auto position = [&](double t1, double t2) {
        std::array<double, 3> x{};
        x[A] = g.edge(A, p), x[T1] = t1, x[T2] = t2;
        return x;
      };
      for (std::size_t j = lo[T2]; j < hi[T2]; ++j)
        for (std::size_t i = lo[T1]; i <= hi[T1]; ++i) {
          const double w = refDual(g, T1, i, lo[T1], hi[T1]) * g.cellSize(T2, j);
          const auto ha = get(Kind::H, T1, node(i, j, p - 1)), hb = get(Kind::H, T1, node(i, j, p));
          plan.elements.push_back({'J', T2, position(g.edge(T1, i), refCentre(g, T2, j)), w, s, ha, hb});
          const auto e = get(Kind::E, T2, node(i, j, p));
          plan.elements.push_back({'M', T1, position(g.edge(T1, i), refCentre(g, T2, j)), w, s, e, kNone});
          plan.flux.push_back({-s, w, e, ha, hb});
        }
      for (std::size_t j = lo[T2]; j <= hi[T2]; ++j)
        for (std::size_t i = lo[T1]; i < hi[T1]; ++i) {
          const double w = g.cellSize(T1, i) * refDual(g, T2, j, lo[T2], hi[T2]);
          const auto ha = get(Kind::H, T2, node(i, j, p - 1)), hb = get(Kind::H, T2, node(i, j, p));
          plan.elements.push_back({'J', T1, position(refCentre(g, T1, i), g.edge(T2, j)), w, -s, ha, hb});
          const auto e = get(Kind::E, T1, node(i, j, p));
          plan.elements.push_back({'M', T2, position(refCentre(g, T1, i), g.edge(T2, j)), w, -s, e, kNone});
          plan.flux.push_back({s, w, e, ha, hb});
        }
    }
  }
  return plan;
}

// The surface-current cells as surfaceCurrentList built them until 2026-12-26 (neighbours from a std::set of
// every edge), kept verbatim as the oracle.
SurfaceCurrentList referenceCurrentList(const Grid& g, const std::vector<PecEdge>& edges) {
  SurfaceCurrentList out;
  std::set<std::pair<int, std::size_t>> forced;
  for (const PecEdge& e : edges)
    forced.insert({e.axis, e.node});
  auto has = [&](Axis a, std::size_t i, std::size_t j, std::size_t k) {
    return forced.count({a, g.nodeIndex(i, j, k)}) > 0;
  };
  for (const PecEdge& e : edges) {
    if (e.axis == Z)
      continue;
    const std::size_t i = e.node % g.nodes(X), j = (e.node / g.nodes(X)) % g.nodes(Y),
                      k = e.node / (g.nodes(X) * g.nodes(Y));
    if (k == 0 || k >= g.cells(Z) || i >= g.cells(X) || j >= g.cells(Y) + (e.axis == X ? 1 : 0))
      continue;
    SurfaceCurrentCell c{e.axis, i, j, k, 0, 0};
    const Axis h = e.axis == X ? Y : X;
    if (e.axis == X) {
      const bool lo = j > 0 && has(X, i, j - 1, k), hi = j < g.cells(Y) && has(X, i, j + 1, k);
      c.crossWidth = (lo ? 0.5 * g.cellSize(Y, j - 1) : 0.0) + (hi ? 0.5 * g.cellSize(Y, j) : 0.0);
      c.lengthAlong = g.cellSize(X, i);
    } else {
      if (j >= g.cells(Y))
        continue;
      const bool lo = i > 0 && has(Y, i - 1, j, k), hi = i < g.cells(X) && has(Y, i + 1, j, k);
      c.crossWidth = (lo ? 0.5 * g.cellSize(X, i - 1) : 0.0) + (hi ? 0.5 * g.cellSize(X, i) : 0.0);
      c.lengthAlong = g.cellSize(Y, j);
    }
    if (c.crossWidth == 0)
      c.crossWidth = e.axis == X ? g.dualSize(Y, j) : g.dualSize(X, i);
    out.cells.push_back(c);
    out.channels.push_back({Kind::H, h, static_cast<std::uint32_t>(g.nodeIndex(i, j, k))});
    out.channels.push_back({Kind::H, h, static_cast<std::uint32_t>(g.nodeIndex(i, j, k - 1))});
  }
  return out;
}

// Whether two channel lists are equal entry for entry (field by field: the structs have padding).
bool sameChannels(const std::vector<PhasorChannel>& a, const std::vector<PhasorChannel>& b) {
  if (a.size() != b.size())
    return false;
  for (std::size_t n = 0; n < a.size(); ++n)
    if (a[n].kind != b[n].kind || a[n].component != b[n].component || a[n].node != b[n].node)
      return false;
  return true;
}

// Whether two plans are equal element for element, every double compared exactly.
bool samePlan(const NtffPlan& a, const NtffPlan& b) {
  if (!sameChannels(a.channels, b.channels) || a.elements.size() != b.elements.size() ||
      a.flux.size() != b.flux.size() || a.centre != b.centre)
    return false;
  for (std::size_t n = 0; n < a.elements.size(); ++n) {
    const NtffElement &x = a.elements[n], &y = b.elements[n];
    if (x.type != y.type || x.axis != y.axis || x.pos != y.pos || x.weight != y.weight || x.sign != y.sign ||
        x.chanA != y.chanA || x.chanB != y.chanB)
      return false;
  }
  for (std::size_t n = 0; n < a.flux.size(); ++n) {
    const NtffFluxTerm &x = a.flux[n], &y = b.flux[n];
    if (x.sign != y.sign || x.weight != y.weight || x.chanE != y.chanE || x.chanHa != y.chanHa ||
        x.chanHb != y.chanHb)
      return false;
  }
  return true;
}

// Whether two current lists are equal cell for cell and channel for channel, every double compared exactly.
bool sameCurrentList(const SurfaceCurrentList& a, const SurfaceCurrentList& b) {
  if (!sameChannels(a.channels, b.channels) || a.cells.size() != b.cells.size())
    return false;
  for (std::size_t n = 0; n < a.cells.size(); ++n) {
    const SurfaceCurrentCell &x = a.cells[n], &y = b.cells[n];
    if (x.direction != y.direction || x.i != y.i || x.j != y.j || x.k != y.k ||
        x.crossWidth != y.crossWidth || x.lengthAlong != y.lengthAlong)
      return false;
  }
  return true;
}

// A graded grid with n[a] cells per axis whose sizes vary at random between 0.5 and 2 mm (fixed seed).
Grid gradedGrid(std::array<std::size_t, 3> n, std::mt19937& rng) {
  std::uniform_real_distribution<double> size(0.5e-3, 2e-3);
  std::array<std::vector<double>, 3> edges;
  for (std::size_t a = 0; a < 3; ++a) {
    edges[a].push_back(0.0);
    for (std::size_t c = 0; c < n[a]; ++c)
      edges[a].push_back(edges[a].back() + size(rng));
  }
  return Grid(edges);
}

// Seconds since t0.
double since(std::chrono::steady_clock::time_point t0) {
  return std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
}

} // namespace

SCENARIO("The far-field box plan and its channel count are those of the map-based build", "[ntff][plan]") {
  GIVEN("graded and uniform grids with boxes of every shape: cubes, flat and long boxes, and boxes only one "
        "cell thick on an axis (where the H planes of opposite faces coincide)") {
    std::mt19937 rng(20261226);
    struct Case {
      Grid grid;
      std::array<std::size_t, 3> lo, hi;
    };
    std::vector<Case> cases;
    const Grid cube = Grid::uniform({16, 16, 16}, {0.016, 0.016, 0.016});
    cases.push_back({cube, {3, 3, 3}, {12, 12, 12}});
    cases.push_back({cube, {1, 1, 1}, {14, 14, 14}}); // the extremes makeNtffPlan allows
    cases.push_back({cube, {4, 5, 6}, {5, 6, 7}});    // one cell on every axis
    cases.push_back({cube, {2, 7, 3}, {13, 8, 11}});  // one cell in y only
    for (int n = 0; n < 40; ++n) {
      std::uniform_int_distribution<std::size_t> cells(3, 14);
      const std::array<std::size_t, 3> dims{cells(rng), cells(rng), cells(rng)};
      Case c{gradedGrid(dims, rng), {}, {}};
      for (std::size_t a = 0; a < 3; ++a) {
        // 1 <= lo < hi <= dims - 1: the H plane below lo and the node plane hi both exist
        std::uniform_int_distribution<std::size_t> low(1, dims[a] - 2);
        c.lo[a] = low(rng);
        std::uniform_int_distribution<std::size_t> high(c.lo[a] + 1, dims[a] - 1);
        c.hi[a] = high(rng);
      }
      cases.push_back(c);
    }
    WHEN("each plan is built both ways and counted") {
      THEN("the channels, elements and flux terms are equal one for one, in the same order, and the count "
           "equals the reference plan's number of channels") {
        for (const Case& c : cases) {
          INFO("lo " << c.lo[0] << " " << c.lo[1] << " " << c.lo[2] << ", hi " << c.hi[0] << " " << c.hi[1]
                     << " " << c.hi[2]);
          const NtffPlan ref = referencePlan(c.grid, c.lo, c.hi);
          REQUIRE(samePlan(makeNtffPlan(c.grid, c.lo, c.hi), ref));
          REQUIRE(ntffChannelCount(c.lo, c.hi) == ref.channels.size());
        }
      }
    }
  }
}

SCENARIO("A large far-field box plan is built in time proportional to its size, allocated once",
         "[ntff][plan]") {
  GIVEN("a 160 x 160 x 40 box (462 228 channels, 310 080 elements; measured in a release build: 5 to 7 ms, "
        "against 78 to 81 ms for the reference build with a std::map)") {
    const Grid g = Grid::uniform({170, 170, 50}, {0.17, 0.17, 0.05});
    const std::array<std::size_t, 3> lo{5, 5, 5}, hi{165, 165, 45};
    WHEN("the plan is built and counted") {
      const auto t0 = std::chrono::steady_clock::now();
      const NtffPlan plan = makeNtffPlan(g, lo, hi);
      const double seconds = since(t0);
      const auto t1 = std::chrono::steady_clock::now();
      const std::size_t count = ntffChannelCount(lo, hi);
      const double countSeconds = since(t1);
      THEN("the build takes under 3 s even under the sanitizers, and every vector was allocated to its final "
           "size at once (no growth, no slack)") {
        REQUIRE(seconds < 3.0);
        REQUIRE(plan.channels.capacity() == plan.channels.size());
        REQUIRE(plan.elements.capacity() == plan.elements.size());
        REQUIRE(plan.flux.capacity() == plan.flux.size());
      }
      AND_THEN(
          "the count equals the plan's channels and takes under 0.5 s (it does not visit the samples: "
          "microseconds in a release build; the ceiling leaves room for sanitizers on a loaded machine)") {
        REQUIRE(count == plan.channels.size());
        REQUIRE(countSeconds < 0.5);
      }
    }
  }
}

SCENARIO("The surface-current list and its channel count are those of the set-based build",
         "[surface][plan]") {
  GIVEN("random forced edges on graded grids (x, y and z, walls and the grid's last nodes included, some "
        "repeated), sorted as the voxelizer leaves them and in random order") {
    struct Case {
      Grid grid;
      std::vector<PecEdge> edges, sorted;
    };
    std::vector<Case> cases;
    std::mt19937 rng(1226);
    for (int n = 0; n < 30; ++n) {
      std::uniform_int_distribution<std::size_t> cells(2, 12);
      Case c{gradedGrid({cells(rng), cells(rng), cells(rng)}, rng), {}, {}};
      std::uniform_int_distribution<std::size_t> node(0, c.grid.nodeCount() - 1), axis(0, 2);
      const std::size_t count = c.grid.nodeCount() / 2;
      for (std::size_t e = 0; e < count; ++e)
        c.edges.push_back({static_cast<Axis>(axis(rng)), node(rng)});
      c.sorted = c.edges;
      std::ranges::sort(c.sorted, pecEdgeLess);
      cases.push_back(c);
    }
    WHEN("each list is built both ways and counted") {
      THEN(
          "the cells and channels are equal one for one, in the order of the edges, and the count equals the "
          "reference's channels") {
        for (const Case& c : cases)
          for (const auto* list : {&c.edges, &c.sorted}) {
            const SurfaceCurrentList ref = referenceCurrentList(c.grid, *list);
            REQUIRE(!ref.cells.empty());
            REQUIRE(sameCurrentList(surfaceCurrentList(c.grid, *list), ref));
            REQUIRE(surfaceCurrentChannelCount(c.grid, *list) == ref.channels.size());
          }
      }
    }
  }
}

SCENARIO("A large surface-current list is built in time proportional to its edges, allocated once",
         "[surface][plan]") {
  GIVEN("two full 300 x 300 sheets of forced x and y edges and the vias between them (about 0.36 M edges), "
        "sorted as the voxelizer leaves them") {
    const Grid g = Grid::uniform({300, 300, 10}, {0.3, 0.3, 0.01});
    std::vector<PecEdge> edges;
    for (std::size_t k : {3, 6})
      for (std::size_t j = 0; j <= 300; ++j)
        for (std::size_t i = 0; i <= 300; ++i) {
          if (i < 300)
            edges.push_back({X, g.nodeIndex(i, j, k)});
          if (j < 300)
            edges.push_back({Y, g.nodeIndex(i, j, k)});
        }
    for (std::size_t j = 0; j <= 300; j += 10)
      for (std::size_t i = 0; i <= 300; i += 10)
        for (std::size_t k = 3; k < 6; ++k)
          edges.push_back({Z, g.nodeIndex(i, j, k)});
    std::ranges::sort(edges, pecEdgeLess);
    WHEN("the list is built") {
      const auto t0 = std::chrono::steady_clock::now();
      const SurfaceCurrentList list = surfaceCurrentList(g, edges);
      const double seconds = since(t0);
      THEN("it takes under 3 s even under the sanitizers, has a cell per sheet edge, and both vectors were "
           "allocated to their final size at once") {
        REQUIRE(seconds < 3.0);
        REQUIRE(list.cells.size() == 2 * (300 * 301 + 300 * 300)); // x edges to j = 300, y edges to i = 299
        REQUIRE(list.channels.size() == 2 * list.cells.size());
        REQUIRE(list.cells.capacity() == list.cells.size());
        REQUIRE(list.channels.capacity() == list.channels.size());
      }
    }
  }
}
