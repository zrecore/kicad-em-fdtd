#include "app/prepare.hpp"

#include "app/host_memory.hpp"
#include "board/dielectric.hpp"
#include "board/mesh.hpp"
#include "board/refine_suggest.hpp"
#include "board/tolerance.hpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdio>
#include <tuple>

#include "core/units.hpp"
#include "fdtd/grid.hpp"
#include "sim/ring_down.hpp"

namespace app {

namespace {

// Refuses (board::MeshLimit) any cell the mesh is asked for below min_cell_mm, before the mesh is made: the
// refinement boxes of every origin (ports, copper ends, --refine, the window's and the sidecar's narrow-gap
// boxes), the fine air cell and the spacing of fixed lines. A cell of 1e-12 m, 0 or below once made a
// terabyte size field, a division by zero or an endless loop (out/resource-audit-20261228/REPORT.md, 1.2).
void checkSmallestCells(const RunPlan& plan, const std::vector<RefineRegion>& refine,
                        const std::vector<board::FixedLines>& fixedLines, double minCell) {
  auto mm = [](double m) {
    char b[32];
    std::snprintf(b, sizeof b, "%.6g", m * 1e3);
    return std::string(b);
  };
  auto check = [&](double cell, const std::string& what) {
    if (!std::isfinite(cell) || !(cell >= minCell))
      throw board::MeshLimit(what + " asks for a cell of " + mm(cell) + " mm, below the smallest allowed (" +
                             mm(minCell) + " mm, min_cell_mm)");
  };
  for (const RefineRegion& r : refine)
    check(r.box.cell, "a refinement box (" + r.origin + ") at x " + mm(r.box.x0) + " to " + mm(r.box.x1) +
                          " mm, y " + mm(r.box.y0) + " to " + mm(r.box.y1) + " mm");
  if (plan.airNearCell > 0)
    check(plan.airNearCell, "the fine air cell (air_near_cell_mm)");
  for (const board::FixedLines& f : fixedLines)
    for (const auto& [lines, lo, hi] : {std::tuple{&f.xs, f.x0, f.x1}, std::tuple{&f.ys, f.y0, f.y1}}) {
      std::vector<double> inside; // only the lines the box takes (board/voxelize.cpp, applyFixedLines)
      for (double v : *lines)
        if (v >= lo && v <= hi)
          inside.push_back(v);
      std::ranges::sort(inside);
      for (std::size_t i = 1; i < inside.size(); ++i)
        check(inside[i] - inside[i - 1], "a fixed-lines box (--fixed-lines)");
    }
}

} // namespace

BoardFacts boardFacts(const board::Snapshot& s) {
  BoardFacts f;
  for (const board::Layer& l : s.stackup)
    if (!l.copper) {
      f.maxEpsilonR = std::max(f.maxEpsilonR, l.epsilonR);
      f.minDielectricThickness =
          f.minDielectricThickness == 0 ? l.thickness : std::min(f.minDielectricThickness, l.thickness);
    }
  return f;
}

std::string applyCopperThickness(const Settings& settings, board::Snapshot& snapshot) {
  // Copper thickness: what the user typed, else what the board file says, else the profile's. The model keeps
  // copper as a sheet; the feed-line estimate (board::checkFeed) uses the thickness.
  std::size_t firstCu = snapshot.stackup.size(), lastCu = 0;
  for (std::size_t i = 0; i < snapshot.stackup.size(); ++i)
    if (snapshot.stackup[i].copper) {
      firstCu = std::min(firstCu, i);
      lastCu = i;
    }
  std::string copperNote;
  for (std::size_t i = 0; i < snapshot.stackup.size(); ++i) {
    board::Layer& l = snapshot.stackup[i];
    if (!l.copper)
      continue;
    const bool outerLayer = i == firstCu || i == lastCu;
    const char* key = outerLayer ? "copper_outer_um" : "copper_inner_um";
    const double typed = settings.number(key) * 1e-6;
    const bool user = settings.source(key) == Source::User;
    if (typed > 0 && (user || l.thickness == 0))
      l.thickness = typed;
    if (l.thickness > 0) {
      char buf[96];
      std::snprintf(buf, sizeof buf, "%s%s %g um%s", copperNote.empty() ? "" : ", ", l.name.c_str(),
                    l.thickness * 1e6, user && typed > 0 ? " (yours)" : "");
      copperNote += buf;
    }
  }
  if (copperNote.empty())
    return {};
  return "copper thickness " + copperNote +
         (settings.text("copper_model") == "slab"
              ? ": the model fills cells of that thickness (copper model: slab), and so does the feed-line "
                "impedance estimate"
              : ": the model uses zero-thickness sheets (copper model: sheet); the feed-line impedance "
                "estimate "
                "uses the thickness");
}

std::vector<std::string> applyPcbSettings(const Settings& settings, board::Snapshot& snapshot) {
  std::vector<std::string> notes;
  if (snapshot.hasBoardProper) {
    if (settings.text("board_outline") == "whole")
      notes.push_back("board outline: the whole Edge.Cuts as drawn, panel frame included (your setting)");
    else if (board::restrictToBoardProper(snapshot))
      notes.push_back("board outline: the board proper only; the panel frame, its copper and its parts are "
                      "left out (setting 'Board outline' = whole keeps them)");
  }
  const std::string pid = settings.text("pcb_profile");
  const FabProfile* fab = pid == "board" ? nullptr : &settings.catalog().fabProfile(pid);
  std::size_t copperLayers = 0;
  std::vector<board::Layer*> dielectrics; // top to bottom
  for (board::Layer& l : snapshot.stackup) {
    if (l.copper)
      ++copperLayers;
    else
      dielectrics.push_back(&l);
  }
  const bool fits = fab && fab->layers == copperLayers;
  if (fab && !fits)
    notes.push_back("PCB profile '" + fab->name + "' is for " + std::to_string(fab->layers) +
                    " copper layers but the board has " + std::to_string(copperLayers) +
                    ": its values are not applied (values you typed are)");
  if (fits)
    notes.push_back("PCB stackup from '" + fab->name + "' (" + fab->source + ")");
  for (std::size_t i = 0; i < kMaxDielectrics; ++i) {
    const std::string n = std::to_string(i + 1);
    const std::array<const char*, 3> keys{"_thickness_mm", "_epsilon_r", "_loss_tangent"};
    const bool present = i < dielectrics.size();
    std::string changes;
    for (std::size_t k = 0; k < keys.size(); ++k) {
      const std::string key = "diel" + n + keys[k];
      const double v = settings.number(key);
      if (v == 0)
        continue;
      const bool user = settings.source(key) == Source::User;
      if (!user && !fits)
        continue;
      if (!present) {
        if (user)
          notes.push_back("dielectric " + n + " does not exist on this board: " + key + " ignored");
        continue;
      }
      board::Layer& l = *dielectrics[i];
      double& target = k == 0 ? l.thickness : k == 1 ? l.epsilonR : l.lossTangent;
      const double value = k == 0 ? v * 1e-3 : v;
      if (target == value)
        continue;
      char buf[96];
      std::snprintf(buf, sizeof buf, "%s%s %g%s (%s", changes.empty() ? "" : ", ",
                    k == 0   ? "thickness"
                    : k == 1 ? "er"
                             : "tan d",
                    v, k == 0 ? " mm" : "", user ? "your value" : "profile");
      changes += buf;
      if (!user && fab && i < fab->dielectrics.size()) {
        const auto& a = fab->dielectrics[i].assumed;
        const char* name = k == 0 ? "thickness_mm" : k == 1 ? "epsilon_r" : "loss_tangent";
        if (std::find(a.begin(), a.end(), name) != a.end())
          changes += ", not published by the fab: assumed";
      }
      changes += ")";
      target = value;
    }
    if (!changes.empty())
      notes.push_back("dielectric " + n + " (" + dielectrics[i]->name + "): " + changes);
  }
  if (const std::string n = applyCopperThickness(settings, snapshot); !n.empty())
    notes.push_back(n);
  return notes;
}

Prepared prepare(const board::Snapshot& original, const Settings& settings, const board::Selection& selection,
                 const std::vector<board::RefineBox>& extraRefine) {
  board::Snapshot snapshot = original; // the PCB settings edit the stackup of this copy only
  const std::vector<std::string> pcbNotes = applyPcbSettings(settings, snapshot);
  const BoardFacts facts = boardFacts(snapshot);
  Prepared p{makePlan(settings, facts.maxEpsilonR, facts.minDielectricThickness),
             {fdtd::Grid::uniform({1, 1, 1}, {1, 1, 1})},
             {}};
  const RunPlan& plan = p.plan;

  std::vector<board::RefineBox> refine = board::refineAroundPorts(
      snapshot, plan.fineCell, plan.portReach > 0 ? plan.portReach : 2 * plan.coarseCell);
  std::vector<std::string> endNotes;
  const double endCell = settings.number("refine_copper_edges_mm");
  const auto ends = board::suggestCopperEnds(snapshot, selection, endCell > 0 ? endCell : 0.12);
  if (endCell > 0)
    for (const board::RefineSuggestion& g : ends) {
      refine.push_back(g.box);
      endNotes.push_back("refinement (refine_copper_edges_mm): " + g.reason);
    }
  for (const std::string& why : selection.refineNotes) // the window's narrow-gap boxes, on by default
    endNotes.push_back("refinement (fine cells in narrow gaps): " + why);
  if (endCell <= 0 && !ends.empty())
    endNotes.push_back(
        "WARNING: refine_copper_edges_mm is 0 (off), so " + std::to_string(ends.size()) +
        " open copper end(s) of the copper a port feeds use the coarse cell. That is faster and far smaller, "
        "but an open end meshed coarsely reads its resonance low (about 3 percent on a 60 mm patch, "
        "docs/trust.md); "
        "set refine_copper_edges_mm to 0.1 to 0.15 for the accurate result.");
  if (endCell > 0)
    for (const std::string& name : board::portsInPlane(snapshot, selection))
      endNotes.push_back("NOTE: port '" + name +
                         "' lies inside a ground pour (one copper shape covering most of the board), so "
                         "refine_copper_edges_mm found no open copper end to refine for it: an antenna drawn "
                         "into the pour keeps the coarse cell at its edges (add a --refine box there if its "
                         "tips matter).");
  const std::size_t automatic = refine.size(), ported = refine.size() - (endCell > 0 ? ends.size() : 0);
  refine.insert(refine.end(), extraRefine.begin(), extraRefine.end());
  refine.insert(refine.end(), selection.refine.begin(),
                selection.refine.end()); // the user's switched-on boxes
  for (std::size_t n = 0; n < refine.size(); ++n)
    p.refine.push_back({refine[n], n < ported                           ? "port"
                                   : n < automatic                      ? "copper_edge"
                                   : n < automatic + extraRefine.size() ? "extra"
                                                                        : "user"});
  checkSmallestCells(plan, p.refine, selection.fixedLines, settings.number("min_cell_mm") * 1e-3);
  // The absorbing layer sits outside the free space, so the margin is not eaten by it.
  const double shortest =
      fdtd::units::kSpeedOfLight / plan.bandHz[1]; // the wavelength in air at the top of the band
  const board::GridPlan grid{
      .lateralCell = plan.coarseCell,
      .maxDielectricCell = plan.dielectricCell,
      .airMargin = plan.airMargin + static_cast<double>(plan.pmlCells) * plan.coarseCell,
      .airCell = plan.coarseCell,
      .refine = refine,
      .snapToGeometry = true,
      .airNearCell = plan.airNearCell,
      .airNearHeight = plan.airNearHeight,
      .airGrowth = plan.airGrowth,
      .copperSlab = plan.copperSlab,
      .lateralGrowth = plan.lateralGrowth,
      .hardCellLimit = plan.hardCellLimit,
      .checks = {.minExtent = settings.number("check_piece_wavelengths") * shortest,
                 .floatExtent = settings.number("check_float_wavelengths") * shortest,
                 .floatReach = settings.number("check_float_reach_wavelengths") * shortest,
                 .shown = static_cast<std::size_t>(settings.number("check_lines_per_kind"))},
      .fixedLines = selection.fixedLines,
      .maxLinesPerAxis = static_cast<std::size_t>(settings.number("max_lines_per_axis")),
      // host_memory_check = warn lets a model larger than this computer through as well (it swaps)
      .memoryBudgetBytes =
          settings.text("host_memory_check") == "warn" ? 0.0 : static_cast<double>(hostRam().totalBytes)};
  board::Selection withBodies = selection;
  if (withBodies.defaultBody.kind == board::BodyKind::Ignore) { // the settings give the default treatment
    const std::string mode = settings.text("component_bodies");
    withBodies.defaultBody.kind = mode == "dielectric" ? board::BodyKind::Dielectric
                                  : mode == "metal"    ? board::BodyKind::Metal
                                                       : board::BodyKind::Ignore;
    withBodies.defaultBody.epsilonR = settings.number("component_body_eps");
    withBodies.defaultBodyHeight = settings.number("component_body_height_mm") * 1e-3;
  }
  // f0: where the loss tangents become conductivities, the part notes' reference, and the loss note's f0
  const double centreHz = 0.5 * (plan.bandHz[0] + plan.bandHz[1]);
  p.model = board::voxelize(snapshot, withBodies, grid, centreHz);
  p.model.notes.insert(p.model.notes.end(), pcbNotes.begin(), pcbNotes.end());
  p.model.notes.insert(p.model.notes.end(), endNotes.begin(), endNotes.end());
  if (settings.text("dielectric_model") == "wideband") {
    // each lossy dielectric becomes the D-S permittivity through its er and tan d at f0, fitted over the
    // reported sweep (the plan, section 4.2); the loss note below is the constant model's and does not apply
    const auto& constants = settings.catalog().widebandDielectric();
    if (!constants)
      throw board::DielectricRefusal(
          "dielectric_model = wideband needs the wideband_dielectric block of data/fab_profiles.json (the "
          "corner frequencies of its permittivity), which this installation's data file does not have");
    board::applyWidebandDielectric(p.model, plan.sweepHz[0], plan.sweepHz[1], centreHz, constants->lowHz,
                                   constants->highHz);
  } else if (const auto loss =
                 board::dielectricLossNote(p.model, centreHz, plan.sweepHz[0], plan.sweepHz[1])) {
    // the loss is exact only at f0; judged over the reported sweep, where S11 is read (docs/lessons.md 37)
    p.model.notes.push_back(loss->text);
  }
  // each fitted part's tolerance: the model fits it at its nominal value (docs/sanity-checks.md)
  const auto tolNotes = board::partToleranceNotes(
      snapshot, withBodies, centreHz, settings.catalog().toleranceRules(),
      settings.number("part_tolerance_warn_percent") / 100.0, settings.number("port_impedance_ohm"),
      settings.number("part_tolerance_impedance_ratio"),
      static_cast<std::size_t>(settings.number("check_lines_per_kind")), &p.model.fittedParts);
  p.model.notes.insert(p.model.notes.end(), tolNotes.begin(), tolNotes.end());

  // a far field that cannot work is refused here, where the preview screen and the dry run show it, and not
  // in the solver thread
  checkFarField(plan.farField, plan.bandHz, plan.sweepHz, plan.excitationHz);
  p.options.fMinHz = plan.sweepHz[0];
  p.options.fMaxHz = plan.sweepHz[1];
  p.options.excitationMinHz = plan.excitationHz[0];
  p.options.excitationMaxHz = plan.excitationHz[1];
  p.options.points = plan.sweepPoints;
  p.options.cpmlCells = plan.pmlCells;
  p.options.courant = plan.courant;
  p.options.maxSteps = plan.maxSteps;
  p.options.sampleEvery = plan.sampleEvery;
  p.options.decay = plan.decay;
  return p;
}

double hostBytesFor(const Estimate& e, bool gpu, bool unified, CheckpointUse checkpoints) {
  const double run = !gpu ? e.hostCpuBytes : unified ? e.hostGpuUnifiedBytes : e.hostGpuDiscreteBytes;
  switch (checkpoints) {
  case CheckpointUse::Resume:
    return run + (gpu ? e.hostCheckpointGpuBytes : e.hostCheckpointCpuBytes);
  case CheckpointUse::Write: // streamed to the file: a GPU stages one buffer, the CPU nothing
    return run + (gpu ? e.hostCheckpointWriteGpuBytes : 0.0);
  case CheckpointUse::None:
    break;
  }
  return run;
}

HostMemoryVerdict runMemoryVerdict(const Estimate& e, bool gpu, bool unified, CheckpointUse checkpoints,
                                   const HostRam& ram, const Settings& settings) {
  return hostMemoryVerdict(hostBytesFor(e, gpu, unified, checkpoints), ram,
                           settings.text("host_memory_check") == "warn");
}

Estimate estimate(const Prepared& p, bool gpu, double deviceBytes) {
  Estimate e;
  const fdtd::Grid& g = p.model.grid;
  e.cells = g.cellCount();
  e.timeStep = p.options.courant * fdtd::maxStableDt(g);
  for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z})
    e.smallestCell = e.smallestCell == 0 ? g.minCellSize(a) : std::min(e.smallestCell, g.minCellSize(a));
  const double nodes = static_cast<double>(g.nodeCount());
  // 6 float fields + one packed material word per node, plus CPML auxiliary slabs (about 8 N faces).
  double faces = 0;
  const double n = static_cast<double>(p.plan.pmlCells);
  faces += static_cast<double>(g.nodes(fdtd::X) * g.nodes(fdtd::Y) + g.nodes(fdtd::Y) * g.nodes(fdtd::Z) +
                               g.nodes(fdtd::X) * g.nodes(fdtd::Z));
  e.memoryBytes = nodes * 28.0 + 8.0 * n * faces * 4.0;
  // The wideband dielectric's pole state S: 3 components x N poles, a float each, over the box of dispersive
  // edges (the plan, section 4.1: 12 N bytes per box node); none for the constant model (no cell scan then).
  const auto poles = static_cast<double>(p.model.poleHz.size());
  const double boxNodes =
      p.model.poleHz.empty()
          ? 0.0
          : static_cast<double>(fdtd::dispersiveBox(g, p.model.materials, p.model.cellMaterial).nodes());
  const double poleState = 12.0 * poles * boxNodes;
  e.memoryBytes += poleState;
  e.exceedsMemory = deviceBytes > 0 && e.memoryBytes > 0.8 * deviceBytes;
  // Host: E, H, ca, cb are 4 floats x 3 x 4 B = 48 B per node and the 12 CPML psi arrays another 48 B; the
  // material ids are 1 B per cell in the model and again in the solver (fdtd::Solver, sim::buildSolver). A
  // wideband CPU run adds S and d (12 N bytes each per box node) and a flag byte per component.
  const auto cellIds = static_cast<double>(e.cells);
  e.hostCpuBytes =
      nodes * (48.0 + (p.plan.pmlCells ? 48.0 : 0.0)) + 2 * cellIds + 2 * poleState + 3.0 * boxNodes;
  // A GPU run's peak is the later of: the coefficients (24 B per node) and both id copies next to the packed
  // material buffer (4 B per node; on a discrete GPU also its staging copy), or the device buffers and the
  // model's ids once the coefficients are gone (fdtd_vk::GpuSolver with ReleaseHost). A discrete GPU's large
  // buffers keep no host copy (vkcore::Staging::OnDemand), but Windows charges their device memory to the
  // process's commit (measured on the PC), so they still count once there.
  e.hostGpuUnifiedBytes = std::max(nodes * (24.0 + 4.0) + 2 * cellIds, e.memoryBytes + cellIds);
  e.hostGpuDiscreteBytes = std::max(nodes * (24.0 + 8.0) + 2 * cellIds, e.memoryBytes + cellIds);
  // A checkpoint is streamed to the file (app::checkpoint::Store::save): writing one costs a GPU run one
  // staged buffer and a CPU run nothing. Resuming reads the file's state (fields and CPML, no materials) into
  // memory once and frees it when the engine has it, the GPU restoring through one staged buffer at a time:
  // that is the larger term. Before streaming the state was held twice (2 x the state: 11.3 GiB measured for
  // 239 M cells on the PC, out/host-mem-20261213/RESULT.md).
  const double gpuState = e.memoryBytes - 4.0 * nodes, cpmlBuffer = e.memoryBytes - 28.0 * nodes - poleState;
  e.hostCheckpointCpuBytes = nodes * (24.0 + (p.plan.pmlCells ? 48.0 : 0.0)) + poleState;
  e.hostCheckpointGpuBytes = gpuState + std::max(4.0 * nodes, cpmlBuffer);
  e.hostCheckpointWriteGpuBytes = std::max(4.0 * nodes, cpmlBuffer); // the one buffer a write stages
  // as runOnePort has them: an excitation that would start below 0 Hz starts where the sweep does
  const double exMin = p.options.excitationMinHz > 0 ? p.options.excitationMinHz : p.options.fMinHz;
  const double exMax = p.options.excitationMaxHz > 0 ? p.options.excitationMaxHz : p.options.fMaxHz;
  const double pulse = 8.0 * 1.1 / (exMax - exMin);
  const double span = sim::ringDownSeconds(sim::slowestHz(exMin, p.options.fMinHz, exMax));
  const double seconds = sim::expectedSeconds(pulse, 0.5 * (exMin + exMax), p.options.decay, span);
  e.steps = static_cast<std::size_t>(std::min(seconds / e.timeStep, static_cast<double>(p.options.maxSteps)));
  const double cellsPerSecond = gpu ? 7.0e8 : 9.0e7; // measured on the M1 Pro, CPML and one port included
  e.seconds = static_cast<double>(e.cells) * static_cast<double>(e.steps) / cellsPerSecond;
  return e;
}

} // namespace app
