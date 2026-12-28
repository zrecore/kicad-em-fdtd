#include "board/dielectric.hpp"

#include <cmath>
#include <cstdio>
#include <string>
#include <utility>
#include <vector>

namespace board {

std::optional<core::DebyeShape> applyWidebandDielectric(Model& m, double sweepLoHz, double sweepHiHz,
                                                        double refHz, double lowHz, double highHz) {
  // which materials fill at least one cell: a lossy material no cell uses needs no poles
  std::vector<bool> used(m.materials.size(), false);
  for (const std::uint8_t id : m.cellMaterial)
    if (id < used.size())
      used[id] = true;
  const auto tanD = [&](std::size_t id) {
    return id < m.materialLossTangent.size() ? m.materialLossTangent[id] : 0.0;
  };
  std::vector<std::size_t> lossy;
  std::vector<std::pair<double, double>> erTanD;
  for (std::size_t id = 0; id < m.materials.size(); ++id)
    if (used[id] && !m.materials[id].pec && tanD(id) > 0) {
      lossy.push_back(id);
      erTanD.emplace_back(m.materials[id].epsR, tanD(id));
    }
  if (lossy.empty()) {
    m.notes.emplace_back(
        "dielectric model wideband: no lossy dielectric in the model (every loss tangent is 0), so "
        "the constant update is used and nothing changes");
    return std::nullopt;
  }
  core::DebyeShape shape = core::fitDebyeShape(sweepLoHz, sweepHiHz, refHz, erTanD, lowHz, highHz);
  for (std::size_t q = 0; q < lossy.size(); ++q) {
    const std::size_t id = lossy[q];
    core::PoleMaterial pm;
    try {
      pm = core::poleMaterial(shape, erTanD[q].first, erTanD[q].second);
    } catch (const std::domain_error& e) {
      const std::string name =
          id < m.materialName.size() ? m.materialName[id] : "material " + std::to_string(id);
      // the fix, named for a user who never chose wideband (it may become the default): the setting, where
      // the window has it, and the command-line form (both surfaces show this one text)
      throw DielectricRefusal(
          name + ": " + e.what() +
          ". To run this board, set dielectric_model (Dielectric model) to constant: in the window "
          "under Settings, group PCB, Show more PCB settings; on the command line --set "
          "dielectric_model=constant. Or check this material's er and tan d");
    }
    fdtd::Material& mat = m.materials[id];
    mat.epsR = pm.epsInf;
    mat.sigma = pm.sigma;
    mat.deltaEps = pm.deltaEps;
  }
  m.poleHz = shape.poleHz;

  const fdtd::NodeBox box = fdtd::dispersiveBox(m.grid, m.materials, m.cellMaterial);
  const auto n = static_cast<double>(shape.poleHz.size()), nodes = static_cast<double>(box.nodes());
  // CPU: the S state and the coefficient d, one float per component and pole, plus a flag byte per component
  // (fdtd::Solver); the same S state on a GPU (phase 3) is 12 N bytes per node (the plan, section 4.1)
  const double cpuBytes = (24.0 * n + 3.0) * nodes;
  std::string poles;
  for (const double f : shape.poleHz) {
    char p[32];
    std::snprintf(p, sizeof p, "%s%.3g", poles.empty() ? "" : ", ", f * 1e-9);
    poles += p;
  }
  char buf[640];
  std::snprintf(
      buf, sizeof buf,
      "dielectric model wideband: each lossy dielectric is a causal Djordjevic-Sarkar permittivity "
      "through its er and tan d at f0 = %.3g GHz (exact there), run as %zu Debye pole%s at %s GHz fitted "
      "over %.3g to %.3g GHz; worst error over that sweep: tan d %.2f %%, er %.3f %%. Dispersive region "
      "%zu nodes (%.1f %% of the grid), about %.3g MB more on the CPU.",
      refHz * 1e-9, shape.poleHz.size(), shape.poleHz.size() == 1 ? "" : "s", poles.c_str(), sweepLoHz * 1e-9,
      sweepHiHz * 1e-9, shape.worstTanD * 100, shape.worstEr * 100, box.nodes(),
      100.0 * nodes / static_cast<double>(m.grid.nodeCount()), cpuBytes * 1e-6);
  m.notes.emplace_back(buf);
  // 5 %: the plan's accuracy target is 2.5 % up to 2 decades and 6.5 % up to 3 (section 7, user decision 4);
  // past 5 % the sweep is about 3 decades wide and the fit is visibly off the D-S curve (lesson 45: a
  // WARNING)
  if (shape.worstTanD > 0.05) {
    std::snprintf(
        buf, sizeof buf,
        "WARNING: dielectric model wideband: the sweep spans %.2f decades and the fitted loss tangent is "
        "off the Djordjevic-Sarkar curve by up to %.1f %% (more than 5 %%); a sweep of two decades or less "
        "fits within 2.5 %%.",
        std::log10(sweepHiHz / sweepLoHz), shape.worstTanD * 100);
    m.notes.emplace_back(buf);
  }
  return shape;
}

} // namespace board
