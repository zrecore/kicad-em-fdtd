// A deliberate data race; the ThreadSanitizer job runs it and requires ThreadSanitizer to report it and
// exit non-zero. If a compiler, flag or runner change ever turned the sanitizer off, the ThreadSanitizer job
// would pass without checking anything; this program fails it instead (docs/PLAN.md, "CPU and GPU
// parallelism").
#include <cstdio>
#include <thread>

// Written by two threads with no synchronization: the race ThreadSanitizer must see.
static int gShared = 0;

// Increments gShared many times (the racing writer).
static void bump() {
  for (int i = 0; i < 100000; ++i)
    gShared = gShared + 1;
}

// Runs two racing writers; prints the (meaningless) total so the work is not optimized away.
int main() {
  std::thread a(bump), b(bump); // test code: the race is the point
  a.join();
  b.join();
  std::printf("tsan_canary: %d (a ThreadSanitizer report above means the sanitizer works)\n", gShared);
  return 0;
}
