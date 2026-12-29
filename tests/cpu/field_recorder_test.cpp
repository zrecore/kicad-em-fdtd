// BDD scenarios for the field data a run keeps on request (docs/ux.md, "Saved runs"; docs/PLAN.md, Next steps
// 16): the recorder shared by the window and by `emfdtd --keep-fields`.
#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>
#include <cmath>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <mutex>

#include "../checkpoint_model.hpp"
#include "app/field_recorder.hpp"
#include "app/host_memory.hpp"
#include "app/run_store.hpp"
#include "board/snapshot.hpp"

namespace fs = std::filesystem;

namespace {
// The tiny board of the checkpoint scenarios (a few thousand cells), put together by hand: the full board
// pipeline (app::prepare) on even a small board takes minutes under the sanitizers.
app::Prepared tiny() {
  app::RunPlan plan{};
  sim::RunOptions opt = checkpoint_test::options();
  opt.maxSteps = 64;
  plan.sweepHz = {opt.fMinHz, opt.fMaxHz};
  plan.animationFrequencies = 3;
  plan.volumeResolution = 16;
  plan.fieldComponent = "ez";
  plan.pmlCells = opt.cpmlCells;
  plan.portImpedanceOhm = 50;
  return app::Prepared{plan, checkpoint_test::loadModel(), opt};
}

fs::path scratch(const std::string& name) {
  const fs::path dir = fs::path(FDTD_TEST_TMP) / "field_recorder" / name;
  fs::remove_all(dir);
  fs::create_directories(dir);
  return dir;
}
} // namespace

SCENARIO("A run that records its fields saves them, and the saved run reads back") {
  GIVEN("a 100 ohm load across a 50 ohm port, solved once plain and once with the field recorder") {
    const auto snap = checkpoint_test::snapshot();
    auto plain = tiny();
    const sim::RunResult base = sim::runOnePort(plain.model, plain.options, sim::makeCpuEngine);

    auto withFields = tiny();
    app::FieldRecorder rec;
    std::mutex mu;
    rec.layout(snap, withFields);
    rec.allocate();
    rec.attach(withFields.options, withFields.model.grid, mu, nullptr);
    const sim::RunResult r = sim::runOnePort(withFields.model, withFields.options, sim::makeCpuEngine);

    THEN("recording changes the S11 by less than 1e-12 (it only reads the fields)") {
      REQUIRE(r.s.s11.size() == base.s.s11.size());
      for (std::size_t i = 0; i < r.s.s11.size(); ++i)
        REQUIRE(std::abs(r.s.s11[i] - base.s.s11[i]) < 1e-12);
    }
    WHEN("the fields are saved with a manifest and the run folder is scanned") {
      const fs::path root = scratch("saved");
      const fs::path dir = root / "run-20260101-000000";
      fs::create_directories(dir);
      rec.farResults = rec.computeFar(r, withFields.plan.portImpedanceOhm);
      rec.save(dir);
      app::RunManifest m;
      m.id = dir.filename().string();
      m.fields = true;
      app::writeManifest(dir, m);
      const auto runs = app::scanRuns(root);
      THEN("the run is listed with its fields, and every field file is there") {
        REQUIRE(runs.size() == 1);
        REQUIRE(runs[0].fields);
        for (const char* name : {"slice_e", "volume_e", "power_eh"})
          REQUIRE(fs::exists(dir / "fields" / (std::string(name) + ".f16")));
      }
      AND_THEN("the slice and the volume read back with the recorded frequencies and a non-zero field") {
        for (const char* name : {"slice_e", "volume_e", "power_eh"}) {
          const auto acc = app::loadField(dir, name);
          REQUIRE(acc != nullptr);
          REQUIRE(acc->frequencies() == rec.frequencies.size());
          double sum = 0;
          for (std::size_t v = 0; v < acc->voxels(); ++v)
            sum += std::abs(acc->phasor(acc->frequencies() / 2, v));
          REQUIRE(sum > 0);
        }
        REQUIRE(app::loadField(dir, "volume_e")->voxels() == rec.dv.voxels());
      }
      AND_THEN("the estimated size is within 10 percent plus 1 MB of the folder's real size") {
        const double real = static_cast<double>(app::folderBytes(dir / "fields"));
        const double est = static_cast<double>(app::estimateFieldBytes(snap, withFields));
        REQUIRE(est >= real * 0.9 - 1e6);
        REQUIRE(est <= real * 1.1 + 1e6);
      }
    }
  }
}

// A 64-step run is a fragment of the pulse, so its figures (directivity, radiated share) are not physical and
// are not pinned here; the physics is in the full-transient dipole scenario below.
SCENARIO("The far field of a recorded run is finite and integrates to its power") {
  GIVEN("the tiny board (a 100 ohm load across a 50 ohm port), solved with the field recorder") {
    const auto snap = checkpoint_test::snapshot();
    auto p = tiny();
    // the same board with air enough around it for the far-field box (the plain tiny grid has none)
    const board::GridPlan plan{
        .lateralCell = 1e-3, .maxDielectricCell = 0.4e-3, .airMargin = 12e-3, .airCell = 1e-3};
    p.model = board::voxelize(snap, board::Selection{}, plan, 0.45e9);
    app::FieldRecorder rec;
    std::mutex mu;
    rec.layout(snap, p);
    rec.allocate();
    rec.attach(p.options, p.model.grid, mu, nullptr);
    const sim::RunResult r = sim::runOnePort(p.model, p.options, sim::makeCpuEngine);
    INFO(rec.ntffNote);
    REQUIRE(rec.hasNtff);
    WHEN("the far field is computed on a coarse 12 x 24 angular grid") {
      const auto far = rec.computeFar(r, p.plan.portImpedanceOhm, 12, 24);
      THEN("there is one result per far-field frequency, with every intensity finite and not negative") {
        REQUIRE(far.size() == rec.ntffFreqs.size());
        REQUIRE(far.size() >= 3);
        for (const auto& f : far) {
          REQUIRE(f.field.nTheta == 12);
          REQUIRE(f.field.nPhi == 24);
          REQUIRE(f.field.power > 0);
          for (double u : f.field.u) {
            REQUIRE(std::isfinite(u));
            REQUIRE(u >= 0);
          }
        }
      }
      AND_THEN("the power is the integral of the intensity over the sphere (within 1e-6)") {
        for (const auto& f : far) {
          const double dth = f.field.theta[1] - f.field.theta[0], dph = f.field.phi[1] - f.field.phi[0];
          double sum = 0;
          for (std::size_t t = 0; t < f.field.nTheta; ++t)
            for (std::size_t q = 0; q < f.field.nPhi; ++q)
              sum += f.field.u[t * f.field.nPhi + q] * std::sin(f.field.theta[t]) * dth * dph;
          REQUIRE(sum == Catch::Approx(f.field.power).epsilon(1e-6));
        }
      }
      AND_THEN("the peak is in the table and the directivity and efficiency are finite and positive") {
        for (const auto& f : far) {
          REQUIRE(f.field.peak ==
                  Catch::Approx(f.field.u[f.field.peakTheta * f.field.nPhi + f.field.peakPhi]));
          REQUIRE(std::isfinite(f.figures.directivity));
          REQUIRE(f.figures.directivity > 0);
          REQUIRE(std::isfinite(f.figures.efficiency));
          REQUIRE(f.figures.efficiency > 0);
        }
      }
    }
  }
}

namespace {
// Directivity of a thin center-fed dipole of total length `len` (the sinusoidal-current pattern, integrated).
double thinDipoleDirectivity(double freq, double len) {
  const double kh = 2 * std::acos(-1.0) * freq / 299792458.0 * len / 2;
  const int n = 20000;
  double fmax = 0, integral = 0;
  for (int i = 0; i < n; ++i) {
    const double th = (i + 0.5) * std::acos(-1.0) / n;
    const double F = (std::cos(kh * std::cos(th)) - std::cos(kh)) / std::sin(th);
    fmax = std::max(fmax, F * F);
    integral += F * F * std::sin(th) * std::acos(-1.0) / n;
  }
  return 2.0 * fmax / integral;
}

// A 30 mm strip dipole in air (two 14 mm arms, 3 mm wide, 2 mm gap with the port across it), a half wave
// near 4.4 GHz: a radiator whose answer is known, unlike the tiny load board (electrically 0.01 wavelength).
board::Snapshot dipoleSnapshot() {
  return board::parseSnapshot(R"({"format":"kicad-em-fdtd.snapshot","version":1,
    "board":{"name":"dipole"},
    "outline":[[0,0],[0.04,0],[0.04,0.01],[0,0.01]],
    "stackup":[{"name":"F.Cu","kind":"copper"},
               {"name":"core","kind":"dielectric","thickness":0.0008,"epsilon_r":1.0,"loss_tangent":0.0}],
    "copper":[{"layer":"F.Cu","owner":"","net":"A","polygon":[[0.005,0.0035],[0.019,0.0035],[0.019,0.0065],[0.005,0.0065]]},
              {"layer":"F.Cu","owner":"","net":"B","polygon":[[0.021,0.0035],[0.035,0.0035],[0.035,0.0065],[0.021,0.0065]]}],
    "vias":[],"components":[],
    "ports":[{"name":"P1","layer":"F.Cu","a":[0.0191,0.005],"b":[0.0209,0.005],"width":0.003,"impedance":50}]})");
}
} // namespace

namespace {
// The dipole above with the far field asked for by `mode`, at three frequencies of its band.
struct DipoleRun {
  board::Snapshot snap = dipoleSnapshot();
  app::Prepared p;
  app::FieldRecorder rec;
  std::mutex mu;
  sim::RunResult r;
  // Lays the recorder out but does not solve: a scenario may start the recording, or solve first, in between.
  explicit DipoleRun(const std::string& mode) : p(prepared(mode)) { rec.layout(snap, p); }
  // Full ring-down on a small grid (4000 steps): long enough for a physical far field, short enough to run
  // twice.
  static app::Prepared prepared(const std::string& mode) {
    app::RunPlan plan{};
    sim::RunOptions opt;
    opt.fMinHz = 3.5e9;
    opt.fMaxHz = 5.5e9;
    opt.points = 201; // 10 MHz bins
    opt.maxSteps = 40000;
    plan.bandHz = plan.sweepHz = plan.excitationHz = {opt.fMinHz, opt.fMaxHz};
    plan.animationFrequencies = 3;
    plan.volumeResolution = 8;
    plan.fieldComponent = "ez";
    plan.pmlCells = opt.cpmlCells;
    plan.portImpedanceOhm = 50;
    plan.farField.mode = mode;
    plan.farField.listHz = mode == "even" ? std::vector<double>{} : std::vector<double>{3.5e9, 4.5e9, 5.5e9};
    plan.farField.points = 3;
    const board::GridPlan grid{
        .lateralCell = 1e-3, .maxDielectricCell = 0.4e-3, .airMargin = 12e-3, .airCell = 1e-3};
    return {plan, board::voxelize(dipoleSnapshot(), board::Selection{}, grid, 5.5e9), opt};
  }
  // Attaches the recorder to the options and runs to the end of the decay on the CPU reference.
  void solve() {
    rec.allocate();
    rec.attach(p.options, p.model.grid, mu, nullptr);
    r = sim::runOnePort(p.model, p.options, sim::makeCpuEngine);
  }
};
} // namespace

SCENARIO("A far field recorded in time gives what the accumulators give", "[slow]") {
  GIVEN("a dipole run recorded in time and the same run accumulated at 3.5, 4.5 and 5.5 GHz") {
    DipoleRun acc("list"), rec("record");
    acc.solve();
    const fs::path dir = scratch("record") / "fields";
    rec.rec.startRecord(rec.p, dir);
    rec.solve();
    const auto a = acc.rec.computeFar(acc.r, 50, 12, 24);
    const auto b = rec.rec.computeFar(rec.r, 50, 12, 24);
    REQUIRE(a.size() == 3);
    THEN("recording does not touch the solve: the S11 is the same to the bit") {
      for (std::size_t i = 0; i < acc.r.s.s11.size(); ++i)
        REQUIRE(acc.r.s.s11[i] == rec.r.s.s11[i]);
    }
    THEN("the recorded run also has the dip of its S11, within one 10 MHz bin of the minimum") {
      REQUIRE(b.size() >= 4);
      const auto d = app::s11Dips(rec.r.s);
      bool found = false;
      for (const auto& f : b)
        found = found || std::abs(f.frequencyHz - d.front()) <= 10e6;
      REQUIRE(found);
    }
    THEN("every phasor agrees within 1 percent of its kind's peak, and power, efficiency and directivity "
         "within 1 "
         "percent") {
      const app::FarRecording file(dir / "ntff_time.f16");
      const std::vector<double> hz{3.5e9, 4.5e9, 5.5e9};
      const auto x = file.phasors(hz);
      const auto& ch = file.plan().channels;
      for (std::size_t k = 0; k < hz.size(); ++k) {
        double peak[2] = {0, 0}, worst[2] = {0, 0};
        for (std::size_t c = 0; c < ch.size(); ++c) {
          const int kind = ch[c].kind == fdtd::Kind::E ? 0 : 1;
          const std::complex<double> y(acc.rec.ntffAcc->phasor(k, c));
          peak[kind] = std::max(peak[kind], std::abs(y));
          worst[kind] = std::max(worst[kind], std::abs(x[k * ch.size() + c] - y));
        }
        INFO("f " << hz[k] << " E " << worst[0] / peak[0] << " H " << worst[1] / peak[1]);
        REQUIRE(worst[0] < 0.01 * peak[0]);
        REQUIRE(worst[1] < 0.01 * peak[1]);
      }
      for (const auto& f : a)
        for (const auto& g : b)
          if (std::abs(f.frequencyHz - g.frequencyHz) < 1) {
            REQUIRE(g.field.power == Catch::Approx(f.field.power).epsilon(0.01));
            REQUIRE(g.figures.efficiency == Catch::Approx(f.figures.efficiency).epsilon(0.01));
            REQUIRE(g.figures.directivity == Catch::Approx(f.figures.directivity).epsilon(0.01));
          }
    }
    THEN("a frequency nobody asked for is computed afterward from the file alone, within 1 percent of a run "
         "that "
         "accumulated it") {
      DipoleRun other("list");
      other.rec.ntffFreqs = {4.2e9};
      other.solve();
      const auto want = other.rec.computeFar(other.r, 50, 12, 24);
      const auto got = app::FarRecording(dir / "ntff_time.f16").farField({4.2e9}, 12, 24);
      REQUIRE(got[0].field.power == Catch::Approx(want[0].field.power).epsilon(0.01));
      REQUIRE(got[0].figures.efficiency == Catch::Approx(want[0].figures.efficiency).epsilon(0.01));
    }
    THEN("the file is within 5 percent plus 64 kB of the size the bound predicts for the steps it took") {
      const double size = static_cast<double>(fs::file_size(dir / "ntff_time.f16"));
      REQUIRE(size == Catch::Approx(static_cast<double>(rec.rec.recordBound(rec.p, rec.r.steps)))
                          .epsilon(0.05)
                          .margin(65536));
    }
    THEN("a truncated file and a foreign file are refused") {
      fs::copy_file(dir / "ntff_time.f16", dir / "cut.f16");
      fs::resize_file(dir / "cut.f16", fs::file_size(dir / "cut.f16") / 2);
      REQUIRE_THROWS_AS(app::FarRecording(dir / "cut.f16"), std::runtime_error);
      std::ofstream(dir / "foreign.f16") << "this is not a recording at all, not even close";
      REQUIRE_THROWS_AS(app::FarRecording(dir / "foreign.f16"), std::runtime_error);
    }
  }
}

SCENARIO("The far-field recording samples fast enough, keeps the leapfrog half step and respects its limit") {
  GIVEN("a synthetic E and H pair: two Gaussian pulses in the 3.5 to 5.5 GHz band, sampled every step") {
    const double dt = 2e-12, f0 = 4.5e9, tau = 1.1 / 2e9, t0 = 4 * tau;
    auto wave = [&](double t) {
      const double u = (t - t0) / tau;
      return std::exp(-u * u) * std::cos(2 * std::acos(-1.0) * f0 * (t - t0));
    };
    const std::vector<fdtd::PhasorChannel> ch{{fdtd::Kind::E, fdtd::X, 0}, {fdtd::Kind::H, fdtd::Y, 0}};
    const std::vector<double> hz{3.5e9, 4.5e9, 5.5e9};
    auto record = [&](std::size_t every) {
      std::vector<std::vector<float>> s;
      for (std::size_t n = every; n <= 2400; n += every) {
        const double t = static_cast<double>(n) * dt;
        s.push_back({static_cast<float>(wave(t)), static_cast<float>(wave(t - 0.5 * dt) / 377)});
      }
      return app::recordDft(ch, s, dt, every, hz);
    };
    // the reference: the accumulators' own class at every step
    fdtd::PhasorBank bank;
    const auto list = bank.add(ch, hz);
    for (std::size_t n = 1; n <= 2400; ++n) {
      const double t = static_cast<double>(n) * dt;
      bank.accumulate(list, dt, t, 0.5 * dt, [&](fdtd::Kind k, fdtd::Axis, std::uint32_t) {
        return static_cast<double>(
            static_cast<float>(k == fdtd::Kind::E ? wave(t) : wave(t - 0.5 * dt) / 377));
      });
    }
    auto error = [&](const std::vector<std::complex<double>>& x) {
      double worst = 0;
      for (std::size_t k = 0; k < hz.size(); ++k)
        for (std::size_t c = 0; c < 2; ++c)
          worst = std::max(worst, std::abs(x[k * 2 + c] - bank.phasor(list, k, c)) /
                                      std::abs(bank.phasor(list, 1, c)));
      return worst;
    };
    const std::size_t every = app::recordInterval({3.5e9, 5.5e9}, dt, 1);
    THEN("every step, it is the accumulators' transform to 1e-9") {
      REQUIRE(error(record(1)) < 1e-9);
    }
    THEN("without the half step of H the error is far above that (a check that the check can fail)") {
      auto x = record(1);
      for (std::size_t k = 0; k < hz.size(); ++k)
        x[k * 2 + 1] *= std::polar(1.0, -2 * std::acos(-1.0) * hz[k] * 0.5 * dt);
      REQUIRE(error(x) > 1e-3);
    }
    THEN("at the chosen interval the error is below 1e-4") {
      INFO("interval " << every);
      REQUIRE(every > 10);
      REQUIRE(error(record(every)) < 1e-4);
    }
    THEN("at a quarter of the rate it is above 10 percent") {
      REQUIRE(error(record(app::recordInterval({3.5e9, 5.5e9}, dt, 1, 4))) > 0.1);
    }
    THEN("the interval is a multiple of the sampling cadence, and a cadence too coarse for the band is "
         "refused") {
      REQUIRE(app::recordInterval({3.5e9, 5.5e9}, dt, 7) % 7 == 0);
      REQUIRE_THROWS_AS(app::recordInterval({3.5e9, 5.5e9}, dt, 64), std::runtime_error);
    }
    THEN("a band of no width at 0 Hz (a recorder never given one) is refused, not turned into an interval") {
      // 2026-12-26: 1 / 0 Hz cast to an integer is undefined; on x86 it made the interval 0 and a later
      // division trapped on Windows CI, on ARM it saturated and passed
      REQUIRE_THROWS_AS(app::recordInterval({0.0, 0.0}, dt, 1), std::invalid_argument);
    }
  }
  GIVEN("a run in any other mode, with a limit of 1 MB") {
    for (const std::string mode : {"channels", "even", "list", "resonance"}) {
      DipoleRun d(mode);
      auto p = d.p;
      p.plan.farField.maxBytes = 1e6;
      app::FieldRecorder rec;
      rec.layout(d.snap, p);
      THEN("mode " + mode + " records nothing, so nothing of the run's steps is taken from it") {
        sim::RunOptions opt = p.options;
        rec.capRun(opt, p);
        REQUIRE(opt.maxSteps == p.options.maxSteps);
        REQUIRE(opt.maxStepsSetting == "max_steps");
        REQUIRE(rec.recordStepLimit(p) == p.options.maxSteps);
      }
    }
  }
  GIVEN("a run in the mode record whose limit holds one and a half times its estimated length, and no more") {
    DipoleRun d("record");
    auto p = d.p;
    p.options.maxSteps = 1'000'000;
    app::FieldRecorder rec;
    rec.layout(d.snap, p);
    const std::size_t expected = app::estimate(p, true, 0).steps;
    const auto limit = [&](double times) {
      p.plan.farField.maxBytes = static_cast<double>(
          rec.recordBound(p, static_cast<std::size_t>(times * static_cast<double>(expected))));
      app::FieldRecorder r2;
      r2.layout(d.snap, p);
      return r2.recordRefusal(p);
    };
    THEN("a little more is accepted and a little less refused, with the setting named") {
      REQUIRE(limit(1.6).empty());
      REQUIRE(limit(1.4).find("far_field_max_mb") != std::string::npos);
    }
    THEN("the run is ended where the recording would outgrow the limit, and the warning will name that "
         "limit") {
      REQUIRE(limit(2.0).empty());
      app::FieldRecorder r2;
      r2.layout(d.snap, p);
      r2.startRecord(p, scratch("cap") / "fields");
      sim::RunOptions opt = p.options;
      r2.capRun(opt, p);
      REQUIRE(opt.maxSteps < 1'000'000);
      REQUIRE(opt.maxSteps + 2 * opt.sampleEvery > 2 * expected);
      REQUIRE(static_cast<double>(r2.recordBound(p, opt.maxSteps)) <= p.plan.farField.maxBytes);
      REQUIRE(opt.maxStepsSetting == "far_field_max_mb");
    }
    THEN("a limit of steps under one advance is left as it is") {
      p.options.maxSteps = 7;
      p.plan.farField.maxBytes = 1e12;
      REQUIRE(rec.recordStepLimit(p) == 7);
    }
  }
  GIVEN("a run in the mode record with a 1 MB limit") {
    DipoleRun d("record");
    auto p = d.p;
    p.plan.farField.maxBytes = 1e6;
    app::FieldRecorder rec;
    rec.layout(d.snap, p);
    const fs::path dir = scratch("limit") / "fields";
    THEN("it is refused before the solve, names the setting, and leaves no file") {
      REQUIRE_THROWS_AS(rec.startRecord(p, dir), app::SettingsError);
      REQUIRE_FALSE(fs::exists(dir / "ntff_time.f16"));
    }
    AND_THEN("a recording that is never finished deletes its file") {
      p.plan.farField.maxBytes = 1e12;
      {
        app::FieldRecorder r2;
        r2.layout(d.snap, p);
        r2.startRecord(p, dir);
        REQUIRE(fs::exists(dir / "ntff_time.f16"));
      }
      REQUIRE_FALSE(fs::exists(dir / "ntff_time.f16"));
    }
  }
}

namespace {
// An engine that only holds field values: what the recorder reads.
struct FieldEngine : sim::Engine {
  std::array<std::vector<float>, 2> v; // E and H, every component the same
  void advance(std::uint32_t) override {}
  const std::vector<double>& edgeVoltage(std::size_t) const override { return none_; }
  std::span<const float> field(fdtd::Kind kind, fdtd::Axis) const override {
    return v[kind == fdtd::Kind::E ? 0 : 1];
  }
  double time() const override { return 0; }
  std::size_t addPhasorList(std::vector<fdtd::PhasorChannel>, std::vector<double>) override { return 0; }
  void accumulate(std::size_t, double) override {}
  std::complex<double> phasor(std::size_t, std::size_t, std::size_t) const override { return {}; }
  void copyPhasors(std::size_t, std::span<float>, std::span<float>) const override {}
  void saveState(core::ByteWriter&) const override {}
  void restoreState(core::ByteReader&) override {}

private:
  std::vector<double> none_;
};
} // namespace

SCENARIO("A weak H sample keeps its precision next to a strong E in the recording") {
  GIVEN("one recorded sample: E 1 V/m, H 1/377 A/m, and a second H node a thousand times weaker") {
    FieldEngine e;
    e.v = {std::vector<float>{1.0f, 1.0f}, std::vector<float>{1.0f / 377, 1e-3f / 377}};
    fdtd::NtffPlan plan;
    plan.channels = {{fdtd::Kind::E, fdtd::X, 0}, {fdtd::Kind::H, fdtd::Y, 0}, {fdtd::Kind::H, fdtd::Y, 1}};
    const fs::path file = scratch("weak") / "fields" / "ntff_time.f16";
    {
      app::FarRecorder rec(file, plan, 10);
      rec.sample(e, 10);
      sim::RunResult r;
      r.dt = 1e-12;
      rec.finish(r, 50);
    }
    THEN("at zero frequency each channel is value x interval to 1e-3 (E's scale on H would be off by 1 "
         "percent or "
         "more at the weak node)") {
      const auto x = app::FarRecording(file).phasors({0.0});
      REQUIRE(x[0].real() == Catch::Approx(1e-11).epsilon(1e-3));
      REQUIRE(x[1].real() == Catch::Approx(1e-11 / 377).epsilon(1e-3));
      REQUIRE(x[2].real() == Catch::Approx(1e-14 / 377).epsilon(1e-3));
    }
  }
}

SCENARIO("Two recordings of the same plan are the same bytes, whatever the plan's padding held",
         "[far_record]") {
  GIVEN("one plan built twice into memory filled first with 0xAB and then with 0xCD") {
    FieldEngine e;
    e.v = {std::vector<float>{1.0f, 0.5f}, std::vector<float>{0.25f, 0.125f}};
    // a plan whose element and flux structs carry `fill` in their padding bytes
    auto planWith = [](unsigned char fill) {
      fdtd::NtffPlan plan;
      plan.channels = {{fdtd::Kind::E, fdtd::X, 0}, {fdtd::Kind::H, fdtd::Y, 1}};
      plan.elements.resize(2);
      plan.flux.resize(2);
      std::memset(plan.elements.data(), fill, plan.elements.size() * sizeof(fdtd::NtffElement));
      std::memset(plan.flux.data(), fill, plan.flux.size() * sizeof(fdtd::NtffFluxTerm));
      for (std::uint32_t i = 0; i < 2; ++i) {
        auto& el = plan.elements[i];
        el.type = i ? 'M' : 'J';
        el.axis = static_cast<int>(i);
        el.pos = {1e-3 * i, 2e-3, 3e-3};
        el.weight = 1e-6;
        el.sign = 1;
        el.chanA = i;
        el.chanB = UINT32_MAX;
        auto& f = plan.flux[i];
        f.sign = -1;
        f.weight = 2e-6;
        f.chanE = 0;
        f.chanHa = 1;
        f.chanHb = 1;
      }
      return plan;
    };
    // records one sample of `plan` into a new folder named `tag`; returns the file's bytes
    auto record = [&](const char* tag, const fdtd::NtffPlan& plan) {
      const fs::path file = scratch(tag) / "fields" / "ntff_time.f16";
      {
        app::FarRecorder rec(file, plan, 10);
        rec.sample(e, 10);
        sim::RunResult r;
        r.dt = 1e-12;
        rec.finish(r, 50);
      }
      std::ifstream in(file, std::ios::binary);
      return std::string(std::istreambuf_iterator<char>(in), {});
    };
    WHEN("each is recorded") {
      const std::string a = record("padAB", planWith(0xAB)), b = record("padCD", planWith(0xCD));
      THEN("the two files are identical") {
        REQUIRE(!a.empty());
        REQUIRE(a == b);
      }
    }
  }
}

SCENARIO("The mode resonance records at the dip the first solve found", "[slow]") {
  GIVEN("a dipole solved once for its S11 and again with the recorder at its dips") {
    DipoleRun d("resonance");
    d.p.plan.farField.listHz.clear();
    d.rec.layout(d.snap, d.p);
    REQUIRE(d.rec.farPending);
    const sim::RunResult first = sim::runOnePort(d.p.model, d.p.options, sim::makeCpuEngine);
    d.rec.resolveFar(d.p, first.s);
    d.solve();
    const auto far = d.rec.computeFar(d.r, 50, 12, 24);
    THEN("the two S11 curves agree to 1e-6") {
      for (std::size_t i = 0; i < first.s.s11.size(); ++i)
        REQUIRE(std::abs(first.s.s11[i] - d.r.s.s11[i]) < 1e-6);
    }
    THEN("the far field is at the S11 minimum, within one 10 MHz bin, and no warning is due") {
      std::size_t k = 0;
      for (std::size_t i = 1; i < d.r.s.s11.size(); ++i)
        if (std::abs(d.r.s.s11[i]) < std::abs(d.r.s.s11[k]))
          k = i;
      REQUIRE(far.size() == 1);
      REQUIRE(std::abs(far[0].frequencyHz - d.r.s.frequenciesHz[k]) <= 10e6);
      REQUIRE(app::farFieldWarning(d.rec.ntffFreqs, d.r.s).empty());
      REQUIRE(far[0].figures.efficiency == Catch::Approx(1.0).epsilon(0.03));
    }
  }
}

SCENARIO("A resonant dipole run to the end of its ring-down radiates what its port accepts", "[slow]") {
  GIVEN("a 30 mm strip dipole in air, solved until the port voltage has decayed, with the recorder") {
    const auto snap = dipoleSnapshot();
    app::RunPlan plan{};
    sim::RunOptions opt;
    opt.fMinHz = 3.5e9;
    opt.fMaxHz = 5.5e9;
    opt.points = 9;
    opt.cpmlCells = 8;
    opt.decay = 1e-3;
    opt.maxSteps = 40000;
    plan.sweepHz = {opt.fMinHz, opt.fMaxHz};
    plan.animationFrequencies = 3;
    plan.volumeResolution = 16;
    plan.fieldComponent = "ez";
    plan.pmlCells = opt.cpmlCells;
    plan.portImpedanceOhm = 50;
    const board::GridPlan grid{
        .lateralCell = 1e-3, .maxDielectricCell = 0.4e-3, .airMargin = 12e-3, .airCell = 1e-3};
    app::Prepared p{plan, board::voxelize(snap, board::Selection{}, grid, 5.5e9), opt};
    app::FieldRecorder rec;
    std::mutex mu;
    rec.layout(snap, p);
    rec.allocate();
    rec.attach(p.options, p.model.grid, mu, nullptr);
    const sim::RunResult r = sim::runOnePort(p.model, p.options, sim::makeCpuEngine);
    REQUIRE(rec.hasNtff);
    WHEN("the far field is computed on a coarse 12 x 24 angular grid") {
      const auto far = rec.computeFar(r, p.plan.portImpedanceOhm, 12, 24);
      THEN("the run ended on the decay of the port voltage, not on the step cap") {
        REQUIRE(r.steps < p.options.maxSteps); // measured 4000 of 40000 steps
      }
      AND_THEN("the radiated power is the accepted power within 3 percent at every far-field frequency "
               "(a lossless dipole; measured 0.9988 to 1.0007)") {
        REQUIRE(far.size() >= 3);
        for (const auto& f : far)
          REQUIRE(f.figures.efficiency == Catch::Approx(1.0).epsilon(0.03));
      }
      AND_THEN("the directivity is a thin 30 mm dipole's within 6 percent (measured 1.574, 1.641, 1.741 "
               "against 1.565, 1.611, 1.676 at 3.5, 4.5, 5.5 GHz; 1.64 is the half wave's)") {
        for (const auto& f : far)
          REQUIRE(f.figures.directivity ==
                  Catch::Approx(thinDipoleDirectivity(f.frequencyHz, 0.030)).epsilon(0.06));
      }
    }
  }
}

SCENARIO("A size estimate counts the far-field and current channels without building them, to the byte",
         "[estimate]") {
  GIVEN("the tiny board without room for a far field and with it, and the dipole in every far-field mode") {
    struct Board {
      std::string name;
      board::Snapshot snap;
      app::Prepared p;
    };
    std::vector<Board> boards;
    boards.push_back({"tiny, no far-field box", checkpoint_test::snapshot(), tiny()});
    auto roomy = tiny();
    const board::GridPlan air{
        .lateralCell = 1e-3, .maxDielectricCell = 0.4e-3, .airMargin = 12e-3, .airCell = 1e-3};
    roomy.model = board::voxelize(checkpoint_test::snapshot(), board::Selection{}, air, 0.45e9);
    boards.push_back({"tiny with air", checkpoint_test::snapshot(), roomy});
    for (const char* mode : {"list", "even", "resonance", "record"})
      boards.push_back({std::string("dipole, ") + mode, dipoleSnapshot(), DipoleRun::prepared(mode)});
    WHEN("each is laid out in full and by sizes only") {
      THEN("the saved bytes, the recording bound and limit and the far-field choice are the same, and the "
           "estimate is the full layout's saved bytes") {
        for (const Board& b : boards) {
          INFO(b.name);
          app::FieldRecorder full, sizes;
          full.layout(b.snap, b.p);
          sizes.layoutSizes(b.snap, b.p);
          REQUIRE(sizes.savedBytes() == full.savedBytes());
          REQUIRE(app::estimateFieldBytes(b.snap, b.p) == full.savedBytes());
          REQUIRE(sizes.hasNtff == full.hasNtff);
          REQUIRE(sizes.ntffNote == full.ntffNote);
          REQUIRE(sizes.ntffFreqs == full.ntffFreqs);
          REQUIRE(sizes.farPending == full.farPending);
          REQUIRE(sizes.farNotes == full.farNotes);
          REQUIRE(sizes.recordBound(b.p, 1000) == full.recordBound(b.p, 1000));
          if (!full.hasNtff) // a recorder with no far-field box records nothing
            REQUIRE(full.recordBound(b.p, 1000) == 0);
          REQUIRE(sizes.recordStepLimit(b.p) == full.recordStepLimit(b.p));
          REQUIRE(sizes.recordRefusal(b.p) == full.recordRefusal(b.p));
          REQUIRE(sizes.currentList.channels.empty());
          REQUIRE(sizes.ntffPlan.channels.empty());
        }
      }
      AND_THEN("every board but the first has a far-field box and every board has surface-current cells, so "
               "both counts were exercised") {
        for (std::size_t n = 0; n < boards.size(); ++n) {
          app::FieldRecorder full;
          full.layout(boards[n].snap, boards[n].p);
          REQUIRE(full.hasNtff == (n > 0));
          REQUIRE(!full.currentList.channels.empty());
        }
      }
      AND_THEN("a recorder laid out by sizes refuses to allocate or to record") {
        app::FieldRecorder sizes;
        sizes.layoutSizes(boards[1].snap, boards[1].p);
        REQUIRE_THROWS_AS(sizes.allocate(), std::logic_error);
        REQUIRE_THROWS_AS(sizes.startRecord(boards[1].p, scratch("sizes_only")), std::logic_error);
      }
    }
  }
}

SCENARIO("A far-field recording whose strip count does not fit in the file is refused before it is used",
         "[far_record][resource]") {
  GIVEN("a finished recording with no port history, its strip count changed to 2^24 (400 MB of empty "
        "vectors on develop at 7841653, then a 'truncated' error)") {
    fdtd::NtffPlan plan;
    plan.channels = {{fdtd::Kind::E, fdtd::X, 0}};
    const fs::path file = scratch("strips") / "fields" / "ntff_time.f16";
    {
      app::FarRecorder rec(file, plan, 10);
      sim::RunResult r;
      r.dt = 1e-12;
      rec.finish(r, 50);
    }
    // the footer's first word is where the port block starts: dt, impedance, strip resistance (8 B each),
    // the two empty histories (an 8-byte count each), then the strip count
    std::fstream io(file, std::ios::in | std::ios::out | std::ios::binary);
    const auto size = static_cast<std::streamoff>(fs::file_size(file));
    std::uint64_t portAt = 0;
    io.seekg(size - 20);
    io.read(reinterpret_cast<char*>(&portAt), 8);
    const std::uint64_t strips = 1ull << 24;
    io.seekp(static_cast<std::streamoff>(portAt + 40));
    io.write(reinterpret_cast<const char*>(&strips), 8);
    io.close();
    WHEN("it is read") {
      const std::uint64_t before = app::hostMemoryPeak().peakBytes;
      std::string error;
      try {
        app::FarRecording read(file);
      } catch (const std::exception& e) {
        error = e.what();
      }
      THEN("it is refused as inconsistent and the memory peak grows by less than 64 MiB") {
        REQUIRE(error.find("inconsistent") != std::string::npos);
        REQUIRE(app::hostMemoryPeak().peakBytes - before < (64ull << 20));
      }
    }
  }
}
