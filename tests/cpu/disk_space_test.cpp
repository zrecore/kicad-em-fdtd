// BDD scenarios for free disk space and the checkpoint folder's lock (the 2026-12-28 resource-safety audit,
// findings 3.2 and 6.2): a run that would not fit is refused with both figures and the folder, a periodic
// checkpoint that would not fit is skipped, the checkpoint size estimate holds against a real file, and one
// run holds a checkpoint folder at a time; a refusal carries the farm's marker lines (exit 73) and a plan the
// checkpoint file size of each backend. Files written whole or not at all (3.5) are in
// result_files_test.cpp.
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>
#include <cctype>
#include <filesystem>
#include <fstream>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

#include "../checkpoint_model.hpp"
#include "app/checkpoint.hpp"
#include "app/dir_lock.hpp"
#include "app/disk_space.hpp"
#include "app/prepare.hpp"
#include "app/settings.hpp"

namespace fs = std::filesystem;
using Catch::Matchers::ContainsSubstring;

namespace {

// The shipped radio profiles (data/radio_profiles.json), loaded once.
const app::Catalog& catalog() {
  static const app::Catalog c = app::Catalog::load(std::string(FDTD_DATA_DIR) + "/radio_profiles.json");
  return c;
}

// A fresh, empty scratch folder under the build tree's test-tmp (FDTD_TEST_TMP) named `name`.
fs::path scratch(const std::string& name) {
  const fs::path dir = fs::path(FDTD_TEST_TMP) / name;
  fs::remove_all(dir);
  fs::create_directories(dir);
  return dir;
}

// A stand-in for app::freeBytes that reports `bytes` free everywhere.
app::FreeBytesFn freeIs(std::uint64_t bytes) {
  return [bytes](const fs::path&) { return std::optional<std::uint64_t>(bytes); };
}

constexpr std::uint64_t kMB = 1000000;

} // namespace

SCENARIO("A run that would not fit on its disk is refused, naming both figures and the folder") {
  GIVEN("a plan writing 300 MB of fields and 24 MB of port record, with a 1000 MB margin") {
    const fs::path dir = scratch("disk_plan");
    app::DiskPlan plan;
    plan.resultsFolder = dir / "em-fdtd" / "results"; // not made yet: asked at the nearest existing folder
    plan.fieldBytes = 300 * kMB;
    plan.portRecordBytes = 24 * kMB;
    plan.marginBytes = 1000 * kMB;
    WHEN("the disk has 999 MB free (less than the 1324 MB needed)") {
      const auto needs = app::diskNeeds(plan, freeIs(999 * kMB));
      THEN("the need is exactly 1324 MB on one volume, and the refusal names the folder, 999 MB, 1.3 GB and "
           "the override") {
        REQUIRE(needs.size() == 1);
        REQUIRE(needs[0].needBytes == 1324 * kMB);
        REQUIRE(!needs[0].fits());
        const std::string why = app::diskRefusal(needs);
        REQUIRE_THAT(why, ContainsSubstring(plan.resultsFolder.string()));
        REQUIRE_THAT(why, ContainsSubstring("999 MB free"));
        REQUIRE_THAT(why, ContainsSubstring("1.3 GB"));
        REQUIRE_THAT(why, ContainsSubstring("disk_space_check=off"));
      }
    }
    WHEN("the disk has exactly 1324 MB free, or the system does not say") {
      THEN("nothing is refused") {
        REQUIRE(app::diskRefusal(app::diskNeeds(plan, freeIs(1324 * kMB))).empty());
        REQUIRE(app::diskRefusal(app::diskNeeds(plan, [](const fs::path&) {
                  return std::optional<std::uint64_t>();
                })).empty());
      }
    }
    WHEN("the run also writes checkpoints of 100 MB into a folder on the same volume holding 150 MB of "
         "earlier checkpoint files") {
      plan.checkpointFolder = dir / "ck";
      plan.checkpointStateBytes = 100 * kMB;
      plan.existingCheckpointBytes = 150 * kMB;
      const auto needs = app::diskNeeds(plan, freeIs(10000 * kMB));
      THEN("one volume needs the fields, the record, three checkpoint files less the 150 MB there, and one "
           "margin: 1474 MB") {
        REQUIRE(needs.size() == 1);
        REQUIRE(needs[0].needBytes == (300 + 24 + 300 - 150 + 1000) * kMB);
      }
    }
    fs::remove_all(dir);
  }
  GIVEN("the real free space of the build tree's volume") {
    THEN("it is known and above 0, for a folder that does not exist yet too") {
      const auto have = app::freeBytes(fs::path(FDTD_TEST_TMP) / "no" / "such" / "folder");
      REQUIRE(have.has_value());
      REQUIRE(*have > 0);
      REQUIRE(app::sameVolume(FDTD_TEST_TMP, fs::path(FDTD_TEST_TMP) / "no" / "such"));
    }
  }
}

SCENARIO("A periodic checkpoint that would not fit is skipped with a line; one that fits is written") {
  GIVEN("a checkpoint of 500 MB and a margin of 1000 MB") {
    const fs::path dir = scratch("disk_ckpt");
    WHEN("the disk has 1499 MB free") {
      const std::string line = app::checkpointSkipLine(dir, 500 * kMB, 1000 * kMB, 4096, freeIs(1499 * kMB));
      THEN("the line says it was skipped at that step, with both sizes and the folder") {
        REQUIRE_THAT(line, ContainsSubstring("saved run state: skipped at step 4096"));
        REQUIRE_THAT(line, ContainsSubstring("500 MB"));
        REQUIRE_THAT(line, ContainsSubstring("1.5 GB free"));
        REQUIRE_THAT(line, ContainsSubstring(dir.string()));
      }
    }
    WHEN("the disk has 1500 MB free") {
      THEN("it is written (no line)") {
        REQUIRE(app::checkpointSkipLine(dir, 500 * kMB, 1000 * kMB, 4096, freeIs(1500 * kMB)).empty());
      }
    }
    fs::remove_all(dir);
  }
}

SCENARIO("The disk lines and refusals never say \"checkpoint\", which the farm reads as a refused resume") {
  // The farm worker turns a resumed job that fails with "checkpoint" in its last three lines into "checkpoint
  // refused" and the scheduler then discards the checkpoint and starts at step 0 (plugin/.../worker.py,
  // CHECKPOINT_REFUSED; the 2026-12-29 review of this branch). A disk refusal is not that.
  GIVEN("a run writing 100 MB checkpoints into a folder holding 150 MB of them, on a full disk") {
    const fs::path dir = scratch("disk_words");
    app::DiskPlan plan;
    plan.resultsFolder = dir / "results";
    plan.checkpointFolder = dir / "ck";
    plan.checkpointStateBytes = 100 * kMB;
    plan.existingCheckpointBytes = 150 * kMB;
    plan.marginBytes = 1000 * kMB;
    const auto needs = app::diskNeeds(plan, freeIs(1 * kMB));
    const auto lower = [](std::string s) {
      for (char& c : s)
        c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
      return s;
    };
    THEN("the refusal, the disk: line and the skip line name the saved state without the word") {
      const std::string why = app::diskRefusal(needs), line = app::diskLine(needs.at(0)),
                        skip =
                            app::checkpointSkipLine(dir / "ck", 100 * kMB, 1000 * kMB, 64, freeIs(1 * kMB));
      REQUIRE(!why.empty());
      REQUIRE(!skip.empty());
      for (const std::string& text : {why, line, skip}) {
        INFO(text);
        REQUIRE(lower(text).find("checkpoint") == std::string::npos);
        REQUIRE_THAT(text, ContainsSubstring("saved run state"));
      }
    }
    fs::remove_all(dir);
  }
}

SCENARIO("The checkpoint size a run plans for holds against a real checkpoint file", "[checkpoint]") {
  GIVEN("the checkpoint scenarios' board, coarse, 160 steps (the setting's lowest is 100), on the CPU") {
    app::Settings s(catalog());
    s.set("mesh_preset", std::string("coarse"));
    s.set("max_steps", 160.0);
    app::Prepared p = app::prepare(checkpoint_test::snapshot(), s, board::Selection{});
    const app::Estimate est = app::estimate(p, false, 0);
    const std::size_t strips = p.model.ports.front().parallel;
    const std::uint64_t planned = app::checkpointFileBytes(est, false, est.steps, strips);
    WHEN("the run writes one checkpoint at step 128") {
      const fs::path dir = scratch("disk_ckpt_size");
      app::checkpoint::Store store(dir);
      std::uint64_t written = 0;
      p.options.checkpointDue = [&](std::size_t steps) { return written == 0 && steps >= 128; };
      p.options.onCheckpoint = [&](const sim::Checkpoint& cp) {
        written = store.save(app::checkpoint::Identity{}, cp);
      };
      sim::runOnePort(p.model, p.options, sim::makeCpuEngine);
      THEN(
          "the plan is within 2 % of the state written (the CPU estimate's own tolerance: settings_test.cpp; "
          "measured 0.7 % below on this board, which the margin covers), plus the 32 steps of history still "
          "to come") {
        REQUIRE(written > 0);
        REQUIRE(est.steps == 160);
        const double history = 8.0 * (2.0 + static_cast<double>(strips)) * 32.0;
        REQUIRE(static_cast<double>(planned) >= 0.98 * static_cast<double>(written));
        REQUIRE(static_cast<double>(planned) <= 1.02 * static_cast<double>(written) + history);
        REQUIRE(fs::file_size(store.path('a')) >= written); // the file is the state plus small headers
      }
      fs::remove_all(dir);
    }
  }
}

SCENARIO("One run holds a checkpoint folder at a time", "[checkpoint]") {
  GIVEN("a checkpoint folder locked by a first run") {
    const fs::path dir = scratch("disk_lock");
    std::optional<app::DirLock> first;
    first.emplace(dir / "ck");
    WHEN("a second run asks for the same folder") {
      THEN("it is refused at once, saying the folder is in use by another run") {
        REQUIRE_THROWS_AS(app::DirLock(dir / "ck"), app::LockBusy);
        REQUIRE_THROWS_WITH(app::DirLock(dir / "ck"), ContainsSubstring("in use by another run"));
      }
    }
    WHEN("the first run clears its checkpoints and then ends") {
      app::checkpoint::Store(dir / "ck").clear();
      THEN("the lock file stays, and the folder can be locked again") {
        REQUIRE(fs::exists(dir / "ck" / "lock"));
        first.reset();
        REQUIRE_NOTHROW(app::DirLock(dir / "ck"));
      }
    }
    first.reset();
    fs::remove_all(dir);
  }
}

SCENARIO("A disk refusal carries one marker line per volume short of room, with the exact byte counts") {
  // The marker is the solver's own line for the farm (out/resource-audit-20261228/pr-c/DISK-GATING-DESIGN.md,
  // section 1, "73"): it reads the integers, never the rounded GB of the human text (docs/lessons.md 63).
  GIVEN("three volumes: one short of room by figures above 2^53, one that fits, one of unknown free space") {
    std::vector<app::DiskNeed> needs(3);
    needs[0].folder = "/results";
    needs[0].needBytes = 9007199254740993ull; // 2^53 + 1: a double would round it to 2^53
    needs[0].freeBytes = 9007199254740991ull; // 2^53 - 1
    needs[1].folder = "/ck";
    needs[1].needBytes = 1324 * kMB;
    needs[1].freeBytes = 5000 * kMB;
    needs[2].folder = "/unknown";
    needs[2].needBytes = 1324 * kMB;
    WHEN("their markers are made") {
      const std::vector<std::string> markers = app::diskRefusedMarkers(needs);
      THEN("there is exactly one, for the short volume, with both integers written out in full") {
        REQUIRE(markers.size() == 1);
        REQUIRE(markers[0] == "emfdtd disk-refused: need_bytes=9007199254740993 free_bytes=9007199254740991");
      }
    }
    WHEN("the fitting volume is short too") {
      needs[1].freeBytes = 999 * kMB;
      THEN("there is one marker per short volume, in the order of the needs") {
        const std::vector<std::string> markers = app::diskRefusedMarkers(needs);
        REQUIRE(markers.size() == 2);
        REQUIRE(markers[1] == "emfdtd disk-refused: need_bytes=1324000000 free_bytes=999000000");
      }
    }
    WHEN("the refusal is raised as the typed exception the command line turns into exit 73") {
      const app::DiskRefusal refusal(needs);
      THEN("its text is the refusal unchanged and its markers are the same lines") {
        REQUIRE(std::string(refusal.what()) == app::diskRefusal(needs));
        REQUIRE(refusal.markers() == app::diskRefusedMarkers(needs));
        const std::runtime_error& base = refusal; // a caller that knows nothing of it still sees an error
        REQUIRE_THAT(base.what(), ContainsSubstring("not enough free disk space"));
      }
    }
  }
}

SCENARIO("A plan names one checkpoint file's size for each backend, as the checkpoint code plans it",
         "[checkpoint]") {
  // disk.checkpoint_state_bytes_by_backend (docs/cli-json.md): a farm places a job on a CPU or a GPU worker
  // from one dry run, so it needs both figures; they are FILE sizes (checkpointFileBytes: the state plus the
  // port histories), not the host memory of estimate.host_bytes.checkpoint_* (the state alone).
  GIVEN("the checkpoint scenarios' board, coarse, 160 steps") {
    const fs::path dir = scratch("disk_by_backend");
    app::Settings s(catalog());
    s.set("mesh_preset", std::string("coarse"));
    s.set("max_steps", 160.0);
    app::Prepared p = app::prepare(checkpoint_test::snapshot(), s, board::Selection{});
    const app::Estimate cpuEst = app::estimate(p, false, 0), gpuEst = app::estimate(p, true, 0);
    const std::size_t strips = p.model.ports.front().parallel;
    THEN("the estimate's checkpoint figures and steps do not depend on the backend it was made for") {
      REQUIRE(cpuEst.steps == gpuEst.steps);
      REQUIRE(cpuEst.hostCheckpointCpuBytes == gpuEst.hostCheckpointCpuBytes);
      REQUIRE(cpuEst.hostCheckpointGpuBytes == gpuEst.hostCheckpointGpuBytes);
    }
    WHEN("a CPU plan and a GPU plan are made") {
      const app::DiskPlan cpu = app::diskPlanFor(s, p, cpuEst, false, dir / "results", dir / "ck", 0);
      const app::DiskPlan gpu = app::diskPlanFor(s, p, gpuEst, true, dir / "results", dir / "ck", 0);
      const std::uint64_t cpuFile = app::checkpointFileBytes(cpuEst, false, cpuEst.steps, strips);
      const std::uint64_t gpuFile = app::checkpointFileBytes(cpuEst, true, cpuEst.steps, strips);
      THEN("both carry each backend's checkpointFileBytes, and the run's own figure is its backend's") {
        REQUIRE(cpuFile != gpuFile); // the two layouts differ on this board, so a mix-up would show
        for (const app::DiskPlan* plan : {&cpu, &gpu}) {
          REQUIRE(plan->checkpointStateBytesCpu == cpuFile);
          REQUIRE(plan->checkpointStateBytesGpu == gpuFile);
        }
        REQUIRE(cpu.checkpointStateBytes == cpuFile);
        REQUIRE(gpu.checkpointStateBytes == gpuFile);
        // the file holds the port histories as well, so it is more than the host figure of the same name
        REQUIRE(static_cast<double>(cpuFile) > cpuEst.hostCheckpointCpuBytes);
      }
      AND_THEN("the facts a dry run prints carry both") {
        app::clijson::RunFacts facts;
        app::fillDiskFacts(facts, cpu, app::diskNeeds(cpu, freeIs(10000 * kMB)), "on");
        REQUIRE(facts.checkpointStateBytesCpu == cpuFile);
        REQUIRE(facts.checkpointStateBytesGpu == gpuFile);
      }
    }
    fs::remove_all(dir);
  }
}
