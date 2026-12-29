// Free disk space before large writes (the 2026-12-28 resource-safety audit, finding 3.2): a headless run is
// refused before its solver is built when the volume of its results folder, or of its checkpoint folder,
// lacks room for what it will write plus a margin (settings disk_free_margin_mb and disk_space_check), and a
// periodic checkpoint that would not fit is skipped with a line instead of failing the run. The free figure
// is std::filesystem::space's `available` (statvfs on macOS and Linux, GetDiskFreeSpaceEx on Windows).
#pragma once
#include <cstdint>
#include <filesystem>
#include <functional>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

#include "app/cli_json.hpp"
#include "app/prepare.hpp"
#include "app/settings.hpp"

namespace app {

// Bytes an unprivileged process may still write on the volume that holds `path`, read at the nearest folder
// of it that exists (a results folder is made only when the run starts); nothing when the system does not
// say.
std::optional<std::uint64_t> freeBytes(const std::filesystem::path& path);

// A free-space reader: freeBytes, or a stand-in in tests.
using FreeBytesFn = std::function<std::optional<std::uint64_t>(const std::filesystem::path&)>;

// Whether `a` and `b` (each at its nearest existing folder) are on one volume; false when it cannot be told.
bool sameVolume(const std::filesystem::path& a, const std::filesystem::path& b);

// The size of one checkpoint file of this run, in bytes: the backend's state and the port histories
// (8 B x (2 + strips) per step, over `steps`). The CPU state is Estimate::hostCheckpointCpuBytes (within 2 %
// of what the solver serializes: tests/cpu/settings_test.cpp); for a GPU the estimate's figure is an upper
// bound (the state plus one staged buffer).
std::uint64_t checkpointFileBytes(const Estimate& e, bool gpu, std::size_t steps, std::size_t strips);

// The bytes the checkpoint files already in `dir` take (ckpt.a, ckpt.b, ckpt.tmp): a fresh run deletes them
// and a resume keeps them, so either way the peak of three files needs only this much less.
std::uint64_t existingCheckpointBytes(const std::filesystem::path& dir);

// What a run will write, and where.
struct DiskPlan {
  std::filesystem::path resultsFolder;    // the results root (the run folder is made inside it)
  std::filesystem::path checkpointFolder; // empty: the run writes no checkpoints
  std::uint64_t fieldBytes = 0;           // --keep-fields data (0 when the run keeps none)
  std::uint64_t portRecordBytes = 0;      // port_record.f64 (0 when off)
  std::uint64_t checkpointStateBytes = 0; // one checkpoint file of this run's backend (checkpointFileBytes)
  // one checkpoint file of each backend (checkpointFileBytes; TinyGPU writes the GPU layout), so one dry run
  // tells a farm what a CPU or a GPU worker needs (docs/cli-json.md, checkpoint_state_bytes_by_backend)
  std::uint64_t checkpointStateBytesCpu = 0, checkpointStateBytesGpu = 0;
  std::uint64_t existingCheckpointBytes = 0; // already in the checkpoint folder
  std::uint64_t marginBytes = 0;             // disk_free_margin_mb, left free on each volume
};

// The need on one volume.
struct DiskNeed {
  std::filesystem::path folder;           // where the free space was read
  std::uint64_t needBytes = 0;            // what the run writes there, plus the margin
  std::optional<std::uint64_t> freeBytes; // empty: the system did not say (never refused then)
  std::string parts;                      // what the need is made of, for the message
  // Whether the need fits (or the free space is not known).
  bool fits() const { return !freeBytes || *freeBytes >= needBytes; }
};

// The plan of a headless run: its margin (disk_free_margin_mb) and port record (port_record) from `settings`,
// one checkpoint file from the estimate, and the checkpoint files already in `checkpointFolder` (empty
// without --checkpoint-dir). `fieldBytes` is the --keep-fields estimate, 0 when the run keeps none.
DiskPlan diskPlanFor(const Settings& settings, const Prepared& prepared, const Estimate& estimate, bool gpu,
                     const std::filesystem::path& resultsFolder,
                     const std::filesystem::path& checkpointFolder, std::uint64_t fieldBytes);

// The need per volume: one entry, or two when the checkpoint folder is on another volume than the results.
// Checkpoints peak at three files (two generations and the temporary file of the next:
// app::checkpoint::Store::save), less the bytes already there.
std::vector<DiskNeed> diskNeeds(const DiskPlan& plan, const FreeBytesFn& free = freeBytes);

// The refusal for needs that do not fit, naming each folder, its free space and its need, and the override;
// empty when all fit.
std::string diskRefusal(const std::vector<DiskNeed>& needs);

// One line per volume short of room (its free space known and below its need), in the order of `needs`:
// "emfdtd disk-refused: need_bytes=<integer> free_bytes=<integer>", the exact byte counts (never through a
// double). The solver's own marker for a farm, which reads it instead of the refusal's rounded sizes
// (docs/cli-json.md, "disk"; docs/lessons.md 63). Empty when every volume fits.
std::vector<std::string> diskRefusedMarkers(const std::vector<DiskNeed>& needs);

// The refusal of a run before its solver is built, for lack of disk space: what() is diskRefusal(needs),
// unchanged, and markers() the marker lines. The command line turns it, and only it, into exit 73
// (app::kExitDiskRefused); thrown only where the run's need is checked (apps/emfdtd/main.cpp), never for a
// checkpoint at a pause that does not fit (that stays exit 1).
class DiskRefusal : public std::runtime_error {
public:
  // The refusal for `needs`, at least one of which does not fit.
  explicit DiskRefusal(const std::vector<DiskNeed>& needs);
  // The marker lines (diskRefusedMarkers), one per volume short of room.
  const std::vector<std::string>& markers() const { return markers_; }

private:
  std::vector<std::string> markers_;
};

// One line of the run's output per volume: "disk: X GB free in FOLDER, the run needs about Y GB (...)".
std::string diskLine(const DiskNeed& need);

// Whether a periodic checkpoint of `stateBytes` fits in `dir` with `marginBytes` to spare: empty if it does,
// else the line to print ("saved run state: skipped at step N: ...", without the word "checkpoint":
// diskNeeds). The older generation is replaced only after the new file is whole, so the new file needs its
// full size.
std::string checkpointSkipLine(const std::filesystem::path& dir, std::uint64_t stateBytes,
                               std::uint64_t marginBytes, std::size_t step,
                               const FreeBytesFn& free = freeBytes);

// Copies the plan and the needs into the facts a dry run and a run print as JSON (docs/cli-json.md, "disk");
// `check` is the setting disk_space_check.
void fillDiskFacts(clijson::RunFacts& facts, const DiskPlan& plan, const std::vector<DiskNeed>& needs,
                   const std::string& check);

} // namespace app
