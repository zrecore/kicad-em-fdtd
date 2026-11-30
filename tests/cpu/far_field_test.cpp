// BDD scenarios for the far-field frequencies (docs/far-field.md): the list parser, the dip finder, the
// resolver and the warning.
#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_exception.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>

#include "app/far_field.hpp"
#include "app/settings.hpp"

using Catch::Approx;
using Catch::Matchers::ContainsSubstring;
using Catch::Matchers::MessageMatches;

namespace {
// The Bluetooth LE band with the sweep and the excited band its default margins give, so the numbers in the
// THENs are the ones a user sees.
const std::array<double, 2> kBand{2.4e9, 2.4835e9}, kSweep{2.04e9, 2.856e9}, kExcite{1.836e9, 3.06e9};

// |S11| in dB at 1 MHz steps from 2 GHz: a floor of -1 dB with V-shaped dips (center Hz, depth dB, half width
// Hz).
struct Dip {
  double f, db, half;
};
// An S11 curve with exactly these dips, so a scenario knows the answer without a solver. Real-valued: the
// finder and the warning look at the magnitude only.
fdtd::SParam1 curve(const std::vector<Dip>& dips) {
  fdtd::SParam1 s;
  for (int i = 0; i <= 1000; ++i) {
    const double f = 2e9 + 1e6 * i;
    double v = -1;
    for (const Dip& d : dips)
      v = std::min(v, d.db + (-1 - d.db) * std::min(1.0, std::abs(f - d.f) / d.half));
    s.frequenciesHz.push_back(f);
    s.s11.emplace_back(std::pow(10.0, v / 20), 0.0);
  }
  return s;
}
// A request with only its mode set: each scenario adds what it is about.
app::FarFieldRequest request(const std::string& mode) {
  app::FarFieldRequest r;
  r.mode = mode;
  return r;
}
} // namespace

SCENARIO("A far-field list is read from text in GHz") {
  THEN("spaces are allowed and the values are in Hz") {
    const auto v = app::parseGhzList(" 2.402, 2.44 ,2.48");
    REQUIRE(v.size() == 3);
    REQUIRE(v[1] == Approx(2.44e9).epsilon(1e-12));
  }
  THEN("an empty text is an empty list") {
    REQUIRE(app::parseGhzList("").empty());
    REQUIRE(app::parseGhzList("  ").empty());
  }
  THEN("a bad, negative, missing or non-finite entry is refused by its text") {
    for (const char* bad : {"2.4,abc", "2.4,", "-2.4", "0", "2.4GHz", "inf", "nan", "2.4;2.5"})
      REQUIRE_THROWS_AS(app::parseGhzList(bad), app::SettingsError);
    REQUIRE_THROWS_MATCHES(app::parseGhzList("2.4,abc"), app::SettingsError,
                           MessageMatches(ContainsSubstring("'abc'")));
  }
}

SCENARIO("The dips of an S11 curve are found") {
  THEN("two dips below -3 dB are both found, in ascending frequency, on their 1 MHz bins") {
    const auto d = app::s11Dips(curve({{2.6e9, -12, 5e7}, {2.15e9, -20, 5e7}}));
    REQUIRE(d.size() == 2);
    REQUIRE(d[0] == Approx(2.15e9).epsilon(1e-9));
    REQUIRE(d[1] == Approx(2.6e9).epsilon(1e-9));
  }
  THEN("of five dips the three deepest are kept") {
    const auto d = app::s11Dips(
        curve({{2.1e9, -5, 3e7}, {2.25e9, -9, 3e7}, {2.4e9, -15, 3e7}, {2.55e9, -8, 3e7}, {2.7e9, -4, 3e7}}));
    REQUIRE(d.size() == 3);
    REQUIRE(d[0] == Approx(2.25e9).epsilon(1e-9));
    REQUIRE(d[2] == Approx(2.55e9).epsilon(1e-9));
  }
  THEN("with no dip below the threshold the global minimum is used") {
    const auto d = app::s11Dips(curve({{2.3e9, -2, 5e7}}));
    REQUIRE(d.size() == 1);
    REQUIRE(d[0] == Approx(2.3e9).epsilon(1e-9));
  }
  THEN("an empty curve has none") {
    REQUIRE(app::s11Dips({}).empty());
  }
}

SCENARIO("The far-field frequencies follow the mode") {
  GIVEN("a Bluetooth band with three channels") {
    auto r = request("channels");
    r.channelsHz = {2.402e9, 2.426e9, 2.480e9};
    THEN("channels gives exactly the channel centers and no note") {
      const auto c = app::chooseFarField(r, kBand, kSweep, kExcite);
      REQUIRE(c.hz == r.channelsHz);
      REQUIRE(c.notes.empty());
    }
    THEN("the user's list is added, sorted, without duplicates") {
      r.listHz = {2.6e9, 2.402e9, 2.3e9};
      REQUIRE(app::chooseFarField(r, kBand, kSweep, kExcite).hz ==
              std::vector<double>{2.3e9, 2.402e9, 2.426e9, 2.480e9, 2.6e9});
    }
    THEN("with the band moved to 3.6 to 6 GHz the channels are dropped with notes and the band is used, "
         "although "
         "the source still covers 2.4 GHz") {
      const auto c = app::chooseFarField(r, {3.6e9, 6e9}, {3.06e9, 6.9e9}, {2.1e9, 7.86e9});
      REQUIRE(c.hz == std::vector<double>{3.6e9, 4.8e9, 6e9});
      REQUIRE(c.notes.size() == 4);
    }
  }
  GIVEN("a profile without channels") {
    THEN("channels gives band start, center and end, and says so") {
      const auto c = app::chooseFarField(request("channels"), kBand, kSweep, kExcite);
      REQUIRE(c.hz == std::vector<double>{2.4e9, 0.5 * (2.4e9 + 2.4835e9), 2.4835e9});
      REQUIRE(c.notes.size() == 1);
    }
  }
  GIVEN("the even mode") {
    THEN("five points over the sweep are the old far-field points (every third of 13) to 1e-12") {
      const auto c = app::chooseFarField(request("even"), kBand, kSweep, kExcite);
      REQUIRE(c.hz.size() == 5);
      for (std::size_t i = 0; i < 5; ++i)
        REQUIRE(c.hz[i] == Approx(kSweep[0] + (kSweep[1] - kSweep[0]) * (3.0 * i) / 12.0).epsilon(1e-12));
    }
    THEN("one point is the middle of the sweep") {
      auto r = request("even");
      r.points = 1;
      REQUIRE(app::chooseFarField(r, kBand, kSweep, kExcite).hz ==
              std::vector<double>{0.5 * (2.04e9 + 2.856e9)});
    }
  }
  GIVEN("the list mode") {
    auto r = request("list");
    THEN("an empty list is refused and the setting is named") {
      REQUIRE_THROWS_MATCHES(app::chooseFarField(r, kBand, kSweep, kExcite), app::SettingsError,
                             MessageMatches(ContainsSubstring("far_field_ghz")));
    }
    THEN("a frequency outside the excited band is refused with the range, in every mode") {
      for (const char* mode : {"list", "channels", "even"}) {
        auto q = request(mode);
        q.listHz = {5e9};
        REQUIRE_THROWS_MATCHES(app::chooseFarField(q, kBand, kSweep, kExcite), app::SettingsError,
                               MessageMatches(ContainsSubstring("1.836 GHz to 3.06 GHz")));
      }
    }
  }
  GIVEN("a mode that needs the resonance") {
    THEN("it uses the dips of the S11, and is refused without one") {
      const auto s = curve({{2.277e9, -18, 5e7}});
      for (const char* mode : {"resonance", "record"}) {
        REQUIRE(app::chooseFarField(request(mode), kBand, kSweep, kExcite, &s).hz.front() ==
                Approx(2.277e9).epsilon(1e-9));
        REQUIRE_THROWS_AS(app::chooseFarField(request(mode), kBand, kSweep, kExcite), app::SettingsError);
      }
    }
  }
  THEN("an unknown mode is refused") {
    REQUIRE_THROWS_AS(app::chooseFarField(request("typo"), kBand, kSweep, kExcite), app::SettingsError);
  }
}

SCENARIO("A far field recorded away from the resonance is announced") {
  const auto s =
      curve({{2.277e9, -18, 4e7}}); // -10 dB for 18.8 MHz each side: inside the 1 % floor (22.8 MHz)
  THEN("the warning names the dip and the nearest recorded frequency") {
    const auto w = app::farFieldWarning({2.402e9, 2.48e9}, s);
    REQUIRE_THAT(w, ContainsSubstring("2.277 GHz") && ContainsSubstring("2.402 GHz"));
  }
  THEN("inside 1 percent, or inside the -10 dB half bandwidth, there is none") {
    REQUIRE(app::farFieldWarning({2.2769e9}, s).empty());
    REQUIRE(app::farFieldWarning({2.277e9 * 1.0099}, s).empty());
    REQUIRE_FALSE(app::farFieldWarning({2.277e9 * 1.0101}, s).empty());
    // a wide dip: -20 dB, half width 0.4 GHz, so about 0.21 GHz each side is below -10 dB
    REQUIRE(app::farFieldWarning({2.6e9}, curve({{2.45e9, -20, 4e8}})).empty());
  }
  THEN("nothing recorded or no S11 gives none") {
    REQUIRE(app::farFieldWarning({}, s).empty());
    REQUIRE(app::farFieldWarning({2.4e9}, {}).empty());
  }
}

SCENARIO("A far-field request that cannot work is refused before any solve") {
  THEN("a mode that waits for the S11 passes, but not with a list outside the excited band") {
    for (const char* mode : {"resonance", "record"}) {
      auto r = request(mode);
      REQUIRE_NOTHROW(app::checkFarField(r, kBand, kSweep, kExcite));
      r.listHz = {5e9};
      REQUIRE_THROWS_AS(app::checkFarField(r, kBand, kSweep, kExcite), app::SettingsError);
    }
  }
  THEN("an empty list in the list mode and an unknown mode are refused") {
    REQUIRE_THROWS_AS(app::checkFarField(request("list"), kBand, kSweep, kExcite), app::SettingsError);
    REQUIRE_THROWS_AS(app::checkFarField(request("typo"), kBand, kSweep, kExcite), app::SettingsError);
  }
}
