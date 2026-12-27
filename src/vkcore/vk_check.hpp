// The one place Vulkan result codes become exceptions. Setup code throws; hot loops check results.
#pragma once
#include <vulkan/vulkan.h>

#include <cstddef>
#include <stdexcept>
#include <string>

namespace vkcore {

// The part of a path after its last '/' or '\\' (MSVC's __FILE__ uses backslashes); the path itself when it
// has neither. Returns a pointer into the same string, so it can run at compile time on __FILE__. Errors name
// a file by its base name because ccache's base_dir hands the compiler relative paths, which changes
// __FILE__; the base name is the same with or without ccache, and every source file name in the project is
// unique (the user's decision, 2026-12-26).
constexpr const char* fileBaseName(const char* path) {
  const char* base = path;
  for (const char* p = path; *p != '\0'; ++p) {
    if (*p == '/' || *p == '\\') {
      base = p + 1;
    }
  }
  return base;
}

// The length of fileBaseName(path), at compile time.
constexpr std::size_t fileBaseLength(const char* path) {
  const char* base = fileBaseName(path);
  std::size_t n = 0;
  while (base[n] != '\0') {
    ++n;
  }
  return n;
}

// A copy of a file's base name in its own array of exactly N characters plus the terminator. VK_CHECK keeps
// this copy and not a pointer into __FILE__: a pointer would keep the whole path literal in the object file,
// so objects built with and without ccache would still differ.
template <std::size_t N> struct FileBase {
  char text[N + 1]{};
};

// Copies fileBaseName(path), which must be N characters long (fileBaseLength), into a FileBase at compile
// time.
template <std::size_t N> constexpr FileBase<N> fileBaseCopy(const char* path) {
  FileBase<N> out{};
  const char* base = fileBaseName(path);
  for (std::size_t i = 0; i < N; ++i) {
    out.text[i] = base[i];
  }
  return out;
}

// A failed Vulkan call: what() is "<file base name>:<line> <expression> -> <VkResult as an integer>".
class VkError : public std::runtime_error {
public:
  // file may be a full path; only its base name is kept (VK_CHECK already passes the base name).
  VkError(VkResult result, const char* expr, const char* file, int line)
      : std::runtime_error(std::string(fileBaseName(file)) + ":" + std::to_string(line) + " " + expr +
                           " -> " + std::to_string(static_cast<int>(result))),
        result_(result) {}
  // The result code the call returned.
  VkResult result() const { return result_; }

private:
  VkResult result_;
};

} // namespace vkcore

// Throws vkcore::VkError when expr does not return VK_SUCCESS. The file's base name is a static constexpr
// copy, made at compile time (no string work on any path, and the full __FILE__ path is not kept in the
// binary).
#define VK_CHECK(expr)                                                                                       \
  do {                                                                                                       \
    const VkResult vk_check_r_ = (expr);                                                                     \
    if (vk_check_r_ != VK_SUCCESS) {                                                                         \
      static constexpr auto vk_check_file_ =                                                                 \
          ::vkcore::fileBaseCopy<::vkcore::fileBaseLength(__FILE__)>(__FILE__);                              \
      throw ::vkcore::VkError(vk_check_r_, #expr, vk_check_file_.text, __LINE__);                            \
    }                                                                                                        \
  } while (0)
