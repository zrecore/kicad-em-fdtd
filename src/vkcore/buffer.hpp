// A persistently mapped storage buffer. Residency::Host (default) is host-visible memory: right for small
// buffers the host reads or writes often, and the fast path on unified memory. Residency::Device is for the
// large state a kernel streams through every step: on a discrete GPU it lives in VRAM (a host staging buffer
// carries the data in and out), on unified memory it is the same host-visible buffer and the sync calls do
// nothing. See docs/PLAN.md, GPU farm, first Windows eGPU runs.
#pragma once
#include <vulkan/vulkan.h>

#include <cstdint>
#include <span>
#include <stdexcept>

#include "vkcore/context.hpp"

namespace vkcore {

enum class Residency { Host, Device };
// A staged (discrete-GPU) buffer's host copy: Persistent keeps it mapped for the buffer's life (small buffers
// the host reads often); OnDemand makes it only when ensureStaging() or download() asks and frees it at
// releaseStaging(), so a large buffer costs no host memory while the kernels use it (out/perf-mem-20261213).
enum class Staging : std::uint8_t { Persistent, OnDemand };

class Buffer {
public:
  // `staging` matters only for a Residency::Device buffer on a discrete GPU (staged()); elsewhere the buffer
  // is its own host view.
  Buffer(Context& ctx, VkDeviceSize bytes, Residency residency = Residency::Host,
         Staging staging = Staging::Persistent);
  ~Buffer();
  Buffer(const Buffer&) = delete;
  Buffer& operator=(const Buffer&) = delete;

  // The buffer the kernels bind (the VRAM copy when staged).
  VkBuffer handle() const { return buffer_; }
  VkDeviceSize size() const { return bytes_; }
  VkMemoryPropertyFlags memoryFlags() const { return memoryFlags_; }
  // The host view: the buffer itself, or its staging copy when staged (then call upload() after writing and
  // download() before reading). Throws std::logic_error for an OnDemand buffer whose copy does not exist: a
  // stray read must not bring the copy back without anyone noticing.
  template <class T> std::span<T> as() const {
    if (!mapped_)
      throw std::logic_error("vkcore::Buffer: no host copy; call ensureStaging() or download() first");
    return {static_cast<T*>(mapped_), static_cast<std::size_t>(bytes_ / sizeof(T))};
  }
  // True when the kernels' buffer is in VRAM and the host goes through a staging copy (upload, download).
  bool staged() const { return discrete_; }
  // True when as() has something to return now.
  bool hasHostView() const { return mapped_ != nullptr; }
  // Makes and maps the staging copy if it does not exist (its contents are undefined until download()).
  void ensureStaging() const;
  // Frees an OnDemand buffer's staging copy (no-op for a Persistent one or an unstaged buffer).
  void releaseStaging() const;
  // Host view to device (bytes of the range; whole buffer by default). No-op when not staged; throws
  // std::logic_error when staged with no copy (nothing was written).
  void upload(VkDeviceSize offset = 0, VkDeviceSize size = VK_WHOLE_SIZE) const;
  // Device to host view; makes the staging copy first if needed.
  void download(VkDeviceSize offset = 0, VkDeviceSize size = VK_WHOLE_SIZE) const;
  // upload() and download() of the whole buffer recorded into `cmd` instead of a submission of their own (no
  // barriers: the caller orders them, as ComputePipeline::runSequence does). No-op when not staged; the same
  // throws as upload() and download().
  void recordUpload(VkCommandBuffer cmd) const;
  // The download() half of the above: VRAM to the host view, which holds the data once the submission is
  // done.
  void recordDownload(VkCommandBuffer cmd) const;
  // Sets every 32-bit word of the buffer to `value`: on the device when staged (no host copy needed), on the
  // host view otherwise.
  void fill(std::uint32_t value) const;

private:
  Context& ctx_;
  VkDevice device_;
  VkDeviceSize bytes_;
  VkBuffer buffer_ = VK_NULL_HANDLE;
  VkDeviceMemory memory_ = VK_NULL_HANDLE;
  bool discrete_ = false, onDemand_ = false;
  // the staging copy and the host view are made and freed on demand, also from const methods
  mutable VkBuffer staging_ = VK_NULL_HANDLE;
  mutable VkDeviceMemory stagingMemory_ = VK_NULL_HANDLE;
  VkMemoryPropertyFlags memoryFlags_ = 0;
  mutable void* mapped_ = nullptr;
};

} // namespace vkcore
