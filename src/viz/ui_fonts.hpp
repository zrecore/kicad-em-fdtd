// The window's font atlas: the system UI font, then fonts that fill in the math symbols and unit signs it
// lacks, then ImGui's built-in font. Dear ImGui (1.91) loads only the characters named before the atlas is
// built, and draws "?" for any other, so the ranges here decide what a part value like "600Ω" looks like.
#pragma once

#include <string>
#include <string_view>
#include <vector>

struct ImFont;
struct ImGuiIO;

namespace viz {

// The symbols the window promises to draw: unit signs (both Ω, both µ), the Greek letters of field and
// circuit quantities, operators, arrows, sub/superscript digits and the subscript letters ₙ ₘ ₓ ᵢ ᵣ.
// Checked on macOS against the system fonts (tests/cpu/ui_fonts_test.cpp). Not promised: other subscript
// letters (Unicode has none for b c d f g q w y z, or for capitals), combining marks (ImGui places no
// accents), and any two-dimensional layout (fractions, stacked scripts): equations are written on one line.
inline constexpr std::string_view kUiSymbols =
    // Ω (Greek) Ω (ohm sign) µ (micro sign) μ (Greek) ° ± × · ÷ ² ³ ¹ ½
    "\u03a9\u2126\u00b5\u03bc\u00b0\u00b1\u00d7\u00b7\u00f7\u00b2\u00b3\u00b9\u00bd"
    // ε δ λ Γ ψ σ α κ η φ θ ω π Δ
    "\u03b5\u03b4\u03bb\u0393\u03c8\u03c3\u03b1\u03ba\u03b7\u03c6\u03b8\u03c9\u03c0\u0394"
    // ∂ ∇ ∞ √ ∑ ∫ ≈ ≠ ≤ ≥ ∝ − (minus)
    "\u2202\u2207\u221e\u221a\u2211\u222b\u2248\u2260\u2264\u2265\u221d\u2212"
    // → ← ↔ ⇒ ∠ ‖ ′ ″ ⁄ ℝ ∈ ⌀ ∼
    "\u2192\u2190\u2194\u21d2\u2220\u2016\u2032\u2033\u2044\u211d\u2208\u2300\u223c"
    // ₀ to ₉ ₊ ₋ ₙ ₘ ₓ ᵢ ᵣ
    "\u2080\u2081\u2082\u2083\u2084\u2085\u2086\u2087\u2088\u2089\u208a\u208b\u2099\u2098\u2093"
    "\u1d62\u1d63"
    // ⁰ ⁴ to ⁹ ⁺ ⁻ ⁿ
    "\u2070\u2074\u2075\u2076\u2077\u2078\u2079\u207a\u207b\u207f";

// Which font files went into the atlas, for logs and the test's message.
struct UiFontReport {
  std::string primary;                // the system UI font's name, or "built-in"
  std::vector<std::string> fallbacks; // fonts merged behind it for the symbols, in order
  std::string summary() const;        // "SF Pro + Apple Symbols, Geneva, built-in"
};

// (Re)builds `io`'s font atlas at `size` pixels and the physical-pixel `density`. `system`: the system UI
// font first (else ImGui's built-in font first, which keeps ASCII metrics fixed for the screenshot checks).
// Either way the symbol fonts of this platform are merged behind it for the characters it lacks, then the
// font not used first (built-in or system UI font). A font that does not load is skipped. Does not build
// the texture (the renderer does).
UiFontReport buildUiFonts(ImGuiIO& io, float size, float density, bool system);

// The characters of UTF-8 `text` that `font` has no glyph for (it would draw them as "?"), each once, in the
// order met. A broken UTF-8 sequence counts as U+FFFD; a character above U+FFFF is always missing (the atlas
// holds 16-bit characters).
std::vector<char32_t> missingGlyphs(ImFont& font, std::string_view text);

// "U+03A9 Ω, U+2126 Ω": characters for a message.
std::string describeCodepoints(const std::vector<char32_t>& codepoints);

// One character as UTF-8.
std::string utf8(char32_t c);

} // namespace viz
