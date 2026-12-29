// 1D graded mesh: coarse cells of size hMax, fine cells inside the refinement intervals, and a smooth
// transition between them (neighbouring cell sizes differ by at most `ratio`).
#pragma once
#include <cstddef>
#include <stdexcept>
#include <vector>

namespace board {

struct Refinement { // metres, along one axis
  double lo, hi, cell;
};

// A mesh refused for its size before it was allocated: more lines than the cap, a cell below the smallest
// allowed, or arrays larger than the memory the plan may take (out/resource-audit-20261228/REPORT.md, 1.2).
// The message names the figures and the setting that sets the limit.
struct MeshLimit : std::runtime_error {
  using std::runtime_error::runtime_error;
};

// How many size-field samples gradedEdges may lay per allowed line: the field is sampled at a quarter of the
// finest cell over the whole span, so a fine box in a wide domain needs far more samples than lines. 256 per
// line (5.1 M samples, 82 MB, at the 20000-line cap) is 32 x the most a real grid needed (0.4 m at a 0.01 mm
// cell: 160 k samples).
inline constexpr std::size_t kSizeSamplesPerLine = 256;

// Node positions from lo to hi (both exact). Before snapping, cells inside a refinement never exceed its
// cell, others never exceed hMax, except that the last cell may reach 1.5 * hMax (a sliver is merged into its
// neighbor, because the smallest cell sets the time step).
// `snap` lists positions (for example copper edges) that must land exactly on a grid line: the nearest edge
// is moved there and the shift is tapered over a few neighboring cells, so the cell count is kept. A shift
// that would leave a cell under 60 % of its size is not made (that position gets no line). How far a cell may
// GROW is not limited: between two snapped lines it can be 1.7 times its box's cell (measured on the TI
// board, docs/trust.md), unless `hardLimit` is on: then the free lines of a stretch between two snapped ones
// are laid again, with more cells, wherever a cell of it is larger than asked, the coarse ones and the last
// one included. No snapped line moves; the smallest cell made is about half of what the place asks for.
// Throws std::invalid_argument for a span, coarse cell or refinement that is not a finite positive size, and,
// when `maxLines` is not 0, MeshLimit before allocating if the lines would exceed it (the coarse cells alone,
// the size field's kSizeSamplesPerLine * maxLines samples, or the lines laid).
std::vector<double> gradedEdges(double lo, double hi, double hMax, const std::vector<Refinement>& fine,
                                double ratio = 1.3, const std::vector<double>& snap = {},
                                bool hardLimit = false, std::size_t maxLines = 0);

// Fixed lines (an experiment option, docs/PLAN.md item 3, 2026-12-23): `edges` with every line between the
// first and last of `lines` replaced by `lines` verbatim, so one region's lines can be held identical across
// a mesh series whatever the coarse cell. Graded lines within half an end spacing outside the fixed span are
// dropped too, so the cell where the two meet is at least half the fixed end spacing; lines farther out are
// kept unchanged. Metres. Throws std::invalid_argument unless `lines` has at least two strictly increasing
// positions strictly inside (edges.front(), edges.back()).
std::vector<double> spliceFixedLines(const std::vector<double>& edges, const std::vector<double>& lines);

} // namespace board
