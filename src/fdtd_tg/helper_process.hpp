// The TinyGPU helper process (docs/tinygpu.md): found from its configuration, started once per run with
// posix_spawn (never fork(): CLAUDE.md), driven over a dedicated fd pair, and stopped with the run.
#pragma once
#include <cstdint>
#include <filesystem>
#include <optional>
#include <span>
#include <stdexcept>
#include <string>
#include <vector>

namespace fdtd_tg {

// A failure of the helper: it could not start, refused a request (its message), timed out or died.
struct HelperError : std::runtime_error {
  using std::runtime_error::runtime_error;
};

// Where the helper and its kernels are and how to run it.
struct HelperConfig {
  std::string python;                 // the Python with tinygrad 0.14.0 (a venv's bin/python)
  std::filesystem::path package;      // the folder holding the tinygpu_helper package (its PYTHONPATH)
  std::filesystem::path cache;        // the kernel cache setup filled (cubins, devices.json)
  std::string backend = "tinygpu";    // "tinygpu", or "reference" (the kernels' C++ build: no GPU, for tests)
  double requestTimeoutSeconds = 600; // longest wait for one reply before the helper counts as hung
};

// The configuration: the Python from $EMFDTD_TINYGPU_PYTHON, else from tinygpu.json in the user configuration
// folder ({"python": ..., "cache": ...}, written by scripts/tinygpu/setup.sh; the farm worker keeps HOME but
// not the variable, so the file reaches farm jobs too); the cache from $EMFDTD_TINYGPU_CACHE or the file,
// else the helper's default; the package from the installed share/emfdtd/tinygpu or the build tree. Empty
// when no Python is configured (the back end is then not offered).
std::optional<HelperConfig> loadHelperConfig();

// The cards the helper's probe lists, without opening any (the farm lists devices before every job): its JSON
// output, "[]" when it fails. Bounded to `timeoutSeconds`.
std::string probeDevices(const HelperConfig& config, double timeoutSeconds = 20);

// A TinyGPU-reachable card as `--list-devices` shows it.
struct Card {
  std::string uuid; // "7467" (ASCII "tg") + PCI vendor + device id + "0000": hex, stable, never a Vulkan uuid
  std::string name; // from setup's record ("NVIDIA AD106 (TinyGPU)"), else "NVIDIA <device id> (TinyGPU)"
  std::string arch; // "sm_89"; empty before setup compiled the kernels
  double vramBytes = 0; // 0 before setup
};
// The uuid prefix every TinyGPU card has: a `--device` selector starting with it names a TinyGPU card.
inline constexpr const char* kCardUuidPrefix = "7467";
// The cards the probe lists (no card is opened). Empty when the probe fails or finds none.
std::vector<Card> listCards(const HelperConfig& config);
// Whether `selector` (a --device value) names a TinyGPU card (starts with kCardUuidPrefix, at least 4 hex
// digits).
bool isCardSelector(const std::string& selector);

// One running helper: its pid, its request and reply pipes, and for the eGPU the machine-wide lock it holds.
class HelperProcess {
public:
  // Starts the helper serving `config.backend`. For the eGPU it first takes the machine-wide TinyGPU lock,
  // waiting for another process's run that holds it (tinygrad's own lock fails at once instead of waiting);
  // `onWait` is called once with the holder's description if it has to wait. Throws HelperError if the
  // helper cannot start, or at once if this process already has an eGPU helper (it would wait on itself).
  explicit HelperProcess(const HelperConfig& config, void (*onWait)(const std::string&) = nullptr);
  // Asks the helper to quit, waits for it, releases the lock.
  ~HelperProcess();
  HelperProcess(const HelperProcess&) = delete;
  HelperProcess& operator=(const HelperProcess&) = delete;

  // Sends one request (opcode and payload parts) and returns the reply's payload; sending and the reply are
  // each bounded by the request timeout. Throws HelperError with the helper's message for a refused request,
  // and kills the helper (it cannot be trusted after) on a device error, a timeout or a broken pipe.
  std::vector<std::uint8_t> call(std::uint32_t opcode, std::span<const std::span<const std::uint8_t>> parts);
  // call() for a request without payload, or with one part.
  std::vector<std::uint8_t> call(std::uint32_t opcode, std::span<const std::uint8_t> part = {});
  // The helper's process id (-1 once it has ended), for tests.
  int pid() const { return pid_; }

private:
  // Ends the helper after a failure and closes the pipes: closes its request pipe and waits 30 s for it to
  // exit on its own, then SIGTERM, then SIGKILL (10 s each).
  void abandon();
  // Waits up to `seconds` for the helper to exit (end of file on its reply pipe, then the process) and reaps
  // it; false on a timeout (the helper still runs).
  bool awaitExit(double seconds);
  // Waits up to `seconds` for child `pid` to exit (kqueue, no polling) and reaps it; false on a timeout.
  static bool waitChild(int pid, double seconds);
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
  int lockFd_ = -1;
  bool ownsEgpuFlag_ = false; // this object set the one-eGPU-helper-per-process flag
  double timeoutSeconds_;
};

} // namespace fdtd_tg
