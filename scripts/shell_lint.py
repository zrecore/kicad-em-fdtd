#!/usr/bin/env python3
"""Every tracked shell script parses with the shell its first line names, then passes shellcheck's ratchet.

The scripts: every tracked `*.sh`, and every tracked file with no extension whose first line is a `sh` or
`bash` shebang. Each is parsed (`-n`, nothing runs) by `/bin/sh` for `#!/bin/sh` and by `/bin/bash` for any
bash shebang (`#!/bin/bash`, `#!/usr/bin/env bash`): on macOS that is bash 3.2, so bash-4-only syntax such as
`;;&` in a case fails here before it fails on a user's Mac. A sourced `*.sh` (never run on its own) has no
shebang and names its shell in its first line instead, `# shellcheck shell=sh` or `shell=bash`, which
shellcheck also reads. A `*.sh` with neither, or one naming another shell, is a finding.

Then shellcheck (`shellcheck --norc -f json1`, every severity) when it is installed, against
scripts/shellcheck_baseline.json: per file and code, a count may fall, never rise, and a file or code not in
the baseline may not appear (the ratchet scripts/tidy_counts.py keeps for clang-tidy). The baseline records
the shellcheck version it was made with: another version can report codes the baseline's did not (a peer
project saw a false SC2218 on 0.11.0 that 0.12.0 does not give), so with another version it always warns, a
code new to a file only warns, and more of a code the file already has still fails. Without shellcheck it
prints a SKIPPED line and writes it to build/shell-lint-skipped.txt (removed at every start), which check.sh
repeats at its end.

It is never silent: it fails when it finds no script, and a clean run prints its counts. It cannot see
`VAR=x func` leaking VAR past the call in /bin/sh (bash in POSIX mode keeps it; neither `sh -n` nor shellcheck
0.12.0 reports it): that stays a review rule (docs/lessons.md 66).
  shell_lint.py            check
  shell_lint.py --update   check, then lower the baseline to today's counts (never raises one)
  shell_lint.py --rebaseline   write today's counts and shellcheck version (after an upgrade; review the diff)
  shell_lint.py --selftest planted findings must fail (needs shellcheck for its shellcheck part)
Exit status: 0 ok or skipped, 1 a finding.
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
SHELLS = {"sh": "/bin/sh", "bash": "/bin/bash"}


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


def sourced_shell_of(first_line):
    """'sh' or 'bash' for a sourced file's first line `# shellcheck shell=sh|bash` (no shebang: it is never
    run on its own, e.g. scripts/check_env.sh), else None. shellcheck reads the same directive."""
    m = re.match(r"#\s*shellcheck\s+shell=(\S+)\s*$", first_line)
    return m[1] if m and m[1] in SHELLS else None


def syntax_findings(files, root=ROOT):
    """Messages for scripts with no known shebang or that do not parse with their shell's `-n`."""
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
    return bad


def shellcheck_version(exe):
    """The installed shellcheck's version string, e.g. '0.12.0'."""
    out = subprocess.run([exe, "--version"], capture_output=True, text=True).stdout
    m = re.search(r"^version:\s*(\S+)", out, re.M)
    return m[1] if m else "unknown"


def shellcheck_counts(exe, files, root=ROOT):
    """{file: {"SCnnnn": count}} for every shellcheck comment on these files (all severities)."""
    names = [n for n, s in files if s]
    r = subprocess.run([exe, "--norc", "-f", "json1", *names], cwd=root, capture_output=True, text=True)
    if r.returncode not in (0, 1):  # 1 = findings; anything else is shellcheck itself failing
        raise RuntimeError(f"shellcheck exited {r.returncode}: {r.stderr.strip()[-300:]}")
    counts = collections.defaultdict(collections.Counter)
    for c in json.loads(r.stdout)["comments"]:
        counts[c["file"]][f"SC{c['code']}"] += 1
    return {f: dict(sorted(c.items())) for f, c in sorted(counts.items())}


def ratchet(now, base):
    """(new, more, falls): lines for each file and code the baseline does not have (`new`) or has fewer of
    (`more`), and the number of file codes below the baseline."""
    new, more, falls = [], [], 0
    for f in sorted(set(now) | set(base)):
        n, b = now.get(f, {}), base.get(f, {})
        for code in sorted(set(n) | set(b)):
            if n.get(code, 0) > b.get(code, 0):
                (more if code in b else new).append(f"  {f}: {code} baseline {b.get(code, 0)}, now {n[code]}")
            elif n.get(code, 0) < b.get(code, 0):
                falls += 1
    return new, more, falls


def lowered(now, base):
    """The baseline lowered to `now` where now is below it (never raised), files at zero dropped."""
    out = {}
    for f, codes in base.items():
        kept = {c: min(n, now.get(f, {}).get(c, 0)) for c, n in codes.items()}
        kept = {c: n for c, n in kept.items() if n > 0}
        if kept:
            out[f] = kept
    return out


def check(update=False, root=ROOT, baseline=BASELINE, skipped_file=SKIPPED_FILE, exe=None, rebaseline=False):
    """The whole check; prints its lines, returns the exit status. `exe`: the shellcheck to run, None to find
    it on PATH, False to run as if it were not installed (the self-test). `rebaseline`: write today's counts
    and version as the baseline (after a shellcheck upgrade; it may raise counts: a reviewed change)."""
    skipped_file.unlink(missing_ok=True)  # a line from an earlier run must not be repeated for this one
    files = scripts(root)
    if not files:
        print("shell_lint: FAILED: no shell script found (the file search is broken)", file=sys.stderr)
        return 1
    bad = syntax_findings(files, root)
    n_bash = sum(s == "bash" for _, s in files)
    n_sh = len(files) - n_bash
    print(f"shell_lint: {len(files)} scripts parsed ({n_sh} with /bin/sh, {n_bash} with /bin/bash)")
    if bad:
        print("shell_lint: FAILED: scripts that do not parse:\n" + "\n".join(bad), file=sys.stderr)
        return 1
    if exe is None:
        exe = shutil.which("shellcheck")
    if not exe:
        line = "check.sh: shellcheck is SKIPPED: not installed (brew install shellcheck); only the parse ran"
        print(line)
        skipped_file.parent.mkdir(parents=True, exist_ok=True)
        skipped_file.write_text(line + "\n")
        return 0
    version = shellcheck_version(exe)
    if not baseline.is_file():
        print(f"shell_lint: FAILED: no baseline at {baseline}", file=sys.stderr)
        return 1
    data = json.loads(baseline.read_text())
    base, base_version = data["findings"], data["shellcheck_version"]
    try:
        now = shellcheck_counts(exe, files, root)
    except RuntimeError as e:
        print(f"shell_lint: FAILED: {e}", file=sys.stderr)
        return 1
    total = sum(sum(c.values()) for c in now.values())
    print(
        f"shell_lint: shellcheck {version}: {total} findings in {len(now)} files "
        f"(baseline {sum(sum(c.values()) for c in base.values())}, made with {base_version})"
    )
    if rebaseline:
        baseline.write_text(json.dumps({"shellcheck_version": version, "findings": now}, indent=1) + "\n")
        print(f"shell_lint: baseline rewritten with shellcheck {version}: {total} findings (review the diff)")
        return 0
    new, more, falls = ratchet(now, base)
    if version != base_version:
        # another version may report codes the baseline's did not (a false SC2218 on 0.11.0, not on 0.12.0)
        print(
            f"shell_lint: WARNING: shellcheck {version} is not the baseline's {base_version}: codes new to a "
            "file only warn; after an upgrade run scripts/shell_lint.py --rebaseline and review the diff"
            + ("".join("\n" + line for line in new) if new else "")
        )
        new = []
    rises = new + more
    if rises:
        print(
            "shell_lint: FAILED: shellcheck findings above the baseline (fix them; a false positive takes "
            "a `# shellcheck disable=SCnnnn` with the reason):\n" + "\n".join(rises),
            file=sys.stderr,
        )
        return 1
    if update:
        baseline.write_text(
            json.dumps({"shellcheck_version": base_version, "findings": lowered(now, base)}, indent=1) + "\n"
        )
        print(f"shell_lint: baseline written ({falls} codes lowered)")
    elif falls:
        print(f"shell_lint: {falls} file codes are below the baseline: run scripts/shell_lint.py --update")
    return 0


def selftest():
    """A throwaway git repository in build/shell-lint-selftest with planted scripts: a clean one passes, a
    bash-4 case terminator, a script with no shebang and a new shellcheck finding each fail, a fallen count
    passes, a rise under another shellcheck version only warns, no script at all fails, and a run without
    shellcheck passes with its SKIPPED line written. The parse cases run without shellcheck, so its findings
    cannot fail them in the parse step's place. Returns 0 when every verdict is as expected."""
    work = ROOT / "build" / "shell-lint-selftest"
    shutil.rmtree(work, ignore_errors=True)  # this function's own folder, made fresh each run
    work.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    exe = shutil.which("shellcheck")
    base_file = work / "baseline.json"
    skipped = work / "skipped.txt"

    def plant(files, baseline_findings, version=None, use_shellcheck=True):
        """Writes these files (name: text), tracks them, writes the baseline; returns check()'s status, with
        shellcheck when `use_shellcheck` and it is installed, else as if it were missing."""
        for p in work.iterdir():
            if p.suffix == ".sh" or p.name == "tool":
                p.unlink()
        for name, text in files.items():
            (work / name).write_text(text)
        subprocess.run(["git", "add", "-A", "."], cwd=work, check=True)
        ver = version or (shellcheck_version(exe) if exe else "none")
        base_file.write_text(json.dumps({"shellcheck_version": ver, "findings": baseline_findings}))
        return check(
            root=work, baseline=base_file, skipped_file=skipped, exe=exe if use_shellcheck else False
        )

    clean = '#!/bin/sh\necho "ok"\n'
    bash4 = '#!/usr/bin/env bash\ncase "$1" in\n  a) echo a ;;&\n  *) echo b ;;\nesac\n'
    # the parse cases run without shellcheck, so only the parse step (or the no-script guard) can fail them
    cases = [  # (what, files, baseline findings, baseline version, with shellcheck, expected status)
        ("clean scripts pass", {"a.sh": clean, "tool": clean}, {}, None, True, 0),
        ("without shellcheck: SKIPPED, status 0", {"a.sh": clean}, {}, None, False, 0),
        ("bash-4 ';;&' fails /bin/bash -n", {"b.sh": bash4}, {}, None, False, 1),
        ("a .sh with no shebang fails", {"c.sh": "echo hi\n"}, {}, None, False, 1),
        (
            "a sourced .sh naming its shell passes",
            {"e.sh": '# shellcheck shell=sh\necho "ok"\n'},
            {},
            None,
            True,
            0,
        ),
        ("no script at all fails", {}, {}, None, False, 1),
    ]
    if exe:
        unquoted = "#!/bin/sh\nx=$1\necho $x\n"  # SC2086
        cases += [
            ("a new shellcheck finding fails", {"d.sh": unquoted}, {}, None, True, 1),
            ("a finding in the baseline passes", {"d.sh": unquoted}, {"d.sh": {"SC2086": 1}}, None, True, 0),
            ("a fallen count passes", {"d.sh": clean}, {"d.sh": {"SC2086": 1}}, None, True, 0),
            ("a new code under another version warns", {"d.sh": unquoted}, {}, "0.0.0-other", True, 0),
            (
                "more of a known code under another version fails",
                {"d.sh": unquoted + "echo $x\n"},
                {"d.sh": {"SC2086": 1}},
                "0.0.0-other",
                True,
                1,
            ),
        ]
    failures = 0
    for what, files, base, version, use_sc, want in cases:
        buf = io.StringIO()  # the check's own lines are shown only when its verdict is not the expected one
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            got = plant(files, base, version, use_sc)
        if not use_sc and got == 0 and not (skipped.is_file() and "SKIPPED" in skipped.read_text()):
            got = "no SKIPPED line"  # a run without shellcheck must say so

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
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(selftest())
    if sys.argv[1:] not in ([], ["--update"], ["--rebaseline"]):
        print(__doc__, file=sys.stderr)
        sys.exit(2)
    sys.exit(check(update=sys.argv[1:] == ["--update"], rebaseline=sys.argv[1:] == ["--rebaseline"]))
