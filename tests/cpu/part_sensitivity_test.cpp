// BDD scenarios for the part-tolerance estimate (stage 2): the reciprocity formula on known cases, then one
// run whose estimate is judged against two real runs at the part's corners (a finite difference), with the
// run's own S11 untouched by the estimate.
#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>

#include <cmath>
#include <complex>
#include <limits>
#include <numbers>
#include <vector>

#include "app/part_sensitivity.hpp"
#include "board/snapshot.hpp"
#include "board/voxelize.hpp"
#include "sim/simulation.hpp"

using Catch::Approx;
using cd = std::complex<double>;

SCENARIO("The reciprocity estimate gives a resistor's own change where the port sees only it") {
  GIVEN("a 100 ohm resistor driven directly by the port current I = 1 A (V = 100 V across it)") {
    WHEN("it is one edge and grows by a relative 1") {
      fdtd::LumpedPort e{0, 0, 0, fdtd::X, 100.0, {}};
      const std::vector<cd> v{100.0}, dy{app::unitDeltaY(e, 'R', 1e9)};
      THEN("dZ is +100 ohm (R d, d = 1), to 1e-9") {
        const cd dz = app::reciprocityDeltaZ(v, dy, 1.0);
        REQUIRE(dz.real() == Approx(100.0).margin(1e-9));
        REQUIRE(dz.imag() == Approx(0.0).margin(1e-9));
      }
    }
    WHEN("it is spread over 3 parallel strips of 4 series edges (R_edge = 100 * 3 / 4, V_edge = 25 V)") {
      fdtd::LumpedPort e{0, 0, 0, fdtd::X, 75.0, {}};
      const std::vector<cd> v(12, 25.0), dy(12, app::unitDeltaY(e, 'R', 1e9));
      THEN("the sum over the edges is still +100 ohm, to 1e-9") {
        REQUIRE(app::reciprocityDeltaZ(v, dy, 1.0).real() == Approx(100.0).margin(1e-9));
      }
    }
  }
  GIVEN("an inductor's and a capacitor's edge") {
    const double w = 2 * std::numbers::pi * 2.44e9;
    fdtd::LumpedPort l{0, 0, 0, fdtd::X, std::numeric_limits<double>::infinity(), {}};
    l.inductance = 3.3e-9;
    fdtd::LumpedPort c{0, 0, 0, fdtd::X, std::numeric_limits<double>::infinity(), {}};
    c.capacitance = 1e-12;
    THEN("dY per unit change is -1 / (j w L) and +j w C, and zero for a kind the edge does not have, to "
         "1e-12") {
      REQUIRE(std::abs(app::unitDeltaY(l, 'L', w) - (-1.0 / (cd(0, 1) * w * 3.3e-9))) < 1e-12);
      REQUIRE(std::abs(app::unitDeltaY(c, 'C', w) - cd(0, w * 1e-12)) < 1e-12);
      REQUIRE(app::unitDeltaY(l, 'R', w) == cd(0));
      REQUIRE(app::unitDeltaY(c, 'L', w) == cd(0));
    }
    THEN(
        "an inductor's reactance grows with it: dZ of a series L driven by 1 A is +j w L per unit, to 1e-9") {
      const std::vector<cd> v{cd(0, w * 3.3e-9)}, dy{app::unitDeltaY(l, 'L', w)};
      const cd dz = app::reciprocityDeltaZ(v, dy, 1.0);
      REQUIRE(dz.real() == Approx(0.0).margin(1e-9));
      REQUIRE(dz.imag() == Approx(w * 3.3e-9).margin(1e-9));
    }
  }
}

namespace {

// The 10 mm box of sim_test.cpp's resistive-load scenario, with the load as a fitted part R1 of `value`
// (its pads 0.8 mm wide on the two copper areas, 2.2 mm apart) in place of the passive port.
board::Snapshot boxWithPart(const char* value) {
  std::string json = R"({"format":"kicad-em-fdtd.snapshot","version":1,
      "board":{"name":"part"},
      "outline":[[0,0],[0.01,0],[0.01,0.01],[0,0.01]],
      "stackup":[{"name":"F.Cu","kind":"copper"},
                 {"name":"core","kind":"dielectric","thickness":0.0008,"epsilon_r":4.4,"loss_tangent":0.0}],
      "copper":[{"layer":"F.Cu","owner":"","net":"A","polygon":[[0.0012,0.0012],[0.0029,0.0012],[0.0029,0.0088],[0.0012,0.0088]]},
                {"layer":"F.Cu","owner":"","net":"B","polygon":[[0.0051,0.0012],[0.0088,0.0012],[0.0088,0.0088],[0.0051,0.0088]]},
                {"layer":"F.Cu","owner":"R1","net":"A","polygon":[[0.0025,0.0066],[0.0029,0.0066],[0.0029,0.0074],[0.0025,0.0074]]},
                {"layer":"F.Cu","owner":"R1","net":"B","polygon":[[0.0051,0.0066],[0.0055,0.0066],[0.0055,0.0074],[0.0051,0.0074]]}],
      "vias":[],
      "components":[{"ref":"R1","value":")";
  json += value;
  json += R"(","layer":"F.Cu","x":0.004,"y":0.007,
                     "pads":[{"number":"1","net":"A","x":0.0027,"y":0.007},{"number":"2","net":"B","x":0.0053,"y":0.007}]}],
      "ports":[{"name":"P1","layer":"F.Cu","a":[0.003,0.004],"b":[0.005,0.004],"width":0.0022,"impedance":50}]})";
  return board::parseSnapshot(json);
}

} // namespace

namespace {

// The four runs of the scenario below, made once (Catch2 runs a WHEN again for each THEN; four CPU solves per
// THEN held the CPU queue for an hour in a Debug build): the box with R1 = 100 ohm with the estimate attached
// and without, and R1 set to 95 and 105 ohm, with the estimate's effects and the input impedance its own list
// gives.
struct CornerRuns {
  fdtd::SParam1 withEst, plain;
  std::vector<cd> lo, hi, listS11;
  std::vector<app::PartEffect> effects;
  bool fitted = false, attached = false;
};

// Runs them on first use (seconds in Release, minutes under the sanitizers).
const CornerRuns& cornerRuns() {
  static const CornerRuns runs = [] {
    CornerRuns c;
    const board::GridPlan plan{
        .lateralCell = 1e-3, .maxDielectricCell = 0.4e-3, .airMargin = 8e-3, .airCell = 1e-3};
    const auto snap = boxWithPart("100");
    const auto model = board::voxelize(snap, board::Selection{}, plan, 0.45e9);
    c.fitted = model.fittedParts.count("R1") == 1;
    sim::RunOptions opt;
    opt.fMinHz = 0.3e9;
    opt.fMaxHz = 0.6e9;
    opt.points = 7;
    opt.cpmlCells = 6;
    sim::RunOptions withEst = opt;
    app::PartSensitivity sens(model, sim::sweepFrequencies(opt), sim::excitationPulse(opt));
    c.attached = !sens.empty();
    sens.attach(withEst);
    c.withEst = sim::runOnePort(model, withEst, sim::makeCpuEngine).s;
    c.plain = sim::runOnePort(model, opt, sim::makeCpuEngine).s;
    for (std::size_t k = 0; k < c.withEst.s11.size(); ++k) {
      const cd z = sens.zIn(k);
      c.listS11.push_back((z - 50.0) / (z + 50.0));
    }
    c.effects = sens.effects();
    auto corner = [&](double ohm) {
      board::Selection sel;
      board::PartTreatment t;
      t.state = board::PartTreatment::State::Values;
      t.r = ohm;
      sel.parts["R1"] = t;
      return sim::runOnePort(board::voxelize(snap, sel, plan, 0.45e9), opt, sim::makeCpuEngine).s.s11;
    };
    c.lo = corner(95);
    c.hi = corner(105);
    return c;
  }();
  return runs;
}

} // namespace

SCENARIO("A run's part-tolerance estimate agrees with two runs at the part's corners", "[slow]") {
  GIVEN("a 50 ohm port into a fitted 100 ohm resistor R1 in a small box, 0.3-0.6 GHz") {
    WHEN("it is run once with the estimate attached and once without, and R1 is run at 95 and 105 ohm") {
      const CornerRuns& c = cornerRuns();
      REQUIRE(c.fitted);
      REQUIRE(c.attached);
      THEN("the run's S11 is the same to the bit: the estimate only reads fields") {
        REQUIRE(c.withEst.s11 == c.plain.s11);
      }
      THEN("the input impedance from the estimate's own list gives the run's S11 within 0.005") {
        for (std::size_t k = 0; k < c.withEst.s11.size(); ++k) {
          INFO("f " << c.withEst.frequenciesHz[k] * 1e-9 << " GHz: list " << c.listS11[k] << ", run "
                    << c.withEst.s11[k]);
          REQUIRE(std::abs(c.listS11[k] - c.withEst.s11[k]) < 0.005);
        }
      }
      THEN("0.05 times the estimate's dS11 is the finite difference (hi - lo) / 2 within 10 % of its size") {
        REQUIRE(c.effects.size() == 1);
        REQUIRE(c.effects[0].ref == "R1");
        for (std::size_t k = 0; k < c.lo.size(); ++k) {
          const cd fd = 0.5 * (c.hi[k] - c.lo[k]), est = 0.05 * c.effects[0].dS11[k];
          INFO("f " << c.withEst.frequenciesHz[k] * 1e-9 << " GHz: estimate " << est << ", corners " << fd);
          REQUIRE(std::abs(est - fd) < 0.1 * std::abs(fd));
        }
      }
      // The analytic size, not the complex value: the box's own reactance turns the phase (the corner runs
      // gave 0.0219 - 0.0037j at 0.3 GHz, size 0.0222, about 10 degrees), which a complex limit of 0.004
      // missed by 0.0003 on 2026-12-05; changed after that result, and said so here.
      THEN("and its size is the analytic 0.022 (|dS11/dR| = 100 / 150^2 at R = 100), within 0.001") {
        REQUIRE(c.effects.size() == 1);
        for (std::size_t k = 0; k < c.lo.size(); ++k) {
          INFO("f " << c.withEst.frequenciesHz[k] * 1e-9 << " GHz: estimate " << 0.05 * c.effects[0].dS11[k]);
          REQUIRE(std::abs(std::abs(0.05 * c.effects[0].dS11[k]) - 100.0 * 5.0 / (150.0 * 150.0)) < 0.001);
        }
      }
    }
  }
}

namespace {

// A two-terminal part between nets A and B with pads 1 mm apart.
board::Component twoPad(const std::string& ref, const std::string& value) {
  board::Component c{ref, value, "F.Cu", 0, 0};
  c.pads = {{"1", "A", 0, 0}, {"2", "B", 0.001, 0}};
  return c;
}

// The defaults of data/part_tolerances.json for R and small C, written out.
board::ToleranceRules someRules() {
  board::ToleranceRules r;
  r.defaults = {{'R', 0, 0.05, 0, "a resistor", "maker R"},
                {'C', 10e-12, 0, 0.25e-12, "a small C", "maker C"}};
  return r;
}

} // namespace

SCENARIO("The run summary says what each part's tolerance does to the match, and warns when it breaks it") {
  board::Snapshot s;
  s.components = {twoPad("C1", "1pF"), twoPad("R1", "50R0"), twoPad("C2", "1pF")};
  fdtd::SParam1 s11;
  for (int i = 0; i < 9; ++i) {
    s11.frequenciesHz.push_back(2.40e9 + 0.01e9 * i);
    s11.s11.emplace_back(0.1, 0.0); // -20 dB across the band
  }
  const std::vector<cd> big(9, cd(1.0, 0.0)), small(9, cd(0.01, 0.0));
  const std::vector<app::PartEffect> eff{{"R1", 'R', small, 1.44}, {"C1", 'C', big}, {"C2", 'C', big}};
  board::Selection sel;
  board::PartTreatment user;
  user.state = board::PartTreatment::State::Values;
  user.c = 1e-12;
  sel.parts["C2"] = user;
  WHEN("the lines are made for the band 2.4-2.4835 GHz with every line shown") {
    const auto lines = app::partEffectLines(eff, s, sel, someRules(), s11, 2.4e9, 2.4835e9, 0);
    auto line = [&](const std::string& ref) {
      for (const auto& l : lines)
        if (l.find(" " + ref + " ") != std::string::npos)
          return l;
      return std::string();
    };
    THEN("C1 (+-0.25 pF on 1 pF, dS11 1 per unit: |S11| 0.1 -> 0.35, -9.1 dB) is a warning, listed first") {
      REQUIRE(!lines.empty());
      REQUIRE(lines.front().rfind("WARNING: check: part tolerance effect: C1 ", 0) == 0);
      REQUIRE(line("C1").find("-9.1 dB") != std::string::npos);
      REQUIRE(line("C1").find("assumed") != std::string::npos);
      REQUIRE(line("C1").find("rough") != std::string::npos); // 0.25 > 0.2
    }
    THEN("R1 (+-5 %, dS11 0.01 per unit) is a plain line that moves the match by 0.0005") {
      REQUIRE(line("R1").rfind("check: part tolerance effect: R1 ", 0) == 0);
      REQUIRE(line("R1").find("0.0005") != std::string::npos);
    }
    THEN("R1, which the model holds at 1.44 times its value (dead strips), says so; C1, held at its value, "
         "does not") {
      REQUIRE(line("R1").find("the model holds R1 at x1.44 of its value (CHECK part strips)") !=
              std::string::npos);
      REQUIRE(line("C1").find("CHECK part strips") == std::string::npos);
    }
    THEN("C2, whose value the user set, has no line, and the last line bounds both parts at once") {
      REQUIRE(line("C2").empty());
      REQUIRE(lines.back().find("all 2 parts at their worst at once") != std::string::npos);
    }
  }
  WHEN("an estimate is not finite (a NaN from the run)") {
    const std::vector<cd> nan(9, cd(std::numeric_limits<double>::quiet_NaN(), 0.0));
    const auto lines = app::partEffectLines({{"R1", 'R', nan}}, s, sel, someRules(), s11, 2.4e9, 2.4835e9, 0);
    THEN("its line says it was not computed instead of printing numbers") {
      REQUIRE(!lines.empty());
      REQUIRE(lines.front() ==
              "check: part tolerance effect: R1 not computed: the estimate from this run is not "
              "finite (run the corners the CHECK part tolerance note names)");
    }
  }
  WHEN("one part line is shown") {
    const auto lines = app::partEffectLines(eff, s, sel, someRules(), s11, 2.4e9, 2.4835e9, 1);
    THEN("the rest are counted, then the bound") {
      REQUIRE(lines.size() == 3);
      REQUIRE(lines[1].find("1 more part(s) not shown") != std::string::npos);
    }
  }
}
