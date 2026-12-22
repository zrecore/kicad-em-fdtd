#include "vkcore/buffer.hpp"

#include <algorithm>
#include <stdexcept>

#include "vkcore/vk_check.hpp"

namespace vkcore {
namespace {

constexpr VkBufferUsageFlags kUsage =
    VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT;

void make(Context& ctx, VkDeviceSize bytes, VkMemoryPropertyFlags wanted, VkBuffer& buffer,
          VkDeviceMemory& memory, VkMemoryPropertyFlags& flags) {
  VkBufferCreateInfo bci{VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO};
  bci.size = bytes;
  bci.usage = kUsage;
  VK_CHECK(vkCreateBuffer(ctx.device(), &bci, nullptr, &buffer));
  VkMemoryRequirements req;
  vkGetBufferMemoryRequirements(ctx.device(), buffer, &req);
  VkMemoryAllocateInfo mai{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
  mai.allocationSize = req.size;
  try {
    mai.memoryTypeIndex = ctx.findMemoryType(req.memoryTypeBits, wanted);
  } catch (...) {
    vkDestroyBuffer(ctx.device(), buffer, nullptr);
    buffer = VK_NULL_HANDLE;
    throw;
  }
  flags = ctx.memoryTypeFlags(mai.memoryTypeIndex);
  VK_CHECK(vkAllocateMemory(ctx.device(), &mai, nullptr, &memory));
  VK_CHECK(vkBindBufferMemory(ctx.device(), buffer, memory, 0));
}

constexpr VkMemoryPropertyFlags kHostVisible =
    VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;

} // namespace

Buffer::Buffer(Context& ctx, VkDeviceSize bytes, Residency residency, Staging staging)
    : ctx_(ctx), device_(ctx.device()), bytes_(bytes) {
  if (residency == Residency::Device && !ctx.unifiedMemory()) {
    // VRAM for the kernels, host-visible staging for the host side (now, or when asked for).
    discrete_ = true;
    onDemand_ = staging == Staging::OnDemand;
    make(ctx, bytes, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT, buffer_, memory_, memoryFlags_);
    ctx_.noteBuffer(static_cast<std::int64_t>(bytes_));
    if (!onDemand_)
      ensureStaging();
    return;
  }
  // Host-visible; on unified memory prefer the device-local type so the kernels see the fast path.
  try {
    if (residency == Residency::Device)
      make(ctx, bytes, kHostVisible | VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT, buffer_, memory_, memoryFlags_);
    else
      make(ctx, bytes, kHostVisible, buffer_, memory_, memoryFlags_);
  } catch (const std::runtime_error&) {
    make(ctx, bytes, kHostVisible, buffer_, memory_, memoryFlags_);
  }
  VK_CHECK(vkMapMemory(device_, memory_, 0, VK_WHOLE_SIZE, 0, &mapped_));
  ctx_.noteBuffer(static_cast<std::int64_t>(bytes_));
}

void Buffer::ensureStaging() const {
  if (!discrete_ || staging_)
    return;
  VkMemoryPropertyFlags stagingFlags = 0;
  make(ctx_, bytes_, kHostVisible, staging_, stagingMemory_, stagingFlags);
  VK_CHECK(vkMapMemory(device_, stagingMemory_, 0, VK_WHOLE_SIZE, 0, &mapped_));
  ctx_.noteStaging(static_cast<std::int64_t>(bytes_));
}

void Buffer::releaseStaging() const {
  if (!discrete_ || !onDemand_ || !staging_)
    return;
  vkUnmapMemory(device_, stagingMemory_);
  vkDestroyBuffer(device_, staging_, nullptr);
  vkFreeMemory(device_, stagingMemory_, nullptr);
  staging_ = VK_NULL_HANDLE;
  stagingMemory_ = VK_NULL_HANDLE;
  mapped_ = nullptr;
  ctx_.noteStaging(-static_cast<std::int64_t>(bytes_));
}

void Buffer::fill(std::uint32_t value) const {
  if (discrete_) {
    ctx_.fillBuffer(buffer_, 0, bytes_ / 4 * 4, value);
    return;
  }
  auto words = as<std::uint32_t>();
  std::ranges::fill(words, value);
}

// See the header.
void Buffer::recordUpload(VkCommandBuffer cmd) const {
  if (!staged())
    return;
  if (!staging_)
    throw std::logic_error(
        "vkcore::Buffer::recordUpload: no host copy to upload (call ensureStaging() and write it)");
  const VkBufferCopy region{0, 0, bytes_};
  vkCmdCopyBuffer(cmd, staging_, buffer_, 1, &region);
}

// See the header.
void Buffer::recordDownload(VkCommandBuffer cmd) const {
  if (!staged())
    return;
  ensureStaging();
  const VkBufferCopy region{0, 0, bytes_};
  vkCmdCopyBuffer(cmd, buffer_, staging_, 1, &region);
}

void Buffer::upload(VkDeviceSize offset, VkDeviceSize size) const {
  if (!staged())
    return;
  if (!staging_)
    throw std::logic_error(
        "vkcore::Buffer::upload: no host copy to upload (call ensureStaging() and write it)");
  if (size == VK_WHOLE_SIZE)
    size = bytes_ - offset;
  ctx_.copyBuffer(staging_, buffer_, offset, offset, size);
}

void Buffer::download(VkDeviceSize offset, VkDeviceSize size) const {
  if (!staged())
    return;
  ensureStaging();
  if (size == VK_WHOLE_SIZE)
    size = bytes_ - offset;
  ctx_.copyBuffer(buffer_, staging_, offset, offset, size);
}

Buffer::~Buffer() {
  if (memory_)
    ctx_.noteBuffer(-static_cast<std::int64_t>(bytes_));
  if (mapped_)
    vkUnmapMemory(device_, staged() ? stagingMemory_ : memory_);
  if (staging_)
    vkDestroyBuffer(device_, staging_, nullptr);
  if (stagingMemory_) {
    vkFreeMemory(device_, stagingMemory_, nullptr);
    ctx_.noteStaging(-static_cast<std::int64_t>(bytes_));
  }
  if (buffer_)
    vkDestroyBuffer(device_, buffer_, nullptr);
  if (memory_)
    vkFreeMemory(device_, memory_, nullptr);
}

} // namespace vkcore
