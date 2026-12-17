// The window's fonts (viz::buildUiFonts): which characters the real font atlas can draw. Part values and net
// names come from the user's board (KiCad writes "600Ω", "1.0μF"), and a missing character draws as "?".
#include <catch2/catch_test_macros.hpp>
#include <imgui.h>

#include <string>

#include "viz/ui_fonts.hpp"

namespace {

// Every printable ASCII and Latin-1 character as UTF-8 (U+0020..U+007E, U+00A0..U+00FF).
std::string latinText() {
  std::string s;
  for (char32_t c = 0x20; c <= 0xff; ++c)
    if (c < 0x7f || c >= 0xa0)
      s += viz::utf8(c);
  return s;
}

} // namespace

SCENARIO("The window's fonts draw the unit signs and math symbols a board or a result can contain") {
  for (const bool system : {true, false}) {
    GIVEN(std::string("the font atlas built as the window builds it, ") +
          (system ? "with the system font" : "with the built-in font (the screenshot checks' mode)")) {
      ImGuiContext* ctx = ImGui::CreateContext();
      ImGuiIO& io = ImGui::GetIO();
      const viz::UiFontReport report = viz::buildUiFonts(io, 16, 2, system);
      REQUIRE(io.Fonts->Build());
      ImFont& font = *io.Fonts->Fonts[0];
      THEN("every ASCII and Latin-1 character draws") {
        REQUIRE(viz::describeCodepoints(viz::missingGlyphs(font, latinText())) == ""); // names any it lacks
      }
#ifdef __APPLE__
      THEN("every promised symbol draws: the system fonts this was checked against are on every Mac") {
        INFO("fonts: " << report.summary());
        REQUIRE(viz::describeCodepoints(viz::missingGlyphs(font, viz::kUiSymbols)) == "");
      }
#else
      THEN(
          "the promised symbols the fonts here lack are listed (fallback fonts not checked on this system)") {
        const std::string missing = viz::describeCodepoints(viz::missingGlyphs(font, viz::kUiSymbols));
        if (!missing.empty())
          WARN("fonts: " << report.summary() << "; no glyph for " << missing);
        SUCCEED();
      }
#endif
      THEN("the atlas texture stays within 4096 x 4096, a size every supported GPU takes") {
        CHECK(io.Fonts->TexWidth <= 4096);
        CHECK(io.Fonts->TexHeight <= 4096);
      }
      ImGui::DestroyContext(ctx);
    }
  }
}

SCENARIO("Characters a font cannot draw are found in UTF-8 text") {
  GIVEN("ImGui's built-in font with only its default range (ASCII and Latin-1)") {
    ImGuiContext* ctx = ImGui::CreateContext();
    ImGuiIO& io = ImGui::GetIO();
    io.Fonts->AddFontDefault();
    REQUIRE(io.Fonts->Build());
    ImFont& font = *io.Fonts->Fonts[0];
    THEN("Greek mu is missing and the micro sign is not") {
      REQUIRE(viz::missingGlyphs(font, "C14  1.0μF") == std::vector<char32_t>{0x03bc});
      REQUIRE(viz::missingGlyphs(font, "C6  4.7µF").empty());
    }
    THEN("both omegas are found and each is listed once, in the order met") {
      REQUIRE(viz::missingGlyphs(font, "600Ω 1kΩ 2Ω") == std::vector<char32_t>{0x03a9, 0x2126});
      REQUIRE(viz::describeCodepoints({0x03a9, 0x2126}) == "U+03A9 Ω, U+2126 Ω");
    }
    THEN("a character beyond 16 bits, which the atlas cannot hold, is missing") {
      REQUIRE(viz::missingGlyphs(font, "\U0001D700") == std::vector<char32_t>{0x1d700});
    }
    THEN("a broken UTF-8 byte is reported as U+FFFD, not read past") {
      REQUIRE(viz::missingGlyphs(font, std::string("ok\xff")) == std::vector<char32_t>{0xfffd});
      REQUIRE(viz::missingGlyphs(font, std::string("\xe2\x82")) == std::vector<char32_t>{0xfffd});
    }
    THEN("empty text has nothing missing") {
      REQUIRE(viz::missingGlyphs(font, "").empty());
    }
    ImGui::DestroyContext(ctx);
  }
}
