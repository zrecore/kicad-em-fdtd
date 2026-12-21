// The one way our numerical code uses more than one thread, and how many it may use (docs/PLAN.md, "CPU and
// GPU parallelism, and sharing the machine"; the user: "guarantee thread safety", 2026-12-20).
//
// Thread safety by construction:
//   - parallelFor cuts [0, count) into fixed chunks whose boundaries depend only on count and chunk, never on
//   the
//     thread count; each chunk is handed to exactly one thread, and the call returns after every chunk is
//     done.
//   - The caller's function must write only inside its own [begin, end) (or per-chunk slots) and treat
//   everything
//     else as read-only for the whole call. Reductions keep one partial per chunk and are combined by the
//     caller in chunk order, so a sum is the same at any thread count.
//   - Each calling thread has its own pool (thread_local), so two threads that call parallelFor at once share
//     nothing; a parallelFor called from inside a worker runs inline instead of waiting for its own pool.
//   - With one thread the same chunks run inline on the caller, in order: the serial and threaded paths are
//   one.
// scripts/thread_lint.py fails the build on std::thread, std::async and friends anywhere else in src/ and
// apps/ (an allowlist names the long-lived threads that are not numerical: the window's solve thread, the
// farm client).
#pragma once
#include <cstddef>
#include <functional>
#include <string>

namespace core {

// Cores of this machine: the performance cores (Apple silicon perflevel0, Windows' highest efficiency class,
// Linux's largest cpu_capacity; all physical cores where there is only one kind) and the logical processors.
struct CpuCores {
  int performance = 1;
  int logical = 1;
};
// This machine's cores, read from the system each call (cheap: one or two system calls).
CpuCores cpuCores();

// The automatic thread count: the whole number closest to 75 to 80 % of the logical processors (round(0.775
// N), which lies inside the band whenever a whole number fits there), at least 1, at most logical - 1 when
// there is more than one, and no more than `granted` when the CPU lock granted fewer cores (0 = no grant).
// The user's decision (2026-12-20); the measurements behind the earlier default of half are in docs/PLAN.md,
// "CPU and GPU parallelism".
int autoThreads(const CpuCores& cores, int granted);

// Where a thread count came from, for the run summary and the Settings line.
struct ThreadChoice {
  int threads = 1;
  std::string source; // "flag", "EMFDTD_THREADS", "setting" or "auto"
  bool automatic = true;
};

// The thread count, from the first of these that is set: the --threads flag, the EMFDTD_THREADS environment
// variable, the cpu_threads setting. Each is "auto", "" (not set) or a whole number from 1 to `maxThreads`.
// Throws std::invalid_argument naming the source when a value is neither.
ThreadChoice resolveThreads(const std::string& flag, const std::string& env, const std::string& setting,
                            int autoValue, int maxThreads);

// The process's thread count, chosen once at startup (main) before any parallel work; threadBudget() reads
// it. Before any call to setThreadChoice the budget is autoThreads(cpuCores(), EMFDTD_CPU_CORES_GRANTED).
void setThreadChoice(const ThreadChoice& choice);
// The process's current choice (auto until something sets one).
ThreadChoice threadChoice();
// The thread count every parallelFor uses by default: threadChoice().threads.
int threadBudget();
// The --threads flag's and EMFDTD_THREADS's values ("" = not given), kept so that a changed setting (the
// window's Settings, between runs) can be resolved again with them; main sets them once at startup.
void setThreadSources(const std::string& flag, const std::string& env);
// Resolves the kept flag and environment, then `setting`, then auto (capped by EMFDTD_CPU_CORES_GRANTED),
// makes the result the process's choice and returns it. Throws std::invalid_argument as resolveThreads does.
ThreadChoice applyThreadSetting(const std::string& setting);
// "6 of 8 (auto)": the budget, the logical processors, and where the count came from; on a thread under a
// ScopedThreadLimit, that thread's share: "4 of 8 (auto; the CPU drawing has 2)".
std::string threadBudgetText();

// The CPU drawing's share of the budget while a CPU solve runs beside it in the same process (the solver
// takes the rest): 2 from a budget of 5 up, 1 below that, 0 (no split) at a budget of 1. Measured 2026-12-20
// on the patch (docs/PLAN.md, "CPU and GPU parallelism"): with 6 threads each the 8 cores were oversubscribed
// and the solve lost 38 %; 4 + 2 lost 24 % and the drawing, which lowers its resolution to keep its frame
// time, took about 63 ms a frame at full resolution instead of 35.
int drawingShare(int budget);

// While alive, parallelFor calls on the creating thread that ask for the budget (threads 0) use at most
// `threads` instead (0 = no limit). For a CPU solve that shares the budget with the CPU drawing. Not
// copyable.
class ScopedThreadLimit {
public:
  // Sets this thread's limit to `threads` (0 = none), keeping the one it replaces.
  explicit ScopedThreadLimit(int threads);
  // Puts the replaced limit back.
  ~ScopedThreadLimit();
  ScopedThreadLimit(const ScopedThreadLimit&) = delete;
  ScopedThreadLimit& operator=(const ScopedThreadLimit&) = delete;

private:
  int saved_;
};

// Runs fn(begin, end) for every chunk [c * chunk, min(count, (c + 1) * chunk)) of [0, count) on up to
// `threads` threads (0 = threadBudget(), or less under this thread's ScopedThreadLimit), and returns when all
// chunks are done. chunk 0 is taken as 1. The first exception a chunk throws is rethrown here after the other
// chunks have finished. See the rules at the top of this file.
void parallelFor(std::size_t count, std::size_t chunk,
                 const std::function<void(std::size_t, std::size_t)>& fn, int threads = 0);

} // namespace core
