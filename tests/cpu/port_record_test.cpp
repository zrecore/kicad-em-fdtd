// The port voltage record (setting port_record, src/app/port_record.hpp): the file holds the run's own port
// histories bit for bit, S11 recomputed from it is the run's S11 exactly, a resumed run writes the same bytes
// as one left alone, and the setting is off by default and writes nothing then. The end-to-end check that
// S11, mesh.json and the field files do not change when it is on is scripts/port_record_check.sh.
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <nlohmann/json.hpp>

#include "../checkpoint_model.hpp"
#include "app/host_memory.hpp"
#include "app/port_record.hpp"
#include "app/prepare.hpp"
#include "app/settings.hpp"

namespace fs = std::filesystem;
using Catch::Matchers::ContainsSubstring;
using checkpoint_test::same;

namespace {

// The radio profiles the settings registry needs (loaded once).
const app::Catalog& catalog() {
  static const app::Catalog c = app::Catalog::load(std::string(FDTD_DATA_DIR) + "/radio_profiles.json");
  return c;
}

// A fresh, empty scratch folder in the build tree for one scenario.
fs::path scratch(const std::string& name) {
  const fs::path dir = fs::path(FDTD_TEST_TMP) / "port_record" / name;
  fs::remove_all(dir);
  fs::create_directories(dir);
  return dir;
}

// The whole bytes of a file.
std::string bytesOf(const fs::path& file) {
  std::ifstream in(file, std::ios::binary);
  return {std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>()};
}

// The checkpoint board's model and options as a prepared run (no plan: the record reads only the model's
// driven port and the options' band).
const app::Prepared& prepared() {
  static const app::Prepared p{app::RunPlan{}, checkpoint_test::loadModel(), checkpoint_test::options(), {}};
  return p;
}

// The 640-step CPU run of the checkpoint scenarios, left alone, with the checkpoint it took at step 320; made
// once and shared by every THEN (docs/lessons.md 39).
struct Runs {
  sim::RunResult whole;
  sim::Checkpoint saved;
};
// The shared Runs, made on first use.
const Runs& runs() {
  static const Runs r = [] {
    Runs out;
    sim::RunOptions opt = checkpoint_test::options();
    opt.checkpointDue = [](std::size_t steps) { return steps == 320; };
    opt.onCheckpoint = [&](const sim::Checkpoint& cp) { out.saved = cp.inMemory(); };
    out.whole = sim::runOnePort(prepared().model, opt, sim::makeCpuEngine);
    return out;
  }();
  return r;
}

} // namespace

SCENARIO("The port voltage record holds the run's own port histories, bit for bit", "[port_record]") {
  GIVEN("a 640-step CPU run of the two-pad board") {
    const sim::RunResult& r = runs().whole;
    REQUIRE(r.steps == 640);
    WHEN("its record is written and read back") {
      const fs::path file = scratch("roundtrip") / app::kPortRecordFile;
      const std::uint64_t bytes = app::writePortRecord(file, r, app::portRecordFacts(prepared()));
      const app::PortRecord rec = app::readPortRecord(file);
      THEN("the steps, the strips, the time step and every column are the result's, exactly (tolerance 0)") {
        REQUIRE(rec.steps == 640);
        REQUIRE(rec.strips == r.stripVoltage.size());
        REQUIRE(rec.strips >= 1);
        REQUIRE(rec.dt == r.dt);
        REQUIRE(same(rec.voltage, r.portVoltage));
        REQUIRE(same(rec.source, r.portSource));
        for (std::size_t k = 0; k < rec.strips; ++k)
          REQUIRE(same(rec.strip[k], r.stripVoltage[k]));
      }
      THEN("S11 recomputed from the record with its time stamps is the run's S11 at every frequency, "
           "exactly") {
        const auto s = fdtd::s11FromPort(rec.voltage, rec.source, rec.dt, r.s.frequenciesHz,
                                         prepared().model.ports.front().impedance);
        REQUIRE(s.s11.size() == r.s.s11.size());
        for (std::size_t i = 0; i < s.s11.size(); ++i)
          REQUIRE(s.s11[i] == r.s.s11[i]);
      }
      THEN("the file is 16 bytes, the header (a multiple of 8) and 8 (2 + strips) bytes a step, and says "
           "what each column is and when it was sampled") {
        REQUIRE(bytes == fs::file_size(file));
        REQUIRE(rec.headerJson.size() % 8 == 0);
        REQUIRE(bytes == 16 + rec.headerJson.size() + app::portRecordDataBytes(640, rec.strips));
        const auto h = nlohmann::json::parse(rec.headerJson);
        REQUIRE(h.at("format") == "kicad-em-fdtd.port_record");
        REQUIRE(h.at("columns").at(0) == "voltage");
        REQUIRE(h.at("columns").at(1) == "source");
        REQUIRE(h.at("columns").size() == 2 + rec.strips);
        REQUIRE(h.at("time_offset_steps").at("voltage") == 1.0);
        REQUIRE(h.at("time_offset_steps").at("source") == 0.5);
        REQUIRE(h.at("port") == "P1");
        REQUIRE(h.at("reference_ohm") == 50.0);
        REQUIRE(h.at("excitation_hz").at(0) == prepared().options.fMinHz);
        REQUIRE(h.at("stop_window_s").get<double>() > 0);
        // decay is off, so no stop rule could cut it short: complete, as its summary's ended line says
        REQUIRE(h.at("ended") == "complete");
      }
    }
  }
}

SCENARIO("A run paused at a checkpoint and resumed writes the same record, byte for byte, as one left alone",
         "[port_record][checkpoint]") {
  GIVEN("the run left alone and the checkpoint it took at step 320") {
    const Runs& base = runs();
    REQUIRE(base.saved.steps == 320);
    WHEN("a new run resumes from the checkpoint and both records are written") {
      sim::RunOptions again = checkpoint_test::options();
      again.resume = &base.saved;
      const auto resumed = sim::runOnePort(prepared().model, again, sim::makeCpuEngine);
      const fs::path dir = scratch("resume");
      const auto facts = app::portRecordFacts(prepared());
      app::writePortRecord(dir / "whole.f64", base.whole, facts);
      app::writePortRecord(dir / "resumed.f64", resumed, facts);
      THEN("the resumed run's record holds all 640 steps, the part before the checkpoint too, and the two "
           "files are identical") {
        REQUIRE(resumed.resumedFromStep == 320);
        REQUIRE(app::readPortRecord(dir / "resumed.f64").steps == 640);
        const std::string a = bytesOf(dir / "whole.f64"), b = bytesOf(dir / "resumed.f64");
        REQUIRE(!a.empty());
        REQUIRE(a == b);
      }
    }
  }
}

SCENARIO("The setting port_record is off by default and writes nothing then; a failed write is a note",
         "[port_record][settings]") {
  GIVEN("the settings registry") {
    app::Settings s(catalog());
    THEN("port_record is an off/on choice of the Run group at the Advanced tier, off by default") {
      REQUIRE(s.text("port_record") == "off");
      REQUIRE(s.choices("port_record") == std::vector<std::string>{"off", "on"});
      REQUIRE(s.def("port_record").group == "Run");
      REQUIRE(s.def("port_record").tier == app::Tier::Advanced);
      REQUIRE_THAT(s.def("port_record").help, ContainsSubstring("8 bytes"));
    }
    WHEN("a run is saved with the setting off") {
      const fs::path dir = scratch("off");
      const auto o = app::savePortRecordIfAsked(dir, s, prepared(), runs().whole);
      THEN("no file is written and the summary gets no line") {
        REQUIRE_FALSE(o.asked);
        REQUIRE_FALSE(fs::exists(dir / app::kPortRecordFile));
        REQUIRE(o.summaryLine().empty());
      }
    }
    WHEN("it is on and the run folder cannot be written") {
      s.set("port_record", std::string("on"));
      const fs::path missing = scratch("missing") / "no" / "such" / "folder";
      const auto o = app::savePortRecordIfAsked(missing, s, prepared(), runs().whole);
      THEN("nothing is thrown and the summary line says why there is no record") {
        REQUIRE(o.asked);
        REQUIRE_FALSE(o.written);
        REQUIRE_THAT(o.summaryLine(), ContainsSubstring("note: port record not written: could not write"));
      }
    }
    WHEN("it is on and the folder exists") {
      s.set("port_record", std::string("on"));
      const fs::path dir = scratch("on");
      const auto o = app::savePortRecordIfAsked(dir, s, prepared(), runs().whole);
      THEN("the record is written and the summary line names it with its size") {
        REQUIRE(o.written);
        REQUIRE(o.bytes == fs::file_size(dir / app::kPortRecordFile));
        REQUIRE_THAT(o.summaryLine(), ContainsSubstring("port record: port_record.f64, " +
                                                        std::to_string(o.bytes) + " bytes (640 steps"));
      }
    }
  }
}

namespace {
// Writes a port record of only a header (magic, version 1, the JSON `header`) and no data, in a fresh scratch
// folder `name`; returns its path. For the size checks: the header claims what it likes.
fs::path headerOnlyRecord(const std::string& name, const std::string& header) {
  const fs::path file = scratch(name) / "port_record.f64";
  std::ofstream out(file, std::ios::binary);
  out.write("EMFDTDPR", 8);
  const std::uint32_t version = 1, hlen = static_cast<std::uint32_t>(header.size());
  out.write(reinterpret_cast<const char*>(&version), 4);
  out.write(reinterpret_cast<const char*>(&hlen), 4);
  out << header;
  return file;
}
} // namespace

SCENARIO("A port record whose header counts multiply past 2^64 is refused before its columns are sized",
         "[port_record][resource]") {
  GIVEN("a record whose header claims 2^61 steps and no strips: 8 x 2^61 x 2 bytes wraps to 0, the size of "
        "its (empty) data") {
    const fs::path file =
        headerOnlyRecord("wrapped", R"({"steps": 2305843009213693952, "strips": 0, "dt_s": 1e-12})");
    THEN("reading it is refused for its size, not by an allocation of 2^61 doubles") {
      REQUIRE_THROWS_WITH(app::readPortRecord(file), ContainsSubstring("2^64"));
    }
  }
}

SCENARIO("A port record of no steps that claims strips is refused before the strip list is grown",
         "[port_record][resource]") {
  // 0 steps make the data 0 bytes whatever the strip count, so the size check passes; develop at 2ea79ae then
  // pushed one empty column per claimed strip (the review of PR #20)
  GIVEN("a record whose header claims 0 steps and 2^24 strips (400 MB of empty columns before the fix)") {
    const fs::path file = headerOnlyRecord("nosteps", R"({"steps": 0, "strips": 16777216, "dt_s": 1e-12})");
    WHEN("it is read") {
      const std::uint64_t before = app::hostMemoryPeak().peakBytes;
      std::string error;
      try {
        (void)app::readPortRecord(file);
      } catch (const std::exception& e) {
        error = e.what();
      }
      THEN("it is refused, and the memory peak grows by less than 64 MiB") {
        REQUIRE_THAT(error, ContainsSubstring("strips"));
        REQUIRE(app::hostMemoryPeak().peakBytes - before < (64ull << 20));
      }
    }
  }
}

SCENARIO("A port record whose header counts are not whole numbers of 0 or more is refused, never cast",
         "[port_record][fuzz]") {
  // the fuzz target found it (docs/fuzzing.md): "steps": 3.3e98 was converted to an integer, undefined
  // behaviour that UBSan reports as a value outside the range of unsigned long
  GIVEN("headers whose steps or strips are a huge float, a fraction, a negative number or text") {
    const std::vector<std::string> headers = {
        R"({"steps": 3.3e98, "strips": 0, "dt_s": 1e-12})", R"({"steps": 1.5, "strips": 0, "dt_s": 1e-12})",
        R"({"steps": -1, "strips": 0, "dt_s": 1e-12})",     R"({"steps": 1, "strips": 1e300, "dt_s": 1e-12})",
        R"({"steps": "1", "strips": 0, "dt_s": 1e-12})",
    };
    THEN("each is refused with a std::runtime_error naming the count") {
      for (std::size_t i = 0; i < headers.size(); ++i) {
        const fs::path file = headerOnlyRecord("counts" + std::to_string(i), headers[i]);
        REQUIRE_THROWS_AS(app::readPortRecord(file), std::runtime_error);
        REQUIRE_THROWS_WITH(app::readPortRecord(file), ContainsSubstring("whole number"));
      }
    }
  }
}

SCENARIO("A port record parsed from its bytes is the record read from its file, refusals included",
         "[port_record][fuzz]") {
  // parsePortRecord is the reader the fuzz target drives (fuzz/, docs/fuzzing.md); readPortRecord reads the
  // file and hands its bytes to it, so both must agree on every record and every refusal.
  GIVEN("the record of the 640-step run, written to a file") {
    const fs::path file = scratch("bytes") / app::kPortRecordFile;
    (void)app::writePortRecord(file, runs().whole, app::portRecordFacts(prepared()));
    const std::string bytes = bytesOf(file);
    WHEN("its bytes are parsed") {
      const app::PortRecord fromBytes = app::parsePortRecord(bytes, file.string());
      const app::PortRecord fromFile = app::readPortRecord(file);
      THEN("the header and every column are the file's, exactly (tolerance 0)") {
        REQUIRE(fromBytes.headerJson == fromFile.headerJson);
        REQUIRE(fromBytes.steps == fromFile.steps);
        REQUIRE(fromBytes.strips == fromFile.strips);
        REQUIRE(fromBytes.dt == fromFile.dt);
        REQUIRE(same(fromBytes.voltage, fromFile.voltage));
        REQUIRE(same(fromBytes.source, fromFile.source));
        for (std::size_t k = 0; k < fromBytes.strips; ++k)
          REQUIRE(same(fromBytes.strip[k], fromFile.strip[k]));
      }
    }
    WHEN("the bytes are cut by one value") {
      const std::string cut = bytes.substr(0, bytes.size() - 8);
      std::ofstream(file, std::ios::binary | std::ios::trunc) << cut;
      std::string fromBytes, fromFile;
      try {
        (void)app::parsePortRecord(cut, file.string());
      } catch (const std::runtime_error& e) {
        fromBytes = e.what();
      }
      try {
        (void)app::readPortRecord(file);
      } catch (const std::runtime_error& e) {
        fromFile = e.what();
      }
      THEN("parsing them is refused with the same message as reading the cut file, naming it") {
        REQUIRE_THAT(fromBytes, ContainsSubstring("another number of values"));
        REQUIRE_THAT(fromBytes, ContainsSubstring(file.string()));
        REQUIRE(fromBytes == fromFile);
      }
    }
  }
}
