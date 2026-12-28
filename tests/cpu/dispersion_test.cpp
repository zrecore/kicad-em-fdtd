// BDD scenarios for the frequency-dependent dielectric fit (src/core/dispersion.hpp): the Djordjevic-Sarkar
// permittivity through one (er, tan d) point, the shared Debye pole set fitted to it, and today's constant
// conductivity failing the same check (the plan, out/dispersion-plan-20261225/PLAN.md, section 5, S1 to S4).
// The reference numbers come from the plan's numpy scripts (rule_final.py, fit_shape.py), printed at full
// precision on 2026-12-25; each THEN states its tolerance.
#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>

#include <array>
#include <cmath>
#include <complex>
#include <fstream>
#include <numbers>
#include <sstream>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include "app/settings.hpp"
#include "core/dispersion.hpp"
#include "core/units.hpp"

using Catch::Approx;
using Catch::Matchers::ContainsSubstring;

namespace {

// The D-S corner frequencies the plan chose (1 kHz and 1 THz; data/fab_profiles.json, wideband_dielectric):
// passed in explicitly, as the solver gets them from the data file.
constexpr double kLowHz = 1e3, kHighHz = 1e12;

// Relative permittivity and loss tangent of a complex permittivity (e^{j w t}: the loss is -Im).
std::pair<double, double> erTanD(std::complex<double> eps) {
  return {eps.real(), -eps.imag() / eps.real()};
}

// The three laminates of the plan's table, fitted together: FR-4 (assumed 4.5/0.02), Isola FR408HR
// (3.69/0.0091) and Kingboard KB-6167F (4.6/0.016), as in data/fab_profiles.json.
const std::vector<std::pair<double, double>> kLaminates{{4.5, 0.02}, {3.69, 0.0091}, {4.6, 0.016}};

// One sweep of the plan's table and what rule_final.py gives for it (poles in Hz, weights, s), full
// precision.
struct Reference {
  double lo, hi;
  std::vector<double> poles, weights;
  double s;
};
const std::vector<Reference> kReference{
    {2.4e9, 2.4835e9, {2.4e9}, {1.3514533600370027}, 0.0007473086638278028},
    {2.04e9,
     2.856025e9,
     {2.04e9, 5078810452.05641},
     {0.26570982916199376, 0.9368471921117661},
     0.025060925323478034},
    {3.1e9,
     10.6e9,
     {3.1e9, 18849761746.41255},
     {0.7543039956740374, 1.0250689501647319},
     0.025465095628670224},
    {0.5e9,
     5e9,
     {0.5e9, 2108482517.142911, 8891397050.194613},
     {0.7171822733800036, 0.5436934985323624, 0.9386665761515799},
     0.004171776853566957},
    {0.3e9,
     6e9,
     {0.3e9, 986577605.872028, 3244451241.360594, 10669676460.233541},
     {0.5443659984067051, 0.5532084497939809, 0.41634948160784596, 0.9036401440244456},
     0.0031856729211561423},
    {0.05e9,
     5e9,
     {0.05e9, 281170662.5951745, 1581138830.0841894, 8891397050.194613},
     {0.7719354667202825, 0.7550342658943613, 0.7123404443428062, 0.9877864256639591},
     0.0003883385276231167},
    {0.05e9,
     20e9,
     {0.05e9, 368403149.86403865, 2714417616.594907, 20e9},
     {0.8984729498739976, 0.865224430047071, 0.8126693721145211, 1.088577979018587},
     0.000281865053235375},
    {0.01e9,
     10e9,
     {0.01e9, 0.1e9, 1e9, 10e9},
     {1.1033772342519241, 0.9930524928354874, 0.9783666885191424, 1.1740980397952403},
     2.2810083056035638e-05},
};

} // namespace

// S1 (measured: fit_check.txt)
SCENARIO("The Djordjevic-Sarkar permittivity passes through its anchor and keeps tan d flat",
         "[dispersion]") {
  GIVEN("er 4.5, tan d 0.02 anchored at 2.75 GHz, corners 1 kHz and 1 THz") {
    const auto at = [](double fHz) {
      return erTanD(core::djordjevicSarkar(fHz, 4.5, 0.02, 2.75e9, kLowHz, kHighHz));
    };
    WHEN("it is evaluated at 2.75, 0.5 and 5 GHz") {
      const auto [er0, td0] = at(2.75e9);
      const auto [erLo, tdLo] = at(0.5e9);
      const auto [erHi, tdHi] = at(5e9);
      THEN("at 2.75 GHz er = 4.5 and tan d = 0.02 within 1e-12 relative") {
        CHECK(er0 == Approx(4.5).epsilon(1e-12));
        CHECK(td0 == Approx(0.02).epsilon(1e-12));
      }
      THEN("at 0.5 GHz er = 4.5978 +- 5e-4 and tan d = 0.01960 +- 1e-4") {
        CHECK(erLo == Approx(4.5978).margin(5e-4));
        CHECK(tdLo == Approx(0.01960).margin(1e-4));
      }
      THEN("at 5 GHz er = 4.4657 +- 5e-4 and tan d = 0.02012 +- 1e-4") {
        CHECK(erHi == Approx(4.4657).margin(5e-4));
        CHECK(tdHi == Approx(0.02012).margin(1e-4));
      }
    }
  }
}

// S2 (measured: rule_final.txt)
SCENARIO("One Debye pole set fits the Djordjevic-Sarkar curve of every material over the sweep",
         "[dispersion]") {
  GIVEN("FR-4 4.5/0.02, FR408HR 3.69/0.0091 and KB-6167F 4.6/0.016 fitted together, f_ref the band centre") {
    // every sweep's shape before the THENs: Catch2 runs a section once per pass, so a THEN inside a loop over
    // the sweeps would check the first sweep only
    std::vector<core::DebyeShape> shapes;
    for (const Reference& ref : kReference)
      shapes.push_back(
          core::fitDebyeShape(ref.lo, ref.hi, 0.5 * (ref.lo + ref.hi), kLaminates, kLowHz, kHighHz));
    const std::vector<std::size_t> expectedN{1, 2, 2, 3, 4, 4, 4, 4};
    WHEN("fitDebyeShape runs for each sweep of the table in section 2") {
      THEN("N is 1, 2, 2, 3, 4, 4, 4, 4 and the poles are those of rule_final.txt within 1e-9 relative") {
        for (std::size_t c = 0; c < kReference.size(); ++c) {
          CAPTURE(kReference[c].lo, kReference[c].hi);
          REQUIRE(shapes[c].poleHz.size() == expectedN[c]);
          for (std::size_t p = 0; p < shapes[c].poleHz.size(); ++p)
            CHECK(shapes[c].poleHz[p] == Approx(kReference[c].poles[p]).epsilon(1e-9));
        }
      }
      THEN("the weights and s are numpy's within 1e-6 relative (QR here, SVD there: not to the last digit)") {
        for (std::size_t c = 0; c < kReference.size(); ++c) {
          CAPTURE(kReference[c].lo, kReference[c].hi);
          REQUIRE(shapes[c].weight.size() == kReference[c].weights.size());
          for (std::size_t p = 0; p < shapes[c].weight.size(); ++p)
            CHECK(shapes[c].weight[p] == Approx(kReference[c].weights[p]).epsilon(1e-6));
          CHECK(shapes[c].sigmaPerK == Approx(kReference[c].s).epsilon(1e-6));
        }
      }
      THEN("every weight >= 0, sigma >= 0 and eps_inf' >= 1") {
        for (const core::DebyeShape& shape : shapes) {
          CHECK(shape.sigmaPerK >= 0);
          for (double w : shape.weight)
            CHECK(w >= 0);
          for (const auto& [er, td] : kLaminates)
            CHECK(core::poleMaterial(shape, er, td).epsInf >= 1);
        }
      }
      THEN("the worst tan d error is <= 2.5 % for sweeps up to 2 decades and <= 6.5 % up to 3") {
        for (const core::DebyeShape& shape : shapes) {
          const double decades = std::log10(shape.hiHz / shape.loHz);
          CAPTURE(shape.loHz, shape.hiHz, decades, shape.worstTanD);
          CHECK(shape.worstTanD <= (decades <= 2.0 + 1e-9 ? 0.025 : 0.065));
        }
      }
      THEN("the worst er error is <= 0.25 %") {
        for (const core::DebyeShape& shape : shapes) {
          CAPTURE(shape.loHz, shape.hiHz, shape.worstEr);
          CHECK(shape.worstEr <= 0.0025);
        }
      }
      THEN("at f_ref every material's er and tan d are exact within 1e-9 relative") {
        for (const core::DebyeShape& shape : shapes)
          for (const auto& [er, td] : kLaminates) {
            const auto [mEr, mTd] =
                erTanD(core::poleModel(shape, core::poleMaterial(shape, er, td), shape.refHz));
            CHECK(mEr == Approx(er).epsilon(1e-9));
            CHECK(mTd == Approx(td).epsilon(1e-9));
          }
      }
    }
  }
}

// S2b: passivity of what the solver gets. The conductivity column s is the second NNLS unknown in
// fitDebyeShape (column 1, beside the constant and the pole weights), so it is never negative, and the anchor
// scales s and the weights by one positive factor (Im L and Im of the fitted shape are both negative). Each
// material's sigma = k s and deltaEps_p = k w_p with k = er tan d / (-Im L(f_ref)) > 0, so both stay >= 0 for
// any anchor: checked here per material on every S2 sweep at the band centre (today's anchor) and at 1 GHz
// (the datasheet frequency of KB-6167F and FR408HR in data/fab_profiles.json, the anchor the user may
// choose).
SCENARIO("Every fitted material has a non-negative conductivity and non-negative pole strengths",
         "[dispersion]") {
  GIVEN("the three laminates on each sweep of S2, anchored at the band centre and at 1 GHz") {
    struct Case {
      core::DebyeShape shape;
      std::vector<core::PoleMaterial> materials;
    };
    std::vector<Case> cases;
    for (const Reference& ref : kReference)
      for (double anchor : {0.5 * (ref.lo + ref.hi), 1e9}) {
        Case c{core::fitDebyeShape(ref.lo, ref.hi, anchor, kLaminates, kLowHz, kHighHz), {}};
        for (const auto& [er, td] : kLaminates)
          c.materials.push_back(core::poleMaterial(c.shape, er, td));
        cases.push_back(std::move(c));
      }
    WHEN("poleMaterial gives each laminate's sigma and deltaEps") {
      THEN("sigma >= 0 and every deltaEps >= 0 (exactly, no tolerance), unused pole slots exactly 0") {
        for (const Case& c : cases) {
          CAPTURE(c.shape.loHz, c.shape.hiHz, c.shape.refHz, c.shape.sigmaPerK);
          for (const core::PoleMaterial& m : c.materials) {
            CHECK(m.sigma >= 0);
            for (std::size_t p = 0; p < m.deltaEps.size(); ++p) {
              CAPTURE(p, m.deltaEps[p]);
              CHECK(m.deltaEps[p] >= 0);
              if (p >= c.shape.poleHz.size())
                CHECK(m.deltaEps[p] == 0);
            }
          }
        }
      }
      THEN("the conductivity is a fitted unknown, not a fixed term: s > 0 on the 0.5-5 GHz sweep (numpy "
           "0.00417 at the band centre) and sigma scales with each material's k within 1e-12 relative") {
        bool sawPositive = false;
        for (const Case& c : cases) {
          sawPositive = sawPositive || c.shape.sigmaPerK > 0;
          for (std::size_t i = 0; i < kLaminates.size(); ++i) {
            const auto [er, td] = kLaminates[i];
            const double k = er * td / -core::dsShape(c.shape.refHz, kLowHz, kHighHz).imag();
            CHECK(c.materials[i].sigma == Approx(k * c.shape.sigmaPerK).epsilon(1e-12));
          }
        }
        CHECK(sawPositive);
      }
    }
  }
}

// S3 (lesson 25: the check can fail)
SCENARIO("The constant conductivity fails the tolerance the fit meets", "[dispersion]") {
  GIVEN("FR-4 4.5/0.02, 0.5-5 GHz, sigma = 2 pi f0 eps0 er tan d") {
    const double er = 4.5, td = 0.02, lo = 0.5e9, hi = 5e9, f0 = 0.5 * (lo + hi);
    const double sigma = 2 * std::numbers::pi * f0 * fdtd::units::kEps0 * er * td;
    // today's model: er and the one conductivity set at f0 (src/board/voxelize.cpp, materials)
    const auto constantTanD = [&](double f) {
      return sigma / (2 * std::numbers::pi * f * fdtd::units::kEps0) / er;
    };
    const auto dsTanD = [&](double f) {
      return erTanD(core::djordjevicSarkar(f, er, td, f0, kLowHz, kHighHz)).second;
    };
    const double ratioLo = constantTanD(lo) / dsTanD(lo), ratioHi = constantTanD(hi) / dsTanD(hi);
    const core::DebyeShape shape =
        core::fitDebyeShape(lo, hi, f0, std::vector<std::pair<double, double>>{{er, td}}, kLowHz, kHighHz);
    const double fitLo =
        erTanD(core::poleModel(shape, core::poleMaterial(shape, er, td), lo)).second / dsTanD(lo);
    CAPTURE(ratioLo, ratioHi, fitLo, shape.worstTanD);
    THEN("its tan d at 0.5 GHz is over 5x the D-S value and at 5 GHz under 0.6x") {
      CHECK(ratioLo > 5.0);
      CHECK(ratioHi < 0.6);
    }
    THEN("while the fit of the same material is within 2.5 % of D-S at 0.5 GHz and over the whole sweep") {
      CHECK(std::abs(fitLo - 1) <= 0.025);
      CHECK(shape.worstTanD <= 0.025);
    }
  }
}

// S4
SCENARIO("A material whose eps_inf would fall below 1 is refused with its values", "[dispersion]") {
  GIVEN("er 1.05, tan d 0.2") {
    const std::vector<std::pair<double, double>> m{{1.05, 0.2}};
    const core::DebyeShape shape = core::fitDebyeShape(0.5e9, 5e9, 2.75e9, m, kLowHz, kHighHz);
    THEN("poleMaterial throws std::domain_error whose message holds 1.05 and 0.2") {
      REQUIRE_THROWS_AS(core::poleMaterial(shape, 1.05, 0.2), std::domain_error);
      REQUIRE_THROWS_WITH(core::poleMaterial(shape, 1.05, 0.2),
                          ContainsSubstring("1.05") && ContainsSubstring("0.2"));
    }
  }
}

SCENARIO("The fit refuses a band it cannot fit", "[dispersion]") {
  GIVEN("a laminate") {
    const std::vector<std::pair<double, double>> m{{4.5, 0.02}};
    THEN("an inverted, empty or non-positive band, or no lossy material, throws std::invalid_argument") {
      CHECK_THROWS_AS(core::fitDebyeShape(5e9, 0.5e9, 2e9, m, kLowHz, kHighHz), std::invalid_argument);
      CHECK_THROWS_AS(core::fitDebyeShape(0, 5e9, 2e9, m, kLowHz, kHighHz), std::invalid_argument);
      CHECK_THROWS_AS(core::fitDebyeShape(1e9, 1e9, 1e9, m, kLowHz, kHighHz), std::invalid_argument);
      CHECK_THROWS_AS(core::fitDebyeShape(0.5e9, 5e9, 2e9, m, kHighHz, kLowHz), std::invalid_argument);
      CHECK_THROWS_AS(core::fitDebyeShape(0.5e9, 5e9, 2e9, std::vector<std::pair<double, double>>{{4.5, 0}},
                                          kLowHz, kHighHz),
                      std::invalid_argument);
    }
  }
}

SCENARIO("Non-negative least squares solves a small problem and refuses non-finite input", "[dispersion]") {
  GIVEN("A = [[1, 0], [0, 1], [1, 1]] and y = [1, -1, 0] (the unconstrained solution is 1, -1)") {
    const std::vector<double> a{1, 0, 0, 1, 1, 1}; // row-major, 3 x 2
    const std::vector<double> y{1, -1, 0};
    WHEN("it is solved") {
      const std::vector<double> x = core::nnls(a, 3, 2, y);
      THEN("the second unknown is clipped to 0 and the first is the 1-D least squares 0.5, within 1e-12") {
        REQUIRE(x.size() == 2);
        CHECK(x[0] == Approx(0.5).margin(1e-12));
        CHECK(x[1] == Approx(0.0).margin(1e-12));
      }
    }
    THEN("a NaN in A or y throws std::invalid_argument") {
      std::vector<double> bad = a;
      bad[2] = std::nan("");
      CHECK_THROWS_AS(core::nnls(bad, 3, 2, y), std::invalid_argument);
      CHECK_THROWS_AS(core::nnls(a, 3, 2, std::vector<double>{1, INFINITY, 0}), std::invalid_argument);
    }
  }
}

SCENARIO("The D-S corner frequencies come from the data file, never from code", "[dispersion]") {
  const std::string radio = std::string(FDTD_DATA_DIR) + "/radio_profiles.json";
  GIVEN("the shipped data/fab_profiles.json next to the radio profiles") {
    const app::Catalog c = app::Catalog::load(radio);
    THEN("its wideband_dielectric block gives 1 kHz and 1 THz (exact) with a source that says assumed") {
      REQUIRE(c.widebandDielectric().has_value());
      CHECK(c.widebandDielectric()->lowHz == 1e3);
      CHECK(c.widebandDielectric()->highHz == 1e12);
      CHECK_THAT(c.widebandDielectric()->source, ContainsSubstring("assumed"));
    }
  }
  GIVEN("a catalog made from the radio profiles' text alone (no fab_profiles.json read)") {
    std::ifstream in(radio);
    std::ostringstream text;
    text << in.rdbuf();
    const app::Catalog c = app::Catalog::fromJson(text.str());
    THEN("it has no wideband constants (a wideband run must then refuse, not fall back to numbers in code)") {
      CHECK_FALSE(c.widebandDielectric().has_value());
    }
  }
}
