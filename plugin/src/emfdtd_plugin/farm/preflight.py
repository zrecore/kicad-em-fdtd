"""Checks of a job's model before it runs (docs/farm.md, "Before a job runs").

The submitter: its own dry run's notes are shown, and `submit --strict` refuses the findings that mean the
model is
not the board (STRICT, the one list). The dry run's grid travels with the job as its fingerprint.
The worker: the real run's grid is compared with the fingerprint as soon as the solver has made it, from the
solver's own lines (`grid ... time step ... ps`, then `results: DIR`, before which the solver writes
DIR/mesh.json),
so a worker whose solver builds a different model stops before the solve, at no extra preparation. Pure logic.
"""

import json
import math
import re
from pathlib import Path

# The findings `submit --strict` refuses: each means the model is not the board (a break, a bridge, a short
# the
# grid made or the layout has, a part that is not in the model). Not here: the antenna warning (every board
# fed
# through a connector gets it: the connector stands across the port), "CHECK not done", refinement notes.
STRICT = (
    ("a body that covers no cell", re.compile(r"covers no cell")),
    ("copper of two nets that touch in the grid", re.compile(r"^copper of nets .* touch on ")),
    ("a via that lands on another net", re.compile(r"^via of net .* lands on copper of net ")),
    ("a bridge", re.compile(r"^CHECK bridge")),
    ("a break", re.compile(r"^CHECK break")),
    ("floating copper", re.compile(r"^CHECK floating")),
    ("a layout break", re.compile(r"^WARNING: CHECK layout break")),
    # a fitted part none of whose strips reaches both pads is open in the model (2026-12-05); one whose
    # dead strips were left out holds its value and is only noted
    ("a part open in the model", re.compile(r"^WARNING: CHECK part strips: .*: none of its \d+ strips")),
    # a driven port none of whose strips reaches the copper at both ends drives only its own gap (2026-12-25);
    # one whose dead strips (rounded pad corners) were left out is only noted
    (
        "a port that drives only its own gap",
        re.compile(r"^WARNING: CHECK port strips: .*: none of its \d+ strips"),
    ),
    ("a port whose terminals are joined", re.compile(r"^port '.*': its two terminals are joined by copper")),
    # cells of a part's or port's gap over copper go back to copper (2026-12-26, the pour-short fix): copper
    # of one conductor across the whole gap shorts the part; copper of a third conductor in the gap connects
    # it to that conductor. Copper of one pad's own conductor only shortens the strips: noted, not refused.
    (
        "a part shorted in the model",
        re.compile(r"^WARNING: CHECK (part|port) strips: .* so the (part|port) is shorted in the model"),
    ),
    (
        "a part or port touching another conductor in the model",
        re.compile(r"^WARNING: CHECK (part|port) strips: .* touches another conductor in the model"),
    ),
    # slab copper asked for on a layer with no thickness: it stays a sheet, so the run is the sheet model
    # under another name (four void runs, 2026-12-08; docs/lessons.md 45)
    (
        "copper asked for as a slab that stays a sheet",
        re.compile(r"^WARNING: copper layer .* has no thickness"),
    ),
)

MAX_LINES = 20000  # per axis; a real grid has hundreds to a few thousand
LINE_TOLERANCE_MM = 1.5e-4  # the mesh report rounds to 0.1 um: two builds may round a line either way
DT_TOLERANCE = 6e-3  # the solver prints the time step to 3 significant digits
GRID_LINE = re.compile(r"^grid (\d+) x (\d+) x (\d+) = .*time step ([0-9.eE+-]+) ps")
RESULTS_LINE = re.compile(r"^results: (.+)$")


def strict_findings(notes):
    """[(what, note)] for each note that --strict refuses, in the notes' order."""
    out = []
    for note in notes:
        for what, pattern in STRICT:
            if pattern.search(note):
                out.append((what, note))
                break
    return out


def fingerprint(doc):
    """{"cells": [nx, ny, nz], "dt_s": s, "lines_mm": {"x": [...], ...}} from a dry run's --json, or None
    when the
    document does not have them (an older solver)."""
    try:
        cells = [int(n) for n in doc["grid"]["cells"]]
        dt = float(doc["time_step_s"])
        lines = {a: [float(v) for v in doc["mesh"]["lines_mm"][a]] for a in "xyz"}
    except (KeyError, TypeError, ValueError):
        return None
    return {"cells": cells, "dt_s": dt, "lines_mm": lines}


def validate(fp):
    """The fingerprint as a job field, or ValueError saying what is wrong."""
    if not isinstance(fp, dict) or set(fp) != {"cells", "dt_s", "lines_mm"}:
        raise ValueError("a fingerprint is {cells, dt_s, lines_mm}")
    cells = fp["cells"]
    if not isinstance(cells, list) or len(cells) != 3:
        raise ValueError("a fingerprint's grid is three cell counts")
    if not all(isinstance(n, int) and not isinstance(n, bool) and 0 < n < 10**6 for n in cells):
        raise ValueError("a fingerprint's cell count is not a positive whole number")
    dt = fp["dt_s"]
    if isinstance(dt, bool) or not isinstance(dt, (int, float)) or not (math.isfinite(dt) and 0 < dt < 1):
        raise ValueError("a fingerprint's time step is not a positive number of seconds")
    lines = fp["lines_mm"]
    if not isinstance(lines, dict) or set(lines) != {"x", "y", "z"}:
        raise ValueError("a fingerprint's lines are x, y and z")
    out = {}
    for a in "xyz":
        v = lines[a]
        if not isinstance(v, list) or not 2 <= len(v) <= MAX_LINES:
            raise ValueError(f"a fingerprint has 2 to {MAX_LINES} {a} lines")
        if not all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in v):
            raise ValueError(f"a fingerprint's {a} lines are not all numbers")
        out[a] = [float(x) for x in v]
    return {"cells": list(cells), "dt_s": float(dt), "lines_mm": out}


def compare_lines(want, got):
    """None when every axis has the same lines within LINE_TOLERANCE_MM, else the first difference in
    words."""
    for a in "xyz":
        w, g = want[a], got.get(a) or []
        if len(w) != len(g):
            return f"{len(w)} {a} lines in the submitter's grid, {len(g)} here"
        for i, (p, q) in enumerate(zip(w, g)):
            if abs(p - q) > LINE_TOLERANCE_MM:
                return f"{a} line {i} at {p:.4f} mm in the submitter's grid, {q:.4f} mm here"
    return None


class ModelCheck:
    """The worker's check of one run segment: feed it every line the solver prints. `feed` returns the reason
    the model here differs from the fingerprint (stop the solver), or None. `summary` says what was
    compared."""

    def __init__(self, fp, cwd):
        self.fp = fp
        self.cwd = Path(cwd)
        self.grid_seen = False
        self.lines_seen = False
        self.done = False

    def _grid(self, m):
        """The grid line: why its cell counts or time step differ from the fingerprint, or None."""
        cells = [int(m.group(i)) for i in (1, 2, 3)]
        dt = float(m.group(4)) * 1e-12
        self.grid_seen = True
        want = self.fp["cells"]
        if cells != want:
            return (
                "the model here differs from the submitter's dry run: grid {} (submitter) against {} (here)"
            ).format(" x ".join(map(str, want)), " x ".join(map(str, cells)))
        if abs(dt - self.fp["dt_s"]) > DT_TOLERANCE * self.fp["dt_s"]:
            return (
                "the model here differs from the submitter's dry run: time step "
                f"{self.fp['dt_s'] * 1e12:.4g} ps "
                f"(submitter) against {dt * 1e12:.4g} ps (here)"
            )
        return None

    def _results(self, m):
        """The results line: the mesh report the solver wrote just before it, compared line by line (an older
        solver writes none yet: then the grid line was the whole check). The reason, or None."""
        self.done = True  # the solve starts after this line: nothing later is compared
        report = Path(m.group(1).strip())
        report = (report if report.is_absolute() else self.cwd / report) / "mesh.json"
        try:
            lines = json.loads(report.read_text())["lines_mm"]
        except (OSError, ValueError, KeyError, TypeError):
            return None  # an older solver writes its mesh report only at the end: the grid line was all
        self.lines_seen = True
        diff = compare_lines(self.fp["lines_mm"], lines)
        return None if diff is None else f"the model here differs from the submitter's dry run: {diff}"

    def feed(self, line):
        """The reason to stop, or None."""
        if self.done:
            return None
        m = GRID_LINE.match(line)
        if m:
            return self._grid(m)
        m = RESULTS_LINE.match(line)
        if m:
            return self._results(m)
        return None

    def summary(self):
        """One line for the run's log: what was compared."""
        if self.grid_seen and self.lines_seen:
            return (
                "farm: the model was compared with the submitter's dry run (grid, time step, every line): "
                "the same"
            )
        if self.grid_seen:
            return (
                "farm: the model was compared with the submitter's dry run (grid and time step only: no mesh "
                "report before the solve)"
            )
        return (
            "farm: the model was not compared with the submitter's dry run (the solver printed no grid line)"
        )
