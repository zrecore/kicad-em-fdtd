cmake_minimum_required(VERSION 3.24)
# The version (semantic versioning: MAJOR.MINOR.PATCH[-prerelease]) lives only in the VERSION file;
# scripts/version.sh bumps it and keeps plugin/pyproject.toml in step.
file(STRINGS ${CMAKE_CURRENT_SOURCE_DIR}/VERSION FDTD_VERSION LIMIT_COUNT 1)
string(REGEX MATCH "^[0-9]+\\.[0-9]+\\.[0-9]+" FDTD_VERSION_CORE "${FDTD_VERSION}")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS ${CMAKE_CURRENT_SOURCE_DIR}/VERSION)
project(kicad_em_fdtd VERSION ${FDTD_VERSION_CORE} LANGUAGES CXX)
if(APPLE)
  enable_language(OBJCXX) # system accessibility queries and the screen-reader adapter
endif()

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)
option(FDTD_SANITIZE "ASan + UBSan" OFF)
option(FDTD_VALIDATION "Run GPU tests with the Vulkan validation layer" ON)
option(FDTD_WARNINGS_AS_ERRORS "-Werror" OFF)
option(FDTD_TSAN "ThreadSanitizer (not with FDTD_SANITIZE: the two cannot be combined)" OFF)
option(FDTD_CCACHE "Compile through ccache when it is installed (scripts/check.sh turns it on)" OFF)
option(FDTD_FUZZ "Build the libFuzzer targets (fuzz/, docs/fuzzing.md; needs LLVM's clang: the fuzz preset)" OFF)

# ccache, opt in: one cache shared by every worktree on a machine (its cache_dir and base_dir live in the user's
# ccache.conf, not here). Set before the FetchContent dependencies so GLFW (C and Objective-C), Dear ImGui and Catch2
# are cached too. Plain variables, not cache entries: turning the option OFF gives exactly the build without it.
# The trial behind it (hit rate across worktrees, object identity, Ninja dependencies, .mm and sanitizers):
# docs/PLAN.md, "Compiler cache" (89 % hits in a second worktree, the solver byte-identical with and without it) and
# out/ccache-trial-20261226/. ccache is a build-time tool (GPL-3.0-or-later), never linked or shipped.
if(FDTD_CCACHE)
  find_program(FDTD_CCACHE_PROGRAM ccache)
  if(FDTD_CCACHE_PROGRAM)
    foreach(lang C CXX OBJC OBJCXX)
      set(CMAKE_${lang}_COMPILER_LAUNCHER ${FDTD_CCACHE_PROGRAM})
    endforeach()
    # Debug info names the compile directory; "." makes -g objects (the debug and ci presets) the same in every
    # worktree, so ccache can share them (its manual, "Compiling in different directories"). Compile only.
    if(CMAKE_CXX_COMPILER_ID MATCHES "Clang")
      add_compile_options("$<$<COMPILE_LANGUAGE:C,CXX,OBJC,OBJCXX>:-fdebug-compilation-dir=.>")
    endif()
    message(STATUS "ccache: on (${FDTD_CCACHE_PROGRAM})")
  else()
    message(WARNING "FDTD_CCACHE is ON but ccache was not found: building without it")
  endif()
endif()

# One place for compile flags: every target links fdtd_options.
add_library(fdtd_options INTERFACE)
if(MSVC)
  # cl takes /W3 (-Wall is extremely noisy on it) and needs these for portable source: UTF-8 sources,
  # strict conformance, M_PI from <cmath>, no min/max macros from <windows.h>.
  target_compile_options(fdtd_options INTERFACE /W3 /utf-8 /permissive-)
  target_compile_definitions(fdtd_options INTERFACE _USE_MATH_DEFINES NOMINMAX _CRT_SECURE_NO_WARNINGS)
  if(FDTD_WARNINGS_AS_ERRORS)
    target_compile_options(fdtd_options INTERFACE /WX)
  endif()
  if(FDTD_SANITIZE)
    target_compile_options(fdtd_options INTERFACE /fsanitize=address)
  endif()
else()
  target_compile_options(fdtd_options INTERFACE -Wall -Wextra -Wshadow
    # Vulkan create-info structs are initialised as {sType}; the other fields are intentionally zero.
    -Wno-missing-field-initializers)
  # Clang checks lock use on members marked FDTD_GUARDED_BY (src/core/thread_annotations.hpp); GCC has no such
  # analysis and would refuse the flag. libc++ older than about 21 (the macOS 15 SDK on CI) marks std::mutex
  # as a capability only with _LIBCPP_ENABLE_THREAD_SAFETY_ANNOTATIONS; newer ones always do, and accept it.
  if(CMAKE_CXX_COMPILER_ID MATCHES "Clang")
    target_compile_options(fdtd_options INTERFACE -Wthread-safety)
    target_compile_definitions(fdtd_options INTERFACE _LIBCPP_ENABLE_THREAD_SAFETY_ANNOTATIONS)
  endif()
  if(FDTD_WARNINGS_AS_ERRORS)
    target_compile_options(fdtd_options INTERFACE -Werror)
  endif()
  if(FDTD_SANITIZE)
    # -fno-sanitize-recover: undefined behaviour stops the test with exit 1. By default UBSan prints and goes on, and
    # ctest hides a passing test's output, so a float-to-integer cast of infinity (the x86-only divide by zero of
    # 2026-12-26, docs/lessons.md 60) passed here unseen; the whole fast suite was clean with it made fatal.
    # Held in variables because tests/CMakeLists.txt gives Catch2 the same compile options and hardening
    # definitions (see there for why); one list each, so the two cannot drift apart.
    set(FDTD_SANITIZE_COMPILE_OPTIONS -fsanitize=address,undefined -fno-sanitize-recover=undefined
                                      -fno-omit-frame-pointer)
    target_compile_options(fdtd_options INTERFACE ${FDTD_SANITIZE_COMPILE_OPTIONS})
    target_link_options(fdtd_options INTERFACE -fsanitize=address,undefined -fno-sanitize-recover=undefined)
    # The standard library's own bounds checks, in the sanitizer builds only (debug, ci, fuzz): an out-of-range
    # operator[], front() on an empty container and the like trap instead of reading on. ASan misses an index past
    # a std::span's end that stays inside the array behind it; libc++'s fast mode (libc++ 18 and later: Apple's,
    # the macOS 15 SDK's 19 on CI, Homebrew LLVM's) stops it with one compare. libstdc++ (GCC) reads
    # _GLIBCXX_ASSERTIONS; each library ignores the other's macro. Never in release: the farm pins release builds
    # and their numbers must stay bit-identical. tests/cpu/stdlib_hardening_test.cpp fails to build without it.
    set(FDTD_STDLIB_HARDENING_DEFINITIONS _LIBCPP_HARDENING_MODE=_LIBCPP_HARDENING_MODE_FAST _GLIBCXX_ASSERTIONS)
    target_compile_definitions(fdtd_options INTERFACE ${FDTD_STDLIB_HARDENING_DEFINITIONS})
  endif()
  # Every threaded path (core::parallelFor, the window's solve thread, the farm client) runs under it in CI
  # (docs/PLAN.md, "CPU and GPU parallelism"); tests/tsan_canary.cpp proves it is really on.
  if(FDTD_TSAN)
    if(FDTD_SANITIZE)
      message(FATAL_ERROR "FDTD_TSAN and FDTD_SANITIZE cannot be combined")
    endif()
    target_compile_options(fdtd_options INTERFACE -fsanitize=thread -fno-omit-frame-pointer -g)
    target_link_options(fdtd_options INTERFACE -fsanitize=thread)
  endif()
endif()

# libFuzzer's coverage instrumentation on everything the fuzz targets link (fuzz/CMakeLists.txt adds the runtime,
# -fsanitize=fuzzer, to the fuzz executables only). Apple's clang and MSVC have no libFuzzer, hence the check.
if(FDTD_FUZZ)
  if(NOT CMAKE_CXX_COMPILER_ID STREQUAL "Clang")
    message(FATAL_ERROR "FDTD_FUZZ needs LLVM's clang (the fuzz preset uses Homebrew's), not ${CMAKE_CXX_COMPILER_ID}")
  endif()
  target_compile_options(fdtd_options INTERFACE -fsanitize=fuzzer-no-link)
endif()

find_package(Vulkan REQUIRED COMPONENTS glslc)
# LunarG's macOS SDK ships the loader as vulkan.framework, which binaries reference as @rpath/vulkan.framework; without
# an LC_RPATH to its folder they abort at launch with "Library not loaded" (found on an Intel Mac worker, 2026-12-26).
# Homebrew's loader is a plain dylib with an absolute install name, so this branch does not apply to it (CI, packages).
if(APPLE AND Vulkan_LIBRARY MATCHES "^(.*)/[^/]+\\.framework")
  list(APPEND CMAKE_BUILD_RPATH "${CMAKE_MATCH_1}")
  list(APPEND CMAKE_INSTALL_RPATH "${CMAKE_MATCH_1}")
  message(STATUS "Vulkan is a framework: rpath ${CMAKE_MATCH_1}")
endif()
include(cmake/Spirv.cmake)
add_spirv_shaders(shaders shaders/hello.comp shaders/copy.comp shaders/fdtd_step.comp shaders/fdtd_step_twopass.comp shaders/fdtd_step_precise.comp shaders/fdtd_step_fold_precise.comp shaders/fdtd_step_disp.comp shaders/phasor_accum.comp shaders/slice_render.comp shaders/volume_field.comp shaders/volume_render.comp shaders/line2d_rb.comp)

# Anything that loads a SPIR-V file links this to learn where they are.
add_library(fdtd_shaders INTERFACE)
add_dependencies(fdtd_shaders shaders)
target_compile_definitions(fdtd_shaders INTERFACE FDTD_SHADER_DIR="${CMAKE_BINARY_DIR}/shaders")
if(FDTD_VALIDATION)
  target_compile_definitions(fdtd_shaders INTERFACE FDTD_VALIDATION=1)
endif()

# Header-only, Vulkan-free core pieces (units, later the CPU solver) live under src/core.
add_library(fdtd_core INTERFACE)
target_include_directories(fdtd_core INTERFACE ${CMAKE_SOURCE_DIR}/src)

include(FetchContent)
FetchContent_Declare(nlohmann_json GIT_REPOSITORY https://github.com/nlohmann/json.git GIT_TAG v3.12.0 GIT_SHALLOW TRUE)
FetchContent_MakeAvailable(nlohmann_json)

set(GLFW_BUILD_DOCS OFF CACHE BOOL "" FORCE)
set(GLFW_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(GLFW_BUILD_EXAMPLES OFF CACHE BOOL "" FORCE)
set(GLFW_INSTALL OFF CACHE BOOL "" FORCE)
FetchContent_Declare(glfw GIT_REPOSITORY https://github.com/glfw/glfw.git GIT_TAG 3.4 GIT_SHALLOW TRUE)
FetchContent_MakeAvailable(glfw)

FetchContent_Declare(imgui GIT_REPOSITORY https://github.com/ocornut/imgui.git GIT_TAG v1.91.9 GIT_SHALLOW TRUE)
FetchContent_MakeAvailable(imgui)
# Screen-reader support: AccessKit's C bindings (MIT or Apache-2.0), used as the release's prebuilt static
# libraries (no Rust toolchain needed). One API for VoiceOver, Windows UI Automation and AT-SPI (Orca); only
# the macOS adapter is wired up so far (src/viz/screen_reader.cpp).
if(APPLE)
  option(FDTD_SCREEN_READER "Expose the window to screen readers (AccessKit)" ON)
else()
  option(FDTD_SCREEN_READER "Expose the window to screen readers (AccessKit)" OFF)
endif()
if(FDTD_SCREEN_READER)
  FetchContent_Declare(accesskit
    URL https://github.com/AccessKit/accesskit-c/releases/download/0.23.2/accesskit-c-0.23.2.zip
    URL_HASH SHA256=c7fa84f8f34fca909f662375737a54f98b17cf9eae51fffd94ab3d9f662e3681
    SOURCE_SUBDIR prebuilt-only) # the release's own CMakeLists builds from source with cargo; skip it
  FetchContent_MakeAvailable(accesskit)
  find_package(accesskit REQUIRED CONFIG PATHS ${accesskit_SOURCE_DIR} NO_DEFAULT_PATH)
endif()

add_library(imgui_core STATIC ${imgui_SOURCE_DIR}/imgui.cpp ${imgui_SOURCE_DIR}/imgui_draw.cpp
            ${imgui_SOURCE_DIR}/imgui_tables.cpp ${imgui_SOURCE_DIR}/imgui_widgets.cpp
            ${imgui_SOURCE_DIR}/backends/imgui_impl_glfw.cpp)
target_include_directories(imgui_core PUBLIC ${imgui_SOURCE_DIR} ${imgui_SOURCE_DIR}/backends)
target_link_libraries(imgui_core PUBLIC glfw)

# Dear ImGui's Vulkan backend (MIT, same source tree): the window draws the UI on the GPU with it.
add_library(imgui_vulkan STATIC ${imgui_SOURCE_DIR}/backends/imgui_impl_vulkan.cpp)
target_include_directories(imgui_vulkan PUBLIC ${imgui_SOURCE_DIR} ${imgui_SOURCE_DIR}/backends)
target_link_libraries(imgui_vulkan PUBLIC Vulkan::Vulkan)

configure_file(src/version.hpp.in ${CMAKE_BINARY_DIR}/generated/version.hpp @ONLY)
add_library(fdtd_version INTERFACE)
target_include_directories(fdtd_version INTERFACE ${CMAKE_BINARY_DIR}/generated)
# The git revision of the build, refreshed at every build (not only at configure): a binary says which commit
# it came from (emfdtd --build-info, the run summary), so a stale solver on a farm worker can be caught.
add_custom_target(build_rev ALL
  COMMAND ${CMAKE_COMMAND} -DSRC=${CMAKE_CURRENT_SOURCE_DIR} -DOUT=${CMAKE_BINARY_DIR}/generated/build_rev.hpp
          -P ${CMAKE_CURRENT_SOURCE_DIR}/cmake/BuildRev.cmake
  BYPRODUCTS ${CMAKE_BINARY_DIR}/generated/build_rev.hpp
  COMMENT "Recording the git revision of this build")
add_dependencies(fdtd_version build_rev)

add_subdirectory(src/core)
add_subdirectory(src/fdtd)
add_subdirectory(src/board)
add_subdirectory(src/sim)
add_subdirectory(src/viz)
add_subdirectory(src/app)
add_subdirectory(src/vkcore)
add_subdirectory(src/fdtd_vk)
add_subdirectory(src/fdtd_tg)
add_subdirectory(src/viz_vk)
add_subdirectory(apps/bench)
add_subdirectory(apps/emfdtd)
enable_testing()
add_subdirectory(tests)
add_subdirectory(fuzz) # the corpus replay always (a cpu test); the libFuzzer targets with FDTD_FUZZ

include(cmake/Package.cmake)
