// The macOS system UI font (San Francisco), found through CoreText. Its file is a variable font; the font atlas
// reads the default instance, which is the regular weight. If that file cannot be found, a static system font.
#import <AppKit/AppKit.h>
#import <CoreText/CoreText.h>

#include <climits>
#include <utility>

#include "viz/system_font.hpp"

namespace viz {

std::optional<SystemFont> systemUiFont() {
  @autoreleasepool {
    CTFontRef font = CTFontCreateUIFontForLanguage(kCTFontUIFontSystem, 13.0, nullptr);
    if (font) {
      CFURLRef url = static_cast<CFURLRef>(CTFontCopyAttribute(font, kCTFontURLAttribute));
      CFStringRef display = CTFontCopyDisplayName(font);
      SystemFont out;
      if (url) {
        char buf[PATH_MAX];
        if (CFURLGetFileSystemRepresentation(url, true, reinterpret_cast<UInt8*>(buf), sizeof buf))
          out.path = buf;
        CFRelease(url);
      }
      if (display) {
        char name[256];
        if (CFStringGetCString(display, name, sizeof name, kCFStringEncodingUTF8))
          out.name = name;
        CFRelease(display);
      }
      CFRelease(font);
      if (!out.path.empty() && !firstExistingFile({out.path.c_str()}).empty())
        return out;
    }
  }
  // Static fonts that ship with macOS, in the order of preference.
  const std::string path = firstExistingFile({"/System/Library/Fonts/SFNS.ttf", "/System/Library/Fonts/Helvetica.ttc",
                                              "/System/Library/Fonts/HelveticaNeue.ttc",
                                              "/Library/Fonts/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf"});
  if (path.empty())
    return std::nullopt;
  return SystemFont{path, 0, "macOS system font"};
}

// Apple Symbols (TrueType, sans) adds the operators and letterlike signs SF lacks (∝ ⇒ ∠ ℝ ∈); Geneva adds
// the subscript letters ᵢ ᵣ, which neither has. Coverage measured with fontTools on macOS 27
// (out/termmath-20261216, private): SF alone has 71 of 78 test symbols, SF with these two all 78.
std::vector<SystemFont> symbolFonts() {
  std::vector<SystemFont> out;
  for (const auto& [path, name] : {std::pair{"/System/Library/Fonts/Apple Symbols.ttf", "Apple Symbols"},
                                   std::pair{"/System/Library/Fonts/Geneva.ttf", "Geneva"}})
    if (!firstExistingFile({path}).empty())
      out.push_back(SystemFont{path, 0, name});
  return out;
}

} // namespace viz
