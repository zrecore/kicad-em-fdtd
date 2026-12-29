#!/usr/bin/env python3
"""Picks a small replay corpus from a libFuzzer merge control file (docs/fuzzing.md, "The corpus").

libFuzzer's own merge keeps every input that adds a feature (hit counts included), which for a rich target is
hundreds of files; the committed corpus should be a few dozen, replayed by every build under the sanitizers.
This reads the control file a merge wrote (-merge=1 -merge_control_file=F: the input paths, then a COV line of
coverage edges per input) and picks greedily: every reproducer of a fixed finding (a file named regress-*),
then, one at a time, the input that covers the most edges not yet covered (the smaller file on a tie), until
--max inputs or no input adds an edge. The picks are copied, names kept, into OUT_DIR, which must not exist.

    python3 scripts/fuzz_pick.py CONTROL_FILE OUT_DIR [--max N]

Prints how many edges the picks cover of all the inputs cover. Standard library only (Python 3.9).
"""

import argparse
import os
import shutil
import sys


def read_control(path):
    """(paths, edges) from a merge control file: the input paths in order, and per input index the set of
    coverage edges its COV line lists (inputs that crashed or never started have none)."""
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = f.read().splitlines()
    count = int(lines[0])
    paths = lines[2 : 2 + count]
    edges = {}
    for line in lines[2 + count :]:
        if line.startswith("COV "):
            parts = line.split()
            edges[int(parts[1])] = set(parts[2:])
    return paths, edges


def pick(paths, edges, limit):
    """The chosen input indexes: the regress-* reproducers first, then greedy by new edges (ties: the
    smaller file, then the earlier index), at most `limit` in all unless the reproducers alone are more."""
    chosen = [i for i, p in enumerate(paths) if os.path.basename(p).startswith("regress-")]
    covered = set()
    for i in chosen:
        covered |= edges.get(i, set())
    sizes = {i: os.path.getsize(p) for i, p in enumerate(paths) if os.path.exists(p)}
    left = [i for i in edges if i in sizes and i not in chosen]
    while len(chosen) < limit and left:
        best = max(left, key=lambda i: (len(edges[i] - covered), -sizes[i], -i))
        gain = len(edges[best] - covered)
        if gain == 0:
            break
        chosen.append(best)
        covered |= edges[best]
        left.remove(best)
    return chosen, covered


def main(argv):
    """Parses the arguments, picks and copies; returns the exit code (2: bad arguments or OUT_DIR exists)."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("control")
    ap.add_argument("out_dir")
    ap.add_argument("--max", type=int, default=40)
    args = ap.parse_args(argv)
    if os.path.exists(args.out_dir):
        print(f"fuzz_pick: {args.out_dir} exists; give a new folder", file=sys.stderr)
        return 2
    paths, edges = read_control(args.control)
    chosen, covered = pick(paths, edges, args.max)
    total = set().union(*edges.values()) if edges else set()
    os.makedirs(args.out_dir)
    names = set()
    for i in chosen:
        name = os.path.basename(paths[i])
        if name in names:  # the same file in two input folders
            continue
        names.add(name)
        shutil.copy2(paths[i], os.path.join(args.out_dir, name))
    print(f"fuzz_pick: {len(names)} of {len(paths)} inputs, covering {len(covered)} of {len(total)} edges")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
