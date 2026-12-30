// Checkpoint files (docs/checkpoint.md): a run's state on disk, so a run that was stopped (a time limit, a
// pause, a crash, a restart of the farm worker) continues instead of starting over. Same machine, same
// device and driver, same binary, same inputs: anything else is refused with the reason.
//
// A file is the magic, a format version and three sections (META, HOST, ENGN), each with its length and a
// CRC-32C, so a damaged or cut-short file is recognized. A store keeps two generations (ckpt.a, ckpt.b),
// written to a temporary file, flushed and renamed, alternately: a crash while writing leaves the older one.
#pragma once
#include <array>
#include <cstdint>
#include <filesystem>
#include <span>
#include <stdexcept>
#include <string>
#include <string_view>

#include "board/voxelize.hpp"
#include "sim/simulation.hpp"

namespace app::checkpoint {

struct Error : std::runtime_error {
  using std::runtime_error::runtime_error;
};

// CRC-32C (Castagnoli), the checksum of every section.
std::uint32_t crc32c(std::span<const std::uint8_t> bytes);

// A 128-bit change detector (two FNV variants; not a security hash) over the post-voxelizer model and the
// resolved run options: a checkpoint written for other inputs never matches. 32 lowercase hex digits.
std::string hashRun(const board::Model& model, const sim::RunOptions& options);

// The same change detector over a file's bytes (32 lowercase hex digits), for Identity::cardGuardTest; a file
// that cannot be read, or is larger than 16 MiB (a card guard data file is a few KiB), gives "unreadable", so
// the identity still differs from that of a file that was read.
std::string hashFile(const std::filesystem::path& path);

// What a checkpoint must match to be resumed (all but runDir), plus where the run's results go.
struct Identity {
  std::string runHash;
  std::string backend; // "cpu" or "gpu"
  std::string deviceUuid, deviceName, driver;
  std::string binaryVersion;
  std::array<std::uint64_t, 3> nodes{}; // grid nodes per axis
  double dt = 0;
  std::string runDir; // the results folder of the run (kept by a resume)
  // The card guard's TEST data file, "<path> (content <hashFile>)", or "" for a normal run: a checkpoint of a
  // run with a TEST file resumes only with the same file and content, and never as a normal run, nor the
  // reverse (the 2026-12-30 review). Written at the end of META only when not empty, so a normal run's file
  // is laid out as before.
  std::string cardGuardTest;
};

struct Loaded {
  Identity identity;
  sim::Checkpoint state;
  char generation = 'a';
};

class Store {
public:
  explicit Store(std::filesystem::path dir);
  const std::filesystem::path& dir() const { return dir_; }
  std::filesystem::path path(char generation) const;
  // Deletes both generations (a fresh run starts without the files of an earlier one).
  void clear() const;
  // Writes the other generation than the newest one, atomically; an engine section given as a writer
  // (sim::Checkpoint::writeEngine) is streamed to the file. Returns the state's bytes (host and engine
  // sections). Throws Error if the disk refuses; an exception from the writer passes through, with no file
  // left.
  std::uint64_t save(const Identity& identity, const sim::Checkpoint& state);
  // The newest generation that is intact and matches `expect`. Throws Unresumable (an Error) naming why each
  // generation was not usable (damaged, written by another version, for another device, for other inputs,
  // missing).
  Loaded load(const Identity& expect);

private:
  std::filesystem::path dir_;
  char next_ = 'a'; // the generation the next save overwrites
};

// What Store::load throws when no generation can be resumed: an Error of its own kind, so emfdtd exits 65
// with "emfdtd: checkpoint refused: ..." for it (a farm worker then starts the job again from step 0), not 1
// as for a checkpoint that cannot be written (docs/checkpoint.md).
struct Unresumable : Error {
  using Error::Error;
};

} // namespace app::checkpoint
