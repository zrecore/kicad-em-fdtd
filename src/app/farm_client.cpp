#include "app/farm_client.hpp"

#include <nlohmann/json.hpp>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <limits>
#include <regex>
#include <sstream>

#include "core/resources.hpp"

#if !defined(_WIN32)
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <spawn.h>
#include <sys/wait.h>
#include <unistd.h>
extern char** environ;
#endif

namespace fs = std::filesystem;

namespace farm {
namespace {

double nowSeconds() {
  return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
}

std::string str(const nlohmann::json& j, const char* key) {
  const auto it = j.find(key);
  return it != j.end() && it->is_string() ? it->get<std::string>() : std::string();
}

// A boolean field: false when absent or not a boolean (older tools send none of the newer flags).
bool flag(const nlohmann::json& j, const char* key) {
  const auto it = j.find(key);
  return it != j.end() && it->is_boolean() && it->get<bool>();
}

double num(const nlohmann::json& j, const char* key, double fallback = 0) {
  const auto it = j.find(key);
  return it != j.end() && it->is_number() ? it->get<double>() : fallback;
}

// A whole-number field clamped to [lo, hi] (a fraction rounded toward zero), or `fallback` when absent, not a
// number or not finite. Clamped before the cast: a float outside int's range cast to int is undefined
// behaviour, and "percent": 1e300 once reached one (the review of the fuzzing change, 2026-12-29).
int clampedInt(const nlohmann::json& j, const char* key, int fallback, int lo, int hi) {
  const auto it = j.find(key);
  if (it == j.end() || !it->is_number())
    return fallback;
  const double v = it->get<double>();
  if (!std::isfinite(v))
    return fallback;
  return static_cast<int>(std::clamp(v, static_cast<double>(lo), static_cast<double>(hi)));
}

std::vector<std::string> split(const std::string& text) {
  std::vector<std::string> out;
  std::istringstream in(text);
  for (std::string w; in >> w;)
    out.push_back(w);
  return out;
}

} // namespace

// ---- parsing
// -----------------------------------------------------------------------------------------------

// What the tool printed, for an error message: a stand-in tool that failed to start prints a shell error
// instead of JSON, and "parse error at column 1" alone does not say what it was.
std::string sample(const std::string& text) {
  std::string head = text.substr(0, 160);
  for (char& c : head)
    if (c == '\n' || c == '\r')
      c = ' ';
  return " [output began: '" + head + "']";
}

bool parseStatus(const std::string& json, Snapshot& out, std::string& error) {
  try {
    const auto j = nlohmann::json::parse(json);
    out.home = str(j, "home");
    const auto& e = j.at("enabled");
    out.coordinator = e.value("coordinator", false);
    out.worker = e.value("worker", false);
    out.client = e.value("client", false);
    out.haveStatus = true;
    out.statusError.clear();
    return true;
  } catch (const std::exception& ex) {
    error = std::string("the farm tool's status was not understood: ") + ex.what() + sample(json);
    return false;
  }
}

// See the header.
std::string_view backendWords(std::string_view backend) {
  if (backend == "vulkan")
    return "Vulkan";
  if (backend == "tinygpu")
    return "TinyGPU eGPU";
  return {};
}

bool parseQueue(const std::string& json, Snapshot& out, std::string& error) {
  try {
    const auto j = nlohmann::json::parse(json);
    std::vector<Device> devices;
    for (const auto& d : j.at("devices"))
      devices.push_back({str(d, "worker"), str(d, "name"), str(d, "state"), num(d, "mcells_per_s"),
                         str(d, "kind") == "cpu" ? "cpu" : "gpu", str(d, "uuid"), str(d, "backend"),
                         str(d, "stood_down")});
    std::vector<Job> jobs;
    for (const auto& r : j.at("jobs")) {
      Job job;
      job.id = str(r, "job");
      job.label = str(r, "label");
      job.state = str(r, "state");
      job.worker = str(r, "worker");
      job.phase = phaseWords(str(r, "progress"));
      job.cpu = flag(r, "cpu");
      job.device = str(r, "device");
      job.dryRun = flag(r, "dry_run");
      job.reason = str(r, "reason");
      job.attempts = clampedInt(r, "attempts", 0, 0, std::numeric_limits<int>::max());
      job.percent = clampedInt(r, "percent", -1, -1, 100);
      job.started = r.contains("started") && r["started"].is_number() ? num(r, "started") : 0.0;
      jobs.push_back(std::move(job));
    }
    out.devices = std::move(devices);
    out.jobs = std::move(jobs);
    out.haveQueue = true;
    out.queueError.clear();
    return true;
  } catch (const std::exception& ex) {
    error = std::string("the queue was not understood: ") + ex.what() + sample(json);
    return false;
  }
}

bool parseLocalStatus(const std::string& json, Snapshot& out, std::string& error) {
  try {
    const auto j = nlohmann::json::parse(json);
    LocalGpu g;
    g.available = j.value("available", false);
    g.enabled = j.value("enabled", false);
    g.running = j.value("running", false);
    g.connected = j.value("connected", false);
    g.reason = str(j, "reason");
    g.name = str(j, "name");
    g.device = str(j, "device");
    g.solver = str(j, "solver");
    g.turn = str(j, "turn");
    g.have = true;
    out.local = std::move(g);
    return true;
  } catch (const std::exception& ex) {
    error = std::string("this computer's GPU state was not understood: ") + ex.what();
    return false;
  }
}

std::string localActionWords(const std::string& json) {
  try {
    const auto j = nlohmann::json::parse(json);
    if (!j.value("ok", false))
      return str(j, "error");
    if (j.contains("was_running"))
      return j.value("was_running", false) ? "stopped; its GPU is no longer offered"
                                           : "its GPU is no longer offered";
    return "offering " + str(j, "device") + " as " + str(j, "name");
  } catch (const std::exception&) {
    return "";
  }
}

bool parseAgentStatus(const std::string& json, Snapshot& out, std::string& error) {
  try {
    const auto j = nlohmann::json::parse(json);
    if (j.contains("error")) {
      error = str(j, "error");
      return false;
    }
    AgentState a = out.agent; // keep the doctor report and the log
    a.have = true;
    a.running = j.value("running", false);
    a.connected = j.value("connected", false);
    a.coordinator = str(j, "coordinator");
    a.device = str(j, "device");
    a.lastError = str(j, "last_error");
    a.cpuSlot = flag(j, "cpu_slot");
    a.error.clear();
    a.hasJob = false;
    a.jobId.clear();
    a.jobLabel.clear();
    a.jobPhase.clear();
    a.jobPercent = -1;
    const auto job = j.find("job");
    if (job != j.end() && job->is_object()) {
      a.hasJob = true;
      a.jobId = str(*job, "id");
      a.jobLabel = str(*job, "label");
      a.jobPhase = str(*job, "phase");
      a.jobPercent = clampedInt(*job, "percent", -1, -1, 100);
    }
    out.agent = std::move(a);
    return true;
  } catch (const std::exception& ex) {
    error = std::string("the agent state was not understood: ") + ex.what();
    return false;
  }
}

bool parseAgentDoctor(const std::string& json, Snapshot& out, std::string& error) {
  try {
    const auto j = nlohmann::json::parse(json);
    if (!j.contains("checks")) {
      error = j.contains("error") ? str(j, "error") : "the agent report has no checks";
      return false;
    }
    std::vector<AgentCheck> checks;
    for (const auto& c : j.at("checks")) {
      AgentCheck k;
      k.id = str(c, "id");
      k.title = str(c, "title");
      k.detail = str(c, "detail");
      k.fix = str(c, "fix");
      k.ok = c.value("ok", false);
      checks.push_back(std::move(k));
    }
    out.agent.checks = std::move(checks);
    out.agent.doctorOk = j.value("ok", false);
    out.agent.haveDoctor = true;
    out.agent.doctorError.clear();
    return true;
  } catch (const std::exception& ex) {
    error = std::string("the agent checks were not understood: ") + ex.what();
    return false;
  }
}

std::vector<std::string> lastLines(const std::string& text, std::size_t n) {
  std::vector<std::string> lines;
  std::istringstream in(text);
  for (std::string line; std::getline(in, line);) {
    while (!line.empty() && (line.back() == '\r' || line.back() == ' '))
      line.pop_back();
    if (!line.empty())
      lines.push_back(line);
  }
  if (lines.size() > n)
    lines.erase(lines.begin(), lines.end() - static_cast<std::ptrdiff_t>(n));
  return lines;
}

std::string agentActionWords(const std::string& json) {
  try {
    const auto j = nlohmann::json::parse(json);
    if (j.contains("error"))
      return str(j, "error");
    if (j.contains("was_running")) {
      std::string words = !j.value("was_running", false) ? "the agent was not running"
                          : j.value("forced", false)     ? "the agent stopped (it had to be ended by force)"
                                                         : "the agent stopped";
      // listed solvers the stop left alone (agent.py, _stop_listed_solvers): the person checks those by hand
      if (j.contains("solvers_left") && j["solvers_left"].is_array())
        for (const auto& s : j["solvers_left"]) {
          if (!s.is_object() || !s.contains("pid") || !s["pid"].is_number_integer())
            continue; // a pid that is not a whole number is not shown, never cast
          words += "\nsolver pid " + std::to_string(s["pid"].get<long long>()) +
                   " was not stopped: " + str(s, "why") + "; check it by hand";
        }
      return words;
    }
    if (j.contains("pid") && !j["pid"].is_null()) // a pid that is not a whole number is not shown, never cast
      return j["pid"].is_number_integer()
                 ? "the agent is running (process " + std::to_string(j["pid"].get<long long>()) + ")"
                 : std::string("the agent is running");
    return "";
  } catch (const std::exception&) {
    return "";
  }
}

bool parseMembers(const std::string& json, Snapshot& out, std::string& error) {
  try {
    const auto j = nlohmann::json::parse(json);
    std::vector<Member> members;
    for (const auto& m : j.at("members")) {
      Member member;
      member.key = str(m, "key");
      member.fingerprint = str(m, "fingerprint");
      member.revoked = m.value("revoked", false);
      std::string may;
      if (m.contains("may") && m["may"].is_array())
        for (const auto& a : m["may"])
          may += (may.empty() ? "" : ", ") + a.get<std::string>();
      member.may = may;
      members.push_back(std::move(member));
    }
    out.members = std::move(members);
    out.haveMembers = true;
    out.membersError.clear();
    return true;
  } catch (const std::exception& ex) {
    error = std::string("the member list was not understood: ") + ex.what() + sample(json);
    return false;
  }
}

int percentFromProgressLine(const std::string& line) {
  static const std::regex re(R"(^progress: \d+ steps, about (\d{1,3})%)");
  std::smatch m;
  if (!std::regex_search(line, m, re))
    return -1;
  return std::min(100, std::stoi(m[1].str()));
}

std::string siValue(double v) {
  struct P {
    double scale;
    const char* tag;
  };
  static const P prefixes[] = {{1e9, "G"},  {1e6, "M"},  {1e3, "k"},  {1.0, ""},
                               {1e-3, "m"}, {1e-6, "u"}, {1e-9, "n"}, {1e-12, "p"}};
  if (v == 0)
    return "0";
  const double mag = std::fabs(v);
  const P* use = &prefixes[sizeof prefixes / sizeof prefixes[0] - 1];
  for (const P& p : prefixes)
    if (mag >= p.scale * 0.999999) {
      use = &p;
      break;
    }
  char buf[48];
  std::snprintf(buf, sizeof buf, "%.6g", v / use->scale);
  return std::string(buf) + use->tag;
}

std::string partTreatmentText(const board::PartTreatment& t) {
  std::vector<std::string> toks;
  using S = board::PartTreatment::State;
  if (t.state == S::Open)
    toks.push_back("open");
  if (t.state == S::Short)
    toks.push_back("short");
  if (t.fitDnp)
    toks.push_back("fit");
  if (t.state == S::Values) {
    if (t.r)
      toks.push_back("r" + siValue(*t.r));
    if (t.l)
      toks.push_back("l" + siValue(*t.l));
    if (t.c)
      toks.push_back("c" + siValue(*t.c));
  }
  std::string out;
  for (const auto& k : toks)
    out += (out.empty() ? "" : ",") + k;
  return out;
}

std::string bodyTreatmentText(const board::BodyTreatment& t) {
  if (t.kind == board::BodyKind::Metal)
    return "metal";
  if (t.kind == board::BodyKind::Ignore)
    return "ignore";
  char buf[64];
  if (t.lossTangent > 0)
    std::snprintf(buf, sizeof buf, "dielectric:%g:%g", t.epsilonR, t.lossTangent);
  else
    std::snprintf(buf, sizeof buf, "dielectric:%g", t.epsilonR);
  return buf;
}

std::string farmBlockedReason(const board::Selection& s) {
  if (!s.all && !s.netFilter)
    return "The farm carries net selections, part treatments and refine boxes, not a hand-picked component "
           "list: select by nets, or run on this GPU.";
  return {};
}

bool sendsSetting(const app::SettingDef& def) {
  // the disk rules are this computer's too (its disk), though a board may keep them (not personal)
  const bool disk = def.key == "disk_space_check" || def.key == "disk_free_margin_mb";
  return def.key != "profile" && def.key != "variant" && def.key != "backend" && def.group != "View" &&
         def.kind != app::Kind::Colour && !app::isPersonal(def.key) && !disk;
}

std::vector<std::string> submitArgs(const RunRequest& r) {
  std::vector<std::string> a = {"submit", r.snapshot};
  if (!r.profile.empty())
    a.insert(a.end(), {"--profile", r.variant.empty() ? r.profile : r.profile + ":" + r.variant});
  for (const auto& [k, v] : r.sets)
    a.insert(a.end(), {"--set", k + "=" + v});
  for (const auto& b : r.refineMm) {
    a.push_back("--refine");
    for (double x : b) {
      char buf[48];
      std::snprintf(buf, sizeof buf, "%g", x);
      a.push_back(buf);
    }
  }
  for (const auto& [ref, t] : r.parts)
    a.insert(a.end(), {"--part", ref + "=" + t});
  for (const auto& [ref, t] : r.bodies)
    a.insert(a.end(), {"--body", ref + "=" + t});
  if (!r.nets.empty()) {
    std::string joined;
    for (const auto& n : r.nets)
      joined += (joined.empty() ? "" : ",") + n;
    a.insert(a.end(), {"--nets", joined});
  }
  if (!r.label.empty())
    a.insert(a.end(), {"--label", r.label});
  if (r.cpu)
    a.emplace_back("--cpu");
  if (r.cpu && r.dryRun)
    a.emplace_back("--dry-run");
  a.push_back("--json");
  return a;
}

bool parseSubmitIds(const std::string& json, std::vector<std::string>& ids, std::string& error) {
  try {
    ids.clear();
    const auto parsed = nlohmann::json::parse(json); // kept alive while its array is walked
    for (const auto& j : parsed.at("jobs"))
      ids.push_back(j.get<std::string>());
    if (ids.empty()) {
      error = "no job was created";
      return false;
    }
    return true;
  } catch (const std::exception& ex) {
    error = std::string("the submit answer was not understood: ") + ex.what();
    return false;
  }
}

std::string runningFor(double startedEpoch, double nowEpoch) {
  if (startedEpoch <= 0 || nowEpoch < startedEpoch)
    return {};
  const long s = static_cast<long>(nowEpoch - startedEpoch);
  if (s < 90)
    return "running " + std::to_string(s) + " s";
  const long min = s / 60;
  if (min < 60)
    return "running " + std::to_string(min) + " min";
  return "running " + std::to_string(min / 60) + " h " + std::to_string(min % 60) + " min";
}

std::string fetchFolderName(const std::string& jobId) {
  return "run-farm-" + jobId.substr(0, 8);
}

bool clientEnabled() {
  try {
    std::ifstream in(fs::path(farmHome()) / "farm.json");
    if (!in)
      return false;
    const auto j = nlohmann::json::parse(in);
    return j.contains("enabled") && j["enabled"].value("client", false);
  } catch (...) {
    return false;
  }
}

std::string loadRunOn() {
  try {
    std::ifstream in(fs::path(farmHome()) / "window.json");
    if (in) {
      const auto j = nlohmann::json::parse(in);
      const std::string v = j.value("run_on", "gpu");
      if (v == "farm" || v == "farm-cpu")
        return v;
    }
  } catch (...) {
  }
  return "gpu";
}

void saveRunOn(const std::string& value) {
  try {
    const fs::path dir = farmHome();
    std::error_code ec;
    fs::create_directories(dir, ec);
    nlohmann::json j = nlohmann::json::object();
    {
      std::ifstream in(dir / "window.json");
      if (in) {
        auto parsed = nlohmann::json::parse(in, nullptr, false);
        if (parsed.is_object())
          j = std::move(parsed);
      }
    }
    j["run_on"] = value == "farm" || value == "farm-cpu" ? value : "gpu";
    std::ofstream(dir / "window.json") << j.dump(2);
  } catch (...) {
  }
}

std::string phaseWords(const std::string& line) {
  static const std::regex re(R"(^progress: (\d+) steps, about \d{1,3}%, (\d+) s)");
  std::smatch m;
  if (std::regex_search(line, m, re))
    return "step " + m[1].str() + ", " + m[2].str() + " s so far";
  return line;
}

// ---- where things are
// --------------------------------------------------------------------------------------

std::string farmHome() {
  if (const char* h = std::getenv("EMFDTD_FARM_HOME"); h && *h)
    return h;
#if defined(_WIN32)
  const char* appdata = std::getenv("APPDATA");
  return (fs::path(appdata ? appdata : ".") / "emfdtd" / "farm").string();
#elif defined(__APPLE__)
  const char* home = std::getenv("HOME");
  return (fs::path(home ? home : ".") / "Library" / "Application Support" / "emfdtd" / "farm").string();
#else
  if (const char* x = std::getenv("XDG_CONFIG_HOME"); x && *x)
    return (fs::path(x) / "emfdtd" / "farm").string();
  const char* home = std::getenv("HOME");
  return (fs::path(home ? home : ".") / ".config" / "emfdtd" / "farm").string();
#endif
}

std::vector<std::string> toolCommand() {
  if (const char* c = std::getenv("EMFDTD_FARM_COMMAND"); c && *c)
    return split(c);
  const fs::path plugin = core::resourceDir("plugin", FDTD_PLUGIN_DIR);
  std::string python;
  if (const char* p = std::getenv("EMFDTD_PYTHON"); p && *p) {
    python = p;
  } else {
    try {
      std::ifstream in(fs::path(farmHome()) / "farm.json");
      if (in) {
        const auto j = nlohmann::json::parse(in);
        python = str(j, "python");
      }
    } catch (...) {
    }
    std::error_code ec;
    if (python.empty() || !fs::exists(python, ec)) {
      const fs::path venv = plugin / ".venv" / "bin" / "python";
      python = fs::exists(venv, ec) ? venv.string() : "python3";
    }
  }
  return {python, (plugin / "tools" / "emfdtd_farm.py").string()};
}

// ---- child processes (POSIX; the Windows build is not wired up yet) ------------------------------------

#if !defined(_WIN32)
class Child {
public:
  static std::unique_ptr<Child> spawn(const std::vector<std::string>& argv, std::string& error) {
    int fds[2];
    if (pipe(fds) != 0) {
      error = std::strerror(errno);
      return nullptr;
    }
    posix_spawn_file_actions_t fa;
    posix_spawn_file_actions_init(&fa);
    posix_spawn_file_actions_adddup2(&fa, fds[1], 1);
    posix_spawn_file_actions_adddup2(&fa, fds[1], 2);
    posix_spawn_file_actions_addopen(&fa, 0, "/dev/null", O_RDONLY, 0);
    posix_spawn_file_actions_addclose(&fa, fds[0]);
    posix_spawn_file_actions_addclose(&fa, fds[1]);
    std::vector<char*> args;
    for (const auto& a : argv)
      args.push_back(const_cast<char*>(a.c_str()));
    args.push_back(nullptr);
    pid_t pid = 0;
    const int rc = posix_spawnp(&pid, args[0], &fa, nullptr, args.data(), environ);
    posix_spawn_file_actions_destroy(&fa);
    close(fds[1]);
    if (rc != 0) {
      close(fds[0]);
      error = std::string("cannot start ") + argv[0] + ": " + std::strerror(rc);
      return nullptr;
    }
    fcntl(fds[0], F_SETFL, fcntl(fds[0], F_GETFL) | O_NONBLOCK);
    auto c = std::unique_ptr<Child>(new Child);
    c->pid_ = pid;
    c->fd_ = fds[0];
    return c;
  }
  ~Child() {
    terminate();
    if (fd_ >= 0)
      close(fd_);
  }
  // Appends what is available within timeoutMs. Returns false at end of output.
  bool read(std::string& out, int timeoutMs) {
    if (fd_ < 0)
      return false;
    pollfd p{fd_, POLLIN, 0};
    if (poll(&p, 1, timeoutMs) <= 0)
      return true;
    char buf[4096];
    const ssize_t n = ::read(fd_, buf, sizeof buf);
    if (n > 0) {
      out.append(buf, static_cast<std::size_t>(n));
      return true;
    }
    if (n < 0 && (errno == EAGAIN || errno == EINTR))
      return true;
    return false;
  }
  void terminate() {
    if (pid_ > 0 && !reaped_) {
      kill(pid_, SIGTERM);
      for (int i = 0; i < 50 && !reaped_; ++i) {
        if (waitpid(pid_, &status_, WNOHANG) == pid_)
          reaped_ = true;
        else
          usleep(20000);
      }
      if (!reaped_) {
        kill(pid_, SIGKILL);
        waitpid(pid_, &status_, 0);
        reaped_ = true;
      }
    }
  }
  int wait() {
    if (!reaped_) {
      waitpid(pid_, &status_, 0);
      reaped_ = true;
    }
    return WIFEXITED(status_) ? WEXITSTATUS(status_) : -1;
  }

private:
  Child() = default;
  pid_t pid_ = 0;
  int fd_ = -1;
  int status_ = 0;
  bool reaped_ = false;
};

Output runCapture(const std::vector<std::string>& argv, double timeoutSeconds,
                  const std::atomic<bool>* cancel) {
  Output out;
  if (cancel && cancel->load()) {
    out.cancelled = true;
    return out;
  }
  std::string error;
  auto child = Child::spawn(argv, error);
  if (!child) {
    out.text = error;
    return out;
  }
  const double deadline = nowSeconds() + timeoutSeconds;
  while (child->read(out.text, 100)) {
    if (cancel && cancel->load()) {
      out.cancelled = true;
      child->terminate();
      return out;
    }
    if (nowSeconds() > deadline) {
      out.timedOut = true;
      child->terminate();
      out.code = -1;
      return out;
    }
  }
  out.code = child->wait();
  return out;
}
#else
// No process plumbing on Windows yet: spawning always fails, so the invite never starts.
class Child {
public:
  static std::unique_ptr<Child> spawn(const std::vector<std::string>&, std::string& error) {
    error = "the farm panel cannot start processes on Windows yet: use the emfdtd_farm.py command line";
    return nullptr;
  }
  bool read(std::string&, int) { return false; }
  int wait() { return -1; }
  void terminate() {}
};
Output runCapture(const std::vector<std::string>&, double, const std::atomic<bool>*) {
  Output out;
  out.text = "the farm panel is not wired up on Windows yet: use the emfdtd_farm.py command line";
  return out;
}
#endif

// ---- the client
// --------------------------------------------------------------------------------------------

Client::Client() {
  // Started here, after every member exists: a thread started from the initialiser list could read quit_ and
  // touched_ before they were constructed (they are declared after thread_), and on a slow machine it did.
  thread_ = std::thread([this] { loop(); });
}

Client::~Client() {
  { // under the mutex: a flag set between the loop's check and its wait would miss the notify (1.5 s lost)
    std::lock_guard<std::mutex> lock(mu_);
    quit_ = true;
  }
  cv_.notify_all();
  if (thread_.joinable())
    thread_.join();
  for (auto& t : actions_)
    if (t.joinable())
      t.join();
  stopInvite();
}

void Client::touch() {
  touched_ = nowSeconds();
  {
    std::lock_guard<std::mutex> lock(mu_);
    wake_ = true; // poll now, do not sit out the rest of the wait
  }
  cv_.notify_all();
}

Snapshot Client::latest() const {
  std::lock_guard<std::mutex> lock(mu_);
  return snap_;
}

Client::Action Client::action() const {
  std::lock_guard<std::mutex> lock(mu_);
  return action_;
}

Client::Invite Client::invite() const {
  std::lock_guard<std::mutex> lock(mu_);
  return invite_;
}

void Client::loop() {
  while (!quit_) {
    if (nowSeconds() - touched_ < 4.0)
      pollOnce();
    pumpInvite();
    waitForWake();
  }
}

// The condition variable needs a std::unique_lock, which this libc++ does not annotate for Clang's analysis,
// so the analysis is off for these three lines only: wake_ is read and written here with mu_ held.
void Client::waitForWake() FDTD_NO_THREAD_SAFETY_ANALYSIS {
  std::unique_lock<std::mutex> lock(mu_);
  const auto until = std::chrono::steady_clock::now() + std::chrono::milliseconds(1500);
  while (!quit_.load() && !wake_) // a loop, not a predicate lambda: the analysis checks a lambda on its own
    if (cv_.wait_until(lock, until) == std::cv_status::timeout)
      break;
  wake_ = false;
}

void Client::pollOnce() {
  auto command = toolCommand();
  auto call = [&](std::vector<std::string> args, double timeout) {
    auto argv = command;
    argv.insert(argv.end(), args.begin(), args.end());
    return runCapture(argv, timeout, &quit_);
  };
  Snapshot next = latest();
  const Output st = call({"status", "--json"}, 10);
  std::string error;
  if (st.code == 0 && parseStatus(st.text, next, error)) {
    // fine
  } else {
    next.haveStatus = false;
    next.statusError = st.timedOut ? "the farm tool did not answer" : (error.empty() ? st.text : error);
  }
  if (next.haveStatus && next.client) {
    const Output q = call({"queue", "--json"}, 15);
    std::string qerr;
    if (q.code == 0 && parseQueue(q.text, next, qerr)) {
    } else {
      next.haveQueue = false;
      next.queueError = q.timedOut ? "the coordinator did not answer" : (qerr.empty() ? q.text : qerr);
    }
  } else {
    next.haveQueue = false;
    next.devices.clear();
    next.jobs.clear();
  }
  if (next.haveStatus && next.coordinator) {
    const Output m = call({"members", "--json"}, 10);
    std::string merr;
    if (m.code == 0 && parseMembers(m.text, next, merr)) {
    } else {
      next.haveMembers = false;
      next.membersError = m.timedOut ? "the farm tool did not answer" : (merr.empty() ? m.text : merr);
    }
  } else {
    next.haveMembers = false;
    next.members.clear();
  }
  if (next.haveStatus && next.coordinator) {
    const Output l = call({"local-worker", "status", "--json"}, 15);
    std::string lerr;
    if (l.code == 0 && parseLocalStatus(l.text, next, lerr)) {
    } else {
      next.local = {};
      next.local.error = l.timedOut ? "the farm tool did not answer" : (lerr.empty() ? l.text : lerr);
    }
  } else {
    next.local = {};
  }
  if (next.haveStatus && next.worker) {
    const Output a = call({"agent", "status", "--json"}, 15);
    std::string aerr;
    if (a.code == 0 && parseAgentStatus(a.text, next, aerr)) {
    } else {
      next.agent.have = false;
      next.agent.error = a.timedOut ? "the farm tool did not answer" : (aerr.empty() ? a.text : aerr);
    }
    // The doctor checks decide whether Start is offered, so they are read while the agent is stopped; while
    // it runs they are read only if the list is open. (The report is JSON whatever its exit code.)
    if (next.agent.have && (!next.agent.running || agentChecksOpen_)) {
      const Output d = call({"agent", "doctor", "--json"}, 40);
      std::string derr;
      if (!parseAgentDoctor(d.text, next, derr)) {
        next.agent.haveDoctor = false;
        next.agent.doctorError = d.timedOut ? "the checks did not finish in time" : derr;
      }
    } else if (next.agent.running && !agentChecksOpen_) {
      next.agent.haveDoctor = false; // stale once running: not needed
    }
    if (next.agent.have && agentLogOpen_) {
      const Output l = call({"agent", "logs", "-n", "20"}, 10);
      next.agent.log = lastLines(l.text, 20);
    } else {
      next.agent.log.clear();
    }
  } else {
    next.agent = {};
  }
  std::lock_guard<std::mutex> lock(mu_);
  snap_ = std::move(next);
}

void Client::run(std::vector<std::string> args, std::string label, double timeoutSeconds) {
  {
    std::lock_guard<std::mutex> lock(mu_);
    if (action_.running)
      return;
    action_ = {true, label, {}, 0};
  }
  actions_.emplace_back([this, args = std::move(args), label = std::move(label), timeoutSeconds] {
    auto argv = toolCommand();
    argv.insert(argv.end(), args.begin(), args.end());
    const Output o = runCapture(argv, timeoutSeconds, &quit_);
    {
      // False positive: `this` is captured by the lambda and cannot be null (the analyzer loses that in the
      // std::thread/function boundary and reports a reference to a null mu_).
      std::lock_guard<std::mutex> lock(mu_); // NOLINT(clang-analyzer-core.NonNullParamChecker)
      action_.running = false;
      action_.code = o.timedOut ? -1 : o.code;
      action_.text = o.timedOut ? "the farm tool did not finish in time" : o.text;
    }
    touch();
  });
}

void Client::startInvite(const std::string& name, const std::string& role, const std::string& listen) {
  stopInvite();
  auto argv = toolCommand();
  for (const char* a : {"invite"})
    argv.push_back(a);
  argv.push_back(name);
  argv.push_back("--role");
  argv.push_back(role);
  argv.push_back("--listen");
  argv.push_back(listen);
  std::string error;
  auto child = Child::spawn(argv, error);
  std::lock_guard<std::mutex> lock(mu_);
  invite_ = {};
  invite_.name = name;
  invite_.role = role;
  invite_.startedAt = nowSeconds();
  if (!child) {
    invite_.last = error;
    invite_.exitCode = -1;
    return;
  }
  inviteChild_ = std::move(child);
  inviteBuffer_.clear();
  invite_.running = true;
}

void Client::stopInvite() {
  std::shared_ptr<Child> child;
  {
    std::lock_guard<std::mutex> lock(mu_);
    child = std::move(inviteChild_);
    invite_.running = false;
  }
  child.reset(); // terminates it
}

void Client::pumpInvite() {
  std::shared_ptr<Child> held; // keeps the child alive through the read below, even if stopInvite runs
  {
    std::scoped_lock lock(mu_);
    held = inviteChild_;
  }
  if (!held)
    return;
  std::string chunk;
  const bool alive = held->read(chunk, 20); // up to 20 ms, without the lock
  std::scoped_lock lock(mu_);
  if (inviteChild_ != held) // stopped, or another invite started meanwhile: what was read is not its output
    return;
  inviteBuffer_ += chunk;
  std::size_t nl;
  while ((nl = inviteBuffer_.find('\n')) != std::string::npos) {
    const std::string line = inviteBuffer_.substr(0, nl);
    inviteBuffer_.erase(0, nl + 1);
    auto after = [&](const char* tag) -> std::string {
      const auto at = line.find(tag);
      if (at == std::string::npos)
        return {};
      std::string v = line.substr(at + std::strlen(tag));
      v.erase(0, v.find_first_not_of(' '));
      return v;
    };
    if (auto v = after("code:"); !v.empty())
      invite_.code = v;
    else if (auto f = after("fingerprint:"); !f.empty())
      invite_.fingerprint = f;
    else if (auto l = after("listening on"); !l.empty())
      invite_.listening = l;
    invite_.last = line;
  }
  if (!alive) {
    invite_.running = false;
    invite_.exitCode = inviteChild_->wait();
    inviteChild_.reset();
  }
}

} // namespace farm
