// Frequency-dependent dielectric loss (docs/PLAN.md, "Defaults and editable attributes"; the approved plan,
// out/dispersion-plan-20261225/PLAN.md, sections 2 and 3). A laminate is given by one (er, tan d) point. Its
// target permittivity is the causal Djordjevic-Sarkar (D-S) curve through that point (docs/PLAN.md
// References 58: DOI verified, not read), whose tan d is almost flat over the band. The solver cannot run a
// logarithm in time, so the curve is fitted by N <= 4 Debye poles shared by every material of the run plus a
// small conductivity (non-negative least squares, Lawson-Hanson, References 62: DOI verified, not read), and
// each pole is advanced by an auxiliary equation in the "S form" derived in the plan (S = P - b E), not taken
// from a paper. SI units throughout: hertz, seconds, S/m; permittivities are relative. Vulkan-free, no I/O.
#pragma once
#include <array>
#include <complex>
#include <cstddef>
#include <span>
#include <utility>
#include <vector>

namespace core {

// The most poles a run uses: the plan's pole rule never asks for more (4 cover 3 decades within 6.5 % in tan
// d).
inline constexpr std::size_t kMaxPoles = 4;

// The D-S shape L(f) = log10((w2 + j w) / (w1 + j w)) with w = 2 pi f and the corners w1, w2 = 2 pi lowHz,
// 2 pi highHz (e^{j w t} convention: Im L < 0 is loss).
std::complex<double> dsShape(double fHz, double lowHz, double highHz);

// The D-S relative permittivity at fHz of a material whose er and tan d are `er`, `tanD` at refHz:
// eps(f) = eps_inf + k L(f), k = er tan d / (-Im L(f_ref)), eps_inf = er - k Re L(f_ref). Exact at refHz.
std::complex<double> djordjevicSarkar(double fHz, double er, double tanD, double refHz, double lowHz,
                                      double highHz);

// Lawson-Hanson non-negative least squares for a small dense problem: the x >= 0 that minimizes |A x - y|, A
// given row-major as rows x cols. The same steps and tolerances as the plan's numpy reference (fit_ls.py), so
// the fit reproduces it. Throws std::invalid_argument on a non-finite entry or mismatched sizes.
std::vector<double> nnls(std::span<const double> a, std::size_t rows, std::size_t cols,
                         std::span<const double> y);

// The plan's pole rule for a sweep [loHz, hiHz] (section 2): D = log10(hi / lo); N = 1 if D < 0.1, 2 if
// D <= 0.6, 3 if D <= 1.3, else 4; the poles log-spaced from lo to hi 10^b with both ends included (N = 1:
// one pole at lo), b = 0.25 if (D + 0.25) / (N - 1) <= 0.8 (pole spacing at most 0.8 decade), else 0. Hz.
std::vector<double> debyePoles(double loHz, double hiHz);

// The fitted shape shared by every material: L(f) ~ c + s / (j w eps0) + sum_p w_p / (1 + j f / f_p), with
// the constant c dropped and w, s scaled so the imaginary part is exact at refHz. A material's poles are
// deltaEps_p = k w_p and its conductivity k s (poleMaterial). worstTanD and worstEr are the largest relative
// errors of tan d and er against each fitted material's own D-S curve over [loHz, hiHz] (400 log-spaced
// points).
struct DebyeShape {
  std::vector<double> poleHz, weight;
  double sigmaPerK = 0;                 // s: S/m per unit k
  double worstTanD = 0, worstEr = 0;    // fractions
  double loHz = 0, hiHz = 0, refHz = 0; // the sweep fitted and the anchor
  double lowHz = 0, highHz = 0;         // the D-S corners
};

// Fits the shape for a sweep [sweepLoHz, sweepHiHz] anchored at refHz (the plan's procedure, fit_shape.py):
// the pole rule, then NNLS at 300 log-spaced frequencies over [lo / 1.5, hi * 1.5] with the imaginary rows
// weighted 1 / |Im L| and the real rows by the most demanding material's k / er; then the anchor. `erTanD`
// lists the run's materials (er, tan d); those with tan d <= 0 are left out. Throws std::invalid_argument on
// a non-positive or inverted band or corners, a non-positive refHz, or no material with tan d > 0.
DebyeShape fitDebyeShape(double sweepLoHz, double sweepHiHz, double refHz,
                         std::span<const std::pair<double, double>> erTanD, double lowHz, double highHz);

// One material in the solver's terms: eps(f) = epsInf + sigma / (j w eps0) + sum_p deltaEps_p / (1 + j f /
// f_p).
struct PoleMaterial {
  double epsInf = 0, sigma = 0; // relative; S/m
  std::array<double, kMaxPoles> deltaEps{};
};

// The material (er, tanD at shape.refHz) on the fitted shape: Re and Im exact at refHz, so with refHz = f0 it
// is today's material at f0. tanD = 0 gives er unchanged and no loss. Throws std::domain_error when epsInf <
// 1 (the vacuum time step would no longer be stable), naming er and tanD.
PoleMaterial poleMaterial(const DebyeShape& shape, double er, double tanD);

// The relative permittivity of a pole material at fHz (the continuous model, not the discrete one).
std::complex<double> poleModel(const DebyeShape& shape, const PoleMaterial& m, double fHz);

// One pole's time-step constants for the S-form update (plan section 3), from its frequency and the time
// step: tau = 1 / (2 pi f_p), h = dt / (2 tau), g = 2 h / (1 + h) (the S decay per step) and bPerDeltaEps =
// eps0 h / (1 + h) (F/m: b = eps0 deltaEps h / (1 + h) for an edge of that deltaEps).
struct PoleStep {
  double h = 0, g = 0, bPerDeltaEps = 0;
};
// The constants above for a pole at poleHz (Hz) and a time step dt (s), in double (the solver casts them).
PoleStep poleStep(double poleHz, double dt);

// The S-form pole update S^{n+1} = S^n + (d E^n - g S^n), in the g form: written as a S + d E the a near 1
// rounds (1e-3 off at the finest step seen in float, the plan's zero_d.txt; 4e-6 in this form, zero_d_g.txt).
// The solver and its test use this one function.
template <class T> inline T advancePole(T s, T eOld, T d, T g) {
  return s + (d * eOld - g * s);
}

} // namespace core
