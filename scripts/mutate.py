#!/usr/bin/env python3
"""Mutation check of a test: each mutation is applied to the source, built and tested; a test that still passes
did not catch it (docs/lessons.md 26 and 34: 27 scenarios and 40 mutations once passed while the checks were
silent where they mattered, because every one started from the same edges). Promoted from the overnight runner
of 2026-11-30.

  mutate.py MUTATIONS.json [--build-dir build/release] [--target tests_cpu] [--timeout 300]

MUTATIONS.json: {"tests": "Catch2 filter", "mutations": [{"file": "src/...", "old": "...", "new": "..."}]}.
White space in "old" matches any white space (clang-format rewraps lines); "old" must occur exactly once in its
file, or nothing runs. The unmutated tests must pass before and after; every file is restored (and touched, so
the next build sees it) whatever happens. Exit status: 0 when every mutation was caught, 1 when one survived or
did not build, 3 when the batch was refused.
"""

import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def pattern(old):
    """The regular expression of `old` with any run of white space matching any white space."""
    return re.compile(r"\s+".join(re.escape(w) for w in old.split()))


def build_and_test(build_dir, target, tests, timeout):
    """(built, passed, last line of the test output)."""
    b = subprocess.run([os.path.join(ROOT, "scripts/with_cpu_lock.sh"), "-l", "mutate", "cmake", "--build",
                        build_dir, "--target", target], capture_output=True, text=True, cwd=ROOT)
    if b.returncode:
        return False, False, "does not build"
    exe = os.path.join(ROOT, build_dir, "tests", target)
    try:
        r = subprocess.run([exe, tests], capture_output=True, text=True, timeout=timeout, cwd=ROOT)
    except subprocess.TimeoutExpired:
        return True, False, "timed out"
    lines = [x for x in r.stdout.splitlines() if x.strip()]
    if "No tests ran" in r.stdout or "No test cases matched" in r.stdout:
        return True, False, "the filter matched no test"  # a filter that runs nothing catches everything
    return True, r.returncode == 0, lines[-1] if lines else "(no output)"


def main(argv):
    """Command line."""
    if not argv or argv[0].startswith("-"):
        print(__doc__)
        return 2
    opt = lambda name, default: argv[argv.index(name) + 1] if name in argv else default  # noqa: E731
    build_dir, target = opt("--build-dir", "build/release"), opt("--target", "tests_cpu")
    timeout = float(opt("--timeout", "300"))
    with open(argv[0]) as f:
        spec = json.load(f)
    tests, muts = spec["tests"], spec["mutations"]
    originals = {}
    for m in muts:
        p = os.path.join(ROOT, m["file"])
        if p not in originals:
            with open(p) as f:
                originals[p] = f.read()
    bad = [(m["file"], m["old"], len(pattern(m["old"]).findall(originals[os.path.join(ROOT, m["file"])])))
           for m in muts if len(pattern(m["old"]).findall(originals[os.path.join(ROOT, m["file"])])) != 1]
    if bad:
        print("REFUSED, not exactly one match (file, old, matches): %s" % bad)
        return 3
    before = build_and_test(build_dir, target, tests, timeout)
    print("BASELINE before:", before, flush=True)
    if not before[1]:
        print("REFUSED: the unmutated tests do not pass, so a failure would mean nothing")
        return 3
    survived = 0
    try:
        for m in muts:
            p = os.path.join(ROOT, m["file"])
            with open(p, "w") as f:
                f.write(pattern(m["old"]).sub(lambda _, n=m["new"]: n, originals[p], 1))
            built, ok, line = build_and_test(build_dir, target, tests, timeout)
            with open(p, "w") as f:
                f.write(originals[p])
            os.utime(p)
            word = "NOT BUILT" if not built else "SURVIVED" if ok else "caught"
            survived += word != "caught"
            print("%-9s %s: %s  ->  %s   [%s]" % (word, m["file"], m["old"], m["new"] or "(nothing)", line), flush=True)
    finally:
        for p, text in originals.items():
            with open(p, "w") as f:
                f.write(text)
            os.utime(p)
    after = build_and_test(build_dir, target, tests, timeout)
    print("BASELINE after:", after, flush=True)
    if not after[1]:
        print("the unmutated tests fail after the batch: the results above mean nothing")
        return 1
    print("%d of %d caught" % (len(muts) - survived, len(muts)))
    return 1 if survived else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
