# add_spirv_shaders(<target> <shader.comp>...): compile GLSL to SPIR-V into ${CMAKE_BINARY_DIR}/shaders.
function(add_spirv_shaders target)
  set(outs)
  foreach(src IN LISTS ARGN)
    get_filename_component(name ${src} NAME)
    set(out ${CMAKE_BINARY_DIR}/shaders/${name}.spv)
    # glslc writes the files the shader includes (src/shared/fdtd_params.h, ...) into a depfile, so editing one
    # rebuilds the shader too; without it the C++ side rebuilt against a changed header while the .spv stayed old
    # (found 2026-12-16: an edited included shader body did not recompile).
    add_custom_command(
      OUTPUT ${out}
      COMMAND ${CMAKE_COMMAND} -E make_directory ${CMAKE_BINARY_DIR}/shaders
      COMMAND Vulkan::glslc --target-env=vulkan1.2 -O -I ${CMAKE_SOURCE_DIR}/src/shared -MD -MF ${out}.d
              ${CMAKE_SOURCE_DIR}/${src} -o ${out}
      DEPENDS ${CMAKE_SOURCE_DIR}/${src}
      DEPFILE ${out}.d
      COMMENT "glslc ${src}")
    list(APPEND outs ${out})
  endforeach()
  add_custom_target(${target} DEPENDS ${outs})
endfunction()
