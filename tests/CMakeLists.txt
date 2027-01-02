include(FetchContent)
FetchContent_Declare(Catch2 GIT_REPOSITORY https://github.com/catchorg/Catch2.git GIT_TAG v3.16.1 GIT_SHALLOW TRUE)
FetchContent_MakeAvailable(Catch2)
# In the sanitizer builds Catch2 is compiled with our sanitizer options and hardening definitions too
# (CMakeLists.txt holds both lists). Built plainly, it shares libc++'s untagged container helpers
# (__push_back_slow_path, __split_buffer, __swap_out_circular_buffer: 345 weak std symbols in libCatch2d.a, none
# in ImGui, GLFW or Catch2Main) with our instrumented code, and ASan reports a false container-overflow when
# instrumented and uninstrumented code use one container's helpers: every tests_cpu run aborted at exit on the
# Intel Mac (Apple clang 17, libc++ 19, 2026-12-29), not on the M1 (libc++ 22). Definitions alone were clean
# there too, but which copy of a helper the linker keeps depends on link order, so that could return or quietly
# leave our own code uninstrumented; the full set costs about 2 % (measured there over all 400 cases). No link
# options: Catch2 is static, and every test executable links with -fsanitize through fdtd_options.
if(FDTD_SANITIZE AND NOT MSVC)
  foreach(_fdtd_catch2_target Catch2 Catch2WithMain)
    target_compile_options(${_fdtd_catch2_target} PRIVATE ${FDTD_SANITIZE_COMPILE_OPTIONS})
    target_compile_definitions(${_fdtd_catch2_target} PRIVATE ${FDTD_STDLIB_HARDENING_DEFINITIONS})
  endforeach()
endif()

# Labels: `ctest -L cpu` runs anywhere; `ctest -L gpu` needs a GPU and runs under the GPU lock.
add_executable(tests_cpu cpu/units_test.cpp cpu/solver_test.cpp cpu/boundary_test.cpp cpu/board_test.cpp cpu/sim_test.cpp cpu/mesh_test.cpp cpu/viz_test.cpp cpu/settings_test.cpp cpu/volume_test.cpp cpu/phasor_test.cpp cpu/view_axes_test.cpp cpu/surface_current_test.cpp cpu/parts_test.cpp cpu/netwalk_test.cpp cpu/ntff_test.cpp cpu/sweep_test.cpp cpu/geometry_override_test.cpp cpu/vtk_test.cpp cpu/isosurface_test.cpp cpu/probes_test.cpp cpu/dft_known_test.cpp cpu/volume_renderer_test.cpp cpu/run_archive_test.cpp cpu/antenna_test.cpp cpu/line_impedance_test.cpp cpu/refine_test.cpp cpu/build_info_test.cpp cpu/line2d_test.cpp cpu/feed_solve_test.cpp cpu/device_select_test.cpp cpu/farm_client_test.cpp cpu/cli_json_test.cpp cpu/checkpoint_test.cpp cpu/checkpoint_file_test.cpp cpu/field_recorder_test.cpp cpu/far_field_test.cpp cpu/voxelize_bounds_test.cpp cpu/fixed_lines_test.cpp cpu/continuity_test.cpp cpu/drc_gate_test.cpp cpu/ring_down_test.cpp cpu/run_end_test.cpp cpu/tolerance_test.cpp cpu/part_sensitivity_test.cpp cpu/part_strips_test.cpp cpu/dielectric_loss_note_test.cpp cpu/host_memory_test.cpp cpu/solver_memory_test.cpp cpu/dispatch_test.cpp cpu/ui_fonts_test.cpp cpu/kicad_text_test.cpp cpu/parallel_test.cpp cpu/device_model_test.cpp cpu/port_record_test.cpp cpu/field_plan_test.cpp cpu/open_url_test.cpp cpu/vk_check_test.cpp cpu/mesh_limits_test.cpp)
# the wideband dielectric model: the fit (core) and the solver, voxelizer and app parts
target_sources(tests_cpu PRIVATE cpu/dispersion_test.cpp cpu/dispersion_solver_test.cpp)
# result files whole or absent, run folders, free disk space, the checkpoint folder's lock (the 2026-12-28 audit)
target_sources(tests_cpu PRIVATE cpu/result_files_test.cpp cpu/disk_space_test.cpp)
# The standard library's hardened mode in the sanitizer builds (cpu/stdlib_hardening_test.cpp). The expectation is
# set here and the flag in CMakeLists.txt, apart on purpose: a change that drops the flag fails that test's build.
target_sources(tests_cpu PRIVATE cpu/stdlib_hardening_test.cpp)
if(FDTD_SANITIZE AND NOT MSVC)
  set_source_files_properties(cpu/stdlib_hardening_test.cpp PROPERTIES COMPILE_DEFINITIONS FDTD_EXPECT_HARDENED_STDLIB=1)
endif()
# the card guard's side in the solver: a device's alarm at a quiet point, its exit status and marker line
target_sources(tests_cpu PRIVATE cpu/card_guard_test.cpp)
# Test scratch files live in the build tree, not in the system temp folder (which is ephemeral).
target_link_libraries(tests_cpu PRIVATE vkcore fdtd_solver board sim viz viz_vk viz_ui appcore fdtd_options nlohmann_json::nlohmann_json Catch2::Catch2WithMain)
# Registers the Catch2 ctest entry NAME (BINARY FILTER...): the console output as before, plus Catch2's XML report
# in <build>/test-counts/NAME.xml, which scripts/test_counts.py compares with --list-tests for the same filter, so a
# filter that matches nothing, or a run with fewer cases than its filter lists, fails check.sh (docs/lessons.md 66).
file(MAKE_DIRECTORY ${CMAKE_BINARY_DIR}/test-counts)
# --warn UnmatchedTestSpec: Catch2 3.16.1 then exits 3 when any part of the filter matches no case, so a dead half
# of an "or" filter ("[threads],[nosuchtag]") fails instead of quietly running the live half.
function(fdtd_catch2_test name binary)
  add_test(NAME ${name} COMMAND ${binary} ${ARGN} --warn UnmatchedTestSpec --reporter console
           --reporter "XML::out=${CMAKE_BINARY_DIR}/test-counts/${name}.xml")
endfunction()
# Long numerical scenarios are tagged [slow] and run from the optimised preset (the sanitizer build is ~50x slower).
fdtd_catch2_test(cpu tests_cpu "~[slow]")
set_tests_properties(cpu PROPERTIES LABELS cpu)
# Windows cannot start a .sh file (ctest reports BAD_COMMAND), so there the shell tests run through Git's
# bin/sh.exe, the launcher that puts Git's tools on PATH: found next to git.exe, never a bare `sh` or `bash`
# (on Windows those can be the WSL launcher or a Store stub). Their Python is passed in PYTHON, since python3
# there is usually a Store stub. Override with -DFDTD_TEST_SH=... and -DPython3_EXECUTABLE=...
if(WIN32)
  find_package(Git QUIET)
  if(GIT_FOUND)
    get_filename_component(_fdtd_git_root "${GIT_EXECUTABLE}" DIRECTORY) # <Git>/cmd or <Git>/bin
    get_filename_component(_fdtd_git_root "${_fdtd_git_root}" DIRECTORY)
  endif()
  find_program(FDTD_TEST_SH sh HINTS "${_fdtd_git_root}/bin" NO_DEFAULT_PATH
               DOC "Git for Windows' bin/sh.exe, which runs the shell tests")
  find_package(Python3 COMPONENTS Interpreter QUIET)
endif()

# Registers the shell-script test NAME (SCRIPT ARGS...) with LABEL: run directly on macOS and Linux; on Windows
# through FDTD_TEST_SH with PYTHON set, or registered but disabled (shown as "Not Run (Disabled)", not as a
# failure) when Git's sh or a Python is missing.
function(fdtd_sh_test name label script)
  if(NOT WIN32)
    add_test(NAME ${name} COMMAND ${script} ${ARGN})
  elseif(FDTD_TEST_SH AND Python3_EXECUTABLE)
    add_test(NAME ${name} COMMAND ${FDTD_TEST_SH} ${script} ${ARGN})
    set_tests_properties(${name} PROPERTIES ENVIRONMENT "PYTHON=${Python3_EXECUTABLE}")
  else()
    add_test(NAME ${name} COMMAND ${script} ${ARGN})
    set_tests_properties(${name} PROPERTIES DISABLED TRUE)
    message(STATUS "${name}: disabled (no Git sh.exe or no Python 3 found; set FDTD_TEST_SH and Python3_EXECUTABLE)")
  endif()
  set_tests_properties(${name} PROPERTIES LABELS ${label})
endfunction()

fdtd_sh_test(cli_json cpu ${CMAKE_SOURCE_DIR}/scripts/cli_json_check.sh $<TARGET_FILE:emfdtd>
             ${CMAKE_BINARY_DIR}/test-tmp/cli_json_e2e)
# check.sh's environment cleaning (scripts/check_env.sh): planted card selectors, test opt-ins and sanitizer
# options are removed or forced safe, the CPU queue's variables kept (env only, well under a second)
fdtd_sh_test(check_env cpu ${CMAKE_SOURCE_DIR}/scripts/check_env_selftest.sh)
# check.sh --changed's plan (scripts/check_plan.py --selftest): planted file lists against the suites they must run,
# a scratch git repository for the changed-file rules, the mapping against check.sh and the tracked files, the real
# check.sh run in stubbed sandboxes (a file no rule knows runs the full path; the last line is never the gate's; a
# failed count check fails the run) and the rules replayed over develop's files since 0d29bda (about 9 s, measured
# 2027-01-01). Not on Windows: it runs check.sh through sh. Without a Python it is registered but disabled, which
# scripts/test_counts.py fails loudly.
if(NOT WIN32)
  find_package(Python3 COMPONENTS Interpreter QUIET)
  if(Python3_EXECUTABLE)
    add_test(NAME check_plan COMMAND ${Python3_EXECUTABLE} -I ${CMAKE_SOURCE_DIR}/scripts/check_plan.py --selftest)
  else()
    add_test(NAME check_plan COMMAND ${CMAKE_SOURCE_DIR}/scripts/check_plan.py --selftest)
    set_tests_properties(check_plan PROPERTIES DISABLED TRUE)
    message(STATUS "check_plan: disabled (no Python 3 found; set Python3_EXECUTABLE)")
  endif()
  set_tests_properties(check_plan PROPERTIES LABELS cpu)
endif()
# the host memory refusal, warning and override end to end (one 100-step run of a 10 mm board, one window shot)
fdtd_sh_test(host_memory_cli cpu ${CMAKE_SOURCE_DIR}/scripts/host_memory_check.sh $<TARGET_FILE:emfdtd>
             ${CMAKE_BINARY_DIR}/test-tmp/host_memory_e2e)
# the refusals before a solve: not enough free disk space, a checkpoint folder another run holds (quick)
fdtd_sh_test(disk_safety_cli cpu ${CMAKE_SOURCE_DIR}/scripts/disk_safety_check.sh $<TARGET_FILE:emfdtd>
             ${CMAKE_BINARY_DIR}/test-tmp/disk_safety_e2e)
# end to end with several solver runs: about 28 minutes under the sanitizers on a CI runner, seconds in release
fdtd_sh_test(checkpoint_cli cpu_slow ${CMAKE_SOURCE_DIR}/scripts/checkpoint_check.sh $<TARGET_FILE:emfdtd>
             ${CMAKE_BINARY_DIR}/test-tmp/checkpoint_e2e)
# above ctest's default 1500 s: about 28 minutes under the sanitizers, plus the kill block's own worst case of 2040 s
# (scripts/checkpoint_kill_check.sh, WAIT_S and RUN_S), so the script's limits stop a stuck run first
set_tests_properties(checkpoint_cli PROPERTIES TIMEOUT 5400)
# several solver runs end to end (release: seconds, the CI sanitizers: many minutes)
fdtd_sh_test(keep_fields_cli cpu_slow ${CMAKE_SOURCE_DIR}/scripts/keep_fields_check.sh $<TARGET_FILE:emfdtd>
             ${CMAKE_BINARY_DIR}/test-tmp/keep_fields_e2e)
# the port voltage record on and off: the same S11, mesh and field files (several solver runs, as above)
fdtd_sh_test(port_record_cli cpu_slow ${CMAKE_SOURCE_DIR}/scripts/port_record_check.sh $<TARGET_FILE:emfdtd>
             ${CMAKE_BINARY_DIR}/test-tmp/port_record_e2e)
fdtd_catch2_test(cpu_slow tests_cpu "[slow]")
set_tests_properties(cpu_slow PROPERTIES LABELS cpu_slow)

# requirement (f) on the Vulkan GPU: a resume SIGKILLed twice still finishes with the uninterrupted S11 (the CPU
# case runs inside checkpoint_cli); several solver runs, Vulkan only (no TinyGPU card is ever opened), SKIPPED on
# Windows (exit 77, shown as skipped); its own limits come first: at most 2040 s, measured 28 to 31 s
fdtd_sh_test(checkpoint_kill_gpu gpu ${CMAKE_SOURCE_DIR}/scripts/checkpoint_kill_check.sh $<TARGET_FILE:emfdtd>
             ${CMAKE_BINARY_DIR}/test-tmp/checkpoint_kill_gpu_e2e gpu)
set_tests_properties(checkpoint_kill_gpu PROPERTIES TIMEOUT 2400 SKIP_RETURN_CODE 77)
add_executable(tests_gpu gpu/vkcore_test.cpp gpu/gpu_solver_test.cpp gpu/sweep_gpu_test.cpp gpu/volume_gpu_test.cpp gpu/slice_gpu_test.cpp gpu/line2d_gpu_test.cpp gpu/checkpoint_gpu_test.cpp gpu/dispersion_gpu_test.cpp)
target_link_libraries(tests_gpu PRIVATE fdtd_vk viz_vk vkcore appcore fdtd_options fdtd_shaders Catch2::Catch2WithMain)
fdtd_catch2_test(gpu tests_gpu)
set_tests_properties(gpu PROPERTIES LABELS gpu)

target_compile_definitions(tests_cpu PRIVATE FDTD_TEST_TMP="${CMAKE_BINARY_DIR}/test-tmp"
                           FDTD_FARM_STUB="${CMAKE_SOURCE_DIR}/tests/farm_stub/farm_ui_stub.sh")
target_compile_definitions(tests_gpu PRIVATE FDTD_TEST_TMP="${CMAKE_BINARY_DIR}/test-tmp")

# The TinyGPU back end (docs/tinygpu.md; Apple only). Label tg_ref: its engine on the reference device (the
# kernels' C++ build through the helper; needs python3 and a C++ compiler, no GPU), run by check.sh and CI. Label
# tg_card: the same scenarios on an eGPU (EMFDTD_TINYGPU_BACKEND=tinygpu; the configuration emfdtd finds: the
# setup's tinygpu.json, or EMFDTD_TINYGPU_PYTHON and EMFDTD_TINYGPU_CACHE; else every scenario is skipped), by hand. Neither label contains "gpu":
# ctest -L is a regex, and `-L gpu` (the Apple GPU suite, under the GPU lock) matched the first names, tinygpu_ref
# and tinygpu (2026-12-25).
if(APPLE)
  find_package(Python3 COMPONENTS Interpreter QUIET)
  set(FDTD_TINYGPU_TEST_PYTHON "${Python3_EXECUTABLE}" CACHE STRING
      "Python that runs the TinyGPU helper's reference device in the tests (EMFDTD_TINYGPU_TEST_PYTHON overrides)")
  # The watchdog scenarios' stand-in for emfdtd (tinygpu/tinygpu_watchdog_driver.cpp): emfdtd cannot run on the
  # reference device, and a scenario must SIGKILL "emfdtd" without killing itself.
  add_executable(tinygpu_watchdog_driver tinygpu/tinygpu_watchdog_driver.cpp)
  target_link_libraries(tinygpu_watchdog_driver PRIVATE fdtd_tg fdtd_options)
  target_include_directories(tinygpu_watchdog_driver PRIVATE ${CMAKE_SOURCE_DIR}/src ${CMAKE_SOURCE_DIR}/tests)
  add_executable(tests_tinygpu tinygpu/tinygpu_engine_test.cpp tinygpu/tinygpu_cross_test.cpp
                               tinygpu/tinygpu_watchdog_test.cpp tinygpu/tinygpu_card_test.cpp)
  add_dependencies(tests_tinygpu tinygpu_watchdog_driver)
  target_link_libraries(tests_tinygpu PRIVATE fdtd_tg fdtd_vk vkcore fdtd_shaders sim appcore fdtd_options
                                              Catch2::Catch2WithMain)
  target_compile_definitions(tests_tinygpu PRIVATE FDTD_TEST_TMP="${CMAKE_BINARY_DIR}/test-tmp"
                             FDTD_TINYGPU_TEST_PYTHON="${FDTD_TINYGPU_TEST_PYTHON}"
                             FDTD_TINYGPU_PACKAGE="${CMAKE_SOURCE_DIR}/src/fdtd_tg/py"
                             FDTD_TG_WATCHDOG_DRIVER="$<TARGET_FILE:tinygpu_watchdog_driver>")
  # Timeouts about 7 times the measured runs, so a hung helper fails the test instead of holding the queue. With
  # the wideband scenarios (2026-12-26): tg_ref 32 s release, 166 s under the ci sanitizers; tg_card 327 s on the
  # RTX 4060 Ti, mostly the card's GSP boot (about 6 s per engine); tg_cross 13 s on the reference device, 53 s
  # on the card. A ctest timeout also counts the wait for emfdtd's TinyGPU lock, and killing a card test
  # mid-kernel is what leaves the card unopenable (docs/tinygpu.md), so the card's margin is the wider one.
  fdtd_catch2_test(tg_ref tests_tinygpu "~[cross]~[watchdog]")
  set_tests_properties(tg_ref PROPERTIES LABELS tg_ref TIMEOUT 1200 ENVIRONMENT "EMFDTD_TINYGPU_BACKEND=reference")
  # tg_card leaves out [card]: those scenarios are card-selection logic that needs no card (tg_ref runs them), and
  # one of them passing made an unconfigured tg_card report a pass with everything else skipped (2026-12-27)
  fdtd_catch2_test(tg_card tests_tinygpu "~[cross]~[watchdog]~[card]")
  # Catch2 exits with 4 when every test case was skipped (no eGPU configured): ctest shows that as skipped
  set_tests_properties(tg_card PROPERTIES LABELS tg_card TIMEOUT 2400 SKIP_RETURN_CODE 4
                       ENVIRONMENT "EMFDTD_TINYGPU_BACKEND=tinygpu")
  # The helper watchdog's scenarios (tag watchdog: they kill and hang helpers) in entries of their own under the
  # same labels, so a killed helper never runs between the bit-identical scenarios above. Each scenario waits
  # at most 180 s for its helper to start and 10 s for a hang to end (docs/PLAN.md, "Helper watchdog").
  fdtd_catch2_test(tg_ref_watchdog tests_tinygpu "[watchdog]")
  set_tests_properties(tg_ref_watchdog PROPERTIES LABELS tg_ref TIMEOUT 600
                       ENVIRONMENT "EMFDTD_TINYGPU_BACKEND=reference")
  fdtd_catch2_test(tg_card_watchdog tests_tinygpu "[watchdog]")
  set_tests_properties(tg_card_watchdog PROPERTIES LABELS tg_card TIMEOUT 900 SKIP_RETURN_CODE 4
                       ENVIRONMENT "EMFDTD_TINYGPU_BACKEND=tinygpu")
  # Label tg_cross: the TinyGPU engine against the Vulkan one (tag cross): needs this Mac's GPU, so run it under
  # the GPU lock; the TinyGPU side runs on EMFDTD_TINYGPU_BACKEND's device (reference by default, tinygpu = card,
  # attended only). No ENVIRONMENT here, so a hand run can name the card; check.sh forces reference itself
  # (scripts/check_env.sh and its ctest line: docs/lessons.md 65).
  fdtd_catch2_test(tg_cross tests_tinygpu "[cross]")
  set_tests_properties(tg_cross PROPERTIES LABELS tg_cross TIMEOUT 900)
  # How emfdtd chooses a TinyGPU card (docs/tinygpu.md, "Which card is which"), against a stand-in for the helper
  # that lists two identical cards: no card, no GPU (label tg_ref, so check.sh runs it)
  fdtd_sh_test(tg_cli_card tg_ref ${CMAKE_SOURCE_DIR}/scripts/tinygpu/cli_card_check.sh $<TARGET_FILE:emfdtd>
               ${CMAKE_BINARY_DIR}/test-tmp/tg_cli_card)
  set_tests_properties(tg_cli_card PROPERTIES TIMEOUT 300)
  # The card guard's stop through emfdtd itself (docs/tinygpu.md, "Card guard"): a stand-in Python starts the real
  # helper on its reference device with a scripted page; exit 77, the marker line, the checkpoint and the resume
  fdtd_sh_test(tg_cli_card_guard tg_ref ${CMAKE_SOURCE_DIR}/scripts/tinygpu/cli_card_guard_check.sh $<TARGET_FILE:emfdtd>
               ${CMAKE_BINARY_DIR}/test-tmp/tg_cli_card_guard)
  # 3600 s: measured 346-571 s on the M1 (571 s beside other jobs) and 644-1567 s on mbp-intel (x86_64, beside its
  # builds) on 2026-12-30, with cases 3e/3f added; 600 s left under 25 % margin on the M1 and failed on Intel
  set_tests_properties(tg_cli_card_guard PROPERTIES TIMEOUT 3600)
endif()

# ThreadSanitizer's canary: a deliberate race the sanitizer must report (tests/tsan_canary.cpp). Built in every
# configuration (so the comment check sees it) but run only by the ThreadSanitizer job.
add_executable(tsan_canary tsan_canary.cpp)
target_link_libraries(tsan_canary PRIVATE fdtd_options)
# the project's include path, though it includes nothing of ours: scripts/doc_check.py parses the test headers
# with a neighboring file's flags, and this file is one of the neighbors
target_include_directories(tsan_canary PRIVATE ${CMAKE_SOURCE_DIR}/src ${CMAKE_SOURCE_DIR}/tests)
