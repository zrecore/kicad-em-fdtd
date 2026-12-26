#include "app/field_recorder.hpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <complex>
#include <stdexcept>
#include <string>

#include "fdtd/impedance.hpp"
#include "fdtd/sparam.hpp"

namespace app {

void FieldRecorder::reset() {
  phasors.reset();
  volPhasors.reset();
  currentH.reset();
  poyntingH.reset();
  ntffAcc.reset();
  farResults.clear();
  feeds_.clear();
  farFeed_.reset();
  currentList = {};
  ntffNote.clear();
  ntffFreqs.clear();
  farNotes.clear();
  farWarning.clear();
  farPending = false;
  farRecord_.reset();
  recordFile_.clear();
  stepsSeen_ = 0;
  hasNtff = false;
  currentChannels_ = ntffChannels_ = 0;
  sizesOnly_ = false;
}

void FieldRecorder::layout(const board::Snapshot& snap, const Prepared& prepared) {
  layoutWith(snap, prepared, true);
}

void FieldRecorder::layoutSizes(const board::Snapshot& snap, const Prepared& prepared) {
  layoutWith(snap, prepared, false);
}

void FieldRecorder::requireLists(const char* what) const {
  if (sizesOnly_)
    throw std::logic_error(std::string("FieldRecorder::") + what + " after layoutSizes()");
}

void FieldRecorder::layoutWith(const board::Snapshot& snap, const Prepared& prepared, bool lists) {
  reset();
  sizesOnly_ = !lists;
  const fdtd::Grid& g = prepared.model.grid;
  const auto& m = prepared.model;
  // Ez on a plane mid-way between the outer copper layers, at 25 frequencies across the sweep.
  kTop = 0;
  kBottom = g.nodes(fdtd::Z);
  for (std::size_t i = 0; i < snap.stackup.size(); ++i)
    if (snap.stackup[i].copper) {
      kTop = std::max(kTop, m.copperPlaneNode[i]);
      kBottom = std::min(kBottom, m.copperPlaneNode[i]);
    }
  plane = viz::makePlane(g, fdtd::Z, (kTop + kBottom) / 2);
  const auto& sweep = prepared.plan.sweepHz;
  frequencies.assign(std::max<std::size_t>(2, prepared.plan.animationFrequencies), 0.0);
  for (std::size_t i = 0; i < frequencies.size(); ++i)
    frequencies[i] = sweep[0] + (sweep[1] - sweep[0]) * static_cast<double>(i) / (frequencies.size() - 1);
  fieldAxis = prepared.plan.fieldComponent == "ex"   ? fdtd::X
              : prepared.plan.fieldComponent == "ey" ? fdtd::Y
                                                     : fdtd::Z;
  // the volume covers the board and a margin around it: 30 % sideways, and as far up and down
  double bx0 = 1e9, bx1 = -1e9, by0 = 1e9, by1 = -1e9;
  for (const auto& pt : snap.outline) {
    bx0 = std::min(bx0, pt.x - m.originX);
    bx1 = std::max(bx1, pt.x - m.originX);
    by0 = std::min(by0, pt.y - m.originY);
    by1 = std::max(by1, pt.y - m.originY);
  }
  const double side = std::max(bx1 - bx0, by1 - by0), zc = g.edge(fdtd::Z, (kTop + kBottom) / 2);
  viz::VolumeBox box;
  box.lo = {std::max(0.0, bx0 - 0.3 * side), std::max(0.0, by0 - 0.3 * side), std::max(0.0, zc - 0.4 * side)};
  box.hi = {std::min(g.length(fdtd::X), bx1 + 0.3 * side), std::min(g.length(fdtd::Y), by1 + 0.3 * side),
            std::min(g.length(fdtd::Z), zc + 0.4 * side)};
  dv = viz::makeDisplayVolume(g, prepared.plan.volumeResolution, box);
  if (lists) {
    currentList = fdtd::surfaceCurrentList(g, m.pecEdges);
    currentChannels_ = currentList.channels.size();
  } else {
    currentChannels_ = fdtd::surfaceCurrentChannelCount(g, m.pecEdges);
  }
  // Far field: a box in free space inside the absorbing layer, at the frequencies the plan asks for
  const std::size_t pml = prepared.plan.pmlCells + 2;
  std::array<std::size_t, 3> lo{}, hi{};
  bool ok = true;
  for (int a = 0; a < 3; ++a) {
    lo[static_cast<std::size_t>(a)] = pml;
    hi[static_cast<std::size_t>(a)] = g.nodes(static_cast<fdtd::Axis>(a)) - 1 - pml;
    ok = ok && hi[static_cast<std::size_t>(a)] > lo[static_cast<std::size_t>(a)] + 4;
  }
  // the box must clear the board and the dielectric: laterally the outline, vertically the copper planes
  if (ok)
    ok = g.edge(fdtd::X, lo[0]) < bx0 && g.edge(fdtd::X, hi[0]) > bx1 && g.edge(fdtd::Y, lo[1]) < by0 &&
         g.edge(fdtd::Y, hi[1]) > by1 && g.edge(fdtd::Z, lo[2]) < g.edge(fdtd::Z, kBottom) &&
         g.edge(fdtd::Z, hi[2]) > g.edge(fdtd::Z, kTop);
  if (!ok) {
    ntffNote = "No far field: the board fills the space inside the absorbing layer. Increase the air margin "
               "(Settings) to get one.";
    return;
  }
  if (lists) {
    ntffPlan = fdtd::makeNtffPlan(g, lo, hi);
    ntffChannels_ = ntffPlan.channels.size();
  } else {
    ntffChannels_ = fdtd::ntffChannelCount(lo, hi);
  }
  // kept, because resonance and record choose their frequencies later, when the plan is out of reach
  request_ = prepared.plan.farField;
  band_ = prepared.plan.bandHz;
  sweep_ = sweep;
  // a plan built by hand (the tests) has no excited band of its own: its sweep is what the source covers
  excitation_ = prepared.plan.excitationHz[1] > 0 ? prepared.plan.excitationHz : sweep;
  farPending = request_.needsS11();
  checkFarField(request_, band_, sweep_, excitation_);
  if (!farPending) {
    const FarFieldChoice choice = chooseFarField(request_, band_, sweep_, excitation_);
    ntffFreqs = choice.hz;
    farNotes = choice.notes;
  }
  hasNtff = true;
}

namespace {
// One saved file: magic, version, two counts, the frequencies, then per frequency a peak and re and im as
// half floats (run_archive.cpp savePhasors).
std::uint64_t fileBytes(std::size_t freqs, std::size_t voxels) {
  return 4 + 4 + 8 + 8 + 8ull * freqs + freqs * (4ull + 4ull * voxels);
}
} // namespace

std::uint64_t FieldRecorder::savedBytes() const {
  const std::size_t f = frequencies.size();
  std::uint64_t n =
      fileBytes(f, plane.nu * plane.nv) + fileBytes(f, dv.voxels()) + fileBytes(f, 6 * plane.nu * plane.nv);
  if (currentChannels_ != 0)
    n += fileBytes(f, currentChannels_);
  if (hasNtff) {
    // a mode that waits for the S11 records up to three dips and the user's list
    const std::size_t count = farPending ? 3 + request_.listHz.size() : ntffFreqs.size();
    if (request_.mode != "record") // the recording's size depends on the run: see recordBound()
      n += fileBytes(count, ntffChannels_);
    n += 120u * 1024 * count; // farfield.json: a 36 x 72 table as text per frequency
  }
  return n;
}

void FieldRecorder::allocate() {
  requireLists("allocate");
  phasors = std::make_unique<viz::PhasorAccumulator>(frequencies, plane.nu * plane.nv);
  volPhasors = std::make_unique<viz::PhasorAccumulator>(frequencies, dv.voxels());
  currentH = currentList.channels.empty()
                 ? nullptr
                 : std::make_unique<viz::PhasorAccumulator>(frequencies, currentList.channels.size());
  poyntingH = std::make_unique<viz::PhasorAccumulator>(frequencies, 6 * plane.nu * plane.nv);
  ntffAcc = hasNtff && !ntffFreqs.empty()
                ? std::make_unique<viz::PhasorAccumulator>(ntffFreqs, ntffPlan.channels.size())
                : nullptr;
}

void FieldRecorder::attach(sim::RunOptions& opt, const fdtd::Grid& g, std::mutex& mu,
                           const std::function<void()>& refreshed) {
  // Each accumulates on the backend (one phasor list each); the viewer's copies refresh about once a second
  // and at the end.
  auto at = [&](const std::array<std::size_t, 3>& idx) {
    return static_cast<std::uint32_t>(g.nodeIndex(idx[0], idx[1], idx[2]));
  };
  auto planeNode = [&](std::size_t a, std::size_t b) {
    std::array<std::size_t, 3> idx{};
    idx[plane.normal] = plane.index;
    idx[plane.u] = a;
    idx[plane.v] = b;
    return at(idx);
  };
  std::vector<fdtd::PhasorChannel> sliceChannels, volumeChannels, powerChannels;
  for (std::size_t b = 0; b < plane.nv; ++b)
    for (std::size_t a = 0; a < plane.nu; ++a) {
      const std::uint32_t node = planeNode(a, b);
      sliceChannels.push_back({fdtd::Kind::E, fieldAxis, node});
      for (fdtd::Kind kind : {fdtd::Kind::E, fdtd::Kind::H}) // E and H, all three components, at every node
        for (fdtd::Axis ax : {fdtd::X, fdtd::Y, fdtd::Z})
          powerChannels.push_back({kind, ax, node});
    }
  for (std::size_t k = 0; k < dv.dims[2]; ++k)
    for (std::size_t j = 0; j < dv.dims[1]; ++j)
      for (std::size_t i = 0; i < dv.dims[0]; ++i)
        volumeChannels.push_back(
            {fdtd::Kind::E, fieldAxis, at({dv.nodeOf[0][i], dv.nodeOf[1][j], dv.nodeOf[2][k]})});
  feeds_.clear();
  feeds_.push_back(std::make_unique<PhasorFeed>(*phasors, std::move(sliceChannels), frequencies));
  feeds_.push_back(std::make_unique<PhasorFeed>(*volPhasors, std::move(volumeChannels), frequencies));
  if (currentH)
    feeds_.push_back(std::make_unique<PhasorFeed>(*currentH, currentList.channels, frequencies));
  feeds_.push_back(std::make_unique<PhasorFeed>(*poyntingH, std::move(powerChannels), frequencies));
  farFeed_.reset();
  if (ntffAcc)
    farFeed_ = std::make_unique<PhasorFeed>(*ntffAcc, ntffPlan.channels, ntffFreqs);
  auto before = opt.onSample;
  const std::size_t every = opt.sampleEvery;
  opt.onSample = [this, before, &mu, refreshed, every](sim::Engine& eng, double t, double dtSample) {
    if (before)
      before(eng, t, dtSample);
    bool any = false;
    for (auto& f : feeds_)
      any = f->sample(eng, dtSample, mu) || any;
    if (farFeed_)
      any = farFeed_->sample(eng, dtSample, mu, 4.0) || any;
    if (farRecord_) { // counted here: the engine gives the time, and a step number from it would round
      stepsSeen_ += every;
      farRecord_->sample(eng, stepsSeen_);
    }
    if (any && refreshed)
      refreshed();
  };
  auto beforeFinish = opt.onFinish;
  opt.onFinish = [this, beforeFinish, &mu, refreshed](sim::Engine& eng) {
    if (beforeFinish)
      beforeFinish(eng);
    for (auto& f : feeds_)
      f->sync(eng, mu);
    if (farFeed_)
      farFeed_->sync(eng, mu);
    if (refreshed)
      refreshed();
  };
}

// Between the two solves of "resonance": turns the first solve's S11 into the frequencies of the second.
void FieldRecorder::resolveFar(const Prepared& prepared, const fdtd::SParam1& s11) {
  if (!hasNtff)
    return;
  requireLists("resolveFar");
  const FarFieldChoice choice = chooseFarField(prepared.plan.farField, band_, sweep_, excitation_, &s11);
  ntffFreqs = choice.hz;
  farNotes = choice.notes;
  farPending = false;
  // only this accumulator: a viewer may be reading the others
  ntffAcc = std::make_unique<viz::PhasorAccumulator>(ntffFreqs, ntffPlan.channels.size());
}

// The size of a recording of `steps` steps. The time step is computed as the solver computes it, so the
// interval shown by a dry run is the one the run uses.
std::uint64_t FieldRecorder::recordBound(const Prepared& prepared, std::size_t steps) const {
  if (!hasNtff) // no far-field box (no room, or none asked): nothing is recorded, and no band was kept
    return 0;
  const double dt = prepared.options.courant * fdtd::maxStableDt(prepared.model.grid);
  return recordBytes(ntffChannels_, steps, recordInterval(excitation_, dt, prepared.options.sampleEvery),
                     prepared.model.ports.empty() ? 0 : prepared.model.ports[0].parallel);
}

// The most steps whose recording stays within far_field_max_mb: the run's own limit if that does, else whole
// advances. A run that records nothing (another mode, or no room for the box) has only its own limit.
std::size_t FieldRecorder::recordStepLimit(const Prepared& prepared) const {
  const std::size_t limit = prepared.options.maxSteps;
  if (!hasNtff || request_.mode != "record" ||
      static_cast<double>(recordBound(prepared, limit)) <= request_.maxBytes)
    return limit;
  const std::size_t chunk = std::max<std::size_t>(1, prepared.options.sampleEvery);
  std::size_t low = 0, high = limit / chunk;
  while (low < high) { // the size only grows with the steps
    const std::size_t mid = (low + high + 1) / 2;
    if (static_cast<double>(recordBound(prepared, mid * chunk)) <= request_.maxBytes)
      low = mid;
    else
      high = mid - 1;
  }
  return low * chunk;
}

// Ends a run that records before its recording outgrows far_field_max_mb, and tells why it would end there.
// Does nothing to a run that does not record.
void FieldRecorder::capRun(sim::RunOptions& opt, const Prepared& prepared) const {
  const std::size_t limit = recording() ? recordStepLimit(prepared) : opt.maxSteps;
  if (limit >= opt.maxSteps)
    return;
  opt.maxSteps = limit;
  opt.maxStepsSetting = "far_field_max_mb";
}

// Why a run cannot be recorded within far_field_max_mb; empty if it can: the limit must hold one and a half
// times the run's estimated steps. What may follow after that ends the run (recordStepLimit), which then says
// so.
std::string FieldRecorder::recordRefusal(const Prepared& prepared) const {
  const std::size_t expected = estimate(prepared, true, 0).steps;
  const std::size_t wanted = std::min(prepared.options.maxSteps, expected + expected / 2);
  const std::size_t fits = recordStepLimit(prepared);
  if (!hasNtff || (fits > 0 && fits + prepared.options.sampleEvery > wanted))
    return {};
  return "the far-field recording would take about " +
         std::to_string(recordBound(prepared, expected) / 1000000) + " MB, too near to far_field_max_mb (" +
         std::to_string(static_cast<std::uint64_t>(request_.maxBytes / 1e6)) +
         "): raise that limit or record fewer frequencies instead (far_field_mode)";
}

// Refuses before the solve what could fill the disk after hours of it.
void FieldRecorder::startRecord(const Prepared& prepared, const std::filesystem::path& fieldsDir) {
  if (!hasNtff)
    return;
  requireLists("startRecord");
  if (const std::string why = recordRefusal(prepared); !why.empty())
    throw SettingsError(why);
  const double dt = prepared.options.courant * fdtd::maxStableDt(prepared.model.grid);
  recordFile_ = fieldsDir / "ntff_time.f16";
  farRecord_ = std::make_unique<FarRecorder>(recordFile_, ntffPlan,
                                             recordInterval(excitation_, dt, prepared.options.sampleEvery));
}

// After the solve. A recorded run closes its file first and then reads it back, so the numbers shown are the
// ones a later --far-field-at gives: a recording that cannot be read is found now and not next week.
std::vector<FarResult> FieldRecorder::computeFar(const sim::RunResult& r, double impedanceOhm, int nTheta,
                                                 int nPhi) {
  if (farRecord_) { // the recording is complete now: any frequency can be computed from it
    farRecord_->finish(r, impedanceOhm);
    farRecord_.reset();
    const FarFieldChoice choice = chooseFarField(request_, band_, sweep_, excitation_, &r.s);
    ntffFreqs = choice.hz;
    farNotes = choice.notes;
    farPending = false;
    return FarRecording(recordFile_).farField(ntffFreqs, nTheta, nPhi);
  }
  if (!ntffAcc)
    return {};
  return farFigures(
      ntffPlan, [&](std::size_t k, std::uint32_t ch) { return std::complex<double>(ntffAcc->phasor(k, ch)); },
      r, impedanceOhm, ntffFreqs, nTheta, nPhi);
}

void FieldRecorder::save(const std::filesystem::path& runDir) const {
  saveFields(runDir,
             {{"slice_e", phasors.get()},
              {"volume_e", volPhasors.get()},
              {"current_h", currentH.get()},
              {"power_eh", poyntingH.get()},
              {"ntff", ntffAcc.get()}},
             farResults);
}

std::uint64_t estimateFieldBytes(const board::Snapshot& snap, const Prepared& prepared) {
  FieldRecorder rec;
  rec.layoutSizes(snap, prepared);
  return rec.savedBytes();
}

} // namespace app
