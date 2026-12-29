// BDD scenarios for the files a run leaves behind (docs/PLAN.md, the resource-safety audit of 2026-12-28,
// findings 3.5 and 6.1): a run folder of its own for every run, and results that are whole or absent, never a
// partial set that looks complete (the farm worker counts a present s11.s1p as success).
#include <atomic>
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>
#include <csignal>
#include <filesystem>
#include <fstream>
#include <mutex>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "app/durable_file.hpp"
#include "app/paths.hpp"
#include "app/prepare.hpp"
#include "app/results.hpp"
#include "app/settings.hpp"
#include "board/snapshot.hpp"
#include "core/parallel.hpp"

#ifndef _WIN32
#include <sys/resource.h>
#endif

namespace fs = std::filesystem;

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

// The small two-layer board of settings_test.cpp (a 30 mm square with a vertical port), as a snapshot.
board::Snapshot smallBoard() {
  return board::parseSnapshot(R"({"format":"kicad-em-fdtd.snapshot","version":1,"board":{"name":"t"},
      "outline":[[0,0],[0.03,0],[0.03,0.03],[0,0.03]],
      "stackup":[{"name":"F.Cu","kind":"copper"},
                 {"name":"core","kind":"dielectric","thickness":0.0016,"epsilon_r":4.5,"loss_tangent":0.02},
                 {"name":"B.Cu","kind":"copper"}],
      "copper":[{"layer":"B.Cu","owner":"","net":"G","polygon":[[-0.001,-0.001],[0.031,-0.001],[0.031,0.031],[-0.001,0.031]]},
                {"layer":"F.Cu","owner":"","net":"S","polygon":[[0.010,0.010],[0.020,0.010],[0.020,0.020],[0.010,0.020]]}],
      "vias":[],"components":[],
      "ports":[{"name":"P1","layer":"F.Cu","layer_b":"B.Cu","a":[0.015,0.012],"width":0,"impedance":50}]})");
}

// A finished run's result with a three-point S11 (no solve: the files are what is tested).
sim::RunResult fakeResult() {
  sim::RunResult r;
  r.s.frequenciesHz = {2.4e9, 2.45e9, 2.5e9};
  r.s.s11 = {{0.5, 0.1}, {0.1, 0.0}, {0.5, -0.1}};
  r.steps = 100;
  r.dt = 1e-12;
  r.level = 1e-6;
  return r;
}

// The names in `dir` that look like a temporary file of an unfinished write.
std::vector<std::string> leftovers(const fs::path& dir) {
  std::vector<std::string> out;
  for (const auto& e : fs::recursive_directory_iterator(dir))
    if (e.path().filename().string().find(".tmp") != std::string::npos)
      out.push_back(e.path().string());
  return out;
}

// The whole content of a file, as bytes.
std::string slurpText(const fs::path& file) {
  std::ifstream in(file, std::ios::binary);
  std::ostringstream ss;
  ss << in.rdbuf();
  return ss.str();
}

} // namespace

SCENARIO("Runs that start in the same second, at the same time, each get a run folder of their own") {
  GIVEN("a project folder and 8 threads that each create 25 run folders with one timestamp") {
    const fs::path dir = scratch("run_folder_race");
    const app::ProjectPaths paths(dir);
    constexpr std::size_t kThreads = 8, kEach = 25;
    std::mutex mu;
    std::vector<fs::path> made;
    WHEN("they all create their folders at once") {
      core::parallelFor(
          kThreads, 1,
          [&](std::size_t, std::size_t) {
            for (std::size_t i = 0; i < kEach; ++i) {
              const fs::path d = paths.newRunDir("20261228-120000");
              const std::lock_guard<std::mutex> hold(mu);
              made.push_back(d);
            }
          },
          static_cast<int>(kThreads));
      THEN("all 200 folders differ (none is handed to two runs) and each exists") {
        const std::set<fs::path> distinct(made.begin(), made.end());
        REQUIRE(made.size() == kThreads * kEach);
        REQUIRE(distinct.size() == made.size());
        for (const fs::path& d : distinct)
          REQUIRE(fs::is_directory(d));
      }
    }
    fs::remove_all(dir);
  }
}

SCENARIO("A run's result files are whole or absent: s11.s1p is written last, only when the rest is") {
  const board::Snapshot snap = smallBoard();
  const app::Settings settings(catalog());
  const app::Prepared prepared = app::prepare(snap, settings, board::Selection{});
  const app::Estimate est = app::estimate(prepared, false, 0);
  const sim::RunResult r = fakeResult();
  GIVEN("a run folder in which settings.json cannot be written (a folder of that name is in the way)") {
    const fs::path dir = scratch("results_blocked");
    fs::create_directories(dir / "settings.json");
    WHEN("the results are written") {
      THEN("writing fails with the file's name, and no s11.s1p and no temporary file are left") {
        REQUIRE_THROWS_WITH(app::writeResults(dir, "{}", snap, settings, prepared, est, r, "CPU reference"),
                            Catch::Matchers::ContainsSubstring("settings.json"));
        REQUIRE(!fs::exists(dir / "s11.s1p"));
        REQUIRE(leftovers(dir).empty());
      }
    }
    fs::remove_all(dir);
  }
  GIVEN("an empty run folder") {
    const fs::path dir = scratch("results_whole");
    WHEN("the results are written") {
      app::writeResults(dir, "{}", snap, settings, prepared, est, r, "CPU reference");
      THEN("s11.s1p, settings.json, board.json, mesh.json and summary.txt are there, and no temporary file") {
        for (const char* name : {"s11.s1p", "settings.json", "board.json", "mesh.json", "summary.txt"})
          REQUIRE(fs::file_size(dir / name) > 0);
        REQUIRE(leftovers(dir).empty());
      }
    }
    fs::remove_all(dir);
  }
}

SCENARIO("A file written whole or not at all keeps its old content when the write fails") {
  GIVEN("a target file holding \"old\"") {
    const fs::path dir = scratch("durable_file");
    const fs::path target = dir / "summary.txt";
    app::writeFileAtomic(target, "old");
    WHEN("a new version is abandoned before it is published (an exception between the writes)") {
      {
        app::DurableFile f(target, app::FileMode::Text);
        f.write(std::string_view("new, but never finished"));
      }
      THEN("the target still says \"old\" and no temporary file is left") {
        REQUIRE(slurpText(target) == "old");
        REQUIRE(leftovers(dir).empty());
      }
    }
    WHEN("a new version is finished but not yet published (s11.s1p waiting for the other files)") {
      app::DurableFile f(target);
      f.write(std::string_view("new"));
      f.finish();
      THEN("the target is unchanged until publish(), then it says \"new\", with no temporary file left") {
        REQUIRE(slurpText(target) == "old");
        f.publish();
        REQUIRE(slurpText(target) == "new");
        REQUIRE(leftovers(dir).empty());
      }
    }
#ifndef _WIN32
    WHEN("the disk refuses the bytes (a file size limit of 4 KiB, as a full disk would, with SIGXFSZ "
         "ignored)") {
      struct rlimit old{};
      getrlimit(RLIMIT_FSIZE, &old);
      const auto oldSignal = std::signal(SIGXFSZ, SIG_IGN);
      struct rlimit small = old;
      small.rlim_cur = 4096;
      setrlimit(RLIMIT_FSIZE, &small);
      bool threw = false;
      try {
        app::writeFileAtomic(target, std::string(std::size_t{1} << 20, 'x'));
      } catch (const app::WriteError& e) {
        threw = std::string(e.what()).find("summary.txt") != std::string::npos;
      }
      setrlimit(RLIMIT_FSIZE, &old);
      std::signal(SIGXFSZ, oldSignal);
      THEN("WriteError names the file, the target still says \"old\" and no temporary file is left") {
        REQUIRE(threw);
        REQUIRE(slurpText(target) == "old");
        REQUIRE(leftovers(dir).empty());
      }
    }
#endif
    fs::remove_all(dir);
  }
}
