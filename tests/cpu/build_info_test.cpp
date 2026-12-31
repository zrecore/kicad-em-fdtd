// BDD scenarios for the build identity a binary reports (docs/farm.md, "Is the solver the right build?").
#include <catch2/catch_test_macros.hpp>
#include <regex>
#include <string>

#include "app/build_info.hpp"
#include "app/exit_codes.hpp"

SCENARIO("A binary names the exit statuses a caller may act on, on a line of its own") {
  // the second line of `emfdtd --build-info` (out/resource-audit-20261228/pr-c/DISK-GATING-DESIGN.md, section
  // 2): a farm worker learns from it which outcomes this solver reports as exit codes; the first line stays
  // the build identity the farm's per-line regex reads (plugin/src/emfdtd_plugin/farm/solver_rev.py,
  // BUILD_INFO)
  GIVEN("the exit statuses this build raises") {
    THEN("the line lists 65 (checkpoint refused), 73 (no disk room), 75 (paused) and 77 (card guard stop), "
         "ascending") {
      REQUIRE(app::kExitResumeRefused == 65);
      REQUIRE(app::kExitDiskRefused == 73);
      REQUIRE(app::kExitPaused == 75);
      REQUIRE(app::kExitCardGuard == 77);
      REQUIRE(app::exitsLine() == "exits=65,73,75,77");
    }
    AND_THEN("it cannot be mistaken for the build identity line") {
      REQUIRE_FALSE(std::regex_search(app::exitsLine(), std::regex("^rev=")));
    }
  }
}

SCENARIO("A binary says which commit it was built from, in one line a script can read") {
  GIVEN("the build identity of this test binary") {
    const std::string line = app::buildInfoLine();
    THEN("it is rev=<12 hex digits or unknown> dirty=<0 or 1>, with no newline and nothing else") {
      REQUIRE(std::regex_match(line, std::regex("rev=([0-9a-f]{12}|unknown) dirty=[01]")));
    }
    AND_THEN("the same two facts are available separately") {
      REQUIRE(line == "rev=" + std::string(app::buildRev()) + " dirty=" + (app::buildDirty() ? "1" : "0"));
    }
  }
}

SCENARIO("A binary names the TinyGPU card lines it prints on a third line of its own") {
  // the third line of `emfdtd --build-info`: a farm worker judges a lost eGPU by the card lines only for a
  // solver that names both (docs/farm.md, "An eGPU lost while open")
  GIVEN("the card lines this build prints") {
    THEN("the line is card_lines=open,closed") {
      REQUIRE(app::cardLinesLine() == "card_lines=open,closed");
    }
    AND_THEN("it cannot be mistaken for the build identity or the exit statuses") {
      REQUIRE_FALSE(std::regex_search(std::string(app::cardLinesLine()), std::regex("^(rev|exits)=")));
    }
  }
}
