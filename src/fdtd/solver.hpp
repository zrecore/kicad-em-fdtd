// CPU reference FDTD solver: PEC outer walls, per-cell materials (permittivity, conductivity, PEC).
// Templated on the field scalar: double for analytic validation, float to compare against the GPU kernels.
//
// Time convention: after n steps time() = n*dt is the time of E; H is at (n - 1/2)*dt. energy() mixes the
// two, which gives a small bounded wobble but is exact enough to tell stable from unstable.
#pragma once
#include <array>
#include <cstdint>
#include <functional>
#include <span>
#include <stdexcept>
#include <unordered_map>
#include <vector>

#include "core/bytes.hpp"
#include "core/dispersion.hpp"
#include "fdtd/grid.hpp"

namespace fdtd {

struct SoftSource { // adds waveform(t) to one E component at one interior sample each step
  Axis component;
  std::size_t i, j, k;
  std::function<double(double)> waveform;
};

// A tangential E edge forced to zero (zero-thickness PEC sheet or via barrel), by axis and node index.
struct PecEdge {
  Axis axis;
  std::size_t node;
};

// Lumped resistive port across one E edge: a series voltage source `voltage(t)` and resistance R, i.e. the
// edge carries the current density (Vs - E*dl) / (R*dA) (3D lumped-element formulation [7] in docs/PLAN.md).
struct LumpedPort {
  std::size_t i, j, k; // the E sample it spans (interior, like a SoftSource)
  Axis component;
  double resistance; // ohm; infinity: no conductance (a pure capacitor)
  std::function<double(double)> voltage;
  double capacitance = 0; // farad across this edge, added as permittivity C dl / area (a lumped capacitor)
  double inductance = 0;  // henry across this edge, in parallel with R and C; 0: none (a lumped inductor)
  bool record = true; // false: a passive load (its source is zero): the GPU path keeps no per-step voltage
                      // history for it (that grew with load edges x steps, into the checkpoint too)
};

// Convolution PML on all six walls (kappa = 1, polynomial sigma, linearly falling alpha) [4][5].
struct CpmlSpec {
  std::size_t cells = 8;
  double order = 3;
  double reflectionTarget = 1e-6; // theoretical normal-incidence reflection, sets sigma_max
  double alphaMax = 0.05;         // S/m, complex-frequency shift at the inner PML face
};

struct Material {
  double epsR = 1.0;
  double sigma = 0.0; // S/m
  bool pec = false;   // perfect conductor: tangential E on any edge touching this cell is zero
  // The wideband dielectric model's Debye weights, one per pole of the run (Solver::setPoles): eps(f) = epsR
  // + sigma / (j w eps0) + sum_p deltaEps_p / (1 + j f / f_p). All zero (the default): a plain dielectric.
  std::array<double, core::kMaxPoles> deltaEps{};
};

// A box of grid nodes: lo is its first node on each axis, size its node count per axis (0: empty).
struct NodeBox {
  std::array<std::size_t, 3> lo{}, size{};
  // Nodes in the box.
  std::size_t nodes() const { return size[0] * size[1] * size[2]; }
  // True if node (i, j, k) is inside.
  bool contains(std::size_t i, std::size_t j, std::size_t k) const {
    return i - lo[0] < size[0] && j - lo[1] < size[1] && k - lo[2] < size[2]; // unsigned: below lo wraps
  }
  // The index of node (i, j, k) inside the box, x fastest; only for a node it contains.
  std::size_t local(std::size_t i, std::size_t j, std::size_t k) const {
    return (i - lo[0]) + size[0] * ((j - lo[1]) + size[1] * (k - lo[2]));
  }
  bool operator==(const NodeBox&) const = default;
};

// The smallest node box holding every E edge that touches a cell of a dispersive material (one with a
// deltaEps above 0 that is not PEC): its cells [lo, hi] on each axis as nodes [lo, hi + 1]. Empty if there is
// none.
NodeBox dispersiveBox(const Grid& grid, std::span<const Material> table,
                      std::span<const std::uint8_t> cellMaterial);

enum class Kind { E, H };

template <class T> class Solver {
public:
  // dt = courant * maxStableDt(grid), unless dtOverride > 0 (used to test instability).
  Solver(const Grid& grid, double courant, double dtOverride = 0.0);

  // table[id] describes a material; cellMaterial has one id per cell (grid.cellIndex order). This,
  // forcePecEdges and the constructor only mark the update coefficients out of date: they are built once, by
  // the first reader (ca(), cb(), step(), materialize()). Built after each call, a solver set up the usual
  // way (vacuum, materials, PEC edges) made them three times: 65 of the 67 s setup of an 89 M-cell run on the
  // PC (out/prof-20261213/NOTES.md).
  // Throws std::invalid_argument if a material has a negative or non-finite deltaEps, or a weight beyond the
  // run's pole count (setPoles).
  void setMaterials(std::vector<Material> table, std::vector<std::uint8_t> cellMaterial);
  // The run's Debye pole frequencies (Hz, at most core::kMaxPoles), shared by every material (the wideband
  // dielectric model; empty, the default: no poles, today's update everywhere). Marks the coefficients out of
  // date like setMaterials. Throws std::invalid_argument past core::kMaxPoles values, on a non-positive or
  // non-finite one, or when a material has a weight beyond the new count.
  void setPoles(std::vector<double> poleHz);
  // True when the run has poles and at least one cell of a material with pole weights: step() then runs the
  // dispersive E update (the S-form auxiliary equation, docs/PLAN.md "Defaults and editable attributes");
  // false: the E update every earlier build ran, unchanged.
  bool dispersive() const { return dispersive_; }
  const std::vector<double>& dispersionPoles() const { return poles_; }
  // Pole p's step constants as the update uses them: g_p = 2 h_p / (1 + h_p) and c_p = g_p / dt (1/s), each
  // computed in double and cast to T once (setPoles); 0 past the pole count. The GPU back ends upload these
  // exact values, so their pole update rounds as this one does.
  T dispersionG(std::size_t pole) const { return dispG_.at(pole); }
  // c_p of pole p (see dispersionG).
  T dispersionC(std::size_t pole) const { return dispC_.at(pole); }
  // The node box holding every dispersive edge (empty when not dispersive); the pole state lives on it.
  const NodeBox& dispersionBox() const { return box_; }
  void addSource(SoftSource s);
  void forcePecEdges(std::vector<PecEdge> edges); // survive setMaterials
  void addLumpedPort(LumpedPort p);               // port indices follow the order of addition
  // The 12 psi arrays are allocated by the first step() or restoreState(), not here: a GPU run never steps
  // this solver, and they are 48 bytes per node (out/host-mem-20261213). The six field arrays are allocated
  // the same way, on the first read or write of a field (they start at zero, which a GPU run fills itself).
  void enableCpml(const CpmlSpec& spec);
  void step(); // one leapfrog step: H, then E, then sources

  // Frees the node-sized arrays (fields, coefficients, CPML psi, the material copy) once another engine holds
  // the run (GpuEngine calls it after uploading): a GPU run kept them for nothing, 96 bytes per node with
  // CPML. Afterwards step(), field(), mutableField(), ca(), cb(), e(), saveState() and restoreState() throw
  // std::logic_error; dt(), time(), grid(), ports(), portArea(), invCell(), invDual() and the CPML tables
  // still answer.
  void releaseHostState();
  bool released() const { return released_; }
  // Frees only the update coefficients and the material copy (ca, cb, cellMaterial, the PEC edges): the GPU
  // setup calls it once it has packed them, before it allocates its field buffers, so both are never held at
  // once. The fields stay readable; step() and the coefficient accessors throw std::logic_error afterwards.
  void releaseCoefficients();
  // Allocates the fields and the CPML arrays now (the CPU engine calls it, so it never allocates mid-run).
  void materialize() {
    requireStorage();
    ensureFields();
    ensurePsi();
    ensureDispersionState();
    if (!coefficientsReleased_)
      ensureCoefficients();
  }
  // True once the field arrays exist (something read, wrote or stepped them); false: all six are zero.
  bool hasFields() const { return !e_[0].empty(); }
  // Bytes held in the solver's arrays and lists (capacities; the port map counted by element only).
  std::size_t hostBytes() const;

  double dt() const { return dt_; }
  double time() const { return time_; }
  const Grid& grid() const { return grid_; }
  // Field energy (J) with vacuum permittivity weights; the energy stored in a dispersive run's polarization
  // is left out (only tests use this, to tell stable from unstable).
  double energy() const;
  // Last step's port quantities: source voltage and current through the resistor (positive = out of the
  // source).
  double portSourceVoltage(std::size_t port) const { return portState_[port].vs; }
  double portCurrent(std::size_t port) const { return portState_[port].current; }
  double inductorCurrent(std::size_t port) const { return portState_[port].inductorCurrent; } // A, at n - 1/2
  std::span<const T> field(Kind kind, Axis component) const; // node-sized, see grid.hpp
  std::span<T> mutableField(Kind kind, Axis component) {     // for initial conditions
    requireStorage();
    ensureFields();
    return kind == Kind::E ? std::span<T>(e_[component]) : std::span<T>(h_[component]);
  }
  // Update coefficients and spacing tables, shared with the GPU backend (E = ca*E + cb*curl(H)).
  std::span<const T> ca(Axis a) const {
    requireCoefficients();
    ensureCoefficients();
    return ca_[a];
  }
  std::span<const T> cb(Axis a) const {
    requireCoefficients();
    ensureCoefficients();
    return cb_[a];
  }
  // On a dispersive edge ca is the dispersive update's ca' (it folds the b E part of the polarization) and
  // the full update is E = ca' E + cb (curl H + sum_p c_p S_p): see dispersionD and dispersiveEdges. The
  // dispersive edges of one component over dispersionBox() (x fastest): 1 where the edge has pole weight.
  std::span<const std::uint8_t> dispersiveEdges(Axis a) const {
    requireCoefficients();
    ensureCoefficients();
    return dispFlag_[a];
  }
  // d_p = b_p (2 - g_p) of every edge of one component over dispersionBox() (F/m; 0 off the dispersive
  // edges), the S update's weight of the old E: S_p += d_p E - g_p S_p.
  std::span<const T> dispersionD(Axis a, std::size_t pole) const {
    requireCoefficients();
    ensureCoefficients();
    return dispD_[a][pole];
  }
  std::span<const T> invCell(Axis a) const { return invCell_[a]; }
  std::span<const T> invDual(Axis a) const { return invDual_[a]; }
  // CPML state shared with the GPU backend: layer count (0 = off) and recursive-convolution coefficients.
  std::size_t cpmlCells() const { return cpml_ ? cpmlCells_ : 0; }
  std::span<const T> cpmlBH(Axis a) const { return bH_[a]; }
  std::span<const T> cpmlAH(Axis a) const { return aH_[a]; }
  std::span<const T> cpmlBE(Axis a) const { return bE_[a]; }
  std::span<const T> cpmlAE(Axis a) const { return aE_[a]; }
  const std::vector<LumpedPort>& ports() const { return ports_; }
  // The run state a checkpoint needs: time, the six field arrays, the CPML psi arrays, the pole state S of a
  // dispersive run and the lumped-port states. Everything else is rebuilt from the same model and options.
  // restoreState throws std::runtime_error if the bytes were written by another format version or a solver of
  // another size or shape (node count, port count, CPML presence, pole count and dispersion box).
  void saveState(core::ByteWriter& w) const;
  void restoreState(core::ByteReader& r);
  // Transverse dual area dA and edge length dl of a port, for the GPU port kernel.
  double portArea(const LumpedPort& p) const;
  T e(Axis component, std::size_t i, std::size_t j, std::size_t k) const {
    requireStorage();
    ensureFields();
    return e_[component][grid_.nodeIndex(i, j, k)];
  }

private:
  // Throws std::logic_error once releaseHostState() gave the arrays back (a late reader is a bug, not a
  // zero).
  void requireStorage() const {
    if (released_)
      throw std::logic_error("the solver's arrays were released: another engine holds this run");
  }
  // Throws std::logic_error once the coefficients are gone (releaseCoefficients or releaseHostState).
  void requireCoefficients() const {
    requireStorage();
    if (coefficientsReleased_)
      throw std::logic_error("the solver's update coefficients were released: the GPU holds this run");
  }
  // Allocate (zero) the six field arrays, or the 12 CPML psi arrays if CPML is on, when they do not exist
  // yet. const because a read of a never-written field is a read of zeros: the arrays are mutable for this.
  void ensureFields() const;
  void ensurePsi() const; // the same for the CPML psi arrays
  // The same for the pole state S of a dispersive run (3 components x N poles, box-sized); nothing otherwise.
  void ensureDispersionState() const;
  // Throws std::invalid_argument if a material of `table` has a negative or non-finite deltaEps, or a weight
  // at or beyond `poleCount`.
  static void checkPoleWeights(const std::vector<Material>& table, std::size_t poleCount);
  // Recomputes the dispersion box and dispersive_ after setMaterials or setPoles (no cell scan without poles)
  // and drops the pole state, which belongs to the old box.
  void refreshDispersion();
  // Builds the update coefficients if a change since the last build left them out of date (const like
  // ensureFields: the coefficient arrays are mutable for this).
  void ensureCoefficients() const {
    if (coefficientsStale_) {
      buildCoefficients();
      coefficientsStale_ = false;
    }
  }
  // Every edge: from the materials alone, then each port's edge again with its parts, then the forced PEC
  // edges zeroed. No per-edge lookup in the bulk pass: under MSVC, building the PEC hash set and looking
  // every edge up in it made one pass 41 s instead of 12 s on 89 M cells (out/prof-20261213/NOTES.md).
  void buildCoefficients() const;

  struct PortState {
    double vs = 0, current = 0;
    double inductorCurrent = 0; // I_L at n - 1/2: the inductor's state (docs/PLAN.md, References [29])
  };
  // One edge's update coefficients from the materials around it, the lumped parts on it and the PEC override.
  // A part changes only its own edge, so addLumpedPort calls this once instead of rebuilding every
  // coefficient.
  void setEdgeCoefficients(Axis a, std::size_t i, std::size_t j, std::size_t k) const;
  // The arithmetic of one edge (node index n) from its materials and, if `withPorts`, its lumped parts; the
  // PEC override is the caller's. One function for both callers, so both round the same way. Dispersive =
  // false (every run without poles) is the build every earlier version ran, expression for expression; with
  // true an edge whose averaged pole weights are all 0 still takes those two lines, and an edge with weight
  // takes the dispersive update's coefficients (dispersiveCoefficients).
  template <bool Dispersive>
  void edgeCoefficients(Axis a, std::size_t i, std::size_t j, std::size_t k, std::size_t n,
                        bool withPorts) const;
  // ca', cb and d_p of a dispersive edge from its averaged eps (F/m, ports included), sigma (S/m, ports
  // included) and pole weights (the plan's section 3): b_p = eps0 deltaEps_p h_p / (1 + h_p), B = sum b_p,
  // D = eps + B + sigma dt / 2, cb = dt / D, ca' = (eps - B - sigma dt / 2 + sum g_p b_p) / D, d_p = b_p (2 -
  // g_p).
  void dispersiveCoefficients(Axis a, std::size_t n, std::size_t local, double eps, double sigma,
                              const std::array<double, core::kMaxPoles>& deltaEps) const;
  // Marks edge (axis, node i, j, k) not dispersive (flag and d to 0) if it lies in the box: a PEC override or
  // a rebuild of an edge that lost its weight.
  void clearDispersiveEdge(Axis a, std::size_t i, std::size_t j, std::size_t k) const;
  // The E update of every earlier build: three plane-parallel loops, E = ca E + cb curl H. step() runs it
  // when the run is not dispersive.
  void updateE();
  // The same loops with the S-form pole terms on the dispersive edges (E = ca' E + cb (curl H + sum_p c_p
  // S_p), then S_p += d_p E_old - g_p S_p); every other edge as in updateE. Each plane writes only its own E
  // and S.
  void updateEDispersive();
  // True if (axis, node) is a forced PEC edge (binary search in the sorted keys).
  bool forcedPec(std::uint64_t key) const;
  static std::uint64_t edgeKey(Axis a, std::size_t node) { return static_cast<std::uint64_t>(node) * 3 + a; }
  void checkInteriorSample(Axis component, std::size_t i, std::size_t j, std::size_t k) const;
  void applyCpmlH();
  void applyCpmlE();
  std::size_t portNode(const LumpedPort& p) const { return grid_.nodeIndex(p.i, p.j, p.k); }

  Grid grid_;
  double dt_, time_ = 0.0;
  std::vector<Material> table_;
  std::vector<std::uint8_t> cellMaterial_;
  std::vector<LumpedPort> ports_;
  std::vector<PecEdge> pecEdges_;
  std::unordered_map<std::uint64_t, std::vector<std::size_t>>
      portsAt_;                        // edgeKey -> indices into ports_ (in order of addition)
  std::vector<std::uint64_t> pecKeys_; // edgeKey of every forced PEC edge, sorted
  std::vector<PortState> portState_;
  std::vector<T> portEOld_; // port edge E before the step's update
  bool cpml_ = false, released_ = false, coefficientsReleased_ = false;
  mutable bool coefficientsStale_ = true; // ca_ and cb_ do not reflect the latest change (or do not exist)
  std::size_t cpmlCells_ = 0;
  // CPML: per axis and index, recursive-convolution coefficients at cell centres (H) and nodes (E), plus the
  // 12 psi arrays (H: Hxy Hxz Hyz Hyx Hzx Hzy; E: Exy Exz Eyz Eyx Ezx Ezy, named by field and derivative
  // axis).
  std::array<std::vector<T>, 3> bH_, aH_, bE_, aE_;
  mutable std::array<std::vector<T>, 12> psi_;
  mutable std::array<std::vector<T>, 3> e_, h_;
  mutable std::array<std::vector<T>, 3> ca_, cb_; // per E sample: E = ca*E + cb*curl(H)
  // 1/cell size and 1/dual size per axis and node, computed once (the GPU kernels use the same tables).
  std::array<std::vector<T>, 3> invCell_, invDual_;
  std::vector<SoftSource> sources_;
  // The wideband dielectric (setPoles): the poles, each pole's step constants (double) and, as T, g_p and
  // c_p = g_p / dt; the box of dispersive edges; per component the edge flags and d_p over the box
  // (coefficients, freed with them) and the pole state S_p over the box (allocated like psi).
  std::vector<double> poles_;
  std::vector<core::PoleStep> poleSteps_;
  std::array<T, core::kMaxPoles> dispG_{}, dispC_{};
  NodeBox box_;
  bool dispersive_ = false;
  mutable std::array<std::vector<std::uint8_t>, 3> dispFlag_;
  mutable std::array<std::array<std::vector<T>, core::kMaxPoles>, 3> dispD_, dispS_;
};

} // namespace fdtd
