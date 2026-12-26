// Checkpoint and resume on the GPU (docs/checkpoint.md): a resumed run must equal the uninterrupted one bit
// for bit, on the same device. Runs under the GPU lock like the other [gpu] tests.
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>
#include <cstring>
#include <stdexcept>

#include "../checkpoint_model.hpp"
#include "../dispersion_model.hpp"
#include "core/bytes.hpp"
#include "fdtd_vk/gpu_engine.hpp"
#include "sim/simulation.hpp"

using Catch::Matchers::ContainsSubstring;
using namespace checkpoint_test;

namespace {
using Fields = std::vector<std::vector<float>>;

// The six field arrays of an engine, E then H, x y z.
Fields grabFields(sim::Engine& e) {
  Fields out;
  for (fdtd::Kind k : {fdtd::Kind::E, fdtd::Kind::H})
    for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z}) {
      const auto f = e.field(k, a);
      out.emplace_back(f.begin(), f.end());
    }
  return out;
}
} // namespace

SCENARIO("A GPU run that is checkpointed and resumed equals one left alone, bit for bit",
         "[gpu][checkpoint]") {
  GIVEN("a short run on this machine's GPU with a checkpoint at step 320") {
    vkcore::Context ctx;
    const sim::EngineFactory factory = [&](fdtd::Solver<float>& s) {
      return std::make_unique<fdtd_vk::GpuEngine>(ctx, s);
    };
    const auto model = loadModel();
    sim::RunOptions opt = options();
    sim::Checkpoint saved;
    Fields whole;
    opt.onFinish = [&](sim::Engine& e) { whole = grabFields(e); };
    opt.checkpointDue = [](std::size_t steps) { return steps == 320; };
    opt.onCheckpoint = [&](const sim::Checkpoint& cp) { saved = cp.inMemory(); };
    const auto base = sim::runOnePort(model, opt, factory);
    REQUIRE(base.steps == 640);
    REQUIRE(saved.steps == 320);

    WHEN("a new run on a fresh engine resumes from it") {
      sim::RunOptions again = options();
      Fields resumedFields;
      again.onFinish = [&](sim::Engine& e) { resumedFields = grabFields(e); };
      again.resume = &saved;
      const auto resumed = sim::runOnePort(model, again, factory);
      THEN("the port voltage, source, strips and S11 are identical") {
        REQUIRE(resumed.steps == base.steps);
        REQUIRE(resumed.resumedFromStep == 320);
        REQUIRE(same(resumed.portVoltage, base.portVoltage));
        REQUIRE(same(resumed.portSource, base.portSource));
        for (std::size_t k = 0; k < base.stripVoltage.size(); ++k)
          REQUIRE(same(resumed.stripVoltage[k], base.stripVoltage[k]));
        for (std::size_t i = 0; i < base.s.s11.size(); ++i)
          REQUIRE(resumed.s.s11[i] == base.s.s11[i]);
      }
      AND_THEN("all six field arrays are identical") {
        REQUIRE(resumedFields.size() == 6);
        for (std::size_t c = 0; c < 6; ++c) {
          REQUIRE(resumedFields[c].size() == whole[c].size());
          REQUIRE(std::memcmp(resumedFields[c].data(), whole[c].data(), whole[c].size() * sizeof(float)) ==
                  0);
        }
      }
    }
  }
}

// S12 on the GPU (out/dispersion-plan-20261225/PLAN.md): a wideband run's pole state is part of the GPU state
// ("GPUS" version 4), so a resume is bit-identical; a version-3 state is refused with both numbers.
SCENARIO("A wideband GPU run that is checkpointed and resumed equals one left alone, bit for bit",
         "[gpu][checkpoint][dispersion]") {
  GIVEN("a lossy two-layer board prepared wideband over 0.5-5 GHz, a fixed 640 steps, a checkpoint at 320") {
    vkcore::Context ctx;
    fdtd_vk::StepKernel ran = fdtd_vk::StepKernel::Fold;
    const sim::EngineFactory factory = [&](fdtd::Solver<float>& s) {
      auto e = std::make_unique<fdtd_vk::GpuEngine>(ctx, s);
      ran = e->solver().kernel();
      return e;
    };
    const app::Prepared& w = dispersion_test::prepareWith(0.02, "wideband", 0.5, 5.0);
    REQUIRE_FALSE(w.model.poleHz.empty());
    // The run with the stop rule off: exactly 640 steps.
    const auto fixed = [&] {
      sim::RunOptions o = w.options;
      o.decay = 0;
      o.maxSteps = 640;
      return o;
    };
    sim::RunOptions opt = fixed();
    sim::Checkpoint saved;
    Fields whole;
    opt.onFinish = [&](sim::Engine& e) { whole = grabFields(e); };
    opt.checkpointDue = [](std::size_t steps) { return steps == 320; };
    opt.onCheckpoint = [&](const sim::Checkpoint& cp) { saved = cp.inMemory(); };
    const auto base = sim::runOnePort(w.model, opt, factory);
    REQUIRE(ran == fdtd_vk::StepKernel::FoldDispersive);
    REQUIRE(base.steps == 640);
    REQUIRE(saved.steps == 320);

    WHEN("a new run on a fresh engine resumes from it") {
      sim::RunOptions again = fixed();
      Fields resumedFields;
      again.onFinish = [&](sim::Engine& e) { resumedFields = grabFields(e); };
      again.resume = &saved;
      const auto resumed = sim::runOnePort(w.model, again, factory);
      THEN("the port voltage, source and S11 are identical, and so are all six field arrays") {
        REQUIRE(resumed.resumedFromStep == 320);
        REQUIRE(same(resumed.portVoltage, base.portVoltage));
        REQUIRE(same(resumed.portSource, base.portSource));
        for (std::size_t i = 0; i < base.s.s11.size(); ++i)
          REQUIRE(resumed.s.s11[i] == base.s.s11[i]);
        REQUIRE(resumedFields.size() == 6);
        for (std::size_t c = 0; c < 6; ++c)
          REQUIRE(std::memcmp(resumedFields[c].data(), whole[c].data(), whole[c].size() * sizeof(float)) ==
                  0);
      }
    }
    WHEN("its GPU state says format version 3") {
      std::vector<std::uint8_t> old = saved.engine;
      const std::uint32_t three = 3;
      std::memcpy(old.data() + 4, &three, sizeof three); // the version follows the "GPUS" tag
      fdtd::Solver<float> s = sim::buildSolver(w.model, fixed(), sim::excitationPulse(fixed()));
      fdtd_vk::GpuEngine engine(ctx, s);
      THEN("restoring it is refused with both version numbers") {
        core::ByteReader r(old);
        REQUIRE_THROWS_AS(engine.restoreState(r), std::runtime_error);
        core::ByteReader again(old);
        REQUIRE_THROWS_WITH(engine.restoreState(again),
                            ContainsSubstring("version 3") && ContainsSubstring("version 4"));
      }
    }
  }
}
