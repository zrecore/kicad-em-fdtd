#include "app/dir_lock.hpp"

#include <cerrno>
#include <string>
#include <system_error>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#else
#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>
#endif

namespace fs = std::filesystem;

namespace app {

DirLock::DirLock(const fs::path& dir) : file_(dir / "lock") {
  fs::create_directories(dir);
  // Without the word "checkpoint": the farm worker reads a resume that fails with it in its last lines as a
  // refused checkpoint and starts the job again from step 0 (worker.py, CHECKPOINT_REFUSED); a busy folder is
  // not that.
  const std::string busy = dir.string() + " is in use by another run (it holds " + file_.string() +
                           "): a second run in one folder would delete or overwrite the first one's files; "
                           "give this run a folder of its own, or wait for the other to end";
#ifdef _WIN32
  // Not inherited by child processes (the default for CreateFileW without security attributes).
  HANDLE h = CreateFileW(file_.wstring().c_str(), GENERIC_READ | GENERIC_WRITE,
                         FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr, OPEN_ALWAYS,
                         FILE_ATTRIBUTE_NORMAL, nullptr);
  if (h == INVALID_HANDLE_VALUE)
    throw std::runtime_error("cannot open the lock file " + file_.string() + ": " +
                             std::system_category().message(static_cast<int>(GetLastError())));
  OVERLAPPED at{};
  if (!LockFileEx(h, LOCKFILE_EXCLUSIVE_LOCK | LOCKFILE_FAIL_IMMEDIATELY, 0, 1, 0, &at)) {
    const DWORD err = GetLastError();
    CloseHandle(h);
    if (err == ERROR_LOCK_VIOLATION || err == ERROR_IO_PENDING)
      throw LockBusy(busy);
    throw std::runtime_error("cannot lock " + file_.string() + ": " +
                             std::system_category().message(static_cast<int>(err)));
  }
  handle_ = h;
#else
  // O_CLOEXEC: a helper process started later (the TinyGPU helper) must not inherit the lock and keep it
  // after this run ends. flock(2), not fcntl(2) locks: those belong to the process, so two locks in one
  // process would not exclude each other, and closing any descriptor of the file drops them.
  fd_ = ::open(file_.c_str(), O_RDWR | O_CREAT | O_CLOEXEC, 0644);
  if (fd_ < 0)
    throw std::runtime_error("cannot open the lock file " + file_.string() + ": " +
                             std::error_code(errno, std::generic_category()).message());
  if (::flock(fd_, LOCK_EX | LOCK_NB) != 0) {
    const int err = errno;
    ::close(fd_);
    fd_ = -1;
    if (err == EWOULDBLOCK)
      throw LockBusy(busy);
    // ENOTSUP, ENOLCK (a file system that cannot lock): refused rather than run unprotected
    throw std::runtime_error("cannot lock " + file_.string() + " (" +
                             std::error_code(err, std::generic_category()).message() +
                             "): put --checkpoint-dir on a local disk");
  }
#endif
}

DirLock::~DirLock() {
#ifdef _WIN32
  if (handle_) {
    OVERLAPPED at{};
    UnlockFileEx(static_cast<HANDLE>(handle_), 0, 1, 0, &at);
    CloseHandle(static_cast<HANDLE>(handle_));
  }
#else
  if (fd_ >= 0)
    ::close(fd_); // closing the descriptor lets go of the flock
#endif
}

} // namespace app
