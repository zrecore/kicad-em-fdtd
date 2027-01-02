#!/usr/bin/env python3
"""Fails when CODING-STANDARDS.md is not byte for byte the shared version pinned in the enforcement map.

CODING-STANDARDS.md is shared by several repositories and copied into each unchanged (its section 0; the
user's decision, 2026-12-30). An edit made here would make this copy drift from the others, so any change must
be made in the shared draft first and then copied here whole, with its new SHA-256 written into the map,
docs/standards-enforcement.md. The map is the one place the hash lives (CODING-STANDARDS.md G-5): this script
reads it from the map's line

    Pinned SHA-256 of CODING-STANDARDS.md: `<64 lowercase hex digits>`

and fails unless exactly one such line is there. A missing copy or map is a failure, never a skip (T-18).

  standards_copy_check.py [--copy FILE] [--map FILE]   compare (defaults: the repository's own two files)
  standards_copy_check.py --selftest                   planted cases: an edited copy, a missing copy, no
                                                       pin and two pins must fail; the real copy must pass

Exit status: 0 when the copy matches, 1 when it does not or an input is missing or ambiguous, 2 on bad usage.
"""

import argparse
import hashlib
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COPY = ROOT / "CODING-STANDARDS.md"
MAP = ROOT / "docs" / "standards-enforcement.md"
# The map's pin line; the hash is the only variable part (see the module docstring).
PIN = re.compile(r"^Pinned SHA-256 of CODING-STANDARDS\.md: `([0-9a-f]{64})`\s*$", re.MULTILINE)
EDIT_ADVICE = (
    "CODING-STANDARDS.md is shared by several repositories and copied here unchanged (its section 0). Do not "
    "edit it here: make the change in the shared draft first, then copy the new version into this repository "
    "byte for byte and write its SHA-256 into the 'Pinned SHA-256' line of docs/standards-enforcement.md."
)


def pinned_hash(map_path):
    """The SHA-256 (lowercase hex) pinned in the enforcement map `map_path`. Raises ValueError when the map is
    missing or has no pin line or more than one."""
    if not map_path.is_file():
        raise ValueError(f"{map_path}: the enforcement map is missing (it holds the pinned SHA-256)")
    pins = PIN.findall(map_path.read_text(encoding="utf-8"))
    if len(pins) != 1:
        raise ValueError(
            f"{map_path}: expected exactly one 'Pinned SHA-256 of CODING-STANDARDS.md' line, "
            f"found {len(pins)}"
        )
    return pins[0]


def check(copy_path, map_path):
    """Compares the SHA-256 of `copy_path`'s bytes with the hash pinned in `map_path`. Returns (ok, message);
    the message says what failed and, on a mismatch, where the edit must go instead."""
    try:
        pinned = pinned_hash(map_path)
    except ValueError as e:
        return False, f"standards_copy_check: FAILED: {e}"
    if not copy_path.is_file():
        return False, f"standards_copy_check: FAILED: {copy_path} is missing. {EDIT_ADVICE}"
    actual = hashlib.sha256(copy_path.read_bytes()).hexdigest()
    if actual != pinned:
        return False, (
            f"standards_copy_check: FAILED: {copy_path} has SHA-256 {actual}, "
            f"but the pinned shared version is {pinned}. {EDIT_ADVICE}"
        )
    return True, f"standards_copy_check: ok ({copy_path.name} is the pinned shared version, SHA-256 {pinned})"


def selftest():
    """Runs the planted cases in a scratch folder inside build/ (removed afterwards): the real copy against
    the real map must pass (the control); a copy with one character changed, a missing copy, a map without the
    pin line and a map with two must each fail for that reason. Returns 0 when every case behaved, else 1."""
    scratch = ROOT / "build" / "standards-copy-selftest"
    if scratch.exists():
        shutil.rmtree(scratch)  # a literal folder of this script's own, inside the build tree (M-4)
    scratch.mkdir(parents=True)
    failures = []
    try:
        ok, msg = check(COPY, MAP)
        if not ok:
            failures.append(f"control: the real copy must pass: {msg}")
        data = bytearray(COPY.read_bytes())
        edited = scratch / "CODING-STANDARDS.md"
        data[0] = ord("!") if data[0] != ord("!") else ord("?")  # one character changed
        edited.write_bytes(bytes(data))
        ok, msg = check(edited, MAP)
        if ok or "pinned shared version" not in msg or "shared draft" not in msg:
            failures.append(f"edited copy: must fail and point to the shared draft: {msg}")
        ok, msg = check(scratch / "absent.md", MAP)
        if ok or "is missing" not in msg:
            failures.append(f"missing copy: must fail: {msg}")
        no_pin = scratch / "no-pin.md"
        no_pin.write_text("# a map with no pin line\n", encoding="utf-8")
        ok, msg = check(COPY, no_pin)
        if ok or "found 0" not in msg:
            failures.append(f"map without a pin: must fail: {msg}")
        two_pins = scratch / "two-pins.md"
        line = f"Pinned SHA-256 of CODING-STANDARDS.md: `{pinned_hash(MAP)}`\n"
        two_pins.write_text(line + line, encoding="utf-8")
        ok, msg = check(COPY, two_pins)
        if ok or "found 2" not in msg:
            failures.append(f"map with two pins: must fail: {msg}")
    finally:
        shutil.rmtree(scratch)
    for f in failures:
        print(f"standards_copy_check --selftest: FAILED: {f}", file=sys.stderr)
    if failures:
        return 1
    print("standards_copy_check --selftest: ok (5 planted cases)")
    return 0


def main(argv):
    """Parses `argv` and runs the comparison or the self-test; returns the exit status."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--copy", type=Path, default=COPY, help="the copy to check (default: the repository's)")
    ap.add_argument("--map", type=Path, default=MAP, help="the enforcement map with the pinned SHA-256")
    ap.add_argument("--selftest", action="store_true", help="run the planted cases")
    a = ap.parse_args(argv)
    if a.selftest:
        return selftest()
    ok, msg = check(a.copy, a.map)
    print(msg, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
