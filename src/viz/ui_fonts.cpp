#include "viz/ui_fonts.hpp"

#include <imgui.h>

#include <algorithm>
#include <cstdio>
#include <utility>

#include "viz/system_font.hpp"

namespace viz {

namespace {

// The atlas's characters: ImGui's default range (ASCII, Latin-1), the whole blocks a board's own text is
// likely to use (Greek, so any letter in a net name or value draws; dashes, bullets and the ellipsis; sub-
// and superscripts), and kUiSymbols for the operators, arrows and letterlike signs. The whole operator, arrow
// and letterlike blocks were measured and left out: 912 glyphs instead of this set's few hundred, a 512 x
// 1024 atlas at the default text size and 1024 x 2048 at twice that (out/termmath-20261216, private). Built
// once: ImGui keeps the pointer until the atlas is rebuilt.
const ImWchar* glyphRanges(ImFontAtlas& atlas) {
  static const ImVector<ImWchar> ranges = [&atlas] {
    static const ImWchar blocks[] = {0x0370, 0x03ff, 0x1d62, 0x1d6a, 0x2010, 0x205e, 0x2070, 0x209f, 0};
    ImFontGlyphRangesBuilder builder;
    builder.AddRanges(atlas.GetGlyphRangesDefault());
    builder.AddRanges(blocks);
    builder.AddText(kUiSymbols.data(), kUiSymbols.data() + kUiSymbols.size());
    ImVector<ImWchar> out;
    builder.BuildRanges(&out);
    return out;
  }();
  return ranges.Data;
}

// One UTF-8 character starting at `text[i]`: its code point and byte length, or U+FFFD and one byte for a
// broken sequence (a stray continuation byte, a bad lead byte, a sequence cut short or interrupted).
std::pair<char32_t, std::size_t> decode(std::string_view text, std::size_t i) {
  const unsigned b = static_cast<unsigned char>(text[i]); // unsigned throughout: bit operations only
  char32_t c = 0;
  std::size_t len = 0;
  if (b < 0x80u)
    return {b, 1};
  if ((b >> 5u) == 0x6u) {
    c = b & 0x1fu;
    len = 2;
  } else if ((b >> 4u) == 0xeu) {
    c = b & 0x0fu;
    len = 3;
  } else if ((b >> 3u) == 0x1eu) {
    c = b & 0x07u;
    len = 4;
  } else
    return {0xfffd, 1};
  if (i + len > text.size())
    return {0xfffd, 1};
  for (std::size_t k = 1; k < len; ++k) {
    const unsigned t = static_cast<unsigned char>(text[i + k]);
    if ((t >> 6u) != 0x2u)
      return {0xfffd, 1};
    c = (c << 6u) | (t & 0x3fu);
  }
  return {c, len};
}

} // namespace

// "Primary + first fallback, second fallback": the fonts in atlas order, for logs and messages.
std::string UiFontReport::summary() const {
  std::string s = primary;
  for (std::size_t i = 0; i < fallbacks.size(); ++i)
    s += (i == 0 ? " + " : ", ") + fallbacks[i];
  return s;
}

UiFontReport buildUiFonts(ImGuiIO& io, float size, float density, bool system) {
  io.Fonts->Clear();
  UiFontReport report;
  const ImWchar* ranges = glyphRanges(*io.Fonts);
  bool empty = true; // nothing in the atlas yet: the next font is the base, later ones merge into it
  const auto addFile = [&](const SystemFont& font) {
    ImFontConfig cfg;
    cfg.SizePixels = size;
    cfg.RasterizerDensity = density; // crisp text on a Retina display
    cfg.FontNo = font.index;
    cfg.OversampleH = density >= 2.0f ? 1 : 2;
    cfg.OversampleV = 1;
    cfg.MergeMode = !empty; // a merged font adds only the characters the fonts before it lack
    if (!io.Fonts->AddFontFromFileTTF(font.path.c_str(), size, &cfg, ranges))
      return false;
    empty = false;
    return true;
  };
  const auto addBuiltin = [&] {
    ImFontConfig cfg;
    cfg.SizePixels = size;
    cfg.RasterizerDensity = density;
    cfg.MergeMode = !empty;
    io.Fonts->AddFontDefault(&cfg);
    empty = false;
  };
  const auto uiFont = systemUiFont();
  const auto nameOf = [](const SystemFont& f) { return f.name.empty() ? f.path : f.name; };
  if (system && uiFont && addFile(*uiFont))
    report.primary = nameOf(*uiFont);
  const bool builtinFirst = empty;
  if (builtinFirst) {
    addBuiltin();
    report.primary = "built-in";
  }
  for (const SystemFont& font : symbolFonts())
    if (addFile(font))
      report.fallbacks.emplace_back(font.name);
  if (builtinFirst) {
    // The built-in font leads (its ASCII metrics stay fixed), but the system UI font still fills what the
    // symbol fonts lack: on macOS the subscripts ₙ ₘ are only in SF.
    if (uiFont && addFile(*uiFont))
      report.fallbacks.emplace_back(nameOf(*uiFont));
  } else {
    addBuiltin();
    report.fallbacks.emplace_back("built-in");
  }
  return report;
}

std::vector<char32_t> missingGlyphs(ImFont& font, std::string_view text) {
  std::vector<char32_t> out;
  for (std::size_t i = 0; i < text.size();) {
    const auto [c, len] = decode(text, i);
    i += len;
    if (c < 0x20 || c == 0x7f) // control characters (a newline in wrapped text) are not drawn as glyphs
      continue;
    const bool drawn = c <= 0xffff && font.FindGlyphNoFallback(static_cast<ImWchar>(c)) != nullptr;
    if (!drawn && std::ranges::find(out, c) == out.end())
      out.push_back(c);
  }
  return out;
}

std::string describeCodepoints(const std::vector<char32_t>& codepoints) {
  std::string s;
  for (const char32_t c : codepoints) {
    char hex[16];
    std::snprintf(hex, sizeof hex, "U+%04X ", static_cast<unsigned>(c));
    s += (s.empty() ? "" : ", ") + std::string(hex) + utf8(c);
  }
  return s;
}

std::string utf8(char32_t c) {
  const auto byte = [](char32_t v) { return static_cast<char>(static_cast<unsigned char>(v)); };
  std::string s;
  if (c < 0x80u)
    s += byte(c);
  else if (c < 0x800u) {
    s += byte(0xc0u | (c >> 6u));
    s += byte(0x80u | (c & 0x3fu));
  } else if (c < 0x10000u) {
    s += byte(0xe0u | (c >> 12u));
    s += byte(0x80u | ((c >> 6u) & 0x3fu));
    s += byte(0x80u | (c & 0x3fu));
  } else {
    s += byte(0xf0u | (c >> 18u));
    s += byte(0x80u | ((c >> 12u) & 0x3fu));
    s += byte(0x80u | ((c >> 6u) & 0x3fu));
    s += byte(0x80u | (c & 0x3fu));
  }
  return s;
}

} // namespace viz
