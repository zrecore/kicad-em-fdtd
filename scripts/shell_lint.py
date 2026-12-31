#!/usr/bin/env python3
"""Every tracked shell script parses with the shell its first line names, then passes shellcheck's ratchet.

The scripts: every tracked `*.sh`, and every tracked file with no extension whose first line is a `sh` or
`bash` shebang. Each is parsed (`-n`, nothing runs) by `/bin/sh` for `#!/bin/sh` and by `/bin/bash` for any
bash shebang (`#!/bin/bash`, `#!/usr/bin/env bash`): on macOS that is bash 3.2, so bash-4-only syntax such as
`;;&` in a case fails here before it fails on a user's Mac. A sourced `*.sh` (never run on its own) has no
shebang and names its shell in its first line instead, `# shellcheck shell=sh` or `shell=bash`, which
shellcheck also reads. A `*.sh` with neither, or one naming another shell, is a finding.

Quoted blocks: a script that hands a single-quoted multi-line program to `sh -c '` / `sh -ec '` (or bash;
the line ends with the opening quote, as check.sh's build block does) hides that program from both tools,
which see one string. Each such block is cut out (up to the next single quote, which a single-quoted block
cannot contain), parsed by that shell and checked by shellcheck as `PATH#sh-c-N` (the Nth block of PATH).

Then shellcheck (`shellcheck --norc -f json1`, every severity) when it is installed, against
scripts/shellcheck_baseline.json: per file (or block) and code, the count must equal the baseline. A rise
fails; a fall fails too, with "run --update", so the baseline is tightened in the change that fixed it. A
file that is gone moves to its new path only on rename evidence: git's own (`git diff -M` from the branch's
merge base) or an explicit `--rename=OLD=NEW`; an ambiguous one moves nothing.
The baseline records the shellcheck version it was made with: another version can report codes the
baseline's did not (a peer project saw a false SC2218 on 0.11.0 that 0.12.0 does not give), so with another
version a code new to a file only warns (more of a code the file already has still fails), the warning is also
written to build/shell-lint-skipped.txt, which check.sh repeats at its end, and `--rebaseline` takes the new
version's counts. `--require-version` (CI, with its pinned shellcheck) fails on another version or on no
shellcheck at all. Without shellcheck a local run prints a SKIPPED line and writes it to the same file.

It is never silent: it fails when it finds no script, and a clean run prints its counts. It cannot see
`VAR=x func` leaking VAR past the call in /bin/sh (bash in POSIX mode keeps it; neither `sh -n` nor shellcheck
0.12.0 reports it): that stays a review rule (docs/lessons.md 66).
  shell_lint.py [--require-version]   check
  shell_lint.py --update [--rename=OLD=NEW...]   check, then lower the baseline to today's counts and move
                               the entries of renamed files (git's own renames, plus each --rename)
  shell_lint.py --rebaseline   after a shellcheck upgrade only: today's counts and version (review the diff)
  shell_lint.py --selftest     planted findings must fail (needs shellcheck for its shellcheck part)
Exit status: 0 ok or skipped, 1 a finding, 2 usage.
"""

import collections
import contextlib
import io
import json
import pathlib
import re
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
BASELINE = ROOT / "scripts" / "shellcheck_baseline.json"
SKIPPED_FILE = ROOT / "build" / "shell-lint-skipped.txt"
# The quoted blocks as scripts of their own, always under this checkout's git-ignored build tree (never inside
# the tree being scanned, where the self-test's throwaway repository would track them)
BLOCKS_DIR = ROOT / "build" / "shell-lint-blocks"
SHELLS = {"sh": "/bin/sh", "bash": "/bin/bash"}
# A line that ends by opening a single-quoted program for a shell: `sh -c '`, `sh -ec '`, `bash -c '`
BLOCK_START = re.compile(r"\b(sh|bash) -[a-z]*c '$")


def shell_of(first_line):
    """'sh' or 'bash' for a shebang line naming one of them (directly or through env), else None."""
    m = re.match(r"#!\s*(\S+)(?:\s+(\S+))?", first_line)
    if not m:
        return None
    prog = pathlib.PurePosixPath(m[1]).name
    if prog == "env" and m[2]:
        prog = m[2]
    return prog if prog in SHELLS else None


def first_line(path):
    """The first line of a file, decoded leniently ('' for an empty file)."""
    with open(path, "rb") as f:
        return f.readline(400).decode("utf-8", "replace").strip()


def sourced_shell_of(first_line):
    """'sh' or 'bash' for a sourced file's first line `# shellcheck shell=sh|bash` (no shebang: it is never
    run on its own, e.g. scripts/check_env.sh), else None. shellcheck reads the same directive."""
    m = re.match(r"#\s*shellcheck\s+shell=(\S+)\s*$", first_line)
    return m[1] if m and m[1] in SHELLS else None


def scripts(root=ROOT):
    """[(path relative to root, shell or None)] for every tracked *.sh and extension-less sh/bash script."""
    names = (
        subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True)
        .stdout.decode()
        .split("\0")
    )
    out = []
    for name in sorted(
        {n for n in names if n}
    ):  # a set: mid-merge, git lists a conflicted file once per stage
        p = root / name
        if not p.is_file() or p.is_symlink():
            continue
        line = first_line(p)
        if name.endswith(".sh"):
            out.append((name, shell_of(line) or sourced_shell_of(line)))
        elif "." not in pathlib.PurePosixPath(name).name and shell_of(line):
            out.append((name, shell_of(line)))
    return out


def quoted_blocks(path):
    """[(shell, text)] for every single-quoted program a script hands to `sh -c '` or `bash -c '` at the end
    of a line: the text up to the next single quote."""
    text = pathlib.Path(path).read_text(errors="replace")
    out, pos = [], 0
    for line_end in (m.end() for m in re.finditer(r"[^\n]*", text) if BLOCK_START.search(m.group(0))):
        if line_end < pos:
            continue
        start = line_end  # just after the opening quote
        close = text.find("'", start)
        if close < 0:
            break
        shell = BLOCK_START.search(text[text.rfind("\n", 0, start) + 1 : start])[1]
        out.append((shell, text[start:close]))
        pos = close + 1
    return out


def materialize_blocks(files, root, work):
    """Writes each quoted block of `files` to work/ as a script of its own (its shell's shebang); returns
    [(key PATH#sh-c-N, shell, written path)]."""
    shutil.rmtree(work, ignore_errors=True)  # this function's own folder, made fresh each run
    work.mkdir(parents=True)
    out = []
    for name, shell in files:
        if not shell:
            continue
        for n, (bshell, text) in enumerate(quoted_blocks(root / name), 1):
            key = f"{name}#{bshell}-c-{n}"
            p = work / (re.sub(r"[^A-Za-z0-9]+", "_", key) + ".sh")
            p.write_text(f"#!/bin/{bshell}\n{text}\n")
            out.append((key, bshell, p))
    return out


def syntax_findings(files, blocks, root=ROOT):
    """Messages for scripts with no known shebang, and for scripts and blocks that do not parse with their
    shell's `-n`."""
    bad = []
    for name, shell in files:
        if shell is None:
            bad.append(
                f"  {name}: no #!/bin/sh or bash shebang, nor a first line `# shellcheck shell=sh` for a "
                "sourced file (say which shell parses it)"
            )
            continue
        r = subprocess.run([SHELLS[shell], "-n", name], cwd=root, capture_output=True, text=True)
        if r.returncode != 0:
            bad.append(f"  {name}: {SHELLS[shell]} -n: {r.stderr.strip()}")
    for key, shell, path in blocks:
        r = subprocess.run([SHELLS[shell], "-n", str(path)], capture_output=True, text=True)
        if r.returncode != 0:
            bad.append(f"  {key}: {SHELLS[shell]} -n: {r.stderr.strip()}")
    return bad


def shellcheck_version(exe):
    """The installed shellcheck's version string, e.g. '0.12.0'."""
    out = subprocess.run([exe, "--version"], capture_output=True, text=True).stdout
    m = re.search(r"^version:\s*(\S+)", out, re.M)
    return m[1] if m else "unknown"


def shellcheck_counts(exe, files, blocks, root=ROOT):
    """{file or block key: {"SCnnnn": count}} for every shellcheck comment (all severities)."""
    names = [n for n, s in files if s]
    by_path = {str(p): key for key, _, p in blocks}
    r = subprocess.run(
        [exe, "--norc", "-f", "json1", *names, *by_path], cwd=root, capture_output=True, text=True
    )
    if r.returncode not in (0, 1):  # 1 = findings; anything else is shellcheck itself failing
        raise RuntimeError(f"shellcheck exited {r.returncode}: {r.stderr.strip()[-300:]}")
    counts = collections.defaultdict(collections.Counter)
    for c in json.loads(r.stdout)["comments"]:
        counts[by_path.get(c["file"], c["file"])][f"SC{c['code']}"] += 1
    return {f: dict(sorted(c.items())) for f, c in sorted(counts.items())}


def git_renames(root):
    """[(old path, new path)] git itself reports as renames between the branch's base and the working tree
    (`git diff -M --name-status BASE`; staged and unstaged edits count, and an untracked file is not a
    script this lint reads). BASE is the merge base with origin/develop, else origin/main, else HEAD; [] when
    there is none (a repository with no commit)."""

    def git(*args):
        """A git command's stdout in `root`, or None when it fails."""
        r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else None

    base = None
    for ref in ("origin/develop", "origin/main"):
        base = (git("merge-base", "HEAD", ref) or "").strip() or None
        if base:
            break
    base = base or ((git("rev-parse", "--verify", "-q", "HEAD") or "").strip() or None)
    if not base:
        return []
    out = git("diff", "-M", "--name-status", "-z", base) or ""
    fields, pairs, i = out.split("\0"), [], 0
    while i < len(fields) and fields[i]:
        status = fields[i]
        if status.startswith(("R", "C")):
            if status.startswith("R"):
                pairs.append((fields[i + 1], fields[i + 2]))
            i += 3
        else:
            i += 2
    return pairs


def rename_map(pairs):
    """{old path: new path} from (old, new) rename evidence, leaving out any path named on either side of
    more than one pair (an ambiguous rename pairs nothing)."""
    olds, news = collections.Counter(o for o, _ in pairs), collections.Counter(n for _, n in pairs)
    return {o: n for o, n in set(pairs) if olds[o] == 1 and news[n] == 1}


def renames(now, base, present, evidence):
    """{old key: new key}: a baselined file (or one of its quoted blocks, PATH#sh-c-N) that is no longer
    present, moved to the key of its new path when `evidence` ({old path: new path}: git's own rename, or an
    explicit --rename OLD=NEW) names one, and that key has findings and no baseline entry of its own."""
    out = {}
    for old in base:
        path, sep, frag = old.partition("#")
        if path in present or path not in evidence:
            continue
        new = evidence[path] + sep + frag
        if new in now and new not in base:
            out[old] = new
    return out


def ratchet(now, base):
    """(new, more, fewer): lines for each key and code the baseline does not have (`new`), has fewer of
    (`more`) or has more of (`fewer`)."""
    new, more, fewer = [], [], []
    for f in sorted(set(now) | set(base)):
        n, b = now.get(f, {}), base.get(f, {})
        for code in sorted(set(n) | set(b)):
            line = f"  {f}: {code} baseline {b.get(code, 0)}, now {n.get(code, 0)}"
            if n.get(code, 0) > b.get(code, 0):
                (more if code in b else new).append(line)
            elif n.get(code, 0) < b.get(code, 0):
                fewer.append(line)
    return new, more, fewer


def lowered(now, base):
    """The baseline lowered to `now` where now is below it (never raised), keys at zero dropped."""
    out = {}
    for f, codes in base.items():
        kept = {c: min(n, now.get(f, {}).get(c, 0)) for c, n in codes.items()}
        kept = {c: n for c, n in kept.items() if n > 0}
        if kept:
            out[f] = kept
    return out


def check(
    mode="check",
    root=ROOT,
    baseline=BASELINE,
    skipped_file=SKIPPED_FILE,
    exe=None,
    require_version=False,
    explicit_renames=(),
):
    """The whole check; prints its lines, returns the exit status. `mode`: check, update (lower and move)
    or rebaseline (a shellcheck upgrade only). `exe`: the shellcheck to run, None to find it on PATH, False to
    run as if it were not installed (the self-test). `require_version`: no shellcheck, or another version than
    the baseline's, fails (CI). `explicit_renames`: (OLD, NEW) pairs from --rename OLD=NEW, added to git's own
    rename evidence."""
    skipped_file.unlink(missing_ok=True)  # a line from an earlier run must not be repeated for this one

    def note_skipped(line):
        """Prints a line and keeps it for check.sh's end-of-run SKIPPED list."""
        print(line)
        skipped_file.parent.mkdir(parents=True, exist_ok=True)
        with open(skipped_file, "a") as f:
            f.write(line + "\n")

    files = scripts(root)
    if not files:
        print("shell_lint: FAILED: no shell script found (the file search is broken)", file=sys.stderr)
        return 1
    blocks = materialize_blocks(files, root, BLOCKS_DIR)
    bad = syntax_findings(files, blocks, root)
    n_bash = sum(s == "bash" for _, s in files)
    print(
        f"shell_lint: {len(files)} scripts parsed ({len(files) - n_bash} with /bin/sh, {n_bash} with "
        f"/bin/bash), and {len(blocks)} quoted sh -c blocks"
    )
    if bad:
        print("shell_lint: FAILED: scripts that do not parse:\n" + "\n".join(bad), file=sys.stderr)
        return 1
    if exe is None:
        exe = shutil.which("shellcheck")
    if not exe:
        if require_version:
            print(
                "shell_lint: FAILED: shellcheck is not installed (--require-version): install the baseline's "
                "version (brew install shellcheck, or the release archive ci.yml pins)",
                file=sys.stderr,
            )
            return 1
        note_skipped(
            "check.sh: shellcheck is SKIPPED: not installed (brew install shellcheck); only the parse ran"
        )
        return 0
    version = shellcheck_version(exe)
    if not baseline.is_file():
        print(f"shell_lint: FAILED: no baseline at {baseline}", file=sys.stderr)
        return 1
    data = json.loads(baseline.read_text())
    try:
        now = shellcheck_counts(exe, files, blocks, root)
    except RuntimeError as e:
        print(f"shell_lint: FAILED: {e}", file=sys.stderr)
        return 1
    total = sum(sum(c.values()) for c in now.values())
    print(
        f"shell_lint: shellcheck {version}: {total} findings in {len(now)} files and blocks "
        f"(baseline {sum(sum(c.values()) for c in data['findings'].values())}, made with "
        f"{data['shellcheck_version']})"
    )
    evidence = rename_map(git_renames(root) + list(explicit_renames))
    present = {n for n, _ in files}
    return judge(now, data, version, mode, present, baseline, note_skipped, require_version, evidence)


def judge(now, data, version, mode, present, baseline, note_skipped, require_version, evidence=None):
    """The ratchet half of check(): today's counts `now` against the baseline `data` (written to the file
    `baseline` by --update or --rebaseline); `present` the scripts that exist and `evidence` ({old path: new
    path}) the renames that move an entry. Returns the exit status."""
    base, base_version = data["findings"], data["shellcheck_version"]
    if mode == "rebaseline":
        if version == base_version:
            print(
                f"shell_lint: FAILED: --rebaseline is for a shellcheck upgrade, and {version} is the "
                "baseline's version; use --update",
                file=sys.stderr,
            )
            return 1
        baseline.write_text(json.dumps({"shellcheck_version": version, "findings": now}, indent=1) + "\n")
        print(f"shell_lint: baseline rewritten with shellcheck {version} (review the diff)")
        return 0
    if version != base_version:
        if require_version:
            print(
                f"shell_lint: FAILED: shellcheck {version} is not the baseline's {base_version} "
                "(--require-version): install that version, or after a real upgrade run "
                "scripts/shell_lint.py --rebaseline and review the diff",
                file=sys.stderr,
            )
            return 1
        note_skipped(
            f"check.sh: shellcheck {version} is not the baseline's {base_version}: codes new to a file only "
            "warn (after an upgrade: scripts/shell_lint.py --rebaseline)"
        )
    moved = renames(now, base, present, evidence or {})
    base = {moved.get(k, k): v for k, v in base.items()}
    new, more, fewer = ratchet(now, base)
    if version != base_version and new:
        print("shell_lint: WARNING: codes new to a file under another version:\n" + "\n".join(new))
        new = []
    rises = new + more
    if rises:
        print(
            "shell_lint: FAILED: shellcheck findings above the baseline (fix them; a false positive takes "
            "a `# shellcheck disable=SCnnnn` with the reason):\n" + "\n".join(rises),
            file=sys.stderr,
        )
        return 1
    if mode == "update":
        baseline.write_text(
            json.dumps({"shellcheck_version": base_version, "findings": lowered(now, base)}, indent=1) + "\n"
        )
        print(f"shell_lint: baseline written ({len(fewer)} codes lowered, {len(moved)} entries moved)")
        return 0
    if moved or fewer:
        print(
            "shell_lint: FAILED: the baseline is out of date: run scripts/shell_lint.py --update in this "
            "change"
            + "".join(f"\n  {o} looks renamed to {n}" for o, n in moved.items())
            + ("\n" + "\n".join(fewer) if fewer else ""),
            file=sys.stderr,
        )
        return 1
    return 0


def selftest():
    """A throwaway git repository in build/shell-lint-selftest with planted scripts, each case with its
    expected status (the list below). The parse cases run without shellcheck, so its findings cannot fail
    them in the parse step's place. Returns 0 when every verdict is as expected."""
    work = ROOT / "build" / "shell-lint-selftest"
    shutil.rmtree(work, ignore_errors=True)  # this function's own folder, made fresh each run
    work.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    exe = shutil.which("shellcheck")
    base_file = work / "baseline.json"
    skipped = work / "skipped.txt"

    def clear_scripts():
        """Removes the planted scripts from the throwaway repository's working tree."""
        for p in work.iterdir():
            if p.suffix == ".sh" or p.name == "tool":
                p.unlink()

    def plant(files, baseline_findings, version=None, use_shellcheck=True, commit=None, **kw):
        """Commits `commit` (name: text) first when given, so git can see a rename from it; then writes
        these files, tracks them, writes the baseline (unless `version` is "keep"); returns check()'s
        status, with shellcheck when `use_shellcheck` and it is installed."""
        if commit:
            clear_scripts()
            for name, text in commit.items():
                (work / name).write_text(text)
            subprocess.run(["git", "add", "-A", "."], cwd=work, check=True)
            subprocess.run(
                [
                    "git",
                    "-c",
                    "user.name=selftest",
                    "-c",
                    "user.email=selftest@invalid",
                    "commit",
                    "-q",
                    "-m",
                    "b",
                ],
                cwd=work,
                check=True,
            )
        clear_scripts()
        for name, text in files.items():
            (work / name).write_text(text)
        subprocess.run(["git", "add", "-A", "."], cwd=work, check=True)
        if version != "keep":
            ver = version or (shellcheck_version(exe) if exe else "none")
            base_file.write_text(json.dumps({"shellcheck_version": ver, "findings": baseline_findings}))
        return check(
            root=work, baseline=base_file, skipped_file=skipped, exe=exe if use_shellcheck else False, **kw
        )

    clean = '#!/bin/sh\necho "ok"\n'
    bash4 = '#!/usr/bin/env bash\ncase "$1" in\n  a) echo a ;;&\n  *) echo b ;;\nesac\n'
    cases = [  # (what, files, baseline findings, baseline version, with shellcheck, check kwargs, status)
        ("clean scripts pass", {"a.sh": clean, "tool": clean}, {}, None, True, {}, 0),
        ("without shellcheck: SKIPPED, status 0", {"a.sh": clean}, {}, None, False, {}, 0),
        (
            "without shellcheck, --require-version fails",
            {"a.sh": clean},
            {},
            None,
            False,
            {"require_version": True},
            1,
        ),
        ("bash-4 ';;&' fails /bin/bash -n", {"b.sh": bash4}, {}, None, False, {}, 1),
        (
            "bash-4 ';;&' in a quoted bash -c block fails",
            {"b.sh": "#!/bin/sh\nbash -c '\n" + bash4[20:] + "'\n"},
            {},
            None,
            False,
            {},
            1,
        ),
        ("a .sh with no shebang fails", {"c.sh": "echo hi\n"}, {}, None, False, {}, 1),
        (
            "a sourced .sh naming its shell passes",
            {"e.sh": '# shellcheck shell=sh\necho "ok"\n'},
            {},
            None,
            True,
            {},
            0,
        ),
        ("no script at all fails", {}, {}, None, False, {}, 1),
    ]
    if exe:
        unq = "#!/bin/sh\nx=$1\necho $x\n"  # SC2086
        blk = "#!/bin/sh\nsh -ec '\n  x=$1\n  echo $x\n' _ arg\n"  # SC2086 inside the block only
        cases += [
            ("a new shellcheck finding fails", {"d.sh": unq}, {}, None, True, {}, 1),
            ("a finding in the baseline passes", {"d.sh": unq}, {"d.sh": {"SC2086": 1}}, None, True, {}, 0),
            (
                "a count below the baseline fails (run --update)",
                {"d.sh": clean},
                {"d.sh": {"SC2086": 1}},
                None,
                True,
                {},
                1,
            ),
            (
                "--update lowers it",
                {"d.sh": clean},
                {"d.sh": {"SC2086": 1}},
                None,
                True,
                {"mode": "update"},
                0,
            ),
            ("and then the check passes", {"d.sh": clean}, None, "keep", True, {}, 0),
            ("a finding inside a quoted sh -ec block fails", {"q.sh": blk}, {}, None, True, {}, 1),
            (
                "the block's finding in the baseline passes",
                {"q.sh": blk},
                {"q.sh#sh-c-1": {"SC2086": 1}},
                None,
                True,
                {},
                0,
            ),
            ("a new code under another version warns", {"d.sh": unq}, {}, "0.0.0-other", True, {}, 0),
            (
                "the same, --require-version fails",
                {"d.sh": unq},
                {},
                "0.0.0-other",
                True,
                {"require_version": True},
                1,
            ),
            (
                "more of a known code under another version fails",
                {"d.sh": unq + "echo $x\n"},
                {"d.sh": {"SC2086": 1}},
                "0.0.0-other",
                True,
                {},
                1,
            ),
            (
                "--rebaseline with the baseline's own version is refused",
                {"d.sh": unq},
                {},
                None,
                True,
                {"mode": "rebaseline"},
                1,
            ),
        ]
        # renames last: they commit, and git's rename evidence is read against that commit
        old = "#!/bin/sh\n# the old deploy helper\n# copies a build folder somewhere\na=$1\nb=$2\nc=$3\n"
        old += "echo $a\necho $b\necho $c\n"  # three SC2086
        other = "#!/bin/sh\n# an unrelated tool, new in this change\n# it prints one word and stops\n"
        other += "word=$1\nprintf '%s\\n' started\necho $word\n"  # one SC2086
        moved = {"d.sh": {"SC2086": 1}}
        three = {"d.sh": {"SC2086": 3}}
        cases += [
            (
                "git's own rename fails until --update",
                {"r.sh": unq},
                moved,
                None,
                True,
                {"commit": {"d.sh": unq}},
                1,
            ),
            (
                "--update moves it on git's evidence",
                {"r.sh": unq},
                moved,
                None,
                True,
                {"commit": {"d.sh": unq}, "mode": "update"},
                0,
            ),
            ("and then the check passes", {"r.sh": unq}, None, "keep", True, {}, 0),
            (
                "a deleted file and an unrelated new one do not pair (--update fails)",
                {"u.sh": other},
                three,
                None,
                True,
                {"commit": {"d.sh": old}, "mode": "update"},
                1,
            ),
            (
                "an explicit --rename pairs them",
                {"u.sh": other},
                three,
                None,
                True,
                {"commit": {"d.sh": old}, "mode": "update", "explicit_renames": [("d.sh", "u.sh")]},
                0,
            ),
            (
                "an ambiguous --rename pairs nothing",
                {"u.sh": other},
                three,
                None,
                True,
                {
                    "commit": {"d.sh": old},
                    "mode": "update",
                    "explicit_renames": [("d.sh", "v.sh"), ("d.sh", "u.sh")],
                },
                1,
            ),
        ]
    failures = 0
    for what, files, base, version, use_sc, kw, want in cases:
        buf = io.StringIO()  # the check's own lines are shown only when its verdict is not the expected one
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            got = plant(files, base, version, use_sc, **kw)
        noted = skipped.is_file() and skipped.read_text()
        if got == 0 and not use_sc and "SKIPPED" not in (noted or ""):
            got = "no SKIPPED line"  # a run without shellcheck must say so
        if got == 0 and version == "0.0.0-other" and "not the baseline's" not in (noted or ""):
            got = "no end-of-run warning"  # a version mismatch is repeated at the end of check.sh
        failures += got != want
        say(got == want, f"{what}: status {got} (expected {want})")
        if got != want:
            print("     " + buf.getvalue().strip().replace("\n", "\n     "), file=sys.stderr)
    if not exe:
        print(
            "shell_lint selftest: the shellcheck cases are SKIPPED: shellcheck is not installed",
            file=sys.stderr,
        )
    say(failures == 0, f"shell_lint selftest: {'ok' if failures == 0 else f'{failures} FAILED'}")
    return 0 if failures == 0 else 1


def say(good, line):
    """A self-test line: 'ok' lines on stdout, 'FAIL' lines on stderr (seen when check.sh hides stdout)."""
    print(("ok   " if good else "FAIL ") + line, file=sys.stdout if good else sys.stderr)


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--selftest"]:
        sys.exit(selftest())
    modes = {(): "check", ("--update",): "update", ("--rebaseline",): "rebaseline"}
    req = "--require-version" in args
    named = [a.split("=", 1)[1].split("=", 1) for a in args if a.startswith("--rename=")]
    rest = tuple(a for a in args if a != "--require-version" and not a.startswith("--rename="))
    if rest not in modes or any(len(pair) != 2 or not all(pair) for pair in named):
        print(__doc__, file=sys.stderr)
        sys.exit(2)
    sys.exit(check(mode=modes[rest], require_version=req, explicit_renames=[tuple(x) for x in named]))
