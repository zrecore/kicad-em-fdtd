#!/usr/bin/env python3
"""Picks a small replay corpus from a libFuzzer set-cover merge's control file (docs/fuzzing.md, "The corpus").

libFuzzer's own merge keeps every input that adds a feature, which for a rich target is hundreds of files; the
committed corpus should be a few dozen, replayed by every build under the sanitizers. scripts/fuzz.sh --merge
runs the merge as -set_cover_merge=1 -use_counters=0 -merge_control_file=F: in that mode each input's FT line in
the control file lists every feature the input reaches (with -use_counters=0, one feature per covered edge, no
hit-count buckets). A plain -merge=1 writes only the features an input reaches first (inputs run smallest
first), so its sets are disjoint and a greedy pick over them is meaningless (checked 2026-12-29: on all eight
targets the per-input sets of a -merge=1 control file summed to exactly their union; on the phasors target a
-set_cover_merge=1 file's summed to about 20 times it).

The pick: every reproducer of a fixed finding (a file named regress-*), then up to --max more inputs, one at a
time, each the input that reaches the most features not yet reached (the smaller file on a tie), stopping early
when no input adds one. The picks are copied, names kept, into OUT_DIR, which must not exist.

    python3 scripts/fuzz_pick.py CONTROL_FILE OUT_DIR [--max N]

Prints how many features the picks reach of all the inputs reach (a true figure only for a set-cover control
file). Standard library only (Python 3.9).
"""

import argparse
import os
import shutil
import sys


def read_control(path):
    """(paths, features) from a merge control file: the input paths in order, and per input index the set of
    features its FT line lists (inputs that crashed or never started have none)."""
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = f.read().splitlines()
    count = int(lines[0])
    paths = lines[2 : 2 + count]
    features = {}
    for line in lines[2 + count :]:
        if line.startswith("FT "):
            parts = line.split()
            features[int(parts[1])] = set(parts[2:])
    return paths, features


def pick(paths, features, extra):
    """(chosen indexes, features reached): every regress-* reproducer, then at most `extra` more inputs, greedy
    by new features (ties: the smaller file, then the earlier index)."""
    chosen = [i for i, p in enumerate(paths) if os.path.basename(p).startswith("regress-")]
    reached = set()
    for i in chosen:
        reached |= features.get(i, set())
    sizes = {i: os.path.getsize(p) for i, p in enumerate(paths) if os.path.exists(p)}
    left = [i for i in features if i in sizes and i not in chosen]
    for _ in range(extra):
        if not left:
            break
        best = max(left, key=lambda i: (len(features[i] - reached), -sizes[i], -i))
        if not features[best] - reached:
            break
        chosen.append(best)
        reached |= features[best]
        left.remove(best)
    return chosen, reached


def main(argv):
    """Parses the arguments, picks and copies; returns the exit code (2: bad arguments or OUT_DIR exists)."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("control")
    ap.add_argument("out_dir")
    ap.add_argument("--max", type=int, default=40, help="inputs beyond the regress-* reproducers")
    args = ap.parse_args(argv)
    if os.path.exists(args.out_dir):
        print(f"fuzz_pick: {args.out_dir} exists; give a new folder", file=sys.stderr)
        return 2
    paths, features = read_control(args.control)
    chosen, reached = pick(paths, features, args.max)
    total = set().union(*features.values()) if features else set()
    os.makedirs(args.out_dir)
    names = set()
    for i in chosen:
        name = os.path.basename(paths[i])
        if name in names:  # the same file in two input folders
            continue
        names.add(name)
        shutil.copy2(paths[i], os.path.join(args.out_dir, name))
    regress = sum(1 for n in names if n.startswith("regress-"))
    print(
        f"fuzz_pick: {len(names)} of {len(paths)} inputs ({regress} reproducers), reaching {len(reached)} of "
        f"{len(total)} features (edges, with -use_counters=0)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
