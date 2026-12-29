// The driven port's voltage record of a run (setting port_record, off by default): every step's port voltage,
// source voltage and strip voltages, saved in the run folder as port_record.f64 so the ringing can be studied
// after the run (scripts/port_record.py; docs/trust.md, the stop-rule row: no saved run kept its port
// voltage). Output only: it is written from the RunResult after the solve and changes nothing the run
// computes.
//
// Format, version 1 (little-endian): 8 bytes "EMFDTDPR"; uint32 version; uint32 H, the header's length in
// bytes, a multiple of 8; H bytes of a JSON object, padded with spaces; then the columns the header names in
// "columns" (voltage, source, strip0, strip1, ...), each "steps" float64 values, one column after the other.
// Sample n of a column is at time (n + time_offset_steps[column]) * dt_s: the voltage and the strips after
// step n, (n + 1) dt; the source at mid-step, (n + 1/2) dt (fdtd/sparam.hpp). Binary and not CSV: 8 bytes a
// value against about 25 as text, and exact, so S11 can be recomputed from it bit for bit and a resumed run's
// record compared byte for byte. The header holds nothing that depends on when or where the run was made (no
// time, no path), so a run resumed from a checkpoint writes the same file as one left alone.
#pragma once
#include <cstdint>
#include <filesystem>
#include <string>
#include <string_view>
#include <vector>

#include "sim/simulation.hpp"

namespace app {

struct Prepared;
class Settings;

inline constexpr const char* kPortRecordFile = "port_record.f64";

// What the header says beyond the result itself: the port and the run's band (from the run's options).
struct PortRecordFacts {
  std::string port;          // the driven port's name
  double referenceOhm = 50;  // its impedance, the S11 reference
  double sweepHz[2]{};       // the reported S11 sweep
  double excitationHz[2]{};  // the source's band (the sweep's when no excitation band is set)
  double decayThreshold = 0; // the stop rule's level
  double stopWindowS = 0;    // the span the stop rule judges the decay over (sim/ring_down.hpp)
};

// A record read back (tests; scripts/port_record.py is the reader for studies).
struct PortRecord {
  std::string headerJson;
  std::size_t steps = 0, strips = 0;
  double dt = 0;
  std::vector<double> voltage, source;
  std::vector<std::vector<double>> strip;
};

// The facts of a prepared run's driven port and band.
PortRecordFacts portRecordFacts(const Prepared& prepared);

// Bytes of the data a record of `steps` steps with `strips` strips holds, without its header (under 1 kB):
// 8 (2 + strips) per step. Throws std::runtime_error when that does not fit in 64 bits.
std::uint64_t portRecordDataBytes(std::size_t steps, std::size_t strips);

// Writes the record of `result` to `file`; returns its size in bytes. Throws std::runtime_error if it cannot
// be written whole (the file is then removed), or if the result's histories have different lengths.
std::uint64_t writePortRecord(const std::filesystem::path& file, const sim::RunResult& result,
                              const PortRecordFacts& facts);

// Reads a record written by writePortRecord; throws std::runtime_error for another format or a cut file.
PortRecord readPortRecord(const std::filesystem::path& file);
// The same from the record's bytes (the whole file as written); `name` (the file's) begins each refusal, so
// both forms refuse with the same words. The fuzz target drives this one (fuzz/, docs/fuzzing.md). Throws
// std::runtime_error for another format, a cut record or a header that does not match its data, and
// nlohmann::json::exception for a header that is not JSON of the expected types.
PortRecord parsePortRecord(std::string_view bytes, const std::string& name);

// What a run did about its record, for its summary and its JSON document.
struct PortRecordOutcome {
  bool asked = false, written = false;
  std::uint64_t bytes = 0;
  std::size_t steps = 0, strips = 0;
  std::string note; // why it was not written, when asked
  // The summary line: "port record: port_record.f64, N bytes, ..." or "note: port record not written: ...";
  // empty when not asked.
  std::string summaryLine() const;
};

// Writes runDir/port_record.f64 if the setting port_record is on; a failure becomes the outcome's note, never
// an exception, so the run's other results stand.
PortRecordOutcome savePortRecordIfAsked(const std::filesystem::path& runDir, const Settings& settings,
                                        const Prepared& prepared, const sim::RunResult& result);

} // namespace app
