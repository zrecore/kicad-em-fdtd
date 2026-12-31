// The TinyGPU helper process (docs/tinygpu.md): found from its configuration, started once per run with
// posix_spawn (never fork(): CLAUDE.md), driven over a dedicated fd pair, and stopped with the run.
#pragma once
#include <chrono>
#include <cstdint>
#include <filesystem>
#include <optional>
#include <span>
#include <stdexcept>
#include <string>
#include <vector>

#include "sim/engine.hpp"

namespace fdtd_tg {

// The two lines emfdtd prints on stderr around a run's use of a TinyGPU card, for the farm worker
// (docs/farm.md, "An eGPU lost while open"; worker.py's CARD_OPEN_LINE and CARD_CLOSED_LINE, which a plugin
// scenario checks against these texts). Neither names anything that identifies the card (no uuid, no name).
// kCardOpenLine: the moment the helper has accepted HELLO (it opens the card before it answers), before any
// setup upload or checkpoint restore (HelperProcess::markCardOpen). From it, any end of the run without
// kCardClosedLine is a card lost while open. kCardClosedLine: only once the helper acknowledged QUIT, its
// exit was seen and it exited with status 0 (tinygrad gives the card back during that exit); never after a
// failed QUIT, a timeout or a helper that had to be killed. On the reference device they mark that device
// opened and closed.
inline constexpr char kCardOpenLine[] = "emfdtd tinygpu: card open";
inline constexpr char kCardClosedLine[] = "emfdtd tinygpu: card closed";

// The helper's exit status when the card's close failed (its unload raised, a close step failed, or a
// resident power page's close was not confirmed, also at a failed open): EX_OSERR (sysexits.h). The helper's
// own definition is tinygpu_helper/quiesce.py CLOSE_FAILED_STATUS, which a helper scenario pins to this one;
// the exit list in docs/farm.md ("An eGPU lost while open") names it. Whatever the card-open line said, a
// helper ending with it means no later helper of this process opens a card (HelperProcess's destructor).
inline constexpr int kHelperCloseFailedExit = 71;

// Forgets that a helper's close failed earlier in this process (HelperProcess refuses every later open once
// one has: the second review of 2026-12-31, finding 2). For tests only: each scenario stands for a fresh
// emfdtd process (tinygpu_test_support.hpp's testConfig calls it).
void forgetFailedCloseForTests();

// A failure of the helper: it could not start, refused a request (its message), timed out or died.
struct HelperError : std::runtime_error {
  using std::runtime_error::runtime_error;
};

// Where the helper and its kernels are and how to run it.
struct HelperConfig {
  std::string python;              // the Python with tinygrad 0.14.0 (a venv's bin/python)
  std::filesystem::path package;   // the folder holding the tinygpu_helper package (its PYTHONPATH)
  std::filesystem::path cache;     // the kernel cache setup filled (cubins, devices.json)
  std::string backend = "tinygpu"; // "tinygpu", or "reference" (the kernels' C++ build: no GPU, for tests)
  // The card's uuid (`--device`'s choice), passed as the helper's --card: it refuses to run when the card
  // attached, or the card that opened, is another (docs/tinygpu.md, "Which card is which"). Empty: the only
  // card set up.
  std::string card;
  double requestTimeoutSeconds = 600; // longest wait for one reply before the helper counts as hung
  // The helper's own deadlines (docs/PLAN.md, "Helper watchdog"): it stops itself, printing where it hung,
  // when it has not answered in time, so a hang is named long before requestTimeoutSeconds. Loose on purpose:
  // a false stop loses an unattended run. Each is kept below requestTimeoutSeconds (TinyGpuEngine).
  double startDeadlineSeconds = 300;    // opening the card (GSP boot) and the long requests (INIT, readbacks)
  double stepDeadlineFloorSeconds = 60; // a step chunk at least: above tinygrad's ~30 s dead-card error
  double stepDeadlineFactor = 20;       // a step chunk: this many times its slowest measured time per step
  // How long the helper's watcher lets a helper whose emfdtd died exit by itself before it SIGKILLs it: a
  // killed helper leaves the card unopenable for a while, so only a really hung one may be killed (the
  // reasons for 30 s: tinygpu_helper/watchdog.py, DEFAULT_GRACE_SECONDS).
  double orphanGraceSeconds = 30;
  // The card guard (docs/tinygpu.md, "Card guard"): its data file (data/card_guard.json, found through
  // core::resourceDir by loadHelperConfig; empty: not given, and the helper then refuses a card it should
  // watch, rule R0) and the run folder's card_sensors.jsonl the helper writes every sample to (empty: no
  // file).
  std::filesystem::path guardData;
  std::filesystem::path sensorLog;
  // A TEST copy of guardData (app::kGuardTestDataVar with EMFDTD_TINYGPU_TESTING=1; empty: none), passed
  // beside it as --guard-test-data: the helper uses it only when it is no looser than guardData in every
  // value (tinygpu_helper/guard.py, load_test_data). Every output of the run names it.
  std::filesystem::path guardTestPath;
};

// The card guard's words (protocol::kGuardWordsBytes at `bytes`) as an alarm; nothing only for words of
// protocol::kGuardWordsVersion whose action is "none" (0). Too few bytes or another version is a STOP by
// R4 (the readings cannot be trusted), and any action but a warning (1) is a STOP: fail closed (the
// 2026-12-30 review). The before-open, page-hint and R0-cause flags are read only with `beforeOpenAllowed`
// (a GUARD reply to HELLO or INIT), never for a mid-run STOP.
std::optional<sim::DeviceAlarm> decodeGuardWords(std::span<const std::uint8_t> bytes,
                                                 bool beforeOpenAllowed = false);

// The card guard's alarm in a STEP reply of `portBytes` port words then the guard's words: a reply of any
// other length is a STOP by R4 (every STEP reply of the helper ends with the words); else decodeGuardWords.
std::optional<sim::DeviceAlarm> guardFromStepReply(std::span<const std::uint8_t> reply,
                                                   std::size_t portBytes);

// What the helper's SENSORS reply says: the run summary's lines, the card guard's alarm found after the last
// STEP ("guard": any action but a warning, 1, is a STOP, as is a field that is not an object), and, when the
// reply cannot be read, why (`problem`).
struct SensorsReply {
  std::vector<std::string> lines;
  std::optional<sim::DeviceAlarm> alarm;
  std::string problem;
};
// Parses `reply` (JSON {lines, guard}; empty when the request failed). A reply that cannot be read gives no
// lines and, when the helper's guard watches the card (`guarded`), a STOP by R4: a STOP pending at the run's
// end may be in it, so the run must not end as if all were well (the 2026-12-30 review).
SensorsReply parseSensorsReply(std::span<const std::uint8_t> reply, bool guarded);

// The configuration: the Python from $EMFDTD_TINYGPU_PYTHON, else from tinygpu.json in the user configuration
// folder ({"python": ..., "cache": ...}, written by scripts/tinygpu/setup.sh; the farm worker keeps HOME but
// not the variable, so the file reaches farm jobs too); the cache from $EMFDTD_TINYGPU_CACHE or the file,
// else the helper's default; the package from the installed share/emfdtd/tinygpu or the build tree. Empty
// when no Python is configured (the back end is then not offered).
std::optional<HelperConfig> loadHelperConfig();

// The cards the helper's probe lists, without opening any (the farm lists devices before every job): its JSON
// output, "[]" when it fails. Bounded to `timeoutSeconds`.
std::string probeDevices(const HelperConfig& config, double timeoutSeconds = 20);

// One row of `emfdtd --tinygpu-check`: a stable id, what was found, what to do when it failed.
struct HelperCheck {
  std::string id, detail, fix;
  bool ok = false;
};
// Whether this Mac is ready to run the TinyGPU back end: the configuration emfdtd found, then the helper's
// own checks (python, tinygrad, app, driver, app_zip, kernels, card, overrides: tinygpu_helper/checks.py).
struct HelperReport {
  bool configured = false;
  std::string python, cache, package;
  std::vector<HelperCheck> checks;
  // True when a helper is configured and every check passed.
  bool ok() const;
};
// Runs the checks: the configuration as a run would load it, then `python -m tinygpu_helper --check` (no card
// is opened; bounded to `timeoutSeconds`). Never throws: a failure is a failed row.
HelperReport checkHelper(double timeoutSeconds = 120);

// A TinyGPU-reachable card as `--list-devices` shows it.
struct Card {
  // "7467" (ASCII "tg") + PCI vendor + device id + 4 hex digits of a hash of its enclosure's Thunderbolt UID
  // (or of its PCIe root when no single enclosure is on its bus): 16 hex digits, never a Vulkan uuid
  // (iokit.py)
  std::string uuid;
  std::string name;     // from setup's record ("NVIDIA AD106 (TinyGPU)"), else "NVIDIA <device id> (TinyGPU)"
  std::string arch;     // "sm_89"; empty before setup compiled the kernels for this card
  double vramBytes = 0; // 0 before setup
  std::string root, enclosure; // its PCIe root ("Slot-2") and its enclosure's name, when known
  std::string note;            // what the helper says about it (a port-based uuid, a shared uuid, adopting)
  bool duplicate = false;      // another attached card has the same uuid: it cannot be chosen
};

// A --device selector that names no single TinyGPU card: none, several (an ambiguous prefix) or a card whose
// uuid another attached card shares. Its message names the candidates; emfdtd exits 2 on it (a usage error).
struct CardSelectionError : std::runtime_error {
  using std::runtime_error::runtime_error;
};
// The one card in `cards` whose uuid starts with `selector` (case-insensitive). Throws CardSelectionError
// when none does, when more than one does (naming each), or when the match is marked duplicate.
Card selectCard(const std::vector<Card>& cards, const std::string& selector);
// The machine-wide TinyGPU lock file emfdtd takes for the eGPU (in this user's temporary folder; the helper
// shares the open file, so it reads held while either has the card).
std::string tinygpuLockPath();

// The uuid prefix every TinyGPU card has: a `--device` selector starting with it names a TinyGPU card.
inline constexpr const char* kCardUuidPrefix = "7467";
// The cards the probe lists (no card is opened). Empty when the probe fails or finds none.
std::vector<Card> listCards(const HelperConfig& config);
// Whether `selector` (a --device value) names a TinyGPU card (starts with kCardUuidPrefix, at least 4 hex
// digits).
bool isCardSelector(const std::string& selector);

// One running helper: its pid, its request and reply pipes, its lifeline, and for the eGPU the machine-wide
// lock it holds. The lifeline is a pipe whose write end only this object holds (close-on-exec): the kernel
// closes it when emfdtd dies in any way, and the helper's watcher process then kills the helper, so a helper
// stuck inside tinygrad never outlives emfdtd with the card and the lock (docs/PLAN.md, "Helper watchdog").
class HelperProcess {
public:
  // Starts the helper serving `config.backend`. For the eGPU it first takes the machine-wide TinyGPU lock,
  // waiting for another process's run that holds it (tinygrad's own lock fails at once instead of waiting);
  // `onWait` is called once with the holder's description if it has to wait. Throws HelperError if the
  // helper cannot start, or at once if this process already has an eGPU helper (it would wait on itself) or
  // an earlier helper's close of an open card failed in this process (see the destructor).
  explicit HelperProcess(const HelperConfig& config, void (*onWait)(const std::string&) = nullptr);
  // Asks the helper to quit, waits for it, releases the lock. A card it had open (markCardOpen) that was not
  // given back cleanly (no acknowledged QUIT, or an exit other than 0) is recorded for the process: every
  // later HelperProcess of this process then throws HelperError in its constructor, naming that close.
  ~HelperProcess();
  HelperProcess(const HelperProcess&) = delete;
  HelperProcess& operator=(const HelperProcess&) = delete;

  // Sends one request (opcode and payload parts) with the helper's deadline for it (seconds, 0: none) and
  // returns the reply's payload; sending and the reply are each bounded by the request timeout. Throws
  // HelperError with the helper's message for a refused request, and kills the helper (it cannot be trusted
  // after) on a device error, a timeout, a missed deadline (named in the message) or a broken pipe. Throws
  // sim::DeviceStop for a request the card guard refused (protocol::kGuard), and leaves the helper running so
  // it closes the card normally (never killed for it: docs/hazards.md, H1).
  std::vector<std::uint8_t> call(std::uint32_t opcode, std::span<const std::span<const std::uint8_t>> parts,
                                 double deadlineSeconds = 0);
  // call() for a request without payload, or with one part.
  std::vector<std::uint8_t> call(std::uint32_t opcode, std::span<const std::uint8_t> part = {},
                                 double deadlineSeconds = 0);
  // The helper's process id (-1 once it has ended), for tests.
  int pid() const { return pid_; }
  // Says the card is open (kCardOpenLine on stderr), once HELLO was accepted; from then on the destructor
  // says kCardClosedLine after a clean close only.
  void markCardOpen();

private:
  // Ends the helper after a failure and closes the pipes: closes its request pipe and waits 30 s for it to
  // exit on its own, then SIGTERM, then SIGKILL (10 s each); the lifeline is closed last, once the helper has
  // been reaped (closing it earlier would make the watcher SIGKILL a helper in the middle of tinygrad's exit,
  // which left the card unbootable once: docs/tinygpu.md).
  void abandon();
  // Closes the lifeline's write end (only once the helper has exited).
  void closeLifeline();
  // Waits up to `seconds` for the helper to exit (end of file on its reply pipe, then the process) and reaps
  // it, keeping its wait status in exitStatus_; false on a timeout (the helper still runs).
  bool awaitExit(double seconds);
  // Waits up to `seconds` for child `pid` to exit (kqueue, no polling) and reaps it, its wait status in
  // `*status` when given; false on a timeout.
  static bool waitChild(int pid, double seconds, int* status = nullptr);
  // Gives the TinyGPU lock back and clears this process's eGPU flag (both only if taken).
  void releaseLock();
  // After QUIT: waits up to `seconds` for the helper to exit (its reply pipe reaching end of file), then
  // reaps it. Throws HelperError on a timeout (the caller then kills it).
  void waitForExit(double seconds);
  // Writes all of `data` to the helper; throws HelperError on a broken pipe.
  void writeAll(const std::uint8_t* data, std::size_t size);
  // Reads exactly `size` bytes within the request timeout; throws HelperError on a timeout or end of file.
  void readExact(std::uint8_t* data, std::size_t size);
  int pid_ = -1;
  int toHelper_ = -1, fromHelper_ = -1;
  int lifeline_ = -1; // the lifeline's write end (close-on-exec), held until the helper has exited
  // The request in flight, for naming a missed deadline: its opcode, when it was sent, its deadline (s).
  std::uint32_t requestOp_ = 0;
  std::chrono::steady_clock::time_point requestStart_{};
  double requestDeadline_ = 0;
  int lockFd_ = -1;
  bool ownsEgpuFlag_ = false; // this object set the one-eGPU-helper-per-process flag
  bool cardOpen_ = false;     // markCardOpen was called: the destructor says how the card was closed
  int exitStatus_ = -1;       // the helper's wait status once reaped by awaitExit (-1: not reaped there)
  double timeoutSeconds_;
};

} // namespace fdtd_tg
