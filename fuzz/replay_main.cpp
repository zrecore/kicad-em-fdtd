// The corpus replay (docs/fuzzing.md): runs every committed input of fuzz/corpus/<target>/ through its
// target, in sorted order, so each build checks under its own compiler and sanitizers that no input found so
// far crashes, throws an undocumented exception or trips a sanitizer. Deterministic: no random input is made
// here (random exploration is scripts/fuzz.sh, by hand). Our own driver, not libFuzzer's main, so it needs no
// libFuzzer: standard C++ only (compiled so far by Apple clang and Homebrew clang, not yet by MSVC or GCC).
//
// Usage, one mode per item:
// - fuzz_replay CORPUS_ROOT: every target over CORPUS_ROOT/<target>/; a missing or empty folder fails.
// - fuzz_replay --target NAME FILE...: the given files through one target (a reproducer).
// - fuzz_replay --list: the targets and what each reads.
// - fuzz_replay --write-seeds DIR: synthetic seed inputs, from the program's own writers, in DIR/<target>/.
// - fuzz_replay --selftest: shows that the replay can fail (an empty folder, a missing folder and an
//   undocumented exception are each reported).
// Exit 0 when every input was accepted or refused with a documented refusal; 1 on a finding or a bad corpus;
// 2 on bad arguments.
#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <exception>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <stdexcept>
#include <string>
#include <system_error>
#include <typeinfo>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include "app/port_record.hpp"
#include "app/run_archive.hpp"
#include "app/selection_store.hpp"
#include "app/settings.hpp"
#include "harness.hpp"

namespace fs = std::filesystem;

namespace {

// What one folder's replay found.
struct Tally {
  std::size_t files = 0, accepted = 0, refused = 0, findings = 0;
  double slowestSeconds = 0;
  std::string slowestFile;
  bool usable = true; // false: the folder is missing or holds no input
};

// The whole bytes of a file; throws std::runtime_error if it cannot be read.
std::string readAll(const fs::path& file) {
  std::ifstream in(file, std::ios::binary);
  if (!in)
    throw std::runtime_error("cannot read " + file.string());
  return {std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>()};
}

// Runs one input through `t`, counting it in `tally`; a finding is printed with the file that made it.
void replayOne(const fuzz::Target& t, const fs::path& file, Tally& tally) {
  const std::string bytes = readAll(file);
  const auto start = std::chrono::steady_clock::now();
  std::string finding;
  try {
    if (fuzz::runOne(t, reinterpret_cast<const std::uint8_t*>(bytes.data()), bytes.size()))
      ++tally.accepted;
    else
      ++tally.refused;
  } catch (const std::exception& e) {
    finding = std::string(typeid(e).name()) + ": " + e.what();
  } catch (...) {
    finding = "an exception that is not a std::exception";
  }
  const double seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
  ++tally.files;
  if (seconds > tally.slowestSeconds) {
    tally.slowestSeconds = seconds;
    tally.slowestFile = file.filename().string();
  }
  if (!finding.empty()) {
    ++tally.findings;
    std::fprintf(stderr, "fuzz_replay: FINDING in %s with %s: %s\n", t.name, file.string().c_str(),
                 finding.c_str());
  }
}

// Every regular file of `dir` through `t`, in sorted order. A missing or empty folder is unusable: a replay
// that ran nothing must not pass (docs/lessons.md 16).
Tally replayFolder(const fuzz::Target& t, const fs::path& dir) {
  Tally tally;
  std::error_code ec;
  if (!fs::is_directory(dir, ec)) {
    tally.usable = false;
    return tally;
  }
  std::vector<fs::path> files;
  for (const auto& entry : fs::directory_iterator(dir, ec))
    if (entry.is_regular_file())
      files.push_back(entry.path());
  std::sort(files.begin(), files.end());
  for (const fs::path& f : files)
    replayOne(t, f, tally);
  tally.usable = tally.files > 0;
  return tally;
}

// The whole corpus: every target over root/<target>/. Returns the exit code.
int replayCorpus(const fs::path& root) {
  int code = 0;
  std::size_t total = 0;
  for (const fuzz::Target& t : fuzz::targets()) {
    const Tally tally = replayFolder(t, root / t.name);
    if (!tally.usable) {
      std::fprintf(stderr, "fuzz_replay: %s: no inputs in %s (a replay that runs nothing proves nothing)\n",
                   t.name, (root / t.name).string().c_str());
      code = 1;
      continue;
    }
    total += tally.files;
    std::printf(
        "fuzz_replay: %-12s %4zu inputs, %4zu accepted, %4zu refused, %zu findings; slowest %.3f s (%s)\n",
        t.name, tally.files, tally.accepted, tally.refused, tally.findings, tally.slowestSeconds,
        tally.slowestFile.c_str());
    if (tally.findings > 0)
      code = 1;
  }
  std::printf("fuzz_replay: %zu inputs over %zu targets: %s\n", total, fuzz::targets().size(),
              code == 0 ? "ok" : "FAILED");
  return code;
}

// Writes `bytes` to dir/<target>/<name>, making the folder.
void seed(const fs::path& dir, const char* target, const std::string& name, const std::string& bytes) {
  fs::create_directories(dir / target);
  std::ofstream(dir / target / name, std::ios::binary | std::ios::trunc) << bytes;
}

// The synthetic snapshots: the hand-made boards of tests/data/bit_identical (nothing from a real design) and
// two small edge cases written here.
std::vector<std::pair<std::string, std::string>> snapshotSeeds() {
  std::vector<std::pair<std::string, std::string>> out;
  for (const char* name : {"microstrip_matched", "parts_demo", "patch_2g45", "port_pads"})
    out.emplace_back(
        std::string(name) + ".json",
        readAll(fs::path(FDTD_SOURCE_DIR) / "tests/data/bit_identical" / (std::string(name) + ".json")));
  out.emplace_back("empty_board.json", R"({"format":"kicad-em-fdtd.snapshot","version":1,"board":{"name":"e"},
"outline":[[0,0],[0.01,0],[0.01,0.01],[0,0.01]],"stackup":[{"name":"F.Cu","kind":"copper"},
{"name":"core","kind":"dielectric","thickness":0.0008,"epsilon_r":4.4,"loss_tangent":0.02},
{"name":"B.Cu","kind":"copper"}],"copper":[],"vias":[],"components":[],"ports":[]})");
  out.emplace_back("cutout_via.json", R"({"format":"kicad-em-fdtd.snapshot","version":1,"board":{"name":"c"},
"outline":[[0,0],[0.012,0],[0.012,0.008],[0,0.008]],"cutouts":[[[0.004,0.002],[0.006,0.002],[0.006,0.004],[0.004,0.004]]],
"stackup":[{"name":"F.Cu","kind":"copper","thickness":3.5e-5},{"name":"core","kind":"dielectric","thickness":0.0008,
"epsilon_r":4.4,"loss_tangent":0.0},{"name":"B.Cu","kind":"copper","thickness":3.5e-5}],
"copper":[{"layer":"F.Cu","net":"A","polygon":[[0.001,0.001],[0.003,0.001],[0.003,0.007],[0.001,0.007]]},
{"layer":"B.Cu","net":"GND","polygon":[[0,0],[0.012,0],[0.012,0.008],[0,0.008]],
"holes":[[[0.0095,0.005],[0.0105,0.005],[0.0105,0.006],[0.0095,0.006]]]}],
"vias":[{"x":0.002,"y":0.006,"drill":0.0003,"diameter":0.0006,"net":"A","from":"F.Cu","to":"B.Cu"}],
"components":[{"ref":"R1","value":"50","layer":"F.Cu","x":0.008,"y":0.004,
"body":{"polygon":[[0.0075,0.0035],[0.0085,0.0035],[0.0085,0.0045],[0.0075,0.0045]],"height":0.0005},
"pads":[{"number":"1","net":"A","x":0.0075,"y":0.004},{"number":"2","net":"GND","x":0.0085,"y":0.004}],
"fields":{"Tolerance":"1%"},"attributes":{"dnp":false}}],
"unfilled_zones":[{"name":"Z","layers":["F.Cu"]}],
"ports":[{"name":"P1","impedance":50,"layer":"F.Cu","layer_b":"B.Cu","a":[0.002,0.0015],"net_a":"A","net_b":"GND"}]})");
  return out;
}

// Seeds for every target from the program's own writers (so each format is exactly what the program saves),
// in dir/<target>/. Throws what a writer throws.
void writeSeeds(const fs::path& dir) {
  for (const auto& [name, bytes] : snapshotSeeds()) {
    seed(dir, "snapshot", name, bytes);
    seed(dir, "voxelize", name, bytes);
  }
  const app::Catalog catalog = app::Catalog::load(std::string(FDTD_DATA_DIR) + "/radio_profiles.json");
  {
    app::Settings s(catalog);
    seed(dir, "settings", "defaults.json", s.toJson());
    s.set("max_lines_per_axis", 500.0);
    s.set("min_cell_mm", 0.005);
    s.set("port_record", std::string("on"));
    seed(dir, "settings", "changed.json", s.toJson());
    seed(dir, "settings", "personal.json", s.toJson(app::Scope::Personal));
    // the disk-space settings (resource safety B, 2026-12-29)
    app::Settings disk(catalog);
    disk.set("disk_free_margin_mb", 0.0);
    disk.set("disk_space_check", std::string("off"));
    seed(dir, "settings", "disk.json", disk.toJson());
  }
  {
    app::StoredSelection sel;
    sel.pickedNets = {"ANT", "RF"};
    sel.extraGroundNets = {"GND2"};
    board::PartTreatment fit;
    fit.state = board::PartTreatment::State::Values;
    fit.r = 50;
    fit.l = 1e-9;
    fit.c = 1e-12;
    sel.parts["R1"] = fit;
    sel.bodies["U1"] = {board::BodyKind::Dielectric, 3.5, 0.01, "assumed"};
    sel.defaultBody = {board::BodyKind::Metal, 4.0, 0.0, ""};
    sel.antennaRef = "AE1";
    sel.refinement["gap-1"] = {true, 0.05};
    sel.refinement["gap-2"] = {false, 0};
    const fs::path file = dir / "selection" / "full.json";
    fs::create_directories(file.parent_path());
    app::saveSelection(file, sel);
  }
  {
    sim::RunResult r;
    r.dt = 1e-12;
    r.portVoltage = {0.0, 0.5, -0.25, 0.125};
    r.portSource = {1.0, 0.0, 0.0, 0.0};
    r.stripVoltage = {{0.0, 0.25, -0.125, 0.0625}, {0.0, 0.25, -0.125, 0.0625}};
    const fs::path file = dir / "port_record" / "four_steps.f64";
    fs::create_directories(file.parent_path());
    (void)app::writePortRecord(file, r, app::PortRecordFacts{});
  }
  {
    viz::PhasorAccumulator acc({2.4e9, 2.5e9}, 6);
    acc.load(std::vector<float>{1e-9f, 2e-9f, 0, -1e-9f, 0, 0, 3e-9f, 0, 0, 0, 0, 1e-9f},
             std::vector<float>{0, 1e-9f, 0, 0, -2e-9f, 0, 0, 0, 1e-9f, 0, 0, 0});
    const fs::path file = dir / "phasors" / "two_frequencies.f16";
    fs::create_directories(file.parent_path());
    app::savePhasors(file, acc);
  }
  {
    const fs::path store = dir / "checkpoint-store";
    sim::Checkpoint cp;
    cp.steps = 64;
    cp.host = {1, 2, 3, 4, 5, 6, 7, 8};
    cp.engine = {9, 10, 11, 12};
    app::checkpoint::Store(store).save(fuzz::checkpointIdentity(), cp);
    seed(dir, "checkpoint", "matching.ckpt", readAll(store / "ckpt.a"));
    fs::remove_all(store);
  }
  seed(dir, "fixed_lines", "mm.json", R"({"box_mm":[1,1,5,4],"x_mm":[1,2,3.5,5],"y_mm":[1,2.5,4]})");
  seed(dir, "fixed_lines", "m.json", R"({"box_mm":[0,0,2,2],"x_m":[0,0.0005,0.001,0.002],"y_m":[0,0.002]})");
}

// The checks that the replay can fail (docs/lessons.md 16). Returns the exit code.
int selftest(const fs::path& scratch) {
  int failures = 0;
  const auto expect = [&](bool ok, const char* what) {
    std::printf("fuzz_replay --selftest: %s: %s\n", what, ok ? "ok" : "FAILED");
    failures += ok ? 0 : 1;
  };
  // a canary target: a documented refusal for "no", a JSON error for "{", an undocumented exception for
  // "boom", acceptance otherwise
  const fuzz::Target canary{"canary",
                            [](const std::uint8_t* d, std::size_t n) {
                              const std::string s(reinterpret_cast<const char*>(d), n);
                              if (s == "no")
                                throw std::runtime_error("refused");
                              if (s == "{")
                                (void)nlohmann::json::parse(s);
                              if (s == "boom")
                                throw std::out_of_range("not a documented refusal");
                            },
                            "the self-test's canary"};
  const auto bytes = [](const char* s) { return reinterpret_cast<const std::uint8_t*>(s); };
  expect(fuzz::runOne(canary, bytes("yes"), 3), "an accepted input is accepted");
  expect(!fuzz::runOne(canary, bytes("no"), 2), "a std::runtime_error is a refusal");
  expect(!fuzz::runOne(canary, bytes("{"), 1), "a nlohmann::json::exception is a refusal");
  bool passed = false;
  try {
    (void)fuzz::runOne(canary, bytes("boom"), 4);
  } catch (const std::out_of_range&) {
    passed = true;
  }
  expect(passed, "a std::out_of_range passes through as a finding");
  const fs::path empty = scratch / "selftest-empty";
  fs::remove_all(empty);
  fs::create_directories(empty);
  expect(!replayFolder(canary, empty).usable, "an empty corpus folder is refused");
  expect(!replayFolder(canary, scratch / "selftest-missing").usable, "a missing corpus folder is refused");
  const fs::path boom = scratch / "selftest-boom";
  fs::remove_all(boom);
  fs::create_directories(boom);
  std::ofstream(boom / "input") << "boom";
  std::fprintf(stderr, "fuzz_replay --selftest: the next FINDING line is expected\n");
  expect(replayFolder(canary, boom).findings == 1,
         "a corpus input that throws an undocumented exception is a finding");
  expect(fuzz::targets().size() == 8 && fuzz::findTarget("snapshot") && !fuzz::findTarget("canary"),
         "the eight targets are listed and the canary is not one of them");
  return failures == 0 ? 0 : 1;
}

// How to call it, on stderr; returns 2.
int usage() {
  std::fprintf(stderr,
               "usage: fuzz_replay CORPUS_ROOT | --target NAME FILE... | --list | --write-seeds DIR | "
               "--selftest\n");
  return 2;
}

} // namespace

// Parses the command line (see the top of this file) and runs the chosen mode.
int main(int argc, char** argv) {
  try {
    if (argc < 2)
      return usage();
    const std::string mode = argv[1];
    if (mode == "--list") {
      for (const fuzz::Target& t : fuzz::targets())
        std::printf("%-12s %s\n", t.name, t.what);
      return 0;
    }
    if (mode == "--selftest")
      return selftest(fuzz::scratchDir("selftest"));
    if (mode == "--write-seeds" && argc == 3) {
      writeSeeds(argv[2]);
      return 0;
    }
    if (mode == "--target" && argc >= 4) {
      const fuzz::Target* t = fuzz::findTarget(argv[2]);
      if (!t) {
        std::fprintf(stderr, "fuzz_replay: no target called %s (--list names them)\n", argv[2]);
        return 2;
      }
      Tally tally;
      for (int i = 3; i < argc; ++i)
        replayOne(*t, argv[i], tally);
      std::printf("fuzz_replay: %s: %zu inputs, %zu accepted, %zu refused, %zu findings\n", t->name,
                  tally.files, tally.accepted, tally.refused, tally.findings);
      return tally.findings > 0 ? 1 : 0;
    }
    if (mode.rfind("--", 0) == 0 || argc != 2)
      return usage();
    return replayCorpus(argv[1]);
  } catch (const std::exception& e) {
    std::fprintf(stderr, "fuzz_replay: %s\n", e.what());
    return 1;
  }
}
