#include "app/results.hpp"

#include "app/build_info.hpp"

#include <cstdio>
#include <cstdlib>
#include <fstream>

namespace fs = std::filesystem;

namespace app {

void writeText(const fs::path& file, const std::string& text) {
  std::ofstream out(file, std::ios::binary);
  out << text;
  out.flush();
  if (!out)
    throw std::runtime_error("could not write " + file.string() + " (is the disk full?)");
}

void writeResults(const fs::path& runDir, const std::string& boardText, const board::Snapshot& snapshot,
                  const Settings& settings, const Prepared& prepared, const Estimate& estimate,
                  const sim::RunResult& result, const std::string& backendName) {
  const Variant& variant = settings.currentVariant();
  {
    std::ofstream out(runDir / "s11.s1p");
    fdtd::writeTouchstone(out, result.s,
                          "kicad-em-fdtd S11, board " + snapshot.boardName + ", profile " +
                              settings.text("profile"));
  }
  std::ofstream(runDir / "settings.json") << settings.toJson();
  writeText(runDir / "board.json", boardText);

  std::ofstream sum(runDir / "summary.txt");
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
      << "steps: " << result.steps << ", time step " << result.dt * 1e12 << " ps, backend " << backendName
      << "\n";
  for (const std::string& key : settings.modifiedKeys())
    sum << "changed from default: " << key << "\n";
  sum << endLine(result) << "\n";
  for (const std::string& n : prepared.model.notes)
    sum << "note: " << n << "\n";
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
  return "WARNING: the run was cut short by the step limit" + rest + " Raise " + r.limitedBy +
         ", or, if the signal no longer falls, decay_threshold.";
}

std::string endLine(const sim::RunResult& r) {
  if (const std::string w = limitWarning(r); !w.empty())
    return "note: " + w;
  char level[32];
  std::snprintf(level, sizeof level, "%.2g", r.level);
  return std::string("ended: complete, with the signal at ") + level + " of its peak";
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
