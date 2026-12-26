#include "fdtd/device_model.hpp"

#include <algorithm>
#include <cmath>
#include <cstring>
#include <numbers>
#include <stdexcept>

#include "core/units.hpp"

namespace fdtd_gpu {
namespace {
constexpr std::uint32_t kGpuTag = 0x53'55'50'47; // "GPUS"
// 2: passive loads keep no voltage history; 3: the x slab's CPML psi in layer order (shaders/fdtd_step.comp),
// so a format-2 checkpoint would resume with psi scrambled and is refused instead.
constexpr std::uint32_t kGpuVersion = 3;

// The two other axes of derivative axis d, in increasing order (matches the shader).
std::array<std::size_t, 2> otherAxes(std::size_t d) {
  return {d == 0 ? 1u : 0u, d == 2 ? 1u : 2u};
}

// Elements of the CPML slab for derivative axis d: 2 * pml layers across the two other axes' nodes (the
// `slab` of cpml() in shaders/fdtd_step_body.glsl).
std::uint64_t cpmlSlabElements(std::size_t d, const Layout& l) {
  const auto [u, v] = otherAxes(d);
  return 2ULL * l.pml * l.nn[u] * l.nn[v];
}

// Copies `src` into `dst` from float `offset` on.
void copyAt(std::span<float> dst, std::size_t offset, std::span<const float> src) {
  std::ranges::copy(src, dst.begin() + static_cast<std::ptrdiff_t>(offset));
}
} // namespace

// See the header.
Layout layoutOf(const fdtd::Solver<float>& s) {
  const fdtd::Grid& g = s.grid();
  Layout l;
  l.nodes = g.nodeCount();
  l.nn = {g.nodes(fdtd::X), g.nodes(fdtd::Y), g.nodes(fdtd::Z)};
  l.pml = s.cpmlCells();
  for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z})
    l.tableFloats += g.cells(a) + g.nodes(a) + (l.pml ? 2 * (g.cells(a) + g.nodes(a)) : 0);
  if (l.pml) {
    l.psiFloats = 0;
    for (std::size_t d = 0; d < 3; ++d) {
      const auto [u, v] = otherAxes(d);
      l.psiFloats += std::size_t{4} * 2 * l.pml * l.nn[u] * l.nn[v]; // (H + E) * 2 terms * 2*pml layers
    }
  }
  l.portCount = s.ports().size();
  l.portWords = kPortHeader + kPortStride * l.portCount + std::size_t{2} * kMaxStepsPerSubmit * l.portCount;
  l.stepsPerSubmit = static_cast<std::uint32_t>(
      std::clamp<std::size_t>(50'000'000 / std::max<std::size_t>(l.nodes, 1), 1, kMaxStepsPerSubmit));
  return l;
}

// See the header.
std::uint32_t PaletteBuilder::index(float a, float b, bool add) {
  const std::pair<float, float> key{a, b};
  if (haveLast_ && key == lastKey_)
    return lastIndex_;
  auto it = map_.find(key);
  if (it == map_.end()) {
    if (!add)
      throw std::logic_error("GpuSolver: an edge material missing from the palette");
    if (map_.size() == kMaxPalette)
      throw std::runtime_error("more than 256 distinct edge materials; widen the material index");
    it = map_.emplace(key, static_cast<std::uint32_t>(map_.size())).first;
    pairs_.push_back({a, b});
  }
  lastKey_ = key;
  lastIndex_ = it->second;
  haveLast_ = true;
  return lastIndex_;
}

// See the header. Pass 1 numbers the pairs (X, then Y, then Z, by first appearance); pass 2 writes each
// node's word once.
std::vector<std::array<float, 2>> packMaterials(const fdtd::Solver<float>& s, std::span<std::uint32_t> mat) {
  const std::size_t nodes = s.grid().nodeCount();
  const std::array<std::span<const float>, 3> ca{s.ca(fdtd::X), s.ca(fdtd::Y), s.ca(fdtd::Z)};
  const std::array<std::span<const float>, 3> cb{s.cb(fdtd::X), s.cb(fdtd::Y), s.cb(fdtd::Z)};
  PaletteBuilder palette;
  for (std::size_t a = 0; a < 3; ++a)
    for (std::size_t n = 0; n < nodes; ++n)
      palette.index(ca[a][n], cb[a][n], true);
  for (std::size_t n = 0; n < nodes; ++n)
    mat[n] = palette.index(ca[0][n], cb[0][n], false) | (palette.index(ca[1][n], cb[1][n], false) << 8U) |
             (palette.index(ca[2][n], cb[2][n], false) << 16U);
  return palette.pairs();
}

// See the header.
StepParams writeTables(const fdtd::Solver<float>& s, const Layout& layout, std::span<float> tables) {
  const fdtd::Grid& g = s.grid();
  std::array<std::uint32_t, 3> cellOff{}, dualOff{};
  std::size_t off = 0;
  for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z}) {
    cellOff[a] = static_cast<std::uint32_t>(off);
    copyAt(tables, off, s.invCell(a));
    off += g.cells(a);
  }
  for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z}) {
    dualOff[a] = static_cast<std::uint32_t>(off);
    copyAt(tables, off, s.invDual(a));
    off += g.nodes(a);
  }
  StepParams base{static_cast<std::uint32_t>(g.nodes(fdtd::X)),
                  static_cast<std::uint32_t>(g.nodes(fdtd::Y)),
                  static_cast<std::uint32_t>(g.nodes(fdtd::Z)),
                  kPhaseH,
                  static_cast<float>(s.dt() / fdtd::units::kMu0),
                  cellOff[0],
                  cellOff[1],
                  cellOff[2],
                  dualOff[0],
                  dualOff[1],
                  dualOff[2]};
  base.pmlCells = static_cast<std::uint32_t>(layout.pml);
  if (layout.pml) {
    for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z}) {
      base.pmlBH[a] = static_cast<std::uint32_t>(off);
      copyAt(tables, off, s.cpmlBH(a));
      off += g.cells(a);
      base.pmlAH[a] = static_cast<std::uint32_t>(off);
      copyAt(tables, off, s.cpmlAH(a));
      off += g.cells(a);
      base.pmlBE[a] = static_cast<std::uint32_t>(off);
      copyAt(tables, off, s.cpmlBE(a));
      off += g.nodes(a);
      base.pmlAE[a] = static_cast<std::uint32_t>(off);
      copyAt(tables, off, s.cpmlAE(a));
      off += g.nodes(a);
    }
  }
  base.portCount = static_cast<std::uint32_t>(layout.portCount);
  base.maxSteps = kMaxStepsPerSubmit;
  return base;
}

// See the header.
std::vector<double> writePortTable(const fdtd::Solver<float>& s, std::span<float> words) {
  const fdtd::Grid& g = s.grid();
  std::ranges::fill(words, 0.0f);
  std::vector<double> dl;
  for (std::size_t p = 0; p < s.ports().size(); ++p) {
    const fdtd::LumpedPort& port = s.ports()[p];
    const std::array<std::size_t, 3> idx{port.i, port.j, port.k};
    const auto node = static_cast<std::uint32_t>(g.nodeIndex(port.i, port.j, port.k));
    const auto comp = static_cast<std::uint32_t>(port.component);
    float* entry = &words[kPortHeader + kPortStride * p];
    std::memcpy(&entry[kPortNode], &node, 4);
    std::memcpy(&entry[kPortComponent], &comp, 4);
    entry[kPortCoupling] = static_cast<float>(1.0 / (port.resistance * s.portArea(port)));
    const double dlEdge = g.cellSize(port.component, idx[port.component]);
    entry[kPortGain] =
        port.inductance > 0 ? static_cast<float>(s.dt() * dlEdge / (2 * port.inductance)) : 0.0f;
    entry[kPortInvArea] = static_cast<float>(1.0 / s.portArea(port));
    dl.push_back(dlEdge);
  }
  return dl;
}

// See the header.
std::vector<StepParams> stepSequence(const StepParams& base, bool fold, std::size_t pml, std::size_t ports) {
  std::vector<StepParams> seq;
  auto add = [&](std::uint32_t phase) {
    seq.push_back(base);
    seq.back().phase = phase;
  };
  add(kPhaseH);
  if (pml && !fold)
    for (std::uint32_t d = 0; d < 3; ++d)
      add(kPhaseCpmlH + d);
  add(kPhaseE);
  if (pml && !fold)
    for (std::uint32_t d = 0; d < 3; ++d)
      add(kPhaseCpmlE + d);
  if (ports) {
    add(kPhasePorts);
    add(kPhaseCounter);
  }
  return seq;
}

// See the header.
std::uint64_t phaseElements(const StepParams& s, const Layout& layout) {
  if (s.phase == kPhaseH || s.phase == kPhaseE)
    return layout.nodes;
  if (s.phase >= kPhaseCpmlH && s.phase < kPhaseCpmlH + 3)
    return cpmlSlabElements(s.phase - kPhaseCpmlH, layout);
  if (s.phase >= kPhaseCpmlE && s.phase < kPhaseCpmlE + 3)
    return cpmlSlabElements(s.phase - kPhaseCpmlE, layout);
  if (s.phase == kPhasePorts)
    return layout.portCount;
  return 1; // the counter
}

// See the header.
void writeWaveform(const std::vector<fdtd::LumpedPort>& ports, std::uint64_t stepsDone, double dt,
                   std::uint32_t chunk, std::span<float> words, std::vector<std::vector<double>>& portVs) {
  const std::size_t portCount = ports.size();
  std::memset(&words[0], 0, sizeof(std::uint32_t)); // device step counter back to 0
  float* wave = &words[kPortHeader + kPortStride * portCount];
  for (std::uint32_t s = 0; s < chunk; ++s)
    for (std::size_t p = 0; p < portCount; ++p) {
      if (!ports[p].record) { // a passive load: no source, no history
        wave[s * portCount + p] = 0.0f;
        continue;
      }
      const double vs = ports[p].voltage((static_cast<double>(stepsDone + s) + 0.5) * dt);
      wave[s * portCount + p] = static_cast<float>(vs);
      portVs[p].push_back(vs);
    }
}

// See the header.
void readPortLog(const std::vector<fdtd::LumpedPort>& ports, std::uint32_t chunk,
                 std::span<const float> words, std::span<const double> portDl,
                 std::vector<std::vector<double>>& portV) {
  const std::size_t portCount = ports.size();
  const float* log = &words[kPortHeader + kPortStride * portCount + kMaxStepsPerSubmit * portCount];
  for (std::uint32_t s = 0; s < chunk; ++s)
    for (std::size_t p = 0; p < portCount; ++p)
      if (ports[p].record)
        portV[p].push_back(static_cast<double>(log[s * portCount + p]) * portDl[p]);
}

// See the header.
std::vector<std::uint32_t> phasorListWords(const std::vector<fdtd::PhasorChannel>& channels,
                                           std::size_t nodes) {
  std::vector<std::uint32_t> words(2 * channels.size());
  for (std::size_t c = 0; c < channels.size(); ++c) {
    if (channels[c].node >= nodes)
      throw std::out_of_range("phasor channel outside the grid");
    words[2 * c] =
        static_cast<std::uint32_t>((channels[c].kind == fdtd::Kind::E ? 0 : 3) + channels[c].component);
    words[2 * c + 1] = channels[c].node;
  }
  return words;
}

// See the header.
void phasorTrig(std::span<const double> frequencies, std::uint64_t stepsDone, double dt, double weight,
                std::span<float> trig) {
  const std::size_t n = frequencies.size();
  const double tE = static_cast<double>(stepsDone) * dt;
  for (std::size_t k = 0; k < n; ++k)
    for (int kind = 0; kind < 2; ++kind) {
      const double w = 2 * std::numbers::pi * frequencies[k] * (kind == 0 ? tE : tE - 0.5 * dt);
      trig[2 * (kind * n + k)] = static_cast<float>(std::cos(w) * weight);
      trig[2 * (kind * n + k) + 1] = static_cast<float>(std::sin(w) * weight);
    }
}

// See the header.
void writeStateHeader(core::ByteWriter& w, const Layout& layout, std::uint64_t stepsDone) {
  w.put(kGpuTag);
  w.put(kGpuVersion);
  w.put<std::uint64_t>(layout.nodes);
  w.put<std::uint64_t>(layout.portCount);
  w.put<std::uint64_t>(layout.psiFloats);
  w.put<std::uint64_t>(stepsDone);
}

// See the header.
std::uint64_t readStateHeader(core::ByteReader& r, const Layout& layout) {
  if (r.get<std::uint32_t>() != kGpuTag || r.get<std::uint32_t>() != kGpuVersion)
    throw std::runtime_error("the checkpoint's GPU state has another format");
  if (r.get<std::uint64_t>() != layout.nodes)
    throw std::runtime_error("the checkpoint was written for a grid of another size");
  if (r.get<std::uint64_t>() != layout.portCount)
    throw std::runtime_error("the checkpoint was written for another number of ports");
  if (r.get<std::uint64_t>() != layout.psiFloats)
    throw std::runtime_error("the checkpoint was written with another number of CPML layers");
  return r.get<std::uint64_t>();
}

// See the header.
void writePortState(core::ByteWriter& w, std::size_t portCount, std::span<const float> words) {
  for (std::size_t p = 0; p < portCount; ++p) {
    w.put(words[kPortHeader + kPortStride * p + kPortCurrent]); // inductor current
    w.put(words[kPortHeader + kPortStride * p + kPortPrevE]);   // E at the end of the previous step
  }
}

// See the header.
void readPortState(core::ByteReader& r, std::size_t portCount, std::span<float> words) {
  for (std::size_t p = 0; p < portCount; ++p) {
    words[kPortHeader + kPortStride * p + kPortCurrent] = r.get<float>();
    words[kPortHeader + kPortStride * p + kPortPrevE] = r.get<float>();
  }
}

// See the header.
void writeHistories(core::ByteWriter& w, const std::vector<fdtd::LumpedPort>& ports,
                    const std::vector<std::vector<double>>& portV,
                    const std::vector<std::vector<double>>& portVs) {
  for (std::size_t p = 0; p < ports.size(); ++p)
    if (ports[p].record)
      w.putArray(portV[p]);
  for (std::size_t p = 0; p < ports.size(); ++p)
    if (ports[p].record)
      w.putArray(portVs[p]);
}

// See the header.
void readHistories(core::ByteReader& r, const std::vector<fdtd::LumpedPort>& ports, std::uint64_t steps,
                   std::vector<std::vector<double>>& portV, std::vector<std::vector<double>>& portVs) {
  for (std::size_t p = 0; p < ports.size(); ++p)
    if (ports[p].record)
      r.getArray(portV[p], steps);
  for (std::size_t p = 0; p < ports.size(); ++p)
    if (ports[p].record)
      r.getArray(portVs[p], steps);
}

} // namespace fdtd_gpu
