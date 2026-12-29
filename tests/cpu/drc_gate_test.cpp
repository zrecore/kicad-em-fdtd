// BDD scenarios for the gate on KiCad's own checks (docs/sanity-checks.md): what stops a run, what is a line,
// and what a missing, late or foreign result does. The reports are written by hand; nothing here runs KiCad.
#include <catch2/catch_test_macros.hpp>
#include <filesystem>
#include <fstream>
#include <string>

#include "app/drc_gate.hpp"

namespace {
namespace fs = std::filesystem;
namespace drc = app::drc;
constexpr double kNow = 1e9; // seconds: the clock the scenarios read

// A board with a port from ANT (F.Cu) down to GND (B.Cu) at (6, 6) mm, and copper of SIG that has no port.
board::Snapshot fed() {
  board::Snapshot s;
  const auto add = [&](const char* layer, const char* net, double x0, double y0, double x1, double y1) {
    board::CopperShape c;
    c.layer = layer, c.net = net;
    c.outer = {
        {x0 * 1e-3, y0 * 1e-3}, {x1 * 1e-3, y0 * 1e-3}, {x1 * 1e-3, y1 * 1e-3}, {x0 * 1e-3, y1 * 1e-3}};
    s.copper.push_back(c);
  };
  add("F.Cu", "ANT", 5, 5, 20, 7);
  add("F.Cu", "SIG", 5, 10, 20, 12);
  add("B.Cu", "GND", 0, 0, 40, 40);
  board::PortDef p;
  p.name = "P1", p.layer = "F.Cu", p.layerB = "B.Cu", p.a = p.b = {6e-3, 6e-3};
  s.ports.push_back(p);
  return s;
}

// A finding of one type on one net ("" for an unknown one) at two places, mm.
drc::Finding finding(const std::string& type, const std::string& net, double x = 12.4, double y = 30.1) {
  drc::Finding f;
  f.type = type;
  if (!net.empty())
    f.nets = {net};
  f.places = {{x * 1e-3, y * 1e-3}, {(x + 1) * 1e-3, y * 1e-3}};
  return f;
}

// A finished check with these findings.
drc::Report done(const std::vector<drc::Finding>& findings) {
  drc::Report r;
  r.state = drc::State::Done;
  r.findings = findings;
  return r;
}

// How many of the lines contain a text.
std::ptrdiff_t with(const std::vector<std::string>& lines, const std::string& text) {
  return std::ranges::count_if(lines, [&](const auto& l) { return l.find(text) != std::string::npos; });
}

// Writes a result file and reads it as the window does.
drc::Report read(const std::string& json, const std::string& key, bool alive = true) {
  const fs::path dir = fs::path(FDTD_TEST_TMP) / "drc_gate";
  fs::create_directories(dir);
  std::ofstream(dir / "k1.json") << json;
  fs::remove(dir / "k2.json");
  return drc::readReport(dir, key, kNow, [alive](long) { return alive; });
}
} // namespace

SCENARIO("A missing connection stops a run only when it is on a net of the port") {
  const auto s = fed();
  for (const std::string net : {"ANT", "GND"}) {
    GIVEN("a missing connection on the port's net " + net) {
      const auto v = drc::judge(done({finding("unconnected_items", net)}), s, {});
      THEN("it stops the run, with the net, the number of items and the place") {
        REQUIRE(v.stops ==
                std::vector<std::string>{"Net " + net + ": 2 items are not connected, near (12.4, 30.1) mm"});
      }
    }
  }
  GIVEN("one on a net without a port") {
    const auto v = drc::judge(done({finding("unconnected_items", "SIG")}), s, {});
    THEN("it does not stop, and is counted") {
      REQUIRE(v.stops.empty());
      REQUIRE(with(v.lines, "KiCad reports 1 other item") == 1);
    }
  }
  GIVEN("one whose net is not known") {
    const auto v = drc::judge(done({finding("unconnected_items", "")}), s, {});
    THEN("it stops: it may be the port's") {
      REQUIRE(with(v.stops,
                   "A net that could not be identified: 2 items are not connected, near (12.4, 30.1) mm "
                   "(it may be the port's)") == 1);
    }
  }
  GIVEN("three on one net that share an item") {
    auto a = finding("unconnected_items", "ANT"), b = finding("unconnected_items", "ANT", 13.4),
         c = finding("unconnected_items", "ANT", 6.0, 6.5);
    const auto v = drc::judge(done({a, b, c}), s, {});
    THEN("they are one line, each item counted once, at the place nearest to the port") {
      REQUIRE(v.stops == std::vector<std::string>{"Net ANT: 5 items are not connected, near (6.0, 6.5) mm"});
    }
  }
  GIVEN("one that names a single item") {
    auto f = finding("unconnected_items", "ANT");
    f.places.resize(1);
    THEN("the line is in the singular") {
      REQUIRE(with(drc::judge(done({f}), s, {}).stops, "1 item is not connected") == 1);
    }
  }
  GIVEN("one that is excluded in KiCad") {
    auto f = finding("unconnected_items", "ANT");
    f.excluded = true;
    const auto v = drc::judge(done({f}), s, {});
    THEN("it does not stop, and is said to be excluded") {
      REQUIRE(v.stops.empty());
      REQUIRE(with(v.lines, "excluded in KiCad") == 1);
    }
  }
}

SCENARIO("A zone without fill and an open outline stop a run") {
  GIVEN("a zone of any net with no fill, and the check itself failed") {
    drc::Report r;
    r.state = drc::State::Failed;
    r.problem = "kicad-cli was not found";
    auto s = fed();
    s.unfilledZones = {{"GND", {"F.Cu", "B.Cu"}}};
    const auto v = drc::judge(r, s, {});
    THEN("the zone stops the run all the same, and the reason is a line") {
      REQUIRE(v.stops == std::vector<std::string>{"Zone 'GND' on F.Cu, B.Cu has no copper fill: refill it in "
                                                  "KiCad (Edit > Fill All Zones)"});
      REQUIRE(with(v.lines, "DRC was not run: kicad-cli was not found") == 1);
    }
  }
  GIVEN("two findings about the outline") {
    const auto v =
        drc::judge(done({finding("invalid_outline", ""), finding("invalid_outline", "")}), fed(), {});
    THEN("the outline is said to be open once") {
      REQUIRE(v.stops == std::vector<std::string>{"The board outline is not a closed shape"});
    }
  }
}

SCENARIO(
    "The port's nets are the pads' when the plugin tells them, and else those of the copper under its ends") {
  const auto inPlane = [](double bx, double by, const char* netA, const char* netB) {
    auto s = fed();
    s.ports[0].layerB.clear();
    s.ports[0].a = {6e-3, 7e-3}; // on ANT's edge
    s.ports[0].b = {bx * 1e-3, by * 1e-3};
    s.ports[0].netA = netA, s.ports[0].netB = netB;
    return s;
  };
  const auto stops = [](const board::Snapshot& s, const char* net) {
    return drc::judge(done({finding("unconnected_items", net)}), s, {}).stops;
  };
  GIVEN("an in-plane port from ANT to SIG, no nets told") {
    const auto s = inPlane(6, 10, "", "");
    THEN("a missing connection of either stops the run, and of GND does not") {
      REQUIRE(stops(s, "ANT").size() == 1);
      REQUIRE(stops(s, "SIG").size() == 1);
      REQUIRE(stops(s, "GND").empty());
    }
  }
  GIVEN("one whose second end lies 1.5 mm off any copper, the nets told by the plugin") {
    const auto s = inPlane(6, 8.5, "ANT", "SIG");
    THEN("the told nets count") {
      REQUIRE(stops(s, "SIG").size() == 1);
      REQUIRE(stops(s, "GND").empty());
    }
  }
  GIVEN("the same without the nets") {
    const auto s = inPlane(6, 8.5, "", "");
    THEN("any missing connection stops: it may be the port's, and the line says so") {
      REQUIRE(stops(s, "OTHER").size() == 1);
      REQUIRE(with(stops(s, "OTHER"), "Net OTHER: 2 items are not connected, near (12.4, 30.1) mm "
                                      "(it may be the port's)") == 1);
    }
    THEN("one that is certainly the port's is said without doubt") {
      REQUIRE(with(stops(s, "ANT"), "may be") == 0);
    }
  }
  GIVEN("one whose second end lies on copper without a net") {
    auto s = inPlane(6, 10, "", "");
    s.copper[1].net.clear();
    THEN("that net is not known either") {
      REQUIRE(stops(s, "OTHER").size() == 1);
    }
  }
  GIVEN("one whose second end is nearest to another net's copper, the nets told by the plugin") {
    const auto s = inPlane(6, 10, "ANT", "GND");
    THEN("the nearest copper does not count") {
      REQUIRE(stops(s, "SIG").empty());
      REQUIRE(stops(s, "GND").size() == 1);
    }
  }
}

SCENARIO("What the user overrode holds for that board, those stops and that port, and for nothing else") {
  auto s = fed();
  s.drcKey = "k1";
  const auto full = done(std::vector<drc::Finding>(499, finding("unconnected_items", "SIG")));
  const auto token = [&](const board::Snapshot& b) { return drc::overrideToken(b, drc::judge(full, b, {})); };
  const std::string said = token(s);
  GIVEN("the same again") {
    THEN("it holds") {
      REQUIRE(token(s) == said);
    }
  }
  GIVEN("another state of the board with the same stops") {
    s.drcKey = "k2";
    THEN("it does not hold") {
      REQUIRE(token(s) != said);
    }
  }
  GIVEN("another port of the same board with the same stops") {
    s.ports[0].netA = "SIG2";
    THEN("it does not hold") {
      REQUIRE(drc::judge(full, s, {}).stops == drc::judge(full, fed(), {}).stops);
      REQUIRE(token(s) != said);
    }
  }
}

SCENARIO("Zones the saved board has no copper in were filled on the copy, and that is said, not hidden") {
  GIVEN("a check that filled GND on F.Cu, B.Cu and four more zones on the copy, and found nothing else") {
    auto r = done({});
    r.refilled = {
        {"GND", {"F.Cu", "B.Cu"}}, {"A", {"F.Cu"}}, {"B", {"F.Cu"}}, {"C", {"F.Cu"}}, {"D", {"F.Cu"}}};
    const auto v = drc::judge(r, fed(), {});
    THEN("nothing stops, and one line names three zones, counts the rest and says what to do") {
      REQUIRE(v.stops.empty());
      REQUIRE(with(v.lines,
                   "The saved board's zones 'GND' on F.Cu, B.Cu, 'A' on F.Cu, 'B' on F.Cu (and 2 more) "
                   "hold no copper: DRC filled them on a copy before checking (fill the zones in "
                   "KiCad and save the board)") == 1);
    }
  }
  GIVEN("one zone filled on the copy, and a missing connection on the port's net that the fill left") {
    auto r = done({finding("unconnected_items", "ANT")});
    r.refilled = {{"GND", {"B.Cu"}}};
    const auto v = drc::judge(r, fed(), {});
    THEN("the missing connection still stops: after the fill it is real, and the zone is in the singular") {
      REQUIRE(with(v.stops, "Net ANT: 2 items are not connected") == 1);
      REQUIRE(with(v.lines,
                   "The saved board's zone 'GND' on B.Cu holds no copper: DRC filled it on a copy") == 1);
    }
  }
  GIVEN("a zone the fill reached that has no copper in the open board either, and one the open board lists") {
    auto r = done({});
    r.refilled = {{"GND", {"F.Cu"}}};
    r.unjudged = {{"VDD", {"B.Cu"}}, {"AUX", {"In1.Cu"}}};
    auto s = fed();
    s.unfilledZones = {{"AUX", {"In1.Cu"}}};
    const auto v = drc::judge(r, s, {});
    THEN("the first stops the run: its missing connections were hidden by the fill; the second stops once") {
      REQUIRE(with(v.stops,
                   "Zone 'VDD' on B.Cu holds no copper in the open board: DRC filled it on its copy, "
                   "so the connections through it were not checked (fill the zones in KiCad)") == 1);
      REQUIRE(with(v.stops, "'AUX'") == 1);
      REQUIRE(with(v.stops, "Zone 'AUX' on In1.Cu has no copper fill") == 1);
    }
  }
  GIVEN("a result written before the plugin filled anything, and one that names its zones") {
    const std::string head = R"({"schema":1,"key":"k1","state":"done","started":999999990,"off":[],)";
    const auto before = read(head + R"("findings":[]})", "k1");
    const auto after = read(head + R"("findings":[],"refilled":[{"name":"GND","layers":["F.Cu","B.Cu"]}],)" +
                                R"("unjudged":[{"name":"VDD","layers":["B.Cu"]}]})",
                            "k1");
    THEN("the first fills none, the second its zone with its layers") {
      REQUIRE(before.state == drc::State::Done);
      REQUIRE(before.refilled.empty());
      REQUIRE(after.refilled.size() == 1);
      REQUIRE(after.refilled[0].name == "GND");
      REQUIRE(after.refilled[0].layers == std::vector<std::string>{"F.Cu", "B.Cu"});
      REQUIRE(before.unjudged.empty());
      REQUIRE(after.unjudged.size() == 1);
      REQUIRE(after.unjudged[0].name == "VDD");
    }
  }
}

SCENARIO("A check of the open board names where a refill would change the copper, as one line, and says when "
         "it could not read the open board") {
  GIVEN("a check of the open board whose refill changes the copper of four zones and layers") {
    auto r = done({});
    r.openBoard = true;
    r.stale = {{"+3V3", "In2.Cu", 191.66, 13462.4},
               {"VCC", "In5.Cu", 15.0, 2754.0},
               {"GND", "B.Cu", 2.44, 93.0},
               {"teardrop", "F.Cu", 1.2, 0.0}};
    const auto v = drc::judge(r, fed(), {});
    THEN("nothing stops (a refill moves some copper on nearly every board), and one line names the first "
         "three with their sizes") {
      REQUIRE(v.stops.empty());
      REQUIRE(with(v.lines, "A refill would change the copper of '+3V3' on In2.Cu by 191.7 of 13462 mm2, "
                            "'VCC' on In5.Cu by 15.0 of 2754 mm2, 'GND' on B.Cu by 2.4 of 93 mm2 (and 1 "
                            "more); the run uses the copper the open board has (refill the zones in KiCad if "
                            "the board changed after the last fill)") == 1);
    }
    THEN("nothing is said about the saved file") {
      REQUIRE(with(v.lines, "saved") == 0);
    }
  }
  GIVEN("one zone a refill would change, and one the open board already lists as unfilled") {
    auto r = done({});
    r.openBoard = true;
    r.stale = {{"AUX", "In1.Cu", 50.0, 0.0}, {"GND", "B.Cu", 9.65, 2828.9}};
    auto s = fed();
    s.unfilledZones = {{"AUX", {"F.Cu", "In1.Cu"}}};
    const auto v = drc::judge(r, s, {});
    THEN("the first is named; the second keeps only its stop") {
      REQUIRE(with(v.lines, "A refill would change the copper of 'GND' on B.Cu by 9.7 of 2829 mm2; the run "
                            "uses the copper the open board has") == 1);
      REQUIRE(with(v.lines, "'AUX'") == 0);
      REQUIRE(with(v.stops, "Zone 'AUX' on F.Cu, In1.Cu has no copper fill") == 1);
    }
  }
  GIVEN("a check of the open board whose refill could not be made") {
    auto r = done({});
    r.openBoard = true;
    r.staleProblem = "kicad-cli ended with code 3";
    const auto v = drc::judge(r, fed(), {});
    THEN("a line says that the fill was not compared, and why") {
      REQUIRE(with(v.lines,
                   "not checked: whether the zones' fill is current (kicad-cli ended with code 3)") == 1);
    }
  }
  GIVEN("a check of the saved file because KiCad could not hand over the open board") {
    auto r = done({});
    r.openProblem = "ApiError: KiCad returned error: no handler";
    const auto v = drc::judge(r, fed(), {});
    THEN("the saved-file line gives the reason") {
      REQUIRE(with(v.lines, "DRC ran on the saved file; unsaved edits are not checked (the open board "
                            "could not be read: ApiError: KiCad returned error: no handler)") == 1);
    }
  }
  GIVEN("a result of the open board, and one of the saved file that says why") {
    const std::string head = R"({"schema":1,"key":"k1","state":"done","started":999999990,"off":[],)";
    const auto open =
        read(head + R"("findings":[],"source":"open","stale":[{"name":"GND","layers":["F.Cu"],)" +
                 R"("mm2":2.5,"of_mm2":100.0}],"stale_problem":""})",
             "k1");
    const auto saved = read(head + R"("findings":[],"source":"saved","open_problem":"no handler"})", "k1");
    THEN("the first is the open board's with its change, the second the saved file's with its reason") {
      REQUIRE(open.openBoard);
      REQUIRE(open.stale.size() == 1);
      REQUIRE(open.stale[0].name == "GND");
      REQUIRE(open.stale[0].layer == "F.Cu");
      REQUIRE(open.stale[0].mm2 == 2.5);
      REQUIRE(open.stale[0].ofMm2 == 100.0);
      REQUIRE(open.staleProblem.empty());
      REQUIRE_FALSE(saved.openBoard);
      REQUIRE(saved.openProblem == "no handler");
    }
  }
}

SCENARIO("Findings that change the copper are lines, not stops, whatever their net") {
  GIVEN("four dangling vias, a clearance of 0.2 mm, one of 0.001 mm and a silkscreen overlap") {
    auto wide = finding("clearance", "SIG"), touching = finding("clearance", "SIG");
    wide.gapMm = 0.2, touching.gapMm = 0.001;
    std::vector<drc::Finding> f(4, finding("via_dangling", "SIG"));
    f.insert(f.end(), {wide, touching, finding("silk_overlap", "")});
    const auto v = drc::judge(done(f), fed(), {});
    THEN("nothing stops") {
      REQUIRE(v.stops.empty());
    }
    THEN("there is one line per kind, with at most three places") {
      REQUIRE(with(v.lines, "KiCad reports 4 items on nets in the model: dangling via, near "
                            "(12.4, 30.1), (12.4, 30.1), (12.4, 30.1) mm (and 1 more)") == 1);
      REQUIRE(with(v.lines, "KiCad reports 1 item on nets in the model: clearance, near") == 1);
    }
    THEN("the wide gap and the silkscreen are only counted") {
      REQUIRE(with(v.lines, "KiCad reports 2 other items") == 1);
    }
    THEN("the saved file is said to be what was checked") {
      REQUIRE(with(v.lines, "DRC ran on the saved file; unsaved edits are not checked") == 1);
    }
  }
  GIVEN("copper that overlaps, which KiCad may report as a gap under zero, and a clearance without a gap") {
    auto overlap = finding("clearance", "SIG"), without = finding("clearance", "SIG");
    overlap.gapMm = -0.05;
    const auto v = drc::judge(done({overlap, without}), fed(), {});
    THEN("the overlap is a line, the other is only counted") {
      REQUIRE(with(v.lines, "KiCad reports 1 item on nets in the model: clearance") == 1);
      REQUIRE(with(v.lines, "KiCad reports 1 other item") == 1);
    }
  }
  GIVEN("a dangling via that is excluded in KiCad") {
    auto f = finding("via_dangling", "SIG");
    f.excluded = true;
    const auto v = drc::judge(done({f}), fed(), {});
    THEN("it is only counted: the user has judged it") {
      REQUIRE(with(v.lines, "in the model:") == 0);
      REQUIRE(with(v.lines, "KiCad reports 1 other item") == 1);
    }
  }
  GIVEN("a difference from the schematic on the port's net, and one on another") {
    const auto v =
        drc::judge(done({finding("net_conflict", "ANT"), finding("net_conflict", "SIG")}), fed(), {});
    THEN("only the port's is a line of its own") {
      REQUIRE(with(v.lines, "KiCad reports 1 item on nets in the model: difference from the schematic") == 1);
      REQUIRE(with(v.lines, "KiCad reports 1 other item") == 1);
    }
  }
  GIVEN("a dangling track on a net that the selection leaves out of the model") {
    board::Selection sel;
    sel.netFilter = true, sel.nets = {"ANT", "GND"};
    const auto v = drc::judge(done({finding("track_dangling", "SIG")}), fed(), sel);
    THEN("it is counted as left out of the model") {
      REQUIRE(with(v.lines, "KiCad reports 1 item on nets left out of the model: dangling track") == 1);
      REQUIRE(with(v.lines, "in the model:") == 0);
    }
  }
}

SCENARIO(
    "KiCad lists only so many findings of a kind, so a full list proves nothing about what is not in it") {
  // measured with kicad-cli 10.0.7: 499 missing connections, 199 of most other kinds
  const auto many = [](const char* type, std::size_t n) {
    return done(std::vector<drc::Finding>(n, finding(type, "SIG")));
  };
  GIVEN("as many missing connections as KiCad lists, none of them on the port's nets") {
    const auto v = drc::judge(many("unconnected_items", 499), fed(), {});
    THEN("it stops: the port's may be among those not listed") {
      REQUIRE(v.stops == std::vector<std::string>{
                             "KiCad lists only the first 499 missing connections: one on the port's nets may "
                             "not be listed"});
    }
  }
  GIVEN("one fewer") {
    THEN("the list is whole, and it does not stop") {
      REQUIRE(drc::judge(many("unconnected_items", 498), fed(), {}).stops.empty());
    }
  }
  GIVEN("a full list with one on the port's net") {
    auto r = many("unconnected_items", 498);
    r.findings.push_back(finding("unconnected_items", "ANT"));
    const auto v = drc::judge(r, fed(), {});
    THEN("that one is named, and that the list is full") {
      REQUIRE(with(v.stops, "Net ANT") == 1);
      REQUIRE(with(v.stops, "only the first 499") == 1);
    }
  }
  GIVEN("as many dangling vias as KiCad lists") {
    THEN("their line says that there may be more") {
      REQUIRE(with(drc::judge(many("via_dangling", 199), fed(), {}).lines,
                   "KiCad lists at most 199 findings of one kind, and reached that for: dangling via") == 1);
      REQUIRE(with(drc::judge(many("via_dangling", 198), fed(), {}).lines, "at most") == 0);
    }
  }
  GIVEN("many clearance findings, which KiCad lists more of") {
    THEN("it is said only from 499") {
      REQUIRE(with(drc::judge(many("clearance", 498), fed(), {}).lines, "at most") == 0);
      REQUIRE(with(drc::judge(many("clearance", 499), fed(), {}).lines,
                   "at most 499 findings of one kind, and reached that for: clearance") == 1);
    }
  }
  GIVEN("as many differences from the schematic as KiCad lists, none on the port's nets") {
    THEN("a line says that there may be more: the port's may be among those not listed") {
      REQUIRE(with(drc::judge(many("net_conflict", 199), fed(), {}).lines,
                   "KiCad lists at most 199 findings of one kind, and reached that for: difference from the "
                   "schematic") == 1);
      REQUIRE(with(drc::judge(many("net_conflict", 198), fed(), {}).lines, "at most") == 0);
    }
  }
  GIVEN("a full list of silkscreen findings") {
    THEN("nothing is said: it does not matter here") {
      REQUIRE(with(drc::judge(many("silk_overlap", 199), fed(), {}).lines, "at most") == 0);
    }
  }
}

SCENARIO("A check that is switched off in the project is said to be missing") {
  GIVEN("unconnected_items and a check about text switched off") {
    auto r = done({});
    r.off = {"text_height", "unconnected_items"};
    const auto v = drc::judge(r, fed(), {});
    THEN("only the one that matters is named") {
      REQUIRE(with(v.lines, "not checked: missing connection is switched off in this project") == 1);
      REQUIRE(with(v.lines, "text_height") == 0);
    }
  }
}

SCENARIO("What a check could not look at is said") {
  GIVEN("a board without a schematic") {
    auto r = done({});
    r.schematic = false;
    THEN("the comparison with it is said to be missing") {
      REQUIRE(with(drc::judge(r, fed(), {}).lines,
                   "not checked: difference from the schematic (this board has no schematic)") == 1);
    }
  }
  GIVEN("a KiCad that does not say which checks are switched off") {
    auto r = done({});
    r.offKnown = false;
    THEN("that is said") {
      REQUIRE(
          with(drc::judge(r, fed(), {}).lines,
               "not checked: whether a check is switched off in this project (this KiCad does not say)") ==
          1);
    }
  }
}

SCENARIO("A board that is clean, or has no result, gets no dialog") {
  GIVEN("a clean check") {
    const auto v = drc::judge(done({}), fed(), {});
    THEN("nothing stops, and the only line says what was checked") {
      REQUIRE(v.stops.empty());
      REQUIRE(v.lines.size() == 1);
    }
  }
  GIVEN("a snapshot without a check (Gerber, a script, an older plugin)") {
    const auto v = drc::judge(drc::Report{}, fed(), {});
    THEN("there is nothing at all") {
      REQUIRE(v.stops.empty());
      REQUIRE(v.lines.empty());
    }
  }
}

SCENARIO("The dialog shows at most six lines and counts the rest") {
  GIVEN("six and eight stops") {
    const std::vector<std::string> six(6, "x"), eight(8, "x");
    THEN("six are shown as they are, and of eight the last line counts two") {
      REQUIRE(drc::dialogLines(six).size() == 6);
      REQUIRE(drc::dialogLines(eight).size() == 7);
      REQUIRE(drc::dialogLines(eight).back() == "and 2 more");
    }
  }
}

SCENARIO("The result file is used only if it is the one of this snapshot") {
  const std::string body =
      R"({"schema":1,"key":"k1","state":"done","started":999999990,"off":[],
    "findings":[{"type":"clearance","nets":["ANT"],"places":[[0.0124,0.0301]],"gap_mm":0.5,"excluded":false},
                {"type":"silk_overlap","nets":[],"places":[],"gap_mm":null,"excluded":true}]})";
  GIVEN("the result of this snapshot") {
    const auto r = read(body, "k1");
    THEN("it is read whole") {
      REQUIRE(r.state == drc::State::Done);
      REQUIRE(r.findings.size() == 2);
      REQUIRE(r.findings[0].gapMm == 0.5);
      REQUIRE(r.findings[0].places[0].x == 0.0124);
      REQUIRE(r.findings[1].excluded);
      REQUIRE_FALSE(r.findings[1].gapMm.has_value());
    }
  }
  GIVEN("the result of another state of the board") {
    const auto r = read(body, "k2");
    THEN("it is not used, and the reason is given") {
      REQUIRE(r.state == drc::State::Failed);
      REQUIRE(r.problem.find("is missing") != std::string::npos);
    }
  }
  GIVEN("a snapshot that names no check") {
    THEN("the file is not looked at") {
      REQUIRE(read(body, "").state == drc::State::None);
    }
  }
  GIVEN("a file that is not a result") {
    THEN("it counts as missing and does not throw") {
      REQUIRE(read("{\"schema\":1,\"key\":\"k1\",\"findings\":[{}]}", "k1").state == drc::State::Failed);
      REQUIRE(read("not json", "k1").state == drc::State::Failed);
      REQUIRE(read("[]", "k1").state == drc::State::Failed);
    }
  }
}

SCENARIO("A key that is no name of a result is not looked for on the disk") {
  GIVEN("a snapshot whose key would lead out of the folder") {
    const fs::path dir = fs::path(FDTD_TEST_TMP) / "drc_gate_keys" / "drc";
    fs::create_directories(dir);
    std::ofstream(dir.parent_path() / "k1.json")
        << R"({"schema":1,"key":"../k1","state":"done","started":1,"off":[],"findings":[]})";
    THEN("there is no result") {
      REQUIRE(drc::readReport(dir, "../k1", kNow, [](long) { return true; }).state == drc::State::Failed);
    }
  }
}

SCENARIO("A check that is under way is waited for, and one that never ends is not") {
  const auto running = [](double age) {
    return read(R"({"schema":1,"key":"k1","state":"running","started":)" + std::to_string(kNow - age) + "}",
                "k1");
  };
  GIVEN("one that began ten seconds ago and whose worker has not shown up yet") {
    THEN("it is under way") {
      REQUIRE(running(10).state == drc::State::Running);
    }
  }
  const auto withWorker = [](double age, bool alive) {
    return read(R"({"schema":1,"key":"k1","state":"running","pid":77,"started":)" +
                    std::to_string(kNow - age) + "}",
                "k1", alive);
  };
  GIVEN("one whose worker is alive after a minute") {
    THEN("it is under way") {
      REQUIRE(withWorker(60, true).state == drc::State::Running);
    }
  }
  GIVEN("one whose worker has died") {
    const auto r = withWorker(2, false);
    THEN("it is given up at once, and the reason is given") {
      REQUIRE(r.state == drc::State::Failed);
      REQUIRE(r.problem.find("ended without a result") != std::string::npos);
    }
  }
  GIVEN("one that will begin tomorrow (the clock was set back)") {
    THEN("it is given up: how long it has run is not known") {
      REQUIRE(withWorker(-86400, true).state == drc::State::Failed);
      REQUIRE(running(-86400).state == drc::State::Failed);
      REQUIRE(withWorker(-2, true).state ==
              drc::State::Running); // a clock a moment off is not a clock set back
    }
  }
  GIVEN("one whose worker has not shown up after half a minute") {
    const auto r = running(31);
    THEN("it is given up, and the reason is given") {
      REQUIRE(r.state == drc::State::Failed);
      REQUIRE(r.problem.find("did not start") != std::string::npos);
    }
  }
  GIVEN("one that began ten minutes ago") {
    const auto r = withWorker(601, true);
    THEN("it is given up, and the reason is given") {
      REQUIRE(r.state == drc::State::Failed);
      REQUIRE(r.problem.find("did not finish") != std::string::npos);
    }
  }
}

SCENARIO("Every kind of finding that gets a line or a stop has a name in plain words") {
  GIVEN("a switched-off check of each kind that matters") {
    const std::vector<std::pair<std::string, std::string>> names{
        {"shorting_items", "short between nets"},
        {"tracks_crossing", "crossing tracks"},
        {"zones_intersect", "intersecting zones"},
        {"isolated_copper", "isolated copper"},
        {"via_dangling", "dangling via"},
        {"track_dangling", "dangling track"},
        {"starved_thermal", "starved thermal relief"},
        {"connection_width", "narrow connection"},
        {"clearance", "clearance"},
        {"unconnected_items", "missing connection"},
        {"invalid_outline", "board outline"},
        {"net_conflict", "difference from the schematic"}};
    auto r = done({});
    for (const auto& n : names)
      r.off.push_back(n.first);
    const auto lines = drc::judge(r, fed(), {}).lines;
    THEN("each is named in words, and KiCad's own identifiers are nowhere") {
      for (const auto& [id, words] : names)
        REQUIRE(with(lines, "not checked: " + words + " is switched off") == 1);
      REQUIRE(with(lines, "_") == 0);
    }
  }
}

SCENARIO("The run's notes say what the user decided about the check") {
  auto stopped = done({finding("unconnected_items", "ANT"), finding("silk_overlap", "")});
  const auto v = drc::judge(stopped, fed(), {});
  GIVEN("stops that the user overrode") {
    const auto n = drc::notes(stopped, v, true, false);
    THEN("the override comes first, then the lines") {
      REQUIRE(n.front().rfind("DRC was overridden by the user: Net ANT", 0) == 0);
      REQUIRE(with(n, "1 other item") == 1);
    }
  }
  GIVEN("stops that were not overridden (a preview, no run yet)") {
    THEN("no override is claimed") {
      REQUIRE(with(drc::notes(stopped, v, false, false), "overridden") == 0);
    }
  }
  GIVEN("nothing to override") {
    const auto clean = done({});
    THEN("no override is claimed") {
      REQUIRE(with(drc::notes(clean, drc::judge(clean, fed(), {}), true, false), "overridden") == 0);
    }
  }
  GIVEN("a check that the user did not wait for, with an unfilled zone known already") {
    drc::Report r;
    r.state = drc::State::Running;
    auto s = fed();
    s.unfilledZones = {{"GND", {"F.Cu"}}};
    const auto n = drc::notes(r, drc::judge(r, s, {}), false, true);
    THEN("both are in the notes, and no override is claimed") {
      REQUIRE(n.front() == "DRC was not waited for");
      REQUIRE(with(n, "Zone 'GND' on F.Cu has no copper fill") == 1);
      REQUIRE(with(n, "overridden") == 0);
    }
  }
  GIVEN("a check that ended after all") {
    THEN("it is not said to have been skipped") {
      REQUIRE(with(drc::notes(stopped, v, true, true), "not waited for") == 0);
    }
  }
}

SCENARIO("An override is written down with what was overridden") {
  GIVEN("two stops") {
    THEN("the line names both") {
      REQUIRE(drc::overrideLine({"Net ANT: a", "The board outline is not a closed shape"}) ==
              "DRC was overridden by the user: Net ANT: a; The board outline is not a closed shape");
    }
  }
}

SCENARIO("A DRC result whose schema or worker pid is a huge or fractional number is refused, never cast",
         "[fuzz]") {
  // the review of the fuzzing change (docs/fuzzing.md): "schema": 1e300 was converted to an int by a cast,
  // undefined behaviour (UBSan float-cast-overflow); so was a running check's "pid"
  GIVEN("a result whose schema is 1e300, and one whose schema is 1.0") {
    THEN("both are refused as not this tool's result") {
      REQUIRE(read(R"({"schema":1e300,"key":"k1","state":"done","started":1,"off":[],"findings":[]})", "k1")
                  .state == drc::State::Failed);
      REQUIRE(read(R"({"schema":1.0,"key":"k1","state":"done","started":1,"off":[],"findings":[]})", "k1")
                  .state == drc::State::Failed);
    }
  }
  GIVEN("a running check whose pid is 1e300") {
    const auto r = read(R"({"schema":1,"key":"k1","state":"running","pid":1e300,"started":)" +
                            std::to_string(kNow - 10) + "}",
                        "k1");
    THEN("it is refused, not waited for") {
      REQUIRE(r.state == drc::State::Failed);
    }
  }
}
