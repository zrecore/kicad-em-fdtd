// The model selection in the sidecar file next to the board (never in the KiCAD design): the nets the user
// picked, each two-terminal part's treatment and each part's body treatment. The net walk is not stored: it
// is recomputed from the picked nets and the snapshot, so it follows the board when it changes.
#pragma once
#include <filesystem>
#include <set>
#include <string>

#include "board/refine_suggest.hpp"
#include "board/voxelize.hpp"

namespace app {

// What the user chose for one suggested refinement box (board/refine_suggest.hpp), keyed by its stable id. A
// suggestion without a choice is applied: on by default since 2026-12-11 (the user: "the plugin should
// automatically handle the fine cell near ports fix"), so an entry exists only once the user made a choice.
struct RefineChoice {
  bool enabled = true;
  double cellMm = 0; // 0: the suggestion's own cell
};

struct StoredSelection {
  std::set<std::string> pickedNets;
  std::set<std::string> extraGroundNets;
  std::map<std::string, board::PartTreatment> parts;
  std::map<std::string, board::BodyTreatment> bodies;
  board::BodyTreatment defaultBody;
  std::string antennaRef; // the footprint the Antenna tab checks (empty: the first one a rule recognises)
  std::map<std::string, RefineChoice> refinement;
};

// The suggestions to apply: every one the user did not switch off, its box's cell the one the user typed
// where there is one (metres, as RefineBox) and its reason then naming that cell. Pure logic.
std::vector<board::RefineSuggestion>
appliedRefinement(const std::vector<board::RefineSuggestion>& suggestions,
                  const std::map<std::string, RefineChoice>& choices);

void saveSelection(const std::filesystem::path& file, const StoredSelection& s);
// A missing file gives an empty selection; a file that cannot be read throws SettingsError (never silently
// replaced).
StoredSelection loadSelection(const std::filesystem::path& file);

} // namespace app
