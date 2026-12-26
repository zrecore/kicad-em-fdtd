// The wideband dielectric on the Vulkan GPU (out/dispersion-plan-20261225/PLAN.md, Phase 3: S10, S11 and the
// kernel choice): the FoldDispersive kernel against the CPU reference on the models the CPU scenarios
// measured (tests/dispersion_model.hpp). The tolerances are the task's (2026-12-26): fields and phasors
// within 1e-5 of the run's peak, S11 within 1e-6 relative where |S11| > 0.3 and 1e-6 absolute elsewhere. Each
// scenario also runs the constant model the same way, so a failure can be told from the CPU/GPU float floor.
// Runs under the GPU lock like the other [gpu] tests.
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>

#include <algorithm>
#include <cmath>
#include <complex>
#include <memory>
#include <numbers>
#include <stdexcept>
#include <string>
#include <vector>

#include "core/units.hpp"
#include "fdtd_vk/gpu_engine.hpp"
#include "fdtd_vk/gpu_solver.hpp"
#include "sim/simulation.hpp"

#include "../dispersion_model.hpp"

using Catch::Matchers::ContainsSubstring;
using fdtd_vk::StepKernel;
using namespace dispersion_test;

namespace {

#ifdef FDTD_VALIDATION
constexpr bool kValidation = true;
#else
constexpr bool kValidation = false;
#endif

// Largest |gpu - cpu| over all six field arrays now; also raises *peak to the largest |cpu| value now, so a
// run that calls this at several times compares against the run's peak so far.
double fieldDifference(const fdtd::Solver<float>& cpu, const fdtd_vk::GpuSolver& gpu, double* peak) {
  double diff = 0;
  for (auto kind : {fdtd::Kind::E, fdtd::Kind::H})
    for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z}) {
      const auto c = cpu.field(kind, a);
      const auto g = gpu.field(kind, a);
      for (std::size_t i = 0; i < c.size(); ++i) {
        diff = std::max(diff, std::abs(double(c[i]) - double(g[i])));
        *peak = std::max(*peak, std::abs(double(c[i])));
      }
    }
  return diff;
}

// CPU and GPU from two copies of one model (`make` builds it), stepped together `steps` steps in chunks of
// `every`; returns the largest field difference seen at the chunk ends over the run's peak field, and the
// kernel the GPU ran.
struct Agreement {
  double fields = 0;
  StepKernel kernel = StepKernel::Fold;
};
template <class Make> Agreement stepTogether(vkcore::Context& ctx, Make make, int steps, int every) {
  fdtd::Solver<float> cpu = make();
  fdtd::Solver<float> init = make();
  fdtd_vk::GpuSolver gpu(ctx, init);
  double peak = 0, worst = 0;
  fieldDifference(cpu, gpu, &peak);
  for (int done = 0; done < steps; done += every) {
    for (int n = 0; n < every; ++n)
      cpu.step();
    gpu.step(static_cast<std::uint32_t>(every));
    worst = std::max(worst, fieldDifference(cpu, gpu, &peak));
  }
  return {peak > 0 ? worst / peak : worst, gpu.kernel()};
}

// The S6 cavity's 3-20 GHz fit of FR-4 4.5 / 0.02 at the band centre (N = 3).
std::pair<core::DebyeShape, core::PoleMaterial> cavityFit() {
  const double lo = 3e9, hi = 20e9;
  const std::vector<std::pair<double, double>> mat{{4.5, 0.02}};
  const core::DebyeShape shape = core::fitDebyeShape(lo, hi, 0.5 * (lo + hi), mat, kLowHz, kHighHz);
  return {shape, core::poleMaterial(shape, 4.5, 0.02)};
}

// The same material as the constant model: eps_r 4.5 and the band-centre conductivity.
core::PoleMaterial constantFr4(double f0) {
  core::PoleMaterial c;
  c.epsInf = 4.5;
  c.sigma = 2 * std::numbers::pi * f0 * fdtd::units::kEps0 * 4.5 * 0.02;
  return c;
}

// The worst S11 difference of two runs at the same frequencies: relative where |S11| > 0.3, absolute
// elsewhere (the task's split).
struct S11Gap {
  double relative = 0, absolute = 0;
};
S11Gap s11Gap(const fdtd::SParam1& a, const fdtd::SParam1& b) {
  S11Gap g;
  for (std::size_t i = 0; i < a.s11.size(); ++i) {
    const double d = std::abs(a.s11[i] - b.s11[i]);
    if (std::abs(a.s11[i]) > 0.3)
      g.relative = std::max(g.relative, d / std::abs(a.s11[i]));
    else
      g.absolute = std::max(g.absolute, d);
  }
  return g;
}

} // namespace

// S11 (the task's tolerances): the S6 cavity
SCENARIO("The GPU dispersive kernel rings the S6 cavity down as the CPU reference does",
         "[gpu][dispersion]") {
  GIVEN("the S6 cavity (20 x 1 x 20 cells, FR-4 4.5 / 0.02 fitted over 3-20 GHz, N = 3), mode (3,3)") {
    vkcore::Context ctx({.validation = kValidation});
    const auto fit = cavityFit();
    const core::DebyeShape& shape = fit.first;
    const core::PoleMaterial& pm = fit.second;
    REQUIRE(shape.poleHz.size() == 3);
    WHEN("CPU and GPU step it 6000 times, compared every 500") {
      const Agreement wide = stepTogether(ctx, [&] { return cavitySolver(shape, pm, true, 3); }, 6000, 500);
      const Agreement constant =
          stepTogether(ctx, [&] { return cavitySolver({}, constantFr4(11.5e9), false, 3); }, 6000, 500);
      THEN("the GPU ran FoldDispersive for the wideband model and Fold for the constant one") {
        CHECK(wide.kernel == StepKernel::FoldDispersive);
        CHECK(constant.kernel == StepKernel::Fold);
      }
      THEN("every field value agrees within 1e-5 of the run's peak (the constant model's floor alongside)") {
        CAPTURE(wide.fields, constant.fields);
        CHECK(constant.fields < 1e-5);
        CHECK(wide.fields < 1e-5);
      }
      AND_THEN("the validation layer reported no errors") {
        REQUIRE(ctx.validationErrors() == 0);
      }
    }
  }
}

// S11 (the task's tolerances): a port board, fields, port voltage and phasors
SCENARIO("The GPU dispersive kernel matches the CPU reference with CPML, a port and phasors",
         "[gpu][dispersion]") {
  GIVEN(
      "the slab solver: 16^3 cells, CPML, a 50 ohm port into a slab of FR-4 fitted over 0.5-5 GHz (N = 3)") {
    vkcore::Context ctx({.validation = kValidation});
    const auto fit = fr4Wide();
    const auto make = [&fit] { return slabSolver(fit.first.poleHz, fit.second); };
    WHEN("CPU and GPU step it 1500 times, compared every 100") {
      const Agreement wide = stepTogether(ctx, make, 1500, 100);
      const Agreement constant =
          stepTogether(ctx, [&] { return slabSolver({}, constantFr4(2.75e9)); }, 1500, 100);
      THEN("FoldDispersive ran and every field value agrees within 1e-5 of the run's peak") {
        CAPTURE(wide.fields, constant.fields);
        CHECK(wide.kernel == StepKernel::FoldDispersive);
        CHECK(constant.fields < 1e-5);
        CHECK(wide.fields < 1e-5);
      }
    }
    WHEN("both accumulate the phasors of every E node in the dispersion box at 0.5, 2.75 and 5 GHz each step "
         "for 1500 steps") {
      fdtd::Solver<float> cpuSolver = make(), init = make();
      const fdtd::NodeBox box = cpuSolver.dispersionBox();
      std::vector<fdtd::PhasorChannel> channels;
      for (std::size_t k = 0; k < box.size[2]; ++k)
        for (std::size_t j = 0; j < box.size[1]; ++j)
          for (std::size_t i = 0; i < box.size[0]; ++i)
            for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z})
              channels.push_back({fdtd::Kind::E, a,
                                  static_cast<std::uint32_t>(cpuSolver.grid().nodeIndex(
                                      box.lo[0] + i, box.lo[1] + j, box.lo[2] + k))});
      const std::vector<double> freqs{0.5e9, 2.75e9, 5e9};
      auto cpu = sim::makeCpuEngine(cpuSolver);
      fdtd_vk::GpuSolver gpu(ctx, init);
      const std::size_t lc = cpu->addPhasorList(channels, freqs), lg = gpu.addPhasorList(channels, freqs);
      const double dt = cpuSolver.dt();
      for (int n = 0; n < 1500; ++n) {
        cpu->advance(1);
        gpu.step(1);
        cpu->accumulate(lc, dt);
        gpu.accumulate(lg, dt);
      }
      double peak = 0, diff = 0, vPeak = 0, vDiff = 0;
      for (std::size_t f = 0; f < freqs.size(); ++f)
        for (std::size_t c = 0; c < channels.size(); ++c) {
          peak = std::max(peak, std::abs(cpu->phasor(lc, f, c)));
          diff = std::max(diff, std::abs(cpu->phasor(lc, f, c) - gpu.phasor(lg, f, c)));
        }
      const auto& vc = cpu->edgeVoltage(0);
      const auto& vg = gpu.portVoltage(0);
      REQUIRE(vc.size() == vg.size());
      for (std::size_t s = 0; s < vc.size(); ++s) {
        vPeak = std::max(vPeak, std::abs(vc[s]));
        vDiff = std::max(vDiff, std::abs(vc[s] - vg[s]));
      }
      THEN("every phasor agrees within 1e-5 of the largest, and the port voltage within 1e-5 of its peak") {
        CAPTURE(diff / peak, vDiff / vPeak, peak, vPeak);
        CHECK(gpu.kernel() == StepKernel::FoldDispersive);
        CHECK(diff / peak < 1e-5);
        CHECK(vDiff / vPeak < 1e-5);
      }
    }
  }
}

// S11 (the task's tolerances): S11 through the whole run driver, on a prepared lossy board
SCENARIO("A wideband run's S11 on the GPU matches the CPU reference", "[gpu][dispersion]") {
  GIVEN("a 30 mm two-layer board of loss tangent 0.02 prepared wideband over 0.5-5 GHz, a fixed 3000 steps") {
    vkcore::Context ctx({.validation = kValidation});
    const app::Prepared& w = prepareWith(0.02, "wideband", 0.5, 5.0);
    const app::Prepared& c = prepareWith(0.02, "constant", 0.5, 5.0);
    REQUIRE_FALSE(w.model.poleHz.empty());
    StepKernel ran = StepKernel::Fold;
    const sim::EngineFactory gpuFactory = [&](fdtd::Solver<float>& s) {
      auto e = std::make_unique<fdtd_vk::GpuEngine>(ctx, s);
      ran = e->solver().kernel();
      return e;
    };
    // The run with the stop rule off, so both engines take exactly the same steps.
    const auto fixed = [](sim::RunOptions o) {
      o.decay = 0;
      o.maxSteps = 3000;
      return o;
    };
    WHEN("it runs on the CPU and on the GPU, and so does its constant twin") {
      const auto cpuW = sim::runOnePort(w.model, fixed(w.options), sim::makeCpuEngine);
      const auto gpuW = sim::runOnePort(w.model, fixed(w.options), gpuFactory);
      const StepKernel wideKernel = ran;
      const auto cpuC = sim::runOnePort(c.model, fixed(c.options), sim::makeCpuEngine);
      const auto gpuC = sim::runOnePort(c.model, fixed(c.options), gpuFactory);
      const S11Gap gw = s11Gap(cpuW.s, gpuW.s), gc = s11Gap(cpuC.s, gpuC.s);
      THEN("FoldDispersive ran, both took 3000 steps, and S11 agrees within 1e-6 relative where |S11| > 0.3 "
           "and 1e-6 absolute elsewhere (the constant twin's floor alongside)") {
        CAPTURE(gw.relative, gw.absolute, gc.relative, gc.absolute);
        CHECK(wideKernel == StepKernel::FoldDispersive);
        CHECK(ran == StepKernel::Fold);
        CHECK(cpuW.steps == 3000);
        CHECK(gpuW.steps == 3000);
        CHECK(gc.relative <= 1e-6);
        CHECK(gc.absolute <= 1e-6);
        CHECK(gw.relative <= 1e-6);
        CHECK(gw.absolute <= 1e-6);
      }
    }
  }
}

// S10 and the kernel choice
SCENARIO("The GPU picks the dispersive kernel exactly for a run with dispersive edges", "[gpu][dispersion]") {
  vkcore::Context ctx({.validation = kValidation});
  GIVEN("a lossless board prepared wideband: no poles") {
    const app::Prepared& w = prepareWith(0.0, "wideband", 0.5, 5.0);
    REQUIRE(w.model.poleHz.empty());
    fdtd::Solver<float> s = sim::buildSolver(w.model, w.options, sim::bandPulse(0.5e9, 5e9));
    THEN("its GPU run takes the Fold kernel, as a constant run does") {
      fdtd_vk::GpuSolver gpu(ctx, s);
      CHECK(gpu.kernel() == StepKernel::Fold);
    }
    THEN("asking for FoldDispersive is refused") {
      CHECK_THROWS_AS(fdtd_vk::GpuSolver(ctx, s, StepKernel::FoldDispersive), std::invalid_argument);
    }
  }
  GIVEN("the dispersive slab solver") {
    const auto fit = fr4Wide();
    fdtd::Solver<float> s = slabSolver(fit.first.poleHz, fit.second);
    THEN("Fold becomes FoldDispersive, and a two-pass or precise kernel is refused, naming FoldDispersive") {
      fdtd_vk::GpuSolver gpu(ctx, s);
      CHECK(gpu.kernel() == StepKernel::FoldDispersive);
      for (const StepKernel k : {StepKernel::TwoPass, StepKernel::PreciseTwoPass, StepKernel::PreciseFold})
        CHECK_THROWS_WITH(fdtd_vk::GpuSolver(ctx, s, k), ContainsSubstring("FoldDispersive"));
    }
    THEN("a GPU engine says it runs the pole update") {
      fdtd::Solver<float> other = slabSolver(fit.first.poleHz, fit.second);
      fdtd_vk::GpuEngine engine(ctx, other);
      CHECK(engine.runsDispersion());
    }
  }
}
