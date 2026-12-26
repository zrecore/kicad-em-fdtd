// A stand-in for emfdtd in the TinyGPU watchdog's scenarios (tinygpu_watchdog_test.cpp): emfdtd cannot run on
// the helper's reference device, and a scenario must be able to SIGKILL "emfdtd" without killing itself. It
// starts one TinyGpuEngine on the watchdog board exactly as emfdtd does (HelperProcess, its lifeline and
// lock) and then, by --mode:
//   run   steps forever (the test hook in the environment makes a STEP hang; the scenario then kills this);
//   idle  steps once, then waits forever without a request (an idle helper);
//   term  steps until a SIGTERM, then saves the run's state to --state, prints "saved <steps>" and exits 75,
//         as emfdtd pauses with a checkpoint (its exit status for a pause).
// Prints "helper <pid> watcher <pid>" once the engine is up and "stepping" after its first chunk, on stdout,
// one flushed line each. Usage: tinygpu_watchdog_driver --python P --package DIR --cache DIR --backend B
// --mode M [--state FILE] [--grace S] (S: the watcher's orphan grace, HelperConfig::orphanGraceSeconds).
// Exit status 2 on bad arguments, 1 on an engine error (its message on stderr).
#include <csignal>
#include <cstdio>
#include <cstring>
#include <exception>
#include <fstream>
#include <string>
#include <unistd.h>

#include "core/bytes.hpp"
#include "fdtd_tg/tinygpu_engine.hpp"
#include "tinygpu_boards.hpp"

namespace {

volatile std::sig_atomic_t gTerm = 0; // set by the SIGTERM handler in term mode

// SIGTERM in term mode: asks the stepping loop to save and exit at its next chunk boundary, as emfdtd does.
void onTerm(int) {
  gTerm = 1;
}

// Prints one line on stdout and flushes it (the scenario reads it through a pipe).
void say(const std::string& line) {
  std::fputs((line + "\n").c_str(), stdout);
  std::fflush(stdout);
}

} // namespace

// Parses the arguments, runs the mode; returns the exit status (see the file comment).
int main(int argc, char** argv) {
  fdtd_tg::HelperConfig cfg;
  std::string mode, state;
  for (int i = 1; i + 1 < argc; i += 2) {
    const std::string key = argv[i], value = argv[i + 1];
    if (key == "--python")
      cfg.python = value;
    else if (key == "--package")
      cfg.package = value;
    else if (key == "--cache")
      cfg.cache = value;
    else if (key == "--backend")
      cfg.backend = value;
    else if (key == "--mode")
      mode = value;
    else if (key == "--state")
      state = value;
    else if (key == "--grace")
      cfg.orphanGraceSeconds = std::stod(value);
    else {
      std::fprintf(stderr, "unknown option %s\n", key.c_str());
      return 2;
    }
  }
  if (cfg.python.empty() || (mode != "run" && mode != "idle" && mode != "term") ||
      (mode == "term" && state.empty())) {
    std::fprintf(stderr, "usage: see tests/tinygpu/tinygpu_watchdog_driver.cpp\n");
    return 2;
  }
  if (mode == "term") {
    struct sigaction sa{};
    sa.sa_handler = onTerm;
    sigaction(SIGTERM, &sa, nullptr);
  }
  try {
    auto board = tg_test::watchdogBoard();
    fdtd_tg::TinyGpuEngine eng(cfg, *board);
    say("helper " + std::to_string(eng.helperPid()) + " watcher " + std::to_string(eng.device().watcherPid));
    eng.advance(8);
    say("stepping");
    if (mode == "idle")
      for (;;)
        pause(); // no request ever comes: the helper waits on its pipe (no polling here either)
    while (gTerm == 0)
      eng.advance(8);
    core::ByteWriter w;
    eng.saveState(w);
    std::ofstream out(state, std::ios::binary);
    out.write(reinterpret_cast<const char*>(w.bytes().data()),
              static_cast<std::streamsize>(w.bytes().size()));
    if (!out)
      throw std::runtime_error("cannot write " + state);
    say("saved " + std::to_string(static_cast<long long>(eng.time() / board->dt() + 0.5)));
    return 75;
  } catch (const std::exception& e) {
    std::fprintf(stderr, "tinygpu_watchdog_driver: %s\n", e.what());
    return 1;
  }
}
