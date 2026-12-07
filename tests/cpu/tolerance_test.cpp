// BDD scenarios for a fitted part's tolerance: where it is read from (a footprint field, the value text, or a
// sourced default per kind), and the sanity-check note that says how far the part may be off and how to see
// what that does to the result.
#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>

#include <algorithm>
#include <set>
#include <string>

#include "app/settings.hpp"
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
  // a 0 ohm part's series L by its pad spacing (mm), as in the data file: 0402 up to 1.33 mm, 0.7 nH
  r.zeroOhm = {
      {"0201", 0.83, 0.6e-9}, {"0402", 1.33, 0.7e-9}, {"0603", 1.74, 1.1e-9}, {"over 1206", 0, 2.3e-9}};
  r.zeroOhmWhat = "maker ESL table";
  r.resonanceFactor = 3;
  return r;
}

// A two-terminal part between nets A and B with pads `pitchMm` apart (1 mm: an 0402 by its pad spacing).
board::Component part(const std::string& ref, const std::string& value, double pitchMm = 1.0) {
  board::Component c{ref, value, "F.Cu", 0, 0};
  c.pads = {{"1", "A", 0, 0}, {"2", "B", pitchMm * 1e-3, 0}};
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
    THEN("R1 (0 ohm, a short) says its series inductance is not modelled, and how large it may be") {
      REQUIRE(has(line("R1"), "series inductance the model leaves out"));
      REQUIRE(has(line("R1"), "0.7 nH"));
    }
    THEN("a part that is not modelled (U1) or not fitted (C9, DNP) has no line") {
      REQUIRE(line("U1").empty());
      REQUIRE(line("C9").empty());
    }
    THEN(
        "a warned 0 ohm part comes first (its tolerance is unbounded), then the largest relative tolerance") {
      REQUIRE(notes.size() == 3);
      REQUIRE(has(notes[0], " R1 "));
      REQUIRE(has(notes[1], " C1 "));
    }
  }
  WHEN("only one line per kind is shown") {
    const auto notes = board::partToleranceNotes(s, sel, 2.44e9, rules(), 0.05, 50, 10, 1);
    THEN("the two warnings (R1, C1) are shown although the limit is one, and only R2 is counted in a last "
         "line") {
      REQUIRE(notes.size() == 3);
      REQUIRE(notes[0].rfind("WARNING: ", 0) == 0);
      REQUIRE(notes[1].rfind("WARNING: ", 0) == 0);
      REQUIRE(has(notes.back(), "1 more"));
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

SCENARIO("A 0 ohm part says how large its unmodelled series inductance may be and how to fix it") {
  board::Snapshot s;
  s.components = {part("R7", "0R", 1.02), part("R8", "0R", 1.65), part("C1", "1pF")};
  auto line = [](const std::vector<std::string>& notes, const std::string& ref) {
    for (const auto& n : notes)
      if (has(n, " " + ref + " "))
        return n;
    return std::string();
  };
  WHEN("the notes are made at 2.45 GHz, port 50 ohm, within a factor of 10, warning at 5 %") {
    const auto notes = board::partToleranceNotes(s, board::Selection{}, 2.45e9, rules(), 0.05, 50, 10, 0);
    const std::string r7 = line(notes, "R7");
    THEN("R7 (pads 1.02 mm apart) is a WARNING that names its package and an L range marked assumed") {
      REQUIRE(r7.rfind("WARNING: CHECK part tolerance: R7 0 ohm", 0) == 0);
      REQUIRE(has(r7, "0402"));
      REQUIRE(has(r7, "1.02 mm"));
      REQUIRE(has(r7, "0 to 0.7 nH"));
      REQUIRE(has(r7, "assumed"));
    }
    THEN("it gives the reactance at 2.45 GHz: 2 pi 2.45 GHz 0.7 nH = 10.776 ohm, to 3 significant digits") {
      REQUIRE(has(r7, "0 to 10.8 ohm"));
    }
    THEN("it gives the matched-load |S11| of that reactance, 10.776 / |100 + j10.776| = 0.10714 to 3 "
         "significant digits, and says a resonance moves S11 several times more (3x in the data)") {
      REQUIRE(has(r7, "|S11| by up to 0.107"));
      REQUIRE(has(r7, "resonance"));
      REQUIRE(has(r7, "3x"));
    }
    THEN("it names the remedies: copper, BOM, bench, and the --part command once L is known") {
      REQUIRE(has(r7, "a trace or a net tie"));
      REQUIRE(has(r7, "BOM"));
      REQUIRE(has(r7, "measure"));
      REQUIRE(has(r7, "--part R7=l0.7n"));
    }
    THEN("R8 (pads 1.65 mm apart) reads as an 0603: 1.1 nH, 2 pi 2.45 GHz 1.1 nH = 16.93 ohm (3 digits)") {
      const std::string r8 = line(notes, "R8");
      REQUIRE(has(r8, "0603"));
      REQUIRE(has(r8, "0 to 1.1 nH"));
      REQUIRE(has(r8, "0 to 16.9 ohm"));
    }
  }
  WHEN("only one line per kind is shown") {
    const auto notes = board::partToleranceNotes(s, board::Selection{}, 2.45e9, rules(), 0.05, 50, 10, 1);
    THEN("every warning is shown although the limit is one: R7, R8 (0 ohm) and C1 (1 pF +-0.5 pF, 65 ohm), a "
         "0 "
         "ohm one first, and none is folded into a 'more' line") {
      REQUIRE(notes.size() == 3);
      REQUIRE(has(notes.front(), " 0 ohm "));
      for (const auto& n : notes)
        REQUIRE(n.rfind("WARNING: ", 0) == 0);
    }
  }
  WHEN("the notes are made at 100 MHz, where 0.7 nH is 0.44 ohm, far below 50 / 10 = 5 ohm") {
    const auto notes = board::partToleranceNotes(s, board::Selection{}, 100e6, rules(), 0.05, 50, 10, 0);
    THEN("R7 is listed with its range and remedies but is not a warning") {
      const std::string r7 = line(notes, "R7");
      REQUIRE(r7.rfind("CHECK part tolerance: R7 0 ohm", 0) == 0);
      REQUIRE(has(r7, "0 to 0.44 ohm"));
      REQUIRE(has(r7, "far from the port's 50 ohm"));
      REQUIRE(has(r7, "a trace or a net tie"));
    }
  }
  WHEN("the warning threshold is 0 (the setting's 'warns about none')") {
    const auto notes = board::partToleranceNotes(s, board::Selection{}, 2.45e9, rules(), 0, 50, 10, 0);
    THEN("R7 is not a warning") {
      REQUIRE(line(notes, "R7").rfind("CHECK", 0) == 0);
    }
  }
  WHEN("the user has set R7 to the inductance the note suggests (--part R7=l0.7n)") {
    board::Selection sel;
    board::PartTreatment t;
    t.state = board::PartTreatment::State::Values;
    t.l = 0.7e-9;
    sel.parts["R7"] = t;
    const auto notes = board::partToleranceNotes(s, sel, 2.45e9, rules(), 0.05, 50, 10, 0);
    THEN("its line says the values are the user's, with no 0 ohm range") {
      const std::string r7 = line(notes, "R7");
      REQUIRE(has(r7, "set by the user"));
      REQUIRE(!has(r7, "0 ohm"));
    }
  }
  WHEN("the user made R7 a short on purpose (--part R7=short, or r0: a control)") {
    THEN("its line says so, plainly: no package range and no warning") {
      for (const bool asShort : {true, false}) {
        board::Selection sel;
        board::PartTreatment t;
        t.state = asShort ? board::PartTreatment::State::Short : board::PartTreatment::State::Values;
        if (!asShort)
          t.r = 0;
        sel.parts["R7"] = t;
        const auto notes = board::partToleranceNotes(s, sel, 2.45e9, rules(), 0.05, 50, 10, 0);
        const std::string r7 = line(notes, "R7");
        REQUIRE(r7.rfind("CHECK part tolerance: R7 ", 0) == 0);
        REQUIRE(has(r7, "short set by the user"));
        REQUIRE(!has(r7, "nH"));
      }
    }
  }
  WHEN("R7 is a through-hole link (a wire, not a chip)") {
    board::Snapshot th = s;
    th.components[0].mounting = "through_hole";
    const auto notes = board::partToleranceNotes(th, board::Selection{}, 2.45e9, rules(), 0.05, 50, 10, 0);
    THEN("it gets no chip range, which would understate it, but still the remedies") {
      const std::string r7 = line(notes, "R7");
      REQUIRE(r7.rfind("CHECK part tolerance: R7 0 ohm", 0) == 0);
      REQUIRE(has(r7, "through-hole"));
      REQUIRE(!has(r7, "ohm of reactance"));
      REQUIRE(has(r7, "a trace or a net tie"));
    }
  }
  WHEN("the rules are read from data/part_tolerances.json, as a run reads them") {
    const app::Catalog cat = app::Catalog::load(std::string(FDTD_DATA_DIR) + "/radio_profiles.json");
    const auto notes =
        board::partToleranceNotes(s, board::Selection{}, 2.45e9, cat.toleranceRules(), 0.05, 50, 10, 0);
    const std::string r7 = line(notes, "R7");
    THEN("pads 1.02 mm apart pick its 0402 row: 0.7 nH (to 1e-15 H), 10.8 ohm, a warning marked assumed") {
      const auto& z = cat.toleranceRules().zeroOhm;
      const auto row =
          std::ranges::find_if(z, [](const board::ZeroOhmRange& x) { return 1.02 <= x.upToPitchMm; });
      REQUIRE(row != z.end());
      REQUIRE(row->package == "0402");
      REQUIRE(row->lMax == Approx(0.7e-9).margin(1e-15));
      REQUIRE(cat.toleranceRules().resonanceFactor == Approx(3).margin(1e-12));
      REQUIRE(r7.rfind("WARNING: CHECK part tolerance: R7 0 ohm", 0) == 0);
      REQUIRE(has(r7, "package 0402"));
      REQUIRE(has(r7, "0 to 10.8 ohm"));
      REQUIRE(has(r7, "assumed: the typical series L of a thick-film chip resistor"));
    }
  }
  WHEN("the data file gives no range for 0 ohm parts") {
    auto r = rules();
    r.zeroOhm.clear();
    const auto notes = board::partToleranceNotes(s, board::Selection{}, 2.45e9, r, 0.05, 50, 10, 0);
    THEN("R7 still says its series inductance is left out and names the remedies, with no numbers and no "
         "warning") {
      const std::string r7 = line(notes, "R7");
      REQUIRE(r7.rfind("CHECK part tolerance: R7 0 ohm", 0) == 0);
      REQUIRE(has(r7, "series inductance"));
      REQUIRE(has(r7, "a trace or a net tie"));
      REQUIRE(has(r7, "gives no range"));
      REQUIRE(!has(r7, "ohm of reactance"));
      REQUIRE(r7.rfind("WARNING", 0) != 0);
    }
  }
}

SCENARIO("A warning is never folded into the line that counts the parts not shown") {
  // three 0402 0 ohm links: each a warning at 2.45 GHz (0 to 10.8 ohm, within 50 / 10 to 50 x 10), sorted
  // first (their tolerance has no bound); a 47 ohm resistor at the default +-5 %: a warning too (5 % at the 5
  // % threshold, 47 ohm near 50); a 100 nF capacitor, 0.65 ohm at 2.45 GHz: far from the port, no warning
  board::Snapshot s;
  s.components = {part("R1", "0R"), part("R2", "0R"), part("R3", "0R"), part("R9", "47R"),
                  part("C9", "100nF")};
  auto warnings = [](const std::vector<std::string>& notes) {
    return std::count_if(notes.begin(), notes.end(),
                         [](const std::string& n) { return n.rfind("WARNING: ", 0) == 0; });
  };
  WHEN("three lines per kind are shown (the setting's limit), at 2.45 GHz, port 50 ohm, factor 10, warning "
       "at 5 %") {
    const auto notes = board::partToleranceNotes(s, board::Selection{}, 2.45e9, rules(), 0.05, 50, 10, 3);
    THEN("all four warnings are shown, the resistor's among them, and the 'more' line counts only C9 (1 "
         "part)") {
      REQUIRE(warnings(notes) == 4);
      REQUIRE(std::any_of(notes.begin(), notes.end(), [](const std::string& n) {
        return n.rfind("WARNING: CHECK part tolerance: R9 ", 0) == 0;
      }));
      REQUIRE(notes.size() == 5);
      REQUIRE(has(notes.back(), "1 more part(s) not shown"));
    }
  }
  WHEN("every line is shown (limit 0)") {
    const auto notes = board::partToleranceNotes(s, board::Selection{}, 2.45e9, rules(), 0.05, 50, 10, 0);
    THEN("all five parts have a line and nothing is counted as not shown") {
      REQUIRE(notes.size() == 5);
      REQUIRE(warnings(notes) == 4);
      REQUIRE(
          std::none_of(notes.begin(), notes.end(), [](const std::string& n) { return has(n, "not shown"); }));
    }
  }
}
