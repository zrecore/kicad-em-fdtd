#!/usr/bin/env python3
"""Fails when the window draws a control that a screen reader is not told about.

Every widget in apps/emfdtd/ui.cpp goes through a helper that records a node in the accessibility tree
(CLAUDE.md, "Accessibility is a requirement"). The --ui-a11y-dump check only sees nodes that were recorded, so
a raw ImGui widget call without a note() is invisible to it: five collapsing sections were missing from the
tree that way until 2026-12-17. This check reads the source instead: a raw widget call must be followed within
six lines by note(...)/noteText(...)/noteStatus(...)/noteHeading(...), or carry the comment
`// a11y: <why it needs none>` on its line or the line above.

  python3 scripts/a11y_lint.py [FILE ...]   (default: apps/emfdtd/ui.cpp); exit 1 with one line per finding
"""

import re
import sys
from pathlib import Path

WIDGETS = re.compile(
    r"ImGui::(Button|SmallButton|Checkbox|CollapsingHeader|Selectable|BeginCombo|InputText\w*|InputDouble|"
    r"InputFloat\w*|InputInt\w*|Slider\w+|Drag\w+|BeginTabItem|RadioButton|TreeNode\w*|ColorEdit\w*|"
    r"ColorButton|MenuItem|ArrowButton|InvisibleButton|ImageButton)\("
)
RECORDED = re.compile(r"\b(note|noteText|noteStatus|noteHeading)\(")
WINDOW = 6


def findings(path: Path) -> list:
    """Lines of `path` with a raw widget call and no recording nearby, as 'file:line: text'."""
    lines = path.read_text(encoding="utf-8").split("\n")
    out = []
    for i, line in enumerate(lines):
        if not WIDGETS.search(line):
            continue
        if "// a11y:" in line or (i > 0 and "// a11y:" in lines[i - 1]):
            continue
        if any(RECORDED.search(t) for t in lines[i : i + WINDOW + 1]):
            continue
        out.append(f"{path}:{i + 1}: {line.strip()[:100]}")
    return out


def main(argv: list) -> int:
    """Checks the files given (default the window's source); 1 if any control is not recorded."""
    files = [Path(a) for a in argv] or [
        Path(__file__).resolve().parent.parent / "apps/emfdtd/ui.cpp"
    ]
    found = [f for p in files for f in findings(p)]
    for f in found:
        print(f + "   (record it with a helper, or say why not with // a11y:)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
