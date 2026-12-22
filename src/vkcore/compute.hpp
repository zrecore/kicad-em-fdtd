// A compute pipeline over N storage buffers plus push constants, and a timed dispatch.
#pragma once
#include <vulkan/vulkan.h>

#include <cstdint>
#include <span>
#include <string>
#include <vector>

#include "vkcore/buffer.hpp"
#include "vkcore/context.hpp"

namespace vkcore {

struct Timing {
  double gpuMs = 0;  // from timestamp queries (device time)
  double wallMs = 0; // submit to fence, includes CPU-side costs
  // False when the driver returned equal timestamps (KosmicKrisp does): gpuMs is then the wall time, which
  // includes the submit floor, so it is only meaningful for submits much longer than that.
  bool timestamps = true;
};

class ComputePipeline;

// One dispatch of `pipeline` over its saved set `set` (ComputePipeline::saveSet), recorded at the start of
// another pipeline's submission (runSequence's prelude) so that it costs no submission of its own.
struct Prelude {
  const ComputePipeline* pipeline = nullptr;
  std::size_t set = 0;
  const void* push = nullptr;
  std::uint32_t groups = 1;
  const Buffer* upload = nullptr; // copied from its host view first when staged (e.g. a table the host wrote)
};

// What else goes into one runSequence submission, so that it costs no submission of its own: on a discrete
// GPU every upload() and download() is a submission waited for, three per 16-step chunk before this
// (out/submit-20261221/NOTES.md). Order: uploads (with the prelude's), the prelude, the sequence, downloads.
struct SubmitExtras {
  std::span<const Prelude> prelude;
  std::span<const Buffer* const> uploads;
  std::span<const Buffer* const> downloads; // read back after the last dispatch (host view valid on return)
};

class ComputePipeline {
public:
  // spvPath: SPIR-V file. bufferCount: storage buffers at bindings 0..N-1. pushBytes: push constant size.
  ComputePipeline(Context& ctx, const std::string& spvPath, std::uint32_t bufferCount,
                  std::uint32_t pushBytes);
  ~ComputePipeline();
  ComputePipeline(const ComputePipeline&) = delete;
  ComputePipeline& operator=(const ComputePipeline&) = delete;

  // Records `repeats` dispatches in one submission (barrier between them) and waits with a finite timeout.
  // A timed-out wait aborts: work may still be running, so nothing is freed (see PLAN.md lessons).
  Timing run(std::span<Buffer* const> buffers, const void* push, std::uint32_t groupsX,
             std::uint32_t repeats = 1);
  // Each repeat dispatches once per entry of `pushes` in order (with a barrier between), e.g. {H phase, E
  // phase}.
  Timing runSequence(std::span<Buffer* const> buffers, std::span<const void* const> pushes,
                     std::uint32_t groupsX, std::uint32_t repeats);
  // The same, with push i dispatching groupsPerPush[i] workgroups: one size per phase, e.g. one invocation
  // per element of that phase (core::dispatchGroups). Throws std::invalid_argument if the two spans differ in
  // length.
  Timing runSequence(std::span<Buffer* const> buffers, std::span<const void* const> pushes,
                     std::span<const std::uint32_t> groupsPerPush, std::uint32_t repeats);
  // The same with `extras` in the one submission (see SubmitExtras); every step is followed by a barrier, so
  // the sequence sees what the prelude wrote and does not overwrite what it read before it is done.
  Timing runSequence(std::span<Buffer* const> buffers, std::span<const void* const> pushes,
                     std::span<const std::uint32_t> groupsPerPush, std::uint32_t repeats,
                     const SubmitExtras& extras);
  // Keeps a descriptor set over `buffers` for this pipeline's later dispatches (Prelude, runSaved) and
  // returns its index; the buffers must outlive the pipeline's use of the set.
  std::size_t saveSet(std::span<Buffer* const> buffers);
  // One dispatch over saved set `set` in its own submission, waited for as run() is; `upload` (if any) is
  // copied from its host view first, in the same submission.
  Timing runSaved(std::size_t set, const void* push, std::uint32_t groups, const Buffer* upload = nullptr);

private:
  // Records this pipeline's dispatch over saved set `set` into `cmd` (another pipeline's submission may hold
  // it).
  void recordSaved(VkCommandBuffer cmd, std::size_t set, const void* push, std::uint32_t groups) const;
  // Shader writes before it are visible to shader reads and writes after it.
  static void barrier(VkCommandBuffer cmd);
  // Copies before it are visible to the shaders (toCompute) or to the host once the fence signals.
  static void transferBarrier(VkCommandBuffer cmd, bool toCompute);
  // Starts recording cmd_ with the first timestamp.
  void begin();
  // Ends cmd_, submits it, waits (finite timeout, aborts on expiry) and returns its timing.
  Timing finish();
  Context& ctx_;
  std::uint32_t pushBytes_;
  VkShaderModule shader_ = VK_NULL_HANDLE;
  VkDescriptorSetLayout setLayout_ = VK_NULL_HANDLE;
  VkPipelineLayout layout_ = VK_NULL_HANDLE;
  VkPipeline pipeline_ = VK_NULL_HANDLE;
  VkDescriptorPool pool_ = VK_NULL_HANDLE;
  VkDescriptorSet set_ = VK_NULL_HANDLE;
  VkQueryPool queries_ = VK_NULL_HANDLE;
  VkCommandPool cmdPool_ = VK_NULL_HANDLE;
  VkCommandBuffer cmd_ = VK_NULL_HANDLE;
  VkFence fence_ = VK_NULL_HANDLE;
  std::vector<VkDescriptorPool> savedPools_; // one per saved set
  std::vector<VkDescriptorSet> saved_;
};

} // namespace vkcore
