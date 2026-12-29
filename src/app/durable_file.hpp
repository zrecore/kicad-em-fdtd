// Files written whole or not at all: under a temporary name next to the target, flushed and synced to the
// disk, then renamed over it. A failure (a full disk, a folder in the way, a crash) leaves the target as it
// was and no half file, so a partial result never looks complete (the 2026-12-28 resource-safety audit,
// finding 3.5: the farm worker counts a present s11.s1p as a finished run). Checkpoints, run results,
// run.json, index.json, farfield.json, the board's settings.json and the user's preferences.json are written
// this way.
#pragma once
#include <cstdint>
#include <cstdio>
#include <filesystem>
#include <span>
#include <stdexcept>
#include <string_view>

namespace app {

// A file that could not be written whole; the message names it and says why.
struct WriteError : std::runtime_error {
  using std::runtime_error::runtime_error;
};

// How the bytes reach the file: Binary writes them as they are; Text lets the C library translate line ends
// (on Windows "\n" becomes "\r\n", as the std::ofstream these files were written with did, so a Windows run's
// files keep their bytes). The same on macOS and Linux.
enum class FileMode : std::uint8_t { Binary, Text };

// A file being written under a temporary name, renamed over its target by commit() (or finish() and later
// publish(), for a file that must appear only after others). Until then the target is untouched; the
// destructor removes the temporary file of a write that did not reach publish(). Throws WriteError when the
// disk refuses. Not copyable.
class DurableFile {
public:
  // Opens the temporary file for `target`: `temp` when given (a fixed name, such as a checkpoint's ckpt.tmp),
  // else the target's name with ".tmp.<pid>.<n>" added, so two writers of one file (two processes, or two
  // threads) never share a temporary file. Throws WriteError if it cannot be opened.
  explicit DurableFile(std::filesystem::path target, FileMode mode = FileMode::Binary,
                       std::filesystem::path temp = {});
  // Closes and removes a temporary file that was not published.
  ~DurableFile();
  DurableFile(const DurableFile&) = delete;
  DurableFile& operator=(const DurableFile&) = delete;
  // Appends `bytes`.
  void write(std::span<const std::uint8_t> bytes);
  // Appends `text`.
  void write(std::string_view text);
  // Bytes written so far (where the next write lands).
  std::uint64_t offset() const { return offset_; }
  // Writes `bytes` over earlier bytes at `at` (a header whose length and checksum are known only now), then
  // goes back to the end. Binary files only.
  void overwrite(std::uint64_t at, std::span<const std::uint8_t> bytes);
  // Flushes, syncs and closes: every byte is on the disk, still under the temporary name.
  void finish();
  // Renames the finished temporary file over the target (finish() first if it was not called).
  void publish();
  // finish() and publish().
  void commit() { publish(); }
  // The temporary file's path.
  const std::filesystem::path& temp() const { return temp_; }

private:
  // Throws the disk's refusal of the temporary file; the destructor removes it.
  [[noreturn]] void fail(const char* what) const;
  std::filesystem::path target_, temp_;
  std::FILE* f_ = nullptr;
  std::uint64_t offset_ = 0;
  bool published_ = false;
};

// Writes `bytes` to `file` whole or not at all (DurableFile); throws WriteError naming the file.
void writeFileAtomic(const std::filesystem::path& file, std::string_view bytes,
                     FileMode mode = FileMode::Binary);

} // namespace app
