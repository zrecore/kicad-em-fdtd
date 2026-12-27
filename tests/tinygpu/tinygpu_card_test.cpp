// Which TinyGPU card a run gets (docs/tinygpu.md, "Which card is which"): `--device` resolves to one card or
// is refused naming the candidates (selectCard), and the helper refuses to run on a card other than the one
// asked for (the reference device stands in for a card that answers with another GPU UUID; no card is
// opened).
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>
#include <chrono>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <string>
#include <vector>

#include "fdtd_tg/tinygpu_engine.hpp"
#include "tinygpu_test_support.hpp"

namespace {

using Catch::Matchers::ContainsSubstring;

// A card as listCards() gives it.
fdtd_tg::Card card(const std::string& uuid, const std::string& root) {
  fdtd_tg::Card c;
  c.uuid = uuid;
  c.name = "NVIDIA GB203 (TinyGPU)";
  c.arch = "sm_120";
  c.root = root;
  return c;
}

// The message selectCard throws for `selector` ("" when it does not throw).
std::string refusal(const std::vector<fdtd_tg::Card>& cards, const std::string& selector) {
  try {
    fdtd_tg::selectCard(cards, selector);
  } catch (const fdtd_tg::CardSelectionError& e) {
    return e.what();
  }
  return "";
}

// Sets an environment variable for the scenario's lifetime.
struct ScopedEnv {
  std::string name;
  // Sets `n` to `v`.
  ScopedEnv(std::string n, const std::string& v) : name(std::move(n)) { setenv(name.c_str(), v.c_str(), 1); }
  // Removes it.
  ~ScopedEnv() { unsetenv(name.c_str()); }
  ScopedEnv(const ScopedEnv&) = delete;
  ScopedEnv& operator=(const ScopedEnv&) = delete;
};

} // namespace

SCENARIO("--device resolves to exactly one TinyGPU card or is refused naming the candidates",
         "[tinygpu][card]") {
  GIVEN("two 10de:2c05 cards on two ports") {
    const std::vector<fdtd_tg::Card> cards{card("746710de2c05aaaa", "Slot-0"),
                                           card("746710de2c05bbbb", "Slot-2")};
    THEN("the bare prefix 7467 is ambiguous and the refusal names both uuids and their ports") {
      const auto why = refusal(cards, "7467");
      REQUIRE_THAT(why, ContainsSubstring("matches 2 TinyGPU cards"));
      REQUIRE_THAT(why, ContainsSubstring("746710de2c05aaaa"));
      REQUIRE_THAT(why, ContainsSubstring("746710de2c05bbbb"));
      REQUIRE_THAT(why, ContainsSubstring("Slot-2"));
    }
    THEN("a longer prefix chooses one, in either case") {
      REQUIRE(fdtd_tg::selectCard(cards, "746710DE2C05B").uuid == "746710de2c05bbbb");
    }
    THEN("a uuid that matches none is refused, listing the cards there are") {
      const auto why = refusal(cards, "746710de2803");
      REQUIRE_THAT(why, ContainsSubstring("no TinyGPU card with uuid 746710de2803"));
      REQUIRE_THAT(why, ContainsSubstring("746710de2c05aaaa"));
    }
  }
  GIVEN("two attached cards that the helper marked as sharing one uuid") {
    auto a = card("746710de2c05cccc", "Slot-0"), b = card("746710de2c05cccc", "Slot-2");
    a.duplicate = b.duplicate = true;
    a.note = b.note = "2 attached cards share the uuid 746710de2c05cccc: unplug all but one";
    THEN("no selector can choose either") {
      REQUIRE_THAT(refusal({a, b}, "746710de2c05cccc"), ContainsSubstring("unplug all but one"));
    }
  }
  GIVEN("no card listed") {
    THEN("any selector is refused, saying none is listed") {
      REQUIRE_THAT(refusal({}, "7467"), ContainsSubstring("none is listed"));
    }
  }
}

SCENARIO("A helper whose card answers as another card refuses the run before INIT and exits by itself",
         "[tinygpu][card]") {
  GIVEN("card X recorded with GPU UUID G1, and a reference helper that answers with GPU UUID G2") {
    auto cfg = tg_test::testConfig();
    if (cfg.backend != "reference")
      SKIP("the identity hook is the reference device's: a card is never asked to answer as another");
    cfg.cache = std::filesystem::path(FDTD_TEST_TMP) / "tinygpu-ident-cache";
    std::filesystem::create_directories(cfg.cache);
    const std::string x = "746710de2c05abcd", g1 = "GPU-11111111-1111-1111-1111-111111111111",
                      g2 = "GPU-22222222-2222-2222-2222-222222222222";
    std::ofstream(cfg.cache / "devices.json")
        << R"({"schema": 2, "cards": {")" << x << R"(": {"gpu_uuid": ")" << g1 << R"("}}})";
    cfg.card = x;
    ScopedEnv testing("EMFDTD_TINYGPU_TESTING", "1");
    ScopedEnv hook("EMFDTD_TINYGPU_TEST_IDENTITY", R"({"gpu_uuid": ")" + g2 + R"("})");
    fdtd::Solver<float> s(fdtd::Grid(tg_test::gradedEdges(10, 1.0)), 0.95);
    WHEN("an engine is made for card X") {
      const auto start = std::chrono::steady_clock::now();
      std::string why;
      try {
        fdtd_tg::TinyGpuEngine eng(cfg, s);
      } catch (const fdtd_tg::HelperError& e) {
        why = e.what();
      }
      THEN("it fails within 10 s naming X, G1 and G2") {
        REQUIRE_THAT(why, ContainsSubstring(x));
        REQUIRE_THAT(why, ContainsSubstring(g1));
        REQUIRE_THAT(why, ContainsSubstring(g2));
        REQUIRE(std::chrono::steady_clock::now() - start < std::chrono::seconds(10));
      }
    }
  }
}
