#include "app/results.hpp"

#include "app/build_info.hpp"
#include "app/durable_file.hpp"
#include "app/host_memory.hpp"
#include "app/mesh_report.hpp"
#include "app/port_record.hpp"
#include "core/parallel.hpp"

#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <sstream>

namespace fs = std::filesystem;

namespace app {

void writeText(const fs::path& file, const std::string& text) {
  writeFileAtomic(file, text);
}

std::string touchstoneText(const fdtd::SParam1& s, const std::string& boardName, const std::string& profile) {
  std::ostringstream out;
  fdtd::writeTouchstone(out, s, "kicad-em-fdtd S11, board " + boardName + ", profile " + profile);
  return out.str();
}

void writeResults(const fs::path& runDir, const std::string& boardText, const board::Snapshot& snapshot,
                  const Settings& settings, const Prepared& prepared, const Estimate& estimate,
                  const sim::RunResult& result, const std::string& backendName) {
  const Variant& variant = settings.currentVariant();
  // s11.s1p is staged first and appears last, when every other file is whole: the farm worker and a saved
  // run's reader take a present s11.s1p as a finished run (the 2026-12-28 audit, 3.5). Text mode, as the
  // std::ofstream these were written with (a Windows run's bytes stay the same).
  DurableFile s11(runDir / "s11.s1p", FileMode::Text);
  s11.write(touchstoneText(result.s, snapshot.boardName, settings.text("profile")));
  s11.finish();
  writeFileAtomic(runDir / "settings.json", settings.toJson(app::Scope::Board), FileMode::Text);
  writeText(runDir / "board.json", boardText);
  writeMeshReport(runDir, prepared);

  std::ostringstream sum;
  const fdtd::Grid& g = prepared.model.grid;
  sum << "kicad-em-fdtd run summary\n"
      << "board: " << snapshot.boardName << "\n"
      << "profile: " << settings.text("profile") << " / " << variant.name << " [" << variant.status << "]\n"
      << "source of the band: " << variant.source << "\n"
      << "band of interest: " << prepared.plan.bandHz[0] * 1e-9 << " to " << prepared.plan.bandHz[1] * 1e-9
      << " GHz\n"
      << "S11 reported: " << prepared.plan.sweepHz[0] * 1e-9 << " to " << prepared.plan.sweepHz[1] * 1e-9
      << " GHz\n"
      << "grid: " << g.cells(fdtd::X) << " x " << g.cells(fdtd::Y) << " x " << g.cells(fdtd::Z)
      << " cells, smallest cell " << estimate.smallestCell * 1e3 << " mm\n"
      << "solver build: " << buildInfoLine() << "\n"
      << "CPU threads: " << core::threadBudgetText() << "\n"
      << "steps: " << result.steps << ", time step " << result.dt * 1e12 << " ps, backend " << backendName
      << "\n";
  sum << hostMemoryLine(hostMemoryPeak()) << "\n";
  for (const std::string& key : settings.modifiedKeys())
    sum << "changed from default: " << key << "\n";
  sum << endLine(result) << "\n";
  if (const std::string c = resonanceCheck(result.s); !c.empty())
    sum << c << "\n";
  for (const std::string& n : prepared.model.notes)
    sum << "note: " << n << "\n";
  sum << snapCountLine(prepared.model) << "\n";
  writeDeviceNotes(sum, result);
  // after everything else, so a record that cannot be written costs only itself (a note says why)
  if (const std::string line = savePortRecordIfAsked(runDir, settings, prepared, result).summaryLine();
      !line.empty())
    sum << line << "\n";
  writeFileAtomic(runDir / "summary.txt", sum.str(), FileMode::Text);
  s11.publish();
}

std::string resonanceCheck(const fdtd::SParam1& s) {
  const std::size_t n = s.s11.size();
  if (n < 3)
    return {};
  std::size_t deepest = 0;
  bool crosses = false;
  double prevX = 0;
  for (std::size_t i = 0; i < n; ++i) {
    if (std::abs(s.s11[i]) < std::abs(s.s11[deepest]))
      deepest = i;
    const std::complex<double> g = s.s11[i];
    const double x = std::abs(1.0 - g) > 1e-12 ? (s.referenceOhm * (1.0 + g) / (1.0 - g)).imag() : 0.0;
    if (i > 0 && (prevX == 0 || prevX * x < 0)) // as scripts/antenna/match.py's resonances
      crosses = true;
    prevX = x;
  }
  const double db = 20 * std::log10(std::max(std::abs(s.s11[deepest]), 1e-30));
  const bool atEdge = deepest == 0 || deepest + 1 == n;
  if (db <= -1.0 && (crosses || !atEdge))
    return {};
  char buf[480];
  std::snprintf(
      buf, sizeof buf,
      "check: no resonance in the sweep: |S11| is deepest at %.4f GHz (%.2f dB)%s and the reactance "
      "%s; nothing in the model %s between %.3f and %.3f GHz. Expected for an open or shorted "
      "control; for an antenna, it is missing from the model (a chip antenna's interior is not in the "
      "board file) or far off this band",
      s.frequenciesHz[deepest] * 1e-9, db, atEdge ? ", at an end of the sweep" : "",
      crosses ? "crosses zero" : "never crosses zero",
      db > -1.0 ? "radiates or absorbs much (almost all power returns)" : "resonates",
      s.frequenciesHz.front() * 1e-9, s.frequenciesHz.back() * 1e-9);
  return buf;
}

std::string limitWarning(const sim::RunResult& r) {
  if (r.silent)
    return "WARNING: the port saw no voltage at all: it is shorted, or it drives nothing. S11 means nothing.";
  if (!r.atLimit && !r.stopped)
    return {};
  char level[32];
  std::snprintf(level, sizeof level, "%.2g", r.level);
  const std::string rest = " (" + std::to_string(r.steps) + " steps): the signal was still at " + level +
                           " of its peak, so S11 and the resonances are not complete.";
  if (r.stopped)
    return "WARNING: the run was cut short when it was stopped" + rest;
  const std::string head = "WARNING: the run was cut short by the step limit" + rest;
  if (r.stepsMore > 0) { // from the decay the run measured (sim/ring_down.hpp, stepsMoreToLevel)
    char more[200];
    if (r.limitedBy == "max_steps") { // what to set: 10 % spare, rounded up to 10 000
      const double total = std::ceil((static_cast<double>(r.steps) + r.stepsMore) * 1.1 / 1e4) * 1e4;
      std::snprintf(
          more, sizeof more,
          " At the rate it was still falling it needed about %.0f more steps: set max_steps to about "
          "%.0f (a farm job is also held to the farm's own step limit, docs/farm.md).",
          std::round(r.stepsMore / 1e3) * 1e3, total);
    } else { // another setting set the limit (far_field_max_mb: a recording's size): it is in its own units
      std::snprintf(more, sizeof more,
                    " At the rate it was still falling it needed about %.0f more steps: raise %s, which set "
                    "this limit.",
                    std::round(r.stepsMore / 1e3) * 1e3, r.limitedBy.c_str());
    }
    return head + more;
  }
  if (r.stepsMore < 0)
    return head + " It was no longer falling, or too slowly to end within 1e9 steps, so raising " +
           r.limitedBy +
           " would not end it: raise decay_threshold, or look for a resonance with almost no loss.";
  return head + " Raise " + r.limitedBy + ", or, if the signal no longer falls, decay_threshold.";
}

std::string endLine(const sim::RunResult& r) {
  if (const std::string w = limitWarning(r); !w.empty())
    return "note: " + w;
  char level[32];
  std::snprintf(level, sizeof level, "%.2g", r.level);
  return std::string("ended: complete, with the signal at ") + level + " of its peak";
}

// See the header.
void writeDeviceNotes(std::ostream& out, const sim::RunResult& result) {
  for (const std::string& n : result.deviceNotes) // e.g. "card sensors: ..." (the TinyGPU card sensors)
    out << n << "\n";
}

std::optional<bool> savedComplete(const fs::path& runDir) {
  if (!savedWarning(runDir).empty())
    return false;
  std::ifstream in(runDir / "summary.txt");
  for (std::string line; std::getline(in, line);)
    if (line.starts_with("ended: complete"))
      return true;
  return std::nullopt;
}

std::string savedWarning(const fs::path& runDir) {
  std::ifstream in(runDir / "summary.txt");
  for (std::string line; std::getline(in, line);)
    for (const char* known : {"WARNING: the run was cut short", "WARNING: the port saw no voltage"})
      if (const auto at = line.find(known); at != std::string::npos) {
        while (!line.empty() && (line.back() == '\r' || line.back() == '\n'))
          line.pop_back();
        return line.substr(at);
      }
  return {};
}

bool openFolder(const fs::path& dir) {
#if defined(__APPLE__)
  const std::string cmd = "open \"" + dir.string() + "\"";
#elif defined(_WIN32)
  const std::string cmd = "explorer \"" + dir.string() + "\"";
#else
  const std::string cmd = "xdg-open \"" + dir.string() + "\"";
#endif
  return std::system(cmd.c_str()) == 0;
}

} // namespace app
