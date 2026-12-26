// The TinyGPU back end against the Vulkan back end on the same boards (docs/PLAN.md, "TinyGPU back end",
// phase 4). Tolerances written before the runs: S11 within 1e-6 relative, fields and phasors within 1e-5 of
// the peak (rounding: the two back ends run the same statements in the same order, on different compilers
// and, on the eGPU, a different vendor; cross-vendor Vulkan runs differ by 4.5e-8 on S11, docs/trust.md).
//
// The Vulkan side runs on this Mac's GPU (under the GPU lock); the TinyGPU side on the device
// EMFDTD_TINYGPU_BACKEND names (tg_test::testConfig): the eGPU, or the reference device (the kernels' C++
// build), which also needs no card. ctest: label tg_cross.
#include <algorithm>
#include <catch2/catch_test_macros.hpp>
#include <cmath>
#include <complex>
#include <memory>
#include <vector>

#include "fdtd_tg/tinygpu_engine.hpp"
#include "fdtd_vk/gpu_engine.hpp"
#include "sim/simulation.hpp"
#include "tinygpu_test_support.hpp"
#include "vkcore/context.hpp"

#include "../line_into_boundary.hpp"

namespace {

using tg_test::gradedEdges;
using tg_test::pulse;
using tg_test::seedPulse;
using tg_test::testConfig;

// Folds the current fields into the run's largest |a| (`peak`) and largest |a - b| (`worst`). The difference
// is judged against the peak over the run, not the fields' size at the end: in a box with an absorbing
// boundary the fields decay by 1e7 while the rounding difference made near the peak stays (1.3e-5 here
// against a peak of 286, out/phase4/cross-box-diag-reference.txt), so a ratio to the final fields measures
// the decay, not the agreement.
void track(const sim::Engine& a, const sim::Engine& b, double& peak, double& worst) {
  for (auto kind : {fdtd::Kind::E, fdtd::Kind::H})
    for (fdtd::Axis ax : {fdtd::X, fdtd::Y, fdtd::Z}) {
      const auto x = a.field(kind, ax);
      const auto y = b.field(kind, ax);
      REQUIRE(x.size() == y.size());
      for (std::size_t i = 0; i < x.size(); ++i) {
        worst = std::max(worst, std::abs(double(x[i]) - double(y[i])));
        peak = std::max(peak, std::abs(double(x[i])));
      }
    }
}

} // namespace

SCENARIO("The TinyGPU and Vulkan engines agree to rounding on a CPML box with a driven port", "[cross]") {
  GIVEN("a graded 28-cell box with a 4-cell CPML on every wall and a 50 ohm port, on both engines") {
    const auto cfg = testConfig();
    vkcore::Context ctx({});
    const auto edges = gradedEdges(28, 1.02);
    fdtd::Solver<float> a(fdtd::Grid(edges), 0.95), b(fdtd::Grid(edges), 0.95);
    for (auto* s : {&a, &b}) {
      s->enableCpml({.cells = 4});
      s->addLumpedPort({14, 14, 13, fdtd::Z, 50.0, pulse});
    }
    fdtd_vk::GpuEngine vk(ctx, a);
    fdtd_tg::TinyGpuEngine tg(cfg, b);
    WHEN("both advance 400 steps, compared every 25") {
      double peak = 0, worst = 0;
      for (int n = 0; n < 16; ++n) {
        vk.advance(25);
        tg.advance(25);
        track(vk, tg, peak, worst);
      }
      THEN("every field value agrees within 1e-5 of the fields' peak over the run, at every comparison") {
        REQUIRE(peak > 0);
        REQUIRE(worst / peak < 1e-5);
      }
      AND_THEN("the port voltage histories agree within 1e-5 of their peak at every step") {
        const auto& x = vk.edgeVoltage(0);
        const auto& y = tg.edgeVoltage(0);
        REQUIRE(x.size() == 400);
        REQUIRE(y.size() == 400);
        double vPeak = 0, vWorst = 0;
        for (std::size_t i = 0; i < x.size(); ++i) {
          vPeak = std::max(vPeak, std::abs(x[i]));
          vWorst = std::max(vWorst, std::abs(x[i] - y[i]));
        }
        REQUIRE(vPeak > 0);
        REQUIRE(vWorst / vPeak < 1e-5);
      }
    }
  }
}

SCENARIO("The TinyGPU and Vulkan engines report the same phasors", "[cross][phasor]") {
  GIVEN("a pulsed graded cavity on both engines, accumulating 300 E and H channels every 10 steps") {
    const auto cfg = testConfig();
    vkcore::Context ctx({});
    const auto edges = gradedEdges(20, 1.03);
    fdtd::Solver<float> a(fdtd::Grid(edges), 0.95), b(fdtd::Grid(edges), 0.95);
    seedPulse(a, 10, 10, 9);
    seedPulse(b, 10, 10, 9);
    std::vector<fdtd::PhasorChannel> channels;
    for (std::uint32_t n = 0; n < 300; ++n)
      channels.push_back(
          {n % 2 ? fdtd::Kind::E : fdtd::Kind::H, static_cast<fdtd::Axis>(n % 3),
           static_cast<std::uint32_t>(a.grid().nodeIndex(1 + n % 18, 1 + (n * 7) % 18, 1 + (n * 5) % 18))});
    const std::vector<double> freqs{5e9, 11e9};
    const double dt = a.dt();
    fdtd_vk::GpuEngine vk(ctx, a);
    fdtd_tg::TinyGpuEngine tg(cfg, b);
    const auto lv = vk.addPhasorList(channels, freqs), lt = tg.addPhasorList(channels, freqs);
    WHEN("both run 300 steps") {
      for (int s = 0; s < 30; ++s) {
        vk.advance(10);
        tg.advance(10);
        vk.accumulate(lv, 10 * dt);
        tg.accumulate(lt, 10 * dt);
      }
      THEN("every phasor agrees within 1e-5 of the peak") {
        double peak = 0, worst = 0;
        for (std::size_t f = 0; f < freqs.size(); ++f)
          for (std::size_t c = 0; c < channels.size(); ++c) {
            peak = std::max(peak, std::abs(vk.phasor(lv, f, c)));
            worst = std::max(worst, std::abs(vk.phasor(lv, f, c) - tg.phasor(lt, f, c)));
          }
        REQUIRE(peak > 0);
        REQUIRE(worst / peak < 1e-5);
      }
    }
  }
}

SCENARIO("The TinyGPU and Vulkan engines give the same S11 on a line through the absorbing boundary",
         "[cross][bodies]") {
  GIVEN("the PTFE-filled line of the Vulkan scenario, with a passive 100 ohm load") {
    const auto cfg = testConfig();
    vkcore::Context ctx({});
    const auto model = line_test::model(line_test::ptfeFill(), 10e-3, true);
    WHEN("the same run is made on both engines") {
      const auto vk = sim::runOnePort(model, line_test::options(), [&](fdtd::Solver<float>& s) {
        return std::make_unique<fdtd_vk::GpuEngine>(ctx, s);
      });
      const auto tg = sim::runOnePort(model, line_test::options(), [&](fdtd::Solver<float>& s) {
        return std::make_unique<fdtd_tg::TinyGpuEngine>(cfg, s);
      });
      THEN("both stop at the same step, and S11 agrees within 1e-6 of its magnitude at every frequency (1e-9 "
           "absolute where |S11| < 1e-3)") {
        REQUIRE(vk.steps == tg.steps);
        REQUIRE(vk.s.s11.size() == tg.s.s11.size());
        for (std::size_t i = 0; i < vk.s.s11.size(); ++i) {
          const double mag = std::abs(vk.s.s11[i]), diff = std::abs(vk.s.s11[i] - tg.s.s11[i]);
          INFO("point " << i << ": |S11| " << mag << ", |dS11| " << diff);
          REQUIRE(diff <= (mag >= 1e-3 ? 1e-6 * mag : 1e-9));
        }
      }
    }
  }
}
