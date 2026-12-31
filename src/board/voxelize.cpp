#include "board/voxelize.hpp"

#include "board/continuity.hpp"
#include "board/geometry.hpp"
#include "board/parts.hpp"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <initializer_list>
#include <limits>
#include <map>
#include <numbers>
#include <stdexcept>
#include <string_view>

#include "board/mesh.hpp"
#include "core/units.hpp"

namespace board {
namespace {

using fdtd::Axis;

// A range of indices along one axis, the upper one excluded.
struct Span {
  std::size_t lo = 0, hi = 0;
};

// The nodes of `axis` whose position (in board coordinates: grid plus `origin`) may lie in [lo, hi], with one
// more on each side, never more than `count`. Used to look for a shape only inside its own bounding box: a
// search of the whole grid for every shape costs shapes x nodes x corners, and a board with a few thousand
// pads then takes minutes to prepare. One node more on each side makes the range safe for the cell centers of
// an edge and for the tolerance of the inside test, so the result is that of the whole search, edge for edge
// (tests/cpu/voxelize_bounds_test.cpp).
Span spanOf(const fdtd::Grid& g, fdtd::Axis axis, double origin, double lo, double hi, std::size_t count) {
  std::size_t a = 0, b = g.nodes(axis); // the first node at or above lo, by halving
  while (a < b) {
    const std::size_t m = (a + b) / 2;
    if (g.edge(axis, m) + origin < lo)
      a = m + 1;
    else
      b = m;
  }
  std::size_t c = a, d = g.nodes(axis); // the first node above hi
  while (c < d) {
    const std::size_t m = (c + d) / 2;
    if (g.edge(axis, m) + origin <= hi)
      c = m + 1;
    else
      d = m;
  }
  return {std::min(a > 0 ? a - 1 : 0, count), std::min(c + 1, count)};
}

// Throws the MeshLimit for an axis that would pass `maxLines` lines (max_lines_per_axis) over `span` metres.
[[noreturn]] void throwTooManyLines(const char* axis, std::size_t maxLines, double span, double cell) {
  throw MeshLimit("the mesh needs more than " + std::to_string(maxLines) + " lines along " + axis + " (" +
                  std::to_string(span * 1e3) + " mm in cells of " + std::to_string(cell * 1e3) +
                  " mm; max_lines_per_axis): use larger cells or a smaller region");
}

// n equal cells covering [lo, hi] with cells no larger than `cell`. With `maxLines` (0: no limit), throws
// MeshLimit before growing `edges` past that many lines; std::invalid_argument for a cell or span that is not
// a finite size (a cell of 0 or below once made an endless or wrapped count, out/resource-audit-20261228).
void appendUniform(std::vector<double>& edges, double lo, double hi, double cell, std::size_t maxLines = 0,
                   const char* axis = "z") {
  if (!std::isfinite(lo) || !std::isfinite(hi) || !(hi >= lo) || !std::isfinite(cell) || !(cell > 0))
    throw std::invalid_argument("the mesh got a cell or span that is not a finite positive size");
  const double count =
      std::max(1.0, std::ceil((hi - lo) / cell - 1e-9)); // in doubles: the cast must not wrap
  if (maxLines > 0 &&
      static_cast<double>(edges.size()) + count + (edges.empty() ? 1 : 0) > static_cast<double>(maxLines))
    throwTooManyLines(axis, maxLines, hi - lo, cell);
  const auto n = static_cast<std::size_t>(count);
  if (edges.empty())
    edges.push_back(lo);
  for (std::size_t i = 1; i <= n; ++i)
    edges.push_back(lo + (hi - lo) * static_cast<double>(i) / static_cast<double>(n));
}

// Air above or below the board: offsets (distance from the board, first 0) out to `length`. The cells start
// at `nearCell` (the fine air cell setting) for the first `nearHeight`, or else at `adjacent`, the size of
// the board cell they touch, and then grow by `growth` per cell up to `cell`: neighbouring cells never differ
// by more than that ratio (the smooth-mesh rule; a jump from a 0.2 mm board cell to a 2.4 mm air cell read a
// 50 ohm microstrip's impedance 11 percent low, docs/PLAN.md). growth <= 1 or a coarse board cell gives
// appendUniform's even split. With `maxLines` (0: no limit), throws MeshLimit once the offsets pass that
// many.
std::vector<double> airOffsets(double length, double cell, double nearCell, double nearHeight,
                               double adjacent, double growth, std::size_t maxLines = 0) {
  std::vector<double> o{0.0};
  const bool near = nearCell > 0 && nearCell < cell;
  const double start = near ? nearCell : adjacent;
  growth = growth > 1.0 ? growth : near ? 1.3 : 1.0; // a fine layer always grew by 1.3, even with growth 1
  if (!(growth > 1.0 && start > 0 && start < cell)) {
    appendUniform(o, 0.0, length, cell, maxLines);
    return o;
  }
  const double fineHeight = std::max(nearHeight, start); // at least one cell of the starting size
  double h = start;
  while (o.back() < length - 1e-12) {
    h = o.back() < fineHeight ? start : std::min(cell, h * growth);
    o.push_back(std::min(o.back() + h, length));
    if (maxLines > 0 && o.size() > maxLines)
      throwTooManyLines("z", maxLines, length, start);
  }
  if (o.size() >= 3 && o.back() - o[o.size() - 2] < 0.5 * (o[o.size() - 2] - o[o.size() - 3])) {
    o.pop_back(); // drop a sliver: stretch the last real cell to the end
    o.back() = length;
  }
  return o;
}

std::size_t nearestEdge(const std::vector<double>& edges, double z) {
  return static_cast<std::size_t>(
      std::min_element(edges.begin(), edges.end(),
                       [&](double a, double b) { return std::abs(a - z) < std::abs(b - z); }) -
      edges.begin());
}

struct ZStack {
  std::vector<double> edges;               // z node positions, bottom to top
  std::vector<std::size_t> layerFirstCell; // per dielectric (bottom to top): first z cell
  std::vector<std::size_t> layerCells;
  std::vector<std::size_t> dielectric; // stackup indices of the dielectrics, bottom to top
  std::vector<double> interfaceZ;      // dielectric count + 1 interface heights, bottom to top
  // Per stackup index, the board z of a copper slab's lower and upper face (equal: a sheet on its interface).
  // An outer top layer's slab sits above its interface, the outer bottom one's below, an inner one's just
  // above its interface (inside the dielectric over it), so no dielectric thickness changes.
  std::vector<double> slabLo, slabHi;
  std::vector<std::string> noThickness; // copper layers asked for as slabs that have no thickness
};

ZStack buildZ(const Snapshot& s, const GridPlan& plan) {
  ZStack z;
  for (std::size_t i = s.stackup.size(); i-- > 0;)
    if (!s.stackup[i].copper)
      z.dielectric.push_back(i);
  if (z.dielectric.empty())
    throw SnapshotError("stackup has no dielectric layer"); // a fault of the file, not of the caller
  auto cellOf = [&](double thickness) { // the cell size appendUniform gives a layer of this thickness
    const double n = std::max(1.0, std::ceil(thickness / plan.maxDielectricCell - 1e-9));
    return thickness / n;
  };
  const std::size_t n = s.stackup.size();
  z.slabLo.assign(n, 0.0);
  z.slabHi.assign(n, 0.0);
  std::vector<double> slab(n, 0.0); // the thickness each copper layer is modelled with (0: a sheet)
  for (std::size_t i = 0; i < n; ++i)
    if (plan.copperSlab && s.stackup[i].copper) {
      if (s.stackup[i].thickness > 0)
        slab[i] = s.stackup[i].thickness;
      else
        z.noThickness.push_back(s.stackup[i].name);
    }
  const bool topCopper = s.stackup.front().copper, bottomCopper = s.stackup.back().copper;
  const double bottomSlab = bottomCopper ? slab[n - 1] : 0.0, topSlab = topCopper ? slab[0] : 0.0;
  {
    const auto below =
        airOffsets(plan.airMargin, plan.airCell, plan.airNearCell, plan.airNearHeight,
                   bottomSlab > 0 ? bottomSlab : cellOf(s.stackup[z.dielectric.front()].thickness),
                   plan.airGrowth, plan.maxLinesPerAxis);
    for (std::size_t i = below.size(); i-- > 0;)
      z.edges.push_back(-bottomSlab - below[i]);
    if (bottomSlab > 0) { // the slab's cell, from its lower face up to the dielectric interface at 0
      z.edges.push_back(0.0);
      z.slabLo[n - 1] = -bottomSlab;
      z.slabHi[n - 1] = 0.0;
    }
  }
  double top = 0;
  z.interfaceZ.push_back(0.0);
  for (std::size_t d : z.dielectric) {
    const double t = s.stackup[d].thickness;
    // an inner copper layer under this dielectric takes its first cell
    const bool innerBelow = d + 1 < n && s.stackup[d + 1].copper && d + 1 != n - 1;
    const double tb = innerBelow ? std::min(slab[d + 1], 0.5 * t) : 0.0;
    z.layerFirstCell.push_back(z.edges.size() - 1);
    const std::size_t before = z.edges.size();
    if (tb > 0) {
      z.edges.push_back(top + tb);
      z.slabLo[d + 1] = top;
      z.slabHi[d + 1] = top + tb;
      appendUniform(z.edges, top + tb, top + t, plan.maxDielectricCell, plan.maxLinesPerAxis);
    } else {
      appendUniform(z.edges, top, top + t, plan.maxDielectricCell, plan.maxLinesPerAxis);
    }
    z.layerCells.push_back(z.edges.size() - before);
    top += t;
    z.interfaceZ.push_back(top);
  }
  {
    const auto above = airOffsets(plan.airMargin, plan.airCell, plan.airNearCell, plan.airNearHeight,
                                  topSlab > 0 ? topSlab : cellOf(s.stackup[z.dielectric.back()].thickness),
                                  plan.airGrowth, plan.maxLinesPerAxis);
    if (topSlab > 0) {
      z.edges.push_back(top + topSlab);
      z.slabLo[0] = top;
      z.slabHi[0] = top + topSlab;
    }
    for (std::size_t i = 1; i < above.size(); ++i)
      z.edges.push_back(top + topSlab + above[i]);
  }
  if (plan.maxLinesPerAxis > 0 && z.edges.size() > plan.maxLinesPerAxis)
    throwTooManyLines("z", plan.maxLinesPerAxis, z.edges.back() - z.edges.front(), plan.maxDielectricCell);
  return z;
}

// The lines of `all` from lo to hi (metres), in order.
std::vector<double> linesWithin(std::vector<double> all, double lo, double hi) {
  std::erase_if(all, [&](double v) { return v < lo || v > hi; });
  std::ranges::sort(all);
  return all;
}

// How many of `targets` between lo and hi (metres) have no line of `edges` within 1 nm: the copper-edge
// positions a fixed-lines box leaves off the grid (the run note says it, so a series can see what it costs).
std::size_t offLine(const std::vector<double>& targets, double lo, double hi,
                    const std::vector<double>& edges) {
  std::vector<double> inside = linesWithin(targets, lo, hi);
  const auto dup = std::ranges::unique(inside, [](double a, double b) { return b - a < 1e-12; });
  inside.erase(dup.begin(), dup.end());
  std::size_t n = 0;
  for (double t : inside) {
    const auto it = std::ranges::lower_bound(edges, t - 1e-9);
    n += it == edges.end() || *it > t + 1e-9 ? 1 : 0;
  }
  return n;
}

// Puts one box's fixed lines into the x and y lines (board coordinates, metres; spliceFixedLines) and returns
// the run note: how many lines were taken verbatim and how many snap targets (copper, outline, port and body
// corners) inside the box now sit off a line. Throws std::invalid_argument (from spliceFixedLines) for a box
// with fewer than two lines on an axis or lines outside the grid.
std::string applyFixedLines(const FixedLines& f, std::vector<double>& ex, std::vector<double>& ey,
                            const std::vector<double>& sx, const std::vector<double>& sy) {
  const std::vector<double> xs = linesWithin(f.xs, f.x0, f.x1), ys = linesWithin(f.ys, f.y0, f.y1);
  ex = spliceFixedLines(ex, xs);
  ey = spliceFixedLines(ey, ys);
  const std::size_t off = offLine(sx, f.x0, f.x1, ex) + offLine(sy, f.y0, f.y1, ey);
  auto mm = [](double v) {
    char b[32];
    std::snprintf(b, sizeof b, "%.3f", v * 1e3);
    return std::string(b);
  };
  return "NOTE: fixed lines (--fixed-lines, an experiment option): " + std::to_string(xs.size()) + " x and " +
         std::to_string(ys.size()) + " y lines taken verbatim in x " + mm(f.x0) + " to " + mm(f.x1) +
         " mm, y " + mm(f.y0) + " to " + mm(f.y1) + " mm (no snapping or merging there); " +
         std::to_string(off) + " copper-edge positions inside sit off a line.";
}

} // namespace

std::vector<RefineBox> refineAroundPorts(const Snapshot& s, double cell, double pad) {
  std::vector<RefineBox> boxes;
  for (const PortDef& p : s.ports)
    boxes.push_back(
        {std::min(p.a.x, p.b.x) - pad - 0.5 * p.width, std::min(p.a.y, p.b.y) - pad - 0.5 * p.width,
         std::max(p.a.x, p.b.x) + pad + 0.5 * p.width, std::max(p.a.y, p.b.y) + pad + 0.5 * p.width, cell});
  return boxes;
}

Model voxelize(const Snapshot& s, const Selection& sel, const GridPlan& plan, double f0) {
  const ZStack z = buildZ(s, plan);

  double minX = s.outline[0].x, maxX = minX, minY = s.outline[0].y, maxY = minY;
  for (const Point& p : s.outline) {
    minX = std::min(minX, p.x);
    maxX = std::max(maxX, p.x);
    minY = std::min(minY, p.y);
    maxY = std::max(maxY, p.y);
  }
  std::array<std::vector<double>, 3> edges;
  std::vector<double> sx, sy; // snap targets (copper, outline, port and body corners), board coordinates
  std::array<std::vector<SnapDrop>, 2> snapDropped; // x, y: reports for the Model, nothing reads them here
  std::array<std::vector<SnapMerge>, 2> snapMerged;
  if (plan.refine.empty() && !plan.snapToGeometry) {
    appendUniform(edges[0], minX - plan.airMargin, maxX + plan.airMargin, plan.lateralCell,
                  plan.maxLinesPerAxis, "x");
    appendUniform(edges[1], minY - plan.airMargin, maxY + plan.airMargin, plan.lateralCell,
                  plan.maxLinesPerAxis, "y");
  } else {
    std::vector<Refinement> rx, ry;
    for (const RefineBox& b : plan.refine) {
      rx.push_back({b.x0, b.x1, b.cell});
      ry.push_back({b.y0, b.y1, b.cell});
    }
    // Positions that should be grid lines: the outline, simple (pad-like) copper shapes, and port ends.
    // Shapes with many vertices (round pads, arcs, zone fills) have no corners worth a line and would crowd
    // the gaps between the corners that matter: skipped.
    if (plan.snapToGeometry) {
      auto add = [&](double x, double y) {
        sx.push_back(x);
        sy.push_back(y);
      };
      for (const Point& p : s.outline)
        add(p.x, p.y);
      for (const CopperShape& c : s.copper)
        if (sel.includes(c.owner) && c.outer.size() <= 8)
          for (const Point& p : c.outer)
            add(p.x, p.y);
      // Inside a refinement box, the long straight edges of any copper shape, however many vertices it has
      // (a traced vendor Gerber merges a radiator into a pour of thousands): a trace a few cells wide is
      // otherwise sampled by chance and its width is off by up to a cell. Edges closer together than half the
      // box's cell are one line.
      for (const RefineBox& b : plan.refine) {
        const double minLen = std::max(2.0 * b.cell, 0.15e-3), merge = 0.5 * b.cell;
        std::vector<double> bx, by;
        for (const CopperShape& c : s.copper) {
          if (!sel.includes(c.owner) || c.outer.size() <= 8)
            continue;
          auto ring = [&](const std::vector<Point>& r) {
            for (std::size_t i = 0; i < r.size(); ++i) {
              const Point &a = r[i], &q = r[(i + 1) % r.size()];
              const double dx = std::abs(q.x - a.x), dy = std::abs(q.y - a.y);
              if (dx < 1e-9 && dy >= minLen && a.x > b.x0 && a.x < b.x1 && std::max(a.y, q.y) > b.y0 &&
                  std::min(a.y, q.y) < b.y1)
                bx.push_back(a.x);
              if (dy < 1e-9 && dx >= minLen && a.y > b.y0 && a.y < b.y1 && std::max(a.x, q.x) > b.x0 &&
                  std::min(a.x, q.x) < b.x1)
                by.push_back(a.y);
            }
          };
          ring(c.outer);
          for (const std::vector<Point>& h : c.holes)
            ring(h);
        }
        // `merged` gets each group of more than one distinct position (a report only; out is the same
        // without it), once even where boxes overlap
        auto cluster = [&](std::vector<double>& v, std::vector<double>& out, std::vector<SnapMerge>& merged) {
          std::sort(v.begin(), v.end());
          for (std::size_t i = 0; i < v.size();) {
            std::size_t j = i;
            double sum = 0;
            while (j < v.size() && v[j] - v[i] < merge)
              sum += v[j++];
            out.push_back(sum / static_cast<double>(j - i));
            if (v[j - 1] - v[i] >= kOnLineM) {
              SnapMerge g{.mean = out.back(), .boxCell = b.cell};
              for (std::size_t k = i; k < j; ++k)
                if (g.sources.empty() || v[k] - g.sources.back() >= kOnLineM)
                  g.sources.push_back(v[k]);
              if (std::ranges::none_of(
                      merged, [&](const SnapMerge& m) { return m.sources == g.sources && m.mean == g.mean; }))
                merged.push_back(std::move(g));
            }
            i = j;
          }
        };
        cluster(bx, sx, snapMerged[0]);
        cluster(by, sy, snapMerged[1]);
      }
      for (const Component& c : s.components) // a modelled body's corners too: a 0.04 mm gap between two
        if (sel.includes(c.ref) && sel.bodyOf(c.ref).kind != BodyKind::Ignore && c.body.size() <= 12)
          for (const Point& p : c.body)
            add(p.x, p.y);
      for (const PortDef& p : s.ports) {
        add(p.a.x, p.a.y);
        add(p.b.x, p.b.y);
      }
    }
    // the axis named in a refusal: gradedEdges does not know which one it lays
    auto graded = [&](const char* axis, double lo, double hi, const std::vector<Refinement>& fine,
                      const std::vector<double>& snap, std::vector<SnapDrop>& dropped) {
      try {
        return gradedEdges(lo, hi, plan.lateralCell, fine, plan.lateralGrowth, snap, plan.hardCellLimit,
                           plan.maxLinesPerAxis, &dropped);
      } catch (const MeshLimit& e) {
        throw MeshLimit(std::string(axis) + " axis: " + e.what());
      }
    };
    edges[0] = graded("x", minX - plan.airMargin, maxX + plan.airMargin, rx, sx, snapDropped[0]);
    edges[1] = graded("y", minY - plan.airMargin, maxY + plan.airMargin, ry, sy, snapDropped[1]);
  }
  std::vector<std::string> fixedNotes;
  for (const FixedLines& f : plan.fixedLines) {
    fixedNotes.push_back(applyFixedLines(f, edges[0], edges[1], sx, sy));
    // its lines replace the snapped ones there, and its note counts what sits off a line
    const double span[2][2] = {{f.x0, f.x1}, {f.y0, f.y1}};
    for (int a = 0; a < 2; ++a) {
      auto inBox = [&](double v) { return v >= span[a][0] && v <= span[a][1]; };
      std::erase_if(snapDropped[a], [&](const SnapDrop& d) { return inBox(d.target); });
      std::erase_if(snapMerged[a], [&](const SnapMerge& m) { return inBox(m.mean); });
    }
  }
  edges[2] = z.edges;
  // Before the grid's arrays exist: the fixed lines can add lines, and the cell count (each axis already
  // capped) sizes the voxelizer's own arrays, checked against the memory the plan may take.
  for (int a = 0; a < 3; ++a)
    if (plan.maxLinesPerAxis > 0 && edges[a].size() > plan.maxLinesPerAxis)
      throwTooManyLines(a == 0   ? "x"
                        : a == 1 ? "y"
                                 : "z",
                        plan.maxLinesPerAxis, edges[a].back() - edges[a].front(), plan.lateralCell);
  {
    const double cells = static_cast<double>(edges[0].size() - 1) * static_cast<double>(edges[1].size() - 1) *
                         static_cast<double>(edges[2].size() - 1);
    constexpr double kGiB = 1024.0 * 1024.0 * 1024.0;
    if (plan.memoryBudgetBytes > 0 && kVoxelBytesPerCell * cells > plan.memoryBudgetBytes) {
      char buf[320];
      std::snprintf(
          buf, sizeof buf,
          "the mesh has %zu x %zu x %zu = %.0f M cells, and making the model needs about %.2f GiB of "
          "memory; this computer has %.2f GiB in all. Use a coarser mesh or a smaller "
          "region.",
          edges[0].size() - 1, edges[1].size() - 1, edges[2].size() - 1, cells * 1e-6,
          kVoxelBytesPerCell * cells / kGiB, plan.memoryBudgetBytes / kGiB);
      throw MeshLimit(buf);
    }
  }
  const std::vector<double> boardX = edges[0], boardY = edges[1]; // exact, for --grid-lines-out
  const double originX = edges[0].front(), originY = edges[1].front();
  // The solver works in grid coordinates starting at 0; board coordinates are shifted by the origin.
  for (int a = 0; a < 3; ++a) {
    const double o = edges[a].front();
    for (double& e : edges[a])
      e -= o;
  }
  const double zShift = -z.edges.front(); // board bottom (z = 0) sits at grid z = zShift

  Model m{fdtd::Grid(edges)};
  m.notes.insert(m.notes.end(), fixedNotes.begin(), fixedNotes.end());
  m.copperPlaneNode.assign(s.stackup.size(), 0);
  m.originX = originX;
  m.originY = originY;
  m.boardX = boardX;
  m.boardY = boardY;
  m.snapDropped = std::move(snapDropped);
  m.snapMerged = std::move(snapMerged);
  const fdtd::Grid& g = m.grid;
  const auto toBoardX = [&](double gx) { return gx + originX; };
  const auto toBoardY = [&](double gy) { return gy + originY; };

  // Materials: id 0 is air, then one per dielectric layer (loss tangent as an equivalent conductivity at f0).
  m.materials.push_back({});
  m.materialLossTangent.push_back(0);
  m.materialName.emplace_back("air");
  for (std::size_t d : z.dielectric) {
    const Layer& l = s.stackup[d];
    m.materials.push_back(
        {l.epsilonR, 2 * std::numbers::pi * f0 * fdtd::units::kEps0 * l.epsilonR * l.lossTangent, false});
    m.materialLossTangent.push_back(l.lossTangent); // the wideband dielectric model starts from it
    m.materialName.push_back("dielectric layer '" + l.name + "'");
  }
  m.cellMaterial.assign(g.cellCount(), 0);
  // Which cell columns lie on the board (the centre inside the outline and in no cutout), tested once per
  // column and reused by every dielectric z plane: the test per plane took 1.44 s of an 81 M-cell coupon's
  // dry run (out/efficiency-audit-20261225/REPORT.md, finding 4). Same predicate, same order of writes.
  std::vector<std::uint8_t> onBoard;
  if (!z.dielectric.empty()) {
    onBoard.assign(g.cells(fdtd::X) * g.cells(fdtd::Y), 0);
    for (std::size_t j = 0; j < g.cells(fdtd::Y); ++j)
      for (std::size_t i = 0; i < g.cells(fdtd::X); ++i) {
        const double cx = toBoardX(g.edge(fdtd::X, i) + 0.5 * g.cellSize(fdtd::X, i));
        const double cy = toBoardY(g.edge(fdtd::Y, j) + 0.5 * g.cellSize(fdtd::Y, j));
        if (insideRing(s.outline, cx, cy) &&
            std::none_of(s.cutouts.begin(), s.cutouts.end(),
                         [&](const Ring& hole) { return insideRing(hole, cx, cy); }))
          onBoard[j * g.cells(fdtd::X) + i] = 1;
      }
  }
  for (std::size_t k = 0; k < z.dielectric.size(); ++k)
    for (std::size_t kk = z.layerFirstCell[k]; kk < z.layerFirstCell[k] + z.layerCells[k]; ++kk)
      for (std::size_t j = 0; j < g.cells(fdtd::Y); ++j)
        for (std::size_t i = 0; i < g.cells(fdtd::X); ++i)
          if (onBoard[j * g.cells(fdtd::X) + i] != 0)
            m.cellMaterial[g.cellIndex(i, j, kk)] = static_cast<std::uint8_t>(k + 1);

  // z node of every copper layer: the dielectric interface it sits on.
  std::vector<std::size_t> copperNode(s.stackup.size(), 0);
  std::size_t below = 0; // dielectrics already passed, counted from the top of the stackup
  for (std::size_t i = 0; i < s.stackup.size(); ++i) {
    if (!s.stackup[i].copper) {
      ++below;
      continue;
    }
    const double zInterface =
        z.interfaceZ[z.dielectric.size() - below]; // interface under `below` dielectrics from the top
    copperNode[i] = nearestEdge(edges[2], zInterface + zShift);
    m.copperPlaneNode[i] = copperNode[i];
  }
  // The planes a copper layer fills: its interface node for a sheet, the nodes from its slab's lower to its
  // upper face for a slab.
  std::vector<std::size_t> slabLoNode(copperNode), slabHiNode(copperNode);
  bool anySlab = false;
  std::string slabNote;
  for (std::size_t i = 0; i < s.stackup.size(); ++i)
    if (s.stackup[i].copper && z.slabHi[i] > z.slabLo[i]) {
      slabLoNode[i] = nearestEdge(edges[2], z.slabLo[i] + zShift);
      slabHiNode[i] = nearestEdge(edges[2], z.slabHi[i] + zShift);
      anySlab = true;
      char buf[64];
      std::snprintf(buf, sizeof buf, "%s%s %g um", slabNote.empty() ? "" : ", ", s.stackup[i].name.c_str(),
                    (z.slabHi[i] - z.slabLo[i]) * 1e6);
      slabNote += buf;
    }
  // Component bodies: the footprint outline extruded away from the board on the component's side. Only air
  // cells whose centre lies inside are changed, so a body never overwrites the board, and a body thinner than
  // half a cell (or beyond the air margin) is reported, not silently dropped.
  {
    std::size_t topCopper = s.stackup.size(), bottomCopper = s.stackup.size();
    for (std::size_t i = 0; i < s.stackup.size(); ++i)
      if (s.stackup[i].copper) {
        if (topCopper == s.stackup.size())
          topCopper = i;
        bottomCopper = i;
      }
    std::vector<std::pair<BodyTreatment, std::uint8_t>> bodyMaterial; // one material per distinct treatment
    std::vector<std::uint16_t> bodyOwner;                             // which body (1-based) fills each cell
    std::vector<BodyKind> bodyKinds;
    std::vector<std::string> bodyRefs;
    for (const Component& c : s.components) {
      const BodyTreatment t = sel.bodyOf(c.ref);
      if (!sel.includes(c.ref) || t.kind == BodyKind::Ignore)
        continue;
      const double height = c.bodyHeight > 0 ? c.bodyHeight : sel.defaultBodyHeight;
      if (c.body.empty() || !(height > 0)) {
        m.notes.push_back("component " + c.ref +
                          ": no body outline (or no height) in the snapshot, body left out");
        continue;
      }
      const bool top = topCopper < s.stackup.size() && c.layer == s.stackup[topCopper].name;
      const bool bottom = bottomCopper < s.stackup.size() && c.layer == s.stackup[bottomCopper].name;
      if (!top && !bottom) {
        m.notes.push_back("component " + c.ref + ": its layer '" + c.layer +
                          "' is not an outer copper layer, body left out");
        continue;
      }
      std::uint8_t id = 0;
      for (const auto& [bt, bid] : bodyMaterial)
        if (bt.kind == t.kind &&
            (t.kind == BodyKind::Metal || (bt.epsilonR == t.epsilonR && bt.lossTangent == t.lossTangent)))
          id = bid;
      if (id == 0) {
        id = static_cast<std::uint8_t>(m.materials.size());
        m.materials.push_back(
            t.kind == BodyKind::Metal
                ? fdtd::Material{1.0, 0.0, true}
                : fdtd::Material{t.epsilonR,
                                 2 * std::numbers::pi * f0 * fdtd::units::kEps0 * t.epsilonR * t.lossTangent,
                                 false});
        m.materialLossTangent.push_back(t.kind == BodyKind::Metal ? 0.0 : t.lossTangent);
        m.materialName.push_back(t.kind == BodyKind::Metal ? "metal component body"
                                                           : "component body of " + c.ref);
        bodyMaterial.push_back({t, id});
      }
      const double surface = top ? z.interfaceZ.back() + zShift : z.interfaceZ.front() + zShift;
      const double off = c.bodyOffset; // the body's near face floats this far off the board
      if (off < 0) {
        char depth[32];
        std::snprintf(depth, sizeof depth, "%.2f", -off * 1e3);
        m.notes.push_back("component " + c.ref + ": body reaches " + depth +
                          " mm below the board surface; there it fills only air (cutouts, beyond the board "
                          "edge), never the board");
      }
      const double zLo = top ? surface + off : surface - off - height,
                   zHi = top ? surface + off + height : surface - off;
      std::size_t cells = 0;
      std::set<std::size_t> usedI, usedJ, usedK; // distinct cell indices the body covers, per axis
      bodyKinds.push_back(t.kind);
      bodyRefs.push_back(c.ref);
      const auto ownerId = static_cast<std::uint16_t>(bodyRefs.size()); // 0 means no body
      if (bodyOwner.empty())
        bodyOwner.assign(g.cellCount(), 0);
      for (std::size_t kk = 0; kk < g.cells(fdtd::Z); ++kk) {
        const double cz = g.edge(fdtd::Z, kk) + 0.5 * g.cellSize(fdtd::Z, kk);
        if (cz <= zLo || cz >= zHi)
          continue;
        for (std::size_t j = 0; j < g.cells(fdtd::Y); ++j)
          for (std::size_t i = 0; i < g.cells(fdtd::X); ++i) {
            const double cx = toBoardX(g.edge(fdtd::X, i) + 0.5 * g.cellSize(fdtd::X, i));
            const double cy = toBoardY(g.edge(fdtd::Y, j) + 0.5 * g.cellSize(fdtd::Y, j));
            std::uint8_t& cell = m.cellMaterial[g.cellIndex(i, j, kk)];
            if (cell == 0 && insideRing(c.body, cx, cy)) {
              cell = id;
              bodyOwner[g.cellIndex(i, j, kk)] = ownerId;
              usedI.insert(i);
              usedJ.insert(j);
              usedK.insert(kk);
              ++cells;
            }
          }
      }
      const double reach = top ? g.edge(fdtd::Z, g.cells(fdtd::Z)) - surface : surface - g.edge(fdtd::Z, 0);
      std::string how =
          t.kind == BodyKind::Metal
              ? "metal body"
              : "dielectric body, epsilon_r " + std::to_string(t.epsilonR) +
                    (t.lossTangent > 0 ? ", loss tangent " + std::to_string(t.lossTangent) : "") + " (" +
                    (t.label.empty() ? "assumed, not fitted" : t.label) + ")";
      if (cells == 0)
        m.notes.push_back("component " + c.ref + ": " + how +
                          " covers no cell (too thin or too small for the grid), left out");
      else if (off + height > reach)
        m.notes.push_back("component " + c.ref + ": " + how +
                          " is taller than the air margin, cut off at the grid edge");
      else
        m.notes.push_back("component " + c.ref + ": " + how + ", " + std::to_string(cells) + " cells");
      if (cells > 0 && t.kind == BodyKind::Dielectric &&
          std::min({usedI.size(), usedJ.size(), usedK.size()}) < 2)
        m.notes.push_back("component " + c.ref + ": its body is only " + std::to_string(usedI.size()) +
                          " x " + std::to_string(usedJ.size()) + " x " + std::to_string(usedK.size()) +
                          " cells across, under two cells in one direction, so its shape and permittivity "
                          "are poorly resolved: refine the grid around it");
    }
    // Metal bodies whose cells touch are one conductor: a gap between two parts under about a cell closes.
    std::map<std::pair<std::string, std::string>, std::size_t> closed;
    for (std::size_t k = 0; k < g.cells(fdtd::Z) && !bodyOwner.empty(); ++k)
      for (std::size_t j = 0; j < g.cells(fdtd::Y); ++j)
        for (std::size_t i = 0; i < g.cells(fdtd::X); ++i) {
          const auto a = bodyOwner[g.cellIndex(i, j, k)];
          if (a == 0 || bodyKinds[a - 1U] != BodyKind::Metal)
            continue;
          const std::size_t nb[3] = {i + 1 < g.cells(fdtd::X) ? g.cellIndex(i + 1, j, k) : ~std::size_t{0},
                                     j + 1 < g.cells(fdtd::Y) ? g.cellIndex(i, j + 1, k) : ~std::size_t{0},
                                     k + 1 < g.cells(fdtd::Z) ? g.cellIndex(i, j, k + 1) : ~std::size_t{0}};
          for (std::size_t n : nb) {
            if (n == ~std::size_t{0})
              continue;
            const auto b = bodyOwner[n];
            if (b != 0 && b != a && bodyKinds[b - 1U] == BodyKind::Metal)
              ++closed[std::minmax(bodyRefs[a - 1U], bodyRefs[b - 1U])];
          }
        }
    std::size_t shown = 0;
    for (const auto& [pair, faces] : closed) {
      if (++shown > 8) { // eight shown, the rest counted (the count said "- 3" until 2026-12-02)
        m.notes.push_back(std::to_string(closed.size() - 8) +
                          " more pairs of metal bodies touch in the grid");
        break;
      }
      m.notes.push_back("metal bodies " + pair.first + " and " + pair.second + " touch in the grid (" +
                        std::to_string(faces) +
                        " cell faces): any gap between them is under one cell, so the "
                        "model treats them as one conductor");
    }
  }
  auto layerIndex = [&](const std::string& name) -> std::size_t {
    for (std::size_t i = 0; i < s.stackup.size(); ++i)
      if (s.stackup[i].copper && s.stackup[i].name == name)
        return i;
    throw SnapshotError("copper shape on a layer that is not in the stackup: " + name);
  };

  std::set<std::string> leftOut, netLeftOut;
  // For the continuity checks: which copper made each conductor edge, kept apart from the model so that the
  // checks cannot change it. Empty (and free) when they are off.
  MeshCopper copper{g, m.originX, m.originY, {}, {}};
  const bool checking = plan.checks.minExtent > 0;
  auto tag = [&](Axis axis, std::size_t node, std::size_t item) {
    if (checking)
      copper.tags.push_back({3 * static_cast<std::uint64_t>(node) + static_cast<std::uint64_t>(axis),
                             static_cast<std::uint32_t>(item)});
  };
  // Which net owns each planar copper edge of each layer: two nets claiming one edge are one conductor in the
  // model, however the board's designer drew them (a track overlapping a pour edge by a micrometre does it).
  // A gap under one cell leaves no edge claimed twice but two nets' edges meeting at one node, which is as
  // good as a connection, so each node is claimed too.
  std::map<std::size_t, std::vector<std::uint16_t>> claims, nodeClaims;
  std::map<std::string, std::uint16_t> netIds;
  std::vector<std::string> netNames{""};
  struct Touch {
    std::size_t edges = 0;
    std::string layer;
    double xMm = 0, yMm = 0;
  };
  std::map<std::pair<std::string, std::string>, Touch> touches;
  for (const CopperShape& shape : s.copper) {
    if (!sel.includes(shape.owner)) {
      leftOut.insert(shape.owner);
      continue;
    }
    if (!sel.netIncluded(shape.net)) {
      netLeftOut.insert(shape.net.empty() ? "(no net)" : shape.net);
      continue;
    }
    const std::size_t li = layerIndex(shape.layer);
    const auto item = static_cast<std::size_t>(&shape - s.copper.data());
    // Sheets too: snapping puts grid lines exactly on copper edges, where the even-odd test is a coin toss.
    auto inside = [&](double x, double y) { return insideShapeOrOn(shape, x, y); };
    double bx0 = 1e300, bx1 = -1e300, by0 = 1e300, by1 = -1e300; // the shape's box, in board coordinates
    for (const Point& p : shape.outer) {
      bx0 = std::min(bx0, p.x);
      bx1 = std::max(bx1, p.x);
      by0 = std::min(by0, p.y);
      by1 = std::max(by1, p.y);
    }
    constexpr double kTol =
        1e-6; // ten times the inside test's tolerance: a node on the border must not be lost
    const Span nodesX = spanOf(g, fdtd::X, m.originX, bx0 - kTol, bx1 + kTol, g.nodes(fdtd::X)),
               nodesY = spanOf(g, fdtd::Y, m.originY, by0 - kTol, by1 + kTol, g.nodes(fdtd::Y)),
               cellsX = spanOf(g, fdtd::X, m.originX, bx0 - kTol, bx1 + kTol, g.cells(fdtd::X)),
               cellsY = spanOf(g, fdtd::Y, m.originY, by0 - kTol, by1 + kTol, g.cells(fdtd::Y));
    std::uint16_t id = 0;
    std::vector<std::uint16_t>* claim = nullptr;
    std::vector<std::uint16_t>* nodeClaim = nullptr;
    if (!shape.net.empty() && netNames.size() < 65535) {
      const auto it = netIds.try_emplace(shape.net, static_cast<std::uint16_t>(netNames.size()));
      if (it.second)
        netNames.push_back(shape.net);
      id = it.first->second;
      claim = &claims[li];
      if (claim->empty())
        claim->assign(2 * g.nodes(fdtd::X) * g.nodes(fdtd::Y), 0);
      nodeClaim = &nodeClaims[li];
      if (nodeClaim->empty())
        nodeClaim->assign(g.nodes(fdtd::X) * g.nodes(fdtd::Y), 0);
    }
    auto claimSlot = [&](std::vector<std::uint16_t>& slots, std::size_t slot, double xm, double ym) {
      std::uint16_t& owner = slots[slot];
      if (owner == 0)
        owner = id;
      else if (owner != id) {
        auto key = std::minmax(netNames[owner], netNames[id]);
        Touch& t = touches[{key.first, key.second}];
        if (t.edges++ == 0)
          t = {1, shape.layer, xm * 1e3, ym * 1e3};
      }
    };
    auto note = [&](std::size_t slot, std::size_t node0, std::size_t node1, double xm, double ym) {
      claimSlot(*claim, slot, xm, ym);
      claimSlot(*nodeClaim, node0, xm, ym);
      claimSlot(*nodeClaim, node1, xm, ym);
    };
    for (std::size_t j = nodesY.lo; j < nodesY.hi; ++j)
      for (std::size_t i = cellsX.lo; i < cellsX.hi; ++i) { // Ex edges: centre of cell i, node j
        const double x = toBoardX(g.edge(fdtd::X, i) + 0.5 * g.cellSize(fdtd::X, i));
        const double y = toBoardY(g.edge(fdtd::Y, j));
        if (inside(x, y)) {
          for (std::size_t kk = slabLoNode[li]; kk <= slabHiNode[li]; ++kk) {
            m.pecEdges.push_back({fdtd::X, g.nodeIndex(i, j, kk)});
            tag(fdtd::X, g.nodeIndex(i, j, kk), item);
          }
          if (claim)
            note(i + g.nodes(fdtd::X) * j, i + g.nodes(fdtd::X) * j, i + 1 + g.nodes(fdtd::X) * j, x, y);
        }
      }
    for (std::size_t j = cellsY.lo; j < cellsY.hi; ++j)
      for (std::size_t i = nodesX.lo; i < nodesX.hi; ++i) { // Ey edges: node i, centre of cell j
        const double x = toBoardX(g.edge(fdtd::X, i));
        const double y = toBoardY(g.edge(fdtd::Y, j) + 0.5 * g.cellSize(fdtd::Y, j));
        if (inside(x, y)) {
          for (std::size_t kk = slabLoNode[li]; kk <= slabHiNode[li]; ++kk) {
            m.pecEdges.push_back({fdtd::Y, g.nodeIndex(i, j, kk)});
            tag(fdtd::Y, g.nodeIndex(i, j, kk), item);
          }
          if (claim)
            note(g.nodes(fdtd::X) * g.nodes(fdtd::Y) + i + g.nodes(fdtd::X) * j, i + g.nodes(fdtd::X) * j,
                 i + g.nodes(fdtd::X) * (j + 1), x, y);
        }
      }
    if (slabHiNode[li] > slabLoNode[li]) // the conductor is solid between its faces: Ez is zero inside it
      for (std::size_t j = nodesY.lo; j < nodesY.hi; ++j)
        for (std::size_t i = nodesX.lo; i < nodesX.hi; ++i)
          if (inside(toBoardX(g.edge(fdtd::X, i)), toBoardY(g.edge(fdtd::Y, j))))
            for (std::size_t kk = slabLoNode[li]; kk < slabHiNode[li]; ++kk) {
              m.pecEdges.push_back({fdtd::Z, g.nodeIndex(i, j, kk)});
              tag(fdtd::Z, g.nodeIndex(i, j, kk), item);
            }
  }
  // Gaps between two nets that are only a few cells wide near a port: the field between them is
  // under-resolved, and a coplanar feed there reads its impedance low (docs/PLAN.md: 3 cells across the gap
  // 15 percent low, 5 cells 8 percent low). Scanned along x and y over the claimed planar edges, within a few
  // millimetres of a port, over the nets that are in the model.
  if (!s.ports.empty() && !claims.empty()) {
    constexpr std::size_t kMaxGap = 4;   // cells; wider gaps are not reported
    constexpr double kNearPort = 4.0e-3; // metres: only the neighbourhood of a feed matters
    struct Gap {
      std::size_t cells = 0;
      double mm = 0, xMm = 0, yMm = 0;
      std::string layer;
    };
    std::map<std::pair<std::string, std::string>, Gap> gaps;
    const std::size_t nx = g.nodes(fdtd::X), ny = g.nodes(fdtd::Y);
    auto nearPort = [&](double x, double y) {
      return std::any_of(s.ports.begin(), s.ports.end(), [&](const PortDef& p) {
        return std::hypot(x - p.a.x, y - p.a.y) < kNearPort || std::hypot(x - p.b.x, y - p.b.y) < kNearPort;
      });
    };
    auto record = [&](std::size_t li, std::uint16_t a, std::uint16_t b, std::size_t cells, double mm,
                      double x, double y) {
      auto key = std::minmax(netNames[a], netNames[b]);
      Gap& gap = gaps[{key.first, key.second}];
      if (gap.cells == 0 || cells < gap.cells)
        gap = {cells, mm, x * 1e3, y * 1e3, s.stackup[li].name};
    };
    for (const auto& [li, claim] : claims) {
      for (std::size_t j = 0; j < ny; ++j)
        for (std::size_t i = 0; i < g.cells(fdtd::X);
             ++i) { // Ex edges: look along +y for the next claimed edge
          const std::uint16_t a = claim[i + nx * j];
          if (a == 0)
            continue;
          for (std::size_t jj = j + 1; jj < ny && jj <= j + kMaxGap; ++jj) {
            const std::uint16_t b = claim[i + nx * jj];
            if (b == 0)
              continue;
            if (b != a) {
              const double x = toBoardX(g.edge(fdtd::X, i) + 0.5 * g.cellSize(fdtd::X, i));
              const double y = toBoardY(g.edge(fdtd::Y, j));
              if (nearPort(x, y))
                record(li, a, b, jj - j, g.edge(fdtd::Y, jj) - g.edge(fdtd::Y, j), x, y);
            }
            break;
          }
        }
      const std::size_t base = nx * ny;
      for (std::size_t j = 0; j < g.cells(fdtd::Y); ++j)
        for (std::size_t i = 0; i < nx; ++i) { // Ey edges: look along +x
          const std::uint16_t a = claim[base + i + nx * j];
          if (a == 0)
            continue;
          for (std::size_t ii = i + 1; ii < nx && ii <= i + kMaxGap; ++ii) {
            const std::uint16_t b = claim[base + ii + nx * j];
            if (b == 0)
              continue;
            if (b != a) {
              const double x = toBoardX(g.edge(fdtd::X, i));
              const double y = toBoardY(g.edge(fdtd::Y, j) + 0.5 * g.cellSize(fdtd::Y, j));
              if (nearPort(x, y))
                record(li, a, b, ii - i, g.edge(fdtd::X, ii) - g.edge(fdtd::X, i), x, y);
            }
            break;
          }
        }
    }
    std::vector<std::pair<std::size_t, std::pair<std::string, std::string>>> worst;
    for (const auto& [nets, gap] : gaps)
      worst.push_back({gap.cells, nets});
    std::sort(worst.begin(), worst.end());
    for (std::size_t n = 0; n < worst.size() && n < 3; ++n) {
      const Gap& gap = gaps[worst[n].second];
      m.notes.push_back(
          "the gap between nets '" + worst[n].second.first + "' and '" + worst[n].second.second + "' on " +
          gap.layer + " near (" + std::to_string(gap.xMm).substr(0, 6) + ", " +
          std::to_string(gap.yMm).substr(0, 6) + ") mm is " + std::to_string(gap.cells) + " cells wide (" +
          std::to_string(gap.mm * 1e3).substr(0, 5) +
          " mm) near a port: the field in it is under-resolved and a coplanar feed reads its "
          "impedance low (measured: 15 percent at 3 cells, 8 percent at 5); refine the grid "
          "there with six or more cells across the gap (--refine-gaps 6; the window does it unless its "
          "\"Fine cells in narrow gaps\" box is switched off)");
    }
  }
  {
    std::vector<std::pair<std::size_t, std::pair<std::string, std::string>>> order;
    for (const auto& [nets, t] : touches)
      order.push_back({t.edges, nets});
    std::sort(order.rbegin(), order.rend());
    for (std::size_t n = 0; n < order.size() && n < 5; ++n) {
      const Touch& t = touches[order[n].second];
      m.notes.push_back("copper of nets '" + order[n].second.first + "' and '" + order[n].second.second +
                        "' touch on " + t.layer + " near (" + std::to_string(t.xMm).substr(0, 6) + ", " +
                        std::to_string(t.yMm).substr(0, 6) + ") mm, " + std::to_string(t.edges) +
                        " grid edges: the model treats them as one conductor");
    }
    if (order.size() > 5)
      m.notes.push_back(std::to_string(order.size() - 5) + " more pairs of nets touch");
  }

  // Vias: PEC columns (Ez edges) between the lowest and highest copper sheet.
  std::size_t kLow = g.nodes(fdtd::Z), kHigh = 0;
  for (std::size_t i = 0; i < s.stackup.size(); ++i)
    if (s.stackup[i].copper) {
      kLow = std::min(kLow, copperNode[i]);
      kHigh = std::max(kHigh, copperNode[i]);
    }
  for (const Via& v : s.vias) {
    if (!sel.includes(v.owner)) {
      leftOut.insert(v.owner);
      continue;
    }
    if (!sel.netIncluded(v.net)) {
      netLeftOut.insert(v.net.empty() ? "(no net)" : v.net);
      continue;
    }
    std::size_t vLow = kLow, vHigh = kHigh; // a blind or micro via joins only the layers it names
    if (!v.from.empty() || !v.to.empty()) {
      const std::size_t a = copperNode[layerIndex(v.from.empty() ? v.to : v.from)],
                        b = copperNode[layerIndex(v.to.empty() ? v.from : v.to)];
      vLow = std::min(a, b);
      vHigh = std::max(a, b);
    }
    const double r = 0.5 * v.diameter;
    std::vector<std::pair<std::size_t, std::size_t>> columns;
    double bestD2 = 1e300;
    std::pair<std::size_t, std::size_t> nearest{0, 0};
    // The barrel's box and one node around it: the nearest node is in it even when the barrel holds none (the
    // two nodes on each side of the center are). A via outside the grid keeps the nearest border node, as
    // before.
    const Span viaX = spanOf(g, fdtd::X, m.originX, v.x - r, v.x + r, g.nodes(fdtd::X)),
               viaY = spanOf(g, fdtd::Y, m.originY, v.y - r, v.y + r, g.nodes(fdtd::Y));
    for (std::size_t j = viaY.lo; j < viaY.hi; ++j)
      for (std::size_t i = viaX.lo; i < viaX.hi; ++i) {
        const double dx = toBoardX(g.edge(fdtd::X, i)) - v.x, dy = toBoardY(g.edge(fdtd::Y, j)) - v.y;
        const double d2 = dx * dx + dy * dy;
        if (d2 < bestD2)
          bestD2 = d2, nearest = {i, j};
        if (d2 <= r * r)
          columns.push_back({i, j});
      }
    if (columns.empty()) // narrower than the grid here: the nearest node stands in, a via is never dropped
      columns.push_back(nearest);
    for (const auto& [i, j] : columns)
      for (std::size_t k = vLow; k < vHigh; ++k) {
        m.pecEdges.push_back({fdtd::Z, g.nodeIndex(i, j, k)});
        tag(fdtd::Z, g.nodeIndex(i, j, k), s.copper.size() + static_cast<std::size_t>(&v - s.vias.data()));
      }
    // Where the column ends meets copper of another net, the via short-circuits it.
    if (!v.net.empty())
      for (std::size_t li2 = 0; li2 < s.stackup.size(); ++li2) {
        if (!s.stackup[li2].copper || (copperNode[li2] < vLow || copperNode[li2] > vHigh) ||
            !claims.count(li2))
          continue;
        const auto& claim = claims[li2];
        const std::size_t nxn = g.nodes(fdtd::X), plane = nxn * g.nodes(fdtd::Y);
        for (const auto& [i, j] : columns) {
          const std::size_t slots[4] = {i + nxn * j, i > 0 ? i - 1 + nxn * j : i + nxn * j,
                                        plane + i + nxn * j,
                                        j > 0 ? plane + i + nxn * (j - 1) : plane + i + nxn * j};
          for (std::size_t slot : slots) {
            const auto owner = claim[slot];
            if (owner != 0 && netNames[owner] != v.net) {
              // The board's own geometry decides what to call it: copper under the via is a short; copper
              // beside it, apart on the board, is joined only by a grid too coarse to keep them apart.
              double foreignDist = 1e300;
              for (const CopperShape& c : s.copper) {
                if (c.layer != s.stackup[li2].name || c.net != netNames[owner] || c.outer.size() < 3)
                  continue;
                bool in = false;
                const std::size_t np = c.outer.size();
                for (std::size_t a = 0, b = np - 1; a < np; b = a++) {
                  const Point p1 = c.outer[a], p2 = c.outer[b];
                  if ((p1.y > v.y) != (p2.y > v.y) &&
                      v.x < (p2.x - p1.x) * (v.y - p1.y) / (p2.y - p1.y) + p1.x)
                    in = !in;
                  const double ex = p2.x - p1.x, ey = p2.y - p1.y;
                  const double t = std::clamp(
                      ((v.x - p1.x) * ex + (v.y - p1.y) * ey) / std::max(ex * ex + ey * ey, 1e-30), 0.0, 1.0);
                  foreignDist =
                      std::min(foreignDist, std::hypot(v.x - (p1.x + t * ex), v.y - (p1.y + t * ey)));
                }
                if (in)
                  foreignDist = 0;
              }
              const double gap = foreignDist - 0.5 * v.diameter;
              char where[64];
              std::snprintf(where, sizeof where, "(%.2f, %.2f)", v.x * 1e3, v.y * 1e3);
              std::string text = "via of net '" + v.net + "' at " + where + " mm lands on copper of net '" +
                                 netNames[owner] + "' on " + s.stackup[li2].name;
              if (gap > 1e-6) {
                char buf[200];
                std::snprintf(buf, sizeof buf,
                              ": on the board they are %.2f mm apart; only the grid joins them (its cells "
                              "are wider than "
                              "that gap), so refine there (--refine) or treat the model as shorted",
                              gap * 1e3);
                text += buf;
              } else {
                text += ": it short-circuits them";
              }
              m.notes.push_back(text);
              goto nextVia;
            }
          }
        }
      }
  nextVia:;
  }

  // Ports: in-plane (between two metal areas of one layer) or vertical (between two copper layers).
  const std::array<double, 3> org{originX, originY, -zShift}; // board coordinate of grid position 0, per axis
  auto nearestNode = [&](Axis ax, double pos) {
    std::size_t best = 1;
    for (std::size_t j = 1; j + 1 < g.nodes(ax); ++j)
      if (std::abs(org[ax] + g.edge(ax, j) - pos) < std::abs(org[ax] + g.edge(ax, best) - pos))
        best = j;
    return best;
  };
  // The PEC edges each expansion removed (by port or part name): a strip the part-strips check drops gets its
  // edges back as they were before the part (below).
  std::map<std::string, std::vector<fdtd::PecEdge>> erasedPec;
  auto expandGap = [&](const PortDef& def) {
    const bool vertical = !def.layerB.empty();
    Axis d, t, f;          // along the gap, across it (parallel strips), and the fixed third axis
    double a0, b0, across; // gap ends along d (a positive) and the strip centre along t
    std::size_t fixedNode;
    if (vertical) {
      const std::size_t kA = copperNode[layerIndex(def.layer)], kB = copperNode[layerIndex(def.layerB)];
      d = fdtd::Z, t = fdtd::X, f = fdtd::Y;
      a0 = org[2] + g.edge(fdtd::Z, kA);
      b0 = org[2] + g.edge(fdtd::Z, kB);
      across = def.a.x;
      fixedNode = nearestNode(f, def.a.y);
    } else {
      const bool alongX = std::abs(def.b.x - def.a.x) >= std::abs(def.b.y - def.a.y);
      d = alongX ? fdtd::X : fdtd::Y, t = alongX ? fdtd::Y : fdtd::X, f = fdtd::Z;
      a0 = alongX ? def.a.x : def.a.y, b0 = alongX ? def.b.x : def.b.y;
      across = alongX ? def.a.y : def.a.x;
      fixedNode = copperNode[layerIndex(def.layer)];
    }
    const double lo = std::min(a0, b0), hi = std::max(a0, b0);
    const double origin = org[d], originT = org[t];
    PortPlan plan2{def.name, def.impedance, 0, 0, {}};
    std::vector<std::size_t> cells, strips;
    for (std::size_t i = 0; i < g.cells(d); ++i) {
      const double c = origin + g.edge(d, i) + 0.5 * g.cellSize(d, i);
      if (c > lo && c < hi)
        cells.push_back(i);
    }
    for (std::size_t j = 0; j < g.nodes(t); ++j) {
      const double pos = originT + g.edge(t, j);
      if (std::abs(pos - across) <= 0.5 * def.width && j > 0 && j + 1 < g.nodes(t))
        strips.push_back(j);
    }
    if (strips.empty()) // thin port: the single nearest node
      strips.push_back(nearestNode(t, across));
    if (cells.empty()) { // gap narrower than a cell: use the cell nearest the gap centre and say so
      std::size_t best = 0;
      const double mid = 0.5 * (lo + hi);
      for (std::size_t i = 1; i < g.cells(d); ++i)
        if (std::abs(origin + g.edge(d, i) + 0.5 * g.cellSize(d, i) - mid) <
            std::abs(origin + g.edge(d, best) + 0.5 * g.cellSize(d, best) - mid))
          best = i;
      cells.push_back(best);
      m.notes.push_back("port '" + def.name + "': the gap is narrower than a cell, widened to one " +
                        std::to_string(g.cellSize(d, best) * 1e3) + " mm cell");
    }
    double length = 0;
    for (std::size_t i : cells)
      length += g.cellSize(d, i);
    plan2.series = cells.size();
    plan2.parallel = strips.size();
    for (std::size_t s2 = 0; s2 < strips.size(); ++s2)
      for (std::size_t i : cells) {
        const double dl = g.cellSize(d, i);
        std::array<std::size_t, 3> idx{};
        idx[d] = i;
        idx[t] = strips[s2];
        idx[f] = fixedNode;
        plan2.edges.push_back({{idx[0], idx[1], idx[2], d,
                                def.impedance * static_cast<double>(strips.size()) * dl / length, nullptr},
                               s2,
                               dl / length,
                               b0 >= a0 ? 1.0 : -1.0});
        const fdtd::PecEdge port{d, g.nodeIndex(idx[0], idx[1], idx[2])};
        const auto gone = std::remove_if(m.pecEdges.begin(), m.pecEdges.end(), [&](const fdtd::PecEdge& e) {
          return e.axis == port.axis && e.node == port.node;
        });
        if (gone != m.pecEdges.end())
          erasedPec[def.name].push_back(port);
        m.pecEdges.erase(gone, m.pecEdges.end());
      }
    return plan2;
  };
  // What the strip check needs of each lumped part and each driven port with a width (run after the PEC edges
  // are final, below): its plan, the seeds (pairs of a node on the conductor before the gap and one on the
  // conductor after it, x and y node indices on the plan's plane; the first pair whose two nodes both touch
  // conductor edges is used), and the window the flood fill stays in (node indices x0, y0, x1, y1,
  // inclusive).
  using NodeXY = std::array<std::size_t, 2>;
  struct StripCheck {
    std::size_t port = 0;  // index in m.ports
    std::string ref;       // the part's reference or the port's name
    bool driven = false;   // a driven port (its own notes and Model::portStrips), else a lumped part
    bool strips = true;    // run the live-strip check (not on a single-strip port: only the shorted cells)
    std::size_t layer = 0; // stackup index of the plan's copper layer (the shorted-cell check reads its slab)
    std::vector<std::array<NodeXY, 2>> seeds;
    std::array<std::size_t, 4> window{};
  };
  std::vector<StripCheck> stripChecks;
  // Queues the strip check of the driven port m.ports[index] (2026-12-25): the plugin's two-pad port is as
  // wide as the pads overlap (port_between in plugin/src/emfdtd_plugin/geometry.py), so on rounded pads its
  // outer strips start off the copper just as a part's do (docs/trust.md). Its seeds are the two end nodes of
  // each strip, from the middle strip outward: the middle one is normally on the copper, but with few strips
  // and one pad edge left out by rounding the middle of the list can be a dead corner strip, which would call
  // the whole port dead. Its window is the strips' span with a margin of as many nodes as it has strips plus
  // two, so the copper that joins a corner strip's end to the middle (the pad behind the gap) is inside it. A
  // vertical port has no pad corners in its plane, so it is not checked. A single strip has none to drop (a
  // terminal off the copper gets the port-path note "touches almost no copper" below), so it gets only the
  // shorted-cell check (2026-12-26: its cells can lie over copper of one of its ends as a part's can).
  auto addPortCheck = [&](std::size_t index, const PortDef& def) {
    const PortPlan& pp = m.ports[index];
    if (pp.edges.empty() || pp.edges.front().edge.component == fdtd::Z)
      return;
    const Axis d = pp.edges.front().edge.component, t = d == fdtd::X ? fdtd::Y : fdtd::X;
    std::size_t lo = std::numeric_limits<std::size_t>::max(), hi = 0;
    std::size_t tMin = std::numeric_limits<std::size_t>::max(), tMax = 0;
    std::vector<std::size_t> acrossOf(pp.parallel, 0); // each strip's node across the gap
    for (const PortEdge& pe : pp.edges) {
      const std::size_t along = d == fdtd::X ? pe.edge.i : pe.edge.j,
                        at = d == fdtd::X ? pe.edge.j : pe.edge.i;
      tMin = std::min(tMin, at);
      tMax = std::max(tMax, at);
      lo = std::min(lo, along); // every strip spans the same cells along the gap (expandGap)
      hi = std::max(hi, along);
      acrossOf[pe.strip] = at;
    }
    const std::size_t margin = pp.parallel + 2;
    const std::size_t a0 = lo - std::min(lo, margin), a1 = std::min(hi + 1 + margin, g.nodes(d) - 1);
    const std::size_t t0 = tMin - std::min(tMin, margin), t1 = std::min(tMax + margin, g.nodes(t) - 1);
    StripCheck ck;
    ck.port = index;
    ck.ref = pp.name;
    ck.driven = true;
    ck.strips = pp.parallel >= 2;
    ck.layer = layerIndex(def.layer);
    using Box = std::array<std::size_t, 4>;
    const std::size_t mid = pp.parallel / 2;
    for (std::size_t k = 0; k < 2 * pp.parallel; ++k) { // mid, mid - 1, mid + 1, mid - 2, ...
      const std::size_t off = (k + 1) / 2;
      if (k % 2 == 1 ? off > mid : mid + off >= pp.parallel)
        continue;
      const std::size_t across = acrossOf[k % 2 == 1 ? mid - off : mid + off];
      ck.seeds.push_back(d == fdtd::X ? std::array<NodeXY, 2>{NodeXY{lo, across}, NodeXY{hi + 1, across}}
                                      : std::array<NodeXY, 2>{NodeXY{across, lo}, NodeXY{across, hi + 1}});
    }
    ck.window = d == fdtd::X ? Box{a0, t0, a1, t1} : Box{t0, a0, t1, a1};
    stripChecks.push_back(std::move(ck));
  };
  for (const PortDef& def : s.ports) {
    m.ports.push_back(expandGap(def));
    addPortCheck(m.ports.size() - 1, def);
    // A port that spans (nearly) the whole width of the copper it feeds averages a voltage that is not
    // uniform across the strips, so |S11| of a lossless load reads below 1 (measured: docs/PLAN.md, "Wide
    // ports"). The note no longer says the radiation efficiency is overstated: that is not shown, since the
    // efficiency divides by the accepted power summed strip by strip (fdtd::acceptedPower, passed by
    // app::farFigures since the diagnosis in docs/PLAN.md, "Done after the diagnosis"; fdtd::antennaFigures);
    // docs/trust.md keeps what was and was not measured. The strip-voltage spread is known only after the
    // solve, so the note cannot give its size.
    if (def.width > 0) {
      double narrowest = 1e300;
      for (const CopperShape& cs : s.copper)
        if (cs.layer == def.layer && insideRing(cs.outer, def.a.x, def.a.y)) {
          double x0 = 1e300, x1 = -1e300, y0 = 1e300, y1 = -1e300;
          for (const Point& q : cs.outer) {
            x0 = std::min(x0, q.x), x1 = std::max(x1, q.x), y0 = std::min(y0, q.y), y1 = std::max(y1, q.y);
          }
          narrowest = std::min(narrowest, std::min(x1 - x0, y1 - y0));
        }
      if (narrowest < 1e299 && def.width > 0.6 * narrowest)
        m.notes.push_back(
            "port '" + def.name + "' is " + std::to_string(def.width * 1e3) + " mm wide on copper " +
            std::to_string(narrowest * 1e3) +
            " mm across: its strips see different voltages, so |S11| "
            "of a lossless load reads below 1 (apparent loss, growing with frequency); a port under about a "
            "third of the copper width reads true");
    }
  }

  // Fitted two-terminal resistors (and 0 ohm links) across the gap between their two pads: the gap runs from
  // the inner edge of one pad's copper to the inner edge of the other, across the overlap of the two pads'
  // widths. A 0 ohm value forces the gap edges (a short); another value is a passive lumped load.
  std::set<std::string> lumpedRefs;
  for (const Component& c : s.components) {
    if (!sel.includes(c.ref) || c.pads.size() != 2 || c.pads[0].net == c.pads[1].net)
      continue;
    const auto found = sel.parts.find(c.ref);
    const PartModel pm = modelPart(c, found == sel.parts.end() ? PartTreatment{} : found->second);
    if (!pm.note.empty())
      m.notes.push_back(pm.note);
    if (pm.kind == PartModel::Kind::Unmodelled)
      continue; // reported below as not modelled
    if (pm.kind == PartModel::Kind::Open) {
      if (pm.note.empty() && c.dnp)
        continue; // reported below as do not populate
      lumpedRefs.insert(c.ref);
      continue;
    }
    const std::optional<double> rOhm = pm.r, lHenry = pm.l, cFarad = pm.c;
    const bool shortIt = pm.shortIt;
    const std::string asRead = pm.asRead;
    auto padBox = [&](const ComponentPad& p, std::array<double, 4>& box) {
      for (const CopperShape& cs : s.copper)
        if (cs.owner == c.ref && cs.layer == c.layer && insideRing(cs.outer, p.x, p.y)) {
          box = {1e9, 1e9, -1e9, -1e9};
          for (const Point& q : cs.outer) {
            box[0] = std::min(box[0], q.x);
            box[1] = std::min(box[1], q.y);
            box[2] = std::max(box[2], q.x);
            box[3] = std::max(box[3], q.y);
          }
          return true;
        }
      return false;
    };
    std::array<double, 4> A{}, B{};
    if (!padBox(c.pads[0], A) || !padBox(c.pads[1], B) || layerIndex(c.layer) >= s.stackup.size()) {
      m.notes.push_back("component " + c.ref + ": its pads are not found as copper on " + c.layer +
                        ", left open");
      lumpedRefs.insert(c.ref); // already reported: not again as "not modelled"
      continue;
    }
    const bool alongX = std::abs(c.pads[1].x - c.pads[0].x) >= std::abs(c.pads[1].y - c.pads[0].y);
    const int lo = alongX ? 0 : 1, hi = alongX ? 2 : 3, tl = alongX ? 1 : 0, th = alongX ? 3 : 2;
    const bool aFirst = (A[lo] + A[hi]) <= (B[lo] + B[hi]);
    const auto& first = aFirst ? A : B;
    const auto& second = aFirst ? B : A;
    const double gapLo = first[hi], gapHi = second[lo];
    const double wLo = std::max(A[tl], B[tl]), wHi = std::min(A[th], B[th]);
    if (!(gapHi > gapLo) || !(wHi > wLo)) {
      m.notes.push_back("component " + c.ref +
                        ": its pads touch, overlap or do not face each other, left open");
      lumpedRefs.insert(c.ref);
      continue;
    }
    PortDef def;
    def.name = c.ref;
    def.layer = c.layer;
    def.impedance = rOhm && *rOhm > 0 ? *rOhm : 1.0;
    def.width = wHi - wLo;
    const double across = 0.5 * (wLo + wHi);
    def.a = alongX ? Point{gapLo, across} : Point{across, gapLo};
    def.b = alongX ? Point{gapHi, across} : Point{across, gapHi};
    PortPlan gapPlan = expandGap(def);
    gapPlan.lumped = true;
    std::string what;
    if (shortIt) {
      for (const PortEdge& pe : gapPlan.edges)
        m.pecEdges.push_back({pe.edge.component, g.nodeIndex(pe.edge.i, pe.edge.j, pe.edge.k)});
      m.notes.push_back("component " + c.ref + ": 0 ohm (" + asRead +
                        "), modelled as a short across the gap (" + std::to_string(gapPlan.edges.size()) +
                        " edge(s))");
    } else {
      // Equal voltage per unit length across the gap's cells: a series chain of cells with parallel strips
      // gives R for the whole gap with R_edge = R n dl / length (already set by the port code), L_edge =
      // L n dl / length, and C_edge = C length / (n dl) (the same field in every cell, the same charge).
      for (PortEdge& pe : gapPlan.edges) {
        const double share = pe.share, n = static_cast<double>(gapPlan.parallel);
        if (!(rOhm && *rOhm > 0))
          pe.edge.resistance = std::numeric_limits<double>::infinity();
        if (lHenry)
          pe.edge.inductance = *lHenry * n * share;
        if (cFarad)
          pe.edge.capacitance = *cFarad / (n * share);
      }
      auto si = [](double v, const char* unit) {
        char buf[40];
        std::snprintf(buf, sizeof buf, "%.4g %s", v, unit);
        return std::string(buf);
      };
      std::string parts;
      if (rOhm && *rOhm > 0)
        parts += si(*rOhm, "ohm");
      if (lHenry)
        parts += (parts.empty() ? "" : " || ") + si(*lHenry * 1e9, "nH");
      if (cFarad)
        parts += (parts.empty() ? "" : " || ") + si(*cFarad * 1e12, "pF");
      m.notes.push_back("component " + c.ref + ": " + parts + " (" + asRead + "), " +
                        std::to_string(gapPlan.series) + " cell(s) across the gap, " +
                        std::to_string(gapPlan.parallel) + " strip(s); ideal elements, no parasitics");
      // seeds: the nodes nearest the centres of the pad before and after the gap; window: the box both pads
      // cover, one node more below and two above
      const ComponentPad& firstPad = aFirst ? c.pads[0] : c.pads[1];
      const ComponentPad& secondPad = aFirst ? c.pads[1] : c.pads[0];
      StripCheck ck;
      ck.port = m.ports.size();
      ck.ref = c.ref;
      ck.layer = layerIndex(c.layer);
      ck.seeds = {{NodeXY{nearestNode(fdtd::X, firstPad.x), nearestNode(fdtd::Y, firstPad.y)},
                   NodeXY{nearestNode(fdtd::X, secondPad.x), nearestNode(fdtd::Y, secondPad.y)}}};
      ck.window = {nearestNode(fdtd::X, std::min(A[0], B[0])) - 1,
                   nearestNode(fdtd::Y, std::min(A[1], B[1])) - 1,
                   std::min(nearestNode(fdtd::X, std::max(A[2], B[2])) + 2, g.nodes(fdtd::X) - 1),
                   std::min(nearestNode(fdtd::Y, std::max(A[3], B[3])) + 2, g.nodes(fdtd::Y) - 1)};
      stripChecks.push_back(std::move(ck));
      m.ports.push_back(std::move(gapPlan));
    }
    m.fittedParts.insert(c.ref); // a short or a lumped value: in the model between its pads
    lumpedRefs.insert(c.ref);
  }

  // A treatment the user gave for a part that cannot take it does nothing; say so instead of staying silent.
  for (const auto& [ref, treatment] : sel.parts) {
    if (treatment.state == PartTreatment::State::Auto && !treatment.fitDnp)
      continue; // nothing to apply
    const auto comp = std::find_if(s.components.begin(), s.components.end(),
                                   [&](const Component& c) { return c.ref == ref; });
    if (comp == s.components.end()) {
      m.notes.push_back("part " + ref + " not found in the snapshot (a treatment was given for it)");
    } else if (!sel.includes(ref)) {
      m.notes.push_back("part " + ref + " ignored: the part is left out of the model by the selection");
    } else if (comp->pads.size() != 2 || comp->pads[0].net == comp->pads[1].net) {
      const std::size_t n = comp->pads.size();
      m.notes.push_back("part " + ref +
                        " ignored: it needs exactly two pads on two different nets (the snapshot lists " +
                        std::to_string(n) + (n == 1 ? " pad" : " pads") +
                        (n == 2 ? ", both on net " + comp->pads[0].net : std::string()) + ")");
    }
  }

  const auto pecLess = [](const fdtd::PecEdge& a, const fdtd::PecEdge& b) {
    return a.axis != b.axis ? a.axis < b.axis : a.node < b.node;
  };
  std::sort(m.pecEdges.begin(), m.pecEdges.end(), pecLess);
  m.pecEdges.erase(std::unique(m.pecEdges.begin(), m.pecEdges.end(),
                               [](const fdtd::PecEdge& a, const fdtd::PecEdge& b) {
                                 return a.axis == b.axis && a.node == b.node;
                               }),
                   m.pecEdges.end());

  // The strip check (docs/sanity-checks.md; docs/trust.md, Established 2026-12-05, driven ports 2026-12-25):
  // a lumped part's strips span its pads' bounding boxes, and a driven port's span the width it was given
  // (the plugin's two-pad port: the pads' overlap), so on a rounded or cut pad corner a strip can start or
  // end on a node the copper raster leaves off the pad. It carries no current but still counts in the
  // per-edge share: a part holds R n / n_live (L the same, C the inverse), and a port's reference reads Z n /
  // n_live while part of its source drives a strip that leads nowhere. A strip is live when its first node is
  // in the conductor piece of the seed before the gap and its last node in that of the seed after it (a flood
  // fill over the PEC edges of the plan's plane, within the check's window; the first seed pair that touches
  // conductor on both sides). With some but not all strips live, the plan
  // keeps the live ones only (keepLiveStrips); with none it is left as it was and a WARNING says so.
  //
  // The conductor pieces of a check's window on z nodes kLo to kHi: per node, the number (1, 2, ...) of the
  // piece it belongs to through PEC edges inside the window, or 0 when it touches none. at() is 0 outside.
  struct Pieces {
    std::array<std::size_t, 4> window{}; // i0, j0, i1, j1 (inclusive)
    std::size_t kLo = 0, kHi = 0;
    std::vector<std::uint32_t> id;
    // the piece of node (i, j, kk), 0 outside the window or on no conductor
    [[nodiscard]] std::uint32_t at(std::size_t i, std::size_t j, std::size_t kk) const {
      const auto [i0, j0, i1, j1] = window;
      if (i < i0 || i > i1 || j < j0 || j > j1 || kk < kLo || kk > kHi)
        return 0;
      return id[(i - i0) + (i1 - i0 + 1) * ((j - j0) + (j1 - j0 + 1) * (kk - kLo))];
    }
  };
  auto pieces = [&](const std::array<std::size_t, 4>& window, std::size_t kLo, std::size_t kHi) {
    Pieces pc{window, kLo, kHi, {}};
    const auto [i0, j0, i1, j1] = window;
    const std::size_t w = i1 - i0 + 1, h = j1 - j0 + 1;
    pc.id.assign(w * h * (kHi - kLo + 1), 0);
    auto slot = [&](std::size_t i, std::size_t j, std::size_t kk) {
      return (i - i0) + w * ((j - j0) + h * (kk - kLo));
    };
    auto pec = [&](Axis ax, std::size_t i, std::size_t j, std::size_t kk) {
      return std::ranges::binary_search(m.pecEdges, fdtd::PecEdge{ax, g.nodeIndex(i, j, kk)}, pecLess);
    };
    std::vector<char> seen(pc.id.size(), 0);
    std::vector<std::array<std::size_t, 3>> todo, members;
    std::uint32_t next = 0;
    for (std::size_t kk = kLo; kk <= kHi; ++kk)
      for (std::size_t j = j0; j <= j1; ++j)
        for (std::size_t i = i0; i <= i1; ++i) {
          if (seen[slot(i, j, kk)])
            continue;
          seen[slot(i, j, kk)] = 1;
          todo.assign(1, {i, j, kk});
          members.clear();
          while (!todo.empty()) {
            const auto [a, b, c] = todo.back();
            todo.pop_back();
            members.push_back({a, b, c});
            auto go = [&](std::size_t na, std::size_t nb, std::size_t nc, bool linked) {
              if (linked && !seen[slot(na, nb, nc)]) {
                seen[slot(na, nb, nc)] = 1;
                todo.push_back({na, nb, nc});
              }
            };
            if (a < i1)
              go(a + 1, b, c, pec(fdtd::X, a, b, c));
            if (a > i0)
              go(a - 1, b, c, pec(fdtd::X, a - 1, b, c));
            if (b < j1)
              go(a, b + 1, c, pec(fdtd::Y, a, b, c));
            if (b > j0)
              go(a, b - 1, c, pec(fdtd::Y, a, b - 1, c));
            if (c < kHi)
              go(a, b, c + 1, pec(fdtd::Z, a, b, c));
            if (c > kLo)
              go(a, b, c - 1, pec(fdtd::Z, a, b, c - 1));
          }
          if (members.size() > 1) { // a node that touches no PEC edge stays 0
            ++next;
            for (const auto& [a, b, c] : members)
              pc.id[slot(a, b, c)] = next;
          }
        }
    return pc;
  };
  // The pieces of a check's first seed pair whose two nodes both touch a conductor on plane k ({0, 0} when
  // none does: then no strip is live).
  auto seedPieces = [&](const Pieces& pc, const StripCheck& ck, std::size_t k) {
    std::pair<std::uint32_t, std::uint32_t> ends{0, 0};
    for (const auto& [first, second] : ck.seeds) {
      ends = {pc.at(first[0], first[1], k), pc.at(second[0], second[1], k)};
      if (ends.first != 0 && ends.second != 0)
        return ends;
    }
    return std::pair<std::uint32_t, std::uint32_t>{0, 0};
  };
  // A plan edge the checks leave out goes back to what it was before the plan: PEC where expandGap removed
  // PEC, inserted in order so the list stays sorted for the next check's binary search.
  auto restorePec = [&](const std::string& ref, const PortEdge& pe) {
    const auto& erased = erasedPec[ref];
    const fdtd::PecEdge back{pe.edge.component, g.nodeIndex(pe.edge.i, pe.edge.j, pe.edge.k)};
    if (std::ranges::any_of(
            erased, [&](const fdtd::PecEdge& e) { return e.axis == back.axis && e.node == back.node; })) {
      const auto at = std::ranges::lower_bound(m.pecEdges, back, pecLess);
      if (at == m.pecEdges.end() || at->axis != back.axis || at->node != back.node)
        m.pecEdges.insert(at, back);
    }
  };
  // keepLiveStrips checks one plan and, when some but not all of its strips are live, keeps the live ones,
  // renumbered, and spreads the part or the port over them so the model still holds its value (the user:
  // "include the fixes", 2026-12-05). Each edge's share of a strip is unchanged; the strips in parallel go
  // from all to live, so R and L per edge scale by live / all and C by all / live (expandGap's R_edge = R n
  // dl / length, L likewise, C = C length / (n dl)). A port's source per edge is sign * share * Vs
  // (sim::buildSolver) and its strip resistance Z * parallel (sim::runOnePort), so a port needs nothing more.
  // A dropped strip's edges go back to what they were before the plan (restorePec). Returns {live, all}, or
  // nothing for a plan that is not checked (no edges, or vertical: no pad corners in its plane).
  auto keepLiveStrips = [&](const StripCheck& ck) -> std::optional<std::pair<std::size_t, std::size_t>> {
    PortPlan& pp = m.ports[ck.port];
    if (pp.edges.empty() || ck.seeds.empty() || pp.edges.front().edge.component == fdtd::Z)
      return std::nullopt;
    const std::size_t k = pp.edges.front().edge.k;
    const Axis d = pp.edges.front().edge.component;
    const Pieces pc = pieces(ck.window, k, k); // the plan's own plane (docs/lessons.md 38)
    const auto [before, after] = seedPieces(pc, ck, k);
    // per strip: the lowest and highest edge index along the gap, and its x and y node across it
    std::vector<std::array<std::size_t, 2>> ends(pp.parallel, {std::numeric_limits<std::size_t>::max(), 0});
    std::vector<std::array<std::size_t, 2>> across(pp.parallel, {0, 0});
    for (const PortEdge& pe : pp.edges) {
      const std::size_t along = d == fdtd::X ? pe.edge.i : pe.edge.j;
      auto& e = ends[pe.strip];
      e[0] = std::min(e[0], along);
      e[1] = std::max(e[1], along);
      across[pe.strip] = {pe.edge.i, pe.edge.j};
    }
    const std::size_t all = pp.parallel;
    std::size_t live = 0;
    std::vector<char> isLive(all, 0);
    for (std::size_t st = 0; st < all; ++st) {
      const auto& e = ends[st];
      if (e[0] == std::numeric_limits<std::size_t>::max())
        continue;
      const std::size_t ai = d == fdtd::X ? e[0] : across[st][0], aj = d == fdtd::X ? across[st][1] : e[0];
      const std::size_t bi = d == fdtd::X ? e[1] + 1 : across[st][0],
                        bj = d == fdtd::X ? across[st][1] : e[1] + 1;
      isLive[st] = static_cast<char>(before != 0 && pc.at(ai, aj, k) == before && pc.at(bi, bj, k) == after);
      live += isLive[st] != 0;
    }
    if (live == all || live == 0)
      return std::pair{live, all};
    const double scale = static_cast<double>(live) / static_cast<double>(all);
    std::vector<std::size_t> renumber(all, std::numeric_limits<std::size_t>::max());
    for (std::size_t st = 0, n = 0; st < all; ++st)
      if (isLive[st])
        renumber[st] = n++;
    std::vector<PortEdge> kept;
    kept.reserve(pp.series * live);
    for (const PortEdge& pe : pp.edges) {
      if (!isLive[pe.strip]) {
        restorePec(ck.ref, pe);
        continue;
      }
      PortEdge q = pe;
      q.strip = renumber[pe.strip];
      if (std::isfinite(q.edge.resistance))
        q.edge.resistance *= scale;
      q.edge.inductance *= scale;
      q.edge.capacitance /= scale;
      kept.push_back(q);
    }
    pp.edges = std::move(kept);
    pp.parallel = live;
    return std::pair{live, all};
  };
  // The shorted-cell check (2026-12-26; docs/trust.md): expandGap lays every strip from pad box to pad box,
  // so where copper of one conductor reaches into the gap (a shunt part's ground pad in a pour that fills up
  // to the clearance from the other pad) the cells over it have both nodes in that conductor. They carry no
  // voltage, and the part read its value times the fraction of the gap not over copper (a 50 ohm box read
  // 16.73 ohm with two thirds of its gap over copper, out/load-control-diag-20261225). dropShortedCells, run
  // after keepLiveStrips, finds every cell of the plan whose two nodes lie in one piece (a flood fill within
  // the same window, on the plan's plane and, for slab copper, through the slab: its other face and z edges
  // join the ends of a cell even where the copper is no wider than the strips), gives those edges back
  // (restorePec), and spreads the part or port over each strip's open length: share = dl / open (it was dl /
  // length), so R and L per edge scale by length / open and C by open / length, and a port's source per strip
  // still sums to 1. Pieces are found within the window only: pads joined by copper far away (a loop, an
  // inductance) are not a short. When the two ends lie in one piece, or a strip has no open cell, the plan is
  // shorted: it is left as it was and the caller warns. A plan without a shorted cell is not touched.
  struct ShortCut {
    std::size_t shorted = 0, cells = 0;      // cells over copper that joins their two ends; all cells
    std::size_t openLo = 0, openHi = 0;      // open cells per strip, fewest and most
    double gap = 0;                          // metres: the longest strip as laid
    double overLo = 0, overHi = 0;           // metres over copper per strip, least and most
    double lenLo = 0, lenHi = 0;             // metres open per strip, least and most
    bool joined = false, wholeStrip = false; // the ends in one piece; a strip with no open cell
    bool foreign = false;                    // some of those cells lie on a piece that holds neither end
  };
  auto dropShortedCells = [&](const StripCheck& ck) -> std::optional<ShortCut> {
    PortPlan& pp = m.ports[ck.port];
    if (pp.edges.empty() || ck.seeds.empty() || pp.edges.front().edge.component == fdtd::Z)
      return std::nullopt;
    const std::size_t k = pp.edges.front().edge.k;
    const Axis d = pp.edges.front().edge.component;
    const std::size_t kLo = std::min({slabLoNode[ck.layer], slabHiNode[ck.layer], k}),
                      kHi = std::max({slabLoNode[ck.layer], slabHiNode[ck.layer], k});
    const Pieces pc = pieces(ck.window, kLo, kHi);
    const auto [before, after] = seedPieces(pc, ck, k);
    if (before == 0) // the ends touch no copper: the live-strip check and the port-path notes speak for it
      return std::nullopt;
    ShortCut cut;
    cut.cells = pp.edges.size();
    cut.joined = before == after;
    std::vector<char> shorted(pp.edges.size(), 0);
    std::vector<double> laid(pp.parallel, 0.0), openLen(pp.parallel, 0.0);
    std::vector<std::size_t> openCells(pp.parallel, 0);
    for (std::size_t e = 0; e < pp.edges.size(); ++e) {
      const fdtd::LumpedPort& l = pp.edges[e].edge;
      const double dl = g.cellSize(d, d == fdtd::X ? l.i : l.j);
      const std::uint32_t a = pc.at(l.i, l.j, k),
                          b = d == fdtd::X ? pc.at(l.i + 1, l.j, k) : pc.at(l.i, l.j + 1, k);
      laid[pp.edges[e].strip] += dl;
      if (a != 0 && a == b) {
        shorted[e] = 1;
        ++cut.shorted;
        cut.foreign = cut.foreign || (a != before && a != after);
      } else {
        openLen[pp.edges[e].strip] += dl;
        ++openCells[pp.edges[e].strip];
      }
    }
    if (cut.shorted == 0) // nothing to drop; pads joined around the gap get the "copper of nets touch" note
      return cut;
    cut.openLo = *std::ranges::min_element(openCells);
    cut.openHi = *std::ranges::max_element(openCells);
    cut.wholeStrip = cut.openLo == 0;
    cut.gap = *std::ranges::max_element(laid);
    cut.overLo = cut.overHi = laid[0] - openLen[0];
    cut.lenLo = cut.lenHi = openLen[0];
    for (std::size_t st = 1; st < pp.parallel; ++st) {
      cut.overLo = std::min(cut.overLo, laid[st] - openLen[st]);
      cut.overHi = std::max(cut.overHi, laid[st] - openLen[st]);
      cut.lenLo = std::min(cut.lenLo, openLen[st]);
      cut.lenHi = std::max(cut.lenHi, openLen[st]);
    }
    if (cut.joined || cut.wholeStrip)
      return cut;
    std::vector<PortEdge> kept;
    kept.reserve(pp.edges.size() - cut.shorted);
    for (std::size_t e = 0; e < pp.edges.size(); ++e) {
      const PortEdge& pe = pp.edges[e];
      if (shorted[e]) {
        restorePec(ck.ref, pe);
        continue;
      }
      PortEdge q = pe;
      q.share = g.cellSize(d, d == fdtd::X ? pe.edge.i : pe.edge.j) / openLen[pe.strip];
      const double f = q.share / pe.share; // length / open
      if (std::isfinite(q.edge.resistance))
        q.edge.resistance *= f;
      q.edge.inductance *= f;
      q.edge.capacitance /= f;
      kept.push_back(q);
    }
    pp.edges = std::move(kept);
    return cut;
  };
  // a note's pieces joined in one string (no temporaries per piece)
  auto concat = [](std::initializer_list<std::string_view> parts) {
    std::string text;
    for (const std::string_view p : parts)
      text += p;
    return text;
  };
  // The live-strip check's notes and counts for one plan, given keepLiveStrips' {live, all}.
  auto noteLiveStrips = [&](const StripCheck& ck, std::size_t live, std::size_t all) {
    const std::string n = std::to_string(all), nLive = std::to_string(live),
                      dead = std::to_string(all - live);
    // the fixed text of each note, after the counts
    constexpr std::string_view portNone = " strips reaches the copper at both of its ends in the mesh, so "
                                          "the port drives only its own gap: put "
                                          "its ends on the facing edges of the copper it feeds";
    constexpr std::string_view portSome =
        " strips start or end off the copper at its ends (a rounded pad corner, as the mesh resolves it) and "
        "were left out; its source and its impedance are spread over the ";
    constexpr std::string_view partNone =
        " strips reaches both of its pads in the mesh: the part is open in the model";
    constexpr std::string_view partSome =
        " strips start or end off its pads' copper (a rounded pad corner, as the mesh resolves it) and were "
        "left out; its value is spread over the ";
    if (ck.driven) {
      m.portStrips[ck.ref] = {live, all};
      if (live == 0)
        m.notes.push_back(concat({"WARNING: CHECK port strips: ", ck.ref, ": none of its ", n, portNone}));
      else if (live < all)
        m.notes.push_back(concat({"CHECK port strips: ", ck.ref, ": ", dead, " of its ", n, portSome, nLive,
                                  " that reach both ends"}));
      return;
    }
    m.partStrips[ck.ref] = {live, all};
    if (live == 0) {
      m.notes.push_back(concat({"WARNING: CHECK part strips: ", ck.ref, ": none of its ", n, partNone}));
      return;
    }
    if (live == all)
      return;
    // the part's own note gives the strips the model now has
    const std::string was = ", " + n + " strip(s);";
    for (std::string& note : m.notes)
      if (note.starts_with("component " + ck.ref + ": ") && note.find(was) != std::string::npos) {
        note.replace(note.find(was), was.size(), ", " + nLive + " strip(s);");
        break;
      }
    m.notes.push_back(concat({"CHECK part strips: ", ck.ref, ": ", dead, " of its ", n, partSome, nLive,
                              " that reach both pads"}));
  };
  // The shorted-cell check's note for one plan (none when no cell was shorted). A shorted part is a WARNING
  // (the model is not the board); a driven port whose two ends lie in one piece already gets the port-path
  // note "its two terminals are joined" (below), which --strict refuses.
  auto noteShortedCells = [&](const StripCheck& ck, const ShortCut& cut) {
    const std::string nShort = std::to_string(cut.shorted), n = std::to_string(cut.cells);
    const std::string_view kind = ck.driven ? "port" : "part";
    if (cut.shorted == 0) // byte-identical notes for every plan without a shorted cell
      return;
    if (cut.joined || cut.wholeStrip) {
      if (ck.driven && cut.joined)
        return;
      m.notes.push_back(concat({"WARNING: CHECK ", kind, " strips: ", ck.ref,
                                ck.driven ? ": a strip lies wholly on copper of one conductor in the mesh ("
                                          : ": copper of one conductor joins its two pads in the mesh (",
                                nShort, " of its ", n, " cells across the gap lie on it), so the ", kind,
                                " is shorted in the model: keep pours and other copper out of the gap"}));
      return;
    }
    // metres as "a" or "a to b" millimetres, 3 significant digits
    auto mm = [](double lo, double hi) {
      char buf[64];
      if (hi - lo < 1e-9)
        std::snprintf(buf, sizeof buf, "%.3g", lo * 1e3);
      else
        std::snprintf(buf, sizeof buf, "%.3g to %.3g", lo * 1e3, hi * 1e3);
      return std::string(buf);
    };
    // the fixed text of the note, between its numbers
    constexpr std::string_view overCopper =
        " cells across the gap lie on copper that joins both ends of each "
        "(a pour or other copper reaching into the gap: ";
    constexpr std::string_view portForeign =
        "; some of that copper belongs to neither end, so the port touches "
        "another conductor in the model: keep copper out of its gap";
    constexpr std::string_view partForeign =
        "; some of that copper belongs to neither pad, so the part touches "
        "another conductor in the model: keep copper out from under it";
    const std::string_view foreign = !cut.foreign ? "" : ck.driven ? portForeign : partForeign;
    m.notes.push_back(
        concat({cut.foreign ? "WARNING: CHECK " : "CHECK ", kind, " strips: ", ck.ref, ": ", nShort,
                " of its ", n, overCopper, mm(cut.overLo, cut.overHi), " of the gap's ", mm(cut.gap, cut.gap),
                " mm) and were left out; its ", ck.driven ? "source and its impedance are" : "value is",
                " spread over the open ", mm(cut.lenLo, cut.lenHi), " mm of each strip", foreign}));
    if (ck.driven)
      return;
    // the part's own note gives the cells each strip now has
    const std::string was = ", " + std::to_string(m.ports[ck.port].series) + " cell(s) across the gap";
    const std::string now =
        ", " +
        (cut.openLo == cut.openHi ? std::to_string(cut.openLo)
                                  : std::to_string(cut.openLo) + " to " + std::to_string(cut.openHi)) +
        " cell(s) across the gap";
    for (std::string& note : m.notes)
      if (note.starts_with("component " + ck.ref + ": ") && note.find(was) != std::string::npos) {
        note.replace(note.find(was), was.size(), now);
        break;
      }
  };
  for (const StripCheck& ck : stripChecks) {
    if (ck.strips) {
      const auto counts = keepLiveStrips(ck);
      if (counts) {
        noteLiveStrips(ck, counts->first, counts->second);
        if (counts->first == 0) // a dead plan is reported as such and left as it was
          continue;
      }
    }
    if (const auto cut = dropShortedCells(ck))
      noteShortedCells(ck, *cut);
  }

  for (const std::string& n : sel.netNotes)
    m.notes.push_back(n);
  if (!netLeftOut.empty()) {
    std::string list;
    for (const std::string& n : netLeftOut)
      list += (list.empty() ? "" : ", ") + n;
    m.notes.push_back("left out of the model by the net selection (copper and vias on): " + list);
  }
  for (const std::string& owner : leftOut)
    m.notes.push_back("left out of the model by the selection: " + owner);
  // Two-terminal parts (two pads on two nets) are not modelled yet: the gap between their pads is open.
  {
    std::string fitted, unfitted;
    for (const Component& c : s.components) {
      if (!sel.includes(c.ref) || c.pads.size() != 2 || c.pads[0].net == c.pads[1].net ||
          lumpedRefs.count(c.ref))
        continue;
      (c.dnp ? unfitted : fitted) += (c.dnp ? unfitted : fitted).empty() ? c.ref : ", " + c.ref;
    }
    if (!fitted.empty())
      m.notes.push_back(
          "two-terminal parts whose value is not a resistance, capacitance or inductance are not modelled "
          "yet (ferrite beads, part numbers): the gap between their pads is an open circuit; give "
          "them values to model them: " +
          fitted);
    if (!unfitted.empty())
      m.notes.push_back("do not populate, left open between the pads: " + unfitted);
  }
  if (anySlab) {
    m.notes.push_back(
        "copper is modelled as slabs of its finished thickness (" + slabNote +
        "): z cells of that size, so a smaller time step; a layer without a thickness stays a sheet");
  } else {
    m.notes.push_back(
        "copper is modelled as zero-thickness PEC sheets; dielectric thickness is used as given");
  }
  // A WARNING, which `submit --strict` refuses: a slab run whose copper stayed sheet is not the model asked
  // for; its files equal the sheet run's (four void runs, 2026-12-08; docs/lessons.md 45).
  for (const std::string& name : z.noThickness)
    m.notes.push_back(
        "WARNING: copper layer " + name +
        " has no thickness in the snapshot or the settings, so it is a sheet in the slab model: give the "
        "stackup a copper thickness or set copper_outer_um / copper_inner_um");
  for (const PortPlan& pp : m.ports)
    for (const PortEdge& pe : pp.edges)
      copper.opened.push_back(3 * static_cast<std::uint64_t>(g.nodeIndex(pe.edge.i, pe.edge.j, pe.edge.k)) +
                              static_cast<std::uint64_t>(pe.edge.component));
  const std::vector<std::string> found = continuityNotes(s, sel, plan.checks, copper, &m.bridges);
  m.notes.insert(m.notes.end(), found.begin(), found.end());
  // Port paths: follow the conductor from each port's two terminals (docs/PLAN.md, plugin lessons 2).
  if (!m.ports.empty()) {
    const std::size_t nx = g.nodes(fdtd::X), ny = g.nodes(fdtd::Y), nodes = nx * ny * g.nodes(fdtd::Z);
    std::vector<std::uint32_t> parent(nodes);
    for (std::size_t i = 0; i < nodes; ++i)
      parent[i] = static_cast<std::uint32_t>(i);
    auto find = [&](std::uint32_t a) {
      while (parent[a] != a)
        a = parent[a] = parent[parent[a]];
      return a;
    };
    auto stride = [&](fdtd::Axis a) { return a == fdtd::X ? std::size_t{1} : a == fdtd::Y ? nx : nx * ny; };
    for (const auto& e : m.pecEdges) {
      const auto a = find(static_cast<std::uint32_t>(e.node)),
                 b = find(static_cast<std::uint32_t>(e.node + stride(e.axis)));
      if (a != b)
        parent[a] = b;
    }
    // A metal body is a block of conducting cells: all eight corners of each of its cells are one conductor.
    for (std::size_t k = 0; k < g.cells(fdtd::Z); ++k)
      for (std::size_t j = 0; j < g.cells(fdtd::Y); ++j)
        for (std::size_t i = 0; i < g.cells(fdtd::X); ++i) {
          if (!m.materials[m.cellMaterial[g.cellIndex(i, j, k)]].pec)
            continue;
          const auto base = find(static_cast<std::uint32_t>(g.nodeIndex(i, j, k)));
          for (std::size_t dk = 0; dk < 2; ++dk)
            for (std::size_t dj = 0; dj < 2; ++dj)
              for (std::size_t di = 0; di < 2; ++di) {
                const auto other = find(static_cast<std::uint32_t>(g.nodeIndex(i + di, j + dj, k + dk)));
                if (other != find(base))
                  parent[other] = find(base);
              }
        }
    std::vector<std::uint32_t> size(nodes, 0); // conductor edges per component
    for (const auto& e : m.pecEdges)
      ++size[find(static_cast<std::uint32_t>(e.node))];
    for (const PortPlan& pp : m.ports) {
      if (pp.lumped || pp.edges.empty())
        continue;
      std::set<std::uint32_t> low, high;
      std::size_t lowEdges = 0, highEdges = 0;
      auto along = [&](const PortEdge& pe) { // index of the edge's lower node along the gap
        const auto& l = pe.edge;
        return l.component == fdtd::X ? l.i : l.component == fdtd::Y ? l.j : l.k;
      };
      std::size_t minC = ~std::size_t{0}, maxC = 0;
      for (const PortEdge& pe : pp.edges) {
        minC = std::min(minC, along(pe));
        maxC = std::max(maxC, along(pe));
      }
      for (const PortEdge& pe :
           pp.edges) { // only the two ends of the gap are terminals, not the cells between
        const auto& l = pe.edge;
        const std::size_t a = g.nodeIndex(l.i, l.j, l.k), b = a + stride(l.component);
        if (along(pe) == minC)
          low.insert(find(static_cast<std::uint32_t>(a)));
        if (along(pe) == maxC)
          high.insert(find(static_cast<std::uint32_t>(b)));
      }
      for (auto r : low)
        lowEdges += size[r];
      for (auto r : high)
        highEdges += size[r];
      const bool joined =
          std::any_of(low.begin(), low.end(), [&](std::uint32_t r) { return high.count(r) > 0; });
      if (joined)
        m.notes.push_back("port '" + pp.name +
                          "': its two terminals are joined by copper (a DC short between them): fine for a "
                          "shunt-fed antenna, otherwise the feed is grounded somewhere");
      else if (std::min(lowEdges, highEdges) < 4)
        m.notes.push_back("port '" + pp.name + "': one terminal touches almost no copper (" +
                          std::to_string(std::min(lowEdges, highEdges)) +
                          " conductor edges), so it floats: move the port onto a track or plane");
    }
  }
  return m;
}

std::optional<DielectricLossNote> dielectricLossNote(const Model& m, double centreFrequencyHz,
                                                     double sweepMinHz, double sweepMaxHz) {
  // How far the model's loss may stray from a real laminate's before the run says so: 25 % (a ratio of 1.25
  // or 0.8, symmetric on a log scale). Below that the error is smaller than the uncertainty in the loss
  // tangent itself: most loss tangents in data/fab_profiles.json are marked assumed or come from a datasheet
  // figure at one frequency, and the laminates there differ by more than that. Judged at the reported
  // sweep's ends (the sweep margin included), so a narrow channel band stays quiet while a wide band, or a
  // 0.5-5 GHz test run (6.5x off at its low end, docs/lessons.md 37), gets the note.
  constexpr double kRatioLimit = 1.25;
  const bool lossy =
      std::ranges::any_of(m.materials, [](const fdtd::Material& mat) { return !mat.pec && mat.sigma > 0; });
  if (!lossy || !(centreFrequencyHz > 0) || !(sweepMinHz > 0) || !(sweepMaxHz > 0))
    return std::nullopt;
  DielectricLossNote n;
  n.centreHz = centreFrequencyHz;
  n.lowHz = sweepMinHz;
  n.highHz = sweepMaxHz;
  n.lowRatio = centreFrequencyHz / sweepMinHz;
  n.highRatio = centreFrequencyHz / sweepMaxHz;
  if (n.lowRatio <= kRatioLimit && n.highRatio >= 1 / kRatioLimit)
    return std::nullopt;
  char buf[640];
  std::snprintf(
      buf, sizeof buf,
      "dielectric loss is exact only at f0 = %.3g GHz (the band center): each loss tangent is one "
      "conductivity set there, while a real laminate's loss grows about in proportion to f, so over "
      "the sweep the model's loss is f0/f times a real laminate's (%.3gx at %.3g GHz, %.3gx at "
      "%.3g GHz), and so is an efficiency read away from f0. A low-band reading through a line "
      "includes this leak (docs/lessons.md 37): narrow the band, or read the OPEN's Re Y / Im Y in "
      "the same run, before trusting a low-band resistive reading.",
      centreFrequencyHz * 1e-9, n.lowRatio, sweepMinHz * 1e-9, n.highRatio, sweepMaxHz * 1e-9);
  n.text = buf;
  return n;
}

} // namespace board
