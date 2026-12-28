// BDD scenarios for how a run ends (sim::runOnePort), with an engine that plays a chosen port voltage into
// the real run loop: what the loop makes of it is under test, not a field solution.
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <limits>
#include <numbers>
#include <sstream>

#include "app/results.hpp"
#include "sim/ring_down.hpp"
#include "sim/simulation.hpp"

namespace {
using Signal = std::function<double(double)>;

// An engine without fields: after each step the driven edge has the signal's voltage.
class Player : public sim::Engine {
public:
  // The signal is sampled at the solver's own time step.
  Player(fdtd::Solver<float>& solver, Signal signal) : dt_(solver.dt()), signal_(std::move(signal)) {}
  void advance(std::uint32_t steps) override {
    for (; steps > 0; --steps)
      volts_.push_back(signal_(static_cast<double>(volts_.size()) * dt_));
  }
  const std::vector<double>& edgeVoltage(std::size_t) const override { return volts_; }
  std::span<const float> field(fdtd::Kind, fdtd::Axis) const override { return {}; }
  double time() const override { return static_cast<double>(volts_.size()) * dt_; }
  std::size_t addPhasorList(std::vector<fdtd::PhasorChannel>, std::vector<double>) override { return 0; }
  void accumulate(std::size_t, double) override {}
  std::complex<double> phasor(std::size_t, std::size_t, std::size_t) const override { return {}; }
  void copyPhasors(std::size_t, std::span<float>, std::span<float>) const override {}
  void saveState(core::ByteWriter& w) const override { w.putArray(volts_); }
  void restoreState(core::ByteReader& r) override { r.getArray(volts_); }

private:
  double dt_;
  Signal signal_;
  std::vector<double> volts_;
};

// The smallest model with a port: 8 x 8 x 8 cells, 0.8 mm in all (a time step of 0.18 ps), one driven edge.
board::Model model() {
  board::Model m{.grid = fdtd::Grid::uniform({8, 8, 8}, {0.8e-3, 0.8e-3, 0.8e-3})};
  m.materials = {fdtd::Material{}};
  m.cellMaterial.assign(512, 0);
  board::PortPlan p;
  p.name = "P", p.impedance = 50, p.series = 1, p.parallel = 1;
  board::PortEdge e{};
  e.edge.i = e.edge.j = e.edge.k = 4;
  e.edge.component = fdtd::Z, e.edge.resistance = 50;
  e.strip = 0, e.share = 1, e.sign = 1;
  p.edges = {e};
  m.ports = {p};
  return m;
}

// The coupon's band: swept 1.84 to 3.47 GHz, excited 1.43 to 3.88.
sim::RunOptions options() {
  sim::RunOptions o;
  o.fMinHz = 1.84e9, o.fMaxHz = 3.47e9, o.excitationMinHz = 1.43e9, o.excitationMaxHz = 3.88e9;
  o.points = 3, o.cpmlCells = 0;
  return o;
}

// A run of that model with this port voltage.
sim::RunResult play(const sim::RunOptions& o, const Signal& signal) {
  return sim::runOnePort(model(), o,
                         [&](fdtd::Solver<float>& s) { return std::make_unique<Player>(s, signal); });
}

constexpr double kPi = std::numbers::pi;
// Rises as the pulse does, then rings at f and falls by 1/e every tau.
Signal ringing(double f, double tau, double start = 1.8e-9) {
  return [=](double t) {
    const double u = (t - start) / 0.3e-9;
    return (t < start ? std::exp(-u * u) : std::exp(-(t - start) / tau)) * std::cos(2 * kPi * f * t);
  };
}
// What is left of a signal from a time on, as a fraction of its peak of 1.
double leftAfter(const Signal& s, double t) {
  double most = 0;
  for (double u = t; u < t + 5e-9; u += 2e-12)
    most = std::max(most, std::abs(s(u)));
  return most;
}
} // namespace

SCENARIO("A run ends by itself with at most its level left, and says what is left") {
  GIVEN("an antenna ringing at 2.45 GHz") {
    const auto signal = ringing(2.45e9, 1.4e-9);
    const auto r = play(options(), signal);
    THEN("it is neither cut short nor silent, and nothing is warned of") {
      REQUIRE_FALSE(r.atLimit);
      REQUIRE_FALSE(r.silent);
      REQUIRE(r.progress == 1.0);
      REQUIRE(app::limitWarning(r).empty());
    }
    THEN("what is left is under the default level of 1e-5") {
      REQUIRE(r.level < 1e-5);
      REQUIRE(leftAfter(signal, static_cast<double>(r.steps) * r.dt) < 1e-5);
    }
    THEN("the port was judged for three periods of the lowest EXCITED frequency, and not longer than one "
         "more") {
      const double reached = 1.8e-9 + 1.4e-9 * std::log(1e5);
      const double ended = static_cast<double>(r.steps) * r.dt;
      REQUIRE(ended > reached + 2.8 / 1.43e9);
      REQUIRE(ended < reached + 4.0 / 1.43e9);
    }
  }
}

SCENARIO(
    "The span a run is judged over follows the excitation, or half the sweep where that reaches to 0 Hz") {
  const auto ended = [](double exMin, double fMin) {
    auto o = options();
    o.excitationMinHz = exMin, o.fMinHz = fMin;
    o.decay = 1e-3;
    const auto r = play(o, ringing(1.5e9, 1e-9));
    REQUIRE_FALSE(r.atLimit);
    return static_cast<double>(r.steps) * r.dt - (1.8e-9 + 1e-9 * std::log(1e3));
  };
  GIVEN("a band from 0.65 to 2.4 GHz, whose excitation starts at 0.6 MHz") {
    THEN("a signal gone after 9 ns ends the run within three periods of 0.275 GHz, not after microseconds") {
      REQUIRE(ended(0.6e6, 0.55e9) < 3.4 / 0.275e9);
    }
  }
  GIVEN("excitations from above the sweep's half") {
    THEN("the higher the lowest excited frequency, the shorter the span") {
      REQUIRE(ended(0.5e9, 0.55e9) > ended(1.0e9, 1.1e9) + 2e-9);
      REQUIRE(ended(1.0e9, 1.1e9) > ended(1.5e9, 1.6e9) + 0.5e-9);
    }
  }
  GIVEN("an excitation far below the sweep") {
    THEN("half the sweep's lowest frequency counts") {
      REQUIRE(std::abs(ended(1.0, 1.2e9) - ended(0.6e9, 1.2e9)) < 0.1e-9);
    }
  }
}

SCENARIO("A run that the step limit ends says how many more steps it needed, from the decay it measured") {
  // A high-Q ring (1/e in 8 ns, a loaded Q of about 120 at 2.45 GHz) stopped at 1e-3: three runs cut short
  // where the farm's limit held them, and the warning only said "raise max_steps" (2026-12-22).
  const auto signal = ringing(2.45e9, 8e-9);
  auto whole = options();
  whole.decay = 1e-3;
  const auto ends = play(whole, signal).steps;
  GIVEN("the same run cut at 60 % of the steps it takes") {
    auto o = whole;
    o.maxSteps = ends * 6 / 10;
    const auto r = play(o, signal);
    THEN("the steps it still needed are within 3 % of the true remainder, and the warning says what to set") {
      REQUIRE(r.atLimit);
      const double remaining = static_cast<double>(ends - r.steps);
      REQUIRE(std::abs(r.stepsMore - remaining) <= std::max(0.03 * remaining, 32.0));
      REQUIRE_THAT(app::limitWarning(r),
                   Catch::Matchers::ContainsSubstring("more steps: set max_steps to about"));
    }
  }
  GIVEN("the same run cut by a limit that far_field_max_mb set") {
    auto o = whole;
    o.maxSteps = ends * 6 / 10, o.maxStepsSetting = "far_field_max_mb";
    const auto r = play(o, signal);
    THEN("the warning gives the steps but tells to raise that setting, never a step count for it") {
      REQUIRE(r.stepsMore > 0);
      REQUIRE_THAT(app::limitWarning(r), Catch::Matchers::ContainsSubstring("raise far_field_max_mb"));
      REQUIRE_THAT(app::limitWarning(r), !Catch::Matchers::ContainsSubstring("set far_field_max_mb to"));
    }
  }
}

SCENARIO("A run that the step limit ends says so, with the level its signal was at") {
  GIVEN("a resonator without loss") {
    auto o = options();
    o.maxSteps = 20000;
    const auto r = play(o, [](double t) { return std::cos(2 * kPi * 2.45e9 * t); });
    THEN("it is cut short, at full level") {
      REQUIRE(r.atLimit);
      REQUIRE(r.steps == 20000);
      REQUIRE(r.level > 0.99);
      REQUIRE_THAT(app::limitWarning(r),
                   Catch::Matchers::ContainsSubstring("cut short by the step limit (20000 "
                                                      "steps): the signal was still at 1 of"));
    }
  }
  GIVEN("one that decays to a floor of 3e-5 and stays there") {
    auto o = options();
    o.maxSteps = 160000; // 29 ns: long after it has reached its floor
    const auto r =
        play(o, [](double t) { return ringing(2.45e9, 1.4e-9)(t) + 3e-5 * std::cos(2 * kPi * 9e9 * t); });
    THEN("it is cut short, at about the floor, and the warning names the way out") {
      REQUIRE(r.atLimit);
      REQUIRE(r.level < 4e-5);
      REQUIRE_THAT(app::limitWarning(r), Catch::Matchers::ContainsSubstring("decay_threshold"));
    }
  }
  GIVEN("a run that never ends on its level (0) and is meant to take all its steps") {
    auto o = options();
    o.maxSteps = 640, o.decay = 0;
    THEN("it is not said to be cut short") {
      REQUIRE_FALSE(play(o, ringing(2.45e9, 1.4e-9)).atLimit);
    }
  }
  GIVEN("one whose limit another setting has lowered") {
    auto o = options();
    o.maxSteps = 20000, o.maxStepsSetting = "far_field_max_mb";
    const auto r = play(o, [](double t) { return std::cos(2 * kPi * 2.45e9 * t); });
    THEN("the warning names that setting, and not the step limit's") {
      REQUIRE_THAT(app::limitWarning(r), Catch::Matchers::ContainsSubstring("far_field_max_mb"));
      REQUIRE_THAT(app::limitWarning(r), !Catch::Matchers::ContainsSubstring("max_steps"));
    }
  }
  GIVEN("one that dies away with the very last step there is") {
    const auto signal = ringing(2.45e9, 1.4e-9);
    auto o = options();
    o.maxSteps = play(o, signal).steps;
    THEN("it ended by itself") {
      const auto r = play(o, signal);
      REQUIRE(r.steps == o.maxSteps);
      REQUIRE_FALSE(r.atLimit);
      REQUIRE(app::limitWarning(r).empty());
    }
  }
  GIVEN("one that the user stops") {
    auto o = options();
    o.maxSteps = 20000;
    o.shouldStop = [] { return true; };
    THEN("it is not said to be cut short by the limit") {
      const auto r = play(o, ringing(2.45e9, 1.4e-9));
      REQUIRE_FALSE(r.atLimit);
      REQUIRE(r.stopped);
    }
    THEN("it is said to have been stopped, with the level it was at") {
      REQUIRE_THAT(app::limitWarning(play(o, ringing(2.45e9, 1.4e-9))),
                   Catch::Matchers::ContainsSubstring("cut short when it was stopped"));
    }
  }
  GIVEN("one that the user stops at the last step of its limit") {
    auto o = options();
    o.maxSteps = 16;
    o.shouldStop = [] { return true; };
    THEN("it was stopped, and not ended by the limit") {
      const auto r = play(o, ringing(2.45e9, 1.4e-9));
      REQUIRE((r.stopped && !r.atLimit));
    }
  }
}

SCENARIO("A run that has reached its level is complete, also if it is stopped in the same instant") {
  GIVEN("a run that is asked to stop in the very advance in which it ends by itself") {
    const auto signal = ringing(2.45e9, 1.4e-9);
    const auto whole = play(options(), signal);
    auto o = options();
    std::size_t done = 0;
    o.onProgress = [&](const sim::RunResult& p) { done = p.steps; };
    o.shouldStop = [&] { return done >= whole.steps; };
    const auto r = play(o, signal);
    THEN("it is the complete run, and says so") {
      REQUIRE(r.steps == whole.steps);
      REQUIRE_FALSE(r.stopped);
      REQUIRE(app::limitWarning(r).empty());
    }
  }
}

SCENARIO("A summary says how its run ended, and one that does not say is not called complete") {
  const std::filesystem::path dir = std::filesystem::path(FDTD_TEST_TMP) / "saved_complete";
  std::filesystem::create_directories(dir);
  const auto saved = [&](const std::string& line) {
    std::ofstream(dir / "summary.txt", std::ios::binary) << "board: x\r\n" << line << "\r\nnote: another\r\n";
    return app::savedComplete(dir);
  };
  GIVEN("a run that ended by itself") {
    sim::RunResult r;
    r.level = 9e-6;
    THEN("it is complete") {
      REQUIRE(app::endLine(r) == "ended: complete, with the signal at 9e-06 of its peak");
      REQUIRE(saved(app::endLine(r)) == true);
    }
  }
  GIVEN("runs that were cut short, stopped, or saw nothing") {
    sim::RunResult cut, stopped, silent;
    cut.atLimit = stopped.stopped = silent.silent = true;
    THEN("none is complete") {
      for (const auto& r : {cut, stopped, silent}) {
        REQUIRE(saved(app::endLine(r)) == false);
        REQUIRE(app::savedWarning(dir) == app::limitWarning(r));
      }
    }
  }
  GIVEN("a summary of an earlier build, and none") {
    THEN("it is not known") {
      REQUIRE_FALSE(saved("note: copper is modelled as zero-thickness PEC sheets").has_value());
      REQUIRE_FALSE(app::savedComplete(dir / "nowhere").has_value());
    }
  }
}

SCENARIO("How far a run is, is a fraction of its time") {
  // an antenna that rings as the estimate expects, one for half as long and one for twice as long
  for (const double tau : {0.5e-9, 1.4e-9, 4e-9}) {
    GIVEN("one that falls by 1/e every " + std::to_string(tau * 1e9) + " ns") {
      std::vector<std::pair<double, double>> seen; // time, progress
      auto o = options();
      o.onProgress = [&](const sim::RunResult& p) {
        seen.emplace_back(static_cast<double>(p.steps) * p.dt, p.progress);
      };
      const auto r = play(o, ringing(2.45e9, tau));
      const double total = static_cast<double>(r.steps) * r.dt;
      THEN("from the third quarter on it is right within 0.2, and it never goes back or is done too soon") {
        double before = 0;
        for (const auto& [t, p] : seen) {
          REQUIRE(p >= before);
          before = p;
          if (t > 0.5 * total) {
            INFO("at " << t / total << " of the time it says " << p);
            REQUIRE(std::abs(p - t / total) < 0.2);
          }
          if (t < 0.9 * total)
            REQUIRE(p < 0.99);
        }
        REQUIRE(r.progress == 1.0);
      }
    }
  }
}

SCENARIO("The span a run is judged over is never under the 200 steps of the earlier rule") {
  GIVEN("a band so high that three of its periods are fewer steps than that") {
    auto o = options();
    // three periods of 160 GHz are 19 ps, 200 steps of this model 36 ps
    o.fMinHz = 160e9, o.excitationMinHz = 160e9, o.fMaxHz = 240e9, o.excitationMaxHz = 240e9;
    o.decay = 1e-2, o.maxSteps = 8000;
    const auto pausing = [&](double pause) { // rings, is silent for a while, rings on
      return play(o, [=](double t) {
        return t < 0.4e-9 || t > 0.4e-9 + pause ? std::cos(2 * kPi * 200e9 * t) : 0.0;
      });
    };
    THEN("a pause of 28 ps does not end it, and one of 50 ps does") {
      REQUIRE(pausing(28e-12).atLimit);
      REQUIRE_FALSE(pausing(50e-12).atLimit);
    }
  }
}

SCENARIO("A port that sees nothing ends the run as soon as the pulse is over, and says so") {
  GIVEN("a shorted port") {
    const auto r = play(options(), [](double) { return 0.0; });
    THEN("it takes little more than the pulse, not the million steps of the limit") {
      REQUIRE(r.silent);
      REQUIRE_FALSE(r.atLimit);
      REQUIRE(static_cast<double>(r.steps) * r.dt < 1.1 * 8 * 1.1 / (3.88e9 - 1.43e9));
      REQUIRE_THAT(app::limitWarning(r),
                   Catch::Matchers::ContainsSubstring("the port saw no voltage at all"));
    }
  }
}

SCENARIO("Fields that become infinite are an error, never a result") {
  for (const double bad :
       {std::numeric_limits<double>::quiet_NaN(), std::numeric_limits<double>::infinity()}) {
    GIVEN("a run that becomes " + std::to_string(bad) + " after 4 ns") {
      THEN("it stops with the reason") {
        REQUIRE_THROWS_WITH(
            play(options(), [=](double t) { return t > 4e-9 ? bad : std::cos(2 * kPi * 2.45e9 * t); }),
            Catch::Matchers::ContainsSubstring("unstable"));
      }
    }
  }
}

SCENARIO("A run resumed from any point ends as the uninterrupted one does, also at its last step") {
  const auto same = [](const sim::RunOptions& base, const Signal& signal, std::size_t cut) {
    const auto whole = play(base, signal);
    sim::Checkpoint saved;
    auto first = base;
    first.checkpointDue = [&](std::size_t n) { return n == cut; };
    first.onCheckpoint = [&](const sim::Checkpoint& c) { saved = c.inMemory(); };
    first.shouldStop = [&] { return saved.steps != 0; };
    play(first, signal);
    REQUIRE(saved.steps == cut);
    auto rest = base;
    rest.resume = &saved;
    const auto r = play(rest, signal);
    return r.steps == whole.steps && r.level == whole.level && r.atLimit == whole.atLimit &&
           r.silent == whole.silent && r.portVoltage == whole.portVoltage && r.s.s11 == whole.s.s11 &&
           app::limitWarning(r) == app::limitWarning(whole);
  };
  GIVEN("a run that ends on its level") {
    for (const std::size_t cut : {16u * 100u, 16u * 331u, 16u * 700u})
      THEN("cut at step " + std::to_string(cut) + " it is the same to the bit") {
        REQUIRE(same(options(), ringing(2.45e9, 1.4e-9), cut));
      }
  }
  GIVEN("a run that the step limit ends") {
    auto o = options();
    o.maxSteps = 3200;
    for (const std::size_t cut : {1600u, 3184u, 3200u})
      THEN("cut at step " + std::to_string(cut) + " of 3200 it is the same to the bit") {
        REQUIRE(same(o, [](double t) { return std::cos(2 * kPi * 2.45e9 * t); }, cut));
      }
  }
}

SCENARIO("The warning of a saved run is found again in its summary") {
  const std::filesystem::path dir = std::filesystem::path(FDTD_TEST_TMP) / "saved_warning";
  std::filesystem::create_directories(dir);
  GIVEN("a summary with the warning, with Windows line ends") {
    sim::RunResult r;
    r.atLimit = true, r.steps = 77, r.level = 0.5;
    std::ofstream(dir / "summary.txt", std::ios::binary)
        << "board: x\r\nnote: " << app::limitWarning(r) << "\r\nnote: another\r\n";
    THEN("it comes back as it was") {
      REQUIRE(app::savedWarning(dir) == app::limitWarning(r));
    }
  }
  GIVEN("a summary with other warnings, and no summary") {
    std::ofstream(dir / "summary.txt") << "note: WARNING: refine_copper_edges_mm is 0\n";
    THEN("there is none") {
      REQUIRE(app::savedWarning(dir).empty());
      REQUIRE(app::savedWarning(dir / "nowhere").empty());
    }
  }
  GIVEN("a file that cannot be written") {
    THEN("that is an error and not a file cut off") {
      REQUIRE_THROWS_WITH(app::writeText(dir / "no" / "such" / "board.json", "x"),
                          Catch::Matchers::ContainsSubstring("could not write"));
    }
  }
}

namespace {
// The player of a device that has its own summary lines (as the TinyGPU card sensors do).
class NotingPlayer : public Player {
public:
  using Player::Player;
  std::vector<std::string> deviceNotes() override { return {"card sensors: P-state P0 at the open"}; }
};
} // namespace

SCENARIO("A device's own summary lines reach the run result and the summary writers") {
  GIVEN("a run on a device that reports one line, and one on a device that reports none") {
    const auto signal = ringing(2.6e9, 0.2e-9);
    const sim::RunResult noting = sim::runOnePort(model(), options(), [&](fdtd::Solver<float>& s) {
      return std::make_unique<NotingPlayer>(s, signal);
    });
    const sim::RunResult plain = play(options(), signal);
    THEN("the run result carries exactly the device's line, and none for the plain device") {
      REQUIRE(noting.deviceNotes == std::vector<std::string>{"card sensors: P-state P0 at the open"});
      REQUIRE(plain.deviceNotes.empty());
    }
    THEN("the shared writer puts each line on its own line, and nothing for none") {
      std::ostringstream withLine, without;
      app::writeDeviceNotes(withLine, noting);
      app::writeDeviceNotes(without, plain);
      REQUIRE(withLine.str() == "card sensors: P-state P0 at the open\n");
      REQUIRE(without.str().empty());
    }
  }
}
