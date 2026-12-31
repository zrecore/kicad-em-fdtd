// BDD scenarios for the card guard's side in the solver (docs/tinygpu.md, "Card guard"): a device's alarm at
// a quiet point between advances (sim::runOnePort), the exit status and the integer marker line a farm reads
// (docs/lessons.md 63), and the one text every alarm path shows. The device here is the CPU engine wrapped in
// a stand-in that raises the alarms a TinyGPU helper would; no card, no helper.
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>
#include <filesystem>
#include <fstream>
#include <memory>
#include <nlohmann/json.hpp>
#include <optional>
#include <string>
#include <vector>

#include "../checkpoint_model.hpp"
#include "app/card_guard.hpp"
#include "app/cli_json.hpp"
#include "app/exit_codes.hpp"
#include "app/paths.hpp"
#include "app/sweep.hpp"
#include "sim/simulation.hpp"

using Catch::Matchers::ContainsSubstring;
using Catch::Matchers::StartsWith;

namespace {

// The CPU engine, raising `alarm` once after the advance that reaches step `atStep` (as the TinyGPU engine
// does when a STEP reply carries the card guard's words).
class AlarmingEngine : public sim::Engine {
public:
  // Wraps `inner`; raises `alarm` once the engine has advanced to `atStep` steps.
  AlarmingEngine(std::unique_ptr<sim::Engine> inner, sim::DeviceAlarm alarm, std::size_t atStep)
      : inner_(std::move(inner)), alarm_(alarm), atStep_(atStep) {}
  // The inner engine's advance, then the alarm when its step comes.
  void advance(std::uint32_t steps) override {
    inner_->advance(steps);
    done_ += steps;
    if (!raised_ && done_ >= atStep_) {
      raised_ = true;
      pending_.push_back(alarm_);
    }
  }
  // The alarms raised since the last call (each once).
  std::vector<sim::DeviceAlarm> takeDeviceAlarms() override { return std::exchange(pending_, {}); }
  // The device's end-of-run notes; with `atNotes`, the alarm comes here instead (a STOP the helper found
  // after the run's last advance and reports with its SENSORS reply).
  std::vector<std::string> deviceNotes() override {
    if (atNotes && !raised_) {
      raised_ = true;
      pending_.push_back(alarm_);
    }
    return {};
  }
  bool atNotes = false;
  // The inner engine's port-edge voltages.
  const std::vector<double>& edgeVoltage(std::size_t edge) const override {
    return inner_->edgeVoltage(edge);
  }
  // The inner engine's field.
  std::span<const float> field(fdtd::Kind kind, fdtd::Axis component) const override {
    return inner_->field(kind, component);
  }
  // The inner engine's time of E (s).
  double time() const override { return inner_->time(); }
  // The inner engine's phasor list.
  std::size_t addPhasorList(std::vector<fdtd::PhasorChannel> channels,
                            std::vector<double> frequenciesHz) override {
    return inner_->addPhasorList(std::move(channels), std::move(frequenciesHz));
  }
  // The inner engine's accumulation.
  void accumulate(std::size_t list, double weight) override { inner_->accumulate(list, weight); }
  // The inner engine's phasor.
  std::complex<double> phasor(std::size_t list, std::size_t frequency, std::size_t channel) const override {
    return inner_->phasor(list, frequency, channel);
  }
  // The inner engine's phasors, copied.
  void copyPhasors(std::size_t list, std::span<float> re, std::span<float> im) const override {
    inner_->copyPhasors(list, re, im);
  }
  // The inner engine's state, for a checkpoint.
  void saveState(core::ByteWriter& w) const override { inner_->saveState(w); }
  // The inner engine's state, back from a checkpoint.
  void restoreState(core::ByteReader& r) override { inner_->restoreState(r); }

private:
  std::unique_ptr<sim::Engine> inner_;
  sim::DeviceAlarm alarm_;
  std::size_t atStep_, done_ = 0;
  bool raised_ = false;
  std::vector<sim::DeviceAlarm> pending_;
};

// A factory for AlarmingEngine around the CPU engine.
sim::EngineFactory alarming(sim::DeviceAlarm alarm, std::size_t atStep) {
  return [=](fdtd::Solver<float>& s) -> std::unique_ptr<sim::Engine> {
    return std::make_unique<AlarmingEngine>(sim::makeCpuEngine(s), alarm, atStep);
  };
}

// A STOP by `rule` with the given readings in tenths (absent: not read).
sim::DeviceAlarm stopAlarm(int rule, std::optional<int> watts, std::optional<int> degc) {
  sim::DeviceAlarm a;
  a.rule = rule;
  a.stop = true;
  a.wattsX10 = watts;
  a.degcX10 = degc;
  return a;
}

} // namespace

SCENARIO("A card guard STOP writes a checkpoint at the next quiet point and ends the run with no result",
         "[card_guard]") {
  GIVEN("a run that writes checkpoints, on a device that raises a STOP (R2, 88.0 degC) after step 48") {
    const auto model = checkpoint_test::loadModel();
    sim::RunOptions opt = checkpoint_test::options();
    sim::Checkpoint saved;
    bool finished = false;
    std::vector<sim::DeviceAlarm> seen;
    opt.onFinish = [&](sim::Engine&) { finished = true; };
    opt.checkpointDue = [](std::size_t) { return false; };
    opt.onCheckpoint = [&](const sim::Checkpoint& cp) { saved = cp.inMemory(); };
    opt.onDeviceAlarm = [&](const sim::DeviceAlarm& a) { seen.push_back(a); };
    WHEN("it runs") {
      const auto r = sim::runOnePort(model, opt, alarming(stopAlarm(2, std::nullopt, 880), 48));
      THEN("it stopped at step 48 exactly, with a checkpoint of step 48, the alarm, no S11 and no onFinish") {
        REQUIRE(r.deviceStop.has_value());
        REQUIRE(r.deviceStop->rule == 2);
        REQUIRE(r.deviceStop->degcX10 == 880);
        REQUIRE(r.steps == 48);
        REQUIRE(saved.steps == 48);
        REQUIRE(r.s.s11.empty());
        REQUIRE_FALSE(r.paused);
        REQUIRE_FALSE(finished);
      }
      AND_THEN("the alarm was passed on once, as it came") {
        REQUIRE(seen.size() == 1);
        REQUIRE(seen[0].stop);
      }
    }
  }
}

SCENARIO(
    "A card guard STOP whose checkpoint cannot be written still ends the run with the alarm and the reason",
    "[card_guard]") {
  GIVEN("a run whose checkpoint store fails (a full disk), on a device that raises a STOP after step 48") {
    const auto model = checkpoint_test::loadModel();
    sim::RunOptions opt = checkpoint_test::options();
    opt.onCheckpoint = [](const sim::Checkpoint&) { throw std::runtime_error("No space left on device"); };
    WHEN("it runs") {
      const auto r = sim::runOnePort(model, opt, alarming(stopAlarm(2, std::nullopt, 880), 48));
      THEN("it ends with the STOP, says why the checkpoint failed, and has no S11") {
        REQUIRE(r.deviceStop.has_value());
        REQUIRE(r.deviceStop->rule == 2);
        REQUIRE_THAT(r.deviceStopCheckpointError, ContainsSubstring("No space left on device"));
        REQUIRE(r.s.s11.empty());
      }
    }
  }
}

SCENARIO("A card guard STOP pending when a run pauses ends it as a card guard stop, keeping the pause's "
         "checkpoint",
         "[card_guard]") {
  // the 2026-12-30 re-review: a STOP the helper raised during the pause's own SAVE (or a request after the
  // last STEP) was only logged and the run exited 75, so a farm would pause the job without standing the card
  // down
  GIVEN("a run asked to pause at step 320, on a device whose STOP comes only with its notes") {
    const auto model = checkpoint_test::loadModel();
    sim::RunOptions opt = checkpoint_test::options();
    std::vector<std::size_t> saves;
    opt.onCheckpoint = [&](const sim::Checkpoint& cp) { saves.push_back(cp.steps); };
    std::size_t asked = 0;
    opt.pauseRequested = [&] { return ++asked * 16 >= 320; };
    const sim::EngineFactory factory = [](fdtd::Solver<float>& s) -> std::unique_ptr<sim::Engine> {
      auto e = std::make_unique<AlarmingEngine>(sim::makeCpuEngine(s), stopAlarm(2, std::nullopt, 900),
                                                std::size_t(-1));
      e->atNotes = true;
      return e;
    };
    WHEN("it runs") {
      const auto r = sim::runOnePort(model, opt, factory);
      THEN("it ends with the STOP, not as paused, and the pause's checkpoint is the one written") {
        REQUIRE(r.deviceStop.has_value());
        REQUIRE(r.deviceStop->rule == 2);
        REQUIRE_FALSE(r.paused);
        REQUIRE(r.deviceStopCheckpointError.empty());
        REQUIRE(saves.size() == 1);
        REQUIRE(saves[0] == r.steps);
        REQUIRE(r.steps < 640);
        REQUIRE(r.s.s11.empty());
      }
    }
  }
  GIVEN("a run asked to pause on a device with no alarm") {
    const auto model = checkpoint_test::loadModel();
    sim::RunOptions opt = checkpoint_test::options();
    opt.onCheckpoint = [](const sim::Checkpoint&) {};
    opt.pauseRequested = [] { return true; };
    WHEN("it runs") {
      const auto r = sim::runOnePort(model, opt, alarming(stopAlarm(2, std::nullopt, 900), std::size_t(-1)));
      THEN("it pauses as before") {
        REQUIRE(r.paused);
        REQUIRE_FALSE(r.deviceStop.has_value());
      }
    }
  }
}

SCENARIO("A card guard STOP the device reports only in its end-of-run notes still stops the run",
         "[card_guard]") {
  GIVEN("a run whose device's STOP comes with its end-of-run notes (found after the last advance)") {
    const auto model = checkpoint_test::loadModel();
    sim::RunOptions opt = checkpoint_test::options();
    sim::Checkpoint saved;
    opt.onCheckpoint = [&](const sim::Checkpoint& cp) { saved = cp.inMemory(); };
    const sim::EngineFactory factory = [](fdtd::Solver<float>& s) -> std::unique_ptr<sim::Engine> {
      auto e = std::make_unique<AlarmingEngine>(sim::makeCpuEngine(s), stopAlarm(2, std::nullopt, 900),
                                                std::size_t(-1));
      e->atNotes = true;
      return e;
    };
    WHEN("it runs") {
      const auto r = sim::runOnePort(model, opt, factory);
      THEN("it ends with the STOP and a checkpoint of its last step, not with an S11") {
        REQUIRE(r.deviceStop.has_value());
        REQUIRE(r.steps == 640);
        REQUIRE(saved.steps == 640);
        REQUIRE(r.s.s11.empty());
      }
    }
  }
}

SCENARIO(
    "A refusal before the card was opened says what to set up, first, and not to switch the enclosure off",
    "[card_guard]") {
  GIVEN("an R4 refusal of card 746710de2c05cccc before it was opened (its record has no sensor switch)") {
    sim::DeviceAlarm a = stopAlarm(4, std::nullopt, std::nullopt);
    a.beforeOpen = true;
    const std::string text = app::cardGuardText(a, "746710de2c05cccc");
    THEN("the setup command comes first, within the farm's 200 characters, and no switch-off advice") {
      REQUIRE_THAT(text, StartsWith("CARD GUARD REFUSED (R4) before the card was opened: run "
                                    "scripts/tinygpu/setup.sh --card 746710de2c05cccc --override "
                                    "card_temp_control=on"));
      REQUIRE(text.find("card_temp_control=on") < 200);
      REQUIRE_THAT(text, !ContainsSubstring("switch the enclosure OFF"));
      REQUIRE_THAT(text, ContainsSubstring("guard_unwatched"));
      REQUIRE(text.find("guard_unwatched") > text.find("card_temp_control"));
    }
    AND_THEN("its marker says so as an integer") {
      REQUIRE(app::cardGuardMarker(a) == "emfdtd card-guard: rule=R4 before_open=1");
    }
  }
  GIVEN("an R4 refusal of an Ada card (the page hint: its sensor switch is card_power_page)") {
    sim::DeviceAlarm a = stopAlarm(4, std::nullopt, std::nullopt);
    a.beforeOpen = true;
    a.pageHint = true;
    THEN("the setup command names card_power_page, the full guard on that card") {
      REQUIRE_THAT(
          app::cardGuardText(a, "746710de2803dddd"),
          StartsWith("CARD GUARD REFUSED (R4) before the card was opened: run scripts/tinygpu/setup.sh "
                     "--card 746710de2803dddd --override card_power_page=on"));
    }
  }
  GIVEN("an R0 refusal before the card was opened (no data for its model)") {
    sim::DeviceAlarm a = stopAlarm(0, std::nullopt, std::nullopt);
    a.beforeOpen = true;
    THEN("it says to add the model to data/card_guard.json") {
      REQUIRE_THAT(app::cardGuardText(a, ""),
                   ContainsSubstring("add the card's model to data/card_guard.json"));
      REQUIRE_THAT(app::cardGuardText(a, ""), !ContainsSubstring("switch the enclosure OFF"));
    }
  }
  GIVEN("an R0 refusal because the data file failed its validation") {
    sim::DeviceAlarm a = stopAlarm(0, std::nullopt, std::nullopt);
    a.beforeOpen = true;
    a.fixData = true;
    THEN("it says to fix data/card_guard.json, first, and not to add a model") {
      REQUIRE_THAT(
          app::cardGuardText(a, ""),
          StartsWith("CARD GUARD REFUSED (R0) before the card was opened: fix data/card_guard.json"));
      REQUIRE_THAT(app::cardGuardText(a, ""), !ContainsSubstring("add the card's model"));
    }
  }
  GIVEN("an R0 refusal because no data file was given") {
    sim::DeviceAlarm a = stopAlarm(0, std::nullopt, std::nullopt);
    a.beforeOpen = true;
    a.reinstall = true;
    THEN("it says to reinstall emfdtd, first") {
      REQUIRE_THAT(app::cardGuardText(a, ""),
                   StartsWith("CARD GUARD REFUSED (R0) before the card was opened: reinstall emfdtd"));
    }
  }
}

SCENARIO("A card guard STOP without a checkpoint folder still ends the run at once, with no result",
         "[card_guard]") {
  GIVEN("a run that writes no checkpoints, on a device that raises a STOP (R1) after step 32") {
    const auto model = checkpoint_test::loadModel();
    sim::RunOptions opt = checkpoint_test::options();
    WHEN("it runs") {
      const auto r = sim::runOnePort(model, opt, alarming(stopAlarm(1, 3412, 671), 32));
      THEN("it stopped at step 32 with the alarm and no S11") {
        REQUIRE(r.deviceStop.has_value());
        REQUIRE(r.deviceStop->rule == 1);
        REQUIRE(r.steps == 32);
        REQUIRE(r.s.s11.empty());
      }
    }
  }
}

SCENARIO(
    "A card guard STOP in the chunk that ends the run wins: the run stops with its checkpoint, no result",
    "[card_guard]") {
  GIVEN("a 640-step run whose device raises a STOP after its last chunk") {
    const auto model = checkpoint_test::loadModel();
    sim::RunOptions opt = checkpoint_test::options();
    sim::Checkpoint saved;
    opt.onCheckpoint = [&](const sim::Checkpoint& cp) { saved = cp.inMemory(); };
    WHEN("it runs") {
      const auto r = sim::runOnePort(model, opt, alarming(stopAlarm(4, std::nullopt, std::nullopt), 640));
      THEN("the stop is reported with a checkpoint of step 640, not a finished run") {
        REQUIRE(r.deviceStop.has_value());
        REQUIRE(r.steps == 640);
        REQUIRE(saved.steps == 640);
        REQUIRE(r.s.s11.empty());
        REQUIRE_FALSE(r.atLimit);
      }
    }
  }
}

SCENARIO("A card guard warning is passed on and the run goes on to its result", "[card_guard]") {
  GIVEN("a run on a device that raises a warning (R2, 84.0 degC) after step 16") {
    const auto model = checkpoint_test::loadModel();
    sim::RunOptions opt = checkpoint_test::options();
    std::vector<sim::DeviceAlarm> seen;
    opt.onDeviceAlarm = [&](const sim::DeviceAlarm& a) { seen.push_back(a); };
    sim::DeviceAlarm warn;
    warn.rule = 2;
    warn.degcX10 = 840;
    WHEN("it runs") {
      const auto r = sim::runOnePort(model, opt, alarming(warn, 16));
      THEN("the warning came once and the run finished with its S11 (640 steps)") {
        REQUIRE(seen.size() == 1);
        REQUIRE_FALSE(seen[0].stop);
        REQUIRE_FALSE(r.deviceStop.has_value());
        REQUIRE(r.steps == 640);
        REQUIRE_FALSE(r.s.s11.empty());
      }
    }
  }
}

SCENARIO("A card guard stop is its own exit status and an integer marker line", "[card_guard]") {
  GIVEN("the card guard's exit status") {
    THEN("it is 77, distinct from 65 (checkpoint refused), 69 (planned: device unavailable), 73 and 75") {
      REQUIRE(app::kExitCardGuard == 77);
      for (int other : {0, 1, 2, 65, 69, 73, 75})
        REQUIRE(app::kExitCardGuard != other);
    }
  }
  GIVEN("a STOP by R1 at 341.2 W and 67.1 degC") {
    THEN("the marker is \"emfdtd card-guard: rule=R1 watts_x10=3412 degc_x10=671\", integers only") {
      REQUIRE(app::cardGuardMarker(stopAlarm(1, 3412, 671)) ==
              "emfdtd card-guard: rule=R1 watts_x10=3412 degc_x10=671");
    }
  }
  GIVEN("a STOP by R4 (readings stale) with no reading behind it") {
    THEN("the absent readings are left out of the marker, never written as 0") {
      REQUIRE(app::cardGuardMarker(stopAlarm(4, std::nullopt, std::nullopt)) == "emfdtd card-guard: rule=R4");
    }
  }
  GIVEN("a warning by R2 at 83.5 degC") {
    sim::DeviceAlarm warn;
    warn.rule = 2;
    warn.degcX10 = 835;
    THEN("its marker has its own prefix, so a stop and a warning are never confused") {
      REQUIRE(app::cardGuardMarker(warn) == "emfdtd card-guard-warning: rule=R2 degc_x10=835");
    }
  }
}

SCENARIO("Every card guard alarm tells the person to switch the enclosure off and check the power plug",
         "[card_guard]") {
  GIVEN("a STOP and a warning of every rule") {
    for (int rule = 0; rule <= 5; ++rule)
      for (bool stop : {true, false}) {
        sim::DeviceAlarm a;
        a.rule = rule;
        a.stop = stop;
        a.degcX10 = 700;
        a.wattsX10 = 2000;
        const std::string text = app::cardGuardText(a);
        THEN("R"
             << rule << (stop ? " stop" : " warning")
             << ": the text names the rule and says to switch the enclosure OFF and check the power plug") {
          REQUIRE_THAT(text, ContainsSubstring("(R" + std::to_string(rule) + ")"));
          REQUIRE_THAT(text, ContainsSubstring("switch the enclosure OFF and check the power plug"));
          REQUIRE_THAT(text, StartsWith(stop ? "CARD GUARD STOP" : "CARD GUARD WARNING"));
        }
        if (stop)
          AND_THEN("R" << rule << (stop ? " stop" : " warning")
                       << ": it says that it does not remove power from the card") {
            REQUIRE_THAT(text, ContainsSubstring("does not remove power from the card"));
          }
      }
  }
}

SCENARIO("A temperature-only card guard alarm says plainly that there is no power reading", "[card_guard]") {
  GIVEN("a STOP by R2 at 88.0 degC from a guard that watches temperature only (card_temp_control)") {
    sim::DeviceAlarm a = stopAlarm(2, std::nullopt, 880);
    a.temperatureOnly = true;
    THEN("the text says temperature only, no power reading, and still gives the advice") {
      const std::string text = app::cardGuardText(a);
      REQUIRE_THAT(text, ContainsSubstring("temperature only, no power reading"));
      REQUIRE_THAT(text, ContainsSubstring("switch the enclosure OFF and check the power plug"));
    }
    AND_THEN("the marker carries it as an integer, temp_only=1") {
      REQUIRE(app::cardGuardMarker(a) == "emfdtd card-guard: rule=R2 degc_x10=880 temp_only=1");
    }
  }
  GIVEN("the same STOP from a guard that has the power page") {
    THEN("neither the text nor the marker says temperature only") {
      REQUIRE_THAT(app::cardGuardText(stopAlarm(2, std::nullopt, 880)),
                   !ContainsSubstring("temperature only"));
      REQUIRE(app::cardGuardMarker(stopAlarm(2, std::nullopt, 880)) ==
              "emfdtd card-guard: rule=R2 degc_x10=880");
    }
  }
}

SCENARIO("A device that refuses the run carries its alarm in the exception", "[card_guard]") {
  GIVEN("a sim::DeviceStop for R0") {
    const sim::DeviceStop e(stopAlarm(0, std::nullopt, std::nullopt), "no entry for 10de:ffff");
    THEN("its alarm and its message are kept") {
      REQUIRE(e.alarm.rule == 0);
      REQUIRE(e.alarm.stop);
      REQUIRE_THAT(e.what(), ContainsSubstring("10de:ffff"));
    }
  }
}

SCENARIO("A card guard stop whose checkpoint failed says so in its --json document", "[card_guard]") {
  GIVEN("a STOP by R2 whose checkpoint could not be written") {
    const auto doc = nlohmann::json::parse(app::clijson::cardGuardStopped("0.0.0", "/runs/r1", 48, "/ckpt",
                                                                          "failed: No space left on device",
                                                                          stopAlarm(2, std::nullopt, 880)));
    THEN("checkpoint_state names the failure and checkpoint_step is null, exit status still 77") {
      REQUIRE(doc["checkpoint_state"] == "failed: No space left on device");
      REQUIRE(doc["checkpoint_step"].is_null());
      REQUIRE(doc["exit_status"] == 77);
    }
  }
}

SCENARIO("A card guard stop with --json is one document with the exit status, the rule and the checkpoint",
         "[card_guard]") {
  GIVEN("a STOP by R2 at 88.0 degC, at step 48, with a checkpoint folder") {
    const auto doc = nlohmann::json::parse(app::clijson::cardGuardStopped(
        "0.0.0", "/runs/r1", 48, "/ckpt", "written", stopAlarm(2, std::nullopt, 880)));
    THEN("it says stopped by the card guard, the rule, the integer readings and exit status 77") {
      REQUIRE(doc["card_guard"]["rule"] == "R2");
      REQUIRE(doc["card_guard"]["degc_x10"] == 880);
      REQUIRE(doc["card_guard"]["watts_x10"].is_null());
      REQUIRE(doc["checkpoint_step"] == 48);
      REQUIRE(doc["checkpoint_dir"] == "/ckpt");
      REQUIRE(doc["exit_status"] == 77);
      REQUIRE(doc["checkpoint_state"] == "written");
      REQUIRE_THAT(doc["card_guard"]["text"].get<std::string>(),
                   ContainsSubstring("switch the enclosure OFF and check the power plug"));
    }
  }
}

SCENARIO("A card guard TEST data file is used only with the explicit test opt-in, and is always named",
         "[card_guard]") {
  const std::filesystem::path normal = "/opt/emfdtd/share/emfdtd/data/card_guard.json";
  GIVEN("EMFDTD_CARD_GUARD_TEST_DATA set without EMFDTD_TINYGPU_TESTING=1") {
    const auto c = app::chooseGuardData(normal, "/runs/low.json", nullptr);
    THEN("it is ignored, and the note says so and what it needs") {
      REQUIRE(c.path == normal);
      REQUIRE_FALSE(c.test);
      REQUIRE_THAT(c.note, ContainsSubstring("ignored"));
      REQUIRE_THAT(c.note, ContainsSubstring("EMFDTD_TINYGPU_TESTING=1"));
    }
  }
  GIVEN("EMFDTD_CARD_GUARD_TEST_DATA set with EMFDTD_TINYGPU_TESTING=1") {
    const auto c = app::chooseGuardData(normal, "/runs/low.json", "1");
    THEN("the installed file stays the data, the test file goes beside it, named as a TEST data file") {
      REQUIRE(c.path == normal); // the helper checks the TEST copy against it (guard.load_test_data)
      REQUIRE(c.testPath == std::filesystem::path("/runs/low.json"));
      REQUIRE(c.test);
      REQUIRE_THAT(c.note, ContainsSubstring("TEST data file: /runs/low.json"));
    }
  }
  GIVEN("EMFDTD_TINYGPU_TESTING set to anything but exactly 1") {
    THEN("the TEST data file is ignored for each of 0, empty, true and ' 1'") {
      for (const char* testing : {"0", "", "true", " 1"}) {
        const auto c = app::chooseGuardData(normal, "/runs/low.json", testing);
        INFO("EMFDTD_TINYGPU_TESTING='" << testing << "'");
        REQUIRE_FALSE(c.test);
        REQUIRE(c.testPath.empty());
        REQUIRE(c.path == normal);
        REQUIRE_THAT(c.note, ContainsSubstring("ignored"));
      }
    }
  }
  GIVEN("no test file asked for") {
    const auto c = app::chooseGuardData(normal, nullptr, "1");
    THEN("the installed data file, and nothing to say") {
      REQUIRE(c.path == normal);
      REQUIRE_FALSE(c.test);
      REQUIRE(c.testPath.empty());
      REQUIRE(c.note.empty());
    }
  }
  GIVEN("EMFDTD_CARD_GUARD_TEST_DATA set to an empty value") {
    const auto c = app::chooseGuardData(normal, "", "1");
    THEN("no test file, and nothing to say") {
      REQUIRE_FALSE(c.test);
      REQUIRE(c.testPath.empty());
      REQUIRE(c.note.empty());
    }
  }
}

SCENARIO("An R0 refusal of a card guard TEST data file names that file, not the installed one",
         "[card_guard]") {
  GIVEN("an R0 refusal whose words say the TEST data file failed its checks or is looser") {
    sim::DeviceAlarm a = stopAlarm(0, std::nullopt, std::nullopt);
    a.beforeOpen = true;
    a.fixData = true;
    a.testDataFile = true;
    const std::string text = app::cardGuardText(a, "", "/runs/low.json");
    THEN("it says to fix the TEST data file by its path, first, and that it may only tighten") {
      REQUIRE_THAT(text, StartsWith("CARD GUARD REFUSED (R0) before the card was opened: fix the TEST data "
                                    "file /runs/low.json"));
      REQUIRE_THAT(text, ContainsSubstring("only tighten"));
      REQUIRE_THAT(text, !ContainsSubstring("fix data/card_guard.json"));
    }
  }
  GIVEN("an R0 refusal of the installed data file in a run that also had a TEST data file") {
    sim::DeviceAlarm a = stopAlarm(0, std::nullopt, std::nullopt);
    a.beforeOpen = true;
    a.fixData = true;
    THEN("it names the installed data file, not the TEST one") {
      const std::string text = app::cardGuardText(a, "", "/runs/low.json");
      REQUIRE_THAT(text, ContainsSubstring("fix data/card_guard.json"));
      REQUIRE_THAT(text, !ContainsSubstring("/runs/low.json"));
    }
  }
}

SCENARIO("A paused run's --json document names the card guard TEST data file, or has null", "[card_guard]") {
  GIVEN("a run with a TEST data file that wrote a checkpoint on request and stopped") {
    const auto doc =
        nlohmann::json::parse(app::clijson::paused("0.0.0", "/runs/r1", 48, "/ckpt", "/runs/low.json"));
    THEN("card_guard_test_data names it") {
      REQUIRE(doc["card_guard_test_data"] == "/runs/low.json");
      REQUIRE(doc["exit_status"] == app::kExitPaused);
    }
  }
  GIVEN("a normal run that paused") {
    const auto doc = nlohmann::json::parse(app::clijson::paused("0.0.0", "/runs/r1", 48, "/ckpt", ""));
    THEN("card_guard_test_data is null") {
      REQUIRE(doc["card_guard_test_data"].is_null());
    }
  }
}

SCENARIO("A card guard stop with a TEST data file says so in its --json document", "[card_guard]") {
  GIVEN("a STOP by R2 from a run with a TEST data file") {
    const auto doc = nlohmann::json::parse(app::clijson::cardGuardStopped(
        "0.0.0", "/runs/r1", 48, "/ckpt", "written", stopAlarm(2, std::nullopt, 450), "", "/runs/low.json"));
    THEN("test_data_file names it") {
      REQUIRE(doc["test_data_file"] == "/runs/low.json");
    }
  }
  GIVEN("a STOP from a normal run") {
    const auto doc = nlohmann::json::parse(app::clijson::cardGuardStopped(
        "0.0.0", "/runs/r1", 48, "/ckpt", "written", stopAlarm(2, std::nullopt, 900)));
    THEN("test_data_file is null") {
      REQUIRE(doc["test_data_file"].is_null());
    }
  }
}

SCENARIO(
    "A card guard stop says what became of the run's state, naming --checkpoint-dir only when it was absent",
    "[card_guard]") {
  GIVEN("an INIT refusal (no step ran) with --checkpoint-dir given and no checkpoint in it") {
    const std::string line = app::cardGuardStateLine("none", 0, "/runs/ck", true);
    THEN("it says no step ran, so nothing was saved, and does not blame a missing --checkpoint-dir") {
      REQUIRE_THAT(line, ContainsSubstring("no step ran, so nothing was saved"));
      REQUIRE(line.find("--checkpoint-dir") == std::string::npos);
    }
  }
  GIVEN("an INIT refusal (no step ran) without --checkpoint-dir") {
    const std::string line = app::cardGuardStateLine("none", 0, "", false);
    THEN("it says no step ran, so nothing was saved, and that no --checkpoint-dir was given") {
      REQUIRE_THAT(line, ContainsSubstring("no step ran, so nothing was saved"));
      REQUIRE_THAT(line, ContainsSubstring("(no --checkpoint-dir)"));
    }
  }
  GIVEN("a stop after some steps without --checkpoint-dir") {
    THEN("it says there is no saved state because no --checkpoint-dir was given") {
      REQUIRE(app::cardGuardStateLine("none", 120, "", false) ==
              "card guard: the run stopped, with no saved state (no --checkpoint-dir)");
    }
  }
  GIVEN("a stop after some steps with --checkpoint-dir given but nothing written (the far field's first "
        "solve)") {
    const std::string line = app::cardGuardStateLine("none", 120, "", true);
    THEN("it names the step and says nothing was saved, without blaming the flag") {
      REQUIRE(line == "card guard: the run stopped at step 120, with no saved state");
    }
  }
  GIVEN("a written, a kept and a failed checkpoint") {
    THEN("each says where the state is, or why there is none new") {
      REQUIRE(app::cardGuardStateLine("written", 7, "/runs/ck", true) ==
              "card guard: the run stopped at step 7; its state is saved in /runs/ck (--resume once the card "
              "is checked)");
      REQUIRE(
          app::cardGuardStateLine("kept", 0, "/runs/ck", true) ==
          "card guard: the run stopped before a quiet point; its saved state in /runs/ck is kept (--resume "
          "once the card is checked)");
      REQUIRE(app::cardGuardStateLine("failed: disk full", 7, "/runs/ck", true) ==
              "card guard: the run stopped at step 7; checkpoint failed: disk full (nothing new was saved)");
    }
  }
  GIVEN("a stop whose step count is not known (a STEP the helper refused after its grace)") {
    THEN("it never says no step ran, with or without --checkpoint-dir") {
      for (const bool given : {false, true}) {
        INFO("--checkpoint-dir given: " << given);
        const std::string line = app::cardGuardStateLine("none", std::nullopt, "", given);
        REQUIRE(line.find("no step ran") == std::string::npos);
        REQUIRE_THAT(line, ContainsSubstring("after some steps"));
      }
    }
  }
}

SCENARIO("Only a refusal of the run's set-up counts as no step run; other device stops keep their step count",
         "[card_guard]") {
  GIVEN("the stops emfdtd's last catch can receive") {
    sim::DeviceStop setUp(stopAlarm(4, std::nullopt, std::nullopt), "the guard refused INIT");
    setUp.setUp = true;
    sim::DeviceStop step(stopAlarm(2, std::nullopt, 900), "the guard refused STEP");
    sim::DeviceStop counted(stopAlarm(2, std::nullopt, 900), "the card guard stopped the sweep");
    counted.steps = 48;
    THEN("a set-up refusal is step 0, a refused STEP is unknown, a counted stop keeps its count") {
      REQUIRE(app::stepsAtStop(setUp) == std::optional<std::size_t>(0));
      REQUIRE_FALSE(app::stepsAtStop(step).has_value());
      REQUIRE(app::stepsAtStop(counted) == std::optional<std::size_t>(48));
    }
    THEN("only the set-up refusal's line says no step ran") {
      REQUIRE_THAT(app::cardGuardStateLine("none", app::stepsAtStop(setUp), "/ck", true),
                   ContainsSubstring("no step ran"));
      REQUIRE(app::cardGuardStateLine("none", app::stepsAtStop(step), "/ck", true).find("no step ran") ==
              std::string::npos);
      REQUIRE(app::cardGuardStateLine("none", app::stepsAtStop(counted), "", false).find("no step ran") ==
              std::string::npos);
    }
  }
}

SCENARIO("A card guard STOP in a sweep point stops the sweep with that point's step count, not as a set-up "
         "refusal",
         "[card_guard][sweep]") {
  GIVEN("a sweep over two values on a device that raises a STOP (R2) after step 16 of the first point") {
    const auto snap = checkpoint_test::snapshot();
    const auto dir = std::filesystem::path(FDTD_TEST_TMP) / "card-guard-sweep";
    std::filesystem::remove_all(dir);
    std::filesystem::create_directories(dir / "board");
    std::ofstream(dir / "board" / "board.json") << "{}";
    const app::ProjectPaths paths(dir / "board");
    const board::Selection selection;
    static const app::Catalog catalog =
        app::Catalog::load(std::string(FDTD_DATA_DIR) + "/radio_profiles.json");
    app::Settings base(catalog);
    base.set("backend", std::string("cpu"));
    base.set("boundary_distance_wavelengths", 0.05); // a small domain: only the stop is checked
    base.set("refine_copper_edges_mm", 0.0);
    base.set("max_steps", 150.0);
    app::SweepEnv env{snap,           "board",   catalog,
                      paths,          selection, alarming(stopAlarm(2, std::nullopt, 900), 16),
                      "CPU reference"};
    env.stamp = "test";
    WHEN("the sweep runs") {
      std::optional<sim::DeviceStop> caught;
      try {
        app::runSweep(env, base, {"sweep_points", {"11", "21"}});
      } catch (const sim::DeviceStop& e) {
        caught = e;
      }
      THEN("it stops with the point's steps (at least 16), not as a set-up refusal, and its line never says "
           "no "
           "step ran") {
        REQUIRE(caught.has_value());
        REQUIRE_FALSE(caught->setUp);
        REQUIRE(caught->steps.has_value());
        REQUIRE(*caught->steps >= 16);
        const std::string line = app::cardGuardStateLine("none", app::stepsAtStop(*caught), "", false);
        REQUIRE(line.find("no step ran") == std::string::npos);
      }
    }
  }
}

SCENARIO(
    "A card guard refusal of a sweep point's set-up after earlier points finished says their results are "
    "kept",
    "[card_guard][sweep]") {
  GIVEN("a sweep over two values whose second point's engine is refused at its set-up (INIT, R4)") {
    const auto snap = checkpoint_test::snapshot();
    const auto dir = std::filesystem::path(FDTD_TEST_TMP) / "card-guard-sweep-setup";
    std::filesystem::remove_all(dir);
    std::filesystem::create_directories(dir / "board");
    std::ofstream(dir / "board" / "board.json") << "{}";
    const app::ProjectPaths paths(dir / "board");
    const board::Selection selection;
    static const app::Catalog catalog =
        app::Catalog::load(std::string(FDTD_DATA_DIR) + "/radio_profiles.json");
    app::Settings base(catalog);
    base.set("backend", std::string("cpu"));
    base.set("boundary_distance_wavelengths", 0.05); // a small domain: only the stop is checked
    base.set("refine_copper_edges_mm", 0.0);
    base.set("max_steps", 150.0);
    int built = 0; // engines built: the second is refused as the helper refuses an INIT
    const sim::EngineFactory factory = [&built](fdtd::Solver<float>& s) -> std::unique_ptr<sim::Engine> {
      if (++built == 2) {
        sim::DeviceStop refused(stopAlarm(4, std::nullopt, std::nullopt), "the guard refused INIT (rule R4)");
        refused.setUp = true;
        throw refused;
      }
      return sim::makeCpuEngine(s);
    };
    app::SweepEnv env{snap, "board", catalog, paths, selection, factory, "CPU reference"};
    env.stamp = "test";
    WHEN("the sweep runs") {
      std::optional<sim::DeviceStop> caught;
      try {
        app::runSweep(env, base, {"sweep_points", {"11", "21"}});
      } catch (const sim::DeviceStop& e) {
        caught = e;
      }
      THEN("the stop carries one earlier point, and its line says the point's set-up was refused and the "
           "earlier point's results are kept, never that nothing was saved") {
        REQUIRE(caught.has_value());
        REQUIRE(caught->setUp);
        REQUIRE(caught->pointsBefore == 1);
        const std::string line =
            app::cardGuardStateLine("none", app::stepsAtStop(*caught), "", false,
                                    app::EarlierWork{caught->pointsBefore, false, caught->setUp});
        REQUIRE_THAT(line, ContainsSubstring("sweep point's set-up was refused"));
        REQUIRE_THAT(line, ContainsSubstring("1 earlier sweep point finished and its results are kept"));
        REQUIRE(line.find("no step ran") == std::string::npos);
        REQUIRE(line.find("nothing was saved") == std::string::npos);
      }
    }
  }
}

SCENARIO("An earlier sweep point that failed with an error is not counted as kept by a later card guard stop",
         "[card_guard][sweep]") {
  GIVEN(
      "a sweep whose first value is refused (a point that wrote nothing) and whose second point's engine is "
      "refused at its set-up") {
    const auto snap = checkpoint_test::snapshot();
    const auto dir = std::filesystem::path(FDTD_TEST_TMP) / "card-guard-sweep-error";
    std::filesystem::remove_all(dir);
    std::filesystem::create_directories(dir / "board");
    std::ofstream(dir / "board" / "board.json") << "{}";
    const app::ProjectPaths paths(dir / "board");
    const board::Selection selection;
    static const app::Catalog catalog =
        app::Catalog::load(std::string(FDTD_DATA_DIR) + "/radio_profiles.json");
    app::Settings base(catalog);
    base.set("backend", std::string("cpu"));
    base.set("max_steps", 150.0);
    const sim::EngineFactory refuseAll = [](fdtd::Solver<float>&) -> std::unique_ptr<sim::Engine> {
      sim::DeviceStop refused(stopAlarm(4, std::nullopt, std::nullopt), "the guard refused INIT (rule R4)");
      refused.setUp = true;
      throw refused;
    };
    app::SweepEnv env{snap, "board", catalog, paths, selection, refuseAll, "CPU reference"};
    env.stamp = "test";
    WHEN("the sweep runs (sweep_points 1 is out of range: an error before any engine)") {
      std::optional<sim::DeviceStop> caught;
      try {
        app::runSweep(env, base, {"sweep_points", {"1", "21"}});
      } catch (const sim::DeviceStop& e) {
        caught = e;
      }
      THEN("no earlier point counts as kept, and the line never says an earlier point's results are kept") {
        REQUIRE(caught.has_value());
        REQUIRE(caught->pointsBefore == 0);
        const std::string line = app::cardGuardStateLine("none", app::stepsAtStop(*caught), "", false,
                                                         app::EarlierWork{caught->pointsBefore, false});
        REQUIRE(line.find("earlier") == std::string::npos);
      }
    }
  }
}

SCENARIO("A card guard refusal of the far field's second solve says the first solve finished",
         "[card_guard]") {
  GIVEN("the second solve's set-up refused after the first solve finished") {
    const std::string line = app::cardGuardStateLine("none", 0, "", true, app::EarlierWork{0, true, true});
    THEN("it says the second solve's set-up was refused and the first solve finished, never that no step "
         "ran") {
      REQUIRE_THAT(line, ContainsSubstring("second solve's set-up was refused"));
      REQUIRE_THAT(line, ContainsSubstring("the first solve finished"));
      REQUIRE(line.find("no step ran") == std::string::npos);
    }
  }
  GIVEN("a sweep point or second solve stopped by a STEP before its first step finished (not a set-up "
        "refusal)") {
    THEN("it says the solve ran no step and never names its set-up") {
      for (const bool secondSolve : {false, true}) {
        INFO("the far field's second solve: " << secondSolve);
        const std::string line = app::cardGuardStateLine(
            "none", 0, "", true, app::EarlierWork{secondSolve ? 0U : 1U, secondSolve, false});
        REQUIRE_THAT(line, ContainsSubstring("ran no step"));
        REQUIRE(line.find("set-up") == std::string::npos);
      }
    }
  }
  GIVEN("a sweep point stopped after its steps, with two earlier points finished") {
    const std::string line = app::cardGuardStateLine("none", 48, "", false, app::EarlierWork{2, false});
    THEN("the usual line, then that the two earlier points' results are kept") {
      REQUIRE_THAT(line, StartsWith("card guard: the run stopped"));
      REQUIRE_THAT(line, ContainsSubstring("2 earlier sweep points finished and their results are kept"));
    }
  }
}

SCENARIO("A card guard stop's --json document has null steps when the count is not known", "[card_guard]") {
  GIVEN("a stop whose step count is not known (a STEP refused after its grace) and one before any step") {
    const auto unknown = nlohmann::json::parse(app::clijson::cardGuardStopped(
        "0.0.0", "/runs/r1", std::nullopt, "", "none", stopAlarm(2, std::nullopt, 900)));
    const auto none = nlohmann::json::parse(
        app::clijson::cardGuardStopped("0.0.0", "", 0, "", "none", stopAlarm(4, std::nullopt, std::nullopt)));
    THEN("steps is null when not known (never 0) and 0 when no step ran") {
      REQUIRE(unknown["steps"].is_null());
      REQUIRE(unknown["checkpoint_step"].is_null());
      REQUIRE(none["steps"] == 0);
    }
  }
}
