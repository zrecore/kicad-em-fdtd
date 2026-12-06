// What a fitted part's tolerance does to S11, from the one run (docs/PLAN.md, "Part tolerance in the sanity
// checks", stage 2). By reciprocity the first-order change of the driven port's input impedance when the
// admittances of some edges change is dZin = -sum_k (V_k / I_in)^2 dY_k, with V_k each edge's voltage phasor
// and I_in the port's current phasor in the same run. A phasor list of the driven port's edges and every
// fitted part's edges (the engine's own running DFT, on the GPU one kernel) gives V_k; the port current comes
// from the same list and the source sampled at the same times, so the window cancels in the ratio. No extra
// solve; the run's own S11 is untouched (the list only reads fields).
// Not in a checkpointed run: the engine's phasor lists are not part of a checkpoint (sim/engine.hpp), so the
// caller does not attach it there and says so.
#pragma once
#include <complex>
#include <functional>
#include <span>
#include <string>
#include <vector>

#include "board/tolerance.hpp"
#include "board/voxelize.hpp"
#include "fdtd/sparam.hpp"
#include "sim/simulation.hpp"

namespace app {

// dZin = -sum_k (v_k / iIn)^2 dY_k (ohm): the reciprocity estimate. v and dY are the same length.
std::complex<double> reciprocityDeltaZ(std::span<const std::complex<double>> v,
                                       std::span<const std::complex<double>> dY, std::complex<double> iIn);

// The change of an edge's admittance (siemens) when the part's R, L or C (kind 'R', 'L', 'C') grows by a
// relative 1 (dY per unit relative change, so a tolerance delta gives delta times this), at angular frequency
// w (rad/s). The edge's R, L and C are in parallel (fdtd::LumpedPort): R -> R (1 + d) gives -d / R, L -> L
// (1 + d) gives -d / (j w L), C -> C (1 + d) gives +d j w C. Zero for a kind the edge does not have.
std::complex<double> unitDeltaY(const fdtd::LumpedPort& e, char kind, double w);

// The kind of a fitted part's edges: 'R', 'L' or 'C' when exactly one of them is set (a part read by its
// value), else 0 (values the user set, or nothing: no tolerance applies).
char partKind(const board::PortPlan& part);

// One fitted part's effect: dS11 per unit relative change of its value, at every sweep frequency.
struct PartEffect {
  std::string ref;
  char kind = 'R';
  std::vector<std::complex<double>> dS11;
  double held =
      1.0; // the value the model holds over the part's own (board::Model::partStrips; 1: at its value)
};

// The run summary's lines for the effects (docs/sanity-checks.md): per part, its tolerance
// (board::toleranceOf against the value the model fitted) and what the two corners S11 +- delta dS11 do to
// the worst |S11| in the band [bandMinHz, bandMaxHz] and to the frequency of the best match in the sweep,
// with the largest |delta dS11| in the band; then one line for every part at its worst at once (the
// first-order bound |S11| + sum of |delta dS11|). A part's line is a "WARNING:" when a corner lifts the
// band's worst match from at or below -10 dB to above it, or moves the best match out of the band; it says
// the estimate is rough (run the corners) when |delta dS11| passes 0.2. Largest effect first, `shown` part
// lines at most (0: all), then the count of the rest. Parts with no tolerance (values the user set) have no
// line.
std::vector<std::string> partEffectLines(const std::vector<PartEffect>& effects, const board::Snapshot& s,
                                         const board::Selection& sel, const board::ToleranceRules& rules,
                                         const fdtd::SParam1& s11, double bandMinHz, double bandMaxHz,
                                         std::size_t shown);

// The line a run that writes checkpoints gets instead (the phasor list is not part of a checkpoint).
std::string partEffectNotDone();

// The phasor list over the driven port's edges and every fitted part's edges, and the reading after the run.
class PartSensitivity {
public:
  // `model` must outlive this. Parts are the lumped plans of the model whose kind is R, L or C. `pulse` is
  // the run's source waveform (sim::bandPulse with the run's excitation), `frequencies` the sweep's.
  PartSensitivity(const board::Model& model, std::vector<double> frequencies,
                  std::function<double(double)> pulse);
  // True when the model fits no part this applies to: nothing to attach.
  bool empty() const { return parts_.empty(); }
  // Chains onto opt.onSample and opt.onFinish (earlier callbacks run first).
  void attach(sim::RunOptions& opt);
  // After the run: the input impedance the list itself gives (ohm) at frequency index k, for the self-check
  // against the run's S11, and each part's effect.
  std::complex<double> zIn(std::size_t k) const;
  // Each part's dS11 per unit relative change of its value (empty before the run finished).
  std::vector<PartEffect> effects() const;

private:
  // A fitted part in the list: its plan, where its edges' channels start, and its kind.
  struct Part {
    std::size_t plan = 0;  // index in model.ports
    std::size_t first = 0; // its first channel
    char kind = 'R';
  };
  // The driven port's current phasor (A) at frequency index k.
  std::complex<double> portCurrent(std::size_t k) const;
  // A channel's edge voltage phasor (V) at frequency index k.
  std::complex<double> edgeVoltage(std::size_t channel, std::size_t k) const;
  const board::Model& model_;
  std::vector<double> f_;
  std::function<double(double)> pulse_;
  std::vector<fdtd::PhasorChannel> channels_;
  std::vector<double> dl_; // each channel's edge length (m)
  std::vector<Part> parts_;
  std::size_t list_ = 0;
  bool created_ = false;
  std::vector<std::complex<double>> x_;  // the list's phasors after the run, [k * channels + c]
  std::vector<std::complex<double>> vs_; // the source's phasor at the same sample times, per frequency
};

} // namespace app
