// board::kicadDisplayText: KiCad's escaped net and label names ("SDA{slash}20") shown as KiCad shows them.
// The names here are invented or from KiCad's own Arduino Mega template.
#include <catch2/catch_test_macros.hpp>

#include "board/kicad_text.hpp"

SCENARIO("A KiCad name with escaped characters is shown with the characters") {
  GIVEN("names as KiCad stores them") {
    THEN("a slash in a label reads as a slash, beside the hierarchy's own slashes") {
      REQUIRE(board::kicadDisplayText("SDA{slash}20") == "SDA/20");
      REQUIRE(board::kicadDisplayText("/MCU/P0.1{slash}TX") == "/MCU/P0.1/TX");
    }
    THEN("every token KiCad 10 writes becomes its character, and line breaks a space") {
      REQUIRE(board::kicadDisplayText("{amp}{backslash}{bar}{colon}{comma}{dblquote}{gt}{lt}") ==
              "&\\|:,\"><");
      REQUIRE(board::kicadDisplayText("A{return}B{tab}C{space}D") == "A B C D");
    }
    THEN("a sentence that quotes two escaped names has both shown") {
      REQUIRE(board::kicadDisplayText("copper of nets 'RX{slash}0' and 'TX{slash}1' touch") ==
              "copper of nets 'RX/0' and 'TX/1' touch");
    }
    THEN("a brace that is not a token is kept as written") {
      REQUIRE(board::kicadDisplayText("{slashes} {SLASH} {slash") == "{slashes} {SLASH} {slash");
      REQUIRE(board::kicadDisplayText("Net-(R1-Pad2)") == "Net-(R1-Pad2)");
      REQUIRE(board::kicadDisplayText("") == "");
    }
  }
}
