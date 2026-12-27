// BDD scenarios for the text of a Vulkan error (src/vkcore/vk_check.hpp): the file part is the source file's
// base name, so a binary built through ccache (whose base_dir hands the compiler relative paths, so __FILE__
// changes) and one built without it give the same text (the user's decision, 2026-12-26; every source file
// name is unique).
#include <catch2/catch_test_macros.hpp>
#include <string>
#include <string_view>
#include <utility>

#include "vkcore/vk_check.hpp"

// The base name is taken at compile time, for both path separators (MSVC's __FILE__ uses backslashes).
static_assert(std::string_view(vkcore::fileBaseName("/a/b/gpu_solver.cpp")) == "gpu_solver.cpp");
static_assert(std::string_view(vkcore::fileBaseName("..\\..\\src\\x\\y.cpp")) == "y.cpp");
static_assert(std::string_view(vkcore::fileBaseName("plain.cpp")) == "plain.cpp");

// Runs VK_CHECK on a failing result; returns the text of the error it threw (empty if none) and the line the
// VK_CHECK sat on (read from __LINE__ on the same line, so the scenario does not depend on this file's
// layout).
static std::pair<std::string, int> failingCheck() {
  int line = 0;
  try {
    // clang-format off
    line = __LINE__; VK_CHECK(VK_ERROR_OUT_OF_HOST_MEMORY);
    // clang-format on
  } catch (const vkcore::VkError& e) {
    return {e.what(), line};
  }
  return {"", line};
}

SCENARIO(
    "A Vulkan error names the source file by its base name and line, whatever path the compiler was given") {
  GIVEN("a VK_CHECK on a call that fails") {
    const auto [what, line] = failingCheck();
    THEN("the text is \"vk_check_test.cpp:<line> <expression> -> <code>\", with no '/' or '\\' in the file "
         "part") {
      REQUIRE_FALSE(what.empty());
      const std::string file = what.substr(0, what.find(':'));
      CHECK(file == "vk_check_test.cpp");
      CHECK(file.find('/') == std::string::npos);
      CHECK(file.find('\\') == std::string::npos);
      CHECK(what == "vk_check_test.cpp:" + std::to_string(line) + " VK_ERROR_OUT_OF_HOST_MEMORY -> " +
                        std::to_string(int(VK_ERROR_OUT_OF_HOST_MEMORY)));
    }
  }
  GIVEN("a VkError built directly with a full path") {
    const vkcore::VkError e(VK_ERROR_DEVICE_LOST, "vkQueueSubmit(...)",
                            "/somewhere/src/fdtd_vk/gpu_solver.cpp", 412);
    THEN("the text is \"gpu_solver.cpp:412 vkQueueSubmit(...) -> <code>\"") {
      CHECK(std::string(e.what()) ==
            "gpu_solver.cpp:412 vkQueueSubmit(...) -> " + std::to_string(int(VK_ERROR_DEVICE_LOST)));
      CHECK(e.result() == VK_ERROR_DEVICE_LOST);
    }
  }
}
