// What the mesh really is where the questions are: the grid lines, each refinement box with the cells it
// actually got, the cell at each port, and every place the mesh joins copper that is apart on the board.
// Written as `mesh.json` into every run folder and as `mesh` in the dry-run JSON (docs/cli-json.md), so a
// series can be checked before it runs and two meshes compared without a scratch tool
// (scripts/mesh_compare.py). Why: three series ran before anyone read the grid where it mattered
// (docs/lessons.md 18, 31) and a bridge confound was visible only because it ranked in the first three of 191
// (lesson 30; the port-box series of 2026-12-02).
#pragma once
#include <filesystem>
#include <string>

#include "app/prepare.hpp"

namespace app {

// The report as a JSON object (schema in docs/cli-json.md, "mesh"); lengths in mm, board coordinates.
std::string meshReport(const Prepared& prepared);

// Writes meshReport into `runDir/mesh.json`.
void writeMeshReport(const std::filesystem::path& runDir, const Prepared& prepared);

// Writes the model's conductor edges as text for scripts/crosscheck_copper.py, a check of the copper checks
// that shares no code with board/continuity.cpp (docs/lessons.md 26): "#piece SHAPE PIECE" (the board's own
// grouping),
// "#layer NAME ZNODE", "#x I MM" and "#y J MM" for every grid line, then "AXIS I J K X Y Z" (mm) per edge.
// Throws std::runtime_error if the file cannot be written.
void writeMeshEdges(const std::filesystem::path& file, const board::Snapshot& snapshot,
                    const board::Selection& selection, const Prepared& prepared);

} // namespace app
