// BDD scenarios for the mesh's size limits (out/resource-audit-20261228/REPORT.md, 1.2): a refinement cell,
// a board coordinate or a line count from a typo, a shared sidecar or a damaged file is refused before
// anything grid-sized is allocated. On develop at 7841653 a --refine cell of 1e-9 mm passed 1 GiB within
// seconds, a cell of 0 crashed, a negative one dropped every refinement silently and a 2 km outline passed
// 1 GiB (out/resource-audit-20261228/pr-a/EVIDENCE-1.2-refine.txt).
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>

#include <array>
#include <filesystem>
#include <fstream>
#include <map>
#include <string>
#include <vector>

#include "app/host_memory.hpp"
#include "app/mesh_report.hpp"
#include "app/paths.hpp"
#include "app/prepare.hpp"
#include "app/selection_store.hpp"
#include "app/settings.hpp"
#include "board/mesh.hpp"
#include "board/snapshot.hpp"
#include "board/voxelize.hpp"
#include "fdtd/grid.hpp"

using Catch::Matchers::ContainsSubstring;

namespace {

// The shipped radio profiles: the settings need a catalog.
const app::Catalog& catalog() {
  static const app::Catalog c = app::Catalog::load(std::string(FDTD_DATA_DIR) + "/radio_profiles.json");
  return c;
}

// A 30 mm two-layer board with a 1.6 mm core and a vertical port; `outlineM` is the outline's side in metres.
std::string boardJson(double outlineM) {
  const std::string side = std::to_string(outlineM);
  return R"({"format":"kicad-em-fdtd.snapshot","version":1,"board":{"name":"t"},
      "outline":[[0,0],[)" +
         side + R"(,0],[)" + side + "," + side + R"(],[0,)" + side + R"(]],
      "stackup":[{"name":"F.Cu","kind":"copper"},
                 {"name":"core","kind":"dielectric","thickness":0.0016,"epsilon_r":4.5,"loss_tangent":0},
                 {"name":"B.Cu","kind":"copper"}],
      "copper":[{"layer":"B.Cu","owner":"","net":"G","polygon":[[0,0],[0.03,0],[0.03,0.03],[0,0.03]]},
                {"layer":"F.Cu","owner":"","net":"S","polygon":[[0.010,0.010],[0.020,0.010],[0.020,0.020],[0.010,0.020]]}],
      "vias":[],"components":[],
      "ports":[{"name":"P1","layer":"F.Cu","layer_b":"B.Cu","a":[0.015,0.012],"width":0,"impedance":50}]})";
}

// Settings for a quick coarse model of that board (the band and preset fixed so the grid is small).
app::Settings coarse() {
  app::Settings s(catalog());
  s.set("profile", std::string("wifi"));
  s.set("mesh_preset", std::string("coarse"));
  return s;
}

// What prepare() throws for the board with one extra refinement box of `cellM` metres over its middle, or ""
// when it does not throw; `peakGrowth` is how much the process's memory peak grew meanwhile.
std::string refusalFor(double cellM, std::uint64_t& peakGrowth) {
  const board::Snapshot snap = board::parseSnapshot(boardJson(0.03));
  const app::Settings s = coarse();
  const std::uint64_t before = app::hostMemoryPeak().peakBytes;
  std::string error;
  try {
    (void)app::prepare(snap, s, board::Selection{}, {{0.012, 0.012, 0.018, 0.018, cellM}});
  } catch (const std::exception& e) {
    error = e.what();
  }
  peakGrowth = app::hostMemoryPeak().peakBytes - before;
  return error;
}

} // namespace

SCENARIO("A refinement cell below the smallest allowed is refused before the mesh is made",
         "[mesh][resource]") {
  GIVEN("the default smallest cell, min_cell_mm = 0.001 mm") {
    for (const double cell : {1e-12, 0.0, -1e-4}) {
      // the value is streamed (1e-12, 0, -0.0001): std::to_string printed 0.000000 for both 1e-12 and 0, one
      // section name for two passes, so Catch2 skipped the 0 case (docs/lessons.md 64)
      WHEN("a refinement box asks for a cell of " << cell << " m") {
        std::uint64_t growth = 0;
        const std::string error = refusalFor(cell, growth);
        THEN("prepare refuses it, naming the setting, and the memory peak grows by less than 64 MiB") {
          REQUIRE_THAT(error, ContainsSubstring("min_cell_mm"));
          REQUIRE(growth < (64ull << 20));
        }
      }
    }
    WHEN("a box asks for 0.02 mm, the finest the narrow-gap boxes ever ask for") {
      std::uint64_t growth = 0;
      THEN("it is meshed") {
        REQUIRE(refusalFor(0.02e-3, growth).empty());
      }
    }
  }
  GIVEN("a sidecar file whose narrow-gap box asks for a cell of 1e-9 mm") {
    std::map<std::string, app::RefineChoice> choices{{"gap", {true, 1e-9}}};
    board::RefineSuggestion g;
    g.id = "gap";
    g.box = {0.012, 0.012, 0.018, 0.018, 0.05e-3};
    board::Selection sel;
    for (const auto& one : app::appliedRefinement({g}, choices))
      sel.refine.push_back(one.box);
    THEN("prepare refuses it before meshing, naming the setting") {
      REQUIRE_THROWS_WITH(app::prepare(board::parseSnapshot(boardJson(0.03)), coarse(), sel),
                          ContainsSubstring("min_cell_mm"));
    }
  }
}

SCENARIO("A --refine box is read as five whole numbers of millimetres", "[mesh][resource]") {
  GIVEN("the five words of a --refine") {
    THEN("numbers are taken, in metres") {
      const board::RefineBox b = app::parseRefineBox({"10", "20", "30", "40.5", "0.05"});
      REQUIRE(b.x1 == 30e-3);
      REQUIRE(b.y1 == 40.5e-3);
      REQUIRE(b.cell == 0.05e-3);
    }
    THEN("text that is not a number, a number with junk after it, nan, inf, and a cell of 0 or below are "
         "refused") {
      for (const char* bad : {"abc", "0.05mm", "nan", "inf", "0", "-0.1", ""})
        REQUIRE_THROWS_WITH(app::parseRefineBox({"10", "20", "30", "40", bad}),
                            ContainsSubstring("--refine"));
      REQUIRE_THROWS(app::parseRefineBox({"1e12", "20", "30", "40", "0.05"})); // a kilometre-sized box
    }
  }
}

SCENARIO("A board coordinate beyond what KiCad can hold is refused when the snapshot is read",
         "[snapshot][resource]") {
  GIVEN("a snapshot whose outline is 2 km on a side") {
    THEN("reading it throws, naming the limit") {
      REQUIRE_THROWS_WITH(board::parseSnapshot(boardJson(2000.0)), ContainsSubstring("largest distance"));
    }
  }
  GIVEN("a snapshot whose outline is 1 m on a side, larger than any real board but within KiCad's range") {
    THEN("it is read") {
      REQUIRE(board::parseSnapshot(boardJson(1.0)).outline[2].x == 1.0);
    }
  }
}

SCENARIO("A mesh with more lines than the cap is refused before it is allocated", "[mesh][resource]") {
  GIVEN("an axis of 1 m with a 0.01 mm box over all of it, and a cap of 20000 lines") {
    THEN("gradedEdges refuses it before laying 100000 lines, naming the setting") {
      REQUIRE_THROWS_AS(board::gradedEdges(0, 1.0, 1e-3, {{0, 1.0, 1e-5}}, 1.3, {}, false, 20000),
                        board::MeshLimit);
      REQUIRE_THROWS_WITH(board::gradedEdges(0, 1.0, 1e-3, {{0, 1.0, 1e-5}}, 1.3, {}, false, 20000),
                          ContainsSubstring("max_lines_per_axis"));
    }
    THEN("an axis that ends with exactly the cap's lines once its last sliver is merged is laid, not refused "
         "by the pre-check (100.3 coarse cells: 101 lines at a cap of 101; the review of PR #20)") {
      REQUIRE(board::gradedEdges(0, 100.3e-3, 1e-3, {}, 1.3, {}, false, 101).size() == 101);
      REQUIRE_THROWS_AS(board::gradedEdges(0, 100.3e-3, 1e-3, {}, 1.3, {}, false, 100), board::MeshLimit);
    }
    THEN("the same axis with no cap set is laid as before (the cap is off by default for tools and tests)") {
      REQUIRE(board::gradedEdges(0, 0.01, 1e-3, {{0, 0.01, 1e-5}}).size() >= 1000);
    }
  }
  GIVEN("the board with max_lines_per_axis lowered to 100, fewer than its coarse grid needs") {
    app::Settings s = coarse();
    s.set("max_lines_per_axis", 100.0);
    THEN("prepare refuses it, naming the axis and the setting") {
      REQUIRE_THROWS_WITH(app::prepare(board::parseSnapshot(boardJson(0.03)), s, board::Selection{}),
                          ContainsSubstring("max_lines_per_axis"));
    }
  }
  GIVEN("a voxelizer memory budget of 100 kB, far below the model's cell arrays") {
    const board::Snapshot snap = board::parseSnapshot(boardJson(0.03));
    board::GridPlan plan{
        .lateralCell = 0.5e-3, .maxDielectricCell = 0.4e-3, .airMargin = 5e-3, .airCell = 1e-3};
    plan.memoryBudgetBytes = 1e5;
    THEN("voxelize refuses before allocating, naming the GiB it needs and may take") {
      REQUIRE_THROWS_WITH(board::voxelize(snap, board::Selection{}, plan, 2.4e9), ContainsSubstring("GiB"));
    }
  }
}

SCENARIO("A grid whose node count would not fit in 64 bits is refused when it is made", "[grid][resource]") {
  GIVEN("three axes of 2^22 lines each (2^66 nodes; the arrays of lines are 96 MB together)") {
    std::array<std::vector<double>, 3> edges;
    for (auto& e : edges) {
      e.resize(std::size_t{1} << 22);
      for (std::size_t i = 0; i < e.size(); ++i)
        e[i] = static_cast<double>(i);
    }
    THEN("the grid refuses them instead of a wrapped cell count") {
      REQUIRE_THROWS_AS(fdtd::Grid{edges}, std::length_error);
    }
  }
}

SCENARIO("Input files are size-capped before they are read whole (audit 1.7)", "[mesh][resource]") {
  const std::filesystem::path dir = std::filesystem::path(FDTD_TEST_TMP) / "mesh_limits";
  std::filesystem::create_directories(dir);
  GIVEN("a 100-byte text file") {
    const auto file = dir / "hundred.txt";
    std::ofstream(file) << std::string(100, 'x');
    THEN("it is read under a 100-byte cap and refused under a 99-byte one, naming the file") {
      REQUIRE(app::readTextFile(file, 100).size() == 100);
      REQUIRE_THROWS_WITH(app::readTextFile(file, 99), ContainsSubstring("hundred.txt"));
    }
  }
#ifndef _WIN32
  GIVEN("a device that never ends and has no size, /dev/zero (develop's reader passed 1 GiB on it within "
        "seconds: out/resource-audit-20261228/pr-a/EVIDENCE-item2-devzero-89be88c.txt)") {
    THEN("it is refused as not a regular file, without reading it") {
      REQUIRE_THROWS_WITH(app::readTextFile("/dev/zero"), ContainsSubstring("not a regular file"));
      REQUIRE_THROWS_WITH(app::readBinaryFile("/dev/zero"), ContainsSubstring("not a regular file"));
    }
  }
#endif
  GIVEN("a folder and a missing file") {
    THEN("both are refused, naming them") {
      REQUIRE_THROWS_WITH(app::readTextFile(dir), ContainsSubstring("mesh_limits"));
      REQUIRE_THROWS_WITH(app::readTextFile(dir / "missing.json"), ContainsSubstring("cannot open"));
    }
  }
  GIVEN("a --fixed-lines file with 20001 x lines, one more than max_lines_per_axis allows") {
    const auto file = dir / "too_many_lines.json";
    {
      std::ofstream out(file);
      out << R"({"box_mm": [0, 0, 30, 30], "x_mm": [)";
      for (int i = 0; i < 20001; ++i)
        out << (i ? "," : "") << 0.001 * i;
      out << R"(], "y_mm": [1, 2]})";
    }
    THEN("reading it is refused, naming the setting") {
      REQUIRE_THROWS_WITH(app::readFixedLines(file), ContainsSubstring("max_lines_per_axis"));
    }
  }
}
