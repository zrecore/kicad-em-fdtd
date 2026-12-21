#include "core/parallel.hpp"

#include "core/thread_annotations.hpp"

#include <algorithm>
#include <condition_variable>
#include <cstdint>
#include <cstdlib>
#include <exception>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <thread>
#include <utility>
#include <vector>

#if defined(_WIN32)
#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#elif defined(__APPLE__)
#include <sys/sysctl.h>
#else
#include <fstream>
#include <map>
#include <set>
#include <string>
#endif

namespace core {

// One branch per system, as in app/host_memory.cpp.
CpuCores cpuCores() {
  CpuCores c;
  c.logical = std::max(1, static_cast<int>(std::thread::hardware_concurrency()));
#if defined(_WIN32)
  // Cores of the highest efficiency class are the performance cores on a hybrid CPU; on others every core has
  // class 0, so all physical cores count.
  DWORD len = 0;
  GetLogicalProcessorInformationEx(RelationProcessorCore, nullptr, &len);
  std::vector<unsigned char> buf(len);
  auto* first = reinterpret_cast<SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX*>(buf.data());
  if (len > 0 && GetLogicalProcessorInformationEx(RelationProcessorCore, first, &len)) {
    int maxClass = -1, count = 0;
    for (DWORD off = 0; off < len;) {
      auto* p = reinterpret_cast<SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX*>(buf.data() + off);
      const int cls = p->Processor.EfficiencyClass;
      if (cls > maxClass) {
        maxClass = cls;
        count = 0;
      }
      if (cls == maxClass)
        ++count;
      off += p->Size;
    }
    if (count > 0)
      c.performance = count;
  }
#elif defined(__APPLE__)
  // perflevel0 is the fastest cluster on Apple silicon; Intel Macs have no perflevels, so physicalcpu.
  for (const char* key : {"hw.perflevel0.physicalcpu", "hw.physicalcpu"}) {
    int n = 0;
    std::size_t size = sizeof n;
    if (sysctlbyname(key, &n, &size, nullptr, 0) == 0 && n > 0) {
      c.performance = n;
      break;
    }
  }
#else
  // Physical cores are distinct (package, core) pairs; on a hybrid CPU only those of the largest cpu_capacity
  // count (the file is absent where all cores are alike).
  std::map<std::pair<int, int>, int> capacity; // (package, core) -> capacity
  for (int cpu = 0; cpu < c.logical * 4 + 64; ++cpu) {
    const std::string dir = "/sys/devices/system/cpu/cpu" + std::to_string(cpu);
    std::ifstream core(dir + "/topology/core_id"), pkg(dir + "/topology/physical_package_id");
    int coreId = -1, pkgId = -1, cap = 0;
    if (!(core >> coreId) || !(pkg >> pkgId))
      continue;
    std::ifstream capFile(dir + "/cpu_capacity");
    capFile >> cap;
    auto& slot = capacity[{pkgId, coreId}];
    slot = std::max(slot, cap);
  }
  int maxCap = 0;
  for (const auto& [key, cap] : capacity)
    maxCap = std::max(maxCap, cap);
  int count = 0;
  for (const auto& [key, cap] : capacity)
    count += cap == maxCap;
  if (count > 0)
    c.performance = count;
#endif
  c.performance = std::clamp(c.performance, 1, c.logical);
  return c;
}

int autoThreads(const CpuCores& cores, int granted) {
  int n = std::max(1, (31 * cores.logical + 20) / 40); // round(0.775 * logical) in integers
  if (cores.logical > 1)
    n = std::min(n, cores.logical - 1);
  if (granted > 0)
    n = std::min(n, granted);
  return std::max(1, n);
}

ThreadChoice resolveThreads(const std::string& flag, const std::string& env, const std::string& setting,
                            int autoValue, int maxThreads) {
  const std::pair<const std::string*, const char*> sources[] = {
      {&flag, "flag"}, {&env, "EMFDTD_THREADS"}, {&setting, "setting"}};
  for (const auto& [value, source] : sources) {
    if (value->empty())
      continue;
    if (*value == "auto")
      return {autoValue, source, true};
    const bool digits = std::ranges::all_of(*value, [](char ch) { return ch >= '0' && ch <= '9'; });
    const int n =
        digits && value->size() <= 6 ? static_cast<int>(std::strtol(value->c_str(), nullptr, 10)) : 0;
    if (n < 1 || n > maxThreads) {
      const std::string where = std::string(source) == "flag"      ? "--threads"
                                : std::string(source) == "setting" ? "the setting cpu_threads"
                                                                   : "EMFDTD_THREADS";
      throw std::invalid_argument(where + " is '" + *value + "': it takes auto or a whole number from 1 to " +
                                  std::to_string(maxThreads) + " (this computer's logical processors)");
    }
    return {n, source, false};
  }
  return {autoValue, "auto", true};
}

namespace {
// The process's choice. Written by main before any parallel work and read by every parallelFor; the mutex
// makes a later write (a test, or the window applying a changed setting between runs) safe as well.
std::mutex gChoiceMutex;
std::unique_ptr<ThreadChoice> gChoice FDTD_GUARDED_BY(gChoiceMutex); // null until set or first read

std::string gFlag FDTD_GUARDED_BY(gChoiceMutex); // the kept --threads value
std::string gEnv FDTD_GUARDED_BY(gChoiceMutex);  // the kept EMFDTD_THREADS value

// The automatic count on this machine, capped by the CPU lock's grant (scripts/with_cpu_lock.sh -c).
int autoHere() {
  const char* granted = std::getenv("EMFDTD_CPU_CORES_GRANTED");
  const long g = granted ? std::strtol(granted, nullptr, 10) : 0; // not a number reads as 0: no grant
  return autoThreads(cpuCores(), g > 0 && g < 100000 ? static_cast<int>(g) : 0);
}

// The choice before main sets one: auto.
ThreadChoice initialChoice() {
  return {autoHere(), "auto", true};
}
} // namespace

void setThreadChoice(const ThreadChoice& choice) {
  std::scoped_lock lock(gChoiceMutex);
  gChoice = std::make_unique<ThreadChoice>(choice);
  gChoice->threads = std::max(1, gChoice->threads);
}

ThreadChoice threadChoice() {
  std::scoped_lock lock(gChoiceMutex);
  if (!gChoice)
    gChoice = std::make_unique<ThreadChoice>(initialChoice());
  return *gChoice;
}

void setThreadSources(const std::string& flag, const std::string& env) {
  std::scoped_lock lock(gChoiceMutex);
  gFlag = flag;
  gEnv = env;
}

ThreadChoice applyThreadSetting(const std::string& setting) {
  std::string flag, env;
  {
    std::scoped_lock lock(gChoiceMutex);
    flag = gFlag;
    env = gEnv;
  }
  const ThreadChoice c = resolveThreads(flag, env, setting, autoHere(), cpuCores().logical);
  setThreadChoice(c);
  return c;
}

int threadBudget() {
  return threadChoice().threads;
}

namespace {
// This thread's ScopedThreadLimit (0 = none).
thread_local int tLimit = 0;
} // namespace

std::string threadBudgetText() {
  const ThreadChoice c = threadChoice();
  const std::string from = c.automatic                    ? "auto"
                           : c.source == "flag"           ? "--threads"
                           : c.source == "EMFDTD_THREADS" ? "EMFDTD_THREADS"
                                                          : "setting cpu_threads";
  if (tLimit > 0 &&
      tLimit < c.threads) // a CPU solve sharing the budget with the CPU drawing, on its own thread
    return std::to_string(tLimit) + " of " + std::to_string(cpuCores().logical) + " (" + from +
           "; the CPU drawing has " + std::to_string(c.threads - tLimit) + ")";
  return std::to_string(c.threads) + " of " + std::to_string(cpuCores().logical) + " (" + from + ")";
}

namespace {

// True on a thread while it runs chunks of a parallelFor (the caller as well as the workers): a parallelFor
// called there runs inline, so a pool never waits for itself.
thread_local bool tInsideChunks = false;

// The state a pool's workers share with it. It lives in a shared_ptr that every worker holds, so it outlives
// the Pool object until the last worker has left (see ~Pool).
struct PoolState {
  std::mutex mu;
  std::condition_variable wake, done;
  // The current job, all guarded by mu.
  const std::function<void(std::size_t, std::size_t)>* fn = nullptr;
  std::size_t count = 0, chunk = 1, nChunks = 0, next = 0, finished = 0;
  std::uint64_t generation = 0;
  bool stop = false;
  std::exception_ptr error;
};

// Claims and runs chunks of job `gen` until none is left (or another job has started); each chunk is claimed
// and counted finished under the mutex, so a worker that wakes late can never run a chunk of a finished job
// (or of the next one) with stale arguments. One uncontended lock per chunk costs far less than a chunk (a z
// plane of the solver).
void claimChunks(PoolState& st, std::uint64_t gen) {
  const bool outer = tInsideChunks;
  tInsideChunks = true;
  std::unique_lock<std::mutex> lock(st.mu);
  while (!st.stop && st.generation == gen && st.next < st.nChunks) {
    const std::size_t c = st.next++;
    const auto* fn = st.fn;
    const std::size_t b = c * st.chunk, e = std::min(st.count, (c + 1) * st.chunk);
    lock.unlock();
    std::exception_ptr err;
    try {
      (*fn)(b, e);
    } catch (...) {
      err = std::current_exception();
    }
    lock.lock();
    if (err && !st.error)
      st.error = err;
    if (++st.finished == st.nChunks)
      st.done.notify_one();
  }
  lock.unlock();
  tInsideChunks = outer;
}

// A worker: sleeps until a new job (or stop), claims its chunks, repeats; holds the state alive while it
// runs.
void workerLoop(const std::shared_ptr<PoolState>& st) {
  std::uint64_t seen = 0;
  for (;;) {
    {
      std::unique_lock<std::mutex> lock(st->mu);
      st->wake.wait(lock, [&] { return st->stop || st->generation != seen; });
      if (st->stop)
        return;
      seen = st->generation;
    }
    claimChunks(*st, seen);
  }
}

// A persistent pool owned by one calling thread. Workers sleep on a condition variable between calls; a call
// publishes its job under the mutex with a new generation number and returns once every chunk has been
// counted finished. The mutex and condition variable hand-off is the pattern ThreadSanitizer verified clean;
// std::barrier was reported racy under libc++ (docs/PLAN.md, "CPU and GPU parallelism").
class Pool {
public:
  // Starts `threads - 1` workers (the caller is the last thread).
  explicit Pool(int threads) : threads_(threads), st_(std::make_shared<PoolState>()) {
    for (int t = 1; t < threads_; ++t)
      workers_.emplace_back([st = st_] { workerLoop(st); });
  }
  // Tells the workers to stop and lets them finish on their own (detached) instead of joining them. The pool
  // is thread_local, and MSVC runs thread_local destructors under the loader lock, which an exiting thread
  // also needs: a join there deadlocked the Windows CI (2026-12-20). No chunk can be running here (every call
  // waits for all its chunks), and each worker keeps the shared state alive until it has returned.
  ~Pool() {
    {
      std::scoped_lock lock(st_->mu);
      st_->stop = true;
    }
    st_->wake.notify_all();
    for (auto& w : workers_)
      w.detach();
  }
  Pool(const Pool&) = delete;
  Pool& operator=(const Pool&) = delete;

  // The thread count this pool was built for (workers plus the caller).
  int threads() const { return threads_; }

  // Runs every chunk across the pool and the caller; rethrows the first exception after all chunks ended.
  void run(std::size_t count, std::size_t chunk, const std::function<void(std::size_t, std::size_t)>& fn) {
    PoolState& st = *st_;
    std::uint64_t gen;
    {
      std::scoped_lock lock(st.mu);
      st.fn = &fn;
      st.count = count;
      st.chunk = chunk;
      st.nChunks = (count + chunk - 1) / chunk;
      st.next = 0;
      st.finished = 0;
      st.error = nullptr;
      gen = ++st.generation;
    }
    st.wake.notify_all();
    claimChunks(st, gen);
    std::unique_lock<std::mutex> lock(st.mu);
    st.done.wait(lock, [&] { return st.finished == st.nChunks; });
    st.fn = nullptr;
    if (st.error)
      std::rethrow_exception(std::exchange(st.error, nullptr));
  }

private:
  const int threads_;
  std::shared_ptr<PoolState> st_;
  std::vector<std::thread> workers_;
};

// The calling thread's pool, rebuilt when it is asked for another thread count.
thread_local std::unique_ptr<Pool> tPool;

} // namespace

int drawingShare(int budget) {
  return budget <= 1 ? 0 : budget <= 4 ? 1 : 2;
}

// Sets this thread's limit, keeping the one it replaces.
ScopedThreadLimit::ScopedThreadLimit(int threads) : saved_(tLimit) {
  tLimit = std::max(0, threads);
}

// Puts the replaced limit back.
ScopedThreadLimit::~ScopedThreadLimit() {
  tLimit = saved_;
}

void parallelFor(std::size_t count, std::size_t chunk,
                 const std::function<void(std::size_t, std::size_t)>& fn, int threads) {
  chunk = std::max<std::size_t>(chunk, 1);
  const std::size_t nChunks = (count + chunk - 1) / chunk;
  if (threads <= 0)
    threads = tLimit > 0 ? std::min(tLimit, threadBudget()) : threadBudget();
  // The pool is sized by the requested count, never by this call's chunk count: the solver's loops alternate
  // between nz - 1, nz and nz + 1 planes, and a pool rebuilt to each would join and start threads up to 12
  // times a step once the count reached nz. With fewer chunks than threads the surplus workers find none.
  if (threads <= 1 || nChunks <= 1 ||
      tInsideChunks) { // serial, or nested inside a parallelFor: inline, in chunk order
    const bool outer = tInsideChunks;
    tInsideChunks = true;
    try {
      for (std::size_t c = 0; c < nChunks; ++c)
        fn(c * chunk, std::min(count, (c + 1) * chunk));
    } catch (...) {
      tInsideChunks = outer;
      throw;
    }
    tInsideChunks = outer;
    return;
  }
  if (!tPool || tPool->threads() != threads)
    tPool = std::make_unique<Pool>(threads);
  tPool->run(count, chunk, fn);
}

} // namespace core
