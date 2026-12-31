// The TinyGPU helper's watchdog (docs/PLAN.md, "TinyGPU back end", "Helper watchdog"), end to end through
// emfdtd's side: when emfdtd dies a healthy helper exits by itself (idle, or after the kernel in flight) and
// the watcher SIGKILLs only a helper still running after its grace (a hung one), the request deadline
// ends a hung helper while emfdtd lives, and neither touches what already worked (a helper dying by itself, a
// group SIGTERM's checkpoint). The hang is the helper's test hook (EMFDTD_TINYGPU_TEST_HOOK with
// EMFDTD_TINYGPU_TESTING=1), which blocks holding the GIL in the middle of a STEP, after its kernels are
// queued. "emfdtd" is tinygpu_watchdog_driver, a small program that drives a TinyGpuEngine as emfdtd does and
// can be killed without killing the test. Tag [watchdog]; its own ctest entries (tg_ref_watchdog,
// tg_card_watchdog) so a killed helper never runs between the bit-identical scenarios. Every scenario ends by
// starting a fresh engine that steps: on the card, that proves the card was given back usable.
#include <algorithm>
#include <array>
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <poll.h>
#include <spawn.h>
#include <string>
#include <sys/event.h>
#include <sys/file.h>
#include <sys/wait.h>
#include <unistd.h>
#include <vector>

#include "core/bytes.hpp"
#include "fdtd_tg/tinygpu_engine.hpp"
#include "tinygpu_test_support.hpp"

extern char** environ;

namespace {

using Clock = std::chrono::steady_clock;

// Seconds since `t0`.
double since(Clock::time_point t0) {
  return std::chrono::duration<double>(Clock::now() - t0).count();
}

// Prints one measured time on stderr (kept in the test log for docs/PLAN.md's record).
void measured(const char* what, double seconds) {
  std::fprintf(stderr, "[watchdog-measure] %s: %.3f s\n", what, seconds);
}

// Sets environment variables for the scope's lifetime (the helper inherits them through emfdtd's
// helperEnvironment, which forwards the test hook's two variables), and removes them after.
struct ScopedEnv {
  std::vector<std::string> names;
  // Sets each (name, value).
  explicit ScopedEnv(std::initializer_list<std::pair<const char*, const char*>> vars) {
    for (const auto& [name, value] : vars) {
      setenv(name, value, 1);
      names.emplace_back(name);
    }
  }
  // Removes them.
  ~ScopedEnv() {
    for (const auto& n : names)
      unsetenv(n.c_str());
  }
  ScopedEnv(const ScopedEnv&) = delete;
  ScopedEnv& operator=(const ScopedEnv&) = delete;
};

// A running tinygpu_watchdog_driver: its pid (also its process group: it leads its own, as emfdtd under a
// terminal does) and the read end of the pipe that has its stdout and stderr (and so the helper's).
struct Driver {
  pid_t pid = -1;
  int out = -1;
  std::string text; // everything read from the pipe so far
  // Kills and reaps the driver if a THEN failed while it ran; closes the pipe.
  ~Driver() {
    if (pid > 0) {
      kill(pid, SIGKILL);
      waitpid(pid, nullptr, 0);
    }
    if (out >= 0)
      close(out);
  }
};

// Starts the driver in `mode` on the device `cfg` names, with `extra` added to the environment; `state` is
// the term mode's file. Throws std::runtime_error if it cannot start.
std::unique_ptr<Driver> startDriver(const fdtd_tg::HelperConfig& cfg, const std::string& mode,
                                    const std::vector<std::string>& extra, const std::string& state = {}) {
  int p[2];
  if (pipe(p) != 0)
    throw std::runtime_error("pipe");
  std::vector<std::string> args{FDTD_TG_WATCHDOG_DRIVER,
                                "--python",
                                cfg.python,
                                "--package",
                                cfg.package.string(),
                                "--cache",
                                cfg.cache.string(),
                                "--backend",
                                cfg.backend,
                                "--mode",
                                mode};
  if (!state.empty()) {
    args.emplace_back("--state");
    args.push_back(state);
  }
  args.emplace_back("--grace");
  args.push_back(std::to_string(cfg.orphanGraceSeconds));
  std::vector<std::string> env;
  for (char** e = environ; *e; ++e)
    env.emplace_back(*e);
  env.insert(env.end(), extra.begin(), extra.end());
  std::vector<char*> av, ev;
  for (auto& a : args)
    av.push_back(a.data());
  av.push_back(nullptr);
  for (auto& e : env)
    ev.push_back(e.data());
  ev.push_back(nullptr);
  posix_spawn_file_actions_t fa;
  posix_spawnattr_t attr;
  posix_spawn_file_actions_init(&fa);
  posix_spawnattr_init(&attr);
  posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETPGROUP | POSIX_SPAWN_CLOEXEC_DEFAULT);
  posix_spawnattr_setpgroup(&attr, 0);
  posix_spawn_file_actions_addopen(&fa, 0, "/dev/null", O_RDONLY, 0);
  posix_spawn_file_actions_adddup2(&fa, p[1], 1);
  posix_spawn_file_actions_adddup2(&fa, p[1], 2);
  auto d = std::make_unique<Driver>();
  const int rc = posix_spawn(&d->pid, av[0], &fa, &attr, av.data(), ev.data());
  posix_spawn_file_actions_destroy(&fa);
  posix_spawnattr_destroy(&attr);
  close(p[1]);
  d->out = p[0];
  if (rc != 0)
    throw std::runtime_error(std::string("cannot start the driver: ") + std::strerror(rc));
  return d;
}

// Reads the driver's output until it contains `needle`; false after `seconds` or at end of file.
bool readUntil(Driver& d, const std::string& needle, double seconds) {
  const auto t0 = Clock::now();
  char buf[4096];
  while (d.text.find(needle) == std::string::npos) {
    const double left = seconds - since(t0);
    if (left <= 0)
      return false;
    pollfd p{d.out, POLLIN, 0};
    if (poll(&p, 1, static_cast<int>(left * 1000) + 1) <= 0)
      continue;
    const ssize_t n = read(d.out, buf, sizeof buf);
    if (n <= 0)
      return false;
    d.text.append(buf, static_cast<std::size_t>(n));
  }
  return true;
}

// Reads the driver's output to end of file (every writer gone: the driver, the helper and its watcher); false
// after `seconds`.
bool readToEnd(Driver& d, double seconds) {
  const auto t0 = Clock::now();
  char buf[4096];
  for (;;) {
    const double left = seconds - since(t0);
    if (left <= 0)
      return false;
    pollfd p{d.out, POLLIN, 0};
    if (poll(&p, 1, static_cast<int>(left * 1000) + 1) <= 0)
      continue;
    const ssize_t n = read(d.out, buf, sizeof buf);
    if (n <= 0)
      return n == 0;
    d.text.append(buf, static_cast<std::size_t>(n));
  }
}

// The helper's and the watcher's pids from the driver's "helper <pid> watcher <pid>" line ({-1, -1} if
// absent).
std::pair<int, int> pidsOf(const Driver& d) {
  int helper = -1, watcher = -1;
  const auto at = d.text.find("helper ");
  if (at != std::string::npos)
    std::sscanf(d.text.c_str() + at, "helper %d watcher %d", &helper, &watcher);
  return {helper, watcher};
}

// Seconds from now until every process in `pids` has exited (kqueue's exit notes: no polling; a process
// already gone counts at once), or -1 after `limit` seconds. Not our children: the system reaps them.
double secondsUntilExit(const std::vector<int>& pids, double limit) {
  const auto t0 = Clock::now();
  const int kq = kqueue();
  REQUIRE(kq >= 0);
  int waiting = 0;
  for (int pid : pids) {
    struct kevent change;
    EV_SET(&change, pid, EVFILT_PROC, EV_ADD | EV_ONESHOT, NOTE_EXIT, 0, nullptr);
    if (kevent(kq, &change, 1, nullptr, 0, nullptr) == 0)
      ++waiting; // ESRCH: already gone
  }
  while (waiting > 0) {
    const double left = limit - since(t0);
    if (left <= 0) {
      close(kq);
      return -1;
    }
    const auto whole = static_cast<long>(left);
    const timespec ts{whole, static_cast<long>((left - static_cast<double>(whole)) * 1e9)};
    struct kevent ev;
    const int n = kevent(kq, nullptr, 0, &ev, 1, &ts);
    if (n > 0)
      --waiting;
  }
  close(kq);
  return since(t0);
}

// Whether the TinyGPU lock file is free right now (a non-blocking flock succeeds; given back at once).
bool lockIsFree() {
  const int fd = open(fdtd_tg::tinygpuLockPath().c_str(), O_RDWR | O_CREAT | O_CLOEXEC, 0644);
  REQUIRE(fd >= 0);
  const bool free = flock(fd, LOCK_EX | LOCK_NB) == 0;
  if (free)
    flock(fd, LOCK_UN);
  close(fd);
  return free;
}

// A fresh engine on the watchdog board runs 64 steps and its fields stay finite: the "next run" of the
// scenarios (on the card it boots the GSP again, so it proves the card was given back usable). A next run is
// a new emfdtd process, so this process's memory of the failed close is forgotten first (emfdtd itself
// refuses a second open after one: fdtd_tg::forgetFailedCloseForTests).
void freshRunSucceeds(const fdtd_tg::HelperConfig& cfg) {
  fdtd_tg::forgetFailedCloseForTests();
  const auto t0 = Clock::now();
  auto board = tg_test::watchdogBoard();
  fdtd_tg::TinyGpuEngine eng(cfg, *board);
  eng.advance(64);
  REQUIRE(eng.edgeVoltage(0).size() == 64);
  for (double v : eng.edgeVoltage(0))
    REQUIRE(std::isfinite(v));
  measured("a fresh run (start the helper, 64 steps)", since(t0));
}

const std::vector<std::string> kHangThirdStep{"EMFDTD_TINYGPU_TEST_HOOK=hang:STEP:3",
                                              "EMFDTD_TINYGPU_TESTING=1"};

} // namespace

SCENARIO("A helper hung holding the GIL is SIGKILLed only after the watcher's grace when emfdtd is "
         "SIGKILLed, and the next run starts",
         "[tinygpu][watchdog]") {
  GIVEN("emfdtd stepping on a helper whose third STEP hangs mid-kernel holding the GIL; a 2 s grace") {
    auto cfg = tg_test::testConfig();
    cfg.orphanGraceSeconds = 2; // the default 30 s would only make the scenario slow
    auto d = startDriver(cfg, "run", kHangThirdStep);
    REQUIRE(readUntil(*d, "test hook: hanging in STEP 3", 180));
    const auto [helper, watcher] = pidsOf(*d);
    REQUIRE(helper > 0);
    REQUIRE(watcher > 0);
    WHEN("emfdtd is SIGKILLed") {
      const auto t0 = Clock::now();
      kill(d->pid, SIGKILL);
      waitpid(d->pid, nullptr, 0);
      d->pid = -1;
      const double gone = secondsUntilExit({helper, watcher}, 2.0 + 5.0);
      const bool ended = readToEnd(*d, 5.0); // the watcher's message (they wrote to emfdtd's pipe)
      // one chain of sections (each nested in the last), so the GIVEN runs once: on the card each run boots
      // it
      THEN("the helper and its watcher are gone after the 2 s grace and within 5 s of it, the watcher "
           "saying it killed the helper") {
        measured("SIGKILL of emfdtd to hung helper and watcher gone (2 s grace)", gone);
        INFO("output: " << d->text);
        REQUIRE(gone >= 1.9);
        REQUIRE(ended);
        REQUIRE_THAT(d->text, Catch::Matchers::ContainsSubstring("still runs after 2 s: killing it"));
        AND_THEN("on the card, emfdtd's TinyGPU lock is free by then (the reference device takes none)") {
          if (cfg.backend == "tinygpu") {
            REQUIRE(lockIsFree());
            measured("SIGKILL of emfdtd to the TinyGPU lock free (2 s grace)", since(t0));
            REQUIRE(since(t0) < 2.0 + 5.0);
          }
          AND_THEN("an immediate second run succeeds") {
            freshRunSucceeds(cfg);
          }
        }
      }
    }
  }
}

SCENARIO("An idle helper whose emfdtd is SIGKILLed exits by itself within 5 s, not killed",
         "[tinygpu][watchdog]") {
  GIVEN("emfdtd idle after its first chunk, its helper waiting for a request; the default 30 s grace") {
    const auto cfg = tg_test::testConfig();
    auto d = startDriver(cfg, "idle", {});
    REQUIRE(readUntil(*d, "stepping", 180));
    const auto [helper, watcher] = pidsOf(*d);
    REQUIRE(helper > 0);
    REQUIRE(watcher > 0);
    WHEN("emfdtd is SIGKILLed") {
      kill(d->pid, SIGKILL);
      waitpid(d->pid, nullptr, 0);
      d->pid = -1;
      const double gone = secondsUntilExit({helper, watcher}, 5.0);
      const bool ended = readToEnd(*d, 5.0);
      THEN("the helper and its watcher are gone within 5 s, the watcher saying the helper exited by itself, "
           "and the next run succeeds") {
        measured("SIGKILL of emfdtd to idle helper and watcher gone", gone);
        INFO("output: " << d->text);
        REQUIRE(gone >= 0);
        REQUIRE(ended);
        REQUIRE_THAT(d->text, Catch::Matchers::ContainsSubstring("exited by itself"));
        REQUIRE_THAT(d->text, !Catch::Matchers::ContainsSubstring("killing it"));
        AND_THEN("the next run succeeds") {
          freshRunSucceeds(cfg);
        }
      }
    }
  }
}

SCENARIO("A helper with a long kernel in flight when emfdtd is SIGKILLed finishes it and exits by itself, "
         "not killed",
         "[tinygpu][watchdog]") {
  GIVEN("emfdtd stepping on a helper whose third STEP takes 3 s mid-kernel, holding the GIL; the default "
        "30 s grace") {
    const auto cfg = tg_test::testConfig();
    auto d = startDriver(cfg, "run", {"EMFDTD_TINYGPU_TEST_HOOK=slow:STEP:3", "EMFDTD_TINYGPU_TESTING=1"});
    REQUIRE(readUntil(*d, "test hook: slow STEP 3", 180));
    const auto [helper, watcher] = pidsOf(*d);
    REQUIRE(helper > 0);
    REQUIRE(watcher > 0);
    WHEN("emfdtd is SIGKILLed during that STEP") {
      kill(d->pid, SIGKILL);
      waitpid(d->pid, nullptr, 0);
      d->pid = -1;
      const double gone = secondsUntilExit({helper, watcher}, 10.0);
      const bool ended = readToEnd(*d, 5.0);
      THEN("the helper finishes the STEP and exits by itself within 10 s (3 s of kernel plus its exit), the "
           "watcher saying so") {
        measured("SIGKILL of emfdtd mid-kernel (3 s) to helper and watcher gone", gone);
        INFO("output: " << d->text);
        REQUIRE(gone >= 0);
        REQUIRE(ended);
        REQUIRE_THAT(d->text, Catch::Matchers::ContainsSubstring("exited by itself"));
        REQUIRE_THAT(d->text, !Catch::Matchers::ContainsSubstring("killing it"));
        AND_THEN("the next run succeeds") {
          freshRunSucceeds(cfg);
        }
      }
    }
  }
}

SCENARIO("A helper hung holding the GIL with a 2 s deadline fails the run within 10 s, naming the deadline",
         "[tinygpu][watchdog]") {
  GIVEN("a TinyGPU engine whose second STEP hangs mid-kernel and whose step deadline is 2 s") {
    auto cfg = tg_test::testConfig();
    cfg.stepDeadlineFloorSeconds = 2;
    const ScopedEnv env{{"EMFDTD_TINYGPU_TEST_HOOK", "hang:STEP:2"}, {"EMFDTD_TINYGPU_TESTING", "1"}};
    auto board = tg_test::watchdogBoard();
    auto eng = std::make_unique<fdtd_tg::TinyGpuEngine>(cfg, *board);
    eng->advance(8);
    REQUIRE(eng->stepDeadline(8) == 2.0); // the floor: 8 small steps take milliseconds
    WHEN("the engine advances into the hung STEP") {
      const auto t0 = Clock::now();
      std::string message;
      try {
        eng->advance(8);
      } catch (const fdtd_tg::HelperError& e) {
        message = e.what();
      }
      const double took = since(t0);
      eng.reset();
      THEN("it fails within 10 s, and the error names the STEP and its deadline") {
        measured("hung STEP with a 2 s deadline to the engine's error", took);
        INFO("message: " << message);
        REQUIRE(took < 10.0);
        REQUIRE(took >= 1.75);
        REQUIRE_THAT(message, Catch::Matchers::ContainsSubstring("STEP passed its 2 s deadline"));
        AND_THEN("the next run succeeds") {
          freshRunSucceeds(cfg);
        }
      }
    }
  }
}

SCENARIO("A helper that dies by itself fails the run at once: its watcher holds no pipe open",
         "[tinygpu][watchdog]") {
  GIVEN("a TinyGPU engine whose helper SIGKILLs itself in its second STEP") {
    const auto cfg = tg_test::testConfig();
    const ScopedEnv env{{"EMFDTD_TINYGPU_TEST_HOOK", "crash:STEP:2"}, {"EMFDTD_TINYGPU_TESTING", "1"}};
    auto board = tg_test::watchdogBoard();
    auto eng = std::make_unique<fdtd_tg::TinyGpuEngine>(cfg, *board);
    eng->advance(8);
    WHEN("the engine advances into that STEP") {
      const auto t0 = Clock::now();
      std::string message;
      try {
        eng->advance(8);
      } catch (const fdtd_tg::HelperError& e) {
        message = e.what();
      }
      const double took = since(t0);
      eng.reset();
      THEN("the error comes within 1 s and says the helper exited") {
        measured("helper dying by itself to the engine's error", took);
        INFO("message: " << message);
        REQUIRE(took < 1.0);
        REQUIRE_THAT(message, Catch::Matchers::ContainsSubstring("the TinyGPU helper exited"));
        AND_THEN("the next run succeeds") {
          freshRunSucceeds(cfg);
        }
      }
    }
  }
}

SCENARIO("A SIGTERM to emfdtd's process group pauses the run with a checkpoint that resumes bit for bit",
         "[tinygpu][watchdog]") {
  GIVEN("emfdtd stepping in a process group of its own (its helper and watcher are in the helper's group)") {
    const auto cfg = tg_test::testConfig();
    const auto dir = std::filesystem::path(FDTD_TEST_TMP) / "tinygpu_watchdog";
    std::filesystem::create_directories(dir);
    const auto state = (dir / "group_term.state").string();
    std::filesystem::remove(state);
    auto d = startDriver(cfg, "term", {}, state);
    REQUIRE(readUntil(*d, "stepping", 180));
    WHEN("its process group gets SIGTERM") {
      const auto t0 = Clock::now();
      REQUIRE(killpg(d->pid, SIGTERM) == 0);
      int status = 0;
      // the driver saves through its helper and quits it (on the card the GSP unload takes seconds): bounded
      // by ctest's TIMEOUT, not waited for here with a clock
      REQUIRE(waitpid(d->pid, &status, 0) == d->pid);
      d->pid = -1;
      measured("group SIGTERM to emfdtd's exit (save, quit)", since(t0));
      REQUIRE(readUntil(*d, "saved ", 1));
      long long savedSteps = 0;
      std::sscanf(d->text.c_str() + d->text.find("saved "), "saved %lld", &savedSteps);
      THEN("emfdtd exits 75 having saved its state") {
        REQUIRE(WIFEXITED(status));
        REQUIRE(WEXITSTATUS(status) == 75);
        REQUIRE(savedSteps > 0);
        AND_THEN("the state resumed and run 40 more steps equals an uninterrupted run, bit for bit") {
          std::ifstream in(state, std::ios::binary);
          const std::vector<std::uint8_t> bytes{std::istreambuf_iterator<char>(in),
                                                std::istreambuf_iterator<char>()};
          REQUIRE(!bytes.empty());
          std::array<std::vector<float>, 6> resumed;
          std::vector<double> resumedV;
          { // one engine at a time: on the card each holds it
            auto board = tg_test::watchdogBoard();
            fdtd_tg::TinyGpuEngine eng(cfg, *board);
            core::ByteReader r(bytes);
            eng.restoreState(r);
            eng.advance(40);
            for (int c = 0; c < 6; ++c) {
              const auto f = eng.field(c < 3 ? fdtd::Kind::E : fdtd::Kind::H, static_cast<fdtd::Axis>(c % 3));
              resumed[c].assign(f.begin(), f.end());
            }
            resumedV = eng.edgeVoltage(0);
          }
          auto board = tg_test::watchdogBoard();
          fdtd_tg::TinyGpuEngine eng(cfg, *board);
          eng.advance(static_cast<std::uint32_t>(savedSteps) + 40);
          for (int c = 0; c < 6; ++c) {
            const auto f = eng.field(c < 3 ? fdtd::Kind::E : fdtd::Kind::H, static_cast<fdtd::Axis>(c % 3));
            REQUIRE(std::equal(f.begin(), f.end(), resumed[c].begin(), resumed[c].end()));
          }
          REQUIRE(eng.edgeVoltage(0) == resumedV);
        }
      }
    }
  }
}
