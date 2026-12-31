#include "fdtd_tg/tinygpu_engine.hpp"

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <nlohmann/json.hpp>
#include <stdexcept>

#include "fdtd_tg/protocol.hpp"

namespace fdtd_tg {
namespace {

// The bytes of a span of trivially copyable values.
template <class T> std::span<const std::uint8_t> bytesOf(std::span<const T> s) {
  return {reinterpret_cast<const std::uint8_t*>(s.data()), s.size_bytes()};
}
// The bytes of a vector.
template <class T> std::span<const std::uint8_t> bytesOf(const std::vector<T>& v) {
  return bytesOf(std::span<const T>(v));
}
// The bytes of one value.
template <class T> std::span<const std::uint8_t> bytesOfValue(const T& v) {
  return {reinterpret_cast<const std::uint8_t*>(&v), sizeof v};
}
// Copies `count` floats from `src` (a reply) at byte offset `off` into a new vector.
std::vector<float> floatsAt(const std::vector<std::uint8_t>& src, std::size_t off, std::size_t count) {
  if (off + 4 * count > src.size())
    throw HelperError("TinyGPU helper: a reply shorter than expected");
  std::vector<float> v(count);
  std::memcpy(v.data(), src.data() + off, 4 * count);
  return v;
}

// A string member of a JSON object, "" when missing or null (the reference device reports no arch or
// version).
std::string textOf(const nlohmann::json& j, const char* key) {
  return j.contains(key) && j[key].is_string() ? j[key].get<std::string>() : std::string();
}

} // namespace

// See the header. Same order as GpuSolver's releasing setup: the materials are packed (and a wideband run's
// dispersion table written from the per-edge d they carry) before the coefficients are freed; the node-sized
// arrays go once the helper holds the run.
TinyGpuEngine::TinyGpuEngine(const HelperConfig& config, fdtd::Solver<float>& init)
    : layout_(fdtd_gpu::layoutOf(init)), ports_(init.ports()), dt_(init.dt()), config_(config) {
  helper_ = std::make_unique<HelperProcess>(config, [](const std::string& holder) {
    std::fprintf(stderr, "TinyGPU: waiting for the eGPU, in use by %s\n", holder.c_str());
  });
  const auto hello =
      nlohmann::json::parse(helper_->call(protocol::kHello, std::span<const std::uint8_t>{}, longDeadline()));
  info_.backend = textOf(hello, "backend");
  info_.name = textOf(hello, "name");
  info_.arch = textOf(hello, "arch");
  info_.tinygrad = textOf(hello, "tinygrad");
  info_.vramBytes = hello.contains("vram_bytes") && hello["vram_bytes"].is_number()
                        ? hello["vram_bytes"].get<double>()
                        : 0.0;
  info_.watcherPid =
      hello.contains("watcher") && hello["watcher"].is_number_integer() ? hello["watcher"].get<int>() : -1;
  guardArmed_ = !(hello.contains("guard") && hello["guard"] == "off"); // absent: watched (fail closed)
  // HELLO was accepted, so the card is open: said before INIT's upload or a restore can fail (kCardOpenLine)
  std::fprintf(stderr, "%s\n", kCardOpenLine);
  std::fflush(stderr);

  std::vector<std::uint32_t> mat(layout_.nodes);
  std::vector<std::array<float, core::kMaxPoles>> poleWeights;
  const auto palettePairs = fdtd_gpu::packMaterials(init, mat, &poleWeights);
  std::vector<float> dispCoef(layout_.dispCoefFloats);
  if (init.dispersive())
    fdtd_gpu::writeDispersion(init, poleWeights, dispCoef);
  init.releaseCoefficients();
  std::vector<float> palette(2 * fdtd_gpu::kMaxPalette, 0.0f);
  for (std::size_t i = 0; i < palettePairs.size(); ++i) {
    palette[2 * i] = palettePairs[i][0];
    palette[2 * i + 1] = palettePairs[i][1];
  }
  std::vector<float> tables(layout_.tableFloats);
  const fdtd_gpu::StepParams params = fdtd_gpu::writeTables(init, layout_, tables);
  words_.assign(layout_.portWords, 0.0f);
  portDl_ = fdtd_gpu::writePortTable(init, words_);
  portV_.resize(ports_.size());
  portVs_.resize(ports_.size());

  const bool withFields = init.hasFields();
  nlohmann::json lay = {{"nodes", layout_.nodes},
                        {"nn", layout_.nn},
                        {"pml", layout_.pml},
                        {"portCount", layout_.portCount},
                        {"portWords", layout_.portWords},
                        {"tableFloats", layout_.tableFloats},
                        {"psiFloats", layout_.psiFloats},
                        {"dispCoefFloats", layout_.dispCoefFloats},
                        {"dispStateFloats", layout_.dispStateFloats},
                        {"stepsPerSubmit", layout_.stepsPerSubmit},
                        {"hasFields", withFields}};
  const std::string text = lay.dump();
  const auto textLen = static_cast<std::uint32_t>(text.size());
  std::vector<std::span<const std::uint8_t>> parts{
      bytesOfValue(textLen), {reinterpret_cast<const std::uint8_t*>(text.data()), text.size()},
      bytesOfValue(params),  bytesOf(mat),
      bytesOf(tables),       bytesOf(palette),
      bytesOf(words_)};
  if (!dispCoef.empty())
    parts.push_back(bytesOf(dispCoef));
  if (withFields)
    for (fdtd::Kind kind : {fdtd::Kind::E, fdtd::Kind::H})
      for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z})
        parts.push_back(bytesOf(init.field(kind, a)));
  helper_->call(protocol::kInit, parts, longDeadline());
  init.releaseHostState();
}

// See the header. 0.9 of the request timeout at most, so the helper's own stop (which names the request)
// comes before emfdtd's timeout.
double TinyGpuEngine::longDeadline() const {
  return std::min(config_.startDeadlineSeconds, 0.9 * config_.requestTimeoutSeconds);
}

// See the header.
double TinyGpuEngine::stepDeadline(std::uint32_t steps) const {
  const double measured = config_.stepDeadlineFactor * slowestStepSeconds_ * steps;
  return std::min(std::max(config_.stepDeadlineFloorSeconds, measured), 0.9 * config_.requestTimeoutSeconds);
}

// See the header: chunks of the layout's steps per submission, each with its waveform in and its log out, as
// GpuSolver::step does.
void TinyGpuEngine::advance(std::uint32_t steps) {
  while (steps > 0) {
    const std::uint32_t chunk = std::min(steps, layout_.stepsPerSubmit);
    if (!ports_.empty())
      fdtd_gpu::writeWaveform(ports_, stepsDone_, dt_, chunk, words_, portVs_);
    const std::span<const std::uint8_t> parts[2] = {bytesOfValue(chunk), bytesOf(words_)};
    const auto start = std::chrono::steady_clock::now();
    const auto reply = helper_->call(protocol::kStep, parts, stepDeadline(chunk));
    const double took = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
    slowestStepSeconds_ = std::max(slowestStepSeconds_, took / chunk);
    words_ = floatsAt(reply, 0, layout_.portWords);
    // the card guard's words after the port words, in every STEP reply: a warning or a STOP for the quiet
    // point after this advance (sim::runOnePort asks takeDeviceAlarms); a reply of another length or words
    // that cannot be read are a STOP by R4 (guardFromStepReply)
    if (const auto alarm = guardFromStepReply(reply, 4 * layout_.portWords)) {
      if (alarm->rule == 4 && reply.size() != 4 * layout_.portWords + protocol::kGuardWordsBytes)
        std::fprintf(stderr,
                     "TinyGPU: a STEP reply of %zu bytes, not the port words and the card guard's "
                     "words: a STOP (R4)\n",
                     reply.size());
      alarms_.push_back(*alarm);
    }
    if (!ports_.empty())
      fdtd_gpu::readPortLog(ports_, chunk, words_, portDl_, portV_);
    for (auto& l : lists_)
      l.stale = true; // a queued sample ran at the start of this submission
    stepsDone_ += chunk;
    steps -= chunk;
  }
}

// See the header.
std::span<const float> TinyGpuEngine::field(fdtd::Kind kind, fdtd::Axis a) const {
  const std::size_t index = (kind == fdtd::Kind::E ? 0 : 3) + a;
  if (fieldSynced_[index] != stepsDone_) {
    const auto c = static_cast<std::uint32_t>(index);
    fields_[index] =
        floatsAt(helper_->call(protocol::kField, bytesOfValue(c), longDeadline()), 0, layout_.nodes);
    fieldSynced_[index] = stepsDone_;
  }
  return fields_[index];
}

// See the header.
std::size_t TinyGpuEngine::addPhasorList(std::vector<fdtd::PhasorChannel> channels,
                                         std::vector<double> frequenciesHz) {
  if (channels.empty() || frequenciesHz.empty())
    throw std::invalid_argument("a phasor list needs channels and frequencies");
  const auto words = fdtd_gpu::phasorListWords(channels, layout_.nodes);
  const std::uint32_t head[2] = {static_cast<std::uint32_t>(channels.size()),
                                 static_cast<std::uint32_t>(frequenciesHz.size())};
  const std::span<const std::uint8_t> parts[2] = {bytesOf(std::span<const std::uint32_t>(head)),
                                                  bytesOf(words)};
  const auto reply = helper_->call(protocol::kAddList, parts, longDeadline());
  std::uint32_t id = 0;
  if (reply.size() == 4)
    std::memcpy(&id, reply.data(), 4);
  if (reply.size() != 4 || id != lists_.size())
    throw HelperError("TinyGPU helper: the phasor list numbering disagrees with the engine's");
  PhasorList l;
  l.channels = channels.size();
  l.frequencies = std::move(frequenciesHz);
  lists_.push_back(std::move(l));
  return lists_.size() - 1;
}

// See the header: the trig table is computed here (fdtd_gpu::phasorTrig, as GpuSolver does) and the sample is
// queued in the helper for the start of the next submission.
void TinyGpuEngine::accumulate(std::size_t list, double weight) {
  PhasorList& l = lists_.at(list);
  std::vector<float> trig(4 * l.frequencies.size());
  fdtd_gpu::phasorTrig(l.frequencies, stepsDone_, dt_, weight, trig);
  const auto id = static_cast<std::uint32_t>(list);
  const std::span<const std::uint8_t> parts[2] = {bytesOfValue(id), bytesOf(trig)};
  helper_->call(protocol::kAccum, parts, stepDeadline(1)); // may run a queued sample first
  l.stale = true;
}

// See the header.
void TinyGpuEngine::syncList(std::size_t list) const {
  const PhasorList& l = lists_.at(list);
  if (!l.stale)
    return;
  const auto id = static_cast<std::uint32_t>(list);
  l.acc = floatsAt(helper_->call(protocol::kPhasors, bytesOfValue(id), longDeadline()), 0,
                   2 * l.channels * l.frequencies.size());
  l.stale = false;
}

// See the header.
std::complex<double> TinyGpuEngine::phasor(std::size_t list, std::size_t k, std::size_t c) const {
  const PhasorList& l = lists_.at(list);
  const std::size_t n = l.frequencies.size();
  if (k >= n || c >= l.channels)
    throw std::out_of_range("phasor index");
  syncList(list);
  return {l.acc[k * l.channels + c], l.acc[n * l.channels + k * l.channels + c]};
}

// See the header.
void TinyGpuEngine::copyPhasors(std::size_t list, std::span<float> re, std::span<float> im) const {
  const PhasorList& l = lists_.at(list);
  const std::size_t total = l.frequencies.size() * l.channels;
  if (re.size() != total || im.size() != total)
    throw std::invalid_argument("phasor copy: wrong size");
  syncList(list);
  std::copy(l.acc.begin(), l.acc.begin() + static_cast<std::ptrdiff_t>(total), re.begin());
  std::copy(l.acc.begin() + static_cast<std::ptrdiff_t>(total), l.acc.end(), im.begin());
}

// See the header: the "GPUS" format of the Vulkan back end (version 4: a wideband run's pole state follows
// psi), written through the same fdtd_gpu functions.
void TinyGpuEngine::saveState(core::ByteWriter& w) const {
  if (!lists_.empty())
    throw std::runtime_error("checkpoints do not cover phasor lists (animation views)");
  const auto reply = helper_->call(protocol::kSave, std::span<const std::uint8_t>{}, longDeadline());
  fdtd_gpu::writeStateHeader(w, layout_, stepsDone_);
  std::size_t off = 0;
  for (int c = 0; c < 6; ++c) {
    w.putArray<float>(floatsAt(reply, off, layout_.nodes));
    off += 4 * layout_.nodes;
  }
  w.putArray<float>(floatsAt(reply, off, layout_.psiFloats));
  off += 4 * layout_.psiFloats;
  if (layout_.dispStateFloats) {
    w.putArray<float>(floatsAt(reply, off, layout_.dispStateFloats));
    off += 4 * layout_.dispStateFloats;
  }
  fdtd_gpu::writePortState(w, ports_.size(), floatsAt(reply, off, layout_.portWords));
  fdtd_gpu::writeHistories(w, ports_, portV_, portVs_);
}

// See the header.
void TinyGpuEngine::restoreState(core::ByteReader& r) {
  if (!lists_.empty())
    throw std::runtime_error("checkpoints do not cover phasor lists (animation views)");
  const std::uint64_t steps = fdtd_gpu::readStateHeader(r, layout_);
  std::array<std::vector<float>, 6> f;
  for (auto& v : f)
    r.getArray(v, layout_.nodes);
  std::vector<float> psi, poleState;
  r.getArray(psi, layout_.psiFloats);
  if (layout_.dispStateFloats) // the header matched, so the pole state is there and of this size
    r.getArray(poleState, layout_.dispStateFloats);
  fdtd_gpu::readPortState(r, ports_.size(), words_);
  std::vector<std::span<const std::uint8_t>> parts;
  parts.reserve(f.size() + 3);
  for (const auto& v : f)
    parts.push_back(bytesOf(v));
  parts.push_back(bytesOf(psi));
  if (layout_.dispStateFloats)
    parts.push_back(bytesOf(poleState));
  parts.push_back(bytesOf(words_));
  helper_->call(protocol::kRestore, parts, longDeadline());
  fdtd_gpu::readHistories(r, ports_, steps, portV_, portVs_);
  stepsDone_ = steps;
  fieldSynced_.fill(~0ull);
}

// See the header. A helper that does not know SENSORS refuses it (HelperError, the helper stays usable for
// QUIT); a failed request is parsed as an empty reply, so a guarded run whose end-of-run reply is lost stops
// by R4 (exit 77) instead of ending as if all were well (the 2026-12-30 review).
std::vector<std::string> TinyGpuEngine::deviceNotes() {
  std::vector<std::uint8_t> reply;
  std::string failed;
  try {
    reply = helper_->call(protocol::kSensors, std::span<const std::uint8_t>{}, longDeadline());
  } catch (const std::exception& e) {
    failed = e.what();
  }
  auto parsed = parseSensorsReply(reply, guardArmed_);
  if (!parsed.problem.empty()) {
    std::fprintf(stderr, "TinyGPU: no card sensor line for the summary (%s)\n",
                 failed.empty() ? parsed.problem.c_str() : failed.c_str());
    if (parsed.alarm)
      std::fprintf(stderr,
                   "TinyGPU: the card guard's end-of-run reply could not be read, so a STOP pending at "
                   "the run's end may be lost: a STOP (R4)\n");
  }
  // taken at the run's end like any other alarm (sim::runOnePort asks takeDeviceAlarms after these notes)
  if (parsed.alarm)
    alarms_.push_back(*parsed.alarm);
  return std::move(parsed.lines);
}

} // namespace fdtd_tg
