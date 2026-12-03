// Which copper is joined to which, from the board's shapes and vias alone: no grid, no net names. It is the
// reference the mesh is compared with (a trace the mesh breaks, a gap it bridges) and what finds copper that
// is joined to nothing. A via joins whatever copper it lands in on the layers it spans; there is no size
// threshold, because one (copper above 400 mm2) left a 138 mm2 ground plate floating in the TI model
// (docs/lessons.md, 24). Pure logic, no solver.
#pragma once
#include <cstdint>
#include <string>
#include <vector>

#include "board/snapshot.hpp"
#include "board/voxelize.hpp"

namespace board {

// The pieces of copper of a board: two shapes or vias with the same number are one conductor. -1: not in the
// model.
struct Pieces {
  std::vector<int> ofShape; // one per Snapshot::copper
  std::vector<int> ofVia;   // one per Snapshot::vias
  int count = 0;
};

// Two shapes of one layer are joined if they overlap or touch (within 0.1 um, as the voxelizer's own inside
// test); a via joins the shapes its pad reaches on each layer of its span. Shapes and vias the selection
// leaves out are -1. Parts (0 ohm links, matching components) and metal bodies join nothing here.
Pieces boardPieces(const Snapshot& s, const Selection& sel);

// One conductor edge of the mesh and the copper that made it: edge = 3 * lower node + axis; item = the
// shape's index, or the number of shapes plus the via's index.
struct CopperTag {
  std::uint64_t edge;
  std::uint32_t item;
};

// The mesh's side of the comparison, as the voxelizer made it.
struct MeshCopper {
  const fdtd::Grid& grid;
  double originX = 0, originY = 0;   // board coordinates of grid node (0, 0)
  std::vector<CopperTag> tags;       // every edge the copper and the vias made, before any port opened one
  std::vector<std::uint64_t> opened; // edges a port or a two-terminal part opened on purpose
};

// The checks, as lines for the run summary, each starting with "CHECK " (a layout break with "WARNING: CHECK
// ": it is a fault of the board itself, and the one a cut antenna trace gives): a break (one conductor on the
// board, several in the mesh), a bridge (several on the board, one in the mesh), a layout break (copper of a
// net the port reaches that the port does not reach) and floating copper (a long piece near a port that is
// joined to neither of its terminals by copper or by a fitted two-terminal part; parts with three or more
// pads are not followed, so the copper behind an IC counts). At most three lines of a kind, the highest
// ranked first, the last one counting the rest. A check that cannot run says so: silence means checked and
// clean.
// `bridges`, when given, receives every bridge the notes count, highest rank first, not only the shown ones.
std::vector<std::string> continuityNotes(const Snapshot& s, const Selection& sel, const ContinuityPlan& plan,
                                         const MeshCopper& mesh, std::vector<MeshBridge>* bridges = nullptr);

} // namespace board
