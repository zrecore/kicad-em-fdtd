#include "app/part_sensitivity.hpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdio>
#include <numbers>
#include <stdexcept>

#include "board/parts.hpp"
#include "fdtd/grid.hpp"
#include "fdtd/solver.hpp"

namespace app {

std::complex<double> reciprocityDeltaZ(std::span<const std::complex<double>> v,
                                       std::span<const std::complex<double>> dY, std::complex<double> iIn) {
  if (v.size() != dY.size())
    throw std::invalid_argument("reciprocityDeltaZ: one admittance change per edge voltage");
  std::complex<double> dz = 0;
  for (std::size_t k = 0; k < v.size(); ++k) {
    const std::complex<double> t = v[k] / iIn;
    dz -= t * t * dY[k];
  }
  return dz;
}

std::complex<double> unitDeltaY(const fdtd::LumpedPort& e, char kind, double w) {
  const std::complex<double> j(0, 1);
  if (kind == 'R' && std::isfinite(e.resistance) && e.resistance > 0)
    return -1.0 / e.resistance;
  if (kind == 'L' && e.inductance > 0)
    return -1.0 / (j * w * e.inductance);
  if (kind == 'C' && e.capacitance > 0)
    return j * w * e.capacitance;
  return 0;
}

char partKind(const board::PortPlan& part) {
  if (!part.lumped || part.edges.empty())
    return 0;
  const fdtd::LumpedPort& e = part.edges.front().edge;
  const bool r = std::isfinite(e.resistance) && e.resistance > 0, l = e.inductance > 0, c = e.capacitance > 0;
  if (r + l + c != 1) // values the user set (R || L || C), or nothing
    return 0;
  return r ? 'R' : l ? 'L' : 'C';
}

PartSensitivity::PartSensitivity(const board::Model& model, std::vector<double> frequencies,
                                 std::function<double(double)> pulse)
    : model_(model), f_(std::move(frequencies)), pulse_(std::move(pulse)) {
  if (model.ports.empty() || model.ports.front().lumped)
    return;
  auto add = [&](const board::PortEdge& pe) {
    const fdtd::LumpedPort& e = pe.edge;
    const std::array<std::size_t, 3> idx{e.i, e.j, e.k};
    channels_.push_back(
        {fdtd::Kind::E, e.component, static_cast<std::uint32_t>(model.grid.nodeIndex(e.i, e.j, e.k))});
    dl_.push_back(model.grid.cellSize(e.component, idx[e.component]));
  };
  for (std::size_t p = 1; p < model.ports.size(); ++p)
    if (const char kind = partKind(model.ports[p])) {
      if (parts_.empty()) // the driven port's edges first, once there is a part to read
        for (const board::PortEdge& pe : model.ports.front().edges)
          add(pe);
      parts_.push_back({p, channels_.size(), kind});
      for (const board::PortEdge& pe : model.ports[p].edges)
        add(pe);
    }
}

void PartSensitivity::attach(sim::RunOptions& opt) {
  if (empty())
    return;
  const double dt = opt.courant * fdtd::maxStableDt(model_.grid);
  vs_.assign(f_.size(), 0.0);
  auto before = opt.onSample;
  opt.onSample = [this, before, dt](sim::Engine& eng, double t, double weight) {
    if (before)
      before(eng, t, weight);
    if (!created_) {
      list_ = eng.addPhasorList(channels_, f_);
      created_ = true;
    }
    eng.accumulate(list_, weight);
    // the source as the run's own S11 takes it: the value applied in the step that ended at t, at t - dt / 2
    const double ts = t - 0.5 * dt, v = pulse_(ts);
    for (std::size_t k = 0; k < f_.size(); ++k)
      vs_[k] +=
          weight * v * std::polar(1.0, -2 * std::numbers::pi * f_[k] * ts); // polar needs a magnitude >= 0
  };
  auto beforeFinish = opt.onFinish;
  opt.onFinish = [this, beforeFinish](sim::Engine& eng) {
    if (beforeFinish)
      beforeFinish(eng);
    if (!created_)
      return;
    x_.resize(f_.size() * channels_.size());
    for (std::size_t k = 0; k < f_.size(); ++k)
      for (std::size_t c = 0; c < channels_.size(); ++c)
        x_[k * channels_.size() + c] = eng.phasor(list_, k, c);
  };
}

// A channel's edge voltage phasor (V) at frequency index k: the list's E phasor times the edge length. Its
// sign follows the edge's axis; the port code applies each edge's sign, and the estimate squares it.
std::complex<double> PartSensitivity::edgeVoltage(std::size_t channel, std::size_t k) const {
  return x_.at(k * channels_.size() + channel) * dl_[channel];
}

// The driven port's current phasor at frequency index k: sum over its strips of (Vs - V_strip) / R_strip,
// with V_strip the signed sum of its edges' voltages (sim::stripVoltagesAt).
std::complex<double> PartSensitivity::portCurrent(std::size_t k) const {
  const board::PortPlan& port = model_.ports.front();
  std::vector<std::complex<double>> strip(port.parallel, 0.0);
  for (std::size_t i = 0; i < port.edges.size(); ++i)
    strip[port.edges[i].strip] += port.edges[i].sign * edgeVoltage(i, k);
  const double rStrip = port.impedance * static_cast<double>(port.parallel);
  std::complex<double> current = 0;
  for (const auto& v : strip)
    current += (vs_[k] - v) / rStrip;
  return current;
}

// The driven port's input impedance (ohm) from the list: the mean strip voltage over the port current, as
// sim::runOnePort reads it (throws std::logic_error before the run finished).
std::complex<double> PartSensitivity::zIn(std::size_t k) const {
  if (x_.empty())
    throw std::logic_error("PartSensitivity::zIn before the run finished");
  const board::PortPlan& port = model_.ports.front();
  std::complex<double> mean = 0;
  for (std::size_t i = 0; i < port.edges.size(); ++i)
    mean += port.edges[i].sign * edgeVoltage(i, k);
  mean /= static_cast<double>(port.parallel);
  return mean / portCurrent(k);
}

// Each fitted part's dS11 per unit relative change at every sweep frequency: the reciprocity dZ over its
// edges, then dS11 = 2 z0 dZ / (Z + z0)^2. Empty before the run finished.
std::vector<PartEffect> PartSensitivity::effects() const {
  std::vector<PartEffect> out;
  if (x_.empty())
    return out;
  const double z0 = model_.ports.front().impedance;
  for (const Part& part : parts_) {
    const board::PortPlan& plan = model_.ports[part.plan];
    PartEffect e{plan.name, part.kind, {}};
    // the part-strips check: dead strips make the model hold R and L times all / live, C times live / all
    if (const auto ps = model_.partStrips.find(plan.name);
        ps != model_.partStrips.end() && ps->second.first > 0 && ps->second.first < ps->second.second) {
      const double f = static_cast<double>(ps->second.second) / static_cast<double>(ps->second.first);
      e.held = part.kind == 'C' ? 1.0 / f : f;
    }
    for (std::size_t k = 0; k < f_.size(); ++k) {
      const double w = 2 * std::numbers::pi * f_[k];
      std::vector<std::complex<double>> v, dy;
      for (std::size_t i = 0; i < plan.edges.size(); ++i) {
        v.push_back(edgeVoltage(part.first + i, k));
        dy.push_back(unitDeltaY(plan.edges[i].edge, part.kind, w));
      }
      const std::complex<double> z = zIn(k), dz = reciprocityDeltaZ(v, dy, portCurrent(k));
      e.dS11.push_back(2 * z0 * dz / ((z + z0) * (z + z0))); // d/dZ of (Z - z0) / (Z + z0)
    }
    out.push_back(std::move(e));
  }
  return out;
}

namespace {

// 20 log10 |x|, floored at -200 dB.
double db(double mag) {
  return 20 * std::log10(std::max(mag, 1e-10));
}

// "%.3g" of v.
std::string g3(double v) {
  char buf[32];
  std::snprintf(buf, sizeof buf, "%.3g", v);
  return buf;
}

} // namespace

std::string partEffectNotDone() {
  return "check: part tolerance effect not computed: the run writes checkpoints, and the estimate's phasor "
         "list "
         "is not part of a checkpoint; run without --checkpoint-dir for it, or run the corners the CHECK "
         "part "
         "tolerance notes name";
}

std::vector<std::string> partEffectLines(const std::vector<PartEffect>& effects, const board::Snapshot& s,
                                         const board::Selection& sel, const board::ToleranceRules& rules,
                                         const fdtd::SParam1& s11, double bandMinHz, double bandMaxHz,
                                         std::size_t shown) {
  const auto& f = s11.frequenciesHz;
  std::vector<std::size_t> band;
  for (std::size_t k = 0; k < f.size(); ++k)
    if (f[k] >= bandMinHz * (1 - 1e-9) && f[k] <= bandMaxHz * (1 + 1e-9))
      band.push_back(k);
  if (band.empty()) // a sweep that misses the band: judge the whole sweep
    for (std::size_t k = 0; k < f.size(); ++k)
      band.push_back(k);
  auto worst = [&](const std::vector<std::complex<double>>& x) {
    double w = 0;
    for (std::size_t k : band)
      w = std::max(w, std::abs(x[k]));
    return w;
  };
  auto bestAt = [&](const std::vector<std::complex<double>>& x) {
    std::size_t b = 0;
    for (std::size_t k = 1; k < x.size(); ++k)
      if (std::abs(x[k]) < std::abs(x[b]))
        b = k;
    return f[b];
  };
  const bool inBand0 = bestAt(s11.s11) >= bandMinHz && bestAt(s11.s11) <= bandMaxHz;
  const double worst0 = db(worst(s11.s11)), best0 = bestAt(s11.s11);
  std::vector<std::pair<double, std::string>> lines;
  std::vector<double> bound(f.size(), 0.0);
  for (std::size_t k = 0; k < f.size(); ++k)
    bound[k] = std::abs(s11.s11[k]);
  for (const PartEffect& e : effects) {
    const auto c =
        std::ranges::find_if(s.components, [&](const board::Component& x) { return x.ref == e.ref; });
    if (c == s.components.end())
      continue;
    const auto found = sel.parts.find(e.ref);
    const board::PartModel pm =
        board::modelPart(*c, found == sel.parts.end() ? board::PartTreatment{} : found->second);
    if (found != sel.parts.end() && found->second.state == board::PartTreatment::State::Values)
      continue; // the user's values: no tolerance (stage 1 says so)
    const double nominal = e.kind == 'R'   ? pm.r.value_or(0)
                           : e.kind == 'L' ? pm.l.value_or(0)
                                           : pm.c.value_or(0);
    const board::PartTolerance t = board::toleranceOf(*c, e.kind, nominal, rules);
    const double d = std::min(t.relative, 1.0); // a tolerance past the value is the open (or short) corner
    if (!(d > 0))
      continue;
    // an estimate that is not one finite value per sweep frequency is not printed as numbers (std::max drops
    // a NaN, and a NaN line read as -200 dB and a best match at the first frequency; 2026-12-05, the e2e box)
    if (e.dS11.size() != f.size() || std::ranges::any_of(e.dS11, [](const std::complex<double>& v) {
          return !std::isfinite(std::abs(v));
        })) {
      lines.emplace_back(0.0,
                         "check: part tolerance effect: " + e.ref +
                             " not computed: the estimate from this run is not finite (run the corners the "
                             "CHECK part tolerance note names)");
      continue;
    }
    std::vector<std::complex<double>> lo(f.size()), hi(f.size());
    double size = 0;
    for (std::size_t k = 0; k < f.size(); ++k) {
      lo[k] = s11.s11[k] - d * e.dS11[k];
      hi[k] = s11.s11[k] + d * e.dS11[k];
      bound[k] += std::abs(d * e.dS11[k]);
    }
    for (std::size_t k : band)
      size = std::max(size, std::abs(d * e.dS11[k]));
    const double wLo = db(worst(lo)), wHi = db(worst(hi)), bLo = bestAt(lo), bHi = bestAt(hi);
    const bool breaks = worst0 <= -10 && std::max(wLo, wHi) > -10;
    const bool leaves = inBand0 && (bLo < bandMinHz || bLo > bandMaxHz || bHi < bandMinHz || bHi > bandMaxHz);
    char buf[400];
    std::snprintf(
        buf, sizeof buf,
        "check: part tolerance effect: %s +-%s %% (%s): the band's worst match moves from %.1f dB to %.1f "
        "/ %.1f dB at its low / high corner, the best match from %.4g GHz to %.4g / %.4g GHz; |dS11| up "
        "to %s in the band (first order, from this run)",
        e.ref.c_str(), g3(d * 100).c_str(), t.assumed ? "assumed" : "from the board", worst0, wLo, wHi,
        best0 * 1e-9, bLo * 1e-9, bHi * 1e-9, g3(size).c_str());
    std::string line = std::string(breaks || leaves ? "WARNING: " : "") + buf;
    if (size > 0.2)
      line += "; at this size a first-order estimate is rough: run the corners";
    if (std::abs(e.held - 1.0) > 1e-9) // the model's error on the part comes before its tolerance
      line += "; the model holds " + e.ref + " at x" + g3(e.held) +
              " of its value (CHECK part strips), so this is the tolerance of a part the model does not hold";
    lines.emplace_back(size, std::move(line));
  }
  std::ranges::stable_sort(lines, [](const auto& a, const auto& b) { return a.first > b.first; });
  std::vector<std::string> out;
  for (std::size_t i = 0; i < lines.size(); ++i) {
    if (shown > 0 && i == shown) {
      out.push_back("check: part tolerance effect: " + std::to_string(lines.size() - shown) +
                    " more part(s) not shown (check_lines_per_kind)");
      break;
    }
    out.push_back(lines[i].second);
  }
  if (lines.size() > 1) {
    double w = 0;
    for (std::size_t k : band)
      w = std::max(w, bound[k]);
    char buf[200];
    std::snprintf(
        buf, sizeof buf,
        "check: part tolerance effect, all %zu parts at their worst at once (first-order bound): the "
        "band's worst match can reach %.1f dB (%.1f dB at nominal)",
        lines.size(), db(w), worst0);
    out.emplace_back(buf);
  }
  return out;
}

} // namespace app
