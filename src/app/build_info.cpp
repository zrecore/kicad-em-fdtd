#include "app/build_info.hpp"

#include "build_rev.hpp"

namespace app {

std::string_view buildRev() {
  return FDTD_BUILD_REV;
}

bool buildDirty() {
  return FDTD_BUILD_DIRTY != 0;
}

std::string buildInfoLine() {
  return "rev=" + std::string(buildRev()) + " dirty=" + (buildDirty() ? "1" : "0");
}

} // namespace app
