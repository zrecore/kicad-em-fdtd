#include "app/checkpoint.hpp"

#include <algorithm>
#include <array>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <memory>
#include <optional>
#include <vector>

#include "app/durable_file.hpp"
#include "core/bytes.hpp"

namespace app::checkpoint {
namespace {

constexpr char kMagic[8] = {'E', 'M', 'F', 'D', 'C', 'K', 'P', 'T'};
constexpr std::uint32_t kFormat = 1;
constexpr std::uint32_t kMeta = 0x4154454D; // "META"
constexpr std::uint32_t kHost = 0x54534F48; // "HOST"
constexpr std::uint32_t kEngn = 0x4E474E45; // "ENGN"
// A streamed section is copied through a buffer of this size before the checksum and the write read it: the
// engine hands over mapped staging memory, which on a discrete GPU can be write-combined (uncached), and the
// byte-wise checksum read it at about 10 MB/s there (6 GB in 606 s on the PC, against 30.5 s when one memcpy
// copied it out first; out/ckpt-stream-20261213/RESULT.md). One sequential memcpy reads such memory at full
// speed, and 4 MiB keeps the copy small next to a state of gigabytes.
constexpr std::size_t kStreamChunk = std::size_t{4} * 1024 * 1024;

std::array<std::uint32_t, 256> makeCrcTable() {
  std::array<std::uint32_t, 256> t{};
  for (std::uint32_t i = 0; i < 256; ++i) {
    std::uint32_t c = i;
    for (int k = 0; k < 8; ++k)
      c = (c & 1) ? (c >> 1) ^ 0x82F63B78u : c >> 1; // reflected Castagnoli polynomial
    t[i] = c;
  }
  return t;
}

// CRC-32C continued over `bytes` from an earlier result (0 to start): crc32cExtend(crc32cExtend(0, a), b) is
// the CRC of a followed by b, so a section streamed in pieces gets the same checksum as one in memory.
std::uint32_t crc32cExtend(std::uint32_t crc, std::span<const std::uint8_t> bytes) {
  static const std::array<std::uint32_t, 256> table = makeCrcTable();
  std::uint32_t c = crc ^ 0xFFFFFFFFu;
  for (std::uint8_t b : bytes)
    c = table[(c ^ b) & 0xFF] ^ (c >> 8);
  return c ^ 0xFFFFFFFFu;
}

void putString(core::ByteWriter& w, const std::string& s) {
  w.putArray<char>(std::span<const char>(s.data(), s.size()));
}
std::string getString(core::ByteReader& r) {
  std::vector<char> v;
  r.getArray(v);
  return std::string(v.begin(), v.end());
}

std::vector<std::uint8_t> metaBytes(const Identity& id, std::size_t steps) {
  core::ByteWriter w;
  putString(w, id.runHash);
  putString(w, id.backend);
  putString(w, id.deviceUuid);
  putString(w, id.deviceName);
  putString(w, id.driver);
  putString(w, id.binaryVersion);
  putString(w, id.runDir);
  for (std::uint64_t n : id.nodes)
    w.put(n);
  w.put(id.dt);
  w.put<std::uint64_t>(steps);
  if (!id.cardGuardTest.empty()) // only then: a normal run's META stays as every earlier build wrote it
    putString(w, id.cardGuardTest);
  return std::move(w.bytes());
}

Identity parseMeta(std::span<const std::uint8_t> bytes, std::size_t& steps) {
  core::ByteReader r(bytes);
  Identity id;
  id.runHash = getString(r);
  id.backend = getString(r);
  id.deviceUuid = getString(r);
  id.deviceName = getString(r);
  id.driver = getString(r);
  id.binaryVersion = getString(r);
  id.runDir = getString(r);
  for (auto& n : id.nodes)
    n = r.get<std::uint64_t>();
  id.dt = r.get<double>();
  steps = static_cast<std::size_t>(r.get<std::uint64_t>());
  if (!r.atEnd()) // a run with the card guard's TEST data file (Identity::cardGuardTest)
    id.cardGuardTest = getString(r);
  return id;
}

// A section's header: its tag, its length in bytes and the CRC-32C of those bytes (16 bytes).
std::vector<std::uint8_t> sectionHeader(std::uint32_t tag, std::uint64_t length, std::uint32_t crc) {
  core::ByteWriter w;
  w.put(tag);
  w.put(length);
  w.put(crc);
  return std::move(w.bytes());
}

void appendSection(std::vector<std::uint8_t>& out, std::uint32_t tag,
                   const std::vector<std::uint8_t>& bytes) {
  const auto h = sectionHeader(tag, bytes.size(), crc32cExtend(0, bytes));
  out.insert(out.end(), h.begin(), h.end());
  out.insert(out.end(), bytes.begin(), bytes.end());
}

// A checkpoint file read one section at a time, straight into each section's own buffer: no copy of the
// whole file in memory (it doubled the state at a resume). Throws Error("is missing"), Error("is damaged:
// ...") or Error("was written by another checkpoint format version").
class SectionReader {
public:
  // Opens `file` and checks its magic and format version.
  explicit SectionReader(const std::filesystem::path& file) : in_(file, std::ios::binary | std::ios::ate) {
    if (!in_)
      throw Error("is missing");
    size_ = static_cast<std::uint64_t>(in_.tellg());
    in_.seekg(0);
    char magic[sizeof kMagic];
    if (size_ < sizeof kMagic + 4 || !in_.read(magic, sizeof magic) ||
        std::memcmp(magic, kMagic, sizeof kMagic) != 0)
      damaged("not a checkpoint file");
    if (get<std::uint32_t>() != kFormat)
      throw Error("was written by another checkpoint format version");
    offset_ = sizeof kMagic + 4;
  }
  // The next section's bytes, after checking that it is `tag`, whole and intact.
  std::vector<std::uint8_t> next(std::uint32_t tag) {
    if (size_ - offset_ < 16)
      damaged("the file is cut short");
    const auto t = get<std::uint32_t>();
    const auto len = get<std::uint64_t>();
    const auto crc = get<std::uint32_t>();
    offset_ += 16;
    if (t != tag)
      damaged("a section is out of order");
    if (len > size_ - offset_)
      damaged("the file is cut short");
    std::vector<std::uint8_t> bytes(static_cast<std::size_t>(len));
    if (len > 0 && !in_.read(reinterpret_cast<char*>(bytes.data()), static_cast<std::streamsize>(len)))
      throw Error("could not be read");
    if (crc32cExtend(0, bytes) != crc)
      damaged("a checksum does not match");
    offset_ += len;
    return bytes;
  }

private:
  // Throws the error for a file that is not whole and intact, saying what is wrong with it.
  [[noreturn]] static void damaged(const char* what) { throw Error(std::string("is damaged: ") + what); }
  // A fixed-width value read from where the file is.
  template <class T> T get() {
    T v{};
    if (!in_.read(reinterpret_cast<char*>(&v), sizeof v))
      damaged("the file is cut short");
    return v;
  }
  std::ifstream in_;
  std::uint64_t size_ = 0, offset_ = 0;
};

// The identity and step count in a META section; a malformed one is a damaged file.
Identity readMeta(const std::vector<std::uint8_t>& meta, std::size_t& steps) {
  try {
    return parseMeta(meta, steps);
  } catch (const Error&) {
    throw;
  } catch (const std::runtime_error&) {
    throw Error("is damaged: the file is cut short");
  }
}

// Why `have` cannot be resumed as `want` ("" if it can).
std::string mismatch(const Identity& have, const Identity& want) {
  if (have.binaryVersion != want.binaryVersion)
    return "was written by emfdtd " + have.binaryVersion + ", this is " + want.binaryVersion;
  if (have.backend != want.backend)
    return "was written by the " + have.backend + " backend, this run uses the " + want.backend;
  if (have.deviceUuid != want.deviceUuid || have.deviceName != want.deviceName)
    return "was written on " + have.deviceName + " (" + have.deviceUuid + "), this run uses " +
           want.deviceName + " (" + want.deviceUuid +
           "): a checkpoint resumes only on the device that wrote it";
  if (have.driver != want.driver)
    return "was written with the driver " + have.driver + ", this run uses " + want.driver;
  if (have.nodes != want.nodes || std::memcmp(&have.dt, &want.dt, sizeof(double)) != 0 ||
      have.runHash != want.runHash)
    return "was written for other inputs (the board, the settings or the options differ)";
  if (have.cardGuardTest != want.cardGuardTest) // a forced-STOP test never resumes as a normal run
    return "was written with " +
           (have.cardGuardTest.empty() ? std::string("no card guard TEST data file")
                                       : "the card guard TEST data file " + have.cardGuardTest) +
           ", this run uses " + (want.cardGuardTest.empty() ? std::string("none") : want.cardGuardTest);
  return "";
}

} // namespace

std::uint32_t crc32c(std::span<const std::uint8_t> bytes) {
  return crc32cExtend(0, bytes);
}

namespace {
class Hasher {
public:
  void add(const void* data, std::size_t n) {
    const auto* p = static_cast<const std::uint8_t*>(data);
    for (std::size_t i = 0; i < n; ++i) {
      a_ = (a_ ^ p[i]) * 0x100000001B3ull;       // FNV-1a
      b_ = (b_ * 0x100000001B3ull) ^ (p[i] + 1); // FNV-1 with another basis and a shifted byte
    }
  }
  template <class T> void value(const T& v) { add(&v, sizeof v); }
  void text(const std::string& s) {
    value<std::uint64_t>(s.size());
    add(s.data(), s.size());
  }
  std::string hex() const {
    char buf[40];
    std::snprintf(buf, sizeof buf, "%016llx%016llx", static_cast<unsigned long long>(a_),
                  static_cast<unsigned long long>(b_));
    return buf;
  }

private:
  std::uint64_t a_ = 0xCBF29CE484222325ull, b_ = 0x84222325CBF29CE4ull;
};
} // namespace

std::string hashRun(const board::Model& m, const sim::RunOptions& o) {
  Hasher h;
  for (fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z})
    for (std::size_t i = 0; i < m.grid.nodes(a); ++i)
      h.value(m.grid.edge(a, i));
  for (const fdtd::Material& mat : m.materials) {
    h.value(mat.epsR);
    h.value(mat.sigma);
    h.value(mat.pec);
  }
  if (!m.poleHz
           .empty()) { // the wideband dielectric; a constant run's hash is the one every earlier build made
    for (const double f : m.poleHz)
      h.value(f);
    for (const fdtd::Material& mat : m.materials)
      for (const double d : mat.deltaEps)
        h.value(d);
  }
  h.value<std::uint64_t>(m.cellMaterial.size());
  h.add(m.cellMaterial.data(), m.cellMaterial.size());
  for (const fdtd::PecEdge& e : m.pecEdges) {
    h.value(e.axis);
    h.value(e.node);
  }
  for (const board::PortPlan& p : m.ports) {
    h.value(p.impedance);
    h.value(p.series);
    h.value(p.parallel);
    h.value(p.lumped);
    for (const board::PortEdge& e : p.edges) {
      h.value(e.edge.i);
      h.value(e.edge.j);
      h.value(e.edge.k);
      h.value(e.edge.component);
      h.value(e.edge.resistance);
      h.value(e.edge.capacitance);
      h.value(e.edge.inductance);
      h.value(e.strip);
      h.value(e.share);
      h.value(e.sign);
    }
  }
  for (double d : {o.fMinHz, o.excitationMinHz, o.excitationMaxHz, o.courant, o.decay, o.fMaxHz})
    h.value(d);
  for (std::size_t n : {o.points, o.cpmlCells, o.maxSteps, o.sampleEvery})
    h.value(n);
  return h.hex();
}
// See the header.
std::string hashFile(const std::filesystem::path& path) {
  constexpr std::uintmax_t kMaxBytes = std::uintmax_t{16} * 1024 * 1024; // checked before reading
  std::error_code ec;
  const auto size = std::filesystem::file_size(path, ec);
  if (ec || size > kMaxBytes)
    return "unreadable";
  std::ifstream in(path, std::ios::binary);
  std::vector<char> bytes(static_cast<std::size_t>(size));
  if (!in || !in.read(bytes.data(), static_cast<std::streamsize>(bytes.size())))
    return "unreadable";
  Hasher h;
  h.add(bytes.data(), bytes.size());
  return h.hex();
}

Store::Store(std::filesystem::path dir) : dir_(std::move(dir)) {}

std::filesystem::path Store::path(char generation) const {
  return dir_ / (std::string("ckpt.") + generation);
}

void Store::clear() const {
  std::error_code ec;
  for (const char g : {'a', 'b'})
    std::filesystem::remove(path(g), ec);
  std::filesystem::remove(dir_ / "ckpt.tmp", ec);
  std::filesystem::remove(dir_ / "stop", ec);
}

std::uint64_t Store::save(const Identity& id, const sim::Checkpoint& state) {
  std::error_code ec;
  std::filesystem::create_directories(dir_, ec);
  std::vector<std::uint8_t> head(kMagic, kMagic + sizeof kMagic), sections;
  core::ByteWriter fv;
  fv.put(kFormat);
  head.insert(head.end(), fv.bytes().begin(), fv.bytes().end());
  appendSection(sections, kMeta, metaBytes(id, state.steps));
  const std::filesystem::path target = path(next_);
  std::uint64_t engineBytes = 0;
  try { // the temporary file has a fixed name: the folder's lock (app::DirLock) keeps one run per folder
    DurableFile f(target, FileMode::Binary, dir_ / "ckpt.tmp");
    f.write(head);
    f.write(sections);
    f.write(sectionHeader(kHost, state.host.size(), crc32cExtend(0, state.host)));
    f.write(state.host);
    if (state.writeEngine) {
      // Streamed from the engine's buffers: the length and checksum are known only at the end, so the
      // header is written with zeros first and again once they are (same file as from bytes).
      const std::uint64_t at = f.offset();
      f.write(sectionHeader(kEngn, 0, 0));
      std::uint32_t crc = 0;
      std::vector<std::uint8_t> chunk(kStreamChunk);
      core::ByteWriter w([&](std::span<const std::uint8_t> b) {
        while (!b.empty()) {
          const std::size_t n = std::min(b.size(), chunk.size());
          std::memcpy(chunk.data(), b.data(), n);
          const std::span<const std::uint8_t> piece(chunk.data(), n);
          crc = crc32cExtend(crc, piece);
          f.write(piece);
          b = b.subspan(n);
        }
      });
      state.writeEngine(w);
      engineBytes = w.size();
      f.overwrite(at, sectionHeader(kEngn, engineBytes, crc));
    } else {
      engineBytes = state.engine.size();
      f.write(sectionHeader(kEngn, engineBytes, crc32cExtend(0, state.engine)));
      f.write(state.engine);
    }
    f.commit();
  } catch (const WriteError& e) { // the disk refused: no file is left, and the caller sees a checkpoint error
    throw Error(std::string("checkpoint: ") + e.what());
  }
  next_ = next_ == 'a' ? 'b' : 'a';
  return state.host.size() + engineBytes;
}

Loaded Store::load(const Identity& expect) {
  // Only the META sections are read to choose (the state is read once, from the chosen file): reading both
  // whole files held two states at once.
  struct Candidate {
    char generation;
    Identity identity;
    std::size_t steps;
    std::unique_ptr<SectionReader> reader;
  };
  std::vector<Candidate> usable;
  std::string why;
  const auto note = [&](char g, const std::string& text) {
    why += (why.empty() ? "" : "; ") + path(g).filename().string() + " " + text;
  };
  for (const char g : {'a', 'b'}) {
    try {
      auto reader = std::make_unique<SectionReader>(path(g));
      std::size_t steps = 0;
      Identity id = readMeta(reader->next(kMeta), steps);
      if (const std::string bad = mismatch(id, expect); !bad.empty()) {
        note(g, bad);
        continue;
      }
      usable.push_back({g, std::move(id), steps, std::move(reader)});
    } catch (const Error& e) {
      note(g, e.what());
    }
  }
  // the newest first; on a tie the first generation, as before
  std::stable_sort(usable.begin(), usable.end(),
                   [](const Candidate& x, const Candidate& y) { return x.steps > y.steps; });
  for (Candidate& c : usable) {
    try {
      Loaded got{std::move(c.identity), {}, c.generation};
      got.state.steps = c.steps;
      got.state.host = c.reader->next(kHost);
      got.state.engine = c.reader->next(kEngn);
      next_ = c.generation == 'a' ? 'b' : 'a'; // the next save replaces the older generation
      return got;
    } catch (const Error& e) {
      note(c.generation, e.what());
    }
  }
  throw Unresumable("no checkpoint can be resumed in " + dir_.string() + ": " + why);
}

} // namespace app::checkpoint
