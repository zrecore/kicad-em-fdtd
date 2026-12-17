// The Windows system UI font: Segoe UI from the Fonts folder (Windows 10 and later), else Tahoma or Arial.
// Not built or run on the machine this was written on; it is plain Win32 and std::filesystem.
#include <windows.h>

#include <string>
#include <tuple>

#include "viz/system_font.hpp"

namespace viz {

namespace {

// The Windows Fonts folder, ending in a path separator, or empty when the Windows folder cannot be read or is
// not ASCII (it is ASCII on every supported setup; anything else is skipped rather than converted).
std::string fontsFolder() {
  wchar_t dir[MAX_PATH];
  const UINT n = GetWindowsDirectoryW(dir, MAX_PATH);
  if (n == 0 || n >= MAX_PATH)
    return {};
  std::string base;
  for (wchar_t c : std::wstring(dir, n))
    if (c < 128)
      base += static_cast<char>(c);
    else
      return {};
  return base + "\\Fonts\\";
}

} // namespace

std::optional<SystemFont> systemUiFont() {
  const std::string base = fontsFolder();
  if (base.empty())
    return std::nullopt;
  struct Candidate {
    const char* file;
    const char* name;
  };
  for (const Candidate& c : {Candidate{"segoeui.ttf", "Segoe UI"}, Candidate{"tahoma.ttf", "Tahoma"},
                             Candidate{"arial.ttf", "Arial"}}) {
    const std::string path = base + c.file;
    if (!firstExistingFile({path.c_str()}).empty())
      return SystemFont{path, 0, c.name};
  }
  return std::nullopt;
}

// Segoe UI Symbol, then Cambria Math (face 1 of cambria.ttc): the fonts Windows itself uses for symbols and
// math. Their coverage of kUiSymbols was not measured, and this was not built on the machine it was written
// on.
std::vector<SystemFont> symbolFonts() {
  std::vector<SystemFont> out;
  const std::string base = fontsFolder();
  if (base.empty())
    return out;
  for (const auto& [file, index, name] :
       {std::tuple{"seguisym.ttf", 0, "Segoe UI Symbol"}, std::tuple{"cambria.ttc", 1, "Cambria Math"}}) {
    const std::string path = base + file;
    if (!firstExistingFile({path.c_str()}).empty())
      out.push_back(SystemFont{path, index, name});
  }
  return out;
}

} // namespace viz
