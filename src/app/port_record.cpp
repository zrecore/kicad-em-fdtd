#include "app/port_record.hpp"

#include <bit>
#include <cstring>
#include <fstream>
#include <optional>
#include <stdexcept>
#include <string>

#include <nlohmann/json.hpp>

#include "app/paths.hpp"
#include "app/prepare.hpp"
#include "app/settings.hpp"
#include "core/checked.hpp"
#include "sim/ring_down.hpp"

namespace fs = std::filesystem;

namespace app {
namespace {

constexpr char kMagic[8] = {'E', 'M', 'F', 'D', 'T', 'D', 'P', 'R'};
constexpr std::uint32_t kVersion = 1;

// Appends `v` to `out` as 4 little-endian bytes.
void putU32(std::string& out, std::uint32_t v) {
  for (unsigned i = 0; i < 4; ++i)
    out.push_back(static_cast<char>((v >> (8U * i)) & 0xFFU));
}

// The little-endian uint32 at `p`.
std::uint32_t getU32(const unsigned char* p) {
  std::uint32_t v = 0;
  for (unsigned i = 0; i < 4; ++i)
    v |= static_cast<std::uint32_t>(p[i]) << (8U * i);
  return v;
}

// Writes `v` as little-endian float64 values; byte-swaps on a big-endian host (none is built for today).
void writeColumn(std::ofstream& out, const std::vector<double>& v) {
  if constexpr (std::endian::native == std::endian::little) {
    out.write(reinterpret_cast<const char*>(v.data()),
              static_cast<std::streamsize>(v.size() * sizeof(double)));
  } else {
    for (const double x : v) {
      const auto u = std::bit_cast<std::uint64_t>(x);
      char b[8];
      for (unsigned i = 0; i < 8; ++i)
        b[i] = static_cast<char>((u >> (8U * i)) & 0xFFU);
      out.write(b, 8);
    }
  }
}

// Reads `n` little-endian float64 values from `p`.
std::vector<double> readColumn(const unsigned char* p, std::size_t n) {
  std::vector<double> v(n);
  for (std::size_t k = 0; k < n; ++k) {
    std::uint64_t u = 0;
    for (unsigned i = 0; i < 8; ++i)
      u |= static_cast<std::uint64_t>(p[8 * k + i]) << (8U * i);
    v[k] = std::bit_cast<double>(u);
  }
  return v;
}

// How the run ended, in the header's words.
const char* endedWord(const sim::RunResult& r) {
  if (r.silent)
    return "silent";
  if (r.stopped)
    return "stopped";
  if (r.atLimit)
    return "step_limit";
  return "complete";
}

} // namespace

PortRecordFacts portRecordFacts(const Prepared& prepared) {
  const sim::RunOptions& o = prepared.options;
  PortRecordFacts f;
  if (!prepared.model.ports.empty()) {
    f.port = prepared.model.ports.front().name;
    f.referenceOhm = prepared.model.ports.front().impedance;
  }
  f.sweepHz[0] = o.fMinHz;
  f.sweepHz[1] = o.fMaxHz;
  f.excitationHz[0] = o.excitationMinHz > 0 ? o.excitationMinHz : o.fMinHz; // as sim::excitationPulse
  f.excitationHz[1] = o.excitationMaxHz > 0 ? o.excitationMaxHz : o.fMaxHz;
  f.decayThreshold = o.decay;
  f.stopWindowS = sim::ringDownSeconds(sim::slowestHz(f.excitationHz[0], o.fMinHz, f.excitationHz[1]));
  return f;
}

std::uint64_t portRecordDataBytes(std::size_t steps, std::size_t strips) {
  // checked: a header's counts whose product wrapped to the file's size once passed the size check and sized
  // the columns (out/resource-audit-20261228/REPORT.md, 1.5)
  const auto columns = core::checkedAdd(2, strips);
  const auto bytes = columns ? core::checkedProduct({8, steps, *columns}) : std::nullopt;
  if (!bytes)
    throw std::runtime_error("a port record of " + std::to_string(steps) + " steps and " +
                             std::to_string(strips) + " strips is larger than 2^64 bytes");
  return *bytes;
}

std::uint64_t writePortRecord(const fs::path& file, const sim::RunResult& r, const PortRecordFacts& facts) {
  const std::size_t steps = r.portVoltage.size();
  if (r.portSource.size() != steps)
    throw std::runtime_error("the port's voltage and source histories have different lengths");
  for (const auto& s : r.stripVoltage)
    if (s.size() != steps)
      throw std::runtime_error("a strip's voltage history has another length than the port's");
  nlohmann::json h; // std::map underneath: keys in sorted order, so the same run writes the same bytes
  h["format"] = "kicad-em-fdtd.port_record";
  h["version"] = kVersion;
  h["byte_order"] = "little";
  h["port"] = facts.port;
  h["steps"] = steps;
  h["dt_s"] = r.dt;
  h["strips"] = r.stripVoltage.size();
  nlohmann::json columns = {"voltage", "source"};
  nlohmann::json offsets = {{"voltage", 1.0}, {"source", 0.5}};
  for (std::size_t k = 0; k < r.stripVoltage.size(); ++k) {
    columns.push_back("strip" + std::to_string(k));
    offsets["strip" + std::to_string(k)] = 1.0;
  }
  h["columns"] = columns;
  h["time_offset_steps"] = offsets;
  h["units"] = "V";
  h["reference_ohm"] = facts.referenceOhm;
  h["strip_resistance_ohm"] = r.stripResistance;
  h["sweep_hz"] = {facts.sweepHz[0], facts.sweepHz[1]};
  h["excitation_hz"] = {facts.excitationHz[0], facts.excitationHz[1]};
  h["decay_threshold"] = facts.decayThreshold;
  h["stop_window_s"] = facts.stopWindowS;
  h["ended"] = endedWord(r);
  h["level"] = r.level;
  std::string text = h.dump();
  text.append((8 - text.size() % 8) % 8, ' '); // the data starts on an 8-byte boundary
  std::string head(kMagic, sizeof kMagic);
  putU32(head, kVersion);
  putU32(head, static_cast<std::uint32_t>(text.size()));
  {
    std::ofstream out(file, std::ios::binary | std::ios::trunc);
    out.write(head.data(), static_cast<std::streamsize>(head.size()));
    out.write(text.data(), static_cast<std::streamsize>(text.size()));
    writeColumn(out, r.portVoltage);
    writeColumn(out, r.portSource);
    for (const auto& s : r.stripVoltage)
      writeColumn(out, s);
    out.flush();
    if (out)
      return head.size() + text.size() + portRecordDataBytes(steps, r.stripVoltage.size());
  }
  std::error_code ec;
  fs::remove(file, ec); // a cut record must not look like a whole one
  throw std::runtime_error("could not write " + file.string() + " (is the disk full?)");
}

PortRecord readPortRecord(const fs::path& file) {
  // the whole file, size-capped before it is read (app::readBinaryFile; the review of PR #20)
  return parsePortRecord(readBinaryFile(file), file.string());
}

PortRecord parsePortRecord(std::string_view bytes, const std::string& name) {
  const auto* p = reinterpret_cast<const unsigned char*>(bytes.data());
  if (bytes.size() < 16 || std::memcmp(p, kMagic, sizeof kMagic) != 0)
    throw std::runtime_error(name + " is not a port record");
  if (getU32(p + 8) != kVersion)
    throw std::runtime_error(name + " is a port record of another version");
  const std::size_t hlen = getU32(p + 12);
  if (16 + hlen > bytes.size())
    throw std::runtime_error(name + " is cut short in its header");
  PortRecord rec;
  rec.headerJson = std::string(bytes.substr(16, hlen));
  const nlohmann::json h = nlohmann::json::parse(rec.headerJson);
  // a count is a JSON whole number of 0 or more, checked before it is converted: nlohmann converts a float
  // such as 3.3e98 to an integer by a cast, undefined behaviour (the fuzz target found it, docs/fuzzing.md)
  const auto count = [&](const char* key) {
    const nlohmann::json& v = h.at(key);
    if (!v.is_number_unsigned())
      throw std::runtime_error(name + ": the header's " + key + " is not a whole number of 0 or more");
    return v.get<std::size_t>();
  };
  rec.steps = count("steps");
  rec.strips = count("strips");
  rec.dt = h.at("dt_s").get<double>();
  // 0 steps make the data 0 bytes whatever the strip count, so the size check below cannot bound the strips:
  // a header of 0 steps and 2^60 strips once grew the strip list one empty column at a time (the review of
  // PR #20). A run always takes at least one step, so such a record is not ours.
  if (rec.steps == 0 && rec.strips > 0)
    throw std::runtime_error(name + " claims " + std::to_string(rec.strips) + " strips and no steps");
  if (bytes.size() != 16 + hlen + portRecordDataBytes(rec.steps, rec.strips))
    throw std::runtime_error(name + " holds another number of values than its header says");
  const unsigned char* d = p + 16 + hlen;
  const std::size_t column = 8 * rec.steps;
  rec.voltage = readColumn(d, rec.steps);
  rec.source = readColumn(d + column, rec.steps);
  for (std::size_t k = 0; k < rec.strips; ++k)
    rec.strip.push_back(readColumn(d + column * (2 + k), rec.steps));
  return rec;
}

std::string PortRecordOutcome::summaryLine() const {
  if (!asked)
    return {};
  if (!written)
    return "note: port record not written: " + note;
  return std::string("port record: ") + kPortRecordFile + ", " + std::to_string(bytes) + " bytes (" +
         std::to_string(steps) + " steps of the driven port's voltage, source and " + std::to_string(strips) +
         " strip voltage(s), float64; scripts/port_record.py reads it)";
}

PortRecordOutcome savePortRecordIfAsked(const fs::path& runDir, const Settings& settings,
                                        const Prepared& prepared, const sim::RunResult& result) {
  PortRecordOutcome o;
  o.asked = settings.text("port_record") == "on";
  if (!o.asked)
    return o;
  try {
    o.bytes = writePortRecord(runDir / kPortRecordFile, result, portRecordFacts(prepared));
    o.written = true;
    o.steps = result.portVoltage.size();
    o.strips = result.stripVoltage.size();
  } catch (const std::exception& e) {
    o.note = e.what();
  }
  return o;
}

} // namespace app
