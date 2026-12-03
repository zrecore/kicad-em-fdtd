#!/usr/bin/env python3
"""An index of every run folder and every series under out/, so "has this been tried?" is one search and not a
memory (docs/lessons.md 33: "never tested" was said three times about a test the ledger had). The index lives in
out/index/ (git-ignored: run folders name boards that stay private).

  index.py build                         walks out/ (every folder with a summary.txt; every folder with a RULE.md)
  index.py series WORD...                series whose RULE.md, verdict or report holds every word (any case)
  index.py find WORD...                  the same, plus every paragraph of docs/PLAN.md, trust.md, lessons.md and
                                         CHANGELOG.md that holds every word: where older evidence was written
  index.py runs [KEY=VALUE ...]          runs whose settings (settings.json) or facts (board, rev, series, device)
                                         match; a value matches as text, so decay_threshold=1e-05 is the form
  index.py rates [BOARD]                 per device: speed (Mcells/s) and actual steps over the solver's estimate,
                                         the numbers series.py's plan uses for its time estimate
"""

import json
import os
import re
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lib  # noqa: E402

OUT = lib.path("out/index")


def device(log):
    """Which machine ran a run, from its run.log: the Mac worker runs under the shared GPU lock, whose line heads
    the log; the RTX's log has none; a local run without the farm also has the lock line (then "mac" too)."""
    return "mac" if log.startswith("with_gpu_lock:") else "rtx" if log else None


def one_run(d):
    """The facts of one run folder, from its files; a value it does not record is None."""
    s = lib.summary(d)
    log = open(os.path.join(d, "run.log"), errors="replace").read() if os.path.exists(os.path.join(d, "run.log")) else ""
    first = lambda pattern, text=s, cast=str: (lambda m: cast(m[1]) if m else None)(re.search(pattern, text, re.M))
    r = {"run": os.path.relpath(d, lib.ROOT), "series": os.path.relpath(os.path.dirname(d), lib.ROOT),
         "label": os.path.basename(d), "board": first(r"^board: (.*)$"), "rev": first(r"solver build: rev=(\w+)"),
         "dirty": first(r"solver build: rev=\w+ dirty=(\d)"), "steps": first(r"^steps: (\d+)", cast=int),
         "dt_ps": first(r"^steps: \d+, (?:dt|time step) ([\d.]+) ps", cast=float), "ended": first(r"^(ended: .*)$"),
         "warning": first(r"^(WARNING: the run was .*)$"), "device": device(log),
         "estimated_steps": first(r"^estimate: ~(\d+) steps", log, int),
         "seconds": first(r"^\d+ steps of [\d.]+ ps in ([\d.]+) s", log, float),
         "mcells_per_s": first(r"\(([\d.]+) Mcells/s\)", log, float)}
    g = re.search(r"^grid: (\d+) x (\d+) x (\d+) cells", s, re.M)
    r["cells"] = [int(v) for v in g.groups()] if g else None
    try:
        with open(os.path.join(d, "settings.json")) as f:
            r["settings"] = json.load(f).get("values", {})
    except (OSError, ValueError):
        r["settings"] = {}
    try:
        r["series_ghz"] = lib.series_ghz(d) if os.path.exists(os.path.join(d, "s11.s1p")) else None
    except Exception as e:  # noqa: BLE001  an unreadable S11 is recorded, not fatal to the index
        r["series_ghz"], r["s11_error"] = None, str(e)[:120]
    return r


def one_series(d):
    """A series folder: its question (RULE.md's first line), its verdict lines and the texts searched."""
    texts = {}
    for name in sorted(os.listdir(d)):
        if name in ("RULE.md", "REPORT.md") or (name.startswith("verdict") and name.endswith(".txt")):
            with open(os.path.join(d, name), errors="replace") as f:
                texts[name] = f.read()
    rule = texts.get("RULE.md", "")
    # the last VERDICT line of each file: a verdict script that imports an older series' script prints that
    # series' verdict first (the removal and port-box verdicts do)
    verdicts = [[x for x in t.splitlines() if x.startswith("VERDICT")][-1] for k, t in texts.items()
                if k != "RULE.md" and any(x.startswith("VERDICT") for x in t.splitlines())]
    return {"series": os.path.relpath(d, lib.ROOT), "question": rule.splitlines()[0] if rule else "",
            "verdicts": verdicts, "text": "\n".join(texts.values())}


def sealed(folder):
    """True for a series whose rule is written and whose verdict is not: its results are not read until then (every
    RULE.md says so; the first version of this index printed one, 2026-12-02)."""
    names = os.listdir(folder)
    return "RULE.md" in names and not any(n.startswith("verdict") and n.endswith(".txt") for n in names)


def build():
    """Walks out/ and writes out/index/runs.jsonl and series.jsonl; the values of sealed series are left out."""
    runs, series = [], []
    for top, dirs, files in os.walk(lib.path("out")):
        dirs[:] = [x for x in dirs if x not in ("index", "fields", "__pycache__") and not x.startswith(".")]
        if "summary.txt" in files:
            try:
                r = one_run(top)
            except OSError:
                continue
            if sealed(os.path.dirname(top)):
                r["series_ghz"], r["sealed"] = None, True
            runs.append(r)
        if "RULE.md" in files:
            series.append(one_series(top))
    os.makedirs(OUT, exist_ok=True)
    for name, rows in (("runs.jsonl", runs), ("series.jsonl", series)):
        with open(os.path.join(OUT, name), "w") as f:
            f.writelines(json.dumps(r) + "\n" for r in rows)
    print("%d runs, %d series in %s" % (len(runs), len(series), OUT))


def rows(name):
    """The index's rows; refuses with a hint when it was never built."""
    p = os.path.join(OUT, name)
    if not os.path.exists(p):
        raise SystemExit("no index: run `index.py build` first")
    with open(p) as f:
        return [json.loads(x) for x in f]


def find_series(words):
    """Series whose texts hold every word (any case)."""
    w = [x.lower() for x in words]
    return [s for s in rows("series.jsonl") if all(x in (s["question"] + s["text"]).lower() for x in w)]


DOCS = ("docs/PLAN.md", "docs/trust.md", "docs/lessons.md", "CHANGELOG.md")


def find_docs(words):
    """(file, line number, paragraph) for every paragraph of DOCS that holds every word (any case)."""
    w, out = [x.lower() for x in words], []
    for name in DOCS:
        with open(lib.path(name), errors="replace") as f:
            lines = f.read().split("\n")
        start = 0
        for i in range(len(lines) + 1):
            if i == len(lines) or not lines[i].strip():
                para = "\n".join(lines[start:i])
                if para.strip() and all(x in para.lower() for x in w):
                    out.append((name, start + 1, para))
                start = i + 1
    return out


def find_runs(terms):
    """Runs where every KEY=VALUE matches a fact or a setting, compared as text."""
    want = [t.split("=", 1) for t in terms]
    out = []
    for r in rows("runs.jsonl"):
        facts = dict(r["settings"], **{k: v for k, v in r.items() if k != "settings"})
        if all(k in facts and str(facts[k]) == v for k, v in want):
            out.append(r)
    return out


def rates(board=None):
    """{device: {"mcells_per_s": [...], "step_ratio": [...]}} over complete runs (of one board, if given)."""
    out = {}
    for r in rows("runs.jsonl"):
        if r["device"] and r["mcells_per_s"] and (board is None or r["board"] == board) and r["ended"]:
            e = out.setdefault(r["device"], {"mcells_per_s": [], "step_ratio": []})
            e["mcells_per_s"].append(r["mcells_per_s"])
            if r["estimated_steps"] and r["steps"]:
                e["step_ratio"].append(r["steps"] / r["estimated_steps"])
    return out


def main(argv):
    """Command line."""
    if not argv:
        print(__doc__)
        return 2
    if argv[0] == "build":
        build()
    elif argv[0] == "series":
        for s in find_series(argv[1:]):
            print("%s\n    %s\n    %s" % (s["series"], s["question"][:150], " | ".join(s["verdicts"])[:300] or "(no verdict)"))
    elif argv[0] == "find":
        for s in find_series(argv[1:]):
            print("%s: %s | %s" % (s["series"], s["question"][:120], " | ".join(s["verdicts"])[:200] or "(no verdict)"))
        for name, line, para in find_docs(argv[1:]):
            print("%s:%d: %s" % (name, line, " ".join(para.split())[:240]))
    elif argv[0] == "runs":
        found = find_runs(argv[1:])
        for r in found:
            print("%-60s %-10s %s %s %s %s" % (r["run"], r["board"], r["rev"], r["cells"],
                                               "(sealed)" if r.get("sealed") else r["series_ghz"],
                                               r["ended"] or r["warning"] or ""))
        print("%d runs" % len(found))
    elif argv[0] == "rates":
        for dev, e in sorted(rates(argv[1] if len(argv) > 1 else None).items()):
            m, k = e["mcells_per_s"], e["step_ratio"]
            print("%s: %d runs, %.0f Mcells/s median (%.0f..%.0f); steps / estimate median %.2f, max %.2f (%d runs)" % (
                dev, len(m), statistics.median(m), min(m), max(m), statistics.median(k) if k else 0,
                max(k) if k else 0, len(k)))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
