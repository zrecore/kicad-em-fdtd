// The wideband dielectric model on a voxelized board (the setting dielectric_model = wideband; the plan,
// out/dispersion-plan-20261225/PLAN.md, section 4.2): every lossy dielectric's single conductivity at f0
// becomes a causal Djordjevic-Sarkar permittivity, run by the solver as N <= 4 Debye poles shared by the
// whole model plus a small conductivity (core/dispersion.hpp). The constant model (the default) never calls
// this.
#pragma once
#include <optional>
#include <stdexcept>

#include "board/voxelize.hpp"
#include "core/dispersion.hpp"

namespace board {

// A model the wideband dielectric cannot represent (a material whose high-frequency permittivity would fall
// below 1, or the data file's constants missing): the run is refused with this message (exit 2 on the command
// line), never run with another model.
struct DielectricRefusal : std::invalid_argument {
  using std::invalid_argument::invalid_argument;
};

// Fits one pole set over the reported sweep [sweepLoHz, sweepHiHz] (Hz) to every lossy dielectric of `m` (a
// non-PEC material with m.materialLossTangent > 0 that fills at least one cell), anchored at refHz (f0, where
// voxelize set today's conductivity, so the model at f0 is unchanged), with the D-S corners lowHz and highHz
// (data/fab_profiles.json). Each such material's epsR becomes its eps_inf, its sigma the fitted conductivity
// and its deltaEps the pole weights; m.poleHz gets the poles; lossless materials are left as they are. Adds
// one note (poles, fit error, the dispersive box and its memory) and a WARNING when the fitted tan d is off
// by more than 5 % (a sweep of about 3 decades); with no lossy dielectric adds a plain note and changes
// nothing. Returns the shape, or nothing when there was no lossy dielectric. Throws DielectricRefusal naming
// the material and the fix (dielectric_model = constant: where the window has it and the command-line form)
// when one cannot be represented, std::invalid_argument on a bad band.
std::optional<core::DebyeShape> applyWidebandDielectric(Model& m, double sweepLoHz, double sweepHiHz,
                                                        double refHz, double lowHz, double highHz);

} // namespace board
