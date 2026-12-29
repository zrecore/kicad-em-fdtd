// Plain byte streams for run state (checkpoints): fixed-width values and arrays of trivially copyable
// elements, with bounds-checked reads that throw instead of reading past the end of a damaged file. The byte
// order is the machine's own: a checkpoint is only resumed on the machine that wrote it.
#pragma once
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <functional>
#include <span>
#include <stdexcept>
#include <type_traits>
#include <vector>

namespace core {

// A checkpoint whose bytes do not fit the run that reads them: another format, version, grid, port count,
// CPML, precision, sample interval or length, cut short or with bytes left over. Only this is a refused
// checkpoint (sim::runOnePort turns it into sim::ResumeRefused, emfdtd exit 65); a device, helper or I/O
// failure while the state goes back in is not, and fails the run as any failure (exit 1): a farm worker then
// does not start the job again from step 0, and an eGPU's failure still reaches its wedge check (2026-12-29
// review of the resource audit's resume rule). The farm requeues the eGPU case with its checkpoint kept while
// the job has an attempt left, and fails any other such job and drops its checkpoint.
struct StateMismatch : std::runtime_error {
  using std::runtime_error::runtime_error;
};

// Writes values into memory, or, given a sink, hands each run of bytes to it in order and keeps none: a
// checkpoint then goes from the engine's buffers to the file without a full copy in memory (that copy and the
// vector's regrowth cost 2 x the state at the peak on the PC: out/host-mem-20261213/RESULT.md, r4n).
class ByteWriter {
public:
  using Sink = std::function<void(std::span<const std::uint8_t>)>;
  ByteWriter() = default;
  explicit ByteWriter(Sink sink) : sink_(std::move(sink)) {}
  template <class T> void put(const T& v) {
    static_assert(std::is_trivially_copyable_v<T>);
    append({reinterpret_cast<const std::uint8_t*>(&v), sizeof(T)});
  }
  // An element count (64 bit) followed by the elements.
  template <class T> void putArray(std::span<const T> a) {
    static_assert(std::is_trivially_copyable_v<T>);
    put<std::uint64_t>(a.size());
    append({reinterpret_cast<const std::uint8_t*>(a.data()), a.size_bytes()});
  }
  template <class T> void putArray(const std::vector<T>& a) { putArray<T>(std::span<const T>(a)); }
  // Bytes as they are, with no count.
  void putRaw(std::span<const std::uint8_t> b) { append(b); }
  // The bytes kept (always empty with a sink).
  std::vector<std::uint8_t>& bytes() { return bytes_; }
  const std::vector<std::uint8_t>& bytes() const { return bytes_; }
  // How many bytes were written, kept or handed to the sink.
  std::uint64_t size() const { return written_; }

private:
  // Keeps `b` or hands it to the sink.
  void append(std::span<const std::uint8_t> b) {
    written_ += b.size();
    if (sink_)
      sink_(b);
    else
      bytes_.insert(bytes_.end(), b.begin(), b.end());
  }
  Sink sink_;
  std::vector<std::uint8_t> bytes_;
  std::uint64_t written_ = 0;
};

class ByteReader {
public:
  explicit ByteReader(std::span<const std::uint8_t> bytes) : bytes_(bytes) {}
  template <class T> T get() {
    static_assert(std::is_trivially_copyable_v<T>);
    need(sizeof(T));
    T v;
    std::memcpy(&v, bytes_.data() + pos_, sizeof(T));
    pos_ += sizeof(T);
    return v;
  }
  // Reads an array written by putArray. `expected` (if not npos) is the only acceptable length.
  template <class T> void getArray(std::vector<T>& out, std::size_t expected = npos) {
    static_assert(std::is_trivially_copyable_v<T>);
    const std::uint64_t n = get<std::uint64_t>();
    if (expected != npos && n != expected)
      throw StateMismatch("the checkpoint holds an array of a different size than this run needs");
    if (n > (bytes_.size() - pos_) / sizeof(T))
      throw StateMismatch("the checkpoint is truncated");
    out.resize(static_cast<std::size_t>(n));
    std::memcpy(out.data(), bytes_.data() + pos_, out.size() * sizeof(T));
    pos_ += out.size() * sizeof(T);
  }
  // Reads an array written by putArray straight into `out`, whose length is the only acceptable one (no
  // temporary copy: a GPU restore fills its staging buffer this way).
  template <class T> void getArrayInto(std::span<T> out) {
    static_assert(std::is_trivially_copyable_v<T>);
    if (get<std::uint64_t>() != out.size())
      throw StateMismatch("the checkpoint holds an array of a different size than this run needs");
    need(out.size_bytes());
    if (!out.empty())
      std::memcpy(out.data(), bytes_.data() + pos_, out.size_bytes());
    pos_ += out.size_bytes();
  }
  bool atEnd() const { return pos_ == bytes_.size(); }
  // Bytes not read yet: a count read from the stream is checked against it before it sizes anything.
  std::size_t remaining() const { return bytes_.size() - pos_; }
  static constexpr std::size_t npos = static_cast<std::size_t>(-1);

private:
  void need(std::size_t n) const {
    if (n > bytes_.size() - pos_)
      throw StateMismatch("the checkpoint is truncated");
  }
  std::span<const std::uint8_t> bytes_;
  std::size_t pos_ = 0;
};

} // namespace core
