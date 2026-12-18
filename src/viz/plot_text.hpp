// Text and scale helpers for the window's plots and pictures, kept apart from ImGui so they are tested alone:
// a scale bar's length, which axis labels fit side by side, and the readout of one plot point.
#pragma once

#include <cmath>
#include <cstddef>
#include <cstdio>
#include <string>
#include <vector>

namespace viz {

// The longest "nice" length (1, 2 or 5 times a power of ten) that is not above `limit` (> 0, any unit); 0 for
// a limit that is not positive. A scale bar drawn at this length reads as a round number ("5 mm").
inline double niceLength(double limit) {
  if (!(limit > 0) || !std::isfinite(limit))
    return 0;
  const double decade = std::pow(10.0, std::floor(std::log10(limit)));
  for (const double m : {5.0, 2.0, 1.0})
    if (m * decade <= limit * (1 + 1e-12))
      return m * decade;
  return decade;
}

// Which labels can be drawn without touching: centres (left to right) and widths in pixels, at least `gap`
// pixels between two drawn labels. Greedy from the left, so the first label is always kept; a label that
// would touch the last kept one is skipped (a channel name that overlapped its neighbour, 2026-12-17 at 200 %
// text).
inline std::vector<bool> labelsThatFit(const std::vector<float>& centres, const std::vector<float>& widths,
                                       float gap) {
  std::vector<bool> keep(centres.size(), false);
  float rightEdge = 0;
  bool any = false;
  for (std::size_t i = 0; i < centres.size() && i < widths.size(); ++i) {
    const float left = centres[i] - widths[i] / 2;
    if (!any || left >= rightEdge + gap) {
      keep[i] = true;
      rightEdge = centres[i] + widths[i] / 2;
      any = true;
    }
  }
  return keep;
}

// One plot point as shown and spoken: "2.430 GHz, -12.4 dB". `decimals` is for the value.
inline std::string readout(double hz, double value, const char* unit, int decimals) {
  char text[96];
  std::snprintf(text, sizeof text, "%.3f GHz, %.*f %s", hz * 1e-9, decimals, value, unit);
  return text;
}

// One point of the Smith chart or the impedance plot: the input impedance R + jX (ohm) and the VSWR at `hz`.
// `spoken` writes the sign of X as a word ("2.430 GHz, impedance 48.2 minus j3.1 Ω, VSWR 1.07") as the S11
// table's rows do, since a bare sign before "j" is easy to miss when heard; otherwise it is shown as a sign.
inline std::string impedanceReadout(double hz, double r, double x, double vswr, bool spoken) {
  char text[128];
  if (spoken)
    std::snprintf(text, sizeof text, "%.3f GHz, impedance %.1f %s j%.1f Ω, VSWR %.2f", hz * 1e-9, r,
                  x < 0 ? "minus" : "plus", std::abs(x), vswr);
  else
    std::snprintf(text, sizeof text, "%.3f GHz, %.1f %s j%.1f Ω, VSWR %.2f", hz * 1e-9, r, x < 0 ? "−" : "+",
                  std::abs(x), vswr);
  return text;
}

} // namespace viz
