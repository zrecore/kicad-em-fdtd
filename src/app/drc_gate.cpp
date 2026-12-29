#include "app/drc_gate.hpp"
#include "app/paths.hpp"

#include <algorithm>
#include <array>
#include <cerrno>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <fstream>
#include <limits>
#include <map>
#include <nlohmann/json.hpp>
#include <set>
#include <string_view>

#ifndef _WIN32
#include <csignal>
#include <sys/types.h>
#endif

#include "board/geometry.hpp"

namespace app::drc {
namespace {

using Json = nlohmann::json;

// A kind of finding and what the user reads instead of KiCad's identifier.
struct Kind {
  std::string_view type, words;
};
// Findings that change which copper is joined to which, on any net (docs/PLAN.md 2b).
constexpr std::array kCopper{Kind{"shorting_items", "short between nets"},
                             Kind{"tracks_crossing", "crossing tracks"},
                             Kind{"zones_intersect", "intersecting zones"},
                             Kind{"isolated_copper", "isolated copper"},
                             Kind{"via_dangling", "dangling via"},
                             Kind{"track_dangling", "dangling track"},
                             Kind{"starved_thermal", "starved thermal relief"},
                             Kind{"connection_width", "narrow connection"},
                             Kind{"clearance", "clearance"}};
// The other kinds that matter: they stop a run, or are a line on the port's nets.
constexpr std::array kOther{Kind{"unconnected_items", "missing connection"},
                            Kind{"invalid_outline", "board outline"},
                            Kind{"net_conflict", "difference from the schematic"}};

// Whether a list has this kind.
bool has(const auto& kinds, const std::string& type) {
  return std::ranges::any_of(kinds, [&](const Kind& k) { return k.type == type; });
}

// A zone's change by a refill in words: "'GND' on B.Cu by 9.7 of 2829 mm2".
std::string changeText(const ZoneChange& z) {
  std::array<char, 64> sizes{};
  std::snprintf(sizes.data(), sizes.size(), " by %.1f of %.0f mm2", z.mm2, z.ofMm2);
  return "'" + z.name + "' on " + z.layer + sizes.data();
}

// A clearance this small is a contact. Not 0: one board of 19 reads 0.001 for copper that touches.
constexpr double kTouchingMm = 0.001;
constexpr std::string_view kUnknownNet = "A net that could not be identified";
constexpr std::size_t kPlaces = 3, kDialogLines = 6;
// kicad-cli 10.0.7 lists no more findings of a kind than this, and says nothing about the rest (measured on
// generated boards: 250 and 600 dangling tracks give 199, 600 missing connections 499; Jetson's 357
// clearances are over 199). A list this long proves nothing about what is not in it.
constexpr std::size_t kListed = 199, kListedLong = 499;
// A port's end may lie a rounding away from the copper's edge; the same reach as the continuity checks'.
constexpr double kReach = 0.5e-3;

// What the user reads for a kind of finding.
std::string inWords(const std::string& type) {
  for (const Kind& k : kCopper)
    if (k.type == type)
      return std::string(k.words);
  for (const Kind& k : kOther)
    if (k.type == type)
      return std::string(k.words);
  return type;
}

// "1 item", "2 items".
std::string items(std::size_t n) {
  return std::to_string(n) + (n == 1 ? " item" : " items");
}

// "(12.4, 30.1)", mm.
std::string at(const board::Point& p) {
  char text[64];
  std::snprintf(text, sizeof text, "(%.1f, %.1f)", p.x * 1e3, p.y * 1e3);
  return text;
}

// The texts with ", " (or another separator) between them.
std::string joined(const std::vector<std::string>& texts, const char* separator = ", ") {
  std::string out;
  for (const auto& t : texts)
    out += (out.empty() ? "" : separator) + t;
  return out;
}

// The net of the copper nearest to a point of a layer, "" if there is none within kReach.
std::string netAt(const board::Snapshot& s, const std::string& layer, const board::Point& p) {
  double best = kReach;
  std::string net;
  for (const auto& c : s.copper) {
    if (c.layer != layer || c.outer.empty())
      continue;
    const double d = board::insideShapeOrOn(c, p.x, p.y) ? 0 : board::distanceToRing(c.outer, p.x, p.y);
    if (d < best || (d == 0 && net.empty()))
      best = d, net = c.net;
  }
  return net;
}

// The nets of every port's two terminals: the pads' if the exporter told them, else those of the copper under
// its ends. `known`: every terminal's net was found. The told ones come first because a port's end lies on a
// pad's bounding box, which may be off the pad's copper, or nearer to another net's.
struct PortNets {
  std::set<std::string> nets;
  bool known = true;
};
// See PortNets.
PortNets portNets(const board::Snapshot& s) {
  PortNets out;
  const auto add = [&](const std::string& told, const std::string& layer, const board::Point& p) {
    const std::string net = told.empty() ? netAt(s, layer, p) : told;
    if (net.empty())
      out.known = false;
    else
      out.nets.insert(net);
  };
  for (const auto& p : s.ports) {
    add(p.netA, p.layer, p.a);
    if (p.layerB.empty())
      add(p.netB, p.layer, p.b);
    else
      add(p.netB, p.layerB, p.a);
  }
  return out;
}

// The distance from a place to the nearest port.
double toPort(const board::Snapshot& s, const board::Point& p) {
  double best = std::numeric_limits<double>::max();
  for (const auto& port : s.ports)
    best = std::min(best, std::hypot(p.x - port.a.x, p.y - port.a.y));
  return best;
}

// Adds the stops: one line per net, one per zone, one for the outline.
void addStops(Verdict& v, const std::vector<const Finding*>& open, bool outline, const board::Snapshot& s,
              const PortNets& port) {
  struct Places {
    bool sure = false; // the net is a port's beyond doubt
    std::vector<board::Point> at;
  };
  std::map<std::string, Places> byNet;
  for (const Finding* f : open) {
    Places& mine = byNet[f->nets.empty() ? std::string(kUnknownNet) : "Net " + f->nets.front()];
    mine.sure =
        mine.sure || std::ranges::any_of(f->nets, [&](const auto& n) { return port.nets.count(n) > 0; });
    for (const auto& p : f->places) // an item that lacks two connections is one item
      if (std::ranges::none_of(mine.at,
                               [&](const auto& q) { return std::hypot(p.x - q.x, p.y - q.y) < 1e-9; }))
        mine.at.push_back(p);
  }
  for (const auto& [name, mine] : byNet) {
    const auto closest = std::ranges::min_element(mine.at, {}, [&](const auto& p) { return toPort(s, p); });
    v.stops.push_back(name + ": " + items(mine.at.size()) + (mine.at.size() == 1 ? " is" : " are") +
                      " not connected" + (closest == mine.at.end() ? "" : ", near " + at(*closest) + " mm") +
                      (mine.sure ? "" : " (it may be the port's)"));
  }
  for (const auto& z : s.unfilledZones)
    v.stops.push_back("Zone '" + z.name + "' on " + joined(z.layers) +
                      " has no copper fill: refill it in KiCad (Edit > Fill All Zones)");
  if (outline)
    v.stops.emplace_back("The board outline is not a closed shape");
}

} // namespace

bool processAlive(long pid) {
#ifdef _WIN32
  return pid > 0;
#else
  return pid > 0 && (kill(static_cast<pid_t>(pid), 0) == 0 || errno == EPERM);
#endif
}

Report readReport(const std::filesystem::path& folder, const std::string& key, double now,
                  const std::function<bool(long)>& alive) {
  Report r;
  if (key.empty())
    return r;
  r.state = State::Failed;
  r.problem = "its result for this state of the board is missing (export the board again from KiCad)";
  // the key comes from a file: it must not lead out of the folder
  if (!std::ranges::all_of(
          key, [](char c) { return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') || c == '-'; }))
    return r;
  try {
    const Json j = Json::parse(readTextFile(folder / (key + ".json"))); // size-capped (app::readTextFile)
    // whole numbers before they are converted: "schema": 1e300 cast to int was undefined behaviour (the
    // review of the fuzzing change, 2026-12-29); a result that breaks this is not ours
    if (!j.at("schema").is_number_integer() || j.at("schema").get<std::int64_t>() != 1 ||
        j.at("key").get<std::string>() != key || (j.contains("pid") && !j.at("pid").is_number_integer()))
      return r;
    Report read;
    const std::string state = j.at("state").get<std::string>();
    if (state == "running") {
      const double age = now - j.at("started").get<double>();
      const long worker = j.value("pid", 0L);
      if (age > kGiveUpSeconds || age < -5) // a clock a moment off is not a clock that was set back
        read.problem = "it did not finish";
      else if (worker == 0 && age > kStartSeconds)
        read.problem = "it did not start";
      else if (worker != 0 && !alive(worker))
        read.problem = "it ended without a result";
      read.state = read.problem.empty() ? State::Running : State::Failed;
    } else if (state == "failed") {
      read.state = State::Failed;
      read.problem = j.at("problem").get<std::string>();
    } else {
      read.state = State::Done;
      read.off = j.at("off").get<std::vector<std::string>>();
      read.offKnown = j.value("off_known", true);
      read.schematic = j.value("schematic", true);
      for (const auto& z : j.value("unjudged", Json::array())) // none in a result of before 2026-12-11
        read.unjudged.push_back(
            {z.at("name").get<std::string>(), z.at("layers").get<std::vector<std::string>>()});
      for (const auto& z : j.value("refilled", Json::array()))
        read.refilled.push_back(
            {z.at("name").get<std::string>(), z.at("layers").get<std::vector<std::string>>()});
      read.openBoard = j.value("source", std::string("saved")) == "open";
      read.openProblem = j.value("open_problem", std::string());
      read.staleProblem = j.value("stale_problem", std::string());
      for (const auto& z : j.value("stale", Json::array()))
        read.stale.push_back({z.at("name").get<std::string>(), z.at("layers").at(0).get<std::string>(),
                              z.at("mm2").get<double>(), z.at("of_mm2").get<double>()});
      for (const auto& f : j.at("findings")) {
        Finding one;
        one.type = f.at("type").get<std::string>();
        one.nets = f.at("nets").get<std::vector<std::string>>();
        for (const auto& p : f.at("places"))
          one.places.push_back({p.at(0).get<double>(), p.at(1).get<double>()});
        if (!f.at("gap_mm").is_null())
          one.gapMm = f.at("gap_mm").get<double>();
        one.excluded = f.at("excluded").get<bool>();
        read.findings.push_back(std::move(one));
      }
    }
    return read;
  } catch (const std::exception&) { // no file, half a file or another program's: the run goes on and says so
    return r;
  }
}

Verdict judge(const Report& r, const board::Snapshot& s, const board::Selection& sel) {
  Verdict v;
  if (r.state == State::None)
    return v;
  const PortNets port = portNets(s);
  const auto onPort = [&](const Finding& f) {
    return std::ranges::any_of(f.nets, [&](const auto& n) { return port.nets.count(n) > 0; });
  };
  const auto inModel = [&](const Finding& f) {
    return f.nets.empty() || std::ranges::any_of(f.nets, [&](const auto& n) { return sel.netIncluded(n); });
  };
  std::vector<const Finding*> open;
  std::map<std::string, std::vector<const Finding*>> inside, outside;
  std::size_t excluded = 0, other = 0;
  bool outline = false;
  std::map<std::string, std::size_t> listed;
  for (const auto& f : r.findings) {
    ++listed[f.type];
    const bool missing = f.type == "unconnected_items" && (f.nets.empty() || !port.known || onPort(f));
    const bool copper =
        has(kCopper, f.type) && (f.type != "clearance" || (f.gapMm && *f.gapMm <= kTouchingMm));
    if (missing || f.type == "invalid_outline") {
      if (f.excluded)
        ++excluded;
      else if (missing)
        open.push_back(&f);
      else
        outline = true;
    } else if (!f.excluded && (copper || (f.type == "net_conflict" && onPort(f)))) {
      (inModel(f) ? inside : outside)[f.type].push_back(&f);
    } else {
      ++other;
    }
  }
  addStops(v, open, outline, s, port);
  for (const auto& z : r.unjudged) // a zone the open board already lists as unfilled has its stop
    if (std::ranges::none_of(s.unfilledZones,
                             [&](const auto& u) { return u.name == z.name && u.layers == z.layers; }))
      v.stops.push_back("Zone '" + z.name + "' on " + joined(z.layers) +
                        " holds no copper in the open board: DRC filled it on its copy, so the connections "
                        "through it were not checked (fill the zones in KiCad)");
  if (listed["unconnected_items"] >= kListedLong)
    v.stops.push_back("KiCad lists only the first " + std::to_string(kListedLong) +
                      " missing connections: one on the port's nets may not be listed");
  for (const auto& [type, n] : listed)
    if (const std::size_t most = type == "clearance" ? kListedLong : kListed;
        (has(kCopper, type) || type == "net_conflict") && n >= most)
      v.lines.push_back("KiCad lists at most " + std::to_string(most) +
                        " findings of one kind, and reached that for: " + inWords(type) +
                        " (there may be more)");
  for (const auto& [type, found] : inside) {
    std::vector<std::string> places;
    for (const Finding* f : found)
      if (!f->places.empty() && places.size() < kPlaces)
        places.push_back(at(f->places.front()));
    const std::string more =
        found.size() > kPlaces ? " (and " + std::to_string(found.size() - kPlaces) + " more)" : "";
    v.lines.push_back("KiCad reports " + items(found.size()) + " on nets in the model: " + inWords(type) +
                      (places.empty() ? "" : ", near " + joined(places) + " mm") + more);
  }
  for (const auto& [type, found] : outside)
    v.lines.push_back("KiCad reports " + items(found.size()) +
                      " on nets left out of the model: " + inWords(type));
  if (excluded > 0)
    v.lines.push_back(items(excluded) + " that would stop a run " + (excluded == 1 ? "is" : "are") +
                      " excluded in KiCad");
  if (other > 0)
    v.lines.push_back("KiCad reports " + std::to_string(other) +
                      (other == 1 ? " other item" : " other items"));
  for (const auto& name : r.off)
    if (has(kCopper, name) || has(kOther, name))
      v.lines.push_back("not checked: " + inWords(name) + " is switched off in this project");
  if (!r.schematic)
    v.lines.push_back("not checked: " + inWords("net_conflict") + " (this board has no schematic)");
  if (!r.offKnown)
    v.lines.emplace_back(
        "not checked: whether a check is switched off in this project (this KiCad does not say)");
  if (!r.refilled.empty()) {
    // a line, not a stop: the run uses the open board's copper, and what the fill left unconnected stops
    // above
    std::vector<std::string> zones;
    for (const auto& z : r.refilled)
      if (zones.size() < kPlaces)
        zones.push_back("'" + z.name + "' on " + joined(z.layers));
    const bool one = r.refilled.size() == 1;
    const std::string more =
        r.refilled.size() > kPlaces ? " (and " + std::to_string(r.refilled.size() - kPlaces) + " more)" : "";
    v.lines.push_back(std::string("The saved board's ") + (one ? "zone " : "zones ") + joined(zones) + more +
                      (one ? " holds" : " hold") + " no copper: DRC filled " + (one ? "it" : "them") +
                      " on a copy before checking (fill the zones in KiCad and save the board)");
  }
  std::vector<std::string> stale; // a zone the open board lists as unfilled has its stop already
  std::size_t staleMore = 0;
  for (const auto& z : r.stale)
    if (std::ranges::none_of(s.unfilledZones, [&](const auto& u) {
          return u.name == z.name && std::ranges::find(u.layers, z.layer) != u.layers.end();
        })) {
      if (stale.size() < kPlaces)
        stale.push_back(changeText(z));
      else
        ++staleMore;
    }
  if (!stale.empty())
    // a line, not a stop: a refill moves some copper on nearly every board (PLAN 2b, 19 demo boards), and a
    // stale fill that cuts or shorts something is a finding of the check itself
    v.lines.push_back("A refill would change the copper of " + joined(stale) +
                      (staleMore > 0 ? " (and " + std::to_string(staleMore) + " more)" : "") +
                      "; the run uses the copper the open board has (refill the zones in KiCad if the board "
                      "changed after the last fill)");
  if (r.state == State::Done && r.openBoard && !r.staleProblem.empty())
    v.lines.push_back("not checked: whether the zones' fill is current (" + r.staleProblem + ")");
  if (r.state == State::Failed)
    v.lines.push_back("DRC was not run: " + r.problem);
  if (r.state == State::Done && !r.openBoard)
    v.lines.push_back(
        "DRC ran on the saved file; unsaved edits are not checked" +
        (r.openProblem.empty() ? "" : " (the open board could not be read: " + r.openProblem + ")"));
  return v;
}

std::vector<std::string> dialogLines(const std::vector<std::string>& stops) {
  if (stops.size() <= kDialogLines)
    return stops;
  std::vector<std::string> out(stops.begin(), stops.begin() + kDialogLines);
  out.push_back("and " + std::to_string(stops.size() - kDialogLines) + " more");
  return out;
}

std::string overrideToken(const board::Snapshot& s, const Verdict& v) {
  const PortNets port = portNets(s);
  return s.drcKey + "\n" + joined({port.nets.begin(), port.nets.end()}) + "\n" + joined(v.stops, "\n");
}

std::string overrideLine(const std::vector<std::string>& stops) {
  return "DRC was overridden by the user: " + joined(stops, "; ");
}

std::vector<std::string> notes(const Report& r, const Verdict& v, bool overridden, bool skipped) {
  std::vector<std::string> out;
  if (skipped && r.state == State::Running) {
    out.emplace_back("DRC was not waited for");
    out.insert(out.end(), v.stops.begin(), v.stops.end());
  } else if (overridden && !v.stops.empty()) {
    out.push_back(overrideLine(v.stops));
  }
  out.insert(out.end(), v.lines.begin(), v.lines.end());
  return out;
}

} // namespace app::drc
