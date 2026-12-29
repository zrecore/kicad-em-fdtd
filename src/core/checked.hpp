// Size arithmetic that cannot wrap: a product or sum of counts read from a file or a mesh is checked before
// it sizes an allocation (the resource-safety audit, out/resource-audit-20261228/REPORT.md, principle 1).
// Each returns nothing when the exact result does not fit in 64 bits, so the caller refuses instead of
// allocating a wrapped, small size.
#pragma once
#include <cstdint>
#include <initializer_list>
#include <limits>
#include <optional>

namespace core {

// a * b, or nothing if it does not fit in 64 bits.
inline std::optional<std::uint64_t> checkedMul(std::uint64_t a, std::uint64_t b) {
  if (a != 0 && b > std::numeric_limits<std::uint64_t>::max() / a)
    return std::nullopt;
  return a * b;
}

// a + b, or nothing if it does not fit in 64 bits.
inline std::optional<std::uint64_t> checkedAdd(std::uint64_t a, std::uint64_t b) {
  if (b > std::numeric_limits<std::uint64_t>::max() - a)
    return std::nullopt;
  return a + b;
}

// The product of all factors, or nothing if any partial product does not fit in 64 bits (an empty list is 1).
inline std::optional<std::uint64_t> checkedProduct(std::initializer_list<std::uint64_t> factors) {
  std::uint64_t p = 1;
  for (std::uint64_t f : factors) {
    const auto next = checkedMul(p, f);
    if (!next)
      return std::nullopt;
    p = *next;
  }
  return p;
}

} // namespace core
