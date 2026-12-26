// Opens a web address in the system's default browser (the window's "Support this project" link). Platform
// code for this one concern lives in open_url.cpp: /usr/bin/open on macOS, xdg-open on Linux (both started
// with posix_spawn, never fork(): Metal's compiler cannot run in a forked process, CLAUDE.md), ShellExecuteW
// on Windows (not built yet).
//
// Test seam: with EMFDTD_OPEN_URL_LOG=FILE set, openUrl appends the URL and a newline to FILE and starts
// nothing, so tests and window checks (scripts/ui_support_check.sh) prove a press without opening a browser.
#pragma once
#include <string>
#include <string_view>
#include <vector>

namespace app {

// Whether `url` is a plain https address that is safe to hand to the system: it starts with "https://", has a
// host after it, is at most 2000 characters, and has no space, control character, quote, backslash or
// backtick (nothing a command could read as an option or a second argument).
bool isWebUrl(std::string_view url);

// The command (program and arguments) that opens `url` on this platform: {"/usr/bin/open", url} on macOS,
// {"xdg-open", url} on Linux, empty on Windows (opened with ShellExecuteW instead). The URL is one argument,
// never parsed by a shell.
std::vector<std::string> openUrlCommand(const std::string& url);

// Opens `url` in the default browser, or records it in EMFDTD_OPEN_URL_LOG when that is set. Returns "" when
// the system took it, else a sentence saying why not (refused address, the opener could not start, the log
// could not be written). Never blocks on the browser: the opener's process is reaped without waiting, on a
// later call. Does not throw.
std::string openUrl(const std::string& url);

} // namespace app
