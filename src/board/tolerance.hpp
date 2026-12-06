// A fitted part's tolerance and the sanity check about it. The model fits every R, L and C at its nominal
// value, ideal; a real part may be off by its tolerance (a 1 pF capacitor sold at +-0.5 pF is off by half),
// and a run does not show what that does. These functions read the tolerance (a footprint field, the value
// text, or a sourced default per kind from data/part_tolerances.json, marked assumed) and write the notes.
// Pure text and arithmetic, no solver; tested in tests/cpu/tolerance_test.cpp.
#pragma once
#include <cstddef>
#include <optional>
#include <set>
#include <string>
#include <vector>

#include "board/snapshot.hpp"
#include "board/voxelize.hpp"

namespace board {

// A default for parts of one kind ('R', 'L' or 'C') up to a value (`upTo` in ohm, henry or farad; 0: no
// limit), either relative (0.05 = 5 %) or absolute (in the part's unit). The first rule that fits applies.
struct ToleranceDefault {
  char kind = 'R';
  double upTo = 0;
  double relative = 0, absolute = 0;
  std::string what;   // "a capacitor of 10 pF or less (D)"
  std::string source; // the maker's document it comes from
};

// The series inductance a 0 ohm part of one package may add that its flat short in the model leaves out:
// up to `lMax` (henry) for a part whose pad centres are at most `upToPitchMm` apart (0: no limit). The
// snapshot carries no footprint name, so the package is read from the pad spacing; the first row that fits
// applies.
struct ZeroOhmRange {
  std::string package; // "0402"
  double upToPitchMm = 0;
  double lMax = 0;
};

// The data file's contents: which footprint fields hold a tolerance, the defaults, and the 0 ohm ranges
// (`zeroOhmWhat` says where the numbers come from; `resonanceFactor` is how many times the matched-load
// |S11| change a measured case near a resonance moved, 0 if none is given).
struct ToleranceRules {
  std::vector<std::string> fields;
  std::vector<ToleranceDefault> defaults;
  std::vector<ZeroOhmRange> zeroOhm;
  std::string zeroOhmWhat;
  double resonanceFactor = 0;
};

// A part's tolerance: relative (always set: an absolute amount over the value) and absolute (0 unless the
// tolerance is an amount in the part's unit); `from` says where it was read, `assumed` that it is a default.
struct PartTolerance {
  double relative = 0, absolute = 0;
  std::string from;
  bool assumed = false;
};

// A tolerance from text for a part of `kind`: "5%", "+-5%", "±5%", "+/-5%", "5 %" (relative); "0.25pF",
// "±0.1nH" (absolute, only in the part's own unit). With `inValue`, the text is a value field and only words
// after the first that carry "%" or a sign are read ("10k 1%", "1pF ±0.1pF"). nullopt if there is none. The
// absolute amount is returned unscaled by the value (relative 0); toleranceOf sets the relative share.
std::optional<PartTolerance> parseTolerance(const std::string& text, char kind, bool inValue);

// The tolerance of a part of `kind` with nominal value `nominal` (ohm, henry or farad): its first tolerance
// field named in `rules.fields`, else its value text, else the first default that fits (assumed). A part with
// none of these (no default for the kind) gets relative 0 and `assumed`, from "no default".
PartTolerance toleranceOf(const Component& c, char kind, double nominal, const ToleranceRules& rules);

// The sanity-check lines for every two-terminal part the model fits by value (the same decision as the
// voxelizer: board/parts.hpp modelPart): its value, tolerance and source, its resistance or reactance at
// `hz` and the band across the tolerance, and the two `--part` commands that run its corners. A line is a
// "WARNING: CHECK part tolerance" when the relative tolerance is at least `warnRelative`, else "CHECK part
// tolerance". A 0 ohm part read from its value says that its series inductance is not modelled, how large
// it may be for its package (rules.zeroOhm, assumed), its reactance at `hz` and the |S11| change that alone
// makes against a matched port, that a resonance makes it several times more, and the remedies (copper,
// BOM, bench, then --part REF=l..n); it warns like any part, its upper reactance standing for its impedance,
// and comes first when it warns (its relative tolerance has no bound). A short the user set (--part
// REF=short or r0) is named as such, plainly. Largest relative tolerance first; `shown` lines at most
// (0: all), the last counting the rest. A warning also needs the part's
// impedance magnitude at `hz` within a factor `ratio` of the port's `portOhm`: a part far from it (a DC block
// of under an ohm, a bias resistor of kilohms) is listed with that reason and not warned about, since its
// tolerance hardly moves the match (a judgment: a series coupling part far above the port's impedance is the
// exception, and its line still names its corners).
// Only parts in `fitted` are named (the voxelizer's Model::fittedParts: a part whose pads it could not use is
// left open there and has no line here); nullptr names every part modelPart would fit. A part whose values
// the user set (--part REF=c..) is named as set by the user, with no tolerance and no corners.
std::vector<std::string> partToleranceNotes(const Snapshot& s, const Selection& sel, double hz,
                                            const ToleranceRules& rules, double warnRelative, double portOhm,
                                            double ratio, std::size_t shown,
                                            const std::set<std::string>* fitted = nullptr);

} // namespace board
