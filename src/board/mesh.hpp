// 1D graded mesh: coarse cells of size hMax, fine cells inside the refinement intervals, and a smooth
// transition between them (neighbouring cell sizes differ by at most `ratio`).
#pragma once
#include <cstddef>
#include <cstdint>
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

// A snap target this close to a line (metres) sits on it: the tolerance gradedEdges already used for a target
// an earlier one had claimed and for the lines the hard cell limit keeps.
inline constexpr double kOnLineM = 1e-12;

// The 60 % rule: a snap is not made when it would leave a cell under this fraction of the size it had before
// any snap, so a snap never makes a sliver that would set a much smaller time step (docs/trust.md, "The
// mesher drops or averages snap targets": what it costs is not measured).
inline constexpr double kSnapMinShrink = 0.6;

// Why a snap target got no grid line (gradedEdges). Squeeze: the 60 % rule; NoFreeLine: every inner line was
// already on an earlier target; TooFewLines: the line has fewer than 5 lines, so nothing is snapped;
// Outside: the target lies outside lo..hi; Displaced: it lay on a line that a later target's taper moved off.
enum class SnapDropReason : std::uint8_t { Squeeze, NoFreeLine, TooFewLines, Outside, Displaced };

// What held a Squeeze back on the side of the cell that would have shrunk: a line already snapped to an
// earlier target, the end of the line, or (neither within the 3-line taper) the first line the taper leaves.
enum class SnapLimit : std::uint8_t { None, SnappedLine, DomainEnd, Taper };

// One snap target left without a grid line, in the coordinates gradedEdges was given (metres). The cell and
// limit fields are set for Squeeze only; `nearest` is the line the target would have moved (Squeeze,
// Displaced: the nearest line in the final grid), else 0.
struct SnapDrop {
  double target = 0;
  SnapDropReason reason = SnapDropReason::Squeeze;
  double nearest = 0;
  double cellLo = 0, cellHi = 0; // the cell that would have shrunk, as it was before any snap
  double shrink = 0;             // its size after the move over that size (below kSnapMinShrink)
  SnapLimit limit = SnapLimit::None;
  double limitAt = 0; // where the line that held the taper back sits (SnappedLine, DomainEnd, Taper)
};

// Node positions from lo to hi (both exact). Before snapping, cells inside a refinement never exceed its
// cell, others never exceed hMax, except that the last cell may reach 1.5 * hMax (a sliver is merged into its
// neighbor, because the smallest cell sets the time step).
// `snap` lists positions (for example copper edges) that must land exactly on a grid line: the nearest edge
// is moved there and the shift is tapered over a few neighboring cells, so the cell count is kept. A shift
// that would leave a cell under 60 % of its size is not made (that position gets no line; `dropped` below
// says which and why). How far a cell may
// GROW is not limited: between two snapped lines it can be 1.7 times its box's cell (measured on the TI
// board, docs/trust.md), unless `hardLimit` is on: then the free lines of a stretch between two snapped ones
// are laid again, with more cells, wherever a cell of it is larger than asked, the coarse ones and the last
// one included. No snapped line moves; the smallest cell made is about half of what the place asks for.
// Throws std::invalid_argument for a span, coarse cell or refinement that is not a finite positive size, and,
// when `maxLines` is not 0, MeshLimit before allocating if the lines would exceed it (the coarse cells alone,
// the size field's kSizeSamplesPerLine * maxLines samples, or the lines laid).
// `dropped`, when given, receives every distinct target (positions within kOnLineM are one) that has no line
// within kOnLineM in the returned lines, in increasing order, each with its reason; it is only written to,
// never read, so the lines are the same with or without it.
std::vector<double> gradedEdges(double lo, double hi, double hMax, const std::vector<Refinement>& fine,
                                double ratio = 1.3, const std::vector<double>& snap = {},
                                bool hardLimit = false, std::size_t maxLines = 0,
                                std::vector<SnapDrop>* dropped = nullptr);

// Fixed lines (an experiment option, docs/PLAN.md item 3, 2026-12-23): `edges` with every line between the
// first and last of `lines` replaced by `lines` verbatim, so one region's lines can be held identical across
// a mesh series whatever the coarse cell. Graded lines within half an end spacing outside the fixed span are
// dropped too, so the cell where the two meet is at least half the fixed end spacing; lines farther out are
// kept unchanged. Metres. Throws std::invalid_argument unless `lines` has at least two strictly increasing
// positions strictly inside (edges.front(), edges.back()).
std::vector<double> spliceFixedLines(const std::vector<double>& edges, const std::vector<double>& lines);

} // namespace board
