#include "fdtd_tg/helper_process.hpp"

#include <algorithm>
#include <atomic>
#include <cctype>
#include <cerrno>
#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <fstream>
#include <mutex>
#include <nlohmann/json.hpp>
#include <poll.h>
#include <spawn.h>
#include <string_view>
#include <sys/event.h>
#include <sys/file.h>
#include <sys/wait.h>
#include <unistd.h>

#include "app/card_guard.hpp"
#include "app/paths.hpp"
#include "core/resources.hpp"
#include "fdtd_tg/protocol.hpp"

extern char** environ;

namespace fdtd_tg {
namespace {

// Whether this process has an eGPU helper (see the constructor).
std::atomic<bool> gEgpuHelperInProcess{false};

// Why a helper's close of an open card failed earlier in this process (no clean QUIT, or an exit other than
// 0, e.g. 71 for a close the helper could not confirm); empty when none did. Once set, no later helper opens
// a card in this process (the constructor refuses): a far-field run's second engine would otherwise reopen a
// card whose close was not confirmed (the second review of 2026-12-31, finding 2; fail closed). Guarded by
// gFailedCloseMutex.
std::mutex gFailedCloseMutex;
std::string gFailedClose;

// gFailedClose, read under its mutex.
std::string failedCloseInProcess() {
  const std::lock_guard<std::mutex> lock(gFailedCloseMutex);
  return gFailedClose;
}

// Records the first failed close of this process (`why`); later ones keep the first reason.
void recordFailedClose(const std::string& why) {
  const std::lock_guard<std::mutex> lock(gFailedCloseMutex);
  if (gFailedClose.empty())
    gFailedClose = why;
}

// What a helper's end says, from its wait status (-1: never reaped): "its helper exited with status 71",
// "its helper was killed by signal 9" or "its helper did not quit cleanly".
std::string describeHelperEnd(int status) {
  if (status >= 0 && WIFEXITED(status))
    return "its helper exited with status " + std::to_string(WEXITSTATUS(status));
  if (status >= 0 && WIFSIGNALED(status))
    return "its helper was killed by signal " + std::to_string(WTERMSIG(status));
  return "its helper did not quit cleanly";
}

// This user's temporary folder as macOS gives it (confstr), whatever TMPDIR the caller has: every helper then
// shares tinygrad's lock file and TinyGPU socket (both live in TMPDIR) and our own lock.
std::string userTempDir() {
  char buf[1024];
  if (const std::size_t n = confstr(_CS_DARWIN_USER_TEMP_DIR, buf, sizeof buf); n > 0 && n <= sizeof buf)
    return {buf};
  const char* t = std::getenv("TMPDIR");
  return t && *t ? std::string(t) : std::string("/tmp/");
}

// The environment the helper runs in: only what it needs, pinned so a farm worker's scrubbed environment and
// a shell's give the same tinygrad caches, lock and socket (docs/PLAN.md, "TinyGPU back end", advisor change
// 6).
std::vector<std::string> helperEnvironment(const HelperConfig& c) {
  std::vector<std::string> env;
  auto keep = [&](const char* name) {
    if (const char* v = std::getenv(name))
      env.push_back(std::string(name) + "=" + v);
  };
  keep("HOME");
  keep("PATH");
  keep("XDG_CACHE_HOME");
  keep("EMFDTD_TINYGPU_CACHE");
  // The watchdog's test hook and the variable that permits it (the helper refuses the hook without it):
  // forwarded so the scenarios can arm it through emfdtd (docs/PLAN.md, "Helper watchdog").
  keep("EMFDTD_TINYGPU_TEST_HOOK");
  keep("EMFDTD_TINYGPU_TESTING");
  // the identity test hook (the reference device answers as another card), refused the same way without
  // EMFDTD_TINYGPU_TESTING
  keep("EMFDTD_TINYGPU_TEST_IDENTITY");
  // the card guard's fake sensor hook (the reference device reads a scripted page; tinygpu_helper/guard.py),
  // refused the same way without EMFDTD_TINYGPU_TESTING
  keep("EMFDTD_TINYGPU_TEST_SENSORS");
  // the helper's synced phase trace (a file to find where a host froze; docs/tinygpu.md, "Tracing a freeze")
  keep("EMFDTD_TINYGPU_TRACE");
  env.push_back("TMPDIR=" + userTempDir());
  env.push_back("PYTHONPATH=" + c.package.string());
  env.emplace_back("PYTHONUNBUFFERED=1");
  env.emplace_back("PYTHONNOUSERSITE=1");
  return env;
}

// A NUL-terminated pointer array over `v` (for posix_spawn).
std::vector<char*> cArray(std::vector<std::string>& v) {
  std::vector<char*> out;
  for (auto& s : v)
    out.push_back(s.data());
  out.push_back(nullptr);
  return out;
}

// Starts `argv` with the protocol pipes at fds 3 (requests) and 4 (replies) when given, stdin from /dev/null,
// stdout (where tinygrad and Docker print) onto our stderr or onto `stdoutFd`, and no other descriptor
// (POSIX_SPAWN_CLOEXEC_DEFAULT) but `lockFd` and `lifeFd` (each kept at its number when >= 0; both are above
// the fds the dup2s write), in a process group of its own.
// Returns the pid; throws HelperError.
// The own group: a signal to emfdtd's group (Ctrl-C, a supervisor's SIGTERM for a checkpoint) must reach
// emfdtd alone, which then saves through the helper and ends it; in emfdtd's group a group SIGTERM ended the
// helper first and the run failed without its checkpoint (2026-12-26, out/phase4/pgroup_test.py). A helper
// whose emfdtd dies outright still ends: its request pipe reaches end of file.
// The lock: the helper shares emfdtd's open TinyGPU lock file, and a flock belongs to the open file, so the
// lock stays held until both have closed it. Without that, a SIGKILLed emfdtd freed the lock while its
// orphaned helper still had the card (out/phase4/kill9_test.py), and the next run could collide with it.
int spawnHelper(std::vector<std::string> argv, std::vector<std::string> env, int requestFd, int replyFd,
                int stdoutFd, int lockFd = -1, int lifeFd = -1) {
  posix_spawn_file_actions_t fa;
  posix_spawnattr_t attr;
  posix_spawn_file_actions_init(&fa);
  posix_spawnattr_init(&attr);
  posix_spawnattr_setflags(&attr, POSIX_SPAWN_CLOEXEC_DEFAULT | POSIX_SPAWN_SETPGROUP);
  posix_spawnattr_setpgroup(&attr, 0); // 0: a new group led by the helper
  posix_spawn_file_actions_addopen(&fa, 0, "/dev/null", O_RDONLY, 0);
  posix_spawn_file_actions_adddup2(&fa, stdoutFd >= 0 ? stdoutFd : 2, 1);
  posix_spawn_file_actions_addinherit_np(&fa, 2);
  if (lockFd >= 0)
    posix_spawn_file_actions_addinherit_np(&fa, lockFd);
  if (lifeFd >= 0)
    posix_spawn_file_actions_addinherit_np(&fa, lifeFd);
  if (requestFd >= 0) {
    posix_spawn_file_actions_adddup2(&fa, requestFd, 3);
    posix_spawn_file_actions_adddup2(&fa, replyFd, 4);
  }
  auto av = cArray(argv), ev = cArray(env);
  pid_t pid = -1;
  const int rc = posix_spawn(&pid, av[0], &fa, &attr, av.data(), ev.data());
  posix_spawn_file_actions_destroy(&fa);
  posix_spawnattr_destroy(&attr);
  if (rc != 0)
    throw HelperError("cannot start the TinyGPU helper (" + argv[0] + "): " + std::strerror(rc));
  return pid;
}

// Little-endian u32 at `p`.
std::uint32_t getU32(const std::uint8_t* p) {
  std::uint32_t v;
  std::memcpy(&v, p, 4);
  return v;
}

} // namespace

// See the header.
std::string tinygpuLockPath() {
  return userTempDir() + "emfdtd_tinygpu.lock";
}

// See the header.
std::optional<HelperConfig> loadHelperConfig() {
  HelperConfig c;
  nlohmann::json file;
  const auto path = app::userConfigDir() / "tinygpu.json";
  if (std::ifstream in(path); in) {
    try {
      in >> file;
    } catch (const std::exception& e) {
      throw HelperError("cannot read " + path.string() + ": " + e.what());
    }
  }
  if (const char* py = std::getenv("EMFDTD_TINYGPU_PYTHON"); py && *py)
    c.python = py;
  else if (file.contains("python"))
    c.python = file["python"].get<std::string>();
  if (c.python.empty())
    return std::nullopt;
  if (const char* cache = std::getenv("EMFDTD_TINYGPU_CACHE"); cache && *cache)
    c.cache = cache;
  else if (file.contains("cache"))
    c.cache = file["cache"].get<std::string>();
  else if (const char* home = std::getenv("HOME"))
    c.cache = std::filesystem::path(home) / "Library" / "Caches" / "emfdtd" / "tinygpu";
  c.package = core::resourceDir("tinygpu", FDTD_TINYGPU_DIR);
  // the card guard's limits, read-only data like the others (lesson 55: never a bare FDTD_DATA_DIR)
  const auto choice = app::chooseGuardData(
      std::filesystem::path(core::resourceDir("data", FDTD_DATA_DIR)) / "card_guard.json",
      std::getenv(app::kGuardTestDataVar), std::getenv("EMFDTD_TINYGPU_TESTING"));
  c.guardData = choice.path;
  c.guardTestPath = choice.testPath;
  if (!choice.note.empty() && !choice.test) // a test file is named by the run itself (main.cpp)
    std::fprintf(stderr, "emfdtd: %s\n", choice.note.c_str());
  return c;
}

// See the header.
std::optional<sim::DeviceAlarm> decodeGuardWords(std::span<const std::uint8_t> bytes,
                                                 bool beforeOpenAllowed) {
  sim::DeviceAlarm untrusted; // words cut short or of another version: the readings cannot be trusted
  untrusted.stop = true;
  untrusted.rule = 4;
  if (bytes.size() < protocol::kGuardWordsBytes)
    return untrusted;
  std::uint32_t head[4];
  std::int32_t values[2];
  std::memcpy(head, bytes.data(), sizeof head);
  std::memcpy(values, bytes.data() + sizeof head, sizeof values);
  if (head[0] != protocol::kGuardWordsVersion)
    return untrusted;
  if (head[1] == 0) // all well: the only words that are not an alarm
    return std::nullopt;
  sim::DeviceAlarm a;
  a.stop = head[1] != 1; // fail closed: only a warning (1) lets the run go on; an unknown action stops it
  a.rule = static_cast<int>(head[2]);
  if (head[3] & 1u)
    a.wattsX10 = values[0];
  if (head[3] & 2u)
    a.degcX10 = values[1];
  a.temperatureOnly = (head[3] & 4u) != 0;
  if (beforeOpenAllowed) { // a refusal of HELLO or INIT only: a mid-run STOP is never a set-up question
    a.beforeOpen = (head[3] & 8u) != 0;
    a.pageHint = a.beforeOpen && (head[3] & 16u) != 0;
    a.fixData = a.beforeOpen && (head[3] & 32u) != 0;
    a.reinstall = a.beforeOpen && (head[3] & 64u) != 0;
    a.testDataFile = a.fixData && (head[3] & 128u) != 0;
  }
  return a;
}

// See the header.
std::optional<sim::DeviceAlarm> guardFromStepReply(std::span<const std::uint8_t> reply,
                                                   std::size_t portBytes) {
  if (reply.size() != portBytes + protocol::kGuardWordsBytes) {
    sim::DeviceAlarm a;
    a.stop = true;
    a.rule = 4;
    return a;
  }
  return decodeGuardWords(reply.subspan(portBytes));
}

// See the header.
SensorsReply parseSensorsReply(std::span<const std::uint8_t> reply, bool guarded) {
  SensorsReply out;
  try {
    const auto j = nlohmann::json::parse(reply.begin(), reply.end());
    for (const auto& line : j.value("lines", nlohmann::json::array()))
      if (line.is_string())
        out.lines.push_back(line.get<std::string>());
    if (const auto g = j.find("guard"); g != j.end()) { // a STOP the guard found after the last STEP
      sim::DeviceAlarm a;
      a.rule = 4;
      if (g->is_object()) {
        const auto action = g->value("action", 0);
        a.stop = action != 1; // fail closed, as on the STEP path
        a.rule = g->value("rule", 4);
        const auto flags = g->value("flags", 0u);
        if (g->contains("watts_x10") && (*g)["watts_x10"].is_number_integer())
          a.wattsX10 = (*g)["watts_x10"].get<int>();
        if (g->contains("degc_x10") && (*g)["degc_x10"].is_number_integer())
          a.degcX10 = (*g)["degc_x10"].get<int>();
        a.temperatureOnly = (flags & 4u) != 0;
      } else {
        a.stop = true;
      }
      out.alarm = a;
    }
  } catch (const std::exception& e) {
    out.lines.clear();
    out.problem = reply.empty() ? std::string("no reply") : e.what();
    if (guarded) {
      sim::DeviceAlarm a;
      a.stop = true;
      a.rule = 4;
      out.alarm = a;
    }
  }
  if (reply.empty() && out.problem.empty()) { // an empty reply is a failed request, never "all well"
    out.problem = "no reply";
    if (guarded)
      out.alarm = sim::DeviceAlarm{.rule = 4, .stop = true};
  }
  return out;
}

namespace {
// The last line of what `python -m tinygpu_helper MODE --cache CACHE` prints (its JSON), or nothing when it
// cannot start, exits with an error or outlives `timeoutSeconds` (then it is killed). Opens no card: the
// modes asked through here (--probe, --check) never do.
std::optional<std::string> queryHelper(const HelperConfig& config, const char* mode, double timeoutSeconds) {
  int out[2];
  if (pipe(out) != 0)
    return std::nullopt;
  std::vector<std::string> argv{config.python, "-m",      "tinygpu_helper",
                                mode,          "--cache", config.cache.string()};
  int pid = -1;
  try {
    pid = spawnHelper(argv, helperEnvironment(config), -1, -1, out[1]);
  } catch (const HelperError&) {
    close(out[0]);
    close(out[1]);
    return std::nullopt;
  }
  close(out[1]);
  std::string text;
  const auto deadline = std::chrono::steady_clock::now() + std::chrono::duration<double>(timeoutSeconds);
  char buf[4096];
  for (;;) {
    const auto left =
        std::chrono::duration_cast<std::chrono::milliseconds>(deadline - std::chrono::steady_clock::now());
    if (left.count() <= 0) {
      kill(pid, SIGKILL);
      break;
    }
    pollfd p{out[0], POLLIN, 0};
    if (poll(&p, 1, static_cast<int>(left.count())) <= 0)
      continue;
    const ssize_t n = read(out[0], buf, sizeof buf);
    if (n <= 0)
      break;
    text.append(buf, static_cast<std::size_t>(n));
  }
  close(out[0]);
  int status = 0;
  waitpid(pid, &status, 0);
  if (!WIFEXITED(status) || WEXITSTATUS(status) != 0)
    return std::nullopt;
  const auto start = text.rfind('\n', text.size() > 1 ? text.size() - 2 : 0); // the JSON is the last line
  return start == std::string::npos ? text : text.substr(start + 1);
}
} // namespace

// See the header.
std::string probeDevices(const HelperConfig& config, double timeoutSeconds) {
  return queryHelper(config, "--probe", timeoutSeconds).value_or("[]");
}

// See the header.
HelperReport checkHelper(double timeoutSeconds) {
  HelperReport r;
  std::optional<HelperConfig> config;
  try {
    config = loadHelperConfig();
  } catch (const HelperError& e) {
    r.checks.push_back({"config", e.what(), "fix or delete tinygpu.json (docs/tinygpu.md, Setup)", false});
    return r;
  }
  if (!config) {
    r.checks.push_back({"config",
                        "no TinyGPU helper is configured (no tinygpu.json in " +
                            app::userConfigDir().string() + ", no EMFDTD_TINYGPU_PYTHON)",
                        "run scripts/tinygpu/setup.sh (docs/tinygpu.md, Setup)", false});
    return r;
  }
  r.configured = true;
  r.python = config->python;
  r.cache = config->cache.string();
  r.package = config->package.string();
  r.checks.push_back({"config", "python " + r.python + ", kernel cache " + r.cache, "", true});
  const auto text = queryHelper(*config, "--check", timeoutSeconds);
  nlohmann::json doc;
  try {
    doc = text ? nlohmann::json::parse(*text) : nlohmann::json();
  } catch (const std::exception&) {
    doc = nlohmann::json();
  }
  if (!doc.is_object() || !doc.contains("checks") || !doc["checks"].is_array()) {
    r.checks.push_back({"helper", "the helper's Python " + r.python + " did not answer its check",
                        "run scripts/tinygpu/setup.sh (docs/tinygpu.md, Setup)", false});
    return r;
  }
  for (const auto& c : doc["checks"]) {
    auto text_of = [&](const char* key) {
      return c.contains(key) && c[key].is_string() ? c[key].get<std::string>() : std::string();
    };
    r.checks.push_back({text_of("id"), text_of("detail"), text_of("fix"),
                        c.contains("ok") && c["ok"].is_boolean() && c["ok"].get<bool>()});
  }
  return r;
}

// See the header.
bool HelperReport::ok() const {
  return configured && !checks.empty() &&
         std::all_of(checks.begin(), checks.end(), [](const HelperCheck& c) { return c.ok; });
}

// See the header.
std::vector<Card> listCards(const HelperConfig& config) {
  std::vector<Card> cards;
  nlohmann::json list;
  try {
    list = nlohmann::json::parse(probeDevices(config));
  } catch (const std::exception&) {
    return cards;
  }
  if (!list.is_array())
    return cards;
  // a string member, "" when missing or null (the probe leaves arch and size null before setup)
  auto text = [](const nlohmann::json& j, const char* key) {
    return j.is_object() && j.contains(key) && j[key].is_string() ? j[key].get<std::string>() : std::string();
  };
  for (const auto& c : list) {
    const std::string device = text(c, "device"), uuid = text(c, "uuid");
    // the helper names the card (iokit.py); a row without a whole uuid is not one emfdtd can select
    if (uuid.size() != 16 || !isCardSelector(uuid))
      continue;
    Card card;
    card.uuid = uuid;
    card.name = text(c, "name").empty() ? "NVIDIA " + device + " (TinyGPU)" : text(c, "name");
    card.arch = text(c, "arch");
    card.vramBytes =
        c.contains("vram_bytes") && c["vram_bytes"].is_number() ? c["vram_bytes"].get<double>() : 0.0;
    card.root = text(c, "root_name");
    card.enclosure = text(c, "enclosure_name");
    card.note = text(c, "note");
    card.duplicate = c.contains("duplicate") && c["duplicate"].is_boolean() && c["duplicate"].get<bool>();
    cards.push_back(card);
  }
  return cards;
}

// See the header.
Card selectCard(const std::vector<Card>& cards, const std::string& selector) {
  auto lower = [](std::string s) {
    std::ranges::transform(s, s.begin(), [](unsigned char ch) { return std::tolower(ch); });
    return s;
  };
  const std::string want = lower(selector);
  std::vector<const Card*> hits;
  for (const auto& c : cards)
    if (lower(c.uuid).starts_with(want))
      hits.push_back(&c);
  auto names = [&](const std::vector<const Card*>& list) {
    std::string out;
    for (const Card* c : list)
      out += (out.empty() ? "" : ", ") + c->uuid + " (" + c->name + (c->root.empty() ? "" : ", " + c->root) +
             ")";
    return out;
  };
  if (hits.empty()) {
    std::vector<const Card*> all;
    all.reserve(cards.size());
    for (const auto& c : cards)
      all.push_back(&c);
    throw CardSelectionError(
        "no TinyGPU card with uuid " + selector +
        (all.empty() ? std::string(" (none is listed: emfdtd --list-devices)") : "; listed: " + names(all)));
  }
  // Several matches with different uuids: a longer prefix chooses. One uuid on several cards is the duplicate
  // case below, which no prefix can resolve.
  const bool oneUuid =
      std::ranges::all_of(hits, [&](const Card* c) { return lower(c->uuid) == lower(hits[0]->uuid); });
  if (!oneUuid)
    throw CardSelectionError("--device " + selector + " matches " + std::to_string(hits.size()) +
                             " TinyGPU cards: " + names(hits) + "; give more of the uuid");
  if (hits[0]->duplicate || hits.size() > 1)
    throw CardSelectionError("the TinyGPU card " + hits[0]->uuid +
                             " shares its uuid with another attached card (" + hits[0]->note +
                             "): unplug all but one");
  return *hits[0];
}

// See the header.
bool isCardSelector(const std::string& selector) {
  return selector.size() >= 4 && selector.starts_with(kCardUuidPrefix) &&
         selector.find_first_not_of("0123456789abcdefABCDEF") == std::string::npos;
}

// See the header.
HelperProcess::HelperProcess(const HelperConfig& config, void (*onWait)(const std::string&))
    : timeoutSeconds_(config.requestTimeoutSeconds) {
  // Fail closed: no card opens again in a process where an earlier close failed (gFailedClose). Before the
  // lock and the spawn, so nothing is left to undo.
  if (const std::string why = failedCloseInProcess(); !why.empty())
    throw HelperError("refusing to open the card again in this process: an earlier engine's close failed (" +
                      why +
                      "), so the card may not have been given back; switch the enclosure off and check it "
                      "before it is used again (docs/farm.md, \"An eGPU lost while open\")");
  if (config.backend == "tinygpu") {
    // One eGPU helper per process: a second would wait on the lock this process holds and never get it
    // (flock locks belong to the open file, so the same process blocks itself). Found 2026-12-25, when a
    // test held two engines at once and hung for hours.
    if (gEgpuHelperInProcess.exchange(true))
      throw HelperError("this process already has the eGPU open: one TinyGPU engine at a time per process");
    ownsEgpuFlag_ = true;
    const std::string lockPath = tinygpuLockPath();
    lockFd_ = open(lockPath.c_str(), O_CREAT | O_RDWR | O_CLOEXEC, 0644);
    if (lockFd_ < 0) {
      releaseLock();
      throw HelperError("cannot open the TinyGPU lock " + lockPath + ": " + std::strerror(errno));
    }
    if (lockFd_ < 10) { // above the helper's protocol fds 3 and 4, which spawnHelper's dup2 would replace
      const int high = fcntl(lockFd_, F_DUPFD_CLOEXEC, 10);
      if (high >= 0) {
        close(lockFd_);
        lockFd_ = high;
      }
    }
    if (flock(lockFd_, LOCK_EX | LOCK_NB) != 0) {
      char holder[256] = {};
      const ssize_t n = pread(lockFd_, holder, sizeof holder - 1, 0);
      if (onWait)
        onWait(n > 0 ? std::string(holder, static_cast<std::size_t>(n)) : std::string("another run"));
      if (flock(lockFd_, LOCK_EX) != 0) {
        const std::string why = std::strerror(errno);
        releaseLock();
        throw HelperError("cannot take the TinyGPU lock: " + why);
      }
    }
    const std::string me = "emfdtd pid " + std::to_string(getpid());
    if (ftruncate(lockFd_, 0) == 0)
      (void)pwrite(lockFd_, me.data(), me.size(), 0);
  }
  // The lifeline: the write end is made close-on-exec at once (macOS has no pipe2), so no other child of
  // emfdtd inherits it and only emfdtd's death (or closeLifeline) closes it; the read end goes to the helper
  // by number, moved above the fds the spawn's dup2s write (3, 4), like the lock's.
  int life[2];
  if (pipe(life) != 0) {
    const std::string why = std::strerror(errno);
    releaseLock();
    throw HelperError("cannot make the TinyGPU helper's lifeline: " + why);
  }
  fcntl(life[1], F_SETFD, FD_CLOEXEC);
  lifeline_ = life[1];
  const int lifeRead = fcntl(life[0], F_DUPFD_CLOEXEC, 10);
  close(life[0]);
  int req[2], rep[2];
  if (lifeRead < 0 || pipe(req) != 0 || pipe(rep) != 0) {
    const std::string why = std::strerror(errno);
    if (lifeRead >= 0)
      close(lifeRead);
    closeLifeline();
    releaseLock();
    throw HelperError("cannot make the TinyGPU helper's pipes: " + why);
  }
  const double startDeadline = std::min(config.startDeadlineSeconds, 0.9 * config.requestTimeoutSeconds);
  std::vector<std::string> argv{config.python,      "-m",
                                "tinygpu_helper",   "--serve",
                                "--fd-in",          "3",
                                "--fd-out",         "4",
                                "--fd-life",        std::to_string(lifeRead),
                                "--orphan-grace",   std::to_string(config.orphanGraceSeconds),
                                "--start-deadline", std::to_string(startDeadline),
                                "--backend",        config.backend,
                                "--cache",          config.cache.string()};
  if (!config.card.empty()) {
    argv.emplace_back("--card");
    argv.push_back(config.card);
  }
  if (!config.guardData.empty()) { // the card guard (docs/tinygpu.md, "Card guard")
    argv.emplace_back("--guard-data");
    argv.push_back(config.guardData.string());
  }
  if (!config.guardTestPath.empty()) { // a TEST copy, used only when no looser (guard.load_test_data)
    argv.emplace_back("--guard-test-data");
    argv.push_back(config.guardTestPath.string());
  }
  if (!config.sensorLog.empty()) {
    argv.emplace_back("--sensor-log");
    argv.push_back(config.sensorLog.string());
  }
  try {
    pid_ = spawnHelper(argv, helperEnvironment(config), req[0], rep[1], -1, lockFd_, lifeRead);
  } catch (...) {
    for (int fd : {req[0], req[1], rep[0], rep[1], lifeRead})
      close(fd);
    closeLifeline();
    releaseLock();
    throw;
  }
  close(req[0]);
  close(rep[1]);
  close(lifeRead);
  toHelper_ = req[1];
  fromHelper_ = rep[0];
  fcntl(toHelper_, F_SETNOSIGPIPE, 1); // a dead helper is an error, not a SIGPIPE that kills emfdtd
  // non-blocking, so writeAll can bound a write to a helper that stopped reading (a full pipe)
  const auto flags = static_cast<unsigned>(fcntl(toHelper_, F_GETFL));
  fcntl(toHelper_, F_SETFL, static_cast<int>(flags | static_cast<unsigned>(O_NONBLOCK)));
  fcntl(toHelper_, F_SETFD, FD_CLOEXEC);
  fcntl(fromHelper_, F_SETFD, FD_CLOEXEC);
}

// See the header.
HelperProcess::~HelperProcess() {
  bool clean = false; // the helper acknowledged QUIT and exited with status 0
  if (pid_ > 0) {
    try {
      timeoutSeconds_ = 30;
      call(protocol::kQuit);
      // The helper exits after its reply, and tinygrad gives the card back (GSP unload) during that exit: a
      // SIGTERM in the middle left the card unbootable ("Booter failed", mailbox ffffffff) until it was reset
      // (2026-12-25, docs/tinygpu.md). So wait for the exit itself (its reply pipe closing) before abandon().
      waitForExit(60);
      // the card was given back only if the helper's own exit went through (status 0): the farm worker
      // counts any end without this line, after kCardOpenLine, as a card lost while open
      clean = WIFEXITED(exitStatus_) && WEXITSTATUS(exitStatus_) == 0;
      if (cardOpen_ && clean) {
        std::fprintf(stderr, "%s\n", kCardClosedLine);
        std::fflush(stderr);
      }
    } catch (const std::exception& e) { // a helper that cannot quit cleanly is killed below
      std::fprintf(stderr, "TinyGPU: the helper did not quit cleanly (%s); stopping it\n", e.what());
    }
    abandon();
  }
  // a card this helper opened and did not give back cleanly (a failed QUIT, an exit other than 0 such as 71
  // for a close it could not confirm, or a helper already killed after a device error), or any helper that
  // exited with kHelperCloseFailedExit, open or not (a page start that failed at the open and left bus
  // mastering unconfirmed: the review of round 4, finding 1): no later helper of this process opens a card
  // (the constructor refuses)
  const bool closeFailedExit =
      exitStatus_ >= 0 && WIFEXITED(exitStatus_) && WEXITSTATUS(exitStatus_) == kHelperCloseFailedExit;
  if ((cardOpen_ && !clean) || closeFailedExit)
    recordFailedClose(describeHelperEnd(exitStatus_));
  closeLifeline();
  releaseLock();
}

// See the header.
void forgetFailedCloseForTests() {
  const std::lock_guard<std::mutex> lock(gFailedCloseMutex);
  gFailedClose.clear();
}

// See the header.
void HelperProcess::markCardOpen() {
  cardOpen_ = true;
  std::fprintf(stderr, "%s\n", kCardOpenLine);
  std::fflush(stderr);
}

// See the header.
void HelperProcess::closeLifeline() {
  if (lifeline_ >= 0)
    close(lifeline_);
  lifeline_ = -1;
}

// See the header.
void HelperProcess::releaseLock() {
  if (lockFd_ >= 0) {
    flock(lockFd_, LOCK_UN);
    close(lockFd_);
    lockFd_ = -1;
  }
  if (ownsEgpuFlag_) {
    gEgpuHelperInProcess = false;
    ownsEgpuFlag_ = false;
  }
}

// See the header.
void HelperProcess::waitForExit(double seconds) {
  if (!awaitExit(seconds))
    throw HelperError("the TinyGPU helper did not exit within " + std::to_string(static_cast<int>(seconds)) +
                      " s of QUIT");
}

// See the header.
bool HelperProcess::awaitExit(double seconds) {
  if (pid_ <= 0)
    return true;
  if (fromHelper_ >= 0) {
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::duration<double>(seconds);
    std::uint8_t sink[256];
    for (;;) { // the helper holds the only write end of the reply pipe: end of file means it has exited
      const auto left =
          std::chrono::duration_cast<std::chrono::milliseconds>(deadline - std::chrono::steady_clock::now());
      if (left.count() <= 0)
        return false;
      pollfd p{fromHelper_, POLLIN, 0};
      const int r = poll(&p, 1, static_cast<int>(left.count()));
      if (r < 0 && errno != EINTR)
        break; // cannot watch the pipe: fall back to waiting on the process itself
      if (r <= 0)
        continue;
      const ssize_t n = read(fromHelper_, sink, sizeof sink);
      if (n == 0 || (n < 0 && errno != EINTR))
        break;
    }
  }
  if (!waitChild(pid_, seconds, &exitStatus_))
    return false;
  pid_ = -1;
  return true;
}

// See the header.
bool HelperProcess::waitChild(int pid, double seconds, int* status) {
  int local = 0;
  int* st = status ? status : &local;
  if (waitpid(pid, st, WNOHANG) == pid)
    return true;
  // kqueue's process filter wakes on the exit itself (no polling); the child cannot be reaped in between,
  // since only this object waits for it
  const int kq = kqueue();
  if (kq >= 0) {
    struct kevent change;
    EV_SET(&change, pid, EVFILT_PROC, EV_ADD | EV_ONESHOT, NOTE_EXIT, 0, nullptr);
    struct kevent event;
    const auto whole = static_cast<long>(seconds);
    const timespec limit{whole, static_cast<long>((seconds - static_cast<double>(whole)) * 1e9)};
    const int n = kevent(kq, &change, 1, &event, 1, &limit);
    close(kq);
    if (n == 0)
      return false; // timed out
    // n < 0 with ESRCH: the process had already exited; either way it can be reaped now
  }
  return waitpid(pid, st, 0) == pid;
}

// See the header: close the request pipe first (the helper ends on end of file, through its own exit
// handlers), give it 30 s, and only then signal it. A helper that reported a device error is already exiting;
// a signal in the middle of tinygrad's exit left the card unbootable (2026-12-25).
void HelperProcess::abandon() {
  if (toHelper_ >= 0)
    close(toHelper_);
  toHelper_ = -1;
  if (pid_ > 0 && !awaitExit(30)) {
    kill(pid_, SIGTERM); // the helper turns it into an ordinary exit while it serves, and ignores it after
    if (!waitChild(pid_, 10)) {
      kill(pid_, SIGKILL);
      waitChild(pid_, 10);
    }
    pid_ = -1;
  }
  if (fromHelper_ >= 0)
    close(fromHelper_);
  fromHelper_ = -1;
  closeLifeline(); // the helper has been reaped (or signalled past waiting for): its watcher has nothing to
                   // do
}

// See the header.
void HelperProcess::writeAll(const std::uint8_t* data, std::size_t size) {
  const auto deadline = std::chrono::steady_clock::now() + std::chrono::duration<double>(timeoutSeconds_);
  while (size > 0) {
    const ssize_t n = write(toHelper_, data, size);
    if (n > 0) {
      data += n;
      size -= static_cast<std::size_t>(n);
      continue;
    }
    if (n < 0 && errno == EINTR)
      continue;
    if (n < 0 && errno != EAGAIN)
      throw HelperError("the TinyGPU helper stopped reading (" + std::string(std::strerror(errno)) + ")");
    const auto left =
        std::chrono::duration_cast<std::chrono::milliseconds>(deadline - std::chrono::steady_clock::now());
    if (left.count() <= 0)
      throw HelperError("the TinyGPU helper did not take a request within " +
                        std::to_string(static_cast<int>(timeoutSeconds_)) + " s (a hung eGPU or helper?)");
    pollfd p{toHelper_, POLLOUT, 0};
    (void)poll(&p, 1,
               static_cast<int>(left.count())); // wakes when the pipe has room, the helper died, or late
  }
}

// See the header.
void HelperProcess::readExact(std::uint8_t* data, std::size_t size) {
  const auto deadline = std::chrono::steady_clock::now() + std::chrono::duration<double>(timeoutSeconds_);
  while (size > 0) {
    const auto left =
        std::chrono::duration_cast<std::chrono::milliseconds>(deadline - std::chrono::steady_clock::now());
    if (left.count() <= 0)
      throw HelperError("the TinyGPU helper did not answer within " +
                        std::to_string(static_cast<int>(timeoutSeconds_)) +
                        " s (a hung eGPU or TinyGPU server?)");
    pollfd p{fromHelper_, POLLIN, 0};
    const int r = poll(&p, 1, static_cast<int>(left.count()));
    if (r < 0 && errno == EINTR)
      continue;
    if (r <= 0)
      continue;
    const ssize_t n = read(fromHelper_, data, size);
    if (n < 0 && errno == EINTR)
      continue;
    if (n <= 0) {
      // The helper's deadline ends it with _exit(1), seen here only as end of file: it is named when the
      // request had a deadline and that much time has passed (0.25 s for the timer's own slack).
      const double elapsed =
          std::chrono::duration<double>(std::chrono::steady_clock::now() - requestStart_).count();
      if (requestDeadline_ > 0 && elapsed >= requestDeadline_ - 0.25) {
        char what[200];
        std::snprintf(what, sizeof what,
                      "the TinyGPU helper stopped itself: %s passed its %.0f s deadline (a hung eGPU or "
                      "helper; where it hung is printed above)",
                      protocol::opcodeName(requestOp_), requestDeadline_);
        throw HelperError(what);
      }
      throw HelperError("the TinyGPU helper exited (see its messages above)");
    }
    data += n;
    size -= static_cast<std::size_t>(n);
  }
}

// See the header.
std::vector<std::uint8_t> HelperProcess::call(std::uint32_t opcode,
                                              std::span<const std::span<const std::uint8_t>> parts,
                                              double deadlineSeconds) {
  if (pid_ <= 0)
    throw HelperError("the TinyGPU helper is not running (it failed earlier)");
  try {
    std::size_t size = 8;
    for (const auto& p : parts)
      size += p.size();
    if (size > 0xFFFFFFFFu)
      throw HelperError("a TinyGPU request of more than 4 GB");
    const auto deadlineMs = // 0: none; clamped to what a u32 of milliseconds holds
        static_cast<std::uint32_t>(std::clamp(deadlineSeconds, 0.0, 4.0e6) * 1000.0);
    requestOp_ = opcode;
    requestStart_ = std::chrono::steady_clock::now();
    requestDeadline_ = deadlineMs / 1000.0;
    std::uint8_t header[12];
    const auto len = static_cast<std::uint32_t>(size);
    std::memcpy(header, &len, 4);
    std::memcpy(header + 4, &opcode, 4);
    std::memcpy(header + 8, &deadlineMs, 4);
    writeAll(header, 12);
    for (const auto& p : parts)
      writeAll(p.data(), p.size());
    std::uint8_t reply[8];
    readExact(reply, 8);
    const std::uint32_t rlen = getU32(reply), status = getU32(reply + 4);
    std::vector<std::uint8_t> payload(rlen >= 4 ? rlen - 4 : 0);
    readExact(payload.data(), payload.size());
    if (status == protocol::kGuard) { // the card guard refused: typed, and the helper keeps serving
      const bool setUp = opcode == protocol::kHello || opcode == protocol::kInit; // before any STEP
      const auto alarm = decodeGuardWords(payload, setUp); // the set-up flags only from a set-up reply
      sim::DeviceAlarm a = alarm.value_or(sim::DeviceAlarm{});
      a.stop = true;
      sim::DeviceStop stop(a, std::string("the TinyGPU card guard refused ") + protocol::opcodeName(opcode) +
                                  " (rule R" + std::to_string(a.rule) + ")");
      stop.setUp = setUp;
      throw stop;
    }
    if (status != protocol::kOk) {
      const std::string message(payload.begin(), payload.end());
      if (message.starts_with("device error")) { // the helper gives up after a device error
        abandon();
        throw HelperError("TinyGPU: " + message);
      }
      throw HelperError("TinyGPU helper: " + message);
    }
    return payload;
  } catch (const HelperError& e) {
    if (!std::string_view(e.what()).starts_with(
            "TinyGPU helper: ")) // not a plain refusal: the helper is gone
      abandon();
    throw;
  }
}

// See the header.
std::vector<std::uint8_t> HelperProcess::call(std::uint32_t opcode, std::span<const std::uint8_t> part,
                                              double deadlineSeconds) {
  const std::span<const std::uint8_t> one[1] = {part};
  return call(opcode,
              part.empty() ? std::span<const std::span<const std::uint8_t>>{}
                           : std::span<const std::span<const std::uint8_t>>(one),
              deadlineSeconds);
}

} // namespace fdtd_tg
