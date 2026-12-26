#include "app/open_url.hpp"

#include <cstdlib>
#include <cstring>
#include <fstream>
#include <mutex>

#if defined(_WIN32)
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
// shellapi.h needs the types windows.h defines, so it comes after it
#include <shellapi.h>
#else
#include <fcntl.h>
#include <spawn.h>
#include <sys/wait.h>
#include <unistd.h>
extern char** environ;
#endif

namespace app {

bool isWebUrl(std::string_view url) {
  constexpr std::string_view scheme = "https://";
  // 2000: no web page needs more, and a longer argument could be cut by an argv or command-line limit
  if (!url.starts_with(scheme) || url.size() <= scheme.size() || url.size() > 2000)
    return false;
  for (const char c : url) {
    const auto u = static_cast<unsigned char>(c);
    if (u <= 0x20 || u == 0x7f || c == '"' || c == '\'' || c == '\\' || c == '`')
      return false;
  }
  return true;
}

std::vector<std::string> openUrlCommand(const std::string& url) {
#if defined(__APPLE__)
  return {"/usr/bin/open", url}; // the full path: no PATH lookup, so no other "open" can be started
#elif defined(_WIN32)
  (void)url;
  return {};
#else
  return {"xdg-open", url}; // its location differs between distributions: found on PATH
#endif
}

#if !defined(_WIN32)
namespace {

// Opener processes started and not yet reaped. `open` and `xdg-open` hand the URL to the browser and exit
// within a fraction of a second, but waiting for them would still stall a window frame, so each call reaps
// the ones that have ended (WNOHANG) instead. SIGCHLD is not ignored: the farm client and the TinyGPU helper
// read their children's exit statuses with waitpid.
std::mutex gPendingMutex;
std::vector<pid_t> gPending;

// Reaps every finished opener process without blocking. Called with gPendingMutex held.
void reapFinished() {
  std::erase_if(gPending, [](pid_t pid) {
    int status = 0;
    const pid_t r = waitpid(pid, &status, WNOHANG);
    return r == pid || r < 0; // ended, or not our child any more
  });
}

} // namespace
#endif

std::string openUrl(const std::string& url) {
  if (!isWebUrl(url))
    return "not an https address: " + url.substr(0, 80);
  if (const char* log = std::getenv("EMFDTD_OPEN_URL_LOG"); log && *log) {
    std::ofstream out(log, std::ios::app | std::ios::binary);
    out << url << "\n";
    out.flush();
    return out ? std::string() : std::string("could not write EMFDTD_OPEN_URL_LOG (") + log + ")";
  }
#if defined(_WIN32)
  const int n = MultiByteToWideChar(CP_UTF8, 0, url.c_str(), -1, nullptr, 0);
  std::wstring wide(static_cast<std::size_t>(n > 0 ? n : 1), L'\0');
  MultiByteToWideChar(CP_UTF8, 0, url.c_str(), -1, wide.data(), n);
  // ShellExecuteW returns a value above 32 on success (its documented convention)
  const auto rc = reinterpret_cast<INT_PTR>(
      ShellExecuteW(nullptr, L"open", wide.c_str(), nullptr, nullptr, SW_SHOWNORMAL));
  return rc > 32 ? std::string()
                 : "the system could not open the browser (ShellExecute error " +
                       std::to_string(static_cast<long long>(rc)) + ")";
#else
  const std::vector<std::string> argv = openUrlCommand(url);
  std::vector<char*> args;
  args.reserve(argv.size() + 1);
  for (const std::string& a : argv)
    args.push_back(const_cast<char*>(a.c_str()));
  args.push_back(nullptr);
  posix_spawn_file_actions_t fa;
  posix_spawn_file_actions_init(&fa);
  // the opener reads nothing and has nothing useful to say in the window's terminal
  posix_spawn_file_actions_addopen(&fa, 0, "/dev/null", O_RDONLY, 0);
  posix_spawn_file_actions_addopen(&fa, 1, "/dev/null", O_WRONLY, 0);
  posix_spawn_file_actions_addopen(&fa, 2, "/dev/null", O_WRONLY, 0);
  pid_t pid = 0;
  const int rc = posix_spawnp(&pid, args[0], &fa, nullptr, args.data(), environ);
  posix_spawn_file_actions_destroy(&fa);
  std::scoped_lock lock(gPendingMutex);
  reapFinished();
  if (rc != 0)
    return std::string("could not start ") + argv[0] + ": " + std::strerror(rc);
  gPending.push_back(pid);
  return {};
#endif
}

} // namespace app
