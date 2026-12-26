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
#include <filesystem>
#include <fstream>
#include <iterator>
#include <memory>
#include <string>
#include <vector>

#include "app/port_record.hpp"
#include "core/bytes.hpp"
#include "fdtd_tg/tinygpu_engine.hpp"
#include "sim/simulation.hpp"

#include "../checkpoint_model.hpp"
#include "../line_into_boundary.hpp"

namespace {

// The helper configuration for the device under test (see the file comment). SKIPs the scenario when no
// Python is available for it.
fdtd_tg::HelperConfig testConfig() {
  fdtd_tg::HelperConfig c;
  const char* backend = std::getenv("EMFDTD_TINYGPU_BACKEND");
  c.backend = backend && *backend ? backend : "reference";
  const char* py =
      std::getenv(c.backend == "tinygpu" ? "EMFDTD_TINYGPU_PYTHON" : "EMFDTD_TINYGPU_TEST_PYTHON");
  if (c.backend == "tinygpu" && !(py && *py)) // CMake's Python has no tinygrad: the card needs the setup's
    SKIP("no eGPU configured: set EMFDTD_TINYGPU_PYTHON and EMFDTD_TINYGPU_CACHE (docs/tinygpu.md)");
  c.python = py && *py ? py : FDTD_TINYGPU_TEST_PYTHON;
  if (c.python.empty())
    SKIP("no Python for the TinyGPU helper (set EMFDTD_TINYGPU_TEST_PYTHON)");
  c.package = FDTD_TINYGPU_PACKAGE;
  const char* cache = std::getenv("EMFDTD_TINYGPU_CACHE");
  c.cache =
      cache && *cache ? std::filesystem::path(cache) : std::filesystem::path(FDTD_TEST_TMP) / "tinygpu-cache";
  return c;
}

// A pulse in Ez at node (i, j, k) of a solver (the GPU scenarios' seed).
void seedPulse(fdtd::Solver<float>& s, std::size_t i, std::size_t j, std::size_t k) {
  s.mutableField(fdtd::Kind::E, fdtd::Z)[s.grid().nodeIndex(i, j, k)] = 1.0f;
}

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

// Graded edges: `cells` cells starting at 1 mm, each `ratio` times the last.
std::array<std::vector<double>, 3> gradedEdges(int cells, double ratio) {
  std::array<std::vector<double>, 3> edges;
  for (auto& e : edges) {
    double x = 0;
    e.push_back(x);
    for (int i = 0; i < cells; ++i)
      e.push_back(x += 1e-3 * std::pow(ratio, i));
  }
  return edges;
}

// A 50 ohm port's pulse (the GPU scenarios' waveform).
double pulse(double t) {
  const double tau = 2e-11, u = (t - 4 * tau) / tau;
  return -u * std::exp(-u * u);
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

// The wideband dielectric model runs on the CPU reference only until its GPU path is built (phase 3 of
// out/dispersion-plan-20261225/PLAN.md): the TinyGPU engine has no pole update, so runOnePort must refuse it.
SCENARIO("A wideband dielectric run on the TinyGPU engine is refused, saying how to run it on the CPU",
         "[tinygpu][dispersion]") {
  GIVEN("a model with two dielectric poles filling an 8 mm PEC box and one 50 ohm port") {
    board::Model m{fdtd::Grid::uniform({8, 8, 8}, {8e-3, 8e-3, 8e-3})};
    fdtd::Material slab{4.36, 0.004, false};
    slab.deltaEps = {0.1, 0.05, 0, 0};
    m.materials = {slab};
    m.cellMaterial.assign(m.grid.cellCount(), 0);
    m.poleHz = {1e9, 5e9};
    board::PortPlan port{"P1", 50.0, 1, 1, {}, false};
    port.edges.push_back({fdtd::LumpedPort{4, 4, 4, fdtd::Z, 50.0, {}}, 0, 1.0, 1.0});
    m.ports.push_back(port);
    sim::RunOptions opt;
    opt.cpmlCells = 0;
    opt.maxSteps = 32;
    const auto cfg = testConfig();
    WHEN("runOnePort is given the TinyGPU engine, then the CPU engine") {
      const sim::EngineFactory tinygpu = [&](fdtd::Solver<float>& s) {
        return std::make_unique<fdtd_tg::TinyGpuEngine>(cfg, s);
      };
      THEN("the TinyGPU run throws the refusal that names --cpu before a step; the CPU run goes ahead") {
        REQUIRE_THROWS_WITH(sim::runOnePort(m, opt, tinygpu), Catch::Matchers::ContainsSubstring("--cpu"));
        CHECK(sim::runOnePort(m, opt, sim::makeCpuEngine).steps == 32);
      }
    }
  }
}
