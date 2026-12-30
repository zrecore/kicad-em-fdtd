#include "sim/simulation.hpp"

#include "sim/ring_down.hpp"

#include <algorithm>
#include <cmath>
#include <numbers>
#include <stdexcept>

namespace sim {
namespace {

class CpuEngine : public Engine {
public:
  explicit CpuEngine(fdtd::Solver<float>& s) : s_(s) {
    s_.materialize(); // the solver allocates its fields and CPML arrays lazily; the CPU run needs them all
                      // now
    for (const fdtd::LumpedPort& p : s.ports()) {
      const std::array<std::size_t, 3> idx{p.i, p.j, p.k};
      dl_.push_back(s.grid().cellSize(p.component, idx[p.component]));
    }
    series_.resize(dl_.size());
  }
  void advance(std::uint32_t steps) override {
    for (std::uint32_t n = 0; n < steps; ++n) {
      s_.step();
      for (std::size_t i = 0; i < dl_.size(); ++i) {
        const fdtd::LumpedPort& p = s_.ports()[i];
        series_[i].push_back(static_cast<double>(s_.e(p.component, p.i, p.j, p.k)) * dl_[i]);
      }
    }
  }
  const std::vector<double>& edgeVoltage(std::size_t edge) const override { return series_[edge]; }
  std::span<const float> field(fdtd::Kind kind, fdtd::Axis a) const override { return s_.field(kind, a); }
  double time() const override { return s_.time(); }
  std::size_t addPhasorList(std::vector<fdtd::PhasorChannel> channels,
                            std::vector<double> frequenciesHz) override {
    return bank_.add(std::move(channels), std::move(frequenciesHz));
  }
  void accumulate(std::size_t list, double weight) override {
    bank_.accumulate(
        list, weight, s_.time(), 0.5 * s_.dt(),
        [&](fdtd::Kind kind, fdtd::Axis a, std::uint32_t node) -> double { return s_.field(kind, a)[node]; });
  }
  std::complex<double> phasor(std::size_t list, std::size_t k, std::size_t c) const override {
    return bank_.phasor(list, k, c);
  }
  void copyPhasors(std::size_t list, std::span<float> re, std::span<float> im) const override {
    bank_.copy(list, re, im);
  }
  void saveState(core::ByteWriter& w) const override {
    if (!bank_.empty())
      throw std::runtime_error("checkpoints do not cover phasor lists (animation views)");
    s_.saveState(w);
    w.put<std::uint64_t>(series_.size());
    for (const auto& v : series_)
      w.putArray(v);
  }
  void restoreState(core::ByteReader& r) override {
    if (!bank_.empty())
      throw std::runtime_error("checkpoints do not cover phasor lists (animation views)");
    s_.restoreState(r);
    if (r.get<std::uint64_t>() != series_.size())
      throw core::StateMismatch("the checkpoint was written for another number of port edges");
    for (auto& v : series_)
      r.getArray(v);
  }
  bool runsDispersion() const override { return true; } // the solver's step() runs the pole update

private:
  fdtd::PhasorBank bank_;
  fdtd::Solver<float>& s_;
  std::vector<double> dl_;
  std::vector<std::vector<double>> series_;
};

// Voltage of every parallel strip after step n: the signed sum along the strip.
std::vector<double> stripVoltagesAt(const board::PortPlan& port, const Engine& e, std::size_t n) {
  std::vector<double> strip(port.parallel, 0.0);
  for (std::size_t i = 0; i < port.edges.size(); ++i)
    strip[port.edges[i].strip] += port.edges[i].sign * e.edgeVoltage(i)[n];
  return strip;
}

constexpr std::uint32_t kHostTag = 0x54'53'4F'48; // "HOST"
constexpr std::uint32_t kHostVersion =
    2; // 2: the stop rule of 2026-11-30 (a run begun under another is refused)

// What runOnePort itself holds between advances (the decay window and the port histories S11 comes from).
struct HostState {
  RunResult* r;
  double* peak;
  std::vector<double>* chunkMax;
};

void saveHost(core::ByteWriter& w, const HostState& h) {
  w.put(kHostTag);
  w.put(kHostVersion);
  w.put<std::uint64_t>(h.r->steps);
  w.put(h.r->progress);
  w.put(*h.peak);
  w.putArray(*h.chunkMax);
  w.putArray(h.r->portVoltage);
  w.putArray(h.r->portSource);
  w.put<std::uint64_t>(h.r->stripVoltage.size());
  for (const auto& v : h.r->stripVoltage)
    w.putArray(v);
}

void restoreHost(core::ByteReader& rd, const HostState& h, std::size_t chunk) {
  if (rd.get<std::uint32_t>() != kHostTag || rd.get<std::uint32_t>() != kHostVersion)
    throw core::StateMismatch("the checkpoint's run state has another format");
  const std::size_t steps = static_cast<std::size_t>(rd.get<std::uint64_t>());
  h.r->progress = rd.get<double>();
  *h.peak = rd.get<double>();
  rd.getArray(*h.chunkMax);
  rd.getArray(h.r->portVoltage, steps);
  rd.getArray(h.r->portSource, steps);
  if (rd.get<std::uint64_t>() != h.r->stripVoltage.size())
    throw core::StateMismatch("the checkpoint was written for another number of port strips");
  for (auto& v : h.r->stripVoltage)
    rd.getArray(v, steps);
  if (steps % chunk != 0 || h.chunkMax->size() != steps / chunk)
    throw core::StateMismatch("the checkpoint was written with another sample interval");
  h.r->steps = steps;
}

} // namespace

Checkpoint Checkpoint::inMemory() const {
  Checkpoint copy;
  copy.steps = steps;
  copy.host = host;
  if (writeEngine) {
    core::ByteWriter w;
    writeEngine(w);
    copy.engine = std::move(w.bytes());
  } else {
    copy.engine = engine;
  }
  return copy;
}

std::unique_ptr<Engine> makeCpuEngine(fdtd::Solver<float>& solver) {
  return std::make_unique<CpuEngine>(solver);
}

std::function<double(double)> bandPulse(double fMinHz, double fMaxHz) {
  const double f0 = 0.5 * (fMinHz + fMaxHz), bandwidth = fMaxHz - fMinHz;
  const double tau = 1.1 / bandwidth; // spectrum falls to ~5 % at the band edges
  const double t0 = 4.0 * tau;
  return [=](double t) {
    const double u = (t - t0) / tau;
    return std::exp(-u * u) * std::cos(2 * std::numbers::pi * f0 * (t - t0));
  };
}

fdtd::Solver<float> buildSolver(const board::Model& model, const RunOptions& opt,
                                std::function<double(double)> waveform) {
  fdtd::Solver<float> solver(model.grid, opt.courant);
  solver.setPoles(model.poleHz); // before the materials, whose pole weights it checks; empty: none
  solver.setMaterials(model.materials, model.cellMaterial);
  solver.forcePecEdges(model.pecEdges);
  if (opt.cpmlCells)
    solver.enableCpml({.cells = opt.cpmlCells});
  if (model.ports.empty() || model.ports.front().lumped) // lumped parts are loads, never the source
    throw std::invalid_argument("the model has no port to drive");
  for (std::size_t p = 0; p < model.ports.size(); ++p)
    for (const board::PortEdge& pe : model.ports[p].edges) {
      fdtd::LumpedPort lp = pe.edge;
      const double scale =
          p == 0 ? pe.sign * pe.share : 0.0; // only port 0 is driven; others are passive loads
      lp.voltage = [waveform, scale](double t) { return scale * waveform(t); };
      lp.record = p == 0; // the passive loads need no voltage history: only port 0's strips are read
      solver.addLumpedPort(std::move(lp));
    }
  return solver;
}

std::function<double(double)> excitationPulse(const RunOptions& opt) {
  return bandPulse(opt.excitationMinHz > 0 ? opt.excitationMinHz : opt.fMinHz,
                   opt.excitationMaxHz > 0 ? opt.excitationMaxHz : opt.fMaxHz);
}

std::vector<double> sweepFrequencies(const RunOptions& opt) {
  std::vector<double> freqs(opt.points);
  for (std::size_t i = 0; i < opt.points; ++i)
    freqs[i] =
        opt.fMinHz + (opt.fMaxHz - opt.fMinHz) * static_cast<double>(i) / static_cast<double>(opt.points - 1);
  return freqs;
}

RunResult runOnePort(const board::Model& model, const RunOptions& opt, const EngineFactory& makeEngine) {
  const double exMin = opt.excitationMinHz > 0 ? opt.excitationMinHz : opt.fMinHz;
  const double exMax = opt.excitationMaxHz > 0 ? opt.excitationMaxHz : opt.fMaxHz;
  const auto pulse = excitationPulse(opt);
  auto solver = buildSolver(model, opt, pulse);
  auto engine = makeEngine(solver);
  if (solver.dispersive() && !engine->runsDispersion()) // never run a wideband model without its poles
    throw std::runtime_error(
        "this back end has no pole update for dielectric_model = wideband: run it on the "
        "CPU with --cpu, or set dielectric_model = constant");
  const board::PortPlan& port = model.ports[0];
  RunResult r;
  r.dt = solver.dt();
  r.stripVoltage.assign(port.parallel, {});
  r.stripResistance = port.impedance * static_cast<double>(port.parallel);
  const double tau = 1.1 / (exMax - exMin);
  const std::size_t pulseSteps = static_cast<std::size_t>(8.0 * tau / r.dt) + 1;
  const std::uint32_t kChunk = static_cast<std::uint32_t>(opt.sampleEvery);
  double peak = 0;
  std::vector<double> chunkMax;
  // over a span of time, the same on every mesh (sim/ring_down.hpp)
  const double span = ringDownSeconds(slowestHz(exMin, opt.fMinHz, exMax));
  const std::size_t windowChunks = ringDownChunks(span, static_cast<double>(kChunk) * r.dt, 200 / kChunk);
  const HostState host{&r, &peak, &chunkMax};
  if (opt.resume) { // continue where a checkpoint left off: the same model and options, by the caller's check
    // A checkpoint whose bytes do not fit the run (core::StateMismatch, thrown by the format and shape
    // checks) is refused (ResumeRefused), so a farm worker restarts the job; a device or helper failure while
    // the state goes back in passes unchanged, a failure like any other (the 2026-12-28 resource audit and
    // its review: catching every runtime_error here made a lost device a restart from step 0).
    try {
      core::ByteReader hr(opt.resume->host), er(opt.resume->engine);
      restoreHost(hr, host, kChunk);
      engine->restoreState(er);
      if (!hr.atEnd() || !er.atEnd() || r.steps != opt.resume->steps)
        throw core::StateMismatch("the checkpoint is inconsistent");
      for (std::size_t i = 0; i < port.edges.size(); ++i)
        if (engine->edgeVoltage(i).size() != r.steps)
          throw core::StateMismatch("the checkpoint's port histories do not match its step count");
    } catch (const core::StateMismatch& e) { // bytes that do not fit the run; a device fault passes as it is
      throw ResumeRefused(e.what());
    }
    r.resumedFromStep = r.steps;
    if (opt.onResumed)
      opt.onResumed();
  }
  const double expectedSteps = expectedSeconds(8.0 * tau, 0.5 * (exMin + exMax), opt.decay, span) / r.dt;
  // The run's state at this quiet point, handed to onCheckpoint (a pause, a periodic checkpoint, a device's
  // STOP); the engine's part is streamed by the store.
  const auto handOver = [&] {
    Checkpoint cp;
    cp.steps = r.steps;
    core::ByteWriter hw;
    saveHost(hw, host);
    cp.host = std::move(hw.bytes());
    cp.writeEngine = [&](core::ByteWriter& w) { engine->saveState(w); };
    opt.onCheckpoint(cp);
  };
  // The device's alarms since the last look, each passed on (onDeviceAlarm); the first STOP among them.
  const auto takeStop = [&]() -> std::optional<DeviceAlarm> {
    std::optional<DeviceAlarm> stop;
    for (const DeviceAlarm& a : engine->takeDeviceAlarms()) {
      if (opt.onDeviceAlarm)
        opt.onDeviceAlarm(a);
      if (a.stop && !stop)
        stop = a;
    }
    return stop;
  };
  // Ends the run at a device's STOP: its state is handed to onCheckpoint when the run writes them (the job is
  // never dropped: the farm resumes it from here), and a checkpoint that cannot be written is recorded, never
  // thrown, so the alarm still reaches the person (the 2026-12-29 review: a full disk turned a STOP into exit
  // 1 with no alarm).
  const auto stopAt = [&](const DeviceAlarm& a) {
    if (opt.onCheckpoint) {
      try {
        handOver();
      } catch (const std::exception& e) {
        r.deviceStopCheckpointError = e.what();
      }
    }
    r.deviceStop = a;
  };
  bool ended = false;    // by itself
  if (!chunkMax.empty()) // resumed, perhaps at the last step there is
    r.level = peak > 0 ? recentMax(chunkMax, windowChunks) / peak : 0;
  while (r.steps < opt.maxSteps) {
    engine->advance(kChunk);
    if (opt.onSample)
      opt.onSample(*engine, engine->time(), static_cast<double>(kChunk) * r.dt);
    double recent = 0;
    for (std::size_t n = r.steps; n < r.steps + kChunk; ++n) {
      const auto strips = stripVoltagesAt(port, *engine, n);
      double mean = 0;
      for (std::size_t k = 0; k < strips.size(); ++k) {
        r.stripVoltage[k].push_back(strips[k]);
        mean += strips[k];
      }
      r.portVoltage.push_back(mean / static_cast<double>(port.parallel));
      r.portSource.push_back(pulse((static_cast<double>(n) + 0.5) * r.dt));
      if (!std::isfinite(
              r.portVoltage.back())) // std::max would drop a NaN and the run would seem to have decayed
        throw std::runtime_error("the fields became infinite after " + std::to_string(n) +
                                 " steps: the run is unstable and has no result");
      recent = std::max(recent, std::abs(r.portVoltage.back()));
    }
    r.steps += kChunk;
    chunkMax.push_back(recent);
    peak = std::max(peak, recent);
    recent = recentMax(chunkMax, windowChunks);
    r.level = peak > 0 ? recent / peak : 0;
    const double estimate =
        runProgress(static_cast<double>(r.steps), static_cast<double>(pulseSteps), span / r.dt,
                    peak > 0 ? recent / peak : 1.0, opt.decay, expectedSteps);
    r.progress = std::max(r.progress, std::min(estimate, 0.99));
    if (opt.onProgress)
      opt.onProgress(r);
    // the device's own alarms (the TinyGPU card guard): each passed on; a STOP ends the run here, before the
    // end checks, so the safe state wins over a result that would come in the same chunk
    if (const auto stopped = takeStop()) {
      stopAt(*stopped);
      return r; // no onFinish, no S11: the run is not over
    }
    if (r.steps > pulseSteps && peak == 0 && opt.decay > 0) { // nothing arrived while the pulse was sent
      r.silent = true;
      ended = true;
      break;
    }
    if (r.steps > pulseSteps && recent < opt.decay * peak) {
      r.progress = 1.0;
      ended = true;
      break;
    }
    // after that: a run that has ended by itself is complete, whoever asks it to stop in the same instant
    if (opt.shouldStop && opt.shouldStop()) {
      r.stopped = true;
      break;
    }
    if (opt.onCheckpoint) { // the run goes on: a quiet point, the GPU idle between advances
      const bool pause = opt.pauseRequested && opt.pauseRequested();
      if (pause || (opt.checkpointDue && opt.checkpointDue(r.steps))) {
        handOver();
        if (pause) {
          // a STOP the device raised during the pause's own save, or a request after the last advance, is
          // asked for as at the run's end (the TinyGPU helper's SENSORS reply): the run then ends as a card
          // guard stop with the checkpoint just written, never as a plain pause (the 2026-12-30 re-review: a
          // farm stands a card down only on the stop's status)
          r.deviceNotes = engine->deviceNotes();
          if (const auto late = takeStop()) {
            r.deviceStop = *late;
            return r;
          }
          r.paused = true;
          return r; // no onFinish, no S11: the run is not over
        }
      }
    }
  }
  r.atLimit = !ended && !r.stopped && opt.decay > 0 && r.steps >= opt.maxSteps;
  if (r.atLimit) {
    r.limitedBy = opt.maxStepsSetting;
    r.stepsMore = stepsMoreToLevel(chunkMax, windowChunks, pulseSteps / kChunk + 1,
                                   static_cast<double>(kChunk), peak, opt.decay);
  }
  if (opt.onFinish)
    opt.onFinish(*engine);
  // after onFinish (which may still read fields): asking the device cannot end a run that is done
  r.deviceNotes = engine->deviceNotes();
  // a STOP the device found after the last advance (it comes with its notes: the TinyGPU helper's SENSORS
  // reply) still stops the run: a checkpoint of the last step, and no S11
  if (const auto late = takeStop()) {
    stopAt(*late);
    return r;
  }
  r.s = fdtd::s11FromPort(r.portVoltage, r.portSource, r.dt, sweepFrequencies(opt), port.impedance);
  return r;
}

} // namespace sim
