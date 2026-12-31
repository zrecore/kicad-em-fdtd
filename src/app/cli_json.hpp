// Machine-readable output of the `emfdtd` command line (`--json`; docs/cli-json.md). Every function returns
// one JSON document as text, with "schema": 1, "tool": "emfdtd" and the program version, so assistants and
// scripts do not parse the human text. Additive changes keep the schema number; a breaking change bumps it.
#pragma once
#include <array>
#include <cstdint>
#include <filesystem>
#include <optional>
#include <string>
#include <vector>

#include "app/prepare.hpp"
#include "app/settings.hpp"
#include "sim/engine.hpp"

namespace app::clijson {

inline constexpr int kSchema = 1;

// {"error": "..."} (with the header), for any failure in --json mode.
std::string error(const std::string& version, const std::string& message);

// `emfdtd --list-settings --json`: every setting with its typed value and default.
std::string settingsList(const std::string& version, const Settings& settings);

// One Vulkan device, as `--list-devices` prints it. `index` is the number `--device` accepts (usable devices
// only, enumeration order); empty for a device below Vulkan 1.2.
struct DeviceRow {
  std::optional<int> index;
  std::string name, uuid, driver;
  std::uint64_t memoryBytes = 0;
  unsigned vulkanMajor = 0, vulkanMinor = 0;
  bool discrete = false, usable = false;
  std::string backend = "vulkan"; // "vulkan", or "tinygpu" for an eGPU through TinyGPU (docs/tinygpu.md)
  // A TinyGPU row only (added 2026-12-26, written only when backend is "tinygpu"): the arch setup recorded
  // for this card (empty: it needs setup), its PCIe root and enclosure, and the helper's note about it.
  std::string arch, root, enclosure, note;
};
std::string devicesList(const std::string& version, const std::vector<DeviceRow>& devices);

// One check of `emfdtd --tinygpu-check`: a stable id, what was found, what to do when it failed.
struct CheckRow {
  std::string id, detail, fix;
  bool ok = false;
};
// The whole TinyGPU check: the configuration emfdtd found and every row (docs/tinygpu.md).
struct TinygpuCheck {
  bool configured = false, ok = false;
  std::string python, cache, package;
  std::vector<CheckRow> checks;
};
// `emfdtd --tinygpu-check --json`: whether the TinyGPU helper is ready, as one document.
std::string tinygpuCheck(const std::string& version, const TinygpuCheck& check);

// What a dry run prints and a run adds to: the plan, the estimate and the notes.
struct RunFacts {
  std::string profile, variant, variantStatus;
  std::array<double, 2> bandHz{}, sweepHz{}, excitationHz{};
  std::array<std::size_t, 3> cells{};
  std::size_t cellCount = 0, estimatedSteps = 0;
  double smallestCellM = 0, timeStepS = 0, estimatedMemoryBytes = 0, estimatedSeconds = 0;
  double hostCpuBytes = 0, hostGpuUnifiedBytes = 0, hostGpuDiscreteBytes = 0; // Estimate's host figures
  double hostCheckpointCpuBytes = 0, hostCheckpointGpuBytes = 0;
  bool exceedsMemory = false;
  std::uint64_t fieldBytes = 0; // size of the saved field data a --keep-fields run would write; 0: not known
  std::string backend, device;  // backend: "gpu" or "cpu"; device: the GPU's name, empty on the CPU
  std::vector<std::string> changedSettings, notes;
  std::string mesh; // app::meshReport as JSON text; empty: not made (then the document has no "mesh")
  // Free disk space (app/disk_space.hpp; added 2026-12-28): the need on each volume the run writes to, first
  // the results folder's. Empty: not worked out (then the document has no "disk").
  struct DiskVolume {
    std::string folder;
    std::optional<std::uint64_t> freeBytes; // empty: the system did not say
    std::uint64_t needBytes = 0;
    bool fits = true;
  };
  std::vector<DiskVolume> disk;
  std::uint64_t diskMarginBytes = 0, diskFieldBytes = 0, diskPortRecordBytes = 0, checkpointStateBytes = 0;
  // one checkpoint FILE of each backend (app::checkpointFileBytes), not the host memory of
  // hostCheckpointCpuBytes/hostCheckpointGpuBytes
  std::uint64_t checkpointStateBytesCpu = 0, checkpointStateBytesGpu = 0;
  std::string diskCheck; // the setting disk_space_check: "on" or "off"
};
RunFacts runFacts(const Settings& settings, const Prepared& prepared, const Estimate& estimate, bool gpu,
                  const std::string& device, const std::vector<std::string>& extraNotes);

// `emfdtd SNAPSHOT --dry-run --json`.
std::string dryRun(const std::string& version, const RunFacts& facts);

// What a finished run adds.
struct RunOutcome {
  std::string runDir;
  std::size_t steps = 0;
  double timeStepS = 0, wallSeconds = 0, mcellsPerSecond = 0;
  std::optional<double> bestHz, bestDb; // the deepest S11 point; empty if the run produced none
  int exitStatus = 0;
  // peak kernel-bound buffer bytes (0 on the CPU: the document then has null)
  std::uint64_t gpuBytesAllocated = 0;
  // this process's host memory peak (app::hostMemoryPeak); 0: not known (the document then has null)
  std::uint64_t hostPeakBytes = 0, hostPeakResidentBytes = 0;
  std::size_t resumedFromStep = 0; // 0: not a resumed run (the document then has "resumed_from_step": null)
  // --keep-fields: asked for, and whether the field data was kept (with its size, or the reason it was not)
  bool fieldsRequested = false, fieldsKept = false;
  std::uint64_t fieldsBytes = 0;
  std::string fieldsNote;
  // setting port_record (app/port_record.hpp): asked for, and whether the record was written (its size, or
  // the reason it was not)
  bool portRecordAsked = false, portRecordWritten = false;
  std::uint64_t portRecordBytes = 0;
  std::string portRecordNote;
  std::string warning;  // app::limitWarning: cut short, or a port that saw nothing; empty: ended by itself
  std::string s11Check; // app::resonanceCheck: no resonance in the sweep; empty: none (the document has null)
  // the device's own lines (sim::RunResult::deviceNotes: the TinyGPU card sensors and card guard, e.g. "card
  // guard: OFF (guard_unwatched) ..."), as in summary.txt
  std::vector<std::string> deviceNotes;
  // the card guard's TEST data file (app::kGuardTestDataVar), "" for a normal run (the document has null)
  std::string cardGuardTestData;
};
// `emfdtd SNAPSHOT --json` after a headless run.
std::string run(const std::string& version, const RunFacts& facts, const RunOutcome& outcome);
// A run that wrote a checkpoint on request and stopped (exit status 75): docs/checkpoint.md;
// "card_guard_test_data" names the card guard's TEST data file `testData` (null for a normal run).
std::string paused(const std::string& version, const std::string& runDir, std::size_t checkpointStep,
                   const std::string& checkpointDir, const std::string& testData = "");
// A run the card guard stopped (exit status 77, docs/tinygpu.md "Card guard"): the alarm (its rule, its
// integer readings, null when not read, and the text every alarm path shows), the step (`steps` empty: not
// known, written as null, never 0) and, when the run writes them (`checkpointDir` not empty), the checkpoint;
// null otherwise.
// `checkpointState` is "written", "kept" (an earlier checkpoint left as it was: the stop came before a quiet
// point), "failed: <reason>" or "none".
std::string cardGuardStopped(const std::string& version, const std::string& runDir,
                             std::optional<std::size_t> steps, const std::string& checkpointDir,
                             const std::string& checkpointState, const sim::DeviceAlarm& alarm,
                             const std::string& card = "", const std::string& testData = "");

// `emfdtd --run-info RUNDIR --json`: a saved run folder, no solve. `withTable` adds every S11 point. Throws
// std::runtime_error (the message goes into {"error": ...}) if the folder has neither a summary nor S11.
std::string runInfo(const std::string& version, const std::filesystem::path& runDir, bool withTable);

} // namespace app::clijson
