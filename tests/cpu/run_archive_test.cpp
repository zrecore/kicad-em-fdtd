// BDD scenarios for the saved field data of a run (docs/PLAN.md, Next steps 16).
#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <random>
#include <string>

#include "app/host_memory.hpp"
#include "app/run_archive.hpp"
#include "app/run_store.hpp"
#include "app/selection_store.hpp"
#include "fdtd/sparam.hpp"

namespace fs = std::filesystem;

namespace {
fs::path scratch(const std::string& name) {
  const char* base = std::getenv("FDTD_TEST_TMP");
  const fs::path dir = (base ? fs::path(base) : fs::temp_directory_path()) / "run_archive";
  fs::create_directories(dir);
  return dir / name;
}

// Writes a phasor file's 24-byte header (magic, version 1, nf frequencies, nv voxels) followed by `extra`
// zero bytes: a file that holds less than its header claims, or exactly as much, for the size checks.
void writeHeader(const fs::path& file, std::uint64_t nf, std::uint64_t nv, std::size_t extra) {
  std::ofstream out(file, std::ios::binary);
  const std::uint32_t version = 1;
  out.write("EMFP", 4);
  out.write(reinterpret_cast<const char*>(&version), sizeof version);
  out.write(reinterpret_cast<const char*>(&nf), sizeof nf);
  out.write(reinterpret_cast<const char*>(&nv), sizeof nv);
  const std::vector<char> zeros(extra, 0);
  out.write(zeros.data(), static_cast<std::streamsize>(zeros.size()));
}
} // namespace

SCENARIO("Phasors are saved in half precision and read back") {
  GIVEN("three frequencies over 1000 voxels, with values around 1e-8 (solver units are tiny)") {
    viz::PhasorAccumulator acc({2.4e9, 2.44e9, 2.48e9}, 1000);
    std::mt19937 rng(7);
    std::normal_distribution<float> nd(0.0f, 1e-8f);
    std::vector<float> re(3000), im(3000);
    for (std::size_t i = 0; i < 3000; ++i) {
      re[i] = nd(rng);
      im[i] = nd(rng);
    }
    for (std::size_t i = 2000; i < 3000; ++i)
      re[i] = im[i] = 0.0f; // the third frequency saw no field at all
    acc.load(re, im);
    const auto file = scratch("roundtrip.f16");
    app::savePhasors(file, acc);
    const auto back = app::loadPhasors(file);
    THEN("the frequencies and size are kept") {
      REQUIRE(back->frequencies() == 3);
      REQUIRE(back->voxels() == 1000);
      REQUIRE(back->frequencyHz(1) == Catch::Approx(2.44e9));
    }
    AND_THEN("every value is within 0.1 % of the largest value at its frequency") {
      for (std::size_t k = 0; k < 2; ++k) {
        float peak = 0;
        for (std::size_t v = 0; v < 1000; ++v)
          peak = std::max({peak, std::abs(acc.phasor(k, v).real()), std::abs(acc.phasor(k, v).imag())});
        for (std::size_t v = 0; v < 1000; ++v) {
          REQUIRE(std::abs(back->phasor(k, v).real() - acc.phasor(k, v).real()) <= 1e-3f * peak);
          REQUIRE(std::abs(back->phasor(k, v).imag() - acc.phasor(k, v).imag()) <= 1e-3f * peak);
        }
      }
    }
    AND_THEN("a frequency without field stays exactly zero") {
      for (std::size_t v = 0; v < 1000; ++v)
        REQUIRE(back->phasor(2, v) == std::complex<float>(0.0f, 0.0f));
    }
    AND_THEN("the file is about a quarter of the size of the float arrays") {
      REQUIRE(fs::file_size(file) < 3000 * 2 * sizeof(float) / 2 + 200);
    }
  }
}

SCENARIO("Phasors parsed from a file's bytes are the phasors loaded from the file, refusals included",
         "[run_archive][fuzz]") {
  // parsePhasors is the reader the fuzz target drives (fuzz/, docs/fuzzing.md); loadPhasors streams the file
  // through the same code, so both must agree on every value and every refusal.
  GIVEN("two frequencies over 50 voxels, saved to a file") {
    viz::PhasorAccumulator acc({2.4e9, 2.5e9}, 50);
    std::vector<float> re(100), im(100);
    for (std::size_t i = 0; i < 100; ++i) {
      re[i] = 1e-9f * static_cast<float>(i);
      im[i] = -2e-9f * static_cast<float>(i % 7);
    }
    acc.load(re, im);
    const auto file = scratch("bytes.f16");
    app::savePhasors(file, acc);
    std::ifstream in(file, std::ios::binary);
    const std::string bytes{std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>()};
    const app::HostRam ram{1ull << 30, 1ull << 30, 0};
    WHEN("its bytes are parsed and the file is loaded") {
      const auto fromBytes = app::parsePhasors(bytes, ram, file.string());
      const auto fromFile = app::loadPhasors(file, ram);
      THEN("the frequencies and every value are the same, exactly (tolerance 0)") {
        REQUIRE(fromBytes->frequencies() == fromFile->frequencies());
        REQUIRE(fromBytes->voxels() == fromFile->voxels());
        for (std::size_t k = 0; k < 2; ++k) {
          REQUIRE(fromBytes->frequencyHz(k) == fromFile->frequencyHz(k));
          for (std::size_t v = 0; v < 50; ++v)
            REQUIRE(fromBytes->phasor(k, v) == fromFile->phasor(k, v));
        }
      }
    }
    WHEN("the bytes are cut by one byte, and the file with them") {
      const std::string cut = bytes.substr(0, bytes.size() - 1);
      std::ofstream(file, std::ios::binary | std::ios::trunc) << cut;
      std::string fromBytes, fromFile;
      try {
        (void)app::parsePhasors(cut, ram, file.string());
      } catch (const std::runtime_error& e) {
        fromBytes = e.what();
      }
      try {
        (void)app::loadPhasors(file, ram);
      } catch (const std::runtime_error& e) {
        fromFile = e.what();
      }
      THEN("both are refused with the same message, naming the file and its size") {
        REQUIRE(fromBytes.find("the header claims") != std::string::npos);
        REQUIRE(fromBytes.find(file.string()) != std::string::npos);
        REQUIRE(fromBytes == fromFile);
      }
    }
  }
}

SCENARIO("A damaged phasor file is refused, not half-read") {
  GIVEN("a saved file cut short, and a file that is not ours") {
    viz::PhasorAccumulator acc({2.4e9}, 100);
    const auto file = scratch("cut.f16");
    app::savePhasors(file, acc);
    fs::resize_file(file, fs::file_size(file) - 10);
    const auto other = scratch("other.f16");
    std::ofstream(other) << "not a phasor file at all, but long enough to read a header from";
    THEN("loading either throws") {
      REQUIRE_THROWS(app::loadPhasors(file));
      REQUIRE_THROWS(app::loadPhasors(other));
      REQUIRE_THROWS(app::loadPhasors(scratch("missing.f16")));
    }
  }
}

SCENARIO("A phasor file whose header claims more than the file holds is refused before anything is allocated",
         "[run_archive][resource]") {
  // 2^31 voxels at one frequency: the reader's own cap, and 16 GiB of floats (re and im) that develop at
  // 7841653 zero-filled before it noticed the file was short (out/resource-audit-20261228/REPORT.md, 1.1).
  constexpr std::uint64_t kVoxels = 1ull << 31;
  GIVEN("a 32-byte file whose header claims one frequency over 2^31 voxels") {
    const auto file = scratch("claims_16gib.f16");
    writeHeader(file, 1, kVoxels, 8);
    REQUIRE(fs::file_size(file) == 32);
    WHEN("it is loaded") {
      const std::uint64_t before = app::hostMemoryPeak().peakBytes;
      std::string error;
      try {
        (void)app::loadPhasors(file);
      } catch (const std::exception& e) {
        error = e.what();
      }
      const std::uint64_t after = app::hostMemoryPeak().peakBytes;
      THEN("it is refused for its size, and the process's memory peak grows by less than 16 MiB") {
        REQUIRE(error.find("bytes") != std::string::npos);
        REQUIRE(after - before < (16ull << 20));
      }
    }
  }
  GIVEN("a file of exactly the size its header claims, one frequency over 1000 voxels (16 kB in memory)") {
    const auto file = scratch("exact_1000.f16");
    writeHeader(file, 1, 1000, 8 + 4 + 4 * 1000);
    WHEN("the machine has 1 MiB in all and only 1 kB available now") {
      THEN("it loads: the available figure moves with other programs and never refuses") {
        REQUIRE(app::loadPhasors(file, app::HostRam{1ull << 20, 1000, 0})->voxels() == 1000);
      }
    }
    WHEN("the machine has 10 kB of memory in all, less than the 16 kB the reader holds at its peak") {
      std::string error;
      try {
        (void)app::loadPhasors(file, app::HostRam{10000, 10000, 0});
      } catch (const std::exception& e) {
        error = e.what();
      }
      THEN("it is refused, naming what it needs and what the machine has") {
        REQUIRE(error.find("memory") != std::string::npos);
        REQUIRE(error.find("16000") != std::string::npos);
        REQUIRE(error.find("10000") != std::string::npos);
      }
    }
    WHEN("the file has one byte more than its header claims") {
      std::ofstream(file, std::ios::binary | std::ios::app).put('x');
      THEN("it is refused too: a file that does not match its header is not ours") {
        REQUIRE_THROWS(app::loadPhasors(file));
      }
    }
  }
}

SCENARIO("A project's saved runs are listed, reopened and pruned") {
  GIVEN("three run folders, each with fields, one without a manifest") {
    const fs::path root = scratch("runs");
    fs::remove_all(root);
    for (const char* id : {"run-20260101-000001", "run-20260102-000001", "run-20260103-000001"}) {
      const fs::path dir = root / id;
      fs::create_directories(dir);
      viz::PhasorAccumulator acc({2.4e9, 2.5e9}, 10);
      std::vector<float> re(20, 1e-7f), im(20, -2e-7f);
      acc.load(re, im);
      app::FarResult far;
      far.frequencyHz = 2.4e9;
      far.field.nTheta = 1;
      far.field.nPhi = 2;
      far.field.theta = {0.1};
      far.field.phi = {0.2, 0.3};
      far.field.u = {1.5, 2.5};
      far.field.peak = 2.5;
      far.figures.gain = 1.25;
      app::saveFields(dir, {{"slice_e", &acc}, {"missing", nullptr}}, {far});
      fdtd::SParam1 s;
      s.frequenciesHz = {2.4e9, 2.5e9};
      s.s11 = {{0.5, 0.0}, {0.1, 0.0}};
      std::ofstream f(dir / "s11.s1p");
      fdtd::writeTouchstone(f, s, "test");
    }
    app::RunManifest m;
    m.id = "run-20260103-000001";
    m.board = "demo";
    m.bestDb = -20;
    m.bestHz = 2.5e9;
    m.fields = true;
    app::writeManifest(root / m.id, m);
    WHEN("the runs are scanned") {
      const auto runs = app::scanRuns(root);
      THEN("they are listed newest first, with the manifest or the S11 file as the source") {
        REQUIRE(runs.size() == 3);
        REQUIRE(runs[0].id == "run-20260103-000001");
        REQUIRE(runs[0].board == "demo");
        REQUIRE(runs[1].bestDb == Catch::Approx(-20.0).margin(0.01)); // from s11.s1p: |0.1| = -20 dB
        REQUIRE(runs[1].bestHz == Catch::Approx(2.5e9));
        REQUIRE(runs[1].fields);
        REQUIRE(fs::exists(root / "index.json"));
      }
      AND_THEN("a saved quantity and the far field read back, and a missing one is null") {
        const auto acc = app::loadField(root / "run-20260101-000001", "slice_e");
        REQUIRE(acc);
        REQUIRE(acc->phasor(1, 3).real() == Catch::Approx(1e-7f).epsilon(1e-3));
        REQUIRE(app::loadField(root / "run-20260101-000001", "volume_e") == nullptr);
        const auto far = app::loadFar(root / "run-20260101-000001");
        REQUIRE(far.size() == 1);
        REQUIRE(far[0].field.u[1] == Catch::Approx(2.5));
        REQUIRE(far[0].figures.gain == Catch::Approx(1.25));
      }
    }
    WHEN("all but the newest run are pruned") {
      const app::PruneResult pruned = app::pruneFields(root, 1);
      THEN("their field data is gone, the S11 stays, and the newest keeps its fields") {
        REQUIRE(pruned.freedBytes > 0);
        REQUIRE(pruned.failed.empty());
        REQUIRE(!fs::exists(root / "run-20260101-000001" / "fields"));
        REQUIRE(fs::exists(root / "run-20260101-000001" / "s11.s1p"));
        REQUIRE(fs::exists(root / "run-20260103-000001" / "fields"));
        const auto runs = app::scanRuns(root);
        REQUIRE(runs[0].fields);
        REQUIRE(!runs[1].fields);
      }
    }
  }
}

SCENARIO("The antenna part the user picked is kept in the project's selection file") {
  GIVEN("a selection with an antenna part") {
    const fs::path file = scratch("selection_antenna.json");
    fs::remove(file);
    app::StoredSelection st;
    st.antennaRef = "ANT7";
    app::saveSelection(file, st);
    THEN("it is read back, and a file without one gives an empty pick") {
      REQUIRE(app::loadSelection(file).antennaRef == "ANT7");
      REQUIRE(app::loadSelection(scratch("does_not_exist.json")).antennaRef.empty());
    }
  }
}
