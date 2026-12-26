# The one primitive that starts worker threads for numerical code, and the thread budget (src/core/parallel.hpp).
add_library(fdtd_parallel STATIC parallel.cpp)
target_include_directories(fdtd_parallel PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/..)
find_package(Threads REQUIRED)
target_link_libraries(fdtd_parallel PUBLIC Threads::Threads PRIVATE fdtd_options)
# The frequency-dependent dielectric fit and the pole step constants (src/core/dispersion.hpp), Vulkan-free.
add_library(fdtd_dispersion STATIC dispersion.cpp)
target_include_directories(fdtd_dispersion PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/..)
target_link_libraries(fdtd_dispersion PRIVATE fdtd_options)
