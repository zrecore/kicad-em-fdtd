// Instance, device selection, one compute-capable queue, optional validation with error counting.
#pragma once
#include <vulkan/vulkan.h>

#include <atomic>
#include <cstdint>
#include <functional>
#include <string>
#include <vector>

#include "vkcore/device_select.hpp"

namespace vkcore {

struct ContextOptions {
  bool validation = false;    // enable VK_LAYER_KHRONOS_validation if it is installed
  std::uint32_t vendorId = 0; // optional override: pick this vendor/device instead of the default rule
  std::uint32_t deviceId = 0;
  std::string device; // user selector (index or UUID prefix, see device_select.hpp); wins over the rule above
  std::vector<const char*> instanceExtensions; // e.g. the surface extensions a window needs
  bool swapchain = false;                      // enable VK_KHR_swapchain on the device
  // Test hook (also env EMFDTD_STAGED_BUFFERS=1): treat device memory as discrete even on unified memory, so
  // the staged-buffer path can be exercised and compared on a machine without a discrete GPU.
  bool stagedBuffers = false;
};

// Every Vulkan device the loader reports (usable or not), in enumeration order, with its UUID and driver.
// Creates and destroys a bare instance; no logical device.
std::vector<DeviceInfo> listDevices();

class Context {
public:
  explicit Context(const ContextOptions& options = {});
  ~Context();
  Context(const Context&) = delete;
  Context& operator=(const Context&) = delete;

  VkInstance instance() const { return instance_; }
  VkPhysicalDevice physical() const { return physical_; }
  VkDevice device() const { return device_; }
  VkQueue queue() const { return queue_; }
  std::uint32_t queueFamily() const { return queueFamily_; }
  const VkPhysicalDeviceProperties& properties() const { return props_; }
  VkDeviceSize deviceLocalBytes() const { return deviceLocalBytes_; }
  // What the device promises for 32-bit float arithmetic in shaders (Vulkan 1.2 float controls): whether
  // denormals are kept or flushed and whether signed zeros, infinities and NaNs are preserved. Empty if the
  // device does not report them. For the run summary: a reader checking a precision claim needs it.
  const std::string& floatControls() const { return floatControls_; }

  // True when device-local memory is directly host-visible and large (Apple and other integrated GPUs, or a
  // discrete GPU with resizable BAR): device-resident buffers then need no staging copy. False on a
  // discrete GPU, where field arrays must live in VRAM or every step streams them over PCIe.
  bool unifiedMemory() const { return unified_; }
  const DeviceInfo& deviceInfo() const { return info_; }
  // Synchronous buffer-to-buffer copy on the compute queue (staging uploads and read-backs). Not for hot
  // paths.
  void copyBuffer(VkBuffer src, VkBuffer dst, VkDeviceSize srcOffset, VkDeviceSize dstOffset,
                  VkDeviceSize size);
  // Synchronous fill of `size` bytes (a multiple of 4) at `offset` with a 32-bit value on the compute queue:
  // clears a VRAM buffer without a host copy of it. Not for hot paths.
  void fillBuffer(VkBuffer dst, VkDeviceSize offset, VkDeviceSize size, std::uint32_t value);

  VkMemoryPropertyFlags memoryTypeFlags(std::uint32_t index) const;
  std::uint32_t findMemoryType(std::uint32_t typeBits, VkMemoryPropertyFlags wanted) const;

  // Bytes of kernel-bound buffer memory (the VRAM copy of every Buffer, not host staging) alive now and the
  // most alive at once since the context was made. The honest figure to set against the solver's estimate.
  std::uint64_t bufferBytes() const { return bufferBytes_.load(); }
  std::uint64_t peakBufferBytes() const { return peakBufferBytes_.load(); }
  void noteBuffer(std::int64_t delta); // called by Buffer only
  // Bytes of host staging copies (discrete GPUs) alive now and the most alive at once: the host memory the
  // device buffers cost besides themselves (out/perf-mem-20261213).
  std::uint64_t stagingBytes() const { return stagingBytes_.load(); }
  std::uint64_t peakStagingBytes() const { return peakStagingBytes_.load(); } // the most at once
  void noteStaging(std::int64_t delta);                                       // called by Buffer only

  bool validationEnabled() const { return messenger_ != VK_NULL_HANDLE; }
  unsigned validationErrors() const { return validationErrors_.load(); }

private:
  VkInstance instance_ = VK_NULL_HANDLE;
  VkDebugUtilsMessengerEXT messenger_ = VK_NULL_HANDLE;
  VkPhysicalDevice physical_ = VK_NULL_HANDLE;
  VkDevice device_ = VK_NULL_HANDLE;
  VkQueue queue_ = VK_NULL_HANDLE;
  std::uint32_t queueFamily_ = 0;
  VkPhysicalDeviceProperties props_{};
  VkDeviceSize deviceLocalBytes_ = 0;
  std::string floatControls_;
  DeviceInfo info_;
  bool unified_ = true;
  VkCommandPool copyPool_ = VK_NULL_HANDLE;
  VkCommandBuffer copyCmd_ = VK_NULL_HANDLE;
  VkFence copyFence_ = VK_NULL_HANDLE;
  std::atomic<unsigned> validationErrors_{0};
  std::atomic<std::uint64_t> bufferBytes_{0}, peakBufferBytes_{0};
  std::atomic<std::uint64_t> stagingBytes_{0}, peakStagingBytes_{0};
  // Records commands with `record` into the one transfer command buffer, submits and waits (copy, fill).
  void submitTransfer(const std::function<void(VkCommandBuffer)>& record);
};

} // namespace vkcore
