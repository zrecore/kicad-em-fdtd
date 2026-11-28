// Which commit a binary was built from (cmake/BuildRev.cmake writes the header at every build). A farm worker
// reports it and scripts/solver_rev_check.py compares it with the repository, so a stale solver is caught.
#pragma once
#include <string>
#include <string_view>

namespace app {

std::string_view
buildRev();        // 12 hex digits of HEAD at build time, or "unknown" (not built from a git checkout)
bool buildDirty(); // tracked solver files (src apps data shaders cmake CMakeLists.txt VERSION) differed from
                   // HEAD
std::string buildInfoLine(); // "rev=<buildRev> dirty=<0|1>": what `emfdtd --build-info` prints

} // namespace app
