#include "fdtd/ntff.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <numbers>

#include "core/parallel.hpp"
#include "core/units.hpp"

namespace fdtd {
namespace {

constexpr std::uint32_t kNone = std::numeric_limits<std::uint32_t>::max();

// Width of the dual cell of node n inside [lo, hi]: half a cell at the ends of the range.
double dual(const Grid& g, Axis a, std::size_t n, std::size_t lo, std::size_t hi) {
  const double below = n > lo ? g.cellSize(a, n - 1) : 0.0, above = n < hi ? g.cellSize(a, n) : 0.0;
  return 0.5 * (below + above);
}

double centre(const Grid& g, Axis a, std::size_t cell) {
  return 0.5 * (g.edge(a, cell) + g.edge(a, cell + 1));
}

// One layer of the box's channels: the samples of one field component on one node plane of one face, as a
// box of node indices [lo, hi) one node thick along the face's normal. A face has six, in the order the loops
// of makeNtffPlan use them: H_t1 below and on the face, E_t2 on it, then H_t2 below and on it, E_t1 on it.
struct Layer {
  Kind kind;
  Axis axis;
  std::size_t face; // 2 * normal axis + (1 on the high side)
  std::array<std::size_t, 3> lo{}, hi{};
  std::vector<std::size_t> earlier; // layers of earlier faces with this component that overlap this one
};

// Whether node n lies in the layer.
bool inside(const Layer& l, const std::array<std::size_t, 3>& n) {
  return n[0] >= l.lo[0] && n[0] < l.hi[0] && n[1] >= l.lo[1] && n[1] < l.hi[1] && n[2] >= l.lo[2] &&
         n[2] < l.hi[2];
}

// Nodes in the box [lo, hi), 0 when it is empty on some axis.
std::size_t volume(const std::array<std::size_t, 3>& lo, const std::array<std::size_t, 3>& hi) {
  std::size_t v = 1;
  for (std::size_t a = 0; a < 3; ++a)
    v *= hi[a] > lo[a] ? hi[a] - lo[a] : 0;
  return v;
}

// The 36 layers of the box (needs lo[a] >= 1: the H layer below a low face is at lo[a] - 1), in the order
// makeNtffPlan meets them, each with the earlier layers it shares samples with: two faces share the samples
// along the box edge between them, and when hi[a] = lo[a] + 1 the opposite faces' H planes coincide.
std::vector<Layer> shellLayers(const std::array<std::size_t, 3>& lo, const std::array<std::size_t, 3>& hi) {
  std::vector<Layer> layers;
  layers.reserve(36);
  for (std::size_t ai = 0; ai < 3; ++ai) {
    const auto A = static_cast<Axis>(ai), T1 = static_cast<Axis>((ai + 1) % 3),
               T2 = static_cast<Axis>((ai + 2) % 3);
    for (int side : {-1, 1}) {
      const std::size_t p = side < 0 ? lo[ai] : hi[ai], face = 2 * ai + (side < 0 ? 0 : 1);
      // the first loop runs over t1 nodes lo..hi and t2 cells lo..hi-1, the second over t1 cells, t2 nodes
      auto add = [&](Kind kind, Axis axis, std::size_t plane, bool firstLoop) {
        Layer l{kind, axis, face, {}, {}, {}};
        l.lo[A] = plane, l.hi[A] = plane + 1;
        l.lo[T1] = lo[T1], l.hi[T1] = hi[T1] + (firstLoop ? 1 : 0);
        l.lo[T2] = lo[T2], l.hi[T2] = hi[T2] + (firstLoop ? 0 : 1);
        layers.push_back(l);
      };
      add(Kind::H, T1, p - 1, true);
      add(Kind::H, T1, p, true);
      add(Kind::E, T2, p, true);
      add(Kind::H, T2, p - 1, false);
      add(Kind::H, T2, p, false);
      add(Kind::E, T1, p, false);
    }
  }
  for (std::size_t s = 0; s < layers.size(); ++s)
    for (std::size_t t = 0; t < s; ++t) {
      const Layer &a = layers[s], &b = layers[t];
      if (b.face == a.face || b.kind != a.kind || b.axis != a.axis)
        continue;
      std::array<std::size_t, 3> l{}, h{};
      for (std::size_t x = 0; x < 3; ++x)
        l[x] = std::max(a.lo[x], b.lo[x]), h[x] = std::min(a.hi[x], b.hi[x]);
      if (volume(l, h) > 0)
        layers[s].earlier.push_back(t);
    }
  return layers;
}

// Samples of layer s that no earlier layer holds: its size minus the union of its overlaps, by inclusion and
// exclusion over the earlier layers (a few: the faces that meet it along an edge, or face it).
std::size_t newSamples(const std::vector<Layer>& layers, std::size_t s) {
  const Layer& l = layers[s];
  const std::size_t n = l.earlier.size();
  long long total = 0;
  for (std::size_t mask = 0; mask < (std::size_t{1} << n); ++mask) {
    std::array<std::size_t, 3> lo = l.lo, hi = l.hi;
    int bits = 0;
    for (std::size_t b = 0; b < n; ++b)
      if ((mask & (std::size_t{1} << b)) != 0) {
        ++bits;
        const Layer& o = layers[l.earlier[b]];
        for (std::size_t x = 0; x < 3; ++x)
          lo[x] = std::max(lo[x], o.lo[x]), hi[x] = std::min(hi[x], o.hi[x]);
      }
    const auto v = static_cast<long long>(volume(lo, hi));
    total += bits % 2 == 0 ? v : -v;
  }
  return static_cast<std::size_t>(total);
}

// Channel ids in the order of first use, without a search tree (a std::map here took most of a large dry
// run's field estimate, out/efficiency-audit-20261225/REPORT.md finding 3): a sample an earlier face already
// gave lies in one of the layer's `earlier` layers, and the first of those that holds it is where it was met
// first, so its id is read from that layer's dense table. Only layers that a later layer overlaps keep one.
class Registry {
public:
  Registry(const Grid& g, NtffPlan& plan, const std::vector<Layer>& layers)
      : g_(g), plan_(plan), layers_(layers), ids_(layers.size()) {
    std::vector<bool> needed(layers.size(), false);
    for (const Layer& l : layers)
      for (std::size_t t : l.earlier)
        needed[t] = true;
    for (std::size_t s = 0; s < layers.size(); ++s)
      if (needed[s])
        ids_[s].assign(volume(layers[s].lo, layers[s].hi), kNone);
  }
  // The channel of the sample at node n of layer s: an earlier face's, or a new one.
  std::uint32_t get(std::size_t s, const std::array<std::size_t, 3>& n) {
    const Layer& l = layers_[s];
    for (std::size_t t : l.earlier)
      if (inside(layers_[t], n))
        return ids_[t][offset(layers_[t], n)];
    const auto id = static_cast<std::uint32_t>(plan_.channels.size());
    plan_.channels.push_back({l.kind, l.axis, static_cast<std::uint32_t>(g_.nodeIndex(n[0], n[1], n[2]))});
    if (!ids_[s].empty())
      ids_[s][offset(l, n)] = id;
    return id;
  }

private:
  // Index of node n in the layer's table (x fastest).
  static std::size_t offset(const Layer& l, const std::array<std::size_t, 3>& n) {
    return (n[0] - l.lo[0]) +
           (l.hi[0] - l.lo[0]) * ((n[1] - l.lo[1]) + (l.hi[1] - l.lo[1]) * (n[2] - l.lo[2]));
  }
  const Grid& g_;
  NtffPlan& plan_;
  const std::vector<Layer>& layers_;
  std::vector<std::vector<std::uint32_t>> ids_;
};

// Channels of the plan for these layers: the new samples of every layer.
std::size_t channelCount(const std::vector<Layer>& layers) {
  std::size_t n = 0;
  for (std::size_t s = 0; s < layers.size(); ++s)
    n += newSamples(layers, s);
  return n;
}

} // namespace

std::size_t ntffChannelCount(std::array<std::size_t, 3> lo, std::array<std::size_t, 3> hi) {
  return channelCount(shellLayers(lo, hi));
}

NtffPlan makeNtffPlan(const Grid& g, std::array<std::size_t, 3> lo, std::array<std::size_t, 3> hi) {
  NtffPlan plan;
  const auto layers = shellLayers(lo, hi);
  // the sizes are known, so nothing grows: per face two elements and one flux term for every sample of each
  // of the two loops
  std::size_t samples = 0;
  for (std::size_t ai = 0; ai < 3; ++ai) {
    const std::size_t n1 = hi[(ai + 1) % 3] - lo[(ai + 1) % 3], n2 = hi[(ai + 2) % 3] - lo[(ai + 2) % 3];
    samples += 2 * ((n1 + 1) * n2 + n1 * (n2 + 1));
  }
  plan.elements.reserve(2 * samples);
  plan.flux.reserve(samples);
  plan.channels.reserve(channelCount(layers));
  Registry reg(g, plan, layers);
  for (int a = 0; a < 3; ++a)
    plan.centre[static_cast<std::size_t>(a)] =
        0.5 * (g.edge(static_cast<Axis>(a), lo[static_cast<std::size_t>(a)]) +
               g.edge(static_cast<Axis>(a), hi[static_cast<std::size_t>(a)]));
  for (int ai = 0; ai < 3; ++ai) {
    const Axis A = static_cast<Axis>(ai), T1 = static_cast<Axis>((ai + 1) % 3),
               T2 = static_cast<Axis>((ai + 2) % 3);
    for (int side : {-1, 1}) {
      const double s = side;
      const std::size_t p = side < 0 ? lo[ai] : hi[ai];
      const std::size_t f = 6 * (2 * static_cast<std::size_t>(ai) + (side < 0 ? 0 : 1)); // its first layer
      auto node = [&](std::size_t i, std::size_t j, std::size_t k) { // t1 = i, t2 = j, a = k
        std::array<std::size_t, 3> idx{};
        idx[A] = k, idx[T1] = i, idx[T2] = j;
        return idx;
      };
      auto position = [&](double t1, double t2) {
        std::array<double, 3> x{};
        x[A] = g.edge(A, p), x[T1] = t1, x[T2] = t2;
        return x;
      };
      // J_t2 = s H_t1 at (t1 node, t2 centre); H_t1 is half a cell either side of the face along a
      for (std::size_t j = lo[T2]; j < hi[T2]; ++j)
        for (std::size_t i = lo[T1]; i <= hi[T1]; ++i) {
          const double w = dual(g, T1, i, lo[T1], hi[T1]) * g.cellSize(T2, j);
          const auto ha = reg.get(f + 0, node(i, j, p - 1)), hb = reg.get(f + 1, node(i, j, p));
          plan.elements.push_back({'J', T2, position(g.edge(T1, i), centre(g, T2, j)), w, s, ha, hb});
          // M_t1 = s E_t2 at the same place, E on the face itself
          const auto e = reg.get(f + 2, node(i, j, p));
          plan.elements.push_back({'M', T1, position(g.edge(T1, i), centre(g, T2, j)), w, s, e, kNone});
          plan.flux.push_back({-s, w, e, ha, hb}); // -s 1/2 Re(E_t2 conj(H_t1))
        }
      // J_t1 = -s H_t2 at (t1 centre, t2 node); M_t2 = -s E_t1 at the same place
      for (std::size_t j = lo[T2]; j <= hi[T2]; ++j)
        for (std::size_t i = lo[T1]; i < hi[T1]; ++i) {
          const double w = g.cellSize(T1, i) * dual(g, T2, j, lo[T2], hi[T2]);
          const auto ha = reg.get(f + 3, node(i, j, p - 1)), hb = reg.get(f + 4, node(i, j, p));
          plan.elements.push_back({'J', T1, position(centre(g, T1, i), g.edge(T2, j)), w, -s, ha, hb});
          const auto e = reg.get(f + 5, node(i, j, p));
          plan.elements.push_back({'M', T2, position(centre(g, T1, i), g.edge(T2, j)), w, -s, e, kNone});
          plan.flux.push_back({s, w, e, ha, hb}); // +s 1/2 Re(E_t1 conj(H_t2))
        }
    }
  }
  return plan;
}

FarField farField(const NtffPlan& plan, const PhasorOf& phasor, double frequencyHz, std::size_t nTheta,
                  std::size_t nPhi) {
  using C = std::complex<double>;
  const double pi = std::numbers::pi;
  const double k = 2 * pi * frequencyHz / units::kSpeedOfLight;
  const double eta = std::sqrt(units::kMu0 / units::kEps0);
  // the value of every element once
  std::vector<C> value(plan.elements.size());
  for (std::size_t n = 0; n < value.size(); ++n) {
    const NtffElement& e = plan.elements[n];
    C v = phasor(e.chanA);
    if (e.chanB != kNone)
      v = 0.5 * (v + phasor(e.chanB));
    value[n] = e.sign * v * e.weight;
  }
  FarField ff;
  ff.nTheta = nTheta, ff.nPhi = nPhi;
  for (std::size_t i = 0; i < nTheta; ++i)
    ff.theta.push_back((static_cast<double>(i) + 0.5) * pi / static_cast<double>(nTheta));
  for (std::size_t j = 0; j < nPhi; ++j)
    ff.phi.push_back((static_cast<double>(j) + 0.5) * 2 * pi / static_cast<double>(nPhi));
  ff.u.assign(nTheta * nPhi, 0.0);
  // One theta row per chunk through core::parallelFor (the thread budget): each direction writes only its own
  // u, and the sums below run afterwards on this thread in a fixed order, so any thread count gives the same
  // numbers.
  core::parallelFor(nTheta, 1, [&](std::size_t firstRow, std::size_t endRow) {
    for (std::size_t it = firstRow; it < endRow; ++it)
      for (std::size_t ip = 0; ip < nPhi; ++ip) {
        const double st = std::sin(ff.theta[it]), ct = std::cos(ff.theta[it]);
        const double sp = std::sin(ff.phi[ip]), cp = std::cos(ff.phi[ip]);
        const std::array<double, 3> rhat{st * cp, st * sp, ct};
        std::array<C, 3> N{}, L{};
        for (std::size_t n = 0; n < value.size(); ++n) {
          const NtffElement& e = plan.elements[n];
          double dot = 0;
          for (std::size_t a = 0; a < 3; ++a)
            dot += rhat[a] * (e.pos[a] - plan.centre[a]);
          const C term = value[n] * std::polar(1.0, k * dot); // exp(+j k r_hat . r')
          (e.type == 'J' ? N : L)[static_cast<std::size_t>(e.axis)] += term;
        }
        const std::array<double, 3> th{ct * cp, ct * sp, -st}, ph{-sp, cp, 0.0};
        auto comp = [](const std::array<C, 3>& v, const std::array<double, 3>& d) {
          return v[0] * d[0] + v[1] * d[1] + v[2] * d[2];
        };
        const C nt = comp(N, th), np = comp(N, ph), lt = comp(L, th), lp = comp(L, ph);
        ff.u[it * nPhi + ip] =
            k * k / (32 * pi * pi * eta) * (std::norm(lp + eta * nt) + std::norm(lt - eta * np));
      }
  });
  const double dTheta = pi / static_cast<double>(nTheta), dPhi = 2 * pi / static_cast<double>(nPhi);
  for (std::size_t i = 0; i < nTheta; ++i)
    for (std::size_t j = 0; j < nPhi; ++j) {
      const double u = ff.u[i * nPhi + j];
      ff.power += u * std::sin(ff.theta[i]) * dTheta * dPhi;
      if (u > ff.peak) {
        ff.peak = u;
        ff.peakTheta = i;
        ff.peakPhi = j;
      }
    }
  return ff;
}

AntennaFigures antennaFigures(const FarField& ff, std::complex<double> vs, std::complex<double> s11,
                              double z0, double accepted) {
  AntennaFigures a;
  a.radiatedPower = 2 * ff.power;
  a.availablePower = std::norm(vs) / (4 * z0);
  a.acceptedPower = accepted >= 0 ? accepted : a.availablePower * (1 - std::min(1.0, std::norm(s11)));
  a.efficiency = a.acceptedPower > 0 ? a.radiatedPower / a.acceptedPower : 0;
  a.directivity = ff.directivity();
  a.gain = a.efficiency * a.directivity;
  a.realisedGain =
      a.availablePower > 0 ? 4 * std::numbers::pi * 2 * ff.peak / a.availablePower : 0; // 4 pi U / P_avail
  a.peakThetaDeg = ff.theta.empty() ? 0 : ff.theta[ff.peakTheta] * 180 / std::numbers::pi;
  a.peakPhiDeg = ff.phi.empty() ? 0 : ff.phi[ff.peakPhi] * 180 / std::numbers::pi;
  return a;
}

double surfaceFlux(const NtffPlan& plan, const PhasorOf& phasor) {
  double sum = 0;
  for (const NtffFluxTerm& t : plan.flux) {
    const std::complex<double> h = 0.5 * (phasor(t.chanHa) + phasor(t.chanHb));
    sum += t.sign * 0.5 * (phasor(t.chanE) * std::conj(h)).real() * t.weight;
  }
  return sum;
}

} // namespace fdtd
