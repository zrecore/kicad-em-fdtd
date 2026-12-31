// emfdtd: board snapshot -> S11 (Touchstone) and an animated field view. Everything numeric comes from the
// radio profiles (data/radio_profiles.json) and the settings; nothing about bands or cells is fixed here.
#include <array>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <exception>
#include <filesystem>
#include <fstream>
#include <map>
#include <mutex>
#include <optional>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#ifdef _WIN32
#include <io.h>
#include <process.h>
#define getpid _getpid
#define dup _dup
#define dup2 _dup2
#define close _close
#define fdopen _fdopen
#else
#include <unistd.h>
#endif

#include "app/build_info.hpp"
#include "app/card_guard.hpp"
#include "app/checkpoint.hpp"
#include "app/cli_json.hpp"
#include "app/dir_lock.hpp"
#include "app/disk_space.hpp"
#include "app/durable_file.hpp"
#include "app/exit_codes.hpp"
#include "app/far_field.hpp"
#include "app/far_record.hpp"
#include "app/field_recorder.hpp"
#include "app/host_memory.hpp"
#include "app/mesh_report.hpp"
#include "app/part_sensitivity.hpp"
#include "app/paths.hpp"
#include "app/phasor_feed.hpp"
#include "app/port_record.hpp"
#include "app/prepare.hpp"
#include "app/results.hpp"
#include "app/settings.hpp"
#include "app/support.hpp"
#include "app/sweep.hpp"
#include "board/dielectric.hpp"
#include "board/geometry_override.hpp"
#ifdef FDTD_HAVE_TINYGPU
#include "fdtd_tg/tinygpu_engine.hpp"
#endif
#include "board/netwalk.hpp"
#include "board/parts.hpp"
#include "board/refine_suggest.hpp"
#include "board/snapshot.hpp"
#include "board/voxelize.hpp"
#include "core/parallel.hpp"
#include "core/resources.hpp"
#include "fdtd_vk/gpu_engine.hpp"
#include "imgui.h"
#include "imgui_impl_glfw.h"
#include "sim/simulation.hpp"
#include "ui.hpp"
#include "version.hpp"
#include "viz/gpu_ui.hpp"
#include "viz/png.hpp"
#include "viz/screen_reader.hpp"
#include "viz/slice.hpp"
#include "viz/window.hpp"

#include <GLFW/glfw3.h>
#include <csignal>

namespace fs = std::filesystem;

namespace {

// The exit status of a --resume whose checkpoint cannot be used (sysexits EX_DATAERR): with the line
// "emfdtd: checkpoint refused: ...", it tells a farm worker to start the job again from step 0. Not 1, which
// any other failure gives, nor 73, no disk room, nor 75, a pause (docs/checkpoint.md; app/exit_codes.hpp).
constexpr int kResumeRefusedExit = app::kExitResumeRefused;

// The machine's RAM for the host memory decision (app::runMemoryVerdict): app::hostRam, unless the test aid
// EMFDTD_TEST_HOST_RAM="TOTAL,AVAILABLE" (bytes) stands in for it, so scripts/host_memory_check.sh can show
// the refusal and the warning on any machine without a run that large (the precedent is
// EMFDTD_OPEN_URL_LOG). It changes only that decision, never the model or a result.
app::HostRam hostRamForRun() {
  if (const char* fake = std::getenv("EMFDTD_TEST_HOST_RAM"); fake && *fake) {
    char* end = nullptr;
    const unsigned long long total = std::strtoull(fake, &end, 10);
    if (end != fake && *end == ',') {
      const char* rest = end + 1;
      const unsigned long long available = std::strtoull(rest, &end, 10);
      if (end != rest && *end == '\0')
        return {total, available, 0};
    }
    throw std::runtime_error("EMFDTD_TEST_HOST_RAM must be TOTAL,AVAILABLE in bytes");
  }
  return app::hostRam();
}

// A whole text file (snapshot, settings, preferences), refused above app::kMaxTextFileBytes before it is
// read.
std::string slurp(const fs::path& path) {
  return app::readTextFile(path);
}

// Set by SIGTERM when --checkpoint-dir is given: the run writes a checkpoint and ends (exit status 75).
std::atomic<bool> gPauseSignal{false};
extern "C" void onPauseSignal(int) {
  gPauseSignal.store(true);
}
// Set by SIGTERM on a TinyGPU run without --checkpoint-dir: the run stops at the next chunk and the engine
// closes its helper normally (exit status 143), because a helper killed mid-kernel left the eGPU unusable for
// minutes (2026-12-26, docs/tinygpu.md, "Recovering a card that will not open").
std::atomic<bool> gStopSignal{false};
extern "C" void onStopSignal(int) {
  gStopSignal.store(true);
}

void usage() {
  std::fprintf(
      stderr,
      "usage: emfdtd SNAPSHOT.json [options]\n"
      "  --open-run DIR           show a saved run (a folder under em-fdtd/results) without solving (--ui or "
      "--ui-screenshot)\n"
      "  --prune-runs N           delete the field data of all but the newest N saved runs, keep their S11, "
      "and exit\n"
      "  --project-dir DIR        the KiCAD project folder; results go to DIR/em-fdtd/results/run-<time>/\n"
      "                           (default: the folder holding SNAPSHOT.json)\n"
      "  --profile ID[:VARIANT]   radio profile: wifi, bluetooth, zigbee, lwmesh, uwb, custom (default "
      "wifi)\n"
      "  --set KEY=VALUE          change any setting (repeatable); --list-settings shows them\n"
      "  --version                print the version (semver) and exit\n"
      "  --build-info             print the git revision this binary was built from (rev=... dirty=0|1),\n"
      "                           then the exit statuses a caller may act on (exits=65,73,75,77) and the\n"
      "                           TinyGPU card lines it prints (card_lines=open,closed)\n"
      "  --list-settings          print every setting with its default, tier and help, then exit\n"
      "  --include REF[,REF...]   model only these footprints (default: the whole board)\n"
      "  --body-label REF=TEXT    note printed with that body (for example how well it matches a datasheet)\n"
      "  --body REF=ignore|metal|dielectric:EPS[:TAND]  a part's body treatment (repeatable)\n"
      "  --refine X0 Y0 X1 Y1 MM  extra fine-cell box in board coordinates (mm); repeatable\n"
      "  --fixed-lines FILE       an experiment option: JSON "
      "{\"box_mm\":[x0,y0,x1,y1],\"x_mm\":[..],\"y_mm\":[..]};\n"
      "                           those grid lines are used verbatim in the box (no snapping or merging); "
      "one box\n"
      "  --grid-lines-out FILE    write the x and y grid lines (mm, full precision) as a --fixed-lines "
      "source\n"
      "  --refine-gaps CELLS      refine every narrow gap between two nets near a port to CELLS cells across "
      "it\n"
      "                           (a dry run lists the suggestions that are not applied)\n"
      "  --device SEL             GPU to use: index or UUID prefix from --list-devices (also env "
      "EMFDTD_DEVICE)\n"
      "  --list-devices           (first argument) list the Vulkan devices with UUID and driver, then exit\n"
      "                           (--backend vulkan|tinygpu: only that kind; tinygpu makes no Vulkan call)\n"
      "  --tinygpu-check          (first argument) check the TinyGPU helper (Python, tinygrad, driver, "
      "kernels)\n"
      "  --cpu | --gpu            force a backend (default: setting 'backend', auto = GPU if present)\n"
      "  --threads N|auto         processor cores for the CPU tasks (solver, far field, CPU drawing; a CPU "
      "solve "
      "and the\n"
      "                           CPU drawing share them); beats env EMFDTD_THREADS, which beats the "
      "setting\n"
      "                           'cpu_threads' (default auto: 75 to 80 percent of the processor threads); "
      "never\n"
      "                           changes a result; a CPU-queue grant (EMFDTD_CPU_CORES_GRANTED) caps it\n"
      "  --view                   open a window and animate the field while the solve runs\n"
      "  --frames N               write N animation frames into the run folder\n"
      "  --dry-run                prepare and print the plan and estimate, do not solve\n"
      "  --mesh-edges FILE        write the model's conductor edges (for scripts/crosscheck_copper.py)\n"
      "  --keep-fields            keep the field data of the run (3D and slice views, surface current, "
      "power\n"
      "                           flow, far field) so `--open-run` can show it; costs time and disk (see\n"
      "                           the estimate's field_bytes in --dry-run --json); off unless asked\n"
      "  --far-field MODE[:GHZ,..] where the far field is recorded: channels, list, even, resonance (solves\n"
      "                           twice) or record (any frequency afterward); same as the settings\n"
      "                           far_field_mode and far_field_ghz; with --keep-fields in a headless run\n"
      "  --far-field-at RUNDIR GHZ,...  (first argument) the far field of a run recorded with mode record, "
      "at\n"
      "                           any frequency, without solving\n"
      "  --checkpoint-dir DIR     write checkpoints of the run into DIR (docs/checkpoint.md); a file "
      "DIR/stop or\n"
      "                           SIGTERM writes one and ends the run with exit status 75 (not with --ui, "
      "--view,\n"
      "                           --frames or --sweep)\n"
      "  --checkpoint-every SEC   seconds between checkpoints (default 300)\n"
      "  --resume                 continue the run saved in --checkpoint-dir (same machine, device, driver, "
      "binary\n"
      "                           and inputs, or it is refused)\n"
      "  --ui-frames N            with --ui: report the frame cost over N window frames, then exit\n"
      "  --cpu-ui                 with --ui: draw the UI on the CPU instead of the GPU\n"
      "  --ui                     open the solver window on its first screen (preview and settings)\n"
      "  --autorun                with --ui: start the run as soon as the model is ready\n"
      "  --ui-a11y-dump FILE      with --ui-screenshot: write what a screen reader is told; exit 1 if a "
      "control is unnamed or its text has a character the fonts cannot draw\n"
      "  --ui-a11y-act KIND:NAME  with --ui-screenshot: ask the control NAME what a screen reader would "
      "(click, focus, increment, decrement, set:NAME=VALUE; NAME* matches a prefix); repeatable\n"
      "  --ui-prefs FILE          the view and accessibility preferences to read and save (the window uses "
      "the user's own file; a screenshot none)\n"
      "  --ui-keys K,K,...        with --ui-screenshot: press keys after the clicks (Tab, Shift+Tab, Up, "
      "Space, Enter, Escape, Ctrl+Tab, ...)\n"
      "  --ui-screenshot FILE.png [--ui-size WxH] [--ui-query TEXT] [--ui-expand GROUP] [--ui-layers "
      "field,nofield,current]  render that screen "
      "to an image\n"
      "  --ui-phase DEG           with --ui-screenshot: the field DEG degrees after the phase a still shows, "
      "paused there; a colour map shows the field's size at that instant instead of its peak (loops)\n"
      "Settings saved for this board in DIR/em-fdtd/settings.json are loaded first; command-line values "
      "win.\n");
  // the donation link (the user's request, 2026-12-26), from the one place the window's link reads it too
  // (the URL ends its line: a terminal that links addresses would take a following period or bracket into it)
  std::fprintf(stderr, "Support this project: %.*s\n  %.*s\n", static_cast<int>(app::kSupportUrl.size()),
               app::kSupportUrl.data(), static_cast<int>(app::kSupportNote.size()), app::kSupportNote.data());
}

const char* tierName(app::Tier t) {
  switch (t) {
  case app::Tier::Essential:
    return "essential";
  case app::Tier::Common:
    return "common";
  case app::Tier::Advanced:
    return "advanced";
  default:
    return "expert";
  }
}

// A number as text with five significant digits, for the messages about far-field frequencies.
std::string shortNumber(double v) {
  char b[32];
  std::snprintf(b, sizeof b, "%.5g", v);
  return b;
}

// One line per far field, the same for a run and for --far-field-at: scripts/keep_fields_check.sh compares
// the two byte for byte, so a change of one is a change of both.
// The parameter is not called far: <windows.h> defines that word as an empty macro.
void printFar(const std::vector<app::FarResult>& results) {
  for (const auto& f : results)
    std::printf(
        "far field at %.5g GHz: directivity %.2f dBi, gain %.2f dBi, realized gain %.2f dBi, radiation "
        "efficiency %.1f %%, S11 %.2f dB\n",
        f.frequencyHz * 1e-9, 10 * std::log10(std::max(f.figures.directivity, 1e-6)),
        10 * std::log10(std::max(f.figures.gain, 1e-6)),
        10 * std::log10(std::max(f.figures.realisedGain, 1e-6)), 100 * f.figures.efficiency, f.s11Db);
}

void listSettings(const app::Settings& s) {
  for (const auto& d : s.defs()) {
    std::string value;
    if (d.kind == app::Kind::Number) {
      char buf[48];
      std::snprintf(buf, sizeof buf, "%g", s.number(d.key));
      value = buf;
    } else {
      value = s.text(d.key);
    }
    std::printf("%-30s %-10s %s%s%s  [%s] %s\n", d.key.c_str(), tierName(d.tier), value.c_str(),
                d.unit.empty() ? "" : " ", d.unit.c_str(), d.group.c_str(), d.help.c_str());
  }
}

// Animates the accumulated phasors in a window until it is closed. Keys: space pause, left/right frequency,
// up/down colour scale, escape quit. Reads `phasors` under the mutex the solver thread also takes.
void runViewer(const fdtd::Grid& g, const viz::Plane& plane, const viz::PhasorAccumulator& phasors,
               std::mutex& phasorMutex, const std::vector<std::uint8_t>& mask, const std::atomic<bool>& done,
               std::atomic<bool>& stop, const sim::RunResult& result) {
  viz::Window window("kicad-em-fdtd", 900, 700);
  std::size_t k = phasors.frequencies() / 2;
  double phase = 0, scaleFactor = 1;
  bool paused = false, jumped = false;
  auto last = std::chrono::steady_clock::now();
  while (!window.shouldClose() && !stop) {
    window.pollEvents();
    for (int key : window.takeKeys()) {
      if (key == GLFW_KEY_SPACE)
        paused = !paused;
      else if (key == GLFW_KEY_LEFT && k > 0)
        --k;
      else if (key == GLFW_KEY_RIGHT && k + 1 < phasors.frequencies())
        ++k;
      else if (key == GLFW_KEY_UP)
        scaleFactor /= 1.25;
      else if (key == GLFW_KEY_DOWN)
        scaleFactor *= 1.25;
      else if (key == GLFW_KEY_ESCAPE)
        stop = true;
    }
    if (done && !jumped) { // the solve finished: jump to the S11 minimum, where the antenna radiates best
      jumped = true;
      std::size_t best = 0;
      for (std::size_t i = 1; i < result.s.s11.size(); ++i)
        if (std::abs(result.s.s11[i]) < std::abs(result.s.s11[best]))
          best = i;
      for (std::size_t i = 0; i < phasors.frequencies(); ++i)
        if (std::abs(phasors.frequencyHz(i) - result.s.frequenciesHz[best]) <
            std::abs(phasors.frequencyHz(k) - result.s.frequenciesHz[best]))
          k = i;
    }
    const auto now = std::chrono::steady_clock::now();
    if (!paused)
      phase += 2 * 3.14159265358979 * 0.5 * std::chrono::duration<double>(now - last).count();
    last = now;

    const VkExtent2D ex = window.extent();
    if (ex.width == 0 || ex.height == 0) {
      std::this_thread::sleep_for(std::chrono::milliseconds(50));
      continue;
    }
    viz::FrameSpec spec;
    spec.canvasWidth = ex.width;
    spec.canvasHeight = ex.height;
    std::uint32_t w = 0, h = 0;
    std::vector<std::uint8_t> rgb;
    {
      std::lock_guard<std::mutex> lock(phasorMutex);
      double peak = 0;
      for (std::size_t v = 0; v < phasors.voxels(); ++v)
        peak = std::max(peak, static_cast<double>(std::abs(phasors.phasor(k, v))));
      spec.colourScale = std::max(peak * scaleFactor, 1e-30);
      rgb = viz::renderFrame(g, plane, phasors, k, phase, spec, mask, w, h);
    }
    window.present(rgb, w, h);
    char title[160];
    std::snprintf(title, sizeof title, "kicad-em-fdtd  Ez  %.3f GHz  %s%s", phasors.frequencyHz(k) * 1e-9,
                  done ? "solve done" : "solving...", paused ? "  [paused]" : "");
    window.setTitle(title);
  }
}

} // namespace

// The device list as text. `backend`: "" lists every device; "vulkan" only the Vulkan ones; "tinygpu" only
// the TinyGPU cards, with no Vulkan call at all (the farm's pre-job check of an eGPU job must not touch the
// Apple GPU, whose turn is another lock: docs/farm.md, "An eGPU on a Mac").
void listDevices(const std::string& backend) {
  const auto devices = backend == "tinygpu" ? std::vector<vkcore::DeviceInfo>{} : vkcore::listDevices();
  std::size_t usableIndex = 0;
  for (const auto& d : devices) {
    const bool ok = vkcore::usable(d);
    std::printf("%s  %s  uuid %s  %s  %.1f GiB  vulkan %u.%u  driver %s%s\n",
                ok ? std::to_string(usableIndex++).c_str() : "-", d.name.c_str(),
                d.uuid.empty() ? "unknown" : d.uuid.c_str(), d.discrete ? "discrete" : "integrated/other",
                static_cast<double>(d.deviceLocalBytes) / (1024.0 * 1024.0 * 1024.0),
                VK_API_VERSION_MAJOR(d.apiVersion), VK_API_VERSION_MINOR(d.apiVersion),
                d.driver.empty() ? "unknown" : d.driver.c_str(),
                ok ? "" : "  (below Vulkan 1.2: not usable)");
  }
  if (devices.empty() && backend != "tinygpu")
    std::printf("no Vulkan devices found\n");
#ifdef FDTD_HAVE_TINYGPU
  // eGPUs through TinyGPU (docs/tinygpu.md), listed from an IOKit scan without opening them; --device takes
  // the uuid. "backend tinygpu" in place of a Vulkan version.
  if (const auto cfg = backend == "vulkan" ? std::nullopt : fdtd_tg::loadHelperConfig())
    for (const auto& c : fdtd_tg::listCards(*cfg)) {
      // each card's own record: its arch, or that it needs setup; where it is; the helper's note
      std::string extra = c.arch.empty() ? "  (needs setup: scripts/tinygpu/setup.sh --card " + c.uuid + ")"
                                         : "  arch " + c.arch;
      if (!c.root.empty())
        extra += "  on " + c.root + (c.enclosure.empty() ? "" : " (" + c.enclosure + ")");
      if (!c.note.empty())
        extra += "  note: " + c.note;
      std::printf("-  %s  uuid %s  discrete  %.1f GiB  backend tinygpu  driver tinygrad TinyGPU%s\n",
                  c.name.c_str(), c.uuid.c_str(), c.vramBytes / (1024.0 * 1024.0 * 1024.0), extra.c_str());
    }
#endif
}

// --json: stdout carries exactly one JSON document. The human text of a run (printf all over this file) is
// moved to stderr by pointing file descriptor 1 at stderr; the document goes to a copy of the real stdout.
FILE* jsonOut = nullptr;

void startJson() {
  std::fflush(stdout);
  const int copy = dup(1);
  if (copy < 0) // no descriptor to spare: leave stdout alone, the document goes where it always went
    return;
  jsonOut = fdopen(copy, "w");
  if (!jsonOut) {
    close(copy);
    return;
  }
  dup2(2, 1);
}

void emitJson(const std::string& document) {
  std::fputs(document.c_str(), jsonOut ? jsonOut : stdout);
  std::fputc('\n', jsonOut ? jsonOut : stdout);
  std::fflush(jsonOut ? jsonOut : stdout);
}

// The end of a run the card guard stopped (docs/tinygpu.md, "Card guard"): the integer marker line and the
// text for people on stderr (in both modes: with --json stdout stays one document), a line saying where the
// run stopped, the --json document, and exit status 77 (app::kExitCardGuard: lesson 63, an outcome is a
// code). `checkpointDir` is empty when no checkpoint was written; `steps` the step the run stopped at (0
// before the first; empty when not known: the --json document then says null); `checkpointDirGiven` whether
// --checkpoint-dir was given; `earlier` what finished before this solve (app::cardGuardStateLine). The card
// may still be powered: the text says to switch the enclosure off.
int cardGuardExit(const sim::DeviceAlarm& a, std::optional<std::size_t> steps, const std::string& runDir,
                  const std::string& checkpointDir, const std::string& state, const std::string& card,
                  bool json, const std::string& testData, bool checkpointDirGiven,
                  app::EarlierWork earlier = {}) {
  if (!testData.empty()) // the marker's context: a stop from a TEST data file never passes for a real one
    std::fprintf(stderr, "card guard: TEST data file: %s (its limits may only tighten the installed ones)\n",
                 testData.c_str());
  std::fprintf(stderr, "%s\n%s\n", app::cardGuardMarker(a).c_str(),
               app::cardGuardText(a, card, testData).c_str());
  std::printf("%s\n",
              app::cardGuardStateLine(state, steps, checkpointDir, checkpointDirGiven, earlier).c_str());
  if (json)
    emitJson(
        app::clijson::cardGuardStopped(FDTD_VERSION, runDir, steps, checkpointDir, state, a, card, testData));
  return app::kExitCardGuard;
}

// What the catch of a card guard refusal can say of the saved state: "kept" when the checkpoint folder holds
// a checkpoint (a resume refused at its start leaves it as it was), else "none".
std::string_view savedStateIn(const std::string& checkpointDir) {
  std::error_code ec;
  if (!checkpointDir.empty() && (fs::exists(fs::path(checkpointDir) / "ckpt.a", ec) ||
                                 fs::exists(fs::path(checkpointDir) / "ckpt.b", ec)))
    return "kept";
  return "none";
}

app::clijson::DeviceRow deviceRow(const vkcore::DeviceInfo& d, std::optional<int> index) {
  app::clijson::DeviceRow r;
  r.index = index;
  r.name = d.name;
  r.uuid = d.uuid;
  r.driver = d.driver;
  r.memoryBytes = d.deviceLocalBytes;
  r.vulkanMajor = VK_API_VERSION_MAJOR(d.apiVersion);
  r.vulkanMinor = VK_API_VERSION_MINOR(d.apiVersion);
  r.discrete = d.discrete;
  r.usable = vkcore::usable(d);
  return r;
}

// The device list as one JSON document; `backend` filters it as in listDevices.
std::string devicesJson(const std::string& backend) {
  std::vector<app::clijson::DeviceRow> rows;
  int usableIndex = 0;
  if (backend != "tinygpu")
    for (const auto& d : vkcore::listDevices())
      rows.push_back(deviceRow(d, vkcore::usable(d) ? std::optional<int>(usableIndex++) : std::nullopt));
#ifdef FDTD_HAVE_TINYGPU
  if (const auto cfg = backend == "vulkan" ? std::nullopt : fdtd_tg::loadHelperConfig())
    for (const auto& c : fdtd_tg::listCards(*cfg)) {
      app::clijson::DeviceRow r;
      r.name = c.name;
      r.uuid = c.uuid;
      r.driver = "tinygrad TinyGPU";
      r.memoryBytes = static_cast<std::uint64_t>(c.vramBytes);
      r.discrete = true;
      r.usable = !c.arch.empty() && !c.duplicate; // its kernels are compiled (setup ran) and it can be chosen
      r.backend = "tinygpu";
      r.arch = c.arch;
      r.root = c.root;
      r.enclosure = c.enclosure;
      r.note = c.note;
      rows.push_back(r);
    }
#endif
  return app::clijson::devicesList(FDTD_VERSION, rows);
}

int main(int argc, char** argv) {
  // Progress lines should appear even if the run is killed. The MSVC runtime rejects a zero buffer size with
  // _IOLBF (it aborts) and treats _IOLBF as full buffering, so there stdout is unbuffered.
#ifdef _WIN32
  std::setvbuf(stdout, nullptr, _IONBF, 0);
#else
  std::setvbuf(stdout, nullptr, _IOLBF, 0);
#endif
  bool jsonMode = false, wantS11 = false;
  for (int i = 1; i < argc; ++i) {
    jsonMode = jsonMode || std::string(argv[i]) == "--json";
    wantS11 = wantS11 || std::string(argv[i]) == "--s11";
  }
  if (jsonMode)
    startJson();
  // Every failure in --json mode is a document on stdout too, so a caller never has to read stderr.
  auto fail = [&](int code, const std::string& message) {
    if (jsonMode)
      emitJson(app::clijson::error(FDTD_VERSION, message));
    else // a refusal without a reason is no refusal a person can act on
      std::fprintf(stderr, "emfdtd: %s\n", message.c_str());
    return code;
  };
  // what the catch of a card guard refusal reports: the card and the checkpoint folder, set once known
  // and the card guard's TEST data file ("" for a normal run: app::chooseGuardData)
  std::string guardCard, guardCheckpointDir, guardTestData;
  bool guardCheckpointGiven = false; // --checkpoint-dir was on the command line
  bool guardFirstSolveDone = false;  // the far field's first solve finished (a later refusal's words say so)
  try {
    if (argc < 2) {
      usage();
      return fail(2, "no arguments; usage is on stderr");
    }
    if (std::string(argv[1]) == "--run-info") { // a saved run folder as JSON: no solve, no GPU, no window
      if (argc < 3) {
        usage();
        return fail(2, "--run-info needs a run folder");
      }
      try {
        emitJson(app::clijson::runInfo(FDTD_VERSION, argv[2], wantS11));
        return 0;
      } catch (const std::exception& e) {
        emitJson(app::clijson::error(FDTD_VERSION, e.what()));
        return 1;
      }
    }
    if (std::string(argv[1]) == "--far-field-at") { // from a recording: no solve, no GPU, no grid
      if (argc < 4) {
        usage();
        return fail(2, "--far-field-at needs a run folder and frequencies in GHz");
      }
      const auto hz = app::parseGhzList(argv[3]);
      if (hz.empty())
        return fail(2, "--far-field-at needs frequencies in GHz");
      const app::FarRecording recording(fs::path(argv[2]) / "fields" / "ntff_time.f16");
      // the sweep and not the excited band: outside it the pulse has little energy and the figures are noise
      const auto& swept = recording.run().s.frequenciesHz;
      for (double f : hz)
        if (swept.empty() || f < swept.front() || f > swept.back())
          return fail(2, "the far-field frequency " + std::to_string(f * 1e-9) +
                             " GHz is outside the sweep the run reported");
      printFar(recording.farField(hz));
      return 0;
    }
    if (std::string(argv[1]) == "--build-info") {
      // the build identity, read per line by scripts/solver_rev_check.py and the farm (farm/solver_rev.py),
      // then the exit statuses this build raises (app/exit_codes.hpp; DISK-GATING-DESIGN.md, section 2)
      std::printf("%s\n%s\n%s\n", app::buildInfoLine().c_str(), app::exitsLine().c_str(),
                  std::string(app::cardLinesLine()).c_str());
      return 0;
    }
    if (std::string(argv[1]) == "--version") {
      std::printf("emfdtd %s\n", FDTD_VERSION);
      return 0;
    }
    if (std::string(argv[1]) == "--list-devices") {
      std::string backend; // --backend vulkan|tinygpu: only that kind (docs/cli-json.md)
      for (int i = 2; i + 1 < argc; ++i)
        if (std::string(argv[i]) == "--backend")
          backend = argv[i + 1];
      if (!backend.empty() && backend != "vulkan" && backend != "tinygpu")
        return fail(2, "--backend takes vulkan or tinygpu");
      if (jsonMode)
        emitJson(devicesJson(backend));
      else
        listDevices(backend);
      return 0;
    }
    if (std::string(argv[1]) == "--tinygpu-check") { // the TinyGPU helper's own checks (docs/tinygpu.md)
#ifdef FDTD_HAVE_TINYGPU
      const fdtd_tg::HelperReport report = fdtd_tg::checkHelper();
      app::clijson::TinygpuCheck doc{report.configured, report.ok(),    report.python,
                                     report.cache,      report.package, {}};
      for (const auto& c : report.checks) {
        doc.checks.push_back({c.id, c.detail, c.fix, c.ok});
        std::printf("%-8s %-9s %s\n", c.ok ? "OK" : "PROBLEM", c.id.c_str(), c.detail.c_str());
        if (!c.ok && !c.fix.empty())
          std::printf("%-18s what to do: %s\n", "", c.fix.c_str());
      }
      if (jsonMode)
        emitJson(app::clijson::tinygpuCheck(FDTD_VERSION, doc));
      return report.ok() ? 0 : 1;
#else
      return fail(1, "this build has no TinyGPU back end (macOS only)");
#endif
    }
    const app::Catalog catalog =
        app::Catalog::load(core::resourceDir("data", FDTD_DATA_DIR) + "/radio_profiles.json");
    app::Settings settings(catalog);
    if (std::string(argv[1]) == "--list-settings") {
      if (jsonMode)
        emitJson(app::clijson::settingsList(FDTD_VERSION, settings));
      else
        listSettings(settings);
      return 0;
    }
    const fs::path snapshotPath = argv[1];
    fs::path projectDir = fs::absolute(snapshotPath).parent_path();
    std::string profileArg;
    std::vector<std::pair<std::string, std::string>> sets;
    std::vector<board::RefineBox> refine;
    std::string meshEdges;    // --mesh-edges FILE: the conductor edges for scripts/crosscheck_copper.py
    std::string gridLinesOut; // --grid-lines-out FILE: x and y lines at full precision (for --fixed-lines)
    double refineGaps = 0;    // cells across each narrow gap near a port; 0: only list the suggestions
    board::Selection selection;
    std::set<std::string> pickedNets, extraGround;
    app::SweepSpec sweepSpec;
    std::string sweepValuesText, probesText;
    bool exportAfterRun = false;
    std::vector<std::array<float, 2>> clicks; // in the order given
    std::vector<std::string> a11yActs;        // --ui-a11y-act KIND:NAME, in the order given
    std::vector<std::string> keyPresses;      // --ui-keys, one chord each ("Shift+Tab")
    std::string prefsFlag;                    // --ui-prefs FILE
    std::vector<board::GeometryOverride> geomOverrides;
    int frameCount = 0;
    std::string checkpointDir;
    double checkpointEvery = 300;
    bool resumeRun = false, keepFields = false, farFieldFlag = false;
    bool view = false, dryRun = false, uiMode = false, autorun = false;
    std::string shotFile, shotQuery, shotExpand, shotTab;
    std::string shotReload;
    bool shotRun = false, showSettings = false, hideControls = false;
    int benchFrames = 0;
    int windowFrames = 0; // --ui-frames: measure this many window frames, then exit
    bool softUi = false;  // --cpu-ui: draw the UI with the CPU rasteriser
    std::string shotTheme, a11yDump;
    std::string layersFlag;
    int legendsFlag = -1;               // -1 default, 0 collapsed, 1 expanded
    std::optional<double> shotPhaseDeg; // --ui-phase DEG: a still at that phase after the dominant one
    std::uint32_t shotW = 1280, shotH = 800;
    std::string backendFlag, openRunDir, farmResultDir;
    // Which GPU (index or UUID prefix from --list-devices). Machine-specific, so a flag and an environment
    // variable, not a setting. A named device that cannot be used is an error, never a silent CPU fallback.
    std::string deviceSel = std::getenv("EMFDTD_DEVICE") ? std::getenv("EMFDTD_DEVICE") : "";
    int pruneKeep = -1;
    std::string threadsFlag; // --threads: this run's thread count (src/core/parallel.hpp)
    for (int i = 2; i < argc; ++i) {
      const std::string a = argv[i];
      auto next = [&]() -> const char* {
        if (i + 1 >= argc)
          throw std::runtime_error("missing value after " + a);
        return argv[++i];
      };
      if (a == "--project-dir")
        projectDir = next();
      else if (a == "--profile")
        profileArg = next();
      else if (a == "--set") {
        const std::string kv = next();
        const auto eq = kv.find('=');
        if (eq == std::string::npos)
          throw std::runtime_error("--set needs KEY=VALUE, got '" + kv + "'");
        sets.push_back({kv.substr(0, eq), kv.substr(eq + 1)});
      } else if (a == "--include") {
        selection.all = false;
        std::stringstream ss(next());
        for (std::string ref; std::getline(ss, ref, ',');)
          selection.owners.insert(ref);
      } else if (a ==
                 "--sweep") { // KEY=a,b,c or KEY=start:stop:count: one run per value, S11 curves overlaid
        const std::string kv = next();
        const auto eq = kv.find('=');
        if (eq == std::string::npos)
          throw std::runtime_error("--sweep needs KEY=a,b,c or KEY=start:stop:count, got '" + kv + "'");
        sweepSpec.key = kv.substr(0, eq);
        sweepValuesText = kv.substr(eq + 1);
        sweepSpec.values = app::parseSweepValues(sweepValuesText);
      } else if (a == "--probes") { // x,y,z;x,y,z in mm (board coordinates, z above the bottom copper)
        probesText = next();
      } else if (a == "--ui-click") { // X,Y in window pixels, after the tab is selected; may be repeated
        clicks.push_back({0, 0});
        std::sscanf(next(), "%f,%f", &clicks.back()[0], &clicks.back()[1]);
      } else if (a == "--ui-export") { // after the run: write the 3D volume for ParaView (and the isosurface)
        exportAfterRun = true;
      } else if (a == "--geom") { // NET.x=MM or NET.y=MM: stretch a net's copper (solver side only)
        geomOverrides.push_back(board::parseGeometryOverride(next()));
      } else if (a ==
                 "--nets") { // net-driven selection: the parts and nets they reach follow (board/netwalk.hpp)
        std::stringstream ss(next());
        for (std::string n; std::getline(ss, n, ',');)
          pickedNets.insert(n);
      } else if (a == "--ground-nets") { // added to the ground and plane nets guessed from names and areas
        std::stringstream ss(next());
        for (std::string n; std::getline(ss, n, ',');)
          extraGround.insert(n);
      } else if (a ==
                 "--part") { // REF=open | short | fit | r600,l100n,c0.2p (a two-terminal part's treatment)
        const std::string kv = next();
        const auto eq = kv.find('=');
        if (eq == std::string::npos)
          throw std::runtime_error("--part needs REF=open|short|fit|r<ohm>,l<henry>,c<farad>, got '" + kv +
                                   "'");
        board::PartTreatment t;
        std::stringstream ss(kv.substr(eq + 1));
        for (std::string tok; std::getline(ss, tok, ',');) {
          if (tok == "open")
            t.state = board::PartTreatment::State::Open;
          else if (tok == "short")
            t.state = board::PartTreatment::State::Short;
          else if (tok == "fit")
            t.fitDnp = true;
          else if (tok.size() > 1 && (tok[0] == 'r' || tok[0] == 'l' || tok[0] == 'c')) {
            const std::string v = tok.substr(1);
            const auto x = tok[0] == 'r'   ? board::parseResistance(v)
                           : tok[0] == 'l' ? board::parseInductance(v + (v.back() == 'H' ? "" : "H"))
                                           : board::parseCapacitance(v);
            if (!x)
              throw std::runtime_error("--part: cannot read '" + tok + "'");
            t.state = board::PartTreatment::State::Values;
            (tok[0] == 'r' ? t.r : tok[0] == 'l' ? t.l : t.c) = x;
          } else
            throw std::runtime_error("--part: unknown '" + tok + "'");
        }
        selection.parts[kv.substr(0, eq)] = t;
      } else if (a == "--body") { // REF=ignore | metal | dielectric:EPS (a part's body treatment)
        const std::string kv = next();
        const auto eq = kv.find('=');
        if (eq == std::string::npos)
          throw std::runtime_error("--body needs REF=ignore|metal|dielectric:EPS[:TAND], got '" + kv + "'");
        const std::string what = kv.substr(eq + 1);
        board::BodyTreatment t;
        if (what == "ignore")
          t.kind = board::BodyKind::Ignore;
        else if (what == "metal")
          t.kind = board::BodyKind::Metal;
        else if (what.rfind("dielectric:", 0) == 0) {
          t.kind = board::BodyKind::Dielectric;
          t.epsilonR = std::atof(what.c_str() + 11);
          if (const auto colon = what.find(':', 11); colon != std::string::npos) {
            t.lossTangent = std::atof(what.c_str() + colon + 1);
            if (!(t.lossTangent >= 0.0))
              throw std::runtime_error("--body: loss tangent must not be negative, got '" + what + "'");
          }
          if (!(t.epsilonR >= 1.0))
            throw std::runtime_error("--body: permittivity must be at least 1, got '" + what + "'");
        } else
          throw std::runtime_error("--body needs REF=ignore|metal|dielectric:EPS[:TAND], got '" + kv + "'");
        t.label = selection.bodies[kv.substr(0, eq)].label; // keep a label given earlier
        selection.bodies[kv.substr(0, eq)] = t;
      } else if (a == "--body-label") { // REF=TEXT: how well that body model matches a datasheet (run notes)
        const std::string kv = next();
        const auto eq = kv.find('=');
        if (eq == std::string::npos)
          throw std::runtime_error("--body-label needs REF=TEXT, got '" + kv + "'");
        selection.bodies[kv.substr(0, eq)].label = kv.substr(eq + 1);
      } else if (a == "--refine-gaps") {
        refineGaps = std::atof(next());
        if (!(refineGaps >= 2)) // nan too
          throw std::runtime_error("--refine-gaps needs a number of cells across the gap, at least 2");
      } else if (a ==
                 "--fixed-lines") { // an experiment option (docs/PLAN.md item 3): lines verbatim in a box
        // One box only: a second box's splice would replace the first's lines wherever their spans overlap.
        if (!selection.fixedLines.empty())
          throw std::runtime_error("--fixed-lines takes one box; give it once");
        selection.fixedLines.push_back(app::readFixedLines(next()));
      } else if (a == "--refine") {
        std::array<std::string, 5> v;
        for (std::string& x : v)
          x = next();
        refine.push_back(app::parseRefineBox(v));
      } else if (a == "--device")
        deviceSel = next();
      else if (a == "--threads")
        threadsFlag = next();
      else if (a == "--cpu" || a == "--gpu")
        backendFlag = a.substr(2);
      else if (a == "--view")
        view = true;
      else if (a == "--frames")
        frameCount = std::atoi(next());
      else if (a == "--dry-run")
        dryRun = true;
      else if (a == "--mesh-edges")
        meshEdges = next();
      else if (a == "--grid-lines-out")
        gridLinesOut = next();
      else if (a == "--keep-fields")
        keepFields = true;
      else if (a ==
               "--far-field") { // MODE[:GHZ,...]: shorthand for the two settings, so nothing else knows it
        const std::string v = next();
        const auto colon = v.find(':');
        sets.emplace_back("far_field_mode", v.substr(0, colon));
        if (colon != std::string::npos)
          sets.emplace_back("far_field_ghz", v.substr(colon + 1));
        farFieldFlag = true;
      } else if (a == "--checkpoint-dir") {
        checkpointDir = next();
        guardCheckpointGiven = true;
      } else if (a == "--checkpoint-every")
        checkpointEvery = std::atof(next());
      else if (a == "--resume")
        resumeRun = true;
      else if (a == "--ui")
        uiMode = true;
      else if (a == "--autorun")
        autorun = true;
      else if (a == "--ui-screenshot")
        shotFile = next();
      else if (a == "--ui-size") {
        std::sscanf(next(), "%ux%u", &shotW, &shotH);
      } else if (a == "--ui-query")
        shotQuery = next();
      else if (a == "--ui-expand")
        shotExpand = next();
      else if (a == "--ui-tab")
        shotTab = next();
      else if (a == "--ui-run")
        shotRun = true;
      else if (a ==
               "--open-run") // show a saved run (its folder) without solving; needs --ui or --ui-screenshot
        openRunDir = next();
      else if (a == "--ui-reload") // as if KiCad exported this board after --ui-run (screenshots)
        shotReload = next();
      else if (a == "--ui-farm-result") // show the S11 of a fetched farm job (screenshots)
        farmResultDir = next();
      else if (a == "--prune-runs") // delete the field data of all but the newest N saved runs, then exit
        pruneKeep = std::atoi(next());
      else if (a == "--ui-a11y-dump")
        a11yDump = next();
      else if (a == "--ui-prefs")    // the personal preferences file to read and write (checks; default: none
        prefsFlag = next();          // for --ui-screenshot, the user's own file for --ui)
      else if (a == "--ui-a11y-act") // what a screen reader would ask of a named control (checks)
        a11yActs.emplace_back(next());
      else if (a == "--ui-keys") { // key presses after the clicks and actions (checks): "Tab,Shift+Tab,Space"
        std::stringstream list(next());
        for (std::string chord; std::getline(list, chord, ',');)
          keyPresses.push_back(chord);
      } else if (a == "--ui-theme")
        shotTheme = next();
      else if (a == "--ui-layers")
        layersFlag = next();
      else if (a == "--ui-legends")
        legendsFlag = std::string(next()) == "open" ? 1 : 0;
      else if (a ==
               "--ui-phase") { // a still at DEG after the field's dominant phase, colour maps instantaneous
        const char* text = next();
        char* end = nullptr;
        const double deg = std::strtod(text, &end);
        if (end == text || *end != '\0' || !std::isfinite(deg))
          return fail(2, std::string("--ui-phase needs a number of degrees, not '") + text + "'");
        shotPhaseDeg = deg;
      } else if (a == "--ui-frames")
        windowFrames = std::atoi(next());
      else if (a == "--cpu-ui")
        softUi = true;
      else if (a == "--ui-bench")
        benchFrames = std::atoi(next());
      else if (a == "--ui-show-settings")
        showSettings = true;
      else if (a == "--ui-hide-controls")
        hideControls = true;
      else if (a == "--json")
        ; // read before the loop: the document goes to stdout, everything else to stderr
      else {
        usage();
        return fail(2, "unknown option " + a + "; usage is on stderr");
      }
    }
    if (jsonMode && (uiMode || !shotFile.empty() || view || !sweepSpec.key.empty() || pruneKeep >= 0))
      return fail(2,
                  "--json covers --list-settings, --list-devices, --run-info, --dry-run and a headless run, "
                  "not the window, --view, --sweep or --prune-runs");

    if (keepFields && (uiMode || !shotFile.empty() || !sweepSpec.key.empty() || pruneKeep >= 0))
      return fail(2, "--keep-fields is for a headless run: the window keeps its field data by the setting "
                     "'save_fields', and a sweep does not keep fields");
    // not implied: the farm worker returns the field files only when it sees --keep-fields itself
    if (farFieldFlag && !keepFields && !dryRun && !uiMode && shotFile.empty() && sweepSpec.key.empty())
      return fail(2, "--far-field needs --keep-fields in a headless run (a far field is field data)");
    if (resumeRun && checkpointDir.empty())
      return fail(2, "--resume needs --checkpoint-dir DIR (the folder the checkpoints are in)");
    if (!checkpointDir.empty() && (uiMode || !shotFile.empty() || view || frameCount > 0 ||
                                   !sweepSpec.key.empty() || pruneKeep >= 0 || dryRun))
      return fail(2, "--checkpoint-dir is for a headless run without animation views: the window, --view, "
                     "--frames, --sweep and --dry-run keep phasor lists or do not solve, which a checkpoint "
                     "does not cover");
    if (!checkpointDir.empty() && !(checkpointEvery > 0))
      return fail(2, "--checkpoint-every needs a number of seconds above 0");

    const app::ProjectPaths paths(projectDir);
    if (pruneKeep >= 0) {
      const app::PruneResult pruned =
          app::pruneFields(paths.resultsRoot, static_cast<std::size_t>(pruneKeep));
      std::printf("removed the field data of all but the newest %d runs: %.1f MB freed (S11 and summaries "
                  "kept)\n",
                  pruneKeep, static_cast<double>(pruned.freedBytes) / 1e6);
      for (const std::string& f : pruned.failed) // every run that could not be finished, then a failure
        std::fprintf(stderr, "emfdtd: not pruned: %s\n", f.c_str());
      return pruned.failed.empty() ? 0 : 1;
    }
    // The person's view and accessibility settings (for every board), then this board's saved settings, then
    // the command line on top. Only the window reads them: an image for a check stays the same on every
    // machine unless the check names a file.
    fs::path prefsFile;
    if (!prefsFlag.empty())
      prefsFile = prefsFlag;
    else if (uiMode && shotFile.empty())
      prefsFile = app::userConfigDir() / "preferences.json";
    if (!prefsFile.empty() && fs::exists(prefsFile)) {
      std::vector<std::string> problems;
      settings.fromJson(slurp(prefsFile), problems, app::Scope::Personal);
      for (const auto& p : problems)
        std::printf("preferences file: %s\n", p.c_str());
    }
    // A run without a preferences file (headless, a screenshot) still takes the machine keys from the
    // person's own file: they set how the run uses this computer and never its numbers or images.
    if (prefsFile.empty()) {
      const fs::path own = app::userConfigDir() / "preferences.json";
      if (fs::exists(own)) {
        std::vector<std::string> problems;
        settings.fromJson(slurp(own), problems, app::Scope::Machine);
        for (const auto& p : problems)
          std::printf("preferences file: %s\n", p.c_str());
      }
    }
    if (fs::exists(paths.settingsFile)) {
      std::vector<std::string> problems;
      settings.fromJson(slurp(paths.settingsFile), problems, app::Scope::Board);
      for (const auto& p : problems)
        std::printf("settings file: %s\n", p.c_str());
    }
    if (!profileArg.empty()) {
      const auto colon = profileArg.find(':');
      settings.selectProfile(profileArg.substr(0, colon),
                             colon == std::string::npos ? "" : profileArg.substr(colon + 1));
    }
    for (const auto& [key, value] : sets) {
      char* end = nullptr;
      const double number = std::strtod(value.c_str(), &end);
      settings.set(key, settings.def(key).kind == app::Kind::Number && end != value.c_str() && *end == 0
                            ? app::Value(number)
                            : app::Value(value));
    }
    if (!backendFlag.empty())
      settings.set("backend", backendFlag);
    // The thread count for everything this process runs: --threads, then EMFDTD_THREADS, then the setting.
    try {
      const char* env = std::getenv("EMFDTD_THREADS");
      core::setThreadSources(threadsFlag, env ? env : "");
      // A CPU-queue grant below an explicit request lowers it (src/core/parallel.hpp): said once, on stderr,
      // because stdout may be the --json document.
      const std::string grantNote =
          core::threadGrantNote(core::applyThreadSetting(settings.text("cpu_threads")));
      if (!grantNote.empty())
        std::fprintf(stderr, "%s\n", grantNote.c_str());
    } catch (const std::invalid_argument& e) {
      return fail(2, e.what());
    }

    const std::string snapshotText = slurp(snapshotPath); // the file may hold another board when the run ends
    auto snap = board::parseSnapshot(snapshotText);
    std::vector<std::string> geomNotes; // every override is printed and goes into the run summary
    if (!geomOverrides.empty()) {
      geomNotes = board::applyGeometryOverrides(snap, geomOverrides);
      for (const std::string& n : geomNotes)
        std::fprintf(stderr, "%s\n", n.c_str());
    }
    if (!pickedNets
             .empty()) { // net-driven selection: walk from the picked nets, then keep only what it reaches
      auto ground = board::guessGroundNets(snap);
      ground.insert(extraGround.begin(), extraGround.end());
      const auto walk = board::walkNets(snap, pickedNets, ground, selection.parts);
      board::applyNetSelection(selection, walk, ground);
      for (const std::string& n : selection.netNotes)
        std::fprintf(stderr, "%s\n", n.c_str());
    }
    selection.refine.insert(selection.refine.end(), refine.begin(), refine.end()); // the typed boxes
    refine.clear();
    std::vector<std::string> refineNotes; // suggestions that are listed but not applied
    {
      const auto suggestions = board::suggestRefinement(snap, selection, refineGaps > 0 ? refineGaps : 6.0);
      for (const auto& g : suggestions) {
        if (refineGaps > 0 && !(uiMode || !shotFile.empty())) {
          selection.refine.push_back(g.box);
          geomNotes.push_back("refinement (--refine-gaps " + std::to_string(static_cast<int>(refineGaps)) +
                              "): " + g.reason);
        } else {
          refineNotes.push_back("refinement suggestion, not applied: " + g.reason +
                                " (apply with --refine-gaps 6; the window applies it unless switched off)");
        }
      }
    }
    if (uiMode || !shotFile.empty()) {
#ifdef FDTD_HAVE_TINYGPU
      // The window's device picker does not list TinyGPU cards yet (docs/PLAN.md "TinyGPU back end", phase
      // 8).
      if (fdtd_tg::isCardSelector(deviceSel))
        throw std::runtime_error(
            "the window cannot run on a TinyGPU card yet; run without --ui (docs/tinygpu.md)");
#endif
      std::shared_ptr<vkcore::Context> ctxHolder;
      auto chooseBackend = [&](const std::string& requested) {
        ui::Backend b;
        if (requested != "cpu" && !ctxHolder) {
          try {
            ctxHolder = std::make_shared<vkcore::Context>(vkcore::ContextOptions{.device = deviceSel});
          } catch (const std::exception&) {
            if (requested == "gpu" || !deviceSel.empty())
              throw;
          }
        }
        if (requested != "cpu" && ctxHolder) {
          b.gpu = true;
          b.name = std::string("GPU (") + ctxHolder->properties().deviceName + ")";
          b.details = ctxHolder->floatControls();
          b.deviceBytes = static_cast<double>(ctxHolder->deviceLocalBytes());
          b.unified = ctxHolder->unifiedMemory();
          auto ctx = ctxHolder;
          b.factory = [ctx](fdtd::Solver<float>& s) { return std::make_unique<fdtd_vk::GpuEngine>(*ctx, s); };
        } else {
          b.name = "CPU reference";
          b.factory = sim::makeCpuEngine;
        }
        return b;
      };
      ui::Env env{catalog,   settings,      snap, snapshotPath.string(), snapshotText, paths,
                  selection, chooseBackend, 1.0f};
      env.hostRam = hostRamForRun;
      if (!shotFile.empty()) { // render one screen to an image, no window
        ui::Ui screen(std::move(env));
        screen.setHeadless(shotW, shotH);
        if (!prefsFile.empty())
          screen.setPreferencesFile(prefsFile);
        if (!openRunDir.empty()) {
          std::vector<std::uint8_t> warm;
          screen.frame(0.0, shotW, shotH, warm); // a first frame, so the widgets exist
          if (!screen.openRun(openRunDir)) {
            std::fprintf(stderr, "emfdtd: %s\n", screen.statusMessage().c_str());
            return 1;
          }
        }
        if (!shotQuery.empty())
          screen.setSearch(shotQuery);
        if (!shotExpand.empty())
          screen.expandGroup(shotExpand);
        screen.setPanels(showSettings, !hideControls);
        screen.setAccessWanted(!a11yDump.empty() || !a11yActs.empty());
        screen.setLayers(layersFlag);
        if (!probesText.empty())
          screen.setProbes(probesText);
        if (legendsFlag >= 0)
          screen.setLegends(legendsFlag == 1);
        if (!shotTheme.empty())
          screen.setTheme(shotTheme);
        if (shotPhaseDeg)
          screen.setShotPhase(*shotPhaseDeg);
        screen.setAdaptive(benchFrames >
                           0); // still images render at full size; the benchmark measures the adaptive path
        std::vector<std::uint8_t> rgba;
        for (double t : {0.0, 1.0, 1.5, 2.0}) // a few frames: the model is prepared after a short settle time
          screen.frame(t, shotW, shotH, rgba);
        if (shotRun) { // run to the end (or 5 minutes), then capture
          screen.start();
          const auto begin = std::chrono::steady_clock::now();
          double t = 3.0;
          // until it is done, a dialog asks, or nothing runs and nothing waits to
          while (!screen.finished() && !screen.asking() && (screen.busy() || screen.waiting()) &&
                 std::chrono::steady_clock::now() - begin < std::chrono::minutes(5)) {
            screen.frame(t += 0.1, shotW, shotH, rgba);
            std::this_thread::sleep_for(std::chrono::milliseconds(100));
            if (!shotReload.empty() && screen.waiting())
              break; // the new export comes while the run waits
          }
          if (!shotReload.empty()) {
            screen.frame(t += 0.1, shotW, shotH, rgba);
            std::string text = slurp(shotReload);
            auto board = board::parseSnapshot(text);
            screen.setSnapshot(std::move(board), std::move(text));
            for (int n = 0; n < 8; ++n)
              screen.frame(t += 0.1, shotW, shotH, rgba);
          }
        }
        if (!sweepSpec.key.empty()) { // run the sweep to the end, show its overlay in the S11 tab
          screen.sweepNow(sweepSpec.key, sweepValuesText);
          screen.selectTab("S11 plot");
          screen.setLayers("sweep");
          for (int n = 0; n < 4; ++n)
            screen.frame(50.0 + 0.1 * n, shotW, shotH, rgba);
        }
        if (!farmResultDir.empty())
          screen.openFarmResult(farmResultDir);
        if (!shotTab.empty())
          screen.selectTab(shotTab);
        for (int n = 0; n < 16;
             ++n) { // frames for the camera to settle (auto-fit eases towards the activity)
          screen.frame(100.0 + 0.1 * n, shotW, shotH, rgba);
          if (shotTab == "Farm") // its data comes from the farm tool in the background: give it time
            std::this_thread::sleep_for(std::chrono::milliseconds(150));
        }
        if (exportAfterRun) {
          screen.exportVolume();
          std::printf("%s\n", screen.statusMessage().c_str());
        }
        double clickAt = 120.0;
        for (const auto& [x, y] : clicks) { // a left click, then a few frames for the result to settle
          screen.pressAt(x, y);
          screen.frame(clickAt, shotW, shotH, rgba);
          screen.frame(clickAt + 0.1, shotW, shotH, rgba);
          screen.releaseMouse();
          for (int n = 0; n < 4; ++n) {
            screen.frame(clickAt + 0.2 + 0.1 * n, shotW, shotH, rgba);
            if (shotTab == "Farm") // a button there may start the farm tool: give it time to answer
              std::this_thread::sleep_for(std::chrono::milliseconds(400));
          }
          clickAt += 1;
        }
        int a11yProblems = 0;
        for (const std::string& act : a11yActs) { // as a screen reader would ask: by name, on the last frame
          const auto colon = act.find(':');
          const std::string kind = act.substr(0, colon),
                            rest = colon == std::string::npos ? "" : act.substr(colon + 1);
          viz::access::Action request;
          std::string name = rest;
          if (kind == "click")
            request.kind = viz::access::Action::Kind::Click;
          else if (kind == "focus")
            request.kind = viz::access::Action::Kind::Focus;
          else if (kind == "increment")
            request.kind = viz::access::Action::Kind::Increment;
          else if (kind == "decrement")
            request.kind = viz::access::Action::Kind::Decrement;
          else if (kind == "set") { // set:NAME=VALUE
            request.kind = viz::access::Action::Kind::SetValue;
            const auto eq = rest.rfind('=');
            name = rest.substr(0, eq);
            request.text = eq == std::string::npos ? "" : rest.substr(eq + 1);
          } else {
            std::fprintf(
                stderr,
                "emfdtd: --ui-a11y-act: unknown kind '%s' (click, focus, increment, decrement, set)\n",
                kind.c_str());
            return 2;
          }
          const viz::access::Node* target = nullptr;
          for (const viz::access::Node& n : screen.accessTree().nodes()) // the control, not a heading
            if ((n.name == name || (name.ends_with('*') &&
                                    n.name.starts_with(std::string_view(name).substr(0, name.size() - 1)))) &&
                (!target || (viz::access::interactive(n.role) && !viz::access::interactive(target->role))))
              target = &n;
          if (!target) {
            std::fprintf(stderr, "emfdtd: --ui-a11y-act: no control named \"%s\"\n", name.c_str());
            ++a11yProblems;
            continue;
          }
          std::printf("a11y-act %s \"%s\" at %.0f,%.0f size %.0fx%.0f\n", kind.c_str(), name.c_str(),
                      target->x, target->y, target->w, target->h);
          request.id = target->id;
          screen.perform({request});
          for (int n = 0; n < 6; ++n)
            screen.frame(clickAt + 0.1 * n, shotW, shotH, rgba);
          clickAt += 1;
        }
        for (const std::string& chord :
             keyPresses) { // "Ctrl+Shift+Tab": modifiers, then the key's ImGui name
          ImGuiIO& io = ImGui::GetIO();
          std::vector<ImGuiKey> mods;
          std::string keyName = chord;
          for (const auto& [prefix, mod] : {std::pair<const char*, ImGuiKey>{"Ctrl+", ImGuiMod_Ctrl},
                                            {"Shift+", ImGuiMod_Shift},
                                            {"Alt+", ImGuiMod_Alt}})
            for (auto at = keyName.find(prefix); at == 0; at = keyName.find(prefix)) {
              mods.push_back(mod);
              keyName.erase(0, std::strlen(prefix));
            }
          static const std::map<std::string, std::string> alias{
              {"Up", "UpArrow"}, {"Down", "DownArrow"}, {"Left", "LeftArrow"}, {"Right", "RightArrow"}};
          if (const auto it = alias.find(keyName); it != alias.end())
            keyName = it->second;
          ImGuiKey key = ImGuiKey_None;
          for (int k = ImGuiKey_NamedKey_BEGIN; k < ImGuiKey_NamedKey_END; ++k)
            if (keyName == ImGui::GetKeyName(static_cast<ImGuiKey>(k)))
              key = static_cast<ImGuiKey>(k);
          if (key == ImGuiKey_None) {
            std::fprintf(stderr, "emfdtd: --ui-keys: unknown key '%s'\n", chord.c_str());
            return 2;
          }
          for (ImGuiKey m : mods)
            io.AddKeyEvent(m, true);
          io.AddKeyEvent(key, true);
          screen.frame(clickAt, shotW, shotH, rgba);
          io.AddKeyEvent(key, false);
          for (ImGuiKey m : mods)
            io.AddKeyEvent(m, false);
          for (int n = 1; n < 4; ++n)
            screen.frame(clickAt + 0.1 * n, shotW, shotH, rgba);
          clickAt += 1;
          std::printf("key %s -> %s\n", chord.c_str(), screen.keyboardFocus().c_str());
        }
        if (!a11yDump.empty()) { // what a screen reader is told, and which controls have no name
          std::ofstream(a11yDump) << screen.accessTree().dump();
          for (const std::string& p : screen.accessTree().problems()) {
            std::fprintf(stderr, "emfdtd: accessibility: %s\n", p.c_str());
            ++a11yProblems;
          }
          for (const std::string& p : screen.glyphProblems()) { // would draw as "?" (viz::buildUiFonts)
            std::fprintf(stderr, "emfdtd: glyph: %s\n", p.c_str());
            ++a11yProblems;
          }
          std::printf("wrote %s (%zu nodes)\n", a11yDump.c_str(), screen.accessTree().nodes().size());
        }
        if (benchFrames > 0) { // average frame cost by part, at the requested window size
          ui::Ui::FrameTimes sum;
          for (int n = 0; n < benchFrames; ++n) {
            screen.frame(200.0 + 0.04 * n, shotW, shotH, rgba);
            const auto& t = screen.frameTimes();
            sum = {sum.layout + t.layout, sum.slice + t.slice, sum.volume + t.volume, sum.ui + t.ui,
                   sum.total + t.total};
          }
          const double k = 1.0 / benchFrames;
          std::printf("frame time (ms) at %ux%u: layout %.1f, slice %.1f, volume %.1f, ui raster %.1f, total "
                      "%.1f => %.1f fps\n",
                      shotW, shotH, sum.layout * k, sum.slice * k, sum.volume * k, sum.ui * k, sum.total * k,
                      1000.0 / (sum.total * k));
        }
        std::vector<std::uint8_t> rgb;
        rgb.reserve(rgba.size() / 4 * 3);
        for (std::size_t i = 0; i < rgba.size(); i += 4)
          rgb.insert(rgb.end(), {rgba[i], rgba[i + 1], rgba[i + 2]});
        viz::writePng(shotFile, shotW, shotH, rgb);
        std::printf("wrote %s\n", shotFile.c_str());
        return a11yProblems > 0 ? 1 : 0;
      }
      viz::Window window("kicad-em-fdtd", 1280, 800);
      env.pixelScale = window.pixelScale();
      ui::Ui screen(std::move(env));
      if (!prefsFile.empty())
        screen.setPreferencesFile(prefsFile);
      if (!openRunDir.empty() && !screen.openRun(openRunDir))
        std::fprintf(stderr, "emfdtd: %s\n", screen.statusMessage().c_str());
      if (!shotTab.empty()) // the plugin's Farm button starts the window on that tab
        screen.selectTab(shotTab);
      ImGui_ImplGlfw_InitForOther(window.handle(), true);
      std::unique_ptr<viz::GpuUi>
          gpuUi; // the UI drawn by the GPU; the CPU rasteriser if that is not possible
      if (!softUi) {
        try {
          gpuUi = std::make_unique<viz::GpuUi>(window);
          screen.setGpuUi([&gpuUi] { gpuUi->fontsChanged(); });
        } catch (const std::exception& e) {
          gpuUi.reset();
          std::fprintf(stderr, "emfdtd: UI on the CPU (GPU drawing not used: %s)\n", e.what());
        }
      }
      double frameMs = 0, presentMs = 0;
      int framesDone = 0;
      const auto reader = viz::ScreenReader::create(window.handle()); // VoiceOver etc.; null if unsupported
      // One window per project: the plugin finds it through this file and, on a new export, just rewrites
      // snapshot.json, which this loop notices.
      fs::create_directories(paths.root);
      const fs::path pidFile = paths.root / "solver.pid";
      std::ofstream(pidFile) << getpid() << "\n";
      std::error_code ec;
      auto lastWrite = fs::last_write_time(snapshotPath, ec);
      double lastCheck = 0;
      bool pendingRun = autorun; // start once the first frame has built the model
      std::vector<std::uint8_t> rgba;
      while (!window.shouldClose() && !screen.wantsQuit()) {
        window.pollEvents();
        const VkExtent2D ex = window.extent();
        if (ex.width == 0 || ex.height == 0) {
          std::this_thread::sleep_for(std::chrono::milliseconds(50));
          continue;
        }
        if (glfwGetTime() - lastCheck > 0.5 && !screen.busy()) {
          lastCheck = glfwGetTime();
          const auto written = fs::last_write_time(snapshotPath, ec);
          if (!ec && written != lastWrite) {
            lastWrite = written;
            try {
              std::string text = slurp(snapshotPath);
              auto next = board::parseSnapshot(text);
              if (screen.setSnapshot(std::move(next), std::move(text))) {
                window.focus();
                const fs::path request = paths.root / "request.txt";
                if (fs::exists(request)) { // "run" solves, "farm" opens the Farm tab
                  std::string word;
                  std::ifstream(request) >> word;
                  fs::remove(request, ec);
                  pendingRun = word == "run";
                  if (word == "farm")
                    screen.selectTab("Farm");
                }
              }
            } catch (const std::exception& e) {
              std::fprintf(stderr, "emfdtd: could not reload %s: %s\n", snapshotPath.string().c_str(),
                           e.what());
              screen.exportUnreadable();
            }
          }
        }
        ImGui_ImplGlfw_NewFrame();
        if (gpuUi)
          gpuUi->newFrame();
        if (reader) { // the tree is only built once a screen reader attaches
          screen.setAccessWanted(reader->active());
          screen.perform(reader->takeActions());
        }
        const auto tFrame = std::chrono::steady_clock::now();
        screen.frame(glfwGetTime(), ex.width, ex.height, rgba);
        const auto tPresent = std::chrono::steady_clock::now();
        if (reader)
          reader->update(screen.accessTree(), glfwGetWindowAttrib(window.handle(), GLFW_FOCUSED) != 0);
        if (pendingRun && screen.screen() == ui::Screen::Preview) {
          screen.start();
          pendingRun = false; // one attempt per request; if the model cannot run, the preview says why
        }
        if (gpuUi)
          gpuUi->present(rgba, ex.width, ex.height, ImGui::GetDrawData());
        else
          window.presentRgba(rgba, ex.width, ex.height);
        const auto tDone = std::chrono::steady_clock::now();
        frameMs += std::chrono::duration<double, std::milli>(tPresent - tFrame).count();
        presentMs += std::chrono::duration<double, std::milli>(tDone - tPresent).count();
        if (windowFrames > 0 && ++framesDone >= windowFrames) { // a measurement run: report and leave
          std::printf(
              "window, %s UI: frame() %.1f ms, present %.1f ms (includes waiting for the display) over %d "
              "frames\n",
              gpuUi ? "GPU" : "CPU", frameMs / framesDone, presentMs / framesDone, framesDone);
          break;
        }
      }
      gpuUi.reset(); // before the ImGui context goes
      ImGui_ImplGlfw_Shutdown();
      fs::remove(pidFile, ec);
      return 0;
    }
    auto prepared = app::prepare(snap, settings, selection);
    prepared.model.notes.insert(prepared.model.notes.end(), geomNotes.begin(), geomNotes.end());
    if (!meshEdges.empty())
      app::writeMeshEdges(meshEdges, snap, selection, prepared);
    if (!gridLinesOut.empty())
      app::writeGridLines(gridLinesOut, prepared.model);
    const auto& g = prepared.model.grid;
    const auto& plan = prepared.plan;

    std::unique_ptr<vkcore::Context> ctx;
    bool gpu = plan.backend != "cpu";
#ifdef FDTD_HAVE_TINYGPU
    // --device naming a TinyGPU card (docs/tinygpu.md): no Vulkan context; the engine starts the helper.
    std::optional<fdtd_tg::HelperConfig> tgConfig;
    std::optional<fdtd_tg::Card> tgCard;
    if (fdtd_tg::isCardSelector(deviceSel)) {
      if (!gpu)
        throw std::runtime_error("--device names a TinyGPU card, but the backend is the CPU");
      tgConfig = fdtd_tg::loadHelperConfig();
      if (!tgConfig)
        throw std::runtime_error(
            "--device " + deviceSel +
            " names a TinyGPU card, but no TinyGPU helper is configured (docs/tinygpu.md)");
      // one card or a refusal naming the candidates (an ambiguous prefix once picked the last match silently)
      tgCard = fdtd_tg::selectCard(fdtd_tg::listCards(*tgConfig), deviceSel);
      if (tgCard->arch.empty())
        throw std::runtime_error("the TinyGPU card " + tgCard->uuid +
                                 " has no compiled kernels: run the setup (scripts/tinygpu/setup.sh --card " +
                                 tgCard->uuid + ")");
      tgConfig->card = tgCard->uuid; // the helper checks it got this card (before and after opening)
      guardCard = tgCard->uuid;
      if (!tgConfig->guardTestPath.empty()) { // said first, and again in every output of the run
        guardTestData = tgConfig->guardTestPath.string();
        // a sweep's outputs (its table, sweep.json, each value's folder) do not all name the TEST file, so a
        // forced-STOP test could pass for a normal sweep (the 2026-12-30 review): refused
        if (!sweepSpec.key.empty())
          return fail(2, "--sweep is refused while a card guard TEST data file is honoured (" +
                             guardTestData + "): run the values one by one, or unset " +
                             app::kGuardTestDataVar);
        std::fprintf(stderr,
                     "card guard: TEST data file: %s (a test run: its limits may only tighten the installed "
                     "ones; never a normal result)\n",
                     guardTestData.c_str());
      }
    }
    const bool tinygpu = tgCard.has_value();
#else
    const bool tinygpu = false;
#endif
    if (gpu && !tinygpu) {
      try {
        ctx = std::make_unique<vkcore::Context>(vkcore::ContextOptions{.device = deviceSel});
      } catch (const std::exception& e) {
        if (plan.backend == "gpu" || !deviceSel.empty())
          throw;
        std::printf("no usable GPU (%s); using the CPU reference\n", e.what());
        gpu = false;
      }
    }
#ifdef FDTD_HAVE_TINYGPU
    const double deviceBytes =
        tinygpu ? tgCard->vramBytes : (ctx ? static_cast<double>(ctx->deviceLocalBytes()) : 0.0);
    const std::string backendName = tinygpu ? "TinyGPU" : (gpu ? "GPU" : "CPU reference");
#else
    const double deviceBytes = ctx ? static_cast<double>(ctx->deviceLocalBytes()) : 0.0;
    const std::string backendName = gpu ? "GPU" : "CPU reference";
#endif
    auto est = app::estimate(prepared, gpu, deviceBytes);
    if (keepFields && plan.farField.mode == "resonance") { // two solves
      est.seconds *= 2;
      prepared.model.notes.emplace_back(
          "far field: the mode 'resonance' solves twice; the time includes both");
    }

    const auto& variant = settings.currentVariant();
    std::printf("profile: %s / %s  [%s]\n", catalog.profileName(settings.text("profile")).c_str(),
                variant.name.c_str(), variant.status.c_str());
    std::printf(
        "band of interest %.4g to %.4g GHz; S11 reported %.4g to %.4g GHz; source covers %.4g to %.4g GHz\n",
        plan.bandHz[0] * 1e-9, plan.bandHz[1] * 1e-9, plan.sweepHz[0] * 1e-9, plan.sweepHz[1] * 1e-9,
        plan.excitationHz[0] * 1e-9, plan.excitationHz[1] * 1e-9);
    std::printf("grid %zu x %zu x %zu = %.2f M cells, smallest cell %.3g mm, time step %.3g ps\n",
                g.cells(fdtd::X), g.cells(fdtd::Y), g.cells(fdtd::Z),
                static_cast<double>(g.cellCount()) * 1e-6, est.smallestCell * 1e3, est.timeStep * 1e12);
    std::printf("estimate: ~%zu steps, %.0f MB, about %.0f s on the %s%s\n", est.steps,
                est.memoryBytes * 1e-6, est.seconds, gpu ? "GPU" : "CPU",
                est.exceedsMemory ? "  ** exceeds the device memory budget **" : "");
    // a resume reads the state back first; a fresh run with a checkpoint folder only writes them (streamed)
    const app::CheckpointUse checkpointUse = resumeRun                ? app::CheckpointUse::Resume
                                             : !checkpointDir.empty() ? app::CheckpointUse::Write
                                                                      : app::CheckpointUse::None;
    const double hostNeed = app::hostBytesFor(est, gpu, ctx && ctx->unifiedMemory(), checkpointUse);
    std::printf("host memory: about %.1f GiB at the peak\n", hostNeed / (1024.0 * 1024.0 * 1024.0));
    // one decision with the sweeps and the window; the CPU path too (no device memory to refuse it on)
    const app::HostMemoryVerdict hostVerdict = app::runMemoryVerdict(
        est, gpu, ctx && ctx->unifiedMemory(), checkpointUse, hostRamForRun(), settings);
    if (!hostVerdict.text.empty()) // also on a dry run, which a farm submission makes first
      std::printf("%s\n", hostVerdict.text.c_str());
    for (const auto& key : settings.modifiedKeys())
      std::printf("changed from default: %s\n", key.c_str());
    for (const auto& n : prepared.model.notes)
      std::printf("note: %s\n", n.c_str());
    for (const auto& n : refineNotes)
      std::printf("note: %s\n", n.c_str());
    // What snapping did not do (docs/trust.md): one line on stderr per run when there is any, the list on a
    // dry run (every one in the JSON's mesh.snap)
    if (const std::string notice = app::snapNotice(prepared.model); !notice.empty())
      std::fprintf(stderr, "%s\n", notice.c_str());
    if (dryRun)
      for (const std::string& l :
           app::snapLines(prepared.model, static_cast<std::size_t>(settings.number("check_lines_per_kind"))))
        std::printf("%s\n", l.c_str());
#ifdef FDTD_HAVE_TINYGPU
    const std::string deviceName = tinygpu ? tgCard->name : (ctx ? ctx->properties().deviceName : "");
#else
    const std::string deviceName = ctx ? ctx->properties().deviceName : "";
#endif
    auto facts = app::clijson::runFacts(settings, prepared, est, gpu, deviceName, refineNotes);
    try {
      facts.fieldBytes = app::estimateFieldBytes(snap, prepared);
    } catch (const std::exception&) { // an estimate only: the run itself reports what it could not do
    }
    if (keepFields || farFieldFlag) { // what will be recorded, or what decides it; a bad list stops here
      app::FieldRecorder planned;
      planned.layoutSizes(snap, prepared); // counts only: the run lays out its own recorder
      std::string text;
      for (double f : planned.ntffFreqs)
        text += (text.empty() ? "" : ", ") + shortNumber(f * 1e-9);
      if (!planned.hasNtff)
        std::printf("far field: %s\n", planned.ntffNote.c_str());
      else if (planned.farPending)
        std::printf("far field: %s, at the dips of the S11 and %zu frequencies of the list\n",
                    plan.farField.mode.c_str(), plan.farField.listHz.size());
      else
        std::printf("far field: %s, %s GHz\n", plan.farField.mode.c_str(), text.c_str());
      for (const std::string& n : planned.farNotes)
        std::printf("note: %s\n", n.c_str());
      if (plan.farField.mode == "record" && planned.hasNtff) {
        if (const std::string why = planned.recordRefusal(prepared); !why.empty())
          throw std::runtime_error(why);
        const auto expected = planned.recordBound(prepared, est.steps);
        facts.fieldBytes += expected;
        std::printf("far-field recording: about %.0f MB, at most %.0f MB (far_field_max_mb %.0f)\n",
                    static_cast<double>(expected) * 1e-6,
                    static_cast<double>(planned.recordBound(prepared, planned.recordStepLimit(prepared))) *
                        1e-6,
                    plan.farField.maxBytes * 1e-6);
      }
    }
    if (keepFields)
      std::printf("field data: about %.0f MB on disk with --keep-fields\n", facts.fieldBytes * 1e-6);
    // Free disk space (the 2026-12-28 audit, 3.2): reported here and by a dry run, refused below before the
    // solver is built. Fields and checkpoints never come together (a checkpointed run keeps no fields).
    const app::DiskPlan diskPlan =
        app::diskPlanFor(settings, prepared, est, gpu, paths.resultsRoot, checkpointDir,
                         keepFields && checkpointDir.empty() ? facts.fieldBytes : 0);
    const std::vector<app::DiskNeed> diskNeeds = app::diskNeeds(diskPlan);
    app::fillDiskFacts(facts, diskPlan, diskNeeds, settings.text("disk_space_check"));
    for (const app::DiskNeed& n : diskNeeds)
      std::printf("%s\n", app::diskLine(n).c_str());
    if (dryRun) {
      if (jsonMode)
        emitJson(app::clijson::dryRun(FDTD_VERSION, facts));
      return 0;
    }
    if (const std::string why = app::diskRefusal(diskNeeds); !why.empty()) {
      if (settings.text("disk_space_check") == "on") // exit 73 with the marker lines (the catch below)
        throw app::DiskRefusal(diskNeeds);
      std::printf("note: %s (disk_space_check is off: the run goes on)\n", why.c_str());
    }
    if (est.exceedsMemory)
      throw std::runtime_error(
          "the model would not fit in device memory; choose a coarser mesh preset or a smaller region");
    if (hostVerdict.refuse) // before any solver is built (out/resource-audit-20261228/REPORT.md, 2.1)
      throw std::runtime_error(hostVerdict.text);

    sim::EngineFactory factory = sim::makeCpuEngine;
    // The GPU step kernel a wideband run took, for the output and the summary (docs/lessons.md 52: a timing
    // or a result is credited to the dispersive kernel only when the run says it ran); empty otherwise.
    std::string gpuKernelLine;
#ifdef FDTD_HAVE_TINYGPU
    if (tinygpu) {
      factory = [&](fdtd::Solver<float>& s) {
        auto e = std::make_unique<fdtd_tg::TinyGpuEngine>(*tgConfig, s);
        if (e->dispersive() && gpuKernelLine.empty()) {
          gpuKernelLine = "GPU step kernel: fdtd_e_disp (the TinyGPU E step with the wideband dielectric's " +
                          std::to_string(prepared.model.poleHz.size()) + " pole terms)";
          std::printf("%s\n", gpuKernelLine.c_str());
        }
        return e;
      };
      std::printf("backend: TinyGPU (%s, %s)\n", tgCard->name.c_str(), tgCard->arch.c_str());
    } else
#endif
        if (gpu) {
      factory = [&](fdtd::Solver<float>& s) {
        auto e = std::make_unique<fdtd_vk::GpuEngine>(*ctx, s);
        if (e->solver().kernel() == fdtd_vk::StepKernel::FoldDispersive && gpuKernelLine.empty()) {
          gpuKernelLine = "GPU step kernel: FoldDispersive (the folded step with the wideband dielectric's " +
                          std::to_string(prepared.model.poleHz.size()) + " pole terms)";
          std::printf("%s\n", gpuKernelLine.c_str());
        }
        return e;
      };
      std::printf("backend: GPU (%s)\n", ctx->properties().deviceName);
      if (!ctx->floatControls().empty())
        std::printf("float controls: %s\n", ctx->floatControls().c_str());
    } else {
      std::printf("backend: CPU reference\n");
    }

    if (!sweepSpec.key
             .empty()) { // one run per value, then a table; S11 curves are in <results>/sweep-*/sweep.json
      app::SweepEnv senv{snap, snapshotText, catalog, paths, selection, factory, backendName};
      senv.notes = geomNotes;
      senv.gpu = gpu;
      senv.deviceBytes = deviceBytes;
      senv.unifiedMemory = ctx && ctx->unifiedMemory();
      senv.hostRam = hostRamForRun;
      senv.stamp = app::timestamp();
      senv.progress = [&](std::size_t i, std::size_t n, const app::SweepPoint* done) {
        if (!done)
          std::printf("sweep %zu/%zu: %s = %s ...\n", i + 1, n, sweepSpec.key.c_str(),
                      sweepSpec.values[i].c_str());
        else if (!done->error.empty())
          std::printf("  failed: %s\n", done->error.c_str());
        else
          std::printf("  best %.2f dB at %.4f GHz  -> %s%s%s\n", done->bestDb, done->bestHz * 1e-9,
                      done->dir.string().c_str(), done->warning.empty() ? "" : "\n  ", done->warning.c_str());
      };
      app::runSweep(senv, settings, sweepSpec);
      return 0;
    }
    sim::RunOptions& opt = prepared.options;
    const auto& model = prepared.model;

    // Checkpoints (docs/checkpoint.md): the identity a checkpoint must match, the store, and the one to
    // resume.
    std::optional<app::DirLock> ckptLock; // one run per checkpoint folder, held until the run ends
    std::optional<app::checkpoint::Store> store;
    std::optional<app::checkpoint::Loaded> loaded;
    app::checkpoint::Identity ckptId;
    fs::path runDir;
    if (!checkpointDir.empty()) {
      // before load() and clear(): throws app::LockBusy if another run has it
      ckptLock.emplace(checkpointDir);
      guardCheckpointDir = checkpointDir; // the card guard's catch names it (savedStateIn)
      store.emplace(checkpointDir);
      ckptId.runHash = app::checkpoint::hashRun(model, opt);
      ckptId.backend = tinygpu ? "tinygpu" : (gpu ? "gpu" : "cpu");
#ifdef FDTD_HAVE_TINYGPU
      if (tinygpu) {
        ckptId.deviceUuid = tgCard->uuid;
        ckptId.deviceName = tgCard->name;
        ckptId.driver = "tinygrad TinyGPU " + tgCard->arch;
      }
#endif
      if (ctx) {
        ckptId.deviceUuid = ctx->deviceInfo().uuid;
        ckptId.deviceName = ctx->deviceInfo().name;
        ckptId.driver = ctx->deviceInfo().driver;
      }
      ckptId.binaryVersion = FDTD_VERSION;
      ckptId.nodes = {g.nodes(fdtd::X), g.nodes(fdtd::Y), g.nodes(fdtd::Z)};
      ckptId.dt = opt.courant * fdtd::maxStableDt(g);
      if (!guardTestData.empty()) // a forced-STOP test resumes only with the same TEST file and content
        ckptId.cardGuardTest = guardTestData + " (content " + app::checkpoint::hashFile(guardTestData) + ")";
      if (resumeRun) {
        loaded = store->load(ckptId); // throws with the reason if nothing can be resumed
        runDir = loaded->identity.runDir;
        fs::create_directories(runDir);
        std::error_code ec;
        fs::remove(store->dir() / "stop", ec); // the request that paused the run is answered
        std::printf("resuming from the checkpoint at step %zu (%s)\n", loaded->state.steps,
                    store->path(loaded->generation).string().c_str());
      } else {
        store->clear(); // the files of an earlier run must not be mistaken for this one's
      }
      std::signal(SIGTERM, onPauseSignal); // SIGTERM: write a checkpoint, then end with status 75
    }
    if (runDir.empty())
      runDir = paths.newRunDir(app::timestamp());
#ifdef FDTD_HAVE_TINYGPU
    if (tinygpu) // the card guard's samples, one JSON line a second (appended: a resume keeps the first
                 // part's)
      tgConfig->sensorLog = runDir / "card_sensors.jsonl";
#endif
    // The mesh report goes in before the solve, and before the results line: a farm worker reads it when that
    // line appears and stops a run whose grid is not the one the submitter's dry run gave (docs/farm.md).
    app::writeMeshReport(runDir, prepared);
    std::printf("results: %s\n", runDir.string().c_str());

    // Animation: accumulate Ez on a plane mid-way between the outer copper layers at 25 frequencies in the
    // band.
    std::mutex phasorMutex;
    std::unique_ptr<viz::PhasorAccumulator> phasors;
    std::unique_ptr<app::PhasorFeed> feed;
    viz::Plane plane{};
    std::vector<std::uint8_t> mask;
    if (frameCount > 0 || view) {
      std::size_t kTop = 0, kBottom = g.nodes(fdtd::Z);
      for (std::size_t i = 0; i < snap.stackup.size(); ++i)
        if (snap.stackup[i].copper) {
          kTop = std::max(kTop, model.copperPlaneNode[i]);
          kBottom = std::min(kBottom, model.copperPlaneNode[i]);
        }
      plane = viz::makePlane(g, fdtd::Z, (kTop + kBottom) / 2);
      std::vector<double> freqs(25);
      for (std::size_t i = 0; i < freqs.size(); ++i)
        freqs[i] = plan.sweepHz[0] +
                   (plan.sweepHz[1] - plan.sweepHz[0]) * static_cast<double>(i) / (freqs.size() - 1);
      phasors = std::make_unique<viz::PhasorAccumulator>(freqs, plane.nu * plane.nv);
      mask.assign(plane.nu * plane.nv, 0);
      for (const auto& e : model.pecEdges)
        if (e.axis != fdtd::Z && e.node / (g.nodes(fdtd::X) * g.nodes(fdtd::Y)) == kTop)
          mask[e.node % (g.nodes(fdtd::X) * g.nodes(fdtd::Y))] = 1;
      const auto filled = mask; // draw only the outline of the copper, so the field under it stays visible
      for (std::size_t j = 1; j + 1 < plane.nv; ++j)
        for (std::size_t i = 1; i + 1 < plane.nu; ++i) {
          const std::size_t n = i + plane.nu * j;
          if (filled[n] && filled[n - 1] && filled[n + 1] && filled[n - plane.nu] && filled[n + plane.nu])
            mask[n] = 0;
        }
      std::vector<fdtd::PhasorChannel> channels;
      for (std::size_t b = 0; b < plane.nv; ++b)
        for (std::size_t a = 0; a < plane.nu; ++a) {
          std::array<std::size_t, 3> idx{};
          idx[plane.normal] = plane.index;
          idx[plane.u] = a;
          idx[plane.v] = b;
          channels.push_back(
              {fdtd::Kind::E, fdtd::Z, static_cast<std::uint32_t>(g.nodeIndex(idx[0], idx[1], idx[2]))});
        }
      feed = std::make_unique<app::PhasorFeed>(*phasors, std::move(channels), freqs);
      opt.onSample = [&](sim::Engine& eng, double, double dtSample) {
        feed->sample(eng, dtSample, phasorMutex);
      };
      opt.onFinish = [&](sim::Engine& eng) { feed->sync(eng, phasorMutex); };
    }
    // --keep-fields (docs/ux.md, "Saved runs"): the same field data a window run keeps. The accumulators are
    // not part of a checkpoint (the solver refuses phasor lists with checkpoints), so a run that uses
    // --checkpoint-dir, fresh or resumed, keeps none and says why.
    app::FieldRecorder recorder;
    std::mutex fieldMutex;
    std::string fieldsNote; // why requested fields were not kept
    const bool recordFields = keepFields && !store;
    if (keepFields && store)
      fieldsNote = std::string("fields requested but not kept: ") +
                   (loaded ? "the run was resumed from a checkpoint, " : "the run writes checkpoints, ") +
                   "and the field accumulators are not part of a checkpoint (the solver refuses both); run "
                   "without --checkpoint-dir to keep fields";
    // the card guard's warnings as they come (a STOP is reported where the run ends: cardGuardExit)
    opt.onDeviceAlarm = [&](const sim::DeviceAlarm& a) {
      if (!a.stop)
        std::fprintf(stderr, "%s\n%s\n", app::cardGuardMarker(a).c_str(),
                     app::cardGuardText(a, guardCard, guardTestData).c_str());
    };
    // the S11 of the first of the two solves of "resonance", to check that the second is the same run
    fdtd::SParam1 firstPass;
    if (recordFields) {
      recorder.layout(snap, prepared);
      if (recorder.hasNtff && plan.farField.mode == "resonance") {
        std::printf("far field: first solve, for the resonance\n");
        // Both solves report progress, the first as 0 to 50 %, in the wording the farm's bar reads
        // (worker.py, PROGRESS_PERCENT): otherwise the bar and the log stand still for half of the job.
        sim::RunOptions first = opt;
        auto lastLine = std::chrono::steady_clock::now();
        const auto begun = lastLine;
        first.onProgress = [&](const sim::RunResult& rr) {
          const auto now = std::chrono::steady_clock::now();
          if (now - lastLine < std::chrono::seconds(5))
            return;
          lastLine = now;
          std::printf("progress: %zu steps, about %d%%, %.0f s\n", rr.steps,
                      static_cast<int>(rr.progress * 50.0),
                      std::chrono::duration<double>(now - begun).count());
        };
        const sim::RunResult firstRun = sim::runOnePort(model, first, factory);
        if (firstRun.deviceStop) // the card guard stopped the first solve: the second never opens the card
          return cardGuardExit(*firstRun.deviceStop, firstRun.steps, runDir.string(), "", "none", guardCard,
                               jsonMode, guardTestData, guardCheckpointGiven);
        firstPass = firstRun.s;
        guardFirstSolveDone = true;
        recorder.resolveFar(prepared, firstPass);
        for (double f : recorder.ntffFreqs)
          std::printf("far field: second solve, recording at %.5g GHz\n", f * 1e-9);
      }
      if (plan.farField.mode == "record")
        recorder.startRecord(prepared, runDir / "fields");
      recorder.capRun(opt, prepared);
      recorder.allocate();
      recorder.attach(opt, g, fieldMutex, nullptr);
    }
    // What each fitted part's tolerance does to S11, from this run (docs/sanity-checks.md, stage 2): its
    // phasor list is not part of a checkpoint, so a run that writes checkpoints gets a line saying it was not
    // done.
    std::optional<app::PartSensitivity> sens;
    const bool partsToRead = !app::PartSensitivity(model, {}, {}).empty();
    if (partsToRead && !store) {
      sens.emplace(model, sim::sweepFrequencies(opt), sim::excitationPulse(opt));
      sens->attach(opt);
    }
    std::atomic<bool> done{false}, stop{false};
    opt.shouldStop = [&] { return stop.load() || gStopSignal.load(); };
    if (tinygpu && !store)
      std::signal(SIGTERM, onStopSignal); // with a store, SIGTERM writes a checkpoint instead (below)
    auto lastCheckpoint = std::chrono::steady_clock::now();
    bool stepping = false;
    // The checkpoint size the skip compares: the estimate, then the last file's. Out here, as the two above:
    // the callbacks that read it run later, in runOnePort (inside the block, ASan saw a
    // stack-use-after-scope).
    std::uint64_t ckptBytes = diskPlan.checkpointStateBytes;
    if (store) {
      // The interval counts from the first advance, not from before the model and the GPU are set up: a
      // resume sets them up again anyway, so a checkpoint right after a long setup saved a few steps for a
      // full write (the PC's largest job: step 16 after 331 s of setup, 6 GB in 30 s; out/host-mem-20261213).
      opt.checkpointDue = [&](std::size_t steps) {
        if (!stepping) {
          stepping = true;
          lastCheckpoint = std::chrono::steady_clock::now();
          return false;
        }
        if (std::chrono::steady_clock::now() - lastCheckpoint <
            std::chrono::duration<double>(checkpointEvery))
          return false;
        // Only a periodic checkpoint is skipped (a pause does not ask here, and fails loudly if the disk
        // refuses), and the interval starts again so the line comes once per interval (the 2026-12-28 audit).
        const std::string skip =
            app::checkpointSkipLine(store->dir(), ckptBytes, diskPlan.marginBytes, steps);
        if (skip.empty())
          return true;
        std::printf("%s\n", skip.c_str());
        lastCheckpoint = std::chrono::steady_clock::now();
        return false;
      };
      opt.pauseRequested = [&] {
        std::error_code ec;
        return gPauseSignal.load() || fs::exists(store->dir() / "stop", ec);
      };
      opt.onCheckpoint = [&](const sim::Checkpoint& cp) {
        const auto w0 = std::chrono::steady_clock::now();
        app::checkpoint::Identity id = ckptId;
        id.runDir = runDir.string();
        const std::uint64_t bytes = store->save(id, cp);
        ckptBytes = bytes;
        lastCheckpoint = std::chrono::steady_clock::now();
        std::printf("checkpoint: step %zu written (%.0f MB, %.1f s)\n", cp.steps,
                    static_cast<double>(bytes) * 1e-6,
                    std::chrono::duration<double>(lastCheckpoint - w0).count());
      };
      if (loaded) {
        opt.resume = &loaded->state;
        opt.onResumed = [&] { // the engine has the state now: the file's bytes are not needed again
          std::vector<std::uint8_t>().swap(loaded->state.engine);
          std::vector<std::uint8_t>().swap(loaded->state.host);
        };
      }
    }
    sim::RunResult r;
    std::exception_ptr failure;
    const auto t0 = std::chrono::steady_clock::now();
    // A progress line every few seconds, for people watching a log and for the job farm (which turns it into
    // a progress bar). The percentage is a fraction of the run's time: an estimate.
    auto lastProgress = t0;
    const double progressBase = firstPass.s11.empty() ? 0.0 : 50.0; // the second solve of two goes on at 50 %
    opt.onProgress = [&](const sim::RunResult& rr) {
      const auto now = std::chrono::steady_clock::now();
      if (now - lastProgress < std::chrono::seconds(5))
        return;
      lastProgress = now;
      std::printf("progress: %zu steps, about %d%%, %.0f s\n", rr.steps,
                  static_cast<int>(progressBase + rr.progress * (100.0 - progressBase)),
                  std::chrono::duration<double>(now - t0).count());
    };
    auto work = [&] {
      try {
        r = sim::runOnePort(model, opt, factory);
      } catch (...) {
        failure = std::current_exception();
      }
      done = true;
    };
    if (view) {
      std::thread worker(work);
      std::exception_ptr viewFailure;
      try {
        runViewer(g, plane, *phasors, phasorMutex, mask, done, stop, r);
      } catch (...) {
        viewFailure = std::current_exception();
      }
      stop = true; // the solver thread must be joined even if the window failed
      worker.join();
      if (viewFailure)
        std::rethrow_exception(viewFailure);
    } else {
      work();
    }
    if (failure)
      std::rethrow_exception(failure);
    if (r.deviceStop) // the card guard's STOP: its own outcome, before a pause (exit 77, not 75)
      return cardGuardExit(*r.deviceStop, r.steps, runDir.string(), store ? checkpointDir : std::string(),
                           !store                                ? std::string("none")
                           : r.deviceStopCheckpointError.empty() ? std::string("written")
                                                                 : "failed: " + r.deviceStopCheckpointError,
                           guardCard, jsonMode, guardTestData, guardCheckpointGiven,
                           app::EarlierWork{0, guardFirstSolveDone, false});
    if (r.paused) {
      std::printf("paused: checkpoint at step %zu\n", r.steps);
      if (jsonMode)
        emitJson(app::clijson::paused(FDTD_VERSION, runDir.string(), r.steps, checkpointDir, guardTestData));
      return app::kExitPaused; // EX_TEMPFAIL: not an error, resume with --resume
    }
    if (gStopSignal.load()) { // a TinyGPU run asked to stop: the helper has closed the card; no results
      std::printf("stopped: SIGTERM at step %zu, the TinyGPU helper closed the card\n", r.steps);
      return 143; // as a shell reports SIGTERM
    }
    const double secs = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    const std::size_t stepsHere = r.steps - r.resumedFromStep; // a resumed run times only its own part
    const double mcells = static_cast<double>(g.cellCount()) * static_cast<double>(stepsHere) / secs * 1e-6;
    std::printf("%zu steps of %.3g ps in %.1f s (%.0f Mcells/s)%s\n", r.steps, r.dt * 1e12, secs, mcells,
                r.resumedFromStep ? "; the first part is from the checkpoint" : "");

    const std::uint64_t gpuBytes = ctx ? ctx->peakBufferBytes() : 0;
    if (gpuBytes)
      std::printf("device memory: %.1f MB in buffers at the peak (estimate %.1f MB)\n", gpuBytes * 1e-6,
                  est.memoryBytes * 1e-6);
    const app::HostMemory hostPeak = app::hostMemoryPeak();
    std::printf("%s\n", app::hostMemoryLine(hostPeak).c_str());
    // Every file whole or absent, and s11.s1p last (published below, after the summary, the port record and
    // the fields): the farm worker takes a present s11.s1p as a finished run (the 2026-12-28 audit, 3.5).
    app::DurableFile s11File(runDir / "s11.s1p", app::FileMode::Text);
    s11File.write(app::touchstoneText(r.s, snap.boardName, settings.text("profile")));
    s11File.finish();
    app::writeFileAtomic(runDir / "settings.json", settings.toJson(app::Scope::Board), app::FileMode::Text);
    app::writeText(runDir / "board.json", snapshotText);
    std::ostringstream sum; // summary.txt, written once it is complete
    {
      sum << "kicad-em-fdtd run summary\nboard: " << snap.boardName
          << "\nprofile: " << settings.text("profile") << " / " << variant.name << " [" << variant.status
          << "]\nsource of the band: " << variant.source << "\ngrid: " << g.cells(fdtd::X) << " x "
          << g.cells(fdtd::Y) << " x " << g.cells(fdtd::Z) << " cells, smallest cell "
          << est.smallestCell * 1e3 << " mm\nsolver build: " << app::buildInfoLine()
          << "\nCPU threads: " << core::threadBudgetText() << "\nsteps: " << r.steps << ", dt " << r.dt * 1e12
          << " ps, backend " << (tinygpu ? "TinyGPU" : (gpu ? "GPU" : "CPU")) << "\n";
      sum << app::hostMemoryLine(hostPeak) << "\n";
      if (!gpuKernelLine.empty())
        sum << gpuKernelLine << "\n";
      if (r.resumedFromStep)
        sum << "resumed at step " << r.resumedFromStep
            << " from a checkpoint (the earlier part ran on the same "
            << "device)\n";
      for (const auto& key : settings.modifiedKeys())
        sum << "changed from default: " << key << "\n";
      sum << app::endLine(r) << "\n";
      if (const std::string w = app::limitWarning(r); !w.empty())
        std::printf("%s\n", w.c_str());
      if (const std::string c = app::resonanceCheck(r.s); !c.empty()) {
        sum << c << "\n";
        std::printf("%s\n", c.c_str());
      }
      std::vector<std::string> effectLines;
      if (sens)
        effectLines = app::partEffectLines(
            sens->effects(), snap, selection, settings.catalog().toleranceRules(), r.s, plan.bandHz[0],
            plan.bandHz[1], static_cast<std::size_t>(settings.number("check_lines_per_kind")));
      else if (partsToRead)
        effectLines.push_back(app::partEffectNotDone());
      for (const auto& l : effectLines) {
        sum << l << "\n";
        std::printf("%s\n", l.c_str());
      }
      for (const auto& n : prepared.model.notes)
        sum << "note: " << n << "\n";
      sum << app::snapCountLine(prepared.model) << "\n";
      app::writeDeviceNotes(sum,
                            r); // the device's own lines (the TinyGPU card sensors), as writeResults does
      for (const auto& n : r.deviceNotes)
        std::printf("%s\n", n.c_str());
      if (!guardTestData.empty()) // a result made with a TEST data file never passes for a normal one
        sum << "card guard: TEST data file: " << guardTestData
            << " (a test run: its limits are not the card's)\n";
    }
    // After the S11 and the summary, so a record that cannot be written costs only itself; it holds the whole
    // history after a resume too (the checkpoint carries it: sim::saveHost).
    const app::PortRecordOutcome portRecord = app::savePortRecordIfAsked(runDir, settings, prepared, r);
    if (const std::string line = portRecord.summaryLine(); !line.empty()) {
      sum << line << "\n";
      std::printf("%s\n", line.c_str());
    }
    std::size_t best = 0;
    for (std::size_t i = 1; i < r.s.s11.size(); ++i)
      if (std::abs(r.s.s11[i]) < std::abs(r.s.s11[best]))
        best = i;
    std::uint64_t fieldsBytes = 0;
    bool fieldsKept = false;
    std::string farWarning;
    if (recordFields) {
      try {
        recorder.farResults = recorder.computeFar(r, plan.portImpedanceOhm);
        recorder.save(runDir);
        farWarning = app::farFieldWarning(recorder.ntffFreqs, r.s);
        double differ = 0; // the two solves of 'resonance' are the same model: their S11 must agree
        for (std::size_t i = 0; i < firstPass.s11.size() && i < r.s.s11.size(); ++i)
          differ = std::max(differ, std::abs(firstPass.s11[i] - r.s.s11[i]));
        if (differ > 1e-6)
          farWarning += std::string(farWarning.empty() ? "" : "\n") +
                        "WARNING: the two solves of the mode 'resonance' differ by " + shortNumber(differ) +
                        " in S11";
        printFar(recorder.farResults);
        if (!farWarning.empty())
          std::printf("%s\n", farWarning.c_str());
        fieldsKept = true;
        fieldsBytes = app::folderBytes(runDir / "fields");
      } catch (const std::exception& e) {
        fs::remove_all(runDir / "fields");
        fieldsNote = std::string("fields requested but not kept: could not save them: ") + e.what();
      }
    }
    if (keepFields) { // the manifest is what makes the folder a saved run that --open-run accepts
      app::RunManifest man;
      man.id = runDir.filename().string();
      man.board = snap.boardName;
      man.profile = settings.text("profile");
      man.backend = backendName;
      man.steps = r.steps;
      man.wallSeconds = secs;
      if (!r.s.s11.empty()) {
        man.bestDb = 20 * std::log10(std::max(std::abs(r.s.s11[best]), 1e-6));
        man.bestHz = r.s.frequenciesHz[best];
      }
      man.fields = fieldsKept;
      app::writeManifest(runDir, man);
      if (fieldsKept)
        sum << "fields: kept, " << fieldsBytes << " bytes\n"
            << farWarning << (farWarning.empty() ? "" : "\n");
      else
        sum << "note: " << fieldsNote << "\n";
      std::printf("%s\n", fieldsKept
                              ? ("fields: kept, " + std::to_string(fieldsBytes / 1000000) + " MB").c_str()
                              : fieldsNote.c_str());
    }
    app::writeFileAtomic(runDir / "summary.txt", sum.str(), app::FileMode::Text);
    s11File.publish(); // last: the folder is a finished run only now
    std::printf("best match %.4g dB at %.4f GHz (band %.4g to %.4g GHz)\n",
                20 * std::log10(std::abs(r.s.s11[best])), r.s.frequenciesHz[best] * 1e-9,
                plan.bandHz[0] * 1e-9, plan.bandHz[1] * 1e-9);
    if (phasors && frameCount > 0) {
      std::size_t k = 0;
      for (std::size_t i = 1; i < phasors->frequencies(); ++i)
        if (std::abs(phasors->frequencyHz(i) - r.s.frequenciesHz[best]) <
            std::abs(phasors->frequencyHz(k) - r.s.frequenciesHz[best]))
          k = i;
      double peak = 0;
      for (std::size_t v = 0; v < phasors->voxels(); ++v)
        peak = std::max(peak, static_cast<double>(std::abs(phasors->phasor(k, v))));
      viz::FrameSpec spec;
      spec.colourScale = peak;
      fs::create_directories(runDir / "frames");
      for (int f = 0; f < frameCount; ++f) {
        std::uint32_t w = 0, h = 0;
        const auto rgb =
            viz::renderFrame(g, plane, *phasors, k, 2 * 3.14159265358979 * f / frameCount, spec, mask, w, h);
        char name[64];
        std::snprintf(name, sizeof name, "frame_%03d.png", f);
        viz::writePng((runDir / "frames" / name).string(), w, h, rgb);
      }
    }
    if (jsonMode) {
      app::clijson::RunOutcome outcome;
      outcome.runDir = runDir.string();
      outcome.steps = r.steps;
      outcome.timeStepS = r.dt;
      outcome.wallSeconds = secs;
      outcome.mcellsPerSecond = mcells;
      outcome.resumedFromStep = r.resumedFromStep;
      outcome.gpuBytesAllocated = gpuBytes;
      outcome.hostPeakBytes = hostPeak.peakBytes;
      outcome.hostPeakResidentBytes = hostPeak.peakResidentBytes;
      outcome.fieldsRequested = keepFields;
      outcome.fieldsKept = fieldsKept;
      outcome.fieldsBytes = fieldsBytes;
      outcome.fieldsNote = fieldsNote;
      outcome.portRecordAsked = portRecord.asked;
      outcome.portRecordWritten = portRecord.written;
      outcome.portRecordBytes = portRecord.bytes;
      outcome.portRecordNote = portRecord.note;
      outcome.warning = app::limitWarning(r);
      outcome.s11Check = app::resonanceCheck(r.s);
      outcome.deviceNotes = r.deviceNotes;
      outcome.cardGuardTestData = guardTestData;
      if (!r.s.s11.empty()) {
        outcome.bestHz = r.s.frequenciesHz[best];
        outcome.bestDb = 20 * std::log10(std::abs(r.s.s11[best]));
      }
      emitJson(app::clijson::run(FDTD_VERSION, facts, outcome));
    }
    return 0;
  } catch (const board::DielectricRefusal& e) { // a model the wideband dielectric cannot represent: a refusal
    return fail(2, e.what());
  } catch (const app::checkpoint::Unresumable& e) { // --resume found no checkpoint it can use: its own status
    return fail(kResumeRefusedExit, std::string("checkpoint refused: ") + e.what());
  } catch (const sim::ResumeRefused& e) { // the checkpoint does not fit the run (grid, CPML, format, size)
    return fail(kResumeRefusedExit, std::string("checkpoint refused: ") + e.what());
  } catch (const app::DiskRefusal& e) { // no disk room, before any solver was built: its own status, 73
    // The marker lines first, on stderr in both modes (stdout stays one JSON document with --json), then the
    // refusal exactly as any other error prints it, so the last lines read as before (docs/cli-json.md,
    // "disk").
    for (const std::string& marker : e.markers())
      std::fprintf(stderr, "%s\n", marker.c_str());
    std::fprintf(stderr, "emfdtd: %s\n", e.what());
    return fail(app::kExitDiskRefused, e.what());
  } catch (const sim::DeviceStop& e) { // the card guard refused the run where no quiet point was reached
    std::fprintf(stderr, "emfdtd: %s\n", e.what());
    return cardGuardExit(e.alarm, app::stepsAtStop(e), "", guardCheckpointDir,
                         std::string(savedStateIn(guardCheckpointDir)), guardCard, jsonMode, guardTestData,
                         guardCheckpointGiven,
                         app::EarlierWork{e.pointsBefore, guardFirstSolveDone, e.setUp});
#ifdef FDTD_HAVE_TINYGPU
  } catch (const fdtd_tg::CardSelectionError& e) { // --device names no single TinyGPU card: a usage error
    return fail(2, e.what());
#endif
  } catch (const std::exception& e) {
    std::fprintf(stderr, "emfdtd: %s\n", e.what());
    return fail(1, e.what());
  }
}
