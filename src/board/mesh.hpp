// 1D graded mesh: coarse cells of size hMax, fine cells inside the refinement intervals, and a smooth
// transition between them (neighbouring cell sizes differ by at most `ratio`).
#pragma once
#include <vector>

namespace board {

struct Refinement { // metres, along one axis
  double lo, hi, cell;
};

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
std::vector<double> gradedEdges(double lo, double hi, double hMax, const std::vector<Refinement>& fine,
                                double ratio = 1.3, const std::vector<double>& snap = {},
                                bool hardLimit = false);

} // namespace board
