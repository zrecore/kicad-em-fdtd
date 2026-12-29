// The fuzz targets (fuzz/harness.hpp; docs/fuzzing.md): one function per reader of untrusted input, each fed
// the bytes the way the program reads them, plus the refusal contract and the scratch files.
#include "harness.hpp"

#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <span>
#include <stdexcept>
#include <string>
#include <string_view>
#include <system_error>
#include <vector>

#include <nlohmann/json.hpp>

#include "app/mesh_report.hpp"
#include "app/port_record.hpp"
#include "app/run_archive.hpp"
#include "app/selection_store.hpp"
#include "app/settings.hpp"
#include "board/snapshot.hpp"
#include "board/voxelize.hpp"

#ifdef _WIN32
#include <process.h>
#else
#include <unistd.h>
#endif

namespace fuzz {
namespace {

namespace fs = std::filesystem;

// The bytes as text, unchanged (the JSON readers take text).
std::string_view text(const std::uint8_t* data, std::size_t size) {
  return {reinterpret_cast<const char*>(data), size};
}

// This process's id, which keeps parallel fuzzing jobs out of each other's scratch files.
long processId() {
#ifdef _WIN32
  return static_cast<long>(_getpid());
#else
  return static_cast<long>(getpid());
#endif
}

// The radio profiles the settings registry needs, loaded once from the source tree's data folder.
const app::Catalog& catalog() {
  static const app::Catalog c = app::Catalog::load(std::string(FDTD_DATA_DIR) + "/radio_profiles.json");
  return c;
}

// Recomputes, in place, the CRC-32C of every whole section of a checkpoint file's bytes (magic and format: 12
// bytes, then per section a tag, a 64-bit length, the CRC and the bytes; app/checkpoint.hpp). Random bytes
// never carry a matching checksum, so without this every input would stop at the first section and the
// identity reader behind it would never run.
void fixSectionChecksums(std::vector<std::uint8_t>& bytes) {
  std::size_t at = 12;
  while (at + 16 <= bytes.size()) {
    std::uint64_t len = 0;
    for (unsigned i = 0; i < 8; ++i)
      len |= static_cast<std::uint64_t>(bytes[at + 4 + i]) << (8U * i);
    const std::size_t body = at + 16;
    if (len > bytes.size() - body)
      return; // a cut section: left as it is, the reader must refuse it
    const std::uint32_t crc = app::checkpoint::crc32c(
        std::span<const std::uint8_t>(bytes.data() + body, static_cast<std::size_t>(len)));
    for (unsigned i = 0; i < 4; ++i)
      bytes[at + 12 + i] = static_cast<std::uint8_t>((crc >> (8U * i)) & 0xFFU);
    at = body + static_cast<std::size_t>(len);
  }
}

// The scratch folders this process made, removed when it exits normally (libFuzzer's -max_total_time and
// -runs, the replay, each -fork child): left behind they piled up, one per process, in test-tmp/fuzz and
// out/fuzz/<target>/scratch. A crash leaves its folder, beside the crash it may help to read.
class ScratchFolders {
public:
  ScratchFolders() = default;
  ScratchFolders(const ScratchFolders&) = delete;
  ScratchFolders& operator=(const ScratchFolders&) = delete;
  // Removes every folder add() was given (each the path scratchDir built, never one from outside).
  ~ScratchFolders() {
    for (const fs::path& dir : dirs_) {
      std::error_code ec;
      fs::remove_all(dir, ec);
    }
  }
  // Remembers `dir` for removal at exit, once. One thread only: libFuzzer and the replay run each input on
  // one.
  void add(const fs::path& dir) {
    for (const fs::path& d : dirs_)
      if (d == dir)
        return;
    dirs_.push_back(dir);
  }

private:
  std::vector<fs::path> dirs_;
};

// The one registry of this process's scratch folders.
ScratchFolders& scratchFolders() {
  static ScratchFolders folders;
  return folders;
}

} // namespace

const std::vector<Target>& targets() {
  static const std::vector<Target> all = {
      {"snapshot", snapshotTarget, "a board snapshot (board::parseSnapshot), then its board proper"},
      {"voxelize", voxelizeTarget,
       "a snapshot through the voxelizer, on a mesh capped at 100 lines per axis"},
      {"settings", settingsTarget,
       "a settings file (app::Settings::fromJson), which must save and reload the same"},
      {"selection", selectionTarget, "a selection sidecar file (app::loadSelection)"},
      {"port_record", portRecordTarget, "a port voltage record (app::parsePortRecord)"},
      {"phasors", phasorsTarget, "a phasor file (app::parsePhasors) on a machine of 256 MiB"},
      {"checkpoint", checkpointTarget,
       "a checkpoint folder (app::checkpoint::Store::load), checksums made to match"},
      {"fixed_lines", fixedLinesTarget, "a --fixed-lines file (app::readFixedLines)"},
  };
  return all;
}

const Target* findTarget(std::string_view name) {
  for (const Target& t : targets())
    if (name == t.name)
      return &t;
  return nullptr;
}

bool runOne(const Target& t, const std::uint8_t* data, std::size_t size) {
  // The documented refusals and nothing else (fuzz/harness.hpp): std::logic_error (std::invalid_argument,
  // std::out_of_range, std::length_error), std::bad_alloc and the rest pass through as findings.
  try {
    t.run(data, size);
    return true;
  } catch (const nlohmann::json::exception&) {
    return false;
  } catch (const std::runtime_error&) {
    return false;
  }
}

app::checkpoint::Identity checkpointIdentity() {
  app::checkpoint::Identity id;
  id.runHash = "fuzzfuzzfuzzfuzzfuzzfuzzfuzzfuzz";
  id.backend = "cpu";
  id.deviceUuid = "fuzz-device";
  id.deviceName = "fuzz device";
  id.driver = "none";
  id.binaryVersion = "0.0.0-fuzz";
  id.nodes = {8, 8, 8};
  id.dt = 1e-12;
  id.runDir = "results/run-fuzz";
  return id;
}

fs::path scratchDir(const char* target) {
  const char* base = std::getenv("EMFDTD_FUZZ_SCRATCH");
  const fs::path dir = fs::path(base && *base ? base : FDTD_FUZZ_SCRATCH) /
                       (std::string(target) + "-" + std::to_string(processId()));
  std::error_code ec;
  fs::create_directories(dir, ec);
  if (ec)
    throw std::logic_error("fuzz: cannot make the scratch folder " + dir.string() + ": " + ec.message());
  scratchFolders().add(dir);
  return dir;
}

void writeFile(const fs::path& file, const std::uint8_t* data, std::size_t size) {
  std::ofstream out(file, std::ios::binary | std::ios::trunc);
  out.write(reinterpret_cast<const char*>(data), static_cast<std::streamsize>(size));
  out.flush();
  if (!out)
    throw std::logic_error("fuzz: cannot write the scratch file " + file.string());
}

// Parses the snapshot, then cuts it to its board proper (what app::applyPcbSettings does by default).
void snapshotTarget(const std::uint8_t* data, std::size_t size) {
  board::Snapshot s = board::parseSnapshot(text(data, size));
  (void)board::restrictToBoardProper(s);
}

// Parses the snapshot and voxelizes it on a mesh no legal board can make large (see the plan below).
void voxelizeTarget(const std::uint8_t* data, std::size_t size) {
  const board::Snapshot s = board::parseSnapshot(text(data, size));
  // A mesh capped at 100 lines per axis (max_lines_per_axis's floor; the requested cells are 0.25 mm and up,
  // snapping to the copper can add finer ones), with the memory budget of the 256 MiB machine: a legal board
  // cannot make a mesh of gigabytes, so a timeout or memory overrun is a finding and not a large board. The
  // copper is a slab on odd-length inputs and a sheet on even ones, so mutations reach both models.
  const board::GridPlan plan{
      .lateralCell = 1e-3,
      .maxDielectricCell = 0.5e-3,
      .airMargin = 2e-3,
      .airCell = 2e-3,
      .refine = board::refineAroundPorts(s, 0.25e-3, 1e-3),
      .snapToGeometry = true,
      .copperSlab = size % 2 == 1,
      .checks = {.minExtent = 2e-3, .floatExtent = 2e-3, .floatReach = 10e-3, .shown = 3},
      .maxLinesPerAxis = 100,
      .memoryBudgetBytes = static_cast<double>(kFakeRam.totalBytes)};
  (void)board::voxelize(s, board::Selection{}, plan, 2.45e9);
}

// Loads the settings into a fresh registry, then checks that they save and load back unchanged.
void settingsTarget(const std::uint8_t* data, std::size_t size) {
  app::Settings s(catalog());
  std::vector<std::string> problems;
  s.fromJson(std::string(text(data, size)), problems);
  // What was accepted must save and load back to the same settings: a value the reader takes but the writer
  // cannot express (or the reader then refuses) would lose a user's settings at the next save.
  const std::string saved = s.toJson();
  app::Settings back(catalog());
  std::vector<std::string> again;
  try {
    back.fromJson(saved, again);
  } catch (const std::exception& e) {
    throw std::logic_error(std::string("fuzz: settings that loaded do not load again once saved: ") +
                           e.what());
  }
  if (back.toJson() != saved)
    throw std::logic_error("fuzz: settings saved and loaded again differ: " + saved + " / " + back.toJson());
}

// Loads the input as the selection sidecar, through a scratch file (the reader takes a path).
void selectionTarget(const std::uint8_t* data, std::size_t size) {
  static const fs::path file = scratchDir("selection") / "selection.json";
  writeFile(file, data, size);
  (void)app::loadSelection(file);
}

// Parses the input as a port record.
void portRecordTarget(const std::uint8_t* data, std::size_t size) {
  (void)app::parsePortRecord(text(data, size), "fuzz.f64");
}

// Parses the input as a phasor file on the fake 256 MiB machine.
void phasorsTarget(const std::uint8_t* data, std::size_t size) {
  (void)app::parsePhasors(text(data, size), kFakeRam, "fuzz.f16");
}

// Loads a checkpoint folder holding the input twice: checksums made to match, and as it is.
void checkpointTarget(const std::uint8_t* data, std::size_t size) {
  static const fs::path dir = scratchDir("checkpoint");
  // ckpt.a: the input with every whole section's checksum made to match; ckpt.b: the input as it is (the
  // checksum and framing refusals)
  std::vector<std::uint8_t> fixed(data, data + size);
  fixSectionChecksums(fixed);
  writeFile(dir / "ckpt.a", fixed.data(), fixed.size());
  writeFile(dir / "ckpt.b", data, size);
  app::checkpoint::Store store(dir);
  (void)store.load(checkpointIdentity());
}

// Reads the input as a --fixed-lines file, through a scratch file (the reader takes a path).
void fixedLinesTarget(const std::uint8_t* data, std::size_t size) {
  static const fs::path file = scratchDir("fixed_lines") / "fixed_lines.json";
  writeFile(file, data, size);
  (void)app::readFixedLines(file);
}

} // namespace fuzz
