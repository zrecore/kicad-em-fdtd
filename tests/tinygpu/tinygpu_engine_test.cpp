// The TinyGPU back end's engine (src/fdtd_tg/tinygpu_engine.hpp) against the CPU reference, with the
// tolerances of the Vulkan back end's own scenarios (tests/gpu/gpu_solver_test.cpp): the kernels copy the
// Vulkan shader's operation order, not the CPU's, so the two differ by float rounding only.
//
// One file, two devices: EMFDTD_TINYGPU_BACKEND=reference (the default: the kernels' C++ build, no GPU; ctest
// label tg_ref) or tinygpu (an eGPU through TinyGPU, with EMFDTD_TINYGPU_PYTHON naming a Python with tinygrad
// 0.14.0 and EMFDTD_TINYGPU_CACHE the cache setup filled; label tg_card; skipped without the Python). The
// reference runs on any python3 (no numpy): EMFDTD_TINYGPU_TEST_PYTHON, else the one CMake found.
#include <algorithm>
#include <array>
#include <catch2/catch_test_macros.hpp>
#include <catch2/generators/catch_generators.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <memory>
#include <numbers>
#include <optional>
#include <string>
#include <unistd.h>
#include <vector>

#include "app/port_record.hpp"
#include "core/bytes.hpp"
#include "core/units.hpp"
#include "fdtd_tg/protocol.hpp"
#include "fdtd_tg/tinygpu_engine.hpp"
#include "sim/simulation.hpp"
#include "tinygpu_test_support.hpp"

#include "../checkpoint_model.hpp"
#include "../dispersion_model.hpp"
#include "../line_into_boundary.hpp"

namespace {

using tg_test::gradedEdges;
using tg_test::pulse;
using tg_test::seedPulse;
using tg_test::testConfig;

// Largest |engine - cpu| over the six fields, relative to the largest CPU value.
double relativeDifference(const fdtd::Solver<float>& cpu, const sim::Engine& eng) {
  double maxDiff = 0, maxVal = 0;
  for (auto kind : {fdtd::Kind::E, fdtd::Kind::H})
    for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z}) {
      const auto c = cpu.field(kind, a);
      const auto g = eng.field(kind, a);
      REQUIRE(c.size() == g.size());
      for (std::size_t i = 0; i < c.size(); ++i) {
        maxDiff = std::max(maxDiff, std::abs(double(c[i]) - double(g[i])));
        maxVal = std::max(maxVal, std::abs(double(c[i])));
      }
    }
  return maxVal > 0 ? maxDiff / maxVal : maxDiff;
}

} // namespace

SCENARIO("The TinyGPU engine matches the CPU reference with CPML and a lumped port", "[tinygpu]") {
  GIVEN("a graded 28-cell box with a 4-cell CPML on every wall and a 50 ohm port driven by a pulse") {
    const auto cfg = testConfig();
    const auto edges = gradedEdges(28, 1.02);
    fdtd::Solver<float> cpu(fdtd::Grid(edges), 0.95), init(fdtd::Grid(edges), 0.95);
    const int variant = GENERATE(0, 1, 2); // 0: both, 1: CPML only (seeded pulse), 2: port only
    INFO("variant " << variant << " (0 both, 1 CPML only, 2 port only)");
    for (auto* s : {&cpu, &init}) {
      if (variant != 2)
        s->enableCpml({.cells = 4});
      if (variant != 1)
        s->addLumpedPort({14, 14, 13, fdtd::Z, 50.0, pulse});
      else
        seedPulse(*s, 14, 14, 13);
    }
    fdtd_tg::TinyGpuEngine eng(cfg, init);
    WHEN("both advance 150 steps (more than one submission)") {
      for (int n = 0; n < 150; ++n)
        cpu.step();
      eng.advance(150);
      THEN("every field value agrees within 1e-4 of the peak (1e-3 with both, as for the Vulkan back end)") {
        REQUIRE(relativeDifference(cpu, eng) < (variant == 0 ? 1e-3 : 1e-4));
      }
      if (variant != 1) {
        AND_THEN("the port's voltage history has 150 entries and its last matches the CPU within 1e-3") {
          const double cpuV = cpu.e(fdtd::Z, 14, 14, 13) * (edges[2][14] - edges[2][13]);
          REQUIRE(eng.edgeVoltage(0).size() == 150);
          REQUIRE(std::abs(eng.edgeVoltage(0).back() - cpuV) <= 1e-3 * std::abs(cpuV) + 1e-12);
        }
      }
      AND_THEN("the engine took over the run and freed the host solver's arrays") {
        REQUIRE(init.released());
      }
    }
  }
}

SCENARIO("The TinyGPU and CPU engines report the same phasors", "[tinygpu][phasor]") {
  GIVEN("the same pulsed cavity on both engines, accumulating E and H channels every 10 steps") {
    const auto cfg = testConfig();
    const auto edges = gradedEdges(20, 1.03);
    fdtd::Solver<float> a(fdtd::Grid(edges), 0.95), b(fdtd::Grid(edges), 0.95);
    seedPulse(a, 10, 10, 9);
    seedPulse(b, 10, 10, 9);
    auto cpu = sim::makeCpuEngine(a);
    fdtd_tg::TinyGpuEngine eng(cfg, b);
    std::vector<fdtd::PhasorChannel> channels;
    for (std::uint32_t n = 0; n < 300; ++n)
      channels.push_back(
          {n % 2 ? fdtd::Kind::E : fdtd::Kind::H, static_cast<fdtd::Axis>(n % 3),
           static_cast<std::uint32_t>(a.grid().nodeIndex(1 + n % 18, 1 + (n * 7) % 18, 1 + (n * 5) % 18))});
    const std::vector<double> freqs{5e9, 11e9};
    const auto lc = cpu->addPhasorList(channels, freqs), lg = eng.addPhasorList(channels, freqs);
    WHEN("both run 300 steps") {
      for (int s = 0; s < 30; ++s) {
        cpu->advance(10);
        eng.advance(10);
        cpu->accumulate(lc, 10 * a.dt());
        eng.accumulate(lg, 10 * a.dt());
      }
      THEN("the phasors agree within 1e-3 of the peak") {
        double peak = 0, worst = 0;
        for (std::size_t f = 0; f < freqs.size(); ++f)
          for (std::size_t c = 0; c < channels.size(); ++c) {
            peak = std::max(peak, std::abs(cpu->phasor(lc, f, c)));
            worst = std::max(worst, std::abs(cpu->phasor(lc, f, c) - eng.phasor(lg, f, c)));
          }
        REQUIRE(peak > 0);
        REQUIRE(worst / peak < 1e-3);
      }
      AND_THEN("copyPhasors returns what phasor() does, element by element") {
        std::vector<float> re(freqs.size() * channels.size()), im(re.size());
        eng.copyPhasors(lg, re, im);
        for (std::size_t f = 0; f < freqs.size(); ++f)
          for (std::size_t c = 0; c < channels.size(); ++c) {
            REQUIRE(re[f * channels.size() + c] == static_cast<float>(eng.phasor(lg, f, c).real()));
            REQUIRE(im[f * channels.size() + c] == static_cast<float>(eng.phasor(lg, f, c).imag()));
          }
      }
    }
  }
}

SCENARIO(
    "The TinyGPU engine gives the CPU's S11 on a line through the absorbing boundary with a passive load",
    "[tinygpu][bodies]") {
  GIVEN("the PTFE-filled line of the Vulkan scenario with a passive 100 ohm load") {
    const auto cfg = testConfig();
    const auto model = line_test::model(line_test::ptfeFill(), 10e-3, true);
    REQUIRE(model.ports.size() == 2);
    WHEN("the same run is made on the CPU and on the TinyGPU engine") {
      const auto cpu = sim::runOnePort(model, line_test::options(), sim::makeCpuEngine);
      const auto tg = sim::runOnePort(model, line_test::options(), [&](fdtd::Solver<float>& s) {
        return std::make_unique<fdtd_tg::TinyGpuEngine>(cfg, s);
      });
      THEN("S11 agrees within 2e-3 at every frequency and both stop on decay") {
        REQUIRE(cpu.s.s11.size() == tg.s.s11.size());
        for (std::size_t i = 0; i < cpu.s.s11.size(); ++i) {
          INFO("point " << i << ": cpu " << std::abs(cpu.s.s11[i]) << ", tinygpu " << std::abs(tg.s.s11[i]));
          REQUIRE(std::abs(cpu.s.s11[i] - tg.s.s11[i]) < 2e-3);
        }
        REQUIRE_FALSE(cpu.atLimit);
        REQUIRE_FALSE(tg.atLimit);
      }
    }
  }
}

SCENARIO("A passive load keeps no history and a TinyGPU checkpoint resumes bit for bit",
         "[tinygpu][checkpoint]") {
  GIVEN("a CPML box with a driven port and a passive load, run for 80 steps and checkpointed") {
    const auto cfg = testConfig();
    const auto edges = gradedEdges(24, 1.02);
    auto build = [&](fdtd::Solver<float>& s) {
      s.enableCpml({.cells = 4});
      s.addLumpedPort({12, 12, 11, fdtd::Z, 50.0, pulse});
      fdtd::LumpedPort load{13, 12, 12, fdtd::Y, 100.0, [](double) { return 0.0; }};
      load.record = false;
      s.addLumpedPort(load);
    };
    // Only one engine is alive at a time: on the eGPU each holds the card (and a second in the same process
    // is refused, see the next scenario).
    core::ByteWriter w;
    std::array<std::vector<float>, 6> fieldsA;
    std::vector<double> vA, vsA;
    std::size_t loadHistory = 1;
    double timeA = 0;
    {
      fdtd::Solver<float> s1(fdtd::Grid(edges), 0.95);
      build(s1);
      fdtd_tg::TinyGpuEngine a(cfg, s1);
      a.advance(80);
      a.saveState(w);
      a.advance(80);
      for (int c = 0; c < 6; ++c) {
        const auto f = a.field(c < 3 ? fdtd::Kind::E : fdtd::Kind::H, static_cast<fdtd::Axis>(c % 3));
        fieldsA[c].assign(f.begin(), f.end());
      }
      vA = a.edgeVoltage(0);
      vsA = a.portSourceVoltage(0);
      loadHistory = a.edgeVoltage(1).size();
      timeA = a.time();
    }
    WHEN("that engine runs 80 more, and a fresh engine restores the checkpoint and runs the same 80") {
      fdtd::Solver<float> s2(fdtd::Grid(edges), 0.95);
      build(s2);
      fdtd_tg::TinyGpuEngine b(cfg, s2);
      core::ByteReader r(w.bytes());
      b.restoreState(r);
      b.advance(80);
      THEN("the passive load has no history and the driven port's has 160 entries") {
        REQUIRE(loadHistory == 0);
        REQUIRE(vA.size() == 160);
      }
      AND_THEN("the fields, the port histories and the source histories are identical bit for bit") {
        for (int c = 0; c < 6; ++c) {
          const auto y = b.field(c < 3 ? fdtd::Kind::E : fdtd::Kind::H, static_cast<fdtd::Axis>(c % 3));
          REQUIRE(std::equal(fieldsA[c].begin(), fieldsA[c].end(), y.begin(), y.end()));
        }
        REQUIRE(vA == b.edgeVoltage(0));
        REQUIRE(vsA == b.portSourceVoltage(0));
        REQUIRE(timeA == b.time());
      }
    }
    WHEN("an engine with a phasor list is asked for a checkpoint") {
      fdtd::Solver<float> s3(fdtd::Grid(edges), 0.95);
      build(s3);
      fdtd_tg::TinyGpuEngine c(cfg, s3);
      c.addPhasorList({{fdtd::Kind::E, fdtd::Z, 100}}, {1e9});
      THEN("it is refused, as on the Vulkan back end") {
        core::ByteWriter w2;
        REQUIRE_THROWS_AS(c.saveState(w2), std::runtime_error);
      }
    }
  }
}

SCENARIO("A second eGPU engine in the same process is refused at once instead of waiting on itself",
         "[tinygpu]") {
  GIVEN("one TinyGPU engine on the eGPU") {
    const auto cfg = testConfig();
    if (cfg.backend != "tinygpu")
      SKIP("the reference device takes no lock: this applies to the eGPU only");
    fdtd::Solver<float> s1(fdtd::Grid(gradedEdges(10, 1.0)), 0.95),
        s2(fdtd::Grid(gradedEdges(10, 1.0)), 0.95);
    fdtd_tg::TinyGpuEngine first(cfg, s1);
    WHEN("a second engine is made while the first is alive") {
      const auto start = std::chrono::steady_clock::now();
      THEN("it throws a HelperError within a second, and the first engine still runs") {
        REQUIRE_THROWS_AS(fdtd_tg::TinyGpuEngine(cfg, s2), fdtd_tg::HelperError);
        REQUIRE(std::chrono::steady_clock::now() - start < std::chrono::seconds(1));
        first.advance(3);
        REQUIRE(first.time() > 0);
      }
    }
  }
}

SCENARIO("The helper runs in a process group of its own, so a signal to emfdtd's group reaches emfdtd only",
         "[tinygpu]") {
  GIVEN("a TinyGPU engine") {
    const auto cfg = testConfig();
    fdtd::Solver<float> s(fdtd::Grid(gradedEdges(10, 1.0)), 0.95);
    fdtd_tg::TinyGpuEngine eng(cfg, s);
    THEN("the helper leads its own process group, which is not this process's") {
      const int pid = eng.helperPid();
      REQUIRE(pid > 0);
      REQUIRE(getpgid(pid) == pid);
      REQUIRE(getpgid(pid) != getpgrp());
    }
  }
}

SCENARIO("The TinyGPU engine refuses a phasor channel outside the grid before sending it", "[tinygpu]") {
  GIVEN("a small cavity on the TinyGPU engine") {
    const auto cfg = testConfig();
    fdtd::Solver<float> s(fdtd::Grid(gradedEdges(10, 1.0)), 0.95);
    fdtd_tg::TinyGpuEngine eng(cfg, s);
    THEN("a node past the grid is an out_of_range error and the engine still answers") {
      REQUIRE_THROWS_AS(eng.addPhasorList({{fdtd::Kind::E, fdtd::X, 11u * 11u * 11u}}, {1e9}),
                        std::out_of_range);
      eng.advance(3);
      REQUIRE(eng.time() > 0);
    }
  }
}

SCENARIO("The TinyGPU engine's device notes are empty with the card sensors off, and asking keeps the helper",
         "[tinygpu]") {
  GIVEN("a small cavity on the TinyGPU engine (the reference device, or a card with its switches off)") {
    const auto cfg = testConfig();
    fdtd::Solver<float> s(fdtd::Grid(gradedEdges(10, 1.0)), 0.95);
    fdtd_tg::TinyGpuEngine eng(cfg, s);
    WHEN("the engine is asked for its summary lines (the helper's SENSORS request)") {
      const auto notes = eng.deviceNotes();
      THEN("there are none and the engine still steps") {
        REQUIRE(notes.empty());
        eng.advance(3);
        REQUIRE(eng.time() > 0);
      }
    }
  }
}

namespace {

// The checkpoint board's 640-step run (tests/checkpoint_model.hpp) through sim::runOnePort on the TinyGPU
// engine, left alone (checkpointed at step 320) and resumed from that checkpoint, and on the CPU engine; made
// once and read by every THEN (docs/lessons.md 39). One TinyGPU engine is alive at a time (runOnePort ends
// its own before returning), as the eGPU requires.
struct RecordRuns {
  sim::RunResult tg, resumed, cpu;
};
// The shared RecordRuns on the device `cfg` names, made on first use.
const RecordRuns& recordRuns(const fdtd_tg::HelperConfig& cfg) {
  static const RecordRuns runs = [&] {
    RecordRuns out;
    const auto model = checkpoint_test::loadModel();
    const sim::EngineFactory tgFactory = [&](fdtd::Solver<float>& s) {
      return std::make_unique<fdtd_tg::TinyGpuEngine>(cfg, s);
    };
    sim::Checkpoint saved;
    sim::RunOptions opt = checkpoint_test::options();
    opt.checkpointDue = [](std::size_t steps) { return steps == 320; };
    opt.onCheckpoint = [&](const sim::Checkpoint& cp) { saved = cp.inMemory(); };
    out.tg = sim::runOnePort(model, opt, tgFactory);
    sim::RunOptions again = checkpoint_test::options();
    again.resume = &saved;
    out.resumed = sim::runOnePort(model, again, tgFactory);
    out.cpu = sim::runOnePort(model, checkpoint_test::options(), sim::makeCpuEngine);
    return out;
  }();
  return runs;
}

// The whole bytes of a file.
std::string fileBytes(const std::filesystem::path& file) {
  std::ifstream in(file, std::ios::binary);
  return {std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>()};
}

} // namespace

SCENARIO("The port voltage record works on the TinyGPU engine: its own histories, its S11, and the same "
         "bytes after a resume",
         "[tinygpu][port_record]") {
  GIVEN(
      "the two-pad board's 640-step run on the TinyGPU engine, resumed once from step 320, and on the CPU") {
    const auto cfg = testConfig();
    const RecordRuns& runs = recordRuns(cfg);
    const app::PortRecordFacts facts{"P1", 50.0, {0.3e9, 0.6e9}, {0.3e9, 0.6e9}, 0.0, 1e-8};
    const std::filesystem::path dir = std::filesystem::path(FDTD_TEST_TMP) / "tinygpu_port_record";
    std::filesystem::remove_all(dir);
    std::filesystem::create_directories(dir);
    WHEN("the records of the run left alone and of the resumed run are written and read back") {
      app::writePortRecord(dir / "tg.f64", runs.tg, facts);
      app::writePortRecord(dir / "resumed.f64", runs.resumed, facts);
      const app::PortRecord rec = app::readPortRecord(dir / "tg.f64");
      THEN("the record holds the TinyGPU run's port histories exactly (tolerance 0)") {
        REQUIRE(rec.steps == 640);
        REQUIRE(rec.voltage == runs.tg.portVoltage);
        REQUIRE(rec.source == runs.tg.portSource);
        REQUIRE(rec.strip.size() == runs.tg.stripVoltage.size());
        for (std::size_t k = 0; k < rec.strip.size(); ++k)
          REQUIRE(rec.strip[k] == runs.tg.stripVoltage[k]);
      }
      AND_THEN("S11 recomputed from the record is the TinyGPU run's S11 at every frequency, exactly") {
        const auto s = fdtd::s11FromPort(rec.voltage, rec.source, rec.dt, runs.tg.s.frequenciesHz, 50.0);
        REQUIRE(s.s11.size() == runs.tg.s.s11.size());
        for (std::size_t i = 0; i < s.s11.size(); ++i)
          REQUIRE(s.s11[i] == runs.tg.s.s11[i]);
      }
      AND_THEN("it is the TinyGPU engine's own voltage: within 1e-3 of its peak of the CPU run's (float "
               "rounding in another operation order)") {
        REQUIRE(runs.cpu.portVoltage.size() == rec.voltage.size());
        double peak = 0, diff = 0;
        for (std::size_t n = 0; n < rec.voltage.size(); ++n) {
          peak = std::max(peak, std::abs(runs.cpu.portVoltage[n]));
          diff = std::max(diff, std::abs(rec.voltage[n] - runs.cpu.portVoltage[n]));
        }
        REQUIRE(peak > 0);
        REQUIRE(diff <= 1e-3 * peak);
      }
      AND_THEN("the resumed run's record has all 640 steps and is byte-identical to the run left alone") {
        REQUIRE(runs.resumed.resumedFromStep == 320);
        const std::string a = fileBytes(dir / "tg.f64"), b = fileBytes(dir / "resumed.f64");
        REQUIRE(!a.empty());
        REQUIRE(a == b);
      }
    }
  }
}

// The wideband dielectric on the TinyGPU engine (out/dispersion-plan-20261225/PLAN.md, phase 3b, 2026-12-26):
// the fdtd_e_disp kernel against the CPU reference on the models the CPU and Vulkan scenarios measured
// (tests/dispersion_model.hpp), with the Vulkan scenarios' tolerances (tests/gpu/dispersion_gpu_test.cpp):
// fields, port voltage and phasors within 1e-5 of the run's peak, S11 within 1e-6 relative where |S11| > 0.3
// and 1e-6 absolute elsewhere. Each also runs the constant model the same way, so a failure can be told from
// the float floor of the kernels' operation order against the CPU's.
namespace {

using namespace dispersion_test;

// Folds the CPU solver's and the engine's fields now into the run's largest |cpu| (`peak`) and largest
// |cpu - engine| (`worst`), as the Vulkan scenarios judge against the peak over the run.
void trackFields(const fdtd::Solver<float>& cpu, const sim::Engine& eng, double& peak, double& worst) {
  for (auto kind : {fdtd::Kind::E, fdtd::Kind::H})
    for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z}) {
      const auto c = cpu.field(kind, a);
      const auto g = eng.field(kind, a);
      REQUIRE(c.size() == g.size());
      for (std::size_t i = 0; i < c.size(); ++i) {
        worst = std::max(worst, std::abs(double(c[i]) - double(g[i])));
        peak = std::max(peak, std::abs(double(c[i])));
      }
    }
}

// The worst field difference of a CPU solver and a TinyGPU engine built from two copies of one model
// (`make`), stepped together `steps` steps in chunks of `every`, over the run's peak field; and whether the
// engine ran the pole terms.
struct TgAgreement {
  double fields = 0;
  bool dispersive = false;
};
// Runs the comparison TgAgreement describes.
template <class Make>
TgAgreement stepWithCpu(const fdtd_tg::HelperConfig& cfg, Make make, int steps, int every) {
  fdtd::Solver<float> cpu = make();
  fdtd::Solver<float> init = make();
  fdtd_tg::TinyGpuEngine tg(cfg, init);
  double peak = 0, worst = 0;
  trackFields(cpu, tg, peak, worst);
  for (int done = 0; done < steps; done += every) {
    for (int n = 0; n < every; ++n)
      cpu.step();
    tg.advance(static_cast<std::uint32_t>(every));
    trackFields(cpu, tg, peak, worst);
  }
  return {peak > 0 ? worst / peak : worst, tg.dispersive()};
}

} // namespace

SCENARIO("The TinyGPU engine rings the S6 cavity down as the CPU reference does", "[tinygpu][dispersion]") {
  GIVEN("the S6 cavity (20 x 1 x 20 cells, FR-4 4.5 / 0.02 fitted over 3-20 GHz, N = 3), mode (3,3)") {
    const auto cfg = testConfig();
    const auto fit = s6Fit();
    REQUIRE(fit.first.poleHz.size() == 3);
    WHEN("the CPU and the TinyGPU engine step it 6000 times, compared every 500, and its constant twin too") {
      const TgAgreement wide =
          stepWithCpu(cfg, [&] { return cavitySolver(fit.first, fit.second, true, 3); }, 6000, 500);
      const TgAgreement constant =
          stepWithCpu(cfg, [&] { return cavitySolver({}, constantFr4(11.5e9), false, 3); }, 6000, 500);
      THEN("the wideband run took the pole terms, the constant one not, and every field value agrees within "
           "1e-5 of the run's peak (the constant floor alongside)") {
        CAPTURE(wide.fields, constant.fields);
        CHECK(wide.dispersive);
        CHECK_FALSE(constant.dispersive);
        CHECK(constant.fields < 1e-5);
        CHECK(wide.fields < 1e-5);
      }
    }
  }
}

SCENARIO(
    "The TinyGPU engine matches the CPU reference with the wideband dielectric, CPML, a port and phasors",
    "[tinygpu][dispersion]") {
  GIVEN(
      "the slab solver: 16^3 cells, CPML, a 50 ohm port into a slab of FR-4 fitted over 0.5-5 GHz (N = 3)") {
    const auto cfg = testConfig();
    const auto fit = fr4Wide();
    const auto make = [&fit] { return slabSolver(fit.first.poleHz, fit.second); };
    WHEN("both step it 1500 times, compared every 100, and its constant twin too") {
      const TgAgreement wide = stepWithCpu(cfg, make, 1500, 100);
      const TgAgreement constant =
          stepWithCpu(cfg, [] { return slabSolver({}, constantFr4(2.75e9)); }, 1500, 100);
      THEN("every field value agrees within 1e-5 of the run's peak (the constant floor alongside)") {
        CAPTURE(wide.fields, constant.fields);
        CHECK(wide.dispersive);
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
      fdtd_tg::TinyGpuEngine tg(cfg, init);
      const std::size_t lc = cpu->addPhasorList(channels, freqs), lt = tg.addPhasorList(channels, freqs);
      const double dt = cpuSolver.dt();
      for (int n = 0; n < 1500; ++n) {
        cpu->advance(1);
        tg.advance(1);
        cpu->accumulate(lc, dt);
        tg.accumulate(lt, dt);
      }
      double peak = 0, diff = 0, vPeak = 0, vDiff = 0;
      for (std::size_t f = 0; f < freqs.size(); ++f)
        for (std::size_t c = 0; c < channels.size(); ++c) {
          peak = std::max(peak, std::abs(cpu->phasor(lc, f, c)));
          diff = std::max(diff, std::abs(cpu->phasor(lc, f, c) - tg.phasor(lt, f, c)));
        }
      const auto& vc = cpu->edgeVoltage(0);
      const auto& vt = tg.edgeVoltage(0);
      REQUIRE(vc.size() == vt.size());
      for (std::size_t s = 0; s < vc.size(); ++s) {
        vPeak = std::max(vPeak, std::abs(vc[s]));
        vDiff = std::max(vDiff, std::abs(vc[s] - vt[s]));
      }
      THEN("every phasor agrees within 1e-5 of the largest, and the port voltage within 1e-5 of its peak") {
        CAPTURE(diff / peak, vDiff / vPeak, peak, vPeak);
        CHECK(tg.dispersive());
        CHECK(diff / peak < 1e-5);
        CHECK(vDiff / vPeak < 1e-5);
      }
    }
  }
}

SCENARIO("A wideband run's S11 on the TinyGPU engine matches the CPU reference", "[tinygpu][dispersion]") {
  GIVEN("two pads on a 0.8 mm core of tan d 0.02, fitted over 0.5-5 GHz, a fixed 3000 steps") {
    const auto cfg = testConfig();
    const board::Model wide = smallLossyModel(true), constant = smallLossyModel(false);
    REQUIRE(wide.poleHz.size() == 3);
    const sim::EngineFactory tgFactory = [&](fdtd::Solver<float>& s) {
      return std::make_unique<fdtd_tg::TinyGpuEngine>(cfg, s);
    };
    const sim::RunOptions opt = smallLossyOptions(3000);
    WHEN("it runs on the CPU and on the TinyGPU engine, and so does its constant twin") {
      const auto cpuW = sim::runOnePort(wide, opt, sim::makeCpuEngine);
      const auto tgW = sim::runOnePort(wide, opt, tgFactory);
      const auto cpuC = sim::runOnePort(constant, opt, sim::makeCpuEngine);
      const auto tgC = sim::runOnePort(constant, opt, tgFactory);
      const S11Gap gw = s11Gap(cpuW.s, tgW.s), gc = s11Gap(cpuC.s, tgC.s);
      THEN("both took the same steps (3000 rounded up to the sampling cadence), and S11 agrees within 1e-6 "
           "relative where |S11| > 0.3 and 1e-6 absolute "
           "elsewhere (the constant twin's floor alongside)") {
        CAPTURE(gw.relative, gw.absolute, gc.relative, gc.absolute);
        CHECK(cpuW.steps >= 3000);
        CHECK(tgW.steps == cpuW.steps);
        CHECK(gc.relative <= 1e-6);
        CHECK(gc.absolute <= 1e-6);
        CHECK(gw.relative <= 1e-6);
        CHECK(gw.absolute <= 1e-6);
      }
    }
  }
}

SCENARIO("A wideband TinyGPU run that is checkpointed and resumed equals one left alone, bit for bit",
         "[tinygpu][dispersion][checkpoint]") {
  GIVEN("the dispersive slab solver run for 80 steps on the TinyGPU engine and checkpointed") {
    const auto cfg = testConfig();
    const auto fit = fr4Wide();
    // One engine alive at a time (the eGPU's rule); the first one's results are kept for the comparison.
    core::ByteWriter w, constantState;
    std::array<std::vector<float>, 6> fieldsA;
    std::vector<double> vA;
    {
      fdtd::Solver<float> s1 = slabSolver(fit.first.poleHz, fit.second);
      fdtd_tg::TinyGpuEngine a(cfg, s1);
      REQUIRE(a.dispersive());
      a.advance(80);
      a.saveState(w);
      a.advance(80);
      for (int c = 0; c < 6; ++c) {
        const auto f = a.field(c < 3 ? fdtd::Kind::E : fdtd::Kind::H, static_cast<fdtd::Axis>(c % 3));
        fieldsA[c].assign(f.begin(), f.end());
      }
      vA = a.edgeVoltage(0);
    }
    {
      fdtd::Solver<float> s0 = slabSolver({}, constantFr4(2.75e9));
      fdtd_tg::TinyGpuEngine c(cfg, s0);
      c.advance(80);
      c.saveState(constantState);
    }
    WHEN("that engine ran 80 more, and a fresh engine restores the checkpoint and runs the same 80") {
      fdtd::Solver<float> s2 = slabSolver(fit.first.poleHz, fit.second);
      fdtd_tg::TinyGpuEngine b(cfg, s2);
      core::ByteReader r(w.bytes());
      b.restoreState(r);
      b.advance(80);
      THEN(
          "the fields and the port history are identical bit for bit (the pole state came back too), and the "
          "checkpoint is larger than the constant run's by the pole state") {
        for (int c = 0; c < 6; ++c) {
          const auto y = b.field(c < 3 ? fdtd::Kind::E : fdtd::Kind::H, static_cast<fdtd::Axis>(c % 3));
          REQUIRE(std::equal(fieldsA[c].begin(), fieldsA[c].end(), y.begin(), y.end()));
        }
        REQUIRE(vA == b.edgeVoltage(0));
        const fdtd::Solver<float> probe = slabSolver(fit.first.poleHz, fit.second);
        const std::size_t poleState = 3 * probe.dispersionPoles().size() * probe.dispersionBox().nodes();
        REQUIRE(w.bytes().size() >= constantState.bytes().size() + 4 * poleState);
      }
    }
    WHEN("a constant run's checkpoint is restored into the wideband run") {
      fdtd::Solver<float> s3 = slabSolver(fit.first.poleHz, fit.second);
      fdtd_tg::TinyGpuEngine d(cfg, s3);
      core::ByteReader r(constantState.bytes());
      THEN("it is refused, naming the dielectric model") {
        REQUIRE_THROWS_WITH(d.restoreState(r), Catch::Matchers::ContainsSubstring("dielectric model"));
      }
    }
  }
}

namespace {

// The helper's fake sensor hook for one scenario (tinygpu_helper/guard.py, EMFDTD_TINYGPU_TEST_SENSORS,
// accepted only with EMFDTD_TINYGPU_TESTING=1): writes `hook` (JSON) to a file in the build tree and sets
// both variables, which the helper inherits (helper_process.cpp, helperEnvironment); unsets them when the
// scenario ends.
struct SensorHook {
  // Writes the hook file `name`.json holding `hook` and sets the variables.
  SensorHook(const std::string& name, const std::string& hook) {
    const std::filesystem::path dir = std::filesystem::path(FDTD_TEST_TMP) / "tinygpu_card_guard";
    std::filesystem::create_directories(dir);
    file = dir / (name + ".json");
    std::ofstream(file) << hook;
    log = dir / (name + "-card_sensors.jsonl");
    std::filesystem::remove(log);
    setenv("EMFDTD_TINYGPU_TESTING", "1", 1);
    setenv("EMFDTD_TINYGPU_TEST_SENSORS", file.c_str(), 1);
  }
  // Unsets both variables.
  ~SensorHook() {
    unsetenv("EMFDTD_TINYGPU_TEST_SENSORS");
    unsetenv("EMFDTD_TINYGPU_TESTING");
  }
  SensorHook(const SensorHook&) = delete;
  SensorHook& operator=(const SensorHook&) = delete;
  std::filesystem::path file, log;
};

// `n` normal readings of the fake page, as JSON array items separated by commas.
std::string normalSamples(int n) {
  std::string out;
  for (int i = 0; i < n; ++i)
    out += std::string(i ? "," : "") +
           R"({"power_w": 100.0, "temperature_c": 50.0, "pstate": "P0", "clocks_cut": []})";
  return out;
}

} // namespace

SCENARIO("A card guard STOP from the helper ends a TinyGPU run at a quiet point with its checkpoint",
         "[tinygpu][card_guard]") {
  auto cfg = testConfig();
  if (cfg.backend != "reference")
    SKIP("the fake sensor hook runs on the reference device only");
  GIVEN("the reference device with a fake RTX 5070 Ti page that reads 90.0 degC at its fifth sample") {
    // one sample per request: HELLO, INIT, then each STEP (one STEP per 16-step advance here): the fifth is
    // the third STEP, after step 48
    const SensorHook hook("stop", R"({"pci_device": "10de:2c05", "overrides": {"card_power_page": true},
      "tick_s": 1.0, "samples": [)" + normalSamples(4) +
                                      R"(, {"power_w": 100.0, "temperature_c": 90.0, "pstate": "P0",
      "clocks_cut": []}]})");
    cfg.sensorLog = hook.log;
    const auto model = checkpoint_test::loadModel();
    sim::RunOptions opt = checkpoint_test::options();
    sim::Checkpoint saved;
    opt.onCheckpoint = [&](const sim::Checkpoint& cp) { saved = cp.inMemory(); };
    const sim::EngineFactory factory = [&](fdtd::Solver<float>& s) {
      return std::make_unique<fdtd_tg::TinyGpuEngine>(cfg, s);
    };
    WHEN("the run goes") {
      const auto r = sim::runOnePort(model, opt, factory);
      THEN("it stopped by R2 at 90.0 degC after step 48, with a checkpoint of step 48 the helper still "
           "saved") {
        REQUIRE(r.deviceStop.has_value());
        REQUIRE(r.deviceStop->rule == 2);
        REQUIRE(r.deviceStop->stop);
        REQUIRE(r.deviceStop->degcX10 == 900);
        REQUIRE(r.steps == 48);
        REQUIRE(saved.steps == 48);
        REQUIRE(r.s.s11.empty());
      }
      AND_THEN("the samples went to the run's card_sensors.jsonl, the stop among them") {
        const std::string text = fileBytes(hook.log);
        REQUIRE_THAT(text, Catch::Matchers::ContainsSubstring("\"degc\": 90.0"));
        REQUIRE_THAT(text, Catch::Matchers::ContainsSubstring("\"action\": \"stop\""));
      }
    }
  }
}

SCENARIO("The TinyGPU engine learns from HELLO whether the helper's card guard watches the card",
         "[tinygpu][card_guard]") {
  auto cfg = testConfig();
  if (cfg.backend != "reference")
    SKIP("the fake sensor hook runs on the reference device only");
  fdtd::Solver<float> s(fdtd::Grid(gradedEdges(10, 1.0)), 0.95);
  GIVEN("the reference device with no sensor hook (no guard)") {
    fdtd_tg::TinyGpuEngine eng(cfg, s);
    THEN("the guard is not armed") {
      REQUIRE_FALSE(eng.guardArmed());
    }
  }
  GIVEN("the reference device with a fake RTX 5070 Ti page (a guarded card)") {
    const SensorHook hook("armed", R"({"pci_device": "10de:2c05", "overrides": {"card_power_page": true},
      "tick_s": 1.0, "samples": [)" + normalSamples(4) +
                                       "]}");
    cfg.sensorLog = hook.log;
    fdtd_tg::TinyGpuEngine eng(cfg, s);
    THEN("the guard is armed") {
      REQUIRE(eng.guardArmed());
    }
  }
}

SCENARIO("A TinyGPU helper that refuses the run for the card guard raises sim::DeviceStop, not a failure",
         "[tinygpu][card_guard]") {
  auto cfg = testConfig();
  if (cfg.backend != "reference")
    SKIP("the fake sensor hook runs on the reference device only");
  GIVEN("the reference device with a fake page that never fills") {
    const SensorHook hook("never", R"({"pci_device": "10de:2c05", "overrides": {"card_power_page": true},
      "tick_s": 1.0, "samples": [], "empty": true})");
    fdtd::Solver<float> s(fdtd::Grid(gradedEdges(8, 1.0)), 0.95);
    THEN("building the engine (its INIT) raises sim::DeviceStop by R4, marked a set-up refusal (no step "
         "ran)") {
      std::optional<int> rule;
      bool setUp = false;
      try {
        fdtd_tg::TinyGpuEngine eng(cfg, s);
      } catch (const sim::DeviceStop& e) {
        rule = e.alarm.rule;
        setUp = e.setUp;
      }
      REQUIRE(rule == 4);
      REQUIRE(setUp);
    }
  }
  GIVEN("the reference device standing for a card whose record has no sensor source and no opt-in") {
    const SensorHook hook("nosource", R"({"pci_device": "10de:2c05", "overrides": {},
      "tick_s": 1.0, "samples": [)" + normalSamples(2) +
                                          "]}");
    fdtd::Solver<float> s(fdtd::Grid(gradedEdges(8, 1.0)), 0.95);
    THEN("building the engine (its HELLO) raises sim::DeviceStop by R4, marked a set-up refusal (no step "
         "ran)") {
      std::optional<int> rule;
      bool setUp = false;
      try {
        fdtd_tg::TinyGpuEngine eng(cfg, s);
      } catch (const sim::DeviceStop& e) {
        rule = e.alarm.rule;
        setUp = e.setUp;
      }
      REQUIRE(rule == 4);
      REQUIRE(setUp);
    }
  }
}

SCENARIO("The card guard's words decode to an alarm, with absent readings and the temperature-only flag",
         "[tinygpu][card_guard]") {
  // the words the helper appends to a STEP reply (tinygpu_helper/guard.py, WORDS): version, action, rule,
  // flags (1 watts, 2 degC, 4 temperature only), watts x 10, degC x 10
  const auto words = [](std::uint32_t action, std::uint32_t rule, std::uint32_t flags, std::int32_t w,
                        std::int32_t d) {
    std::vector<std::uint8_t> out(fdtd_tg::protocol::kGuardWordsBytes);
    const std::uint32_t head[4] = {1, action, rule, flags};
    std::memcpy(out.data(), head, sizeof head);
    std::memcpy(out.data() + 16, &w, 4);
    std::memcpy(out.data() + 20, &d, 4);
    return out;
  };
  GIVEN("a temperature-only STOP by R2 at 88.0 degC with no power reading") {
    const auto a = fdtd_tg::decodeGuardWords(words(2, 2, 2 | 4, 0, 880));
    THEN("it is a STOP by R2, 880 tenths of a degree, no watts, temperature only") {
      REQUIRE(a.has_value());
      REQUIRE(a->stop);
      REQUIRE(a->rule == 2);
      REQUIRE(a->degcX10 == 880);
      REQUIRE_FALSE(a->wattsX10.has_value());
      REQUIRE(a->temperatureOnly);
    }
  }
  GIVEN("a mid-run STOP whose words carry the before-open and cause flags") {
    const auto a = fdtd_tg::decodeGuardWords(words(2, 4, 8 | 16 | 32, 0, 0), false);
    THEN("a mid-run reply never counts as a refusal before the open: the flags are ignored") {
      REQUIRE(a.has_value());
      REQUIRE(a->stop);
      REQUIRE_FALSE(a->beforeOpen);
      REQUIRE_FALSE(a->pageHint);
      REQUIRE_FALSE(a->fixData);
    }
  }
  GIVEN("words with an action the solver does not know (3)") {
    const auto a = fdtd_tg::decodeGuardWords(words(3, 2, 2, 0, 900), false);
    THEN("it counts as a STOP, never as a warning") {
      REQUIRE(a.has_value());
      REQUIRE(a->stop);
    }
  }
  GIVEN("words that say all is well") {
    THEN("they are not an alarm: a known version with action 0 is the only 'all well'") {
      REQUIRE_FALSE(fdtd_tg::decodeGuardWords(words(0, 0, 0, 0, 0)).has_value());
    }
  }
  GIVEN("a set-up refusal whose words say the TEST data file is the one to fix (flag 0x80)") {
    const auto a = fdtd_tg::decodeGuardWords(words(2, 0, 8 | 32 | 128, 0, 0), true);
    THEN("the alarm says so") {
      REQUIRE(a.has_value());
      REQUIRE(a->fixData);
      REQUIRE(a->testDataFile);
    }
  }
}

namespace {
// The card guard's words as a STEP reply would carry them.
std::vector<std::uint8_t> guardWords(std::uint32_t version, std::uint32_t action, std::uint32_t rule) {
  std::vector<std::uint8_t> out(fdtd_tg::protocol::kGuardWordsBytes);
  const std::uint32_t head[4] = {version, action, rule, 0};
  std::memcpy(out.data(), head, sizeof head);
  return out;
}
// The SENSORS reply's JSON as bytes.
std::vector<std::uint8_t> bytesOfText(const std::string& s) {
  return std::vector<std::uint8_t>(s.begin(), s.end());
}
} // namespace

SCENARIO("Card guard words that are cut short or of an unknown version stop the run (R4), never pass as all "
         "well",
         "[tinygpu][card_guard]") {
  GIVEN("words of an unknown version, words cut to 23 bytes, and no words at all") {
    auto cut = guardWords(1, 0, 0);
    cut.pop_back();
    // the loop is inside the THEN: Catch2 enters a section of one name only on a loop's first pass
    THEN("each is a STOP by R4 (the readings cannot be trusted)") {
      int n = 0;
      for (const auto& bytes : {guardWords(9, 0, 0), cut, std::vector<std::uint8_t>{}}) {
        INFO("case " << n++ << ", " << bytes.size() << " bytes");
        const auto a = fdtd_tg::decodeGuardWords(bytes);
        REQUIRE(a.has_value());
        REQUIRE(a->stop);
        REQUIRE(a->rule == 4);
      }
    }
  }
}

SCENARIO("A STEP reply that is not exactly the port words and the guard's words stops the run (R4)",
         "[tinygpu][card_guard]") {
  const std::size_t portBytes = 4 * 6;
  const auto reply = [&](std::size_t extra, const std::vector<std::uint8_t>& words) {
    std::vector<std::uint8_t> r(portBytes + extra, 0);
    r.insert(r.end(), words.begin(), words.end());
    return r;
  };
  GIVEN("a reply with the port words and all-well guard words") {
    THEN("no alarm") {
      REQUIRE_FALSE(fdtd_tg::guardFromStepReply(reply(0, guardWords(1, 0, 0)), portBytes).has_value());
    }
  }
  GIVEN("a reply with the port words and a STOP by R2") {
    const auto a = fdtd_tg::guardFromStepReply(reply(0, guardWords(1, 2, 2)), portBytes);
    THEN("the STOP by R2") {
      REQUIRE(a.has_value());
      REQUIRE(a->stop);
      REQUIRE(a->rule == 2);
    }
  }
  GIVEN("a reply with the port words only, and one with 6 bytes after all-well words") {
    auto longer =
        reply(0, guardWords(1, 0, 0)); // the words themselves say all well: only the length is wrong
    longer.insert(longer.end(), 6, 0);
    THEN("each is a STOP by R4") {
      for (const auto& r : {reply(0, {}), longer}) {
        INFO(r.size() << " bytes");
        const auto a = fdtd_tg::guardFromStepReply(r, portBytes);
        REQUIRE(a.has_value());
        REQUIRE(a->stop);
        REQUIRE(a->rule == 4);
      }
    }
  }
}

SCENARIO("The SENSORS reply's guard field stops the run for any action but a warning, and an unreadable "
         "reply stops a guarded run (R4)",
         "[tinygpu][card_guard]") {
  GIVEN("guard fields with the actions 2, 3 and 0, one with no action and one that is not an object") {
    std::vector<const char*> docs;
    for (const char* doc :
         {R"({"lines": ["a"], "guard": {"action": 2, "rule": 2, "flags": 2, "degc_x10": 900}})",
          R"({"lines": [], "guard": {"action": 3, "rule": 1}})", R"({"lines": [], "guard": {"action": 0}})",
          R"({"lines": [], "guard": {}})", R"({"lines": [], "guard": 7})"})
      docs.push_back(doc);
    THEN("each is a STOP") {
      for (const char* doc : docs) {
        INFO(doc);
        const auto s = fdtd_tg::parseSensorsReply(bytesOfText(doc), true);
        REQUIRE(s.alarm.has_value());
        REQUIRE(s.alarm->stop);
      }
    }
  }
  GIVEN("a guard field with a warning (1)") {
    const auto s =
        fdtd_tg::parseSensorsReply(bytesOfText(R"({"lines": [], "guard": {"action": 1, "rule": 2}})"), true);
    THEN("a warning, not a STOP") {
      REQUIRE(s.alarm.has_value());
      REQUIRE_FALSE(s.alarm->stop);
    }
  }
  GIVEN("a reply with lines and no guard field") {
    const auto s = fdtd_tg::parseSensorsReply(bytesOfText(R"({"lines": ["card sensors: P0"]})"), true);
    THEN("the lines, and no alarm") {
      REQUIRE(s.lines == std::vector<std::string>{"card sensors: P0"});
      REQUIRE_FALSE(s.alarm.has_value());
    }
  }
  GIVEN("a reply that is not JSON, and an empty one (the SENSORS request failed)") {
    THEN("a guarded run stops by R4 with no lines and says why; an unguarded one has no alarm") {
      for (const auto& bytes : {bytesOfText("not json"), std::vector<std::uint8_t>{}}) {
        INFO(bytes.size() << " bytes");
        const auto guarded = fdtd_tg::parseSensorsReply(bytes, true);
        REQUIRE(guarded.alarm.has_value());
        REQUIRE(guarded.alarm->stop);
        REQUIRE(guarded.alarm->rule == 4);
        REQUIRE(guarded.lines.empty());
        REQUIRE_FALSE(guarded.problem.empty());
        REQUIRE_FALSE(fdtd_tg::parseSensorsReply(bytes, false).alarm.has_value());
      }
    }
  }
}

namespace {

// Sends this process's stderr (descriptor 2) to a file for the scope's lifetime and gives back what was
// written: the engine prints kCardOpenLine there, as emfdtd's own stderr (the farm worker reads it from the
// run's log).
struct StderrCapture {
  std::filesystem::path path;
  int saved = -1;
  // Starts capturing into FDTD_TEST_TMP/<name>.err (truncated).
  explicit StderrCapture(const std::string& name)
      : path(std::filesystem::path(FDTD_TEST_TMP) / (name + ".err")) {
    std::filesystem::create_directories(path.parent_path());
    std::fflush(stderr);
    saved = dup(2);
    const int fd = open(path.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0644);
    REQUIRE(fd >= 0);
    dup2(fd, 2);
    close(fd);
  }
  // Puts stderr back (once) and returns the captured text.
  std::string take() {
    std::fflush(stderr);
    if (saved >= 0) {
      dup2(saved, 2);
      close(saved);
      saved = -1;
    }
    std::ifstream in(path);
    return {std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>()};
  }
  // Puts stderr back if take() was not called.
  ~StderrCapture() { take(); }
  StderrCapture(const StderrCapture&) = delete;
  StderrCapture& operator=(const StderrCapture&) = delete;
};

// How many whole lines of `text` are exactly `line`.
int countLines(const std::string& text, const std::string& line) {
  int n = 0;
  std::size_t start = 0;
  while (start <= text.size()) {
    const std::size_t end = text.find('\n', start);
    n += text.substr(start, end == std::string::npos ? std::string::npos : end - start) == line ? 1 : 0;
    if (end == std::string::npos)
      break;
    start = end + 1;
  }
  return n;
}

// Sets an environment variable for the scope's lifetime (the helper inherits the test hook's two variables
// through helperEnvironment), and removes it after.
struct EnvVar {
  std::string name;
  // Sets `n` to `value`.
  EnvVar(const char* n, const char* value) : name(n) { setenv(n, value, 1); }
  // Removes it.
  ~EnvVar() { unsetenv(name.c_str()); }
  EnvVar(const EnvVar&) = delete;
  EnvVar& operator=(const EnvVar&) = delete;
};

} // namespace

SCENARIO("The TinyGPU engine says the card is open once HELLO is accepted and before its setup can fail",
         "[tinygpu][card_open]") {
  auto cfg = testConfig();
  if (cfg.backend != "reference")
    SKIP("the helper's test hook runs on the reference device here: a real card is never crashed on purpose");
  fdtd::Solver<float> s(fdtd::Grid(gradedEdges(10, 1.0)), 0.95);
  GIVEN("the reference device") {
    WHEN("an engine starts and is closed") {
      StderrCapture cap("tinygpu_card_open");
      {
        fdtd_tg::TinyGpuEngine eng(cfg, s);
      }
      const std::string err = cap.take();
      THEN("stderr has the card-open line once, then the card-closed line once, as whole lines naming no "
           "card") {
        INFO(err);
        REQUIRE(countLines(err, fdtd_tg::kCardOpenLine) == 1);
        REQUIRE(countLines(err, fdtd_tg::kCardClosedLine) == 1);
        REQUIRE(err.find(fdtd_tg::kCardOpenLine) < err.find(fdtd_tg::kCardClosedLine));
        REQUIRE(std::string(fdtd_tg::kCardOpenLine) == "emfdtd tinygpu: card open");
        REQUIRE(std::string(fdtd_tg::kCardClosedLine) == "emfdtd tinygpu: card closed");
      }
    }
  }
  GIVEN("a helper that dies at its first INIT, the setup upload right after HELLO (the test hook)") {
    const EnvVar hook("EMFDTD_TINYGPU_TEST_HOOK", "crash:INIT:1");
    const EnvVar testing("EMFDTD_TINYGPU_TESTING", "1");
    WHEN("an engine starts") {
      StderrCapture cap("tinygpu_card_open_init_crash");
      bool threw = false;
      try {
        fdtd_tg::TinyGpuEngine eng(cfg, s);
      } catch (const fdtd_tg::HelperError&) {
        threw = true;
      }
      const std::string err = cap.take();
      THEN("the start fails, the card-open line was already said and no card-closed line follows") {
        INFO(err);
        REQUIRE(threw);
        REQUIRE(countLines(err, fdtd_tg::kCardOpenLine) == 1);
        REQUIRE(countLines(err, fdtd_tg::kCardClosedLine) == 0);
      }
    }
  }
}

SCENARIO("The TinyGPU engine says the card is closed only after a clean QUIT and open only after HELLO",
         "[tinygpu][card_open]") {
  auto cfg = testConfig();
  if (cfg.backend != "reference")
    SKIP("the helper's test hook runs on the reference device here: a real card is never crashed on purpose");
  fdtd::Solver<float> s(fdtd::Grid(gradedEdges(10, 1.0)), 0.95);
  GIVEN("a helper that dies at QUIT, as one whose card is lost while it closes it (the test hook)") {
    const EnvVar hook("EMFDTD_TINYGPU_TEST_HOOK", "crash:QUIT:1");
    const EnvVar testing("EMFDTD_TINYGPU_TESTING", "1");
    WHEN("an engine starts and is closed") {
      StderrCapture cap("tinygpu_card_close_quit_crash");
      {
        fdtd_tg::TinyGpuEngine eng(cfg, s);
      }
      const std::string err = cap.take();
      THEN("the card-open line is there, and no card-closed line: the close was not clean") {
        INFO(err);
        REQUIRE(countLines(err, fdtd_tg::kCardOpenLine) == 1);
        REQUIRE(countLines(err, fdtd_tg::kCardClosedLine) == 0);
      }
    }
  }
  // after QUIT was acknowledged: the card's unload fails (fail:UNLOAD: the helper exits with its own status,
  // 71) or the helper is killed there (crash:UNLOAD: SIGKILL), each a card lost while it is given back
  for (const char* unload : {"fail:UNLOAD", "crash:UNLOAD"}) {
    GIVEN(std::string("a helper whose card's unload goes wrong after QUIT was acknowledged: ") + unload) {
      const EnvVar hook("EMFDTD_TINYGPU_TEST_HOOK", unload);
      const EnvVar testing("EMFDTD_TINYGPU_TESTING", "1");
      WHEN("an engine starts and is closed") {
        StderrCapture cap(std::string("tinygpu_card_close_") +
                          (unload[0] == 'f' ? "unload_fail" : "unload_kill"));
        {
          fdtd_tg::TinyGpuEngine eng(cfg, s);
        }
        const std::string err = cap.take();
        THEN("the card-open line is there, and no card-closed line: the helper's exit was not clean") {
          INFO(err);
          REQUIRE(countLines(err, fdtd_tg::kCardOpenLine) == 1);
          REQUIRE(countLines(err, fdtd_tg::kCardClosedLine) == 0);
        }
      }
    }
  }
  GIVEN("a helper that dies at HELLO, before it accepted it (the test hook)") {
    const EnvVar hook("EMFDTD_TINYGPU_TEST_HOOK", "crash:HELLO:1");
    const EnvVar testing("EMFDTD_TINYGPU_TESTING", "1");
    WHEN("an engine starts") {
      StderrCapture cap("tinygpu_card_open_hello_crash");
      bool threw = false;
      try {
        fdtd_tg::TinyGpuEngine eng(cfg, s);
      } catch (const fdtd_tg::HelperError&) {
        threw = true;
      }
      const std::string err = cap.take();
      THEN("the start fails with neither line: the card was never open as far as emfdtd knows") {
        INFO(err);
        REQUIRE(threw);
        REQUIRE(countLines(err, fdtd_tg::kCardOpenLine) == 0);
        REQUIRE(countLines(err, fdtd_tg::kCardClosedLine) == 0);
      }
    }
  }
}

// The second review of 2026-12-31 (finding 2): a far-field run builds a second engine in the same process
// (apps/emfdtd/main.cpp); once an engine's close failed, emfdtd must not open the card again (fail closed).
SCENARIO(
    "After an engine's close failed, a later engine in the same process is refused before it opens a card",
    "[tinygpu][card_open]") {
  auto cfg = testConfig();
  if (cfg.backend != "reference")
    SKIP("the helper's test hook runs on the reference device here: a real card is never crashed on purpose");
  fdtd::Solver<float> s(fdtd::Grid(gradedEdges(10, 1.0)), 0.95);
  for (const char* end : {"fail:UNLOAD", "crash:QUIT:1"}) {
    GIVEN(std::string("a first engine whose close fails (the test hook ") + end + ")") {
      {
        const EnvVar hook("EMFDTD_TINYGPU_TEST_HOOK", end);
        const EnvVar testing("EMFDTD_TINYGPU_TESTING", "1");
        fdtd_tg::TinyGpuEngine first(cfg, s);
      }
      WHEN("a second engine starts with no test hook") {
        StderrCapture cap(std::string("tinygpu_reopen_refused_") + (end[0] == 'f' ? "unload" : "quit"));
        std::string message;
        try {
          fdtd_tg::TinyGpuEngine second(cfg, s);
        } catch (const fdtd_tg::HelperError& e) {
          message = e.what();
        }
        const std::string err = cap.take();
        THEN("it is refused naming the earlier failed close, and says no card-open line") {
          INFO(message);
          INFO(err);
          REQUIRE_THAT(message, Catch::Matchers::ContainsSubstring("refusing to open the card again"));
          REQUIRE_THAT(message, Catch::Matchers::ContainsSubstring("an earlier engine's close failed"));
          REQUIRE(countLines(err, fdtd_tg::kCardOpenLine) == 0);
        }
      }
    }
  }
  // the review of round 4 (finding 1): a helper that exits 71 before HELLO was accepted (a page start that
  // failed at the open and left bus mastering unconfirmed: the test hook fail:OPEN) opened no card as far as
  // emfdtd knows, but its close failed all the same; a --sweep catches each value's error and would reopen
  GIVEN("a first engine whose open fails and whose helper exits with the close-failed status (fail:OPEN)") {
    std::string first;
    {
      const EnvVar hook("EMFDTD_TINYGPU_TEST_HOOK", "fail:OPEN");
      const EnvVar testing("EMFDTD_TINYGPU_TESTING", "1");
      StderrCapture cap("tinygpu_open_fails_71");
      try {
        fdtd_tg::TinyGpuEngine eng(cfg, s);
      } catch (const fdtd_tg::HelperError& e) {
        first = e.what();
      }
      INFO(cap.take());
    }
    WHEN("a second engine starts with no test hook") {
      std::string message;
      try {
        fdtd_tg::TinyGpuEngine second(cfg, s);
      } catch (const fdtd_tg::HelperError& e) {
        message = e.what();
      }
      THEN("the first failed, and the second is refused naming the helper's exit status 71") {
        INFO(first);
        INFO(message);
        REQUIRE_THAT(first, Catch::Matchers::ContainsSubstring("fail:OPEN"));
        REQUIRE_THAT(message, Catch::Matchers::ContainsSubstring("refusing to open the card again"));
        REQUIRE_THAT(message, Catch::Matchers::ContainsSubstring(
                                  "exited with status " + std::to_string(fdtd_tg::kHelperCloseFailedExit)));
      }
    }
  }
  GIVEN("a first engine closed cleanly") {
    {
      fdtd_tg::TinyGpuEngine first(cfg, s);
    }
    WHEN("a second engine starts") {
      StderrCapture cap("tinygpu_reopen_after_clean_close");
      fdtd::Solver<float> s2(fdtd::Grid(gradedEdges(10, 1.0)), 0.95); // the first engine took s's arrays
      {
        fdtd_tg::TinyGpuEngine second(cfg, s2);
      }
      const std::string err = cap.take();
      THEN("it opens and closes as usual") {
        INFO(err);
        REQUIRE(countLines(err, fdtd_tg::kCardOpenLine) == 1);
        REQUIRE(countLines(err, fdtd_tg::kCardClosedLine) == 1);
      }
    }
  }
}
