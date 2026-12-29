#include "app/paths.hpp"

#include <chrono>
#include <cstdlib>
#include <ctime>
#include <fstream>
#include <sstream>
#include <stdexcept>

#include "app/settings.hpp"

namespace fs = std::filesystem;

namespace app {

fs::path userConfigDir() {
  if (const char* xdg = std::getenv("XDG_CONFIG_HOME"); xdg && *xdg)
    return fs::path(xdg) / "kicad-em-fdtd";
#if defined(_WIN32)
  if (const char* appdata = std::getenv("APPDATA"))
    return fs::path(appdata) / "kicad-em-fdtd";
#elif defined(__APPLE__)
  if (const char* home = std::getenv("HOME"))
    return fs::path(home) / "Library" / "Application Support" / "kicad-em-fdtd";
#endif
  if (const char* home = std::getenv("HOME"))
    return fs::path(home) / ".config" / "kicad-em-fdtd";
  return fs::current_path() / "kicad-em-fdtd-config";
}

ProjectPaths::ProjectPaths(const fs::path& projectDir) {
  if (!fs::is_directory(projectDir))
    throw SettingsError("project folder does not exist: " + projectDir.string());
  for (const auto& part : projectDir)
    if (part.string().size() >= 8 && part.string().compare(part.string().size() - 8, 8, "-backups") == 0)
      throw SettingsError("refusing to write inside a KiCAD backups folder: " + projectDir.string());
  root = projectDir / "em-fdtd";
  settingsFile = root / "settings.json";
  selectionFile = root / "selection.json";
  resultsRoot = root / "results";
  antennaRulesFile = root / "antenna_rules.json";
}

fs::path ProjectPaths::newRunDir(const std::string& stamp) const {
  fs::create_directories(resultsRoot);
  // create_directory says whether this call made the folder: a name another run took between a check and the
  // creation is never handed out twice (the 2026-12-28 audit, 6.1: exists() then create_directory() did)
  for (int n = 1;; ++n) {
    const fs::path dir = resultsRoot / ("run-" + stamp + (n == 1 ? std::string() : "-" + std::to_string(n)));
    if (fs::create_directory(dir))
      return dir;
  }
}

std::string timestamp() {
  const std::time_t t = std::chrono::system_clock::to_time_t(std::chrono::system_clock::now());
  char buf[32];
  std::strftime(buf, sizeof buf, "%Y%m%d-%H%M%S", std::localtime(&t));
  return buf;
}

namespace {

// The whole of a regular file, in text or binary mode, never more than maxBytes: refused (std::runtime_error)
// when it is not a regular file (a FIFO, /dev/zero and /dev/stdin have no size to check and never end: the
// review of PR #20), when its size is above maxBytes, and when it grows past maxBytes while it is read (read
// in 1 MiB pieces, so the cap holds whatever the size said).
std::string readWholeFile(const std::filesystem::path& file, std::uintmax_t maxBytes,
                          std::ios::openmode mode) {
  std::error_code ec;
  if (!std::filesystem::is_regular_file(file, ec))
    throw std::runtime_error(ec || !std::filesystem::exists(file, ec)
                                 ? "cannot open " + file.string()
                                 : file.string() + " is not a regular file");
  const std::uintmax_t bytes = std::filesystem::file_size(file, ec);
  auto tooLarge = [&](std::uintmax_t n) {
    return std::runtime_error(file.string() + " is " + std::to_string(n) +
                              " bytes or more, more than the largest file read whole (" +
                              std::to_string(maxBytes) + ")");
  };
  if (ec)
    throw std::runtime_error("cannot read the size of " + file.string());
  if (bytes > maxBytes)
    throw tooLarge(bytes);
  std::ifstream in(file, mode);
  if (!in)
    throw std::runtime_error("cannot open " + file.string());
  std::string out;
  out.reserve(static_cast<std::size_t>(bytes));
  std::string piece(std::size_t{1024} * 1024, '\0'); // 1 MiB
  while (in.read(piece.data(), static_cast<std::streamsize>(piece.size())) || in.gcount() > 0) {
    out.append(piece.data(), static_cast<std::size_t>(in.gcount()));
    if (out.size() > maxBytes)
      throw tooLarge(out.size());
  }
  return out;
}

} // namespace

std::string readTextFile(const std::filesystem::path& file, std::uintmax_t maxBytes) {
  return readWholeFile(file, maxBytes, std::ios::in);
}

std::string readBinaryFile(const std::filesystem::path& file, std::uintmax_t maxBytes) {
  return readWholeFile(file, maxBytes, std::ios::in | std::ios::binary);
}

} // namespace app
