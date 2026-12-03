#include "app/mesh_report.hpp"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <fstream>
#include <stdexcept>

#include <nlohmann/json.hpp>

#include "board/continuity.hpp"

namespace app {

namespace {

using Json = nlohmann::ordered_json;

// Metres to mm, rounded to 0.1 um: the lines are snapped to the board's own coordinates, and more digits
// only make two equal grids print differently.
double mm(double metres) {
  return std::round(metres * 1e7) / 1e4;
}

// The cells of one axis whose centre lies in [lo, hi] (metres, grid coordinates): how many, the largest and
// the smallest. A box's cells can exceed its requested size where a copper edge was snapped inside it (the TI
// board: 0.152 to 0.200 mm in a 0.12 mm box, out/validation/portbox-20261202/gate_inside.txt).
Json cellsIn(const fdtd::Grid& g, fdtd::Axis a, double lo, double hi) {
  std::size_t count = 0;
  double largest = 0, smallest = 0;
  for (std::size_t i = 0; i < g.cells(a); ++i) {
    const double c = 0.5 * (g.edge(a, i) + g.edge(a, i + 1)), d = g.cellSize(a, i);
    if (c < lo || c > hi)
      continue;
    largest = std::max(largest, d);
    smallest = count++ == 0 ? d : std::min(smallest, d);
  }
  return {{"cells", count}, {"largest_mm", mm(largest)}, {"smallest_mm", mm(smallest)}};
}

} // namespace

std::string meshReport(const Prepared& p) {
  const board::Model& m = p.model;
  const fdtd::Grid& g = m.grid;
  Json j;
  // Lines in board coordinates for x and y (as the snapshot and --refine give them), from the bottom of the
  // model in z.
  const double origin[3] = {m.originX, m.originY, 0};
  const char* name[3] = {"x", "y", "z"};
  Json lines = Json::object();
  for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z}) {
    Json row = Json::array();
    for (std::size_t i = 0; i < g.nodes(a); ++i)
      row.push_back(mm(g.edge(a, i) + origin[a]));
    lines[name[a]] = std::move(row);
  }
  j["lines_mm"] = std::move(lines);

  Json regions = Json::array();
  for (const RefineRegion& r : p.refine) {
    const board::RefineBox& b = r.box;
    regions.push_back({{"origin", r.origin},
                       {"box_mm", {mm(b.x0), mm(b.y0), mm(b.x1), mm(b.y1)}},
                       {"cell_mm", mm(b.cell)},
                       {"x", cellsIn(g, fdtd::X, b.x0 - m.originX, b.x1 - m.originX)},
                       {"y", cellsIn(g, fdtd::Y, b.y0 - m.originY, b.y1 - m.originY)}});
  }
  j["regions"] = std::move(regions);

  // Each port at its first edge: where it sits and the three cells there.
  Json ports = Json::array();
  for (const board::PortPlan& port : m.ports) {
    if (port.edges.empty())
      continue;
    const fdtd::LumpedPort& e = port.edges.front().edge;
    const std::size_t at[3] = {e.i, e.j, e.k};
    Json cell = Json::array(), where = Json::array();
    for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z}) {
      const std::size_t i = std::min(at[a], g.cells(a) - 1);
      cell.push_back(mm(g.cellSize(a, i)));
      where.push_back(mm(g.edge(a, at[a]) + origin[a]));
    }
    ports.push_back({{"name", port.name},
                     {"lumped", port.lumped},
                     {"at_mm", std::move(where)},
                     {"cell_mm", std::move(cell)},
                     {"edges", port.edges.size()}});
  }
  j["ports"] = std::move(ports);

  Json bridges = Json::array();
  for (const board::MeshBridge& w : m.bridges)
    bridges.push_back({{"item", w.item},
                       {"label", w.label},
                       {"joined_to", w.joinedTo},
                       {"joined_label", w.joinedLabel},
                       {"contact", w.contact},
                       {"at_mm", {mm(w.x), mm(w.y)}},
                       {"nodes", w.nodes},
                       {"extent_mm", mm(w.extent)},
                       {"direct", w.direct}});
  j["bridges"] = std::move(bridges);
  return j.dump();
}

void writeMeshReport(const std::filesystem::path& runDir, const Prepared& prepared) {
  std::ofstream(runDir / "mesh.json") << meshReport(prepared) << "\n";
}

void writeMeshEdges(const std::filesystem::path& file, const board::Snapshot& snapshot,
                    const board::Selection& selection, const Prepared& prepared) {
  const board::Model& m = prepared.model;
  const fdtd::Grid& g = m.grid;
  const std::size_t nx = g.nodes(fdtd::X), ny = g.nodes(fdtd::Y);
  if (nx == 0 || ny == 0) // a prepared model always has nodes; the edge numbers below divide by these
    throw std::runtime_error("the model has no grid: no edges to write");
  std::FILE* f = std::fopen(file.string().c_str(), "w");
  if (!f)
    throw std::runtime_error("cannot write " + file.string());
  const board::Pieces pieces = board::boardPieces(snapshot, selection);
  for (std::size_t n = 0; n < pieces.ofShape.size(); ++n)
    std::fprintf(f, "#piece %zu %d\n", n, pieces.ofShape[n]);
  for (std::size_t l = 0; l < snapshot.stackup.size() && l < m.copperPlaneNode.size(); ++l)
    if (snapshot.stackup[l].copper)
      std::fprintf(f, "#layer %s %zu\n", snapshot.stackup[l].name.c_str(), m.copperPlaneNode[l]);
  for (std::size_t i = 0; i < nx; ++i) // every line: a check that knows only where edges start loses the last
    std::fprintf(f, "#x %zu %.5f\n", i, (g.edge(fdtd::X, i) + m.originX) * 1e3);
  for (std::size_t j = 0; j < ny; ++j)
    std::fprintf(f, "#y %zu %.5f\n", j, (g.edge(fdtd::Y, j) + m.originY) * 1e3);
  for (const fdtd::PecEdge& e : m.pecEdges) {
    const std::size_t i = e.node % nx, j = e.node / nx % ny, k = e.node / (nx * ny);
    std::fprintf(f, "%d %zu %zu %zu %.5f %.5f %.5f\n", static_cast<int>(e.axis), i, j, k,
                 (g.edge(fdtd::X, i) + m.originX) * 1e3, (g.edge(fdtd::Y, j) + m.originY) * 1e3,
                 g.edge(fdtd::Z, k) * 1e3);
  }
  if (std::fclose(f) != 0)
    throw std::runtime_error("cannot write " + file.string());
}

} // namespace app
