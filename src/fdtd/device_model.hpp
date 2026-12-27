// The backend-neutral half of a GPU run: how a fdtd::Solver<float> becomes device buffers (sizes, the packed
// material palette, the spacing and CPML tables, the step parameters, the port table, the per-submit port
// waveform and log) and the "GPUS" checkpoint format. Shared by the Vulkan back end
// (src/fdtd_vk/gpu_solver.cpp) and the TinyGPU back end (src/fdtd_tg), so both lay the run out the same way
// and their kernels read the same words (docs/PLAN.md, "TinyGPU back end", DRY (b)). Vulkan-free: every
// function writes into memory the caller owns (a staging copy, a helper's upload buffer), so no back end
// holds an extra host copy (out/host-mem-20261213).
#pragma once
#include <array>
#include <cstddef>
#include <cstdint>
#include <map>
#include <span>
#include <utility>
#include <vector>

#include "core/bytes.hpp"
#include "fdtd/phasor_bank.hpp"
#include "fdtd/solver.hpp"
#include "shared/fdtd_params.h"

namespace fdtd_gpu {

// At most this many distinct (ca, cb) edge materials: the palette index is one byte per edge.
constexpr std::size_t kMaxPalette = 256;
// Steps per submission at most: the capacity of the port waveform and log tables (StepParams::maxSteps).
constexpr std::uint32_t kMaxStepsPerSubmit = 64;
// Invocations per workgroup (local_size_x of shaders/fdtd_step_body.glsl; the CUDA kernels' block size).
constexpr std::uint32_t kLocalSize = 256;

// The wideband dielectric (docs/PLAN.md, "Defaults and editable attributes"; out/dispersion-plan-20261225,
// Phase 3). A node's material word sets bit kDispersiveBit + c when its component-c edge is dispersive (the
// three palette bytes use bits 0-23). The dispersion table (binding 11 of the dispersive kernel,
// shaders/fdtd_step_body.glsl under DISPERSION) is a kDispHeader-word header, words 0-7 as u32 bits: [0] the
// pole count N, [1-3] the box's first node (i0, j0, k0), [4-6] its node counts (bx, by, bz), [7] its node
// count, then floats [8-11] g_p and [12-15] c_p; then d_p of palette entry e at kDispHeader + 4 e + p. The
// pole state (binding 12) holds S of pole p and component c at node `local` of the box (x fastest) at (3 p +
// c) * boxNodes + local.
constexpr std::uint32_t kDispersiveBit = 24;
constexpr std::size_t kDispHeader = 16;

// Word layout of the ports buffer (shaders/fdtd_step_body.glsl, binding 10): a 4-word header whose word 0 is
// the device step counter, then kPortStride words per port, then the waveform table [kMaxStepsPerSubmit][P],
// then the E log [kMaxStepsPerSubmit][P].
constexpr std::size_t kPortHeader = 4;
constexpr std::size_t kPortStride = 8;
// Words of one port's entry: node and component (as u32 bits), coupling 1/(R dA), unused, the inductor gain
// dt dl / (2L), 1/dA, then the state the kernel keeps: inductor current at n - 1/2 and E at the previous
// step.
constexpr std::size_t kPortNode = 0;
constexpr std::size_t kPortComponent = 1;
constexpr std::size_t kPortCoupling = 2;
constexpr std::size_t kPortGain = 4;
constexpr std::size_t kPortInvArea = 5;
constexpr std::size_t kPortCurrent = 6;
constexpr std::size_t kPortPrevE = 7;

// Sizes of every device buffer of one run (floats or words, not bytes).
struct Layout {
  std::size_t nodes = 0;            // grid nodes: each field buffer and the material words
  std::array<std::size_t, 3> nn{};  // nodes per axis
  std::size_t pml = 0;              // CPML layers per wall (0: none)
  std::size_t tableFloats = 0;      // 1/cell and 1/dual sizes, then (with CPML) b and a at cells and nodes
  std::size_t psiFloats = 1;        // CPML psi on the 2*pml layers by each wall (1 with no CPML: never read)
  std::size_t portCount = 0;        // lumped ports
  std::size_t portWords = 0;        // the ports buffer: header, table, waveform, log
  std::uint32_t stepsPerSubmit = 1; // steps per submission, sized so one stays near 25 ms (macOS watchdog)
  std::size_t dispCoefFloats = 0;   // the dispersion table: kDispHeader + 4 * kMaxPalette, 0 without poles
  std::size_t dispStateFloats = 0;  // the pole state: 3 components x N poles x box nodes, 0 without poles
};

// The layout of `s`'s run. Keeps one submission near 25 ms at the measured ~2000 Mcells/s: steps = 5e7 /
// nodes, clamped to 1..kMaxStepsPerSubmit. A dispersive run (s.dispersive()) also gets the dispersion table
// and the pole state.
Layout layoutOf(const fdtd::Solver<float>& s);

// One palette entry's key: (ca, cb, d_0 .. d_3). A constant run's d are all 0, so its entries are numbered
// exactly as the (ca, cb) pairs were before the wideband model.
using PaletteKey = std::array<float, 2 + core::kMaxPoles>;

// Numbers distinct palette keys in the order they are first seen. Neighboring nodes mostly share a material,
// so the last key found is tried before the map.
class PaletteBuilder {
public:
  // The index of `key`, adding it when `add` is true. Throws std::runtime_error past kMaxPalette keys and
  // std::logic_error when `add` is false and the key is new.
  std::uint32_t index(const PaletteKey& key, bool add);
  // The same for a key with no pole weights: (a, b, 0, 0, 0, 0).
  std::uint32_t index(float a, float b, bool add) { return index(PaletteKey{a, b}, add); }
  // The (ca, cb) pairs in index order.
  const std::vector<std::array<float, 2>>& pairs() const { return pairs_; }
  // The d_p of each entry in index order.
  const std::vector<std::array<float, core::kMaxPoles>>& poleWeights() const { return d_; }

private:
  std::map<PaletteKey, std::uint32_t> map_;
  std::vector<std::array<float, 2>> pairs_;
  std::vector<std::array<float, core::kMaxPoles>> d_;
  PaletteKey lastKey_{};
  std::uint32_t lastIndex_ = 0;
  bool haveLast_ = false;
};

// Packs each node's three edge materials into `mat` (layout.nodes words: x index | y << 8 | z << 16, plus bit
// kDispersiveBit + c on a dispersive component-c edge) and returns the (ca, cb) of each palette entry,
// numbered X, then Y, then Z by first appearance. A dispersive edge's entry also carries its d_p (the key is
// PaletteKey), returned in `poleWeights` (one per entry, all 0 for a constant run) when it is not null. Two
// passes, so `mat` is only written, never read: on a discrete GPU the staging copy is uncached and a
// read-modify-write per axis cost 26 s of a 92 s setup (docs/lessons.md 47). Throws std::runtime_error past
// kMaxPalette entries, and std::logic_error for a dispersive run without `poleWeights` (a caller without a
// dispersive kernel must never run the marked words; both GPU back ends pass it since 2026-12-26).
std::vector<std::array<float, 2>>
packMaterials(const fdtd::Solver<float>& s, std::span<std::uint32_t> mat,
              std::vector<std::array<float, core::kMaxPoles>>* poleWeights = nullptr);

// Writes the dispersion table (layout.dispCoefFloats floats; the layout above kDispHeader) of the dispersive
// run `s` from the entries' d_p that packMaterials returned. Throws std::invalid_argument when `s` is not
// dispersive, `coef` has another size or there are more entries than kMaxPalette.
void writeDispersion(const fdtd::Solver<float>& s,
                     std::span<const std::array<float, core::kMaxPoles>> poleWeights, std::span<float> coef);

// Storage buffers one stage of the step kernel binds: 11 (fields, materials, tables, palette, psi, ports),
// 13 with the wideband dielectric's table and pole state.
std::uint32_t stepStorageBuffers(bool dispersive);
// Throws std::runtime_error naming both numbers when a device's maxPerStageDescriptorStorageBuffers
// (`deviceLimit`) is below stepStorageBuffers(dispersive); for a wideband run the message says how to run it
// (the CPU, or the constant model). Vulkan guarantees only 4.
void requireStorageBuffers(std::uint32_t deviceLimit, bool dispersive);

// Writes the spacing and CPML tables into `tables` (layout.tableFloats floats) and returns the step
// parameters that point at them (phase H, the port count and kMaxStepsPerSubmit filled in).
StepParams writeTables(const fdtd::Solver<float>& s, const Layout& layout, std::span<float> tables);

// Writes the ports buffer's port table into `words` (layout.portWords floats; everything else zero) and
// returns each port's edge length in metres (E times it is the port voltage).
std::vector<double> writePortTable(const fdtd::Solver<float>& s, std::span<float> words);

// The dispatch order of one leapfrog step: H, E (each with the CPML terms folded in when `fold`; otherwise
// the three CPML phases follow each), then PORTS and COUNTER when there are ports.
std::vector<StepParams> stepSequence(const StepParams& base, bool fold, std::size_t pml, std::size_t ports);

// How many elements one phase covers (one invocation each): the nodes for H and E, the CPML slab of an axis,
// the ports, one for the counter.
std::uint64_t phaseElements(const StepParams& phase, const Layout& layout);

// Before a submission of `chunk` steps: zeroes the device step counter and fills the waveform table with each
// recorded port's source voltage at (stepsDone + s + 0.5) dt, appending it to that port's `portVs`; a passive
// load (record false) gets 0 and no history.
void writeWaveform(const std::vector<fdtd::LumpedPort>& ports, std::uint64_t stepsDone, double dt,
                   std::uint32_t chunk, std::span<float> words, std::vector<std::vector<double>>& portVs);

// After a submission of `chunk` steps: appends each recorded port's logged E times its edge length to
// `portV`.
void readPortLog(const std::vector<fdtd::LumpedPort>& ports, std::uint32_t chunk,
                 std::span<const float> words, std::span<const double> portDl,
                 std::vector<std::vector<double>>& portV);

// A phasor list's channel words for the accumulator: (field id 0..5 = ex ey ez hx hy hz, node) per channel.
// Throws std::out_of_range for a node outside a grid of `nodes` nodes.
std::vector<std::uint32_t> phasorListWords(const std::vector<fdtd::PhasorChannel>& channels,
                                           std::size_t nodes);

// One sample's trig table: trig[2 (kind N + k)] = (cos, sin)(2 pi f_k t) * weight, kind 0 for E at
// t = stepsDone dt and 1 for H at t - dt/2 (computed in double, stored as float; `trig` holds 4 N floats).
void phasorTrig(std::span<const double> frequencies, std::uint64_t stepsDone, double dt, double weight,
                std::span<float> trig);

// The "GPUS" checkpoint format (version 4): a header, then the six fields and psi, then, for a wideband run
// only (layout.dispStateFloats > 0), the pole state S (each back end writes those from its own buffers), then
// the port state and the histories below.
void writeStateHeader(core::ByteWriter& w, const Layout& layout, std::uint64_t stepsDone);
// Reads and checks the header against `layout`; returns the step count. Throws std::runtime_error naming
// what differs (format and version, grid size, port count, CPML layers, the pole state of the dielectric
// model).
std::uint64_t readStateHeader(core::ByteReader& r, const Layout& layout);
// Each port's inductor current and previous E, from the ports buffer `words`.
void writePortState(core::ByteWriter& w, std::size_t portCount, std::span<const float> words);
// Reads what writePortState wrote back into the port entries of `words` (the rest is left alone); the reader
// throws if the bytes run out.
void readPortState(core::ByteReader& r, std::size_t portCount, std::span<float> words);
// The recorded ports' voltage and source histories.
void writeHistories(core::ByteWriter& w, const std::vector<fdtd::LumpedPort>& ports,
                    const std::vector<std::vector<double>>& portV,
                    const std::vector<std::vector<double>>& portVs);
// Reads what writeHistories wrote into the recorded ports' entries of `portV` and `portVs`; each must hold
// `steps` values, else the reader throws (core::ByteReader::getArray).
void readHistories(core::ByteReader& r, const std::vector<fdtd::LumpedPort>& ports, std::uint64_t steps,
                   std::vector<std::vector<double>>& portV, std::vector<std::vector<double>>& portVs);

} // namespace fdtd_gpu
