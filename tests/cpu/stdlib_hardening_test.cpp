// BDD scenario: the sanitizer builds (the debug, ci and fuzz presets) use the standard library's hardened
// mode, so an out-of-range operator[], front() on an empty container and the like stop the test instead of
// reading past the end. ASan does not see an index past a std::span's end that stays inside the array behind
// it (measured 2026-12-29: exit 0 under ASan and UBSan, SIGTRAP with libc++'s fast mode added). The flag is
// set in CMakeLists.txt and the expectation in tests/CMakeLists.txt, so a build that loses the flag fails to
// compile here. One exception: GCC 15 and later turn _GLIBCXX_ASSERTIONS on by default at -O0, so there a
// lost flag goes unnoticed, which is harmless (the assertions are on anyway). The release preset has neither:
// its numbers must stay bit-identical to the farm's pins. A trap is SIGTRAP on arm64 (SIGILL on x86), which
// ASan and Catch2 do not catch by default; the debug and ci test presets set ASAN_OPTIONS handle_sigtrap=1
// and handle_sigill=1, so ASan prints a stack and aborts and Catch2 names the scenario.
#include <version> // first: it says which standard library this is

#include <catch2/catch_test_macros.hpp>
#include <string>

#if defined(FDTD_EXPECT_HARDENED_STDLIB)
#if defined(_LIBCPP_VERSION) && !defined(_LIBCPP_HARDENING_MODE_FAST)
#error "this libc++ has no hardening modes (they came in libc++ 18): a sanitizer build needs 18 or later"
#elif defined(_LIBCPP_VERSION)
// libc++ 18+ always defines _LIBCPP_HARDENING_MODE (its default is none), so compare, never #ifdef.
static_assert(
    _LIBCPP_HARDENING_MODE == _LIBCPP_HARDENING_MODE_FAST,
    "sanitizer builds must define _LIBCPP_HARDENING_MODE=_LIBCPP_HARDENING_MODE_FAST (CMakeLists.txt)");
#elif defined(__GLIBCXX__)
#if !defined(_GLIBCXX_ASSERTIONS)
#error "sanitizer builds must define _GLIBCXX_ASSERTIONS (CMakeLists.txt)"
#endif
#endif
#endif

// The standard library's hardening as this file was compiled: the library and its mode, for the report.
static std::string hardeningInUse() {
#if defined(_LIBCPP_VERSION) && defined(_LIBCPP_HARDENING_MODE_FAST)
  return _LIBCPP_HARDENING_MODE == _LIBCPP_HARDENING_MODE_FAST ? "libc++ fast" : "libc++ not fast";
#elif defined(_LIBCPP_VERSION)
  return "libc++ before 18 (no hardening modes)"; // the release build must still compile there
#elif defined(__GLIBCXX__)
#if defined(_GLIBCXX_ASSERTIONS)
  return "libstdc++ assertions";
#else
  return "libstdc++ no assertions";
#endif
#else
  return "other standard library (not checked)";
#endif
}

SCENARIO("A sanitizer build checks standard-library bounds; other builds are left as they are") {
  GIVEN("the standard library's hardening this test was compiled with") {
    const std::string mode = hardeningInUse();
    INFO("hardening: " << mode);
#if defined(FDTD_EXPECT_HARDENED_STDLIB) && (defined(_LIBCPP_VERSION) || defined(__GLIBCXX__))
    THEN("a sanitizer build has the fast mode (libc++) or the assertions (libstdc++)") {
      REQUIRE((mode == "libc++ fast" || mode == "libstdc++ assertions"));
    }
#else
    THEN("a build without the expectation (release, tsan, MSVC) only names what it has") {
      REQUIRE_FALSE(mode.empty());
    }
#endif
  }
}
