#!/usr/bin/env python3
"""Functions and types without a comment, C++ and Python, as a ratchet against scripts/doc_baseline.json.

The user's rule (CLAUDE.md, Coding standards): every function says what it does. This checks that a comment is
THERE; whether it is true and says why is for review. A file's count may fall, never rise, and a file that is
not in the baseline may have none: old code does not block anyone, and new code is documented.

What counts as documented:
  C++     a // or /* */ comment directly above the function or type, or on the same line. For a
          definition in a .cpp the comment of its declaration in a header is enough; a header needs its
          own (it is what a caller reads). Exempt: = default, = delete, overrides (the base says it), test
          scenarios (their sentences say it), lambdas, declarations inside functions, forward declarations.
  Python  a docstring, or a # comment directly above (above the decorators) or on the line. Exempt: test_*
          functions and pytest-bdd steps (the step text says it), dunders, functions inside functions.

C++ is parsed by libclang (LLVM's, with the flags of build/ci/compile_commands.json) because a text search
cannot tell a declaration from a call; function bodies are skipped, so a file takes about half a second.
Python uses `ast` and not Ruff's D rules, which skip private functions.

A silent "clean" is made impossible (docs/lessons.md 16): a canary with known answers must give exactly those,
any parse error fails the run, and the number of files checked must be the number asked for.

  doc_check.py              every file, then the comparison with the baseline
  doc_check.py --changed    only files that differ from the branch's base on develop (committed, uncommitted or new)
  doc_check.py --list FILE  the undocumented functions of one file, to fix them
  doc_check.py --update     lowers the baseline (never raises it; writes it when there is none)
"""

import argparse
import ast
import json
import multiprocessing
import os
import shlex
import subprocess
import sys
from pathlib import Path

# DOC_CHECK_ROOT replaces the checkout, for trying a changed copy of this script on it (as TIDY_ROOTS does).
ROOT = Path(os.environ.get("DOC_CHECK_ROOT", Path(__file__).resolve().parent.parent)).resolve()
BASE = ROOT / "scripts" / "doc_baseline.json"
DB = ROOT / "build" / "ci" / "compile_commands.json"
CPP_DIRS = ("src", "apps", "tests", "fuzz")
PY_DIRS = ("plugin/src", "plugin/tools", "plugin/tests", "scripts", "boards")
# Needs windows.h, which libclang cannot find here (scripts/tidy.sh leaves the same files out).
SKIP_SUFFIX = ("_win.cpp",)
STEP_DECORATORS = {"given", "when", "then"}

# Every kind of comment the C++ rule knows and the two that must be caught; see canary().
CANARY_CPP = """// a documented type
struct Good {
  int a() const { return 1; } // documented on the line
  // documented above
  int b();
  int missing();
  Good() = default;
};
int missingToo(int x);
// documented at its declaration
int declared(int x);
int declared(int x) { return x; }
struct Good; // NOLINT: a forward declaration needs nothing
"""
CANARY_CPP_WANT = ["missing", "missingToo"]
CANARY_PY = '''"""A module."""


def good():
    """Documented."""

    def inner():
        return 1


# documented above
def above():
    return 1


def _missing():
    return 2


class Missing:
    def method(self):
        return 3

    def __init__(self):
        self.x = 1


def test_something():
    assert True


@given("a step")
def _step():
    pass
'''
CANARY_PY_WANT = ["_missing", "Missing", "method"]


class CheckError(Exception):
    """The check itself could not be trusted: a missing tool, a parse error, a canary that failed."""


def llvm_prefix():
    """LLVM's folder: $LLVM_PREFIX, or Homebrew's. Raises CheckError when libclang is not there."""
    prefix = Path(os.environ.get("LLVM_PREFIX", "/opt/homebrew/opt/llvm"))
    if not (prefix / "lib" / "libclang.dylib").exists():
        raise CheckError(f"no libclang under {prefix} (brew install llvm, or set LLVM_PREFIX)")
    return prefix


def load_clang():
    """LLVM's own Python bindings (not a pip package: its version must be the library's)."""
    prefix = llvm_prefix()
    bindings = sorted(prefix.glob("lib/python3*/site-packages/clang/cindex.py"))
    if not bindings:
        raise CheckError(f"{prefix} has libclang but not its Python bindings")
    sys.path.insert(0, str(bindings[-1].parent.parent))
    from clang import cindex

    if not cindex.Config.loaded:
        cindex.Config.set_library_file(str(prefix / "lib" / "libclang.dylib"))
    return cindex


def system_args():
    """What the compiler adds by itself and libclang does not: its own headers and the SDK. Without them every
    file stops at <stdarg.h>, and the counts of a half-parsed file are wrong."""

    def out(*cmd):
        return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.strip()

    return [
        "-resource-dir",
        out(str(llvm_prefix() / "bin" / "clang"), "-print-resource-dir"),
        "-isysroot",
        out("xcrun", "--show-sdk-path"),
    ]


def compile_args(rel, db):
    """(flags, folder) for a file: its own entry in the compile database, or for a header those of the .cpp
    of the same name, of the same folder, or of any file, in that order (the flags differ little)."""
    by_file = {os.path.realpath(c["file"]): c for c in db}
    own = by_file.get(os.path.realpath(ROOT / rel))
    if own is None:
        stem, folder = os.path.splitext(rel)[0], os.path.dirname(rel)
        pick = [f for f in by_file if f.endswith("/" + stem + ".cpp")]
        pick = pick or [f for f in by_file if os.path.dirname(f).endswith("/" + folder)]
        if not pick and not rel.endswith((".hpp", ".h")):
            raise CheckError(f"{rel} is not in {DB.relative_to(ROOT)} (run cmake --preset ci)")
        own = by_file[sorted(pick or by_file)[0]]
    args = shlex.split(own["command"])[1:]
    if "-o" in args:
        at = args.index("-o")
        del args[at : at + 2]
    folder = own["directory"]
    args = [a for a in args if a != "-c" and os.path.realpath(os.path.join(folder, a)) not in by_file]
    return args, folder


class CppFile:
    """One C++ file being looked at: its text, and the kinds of cursor that matter."""

    def __init__(self, rel, text, cindex):
        """`text` None reads the file from disk; a canary gives its own."""
        k = cindex.CursorKind
        self.path = str(ROOT / rel)
        self.body = text if text is not None else Path(self.path).read_text()
        self.lines = self.body.splitlines()
        self.types = {k.STRUCT_DECL, k.CLASS_DECL, k.ENUM_DECL, k.CLASS_TEMPLATE}
        self.functions = {k.FUNCTION_DECL, k.CXX_METHOD, k.CONSTRUCTOR, k.DESTRUCTOR}
        self.functions |= {k.FUNCTION_TEMPLATE, k.CONVERSION_FUNCTION}
        self.scopes = self.types | {k.NAMESPACE, k.LINKAGE_SPEC, k.UNEXPOSED_DECL}
        self.documented, self.seen = set(), []

    def commented(self, cur):
        """Whether clang attached a comment, or one stands on the declaration's own lines (up to its body)."""
        if cur.raw_comment:
            return True
        for n in range(cur.extent.start.line, cur.extent.end.line + 1):
            line = self.lines[n - 1] if n <= len(self.lines) else ""
            if "//" in line:
                return True
            if "{" in line or line.rstrip().endswith(";"):
                return False
        return False

    def exempt(self, cur):
        """Declarations that need no comment of their own (see the module's docstring)."""
        if cur.kind in self.types:
            return not cur.is_definition() or cur.is_anonymous() or not cur.spelling
        words = [t.spelling for t in cur.get_tokens()]
        head = words[: words.index("{")] if "{" in words else words
        if head[-2:] in (["=", "default"], ["=", "delete"]):
            return True
        return "override" in head or cur.spelling.startswith(("CATCH2_", "catch_internal"))

    def walk(self, cur):
        """Collects this file's declarations, and which of them are documented here or in a header of ours."""
        for ch in cur.get_children():
            where = os.path.realpath(ch.location.file.name) if ch.location.file else ""
            if not where.startswith(str(ROOT)):
                continue  # the standard library and other people's headers
            mine = where == os.path.realpath(self.path)
            if ch.kind in self.functions | self.types:
                if self.commented(ch) if mine else ch.raw_comment:
                    self.documented.add(ch.get_usr())
                if mine and not self.exempt(ch):
                    self.seen.append((ch.get_usr(), ch.spelling, ch.location.line))
            if ch.kind in self.scopes:
                self.walk(ch)


def cpp_missing(rel, text, args, cindex):
    """Names and lines of the undocumented functions and types of one C++ file (`text` None: read from disk).
    Raises CheckError if it does not parse: the counts of a broken parse mean nothing."""
    src = CppFile(rel, text, cindex)
    tu = cindex.Index.create().parse(
        src.path,
        args=(["-x", "c++-header"] if rel.endswith((".hpp", ".h")) else [])
        + args
        + ["-fparse-all-comments", "-w"],
        unsaved_files=[(src.path, src.body)] if text is not None else None,
        options=cindex.TranslationUnit.PARSE_SKIP_FUNCTION_BODIES,
    )
    broken = [str(d) for d in tu.diagnostics if d.severity >= cindex.Diagnostic.Error]
    if broken:
        raise CheckError(f"{rel} does not parse: {broken[0]}")
    src.walk(tu.cursor)
    out, names = [], set()
    for usr, name, line in src.seen:  # a function declared twice is one function
        if usr not in src.documented and usr not in names:
            names.add(usr)
            out.append((name, line))
    return out


def py_missing(rel, text):
    """Names and lines of the undocumented functions and classes of one Python file."""
    body = text if text is not None else (ROOT / rel).read_text()
    lines = body.splitlines()
    try:
        tree = ast.parse(body)
    except SyntaxError as e:
        raise CheckError(f"{rel} does not parse: {e}") from e
    out = []

    def step(node):
        """Whether a pytest-bdd step decorator is on the function: its text is the description."""
        used = [getattr(d, "func", d) for d in node.decorator_list]
        return any(getattr(d, "id", getattr(d, "attr", "")) in STEP_DECORATORS for d in used)

    def visit(node):
        """Every function and class of this level and of the classes below; not functions inside functions."""
        for ch in ast.iter_child_nodes(node):
            if not isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            first = min([ch.lineno, *(d.lineno for d in ch.decorator_list)])
            above = lines[first - 2].strip() if first >= 2 else ""
            fine = ast.get_docstring(ch) or above.startswith("#") or "#" in lines[ch.lineno - 1]
            if not isinstance(ch, ast.ClassDef):
                dunder = ch.name.startswith("__") and ch.name.endswith("__")
                fine = fine or dunder or ch.name.startswith("test_") or step(ch)
            if not fine:
                out.append((ch.name, ch.lineno))
            if isinstance(ch, ast.ClassDef):
                visit(ch)

    visit(tree)
    return out


def canary(cindex, sysargs):
    """Both checkers on texts with known answers. Raises CheckError if either says anything else."""
    cpp = [n for n, _ in cpp_missing("src/doc_canary.cpp", CANARY_CPP, ["-std=c++20", *sysargs], cindex)]
    if cpp != CANARY_CPP_WANT:
        raise CheckError(f"the C++ canary gave {cpp}, not {CANARY_CPP_WANT}: the check is not working")
    py = [n for n, _ in py_missing("canary.py", CANARY_PY)]
    if py != CANARY_PY_WANT:
        raise CheckError(f"the Python canary gave {py}, not {CANARY_PY_WANT}: the check is not working")


def all_files():
    """Tracked and new files of ours, relative to the root (git, so build trees and fetched code stay out)."""
    cmd = ["git", "ls-files", "--cached", "--others", "--exclude-standard"]
    names = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=True).stdout.split("\n")
    out = []
    for n in names:
        cpp = n.endswith((".cpp", ".hpp", ".h")) and n.startswith(tuple(d + "/" for d in CPP_DIRS))
        py = n.endswith(".py") and n.startswith(tuple(d + "/" for d in PY_DIRS))
        if (cpp or py) and not n.endswith(SKIP_SUFFIX) and (ROOT / n).exists():
            out.append(n)
    return sorted(out)


def changed_files():
    """Those of all_files() that differ from the branch's base, committed or not, or are new. The base is the merge
    base with origin/develop (work happens on develop, main holds releases), else with origin/main; raises
    subprocess.CalledProcessError when neither exists. The merge base, not the tip: develop's later commits are not
    this branch's changes."""

    def git(*args):
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout

    try:
        base = git("merge-base", "HEAD", "origin/develop").strip()
    except subprocess.CalledProcessError:
        base = git("merge-base", "HEAD", "origin/main").strip()
    touched = set(git("diff", "--name-only", base).split("\n"))
    touched |= set(git("ls-files", "--others", "--exclude-standard").split("\n"))
    return [f for f in all_files() if f in touched]


_worker = {}


def check_one(rel):
    """(file, missing, error) of one file, in a worker process, which loads libclang once and keeps it."""
    try:
        if rel.endswith(".py"):
            return rel, py_missing(rel, None), None
        if not _worker:
            _worker.update(cindex=load_clang(), db=json.loads(DB.read_text()), sysargs=system_args())
        args, folder = compile_args(rel, _worker["db"])
        os.chdir(folder)
        return rel, cpp_missing(rel, None, args + _worker["sysargs"], _worker["cindex"]), None
    except CheckError as e:
        return rel, [], str(e)


def compare(a, files, missing):
    """The ratchet: prints what is new, writes the baseline when asked; the exit code."""
    base = json.loads(BASE.read_text())["files"] if BASE.exists() else None
    total = sum(map(len, missing.values()))
    print(f"doc_check: {len(files)} files, {total} functions or types without a comment")
    if base is None:
        if not a.update or a.changed:
            print("doc_check: scripts/doc_baseline.json is missing (doc_check.py --update)", file=sys.stderr)
            return 1
        base = {f: len(m) for f, m in missing.items()}
    bad = [(f, m) for f, m in sorted(missing.items()) if len(m) > base.get(f, 0)]
    for f, m in bad:
        print(f"  {f}: {len(m)} without a comment, {base.get(f, 0)} allowed:", file=sys.stderr)
        for name, line in m:
            print(f"    {f}:{line}: {name}", file=sys.stderr)
    if bad:
        print("doc_check: say what each new one does (CLAUDE.md, Coding standards)", file=sys.stderr)
        return 1
    if a.update and not a.changed:
        now = {f: len(m) for f, m in sorted(missing.items())}
        BASE.write_text(json.dumps({"files": now}, indent=1) + "\n")
        print(f"doc_check: baseline written, {total} in {len(now)} files")
    elif total < sum(base.get(f, 0) for f in files):
        print("doc_check: below the baseline: run scripts/doc_check.py --update to lock it in")
    return 0


def check(a):
    """Every asked file, after the canary: (files, {file: missing}). Raises CheckError when a file could
    not be checked, because a count that leaves a file out is not a count."""
    files = [a.list] if a.list else changed_files() if a.changed else all_files()
    if any(not f.endswith(".py") for f in files) and not DB.exists():
        raise CheckError("build/ci/compile_commands.json is missing (run cmake --preset ci)")
    canary(load_clang(), system_args())
    if not files and not a.changed:
        raise CheckError("no files to check")
    with multiprocessing.get_context("spawn").Pool(a.j) as pool:
        done = pool.map(check_one, files, chunksize=4) if files else []
    errors = [e for _, _, e in done if e]
    if errors or len(done) != len(files):
        head = f"{len(errors)} of {len(files)} files could not be checked: the run is not trustworthy"
        raise CheckError("\n  ".join([head, *errors[:8]]))
    return files, {f: m for f, m, _ in done if m}


def main():
    """Runs the check; exit 1 on a new undocumented function, 2 when the check itself cannot be trusted."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--changed", action="store_true")
    ap.add_argument("--update", action="store_true")
    ap.add_argument("--list", metavar="FILE")
    ap.add_argument("-j", type=int, default=min(4, os.cpu_count() or 1), help="processes (at most 4)")
    a = ap.parse_args()
    try:
        files, missing = check(a)
    except (CheckError, OSError, subprocess.CalledProcessError) as e:
        print(f"doc_check: {e}", file=sys.stderr)
        return 2
    if a.list:
        for name, line in missing.get(a.list, []):
            print(f"{a.list}:{line}: {name}")
        return 0
    return compare(a, files, missing)


if __name__ == "__main__":
    sys.exit(main())
