// Point-in-polygon and distance helpers on the board plane (metres), shared by the voxelizer and the
// continuity checks: the two must agree on what "on the copper's edge" means, or a check would report its own
// rounding as a fault of the board.
#pragma once
#include <algorithm>
#include <cmath>
#include <cstddef>
#include <limits>

#include "board/snapshot.hpp"

namespace board {

// Even-odd ray casting; a point exactly on an edge is decided by rounding (see insideShapeOrOn).
inline bool insideRing(const Ring& r, double x, double y) {
  bool in = false;
  for (std::size_t a = 0, b = r.size() - 1; a < r.size(); b = a++)
    if ((r[a].y > y) != (r[b].y > y) && x < (r[b].x - r[a].x) * (y - r[a].y) / (r[b].y - r[a].y) + r[a].x)
      in = !in;
  return in;
}

// The distance from a point to the segment p-q.
inline double distanceToSegment(const Point& p, const Point& q, double x, double y) {
  const double ex = p.x - q.x, ey = p.y - q.y;
  const double t =
      std::clamp(((x - q.x) * ex + (y - q.y) * ey) / std::max(ex * ex + ey * ey, 1e-300), 0.0, 1.0);
  return std::hypot(x - (q.x + t * ex), y - (q.y + t * ey));
}

// The distance from a point to a ring's border, inside or outside.
inline double distanceToRing(const Ring& r, double x, double y) {
  double best = std::numeric_limits<double>::max();
  for (std::size_t a = 0, b = r.size() - 1; a < r.size(); b = a++)
    best = std::min(best, distanceToSegment(r[a], r[b], x, y));
  return best;
}

// Inside the shape, where a point on its edge (within `tol`, metres) counts as inside, on every side.
// The even-odd ray test decides a point exactly on an edge by rounding, so with grid lines snapped onto a
// copper edge one wall of a slab could be claimed and the opposite one not. A hole's edge is copper too.
inline bool insideShapeOrOn(const CopperShape& s, double x, double y, double tol = 1e-7) {
  if (!insideRing(s.outer, x, y) && distanceToRing(s.outer, x, y) > tol)
    return false;
  return std::ranges::none_of(
      s.holes, [&](const Ring& h) { return insideRing(h, x, y) && distanceToRing(h, x, y) > tol; });
}

} // namespace board
