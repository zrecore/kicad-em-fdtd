// Voxelizer: board snapshot + user's component selection -> FDTD grid, materials and PEC sheets.
// Copper is a zero-thickness PEC sheet on the dielectric interface (staircased to the grid); a copper layer's
// own thickness is not modelled and the stackup's dielectric thickness is used as given. Vias are PEC
// columns.
#pragma once
#include <array>
#include <map>
#include <optional>
#include <set>
#include <string>
#include <vector>

#include "board/mesh.hpp"
#include "board/parts.hpp"
#include "board/snapshot.hpp"
#include "fdtd/solver.hpp"

namespace board {

// Which footprints take part in the model. Board-level items (owner "") are always included.
// How a component's body (its footprint outline extruded by its height) enters the model. Ignore leaves it
// out (the default: only its copper is modelled); Dielectric fills it with a lossless dielectric of the given
// permittivity; Metal makes it a perfect conductor (a shield can, a connector shell).
enum class BodyKind { Ignore, Dielectric, Metal };
struct BodyTreatment {
  BodyKind kind = BodyKind::Ignore;
  double epsilonR = 4.0;    // Dielectric only; a labelled default, the user's to set
  double lossTangent = 0.0; // Dielectric only: 0 is lossless
  std::string label; // how well the model matches a datasheet, printed in the run notes; empty: assumed
};

struct RefineBox { // board coordinates, metres: cells of size `cell` inside the box, graded outward
  double x0, y0, x1, y1, cell;
};

// Grid lines taken verbatim inside a box (board coordinates, metres; an experiment option, --fixed-lines,
// docs/PLAN.md item 3): the x lines between x0 and x1 and the y lines between y0 and y1 replace the graded,
// snapped lines there (board::spliceFixedLines), exempt from snap-target merging and the drop rule.
struct FixedLines {
  double x0, y0, x1, y1;
  std::vector<double> xs, ys;
};

struct Selection {
  bool all = true;
  std::set<std::string> owners; // used when all == false
  BodyTreatment defaultBody;    // for every selected component without its own entry
  double defaultBodyHeight = 0; // metres, for a body whose snapshot gives no height
  std::map<std::string, BodyTreatment> bodies;
  std::map<std::string, PartTreatment> parts; // per two-terminal part; absent means Auto
  bool netFilter = false;                     // net-driven selection (board/netwalk.hpp): keep only `nets`
  std::set<std::string> nets;                 // the nets kept: the walk's plus ground
  std::set<std::string> pickedNets;           // what the user picked (the walk starts here)
  std::vector<std::string> netNotes;          // why each part and net is in, for the run summary
  std::vector<RefineBox> refine;        // extra fine-cell boxes the user switched on (suggestions or typed)
  std::vector<std::string> refineNotes; // why each suggested box in `refine` is there, for the run summary
  std::vector<FixedLines> fixedLines;   // typed --fixed-lines boxes (an experiment option; never saved)
  bool netIncluded(const std::string& net) const { return !netFilter || nets.count(net) > 0; }
  bool includes(const std::string& owner) const { return owner.empty() || all || owners.count(owner) > 0; }
  BodyTreatment bodyOf(const std::string& ref) const {
    const auto it = bodies.find(ref);
    return it == bodies.end() ? defaultBody : it->second;
  }
};

// What the continuity checks (board/continuity.hpp) look for, metres. 0 turns a check off; all are off by
// default, so that a model made by a test or a tool is the same as before they existed. The app sets them
// from its settings.
struct ContinuityPlan {
  double minExtent =
      0; // breaks, bridges and layout breaks: pieces at least this long (0: those checks are off)
  double floatExtent = 0; // floating copper: pieces at least this long (0: off)
  double floatReach = 0;  // floating copper: within this distance of a port
  std::size_t shown = 3;  // lines of one kind before "and N more"; 0: all (the cross-check reads them all)
};

struct GridPlan {                     // metres
  double lateralCell;                 // x and y cell size (the coarse size when refinement boxes are given)
  double maxDielectricCell;           // cells per dielectric layer = ceil(thickness / this)
  double airMargin;                   // free space around the board on every side
  double airCell;                     // target cell size in that margin (z direction)
  std::vector<RefineBox> refine = {}; // empty: uniform lateral cells; else graded with ratio 1.3
  bool snapToGeometry = false;        // put grid lines on copper, outline and port edges (accuracy)
  double airNearCell = 0;             // z cell size in the air next to the board (0: airCell throughout)
  double airNearHeight = 0;           // that fine layer's thickness, then cells grow by 1.3 up to airCell
  double airGrowth = 1.3; // air cells grow from the adjacent board cell by this ratio up to airCell (1: even)
  bool copperSlab = false;    // copper layers with a thickness fill z cells of that thickness, not a sheet
  double lateralGrowth = 1.3; // lateral cells grow by at most this ratio from a refinement box outward
  bool hardCellLimit = false; // a lateral cell never exceeds its box's or the coarse size (gradedEdges)
  ContinuityPlan checks = {}; // sanity checks of the copper, as notes; they never change the model
  std::vector<FixedLines> fixedLines = {}; // lines taken verbatim inside a box (empty: the mesh as always)
  // Size limits, checked before anything grid-sized is allocated (MeshLimit); 0 turns each off, so a model
  // made by a test or a tool is the same as before they existed. The app sets them from max_lines_per_axis
  // and the machine's total memory (app::prepare; never the available figure, which moves with other
  // programs).
  std::size_t maxLinesPerAxis = 0; // lines (nodes) along any one axis
  double memoryBudgetBytes = 0;    // the voxelizer's own cell arrays must fit (the machine's total memory)
};

// What the voxelizer itself holds per cell at most, for GridPlan::memoryBudgetBytes: the material id (1 B), a
// component body's owner id (2 B, when a body is modelled) and a continuity piece id (4 B, in a check window
// that can cover the grid). The run's own arrays come later and are checked against the run's estimate.
inline constexpr double kVoxelBytesPerCell = 7.0;

// A refinement box around every port, `pad` larger on each side, with cells of size `cell`.
std::vector<RefineBox> refineAroundPorts(const Snapshot& s, double cell, double pad);

// One port, expanded into primitive lumped edges: `series` cells in a row, `parallel` such strips side by
// side. Strip resistance is R * parallel so the strips together present R; within a strip each edge takes the
// share dl/L of the resistance and of the source voltage. V = sum over one strip of sign * E * dl; I = sum
// over strips. A strip may keep fewer than `series` cells: the cells over copper that already joins their two
// ends are left out (the shorted-cell check, 2026-12-26), and L is then the strip's open length.
struct PortEdge {
  fdtd::LumpedPort edge; // voltage waveform left empty: the runner fills it with sign * share * Vs(t)
  std::size_t strip;
  double share; // dl / L, L the strip's length (its open length when shorted cells were left out)
  double sign;  // +1 if the positive terminal is at the lower coordinate
};
struct PortPlan {
  std::string name;
  double impedance;
  std::size_t series = 0, parallel = 0; // series: the cells laid across the gap (a strip may keep fewer)
  std::vector<PortEdge> edges;
  bool lumped = false; // a resistor or capacitor part across a gap: a passive load, never the driven port
};

// One place where the mesh joins copper that is apart on the board: every one the "CHECK bridge" notes
// count, of which the notes show only the first three (docs/lessons.md 30: a cut list read as whole). Items
// are numbered as CopperTag::item: shapes first, then vias.
struct MeshBridge {
  std::size_t item = 0;           // the largest shape of the copper that the mesh joins to another conductor
  std::size_t joinedTo = 0;       // the largest shape of the conductor it is joined to
  std::size_t contact = 0;        // the item it touches at the contact nearest to a port
  std::string label, joinedLabel; // the net and layer of each, or "shape N" on a board without nets
  double x = 0, y = 0;            // the contact, board coordinates, metres
  std::size_t nodes = 0;          // grid nodes where the two touch
  double extent = 0;              // metres: how far the joined copper reaches
  bool direct = true;             // false: joined through other copper
  double rank = 0;                // the notes' order: size over distance to the nearest port
};

// Long copper edges inside a refinement box closer together than half its cell, which became one snap target
// at the mean the voxelizer computed (each edge segment counts once, so a position drawn twice weighs twice).
// Board coordinates, metres: the distinct positions in increasing order, the mean used, and the box's cell.
struct SnapMerge {
  std::vector<double> sources;
  double mean = 0;
  double boxCell = 0;
};

struct Model {
  fdtd::Grid grid;
  std::vector<fdtd::Material> materials; // id 0 is air
  // Per material id: the loss tangent its conductivity was made from at f0 (0 for air, metal and lossless
  // materials) and a name for messages (the layer's, or "component body"); the wideband dielectric model
  // (board/dielectric.hpp) reads them. A model built by hand may leave them empty: every material counts as
  // lossless there.
  std::vector<double> materialLossTangent;
  std::vector<std::string> materialName;
  // The run's Debye pole frequencies (Hz) when the wideband dielectric model is on and the board has a lossy
  // dielectric; empty for the constant model (fdtd::Solver::setPoles).
  std::vector<double> poleHz;
  std::vector<std::uint8_t> cellMaterial;
  std::vector<fdtd::PecEdge> pecEdges;
  std::vector<PortPlan> ports;
  std::vector<std::string> notes;    // what was left out or simplified, for the run summary
  std::set<std::string> fittedParts; // two-terminal parts put between their pads by value (a lumped R, L, C
                                     // or a short): the ones whose tolerance the notes name
  std::vector<std::size_t> copperPlaneNode; // z node index of each stackup entry (copper only, else 0)
  double originX = 0, originY = 0;          // board coordinates of grid node (0, 0)
  std::vector<double> boardX, boardY; // the x and y lines in board coordinates (metres) before the shift to
                                      // grid coordinates, exactly (--grid-lines-out writes them)
  std::vector<MeshBridge> bridges;    // all of them, highest rank first (empty: checks off or none)
  // The part-strips check: per lumped part (in-plane), its strips that reach both pads and all that the gap
  // spans; the plan keeps only the live ones and holds the part's value over them (docs/sanity-checks.md).
  std::map<std::string, std::pair<std::size_t, std::size_t>> partStrips;
  // The same for each in-plane driven port with more than one strip (2026-12-25): its strips that reach the
  // copper at both ends and all that its width spans; the plan keeps only the live ones, with the port's
  // impedance and source spread over them, unless none is live (then the plan is left as it was).
  std::map<std::string, std::pair<std::size_t, std::size_t>> portStrips;
  // What snapping did not do, per lateral axis (0: x, 1: y; board coordinates, metres), as reports only (the
  // lines are made the same way without them): the targets that got no line (gradedEdges) and the edges
  // merged into one target. Those inside a --fixed-lines box are left out: its lines replace the snapped ones
  // there and its own note counts the targets that sit off a line.
  std::array<std::vector<SnapDrop>, 2> snapDropped;
  std::array<std::vector<SnapMerge>, 2> snapMerged;
};

// centreFrequencyHz sets the conductivity that represents dielectric loss tangent. Throws MeshLimit
// (board/mesh.hpp) before the grid's arrays are allocated when an axis would have more lines than
// plan.maxLinesPerAxis or the cell arrays would take more than plan.memoryBudgetBytes, and SnapshotError for
// a snapshot it cannot model (no dielectric layer; copper, a via end or a port on a layer the stackup lacks).
Model voxelize(const Snapshot& s, const Selection& selection, const GridPlan& plan, double centreFrequencyHz);

// The run note that says the model's dielectric loss is exact only at f0 (docs/lessons.md 37): `text` for the
// notes, and the numbers it states. Frequencies in Hz; a ratio is the model's loss over a real laminate's.
struct DielectricLossNote {
  double centreHz = 0;                // f0, where each loss tangent became a conductivity
  double lowHz = 0, highHz = 0;       // the ends of the reported sweep
  double lowRatio = 0, highRatio = 0; // f0 / f at each end
  std::string text;
};

// The note for a model voxelized at centreFrequencyHz whose S11 is reported from sweepMinHz to sweepMaxHz:
// present when the model has a lossy dielectric (a non-PEC material with conductivity above zero) and f0/f
// at either end of the sweep is outside 0.8 to 1.25; empty otherwise.
std::optional<DielectricLossNote> dielectricLossNote(const Model& m, double centreFrequencyHz,
                                                     double sweepMinHz, double sweepMaxHz);

} // namespace board
