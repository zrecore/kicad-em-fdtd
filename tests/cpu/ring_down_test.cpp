// BDD scenarios for when a run may end (sim/ring_down.hpp): signals whose true level is known, at time steps
// from coarse to very fine. The rule these replaced (the last 200 steps) fails them.
#include <catch2/catch_test_macros.hpp>
#include <cmath>
#include <functional>
#include <numbers>

#include "sim/ring_down.hpp"

namespace {
constexpr double kPi = std::numbers::pi;
constexpr std::size_t kChunk = 16; // steps per advance, as a run has

// The time at which the rule ends a run of this signal, and the largest |signal| from there on, as a fraction
// of its peak: what is lost. `window` gives the chunks to judge over for a chunk's duration.
struct End {
  double time, lost;
};
// Plays the signal, chunk by chunk, until the rule ends it.
End endOf(const std::function<double(double)>& signal, double dt, double level,
          const std::function<std::size_t(double)>& window) {
  std::vector<double> chunkMax;
  double peak = 0;
  const std::size_t chunks = window(static_cast<double>(kChunk) * dt);
  for (std::size_t n = 0; n < 4'000'000;) {
    double m = 0;
    for (std::size_t k = 0; k < kChunk; ++k, ++n)
      m = std::max(m, std::abs(signal(static_cast<double>(n) * dt)));
    chunkMax.push_back(m);
    peak = std::max(peak, m);
    if (sim::recentMax(chunkMax, chunks) < level * peak) {
      const double t = static_cast<double>(n) * dt;
      double after = 0;
      for (double u = t; u < t + 20e-9; u += 5e-12)
        after = std::max(after, std::abs(signal(u)));
      return {t, after / peak};
    }
  }
  return {-1, 1};
}

// The rule under test, for a run excited from 1.4 GHz up and reported from 1.8 GHz.
std::size_t byPeriods(double chunkSeconds) {
  return sim::ringDownChunks(sim::ringDownSeconds(sim::slowestHz(1.4e9, 1.8e9, 4e9)), chunkSeconds,
                             200 / kChunk);
}
// The rule until 2026-11-30: the last 200 steps, whatever they last.
std::size_t by200Steps(double) {
  return 200 / kChunk;
}
} // namespace

SCENARIO("A run ends when its signal has died away, at whatever time step and phase") {
  for (const double dt : {0.03e-12, 0.07e-12, 0.123e-12, 0.235e-12, 0.5e-12, 1.0e-12})
    for (const double phase : {0.0, 0.7, 1.3, 2.1, 2.9}) {
      GIVEN("a 2.45 GHz swing that falls by 1/e every 1.4 ns, time step " << dt * 1e12 << " ps, phase "
                                                                          << phase) {
        const auto signal = [=](double t) {
          return std::exp(-t / 1.4e-9) * std::cos(2 * kPi * 2.45e9 * t + phase);
        };
        const auto end = endOf(signal, dt, 1e-3, byPeriods);
        THEN("what is left when it ends is at most the level asked for") {
          REQUIRE(end.lost <= 1e-3);
        }
        THEN("it does not go on for more than the span it judges after the level is reached") {
          const double reached = 1.4e-9 * std::log(1e3);
          REQUIRE(end.time < reached + sim::kRingDownPeriods / 1.4e9 + 0.5e-9);
        }
      }
    }
}

SCENARIO("Two modes that beat do not end a run in a null of their beat") {
  for (const double dt : {0.07e-12, 0.123e-12, 0.235e-12})
    for (const double second : {0.5, 0.9, 1.0}) {
      GIVEN("the coupon's two modes, 2.30 and 2.63 GHz, the second " << second << " as strong, time step "
                                                                     << dt * 1e12 << " ps") {
        const auto signal = [=](double t) {
          return std::exp(-t / 1.4e-9) *
                 (std::cos(2 * kPi * 2.30e9 * t) + second * std::cos(2 * kPi * 2.63e9 * t + 0.4));
        };
        THEN("what is left when it ends is at most twice the level asked for") {
          REQUIRE(endOf(signal, dt, 1e-3, byPeriods).lost <= 2e-3);
        }
      }
    }
}

SCENARIO("The time at which a run ends does not depend on the mesh") {
  GIVEN("one and the same signal at time steps from 0.05 to 0.5 ps, as finer and coarser meshes give") {
    const auto signal = [](double t) {
      return std::exp(-t / 1.4e-9) * (std::cos(2 * kPi * 2.30e9 * t) + 0.8 * std::cos(2 * kPi * 2.63e9 * t));
    };
    const auto spread = [&](const std::function<std::size_t(double)>& rule) {
      double first = 1, last = 0;
      for (int k = 0; k < 24; ++k) {
        const double t = endOf(signal, (0.05 + 0.02 * k) * 1e-12, 1e-3, rule).time;
        first = std::min(first, t), last = std::max(last, t);
      }
      return last - first;
    };
    THEN("the ends lie within 0.1 ns of each other") {
      REQUIRE(spread(byPeriods) < 0.1e-9);
    }
    THEN("by the old rule they did not: this test can fail") {
      REQUIRE(spread(by200Steps) > 0.5e-9);
    }
  }
}

SCENARIO("The old rule, the last 200 steps, ends runs with several times the level still to come") {
  GIVEN("the coupon's two modes at the time step of its 0.06 mm mesh") {
    const auto signal = [](double t) {
      return std::exp(-t / 1.4e-9) *
             (std::cos(2 * kPi * 2.30e9 * t) + 0.9 * std::cos(2 * kPi * 2.63e9 * t + 0.4));
    };
    THEN("it loses more than three times what was asked for, and the rule under test does not") {
      REQUIRE(endOf(signal, 0.123e-12, 1e-3, by200Steps).lost > 3e-3);
      REQUIRE(endOf(signal, 0.123e-12, 1e-3, byPeriods).lost <= 2e-3);
    }
  }
}

SCENARIO("A slow signal is judged over its own periods: the span follows the band, at 30 MHz as at 10 GHz") {
  for (const double f : {30e6, 300e6, 900e6, 2.45e9, 10e9}) {
    GIVEN("a swing at " << f * 1e-6 << " MHz that falls by 1/e every 3.5 periods, 1500 steps a period") {
      const auto rule = [=](double chunk) {
        return sim::ringDownChunks(sim::ringDownSeconds(sim::slowestHz(0.7 * f, 0.8 * f, 1.3 * f)), chunk,
                                   12);
      };
      const auto signal = [=](double t) { return std::exp(-t * f / 3.5) * std::cos(2 * kPi * f * t + 0.5); };
      const auto end = endOf(signal, 1 / f / 1500, 1e-3, rule);
      THEN("it ends with at most the level left, and within its span of when the level is reached") {
        REQUIRE(end.lost <= 1e-3);
        REQUIRE(end.time * f < 3.5 * std::log(1e3) + 3.0 / 0.7 + 1);
      }
    }
  }
}

SCENARIO("A band whose excitation reaches down to 0 Hz is judged over a span that fits into a run") {
  GIVEN("excitations that start just above, at and below 0 Hz, reported from 0.55 to 2.76 GHz") {
    THEN("the span is that of half the lowest frequency reported, to the last digit the same for all") {
      for (const double start : {-5e8, -1.0, 0.0, 1e-8, 1.0, 6e5, 1e8})
        REQUIRE(sim::ringDownSeconds(sim::slowestHz(start, 0.55e9, 2.76e9)) == 3.0 / 0.275e9);
    }
    THEN("one that starts above that is judged by it") {
      REQUIRE(sim::slowestHz(1.425e9, 1.836e9, 3.9e9) == 1.425e9);
    }
    THEN("without any frequency there is still a span, and no division by zero") {
      REQUIRE(sim::slowestHz(0, 0, 3e9) == 0.3e9);
      REQUIRE(sim::ringDownSeconds(sim::slowestHz(0, 0, 0)) == 0);
    }
  }
}

SCENARIO(
    "The span in chunks is never empty, never endless, and never shorter than the old rule's 200 steps") {
  GIVEN("odd inputs") {
    THEN("the least is what is asked for, and at least one") {
      REQUIRE(sim::ringDownChunks(0, 1e-12, 0) == 1);
      REQUIRE(sim::ringDownChunks(0, 1e-12, 12) == 12);
      REQUIRE(sim::ringDownChunks(1e-9, 0, 12) == 12);
      REQUIRE(sim::ringDownChunks(1e-12, 1e-9, 12) == 12);
      REQUIRE(sim::recentMax({}, 5) == 0);
      REQUIRE(sim::recentMax({3, 1, 2}, 2) == 2);
      REQUIRE(sim::recentMax({3, 1, 2}, 9) == 3);
    }
    THEN("the span is rounded up to chunks") {
      REQUIRE(sim::ringDownChunks(3e-9, 1e-9, 1) == 3);
      REQUIRE(sim::ringDownChunks(3e-9, 0.9e-9, 1) == 4);
    }
    THEN("a span beyond all reason is a number, not undefined behavior") {
      REQUIRE(sim::ringDownChunks(1e300, 1e-12, 1) == 1'000'000'000);
    }
  }
}

SCENARIO("The estimate of a run's length covers what runs take") {
  GIVEN("the patch coupon: pulse 3.57 ns, center 2.66 GHz, span 2.1 ns") {
    THEN("to 1e-5 it is above the 16 to 18.6 ns measured (and under twice that)") {
      const double t = sim::expectedSeconds(3.57e-9, 2.66e9, 1e-5, 2.1e-9);
      REQUIRE(t > 18.6e-9);
      REQUIRE(t < 2 * 16e-9);
    }
    THEN("and TI's inverted F, pulse 7.19 ns, center 2.45 GHz, span 1.6 ns: not far under the 26 to 36 ns "
         "measured") {
      const double t = sim::expectedSeconds(7.19e-9, 2.45e9, 1e-5, 1.6e-9);
      REQUIRE(t > 26e-9);
      REQUIRE(1.25 * t > 36e-9); // the farm's margin covers the longest
      REQUIRE(t < 1.5 * 36e-9);
    }
    THEN("a stricter level takes longer") {
      REQUIRE(sim::expectedSeconds(3.57e-9, 2.66e9, 1e-6, 2.1e-9) >
              sim::expectedSeconds(3.57e-9, 2.66e9, 1e-5, 2.1e-9) + 3e-9);
    }
  }
  GIVEN("odd inputs") {
    THEN("a run takes at least its pulse and its span") {
      REQUIRE(sim::expectedSeconds(3e-9, 2e9, 0, 1e-9) == 4e-9);
      REQUIRE(sim::expectedSeconds(3e-9, 2e9, 0.9, 1e-9) == 4e-9);
      REQUIRE(sim::expectedSeconds(3e-9, 0, 1e-5, 1e-9) == 4e-9);
    }
  }
}

namespace {
// What play() found: the chunk maxima up to the cut, the peak, and the step the stop rule really ended at.
struct Played {
  std::vector<double> chunkMax;
  double peak = 0;
  std::size_t endStep = 0;
};
// Plays `signal` chunk by chunk as a run does; returns the chunk maxima up to `capSteps` (0: none kept, the
// whole run), the peak, and the step at which the stop rule (window maximum under `level` of the peak) would
// really have ended it, or 0 if it does not within `maxSteps`.
Played play(const std::function<double(double)>& signal, double dt, double level, std::size_t window,
            std::size_t capSteps, std::size_t maxSteps) {
  Played p;
  std::vector<double> all;
  for (std::size_t n = 0; n < maxSteps;) {
    double m = 0;
    for (std::size_t k = 0; k < kChunk; ++k, ++n)
      m = std::max(m, std::abs(signal(static_cast<double>(n) * dt)));
    all.push_back(m);
    p.peak = std::max(p.peak, m);
    if (n <= capSteps)
      p.chunkMax = all;
    if (n > capSteps && sim::recentMax(all, window) < level * p.peak) {
      p.endStep = n;
      break;
    }
  }
  return p;
}
} // namespace

SCENARIO("A run cut short by its step limit says how many more steps its stop rule needs") {
  constexpr double dt = 0.5e-12;
  const std::size_t window = byPeriods(static_cast<double>(kChunk) * dt);
  const std::size_t pulseChunks = 200; // the pulse is over long before the caps below
  for (const double tau : {3e-9, 8e-9}) {
    GIVEN("a 2.45 GHz swing that falls by 1/e every "
          << tau * 1e9 << " ns, stopped at 1e-3 and cut at 60 % of where it ends") {
      const auto signal = [=](double t) { return std::exp(-t / tau) * std::cos(2 * kPi * 2.45e9 * t); };
      const Played whole = play(signal, dt, 1e-3, window, 0, 2'000'000);
      REQUIRE(whole.endStep > 0);
      const std::size_t cap = whole.endStep * 6 / 10 / kChunk * kChunk;
      const Played cut = play(signal, dt, 1e-3, window, cap, 2'000'000);
      WHEN("the steps still needed are projected at the cut") {
        const double more = sim::stepsMoreToLevel(cut.chunkMax, window, pulseChunks, kChunk, cut.peak, 1e-3);
        THEN("the cut plus the projection lands within 3 % of the remaining steps (or two chunks)") {
          const double remaining = static_cast<double>(whole.endStep - cap);
          REQUIRE(more > 0);
          REQUIRE(std::abs(more - remaining) <= std::max(0.03 * remaining, 2.0 * kChunk));
        }
      }
    }
  }
  GIVEN("two resonances, a fast one and a slow one (1/e in 1 ns and 6 ns), cut at 60 %") {
    const auto signal = [](double t) {
      return std::exp(-t / 1e-9) * std::cos(2 * kPi * 2.2e9 * t) +
             0.3 * std::exp(-t / 6e-9) * std::cos(2 * kPi * 2.6e9 * t);
    };
    const Played whole = play(signal, dt, 1e-3, window, 0, 2'000'000);
    const std::size_t cap = whole.endStep * 6 / 10 / kChunk * kChunk;
    const Played cut = play(signal, dt, 1e-3, window, cap, 2'000'000);
    THEN("the slow one sets the rate and the projection is within 10 %") {
      const double more = sim::stepsMoreToLevel(cut.chunkMax, window, pulseChunks, kChunk, cut.peak, 1e-3);
      const double remaining = static_cast<double>(whole.endStep - cap);
      REQUIRE(std::abs(more - remaining) <= 0.1 * remaining);
    }
  }
  GIVEN("a swing that stops falling at 1 % of its peak (a floor the stop level is under)") {
    const auto signal = [](double t) {
      return (std::exp(-t / 2e-9) + 0.01) * std::cos(2 * kPi * 2.45e9 * t);
    };
    const Played cut = play(signal, dt, 1e-3, window, 400'000, 400'000);
    THEN("the projection says it no longer falls (-1): more steps would not end it") {
      REQUIRE(sim::stepsMoreToLevel(cut.chunkMax, window, pulseChunks, kChunk, cut.peak, 1e-3) == -1);
    }
  }
  GIVEN("a swing settling onto a floor of 3e-5, still falling a little toward it (1/e in 1.4 ns)") {
    // the window maximum still falls by a few percent toward the floor: a straight exponential projected
    // 1.6 million more steps for a run that never ends (run_end_test, the floor case)
    const auto signal = [](double t) {
      return std::exp(-t / 1.4e-9) * std::cos(2 * kPi * 2.45e9 * t) + 3e-5 * std::cos(2 * kPi * 9e9 * t);
    };
    const Played cut = play(signal, dt, 1e-5, window, 50'000, 50'000);
    THEN("the slowing fall is seen and nothing is promised (-1)") {
      REQUIRE(sim::stepsMoreToLevel(cut.chunkMax, window, pulseChunks, kChunk, cut.peak, 1e-5) == -1);
    }
  }
  GIVEN("a run cut before its signal has fallen for three windows past the pulse") {
    std::vector<double> chunkMax(pulseChunks + 2 * window, 1.0);
    THEN("nothing is projected (0)") {
      REQUIRE(sim::stepsMoreToLevel(chunkMax, window, pulseChunks, kChunk, 1.0, 1e-3) == 0);
    }
  }
}
