// The saved field data of a run, so a finished run can be opened again without solving (docs/PLAN.md,
// Next steps 16). A phasor file: magic "EMFP", version, frequency and voxel counts, the frequencies, then per
// frequency a float scale and the real and imaginary parts as IEEE half floats of value / scale (solver-unit
// values are far below half precision's range, so each frequency is scaled to its own peak). Little-endian.
#pragma once
#include <cstdint>
#include <filesystem>
#include <memory>
#include <string>
#include <string_view>

#include "app/host_memory.hpp"
#include "viz/phasor.hpp"

namespace app {

// IEEE half floats, round to nearest even; toHalf needs |f| <= 1 (the callers scale by a peak, because a half
// float holds only 6e-8 to 65504 and solver units are far below that). Public: the far-field recording shares
// them.
std::uint16_t toHalf(float f);
float fromHalf(std::uint16_t h); // exact: every half float is a float

// Writes `acc` to `file` as half-float phasors, whole or not at all (app::DurableFile: a temporary name, then
// a rename); throws app::WriteError naming the file when the disk refuses.
void savePhasors(const std::filesystem::path& file, const viz::PhasorAccumulator& acc);

// Throws std::runtime_error for a missing, foreign, truncated or too-new file, for a file whose size is not
// exactly what its header claims, and when the values would need more memory than `ram` has in all (16 bytes
// per value at the reader's peak, against HostRam::totalBytes). Both are checked before anything is
// allocated. The first form reads the machine's RAM (app::hostRam).
std::unique_ptr<viz::PhasorAccumulator> loadPhasors(const std::filesystem::path& file);
// The same against a given machine's RAM (a test gives a fixed one).
std::unique_ptr<viz::PhasorAccumulator> loadPhasors(const std::filesystem::path& file, const HostRam& ram);
// The same from a phasor file's bytes, with the same checks and refusals; `name` (the file's) ends each
// refusal. The fuzz target drives this one with a small `ram` (fuzz/, docs/fuzzing.md).
std::unique_ptr<viz::PhasorAccumulator> parsePhasors(std::string_view bytes, const HostRam& ram,
                                                     const std::string& name);

} // namespace app
