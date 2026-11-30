#include "app/far_field.hpp"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>

#include "app/settings.hpp"

namespace app {

namespace {
// A frequency in Hz as text in GHz, four significant digits: for messages only.
std::string ghz(double hz) {
  char b[32];
  std::snprintf(b, sizeof b, "%.4g GHz", hz * 1e-9);
  return b;
}
// Whether f lies in the closed range r. Closed, because a user may ask for exactly the edge of the band.
bool inside(double f, const std::array<double, 2>& r) {
  return f >= r[0] && f <= r[1];
}
// |z| in dB. Floored at -120 dB so a perfect match is a number and not minus infinity.
double db(const std::complex<double>& z) {
  return 20 * std::log10(std::max(std::abs(z), 1e-6));
}
// The index of the |S11| minimum; only for a non-empty curve.
std::size_t lowest(const fdtd::SParam1& s) {
  std::size_t k = 0;
  for (std::size_t i = 1; i < s.s11.size(); ++i)
    if (std::abs(s.s11[i]) < std::abs(s.s11[k]))
      k = i;
  return k;
}
} // namespace

// Reads the list by hand instead of with a stream: a stream would accept "2.4GHz" as 2.4 and stop, and this
// setting must refuse a typo by naming it rather than record at a frequency the user did not type.
std::vector<double> parseGhzList(const std::string& text) {
  std::vector<double> out;
  if (text.find_first_not_of(" \t") == std::string::npos)
    return out;
  for (std::size_t at = 0; at <= text.size();) {
    // the last entry has no comma after it: it ends at the end of the text (so "2.4," has an empty last
    // entry)
    const std::size_t comma = std::min(text.find(',', at), text.size());
    const std::string raw = text.substr(at, comma - at);
    const auto a = raw.find_first_not_of(" \t"), b = raw.find_last_not_of(" \t");
    const std::string item = a == std::string::npos ? "" : raw.substr(a, b - a + 1);
    char* end = nullptr;
    const double v = std::strtod(item.c_str(), &end);
    if (item.empty() || end != item.c_str() + item.size() || !std::isfinite(v) || !(v > 0))
      throw SettingsError("far-field list: '" + item +
                          "' is not a frequency in GHz (example: 2.402,2.44,2.48)");
    out.push_back(v * 1e9); // GHz is for people; everything inside is Hz
    at = comma + 1;
  }
  // each frequency costs an accumulator over the whole box, so a pasted table is a mistake, not a wish
  if (out.size() > kMaxFarFieldPoints)
    throw SettingsError("far-field list: at most " + std::to_string(kMaxFarFieldPoints) + " frequencies");
  return out;
}

// Every mode that looks for the resonance uses this one finder, so the frequency a run records, the one the
// window shows and the one a test expects cannot come from different rules.
std::vector<double> s11Dips(const fdtd::SParam1& s, double thresholdDb, std::size_t most) {
  if (s.s11.empty())
    return {};
  std::vector<std::size_t> dips;
  for (std::size_t i = 1; i + 1 < s.s11.size(); ++i)
    // <= on one side only: a flat bottom of two equal points is one dip
    if (db(s.s11[i]) <= thresholdDb && std::abs(s.s11[i]) < std::abs(s.s11[i - 1]) &&
        std::abs(s.s11[i]) <= std::abs(s.s11[i + 1]))
      dips.push_back(i);
  // no dip at all is still a question with an answer: the best the antenna does in this sweep (an end point
  // counts here, because a resonance just outside the sweep shows as a minimum at its edge)
  if (dips.empty())
    dips.push_back(lowest(s));
  std::ranges::sort(dips,
                    [&](std::size_t a, std::size_t b) { return std::abs(s.s11[a]) < std::abs(s.s11[b]); });
  dips.resize(std::min(dips.size(), most));
  std::ranges::sort(dips); // chosen by depth, reported by frequency
  std::vector<double> out;
  out.reserve(dips.size());
  for (std::size_t i : dips)
    out.push_back(s.frequenciesHz[i]);
  return out;
}

// The one place the five modes turn into frequencies (dry run, command line and window all call it).
// The user's own list is checked first, in every mode: a wrong number typed by a person is an error to show,
// while a profile channel that does not fit is only left out with a note, because the user did not type it.
FarFieldChoice chooseFarField(const FarFieldRequest& req, const std::array<double, 2>& bandHz,
                              const std::array<double, 2>& sweepHz, const std::array<double, 2>& excitationHz,
                              const fdtd::SParam1* s11) {
  FarFieldChoice c;
  for (double f : req.listHz)
    if (!inside(f, excitationHz))
      throw SettingsError("far-field frequency " + ghz(f) + " is outside the band the source covers (" +
                          ghz(excitationHz[0]) + " to " + ghz(excitationHz[1]) + ")");
  if (req.mode == "channels") {
    for (double f : req.channelsHz) {
      if (inside(f, sweepHz)) // not the excited band: a moved band still excites its old channels a little
        c.hz.push_back(f);
      else
        c.notes.push_back("far field: the profile's channel at " + ghz(f) +
                          " is outside the reported sweep and is left out");
    }
    if (c.hz.empty()) { // half of the profile variants have no channels, and a moved band has none inside it
      c.hz = {bandHz[0], 0.5 * (bandHz[0] + bandHz[1]), bandHz[1]};
      c.notes.emplace_back(
          "far field: no channel of the profile to record, so the band's start, center and end are");
    }
  } else if (req.mode == "even") {
    // the points include both ends of the sweep, as the five fixed points before this setting did
    const std::size_t n = std::max<std::size_t>(1, req.points);
    for (std::size_t i = 0; i < n; ++i)
      c.hz.push_back(n == 1 ? 0.5 * (sweepHz[0] + sweepHz[1])
                            : sweepHz[0] + (sweepHz[1] - sweepHz[0]) * static_cast<double>(i) /
                                               static_cast<double>(n - 1));
  } else if (req.mode == "list") {
    if (req.listHz.empty())
      throw SettingsError(
          "far-field mode 'list' needs frequencies in far_field_ghz (example: 2.402,2.44,2.48)");
  } else if (req.needsS11()) {
    if (!s11 || s11->s11.empty())
      throw SettingsError("far-field mode '" + req.mode + "' needs the S11 of a finished solve");
    c.hz = s11Dips(*s11);
    // the user's list is added below: the resonance is what the antenna does, the list what the product needs
  } else {
    throw SettingsError("unknown far-field mode '" + req.mode + "'");
  }
  c.hz.insert(c.hz.end(), req.listHz.begin(), req.listHz.end());
  std::ranges::sort(c.hz);
  // closer than 1 ppm is the same frequency typed twice, not two points
  const auto tail = std::ranges::unique(c.hz, [](double a, double b) { return b - a < 1e-6 * b; });
  c.hz.erase(tail.begin(), tail.end());
  return c;
}

// Before a solve the dips are unknown, so a mode that waits for them is checked by what is known: its list.
// An empty list is fine there (only the mode "list" needs one), so it is checked as "even", which never
// fails.
void checkFarField(const FarFieldRequest& req, const std::array<double, 2>& bandHz,
                   const std::array<double, 2>& sweepHz, const std::array<double, 2>& excitationHz) {
  FarFieldRequest r = req;
  if (r.needsS11()) // the list is all that is known before a solve
    r.mode = r.listHz.empty() ? "even" : "list";
  chooseFarField(r, bandHz, sweepHz, excitationHz);
}

// Why half the -10 dB bandwidth: inside it the pattern and the gain of a resonant antenna barely change, so a
// point there is as good as the dip. Why at least 1 %: a shallow dip has no -10 dB band, and 1 % is about the
// uncertainty of the resonance itself (docs/trust.md), so nearer than that is not a difference.
std::string farFieldWarning(const std::vector<double>& recordedHz, const fdtd::SParam1& s) {
  if (recordedHz.empty() || s.s11.empty())
    return "";
  const std::size_t k = lowest(s);
  const double f = s.frequenciesHz[k];
  std::size_t lo = k, hi = k;
  if (db(s.s11[k]) <= -10) {
    while (lo > 0 && db(s.s11[lo - 1]) <= -10)
      --lo;
    while (hi + 1 < s.s11.size() && db(s.s11[hi + 1]) <= -10)
      ++hi;
  }
  const double reach = std::max(0.01 * f, 0.5 * (s.frequenciesHz[hi] - s.frequenciesHz[lo]));
  double nearest = recordedHz.front();
  for (double r : recordedHz)
    if (std::abs(r - f) < std::abs(nearest - f))
      nearest = r;
  if (std::abs(nearest - f) <= reach)
    return "";
  return "WARNING: the best match is at " + ghz(f) + ", but the nearest recorded far-field frequency is " +
         ghz(nearest) +
         ": the far field shown is not the one at the antenna's resonance (set far_field_ghz, or "
         "far_field_mode resonance or record)";
}

} // namespace app
