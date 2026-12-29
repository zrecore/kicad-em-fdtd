// From a snapshot and the settings to a ready-to-run model, plus the estimate shown before the run. Shared by
// the command line and the preview screen, so both always agree.
#pragma once
#include <cstdint>

#include "app/host_memory.hpp"
#include "app/settings.hpp"
#include "board/voxelize.hpp"
#include "sim/simulation.hpp"

namespace app {

struct BoardFacts {
  double maxEpsilonR = 1;
  double minDielectricThickness = 0; // metres, 0 if the stackup has no dielectric
};
BoardFacts boardFacts(const board::Snapshot& s);

// Applies the PCB settings (a fab profile and the per-layer edits) to the board's dielectric layers, top to
// bottom, and returns one note per change saying where each value came from. A value left at 0 keeps the
// board's own. A fab profile built for another number of copper layers is not applied (and says so); values
// the user typed always are.
std::vector<std::string> applyPcbSettings(const Settings& settings, board::Snapshot& snapshot);
// Only the copper thickness part of it (what the user typed, else the board's, else the profile's); returns
// the note, empty when no copper layer has a thickness. The feed-line estimate needs just this.
std::string applyCopperThickness(const Settings& settings, board::Snapshot& snapshot);

// A refinement box and what asked for it, for the mesh report (app/mesh_report.hpp).
struct RefineRegion {
  board::RefineBox box;
  // "port" (refineAroundPorts), "copper_edge" (refine_copper_edges_mm), "extra" (prepare's extraRefine) or
  // "user" (the selection's boxes: --refine, --refine-gaps and the ones saved in the window)
  std::string origin;
};

struct Prepared {
  RunPlan plan;
  board::Model model;
  sim::RunOptions options;
  std::vector<RefineRegion> refine; // every box the mesh was given, in the order it was given them
};

// extraRefine: explicit refinement boxes (board coordinates) added to the automatic ones around ports.
Prepared prepare(const board::Snapshot& snapshot, const Settings& settings, const board::Selection& selection,
                 const std::vector<board::RefineBox>& extraRefine = {});

struct Estimate {
  std::size_t cells = 0, steps = 0;
  double memoryBytes = 0, seconds = 0;
  double smallestCell = 0, timeStep = 0;
  bool exceedsMemory = false;
  // Host (system) memory at the run's peak, from the arrays the code allocates (out/host-mem-20261213): a CPU
  // run holds fields, coefficients and CPML arrays (96 B per node with CPML) and the material ids twice; a
  // GPU run holds the coefficients only until the material indices are packed, then the device buffers: on
  // unified memory they are host memory, and on a discrete GPU Windows charges them to the process's commit
  // (they keep no staging copy). Leaves out the process's own base (about 0.4 GB measured) and --keep-fields
  // (which brings back a staging copy of each field it reads, up to the six field buffers).
  double hostCpuBytes = 0, hostGpuUnifiedBytes = 0, hostGpuDiscreteBytes = 0;
  // What a resume adds while it lasts: the file's state read into memory once until the engine has it (the
  // CPU state holds full-size CPML arrays, 72 B per node; the GPU's only the slabs, plus one staged buffer).
  // The --json estimate reports these as checkpoint_cpu and checkpoint_gpu.
  double hostCheckpointCpuBytes = 0, hostCheckpointGpuBytes = 0;
  // What writing a checkpoint adds while it lasts: it is streamed to the file, so one staged buffer on a GPU
  // (the larger of a field buffer and the CPML buffer) and nothing on the CPU (app::checkpoint::Store::save).
  double hostCheckpointWriteGpuBytes = 0;
};
// What checkpoints add to a run's host peak: none, writing them (a fresh run with --checkpoint-dir), or a
// resume (--resume, which reads the state back first; the larger).
enum class CheckpointUse : std::uint8_t { None, Write, Resume };
// The host estimate for a backend: the CPU, or a GPU with unified memory or a discrete one, plus what
// `checkpoints` adds.
double hostBytesFor(const Estimate& e, bool gpu, bool unified,
                    CheckpointUse checkpoints = CheckpointUse::None);
// The host memory verdict (app::hostMemoryVerdict) for that estimate under the setting host_memory_check: the
// one decision the command line, a sweep's points and the window's Run button share, so the CPU path (no
// device memory to check) is refused above this computer's memory too (out/resource-audit-20261228, 2.1).
HostMemoryVerdict runMemoryVerdict(const Estimate& e, bool gpu, bool unified, CheckpointUse checkpoints,
                                   const HostRam& ram, const Settings& settings);
// Rough, and labelled so in the UI: the steps are sim/ring_down.hpp's expectedSeconds (the pulse, an
// antenna's ring-down, the span it is judged over), the speed is the throughput measured on the M1 Pro
// (docs/PLAN.md, Measured so far). `deviceBytes` is the memory budget.
Estimate estimate(const Prepared& p, bool gpu, double deviceBytes);

} // namespace app
