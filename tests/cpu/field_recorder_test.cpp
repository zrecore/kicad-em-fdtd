// BDD scenarios for the field data a run keeps on request (docs/ux.md, "Saved runs"; docs/PLAN.md, Next steps
// 16): the recorder shared by the window and by `emfdtd --keep-fields`.
#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>
#include <cmath>
#include <filesystem>
#include <mutex>

#include "../checkpoint_model.hpp"
#include "app/field_recorder.hpp"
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
