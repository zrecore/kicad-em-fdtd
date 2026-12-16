// BDD scenarios for the size of a compute dispatch (docs/PLAN.md, "Dispatch size, and a grid-shape cliff on
// the Mac"): one invocation per element, capped at the device's limit, beyond which the kernels' grid-stride
// loop covers the rest.
#include <catch2/catch_test_macros.hpp>
#include <cstdint>
#include <stdexcept>

#include "core/dispatch.hpp"

SCENARIO("A dispatch gives every element one invocation, within the device's workgroup limit") {
  GIVEN("256 invocations per workgroup and a device that allows 2^31 - 1 workgroups (the RTX, KosmicKrisp)") {
    constexpr std::uint32_t local = 256, limit = 2147483647U;
    THEN("1000 elements take 4 workgroups (1024 invocations; 3 would leave 232 elements out)") {
      REQUIRE(core::dispatchGroups(1000, local, limit) == 4);
    }
    THEN("an exact multiple takes no extra workgroup") {
      REQUIRE(core::dispatchGroups(1024, local, limit) == 4);
    }
    THEN("one element, and even none, still dispatch one workgroup (a counter phase has a single "
         "invocation)") {
      REQUIRE(core::dispatchGroups(1, local, limit) == 1);
      REQUIRE(core::dispatchGroups(0, local, limit) == 1);
    }
    THEN("a 46.5 M-node grid takes ceil(nodes / 256) workgroups") {
      REQUIRE(core::dispatchGroups(46'965'504, local, limit) == 183'459);
    }
  }
  GIVEN("a device at Vulkan's guaranteed minimum of 65535 workgroups (the Radeon on the farm PC)") {
    THEN("a large grid is capped at the limit, and the grid-stride loop covers the remaining elements") {
      REQUIRE(core::dispatchGroups(46'965'504, 256, 65535) == 65535);
    }
  }
  GIVEN("a workgroup of no invocations or a device limit of zero") {
    THEN("the size cannot be computed, and it says so instead of dividing by zero or dispatching nothing") {
      REQUIRE_THROWS_AS(core::dispatchGroups(1000, 0, 65535), std::invalid_argument);
      REQUIRE_THROWS_AS(core::dispatchGroups(1000, 256, 0), std::invalid_argument);
    }
  }
}
