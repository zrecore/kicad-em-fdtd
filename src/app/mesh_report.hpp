// What the mesh really is where the questions are: the grid lines, each refinement box with the cells it
// actually got, the cell at each port, and every place the mesh joins copper that is apart on the board.
// Written as `mesh.json` into every run folder and as `mesh` in the dry-run JSON (docs/cli-json.md), so a
// series can be checked before it runs and two meshes compared without a scratch tool
// (scripts/mesh_compare.py). Why: three series ran before anyone read the grid where it mattered
// (docs/lessons.md 18, 31) and a bridge confound was visible only because it ranked in the first three of 191
// (lesson 30; the port-box series of 2026-12-02).
#pragma once
#include <array>
#include <filesystem>
#include <string>
#include <vector>

#include "app/prepare.hpp"

namespace app {

// The report as a JSON object (schema in docs/cli-json.md, "mesh"); lengths in mm, board coordinates.
std::string meshReport(const Prepared& prepared);

// Writes meshReport into `runDir/mesh.json`, whole or not at all (app::writeFileAtomic); throws
// app::WriteError.
void writeMeshReport(const std::filesystem::path& runDir, const Prepared& prepared);

// What snapping did not do (board::Model::snapDropped, snapMerged; docs/trust.md, "The mesher drops or
// averages snap targets"), in three sizes. Why: until 2026-12-31 a target left without a line or merged with
// a neighbor was not reported anywhere, so a run could not show that a gap or trace width was off by a cell.
// snapCountLine: the summary.txt line, always (counts may be 0).
std::string snapCountLine(const board::Model& model);
// snapNotice: one plain-words line for stderr when there is anything to report, else "".
std::string snapNotice(const board::Model& model);
// snapLines: the dry run's list, one line per target without a line and per merge, at most `shown` of each
// kind (0: all), then one line counting the rest (the JSON's mesh.snap has every one).
std::vector<std::string> snapLines(const board::Model& model, std::size_t shown);

// Writes the model's conductor edges as text for scripts/crosscheck_copper.py, a check of the copper checks
// that shares no code with board/continuity.cpp (docs/lessons.md 26): "#piece SHAPE PIECE" (the board's own
// grouping),
// "#layer NAME ZNODE", "#x I MM" and "#y J MM" for every grid line, then "AXIS I J K X Y Z" (mm) per edge.
// Throws std::runtime_error if the file cannot be written.
void writeMeshEdges(const std::filesystem::path& file, const board::Snapshot& snapshot,
                    const board::Selection& selection, const Prepared& prepared);

// Reads a --fixed-lines file: JSON {"box_mm": [x0, y0, x1, y1], "x_mm": [...], "y_mm": [...]} in board
// coordinates (mm), for example a saved run's mesh.json lines inside a box (scripts/series). Returns the box
// in metres (board::FixedLines). Throws std::runtime_error if the file cannot be read or a field is missing
// or malformed.
board::FixedLines readFixedLines(const std::filesystem::path& file);

// The box of a --refine X0 Y0 X1 Y1 CELL (five numbers in mm, board coordinates), in metres. Throws
// std::runtime_error for text that is not a whole number (strtod with an end check: atof once took "abc" as
// 0), a value that is not finite or lies beyond board::kMaxBoardCoordinateM, or a cell that is not above 0.
// The smallest allowed cell (min_cell_mm) is a setting, so app::prepare checks it.
board::RefineBox parseRefineBox(const std::array<std::string, 5>& mm);

// Writes the model's x and y grid lines (board coordinates, metres, before the shift to grid coordinates) at
// full double precision as JSON {"x_m": [...], "y_m": [...]} (--grid-lines-out): the exact lines a
// --fixed-lines file can take back, which mesh.json (0.1 um) and --mesh-edges cannot give. Throws
// std::runtime_error if the file cannot be written.
void writeGridLines(const std::filesystem::path& file, const board::Model& model);

} // namespace app
