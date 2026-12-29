#include "app/far_record.hpp"

#include <algorithm>
#include <cmath>
#include <cstring>
#include <stdexcept>

#include "app/run_archive.hpp"
#include "core/bytes.hpp"
#include "fdtd/impedance.hpp"
#include "fdtd/phasor_bank.hpp"

namespace fs = std::filesystem;

namespace app {

namespace {
constexpr std::uint32_t kMagic = 0x52'46'4D'45; // "EMFR"
constexpr std::uint32_t kVersion = 1; // a change of layout is a new number: an old reader must refuse it
// The last four bytes of a finished file. A run that was killed leaves none, and its file is refused: a
// partial recording would give a far field that looks right and is missing the ring-down.
constexpr std::uint32_t kEnd = 0x44'4E'45'46; // "FEND"

// Writes the box plan. Why it is stored with the data: a saved run does not keep its --refine boxes, so a
// grid rebuilt from its settings can differ, and the far field would silently be taken on the wrong surface.
// The structure sizes go first because the arrays are written as they lie in memory.
void putPlan(core::ByteWriter& w, const fdtd::NtffPlan& p) {
  w.put<std::uint32_t>(sizeof(fdtd::PhasorChannel));
  w.put<std::uint32_t>(sizeof(fdtd::NtffElement));
  w.put<std::uint32_t>(sizeof(fdtd::NtffFluxTerm));
  w.put(p.centre);
  w.putArray(p.channels);
  // Copied member by member into zeroed structs: the padding bytes of the plan's own structs are unset, and
  // written as they lay they made two runs of one binary write different files (found 2026-12-13).
  std::vector<fdtd::NtffElement> elements(p.elements.size());
  std::memset(elements.data(), 0, elements.size() * sizeof(fdtd::NtffElement));
  for (std::size_t i = 0; i < elements.size(); ++i) {
    const fdtd::NtffElement& e = p.elements[i];
    fdtd::NtffElement& z = elements[i];
    z.type = e.type;
    z.axis = e.axis;
    z.pos = e.pos;
    z.weight = e.weight;
    z.sign = e.sign;
    z.chanA = e.chanA;
    z.chanB = e.chanB;
  }
  w.putArray(elements);
  std::vector<fdtd::NtffFluxTerm> flux(p.flux.size());
  std::memset(flux.data(), 0, flux.size() * sizeof(fdtd::NtffFluxTerm));
  for (std::size_t i = 0; i < flux.size(); ++i) {
    const fdtd::NtffFluxTerm& f = p.flux[i];
    fdtd::NtffFluxTerm& z = flux[i];
    z.sign = f.sign;
    z.weight = f.weight;
    z.chanE = f.chanE;
    z.chanHa = f.chanHa;
    z.chanHb = f.chanHb;
  }
  w.putArray(flux);
}

// Reads what putPlan wrote. Throws if a build with other structure sizes wrote it (another compiler or
// version): reading on would turn padding into node numbers.
fdtd::NtffPlan getPlan(core::ByteReader& r) {
  if (r.get<std::uint32_t>() != sizeof(fdtd::PhasorChannel) ||
      r.get<std::uint32_t>() != sizeof(fdtd::NtffElement) ||
      r.get<std::uint32_t>() != sizeof(fdtd::NtffFluxTerm))
    throw std::runtime_error("the far-field recording was written by another kind of build");
  fdtd::NtffPlan p;
  p.centre = r.get<std::array<double, 3>>();
  r.getArray(p.channels);
  r.getArray(p.elements);
  r.getArray(p.flux);
  return p;
}

// Appends raw bytes; the caller checks the stream.
void write(std::ofstream& out, const std::vector<std::uint8_t>& b) {
  out.write(reinterpret_cast<const char*>(b.data()), static_cast<std::streamsize>(b.size()));
}

// Adds sample number n (from 0) to a phasor bank. The sample was taken after step (n + 1) * interval, so E is
// at that time and H half a step earlier, the leapfrog offset of the scheme. The offset is 0.1 % of a phase
// and easy to lose: that is why the time stamps are PhasorBank's own and not computed here a second time.
// value(c) gives the field of channel c in solver units.
template <class ValueOf>
void accumulate(fdtd::PhasorBank& bank, std::size_t list, std::size_t n, double dt, std::size_t interval,
                ValueOf&& value) {
  const double every = static_cast<double>(interval) * dt;
  std::size_t c = 0; // PhasorBank visits the channels in order
  bank.accumulate(list, every, static_cast<double>(n + 1) * every, 0.5 * dt,
                  [&](fdtd::Kind, fdtd::Axis, std::uint32_t) { return value(c++); });
}
} // namespace

// Why 1e-6: below the half floats' own rounding (5e-4), so the rate is never what limits the result. Why 2.5
// and not Nyquist's 2: the margin keeps the folded spectrum clear of the band even for a pulse cut short. Why
// a multiple of sample_every: the driver only looks at the fields once per advance().
std::size_t recordInterval(const std::array<double, 2>& ex, double dt, std::size_t sampleEvery,
                           std::size_t slower) {
  // |spectrum| = exp(-a (f - f0)^2) with 5 % (1/20) at the band edge, so it reaches 1e-6 at half * sqrt(ln
  // 1e6 / ln 20)
  const double f0 = 0.5 * (ex[0] + ex[1]), half = 0.5 * (ex[1] - ex[0]);
  const double top = f0 + half * std::sqrt(std::log(1e6) / std::log(20.0));
  // a band at 0 Hz (a recorder never given one) would make the step count infinite, and casting that to an
  // integer is undefined: x86 gave 0 and a later division trapped (Windows CI, 2026-12-26)
  if (!(top > 0) || !(dt > 0))
    throw std::invalid_argument("recordInterval: the excitation band and the time step must be positive");
  const double steps = 1.0 / (2.5 * top * dt);
  const auto chunks = static_cast<std::size_t>(steps / static_cast<double>(sampleEvery));
  if (chunks == 0)
    throw std::runtime_error(
        "the far field cannot be recorded: 'sample_every' is too coarse for the band (at "
        "most " +
        std::to_string(static_cast<std::size_t>(steps)) + " steps)");
  return chunks * sampleEvery * slower;
}

// Two bytes per channel and sample, 8 bytes of scales per sample, the plan, and three port series in double.
// The plan is counted as one element per channel: a little too much, and it must never be too little.
std::uint64_t recordBytes(std::size_t channels, std::size_t steps, std::size_t interval, std::size_t strips) {
  const std::uint64_t samples = steps / interval;
  return samples * (8 + 2ull * channels) +
         channels * (sizeof(fdtd::PhasorChannel) + sizeof(fdtd::NtffElement)) + 8ull * steps * (2 + strips);
}

// Opens the file and writes its head (magic, version, plan, interval). Throws if the file cannot be written,
// so a full or read-only disk is known before the solve and not after it.
FarRecorder::FarRecorder(fs::path file, fdtd::NtffPlan plan, std::size_t interval)
    : file_(std::move(file)), plan_(std::move(plan)), interval_(interval), values_(plan_.channels.size()),
      halves_(plan_.channels.size()) {
  fs::create_directories(file_.parent_path());
  out_.open(file_, std::ios::binary);
  core::ByteWriter body;
  putPlan(body, plan_);
  body.put<std::uint64_t>(interval_);
  core::ByteWriter head;
  head.put(kMagic);
  head.put(kVersion);
  head.put<std::uint64_t>(body.bytes().size());
  write(out_, head.bytes());
  write(out_, body.bytes());
  if (!out_)
    throw std::runtime_error("cannot write " + file_.string());
}

// Deletes a file that was not finished (a stopped run, an exception).
FarRecorder::~FarRecorder() {
  if (finished_)
    return;
  out_.close();
  std::error_code ec;
  fs::remove(file_, ec); // half a recording is not a recording
}

// Why the whole fields are read back and not gathered on the GPU: a run takes a few hundred samples, and on a
// unified-memory GPU the read is free. A gather kernel is a later step, if a discrete GPU measures it slow.
void FarRecorder::sample(sim::Engine& e, std::size_t stepsDone) {
  if (stepsDone % interval_ != 0)
    return;
  // One span per component: on a discrete GPU asking for a component brings it back once per sample.
  std::array<std::span<const float>, 6> field;
  // E and H have a scale each: H is 377 times smaller in SI units, and under E's scale it would sit at the
  // bottom of a half float's range.
  std::array<float, 2> peak{};
  for (std::size_t c = 0; c < values_.size(); ++c) {
    const fdtd::PhasorChannel& ch = plan_.channels[c];
    auto& span = field[(ch.kind == fdtd::Kind::E ? 0U : 3U) + static_cast<std::size_t>(ch.component)];
    if (span.empty())
      span = e.field(ch.kind, ch.component);
    values_[c] = span[ch.node];
    float& p = peak[ch.kind == fdtd::Kind::E ? 0 : 1];
    p = std::max(p, std::abs(values_[c]));
  }
  for (std::size_t c = 0; c < values_.size(); ++c) {
    const float p = peak[plan_.channels[c].kind == fdtd::Kind::E ? 0 : 1];
    // an all-zero sample (before the pulse arrives) has no scale to divide by
    halves_[c] = p > 0 ? toHalf(values_[c] / p) : std::uint16_t{0};
  }
  out_.write(reinterpret_cast<const char*>(peak.data()), sizeof peak);
  out_.write(reinterpret_cast<const char*>(halves_.data()),
             static_cast<std::streamsize>(halves_.size() * sizeof(std::uint16_t)));
  if (!out_)
    throw std::runtime_error("cannot write the far-field recording " + file_.string() + " (disk full?)");
  ++samples_;
}

// Writes what a far field needs besides the box: the time step, the port and its histories (efficiency and
// gain need the accepted power at the new frequency, so the histories and not a few S11 values) and the S11
// curve. The footer is last, and only then is the recording finished.
void FarRecorder::finish(const sim::RunResult& r, double impedanceOhm) {
  const auto at = static_cast<std::uint64_t>(out_.tellp());
  core::ByteWriter w;
  w.put(r.dt);
  w.put(impedanceOhm);
  w.put(r.stripResistance);
  w.putArray(r.portVoltage);
  w.putArray(r.portSource);
  w.put<std::uint64_t>(r.stripVoltage.size());
  for (const auto& s : r.stripVoltage)
    w.putArray(s);
  w.putArray(r.s.frequenciesHz);
  w.putArray(r.s.s11);
  w.put(at);
  w.put<std::uint64_t>(samples_);
  w.put(kEnd);
  write(out_, w.bytes());
  out_.close();
  if (!out_)
    throw std::runtime_error("cannot write the far-field recording " + file_.string() + " (disk full?)");
  finished_ = true;
}

// Reads everything but the samples, which phasors() streams: a recording can be larger than memory. Every
// length is checked against the file's size before it is used, so a damaged file throws instead of
// allocating.
FarRecording::FarRecording(const fs::path& file) : file_(file) {
  std::ifstream in(file, std::ios::binary);
  if (!in)
    throw std::runtime_error("no far-field recording at " + file.string() +
                             " (run with far_field_mode=record)");
  const std::uint64_t size = fs::file_size(file);
  constexpr std::uint64_t kHead = 16,
                          kFoot = 20; // magic, version, plan size; port position, samples, end mark
  // n bytes at a position, or an error; written so that at + n cannot overflow
  auto read = [&](std::uint64_t at, std::uint64_t n) {
    if (n > size || at > size - n)
      throw std::runtime_error("the far-field recording is truncated");
    std::vector<std::uint8_t> b(static_cast<std::size_t>(n));
    in.seekg(static_cast<std::streamoff>(at));
    in.read(reinterpret_cast<char*>(b.data()), static_cast<std::streamsize>(n));
    if (!in)
      throw std::runtime_error("the far-field recording is truncated");
    return b;
  };
  const auto head = read(0, kHead), foot = read(size < kFoot ? 0 : size - kFoot, kFoot);
  core::ByteReader hr(head), fr(foot);
  if (hr.get<std::uint32_t>() != kMagic || hr.get<std::uint32_t>() != kVersion)
    throw std::runtime_error("not a far-field recording this version can read: " + file.string());
  const auto planBytes = hr.get<std::uint64_t>();
  const auto portAt = fr.get<std::uint64_t>();
  samples_ = static_cast<std::size_t>(fr.get<std::uint64_t>());
  if (fr.get<std::uint32_t>() != kEnd)
    throw std::runtime_error("the far-field recording is unfinished: " + file.string());
  const auto planBlock = read(kHead, planBytes);
  core::ByteReader pr(planBlock);
  plan_ = getPlan(pr);
  interval_ = static_cast<std::size_t>(pr.get<std::uint64_t>());
  dataAt_ = kHead + planBytes;
  if (portAt != dataAt_ + samples_ * (8 + 2ull * plan_.channels.size()) || portAt > size - kFoot)
    throw std::runtime_error("the far-field recording is inconsistent: " + file.string());
  const auto port = read(portAt, size - kFoot - portAt);
  core::ByteReader r(port);
  run_.dt = r.get<double>();
  impedance_ = r.get<double>();
  run_.stripResistance = r.get<double>();
  r.getArray(run_.portVoltage);
  r.getArray(run_.portSource);
  // each strip's array starts with its 8-byte count, so no more strips than that fit in what is left: a
  // damaged count once sized this vector unchecked (out/resource-audit-20261228/REPORT.md, 1.6)
  const auto strips = r.get<std::uint64_t>();
  if (strips > r.remaining() / sizeof(std::uint64_t))
    throw std::runtime_error("the far-field recording is inconsistent: " + file.string());
  run_.stripVoltage.resize(static_cast<std::size_t>(strips));
  for (auto& s : run_.stripVoltage)
    r.getArray(s);
  r.getArray(run_.s.frequenciesHz);
  r.getArray(run_.s.s11);
  run_.s.referenceOhm = impedance_;
  run_.steps = run_.portVoltage.size();
}

// One pass over the file for all frequencies, in double: the sum is the reference accumulator's (PhasorBank),
// so a recorded and an accumulated far field differ only by the half floats and the sampling.
std::vector<std::complex<double>> FarRecording::phasors(const std::vector<double>& hz) const {
  const std::size_t n = plan_.channels.size();
  fdtd::PhasorBank bank;
  const std::size_t list = bank.add(plan_.channels, hz);
  std::ifstream in(file_, std::ios::binary);
  in.seekg(static_cast<std::streamoff>(dataAt_));
  std::vector<std::uint16_t> halves(n);
  for (std::size_t s = 0; s < samples_; ++s) {
    std::array<float, 2> peak{};
    in.read(reinterpret_cast<char*>(peak.data()), sizeof peak);
    in.read(reinterpret_cast<char*>(halves.data()), static_cast<std::streamsize>(n * sizeof(std::uint16_t)));
    if (!in)
      throw std::runtime_error("the far-field recording is truncated");
    accumulate(bank, list, s, run_.dt, interval_, [&](std::size_t c) {
      return static_cast<double>(fromHalf(halves[c])) * peak[plan_.channels[c].kind == fdtd::Kind::E ? 0 : 1];
    });
  }
  std::vector<std::complex<double>> out(hz.size() * n);
  for (std::size_t k = 0; k < hz.size(); ++k)
    for (std::size_t c = 0; c < n; ++c)
      out[k * n + c] = bank.phasor(list, k, c);
  return out;
}

// The far field at any frequency of the sweep, from the file alone.
std::vector<FarResult> FarRecording::farField(const std::vector<double>& hz, int nTheta, int nPhi) const {
  const auto x = phasors(hz);
  const std::size_t n = plan_.channels.size();
  return farFigures(
      plan_, [&](std::size_t k, std::uint32_t c) { return x[k * n + c]; }, run_, impedance_, hz, nTheta,
      nPhi);
}

// Not used by the solver: it lets a test compare the transform with PhasorBank to 1e-9, without the half
// floats that would hide a small error in the time stamps.
std::vector<std::complex<double>> recordDft(const std::vector<fdtd::PhasorChannel>& channels,
                                            const std::vector<std::vector<float>>& samples, double dt,
                                            std::size_t interval, const std::vector<double>& hz) {
  fdtd::PhasorBank bank;
  const std::size_t list = bank.add(channels, hz);
  for (std::size_t s = 0; s < samples.size(); ++s)
    accumulate(bank, list, s, dt, interval,
               [&](std::size_t c) { return static_cast<double>(samples[s][c]); });
  std::vector<std::complex<double>> out;
  for (std::size_t k = 0; k < hz.size(); ++k)
    for (std::size_t c = 0; c < channels.size(); ++c)
      out.push_back(bank.phasor(list, k, c));
  return out;
}

// Why the figures come from here for both paths: gain and efficiency use the accepted power measured strip by
// strip, and two copies of that rule would drift apart. A negative accepted power (a numerical zero far from
// resonance) is taken as zero.
std::vector<FarResult> farFigures(
    const fdtd::NtffPlan& plan, const std::function<std::complex<double>(std::size_t, std::uint32_t)>& phasor,
    const sim::RunResult& r, double impedanceOhm, const std::vector<double>& hz, int nTheta, int nPhi) {
  const auto s11 = fdtd::s11FromPort(r.portVoltage, r.portSource, r.dt, hz, impedanceOhm);
  const auto vs = fdtd::sourceSpectrum(r.portSource, r.dt, hz);
  const auto accepted = fdtd::acceptedPower(r.stripVoltage, r.portSource, r.dt, r.stripResistance, hz);
  std::vector<FarResult> out;
  for (std::size_t k = 0; k < hz.size(); ++k) {
    FarResult fr;
    fr.frequencyHz = hz[k];
    fr.field = fdtd::farField(
        plan, [&](std::uint32_t ch) { return phasor(k, ch); }, hz[k], static_cast<std::size_t>(nTheta),
        static_cast<std::size_t>(nPhi));
    fr.figures = fdtd::antennaFigures(fr.field, vs[k], s11.s11[k], impedanceOhm, std::max(accepted[k], 0.0));
    fr.s11Db = 20 * std::log10(std::max(std::abs(s11.s11[k]), 1e-6));
    out.push_back(std::move(fr));
  }
  return out;
}

} // namespace app
