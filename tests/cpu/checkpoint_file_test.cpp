// The checkpoint file (docs/checkpoint.md): intact files round-trip, damaged ones are recognized, two
// generations alternate, and a checkpoint that does not belong to this run, device or binary is refused.
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <memory>
#include <stdexcept>

#include "app/checkpoint.hpp"
#include "core/bytes.hpp"

namespace fs = std::filesystem;
using Catch::Matchers::ContainsSubstring;
using namespace app::checkpoint;

namespace {

fs::path scratch(const std::string& name) {
  const fs::path dir = fs::path(FDTD_TEST_TMP) / "checkpoint" / name;
  fs::remove_all(dir);
  fs::create_directories(dir);
  return dir;
}

Identity identity() {
  Identity id;
  id.runHash = "0123456789abcdef0123456789abcdef";
  id.backend = "gpu";
  id.deviceUuid = "190a0000010000000000000000000000";
  id.deviceName = "Apple M1 Pro";
  id.driver = "KosmicKrisp 1.4";
  id.binaryVersion = "0.1.0";
  id.nodes = {475, 328, 128};
  id.dt = 7.75421e-14;
  id.runDir = "/results/run-1";
  return id;
}

sim::Checkpoint state(std::size_t steps) {
  sim::Checkpoint cp;
  cp.steps = steps;
  for (std::size_t i = 0; i < 1000; ++i) {
    cp.host.push_back(static_cast<std::uint8_t>(i * 7 + steps));
    cp.engine.push_back(static_cast<std::uint8_t>(i * 13 + steps));
  }
  return cp;
}

// The same state as state(steps), but with the engine section given as a writer that streams it, as a running
// simulation hands it over (sim::Checkpoint::writeEngine): byte by byte for the first half, then as one raw
// run.
sim::Checkpoint streamed(std::size_t steps) {
  sim::Checkpoint cp = state(steps);
  auto bytes = std::make_shared<std::vector<std::uint8_t>>(std::move(cp.engine));
  cp.engine.clear();
  cp.writeEngine = [bytes](core::ByteWriter& w) {
    const std::size_t half = bytes->size() / 2;
    for (std::size_t i = 0; i < half; ++i)
      w.put((*bytes)[i]);
    w.putRaw(std::span<const std::uint8_t>(*bytes).subspan(half));
  };
  return cp;
}

// The whole file, for byte-for-byte comparisons.
std::vector<char> fileBytes(const fs::path& file) {
  std::ifstream in(file, std::ios::binary);
  return {std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>()};
}

void flipByte(const fs::path& file, std::streamoff at) {
  std::fstream f(file, std::ios::in | std::ios::out | std::ios::binary);
  f.seekg(at);
  char c;
  f.get(c);
  c = static_cast<char>(c ^ 0x5A);
  f.seekp(at);
  f.put(c);
}

} // namespace

SCENARIO("CRC-32C matches the standard check value", "[checkpoint]") {
  GIVEN("the ASCII digits 123456789, the standard check input") {
    const std::string text = "123456789";
    const std::vector<std::uint8_t> bytes(text.begin(), text.end());
    THEN("the CRC-32C is exactly 0xE3069283, the published check value") {
      REQUIRE(crc32c(bytes) == 0xE3069283u);
    }
  }
}

SCENARIO("A saved checkpoint comes back exactly", "[checkpoint]") {
  GIVEN("a store with one checkpoint") {
    Store store(scratch("roundtrip"));
    store.save(identity(), state(320));
    WHEN("it is loaded as the same run on the same device") {
      const Loaded got = store.load(identity());
      THEN("the steps, both state sections and the results folder are the same") {
        REQUIRE(got.state.steps == 320);
        REQUIRE(got.state.host == state(320).host);
        REQUIRE(got.state.engine == state(320).engine);
        REQUIRE(got.identity.runDir == "/results/run-1");
      }
    }
  }
}

SCENARIO("A checkpoint streamed from the engine is the same file as one written from its bytes",
         "[checkpoint]") {
  GIVEN("the same state saved once from bytes and once through a streaming writer") {
    Store fromBytes(scratch("bytes")), fromStream(scratch("stream"));
    const std::uint64_t a = fromBytes.save(identity(), state(320));
    const std::uint64_t b = fromStream.save(identity(), streamed(320));
    THEN("the two files are identical byte for byte, and both saves count the same state bytes") {
      REQUIRE(fileBytes(fromStream.path('a')) == fileBytes(fromBytes.path('a')));
      REQUIRE(a == 2000);
      REQUIRE(b == a);
    }
    AND_THEN("the streamed file loads back to the same engine bytes") {
      REQUIRE(fromStream.load(identity()).state.engine == state(320).engine);
    }
  }
  GIVEN("an engine section of 9 MiB plus 123 bytes handed over as one run, larger than the 4 MiB copy buffer "
        "the save streams through") {
    sim::Checkpoint big = state(320);
    big.engine.resize((std::size_t{9} << 20) + 123);
    for (std::size_t i = 0; i < big.engine.size(); ++i)
      big.engine[i] = static_cast<std::uint8_t>((i * 2654435761u) >> 13);
    sim::Checkpoint big2 = big;
    auto bytes = std::make_shared<std::vector<std::uint8_t>>(std::move(big2.engine));
    big2.engine.clear();
    big2.writeEngine = [bytes](core::ByteWriter& w) { w.putRaw(*bytes); };
    Store fromBytes(scratch("big-bytes")), fromStream(scratch("big-stream"));
    fromBytes.save(identity(), big);
    fromStream.save(identity(), big2);
    THEN("the file is the same byte for byte as one written from the bytes, and loads back to them") {
      REQUIRE(fileBytes(fromStream.path('a')) == fileBytes(fromBytes.path('a')));
      REQUIRE(fromStream.load(identity()).state.engine == big.engine);
    }
  }
  GIVEN("a store with a checkpoint at step 100 and a streamed save that fails part way") {
    Store store(scratch("stream-fails"));
    store.save(identity(), state(100));
    sim::Checkpoint broken = state(200);
    broken.engine.clear();
    broken.writeEngine = [](core::ByteWriter& w) {
      w.put<std::uint64_t>(42);
      throw std::runtime_error("checkpoints do not cover phasor lists (animation views)");
    };
    THEN("the save throws the engine's reason, no temporary file is left and step 100 still loads") {
      REQUIRE_THROWS_WITH(store.save(identity(), broken), ContainsSubstring("phasor lists"));
      REQUIRE_FALSE(fs::exists(store.dir() / "ckpt.tmp"));
      REQUIRE(Store(store.dir()).load(identity()).state.steps == 100);
    }
  }
}

SCENARIO("Two generations alternate and the newer one wins", "[checkpoint]") {
  GIVEN("three saves in a row") {
    Store store(scratch("generations"));
    store.save(identity(), state(100));
    store.save(identity(), state(200));
    store.save(identity(), state(300));
    THEN("both files exist and the load gives step 300") {
      REQUIRE(fs::exists(store.path('a')));
      REQUIRE(fs::exists(store.path('b')));
      REQUIRE(store.load(identity()).state.steps == 300);
    }
    AND_WHEN("the newest file is damaged") {
      const char newest = store.load(identity()).generation;
      flipByte(store.path(newest), 600);
      THEN("the older generation is used") {
        Store reader(store.dir());
        REQUIRE(reader.load(identity()).state.steps == 200);
      }
    }
    AND_WHEN("the newest file is cut short") {
      const char newest = store.load(identity()).generation;
      fs::resize_file(store.path(newest), fs::file_size(store.path(newest)) / 2);
      THEN("the older generation is used") {
        Store reader(store.dir());
        REQUIRE(reader.load(identity()).state.steps == 200);
      }
    }
    AND_WHEN("a new store resumes and saves again") {
      Store reader(store.dir());
      REQUIRE(reader.load(identity()).state.steps == 300);
      reader.save(identity(), state(400));
      THEN("it replaced the older generation, so the newest two are 300 and 400") {
        REQUIRE(Store(store.dir()).load(identity()).state.steps == 400);
        flipByte(reader.path(reader.load(identity()).generation), 600);
        REQUIRE(Store(store.dir()).load(identity()).state.steps == 300);
      }
    }
  }
}

SCENARIO("A checkpoint that does not belong to this run is refused with the reason", "[checkpoint]") {
  GIVEN("a store with a checkpoint") {
    Store store(scratch("refused"));
    store.save(identity(), state(320));
    WHEN("the run's inputs differ") {
      Identity other = identity();
      other.runHash = "ffffffffffffffffffffffffffffffff";
      THEN("it says the inputs differ") {
        REQUIRE_THROWS_WITH(store.load(other), ContainsSubstring("other inputs"));
      }
    }
    WHEN("the device differs") {
      Identity other = identity();
      other.deviceUuid = "99cbe8b64e12b2f55c408e988415f423";
      other.deviceName = "NVIDIA GeForce RTX 4060 Ti";
      THEN("it names both devices") {
        REQUIRE_THROWS_WITH(store.load(other), ContainsSubstring("only on the device that wrote it"));
        REQUIRE_THROWS_WITH(store.load(other), ContainsSubstring("RTX 4060 Ti"));
      }
    }
    WHEN("the driver differs") {
      Identity other = identity();
      other.driver = "MoltenVK 1.4.2";
      THEN("it names the driver") {
        REQUIRE_THROWS_WITH(store.load(other), ContainsSubstring("driver"));
      }
    }
    WHEN("the binary version differs") {
      Identity other = identity();
      other.binaryVersion = "0.2.0";
      THEN("it says which versions") {
        REQUIRE_THROWS_WITH(store.load(other), ContainsSubstring("0.1.0"));
      }
    }
    WHEN("the backend differs") {
      Identity other = identity();
      other.backend = "cpu";
      THEN("it names the backends") {
        REQUIRE_THROWS_WITH(store.load(other), ContainsSubstring("backend"));
      }
    }
  }
  GIVEN("an empty folder") {
    Store store(scratch("empty"));
    THEN("the load says there is nothing to resume") {
      REQUIRE_THROWS_WITH(store.load(identity()), ContainsSubstring("is missing"));
    }
    THEN("the refusal is an Unresumable (main's exit status 65), still a checkpoint Error") {
      REQUIRE_THROWS_AS(store.load(identity()), app::checkpoint::Unresumable);
      REQUIRE_THROWS_AS(store.load(identity()), app::checkpoint::Error);
    }
  }
  GIVEN("a folder with a file that is not a checkpoint") {
    const fs::path dir = scratch("junk");
    std::ofstream(dir / "ckpt.a") << "hello";
    Store store(dir);
    THEN("it is called damaged") {
      REQUIRE_THROWS_WITH(store.load(identity()), ContainsSubstring("is damaged"));
    }
  }
}

SCENARIO("A checkpoint resumes only with the same card guard TEST data file, or with none as it was written",
         "[checkpoint][card_guard]") {
  // Identity::cardGuardTest: "" for a normal run, else the TEST data file's path and content hash (the
  // 2026-12-30 review: a forced-STOP run's checkpoint must never resume as a normal run, nor the reverse)
  const std::string low = "/runs/low.json (content 0123456789abcdef0123456789abcdef)";
  GIVEN("a checkpoint written by a normal run") {
    Store store(scratch("guard_test_normal"));
    store.save(identity(), state(320));
    THEN("a normal run resumes it") {
      REQUIRE(store.load(identity()).state.steps == 320);
    }
    THEN("a run with a TEST data file is refused as Unresumable, naming the TEST data file") {
      Identity other = identity();
      other.cardGuardTest = low;
      REQUIRE_THROWS_AS(store.load(other), Unresumable);
      REQUIRE_THROWS_WITH(store.load(other), ContainsSubstring("TEST data file"));
    }
  }
  GIVEN("a checkpoint written by a run with a TEST data file") {
    Store store(scratch("guard_test_low"));
    Identity id = identity();
    id.cardGuardTest = low;
    store.save(id, state(320));
    THEN("the same TEST data file resumes it, and the identity read back names it") {
      const auto got = store.load(id);
      REQUIRE(got.state.steps == 320);
      REQUIRE(got.identity.cardGuardTest == low);
    }
    THEN("a normal run is refused, naming the TEST data file it was written with") {
      REQUIRE_THROWS_AS(store.load(identity()), Unresumable);
      REQUIRE_THROWS_WITH(store.load(identity()), ContainsSubstring("/runs/low.json"));
    }
    THEN("another TEST data file, or the same path with another content, is refused") {
      Identity other = identity();
      other.cardGuardTest = "/runs/low.json (content ffffffffffffffffffffffffffffffff)";
      REQUIRE_THROWS_AS(store.load(other), Unresumable);
    }
  }
}

SCENARIO("A file's content hash for a checkpoint identity changes with its content and says when it cannot "
         "be read",
         "[checkpoint][card_guard]") {
  GIVEN("two files that differ in one byte, and a missing one") {
    const fs::path dir = scratch("hash_file");
    std::ofstream(dir / "a.json") << "{\"x\": 1}";
    std::ofstream(dir / "b.json") << "{\"x\": 2}";
    THEN("the hashes are 32 hex digits and differ; the missing file has its own text") {
      const std::string a = hashFile(dir / "a.json"), b = hashFile(dir / "b.json");
      REQUIRE(a.size() == 32);
      REQUIRE(a != b);
      REQUIRE(a == hashFile(dir / "a.json"));
      REQUIRE_THAT(hashFile(dir / "missing.json"), ContainsSubstring("unreadable"));
    }
  }
}

SCENARIO("A fresh run clears the files of an earlier one", "[checkpoint]") {
  GIVEN("a store with two generations and a stop file") {
    Store store(scratch("clear"));
    store.save(identity(), state(1));
    store.save(identity(), state(2));
    std::ofstream(store.dir() / "stop") << "stop";
    WHEN("it is cleared") {
      store.clear();
      THEN("nothing is left") {
        REQUIRE_FALSE(fs::exists(store.path('a')));
        REQUIRE_FALSE(fs::exists(store.path('b')));
        REQUIRE_FALSE(fs::exists(store.dir() / "stop"));
      }
    }
  }
}

SCENARIO("A byte writer with a sink hands over the bytes an in-memory writer would keep", "[checkpoint]") {
  GIVEN("the same values written to an in-memory writer and to one with a sink") {
    const std::vector<float> field{1.5f, -2.0f, 3.25f};
    core::ByteWriter memory;
    std::vector<std::uint8_t> sunk;
    core::ByteWriter sink(
        [&](std::span<const std::uint8_t> b) { sunk.insert(sunk.end(), b.begin(), b.end()); });
    for (core::ByteWriter* w : {&memory, &sink}) {
      w->put<std::uint32_t>(7);
      w->putArray(field);
    }
    THEN("the sink got exactly the in-memory bytes, the streaming writer kept none, and both count them") {
      REQUIRE(sunk == memory.bytes());
      REQUIRE(sink.bytes().empty());
      REQUIRE(sink.size() == memory.bytes().size());
      REQUIRE(memory.size() == 4 + 8 + 3 * sizeof(float));
    }
    AND_THEN("a reader fills a span in place from them, and refuses a span of another length") {
      core::ByteReader r(memory.bytes());
      REQUIRE(r.get<std::uint32_t>() == 7);
      std::vector<float> into(3);
      r.getArrayInto(std::span<float>(into));
      REQUIRE(into == field);
      REQUIRE(r.atEnd());
      core::ByteReader again(memory.bytes());
      again.get<std::uint32_t>();
      std::vector<float> wrong(2);
      REQUIRE_THROWS_WITH(again.getArrayInto(std::span<float>(wrong)), ContainsSubstring("different size"));
    }
  }
}
