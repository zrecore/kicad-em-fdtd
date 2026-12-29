#include "app/durable_file.hpp"

#include <atomic>
#include <cerrno>
#include <string>
#include <system_error>

#ifdef _WIN32
#include <io.h>
#include <process.h>
#else
#include <unistd.h>
#endif

namespace fs = std::filesystem;

namespace app {
namespace {

// This process's id, for temporary names that differ between processes.
long processId() {
#ifdef _WIN32
  return static_cast<long>(_getpid());
#else
  return static_cast<long>(getpid());
#endif
}

// A temporary name next to `target` that no other writer in any process uses: <name>.tmp.<pid>.<n>.
fs::path uniqueTemp(const fs::path& target) {
  static std::atomic<unsigned long> counter{0};
  fs::path t = target;
  t += ".tmp." + std::to_string(processId()) + "." + std::to_string(counter.fetch_add(1));
  return t;
}

// Moves `f` to byte `at` (64-bit offsets: a checkpoint passes 4 GB).
bool seekTo(std::FILE* f, std::uint64_t at) {
#ifdef _WIN32
  return _fseeki64(f, static_cast<__int64>(at), SEEK_SET) == 0;
#else
  return fseeko(f, static_cast<off_t>(at), SEEK_SET) == 0;
#endif
}

// Moves `f` to its end.
bool seekEnd(std::FILE* f) {
#ifdef _WIN32
  return _fseeki64(f, 0, SEEK_END) == 0;
#else
  return fseeko(f, 0, SEEK_END) == 0;
#endif
}

} // namespace

DurableFile::DurableFile(fs::path target, FileMode mode, fs::path temp)
    : target_(std::move(target)), temp_(temp.empty() ? uniqueTemp(target_) : std::move(temp)) {
#ifdef _WIN32
  // the wide name: path::string() goes through the ANSI code page on Windows and can throw or mangle a
  // non-ASCII folder name (the std::ofstream writers this replaced opened the wide name too)
  f_ = _wfopen(temp_.c_str(), mode == FileMode::Binary ? L"wb" : L"w");
#else
  f_ = std::fopen(temp_.c_str(), mode == FileMode::Binary ? "wb" : "w");
#endif
  if (!f_)
    throw WriteError("could not write " + target_.string() + " (its temporary file " + temp_.string() +
                     "): " + std::error_code(errno, std::generic_category()).message());
}

DurableFile::~DurableFile() {
  if (f_)
    std::fclose(f_);
  if (!published_) {
    std::error_code ec;
    fs::remove(temp_, ec);
  }
}

void DurableFile::write(std::span<const std::uint8_t> bytes) {
  if (!f_)
    throw WriteError(temp_.string() + " was written after it was finished");
  if (!bytes.empty() && std::fwrite(bytes.data(), 1, bytes.size(), f_) != bytes.size())
    fail("refused the bytes");
  offset_ += bytes.size();
}

void DurableFile::write(std::string_view text) {
  write(std::span<const std::uint8_t>(reinterpret_cast<const std::uint8_t*>(text.data()), text.size()));
}

void DurableFile::overwrite(std::uint64_t at, std::span<const std::uint8_t> bytes) {
  if (!f_ || !seekTo(f_, at) || std::fwrite(bytes.data(), 1, bytes.size(), f_) != bytes.size() ||
      !seekEnd(f_))
    fail("refused the bytes");
}

void DurableFile::finish() {
  if (!f_)
    return;
  bool ok = std::fflush(f_) == 0;
#ifdef _WIN32
  ok = ok && _commit(_fileno(f_)) == 0;
#else
  ok = ok && fsync(fileno(f_)) == 0;
#endif
  ok = (std::fclose(f_) == 0) && ok;
  f_ = nullptr;
  if (!ok)
    fail("refused the bytes");
}

void DurableFile::publish() {
  finish();
  if (published_)
    return;
  std::error_code ec;
  fs::rename(temp_, target_, ec);
  if (ec)
    throw WriteError("could not write " + target_.string() + ": the rename from " + temp_.string() +
                     " failed: " + ec.message());
  published_ = true;
}

void DurableFile::fail(const char* what) const {
  throw WriteError("could not write " + target_.string() + ": the disk " + std::string(what) + " for " +
                   temp_.string() + " (is it full?)");
}

void writeFileAtomic(const fs::path& file, std::string_view bytes, FileMode mode) {
  DurableFile f(file, mode);
  f.write(bytes);
  f.commit();
}

} // namespace app
