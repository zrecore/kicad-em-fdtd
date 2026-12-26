// The field data a run records for the 3D and slice views, the surface current, the power flow and the far
// field: the display layout, the phasor accumulators that fill during the solve, the far-field transform
// after it, and the saved form (run_store). Shared by the window (apps/emfdtd/ui.cpp) and by the headless
// command line with --keep-fields (apps/emfdtd/main.cpp), so both write the same files. docs/ux.md, "Saved
// runs".
#pragma once
#include <cstdint>
#include <filesystem>
#include <functional>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

#include "app/far_record.hpp"
#include "app/phasor_feed.hpp"
#include "app/prepare.hpp"
#include "app/run_store.hpp"
#include "board/snapshot.hpp"
#include "fdtd/ntff.hpp"
#include "fdtd/surface_current.hpp"
#include "sim/simulation.hpp"
#include "viz/phasor.hpp"
#include "viz/slice.hpp"
#include "viz/volume.hpp"

namespace app {

struct FieldRecorder {
  // The display layout (see layout()); the window reads these to draw.
  viz::Plane plane{};
  viz::DisplayVolume dv;
  fdtd::Axis fieldAxis = fdtd::Z;
  std::size_t kTop = 0, kBottom = 0; // the outer copper plane nodes
  std::vector<double> frequencies;   // the animation frequencies across the sweep
  fdtd::SurfaceCurrentList currentList;
  fdtd::NtffPlan ntffPlan;
  std::vector<double> ntffFreqs;
  std::string ntffNote;   // why there is no far field, or empty
  std::string farWarning; // the |S11| minimum is far from every recorded frequency (farFieldWarning)
  std::vector<std::string> farNotes; // what the choice of far-field frequencies left out or replaced
  bool hasNtff = false;
  // The mode needs the S11 of a finished solve (resonance, record): ntffFreqs is empty until resolveFar() or,
  // for record, until computeFar().
  bool farPending = false;

  // The accumulators; null until allocate() (and for a quantity the board does not have).
  std::unique_ptr<viz::PhasorAccumulator> phasors, volPhasors, currentH, poyntingH, ntffAcc;
  std::vector<FarResult> farResults;

  void reset();
  // Display plane, volume box, current list and far-field box for the prepared model. No big allocation.
  void layout(const board::Snapshot& snap, const Prepared& prepared);
  // The same layout without the two lists that grow with the board, the current list and the far-field plan:
  // only their channel counts (a size estimate, which built both cost a large board's dry run seconds and a
  // gigabyte: out/efficiency-audit-20261225, finding 3). savedBytes(), recordBound(), recordStepLimit() and
  // recordRefusal() answer as after layout(); allocate(), resolveFar() and startRecord() throw
  // std::logic_error.
  void layoutSizes(const board::Snapshot& snap, const Prepared& prepared);
  // Bytes saved/loaded files take for the current layout (the .f16 files and the far-field table).
  std::uint64_t savedBytes() const;
  // For the mode "resonance": the frequencies from the first solve's S11, before allocate() and attach() of
  // the second.
  void resolveFar(const Prepared& prepared, const fdtd::SParam1& s11);
  // For the mode "record": the file the box fields go to, before attach(). Throws SettingsError when one
  // and a half times the run's estimated length would not fit into far_field_max_mb.
  void startRecord(const Prepared& prepared, const std::filesystem::path& fieldsDir);
  bool recording() const { return farRecord_ != nullptr; }
  void dropRecording() { farRecord_.reset(); } // deletes an unfinished file
  std::uint64_t recordBound(const Prepared& prepared, std::size_t steps) const;
  // A recorded run must not go on for longer than this: the recording would outgrow far_field_max_mb.
  std::size_t recordStepLimit(const Prepared& prepared) const;
  // Applies that to a run's options, if this run records (after startRecord).
  void capRun(sim::RunOptions& opt, const Prepared& prepared) const;
  // Why the recording cannot be made within far_field_max_mb; empty if it can.
  std::string recordRefusal(const Prepared& prepared) const;
  // Creates the accumulators for the layout.
  void allocate();
  // Adds the feeds to opt.onSample/onFinish (earlier callbacks still run first). `refreshed` runs whenever
  // a viewer copy was refreshed. The feeds are owned here and must outlive the run.
  void attach(sim::RunOptions& opt, const fdtd::Grid& g, std::mutex& mu,
              const std::function<void()>& refreshed);
  // After the solve: the far-field figures from the box phasors (needs the S11 and the source). The caller
  // stores them in `farResults` (under its own lock if a viewer reads them).
  std::vector<FarResult> computeFar(const sim::RunResult& r, double impedanceOhm, int nTheta = 36,
                                    int nPhi = 72);
  // fields/ in the run folder; throws on a write error.
  void save(const std::filesystem::path& runDir) const;

private:
  // layout() with the lists (`lists`) or with their counts only (layoutSizes).
  void layoutWith(const board::Snapshot& snap, const Prepared& prepared, bool lists);
  // Throws std::logic_error naming `what` when the recorder was laid out by layoutSizes.
  void requireLists(const char* what) const;

  std::size_t currentChannels_ = 0, ntffChannels_ = 0; // the lists' sizes, also after layoutSizes
  bool sizesOnly_ = false;
  std::vector<std::unique_ptr<PhasorFeed>> feeds_;
  std::unique_ptr<PhasorFeed> farFeed_;
  std::unique_ptr<FarRecorder> farRecord_;
  std::filesystem::path recordFile_;
  std::size_t stepsSeen_ = 0;
  FarFieldRequest request_;
  std::array<double, 2> band_{}, sweep_{}, excitation_{};
};

// The saved-fields size a dry run can report: layout only, no accumulators.
std::uint64_t estimateFieldBytes(const board::Snapshot& snap, const Prepared& prepared);

} // namespace app
