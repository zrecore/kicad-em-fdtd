#!/usr/bin/env python3
"""Fails when C++ code in src/ or apps/ starts a thread any other way than core::parallelFor.

Thread safety is guaranteed by construction (docs/PLAN.md, "CPU and GPU parallelism"; the user: "guarantee
thread safety", 2026-12-20): numerical work goes through core::parallelFor (src/core/parallel.hpp: fixed
chunks, disjoint writes, a join before it returns), which ThreadSanitizer and the bit-identical scenarios
check. A raw std::thread, std::async, OpenMP pragma, parallel algorithm or OS thread call elsewhere would
bypass all of that, so this check reads the source and refuses one, unless it is on the allowlist below: the
few long-lived threads that are not numerical, each with the reason it is allowed. Comments and string
literals are ignored.

  python3 scripts/thread_lint.py [FILE ...]   (default: every C++ file under src/ and apps/); exit 1 with one
  line per finding
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BANNED = re.compile(
    r"\bstd::(thread|jthread|async)\b|\bpthread_create\b|#\s*pragma\s+omp\b|\bstd::execution::|"
    r"\bCreateThread\b|\b_beginthread(ex)?\b|\bdispatch_(async|apply)\b"
)
# The one file that may start worker threads.
PRIMITIVE = "src/core/parallel.cpp"
# (file, the line's code with spaces collapsed) -> why that thread is allowed. A moved line still matches; an
# edited one must be looked at again, which is the point.
ALLOW = {
    ("src/app/farm_client.hpp", "std::thread thread_;"): "the farm client's network loop: one long-lived "
    "thread whose shared members are guarded by mu_ (tests: farm_client_test.cpp, ThreadSanitizer job)",
    ("src/app/farm_client.cpp", "thread_ = std::thread([this] { loop(); });"): "starts that loop",
    ("src/app/farm_client.hpp", "std::vector<std::thread> actions_;"): "the farm client's one-off actions "
    "(the tool run with a timeout), joined in the destructor; results are handed back under mu_",
    ("apps/emfdtd/ui.hpp", "std::thread worker_;"): "the window's solve thread: the UI must keep drawing "
    "while a run goes on; shared state under mu_ (ThreadSanitizer: the window path, docs/PLAN.md)",
    ("apps/emfdtd/ui.cpp", "worker_ = std::thread([this] { runWorker(); });"): "starts that solve thread",
    ("apps/emfdtd/ui.hpp", "std::thread sweepWorker_;"): "the window's sweep thread, the same pattern",
    ("apps/emfdtd/ui.cpp", "sweepWorker_ = std::thread([this, spec, stamp, notes, shownText] {"): "starts it",
    ("apps/emfdtd/ui.hpp", "std::thread feedWorker_;"): "the Antenna tab's feed-line solve, off the draw "
    "thread; its result is handed back under feedMutex_",
    ("apps/emfdtd/ui.cpp", "feedWorker_ = std::thread([this, report] {"): "starts it",
    ("apps/emfdtd/main.cpp", "std::thread worker(work);"): "--view: the solve runs beside the viewer window, "
    "joined before the run's results are read",
}


def code_of(line: str) -> str:
    """The line without // comments and string or character literals (crude, enough for this check)."""
    line = re.sub(r'"(\\.|[^"\\])*"', '""', line)
    line = re.sub(r"'(\\.|[^'\\])*'", "''", line)
    return line.split("//", 1)[0]


def findings(path: Path) -> list:
    """Lines of `path` that start a thread outside the primitive and the allowlist, as 'file:line: text'."""
    rel = path.resolve().relative_to(ROOT).as_posix()
    if rel == PRIMITIVE:
        return []
    out = []
    in_block = False
    for i, raw in enumerate(path.read_text(encoding="utf-8").split("\n")):
        line = raw
        if in_block:  # inside a /* ... */ comment
            if "*/" not in line:
                continue
            line, in_block = line.split("*/", 1)[1], False
        if "/*" in line and "*/" not in line.split("/*", 1)[1]:
            line, in_block = line.split("/*", 1)[0], True
        code = code_of(line)
        if not BANNED.search(code):
            continue
        if (rel, " ".join(raw.split())) in ALLOW:
            continue
        out.append(f"{rel}:{i + 1}: {raw.strip()[:100]}")
    return out


def main(argv: list) -> int:
    """Checks the given files (default: all of src/ and apps/); 1 on a finding or a stale allowlist entry."""
    files = [Path(a) for a in argv] or sorted(
        p
        for d in ("src", "apps")
        for p in (ROOT / d).rglob("*")
        if p.suffix in (".cpp", ".hpp", ".h", ".mm", ".cc")
    )
    bad = [f for p in files for f in findings(p)]
    for f in bad:
        print(f)
    if bad:
        print(
            "thread_lint: threads start only through core::parallelFor (src/core/parallel.hpp); a long-lived "
            "thread that is not numerical needs an entry with its reason in scripts/thread_lint.py",
            file=sys.stderr,
        )
        return 1
    # an allowlist entry whose line is gone is stale: it would silently allow the next thread of that text
    seen = {
        (p.resolve().relative_to(ROOT).as_posix(), " ".join(line.split()))
        for p in files
        for line in p.read_text(encoding="utf-8").split("\n")
    }
    stale = [k for k in ALLOW if k not in seen] if not argv else []
    for f, text in stale:
        print(f"thread_lint: allowlist entry no longer in {f}: {text}", file=sys.stderr)
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
