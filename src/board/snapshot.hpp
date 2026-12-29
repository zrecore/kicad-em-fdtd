// Board snapshot: the one format the KiCAD plugin writes and the native app reads (docs/snapshot.md).
// All lengths are metres: the plugin converts from KiCAD's nanometres at the board boundary.
#pragma once
#include <map>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

namespace board {

struct Point {
  double x, y;
};
using Ring = std::vector<Point>;

struct Layer { // stackup entry, top to bottom
  std::string name;
  bool copper = false; // the model treats copper layers as zero-thickness PEC sheets on the interfaces
  // thickness: a dielectric's (> 0); a copper layer's finished thickness, 0 when unknown. Only the feed-line
  // impedance estimate uses the copper value; the solver model keeps sheets.
  double thickness = 0, epsilonR = 1, lossTangent = 0; // epsilonR and lossTangent: dielectric only
};

struct CopperShape {             // one filled polygon of copper (a pad, a track outline, a zone fill)
  std::string layer, owner, net; // owner: footprint reference, or "" for board-level copper
  Ring outer;
  std::vector<Ring> holes;
};

struct Via {
  double x, y, diameter, drill;
  std::string net, owner;
  std::string from, to; // copper layers it joins (blind or micro via); both empty: through all layers
};

struct ComponentPad { // a footprint's pad: what a two-terminal part's two ends are
  std::string number, net;
  double x, y; // board position, metres
};

struct Component {
  std::string ref, value, layer;
  double x, y;
  Ring body; // footprint outline on the board plane (courtyard or bounding box); empty: unknown
  std::vector<ComponentPad> pads;            // empty: the exporter gave none
  bool dnp = false;                          // do not populate: not fitted, so open between its pads
  std::string mounting;                      // "smd", "through_hole" or empty
  std::map<std::string, std::string> fields; // the footprint's own fields by name ("Tolerance": "1%");
                                             // empty if the exporter wrote none
  double bodyHeight = 0; // metres above (top side) or below (bottom side) the board surface; 0: not given,
                         // the run's default height applies
  double bodyOffset = 0; // metres from the board surface to the body's near face: a metal strip on top of a
                         // part; negative: the near face is below the surface (a connector block hanging
                         // through an edge notch), where the body fills only air, never the board
};

// A lumped port across a gap in one copper layer: from point a (positive) to point b (negative), along x or
// y, over `width` (a strip of parallel edges). Reference impedance in ohm.
struct PortDef {
  std::string name, layer,
      layerB; // layerB non-empty: a vertical port from `layer` (positive) down/up to layerB
  Point a, b;
  double width = 0, impedance = 50;
  std::string netA, netB; // the nets of its two terminals if the exporter told them; empty: not told
};

// A copper zone of the open board that KiCad has not filled (one it has filled and found no room for is not
// here).
struct UnfilledZone {
  std::string name;
  std::vector<std::string> layers;
};

struct Snapshot {
  std::string boardName, kicadVersion;
  std::string
      drcKey; // which check of KiCad's belongs to this board (app/drc_gate.hpp); empty: none was asked for
  Ring outline;
  std::vector<Ring> cutouts; // holes in the board (routed slots, openings): no dielectric inside
  // Optional: the board without its panel frame (outline and cutouts above are as drawn on Edge.Cuts).
  bool hasBoardProper = false;
  Ring properOutline;
  std::vector<Ring> properCutouts;
  std::vector<Layer> stackup;
  std::vector<CopperShape> copper;
  std::vector<Via> vias;
  std::vector<Component> components;
  std::vector<PortDef> ports;
  std::vector<UnfilledZone> unfilledZones;
};

struct SnapshotError : std::runtime_error {
  using std::runtime_error::runtime_error;
};

// Replaces the outline and cutouts by the board proper and drops copper, vias and parts that lie off it.
// Returns false (and changes nothing) when the snapshot carries no board proper.
bool restrictToBoardProper(Snapshot& s);

// The largest coordinate or thickness a snapshot may hold, metres: INT_MAX nanometres. KiCad's PCB editor
// counts in 1 nm units held in a 32-bit int, and the largest distance it supports is INT_MAX of them (2.147
// m; per axis it keeps 1.5 m: include/base_units.h in KiCad's source, read 2026-12-28). So no KiCad board,
// nor a Gerber board, comes near it, and a 2 km outline from a damaged or hostile file is refused while it is
// read instead of sizing a grid of kilometres (out/resource-audit-20261228/REPORT.md, 1.2).
inline constexpr double kMaxBoardCoordinateM = 2147483647e-9;

// Throws SnapshotError naming the offending field, also for a coordinate, size or thickness that is not a
// finite number within kMaxBoardCoordinateM.
Snapshot parseSnapshot(std::string_view json);

} // namespace board
