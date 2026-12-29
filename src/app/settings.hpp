// Radio profiles and the settings registry behind the solver's first screen.
//   data/radio_profiles.json  ->  Catalog (bands, channels, meshing rules; every number sourced)
//   Catalog + user changes    ->  Settings (one registry: label, plain-words help, group, tier, default,
//   source) Settings + board facts    ->  RunPlan (sweep, excitation band, cells): nothing here is a constant
//   in code.
// The same registry drives the preview screen, the search box, the saved files and the run summary.
#pragma once
#include <array>
#include <map>
#include <optional>
#include <set>
#include <stdexcept>
#include <string>
#include <variant>
#include <vector>

#include "app/far_field.hpp"
#include "board/tolerance.hpp"

namespace app {

// The ceiling (and default) of the setting max_lines_per_axis, and the most lines a --fixed-lines box may
// hold per axis: the farm's own cap (plugin farm/jobs.py MAX_FIXED_LINES, farm/preflight.py MAX_LINES), 20 x
// the largest real grid (956 lines on an axis of the 81.4 M-cell coupon D60_R2).
inline constexpr double kMaxLinesPerAxis = 20000;

struct SettingsError : std::runtime_error {
  using std::runtime_error::runtime_error;
};

struct Channel {
  std::string label;
  double centerHz, widthHz;
};

struct Variant {
  std::string name;
  std::array<double, 2> bandHz;
  std::vector<Channel> channels;
  std::string source, status; // status: verified, unverified or assumed
};

struct MeshPreset {
  std::string label;
  double cellsPerWavelength;
};

struct Meshing {
  double sweepMarginFraction, excitationMarginFraction, portImpedanceOhm, boundaryDistanceWavelengths;
  std::size_t sweepPoints;
  std::string defaultPreset;
  std::vector<std::pair<std::string, MeshPreset>> presets; // in file order
};

// One fabricator stackup from data/fab_profiles.json, for a given number of copper layers. Dielectrics are
// listed top to bottom; a field named in `assumed` is not published by the fab (`source` says what was used).
struct FabDielectric {
  std::string name, material, source;
  double thickness, epsilonR, lossTangent; // metres
  std::vector<std::string> assumed;
};
struct FabProfile {
  std::string id, name, source, finish;
  std::size_t layers = 0;
  double copperOuterUm = 0, copperInnerUm = 0; // 0 = none
  std::vector<FabDielectric> dielectrics;
};
inline constexpr std::size_t kMaxDielectrics = 7; // settings slots: up to an 8-layer board

// The corner frequencies of the Djordjevic-Sarkar permittivity that the wideband dielectric model fits
// (data/fab_profiles.json, "wideband_dielectric"; assumed values, the file says why). Hz.
struct WidebandDielectric {
  double lowHz = 0, highHz = 0;
  std::string source;
};

class Catalog {
public:
  static Catalog load(const std::string& path);
  static Catalog fromJson(const std::string& text); // throws SettingsError naming the missing field

  const std::string& defaultProfile() const { return defaultProfile_; }
  std::vector<std::string> profileIds() const;
  std::string profileName(const std::string& id) const;
  std::vector<std::string> variantIds(const std::string& profile) const;
  std::string defaultVariant(const std::string& profile) const;
  const Variant& variant(const std::string& profile, const std::string& variantId) const; // "" = default
  const Meshing& meshing() const { return meshing_; }
  const std::vector<FabProfile>& fabProfiles() const { return fab_; }
  const FabProfile& fabProfile(const std::string& id) const; // throws SettingsError if unknown
  // The wideband dielectric model's constants; empty when the data file has none (a wideband run then
  // refuses).
  const std::optional<WidebandDielectric>& widebandDielectric() const { return wideband_; }
  // Fitted parts' tolerance fields and defaults (data/part_tolerances.json next to the radio profiles; empty
  // if absent: every part's tolerance is then 'no default').
  const board::ToleranceRules& toleranceRules() const { return tolerance_; }
  // Default field colours ("#RRGGBB") from data/ui_defaults.json; key is "dark_negative", "dark_positive",
  // ...
  const std::map<std::string, std::string>& uiColours() const { return uiColours_; }
  // Sequential colour maps from data/colormaps.json (id -> 256 entries, dark to light, and the source's
  // note).
  struct ColourMapDef {
    std::string note;
    std::vector<std::array<std::uint8_t, 3>> colours;
  };
  const std::map<std::string, ColourMapDef>& colourMaps() const { return colourMaps_; }

private:
  struct Profile {
    std::string id, name, defaultVariant;
    std::vector<std::pair<std::string, Variant>> variants;
  };
  const Profile& profile(const std::string& id) const;
  std::string defaultProfile_;
  Meshing meshing_{};
  std::map<std::string, std::string> uiColours_{{"dark_negative", "#00BEEB"},
                                                {"dark_positive", "#D2149F"},
                                                {"light_negative", "#2150AA"},
                                                {"light_positive", "#B2182B"}};
  std::map<std::string, ColourMapDef> colourMaps_; // empty if data/colormaps.json is absent
  std::vector<Profile> profiles_;
  std::vector<FabProfile> fab_;     // from fab_profiles.json next to the radio profiles; empty if absent
  board::ToleranceRules tolerance_; // from part_tolerances.json; empty if absent
  std::optional<WidebandDielectric> wideband_; // fab_profiles.json's wideband_dielectric block, if present
};

enum class Tier { Essential, Common, Advanced, Expert };
enum class Kind { Number, Choice, Colour, Text }; // Colour: text "#RRGGBB"; Text: free text, checked by key
enum class Source { Default, Profile, User };
using Value = std::variant<double, std::string>;

// Which settings a file or a reset covers. Personal settings are how the window looks and reads (theme, text
// size, contrast, motion, transparency, font, panels, field colours): they belong to the person and are saved
// in their own preferences file for every board (the user's decision, 2026-12-17), never in a board's
// settings.json or a run record. Board settings are everything else.
// Machine is the part of Personal that sets how a run uses this computer and never changes its result (the
// thread count: results are bit-identical at any count); headless runs read only these from the preferences
// file.
enum class Scope : std::uint8_t { All, Board, Personal, Machine };
bool isPersonal(const std::string& key);
// True for the personal keys a headless run also reads (Scope::Machine): today only cpu_threads.
bool isMachine(const std::string& key);

struct SettingDef {
  std::string key, label, help, group, unit;
  Tier tier;
  Kind kind;
  double min = 0, max = 0;           // Number
  std::vector<std::string> keywords; // extra search words
};

class Settings {
public:
  explicit Settings(const Catalog& catalog);

  const std::vector<SettingDef>& defs() const { return defs_; }
  const SettingDef& def(const std::string& key) const;
  const Catalog& catalog() const { return catalog_; }
  double number(const std::string& key) const;
  std::string text(const std::string& key) const;
  Source source(const std::string& key) const;
  std::vector<std::string> choices(const std::string& key) const; // for Kind::Choice, current valid values

  void set(const std::string& key, const Value& v); // validates; throws SettingsError naming the key
  void reset(const std::string& key);
  void
  resetAll(Scope scope = Scope::All); // back to defaults: every setting, the board's or the personal ones
  void selectProfile(const std::string& profile, const std::string& variant = "");
  std::vector<std::string> modifiedKeys() const;
  const Variant& currentVariant() const;

  // The user's deviations only, of the settings in `scope`. Personal files carry no profile.
  std::string toJson(Scope scope = Scope::All) const;
  // Applies a saved file's settings that are in `scope`; a setting outside it is not applied and the skipped
  // ones are named in one line of `problems` (a board file written before personal settings existed).
  void fromJson(const std::string& text, std::vector<std::string>& problems, Scope scope = Scope::All);

  // Keys to show: the essential ones, plus every non-essential setting of the expanded groups; with a
  // non-empty query, every setting that matches it (any tier), in registry order.
  std::vector<std::string> visible(const std::set<std::string>& expandedGroups,
                                   const std::string& query) const;
  std::string groupOf(const std::string& key) const { return def(key).group; }
  std::vector<std::string> groups() const; // in registry order

private:
  std::string pcbProfileId() const; // "board" or a fab profile id
  Value defaultValue(const std::string& key) const;
  Value effective(const std::string& key) const;
  void build();
  const Catalog& catalog_;
  std::vector<SettingDef> defs_;
  std::map<std::string, Value> user_;
};

// "#RRGGBB" to bytes; throws SettingsError if it is not that form.
std::array<std::uint8_t, 3> parseColour(const std::string& text);

// Everything the run needs, derived from the settings and two facts about the board.
struct RunPlan {
  std::array<double, 2> bandHz, sweepHz, excitationHz;
  std::size_t sweepPoints;
  double portImpedanceOhm;
  double coarseCell, fineCell, dielectricCell, airMargin; // metres
  double airNearCell, airNearHeight;                      // metres, 0: off
  double airGrowth;                                       // air cell growth ratio next to the board, 1: even
  double lateralGrowth;       // lateral cell growth ratio away from refinement boxes
  bool hardCellLimit = false; // no lateral cell larger than its box or the coarse size, snapped or not
  double portReach = 0;       // metres the fine box reaches out from each port; 0: two coarse cells
  bool copperSlab = false;    // copper layers with a thickness fill cells of it
  std::size_t pmlCells, maxSteps, sampleEvery;
  double courant, decay;
  std::string backend;        // auto, gpu or cpu
  std::string fieldComponent; // ez, ex or ey
  std::size_t animationFrequencies, volumeResolution;
  FarFieldRequest farField;
};

// maxEpsilonR sets the shortest wavelength; minDielectricThickness (0 = unknown) bounds the vertical cell.
RunPlan makePlan(const Settings& s, double maxEpsilonR, double minDielectricThickness = 0);

// Releases the search text once the user has stopped typing for `delay` seconds.
class Debouncer {
public:
  explicit Debouncer(double delaySeconds) : delay_(delaySeconds) {}
  void update(const std::string& text, double nowSeconds) {
    text_ = text;
    changed_ = nowSeconds;
    pending_ = true;
  }
  std::optional<std::string> poll(double nowSeconds) {
    if (pending_ && nowSeconds - changed_ >= delay_) {
      pending_ = false;
      return text_;
    }
    return std::nullopt;
  }

private:
  double delay_, changed_ = 0;
  std::string text_;
  bool pending_ = false;
};

} // namespace app
