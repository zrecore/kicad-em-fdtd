// Clang's thread-safety analysis (-Wthread-safety): members marked FDTD_GUARDED_BY(mu) may be read or written
// only while `mu` is held, and the compiler checks every access (docs/PLAN.md, "CPU and GPU parallelism",
// layer 1). The attributes are on only with Clang and libc++, whose std::mutex and std::lock_guard carry the
// capability attributes the analysis needs (libc++ 22 and 23 always; older ones, such as the macOS 15 SDK's,
// only with _LIBCPP_ENABLE_THREAD_SAFETY_ANNOTATIONS, which CMakeLists.txt defines for Clang); elsewhere
// (GCC, MSVC, libstdc++) the macros are empty, and the macOS CI build is where the check runs.
#pragma once

#if defined(__clang__) && defined(_LIBCPP_VERSION)
#define FDTD_GUARDED_BY(x) __attribute__((guarded_by(x)))
#define FDTD_PT_GUARDED_BY(x) __attribute__((pt_guarded_by(x)))
#define FDTD_REQUIRES(...) __attribute__((requires_capability(__VA_ARGS__)))
#define FDTD_EXCLUDES(...) __attribute__((locks_excluded(__VA_ARGS__)))
#define FDTD_NO_THREAD_SAFETY_ANALYSIS __attribute__((no_thread_safety_analysis))
#else
#define FDTD_GUARDED_BY(x)
#define FDTD_PT_GUARDED_BY(x)
#define FDTD_REQUIRES(...)
#define FDTD_EXCLUDES(...)
#define FDTD_NO_THREAD_SAFETY_ANALYSIS
#endif
