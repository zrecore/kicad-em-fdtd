// BDD scenarios for the run note that says the model's dielectric loss is exact only at the band center f0
// (docs/lessons.md 37): each loss tangent is one conductivity set at f0, so over a wide sweep the model's
// loss is f0/f times a real laminate's. The note appears for a lossy model on a wide sweep and not otherwise.
#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>

#include <algorithm>
#include <string>
#include <vector>

#include "app/prepare.hpp"
#include "app/settings.hpp"
#include "board/snapshot.hpp"
#include "board/voxelize.hpp"

using Catch::Approx;
using Catch::Matchers::ContainsSubstring;

namespace {

// The shipped radio profiles: the settings need a catalog; the band is set explicitly in each scenario.
const app::Catalog& catalog() {
  static const app::Catalog c = app::Catalog::load(std::string(FDTD_DATA_DIR) + "/radio_profiles.json");
  return c;
}

// A model with air and one dielectric of the given conductivity (S/m); its grid is a single placeholder cell,
// since the note reads only the materials.
board::Model modelWith(double sigma) {
  board::Model m{fdtd::Grid::uniform({1, 1, 1}, {1e-3, 1e-3, 1e-3})};
  m.materials.push_back({});
  m.materials.push_back({4.5, sigma, false});
  return m;
}

// A 30 mm two-layer board with a 1.6 mm core of the given loss tangent and a vertical port.
board::Snapshot twoLayerBoard(double lossTangent) {
  return board::parseSnapshot(
      R"({"format":"kicad-em-fdtd.snapshot","version":1,"board":{"name":"t"},
      "outline":[[0,0],[0.03,0],[0.03,0.03],[0,0.03]],
      "stackup":[{"name":"F.Cu","kind":"copper"},
                 {"name":"core","kind":"dielectric","thickness":0.0016,"epsilon_r":4.5,"loss_tangent":)" +
      std::to_string(lossTangent) + R"(},
                 {"name":"B.Cu","kind":"copper"}],
      "copper":[{"layer":"B.Cu","owner":"","net":"G","polygon":[[-0.001,-0.001],[0.031,-0.001],[0.031,0.031],[-0.001,0.031]]},
                {"layer":"F.Cu","owner":"","net":"S","polygon":[[0.010,0.010],[0.020,0.010],[0.020,0.020],[0.010,0.020]]}],
      "vias":[],"components":[],
      "ports":[{"name":"P1","layer":"F.Cu","layer_b":"B.Cu","a":[0.015,0.012],"width":0,"impedance":50}]})");
}

// The notes of `notes` that are the dielectric loss note (it starts with this text).
std::vector<std::string> lossNotes(const std::vector<std::string>& notes) {
  std::vector<std::string> out;
  std::copy_if(notes.begin(), notes.end(), std::back_inserter(out),
               [](const std::string& n) { return n.rfind("dielectric loss is exact only at f0", 0) == 0; });
  return out;
}

// Prepares `snap` with the band set to [lowGhz, highGhz] and the given sweep margin (a fraction; < 0 keeps
// the default), and returns the run's notes.
std::vector<std::string> preparedNotes(const board::Snapshot& snap, double lowGhz, double highGhz,
                                       double margin) {
  app::Settings s(catalog());
  s.set("band_min_ghz", lowGhz);
  s.set("band_max_ghz", highGhz);
  if (margin >= 0)
    s.set("sweep_margin_fraction", margin);
  return app::prepare(snap, s, board::Selection{}).model.notes;
}

} // namespace

SCENARIO("A wide sweep over a lossy dielectric says the loss is exact only at f0") {
  GIVEN("a model with a lossy dielectric (any conductivity above zero)") {
    const board::Model m = modelWith(0.004);
    WHEN("the sweep is 0.5 to 5 GHz around f0 = 2.75 GHz") {
      const auto note = board::dielectricLossNote(m, 2.75e9, 0.5e9, 5e9);
      THEN("the note gives f0 and the ratio f0/f at both ends, to 0.1 %, and says what to do") {
        REQUIRE(note.has_value());
        REQUIRE(note->centreHz == Approx(2.75e9).epsilon(1e-3));
        REQUIRE(note->lowRatio == Approx(5.5).epsilon(1e-3));
        REQUIRE(note->highRatio == Approx(0.55).epsilon(1e-3));
        REQUIRE_THAT(note->text, ContainsSubstring("f0 = 2.75 GHz"));
        REQUIRE_THAT(note->text, ContainsSubstring("5.5x at 0.5 GHz"));
        REQUIRE_THAT(note->text, ContainsSubstring("0.55x at 5 GHz"));
        REQUIRE_THAT(note->text, ContainsSubstring("lessons.md 37"));
        REQUIRE_THAT(note->text, ContainsSubstring("Re Y / Im Y"));
        REQUIRE(note->text.rfind("WARNING", 0) != 0); // a plain note: true of almost every wideband run
        REQUIRE(note->text.rfind("CHECK", 0) != 0);   // CHECK is the copper comparison's (sanity-checks.md)
      }
    }
    WHEN("the sweep is 2.4 to 2.5 GHz: the ratio stays within 0.8 to 1.25 at both ends") {
      THEN("there is no note") {
        REQUIRE(!board::dielectricLossNote(m, 2.45e9, 2.4e9, 2.5e9).has_value());
      }
    }
    WHEN("only the low end is past the limit (f0/f = 1.3 there, 0.9 at the top)") {
      THEN("the note appears: either end is enough") {
        REQUIRE(board::dielectricLossNote(m, 1.3e9, 1e9, 1.3e9 / 0.9).has_value());
      }
    }
  }
  GIVEN("a lossless model and one whose only conducting material is a perfect conductor") {
    board::Model lossless = modelWith(0);
    board::Model pec = modelWith(0);
    pec.materials.push_back({1.0, 0.0, true});
    THEN("neither gets the note, even on a 0.5 to 5 GHz sweep") {
      REQUIRE(!board::dielectricLossNote(lossless, 2.75e9, 0.5e9, 5e9).has_value());
      REQUIRE(!board::dielectricLossNote(pec, 2.75e9, 0.5e9, 5e9).has_value());
    }
  }
}

SCENARIO("A prepared run carries the dielectric loss note when its band is wide and its stackup lossy") {
  GIVEN("a two-layer board whose core has loss tangent 0.02") {
    const board::Snapshot lossy = twoLayerBoard(0.02);
    WHEN("the band is 0.5 to 5 GHz with no sweep margin") {
      const auto notes = lossNotes(preparedNotes(lossy, 0.5, 5.0, 0.0));
      THEN("exactly one note gives f0 = 2.75 GHz, 5.5x at 0.5 GHz and 0.55x at 5 GHz") {
        REQUIRE(notes.size() == 1);
        REQUIRE_THAT(notes[0], ContainsSubstring("f0 = 2.75 GHz"));
        REQUIRE_THAT(notes[0], ContainsSubstring("5.5x at 0.5 GHz"));
        REQUIRE_THAT(notes[0], ContainsSubstring("0.55x at 5 GHz"));
      }
    }
    WHEN("the band is 0.5 to 5 GHz with the default 15 % sweep margin") {
      const auto notes = lossNotes(preparedNotes(lossy, 0.5, 5.0, -1));
      THEN("the ratios are given at the reported sweep's ends, 0.425 and 5.75 GHz (f0 stays the band's "
           "center)") {
        REQUIRE(notes.size() == 1);
        REQUIRE_THAT(notes[0], ContainsSubstring("f0 = 2.75 GHz"));
        REQUIRE_THAT(notes[0], ContainsSubstring("6.47x at 0.425 GHz"));
        REQUIRE_THAT(notes[0], ContainsSubstring("0.478x at 5.75 GHz"));
      }
    }
    WHEN("the band is 2.4 to 2.5 GHz with the default sweep margin") {
      THEN("there is no note") {
        REQUIRE(lossNotes(preparedNotes(lossy, 2.4, 2.5, -1)).empty());
      }
    }
  }
  GIVEN("the same board with a lossless core") {
    THEN("a 0.5 to 5 GHz band gets no note") {
      REQUIRE(lossNotes(preparedNotes(twoLayerBoard(0.0), 0.5, 5.0, 0.0)).empty());
    }
  }
}
