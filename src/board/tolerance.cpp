#include "board/tolerance.hpp"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <cstdio>
#include <limits>
#include <numbers>
#include <utility>

#include "board/parts.hpp"

namespace board {

namespace {

// `text` with every "±" and "+/-" written as "+-" and every space removed.
std::string normalized(const std::string& text) {
  std::string out;
  for (std::size_t i = 0; i < text.size(); ++i) {
    if (text.compare(i, 2, "±") == 0) {
      out += "+-";
      ++i;
    } else if (text.compare(i, 3, "+/-") == 0) {
      out += "+-";
      i += 2;
    } else if (text[i] != ' ') {
      out += text[i];
    }
  }
  return out;
}

// Lower case copy, for field names.
std::string lower(std::string s) {
  for (char& ch : s)
    ch = static_cast<char>(std::tolower(static_cast<unsigned char>(ch)));
  return s;
}

// "%.3g" of v.
std::string g3(double v) {
  char buf[32];
  std::snprintf(buf, sizeof buf, "%.3g", v);
  return buf;
}

// A value with its unit for the notes: "1 pF", "3.3 nH", "50 ohm".
std::string withUnit(char kind, double v) {
  if (kind == 'C')
    return v < 1e-9 ? g3(v * 1e12) + " pF" : v < 1e-6 ? g3(v * 1e9) + " nF" : g3(v * 1e6) + " uF";
  if (kind == 'L')
    return v < 1e-6 ? g3(v * 1e9) + " nH" : g3(v * 1e6) + " uH";
  return g3(v) + " ohm";
}

// The --part token that sets a part of `kind` to v: "c0.5p", "l3.3n", "r47.5".
std::string partToken(char kind, double v) {
  if (kind == 'C')
    return v < 1e-9 ? "c" + g3(v * 1e12) + "p" : v < 1e-6 ? "c" + g3(v * 1e9) + "n" : "c" + g3(v * 1e6) + "u";
  if (kind == 'L')
    return "l" + g3(v * 1e9) + "n";
  return "r" + g3(v);
}

// The part's impedance at angular frequency w that the note states: R for a resistor, the reactance (ohm,
// signed) for L and C.
double ohms(char kind, double v, double w) {
  if (kind == 'L')
    return w * v;
  if (kind == 'C')
    return v > 0 ? -1.0 / (w * v) : -std::numeric_limits<double>::infinity();
  return v;
}

// The note for a 0 ohm part read from its value, with its sort key (infinite when it is near the port's
// impedance: it then comes first, since its relative tolerance has no bound). The model joins the pads with
// a flat short; the real part's body adds a series inductance, whose size the data file gives per package
// (read from the pad spacing: the snapshot has no footprint name) as an assumed upper end; the lower end is
// 0, because the model's short already carries the pad-to-pad copper. The note states the reactance at `hz`
// and |S11| of that reactance in series with a matched port, |jX / (2 Z0 + jX)|: a closed form, because
// app::PartSensitivity cannot take this part (it reads the voltage across a part's lumped edges, and a short
// is PEC edges with no voltage). Near a resonance S11 moves several times more than that (one measured case,
// a calibration coupon: about 3x, docs/lessons.md 42), so the note says so and gives the remedies. It warns
// by the same rule as any part (a tolerance at or above `warnRelative`, here unbounded, and an impedance
// within `ratio` of the port's) with the upper reactance as its impedance: the part is then large enough to
// move the match, and the coupon's 0402 at 2.4 GHz is warned about; a part far below the port's impedance
// (the same 0402 at 100 MHz) is listed with its range and not warned about. The ranges are for chip parts: a
// through-hole link (a wire, whose L grows with its length and height) gets no range, so a chip number does
// not understate it.
std::pair<double, std::string> zeroOhmNote(const Component& c, double hz, const ToleranceRules& rules,
                                           double warnRelative, double portOhm, double ratio) {
  const std::string remedies =
      "; in a measured or calibrated path, make the board and the model agree: copper (a trace or a net tie "
      "in its place), BOM (a part with a characterized series L: a measured model), or bench (measure it); "
      "once L is known, run with --part " +
      c.ref + "=l<nH>n";
  const std::string head = "CHECK part tolerance: " + c.ref +
                           " 0 ohm is modelled as a flat short, but a real part has a series inductance the "
                           "model leaves out";
  if (c.mounting == "through_hole")
    return {1e-6, head +
                      "; it is a through-hole part, and data/part_tolerances.json gives ranges for chip "
                      "parts only" +
                      remedies};
  const double pitchMm = 1e3 * std::hypot(c.pads[1].x - c.pads[0].x, c.pads[1].y - c.pads[0].y);
  const auto row = std::ranges::find_if(rules.zeroOhm, [&](const ZeroOhmRange& z) {
    return z.upToPitchMm <= 0 || pitchMm <= z.upToPitchMm * (1 + 1e-9);
  });
  if (row == rules.zeroOhm.end() || !(row->lMax > 0))
    return {1e-6, head + "; data/part_tolerances.json gives no range for it" + remedies};
  const double x = ohms('L', row->lMax, 2 * std::numbers::pi * hz);
  const bool near = portOhm > 0 && ratio > 0 && x >= portOhm / ratio && x <= portOhm * ratio;
  std::string line = std::string(near && warnRelative > 0 ? "WARNING: " : "") + head + ": 0 to " +
                     withUnit('L', row->lMax) + " for package " + row->package + " by its pad spacing (" +
                     g3(pitchMm) + " mm; assumed: " + rules.zeroOhmWhat +
                     ", data/part_tolerances.json), 0 to " + g3(x) + " ohm of reactance at " + g3(hz * 1e-9) +
                     " GHz";
  if (portOhm > 0) {
    line += "; in series with a matched " + g3(portOhm) + " ohm port that alone moves |S11| by up to " +
            g3(x / std::hypot(2 * portOhm, x)) + ", and near a resonance several times more";
    if (rules.resonanceFactor > 0)
      line += " (" + g3(rules.resonanceFactor) + "x in one measured case)";
    if (!near)
      line += "; at " + g3(x) + " ohm it is far from the port's " + g3(portOhm) + " ohm here";
  }
  line += remedies + " (the upper end: --part " + c.ref + "=" + partToken('L', row->lMax) + ")";
  return {near ? std::numeric_limits<double>::infinity() : 1e-6, std::move(line)};
}

} // namespace

std::optional<PartTolerance> parseTolerance(const std::string& text, char kind, bool inValue) {
  std::string t;
  if (inValue) {
    // the words after the value; a tolerance is a word with "%" or a sign, joined with a bare sign before it
    // or a bare "%" or unit after it ("± 0.1 pF", "5 %"); other words ("50V", "C0G", "0603") are skipped
    std::vector<std::string> words;
    {
      std::string w;
      for (char ch : text + " ") {
        if (ch == ' ') {
          if (!w.empty())
            words.push_back(normalized(w));
          w.clear();
        } else {
          w += ch;
        }
      }
    }
    for (std::size_t i = 1; i < words.size(); ++i) {
      std::string cand = words[i];
      std::size_t j = i;
      if (cand == "+-" && j + 1 < words.size())
        cand += words[++j];
      const bool signed_ = cand.starts_with("+-");
      if (j + 1 < words.size() &&
          (words[j + 1] == "%" ||
           (signed_ && !words[j + 1].empty() && std::isdigit(static_cast<unsigned char>(cand.back())) &&
            std::isalpha(static_cast<unsigned char>(words[j + 1][0])) && words[j + 1].size() <= 3)))
        cand += words[++j];
      if (cand.find('%') == std::string::npos && !signed_)
        continue;
      if (auto p = parseTolerance(cand, kind, false))
        return p;
    }
    return std::nullopt;
  }
  t = normalized(text);
  if (t.starts_with("+-"))
    t = t.substr(2);
  if (t.empty() || !(std::isdigit(static_cast<unsigned char>(t[0])) || t[0] == '.'))
    return std::nullopt;
  PartTolerance p;
  if (t.back() == '%') {
    try {
      std::size_t used = 0;
      const double v = std::stod(t.substr(0, t.size() - 1), &used);
      if (used != t.size() - 1 || !(v >= 0) || !std::isfinite(v))
        return std::nullopt;
      p.relative = v / 100.0;
      return p;
    } catch (...) {
      return std::nullopt;
    }
  }
  std::optional<double> amount;
  if (kind == 'C')
    amount = parseCapacitance(t);
  else if (kind == 'L')
    amount = parseInductance(t);
  if (!amount || !(*amount >= 0))
    return std::nullopt;
  p.absolute = *amount;
  return p;
}

PartTolerance toleranceOf(const Component& c, char kind, double nominal, const ToleranceRules& rules) {
  auto finish = [&](PartTolerance p) {
    if (p.absolute > 0 && nominal > 0)
      p.relative = p.absolute / nominal;
    return p;
  };
  for (const std::string& name : rules.fields)
    for (const auto& [field, text] : c.fields)
      if (lower(field) == lower(name))
        if (auto p = parseTolerance(text, kind, false)) {
          p->from = "field " + field;
          return finish(*p);
        }
  if (auto p = parseTolerance(c.value, kind, true)) {
    p->from = "value '" + c.value + "'";
    return finish(*p);
  }
  for (const ToleranceDefault& d : rules.defaults)
    if (d.kind == kind && (d.upTo <= 0 || nominal <= d.upTo * (1 + 1e-9))) {
      PartTolerance p;
      p.relative = d.relative;
      p.absolute = d.absolute;
      p.assumed = true;
      p.from = "default for " + d.what + ", data/part_tolerances.json"; // the source is in the file
      return finish(p);
    }
  PartTolerance none;
  none.assumed = true;
  none.from = "no default";
  return none;
}

std::vector<std::string> partToleranceNotes(const Snapshot& s, const Selection& sel, double hz,
                                            const ToleranceRules& rules, double warnRelative, double portOhm,
                                            double ratio, std::size_t shown,
                                            const std::set<std::string>* fitted) {
  std::vector<std::pair<double, std::string>> lines; // relative tolerance (-1: no number), line
  const double w = 2 * std::numbers::pi * hz;
  for (const Component& c : s.components) {
    if (!sel.includes(c.ref) || !isTwoTerminal(c) || (fitted && fitted->count(c.ref) == 0))
      continue;
    const auto found = sel.parts.find(c.ref);
    const PartModel pm = modelPart(c, found == sel.parts.end() ? PartTreatment{} : found->second);
    if (pm.kind != PartModel::Kind::Lumped)
      continue; // not modelled, or open: nothing of its value is in the model
    if (found != sel.parts.end() && found->second.state == PartTreatment::State::Values && !pm.shortIt) {
      lines.emplace_back(-1.0, "CHECK part tolerance: " + c.ref +
                                   " has values set by the user: no tolerance is applied to them");
      continue;
    }
    if (pm.shortIt && found != sel.parts.end() && found->second.state != PartTreatment::State::Auto) {
      // --part REF=short or r0: a control the user chose on purpose (fdtd-control-check), not a part to size
      lines.emplace_back(-1.0, "CHECK part tolerance: " + c.ref +
                                   " is a short set by the user: no series inductance is modelled for it");
      continue;
    }
    if (pm.shortIt) {
      lines.push_back(zeroOhmNote(c, hz, rules, warnRelative, portOhm, ratio));
      continue;
    }
    // read by value (modelPart's Auto path): exactly one of r, l, c is set
    const char kind = pm.r ? 'R' : pm.l ? 'L' : 'C';
    const double v = pm.r.value_or(pm.l.value_or(pm.c.value_or(0.0)));
    const PartTolerance t = toleranceOf(c, kind, v, rules);
    const double lo = std::max(0.0, v * (1 - t.relative)), hi = v * (1 + t.relative);
    const std::string tol =
        t.absolute > 0 ? "+-" + withUnit(kind, t.absolute) : "+-" + g3(t.relative * 100) + " %";
    const double mag = std::abs(ohms(kind, v, w));
    const bool near = portOhm > 0 && ratio > 0 && mag >= portOhm / ratio && mag <= portOhm * ratio;
    std::string line = (t.relative >= warnRelative && warnRelative > 0 && near ? "WARNING: " : "");
    line += "CHECK part tolerance: " + c.ref + " " + withUnit(kind, v) + " " + tol;
    if (t.absolute > 0)
      line += " (" + g3(t.relative * 100) + " %";
    else
      line += " (";
    line += std::string(t.absolute > 0 ? ", " : "") +
            (t.assumed ? "assumed: the board gives none; " + t.from : "from the " + t.from) + "): ";
    char buf[160];
    if (kind == 'R')
      std::snprintf(buf, sizeof buf, "%.4g ohm, %.4g to %.4g ohm across it", v, lo, hi);
    else if (lo > 0)
      std::snprintf(buf, sizeof buf, "its reactance at %.3g GHz is %.3g ohm, %.3g to %.3g ohm across it",
                    hz * 1e-9, ohms(kind, v, w), ohms(kind, lo, w), ohms(kind, hi, w));
    else // the tolerance reaches the value: the low corner is no part at all
      std::snprintf(buf, sizeof buf, "its reactance at %.3g GHz is %.3g ohm, from %s to %.3g ohm across it",
                    hz * 1e-9, ohms(kind, v, w), kind == 'C' ? "open" : "a short", ohms(kind, hi, w));
    line += buf;
    if (!near && portOhm > 0) {
      std::snprintf(buf, sizeof buf, "; at %.4g ohm it is far from the port's %.4g ohm here", mag, portOhm);
      line += buf;
    }
    if (t.relative > 0) {
      line += "; the run estimates what it does to S11 (check: part tolerance effect); exactly:";
      if (lo > 0)
        line += " --part " + c.ref + "=" + partToken(kind, lo) + " and";
      line += " --part " + c.ref + "=" + partToken(kind, hi);
    }
    lines.emplace_back(near ? t.relative : t.relative * 1e-6, std::move(line)); // near the port's first
  }
  std::ranges::stable_sort(lines, [](const auto& a, const auto& b) { return a.first > b.first; });
  // `shown` lines per kind, but a WARNING is never folded into the count: a 0 ohm part near the port sorts
  // first (its tolerance has no bound), so three such links would otherwise push a real warning, a 5 %
  // resistor next to the port say, into "N more" (docs/lessons.md 42). Warnings take slots like any line; the
  // rest fill what is left, in the sorted order.
  std::vector<std::string> out;
  std::size_t hidden = 0;
  for (const auto& [key, text] : lines) {
    if (text.starts_with("WARNING: ") || shown == 0 || out.size() < shown)
      out.push_back(text);
    else
      ++hidden;
  }
  if (hidden > 0)
    out.push_back("CHECK part tolerance: " + std::to_string(hidden) +
                  " more part(s) not shown (check_lines_per_kind; warnings are always shown)");
  return out;
}

} // namespace board
