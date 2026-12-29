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
#include <atomic>
#include <cstddef>
#include <cstdint>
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
  int asked = 0;   // the explicit count asked for, when the CPU lock's grant lowered it (0 = not lowered)
  int granted = 0; // the grant that lowered it (EMFDTD_CPU_CORES_GRANTED; 0 = not lowered)
};

// The thread count, from the first of these that is set: the --threads flag, the EMFDTD_THREADS environment
// variable, the cpu_threads setting. Each is "auto", "" (not set) or a whole number from 1 to `maxThreads`.
// Throws std::invalid_argument naming the source when a value is neither (a value above `maxThreads` is
// refused even under a grant, never lowered). With a CPU-lock grant (`granted` > 0, EMFDTD_CPU_CORES_GRANTED)
// an explicit number above it becomes the grant, and the choice keeps the request in `asked` and `granted`;
// the user's decision (2026-12-29, option A): the queue's grant caps every source, not only auto (`autoValue`
// is the caller's, already capped by autoThreads). Only this resolution is capped: setThreadChoice and an
// explicit parallelFor count are not, so the thread-count scenarios still compare the counts they name inside
// a grant.
ThreadChoice resolveThreads(const std::string& flag, const std::string& env, const std::string& setting,
                            int autoValue, int maxThreads, int granted = 0);
// The one line a run prints (on stderr) when the grant lowered an explicit request, naming the source, the
// request and the grant: "CPU threads: --threads asked for 8, but the CPU queue granted 2 cores
// (EMFDTD_CPU_CORES_GRANTED), so this run uses 2"; "" when nothing was lowered.
std::string threadGrantNote(const ThreadChoice& choice);
// The CPU lock's grant in this process's environment (EMFDTD_CPU_CORES_GRANTED; scripts/with_cpu_lock.sh sets
// it, to the whole budget without -c), or 0 when there is none or it is not a number from 1 to 99999.
int grantedCores();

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
// Resolves the kept flag and environment, then `setting`, then auto, every source capped by
// EMFDTD_CPU_CORES_GRANTED (resolveThreads), makes the result the process's choice and returns it. Throws
// std::invalid_argument as resolveThreads does. Prints nothing: the window calls it on every Settings change,
// so main prints threadGrantNote once at startup.
ThreadChoice applyThreadSetting(const std::string& setting);
// "6 of 8 (auto)": the budget, the logical processors, and where the count came from; on a thread under a
// ScopedThreadLimit, that thread's share: "4 of 8 (auto; the CPU drawing has 2)", or, when the limit followed
// a value that changed during the scope, the range its parallelFor calls used: "4 to 6 of 8 (auto; the CPU
// drawing borrowed up to 2 while it drew the 3D view)".
std::string threadBudgetText();

// The CPU drawing's share of the budget while a CPU solve runs beside it in the same process (the solver
// takes the rest): 2 from a budget of 5 up, 1 below that, 0 (no split) at a budget of 1. Measured 2026-12-20
// on the patch (docs/PLAN.md, "CPU and GPU parallelism"): with 6 threads each the 8 cores were oversubscribed
// and the solve lost 38 %; 4 + 2 lost 24 % and the drawing, which lowers its resolution to keep its frame
// time, took about 63 ms a frame at full resolution instead of 35.
int drawingShare(int budget);

// The most the CPU drawing may take from `budget`: the solver keeps the majority, (budget - 1) / 2 and at
// least 1 (0 for a budget of 1, nothing to share). On a 4-thread machine (budget 3) that is 1 whatever the
// picture (out/drawshare-20261221/CRITERION.md, Amendment 1).
int maxDrawingShare(int budget);

// The drawing's next share, decided from what it achieves, so each machine finds its own split (the user,
// 2026-12-21: "ensure our code can automatically determine the best configuration"). achievedPixels: the
// pixels the view renders in its 16 ms frame at the `current` share, measured; targetPixels: what it should
// reach. Below 85 % of the target it takes one more (the PC measured a jump by proportion overshooting: 2
// would have gone to 4 where 3 reached 98 % of the target, 2026-12-21). A thread is given back only when the
// share minus one, by that proportion, would still reach 125 % (a dead band: on this Mac one thread drew the
// saved 10 mm demo run's 3D view at 113 % and must not flip), and never below `floor`, the share above one
// the picture was measured too coarse at (the caller keeps it): a fixed cost per frame makes a smaller share
// look worse than proportion says, and without the floor the window flipped 2 <-> 3 at a budget of 8. Time at
// the share (secondsAtShare): nothing moves before 1.5 s, nothing is given back before 5 s. Always 1 ..
// maxDrawingShare(budget); no measurement (achievedPixels <= 0) keeps `current`, clamped. A pure function.
int adaptDrawingShare(int budget, int current, double achievedPixels, double targetPixels,
                      double secondsAtShare, int floor);

// How the CPU drawing gets its threads beside a CPU solve: Take reserves them from the solve's budget; Add
// runs them on top of it, in the room the automatic count leaves (the user, 2026-12-21: yes to going beyond
// the budget while the 3D view is drawn, chosen by measuring the solve both ways). The PC measured adding
// faster on every row (budget 9: 9 + 9 lost 12 % against 23 % for 6 + 3), this Mac only at 2 threads (6 + 2:
// 287 Mcells/s against 259 for 4 + 2; 6 + 1: 302 against 296 for 5 + 1): out/drawshare-20261221/CRITERION.md.
enum class DrawMode : std::uint8_t { Take, Add };
// The threads the drawing may add on top of `budget`: its whole share (maxDrawingShare), even past the
// logical processors (the user, 2026-12-21: leaving threads for other programs is a reasonable effort, "no
// guarantees. we take priority"; whether adding is faster is measured, pickDrawMode), and none unless the
// count is automatic: an explicit --threads, EMFDTD_THREADS, setting, or CPU-lock grant stays a hard limit.
int maxDrawingAdd(int budget, bool automatic);
// Whether a CPU-lock grant (EMFDTD_CPU_CORES_GRANTED; 0 = none) leaves room to add: scripts/with_cpu_lock.sh
// exports it for every job, and a job without -c is granted the whole budget (the performance cores) and
// holds the machine alone, so only a smaller grant, a slot shared with other jobs, is a limit not to pass.
bool grantAllowsAdding(long granted, int performanceCores);
// Whether this process's count may be added to now: automatic, and no shared CPU-lock slot
// (grantAllowsAdding).
bool drawingMayAdd();
// The threads to reserve from the solve for a drawing share: all of it to Take; to Add, what the room cannot
// hold.
int drawingReserve(DrawMode mode, int share, int addRoom);
// The mode from the solve's measured speed in three arms run one after another, take, add, take: Add only if
// it beats both take arms by 3 % and the take arms agree within 10 %; otherwise Take (the default chosen
// before measuring: it stays within the budget). Any reading <= 0 gives Take. A pure function.
DrawMode pickDrawMode(double take1, double add, double take2);
// The most threads the drawing ran on top of the budget since the last reset, for threadBudgetText: the
// window notes it (any thread), and resets it when a run starts.
void noteDrawingAdded(int threads);
// Forgets the threads noted so far: the window calls it when a run starts.
void resetDrawingAdded();

// While alive, parallelFor calls on the creating thread that ask for the budget (threads 0) use at most
// `threads` instead (0 = no limit). For a CPU solve that shares the budget with the CPU drawing. Not
// copyable.
class ScopedThreadLimit {
public:
  // Sets this thread's limit to `threads` (0 = none), keeping the one it replaces.
  explicit ScopedThreadLimit(int threads);
  // Makes this thread's calls leave out `reserved` threads of the budget (at least 1 remains), read when each
  // parallelFor call starts: the window moves it as the CPU drawing takes or gives back threads, between
  // calls, never inside one, and a budget changed in Settings is followed too. A result does not depend on
  // the thread count, so it stays the same. `reserved` must outlive this.
  explicit ScopedThreadLimit(const std::atomic<int>& reserved);
  // Puts the replaced limit back.
  ~ScopedThreadLimit();
  ScopedThreadLimit(const ScopedThreadLimit&) = delete;
  ScopedThreadLimit& operator=(const ScopedThreadLimit&) = delete;

private:
  int saved_, savedMin_, savedMax_;
  const std::atomic<int>* savedLive_;
};

// Runs fn(begin, end) for every chunk [c * chunk, min(count, (c + 1) * chunk)) of [0, count) on up to
// `threads` threads (0 = threadBudget(), or less under this thread's ScopedThreadLimit), and returns when all
// chunks are done. chunk 0 is taken as 1. The first exception a chunk throws is rethrown here after the other
// chunks have finished. See the rules at the top of this file.
void parallelFor(std::size_t count, std::size_t chunk,
                 const std::function<void(std::size_t, std::size_t)>& fn, int threads = 0);

} // namespace core
