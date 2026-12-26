# The TinyGPU back end (docs/tinygpu.md): an NVIDIA eGPU on a Mac through tinygrad's TinyGPU driver. Apple only:
# posix_spawn, flock and TinyGPU itself exist only there, and the MSVC /WX job must never see this code.
if(APPLE)
  add_library(fdtd_tg STATIC helper_process.cpp tinygpu_engine.cpp)
  target_include_directories(fdtd_tg PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/..)
  target_link_libraries(fdtd_tg PUBLIC sim fdtd_solver PRIVATE appcore nlohmann_json::nlohmann_json fdtd_options)
  # The build tree's helper package (its PYTHONPATH); an installed copy in share/emfdtd/tinygpu wins (resourceDir).
  target_compile_definitions(fdtd_tg PRIVATE FDTD_TINYGPU_DIR="${CMAKE_CURRENT_SOURCE_DIR}/py")
  target_compile_definitions(fdtd_tg PUBLIC FDTD_HAVE_TINYGPU=1)
endif()
