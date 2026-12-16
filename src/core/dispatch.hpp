// The size of a compute dispatch: one invocation per element, capped at the device's workgroup limit. Every
// kernel that uses it loops grid-stride (`n += gl_NumWorkGroups.x * gl_WorkGroupSize.x`), so a capped
// dispatch still covers all elements. Why not a fixed count: at the fixed 8192 workgroups the Apple GPU
// slowed up to 4.8x on some grid shapes, and a fixed 131072 left small grids mostly idle (21 to 33 % slower
// on a 3.7 M-cell board); one invocation per element was the fastest or tied on every case measured, on the
// Mac and the RTX (docs/PLAN.md, "Dispatch size, and a grid-shape cliff on the Mac", 2026-12-15).
#pragma once
#include <algorithm>
#include <cstdint>
#include <stdexcept>

namespace core {

// Workgroups for `elements` invocations of `localSize` each: ceil(elements / localSize), at least 1 (a phase
// with nothing to do still dispatches one, harmless) and at most `deviceLimit`
// (VkPhysicalDeviceLimits::maxComputeWorkGroupCount[0]; Vulkan guarantees only 65535). Throws
// std::invalid_argument if localSize or deviceLimit is 0.
inline std::uint32_t dispatchGroups(std::uint64_t elements, std::uint32_t localSize,
                                    std::uint32_t deviceLimit) {
  if (localSize == 0 || deviceLimit == 0)
    throw std::invalid_argument("dispatchGroups: the workgroup size and the device limit must be positive");
  const std::uint64_t groups = (elements + localSize - 1) / localSize;
  return static_cast<std::uint32_t>(std::clamp<std::uint64_t>(groups, 1, deviceLimit));
}

} // namespace core
