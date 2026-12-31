#include "app/mesh_report.hpp"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <stdexcept>
#include <utility>

#include <nlohmann/json.hpp>

#include "app/durable_file.hpp"
#include "app/paths.hpp"
#include "app/settings.hpp"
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

// The JSON name of a drop's reason (docs/cli-json.md, "mesh").
const char* reasonName(board::SnapDropReason r) {
  switch (r) {
  case board::SnapDropReason::Squeeze:
    return "squeeze";
  case board::SnapDropReason::NoFreeLine:
    return "no_free_line";
  case board::SnapDropReason::TooFewLines:
    return "too_few_lines";
  case board::SnapDropReason::Outside:
    return "outside";
  case board::SnapDropReason::Displaced:
    return "displaced";
  }
  return "unknown";
}

// The JSON name of what held a squeeze back (docs/cli-json.md, "mesh"); "none" for the other reasons.
const char* limitName(board::SnapLimit l) {
  switch (l) {
  case board::SnapLimit::SnappedLine:
    return "snapped_line";
  case board::SnapLimit::DomainEnd:
    return "domain_end";
  case board::SnapLimit::Taper:
    return "taper";
  case board::SnapLimit::None:
    break;
  }
  return "none";
}

// A ratio rounded to 0.001, so two equal reports print alike.
double ratio3(double r) {
  return std::round(r * 1e3) / 1e3;
}

// Metres to "12.3450" (mm, 4 decimals), for the text lines.
std::string mmText(double metres) {
  char b[32];
  std::snprintf(b, sizeof b, "%.4f", metres * 1e3);
  return b;
}

// How many targets got no line and how many groups were merged, both axes.
std::pair<std::size_t, std::size_t> snapCounts(const board::Model& m) {
  return {m.snapDropped[0].size() + m.snapDropped[1].size(), m.snapMerged[0].size() + m.snapMerged[1].size()};
}

// The "snap" object of the report: every target without a line and every merge, x then y.
Json snapJson(const board::Model& m) {
  Json dropped = Json::array(), merged = Json::array();
  const char* axis[2] = {"x", "y"};
  for (int a = 0; a < 2; ++a) {
    for (const board::SnapDrop& d : m.snapDropped[a]) {
      Json e = {{"axis", axis[a]}, {"at_mm", mm(d.target)}, {"reason", reasonName(d.reason)}};
      if (d.reason == board::SnapDropReason::Squeeze || d.reason == board::SnapDropReason::Displaced)
        e["nearest_line_mm"] = mm(d.nearest);
      if (d.reason == board::SnapDropReason::Squeeze) {
        e["cell_mm"] = {mm(d.cellLo), mm(d.cellHi)};
        e["shrink"] = ratio3(d.shrink);
        e["held_by"] = limitName(d.limit);
        e["held_by_mm"] = mm(d.limitAt);
      }
      dropped.push_back(std::move(e));
    }
    for (const board::SnapMerge& g : m.snapMerged[a]) {
      Json sources = Json::array();
      for (double s : g.sources)
        sources.push_back(mm(s));
      merged.push_back({{"axis", axis[a]},
                        {"sources_mm", std::move(sources)},
                        {"mean_mm", mm(g.mean)},
                        {"box_cell_mm", mm(g.boxCell)}});
    }
  }
  return {{"dropped", std::move(dropped)}, {"merged", std::move(merged)}};
}

// One target without a line, in words.
std::string dropText(char axis, const board::SnapDrop& d) {
  std::string s = std::string("snap: ") + axis + " " + mmText(d.target) + " mm got no grid line: ";
  switch (d.reason) {
  case board::SnapDropReason::Squeeze: {
    const char* by = d.limit == board::SnapLimit::SnappedLine ? "a line already on another edge"
                     : d.limit == board::SnapLimit::DomainEnd ? "the end of the model"
                                                              : "the lines beyond the shift";
    char pct[16];
    std::snprintf(pct, sizeof pct, "%.0f", d.shrink * 100);
    return s + "moving the line at " + mmText(d.nearest) + " mm there would shrink the cell " +
           mmText(d.cellLo) + " to " + mmText(d.cellHi) + " mm to " + pct + " % of its size (the limit is " +
           std::to_string(static_cast<int>(std::lround(board::kSnapMinShrink * 100))) + " %), held by " + by +
           " at " + mmText(d.limitAt) + " mm";
  }
  case board::SnapDropReason::NoFreeLine:
    return s + "every line near it was already on another edge";
  case board::SnapDropReason::TooFewLines:
    return s + "this axis has too few lines to move any";
  case board::SnapDropReason::Outside:
    return s + "it lies outside the model";
  case board::SnapDropReason::Displaced:
    return s + "it was on a line that a later snap moved; the nearest line is now at " + mmText(d.nearest) +
           " mm";
  }
  return s;
}

// One merge, in words.
std::string mergeText(char axis, const board::SnapMerge& g) {
  std::string s = std::string("snap: ") + axis + " edges at ";
  for (std::size_t i = 0; i < g.sources.size(); ++i)
    s += (i ? ", " : "") + mmText(g.sources[i]);
  return s + " mm are closer than half the " + mmText(g.boxCell) +
         " mm box cell: they share one line target at their mean, " + mmText(g.mean) + " mm";
}

} // namespace

std::string snapCountLine(const board::Model& model) {
  const auto [dropped, merged] = snapCounts(model);
  return "mesh snap: " + std::to_string(dropped) + " edge positions without a grid line, " +
         std::to_string(merged) + " groups of close edges merged into one line (mesh.json \"snap\")";
}

std::string snapNotice(const board::Model& model) {
  const auto [dropped, merged] = snapCounts(model);
  if (dropped == 0 && merged == 0)
    return {};
  return "note: the mesh put no grid line on " + std::to_string(dropped) +
         " copper or outline edge position(s) and merged " + std::to_string(merged) +
         " group(s) of close edges into one line; copper there can be up to half a cell wider or narrower in "
         "the model than on the board (the list: --dry-run, or \"snap\" in the run's mesh.json)";
}

std::vector<std::string> snapLines(const board::Model& model, std::size_t shown) {
  std::vector<std::string> out;
  const char axis[2] = {'x', 'y'};
  std::size_t listed = 0;
  // `text` for the next item of a kind, or a count of those past the limit
  auto add = [&](const std::string& text) {
    if (shown == 0 || listed < shown)
      out.push_back(text);
    ++listed;
  };
  auto rest = [&](const char* what) {
    if (shown > 0 && listed > shown)
      out.push_back("snap: " + std::to_string(listed - shown) + " more " + what +
                    " (check_lines_per_kind; all in the JSON's mesh.snap)");
    listed = 0;
  };
  for (int a = 0; a < 2; ++a)
    for (const board::SnapDrop& d : model.snapDropped[a])
      add(dropText(axis[a], d));
  rest("edge positions without a grid line");
  for (int a = 0; a < 2; ++a)
    for (const board::SnapMerge& g : model.snapMerged[a])
      add(mergeText(axis[a], g));
  rest("merged groups of edges");
  return out;
}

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
  j["snap"] = snapJson(m); // last, and always (empty lists when snapping did all it was asked)
  return j.dump();
}

void writeMeshReport(const std::filesystem::path& runDir, const Prepared& prepared) {
  // whole or absent: the farm worker reads it while the run goes on (docs/farm.md); text mode, as before
  writeFileAtomic(runDir / "mesh.json", meshReport(prepared) + "\n", FileMode::Text);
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

void writeGridLines(const std::filesystem::path& file, const board::Model& model) {
  std::FILE* f = std::fopen(file.string().c_str(), "w");
  if (!f)
    throw std::runtime_error("cannot write " + file.string());
  const auto axis = [&](const std::vector<double>& lines, const char* key) {
    std::fprintf(f, "\"%s\": [", key);
    for (std::size_t i = 0; i < lines.size(); ++i) // %.17g: every double reads back to the same bits
      std::fprintf(f, "%s%.17g", i ? ", " : "", lines[i]);
    std::fprintf(f, "]");
  };
  std::fprintf(f, "{");
  axis(model.boardX, "x_m"); // metres, not mm: a mm round trip (x 1e3 then 1e-3) would change the last bits
  std::fprintf(f, ", ");
  axis(model.boardY, "y_m");
  std::fprintf(f, "}\n");
  if (std::fclose(f) != 0)
    throw std::runtime_error("cannot write " + file.string());
}

board::FixedLines readFixedLines(const std::filesystem::path& file) {
  if (!std::filesystem::exists(file))
    throw std::runtime_error("--fixed-lines: cannot read " + file.string());
  board::FixedLines f{};
  try {
    const nlohmann::json j = nlohmann::json::parse(readTextFile(file)); // size-capped before reading
    // no more lines per axis than a mesh may have (the farm refuses the same: plugin farm/jobs.py)
    for (const char* key : {"x_m", "x_mm", "y_m", "y_mm"})
      if (j.contains(key) && j.at(key).is_array() && static_cast<double>(j.at(key).size()) > kMaxLinesPerAxis)
        throw std::runtime_error(std::string(key) + " holds " + std::to_string(j.at(key).size()) +
                                 " lines, more than " + std::to_string(static_cast<long>(kMaxLinesPerAxis)) +
                                 " (max_lines_per_axis)");
    const auto box = j.at("box_mm").get<std::vector<double>>();
    if (box.size() != 4 || !(box[2] > box[0]) || !(box[3] > box[1]))
      throw std::runtime_error("box_mm must be [x0, y0, x1, y1] with x1 > x0 and y1 > y0");
    f.x0 = box[0] * 1e-3;
    f.y0 = box[1] * 1e-3;
    f.x1 = box[2] * 1e-3;
    f.y1 = box[3] * 1e-3;
    if (j.contains("x_m")) // exact metres (a --grid-lines-out dump): taken as they are
      f.xs = j.at("x_m").get<std::vector<double>>();
    else
      for (double v : j.at("x_mm").get<std::vector<double>>())
        f.xs.push_back(v * 1e-3);
    if (j.contains("y_m"))
      f.ys = j.at("y_m").get<std::vector<double>>();
    else
      for (double v : j.at("y_mm").get<std::vector<double>>())
        f.ys.push_back(v * 1e-3);
  } catch (const nlohmann::json::exception& e) {
    throw std::runtime_error("--fixed-lines " + file.string() + ": " + e.what());
  } catch (const std::runtime_error& e) {
    throw std::runtime_error("--fixed-lines " + file.string() + ": " + e.what());
  }
  return f;
}

board::RefineBox parseRefineBox(const std::array<std::string, 5>& mm) {
  std::array<double, 5> v{};
  const char* names[5] = {"X0", "Y0", "X1", "Y1", "CELL"};
  for (std::size_t i = 0; i < 5; ++i) {
    char* end = nullptr;
    const double x = std::strtod(mm[i].c_str(), &end);
    if (end == mm[i].c_str() || *end != '\0' || !std::isfinite(x) ||
        std::abs(x * 1e-3) > board::kMaxBoardCoordinateM)
      throw std::runtime_error("--refine " + std::string(names[i]) + ": '" + mm[i] +
                               "' is not a number of millimetres on a board");
    v[i] = x * 1e-3;
  }
  if (!(v[4] > 0))
    throw std::runtime_error("--refine CELL must be above 0 mm, got '" + mm[4] + "'");
  return {v[0], v[1], v[2], v[3], v[4]};
}

} // namespace app
