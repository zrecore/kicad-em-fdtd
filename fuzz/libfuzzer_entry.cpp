// The libFuzzer entry point of one target (docs/fuzzing.md): fuzz/CMakeLists.txt builds this file once per
// target as fuzz_<name> with FDTD_FUZZ_TARGET set to the name, linked with -fsanitize=fuzzer (libFuzzer's own
// main). Every build also compiles it once (fuzz_entry_check), so it cannot rot while FDTD_FUZZ is off.
#include <cstdio>
#include <cstdlib>

#include "harness.hpp"

#ifndef FDTD_FUZZ_TARGET
#error "FDTD_FUZZ_TARGET must name the target (fuzz/CMakeLists.txt sets it)"
#endif

namespace {
// The target this executable fuzzes, found once; a name that is not a target stops the run at once.
const fuzz::Target& target() {
  static const fuzz::Target* t = [] {
    const fuzz::Target* found = fuzz::findTarget(FDTD_FUZZ_TARGET);
    if (!found) {
      std::fprintf(stderr, "fuzz: no target called %s\n", FDTD_FUZZ_TARGET);
      std::abort();
    }
    return found;
  }();
  return *t;
}
} // namespace

// libFuzzer calls this once per input. A documented refusal returns normally; any other exception leaves
// this function, which terminates the process: libFuzzer then saves the input as a crash.
extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
  (void)fuzz::runOne(target(), data, size);
  return 0;
}
