// When a run may end: once the driven port's voltage has died away. Judged over a span of TIME that holds
// several swings of the slowest signal of interest, never over a number of steps: steps shrink with the mesh,
// and 200 of them (the rule until 2026-11-30) were 25 ps on a fine mesh, a sixteenth of a period at 2.45 GHz.
// A run then ended wherever the swing passed through zero, with up to 1 % of S11 still to come, and where
// that was depended on the mesh (docs/trust.md, out/validation/stop-rule). Pure logic, no solver.
#pragma once
#include <algorithm>
#include <cmath>
#include <cstddef>
#include <numbers>
#include <vector>

namespace sim {

// The span the decay is judged over, in periods of the slowest signal of interest. One period would do for
// one resonance; two that beat have a null of the envelope in which the swing is small for longer than that.
inline constexpr double kRingDownPeriods = 3.0;

// The slowest signal of interest: the lowest excited frequency, but not under half the lowest one reported. A
// wide band's excitation reaches down to 0 Hz (its margin is a share of the width), and three periods of
// next to nothing would be longer than any run. Without either, a tenth of the highest.
inline double slowestHz(double excitationMin, double sweepMin, double highest) {
  const double f = std::max(excitationMin, 0.5 * sweepMin);
  return f > 0 ? f : 0.1 * std::max(highest, 0.0);
}

// How long the decay is judged over, seconds; 0 if there is no frequency to judge by.
inline double ringDownSeconds(double slowest) {
  return slowest > 0 ? kRingDownPeriods / slowest : 0.0;
}

// How many chunks of `chunkSeconds` that span is: at least one and at least 200 steps' worth (`minChunks`),
// and never more than a run can have.
inline std::size_t ringDownChunks(double spanSeconds, double chunkSeconds, std::size_t minChunks) {
  const std::size_t least = std::max<std::size_t>(1, minChunks);
  if (!(spanSeconds > 0) || !(chunkSeconds > 0))
    return least;
  return std::max(least, static_cast<std::size_t>(std::ceil(std::min(spanSeconds / chunkSeconds, 1e9))));
}

// The largest of the last `count` values, 0 if there are none: the signal's level now.
inline double recentMax(const std::vector<double>& chunkMax, std::size_t count) {
  if (chunkMax.empty())
    return 0;
  const auto from = chunkMax.end() - static_cast<std::ptrdiff_t>(std::min(count, chunkMax.size()));
  return *std::max_element(from, chunkMax.end());
}

// How many more steps a run cut short by its step limit needed for its stop rule (the window maximum under
// `wanted` of `peak`), judged from how fast that window maximum fell, extrapolated as an exponential. The
// rate is taken over the last quarter of the history past the pulse (at least one window): long enough to
// average a beat, recent enough that the slowest ringing mode sets it (two resonances,
// `tests/cpu/ring_down_test.cpp`). The quarter before is the check that the fall is an exponential: a signal
// settling onto a floor falls ever more slowly, and a straight line through its last stretch promised 1.6
// million more steps to a run that never ends; when the newer rate is under half the older one nothing is
// promised. `firstChunk` is the chunk where the pulse is over. Returns 0 when it cannot be told (less than
// three windows past the pulse, no signal, a level that rose in the older quarter), and -1 when the level no
// longer falls, falls ever more slowly, or would need over 1e9 steps: then more steps do not end the run.
inline double stepsMoreToLevel(const std::vector<double>& chunkMax, std::size_t windowChunks,
                               std::size_t firstChunk, double chunkSteps, double peak, double wanted) {
  const std::size_t n = chunkMax.size(), w = std::max<std::size_t>(windowChunks, 1);
  if (n < firstChunk + 3 * w || !(peak > 0) || !(wanted > 0) || !(chunkSteps > 0))
    return 0;
  const std::size_t base = std::max(w, (n - firstChunk - w) / 4);
  if (n < firstChunk + w + 2 * base)
    return 0;
  const auto windowMax = [&](std::size_t end) { // the largest of the w chunks before `end`
    return *std::max_element(chunkMax.begin() + static_cast<std::ptrdiff_t>(end - w),
                             chunkMax.begin() + static_cast<std::ptrdiff_t>(end));
  };
  const double now = windowMax(n), mid = windowMax(n - base), old = windowMax(n - 2 * base);
  if (!(now > 0))
    return 0;
  if (now < wanted * peak)
    return 0; // already there: nothing more is needed
  const double newer = std::log(mid / now), older = std::log(old / mid);
  const double more = std::log(now / (wanted * peak)) / (newer / static_cast<double>(base)) * chunkSteps;
  if (!(newer > 0) || more > 1e9)
    return -1; // flat, rising, or so slow that no step limit would end it
  if (!(older > 0))
    return 0; // it rose before it fell (a beat longer than the stretch): no rate to trust
  if (newer < 0.5 * older)
    return -1; // falling ever more slowly: settling onto a floor, not dying away
  return more;
}

// How long a run is expected to take, seconds of simulated time: half the pulse, the ring-down to `level`,
// and the span it is judged over. The ring-down is an antenna's with a loaded Q of 18, between the two
// measured under the earlier rule: the patch coupon 3.3 ns a decade (Q 12), TI's inverted F 7 to 11 ns (Q 24
// to 36). Not a bound: a sharper resonance rings for longer.
inline double expectedSeconds(double pulseSeconds, double centerHz, double level, double spanSeconds) {
  constexpr double kLoadedQ = 18.0;
  const double decades = level > 0 && level < 1 ? -std::log10(level) : 0.0;
  const double perDecade = centerHz > 0 ? std::numbers::ln10 * kLoadedQ / (std::numbers::pi * centerHz) : 0.0;
  return std::max(pulseSeconds, 0.5 * pulseSeconds + decades * perDecade) + spanSeconds;
}

// How far a run is, as a fraction of its time. While the pulse is sent and until the signal has fallen by
// half a decade only the expected length is known; after that the rate at which it falls says when it will be
// there. The level is the largest of the last `spanSteps`, so it is the signal's of that long ago.
inline double runProgress(double steps, double pulseSteps, double spanSteps, double levelNow,
                          double levelWanted, double expectedSteps) {
  double total = std::max(expectedSteps, 1.0);
  const double fallen = levelNow > 0 ? -std::log10(levelNow) : 0.0;
  const double half = 0.5 * pulseSteps; // the signal starts to fall when the pulse is at its middle
  if (steps - spanSteps > half && steps > pulseSteps && fallen >= 0.5 && levelWanted > 0 && levelWanted < 1)
    total = half + (steps - spanSteps - half) * std::max(1.0, -std::log10(levelWanted) / fallen) + spanSteps;
  return std::min(steps / std::max(total, steps), 0.99);
}

} // namespace sim
