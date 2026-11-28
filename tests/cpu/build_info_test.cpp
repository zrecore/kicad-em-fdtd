// BDD scenarios for the build identity a binary reports (docs/farm.md, "Is the solver the right build?").
#include <catch2/catch_test_macros.hpp>
#include <regex>
#include <string>

#include "app/build_info.hpp"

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
