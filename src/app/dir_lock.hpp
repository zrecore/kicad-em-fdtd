// One run per checkpoint folder (the 2026-12-28 resource-safety audit, finding 6.2): a fresh run clears the
// folder's checkpoints and every run writes the same ckpt.tmp, so a second run on the same --checkpoint-dir
// deleted the first one's checkpoints and could interleave its writes. The run holds an exclusive lock on
// DIR/lock for its whole life; a second run is refused at once with a message. The one platform file for it
// is dir_lock.cpp (flock(2) on macOS and Linux, LockFileEx on Windows).
#pragma once
#include <filesystem>
#include <stdexcept>

namespace app {

// Another process (or another DirLock in this one) holds the folder; the message names it.
struct LockBusy : std::runtime_error {
  using std::runtime_error::runtime_error;
};

// An exclusive lock on `dir`/lock, held until destruction (or the process ends: the system lets go of it
// then, so a crashed run leaves no stale lock). The lock file stays in the folder. Not copyable.
class DirLock {
public:
  // Creates `dir` if needed and takes the lock without waiting. Throws LockBusy if it is held, or
  // std::runtime_error if the lock file cannot be opened or the file system cannot lock (named in the
  // message).
  explicit DirLock(const std::filesystem::path& dir);
  // Lets go of the lock.
  ~DirLock();
  DirLock(const DirLock&) = delete;
  DirLock& operator=(const DirLock&) = delete;
  // The lock file.
  const std::filesystem::path& file() const { return file_; }

private:
  std::filesystem::path file_;
#ifdef _WIN32
  void* handle_ = nullptr; // a HANDLE
#else
  int fd_ = -1;
#endif
};

} // namespace app
