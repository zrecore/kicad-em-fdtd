// BDD scenarios for a fitted part's tolerance: where it is read from (a footprint field, the value text, or a
// sourced default per kind), and the sanity-check note that says how far the part may be off and how to see
// what that does to the result.
#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>

#include <set>
#include <string>

#include "board/tolerance.hpp"

using Catch::Approx;

namespace {

// The defaults of data/part_tolerances.json, written out so the scenarios do not depend on the data file.
board::ToleranceRules rules() {
  board::ToleranceRules r;
  r.fields = {"Tolerance", "Tol"};
  r.defaults = {{'R', 0, 0.05, 0, "a thick-film resistor (J)", "maker R"},
                {'C', 10e-12, 0, 0.5e-12, "a capacitor of 10 pF or less (D)", "maker C"},
                {'C', 0, 0.10, 0, "a capacitor above 10 pF (K)", "maker C"},
                {'L', 6.2e-9, 0, 0.3e-9, "an inductor of 6.2 nH or less (S)", "maker L"},
                {'L', 0, 0.05, 0, "an inductor above 6.2 nH (J)", "maker L"}};
  return r;
}

// A two-terminal part between nets A and B with pads 1 mm apart.
board::Component part(const std::string& ref, const std::string& value) {
  board::Component c{ref, value, "F.Cu", 0, 0};
  c.pads = {{"1", "A", 0, 0}, {"2", "B", 0.001, 0}};
  return c;
}

// True if `text` contains `part`.
bool has(const std::string& text, const std::string& part) {
  return text.find(part) != std::string::npos;
}

} // namespace

SCENARIO("A tolerance is read from a footprint field or from the value text") {
  GIVEN("a field that holds only the tolerance") {
    THEN("a percentage is relative, with or without a sign or a space, to 1e-12") {
      for (const char* t : {"5%", "±5%", "+-5%", "+/-5%", "5 %"}) {
        const auto v = board::parseTolerance(t, 'R', false);
        REQUIRE(v.has_value());
        REQUIRE(v->relative == Approx(0.05).margin(1e-12));
        REQUIRE(v->absolute == 0);
      }
    }
    THEN("an amount in the part's own unit is absolute (farad, henry), to 1e-24") {
      const auto c = board::parseTolerance("0.25pF", 'C', false);
      REQUIRE(c.has_value());
      REQUIRE(c->absolute == Approx(0.25e-12).margin(1e-24));
      const auto l = board::parseTolerance("±0.1nH", 'L', false);
      REQUIRE(l.has_value());
      REQUIRE(l->absolute == Approx(0.1e-9).margin(1e-24));
    }
    THEN("an amount in another part's unit, or text that is no tolerance, gives none") {
      REQUIRE(!board::parseTolerance("0.1pF", 'L', false).has_value());
      REQUIRE(!board::parseTolerance("DNP", 'R', false).has_value());
      REQUIRE(!board::parseTolerance("", 'C', false).has_value());
    }
  }
  GIVEN("a value field that may carry the tolerance after the value") {
    THEN("\"10k 1%\" gives 1 % and \"1pF ±0.1pF\" gives 0.1 pF") {
      REQUIRE(board::parseTolerance("10k 1%", 'R', true)->relative == Approx(0.01).margin(1e-12));
      REQUIRE(board::parseTolerance("1pF ±0.1pF", 'C', true)->absolute == Approx(0.1e-12).margin(1e-24));
    }
    THEN("other words around the tolerance are skipped (\"100nF 10% 50V\", \"1pF ±0.1pF C0G\", \"1pF ± 0.1 "
         "pF\", "
         "\"4k7 5 % 0603\")") {
      REQUIRE(board::parseTolerance("100nF 10% 50V", 'C', true)->relative == Approx(0.10).margin(1e-12));
      REQUIRE(board::parseTolerance("1pF ±0.1pF C0G", 'C', true)->absolute == Approx(0.1e-12).margin(1e-24));
      REQUIRE(board::parseTolerance("1pF ± 0.1 pF", 'C', true)->absolute == Approx(0.1e-12).margin(1e-24));
      REQUIRE(board::parseTolerance("4k7 5 % 0603", 'R', true)->relative == Approx(0.05).margin(1e-12));
      REQUIRE(!board::parseTolerance("100nF 50V X7R", 'C', true).has_value());
    }
    THEN("the value itself is never read as a tolerance (\"1pF\", \"2.2nH\", \"0R\")") {
      REQUIRE(!board::parseTolerance("1pF", 'C', true).has_value());
      REQUIRE(!board::parseTolerance("2.2nH", 'L', true).has_value());
      REQUIRE(!board::parseTolerance("0R", 'R', true).has_value());
    }
  }
}

SCENARIO("A part's tolerance comes from its field, then its value, then a default that says it is assumed") {
  const auto r = rules();
  GIVEN("a resistor with a Tolerance field and another with the tolerance in its value") {
    auto a = part("R1", "50R0");
    a.fields["Tolerance"] = "0.1%";
    const auto ta = board::toleranceOf(a, 'R', 50, r);
    const auto tb = board::toleranceOf(part("R2", "10k 1%"), 'R', 10e3, r);
    THEN("the field wins and says where it came from; neither is assumed") {
      REQUIRE(ta.relative == Approx(0.001).margin(1e-12));
      REQUIRE(!ta.assumed);
      REQUIRE(has(ta.from, "Tolerance"));
      REQUIRE(tb.relative == Approx(0.01).margin(1e-12));
      REQUIRE(!tb.assumed);
    }
  }
  GIVEN("parts whose board gives no tolerance") {
    THEN("the default for the kind and value applies and is marked assumed, with its source") {
      const auto c1 = board::toleranceOf(part("C1", "1pF"), 'C', 1e-12, r);
      REQUIRE(c1.assumed);
      REQUIRE(c1.absolute == Approx(0.5e-12).margin(1e-24));
      REQUIRE(c1.relative == Approx(0.5).margin(1e-12)); // the absolute amount over the value
      REQUIRE(has(c1.from, "a capacitor of 10 pF or less"));
      REQUIRE(has(c1.from, "data/part_tolerances.json"));
      REQUIRE(board::toleranceOf(part("C2", "100pF"), 'C', 100e-12, r).relative ==
              Approx(0.10).margin(1e-12));
      REQUIRE(board::toleranceOf(part("L1", "3.3nH"), 'L', 3.3e-9, r).absolute ==
              Approx(0.3e-9).margin(1e-24));
      REQUIRE(board::toleranceOf(part("L2", "10nH"), 'L', 10e-9, r).relative == Approx(0.05).margin(1e-12));
      REQUIRE(board::toleranceOf(part("R3", "47"), 'R', 47, r).relative == Approx(0.05).margin(1e-12));
    }
  }
}

SCENARIO("The sanity check names every fitted part's tolerance and warns when it is large") {
  board::Snapshot s;
  auto r2 = part("R2", "50R0");
  r2.fields["Tolerance"] = "0.1%";
  s.components = {part("C1", "1pF"), r2, part("R1", "0R"), part("U1", "nRF52"), part("C9", "1pF")};
  s.components.back().dnp = true;
  board::Selection sel; // everything selected, no treatments
  WHEN("the notes are made at 2.44 GHz with the warning at 5 % and every line shown") {
    const auto notes = board::partToleranceNotes(s, sel, 2.44e9, rules(), 0.05, 50, 10, 0);
    auto line = [&](const std::string& ref) {
      for (const auto& n : notes)
        if (has(n, " " + ref + " "))
          return n;
      return std::string();
    };
    THEN("C1 (1 pF, +-0.5 pF assumed) is a warning with its reactance band and the two corner commands") {
      const std::string c1 = line("C1");
      REQUIRE(c1.rfind("WARNING: CHECK part tolerance", 0) == 0);
      REQUIRE(has(c1, "assumed"));
      REQUIRE(has(c1, "-65.2 ohm")); // 1 / (2 pi 2.44 GHz 1 pF)
      REQUIRE(has(c1, "--part C1=c0.5p"));
      REQUIRE(has(c1, "--part C1=c1.5p"));
    }
    THEN("R2 (+-0.1 % from its field) is a plain check line, not a warning") {
      const std::string l = line("R2");
      REQUIRE(l.rfind("CHECK part tolerance", 0) == 0);
      REQUIRE(has(l, "0.1 %"));
    }
    THEN("R1 (0 ohm, a short) says its series inductance is not modelled") {
      REQUIRE(has(line("R1"), "inductance is not modelled"));
    }
    THEN("a part that is not modelled (U1) or not fitted (C9, DNP) has no line") {
      REQUIRE(line("U1").empty());
      REQUIRE(line("C9").empty());
    }
    THEN("the largest relative tolerance comes first") {
      REQUIRE(!notes.empty());
      REQUIRE(has(notes.front(), " C1 "));
    }
  }
  WHEN("only one line per kind is shown") {
    const auto notes = board::partToleranceNotes(s, sel, 2.44e9, rules(), 0.05, 50, 10, 1);
    THEN("the rest are counted in a last line") {
      REQUIRE(notes.size() == 2);
      REQUIRE(has(notes.back(), "2 more"));
    }
  }
  WHEN("C1 is left out of the model by the selection") {
    board::Selection only;
    only.all = false;
    only.owners = {"R2", "R1", "U1", "C9"};
    const auto notes = board::partToleranceNotes(s, only, 2.44e9, rules(), 0.05, 50, 10, 0);
    THEN("it has no line") {
      for (const auto& n : notes)
        REQUIRE(!has(n, " C1 "));
    }
  }
}

SCENARIO("A large tolerance is a warning only where the part's impedance is near the port's") {
  board::Snapshot s;
  s.components = {part("C11", "100pF"), part("C4", "0.2pF")};
  WHEN("the notes are made at 2.44 GHz, port 50 ohm, within a factor of 10, warning at 5 %") {
    const auto notes = board::partToleranceNotes(s, board::Selection{}, 2.44e9, rules(), 0.05, 50, 10, 0);
    auto line = [&](const std::string& ref) {
      for (const auto& n : notes)
        if (has(n, " " + ref + " "))
          return n;
      return std::string();
    };
    THEN("a 100 pF DC block (-0.65 ohm, +-10 %) is listed, not warned, and says why") {
      const std::string l = line("C11");
      REQUIRE(l.rfind("CHECK part tolerance", 0) == 0);
      REQUIRE(has(l, "far from the port's 50 ohm"));
    }
    THEN("a 0.2 pF part at +-0.5 pF reaches 0 (open): only its upper corner is offered, and no 'inf' is "
         "printed") {
      const std::string l = line("C4");
      REQUIRE(has(l, "open"));
      REQUIRE(!has(l, "inf"));
      REQUIRE(has(l, "--part C4=c0.7p"));
      REQUIRE(!has(l, "--part C4=c-"));
    }
  }
}

SCENARIO("Only parts the model really fits are named, and values the user set are the user's") {
  board::Snapshot s;
  s.components = {part("C3", "0.8pF"), part("C4", "0.5pF")};
  GIVEN("the voxelizer fitted only C3 (C4's pads could not be used), and the user set C3 to 0.25 pF") {
    const std::set<std::string> fitted = {"C3"};
    board::Selection sel;
    board::PartTreatment t;
    t.state = board::PartTreatment::State::Values;
    t.c = 0.25e-12;
    WHEN("the notes are made with the fitted set and no treatment") {
      const auto notes =
          board::partToleranceNotes(s, board::Selection{}, 2.44e9, rules(), 0.05, 50, 10, 0, &fitted);
      THEN("C4 has no line") {
        for (const auto& n : notes)
          REQUIRE(!has(n, " C4 "));
        REQUIRE(notes.size() == 1);
      }
    }
    WHEN("C3 carries the user's value") {
      sel.parts["C3"] = t;
      const auto notes = board::partToleranceNotes(s, sel, 2.44e9, rules(), 0.05, 50, 10, 0, &fitted);
      THEN("its line says the values are the user's and offers no corners and no warning") {
        REQUIRE(notes.size() == 1);
        REQUIRE(has(notes[0], "set by the user"));
        REQUIRE(!has(notes[0], "--part"));
        REQUIRE(notes[0].rfind("CHECK", 0) == 0);
      }
    }
  }
}
