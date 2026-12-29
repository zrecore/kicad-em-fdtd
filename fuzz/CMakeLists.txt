# Fuzz testing (docs/fuzzing.md). Every build makes the targets' harness and the corpus replay, and runs the
# committed corpus as a ctest labelled cpu, so each compiler and the ci sanitizers check every input found so far.
# The libFuzzer executables (random exploration, by hand: scripts/fuzz.sh) are built only with FDTD_FUZZ, which
# the fuzz preset turns on with Homebrew's clang (libFuzzer ships with LLVM's compiler-rt, not Apple's clang).
add_library(fuzz_harness STATIC targets.cpp)
target_include_directories(fuzz_harness PUBLIC ${CMAKE_CURRENT_SOURCE_DIR})
target_link_libraries(fuzz_harness PUBLIC appcore board PRIVATE nlohmann_json::nlohmann_json fdtd_options)
# scratch files of the targets whose reader takes a path (selection, fixed lines, checkpoint); scripts/fuzz.sh
# moves them to out/fuzz/ with EMFDTD_FUZZ_SCRATCH
target_compile_definitions(fuzz_harness PRIVATE FDTD_FUZZ_SCRATCH="${CMAKE_BINARY_DIR}/test-tmp/fuzz")

add_executable(fuzz_replay replay_main.cpp)
target_link_libraries(fuzz_replay PRIVATE fuzz_harness nlohmann_json::nlohmann_json fdtd_options)
target_compile_definitions(fuzz_replay PRIVATE FDTD_SOURCE_DIR="${CMAKE_SOURCE_DIR}")
# The committed corpus through every target (a missing or empty target folder fails), and the self-test that
# shows the replay can fail at all (docs/lessons.md 16). TIMEOUT: the 286-input corpus replays in 1.3 s under
# the ci sanitizers on the M1 Pro (2026-12-29); 60 s leaves room for slow runners and a corpus that grows.
add_test(NAME fuzz_replay COMMAND fuzz_replay ${CMAKE_CURRENT_SOURCE_DIR}/corpus)
add_test(NAME fuzz_replay_selftest COMMAND fuzz_replay --selftest)
set_tests_properties(fuzz_replay fuzz_replay_selftest PROPERTIES LABELS cpu TIMEOUT 60)

# The libFuzzer entry point, compiled in every build (never linked there) so it cannot rot while FDTD_FUZZ is
# off, and so the comment check (scripts/doc_check.py) finds it in the compile database.
add_library(fuzz_entry_check OBJECT libfuzzer_entry.cpp)
target_link_libraries(fuzz_entry_check PRIVATE fuzz_harness fdtd_options)
target_compile_definitions(fuzz_entry_check PRIVATE FDTD_FUZZ_TARGET="snapshot")

if(FDTD_FUZZ)
  foreach(name snapshot voxelize settings selection port_record phasors checkpoint fixed_lines)
    add_executable(fuzz_${name} libfuzzer_entry.cpp)
    target_link_libraries(fuzz_${name} PRIVATE fuzz_harness fdtd_options)
    target_compile_definitions(fuzz_${name} PRIVATE FDTD_FUZZ_TARGET="${name}")
    # libFuzzer's own main and runtime: only here, never on fdtd_options (it would replace every main)
    target_link_options(fuzz_${name} PRIVATE -fsanitize=fuzzer)
  endforeach()
endif()
