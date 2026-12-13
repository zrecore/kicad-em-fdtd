// Scenarios for app::hostMemoryPeak and app::hostRam: what the process and the machine report about host
// memory (the run summary's "host memory" line and the free-memory check before a run read them).
#include <catch2/catch_test_macros.hpp>
#include <cstring>
#include <vector>

#include "app/host_memory.hpp"

SCENARIO("The process reports its host memory peak", "[host_memory]") {
  GIVEN("64 MiB allocated and written, so every page is really in memory") {
    constexpr std::size_t kBytes = 64u << 20;
    std::vector<char> block(kBytes);
    std::memset(block.data(), 1, block.size());
    // read a byte of every page back, so the compiler cannot drop the stores as dead
    std::size_t touched = 0;
    for (std::size_t i = 0; i < kBytes; i += 4096)
      touched += static_cast<std::size_t>(block[i]);
    REQUIRE(touched == kBytes / 4096);
    WHEN("the peak is read twice") {
      const app::HostMemory first = app::hostMemoryPeak();
      const app::HostMemory second = app::hostMemoryPeak();
      THEN("it is at least the 64 MiB held now, on both counters, and never goes down") {
        REQUIRE(first.peakBytes >= kBytes);
        REQUIRE(first.peakResidentBytes >= kBytes);
        REQUIRE(second.peakBytes >= first.peakBytes);
        REQUIRE(second.peakResidentBytes >= first.peakResidentBytes);
      }
      AND_THEN("the summary line states both in GiB") {
        const std::string line = app::hostMemoryLine(first);
        REQUIRE(line.rfind("host memory: peak ", 0) == 0);
        REQUIRE(line.find("GiB") != std::string::npos);
        REQUIRE(line.find("resident") != std::string::npos);
      }
    }
  }
  GIVEN("a peak that could not be read (both counters 0)") {
    THEN("the line says so instead of printing 0 GiB") {
      REQUIRE(app::hostMemoryLine({}) == "host memory: peak not known on this system");
    }
  }
}

SCENARIO("The machine reports its RAM and how much of it is available", "[host_memory]") {
  GIVEN("this machine") {
    WHEN("its RAM is read") {
      const app::HostRam ram = app::hostRam();
      THEN("the total is at least 1 GiB and the available part is above 0 and at most the total") {
        REQUIRE(ram.totalBytes >= (1ull << 30));
        REQUIRE(ram.availableBytes > 0);
        REQUIRE(ram.availableBytes <= ram.totalBytes);
      }
    }
  }
}

SCENARIO("A run that needs more host memory than is available gets a warning", "[host_memory]") {
  constexpr double kGiB = 1024.0 * 1024.0 * 1024.0;
  GIVEN("a machine with 8 GiB available (and, on Windows, 6 GiB of commit)") {
    const app::HostRam mac{16ull << 30, 8ull << 30, 0};
    const app::HostRam windows{32ull << 30, 8ull << 30, 6ull << 30};
    THEN("a 4 GiB run gets none, and the empty answer holds for a machine that did not say") {
      REQUIRE(app::hostMemoryWarning(4 * kGiB, mac).empty());
      REQUIRE(app::hostMemoryWarning(40 * kGiB, app::HostRam{}).empty());
    }
    THEN("a 9 GiB run is warned about, with both figures (the need includes 0.5 GiB for the process)") {
      const std::string w = app::hostMemoryWarning(9 * kGiB, mac);
      REQUIRE(w.find("9.5 GiB") != std::string::npos);
      REQUIRE(w.find("8.0 GiB") != std::string::npos);
    }
    THEN("on Windows the smaller commit figure decides: a 6 GiB run is warned about there and not on the "
         "Mac") {
      REQUIRE(app::hostMemoryWarning(6 * kGiB, mac).empty());
      REQUIRE(app::hostMemoryWarning(6 * kGiB, windows).find("6.0 GiB is available") != std::string::npos);
    }
  }
}
