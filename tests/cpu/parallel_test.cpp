// Scenarios for core::parallelFor and the thread budget (src/core/parallel.hpp): every index runs exactly
// once in fixed chunks, results never depend on the thread count, concurrent and nested callers are safe, and
// the thread count follows flag > EMFDTD_THREADS > setting > auto. Tagged [threads]: the ThreadSanitizer job
// runs them.
#include <algorithm>
#include <atomic>
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <numeric>
#include <set>
#include <stdexcept>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include "../checkpoint_model.hpp"
#include "core/parallel.hpp"
#include "sim/simulation.hpp"

namespace {
// The thread counts every scenario runs at: serial, two, more than this machine has (oversubscription
// shuffles the interleavings ThreadSanitizer sees), and the budget.
std::vector<int> threadCounts() {
  return {1, 2, std::max(9, core::cpuCores().logical + 1), core::threadBudget()};
}

// Restores the process's thread choice when a scenario that changes it ends.
struct KeepChoice {
  core::ThreadChoice saved = core::threadChoice();
  // Puts the saved choice back.
  ~KeepChoice() { core::setThreadChoice(saved); }
};

// Sets an environment variable for this process (MSVC has no setenv: _putenv_s).
void setEnvVar(const char* name, const char* value) {
#if defined(_WIN32)
  _putenv_s(name, value);
#else
  setenv(name, value, 1);
#endif
}

// Removes an environment variable (_putenv_s with an empty value removes it on Windows).
void unsetEnvVar(const char* name) {
#if defined(_WIN32)
  _putenv_s(name, "");
#else
  unsetenv(name);
#endif
}

// Puts EMFDTD_CPU_CORES_GRANTED back as it was when the scenario started (check.sh runs the tests inside a
// grant of its own) and clears the kept --threads and EMFDTD_THREADS values (the test binary never sets
// them).
struct KeepGrantEnv {
  static constexpr const char* kName = "EMFDTD_CPU_CORES_GRANTED";
  bool had = std::getenv(kName) != nullptr;
  std::string value = had ? std::getenv(kName) : "";
  // Restores the variable and the empty thread sources.
  ~KeepGrantEnv() {
    if (had)
      setEnvVar(kName, value.c_str());
    else
      unsetEnvVar(kName);
    core::setThreadSources("", "");
  }
};
} // namespace

SCENARIO("parallelFor runs every index exactly once, in chunks that do not depend on the thread count",
         "[threads]") {
  for (const std::size_t count : {std::size_t(0), std::size_t(1), std::size_t(7), std::size_t(1000)})
    for (const std::size_t chunk : {std::size_t(1), std::size_t(3), std::size_t(64)})
      GIVEN(std::to_string(count) + " indices in chunks of " + std::to_string(chunk)) {
        // Catch2 reruns a scenario once per THEN, so every count runs first and one THEN checks them all.
        std::vector<std::vector<int>> hitsAt;
        std::vector<std::set<std::pair<std::size_t, std::size_t>>> chunksAt;
        for (const int threads : threadCounts()) {
          std::vector<int> hits(count, 0); // each index is written by the one thread that owns its chunk
          std::mutex mu;                   // guards `chunks` only: the test's own bookkeeping
          std::set<std::pair<std::size_t, std::size_t>> chunks;
          core::parallelFor(
              count, chunk,
              [&](std::size_t b, std::size_t e) {
                for (std::size_t i = b; i < e; ++i)
                  ++hits[i];
                std::lock_guard<std::mutex> lock(mu);
                chunks.insert({b, e});
              },
              threads);
          hitsAt.push_back(std::move(hits));
          chunksAt.push_back(std::move(chunks));
        }
        THEN("at every thread count every index ran once and the chunks equal the serial run's") {
          for (std::size_t t = 0; t < hitsAt.size(); ++t) {
            INFO("threads " << threadCounts()[t]);
            REQUIRE(std::all_of(hitsAt[t].begin(), hitsAt[t].end(), [](int h) { return h == 1; }));
            REQUIRE(chunksAt[t] == chunksAt[0]);
          }
        }
      }
}

SCENARIO("Calls with fewer chunks than threads keep the same pool instead of rebuilding it", "[threads]") {
  GIVEN("2000 calls at 6 threads alternating 5, 6 and 7 chunks (as the solver's nz - 1, nz, nz + 1 planes)") {
    std::vector<int> hits(7, 0);
    std::mutex mu; // guards `ids`: the test's own bookkeeping
    std::set<std::thread::id> ids;
    for (int rep = 0; rep < 2000; ++rep)
      core::parallelFor(
          static_cast<std::size_t>(5 + rep % 3), 1,
          [&](std::size_t b, std::size_t) {
            ++hits[b];
            std::lock_guard<std::mutex> lock(mu);
            ids.insert(std::this_thread::get_id());
          },
          6);
    THEN("every chunk ran each time it was asked for, on at most the caller and 5 workers") {
      REQUIRE(hits[0] == 2000);
      REQUIRE(hits[5] == 1333);
      REQUIRE(hits[6] == 666);
      REQUIRE(ids.size() <= 6); // a pool rebuilt per call would show new thread ids
    }
  }
}

SCENARIO("A sum kept per chunk and combined in chunk order is the same at any thread count", "[threads]") {
  GIVEN("100003 values whose float sum depends on the order of addition") {
    std::vector<float> v(100003);
    for (std::size_t i = 0; i < v.size(); ++i)
      v[i] = 1.0f / static_cast<float>(i + 1) * (i % 2 ? -1.0f : 1.0f) * 1e3f;
    const std::size_t chunk = 1000, nChunks = (v.size() + chunk - 1) / chunk;
    auto sumAt = [&](int threads) {
      std::vector<float> partial(nChunks, 0.0f);
      core::parallelFor(
          v.size(), chunk,
          [&](std::size_t b, std::size_t e) {
            float s = 0;
            for (std::size_t i = b; i < e; ++i)
              s += v[i];
            partial[b / chunk] = s;
          },
          threads);
      float total = 0;
      for (const float p : partial)
        total += p;
      return total;
    };
    const float serial = sumAt(1);
    THEN("the sum at every thread count equals the serial one bit for bit") {
      for (const int threads : threadCounts()) {
        INFO("threads " << threads);
        const float t = sumAt(threads);
        REQUIRE(std::memcmp(&t, &serial, sizeof t) == 0);
      }
    }
  }
}

SCENARIO(
    "parallelFor from inside a worker, and from two threads at once, neither deadlocks nor mixes up work",
    "[threads]") {
  GIVEN("an outer parallelFor whose every chunk runs an inner one") {
    std::vector<int> grid(40 * 30, 0);
    core::parallelFor(
        40, 1,
        [&](std::size_t b, std::size_t e) {
          for (std::size_t row = b; row < e; ++row)
            core::parallelFor(
                30, 4,
                [&](std::size_t cb, std::size_t ce) {
                  for (std::size_t c = cb; c < ce; ++c)
                    ++grid[row * 30 + c];
                },
                4);
        },
        4);
    THEN("every cell was visited once") {
      REQUIRE(std::all_of(grid.begin(), grid.end(), [](int h) { return h == 1; }));
    }
  }
  GIVEN("two threads (as the window's solve thread and its drawing) calling parallelFor 200 times each") {
    std::vector<int> a(5000, 0), b(5000, 0);
    auto loop = [](std::vector<int>& out) {
      for (int rep = 0; rep < 200; ++rep)
        core::parallelFor(
            out.size(), 100,
            [&](std::size_t s, std::size_t e) {
              for (std::size_t i = s; i < e; ++i)
                ++out[i];
            },
            3);
    };
    std::thread other([&] { loop(b); }); // test code: two callers on purpose
    loop(a);
    other.join();
    THEN("each caller's work was done exactly 200 times") {
      REQUIRE(std::all_of(a.begin(), a.end(), [](int h) { return h == 200; }));
      REQUIRE(std::all_of(b.begin(), b.end(), [](int h) { return h == 200; }));
    }
  }
}

SCENARIO("The thread count changed from another thread while parallelFor runs (Settings during a solve)",
         "[threads]") {
  GIVEN("one thread switching the process's choice between 2 and 4 while another runs 300 calls at the "
        "budget") {
    KeepChoice keep;
    std::atomic<bool> done{false};
    std::thread settings([&] { // test code: the window's UI thread applying a changed setting
      for (int i = 0; !done.load(); ++i)
        core::setThreadChoice({i % 2 ? 4 : 2, "setting", false});
    });
    std::vector<int> hits(3000, 0);
    for (int rep = 0; rep < 300; ++rep)
      core::parallelFor(hits.size(), 50, [&](std::size_t b, std::size_t e) {
        for (std::size_t i = b; i < e; ++i)
          ++hits[i];
      });
    done.store(true);
    settings.join();
    THEN("every index ran exactly 300 times") {
      REQUIRE(std::all_of(hits.begin(), hits.end(), [](int h) { return h == 300; }));
    }
  }
}

SCENARIO("An exception in one chunk reaches the caller, and the pool still works afterwards", "[threads]") {
  GIVEN("a parallelFor whose chunk at 50 throws") {
    std::atomic<int> ran{0};
    auto bad = [&](std::size_t b, std::size_t e) {
      ++ran;
      if (b <= 50 && 50 < e)
        throw std::runtime_error("chunk 50 failed");
    };
    THEN("the caller gets that exception, after the other chunks ran") {
      REQUIRE_THROWS_WITH(core::parallelFor(100, 1, bad, 4), "chunk 50 failed");
      REQUIRE(ran.load() == 100);
    }
    AND_THEN("the next call on the same thread runs normally") {
      std::vector<int> hits(100, 0);
      core::parallelFor(
          100, 1,
          [&](std::size_t b, std::size_t e) {
            for (std::size_t i = b; i < e; ++i)
              ++hits[i];
          },
          4);
      REQUIRE(std::all_of(hits.begin(), hits.end(), [](int h) { return h == 1; }));
    }
  }
}

SCENARIO("The automatic thread count is the whole number closest to 75 to 80 % of the logical processors",
         "[threads]") {
  THEN("it lands in the band whenever a whole number fits there, else on the nearest one") {
    const std::pair<int, int> expected[] = {{3, 2},  {4, 3},   {5, 4},   {6, 5},   {8, 6},   {10, 8},
                                            {12, 9}, {16, 12}, {20, 16}, {24, 19}, {32, 25}, {64, 50}};
    for (const auto& [logical, n] : expected) {
      INFO("logical processors " << logical);
      REQUIRE(core::autoThreads({1, logical}, 0) == n);
      if (logical >= 20) { // the band is at least one whole thread wide from 20 up
        REQUIRE(n * 100 >= 75 * logical);
        REQUIRE(n * 100 <= 80 * logical);
      }
    }
  }
  THEN("one logical processor always stays free, and one processor gives 1") {
    REQUIRE(core::autoThreads({1, 1}, 0) == 1);
    REQUIRE(core::autoThreads({2, 2}, 0) == 1);
  }
  THEN("a CPU lock grant of fewer cores caps it, and a larger grant does not raise it") {
    REQUIRE(core::autoThreads({6, 8}, 2) == 2);
    REQUIRE(core::autoThreads({6, 8}, 7) == 6);
  }
  THEN("this machine's own count is at least 1 and below its logical processors when it has several") {
    const core::CpuCores c = core::cpuCores();
    REQUIRE(c.performance >= 1);
    REQUIRE(c.logical >= c.performance);
    const int a = core::autoThreads(c, 0);
    REQUIRE(a >= 1);
    REQUIRE((c.logical == 1 || a < c.logical));
  }
}

SCENARIO(
    "A CPU solve beside the CPU drawing shares one budget: the drawing takes 1 or 2, the solver the rest",
    "[threads]") {
  THEN("the drawing's share is 2 from a budget of 5 up, 1 below, none at a budget of 1") {
    REQUIRE(core::drawingShare(6) == 2);
    REQUIRE(core::drawingShare(5) == 2);
    REQUIRE(core::drawingShare(4) == 1);
    REQUIRE(core::drawingShare(2) == 1);
    REQUIRE(core::drawingShare(1) == 0);
  }
  GIVEN("a thread limit of 2 set on one thread") {
    std::set<std::thread::id> limited, other;
    std::mutex mu; // guards the two sets: the test's own bookkeeping
    {
      core::ScopedThreadLimit limit(2);
      core::parallelFor(64, 1, [&](std::size_t, std::size_t) {
        std::lock_guard<std::mutex> lock(mu);
        limited.insert(std::this_thread::get_id());
      });
      std::thread t([&] { // test code: another thread is not limited
        core::parallelFor(
            64, 1,
            [&](std::size_t, std::size_t) {
              std::lock_guard<std::mutex> lock(mu);
              other.insert(std::this_thread::get_id());
            },
            4);
      });
      t.join();
    }
    THEN("the summary text on a limited thread names its share and the drawing's") {
      KeepChoice keep;
      core::setThreadChoice({6, "auto", true});
      core::ScopedThreadLimit limit(4);
      REQUIRE(core::threadBudgetText() ==
              "4 of " + std::to_string(core::cpuCores().logical) + " (auto; the CPU drawing has 2)");
    }
    THEN("calls at the budget on that thread use at most 2 threads, and other threads are not affected") {
      REQUIRE(limited.size() <= 2);
      REQUIRE(other.size() <= 4);
    }
  }
}

SCENARIO("The thread count comes from the flag, then EMFDTD_THREADS, then the setting, then auto",
         "[threads]") {
  THEN("the first source that is set wins, and auto anywhere means the automatic count") {
    REQUIRE(core::resolveThreads("2", "5", "6", 3, 8).threads == 2);
    REQUIRE(core::resolveThreads("2", "5", "6", 3, 8).source == "flag");
    REQUIRE(core::resolveThreads("", "5", "6", 3, 8).source == "EMFDTD_THREADS");
    REQUIRE(core::resolveThreads("", "", "6", 3, 8).threads == 6);
    REQUIRE(core::resolveThreads("", "", "6", 3, 8).source == "setting");
    REQUIRE(core::resolveThreads("", "", "", 3, 8).threads == 3);
    REQUIRE(core::resolveThreads("", "", "", 3, 8).automatic);
    const core::ThreadChoice a = core::resolveThreads("auto", "5", "6", 3, 8);
    REQUIRE(a.threads == 3);
    REQUIRE(a.automatic);
    REQUIRE(a.source == "flag");
  }
  THEN("a value that is not auto or a whole number from 1 to the logical processors is refused, naming "
       "where") {
    REQUIRE_THROWS_WITH(core::resolveThreads("0", "", "", 3, 8),
                        Catch::Matchers::ContainsSubstring("--threads"));
    REQUIRE_THROWS_WITH(core::resolveThreads("", "x", "", 3, 8),
                        Catch::Matchers::ContainsSubstring("EMFDTD_THREADS"));
    REQUIRE_THROWS_WITH(core::resolveThreads("", "", "9", 3, 8),
                        Catch::Matchers::ContainsSubstring("cpu_threads"));
    REQUIRE_THROWS(core::resolveThreads("2.5", "", "", 3, 8));
  }
  THEN("the summary text names the count, the logical processors and the source") {
    KeepChoice keep;
    core::setThreadChoice({2, "flag", false});
    REQUIRE(core::threadBudget() == 2);
    REQUIRE(core::threadBudgetText() == "2 of " + std::to_string(core::cpuCores().logical) + " (--threads)");
    core::setThreadChoice({3, "auto", true});
    REQUIRE(core::threadBudgetText() == "3 of " + std::to_string(core::cpuCores().logical) + " (auto)");
  }
}

SCENARIO("A CPU-lock grant caps an explicit thread count from every source and the run says so",
         "[threads]") {
  // The user's decision (2026-12-29, option A): with a grant (EMFDTD_CPU_CORES_GRANTED,
  // scripts/with_cpu_lock.sh) the run uses min(asked, grant) whatever the source, and one line names both
  // numbers and the source. The grant is passed in, never read from the environment: check.sh runs the tests
  // inside a grant of its own.
  struct Source {
    const char* flag;
    const char* env;
    const char* setting;
    const char* name; // how the line names it
  };
  const Source sources[] = {
      {"8", "", "", "--threads"}, {"", "8", "", "EMFDTD_THREADS"}, {"", "", "8", "the setting cpu_threads"}};
  GIVEN("a grant of 2 cores and a machine of 8 logical processors") {
    WHEN("8 threads are asked for by --threads, EMFDTD_THREADS or the setting cpu_threads") {
      THEN("each gives 2 threads and a line with 8, 2 and the source") {
        for (const Source& s : sources) {
          INFO("source " << s.name);
          const core::ThreadChoice c = core::resolveThreads(s.flag, s.env, s.setting, 2, 8, 2);
          REQUIRE(c.threads == 2);
          REQUIRE_FALSE(c.automatic);
          REQUIRE(c.asked == 8);
          REQUIRE(c.granted == 2);
          const std::string note = core::threadGrantNote(c);
          REQUIRE(note == std::string("CPU threads: ") + s.name +
                              " asked for 8, but the CPU queue granted 2 cores (EMFDTD_CPU_CORES_GRANTED), "
                              "so this run uses 2");
        }
      }
    }
    WHEN("1 thread is asked for by each source") {
      THEN("each gives 1 thread and no line") {
        for (const Source& s : sources) {
          INFO("source " << s.name);
          const std::string one = "1";
          const core::ThreadChoice c =
              core::resolveThreads(*s.flag ? one : "", *s.env ? one : "", *s.setting ? one : "", 2, 8, 2);
          REQUIRE(c.threads == 1);
          REQUIRE(c.asked == 0);
          REQUIRE(core::threadGrantNote(c).empty());
        }
      }
    }
    WHEN("auto is asked for") {
      THEN("it is the automatic count (already capped by the grant) and no line") {
        const core::ThreadChoice c = core::resolveThreads("auto", "", "", 2, 8, 2);
        REQUIRE(c.threads == 2);
        REQUIRE(c.automatic);
        REQUIRE(core::threadGrantNote(c).empty());
      }
    }
    WHEN("a count above the logical processors is asked for") {
      THEN("it is still refused, not quietly lowered to the grant") {
        REQUIRE_THROWS_WITH(core::resolveThreads("9", "", "", 2, 8, 2),
                            Catch::Matchers::ContainsSubstring("--threads"));
      }
    }
  }
  GIVEN("no grant") {
    WHEN("8 threads are asked for by each source") {
      THEN("each gives 8 threads and no line") {
        for (const Source& s : sources) {
          INFO("source " << s.name);
          const core::ThreadChoice c = core::resolveThreads(s.flag, s.env, s.setting, 6, 8, 0);
          REQUIRE(c.threads == 8);
          REQUIRE(c.asked == 0);
          REQUIRE(core::threadGrantNote(c).empty());
        }
      }
    }
  }
  GIVEN("a grant of 8 and a request of 8") {
    THEN("the request stands and no line is printed") {
      const core::ThreadChoice c = core::resolveThreads("8", "", "", 6, 8, 8);
      REQUIRE(c.threads == 8);
      REQUIRE(core::threadGrantNote(c).empty());
    }
  }
  GIVEN("a choice the grant lowered") {
    THEN("the run summary names the request and the grant") {
      KeepChoice keep;
      core::setThreadChoice(core::resolveThreads("", "8", "", 2, 8, 2));
      REQUIRE(core::threadBudgetText() == "2 of " + std::to_string(core::cpuCores().logical) +
                                              " (EMFDTD_THREADS asked for 8; the CPU queue granted 2)");
    }
  }
  GIVEN("a count set directly, as the thread-count scenarios here and in dispersion_solver_test.cpp do") {
    THEN("it is not capped by any grant: only the resolution of a request is, so those scenarios still "
         "compare "
         "the counts they name inside check.sh's grant") {
      KeepChoice keep;
      const int many = std::max(9, core::cpuCores().logical + 1);
      core::setThreadChoice({many, "flag", false});
      REQUIRE(core::threadBudget() == many);
    }
  }
}

SCENARIO("The process's thread choice reads the CPU lock's grant from the environment", "[env]") {
  // The wiring the scenario above cannot see: applyThreadSetting must pass EMFDTD_CPU_CORES_GRANTED to
  // resolveThreads. The request is this machine's logical processors (the largest value allowed, so the
  // scenario runs on a CI runner with fewer than 8) and the grant 1. Not tagged [threads]: it changes the
  // environment, which the ThreadSanitizer job need not see.
  const int logical = core::cpuCores().logical;
  if (logical < 2)
    SKIP("one logical processor: no request can be above a grant of 1");
  KeepChoice keep;
  KeepGrantEnv env;
  const std::string all = std::to_string(logical);
  GIVEN("EMFDTD_CPU_CORES_GRANTED=1 and --threads at the logical processors") {
    setEnvVar(KeepGrantEnv::kName, "1");
    core::setThreadSources(all, "");
    WHEN("the setting is applied") {
      const core::ThreadChoice c = core::applyThreadSetting("auto");
      THEN("the process runs 1 thread, keeps the request, and the line names --threads") {
        REQUIRE(c.threads == 1);
        REQUIRE(core::threadBudget() == 1);
        REQUIRE(c.asked == logical);
        REQUIRE(c.granted == 1);
        REQUIRE_THAT(core::threadGrantNote(c),
                     Catch::Matchers::ContainsSubstring("--threads asked for " + all));
      }
    }
  }
  GIVEN("EMFDTD_CPU_CORES_GRANTED=1 and the setting cpu_threads at the logical processors") {
    setEnvVar(KeepGrantEnv::kName, "1");
    core::setThreadSources("", "");
    THEN("the setting is lowered to 1 as well") {
      const core::ThreadChoice c = core::applyThreadSetting(all);
      REQUIRE(c.threads == 1);
      REQUIRE(c.asked == logical);
    }
  }
  GIVEN("no EMFDTD_CPU_CORES_GRANTED and --threads at the logical processors") {
    unsetEnvVar(KeepGrantEnv::kName);
    core::setThreadSources(all, "");
    THEN("the request stands and there is no line") {
      const core::ThreadChoice c = core::applyThreadSetting("auto");
      REQUIRE(c.threads == logical);
      REQUIRE(c.asked == 0);
      REQUIRE(core::threadGrantNote(c).empty());
    }
  }
}

SCENARIO("The CPU drawing takes the fewest threads that reach its target picture, within a cap",
         "[threads]") {
  // Pixel figures are what the view renders in its 16 ms frame at the current share, as fractions of the
  // panel; the target is 0.35^2 = 0.1225. Cases: this Mac's 1-thread view (0.139, 2026-12-21) and the PC's
  // smoke check (0.39 at 3 threads: 0.051 a thread).
  const double target = 0.1225;
  THEN("the cap leaves the solver the majority, and a budget of 1 has nothing to share") {
    REQUIRE(core::maxDrawingShare(1) == 0);
    REQUIRE(core::maxDrawingShare(2) == 1);
    REQUIRE(core::maxDrawingShare(3) == 1);
    REQUIRE(core::maxDrawingShare(6) == 2);
    REQUIRE(core::maxDrawingShare(9) == 4);
    REQUIRE(core::maxDrawingShare(12) == 5);
    REQUIRE(core::maxDrawingShare(25) == 12);
    REQUIRE(core::adaptDrawingShare(1, 1, 0.139, target, 10.0, 1) == 0);
  }
  THEN("a picture below 85 % of the target takes one more thread at a time, up to the cap") {
    // the PC (2026-12-21): at a budget of 9, 2 threads reached 0.283^2 and 3 reached 0.346^2 (98 % of the
    // target); a jump by proportion (2 x 0.1225 / 0.080 = 3.06, so 4) would have overshot
    REQUIRE(core::adaptDrawingShare(9, 2, 0.080, target, 10.0, 1) == 3);
    REQUIRE(core::adaptDrawingShare(9, 3, 0.1197, target, 10.0, 1) == 3); // 98 %: hold
    REQUIRE(core::adaptDrawingShare(6, 2, 0.010, target, 10.0, 1) == 2);  // capped
    REQUIRE(core::adaptDrawingShare(3, 1, 0.051, target, 10.0, 1) == 1);  // the low end: the cap decides
  }
  THEN("a picture near the target keeps its share: no flipping on this Mac's numbers") {
    REQUIRE(core::adaptDrawingShare(6, 1, 0.139, target, 10.0, 1) == 1); // 113 % of the target
    REQUIRE(core::adaptDrawingShare(6, 2, 0.278, target, 10.0, 1) == 2); // one fewer: 0.139 < 125 %
  }
  THEN("a thread is given back one at a time when one fewer would still reach 125 % of the target") {
    REQUIRE(core::adaptDrawingShare(9, 3, 0.300, target, 10.0, 1) == 2); // two: 0.200 >= 0.153
    REQUIRE(core::adaptDrawingShare(9, 2, 0.200, target, 10.0, 1) == 2); // one: 0.100: keep
  }
  THEN("never below the floor: a share the picture was measured too coarse at is not tried again") {
    // the window flipped 2 <-> 3 at a budget of 8 when the floor was missing (2026-12-21)
    REQUIRE(core::adaptDrawingShare(9, 3, 0.300, target, 10.0, 3) == 3);
  }
  THEN("a share moves only after 1.5 s at it, and is given back only after 5 s") {
    REQUIRE(core::adaptDrawingShare(9, 1, 0.051, target, 1.0, 1) == 1);
    REQUIRE(core::adaptDrawingShare(9, 1, 0.051, target, 1.5, 1) == 2);
    REQUIRE(core::adaptDrawingShare(9, 3, 0.300, target, 3.0, 1) == 3);
    REQUIRE(core::adaptDrawingShare(9, 3, 0.300, target, 5.0, 1) == 2);
  }
  THEN("with no measurement yet the current share stays, clamped to 1 .. cap") {
    REQUIRE(core::adaptDrawingShare(6, 2, 0.0, target, 10.0, 1) == 2);
    REQUIRE(core::adaptDrawingShare(6, 5, 0.0, target, 10.0, 1) == 2);
    REQUIRE(core::adaptDrawingShare(6, 0, 0.0, target, 10.0, 1) == 1);
  }
}

SCENARIO(
    "The drawing adds threads on top of the budget only where that measured faster, within the processors",
    "[threads]") {
  THEN("under the automatic count the drawing may add its whole share on top, past the processors too") {
    // the user, 2026-12-21: "we can make a reasonable effort to leave some for other programs, but no
    // guarantees. we take priority." The trial below still decides whether adding is faster.
    REQUIRE(core::maxDrawingAdd(6, true) == 2);  // this Mac: auto 6 of 8
    REQUIRE(core::maxDrawingAdd(9, true) == 4);  // the PC: auto 9 of 12
    REQUIRE(core::maxDrawingAdd(3, true) == 1);  // a 4-thread machine
    REQUIRE(core::maxDrawingAdd(8, true) == 3);  // 8 of 8: past the processors
    REQUIRE(core::maxDrawingAdd(6, false) == 0); // --threads, EMFDTD_THREADS, the setting or a lock grant
  }
  THEN("a CPU-lock grant forbids adding only when it is a shared slot, smaller than the performance cores") {
    // scripts/with_cpu_lock.sh exports the grant for every job; a job without -c holds the whole machine
    REQUIRE(core::grantAllowsAdding(0, 6));       // no lock
    REQUIRE(core::grantAllowsAdding(6, 6));       // the lock, exclusive
    REQUIRE_FALSE(core::grantAllowsAdding(3, 6)); // -c 3: sharing with another job
  }
  THEN("a share is reserved from the solve only for what the room cannot hold") {
    REQUIRE(core::drawingReserve(core::DrawMode::Add, 2, 2) == 0);
    REQUIRE(core::drawingReserve(core::DrawMode::Add, 3, 2) == 1);
    REQUIRE(core::drawingReserve(core::DrawMode::Take, 2, 2) == 2);
  }
  // The solve's speed in three arms one after another: take, add, take (Mcells/s from 2026-12-21's tables).
  THEN("adding wins where it was faster by more than 3 %: the PC at a budget of 9, this Mac at 6 + 2") {
    REQUIRE(core::pickDrawMode(57, 70, 57) == core::DrawMode::Add);
    REQUIRE(core::pickDrawMode(259, 287, 260) == core::DrawMode::Add);
  }
  THEN("taking stays where adding was no faster than the margin: this Mac at 6 + 1 against 5 + 1") {
    REQUIRE(core::pickDrawMode(296, 302, 297) == core::DrawMode::Take);
  }
  THEN("taking stays when the two take arms disagree by more than 10 % (something else changed)") {
    REQUIRE(core::pickDrawMode(296, 330, 250) == core::DrawMode::Take);
  }
  THEN("taking stays without a reading") {
    REQUIRE(core::pickDrawMode(0, 300, 0) == core::DrawMode::Take);
  }
}

SCENARIO("A solve's threads can leave out a share the window reserves and changes while it runs",
         "[threads]") {
  GIVEN("a budget of 6 and a reserve that another thread may move, followed on this thread") {
    KeepChoice keep;
    core::setThreadChoice({6, "auto", true});
    std::atomic<int> reserved{4};
    std::set<std::thread::id> atTwo, atFour;
    std::mutex mu; // guards the two sets: the test's own bookkeeping
    const std::string logical = std::to_string(core::cpuCores().logical);
    {
      core::ScopedThreadLimit limit(reserved);
      core::parallelFor(64, 1, [&](std::size_t, std::size_t) {
        std::lock_guard<std::mutex> lock(mu);
        atTwo.insert(std::this_thread::get_id());
      });
      reserved = 2;
      core::parallelFor(64, 1, [&](std::size_t, std::size_t) {
        std::lock_guard<std::mutex> lock(mu);
        atFour.insert(std::this_thread::get_id());
      });
      const std::string varied = core::threadBudgetText();
      THEN("each call uses the budget minus the reserve at its start; the summary gives the range") {
        REQUIRE(atTwo.size() <= 2);
        REQUIRE(atFour.size() <= 4);
        REQUIRE(varied == "2 to 4 of " + logical +
                              " (auto; the CPU drawing borrowed up to 4 while it drew the 3D view)");
      }
    }
    THEN("calls with nothing reserved count too: the summary shows the whole budget in the range") {
      std::atomic<int> moving{0};
      core::ScopedThreadLimit limit(moving);
      core::parallelFor(8, 1, [](std::size_t, std::size_t) {});
      moving = 2;
      core::parallelFor(8, 1, [](std::size_t, std::size_t) {});
      REQUIRE(core::threadBudgetText() ==
              "4 to 6 of " + logical + " (auto; the CPU drawing borrowed up to 2 while it drew the 3D view)");
    }
    THEN("a reserve that stayed 0 reads as no split") {
      std::atomic<int> none{0};
      core::ScopedThreadLimit limit(none);
      core::parallelFor(8, 1, [](std::size_t, std::size_t) {});
      REQUIRE(core::threadBudgetText() == "6 of " + logical + " (auto)");
    }
    THEN("threads the drawing added on top of the budget are named too") {
      std::atomic<int> none{0};
      core::ScopedThreadLimit limit(none);
      core::resetDrawingAdded();
      core::noteDrawingAdded(2);
      core::parallelFor(8, 1, [](std::size_t, std::size_t) {});
      REQUIRE(core::threadBudgetText() ==
              "6 of " + logical + " (auto; the CPU drawing added up to 2 more while it drew the 3D view)");
      core::resetDrawingAdded();
    }
    THEN("a reserve that never changed reads as before") {
      std::atomic<int> fixed{2};
      core::ScopedThreadLimit limit(fixed);
      core::parallelFor(8, 1, [](std::size_t, std::size_t) {});
      REQUIRE(core::threadBudgetText() == "4 of " + logical + " (auto; the CPU drawing has 2)");
    }
    THEN("a budget changed in Settings while the reserve stands is followed at the next call") {
      std::atomic<int> two{2};
      core::ScopedThreadLimit limit(two);
      std::set<std::thread::id> used;
      core::setThreadChoice({3, "setting cpu_threads", false}); // the window's Settings, mid-run
      core::parallelFor(64, 1, [&](std::size_t, std::size_t) {
        std::lock_guard<std::mutex> lock(mu);
        used.insert(std::this_thread::get_id());
      });
      REQUIRE(used.size() <= 1); // 3 - 2: an absolute limit of 4 would have kept 4
    }
  }
}

SCENARIO("A CPU solve whose thread limit changes between advances gives the serial run's results",
         "[threads]") {
  GIVEN("the checkpoint scenarios' board and a reserve that cycles through 0 to 4 as the run goes") {
    const auto model = checkpoint_test::loadModel();
    KeepChoice keep;
    core::setThreadChoice({1, "flag", false});
    const auto serial = sim::runOnePort(model, checkpoint_test::options(), sim::makeCpuEngine);
    core::setThreadChoice({std::max(5, core::cpuCores().logical), "flag", false});
    std::atomic<int> reserved{0};
    int changes = 0;
    sim::RunOptions opt = checkpoint_test::options();
    opt.onProgress =
        [&](const sim::RunResult&) {            // on the solve thread, between advances; the window moves it
          reserved = (reserved.load() + 1) % 5; // from the UI thread, also between parallelFor calls
          ++changes;
        };
    core::ScopedThreadLimit limit(reserved);
    const auto r = sim::runOnePort(model, opt, sim::makeCpuEngine);
    THEN("the port voltage and S11 equal the serial run's bit for bit") {
      REQUIRE(changes > 5);
      REQUIRE(checkpoint_test::same(r.portVoltage, serial.portVoltage));
      REQUIRE(r.s.s11.size() == serial.s.s11.size());
      for (std::size_t i = 0; i < r.s.s11.size(); ++i)
        REQUIRE(r.s.s11[i] == serial.s.s11[i]);
    }
  }
}

SCENARIO("The CPU solver gives the same fields, port voltage and S11 at any thread count", "[threads]") {
  GIVEN("the checkpoint scenarios' board: a port, a lumped load and CPML, 640 steps") {
    const auto model = checkpoint_test::loadModel();
    KeepChoice keep;
    auto runAt = [&](int threads, std::vector<float>& ez, std::vector<float>& hx) {
      core::setThreadChoice({threads, "flag", false});
      sim::RunOptions opt = checkpoint_test::options();
      opt.onFinish = [&](sim::Engine& e) {
        const auto fe = e.field(fdtd::Kind::E, fdtd::Z);
        ez.assign(fe.begin(), fe.end());
        const auto fh = e.field(fdtd::Kind::H, fdtd::X);
        hx.assign(fh.begin(), fh.end());
      };
      return sim::runOnePort(model, opt, sim::makeCpuEngine);
    };
    std::vector<float> ez1, hx1;
    const auto serial = runAt(1, ez1, hx1);
    THEN("at every thread count Ez, Hx, the port voltage and S11 equal the serial run's bit for bit") {
      for (const int threads : threadCounts()) {
        INFO("threads " << threads);
        std::vector<float> ez, hx;
        const auto r = runAt(threads, ez, hx);
        REQUIRE(ez.size() == ez1.size());
        REQUIRE(std::memcmp(ez.data(), ez1.data(), ez.size() * sizeof(float)) == 0);
        REQUIRE(hx.size() == hx1.size());
        REQUIRE(std::memcmp(hx.data(), hx1.data(), hx.size() * sizeof(float)) == 0);
        REQUIRE(checkpoint_test::same(r.portVoltage, serial.portVoltage));
        REQUIRE(r.s.s11.size() == serial.s.s11.size());
        for (std::size_t i = 0; i < r.s.s11.size(); ++i)
          REQUIRE(r.s.s11[i] == serial.s.s11[i]);
      }
    }
  }
}

SCENARIO("The update coefficients are the same bytes at any thread count", "[threads]") {
  GIVEN("the checkpoint scenarios' board (dielectric, PEC edges, a port, a lumped load, CPML)") {
    // The coefficient pass runs over z planes in parallel (the efficiency audit's finding 6); every plane
    // writes only its own edges, so the arrays may not depend on the thread count.
    const auto model = checkpoint_test::loadModel();
    KeepChoice keep;
    // ca and cb of the three components, built at `threads` (the build is lazy: the first ca() runs it).
    auto coefficientsAt = [&](int threads) {
      core::setThreadChoice({threads, "flag", false});
      fdtd::Solver<float> s = sim::buildSolver(model, checkpoint_test::options(), [](double) { return 0.0; });
      std::vector<std::vector<float>> out;
      for (const fdtd::Axis a : {fdtd::X, fdtd::Y, fdtd::Z}) {
        out.emplace_back(s.ca(a).begin(), s.ca(a).end());
        out.emplace_back(s.cb(a).begin(), s.cb(a).end());
      }
      return out;
    };
    const auto serial = coefficientsAt(1);
    THEN("at 2, 3, 9 threads and the process budget ca and cb equal the serial build's byte for byte") {
      REQUIRE(serial[0].size() == model.grid.nodeCount());
      for (const int threads : {2, 3, 9, keep.saved.threads}) { // the budget from before this scenario set 1
        INFO("threads " << threads);
        const auto c = coefficientsAt(threads);
        REQUIRE(c.size() == serial.size());
        for (std::size_t n = 0; n < c.size(); ++n) {
          REQUIRE(c[n].size() == serial[n].size());
          REQUIRE(std::memcmp(c[n].data(), serial[n].data(), c[n].size() * sizeof(float)) == 0);
        }
      }
    }
  }
}

SCENARIO("A run checkpointed at one thread count and resumed at another equals the run left alone",
         "[threads][checkpoint]") {
  GIVEN("the checkpoint scenarios' board, checkpointed at step 320 while running on 1 thread") {
    const auto model = checkpoint_test::loadModel();
    KeepChoice keep;
    core::setThreadChoice({1, "flag", false});
    sim::RunOptions opt = checkpoint_test::options();
    sim::Checkpoint saved;
    std::vector<float> ezWhole;
    opt.onFinish = [&](sim::Engine& e) {
      const auto f = e.field(fdtd::Kind::E, fdtd::Z);
      ezWhole.assign(f.begin(), f.end());
    };
    opt.checkpointDue = [](std::size_t steps) { return steps == 320; };
    opt.onCheckpoint = [&](const sim::Checkpoint& cp) { saved = cp.inMemory(); };
    const auto whole = sim::runOnePort(model, opt, sim::makeCpuEngine);
    REQUIRE(saved.steps == 320);
    WHEN("it is resumed on 3 threads (the thread count is not part of the checkpoint's run hash)") {
      core::setThreadChoice({3, "flag", false});
      sim::RunOptions again = checkpoint_test::options();
      std::vector<float> ezResumed;
      again.onFinish = [&](sim::Engine& e) {
        const auto f = e.field(fdtd::Kind::E, fdtd::Z);
        ezResumed.assign(f.begin(), f.end());
      };
      again.resume = &saved;
      const auto resumed = sim::runOnePort(model, again, sim::makeCpuEngine);
      THEN(
          "the resume is accepted and Ez, the port voltage and S11 equal the uninterrupted run bit for bit") {
        REQUIRE(resumed.resumedFromStep == 320);
        REQUIRE(ezResumed.size() == ezWhole.size());
        REQUIRE(std::memcmp(ezResumed.data(), ezWhole.data(), ezWhole.size() * sizeof(float)) == 0);
        REQUIRE(checkpoint_test::same(resumed.portVoltage, whole.portVoltage));
        REQUIRE(resumed.s.s11.size() == whole.s.s11.size());
        for (std::size_t i = 0; i < whole.s.s11.size(); ++i)
          REQUIRE(resumed.s.s11[i] == whole.s.s11[i]);
      }
    }
  }
}
