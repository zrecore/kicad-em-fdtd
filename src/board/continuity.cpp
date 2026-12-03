#include "board/continuity.hpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <functional>
#include <map>
#include <numeric>
#include <set>
#include <string>
#include <tuple>
#include <utility>

#include "board/geometry.hpp"
#include "board/parts.hpp"

namespace board {
namespace {

constexpr double kTouch =
    1e-7; // metres: closer than this is touching, the same as the voxelizer's inside test

// An axis-aligned box, metres.
struct Box {
  double x0 = 1e300, y0 = 1e300, x1 = -1e300, y1 = -1e300;
  // Grows the box to hold a point.
  void add(const Point& p) {
    x0 = std::min(x0, p.x), y0 = std::min(y0, p.y), x1 = std::max(x1, p.x), y1 = std::max(y1, p.y);
  }
  // Whether two boxes overlap or come within the touching distance.
  bool meets(const Box& o) const {
    return x0 <= o.x1 + kTouch && o.x0 <= x1 + kTouch && y0 <= o.y1 + kTouch && o.y0 <= y1 + kTouch;
  }
};

// Disjoint sets [Tarjan 1975, doi:10.1145/321879.321884]: path halving, the smaller index is the root.
struct Sets {
  std::vector<std::uint32_t> parent;
  // n sets of one element each.
  explicit Sets(std::size_t n) : parent(n) { std::iota(parent.begin(), parent.end(), 0u); }
  // The set an element is in.
  std::uint32_t find(std::uint32_t a) {
    while (parent[a] != a)
      a = parent[a] = parent[parent[a]];
    return a;
  }
  // Makes one set of two.
  void join(std::uint32_t a, std::uint32_t b) {
    a = find(a), b = find(b);
    if (a != b)
      parent[std::max(a, b)] = std::min(a, b);
  }
};

// The distance from a point to a shape's copper, 0 on it. A hole's border counts as much as the outer one: a
// port may end in a clearance hole, right beside copper whose outer border is 20 mm away.
double distanceToCopper(const CopperShape& c, const Point& p) {
  if (insideShapeOrOn(c, p.x, p.y))
    return 0;
  double d = distanceToRing(c.outer, p.x, p.y);
  for (const Ring& h : c.holes)
    d = std::min(d, distanceToRing(h, p.x, p.y));
  return d;
}

// Twice the signed area of the triangle p, q, r.
double cross(const Point& p, const Point& q, const Point& r) {
  return (q.x - p.x) * (r.y - p.y) - (q.y - p.y) * (r.x - p.x);
}

// Whether two segments cross, or an end of one lies on the other within the touching distance.
bool segmentsMeet(const Point& a, const Point& b, const Point& c, const Point& d) {
  const double p = cross(a, b, c), q = cross(a, b, d), r = cross(c, d, a), t = cross(c, d, b);
  if (((p > 0 && q < 0) || (p < 0 && q > 0)) && ((r > 0 && t < 0) || (r < 0 && t > 0)))
    return true;
  return distanceToSegment(a, b, c.x, c.y) <= kTouch || distanceToSegment(a, b, d.x, d.y) <= kTouch ||
         distanceToSegment(c, d, a.x, a.y) <= kTouch || distanceToSegment(c, d, b.x, b.y) <= kTouch;
}

// The border segments of a shape (holes included) that come near a box.
void segmentsNear(const CopperShape& s, const Box& box, std::vector<std::pair<Point, Point>>& out) {
  auto ring = [&](const Ring& r) {
    for (std::size_t a = 0, b = r.size() - 1; a < r.size(); b = a++) {
      Box e;
      e.add(r[a]), e.add(r[b]);
      if (e.meets(box))
        out.emplace_back(r[a], r[b]);
    }
  };
  ring(s.outer);
  for (const Ring& h : s.holes)
    ring(h);
}

// Whether two shapes of one layer overlap or touch: their borders meet, or one lies wholly inside the other
// (then any one of its corners is inside; a shape inside a hole of the other has its corners outside the
// copper).
bool shapesMeet(const CopperShape& a, const Box& boxA, const CopperShape& b, const Box& boxB) {
  std::vector<std::pair<Point, Point>> ea, eb;
  segmentsNear(a, boxB, ea);
  segmentsNear(b, boxA, eb);
  for (const auto& [p, q] : ea) {
    Box e;
    e.add(p), e.add(q);
    for (const auto& [u, v] : eb) {
      Box f;
      f.add(u), f.add(v);
      if (e.meets(f) && segmentsMeet(p, q, u, v))
        return true;
    }
  }
  return insideShapeOrOn(b, a.outer[0].x, a.outer[0].y) || insideShapeOrOn(a, b.outer[0].x, b.outer[0].y);
}

} // namespace

Pieces boardPieces(const Snapshot& s, const Selection& sel) {
  const std::size_t shapes = s.copper.size(), vias = s.vias.size();
  Sets sets(shapes + vias);
  std::vector<bool> in(shapes + vias, false);
  std::vector<Box> box(shapes);
  std::map<std::string, std::vector<std::uint32_t>> onLayer; // sorted by the box's left edge
  for (std::size_t n = 0; n < shapes; ++n) {
    const CopperShape& c = s.copper[n];
    if (!sel.includes(c.owner) || !sel.netIncluded(c.net) || c.outer.size() < 3)
      continue;
    in[n] = true;
    for (const Point& p : c.outer)
      box[n].add(p);
    onLayer[c.layer].push_back(static_cast<std::uint32_t>(n));
  }
  for (auto& [layer, list] : onLayer) {
    std::ranges::sort(list, [&](std::uint32_t a, std::uint32_t b) { return box[a].x0 < box[b].x0; });
    for (std::size_t a = 0; a < list.size(); ++a)
      for (std::size_t b = a + 1; b < list.size() && box[list[b]].x0 <= box[list[a]].x1 + kTouch;
           ++b) // a sweep along x
        if (box[list[a]].meets(box[list[b]]) && sets.find(list[a]) != sets.find(list[b]) &&
            shapesMeet(s.copper[list[a]], box[list[a]], s.copper[list[b]], box[list[b]]))
          sets.join(list[a], list[b]);
  }
  std::map<std::string, int> copperOrder; // copper layers from top to bottom
  for (const Layer& l : s.stackup)
    if (l.copper)
      copperOrder.emplace(l.name, static_cast<int>(copperOrder.size()));
  // Copper layers from top to bottom by position: a via's span is a range of these, an empty name the whole
  // stack.
  auto order = [&](const std::string& name, int otherwise) {
    const auto it = copperOrder.find(name);
    return it == copperOrder.end() ? otherwise : it->second;
  };
  for (std::size_t n = 0; n < vias; ++n) {
    const Via& v = s.vias[n];
    if (!sel.includes(v.owner) || !sel.netIncluded(v.net))
      continue;
    in[shapes + n] = true;
    const double r = 0.5 * v.diameter;
    const int from = order(v.from, 0), to = order(v.to, static_cast<int>(copperOrder.size()) - 1);
    Box at;
    at.add({v.x - r, v.y - r}), at.add({v.x + r, v.y + r});
    for (const auto& [layer, list] : onLayer) {
      const int l = order(layer, -1);
      if (l < std::min(from, to) || l > std::max(from, to))
        continue;
      for (const std::uint32_t c : list) {
        if (box[c].x0 > at.x1 + kTouch)
          break; // sorted by the left edge: none of the rest reaches this via
        if (!box[c].meets(at))
          continue;
        const CopperShape& shape = s.copper[c];
        if (distanceToCopper(shape, {v.x, v.y}) <= r + kTouch)
          sets.join(static_cast<std::uint32_t>(shapes + n), c);
      }
    }
  }
  Pieces out{std::vector<int>(shapes, -1), std::vector<int>(vias, -1), 0};
  std::map<std::uint32_t, int> number;
  for (std::size_t n = 0; n < shapes + vias; ++n)
    if (in[n]) {
      const int k = number.emplace(sets.find(static_cast<std::uint32_t>(n)), static_cast<int>(number.size()))
                        .first->second;
      (n < shapes ? out.ofShape[n] : out.ofVia[n - shapes]) = k;
    }
  out.count = static_cast<int>(number.size());
  return out;
}

namespace {

// printf into a string.
template <class... A> std::string text(const char* format, A... args) {
  char buf[400];
  std::snprintf(buf, sizeof buf, format, args...);
  return buf;
}

// The longer side of a box, 0 for an empty one.
double extent(const Box& b) {
  return b.x1 < b.x0 ? 0 : std::max(b.x1 - b.x0, b.y1 - b.y0);
}

// The distance from a point to a box, 0 inside.
double distanceTo(const Box& b, const Point& p) {
  return std::hypot(std::max({b.x0 - p.x, 0.0, p.x - b.x1}), std::max({b.y0 - p.y, 0.0, p.y - b.y1}));
}

// Copper area of a shape, square metres.
double area(const CopperShape& c) {
  auto ring = [](const Ring& r) {
    double a = 0;
    for (std::size_t n = 0, p = r.size() - 1; n < r.size(); p = n++)
      a += r[p].x * r[n].y - r[n].x * r[p].y;
    return std::abs(a) / 2;
  };
  double a = ring(c.outer);
  for (const Ring& h : c.holes)
    a -= ring(h);
  return a;
}

// What a reader can find on the board: the net and the layer, or the shape's number when there are no nets
// (Gerbers).
std::string label(const Snapshot& s, std::size_t item) {
  if (item >= s.copper.size()) {
    const Via& v = s.vias[item - s.copper.size()];
    return "via" +
           (v.net.empty() ? text(" at (%.2f, %.2f) mm", v.x * 1e3, v.y * 1e3) : " of net '" + v.net + "'");
  }
  const CopperShape& c = s.copper[item];
  return (c.net.empty() ? text("shape %zu", item) : "net '" + c.net + "'") + " on " + c.layer;
}

// The distance on the board plane between the outlines of two items (a via is a point less its radius), never
// below 0.
double itemDistance(const Snapshot& s, std::size_t a, std::size_t b) {
  const std::size_t n = s.copper.size();
  if (a >= n && b >= n) {
    const Via &u = s.vias[a - n], &v = s.vias[b - n];
    return std::max(0.0, std::hypot(u.x - v.x, u.y - v.y) - 0.5 * (u.diameter + v.diameter));
  }
  if (a >= n)
    std::swap(a, b);
  if (b >= n) {
    const Via& v = s.vias[b - n];
    return std::max(0.0, distanceToCopper(s.copper[a], {v.x, v.y}) - 0.5 * v.diameter);
  }
  double best = 1e300;
  auto corners = [&](const CopperShape& from, const CopperShape& to) {
    for (const Point& p : from.outer)
      best = std::min(best, distanceToCopper(to, p));
    for (const Ring& h : from.holes)
      for (const Point& p : h)
        best = std::min(best, distanceToCopper(to, p));
  };
  corners(s.copper[a], s.copper[b]);
  corners(s.copper[b], s.copper[a]);
  return best;
}

// One line of a list and what it is ranked by (see `score`).
struct Line {
  double rank;
  std::function<std::string()>
      text; // made only for the lines that are shown: a distance between two shapes costs thousands of steps
};

// Adds the lines of one kind, the highest rank first: at most `shown` of them (0: all), the last of which
// counts the rest. 3 by default (out/validation/sanity/EXPECTED.md: 12 lines in all).
void addRanked(std::vector<std::string>& out, std::vector<Line> lines, std::size_t shown) {
  std::ranges::stable_sort(lines, [](const Line& a, const Line& b) { return a.rank > b.rank; });
  const std::size_t limit = shown == 0 ? lines.size() : shown;
  for (std::size_t n = 0; n < lines.size() && n < limit; ++n)
    out.push_back(lines[n].text());
  if (lines.size() > limit)
    out.back() += text(" (and %zu more)", lines.size() - limit);
}

// How much a fault matters, about the angle it subtends at the nearest port: its size over its distance.
// `offset` keeps the ones at the port finite. Length alone put traces 60 mm away before a plate 3 mm from the
// feed (the TI board, 2026-11-29).
double score(double size, double distance, double offset) {
  return size / (distance + std::max(offset, 1e-4));
}

// A node of the mesh that copper touches, in metres on the board.
struct Spot {
  double x, y, z;
  int layer = -1; // the copper layer (an index of the stackup), -1 for a via's column
};

// Where two parts of a broken conductor almost meet.
struct Meeting {
  Spot at{};
  double gap = 1e300;
};

// The two spots, one of each list, that are nearest to each other. Only spots of one layer are compared,
// unless the lists share none: else the answer is the plane below, a dielectric's thickness away, where
// nothing is wrong (the nRF52840 board, 2026-11-30: "0.07 mm"). Both lists are sorted by x; only candidates
// nearer in x than the best so far are measured.
Meeting nearest(std::vector<Spot> a, std::vector<Spot> b) {
  auto byX = [](const Spot& p, const Spot& q) { return p.x < q.x; };
  std::ranges::sort(a, byX);
  std::ranges::sort(b, byX);
  Meeting best;
  for (const bool sameLayer : {true, false}) {
    for (const Spot& p : a) {
      const auto mid = std::ranges::lower_bound(b, p, byX);
      auto look = [&](const Spot& q) {
        if (sameLayer && (p.layer != q.layer || p.layer < 0))
          return;
        const double d = std::hypot(p.x - q.x, p.y - q.y, p.z - q.z);
        if (d < best.gap)
          best = {{(p.x + q.x) / 2, (p.y + q.y) / 2, 0}, d};
      };
      for (auto q = mid; q != b.end() && q->x - p.x < best.gap; ++q)
        look(*q);
      for (auto q = mid; q != b.begin() && p.x - std::prev(q)->x < best.gap; --q)
        look(*std::prev(q));
    }
    if (best.gap < 1e299)
      break;
  }
  return best;
}

// One port terminal: the piece of copper it stands on and that copper's net, -1 and "" if there is none
// within 0.5 mm.
struct Terminal {
  int piece = -1;
  std::string net;
};

// The copper under a point of a layer: the shape that holds it, or the nearest one within 0.5 mm (a port's
// end may lie a rounding away from the copper's edge).
Terminal terminalAt(const Snapshot& s, const Pieces& p, const std::string& layer, const Point& at) {
  double best = 0.5e-3;
  Terminal t;
  for (std::size_t n = 0; n < s.copper.size(); ++n) {
    const CopperShape& c = s.copper[n];
    if (p.ofShape[n] < 0 || c.layer != layer)
      continue;
    const double d = distanceToCopper(c, at);
    if (d < best || (d == 0 && t.piece < 0))
      best = d, t = {p.ofShape[n], c.net};
  }
  return t;
}

} // namespace

std::vector<std::string> continuityNotes(const Snapshot& s, const Selection& sel, const ContinuityPlan& plan,
                                         const MeshCopper& mesh, std::vector<MeshBridge>* all) {
  std::vector<std::string> out;
  if (plan.minExtent <= 0 && plan.floatExtent <= 0)
    return out;
  const Pieces p = boardPieces(s, sel);
  const std::size_t shapes = s.copper.size();
  std::vector<Box> box(static_cast<std::size_t>(p.count));
  std::vector<double> size(static_cast<std::size_t>(p.count), 0);
  for (std::size_t n = 0; n < shapes; ++n)
    if (const int k = p.ofShape[n]; k >= 0) {
      for (const Point& q : s.copper[n].outer)
        box[static_cast<std::size_t>(k)].add(q);
      size[static_cast<std::size_t>(k)] += area(s.copper[n]);
    }
  std::vector<double> areaOf(
      shapes); // once: it costs a pass over the corners, and is asked for at every edge
  for (std::size_t n = 0; n < shapes; ++n)
    areaOf[n] = area(s.copper[n]);
  std::vector<std::size_t> biggest(static_cast<std::size_t>(p.count),
                                   shapes); // each piece's largest shape, its name
  for (std::size_t n = 0; n < shapes; ++n)
    if (const int k = p.ofShape[n]; k >= 0)
      if (std::size_t& b = biggest[static_cast<std::size_t>(k)]; b == shapes || areaOf[n] > areaOf[b])
        b = n;
  // The distance from a box to the nearest port; 0 without ports, then size alone ranks.
  auto portDistance = [&](const Box& b) {
    double d = s.ports.empty() ? 0 : 1e300;
    for (const PortDef& port : s.ports)
      d = std::min({d, distanceTo(b, port.a), distanceTo(b, port.b)});
    return d;
  };
  auto pointBox = [](double x, double y) {
    Box b;
    b.add({x, y});
    return b;
  };
  auto pieceOf = [&](std::uint32_t item) { return item < shapes ? p.ofShape[item] : p.ofVia[item - shapes]; };

  if (plan.minExtent > 0) {
    const fdtd::Grid& g = mesh.grid;
    const std::uint64_t nx = g.nodes(fdtd::X), nxy = nx * g.nodes(fdtd::Y);
    const std::uint64_t step[3] = {1, nx, nxy};
    auto spot = [&](std::uint64_t node) {
      return Spot{g.edge(fdtd::X, node % nx) + mesh.originX,
                  g.edge(fdtd::Y, node / nx % g.nodes(fdtd::Y)) + mesh.originY, g.edge(fdtd::Z, node / nxy)};
    };
    // Only the nodes copper touches take part: the memory follows the copper, not the grid.
    std::vector<std::uint64_t> nodes;
    nodes.reserve(2 * mesh.tags.size());
    for (const CopperTag& t : mesh.tags)
      nodes.push_back(t.edge / 3), nodes.push_back(t.edge / 3 + step[t.edge % 3]);
    std::ranges::sort(nodes);
    nodes.erase(std::ranges::unique(nodes).begin(), nodes.end());
    // Each edge's two nodes by number: looked up once, three passes use them.
    std::vector<std::array<std::uint32_t, 2>> ends(mesh.tags.size());
    for (std::size_t e = 0; e < mesh.tags.size(); ++e)
      for (const int end : {0, 1}) {
        const std::uint64_t node = mesh.tags[e].edge / 3 + (end ? step[mesh.tags[e].edge % 3] : 0);
        ends[e][end] = static_cast<std::uint32_t>(std::ranges::lower_bound(nodes, node) - nodes.begin());
      }
    const std::set<std::uint64_t> opened(mesh.opened.begin(), mesh.opened.end());
    Sets joined(nodes.size());     // with the edges a port opened: what the copper alone makes one conductor
    Sets conducting(nodes.size()); // without them: the conductors of the model
    for (std::size_t e = 0; e < mesh.tags.size(); ++e) {
      joined.join(ends[e][0], ends[e][1]);
      if (!opened.count(mesh.tags[e].edge))
        conducting.join(ends[e][0], ends[e][1]);
    }
    // A bridge: a node that two pieces of the board both touch, by edges that conduct. Kept per conductor of
    // the model, with the touching place nearest to a port.
    std::vector<std::int64_t> owner(nodes.size(), -1); // the first item seen at each node
    struct Bridge {
      std::uint32_t a = 0, b = 0;
      std::uint64_t node = 0;
      std::size_t count = 0;
      double distance = 0; // from the node to the nearest port
    };
    std::map<std::tuple<int, int, std::uint32_t>, Bridge> bridges; // two pieces and the conductor
    std::map<std::pair<int, std::uint32_t>, std::size_t>
        name; // (piece, conductor), its largest shape there: what names it
    std::map<std::pair<int, std::uint32_t>, Box> reach; // (piece, conductor) and how far it reaches
    std::pair<int, std::uint32_t> last{
        -1, 0}; // edges come shape by shape: the same entry of the maps, over and over
    Box* lastReach = nullptr;
    std::size_t* lastName = nullptr;
    for (std::size_t e = 0; e < mesh.tags.size(); ++e) {
      const CopperTag& t = mesh.tags[e];
      if (opened.count(t.edge))
        continue;
      const int k = pieceOf(t.item);
      for (const std::uint32_t n : ends[e]) {
        const Spot q = spot(nodes[n]);
        const std::pair key{k, conducting.find(n)};
        if (!lastReach || key != last) {
          last = key, lastReach = &reach[key], lastName = nullptr;
        }
        lastReach->add({q.x, q.y});
        if (t.item < shapes) {
          if (!lastName)
            lastName = &name.emplace(key, t.item).first->second;
          if (areaOf[t.item] > areaOf[*lastName])
            *lastName = t.item;
        }
        if (owner[n] < 0) {
          owner[n] = t.item;
          continue;
        }
        const int other = pieceOf(static_cast<std::uint32_t>(owner[n]));
        if (other == k)
          continue;
        Bridge& w = bridges[{std::min(k, other), std::max(k, other), key.second}];
        const double d = portDistance(pointBox(q.x, q.y));
        if (w.count++ == 0 || d < w.distance)
          w = {static_cast<std::uint32_t>(owner[n]), t.item, nodes[n], w.count, d};
      }
    }
    // A break: one piece of the board whose nodes fall into several sets of the mesh, each long enough to
    // matter.
    struct Part {
      Box box;
      std::vector<std::pair<std::uint32_t, int>> at; // a node and the layer of the copper that made it
    };
    // Piece, mesh set: by the copper that made each edge and not by node, because a node may belong to two
    // pieces (a thin trace whose every node a pour also touches would vanish from its own piece).
    std::map<int, std::map<std::uint32_t, Part>> parts;
    std::pair<int, std::uint32_t> lastKey{-1, 0};
    Part* lastPart = nullptr;
    auto partOf = [&](int piece, std::uint32_t root) -> Part& {
      if (!lastPart || lastKey != std::pair{piece, root})
        lastKey = {piece, root}, lastPart = &parts[piece][root];
      return *lastPart;
    };
    for (std::size_t e = 0; e < mesh.tags.size(); ++e)
      for (const std::uint32_t n : ends[e]) {
        const Spot q = spot(nodes[n]);
        partOf(pieceOf(mesh.tags[e].item), joined.find(n)).box.add({q.x, q.y});
      }
    std::map<std::string, int> layerIndex;
    for (std::size_t l = 0; l < s.stackup.size(); ++l)
      layerIndex.emplace(s.stackup[l].name, static_cast<int>(l));
    auto layerOf = [&](std::uint32_t item) { return item < shapes ? layerIndex[s.copper[item].layer] : -1; };
    std::set<int>
        broken; // only for these are the nodes of each part collected: they are what a place is found from
    for (const auto& [piece, sets] : parts)
      if (std::count_if(sets.begin(), sets.end(),
                        [&](const auto& part) { return extent(part.second.box) >= plan.minExtent; }) > 1)
        broken.insert(piece);
    for (std::size_t e = 0; e < mesh.tags.size(); ++e)
      if (const int piece = pieceOf(mesh.tags[e].item); broken.count(piece))
        for (const std::uint32_t n : ends[e])
          partOf(piece, joined.find(n)).at.emplace_back(n, layerOf(mesh.tags[e].item));
    for (const int piece : broken)
      for (auto& [root, part] : parts[piece]) {
        std::ranges::sort(part.at);
        part.at.erase(std::ranges::unique(part.at).begin(), part.at.end());
      }
    std::vector<Line> breaks;
    std::map<int, std::pair<Point, double>>
        places; // where each broken piece was said to be broken, and the gap there
    for (auto& [piece, sets] : parts) {
      std::vector<Part*> big;
      for (auto& [root, part] : sets)
        if (extent(part.box) >= plan.minExtent)
          big.push_back(&part);
      if (big.size() < 2)
        continue;
      // Stable, and the list came from a map: parts of the same size keep their order, so the same board
      // names the same place on every run (a sort of pointers would break ties by address).
      std::ranges::stable_sort(big, [](const Part* a, const Part* b) { return a->at.size() > b->at.size(); });
      auto spots = [&](const Part& part) {
        std::vector<Spot> v;
        v.reserve(part.at.size());
        for (const auto& [n, layer] : part.at) {
          v.push_back(spot(nodes[n]));
          v.back().layer = layer;
        }
        return v;
      };
      const Meeting meet = nearest(spots(*big[1]), spots(*big[0]));
      const Spot at = meet.at;
      const double gap = meet.gap;
      std::size_t item = biggest[static_cast<std::size_t>(
          piece)]; // the piece's largest shape, unless another holds the place
      for (std::size_t n = 0; n < shapes; ++n)
        if (p.ofShape[n] == piece && insideShapeOrOn(s.copper[n], at.x, at.y)) {
          item = n;
          break;
        }
      if (item == shapes)
        continue; // vias alone
      places[piece] = {{at.x, at.y}, gap};
      breaks.push_back(
          {score(extent(big[1]->box), portDistance(pointBox(at.x, at.y)), plan.floatExtent), [=, &s] {
             return text("CHECK break: copper of %s is one conductor on the board but %zu in the "
                         "model, near (%.2f, %.2f) mm: "
                         "the grid loses %.2f mm of it there; refine there (--refine)",
                         label(s, item).c_str(), big.size(), at.x * 1e3, at.y * 1e3, gap * 1e3);
           }});
    }
    // Copper that is not in the model, or only in bits: a trace between two grid lines makes no edge at all,
    // so it is in no part above, and one whose body is lost between two short end pads leaves nothing long
    // enough to be a part. Each shape's longest connected part is compared with the shape. Two cells are
    // allowed for where its ends fall on the grid.
    std::vector<std::vector<std::size_t>> own(shapes); // each shape's edges
    for (std::size_t e = 0; e < mesh.tags.size(); ++e)
      if (mesh.tags[e].item < shapes)
        own[mesh.tags[e].item].push_back(e);
    // The length of a shape's longest part, joined by its own edges alone: two end pads that both touch the
    // ground are one conductor through the ground, and the trace between them is still missing (TI's board,
    // shape 352). 0: no edge, or only upright ones inside solid copper.
    auto longest = [&](std::size_t n) {
      std::vector<std::uint32_t> mine;
      for (const std::size_t e : own[n])
        mine.insert(mine.end(), ends[e].begin(), ends[e].end());
      std::ranges::sort(mine);
      mine.erase(std::ranges::unique(mine).begin(), mine.end());
      auto at = [&](std::uint32_t node) {
        return static_cast<std::uint32_t>(std::ranges::lower_bound(mine, node) - mine.begin());
      };
      Sets sets(mine.size());
      for (const std::size_t e : own[n])
        sets.join(at(ends[e][0]), at(ends[e][1]));
      std::map<std::uint32_t, Box> boxes;
      for (const std::size_t e : own[n])
        for (const std::uint32_t node : ends[e]) {
          const Spot q = spot(nodes[node]);
          boxes[sets.find(at(node))].add({q.x, q.y});
        }
      double most = 0;
      for (const auto& [root, b] : boxes)
        most = std::max(most, extent(b));
      return most;
    };
    // The largest cell along an axis where a shape lies.
    auto cellAt = [&](fdtd::Axis axis, double lo, double hi, double origin) {
      double c = 0;
      for (std::size_t i = 0; i < g.cells(axis); ++i)
        if (g.edge(axis, i + 1) + origin >= lo && g.edge(axis, i) + origin <= hi)
          c = std::max(c, g.cellSize(axis, i));
      return c;
    };
    for (std::size_t n = 0; n < shapes; ++n) {
      if (p.ofShape[n] < 0)
        continue;
      Box b;
      for (const Point& q : s.copper[n].outer)
        b.add(q);
      const double length = extent(b);
      if (length < plan.minExtent)
        continue;
      const double most = longest(n);
      const bool alongX = b.x1 - b.x0 >= b.y1 - b.y0;
      if (most > 0 &&
          length - most < plan.minExtent + 2 * (alongX ? cellAt(fdtd::X, b.x0, b.x1, mesh.originX)
                                                       : cellAt(fdtd::Y, b.y0, b.y1, mesh.originY)))
        continue;
      // A lost neck is what breaks its piece: when the break was placed on this shape, it is one fault and
      // has its line.
      if (const auto it = places.find(p.ofShape[n]);
          it != places.end() && distanceTo(b, it->second.first) <= it->second.second)
        continue;
      const bool none = most <= 0;
      breaks.push_back(
          {score(length, portDistance(b), plan.floatExtent), [=, &s] {
             const std::string what = text(
                 "CHECK break: copper of %s, %.2f x %.2f mm near (%.2f, %.2f) mm, is ", label(s, n).c_str(),
                 (b.x1 - b.x0) * 1e3, (b.y1 - b.y0) * 1e3, (b.x0 + b.x1) * 5e2, (b.y0 + b.y1) * 5e2);
             return none ? what + "not in the model: no grid line runs through it; refine there (--refine)"
                         : what + text("in the model with only %.2f mm of it in one part: the grid lines "
                                       "miss the rest; refine there (--refine)",
                                       most * 1e3);
           }});
    }
    addRanked(out, std::move(breaks), plan.shown);
    std::vector<Line> found;
    // The chain of contacts follows the mesh, never the pieces: a piece the grid has broken is in several
    // conductors, and joining through it would join what is apart (the TI board at 42 cells per wavelength).
    // Every part of a piece that is long enough is reported for the conductor it is in, with the largest
    // piece of that conductor as what it is joined to.
    std::map<std::uint32_t, int> anchor; // conductor, the piece with the largest shape in it
    for (const auto& [key, n] : name) {
      const auto [it, added] = anchor.emplace(key.second, key.first);
      if (!added && areaOf[n] > areaOf[name[{it->second, key.second}]])
        it->second = key.first;
    }
    // Each part's contact: one with the anchor if it has any, else the one nearest to a port.
    struct Contact {
      const Bridge* bridge = nullptr;
      bool direct = false;
    };
    std::map<std::pair<int, std::uint32_t>, Contact> contacts;
    for (const auto& [key, w] : bridges) {
      const auto& [one, two, root] = key;
      for (const int k : {one, two}) {
        const bool direct = (k == one ? two : one) == anchor[root];
        Contact& c = contacts[{k, root}];
        if (!c.bridge || (direct && !c.direct) || (direct == c.direct && w.distance < c.bridge->distance))
          c = {&w, direct};
      }
    }
    for (const auto& [key, c] : contacts) {
      const auto& [k, root] = key;
      const int a = anchor[root];
      const Box& b = reach[key];
      const auto mine = name.find(key), its = name.find({a, root});
      if (k == a || extent(b) < plan.minExtent || mine == name.end() || its == name.end())
        continue; // the anchor itself, too short to matter, or vias alone
      const Bridge* w = c.bridge;
      const Spot q = spot(w->node);
      const double rank = score(extent(b), portDistance(b), plan.floatExtent);
      if (all) // the record costs no distance between outlines, so every one is kept, not only the shown
        all->push_back({mine->second, its->second, pieceOf(w->a) == k ? w->b : w->a, label(s, mine->second),
                        label(s, its->second), q.x, q.y, w->count, extent(b), c.direct, rank});
      found.push_back(
          {rank, [=, &s] {
             return text(
                 "CHECK bridge: %s is joined in the model to %s, which it is apart from on the board%s: "
                 "nearest contact with "
                 "%s, %.2f mm apart on the board, near (%.2f, %.2f) mm (%zu nodes): refine there (--refine)",
                 label(s, mine->second).c_str(), label(s, its->second).c_str(),
                 c.direct ? "" : ", through other copper", label(s, pieceOf(w->a) == k ? w->b : w->a).c_str(),
                 itemDistance(s, w->a, w->b) * 1e3, q.x * 1e3, q.y * 1e3, w->count);
           }});
    }
    addRanked(out, std::move(found), plan.shown);
    if (all) // the notes' order (addRanked's stable sort), so the first three are the shown ones
      std::ranges::stable_sort(*all,
                               [](const MeshBridge& a, const MeshBridge& b) { return a.rank > b.rank; });
  }

  // The port's two conductors, and what of their nets the port does not reach.
  const bool named = std::ranges::any_of(s.copper, [](const CopperShape& c) { return !c.net.empty(); });
  // The fitted two-terminal parts whose value the model uses (a short, R, L or C), each as the two pieces
  // under its pads: behind a matching part is the antenna, behind a capacitor the supply. A part that is
  // open, not fitted or not modeled joins nothing, as in the model.
  std::vector<std::pair<int, int>> links;
  for (const Component& c : s.components) {
    const auto treatment = sel.parts.find(c.ref);
    if (!sel.includes(c.ref) || !isTwoTerminal(c) ||
        modelPart(c, treatment == sel.parts.end() ? PartTreatment{} : treatment->second).kind !=
            PartModel::Kind::Lumped)
      continue;
    int at[2] = {-1, -1};
    for (int side = 0; side < 2; ++side)
      for (std::size_t n = 0; n < shapes && at[side] < 0; ++n)
        if (p.ofShape[n] >= 0 && s.copper[n].layer == c.layer &&
            insideShapeOrOn(s.copper[n], c.pads[side].x, c.pads[side].y))
          at[side] = p.ofShape[n];
    if (at[0] >= 0 && at[1] >= 0)
      links.emplace_back(at[0], at[1]);
  }
  // Everything `from` leads to through the parts, chains to their end, without entering a piece of `stop`.
  auto follow = [&](std::set<int> from, const std::set<int>& stop) {
    for (bool grown = true; grown;) {
      grown = false;
      for (const auto& [one, two] : links)
        for (const auto& [here, there] : {std::pair{one, two}, std::pair{two, one}})
          if (from.count(here) && !stop.count(there) && from.insert(there).second)
            grown = true;
    }
    return from;
  };
  // `reached`: from either terminal, through everything. `signal`: from the first terminal only, stopping at
  // the copper the second one stands on. A cut feed has to be judged by `signal`: an inverted F's antenna is
  // one piece with the ground, so it stays "reached" when the trace that feeds it is cut; and every shunt
  // capacitor leads to the ground as well.
  std::set<int> reached, signal;
  struct Sides {
    std::string port;
    std::set<int> one,
        two; // each terminal's side, followed through the fitted parts up to the other's copper
  };
  std::vector<Sides> sides;
  for (const PortDef& port : s.ports) {
    std::set<int> first, second;
    if (const Terminal t = terminalAt(s, p, port.layer, port.a); t.piece >= 0)
      first.insert(t.piece);
    if (const Terminal t = port.layerB.empty() ? terminalAt(s, p, port.layer, port.b)
                                               : terminalAt(s, p, port.layerB, port.a);
        t.piece >= 0)
      second.insert(t.piece);
    if (!first.empty() && !second.empty() && first != second)
      sides.push_back({port.name, follow(first, second), follow(second, first)});
    signal.merge(follow(first, second));
    reached.insert(first.begin(), first.end());
    reached.insert(second.begin(), second.end());
  }
  reached = follow(reached, {});

  // A part whose inside is not in the model, standing across a port: pads on both of the port's conductors
  // and on no other copper, no modelled body, and not a fitted R, L or C. That is how a chip antenna sits
  // (feed and ground; either pad may feed), and the board file has only its pads: the maker's radiator is
  // inside. Two runs of the example board with such a part showed no antenna and passed every other check
  // (2026-12-02, out/validation/sanity-radiator-20261202). An IC has pads on many other nets; a fitted part
  // is followed.
  {
    std::vector<Line> found;
    for (const Component& c : s.components) {
      if (!sel.includes(c.ref) || c.pads.size() < 2 || sel.bodyOf(c.ref).kind != BodyKind::Ignore)
        continue;
      const auto treatment = sel.parts.find(c.ref);
      if (isTwoTerminal(c) &&
          modelPart(c, treatment == sel.parts.end() ? PartTreatment{} : treatment->second).kind ==
              PartModel::Kind::Lumped)
        continue;
      std::vector<int> under; // the piece under each pad that stands on copper
      for (const ComponentPad& pad : c.pads) {
        int k = -1;
        for (std::size_t n = 0; n < shapes && k < 0; ++n)
          if (p.ofShape[n] >= 0 && s.copper[n].layer == c.layer && insideShapeOrOn(s.copper[n], pad.x, pad.y))
            k = p.ofShape[n];
        if (k >= 0)
          under.push_back(k);
      }
      for (const Sides& side : sides) {
        const bool onOne = std::ranges::any_of(under, [&](int k) { return side.one.count(k) > 0; });
        const bool onTwo = std::ranges::any_of(under, [&](int k) { return side.two.count(k) > 0; });
        const bool onlyThere =
            std::ranges::all_of(under, [&](int k) { return side.one.count(k) || side.two.count(k); });
        if (!onOne || !onTwo || !onlyThere)
          continue;
        const std::string ref = c.ref, value = c.value, port = side.port;
        const std::size_t pads = c.pads.size();
        found.push_back({1.0, [=] {
                           return text(
                               "WARNING: CHECK antenna not in the model: part %s (%s, %zu pads) stands "
                               "across port '%s' and its inside is not modelled: if it is the antenna, "
                               "nothing in the model radiates and S11 stays near 0 dB. A chip "
                               "antenna's radiator is the maker's, not in the board file: model it "
                               "(--body), or expect no antenna",
                               ref.c_str(), value.c_str(), pads, port.c_str());
                         }});
        break;
      }
    }
    addRanked(out, std::move(found), plan.shown);
  }
  std::set<std::string> signalNets;
  for (std::size_t n = 0; n < shapes; ++n)
    if (p.ofShape[n] >= 0 && !s.copper[n].net.empty() && signal.count(p.ofShape[n]))
      signalNets.insert(s.copper[n].net);
  auto joined = [&](const std::string& net, int piece) {
    return (signalNets.count(net) ? signal : reached).count(piece) > 0;
  };
  std::set<std::string> refs;
  for (const Component& c : s.components)
    refs.insert(c.ref);
  std::map<std::string, std::set<int>> netPieces; // the pieces of every net the port reaches, reached or not
  for (std::size_t n = 0; n < shapes; ++n)
    if (p.ofShape[n] >= 0 && !s.copper[n].net.empty() && reached.count(p.ofShape[n]))
      netPieces[s.copper[n].net];
  for (std::size_t n = 0; n < shapes; ++n)
    if (const auto it = netPieces.find(s.copper[n].net); it != netPieces.end() && p.ofShape[n] >= 0)
      it->second.insert(p.ofShape[n]);
  std::set<int> told; // pieces named as a layout break are not named again as floating
  if (plan.minExtent > 0 && !s.ports.empty()) {
    if (!named) {
      out.emplace_back(
          "CHECK not done: layout break (the board has no net names, so the port's net is unknown)");
    } else {
      std::vector<Line> found;
      for (const auto& [net, pieces] : netPieces)
        for (const int k : pieces) {
          if (joined(net, k))
            continue;
          // Only this net's copper of the piece is spoken of: a grounded antenna's piece is also the whole
          // ground.
          Box b;
          std::vector<std::size_t> own;
          std::string pad; // a pad leads somewhere, so copper that holds one matters however short it is
          for (std::size_t n = 0; n < shapes; ++n)
            if (p.ofShape[n] == k && s.copper[n].net == net) {
              own.push_back(n);
              for (const Point& q : s.copper[n].outer)
                b.add(q);
              if (pad.empty() && refs.count(s.copper[n].owner))
                pad = s.copper[n].owner;
            }
          if (pad.empty() && extent(b) < plan.minExtent)
            continue;
          told.insert(k);
          double best =
              1e300; // the place: where this copper comes nearest to the copper of its net that is reached
          Point at{};
          for (const std::size_t n : own)
            for (std::size_t o = 0; o < shapes; ++o)
              if (s.copper[o].net == net && joined(net, p.ofShape[o]) &&
                  s.copper[o].layer == s.copper[n].layer)
                for (const Point& q : s.copper[n].outer)
                  if (const double d = distanceToCopper(s.copper[o], q); d < best)
                    best = d, at = q;
          if (best > 1e299) // none on this layer: say where the copper itself is
            at = {(b.x0 + b.x1) / 2, (b.y0 + b.y1) / 2};
          const std::size_t total = pieces.size();
          const auto has =
              static_cast<std::size_t>(std::ranges::count_if(pieces, [&](int q) { return joined(net, q); }));
          const std::string name = net, at_ = pad.empty() ? "" : " (a pad of " + pad + ")";
          found.push_back({score(extent(b), portDistance(b), plan.floatExtent), [=] {
                             return text("WARNING: CHECK layout break: net '%s' is in %zu pieces and the "
                                         "port reaches %zu of them; a "
                                         "piece of %.1f x %.1f mm%s is not joined, near (%.2f, %.2f) mm%s",
                                         name.c_str(), total, has, (b.x1 - b.x0) * 1e3, (b.y1 - b.y0) * 1e3,
                                         at_.c_str(), at.x * 1e3, at.y * 1e3,
                                         best < 1e299 ? text(" (%.2f mm away)", best * 1e3).c_str() : "");
                           }});
        }
      addRanked(out, std::move(found), plan.shown);
    }
  }
  if (plan.floatExtent > 0 && !s.ports.empty()) {
    // Copper with a pad of a part that is not followed (an IC, a connector, a part with an unknown value) is
    // joined through that part as far as anyone knows: it is counted and not called floating, or every real
    // board would list its signals.
    std::set<std::string> known; // the parts whose state is known: followed, or certainly open
    for (const Component& c : s.components) {
      const auto treatment = sel.parts.find(c.ref);
      if (isTwoTerminal(c) &&
          modelPart(c, treatment == sel.parts.end() ? PartTreatment{} : treatment->second).kind !=
              PartModel::Kind::Unmodelled)
        known.insert(c.ref);
    }
    std::set<int> onPart;
    for (std::size_t n = 0; n < shapes; ++n)
      if (p.ofShape[n] >= 0 && !s.copper[n].owner.empty() && !known.count(s.copper[n].owner))
        onPart.insert(p.ofShape[n]);
    std::vector<Line> found;
    std::size_t notJudged = 0;
    for (int k = 0; k < p.count; ++k) {
      const auto i = static_cast<std::size_t>(k);
      if (reached.count(k) || told.count(k) || extent(box[i]) < plan.floatExtent)
        continue;
      const double d = portDistance(box[i]);
      if (d > plan.floatReach)
        continue;
      if (onPart.count(k)) {
        ++notJudged;
        continue;
      }
      const std::size_t first = biggest[i];
      if (first == shapes)
        continue; // a via alone
      found.push_back({score(std::sqrt(size[i]), d, plan.floatExtent), [=, &s] {
                         return text("CHECK floating: copper of %s, %.1f x %.1f mm (%.0f mm2) near (%.1f, "
                                     "%.1f) mm, joins neither side "
                                     "of the port, %.1f mm from it: a resonator unless a part joins it",
                                     label(s, first).c_str(), (box[i].x1 - box[i].x0) * 1e3,
                                     (box[i].y1 - box[i].y0) * 1e3, size[i] * 1e6,
                                     (box[i].x0 + box[i].x1) * 5e2, (box[i].y0 + box[i].y1) * 5e2, d * 1e3);
                       }});
    }
    addRanked(out, std::move(found), plan.shown);
    if (notJudged > 0)
      out.push_back(text(
          "CHECK not done: floating copper: %zu piece%s near the port %s on an IC, a connector or a part of "
          "unknown value",
          notJudged, notJudged == 1 ? "" : "s", notJudged == 1 ? "ends" : "end"));
  }
  return out;
}

} // namespace board
