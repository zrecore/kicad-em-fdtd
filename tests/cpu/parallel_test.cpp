// Scenarios for core::parallelFor and the thread budget (src/core/parallel.hpp): every index runs exactly
// once in fixed chunks, results never depend on the thread count, concurrent and nested callers are safe, and
// the thread count follows flag > EMFDTD_THREADS > setting > auto. Tagged [threads]: the ThreadSanitizer job
// runs them.
#include <algorithm>
#include <atomic>
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>
#include <cstring>
#include <mutex>
#include <numeric>
#include <set>
#include <stdexcept>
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
