// The fuzz targets (docs/fuzzing.md): each one hands arbitrary bytes to one reader of untrusted input (a
// board snapshot, a settings file, a selection sidecar, a port record, a phasor file, a checkpoint, a
// --fixed-lines file) the way the program reads them. The same targets run under libFuzzer (FDTD_FUZZ, the
// fuzz preset, scripts/fuzz.sh) and through the corpus replay that every build runs as a ctest
// (fuzz/replay_main.cpp).
//
// The contract (docs/fuzzing.md, "What counts as a finding"): a reader may refuse an input only with the
// refusals it documents, std::runtime_error and its subclasses (app::SettingsError, board::MeshLimit,
// board::SnapshotError, app::checkpoint::Error) and nlohmann::json::exception. runOne swallows exactly those;
// any other exception, a sanitizer report, a timeout or a memory overrun is a finding.
#pragma once
#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <string>
#include <string_view>
#include <vector>

#include "app/checkpoint.hpp"
#include "app/host_memory.hpp"

namespace fuzz {

// One target: its name (the corpus folder fuzz/corpus/<name>/ and the executable fuzz_<name>), the function
// that reads `size` bytes at `data` (throws whatever the reader throws), and one line on what it reads.
struct Target {
  const char* name;
  void (*run)(const std::uint8_t* data, std::size_t size);
  const char* what;
};

// Every target, in a fixed order (the replay and the docs list them in it).
const std::vector<Target>& targets();
// The target called `name`, or nullptr.
const Target* findTarget(std::string_view name);

// Runs `t` on one input. Returns true when the reader accepted it and false when it refused it with a
// documented refusal; any other exception passes through (a finding).
bool runOne(const Target& t, const std::uint8_t* data, std::size_t size);

// The machine the phasor target pretends to run on: 256 MiB in all. The real readers scale their caps with
// this Mac's RAM, so legal inputs could ask for gigabytes and trip libFuzzer's -rss_limit_mb as false
// crashes.
inline constexpr app::HostRam kFakeRam{std::uint64_t{256} << 20, std::uint64_t{256} << 20, 0};

// The identity the checkpoint target expects; the seeds are written with it (fuzz/replay_main.cpp,
// --write-seeds), so an input can reach the state sections and not only the identity check. Synthetic values.
app::checkpoint::Identity checkpointIdentity();

// A folder of this process's own for targets whose reader takes a path (selection, fixed lines, checkpoint):
// $EMFDTD_FUZZ_SCRATCH, else the build tree's test-tmp/fuzz, then <target>-<process id>, created on first
// use, and removed with its contents when the process exits normally. Throws std::logic_error if it cannot be
// made (a broken harness, not a refusal of the input).
std::filesystem::path scratchDir(const char* target);
// Writes `size` bytes at `data` to `file`, replacing it; throws std::logic_error if the write fails (a broken
// harness, not a refusal of the input).
void writeFile(const std::filesystem::path& file, const std::uint8_t* data, std::size_t size);

// The targets themselves (fuzz/targets.cpp), one per reader (the table in docs/fuzzing.md). Each reads `size`
// bytes at `data` and throws what its reader throws.
// A board snapshot.
void snapshotTarget(const std::uint8_t* data, std::size_t size);
// A board snapshot through the voxelizer.
void voxelizeTarget(const std::uint8_t* data, std::size_t size);
// A settings file, which must save and load back the same.
void settingsTarget(const std::uint8_t* data, std::size_t size);
// A selection sidecar file.
void selectionTarget(const std::uint8_t* data, std::size_t size);
// A port voltage record.
void portRecordTarget(const std::uint8_t* data, std::size_t size);
// A phasor file, on the fake 256 MiB machine.
void phasorsTarget(const std::uint8_t* data, std::size_t size);
// A checkpoint folder.
void checkpointTarget(const std::uint8_t* data, std::size_t size);
// A --fixed-lines file.
void fixedLinesTarget(const std::uint8_t* data, std::size_t size);

} // namespace fuzz
