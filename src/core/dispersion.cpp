#include "core/dispersion.hpp"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <limits>
#include <numbers>
#include <stdexcept>
#include <string>

#include "core/units.hpp"

namespace core {
namespace {

using fdtd::units::kEps0;
constexpr double kTwoPi = 2 * std::numbers::pi;

// Least squares min |A x - b| for a column-major rows x cols matrix (cols <= rows) by Householder QR. A
// column whose remaining norm is below 1e-14 of the largest column norm is treated as dependent and gets 0
// (numpy's SVD lstsq gives the minimum-norm solution instead; the fit's columns never reach that, the plan's
// note on the split constant column aside).
std::vector<double> leastSquares(std::vector<double> a, std::size_t rows, std::size_t cols,
                                 std::vector<double> b) {
  double largest = 0;
  for (std::size_t c = 0; c < cols; ++c) {
    double n = 0;
    for (std::size_t r = 0; r < rows; ++r)
      n += a[c * rows + r] * a[c * rows + r];
    largest = std::max(largest, std::sqrt(n));
  }
  std::vector<bool> dependent(cols, false);
  std::vector<double> diag(cols, 0.0);
  for (std::size_t k = 0; k < cols; ++k) {
    double* col = &a[k * rows];
    double norm = 0;
    for (std::size_t r = k; r < rows; ++r)
      norm += col[r] * col[r];
    norm = std::sqrt(norm);
    if (norm <= 1e-14 * largest) {
      dependent[k] = true;
      continue;
    }
    const double alpha = col[k] > 0 ? -norm : norm; // the sign that avoids cancellation
    // v = x - alpha e_k, stored over the column from row k; then H = I - 2 v v^T / (v^T v)
    col[k] -= alpha;
    double vv = 0;
    for (std::size_t r = k; r < rows; ++r)
      vv += col[r] * col[r];
    auto reflect = [&](double* x) {
      double dot = 0;
      for (std::size_t r = k; r < rows; ++r)
        dot += col[r] * x[r];
      const double f = 2 * dot / vv;
      for (std::size_t r = k; r < rows; ++r)
        x[r] -= f * col[r];
    };
    for (std::size_t c = k + 1; c < cols; ++c)
      reflect(&a[c * rows]);
    reflect(b.data());
    diag[k] = alpha;
  }
  std::vector<double> x(cols, 0.0);
  for (std::size_t k = cols; k-- > 0;) {
    if (dependent[k])
      continue;
    double sum = b[k];
    for (std::size_t c = k + 1; c < cols; ++c)
      sum -= a[c * rows + k] * x[c];
    x[k] = sum / diag[k];
  }
  return x;
}

// The Debye term 1 / (1 + j f / f_p).
std::complex<double> debye(double fHz, double poleHz) {
  return 1.0 / std::complex<double>(1.0, fHz / poleHz);
}

// The shape without its constant at fHz: s / (j w eps0) + sum_p w_p / (1 + j f / f_p).
std::complex<double> shapeAt(const std::vector<double>& poles, const std::vector<double>& weights, double s,
                             double fHz) {
  std::complex<double> v = s / std::complex<double>(0.0, kTwoPi * fHz * kEps0);
  for (std::size_t p = 0; p < poles.size(); ++p)
    v += weights[p] * debye(fHz, poles[p]);
  return v;
}

// `count` log-spaced frequencies from lo to hi, both included (numpy's logspace: the last one is hi exactly).
std::vector<double> logSpaced(double lo, double hi, std::size_t count) {
  std::vector<double> f(count);
  const double a = std::log10(lo), b = std::log10(hi);
  for (std::size_t i = 0; i < count; ++i)
    f[i] = std::pow(10.0,
                    count == 1 ? a : a + (b - a) * static_cast<double>(i) / static_cast<double>(count - 1));
  if (count > 1)
    f.back() = std::pow(10.0, b);
  return f;
}

// k of a material on the D-S shape: er tan d / (-Im L(f_ref)).
double dsK(double er, double tanD, double refHz, double lowHz, double highHz) {
  return er * tanD / (-dsShape(refHz, lowHz, highHz).imag());
}

// poleMaterial without its check, for the fit's own error figures (a material the check refuses still has
// errors).
PoleMaterial onShape(const DebyeShape& shape, double er, double tanD) {
  PoleMaterial pm;
  const double k = tanD > 0 ? dsK(er, tanD, shape.refHz, shape.lowHz, shape.highHz) : 0.0;
  pm.epsInf = er - k * shapeAt(shape.poleHz, shape.weight, shape.sigmaPerK, shape.refHz).real();
  pm.sigma = k * shape.sigmaPerK;
  for (std::size_t p = 0; p < shape.weight.size() && p < kMaxPoles; ++p)
    pm.deltaEps[p] = k * shape.weight[p];
  return pm;
}

} // namespace

std::complex<double> dsShape(double fHz, double lowHz, double highHz) {
  const double w = kTwoPi * fHz;
  return std::log10(std::complex<double>(kTwoPi * highHz, w) / std::complex<double>(kTwoPi * lowHz, w));
}

std::complex<double> djordjevicSarkar(double fHz, double er, double tanD, double refHz, double lowHz,
                                      double highHz) {
  const double k = dsK(er, tanD, refHz, lowHz, highHz);
  const double epsInf = er - k * dsShape(refHz, lowHz, highHz).real();
  return epsInf + k * dsShape(fHz, lowHz, highHz);
}

std::vector<double> nnls(std::span<const double> a, std::size_t rows, std::size_t cols,
                         std::span<const double> y) {
  if (a.size() != rows * cols || y.size() != rows || cols == 0)
    throw std::invalid_argument("nnls: the matrix is not rows x cols or y is not rows long");
  if (!std::ranges::all_of(a, [](double v) { return std::isfinite(v); }) ||
      !std::ranges::all_of(y, [](double v) { return std::isfinite(v); }))
    throw std::invalid_argument("nnls: a non-finite entry in the matrix or the right-hand side");
  std::vector<double> x(cols, 0.0), w(cols);
  std::vector<bool> passive(cols, false);
  // w = A^T (y - A x): the gradient of the residual
  auto gradient = [&] {
    std::vector<double> r(y.begin(), y.end());
    for (std::size_t i = 0; i < rows; ++i)
      for (std::size_t c = 0; c < cols; ++c)
        r[i] -= a[i * cols + c] * x[c];
    for (std::size_t c = 0; c < cols; ++c) {
      w[c] = 0;
      for (std::size_t i = 0; i < rows; ++i)
        w[c] += a[i * cols + c] * r[i];
    }
  };
  // the least-squares solution over the passive columns, zero elsewhere
  auto solvePassive = [&] {
    std::vector<std::size_t> idx;
    for (std::size_t c = 0; c < cols; ++c)
      if (passive[c])
        idx.push_back(c);
    std::vector<double> sub(rows * idx.size());
    for (std::size_t q = 0; q < idx.size(); ++q)
      for (std::size_t i = 0; i < rows; ++i)
        sub[q * rows + i] = a[i * cols + idx[q]];
    const std::vector<double> zq =
        leastSquares(std::move(sub), rows, idx.size(), std::vector<double>(y.begin(), y.end()));
    std::vector<double> z(cols, 0.0);
    for (std::size_t q = 0; q < idx.size(); ++q)
      z[idx[q]] = zq[q];
    return z;
  };
  gradient();
  // 500 outer iterations, as the reference; the inner loop removes at least one column per pass
  for (int iter = 0; iter < 500; ++iter) {
    double wMaxAbs = 0, wFreeMax = -std::numeric_limits<double>::infinity();
    std::size_t j = 0;
    bool anyFree = false;
    for (std::size_t c = 0; c < cols; ++c) {
      wMaxAbs = std::max(wMaxAbs, std::abs(w[c]));
      if (!passive[c] && w[c] > wFreeMax) {
        wFreeMax = w[c];
        j = c;
        anyFree = true;
      }
    }
    if (!anyFree || wFreeMax <= 1e-12 * wMaxAbs)
      break;
    passive[j] = true;
    for (std::size_t inner = 0; inner <= cols; ++inner) {
      const std::vector<double> z = solvePassive();
      bool positive = true;
      for (std::size_t c = 0; c < cols; ++c)
        if (passive[c] && !(z[c] > 0))
          positive = false;
      if (positive) {
        x = z;
        break;
      }
      double alpha = std::numeric_limits<double>::infinity();
      for (std::size_t c = 0; c < cols; ++c)
        if (passive[c] && z[c] <= 0)
          alpha = std::min(alpha, x[c] / (x[c] - z[c]));
      for (std::size_t c = 0; c < cols; ++c) {
        x[c] += alpha * (z[c] - x[c]);
        passive[c] = passive[c] && x[c] > 1e-15;
      }
    }
    gradient();
  }
  return x;
}

std::vector<double> debyePoles(double loHz, double hiHz) {
  const double d = std::log10(hiHz / loHz);
  const std::size_t n = d < 0.1 ? 1 : d <= 0.6 ? 2 : d <= 1.3 ? 3 : 4;
  if (n == 1)
    return {loHz};
  const double b = (d + 0.25) / static_cast<double>(n - 1) <= 0.8 ? 0.25 : 0.0;
  return logSpaced(loHz, hiHz * std::pow(10.0, b), n);
}

DebyeShape fitDebyeShape(double sweepLoHz, double sweepHiHz, double refHz,
                         std::span<const std::pair<double, double>> erTanD, double lowHz, double highHz) {
  if (!(sweepLoHz > 0) || !(sweepHiHz > sweepLoHz) || !std::isfinite(sweepHiHz) || !(refHz > 0) ||
      !std::isfinite(refHz) || !(lowHz > 0) || !(highHz > lowHz) || !std::isfinite(highHz))
    throw std::invalid_argument("the dielectric fit needs a positive band with its start below its end, a "
                                "positive anchor and positive corners with the low one below the high one");
  std::vector<std::pair<double, double>> lossy;
  for (const auto& m : erTanD)
    if (m.second > 0)
      lossy.push_back(m);
  if (lossy.empty())
    throw std::invalid_argument("the dielectric fit needs at least one material with a loss tangent above 0");
  DebyeShape shape;
  shape.loHz = sweepLoHz;
  shape.hiHz = sweepHiHz;
  shape.refHz = refHz;
  shape.lowHz = lowHz;
  shape.highHz = highHz;
  shape.poleHz = debyePoles(sweepLoHz, sweepHiHz);
  const std::size_t n = shape.poleHz.size(), cols = 2 + n;
  // the most demanding material's relative er error weighs the real rows: max k / er = tan d / (-Im L(f_ref))
  double kOverEr = 0;
  for (const auto& [er, td] : lossy)
    kOverEr = std::max(kOverEr, dsK(er, td, refHz, lowHz, highHz) / er);
  const std::vector<double> f = logSpaced(sweepLoHz / 1.5, sweepHiHz * 1.5, 300);
  const std::size_t m = f.size(), rows = 2 * m;
  std::vector<double> a(rows * cols, 0.0), y(rows);
  for (std::size_t i = 0; i < m; ++i) {
    const std::complex<double> t = dsShape(f[i], lowHz, highHz);
    const double wr = kOverEr, wi = 1.0 / std::abs(t.imag());
    double* re = &a[i * cols];
    double* im = &a[(m + i) * cols];
    re[0] = wr;                            // the constant: real only
    im[1] = -wi / (kTwoPi * f[i] * kEps0); // 1 / (j w eps0): imaginary only
    for (std::size_t p = 0; p < n; ++p) {
      const std::complex<double> d = debye(f[i], shape.poleHz[p]);
      re[2 + p] = wr * d.real();
      im[2 + p] = wi * d.imag();
    }
    y[i] = wr * t.real();
    y[m + i] = wi * t.imag();
  }
  std::vector<double> scale(cols, 0.0); // column scaling, as the reference: each column's largest magnitude
  for (std::size_t r = 0; r < rows; ++r)
    for (std::size_t c = 0; c < cols; ++c)
      scale[c] = std::max(scale[c], std::abs(a[r * cols + c]));
  for (std::size_t r = 0; r < rows; ++r)
    for (std::size_t c = 0; c < cols; ++c)
      a[r * cols + c] /= scale[c];
  std::vector<double> x = nnls(a, rows, cols, y);
  for (std::size_t c = 0; c < cols; ++c)
    x[c] /= scale[c];
  shape.sigmaPerK = x[1];
  shape.weight.assign(x.begin() + 2, x.end());
  // the anchor: Im of the shape without its constant is Im L at f_ref exactly
  const double anchor = dsShape(refHz, lowHz, highHz).imag() /
                        shapeAt(shape.poleHz, shape.weight, shape.sigmaPerK, refHz).imag();
  shape.sigmaPerK *= anchor;
  for (double& w : shape.weight)
    w *= anchor;
  // the worst errors over the sweep against each material's own D-S curve
  const std::vector<double> judged = logSpaced(sweepLoHz, sweepHiHz, 400);
  for (const auto& [er, td] : lossy) {
    const PoleMaterial pm = onShape(shape, er, td);
    for (double fj : judged) {
      const std::complex<double> mdl = poleModel(shape, pm, fj);
      const std::complex<double> tgt = djordjevicSarkar(fj, er, td, refHz, lowHz, highHz);
      shape.worstTanD =
          std::max(shape.worstTanD, std::abs((mdl.imag() / mdl.real()) / (tgt.imag() / tgt.real()) - 1));
      shape.worstEr = std::max(shape.worstEr, std::abs(mdl.real() / tgt.real() - 1));
    }
  }
  return shape;
}

PoleMaterial poleMaterial(const DebyeShape& shape, double er, double tanD) {
  const PoleMaterial pm = onShape(shape, er, tanD);
  if (!(pm.epsInf >= 1)) {
    char buf[320];
    std::snprintf(buf, sizeof buf,
                  "the wideband dielectric model cannot represent er %g with tan d %g: its high-frequency "
                  "permittivity would be %.3g, below 1, and the time step would not be stable (use the "
                  "constant dielectric model, or check the values)",
                  er, tanD, pm.epsInf);
    throw std::domain_error(buf);
  }
  return pm;
}

std::complex<double> poleModel(const DebyeShape& shape, const PoleMaterial& m, double fHz) {
  std::complex<double> v = m.epsInf + m.sigma / std::complex<double>(0.0, kTwoPi * fHz * kEps0);
  for (std::size_t p = 0; p < shape.poleHz.size() && p < kMaxPoles; ++p)
    v += m.deltaEps[p] * debye(fHz, shape.poleHz[p]);
  return v;
}

PoleStep poleStep(double poleHz, double dt) {
  const double tau = 1.0 / (kTwoPi * poleHz);
  PoleStep s;
  s.h = dt / (2 * tau);
  s.g = 2 * s.h / (1 + s.h);
  s.bPerDeltaEps = kEps0 * s.h / (1 + s.h);
  return s;
}

} // namespace core
