#include <algorithm>
#include <catch2/catch_test_macros.hpp>
#include <catch2/generators/catch_generators.hpp>
#include <cmath>
#include <complex>
#include <cstdint>
#include <numbers>
#include <stdexcept>
#include <string>
#include <vector>

#include "core/bytes.hpp"
#include "fdtd_vk/gpu_engine.hpp"
#include "fdtd_vk/gpu_solver.hpp"
#include "sim/simulation.hpp"

#include "../line_into_boundary.hpp"

namespace {

#ifdef FDTD_VALIDATION
constexpr bool kValidation = true;
#else
constexpr bool kValidation = false;
#endif

// Largest |gpu - cpu| over all six field arrays, relative to the largest field value. `where` names the
// array and node of the worst difference (to tell operation-order noise in a slab from a port bug).
double relativeDifference(const fdtd::Solver<float>& cpu, const fdtd_vk::GpuSolver& gpu,
                          std::string* where = nullptr) {
  double maxDiff = 0, maxVal = 0;
  std::string worst;
  for (auto kind : {fdtd::Kind::E, fdtd::Kind::H})
    for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z}) {
      const auto c = cpu.field(kind, a);
      const auto g = gpu.field(kind, a);
      for (std::size_t i = 0; i < c.size(); ++i) {
        const double d = std::abs(double(c[i]) - double(g[i]));
        if (d > maxDiff) {
          maxDiff = d;
          worst = std::string(kind == fdtd::Kind::E ? "E" : "H") + "xyz"[a] + " node " + std::to_string(i) +
                  " cpu " + std::to_string(c[i]) + " gpu " + std::to_string(g[i]);
        }
        maxVal = std::max(maxVal, std::abs(double(c[i])));
      }
    }
  if (where)
    *where = worst + " (peak " + std::to_string(maxVal) + ")";
  return maxVal > 0 ? maxDiff / maxVal : maxDiff;
}

// Largest |a - b| over all six field arrays of two GPU runs, relative to the largest value in a.
double gpuDifference(const fdtd_vk::GpuSolver& a, const fdtd_vk::GpuSolver& b) {
  double maxDiff = 0, maxVal = 0;
  for (auto kind : {fdtd::Kind::E, fdtd::Kind::H})
    for (fdtd::Axis ax : {fdtd::X, fdtd::Y, fdtd::Z}) {
      const auto x = a.field(kind, ax), y = b.field(kind, ax);
      for (std::size_t i = 0; i < x.size(); ++i) {
        maxDiff = std::max(maxDiff, std::abs(double(x[i]) - double(y[i])));
        maxVal = std::max(maxVal, std::abs(double(x[i])));
      }
    }
  return maxVal > 0 ? maxDiff / maxVal : maxDiff;
}

// A GPU run's whole state as bytes (the six fields, the CPML psi, the ports' state and histories).
std::vector<std::uint8_t> stateBytes(const fdtd_vk::GpuSolver& g) {
  core::ByteWriter w;
  g.saveState(w);
  return w.bytes();
}

void seedPulse(fdtd::Solver<float>& s, std::size_t i, std::size_t j, std::size_t k) {
  s.mutableField(fdtd::Kind::E, fdtd::Z)[s.grid().nodeIndex(i, j, k)] = 1.0f;
}

} // namespace

SCENARIO("The GPU solver matches the CPU reference", "[gpu]") {
  GIVEN("a PEC cavity with an initial Ez pulse, on a uniform and on a graded grid") {
    vkcore::Context ctx({.validation = kValidation});
    const bool graded = GENERATE(false, true);
    std::array<std::vector<double>, 3> edges;
    for (int a = 0; a < 3; ++a) {
      double x = 0;
      edges[a].push_back(x);
      for (int i = 0; i < 24; ++i) {
        // graded: cells grow by 4% each, so neighbouring cell sizes differ
        x += 1e-3 * (graded ? std::pow(1.04, i) : 1.0);
        edges[a].push_back(x);
      }
    }
    fdtd::Solver<float> cpu(fdtd::Grid(edges), 0.95);
    seedPulse(cpu, 12, 12, 11);
    fdtd_vk::GpuSolver gpu(ctx, cpu);

    WHEN("both advance 200 steps") {
      for (int n = 0; n < 200; ++n)
        cpu.step();
      gpu.step(200);
      THEN("every field value agrees within 1e-4 of the peak (float rounding only)") {
        INFO(std::string(graded ? "graded" : "uniform") + " grid");
        REQUIRE(relativeDifference(cpu, gpu) < 1e-4);
      }
      AND_THEN("the validation layer reported no errors") {
        REQUIRE(ctx.validationErrors() == 0);
      }
    }
  }
}

SCENARIO("The GPU solver handles several materials through the palette index", "[gpu]") {
  GIVEN("a cavity holding a dielectric block, a lossy block and a PEC post") {
    vkcore::Context ctx({.validation = kValidation});
    std::array<std::vector<double>, 3> edges;
    for (auto& e : edges)
      for (int i = 0; i <= 24; ++i)
        e.push_back(1e-3 * i);
    fdtd::Solver<float> cpu(fdtd::Grid(edges), 0.95);
    std::vector<std::uint8_t> cellMat(24 * 24 * 24, 0);
    auto at = [](int i, int j, int k) { return static_cast<std::size_t>(i + 24 * (j + 24 * k)); };
    for (int k = 4; k < 10; ++k)
      for (int j = 4; j < 10; ++j)
        for (int i = 4; i < 10; ++i)
          cellMat[at(i, j, k)] = 1;
    for (int k = 14; k < 20; ++k)
      for (int j = 14; j < 20; ++j)
        for (int i = 14; i < 20; ++i)
          cellMat[at(i, j, k)] = 2;
    cellMat[at(12, 12, 4)] = 3;
    cpu.setMaterials({{1.0, 0.0, false}, {4.4, 0.0, false}, {1.0, 5.0, false}, {1.0, 0.0, true}}, cellMat);
    seedPulse(cpu, 12, 12, 11);
    fdtd_vk::GpuSolver gpu(ctx, cpu);

    WHEN("both advance 200 steps") {
      for (int n = 0; n < 200; ++n)
        cpu.step();
      gpu.step(200);
      THEN("fields agree within 1e-4 of the peak") {
        REQUIRE(relativeDifference(cpu, gpu) < 1e-4);
      }
      AND_THEN("the palette holds far fewer entries than nodes") {
        REQUIRE(gpu.paletteMaterials() > 3);
        REQUIRE(gpu.paletteMaterials() <= 256);
      }
      AND_THEN("the validation layer reported no errors") {
        REQUIRE(ctx.validationErrors() == 0);
      }
    }
  }
}

SCENARIO("The GPU solver matches the CPU reference with CPML and a lumped port", "[gpu]") {
  GIVEN("a graded 28-cell box with a 4-cell CPML on every wall and a 50 ohm port driven by a pulse") {
    vkcore::Context ctx({.validation = kValidation});
    std::array<std::vector<double>, 3> edges;
    for (auto& e : edges) {
      double x = 0;
      e.push_back(x);
      for (int i = 0; i < 28; ++i)
        e.push_back(x += 1e-3 * std::pow(1.02, i));
    }
    fdtd::Solver<float> cpu(fdtd::Grid(edges), 0.95);
    const int variant = GENERATE(0, 1, 2); // 0: both, 1: CPML only (seeded pulse), 2: port only
    INFO("variant " << variant << " (0 both, 1 CPML only, 2 port only)");
    if (variant != 2)
      cpu.enableCpml({.cells = 4});
    if (variant != 1)
      cpu.addLumpedPort({14, 14, 13, fdtd::Z, 50.0, [](double t) {
                           const double tau = 2e-11, u = (t - 4 * tau) / tau;
                           return -u * std::exp(-u * u);
                         }});
    else
      seedPulse(cpu, 14, 14, 13);
    fdtd_vk::GpuSolver gpu(ctx, cpu);

    WHEN("both advance 150 steps (more than one submit)") {
      for (int n = 0; n < 150; ++n)
        cpu.step();
      gpu.step(150);
      THEN("every field value agrees within 1e-4 of the peak (1e-3 with both: the CPML has absorbed most "
           "of the port's field by step 150, so the same float noise is a larger share of what is left)") {
        std::string where;
        const double diff = relativeDifference(cpu, gpu, &where);
        INFO("worst: " << where);
        REQUIRE(diff < (variant == 0 ? 1e-3 : 1e-4));
      }
      if (variant != 1) {
        AND_THEN("the logged port voltage matches the CPU's last port voltage within 1e-3 relative") {
          const double cpuV = cpu.e(fdtd::Z, 14, 14, 13) * (edges[2][14] - edges[2][13]);
          REQUIRE(gpu.portVoltage(0).size() == 150);
          REQUIRE(std::abs(gpu.portVoltage(0).back() - cpuV) <= 1e-3 * std::abs(cpuV) + 1e-12);
        }
      }
      AND_THEN("the validation layer reported no errors") {
        REQUIRE(ctx.validationErrors() == 0);
      }
    }
  }
}

SCENARIO("The CPML fold computes what the two CPML passes did", "[gpu][cpml_fold]") {
  GIVEN("a graded 28-cell box with a CPML of 2 or 8 cells on every wall, a dielectric and a lossy block that "
        "reach into the CPML, and a 50 ohm port driven by a pulse") {
    vkcore::Context ctx({.validation = kValidation});
    const int cells = GENERATE(2, 8); // the prototype's checks used 2 and 32; 8 keeps the box's interior
    INFO("CPML cells " << cells);
    std::array<std::vector<double>, 3> edges;
    for (auto& e : edges) {
      double x = 0;
      e.push_back(x);
      for (int i = 0; i < 28; ++i)
        e.push_back(x += 1e-3 * std::pow(1.02, i));
    }
    fdtd::Solver<float> cpu(fdtd::Grid(edges), 0.95);
    // Materials on every edge direction inside the layers, so the folded E terms read each component's own
    // palette entry (the fold computes that index from the axis and term, not from the component).
    std::vector<std::uint8_t> cellMat(28 * 28 * 28, 0);
    auto at = [](int i, int j, int k) { return static_cast<std::size_t>(i + 28 * (j + 28 * k)); };
    for (int k = 0; k < 28; ++k)
      for (int j = 0; j < 28; ++j)
        for (int i = 0; i < 28; ++i) {
          if (i < 10 && j < 12 && k < 14)
            cellMat[at(i, j, k)] = 1;
          else if (i > 18 && j > 16 && k > 20)
            cellMat[at(i, j, k)] = 2;
        }
    cpu.setMaterials({{1.0, 0.0, false}, {4.4, 0.0, false}, {2.0, 5.0, false}}, cellMat);
    cpu.enableCpml({.cells = static_cast<std::size_t>(cells)});
    cpu.addLumpedPort({14, 14, 13, fdtd::Z, 50.0, [](double t) {
                         const double tau = 2e-11, u = (t - 4 * tau) / tau;
                         return -u * std::exp(-u * u);
                       }});
    using fdtd_vk::StepKernel;
    fdtd_vk::GpuSolver fold(ctx, cpu), twoPass(ctx, cpu, StepKernel::TwoPass);
    fdtd_vk::GpuSolver preciseFold(ctx, cpu, StepKernel::PreciseFold);
    fdtd_vk::GpuSolver preciseTwoPass(ctx, cpu, StepKernel::PreciseTwoPass);

    WHEN("each advances 400 steps (the pulse reaches every wall and comes back)") {
      for (auto* g : {&fold, &twoPass, &preciseFold, &preciseTwoPass})
        g->step(400);
      THEN("with every update `precise`, the folded and the two-pass step agree bit for bit: fields, psi, "
           "port state and port voltages") {
        REQUIRE(stateBytes(preciseFold) == stateBytes(preciseTwoPass));
        REQUIRE(preciseFold.portVoltage(0) == preciseTwoPass.portVoltage(0));
      }
      AND_THEN(
          "the production fold's port voltage, at every step, agrees with the two-pass step's within 1e-5 "
          "of its peak (rounding: the compilers contract the two expressions into FMAs differently; "
          "2e-8 in S11 on the sample boards). The end fields are not the measure: by step 400 the CPML "
          "has absorbed most of the pulse, so the same rounding is a large share of what is left") {
        const auto& vf = fold.portVoltage(0);
        const auto& vt = twoPass.portVoltage(0);
        REQUIRE(vf.size() == vt.size());
        double peak = 0, diff = 0;
        for (std::size_t s = 0; s < vt.size(); ++s) {
          peak = std::max(peak, std::abs(vt[s]));
          diff = std::max(diff, std::abs(vf[s] - vt[s]));
        }
        INFO("port voltage: max difference " << diff << " of peak " << peak << "; end fields "
                                             << gpuDifference(twoPass, fold) << " of what is left");
        REQUIRE(diff <= 1e-5 * peak);
      }
      AND_THEN("the CPML acted (the run without it differs by far more than rounding) and the validation "
               "layer reported no errors") {
        fdtd::Solver<float> bare(fdtd::Grid(edges), 0.95);
        bare.setMaterials({{1.0, 0.0, false}, {4.4, 0.0, false}, {2.0, 5.0, false}}, cellMat);
        bare.addLumpedPort({14, 14, 13, fdtd::Z, 50.0, [](double t) {
                              const double tau = 2e-11, u = (t - 4 * tau) / tau;
                              return -u * std::exp(-u * u);
                            }});
        fdtd_vk::GpuSolver noCpml(ctx, bare);
        noCpml.step(400);
        REQUIRE(gpuDifference(fold, noCpml) > 1e-2);
        REQUIRE(ctx.validationErrors() == 0);
      }
    }
  }
}

SCENARIO("The GPU phasor accumulator matches a double-precision DFT of the same samples", "[gpu][phasor]") {
  GIVEN("a graded cavity with a pulse, and sample lists holding E and H channels at scattered nodes") {
    vkcore::Context ctx({.validation = kValidation});
    std::array<std::vector<double>, 3> edges;
    for (auto& e : edges) {
      double x = 0;
      e.push_back(x);
      for (int i = 0; i < 24; ++i)
        e.push_back(x += 1e-3 * std::pow(1.03, i));
    }
    fdtd::Solver<float> cpu(fdtd::Grid(edges), 0.95);
    seedPulse(cpu, 12, 12, 11);
    fdtd_vk::GpuSolver gpu(ctx, cpu);
    const fdtd::Grid& g = cpu.grid();
    std::vector<fdtd_vk::PhasorChannel> channels;
    for (std::uint32_t n = 0; n < 700; ++n) {
      const std::size_t i = 1 + n % 22, j = 1 + (n * 7) % 22, k = 1 + (n * 13) % 22;
      channels.push_back({n % 2 ? fdtd::Kind::E : fdtd::Kind::H, static_cast<fdtd::Axis>(n % 3),
                          static_cast<std::uint32_t>(g.nodeIndex(i, j, k))});
    }
    const std::vector<double> freqs{4e9, 9e9, 15e9};
    const std::size_t list = gpu.addPhasorList(channels, freqs);

    WHEN("it accumulates every 10 steps for 600 steps") {
      const std::uint32_t every = 10;
      const double weight = every * cpu.dt();
      std::vector<std::complex<double>> ref(freqs.size() * channels.size());
      for (std::uint32_t s = 0; s < 60; ++s) {
        gpu.step(every);
        gpu.accumulate(list, weight);
        const double tE = static_cast<double>(gpu.stepsDone()) * cpu.dt();
        for (std::size_t c = 0; c < channels.size(); ++c) {
          const auto& ch = channels[c];
          const double v = gpu.field(ch.kind, ch.component)[ch.node];
          const double t = ch.kind == fdtd::Kind::E ? tE : tE - 0.5 * cpu.dt();
          for (std::size_t f = 0; f < freqs.size(); ++f)
            ref[f * channels.size() + c] +=
                v * weight * std::polar(1.0, -2 * std::numbers::pi * freqs[f] * t);
        }
      }
      THEN("every phasor agrees within 1e-4 of the peak magnitude") {
        double peak = 0, worst = 0;
        for (const auto& r : ref)
          peak = std::max(peak, std::abs(r));
        for (std::size_t f = 0; f < freqs.size(); ++f)
          for (std::size_t c = 0; c < channels.size(); ++c)
            worst = std::max(worst, std::abs(gpu.phasor(list, f, c) - ref[f * channels.size() + c]));
        INFO("peak " << peak << ", worst difference " << worst);
        REQUIRE(peak > 0);
        REQUIRE(worst / peak < 1e-4);
      }
      AND_THEN("the validation layer reported no errors") {
        REQUIRE(ctx.validationErrors() == 0);
      }
    }
  }
}

SCENARIO("The GPU phasor accumulator keeps its precision over many samples", "[gpu][phasor]") {
  GIVEN("a static Ez value and a sample list of one channel at one frequency") {
    vkcore::Context ctx({.validation = kValidation});
    std::array<std::vector<double>, 3> edges;
    for (auto& e : edges) {
      double x = 0;
      e.push_back(x);
      for (int i = 0; i < 24; ++i)
        e.push_back(x += 1e-3);
    }
    fdtd::Solver<float> cpu(fdtd::Grid(edges), 0.95);
    seedPulse(cpu, 12, 12, 11);
    fdtd_vk::GpuSolver gpu(ctx, cpu);
    const std::vector<fdtd_vk::PhasorChannel> channels{
        {fdtd::Kind::E, fdtd::Z, static_cast<std::uint32_t>(cpu.grid().nodeIndex(12, 12, 11))}};
    const std::size_t list = gpu.addPhasorList(channels, {4e9});

    WHEN("it adds the same sample 20000 times without stepping") {
      constexpr int kSamples = 20000;
      const double weight = 1e-3;
      for (int n = 0; n < kSamples; ++n)
        gpu.accumulate(list, weight);
      THEN("the sum is within 1e-5 of n times the weighted sample (a plain fp32 sum is off by about 1e-4)") {
        const double expected = kSamples * static_cast<double>(static_cast<float>(weight));
        const double got = gpu.phasor(list, 0, 0).real();
        INFO("expected " << expected << ", got " << got);
        REQUIRE(std::abs(got - expected) / expected < 1e-5);
      }
    }
  }
}

SCENARIO("The GPU phasor accumulator does not lose small samples added to a large sum", "[gpu][phasor]") {
  GIVEN("a static Ez value and a sample list of one channel at one frequency") {
    vkcore::Context ctx({.validation = kValidation});
    std::array<std::vector<double>, 3> edges;
    for (auto& e : edges) {
      double x = 0;
      e.push_back(x);
      for (int i = 0; i < 24; ++i)
        e.push_back(x += 1e-3);
    }
    fdtd::Solver<float> cpu(fdtd::Grid(edges), 0.95);
    seedPulse(cpu, 12, 12, 11);
    fdtd_vk::GpuSolver gpu(ctx, cpu);
    const std::vector<fdtd_vk::PhasorChannel> channels{
        {fdtd::Kind::E, fdtd::Z, static_cast<std::uint32_t>(cpu.grid().nodeIndex(12, 12, 11))}};
    const std::size_t list = gpu.addPhasorList(channels, {4e9});

    WHEN("it adds one sample of 1e8, then 30000 samples of 1, without stepping") {
      constexpr int kSmall = 30000;
      gpu.accumulate(list, 1e8);
      for (int n = 0; n < kSmall; ++n)
        gpu.accumulate(list, 1.0);
      THEN("the sum is within 1e-6 of 1e8 + 30000 (a plain fp32 sum stays at 1e8, whose spacing is 8)") {
        const double expected = 1e8 + kSmall;
        const double got = gpu.phasor(list, 0, 0).real();
        INFO("expected " << expected << ", got " << got);
        REQUIRE(std::abs(got - expected) / expected < 1e-6);
      }
    }
  }
}

SCENARIO("The GPU and CPU engines report the same phasors", "[gpu][phasor]") {
  GIVEN("the same pulsed cavity run on both engines, accumulating E and H channels every 10 steps") {
    vkcore::Context ctx({.validation = kValidation});
    std::array<std::vector<double>, 3> edges;
    for (auto& e : edges) {
      double x = 0;
      e.push_back(x);
      for (int i = 0; i < 20; ++i)
        e.push_back(x += 1e-3 * std::pow(1.03, i));
    }
    fdtd::Solver<float> a(fdtd::Grid(edges), 0.95), b(fdtd::Grid(edges), 0.95);
    seedPulse(a, 10, 10, 9);
    seedPulse(b, 10, 10, 9);
    auto cpu = sim::makeCpuEngine(a);
    fdtd_vk::GpuEngine gpu(ctx, b);
    std::vector<fdtd::PhasorChannel> channels;
    for (std::uint32_t n = 0; n < 300; ++n)
      channels.push_back(
          {n % 2 ? fdtd::Kind::E : fdtd::Kind::H, static_cast<fdtd::Axis>(n % 3),
           static_cast<std::uint32_t>(a.grid().nodeIndex(1 + n % 18, 1 + (n * 7) % 18, 1 + (n * 5) % 18))});
    const std::vector<double> freqs{5e9, 11e9};
    const auto lc = cpu->addPhasorList(channels, freqs), lg = gpu.addPhasorList(channels, freqs);
    WHEN("both run 300 steps") {
      for (int s = 0; s < 30; ++s) {
        cpu->advance(10);
        gpu.advance(10);
        cpu->accumulate(lc, 10 * a.dt());
        gpu.accumulate(lg, 10 * b.dt());
      }
      THEN("the phasors agree within 1e-3 of the peak (the fields differ by float rounding)") {
        double peak = 0, worst = 0;
        for (std::size_t f = 0; f < freqs.size(); ++f)
          for (std::size_t c = 0; c < channels.size(); ++c) {
            peak = std::max(peak, std::abs(cpu->phasor(lc, f, c)));
            worst = std::max(worst, std::abs(cpu->phasor(lc, f, c) - gpu.phasor(lg, f, c)));
          }
        REQUIRE(peak > 0);
        REQUIRE(worst / peak < 1e-3);
      }
    }
  }
}

SCENARIO("The GPU solver matches the CPU reference with a lumped R, L, C part on an edge", "[gpu][lumped]") {
  GIVEN("a graded 20-cell PEC box, a 50 ohm port driven by a pulse and a bead-like parallel 600 ohm, 5 nH, "
        "0.5 pF part on another edge") {
    vkcore::Context ctx({.validation = kValidation});
    std::array<std::vector<double>, 3> edges;
    for (auto& e : edges) {
      double x = 0;
      e.push_back(x);
      for (int i = 0; i < 20; ++i)
        e.push_back(x += 1e-3 * std::pow(1.02, i));
    }
    fdtd::Solver<float> cpu(fdtd::Grid(edges), 0.95);
    cpu.addLumpedPort({10, 10, 9, fdtd::Z, 50.0, [](double t) {
                         const double tau = 2e-11, u = (t - 4 * tau) / tau;
                         return -u * std::exp(-u * u);
                       }});
    fdtd::LumpedPort part{6, 10, 9, fdtd::Z, 600.0, [](double) { return 0.0; }};
    part.inductance = 5e-9;
    part.capacitance = 0.5e-12;
    cpu.addLumpedPort(part);
    fdtd_vk::GpuSolver gpu(ctx, cpu);
    WHEN("both advance 400 steps") {
      for (int n = 0; n < 400; ++n)
        cpu.step();
      gpu.step(400);
      THEN("every field value agrees within 1e-3 of the peak (float rounding), and the part's own voltage "
           "within 1e-3 relative") {
        std::string where;
        const double diff = relativeDifference(cpu, gpu, &where);
        INFO("worst: " << where);
        REQUIRE(diff < 1e-3);
        const double cpuV = cpu.e(fdtd::Z, 6, 10, 9) * (edges[2][10] - edges[2][9]);
        REQUIRE(std::abs(cpuV) > 0);
        REQUIRE(std::abs(gpu.portVoltage(1).back() - cpuV) <= 1e-3 * std::abs(cpuV) + 1e-12);
      }
      AND_THEN("the validation layer reported no errors") {
        REQUIRE(ctx.validationErrors() == 0);
      }
    }
  }
}

SCENARIO("A passive lumped load keeps no voltage history; the driven port and a checkpoint are unaffected",
         "[gpu][lumped][checkpoint]") {
  GIVEN("a graded 20-cell PEC box, a 50 ohm port driven by a pulse and a 600 ohm load on another edge, "
        "once with the load recording its voltage and once not") {
    vkcore::Context ctx({.validation = kValidation});
    std::array<std::vector<double>, 3> edges;
    for (auto& e : edges) {
      double x = 0;
      e.push_back(x);
      for (int i = 0; i < 20; ++i)
        e.push_back(x += 1e-3 * std::pow(1.02, i));
    }
    auto build = [&](bool record) {
      fdtd::Solver<float> cpu(fdtd::Grid(edges), 0.95);
      cpu.addLumpedPort({10, 10, 9, fdtd::Z, 50.0, [](double t) {
                           const double tau = 2e-11, u = (t - 4 * tau) / tau;
                           return -u * std::exp(-u * u);
                         }});
      fdtd::LumpedPort load{6, 10, 9, fdtd::Z, 600.0, [](double) { return 0.0; }};
      load.record = record;
      cpu.addLumpedPort(load);
      return cpu;
    };
    const auto cpuKeep = build(true), cpuDrop = build(false);
    fdtd_vk::GpuSolver keep(ctx, cpuKeep), drop(ctx, cpuDrop);
    WHEN("both advance 300 steps") {
      keep.step(300);
      drop.step(300);
      THEN("the load's history is empty when it does not record and 300 samples when it does") {
        REQUIRE(drop.portVoltage(1).empty());
        REQUIRE(drop.portSourceVoltage(1).empty());
        REQUIRE(keep.portVoltage(1).size() == 300);
      }
      AND_THEN("the driven port's voltage and source are identical in both") {
        REQUIRE(drop.portVoltage(0) == keep.portVoltage(0));
        REQUIRE(drop.portSourceVoltage(0) == keep.portSourceVoltage(0));
      }
      AND_THEN("the saved state is smaller by the load's two histories, and restoring it continues the run "
               "identically") {
        core::ByteWriter wk, wd;
        keep.saveState(wk);
        drop.saveState(wd);
        REQUIRE(wk.bytes().size() - wd.bytes().size() == 2 * (300 * sizeof(double) + sizeof(std::uint64_t)));
        fdtd_vk::GpuSolver resumed(ctx, cpuDrop);
        core::ByteReader r(wd.bytes());
        resumed.restoreState(r);
        REQUIRE(r.atEnd());
        resumed.step(100);
        drop.step(100);
        REQUIRE(resumed.portVoltage(0) == drop.portVoltage(0));
      }
      AND_THEN("the validation layer reported no errors") {
        REQUIRE(ctx.validationErrors() == 0);
      }
    }
  }
}

SCENARIO("The GPU accumulator really is compensated: 20 000 small terms added to a large one are kept",
         "[gpu][phasor]") {
  GIVEN("a field node held at 1.0, a phasor at 0 Hz (cos 1, sin 0), and no time stepping") {
    vkcore::Context ctx({.validation = kValidation});
    const auto grid = fdtd::Grid::uniform({6, 6, 6}, {6e-3, 6e-3, 6e-3});
    fdtd::Solver<float> cpuSolver(grid, 0.95);
    seedPulse(cpuSolver, 3, 3, 3);
    fdtd_vk::GpuSolver gpu(ctx, cpuSolver);
    const std::vector<fdtd::PhasorChannel> channels{
        {fdtd::Kind::E, fdtd::Z, static_cast<std::uint32_t>(grid.nodeIndex(3, 3, 3))}};
    const auto list = gpu.addPhasorList(channels, {0.0});
    WHEN("one sample with weight 1e8 is accumulated, then 20 000 samples with weight 1") {
      gpu.accumulate(list, 1e8);
      for (int n = 0; n < 20000; ++n)
        gpu.accumulate(list, 1.0);
      THEN("the phasor is 1.0002e8 within 1e-6 relative (a plain float sum stays at 1e8: its spacing "
           "there is 8, so each added 1 is lost)") {
        const double expect = 1.0002e8;
        const double got = gpu.phasor(list, 0, 0).real();
        INFO("got " << got << ", expected " << expect << ", plain float sum would give 1e8");
        REQUIRE(std::abs(got - expect) <= 1e-6 * expect);
        REQUIRE(std::abs(gpu.phasor(list, 0, 0).imag()) <= 1e-6 * expect);
      }
      AND_THEN("the validation layer reported no errors") {
        REQUIRE(ctx.validationErrors() == 0);
      }
    }
  }
}

SCENARIO("A device with a low workgroup limit runs the grid-stride loop and gets the same fields",
         "[gpu][dispatch]") {
  GIVEN("a CPML box with a pulsed port, run once with one invocation per element and once capped at 3 "
        "workgroups per phase (768 invocations, so each loops over about 30 nodes)") {
    vkcore::Context ctx({.validation = kValidation});
    std::array<std::vector<double>, 3> edges;
    for (auto& e : edges) {
      double x = 0;
      e.push_back(x);
      for (int i = 0; i < 28; ++i)
        e.push_back(x += 1e-3 * std::pow(1.02, i));
    }
    fdtd::Solver<float> cpu(fdtd::Grid(edges), 0.95);
    cpu.enableCpml({.cells = 4});
    cpu.addLumpedPort({14, 14, 13, fdtd::Z, 50.0, [](double t) {
                         const double tau = 2e-11, u = (t - 4 * tau) / tau;
                         return -u * std::exp(-u * u);
                       }});
    fdtd_vk::GpuSolver full(ctx, cpu), capped(ctx, cpu);
    capped.capWorkgroups(3);

    WHEN("both advance 150 steps") {
      full.step(150);
      capped.step(150);
      THEN("every field value and the logged port voltage are identical") {
        for (auto kind : {fdtd::Kind::E, fdtd::Kind::H})
          for (fdtd::Axis ax : {fdtd::X, fdtd::Y, fdtd::Z}) {
            const auto x = full.field(kind, ax), y = capped.field(kind, ax);
            REQUIRE(std::equal(x.begin(), x.end(), y.begin(), y.end()));
          }
        REQUIRE(full.portVoltage(0) == capped.portVoltage(0));
      }
      AND_THEN("the fields moved and there are no validation errors") {
        double peak = 0;
        for (float v : capped.field(fdtd::Kind::E, fdtd::Z))
          peak = std::max(peak, std::abs(double(v)));
        REQUIRE(peak > 0);
        REQUIRE(ctx.validationErrors() == 0);
      }
    }
  }
  GIVEN("a cap of zero workgroups") {
    vkcore::Context ctx({.validation = kValidation});
    fdtd::Solver<float> cpu(fdtd::Grid::uniform({8, 8, 8}, {0.008, 0.008, 0.008}), 0.95);
    fdtd_vk::GpuSolver gpu(ctx, cpu);
    THEN("it is refused, since a dispatch of no workgroups would skip the phase") {
      REQUIRE_THROWS_AS(gpu.capWorkgroups(0), std::invalid_argument);
    }
  }
}

SCENARIO("Staged device memory (discrete-GPU path) gives the same result as the unified path",
         "[gpu][staged]") {
  GIVEN("the same CPML box with a pulsed port and a phasor list, run on a unified and on a staged context") {
    vkcore::Context unified({.validation = kValidation});
    vkcore::Context staged({.validation = kValidation, .stagedBuffers = true});
    REQUIRE_FALSE(staged.unifiedMemory());
    std::array<std::vector<double>, 3> edges;
    for (auto& e : edges) {
      double x = 0;
      e.push_back(x);
      for (int i = 0; i < 28; ++i)
        e.push_back(x += 1e-3 * std::pow(1.02, i));
    }
    fdtd::Solver<float> cpu(fdtd::Grid(edges), 0.95);
    cpu.enableCpml({.cells = 4});
    cpu.addLumpedPort({14, 14, 13, fdtd::Z, 50.0, [](double t) {
                         const double tau = 2e-11, u = (t - 4 * tau) / tau;
                         return -u * std::exp(-u * u);
                       }});
    fdtd_vk::GpuSolver a(unified, cpu), b(staged, cpu);
    const std::vector<fdtd::PhasorChannel> channels = {
        {fdtd::Kind::E, fdtd::Z, static_cast<std::uint32_t>(cpu.grid().nodeIndex(14, 14, 13))},
        {fdtd::Kind::H, fdtd::X, static_cast<std::uint32_t>(cpu.grid().nodeIndex(10, 12, 12))}};
    const std::vector<double> freqs = {2.0e9, 3.1e9};
    const auto la = a.addPhasorList(channels, freqs), lb = b.addPhasorList(channels, freqs);

    WHEN("both advance 150 steps (more than two submits), sampling the phasors every 5 steps") {
      for (int n = 0; n < 150; n += 5) {
        a.step(5);
        b.step(5);
        a.accumulate(la, 5 * cpu.dt());
        b.accumulate(lb, 5 * cpu.dt());
      }
      THEN("every field value is identical (same kernels, same arithmetic)") {
        for (auto kind : {fdtd::Kind::E, fdtd::Kind::H})
          for (fdtd::Axis ax : {fdtd::X, fdtd::Y, fdtd::Z}) {
            const auto x = a.field(kind, ax), y = b.field(kind, ax);
            REQUIRE(std::equal(x.begin(), x.end(), y.begin(), y.end()));
          }
      }
      AND_THEN("the logged port voltage and the phasors are identical") {
        REQUIRE(a.portVoltage(0) == b.portVoltage(0));
        for (std::size_t k = 0; k < freqs.size(); ++k)
          for (std::size_t c = 0; c < channels.size(); ++c)
            REQUIRE(a.phasor(la, k, c) == b.phasor(lb, k, c));
      }
      AND_THEN("the fields moved (the comparison is not of two zero arrays) and no validation errors") {
        double peak = 0;
        for (float v : b.field(fdtd::Kind::E, fdtd::Z))
          peak = std::max(peak, std::abs(double(v)));
        REQUIRE(peak > 0);
        REQUIRE(staged.validationErrors() == 0);
      }
    }
  }
}

SCENARIO(
    "The GPU engine gives the CPU's S11 on a line with metal and dielectric bodies that runs through the "
    "absorbing boundary, with a passive load",
    "[gpu][bodies]") {
  GIVEN("the PTFE-filled line of the CPU scenario (bodies through the CPML, a body hanging below the "
        "surface) with "
        "a passive 100 ohm load at the strip's start") {
    vkcore::Context ctx({.validation = kValidation});
    const auto model = line_test::model(line_test::ptfeFill(), 10e-3, true);
    REQUIRE(model.ports.size() == 2);
    WHEN("the same run is made on the CPU and on the GPU engine") {
      const auto cpu = sim::runOnePort(model, line_test::options(), sim::makeCpuEngine);
      const auto gpu = sim::runOnePort(model, line_test::options(), [&](fdtd::Solver<float>& s) {
        return std::make_unique<fdtd_vk::GpuEngine>(ctx, s);
      });
      THEN("S11 agrees within 2e-3 at every frequency (float operation order only) and both stop on decay") {
        REQUIRE(cpu.s.s11.size() == gpu.s.s11.size());
        for (std::size_t i = 0; i < cpu.s.s11.size(); ++i) {
          INFO("point " << i << ": cpu " << std::abs(cpu.s.s11[i]) << ", gpu " << std::abs(gpu.s.s11[i]));
          REQUIRE(std::abs(cpu.s.s11[i] - gpu.s.s11[i]) < 2e-3);
        }
        REQUIRE_FALSE(cpu.atLimit);
        REQUIRE_FALSE(gpu.atLimit);
      }
      AND_THEN("the validation layer reported no errors") {
        REQUIRE(ctx.validationErrors() == 0);
      }
    }
  }
}

SCENARIO("A sample queued for the next submission counts the same as one run at once, also twice in a row",
         "[gpu][phasor][staged]") {
  // accumulate() only queues its dispatch; the next step() records it first, and a read runs it
  // (gpu_solver.hpp). Two samples with no step between must both count, the first with its own trig table.
  auto stagedOption = GENERATE(false, true);
  GIVEN(std::string("a pulsed cavity and one phasor list on a ") + (stagedOption ? "staged" : "unified") +
        " context, built twice") {
    vkcore::Context ctx({.validation = kValidation, .stagedBuffers = stagedOption});
    std::array<std::vector<double>, 3> edges;
    for (auto& e : edges) {
      double x = 0;
      e.push_back(x);
      for (int i = 0; i < 20; ++i)
        e.push_back(x += 1e-3 * std::pow(1.03, i));
    }
    fdtd::Solver<float> cpu(fdtd::Grid(edges), 0.95);
    seedPulse(cpu, 10, 10, 9);
    fdtd_vk::GpuSolver a(ctx, cpu), b(ctx, cpu);
    const std::vector<fdtd::PhasorChannel> channels = {
        {fdtd::Kind::E, fdtd::Z, static_cast<std::uint32_t>(cpu.grid().nodeIndex(10, 10, 9))},
        {fdtd::Kind::H, fdtd::Y, static_cast<std::uint32_t>(cpu.grid().nodeIndex(8, 11, 10))}};
    const std::vector<double> freqs = {3e9, 7e9};
    const auto la = a.addPhasorList(channels, freqs), lb = b.addPhasorList(channels, freqs);
    const double w1 = 4 * cpu.dt(), w2 = 7 * cpu.dt();

    WHEN("a queues two samples back to back while b reads its phasors between them, then both step on") {
      a.step(12);
      b.step(12);
      a.accumulate(la, w1);
      a.accumulate(la, w2); // the first is still queued here
      b.accumulate(lb, w1);
      (void)b.phasor(lb, 0, 0); // a read runs the queued sample at once
      b.accumulate(lb, w2);
      for (int n = 0; n < 5; ++n) { // the next samples ride in the step submissions
        a.step(9);
        b.step(9);
        a.accumulate(la, w1);
        b.accumulate(lb, w1);
      }
      THEN("every phasor is identical, bit for bit") {
        for (std::size_t k = 0; k < freqs.size(); ++k)
          for (std::size_t c = 0; c < channels.size(); ++c)
            REQUIRE(a.phasor(la, k, c) == b.phasor(lb, k, c));
      }
      AND_THEN("both samples counted: a list that took only the first differs") {
        fdtd_vk::GpuSolver one(ctx, cpu);
        const auto lo = one.addPhasorList(channels, freqs);
        one.step(12);
        one.accumulate(lo, w1);
        for (int n = 0; n < 5; ++n) {
          one.step(9);
          one.accumulate(lo, w1);
        }
        REQUIRE(one.phasor(lo, 0, 0) != a.phasor(la, 0, 0));
        REQUIRE(ctx.validationErrors() == 0);
      }
    }
  }
}

SCENARIO("A GPU engine frees the CPU solver it was built from and still runs the same", "[gpu][memory]") {
  GIVEN("two identical solvers with CPML and a seeded pulse, one for a GpuSolver and one for a GpuEngine") {
    vkcore::Context ctx({.validation = kValidation});
    std::array<std::vector<double>, 3> edges;
    for (auto& e : edges)
      for (int i = 0; i <= 20; ++i)
        e.push_back(1e-3 * i);
    fdtd::Solver<float> kept(fdtd::Grid(edges), 0.95), freed(fdtd::Grid(edges), 0.95);
    for (auto* s : {&kept, &freed}) {
      s->enableCpml({.cells = 4});
      s->mutableField(fdtd::Kind::E, fdtd::Z)[s->grid().nodeIndex(10, 10, 10)] = 1.0f;
    }
    fdtd_vk::GpuSolver plain(ctx, kept);
    fdtd_vk::GpuEngine engine(ctx, freed);
    WHEN("both run 200 steps") {
      plain.step(200);
      engine.advance(200);
      THEN("the engine's solver is released, the plain one is not, and Ez is identical, bit for bit") {
        REQUIRE(freed.released());
        REQUIRE_FALSE(kept.released());
        REQUIRE(freed.hostBytes() < freed.grid().nodeCount());
        const auto a = plain.field(fdtd::Kind::E, fdtd::Z), b = engine.field(fdtd::Kind::E, fdtd::Z);
        REQUIRE(std::equal(a.begin(), a.end(), b.begin(), b.end()));
      }
      AND_THEN("the validation layer reported no errors") {
        REQUIRE(ctx.validationErrors() == 0);
      }
    }
  }
}

SCENARIO("On a discrete GPU a run keeps no staging copy of its large buffers", "[gpu][memory]") {
  GIVEN("the PTFE line with a passive load, run on a context that stages like a discrete GPU and on one that "
        "does not") {
    vkcore::Context staged({.validation = kValidation, .stagedBuffers = true});
    vkcore::Context plain({.validation = kValidation});
    const auto model = line_test::model(line_test::ptfeFill(), 10e-3, true);
    const std::size_t fieldBytes = model.grid.nodeCount() * sizeof(float);
    std::uint64_t duringRun = 0, afterRead = 0, afterSave = 0;
    sim::RunOptions opt = line_test::options();
    opt.onSample = [&](sim::Engine&, double, double) {
      duringRun = std::max<std::uint64_t>(duringRun, staged.stagingBytes());
    };
    opt.onFinish = [&](sim::Engine& e) {
      (void)e.field(fdtd::Kind::E, fdtd::Z); // a field read brings that one component's copy back
      afterRead = staged.stagingBytes();
      core::ByteWriter w;
      e.saveState(w); // and a checkpoint gives every copy back once it has the bytes
      afterSave = staged.stagingBytes();
    };
    WHEN("the same run is made on both") {
      const auto a = sim::runOnePort(model, opt, [&](fdtd::Solver<float>& s) {
        return std::make_unique<fdtd_vk::GpuEngine>(staged, s);
      });
      sim::RunOptions plainOpt = line_test::options();
      const auto b = sim::runOnePort(model, plainOpt, [&](fdtd::Solver<float>& s) {
        return std::make_unique<fdtd_vk::GpuEngine>(plain, s);
      });
      THEN("while stepping it holds staging for the small port buffer only, and its peak stays under one "
           "field buffer") {
        REQUIRE(duringRun > 0);
        REQUIRE(duringRun < 1u << 20);
        REQUIRE(staged.peakStagingBytes() < fieldBytes + (1u << 20));
      }
      AND_THEN("a field read adds one field buffer's copy, and a checkpoint gives it back") {
        REQUIRE(afterRead >= duringRun + fieldBytes);
        REQUIRE(afterSave == duringRun);
      }
      AND_THEN("S11 is identical to the unstaged run, bit for bit") {
        REQUIRE(a.s.s11.size() == b.s.s11.size());
        for (std::size_t i = 0; i < a.s.s11.size(); ++i)
          REQUIRE(a.s.s11[i] == b.s.s11[i]);
      }
      AND_THEN("the validation layer reported no errors") {
        REQUIRE(staged.validationErrors() == 0);
        REQUIRE(plain.validationErrors() == 0);
      }
    }
  }
}
