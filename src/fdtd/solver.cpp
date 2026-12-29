#include "fdtd/solver.hpp"

#include <algorithm>
#include <cmath>
#include <stdexcept>
#include <string>
#include <type_traits>

#include "core/parallel.hpp"
#include "core/units.hpp"

namespace fdtd {
namespace {

using units::kEps0;
using units::kMu0;

// The four cells sharing an E edge along `axis` at node (i, j, k); out-of-grid cells are skipped.
template <class F>
void forEdgeCells(const Grid& g, Axis axis, std::size_t i, std::size_t j, std::size_t k, F&& f) {
  const std::array<std::size_t, 3> node{i, j, k};
  // along the edge's own axis the edge lies inside one cell (index node[axis]); across the other two axes
  // it borders the cells on either side of the node.
  if (node[axis] >= g.cells(axis))
    return; // no edge sample exists at the far wall along its own axis
  const Axis u = axis == X ? Y : X, v = axis == Z ? Y : Z;
  for (int du = -1; du <= 0; ++du)
    for (int dv = -1; dv <= 0; ++dv) {
      const long cu = static_cast<long>(node[u]) + du, cv = static_cast<long>(node[v]) + dv;
      if (cu < 0 || cv < 0 || cu >= static_cast<long>(g.cells(u)) || cv >= static_cast<long>(g.cells(v)))
        continue;
      std::array<std::size_t, 3> c{};
      c[axis] = node[axis];
      c[u] = static_cast<std::size_t>(cu);
      c[v] = static_cast<std::size_t>(cv);
      f(g.cellIndex(c[X], c[Y], c[Z]));
    }
}

// Runs fn(k) for every z plane k in [k0, k1) through core::parallelFor, one plane per chunk. Every field
// update that goes through here writes only plane k of its own component and reads the other field kind (E
// reads H, H reads E, CPML reads its own psi at the same sample), and the coefficient pass writes only the
// edges of plane k (buildCoefficients), so planes are independent and the result is the same bit for bit at
// any thread count (scenarios in tests/cpu/parallel_test.cpp). Measured on the real
// solver: 2.3 times faster at 3 threads than at 1 (docs/PLAN.md, "CPU and GPU parallelism").
template <class F> void forPlanes(std::size_t k0, std::size_t k1, F&& fn) {
  if (k1 <= k0)
    return;
  core::parallelFor(k1 - k0, 1, [&](std::size_t b, std::size_t e) {
    for (std::size_t k = k0 + b; k < k0 + e; ++k)
      fn(k);
  });
}

} // namespace

NodeBox dispersiveBox(const Grid& grid, std::span<const Material> table,
                      std::span<const std::uint8_t> cellMaterial) {
  std::vector<bool> dispersive(table.size(), false);
  bool any = false;
  for (std::size_t id = 0; id < table.size(); ++id) {
    const Material& m = table[id];
    dispersive[id] = !m.pec && std::ranges::any_of(m.deltaEps, [](double d) { return d > 0; });
    any = any || dispersive[id];
  }
  NodeBox box;
  if (!any)
    return box;
  std::array<std::size_t, 3> lo{grid.cells(X), grid.cells(Y), grid.cells(Z)}, hi{0, 0, 0};
  bool found = false;
  for (std::size_t k = 0; k < grid.cells(Z); ++k)
    for (std::size_t j = 0; j < grid.cells(Y); ++j)
      for (std::size_t i = 0; i < grid.cells(X); ++i) {
        const std::uint8_t id = cellMaterial[grid.cellIndex(i, j, k)];
        if (id >= dispersive.size() || !dispersive[id])
          continue;
        const std::array<std::size_t, 3> c{i, j, k};
        for (int a = 0; a < 3; ++a) {
          lo[a] = std::min(lo[a], c[a]);
          hi[a] = std::max(hi[a], c[a]);
        }
        found = true;
      }
  if (!found)
    return box;
  for (int a = 0; a < 3; ++a) { // cells [lo, hi] touch the edges of nodes [lo, hi + 1]
    box.lo[a] = lo[a];
    box.size[a] = hi[a] - lo[a] + 2;
  }
  return box;
}

template <class T>
Solver<T>::Solver(const Grid& grid, double courant, double dtOverride)
    : grid_(grid), dt_(dtOverride > 0 ? dtOverride : courant * maxStableDt(grid)) {
  // e_ and h_ come with their first use (ensureFields)
  for (Axis a : {X, Y, Z}) {
    invCell_[a].resize(grid_.cells(a));
    invDual_[a].resize(grid_.nodes(a));
    for (std::size_t i = 0; i < grid_.cells(a); ++i)
      invCell_[a][i] = static_cast<T>(1.0 / grid_.cellSize(a, i));
    for (std::size_t i = 0; i < grid_.nodes(a); ++i)
      invDual_[a][i] = static_cast<T>(1.0 / grid_.dualSize(a, i));
  }
  setMaterials({Material{}}, std::vector<std::uint8_t>(grid_.cellCount(), 0));
}

template <class T>
void Solver<T>::setMaterials(std::vector<Material> table, std::vector<std::uint8_t> cellMaterial) {
  requireCoefficients();
  if (cellMaterial.size() != grid_.cellCount())
    throw std::invalid_argument("one material id per cell");
  for (auto id : cellMaterial)
    if (id >= table.size())
      throw std::invalid_argument("material id out of range");
  checkPoleWeights(table, poles_.size());
  table_ = std::move(table);
  cellMaterial_ = std::move(cellMaterial);
  coefficientsStale_ = true;
  refreshDispersion();
}

template <class T>
void Solver<T>::checkPoleWeights(const std::vector<Material>& table, std::size_t poleCount) {
  for (const Material& m : table)
    for (std::size_t p = 0; p < m.deltaEps.size(); ++p) {
      if (!std::isfinite(m.deltaEps[p]) || m.deltaEps[p] < 0)
        throw std::invalid_argument("a material's pole weight is negative or not finite");
      if (m.deltaEps[p] != 0 && p >= poleCount)
        throw std::invalid_argument("a material has a pole weight beyond the run's " +
                                    std::to_string(poleCount) + " pole(s)");
    }
}

template <class T> void Solver<T>::setPoles(std::vector<double> poleHz) {
  requireCoefficients();
  if (poleHz.size() > core::kMaxPoles)
    throw std::invalid_argument("at most " + std::to_string(core::kMaxPoles) + " dielectric poles");
  for (const double f : poleHz)
    if (!(f > 0) || !std::isfinite(f))
      throw std::invalid_argument("a dielectric pole frequency must be positive and finite");
  checkPoleWeights(table_, poleHz.size());
  poles_ = std::move(poleHz);
  poleSteps_.clear();
  dispG_.fill(T(0));
  dispC_.fill(T(0));
  for (std::size_t p = 0; p < poles_.size(); ++p) { // computed in double, then cast (the plan, section 3)
    poleSteps_.push_back(core::poleStep(poles_[p], dt_));
    dispG_[p] = static_cast<T>(poleSteps_[p].g);
    dispC_[p] = static_cast<T>(poleSteps_[p].g / dt_);
  }
  coefficientsStale_ = true;
  refreshDispersion();
}

template <class T> void Solver<T>::refreshDispersion() {
  box_ = poles_.empty() ? NodeBox{} : dispersiveBox(grid_, table_, cellMaterial_);
  dispersive_ = box_.nodes() > 0;
  for (auto& component : dispS_)
    for (auto& v : component)
      std::vector<T>().swap(v);
}

template <class T> void Solver<T>::forcePecEdges(std::vector<PecEdge> edges) {
  requireCoefficients();
  for (const PecEdge& e : edges)
    if (e.node >= grid_.nodeCount())
      throw std::invalid_argument("PEC edge outside the grid");
  pecEdges_ = std::move(edges);
  pecKeys_.clear();
  pecKeys_.reserve(pecEdges_.size());
  for (const PecEdge& e : pecEdges_)
    pecKeys_.push_back(edgeKey(e.axis, e.node));
  std::ranges::sort(pecKeys_);
  coefficientsStale_ = true;
}

template <class T> bool Solver<T>::forcedPec(std::uint64_t key) const {
  return std::ranges::binary_search(pecKeys_, key);
}

template <class T> double Solver<T>::portArea(const LumpedPort& p) const {
  const std::array<std::size_t, 3> idx{p.i, p.j, p.k};
  double area = 1;
  for (Axis a : {X, Y, Z})
    if (a != p.component)
      area *= grid_.dualSize(a, idx[a]);
  return area;
}

template <class T> void Solver<T>::addLumpedPort(LumpedPort p) {
  requireCoefficients();
  checkInteriorSample(p.component, p.i, p.j, p.k);
  if (!(p.resistance > 0))
    throw std::invalid_argument("port resistance must be positive");
  if (!(p.inductance >= 0) || !(p.capacitance >= 0))
    throw std::invalid_argument("port inductance and capacitance must not be negative");
  const Axis component = p.component;
  const std::array<std::size_t, 3> at{p.i, p.j, p.k};
  portsAt_[edgeKey(component, portNode(p))].push_back(ports_.size());
  ports_.push_back(std::move(p));
  portState_.emplace_back();
  portEOld_.push_back(T(0));
  if (!coefficientsStale_) // built already: the port adds conductivity to its edge only; else the build will
    setEdgeCoefficients(component, at[X], at[Y], at[Z]);
}

template <class T> void Solver<T>::buildCoefficients() const {
  // one branch per build: a run without poles builds exactly as every earlier version did
  for (Axis a : {X, Y, Z}) {
    ca_[a].assign(grid_.nodeCount(), T(0));
    cb_[a].assign(grid_.nodeCount(), T(0));
    if (dispersive_) {
      dispFlag_[a].assign(box_.nodes(), 0);
      for (std::size_t p = 0; p < core::kMaxPoles; ++p)
        dispD_[a][p].assign(p < poles_.size() ? box_.nodes() : 0, T(0));
    } else {
      std::vector<std::uint8_t>().swap(dispFlag_[a]);
      for (auto& v : dispD_[a])
        std::vector<T>().swap(v);
    }
    // One z plane per chunk (the efficiency audit's finding 6: the serial pass took about 2 s at 34 M cells,
    // out/efficiency-audit-20261225/REPORT.md). Without ports, edgeCoefficients reads only the grid, the
    // material table and ids, the pole steps and the box, and writes ca, cb, the flag and the pole weights of
    // its own edge (index n, or the box index of the same node), so planes never share a written element and
    // the arrays are the same bytes at any thread count (scenarios "The update coefficients are the same
    // bytes at any thread count", tests/cpu/parallel_test.cpp and dispersion_solver_test.cpp). The ports'
    // edges and the forced PEC edges stay serial, after it, in the same order as before.
    const auto edges = [&](auto dispersive) {
      forPlanes(0, grid_.nodes(Z), [&](std::size_t k) {
        for (std::size_t j = 0; j < grid_.nodes(Y); ++j)
          for (std::size_t i = 0; i < grid_.nodes(X); ++i)
            edgeCoefficients<decltype(dispersive)::value>(a, i, j, k, grid_.nodeIndex(i, j, k), false);
      });
    };
    if (dispersive_)
      edges(std::true_type{});
    else
      edges(std::false_type{});
  }
  for (const LumpedPort& p : ports_) // a port's edge again, with every part on it (and the PEC override)
    setEdgeCoefficients(p.component, p.i, p.j, p.k);
  for (const PecEdge& e : pecEdges_) {
    ca_[e.axis][e.node] = T(0);
    cb_[e.axis][e.node] = T(0);
    if (dispersive_) { // the node index back to (i, j, k): x fastest (grid.hpp)
      const std::size_t nx = grid_.nodes(X), ny = grid_.nodes(Y);
      clearDispersiveEdge(e.axis, e.node % nx, (e.node / nx) % ny, e.node / (nx * ny));
    }
  }
}

template <class T>
void Solver<T>::setEdgeCoefficients(Axis a, std::size_t i, std::size_t j, std::size_t k) const {
  const std::size_t n = grid_.nodeIndex(i, j, k);
  if (forcedPec(edgeKey(a, n))) {
    ca_[a][n] = T(0);
    cb_[a][n] = T(0);
    if (dispersive_)
      clearDispersiveEdge(a, i, j, k);
    return;
  }
  if (dispersive_)
    edgeCoefficients<true>(a, i, j, k, n, true);
  else
    edgeCoefficients<false>(a, i, j, k, n, true);
}

template <class T>
void Solver<T>::clearDispersiveEdge(Axis a, std::size_t i, std::size_t j, std::size_t k) const {
  if (!box_.contains(i, j, k))
    return;
  const std::size_t l = box_.local(i, j, k);
  dispFlag_[a][l] = 0;
  for (std::size_t p = 0; p < poles_.size(); ++p)
    dispD_[a][p][l] = T(0);
}

template <class T>
void Solver<T>::dispersiveCoefficients(Axis a, std::size_t n, std::size_t local, double eps, double sigma,
                                       const std::array<double, core::kMaxPoles>& deltaEps) const {
  std::array<double, core::kMaxPoles> b{};
  double sumB = 0, sumGB = 0;
  for (std::size_t p = 0; p < poles_.size(); ++p) {
    b[p] = poleSteps_[p].bPerDeltaEps * deltaEps[p];
    sumB += b[p];
    sumGB += poleSteps_[p].g * b[p];
  }
  const double half = sigma * dt_ / 2;
  const double d = eps + sumB + half;
  ca_[a][n] = static_cast<T>((eps - sumB - half + sumGB) / d);
  cb_[a][n] = static_cast<T>(dt_ / d);
  dispFlag_[a][local] = 1;
  for (std::size_t p = 0; p < poles_.size(); ++p)
    dispD_[a][p][local] = static_cast<T>(b[p] * (2 - poleSteps_[p].g));
}

template <class T>
template <bool Dispersive>
void Solver<T>::edgeCoefficients(Axis a, std::size_t i, std::size_t j, std::size_t k, std::size_t n,
                                 bool withPorts) const {
  ca_[a][n] = T(0);
  cb_[a][n] = T(0); // not a real sample, inside a conductor or forced PEC: stays zero
  double eps = 0, sigma = 0;
  int count = 0;
  bool pec = false;
  [[maybe_unused]] std::array<double, core::kMaxPoles> deltaEps{};
  forEdgeCells(grid_, a, i, j, k, [&](std::size_t cell) {
    const Material& m = table_[cellMaterial_[cell]];
    eps += m.epsR;
    sigma += m.sigma;
    pec = pec || m.pec;
    ++count;
    if constexpr (Dispersive)
      for (std::size_t p = 0; p < core::kMaxPoles; ++p)
        deltaEps[p] += m.deltaEps[p];
  });
  if constexpr (Dispersive)
    clearDispersiveEdge(a, i, j, k);
  if (count == 0 || pec)
    return;
  eps = eps / count * kEps0;
  sigma /= count;
  if (withPorts)
    if (const auto it = portsAt_.find(edgeKey(a, n)); it != portsAt_.end())
      for (const std::size_t q : it->second) {
        const LumpedPort& p = ports_[q];
        const double dl = grid_.cellSize(a, std::array<std::size_t, 3>{i, j, k}[a]);
        sigma += dl / (p.resistance * portArea(p));
        eps += p.capacitance * dl / portArea(p); // a lumped capacitor is extra permittivity on the edge
        // a lumped inductor, trapezoidal in time (I^(n+1/2) = I^(n-1/2) + dt dl / (2 L) (E^n + E^(n+1))): the
        // E^(n+1) part is an effective conductivity dt dl / (2 L A), the rest a current state
        if (p.inductance > 0)
          sigma += dt_ * dl / (2 * p.inductance * portArea(p));
      }
  if constexpr (Dispersive) { // an edge with pole weight: the dispersive coefficients; any other: as always
    bool weighted = false;
    for (std::size_t p = 0; p < poles_.size(); ++p) {
      deltaEps[p] /= count;
      weighted = weighted || deltaEps[p] > 0;
    }
    if (weighted && box_.contains(i, j, k)) {
      dispersiveCoefficients(a, n, box_.local(i, j, k), eps, sigma, deltaEps);
      return;
    }
  }
  const double loss = sigma * dt_ / (2 * eps);
  ca_[a][n] = static_cast<T>((1 - loss) / (1 + loss));
  cb_[a][n] = static_cast<T>(dt_ / eps / (1 + loss));
}

template <class T>
void Solver<T>::checkInteriorSample(Axis component, std::size_t i, std::size_t j, std::size_t k) const {
  const std::array<std::size_t, 3> idx{i, j, k};
  for (Axis a : {X, Y, Z})
    if (idx[a] >= grid_.cells(a) + 1 ||
        (a == component ? idx[a] >= grid_.cells(a) : idx[a] == 0 || idx[a] >= grid_.cells(a)))
      throw std::invalid_argument("source or port must sit on an interior E sample");
}

template <class T> void Solver<T>::addSource(SoftSource s) {
  checkInteriorSample(s.component, s.i, s.j, s.k);
  sources_.push_back(std::move(s));
}

template <class T> void Solver<T>::enableCpml(const CpmlSpec& spec) {
  const double eps0 = kEps0, eta0 = std::sqrt(kMu0 / kEps0);
  for (Axis a : {X, Y, Z}) {
    const std::size_t n = grid_.cells(a);
    if (2 * spec.cells >= n)
      throw std::invalid_argument("CPML thicker than the domain");
    const double lLo = grid_.edge(a, spec.cells) - grid_.edge(a, 0);
    const double lHi = grid_.edge(a, n) - grid_.edge(a, n - spec.cells);
    const double lo = grid_.edge(a, 0), hi = grid_.edge(a, n);
    // Coefficients at position x: depth into the layer d, sigma = sigma_max (d/L)^m, alpha falls to 0 at the
    // outer face of the layer's inner side (maximum at the wall).
    auto fill = [&](std::vector<T>& b, std::vector<T>& c, std::size_t count, auto position) {
      b.assign(count, T(0));
      c.assign(count, T(0));
      for (std::size_t i = 0; i < count; ++i) {
        const double x = position(i);
        const double l = x < 0.5 * (lo + hi) ? lLo : lHi;
        const double d = x < 0.5 * (lo + hi) ? std::max(0.0, lo + l - x) : std::max(0.0, x - (hi - l));
        if (d <= 0)
          continue;
        const double sigmaMax = -(spec.order + 1) * std::log(spec.reflectionTarget) / (2 * eta0 * l);
        const double sigma = sigmaMax * std::pow(d / l, spec.order);
        const double alpha = spec.alphaMax * (1 - d / l);
        const double bb = std::exp(-(sigma + alpha) * dt_ / eps0);
        b[i] = static_cast<T>(bb);
        c[i] = static_cast<T>(sigma / (sigma + alpha) * (bb - 1));
      }
    };
    fill(bH_[a], aH_[a], n, [&](std::size_t i) { return 0.5 * (grid_.edge(a, i) + grid_.edge(a, i + 1)); });
    fill(bE_[a], aE_[a], n + 1, [&](std::size_t i) { return grid_.edge(a, i); });
  }
  cpml_ = true; // the psi arrays come with the first step or restore (ensurePsi)
  cpmlCells_ = spec.cells;
}

template <class T> void Solver<T>::ensureFields() const {
  if (!e_[0].empty())
    return;
  for (int a = 0; a < 3; ++a) {
    e_[a].assign(grid_.nodeCount(), T(0));
    h_[a].assign(grid_.nodeCount(), T(0));
  }
}

template <class T> void Solver<T>::ensurePsi() const {
  if (!cpml_ || !psi_[0].empty())
    return;
  for (auto& p : psi_)
    p.assign(grid_.nodeCount(), T(0));
}

template <class T> void Solver<T>::ensureDispersionState() const {
  if (!dispersive_ || !dispS_[0][0].empty())
    return;
  for (auto& component : dispS_)
    for (std::size_t p = 0; p < poles_.size(); ++p)
      component[p].assign(box_.nodes(), T(0));
}

template <class T> void Solver<T>::releaseCoefficients() {
  for (auto* group : {&ca_, &cb_})
    for (auto& v : *group)
      std::vector<T>().swap(v);
  for (int a = 0; a < 3; ++a) {
    std::vector<std::uint8_t>().swap(dispFlag_[a]);
    for (auto& v : dispD_[a])
      std::vector<T>().swap(v);
  }
  std::vector<std::uint8_t>().swap(cellMaterial_);
  std::vector<PecEdge>().swap(pecEdges_);
  std::vector<std::uint64_t>().swap(pecKeys_);
  coefficientsReleased_ = true;
}

template <class T> void Solver<T>::releaseHostState() {
  // swap with empty vectors: clear() keeps the capacity
  for (auto* group : {&e_, &h_, &ca_, &cb_})
    for (auto& v : *group)
      std::vector<T>().swap(v);
  for (auto& v : psi_)
    std::vector<T>().swap(v);
  for (int a = 0; a < 3; ++a) {
    std::vector<std::uint8_t>().swap(dispFlag_[a]);
    for (auto* group : {&dispD_[a], &dispS_[a]})
      for (auto& v : *group)
        std::vector<T>().swap(v);
  }
  std::vector<std::uint8_t>().swap(cellMaterial_);
  std::vector<PecEdge>().swap(pecEdges_);
  std::vector<std::uint64_t>().swap(pecKeys_);
  std::vector<T>().swap(portEOld_);
  released_ = true;
}

template <class T> std::size_t Solver<T>::hostBytes() const {
  std::size_t n = 0;
  auto add = [&n](const auto& v) { n += v.capacity() * sizeof(v[0]); };
  using Group = std::array<std::vector<T>, 3>;
  for (const Group* group : std::initializer_list<const Group*>{&e_, &h_, &ca_, &cb_, &invCell_, &invDual_,
                                                                &bH_, &aH_, &bE_, &aE_})
    for (const auto& v : *group)
      add(v);
  for (const auto& v : psi_)
    add(v);
  for (int a = 0; a < 3; ++a) {
    add(dispFlag_[a]);
    for (const auto* group : {&dispD_[a], &dispS_[a]})
      for (const auto& v : *group)
        add(v);
  }
  add(poles_);
  add(poleSteps_);
  add(cellMaterial_);
  add(pecEdges_);
  add(portEOld_);
  add(pecKeys_);
  return n;
}

template <class T> void Solver<T>::step() {
  requireCoefficients();
  ensureCoefficients();
  ensureFields();
  ensurePsi();
  ensureDispersionState();
  const Grid& g = grid_;
  const std::size_t nx = g.cells(X), ny = g.cells(Y), nz = g.cells(Z);
  const T mu = static_cast<T>(dt_ / kMu0);
  auto& [ex, ey, ez] = e_;
  auto& [hx, hy, hz] = h_;

  forPlanes(0, nz, [&](std::size_t k) {
    for (std::size_t j = 0; j < ny; ++j)
      for (std::size_t i = 0; i <= nx; ++i) { // Hx
        const T dy = invCell_[Y][j], dz = invCell_[Z][k];
        const std::size_t n = g.nodeIndex(i, j, k);
        hx[n] -=
            mu * ((ez[g.nodeIndex(i, j + 1, k)] - ez[n]) * dy - (ey[g.nodeIndex(i, j, k + 1)] - ey[n]) * dz);
      }
  });
  forPlanes(0, nz, [&](std::size_t k) {
    for (std::size_t j = 0; j <= ny; ++j)
      for (std::size_t i = 0; i < nx; ++i) { // Hy
        const T dx = invCell_[X][i], dz = invCell_[Z][k];
        const std::size_t n = g.nodeIndex(i, j, k);
        hy[n] -=
            mu * ((ex[g.nodeIndex(i, j, k + 1)] - ex[n]) * dz - (ez[g.nodeIndex(i + 1, j, k)] - ez[n]) * dx);
      }
  });
  forPlanes(0, nz + 1, [&](std::size_t k) {
    for (std::size_t j = 0; j < ny; ++j)
      for (std::size_t i = 0; i < nx; ++i) { // Hz
        const T dx = invCell_[X][i], dy = invCell_[Y][j];
        const std::size_t n = g.nodeIndex(i, j, k);
        hz[n] -=
            mu * ((ey[g.nodeIndex(i + 1, j, k)] - ey[n]) * dx - (ex[g.nodeIndex(i, j + 1, k)] - ex[n]) * dy);
      }
  });
  if (cpml_)
    applyCpmlH();

  for (std::size_t p = 0; p < ports_.size(); ++p)
    portEOld_[p] = e_[ports_[p].component][portNode(ports_[p])];

  // one branch per step: a run without poles updates E exactly as every earlier build did
  if (dispersive_)
    updateEDispersive();
  else
    updateE();

  if (cpml_)
    applyCpmlE();

  const double tNew = time_ + dt_;
  for (std::size_t p = 0; p < ports_.size(); ++p) {
    // Lumped port: the source half of the edge current; the resistor half sits in ca/cb (buildCoefficients).
    const LumpedPort& port = ports_[p];
    const std::size_t n = g.nodeIndex(port.i, port.j, port.k);
    const double vs = port.voltage(time_ + 0.5 * dt_);
    const double dl =
        g.cellSize(port.component, std::array<std::size_t, 3>{port.i, port.j, port.k}[port.component]);
    T& e = e_[port.component][n];
    e += cb_[port.component][n] * static_cast<T>(vs / (port.resistance * portArea(port)));
    if (port.inductance > 0) { // the inductor current drawn from the edge, then advanced with the new E
      e -= cb_[port.component][n] * static_cast<T>(portState_[p].inductorCurrent / portArea(port));
      portState_[p].inductorCurrent +=
          dt_ * dl / (2 * port.inductance) * (static_cast<double>(portEOld_[p]) + static_cast<double>(e));
    }
    portState_[p].vs = vs;
    // E now holds the new value; the old one is recovered from the update, so average the two.
    portState_[p].current = (vs - dl * 0.5 * (double(e) + double(portEOld_[p]))) / port.resistance;
  }
  for (const SoftSource& s : sources_) {
    const std::size_t n = g.nodeIndex(s.i, s.j, s.k);
    e_[s.component][n] += static_cast<T>(s.waveform(tNew));
  }
  time_ = tNew;
}

template <class T> void Solver<T>::updateE() {
  const Grid& g = grid_;
  const std::size_t nx = g.cells(X), ny = g.cells(Y), nz = g.cells(Z);
  auto& [ex, ey, ez] = e_;
  auto& [hx, hy, hz] = h_;
  // E on interior samples only: samples on a wall stay zero (PEC), as do samples inside a conductor (ca = cb
  // = 0).
  forPlanes(1, nz, [&](std::size_t k) {
    for (std::size_t j = 1; j < ny; ++j)
      for (std::size_t i = 0; i < nx; ++i) { // Ex
        const std::size_t n = g.nodeIndex(i, j, k);
        const T dy = invDual_[Y][j], dz = invDual_[Z][k];
        ex[n] = ca_[X][n] * ex[n] + cb_[X][n] * ((hz[n] - hz[g.nodeIndex(i, j - 1, k)]) * dy -
                                                 (hy[n] - hy[g.nodeIndex(i, j, k - 1)]) * dz);
      }
  });
  forPlanes(1, nz, [&](std::size_t k) {
    for (std::size_t j = 0; j < ny; ++j)
      for (std::size_t i = 1; i < nx; ++i) { // Ey
        const std::size_t n = g.nodeIndex(i, j, k);
        const T dx = invDual_[X][i], dz = invDual_[Z][k];
        ey[n] = ca_[Y][n] * ey[n] + cb_[Y][n] * ((hx[n] - hx[g.nodeIndex(i, j, k - 1)]) * dz -
                                                 (hz[n] - hz[g.nodeIndex(i - 1, j, k)]) * dx);
      }
  });
  forPlanes(0, nz, [&](std::size_t k) {
    for (std::size_t j = 1; j < ny; ++j)
      for (std::size_t i = 1; i < nx; ++i) { // Ez
        const std::size_t n = g.nodeIndex(i, j, k);
        const T dx = invDual_[X][i], dy = invDual_[Y][j];
        ez[n] = ca_[Z][n] * ez[n] + cb_[Z][n] * ((hy[n] - hy[g.nodeIndex(i - 1, j, k)]) * dx -
                                                 (hx[n] - hx[g.nodeIndex(i, j - 1, k)]) * dy);
      }
  });
}

template <class T> void Solver<T>::updateEDispersive() {
  const Grid& g = grid_;
  const std::size_t nx = g.cells(X), ny = g.cells(Y), nz = g.cells(Z), np = poles_.size();
  const auto& [hx, hy, hz] = h_;
  // One edge from its curl of H: S^{n+1} needs only E^n and S^n, both in hand here, so whatever is added to E
  // after this (CPML, ports, sources) lands in P^{n+1} = S^{n+1} + b E^{n+1} by itself (the plan, section 3).
  // an edge inside the box: the pole terms if it is dispersive, else the plain update
  const auto inBox = [&](Axis a, std::size_t i, std::size_t j, std::size_t k, std::size_t n, T curl) {
    T& e = e_[a][n];
    const std::size_t l = box_.local(i, j, k);
    if (!dispFlag_[a][l]) {
      e = ca_[a][n] * e + cb_[a][n] * curl;
      return;
    }
    const T eOld = e;
    T sum = 0;
    for (std::size_t p = 0; p < np; ++p)
      sum += dispC_[p] * dispS_[a][p][l];
    e = ca_[a][n] * eOld + cb_[a][n] * (curl + sum);
    for (std::size_t p = 0; p < np; ++p)
      dispS_[a][p][l] = core::advancePole(dispS_[a][p][l], eOld, dispD_[a][p][l], dispG_[p]);
  };
  // The part [b0, b1) of a row's i range [from, to) that lies in the box (empty: b0 = b1 = to). Only that
  // part takes the branch per edge, so the rest of the row stays the plain loop the compiler vectorizes.
  // Measured 2026-12-25 on the patch sample (box 2 to 3 % of the grid, 6 threads, 3008 steps, medians of 3):
  // with the branch on every edge 1.1 to 1.3 times slower than the constant model (a busy machine), with it
  // only here 1.6 to 3.4 % slower, about the run-to-run spread.
  const auto span = [&](std::size_t j, std::size_t k, std::size_t from,
                        std::size_t to) -> std::pair<std::size_t, std::size_t> {
    if (j - box_.lo[1] >= box_.size[1] || k - box_.lo[2] >= box_.size[2]) // unsigned: below lo wraps
      return {to, to};
    return {std::clamp(box_.lo[0], from, to), std::clamp(box_.lo[0] + box_.size[0], from, to)};
  };
  // the same edges and curls as updateE
  forPlanes(1, nz, [&](std::size_t k) {
    for (std::size_t j = 1; j < ny; ++j) { // Ex
      const T dy = invDual_[Y][j], dz = invDual_[Z][k];
      const auto curl = [&](std::size_t i, std::size_t n) {
        return (hz[n] - hz[g.nodeIndex(i, j - 1, k)]) * dy - (hy[n] - hy[g.nodeIndex(i, j, k - 1)]) * dz;
      };
      const auto plain = [&](std::size_t from, std::size_t to) {
        for (std::size_t i = from; i < to; ++i) {
          const std::size_t n = g.nodeIndex(i, j, k);
          e_[X][n] = ca_[X][n] * e_[X][n] + cb_[X][n] * curl(i, n);
        }
      };
      const auto [b0, b1] = span(j, k, 0, nx);
      plain(0, b0);
      for (std::size_t i = b0; i < b1; ++i)
        inBox(X, i, j, k, g.nodeIndex(i, j, k), curl(i, g.nodeIndex(i, j, k)));
      plain(b1, nx);
    }
  });
  forPlanes(1, nz, [&](std::size_t k) {
    for (std::size_t j = 0; j < ny; ++j) { // Ey
      const T dz = invDual_[Z][k];
      const auto curl = [&](std::size_t i, std::size_t n) {
        return (hx[n] - hx[g.nodeIndex(i, j, k - 1)]) * dz -
               (hz[n] - hz[g.nodeIndex(i - 1, j, k)]) * invDual_[X][i];
      };
      const auto plain = [&](std::size_t from, std::size_t to) {
        for (std::size_t i = from; i < to; ++i) {
          const std::size_t n = g.nodeIndex(i, j, k);
          e_[Y][n] = ca_[Y][n] * e_[Y][n] + cb_[Y][n] * curl(i, n);
        }
      };
      const auto [b0, b1] = span(j, k, 1, nx);
      plain(1, b0);
      for (std::size_t i = b0; i < b1; ++i)
        inBox(Y, i, j, k, g.nodeIndex(i, j, k), curl(i, g.nodeIndex(i, j, k)));
      plain(b1, nx);
    }
  });
  forPlanes(0, nz, [&](std::size_t k) {
    for (std::size_t j = 1; j < ny; ++j) { // Ez
      const T dy = invDual_[Y][j];
      const auto curl = [&](std::size_t i, std::size_t n) {
        return (hy[n] - hy[g.nodeIndex(i - 1, j, k)]) * invDual_[X][i] -
               (hx[n] - hx[g.nodeIndex(i, j - 1, k)]) * dy;
      };
      const auto plain = [&](std::size_t from, std::size_t to) {
        for (std::size_t i = from; i < to; ++i) {
          const std::size_t n = g.nodeIndex(i, j, k);
          e_[Z][n] = ca_[Z][n] * e_[Z][n] + cb_[Z][n] * curl(i, n);
        }
      };
      const auto [b0, b1] = span(j, k, 1, nx);
      plain(1, b0);
      for (std::size_t i = b0; i < b1; ++i)
        inBox(Z, i, j, k, g.nodeIndex(i, j, k), curl(i, g.nodeIndex(i, j, k)));
      plain(b1, nx);
    }
  });
}

// One recursive-convolution term: psi = b*psi + a*d (kappa = 1, so the corrected derivative is d + psi).
template <class T> static inline T convolve(T& psi, T b, T a, T d) {
  psi = b * psi + a * d;
  return psi;
}

template <class T> void Solver<T>::applyCpmlH() {
  const Grid& g = grid_;
  const std::size_t nx = g.cells(X), ny = g.cells(Y), nz = g.cells(Z);
  const T mu = static_cast<T>(dt_ / kMu0);
  const auto& [ex, ey, ez] = e_;
  auto& [hx, hy, hz] = h_;
  auto& [pxy, pxz, pyz, pyx, pzx, pzy, e0, e1, e2, e3, e4, e5] = psi_;
  forPlanes(0, nz, [&](std::size_t k) {
    for (std::size_t j = 0; j < ny; ++j)
      for (std::size_t i = 0; i <= nx; ++i) { // Hx
        const std::size_t n = g.nodeIndex(i, j, k);
        T sum = 0;
        if (aH_[Y][j] != T(0))
          sum +=
              convolve(pxy[n], bH_[Y][j], aH_[Y][j], (ez[g.nodeIndex(i, j + 1, k)] - ez[n]) * invCell_[Y][j]);
        if (aH_[Z][k] != T(0))
          sum -=
              convolve(pxz[n], bH_[Z][k], aH_[Z][k], (ey[g.nodeIndex(i, j, k + 1)] - ey[n]) * invCell_[Z][k]);
        hx[n] -= mu * sum;
      }
  });
  forPlanes(0, nz, [&](std::size_t k) {
    for (std::size_t j = 0; j <= ny; ++j)
      for (std::size_t i = 0; i < nx; ++i) { // Hy
        const std::size_t n = g.nodeIndex(i, j, k);
        T sum = 0;
        if (aH_[Z][k] != T(0))
          sum +=
              convolve(pyz[n], bH_[Z][k], aH_[Z][k], (ex[g.nodeIndex(i, j, k + 1)] - ex[n]) * invCell_[Z][k]);
        if (aH_[X][i] != T(0))
          sum -=
              convolve(pyx[n], bH_[X][i], aH_[X][i], (ez[g.nodeIndex(i + 1, j, k)] - ez[n]) * invCell_[X][i]);
        hy[n] -= mu * sum;
      }
  });
  forPlanes(0, nz + 1, [&](std::size_t k) {
    for (std::size_t j = 0; j < ny; ++j)
      for (std::size_t i = 0; i < nx; ++i) { // Hz
        const std::size_t n = g.nodeIndex(i, j, k);
        T sum = 0;
        if (aH_[X][i] != T(0))
          sum +=
              convolve(pzx[n], bH_[X][i], aH_[X][i], (ey[g.nodeIndex(i + 1, j, k)] - ey[n]) * invCell_[X][i]);
        if (aH_[Y][j] != T(0))
          sum -=
              convolve(pzy[n], bH_[Y][j], aH_[Y][j], (ex[g.nodeIndex(i, j + 1, k)] - ex[n]) * invCell_[Y][j]);
        hz[n] -= mu * sum;
      }
  });
  (void)e0, (void)e1, (void)e2, (void)e3, (void)e4, (void)e5;
}

template <class T> void Solver<T>::applyCpmlE() {
  const Grid& g = grid_;
  const std::size_t nx = g.cells(X), ny = g.cells(Y), nz = g.cells(Z);
  auto& [ex, ey, ez] = e_;
  const auto& [hx, hy, hz] = h_;
  auto& [h0, h1, h2, h3, h4, h5, qxy, qxz, qyz, qyx, qzx, qzy] = psi_;
  forPlanes(1, nz, [&](std::size_t k) {
    for (std::size_t j = 1; j < ny; ++j)
      for (std::size_t i = 0; i < nx; ++i) { // Ex
        const std::size_t n = g.nodeIndex(i, j, k);
        T sum = 0;
        if (aE_[Y][j] != T(0))
          sum +=
              convolve(qxy[n], bE_[Y][j], aE_[Y][j], (hz[n] - hz[g.nodeIndex(i, j - 1, k)]) * invDual_[Y][j]);
        if (aE_[Z][k] != T(0))
          sum -=
              convolve(qxz[n], bE_[Z][k], aE_[Z][k], (hy[n] - hy[g.nodeIndex(i, j, k - 1)]) * invDual_[Z][k]);
        ex[n] += cb_[X][n] * sum;
      }
  });
  forPlanes(1, nz, [&](std::size_t k) {
    for (std::size_t j = 0; j < ny; ++j)
      for (std::size_t i = 1; i < nx; ++i) { // Ey
        const std::size_t n = g.nodeIndex(i, j, k);
        T sum = 0;
        if (aE_[Z][k] != T(0))
          sum +=
              convolve(qyz[n], bE_[Z][k], aE_[Z][k], (hx[n] - hx[g.nodeIndex(i, j, k - 1)]) * invDual_[Z][k]);
        if (aE_[X][i] != T(0))
          sum -=
              convolve(qyx[n], bE_[X][i], aE_[X][i], (hz[n] - hz[g.nodeIndex(i - 1, j, k)]) * invDual_[X][i]);
        ey[n] += cb_[Y][n] * sum;
      }
  });
  forPlanes(0, nz, [&](std::size_t k) {
    for (std::size_t j = 1; j < ny; ++j)
      for (std::size_t i = 1; i < nx; ++i) { // Ez
        const std::size_t n = g.nodeIndex(i, j, k);
        T sum = 0;
        if (aE_[X][i] != T(0))
          sum +=
              convolve(qzx[n], bE_[X][i], aE_[X][i], (hy[n] - hy[g.nodeIndex(i - 1, j, k)]) * invDual_[X][i]);
        if (aE_[Y][j] != T(0))
          sum -=
              convolve(qzy[n], bE_[Y][j], aE_[Y][j], (hx[n] - hx[g.nodeIndex(i, j - 1, k)]) * invDual_[Y][j]);
        ez[n] += cb_[Z][n] * sum;
      }
  });
  (void)h0, (void)h1, (void)h2, (void)h3, (void)h4, (void)h5;
}

template <class T> double Solver<T>::energy() const {
  requireStorage();
  ensureFields();
  // Each sample is weighted by the volume of the cell it belongs to (clamped at the far walls): an
  // approximation, adequate for bounded-versus-diverging checks.
  const Grid& g = grid_;
  double sum = 0;
  for (std::size_t k = 0; k < g.nodes(Z); ++k)
    for (std::size_t j = 0; j < g.nodes(Y); ++j)
      for (std::size_t i = 0; i < g.nodes(X); ++i) {
        const double vol = g.cellSize(X, std::min(i, g.cells(X) - 1)) *
                           g.cellSize(Y, std::min(j, g.cells(Y) - 1)) *
                           g.cellSize(Z, std::min(k, g.cells(Z) - 1));
        const std::size_t n = g.nodeIndex(i, j, k);
        for (int a = 0; a < 3; ++a) {
          sum += 0.5 * kEps0 * double(e_[a][n]) * double(e_[a][n]) * vol;
          sum += 0.5 * kMu0 * double(h_[a][n]) * double(h_[a][n]) * vol;
        }
      }
  return sum;
}

template <class T> std::span<const T> Solver<T>::field(Kind kind, Axis component) const {
  requireStorage();
  ensureFields();
  return kind == Kind::E ? std::span<const T>(e_[component]) : std::span<const T>(h_[component]);
}

namespace {
constexpr std::uint32_t kStateTag = 0x56'4C'4F'53; // "SOLV"
// 2 (2026-12-25): the pole count, the dispersion box and the pole state S of the wideband dielectric model
constexpr std::uint32_t kStateVersion = 2;

// "N poles, box of M nodes at (i, j, k)" or "no poles", for the dispersion mismatch message.
std::string describeDispersion(std::uint64_t poles, const NodeBox& box) {
  if (poles == 0)
    return "no dielectric poles";
  return std::to_string(poles) + " dielectric pole(s) on a box of " + std::to_string(box.nodes()) +
         " nodes at (" + std::to_string(box.lo[0]) + ", " + std::to_string(box.lo[1]) + ", " +
         std::to_string(box.lo[2]) + ")";
}
} // namespace

template <class T> void Solver<T>::saveState(core::ByteWriter& w) const {
  requireStorage();
  ensureFields(); // zeros if never stepped: the format always holds them full size
  ensurePsi();
  ensureDispersionState();
  w.put(kStateTag);
  w.put(kStateVersion);
  w.put<std::uint32_t>(sizeof(T));
  w.put<std::uint64_t>(grid_.nodeCount());
  w.put<std::uint64_t>(ports_.size());
  w.put<std::uint64_t>(cpml_ ? cpmlCells_ : 0);
  const std::uint64_t poles = dispersive_ ? poles_.size() : 0;
  w.put(poles);
  for (const std::size_t v : box_.lo)
    w.put<std::uint64_t>(v);
  for (const std::size_t v : box_.size)
    w.put<std::uint64_t>(v);
  w.put(time_);
  for (const auto& a : e_)
    w.putArray(a);
  for (const auto& a : h_)
    w.putArray(a);
  for (const auto& a : psi_)
    w.putArray(a);
  for (const auto& component : dispS_)
    for (std::size_t p = 0; p < poles; ++p)
      w.putArray(component[p]);
  for (const PortState& p : portState_) {
    w.put(p.vs);
    w.put(p.current);
    w.put(p.inductorCurrent);
  }
}

template <class T> void Solver<T>::restoreState(core::ByteReader& r) {
  requireStorage();
  ensureFields(); // the checkpoint holds them full size
  ensurePsi();
  ensureDispersionState();
  if (r.get<std::uint32_t>() != kStateTag)
    throw core::StateMismatch("the checkpoint's solver state has another format");
  if (const auto version = r.get<std::uint32_t>(); version != kStateVersion)
    throw core::StateMismatch("the checkpoint's solver state has format version " + std::to_string(version) +
                              " and this build reads version " + std::to_string(kStateVersion) +
                              " (a checkpoint is resumed only by the build that wrote it)");
  if (r.get<std::uint32_t>() != sizeof(T))
    throw core::StateMismatch("the checkpoint was written with another field precision");
  if (r.get<std::uint64_t>() != grid_.nodeCount())
    throw core::StateMismatch("the checkpoint was written for a grid of another size");
  if (r.get<std::uint64_t>() != ports_.size())
    throw core::StateMismatch("the checkpoint was written for another number of ports");
  if (r.get<std::uint64_t>() != (cpml_ ? cpmlCells_ : 0))
    throw core::StateMismatch("the checkpoint was written with another number of CPML layers");
  const auto poles = r.get<std::uint64_t>();
  NodeBox box;
  for (std::size_t& v : box.lo)
    v = static_cast<std::size_t>(r.get<std::uint64_t>());
  for (std::size_t& v : box.size)
    v = static_cast<std::size_t>(r.get<std::uint64_t>());
  const std::uint64_t ours = dispersive_ ? poles_.size() : 0;
  if (poles != ours || box != box_)
    throw core::StateMismatch("the checkpoint was written with another dielectric model (" +
                              describeDispersion(poles, box) + ") than this run (" +
                              describeDispersion(ours, box_) + ")");
  time_ = r.get<double>();
  for (auto& a : e_)
    r.getArray(a, a.size());
  for (auto& a : h_)
    r.getArray(a, a.size());
  for (auto& a : psi_)
    r.getArray(a, a.size());
  for (auto& component : dispS_)
    for (std::size_t p = 0; p < poles; ++p)
      r.getArray(component[p], component[p].size());
  for (PortState& p : portState_) {
    p.vs = r.get<double>();
    p.current = r.get<double>();
    p.inductorCurrent = r.get<double>();
  }
}

template class Solver<double>;
template class Solver<float>;

} // namespace fdtd
