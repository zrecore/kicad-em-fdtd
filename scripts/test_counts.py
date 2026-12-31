#!/usr/bin/env python3
"""A test run must not pass by running nothing, or fewer tests than it was asked for (docs/lessons.md 66).

ctest: every entry a run selects must have run and passed. ctest itself reports a DISABLED entry, or one that
exited its SKIP_RETURN_CODE (checkpoint_kill_gpu's 77, tg_card's 4), as a pass of the run; here each one fails
unless scripts/test_counts.json names it under "ctest_allowed_skips" with the reason, and the allowed ones are
written to build/ctest-PRESET-LABEL-skipped.txt, which check.sh repeats at its end. The outcome of every entry
is read from ctest's own JUnit file (`--output-junit`). Each alternative of a `-L ^(a|b)$` alternation must
select at least one entry, and the selection must not be empty (the test presets also set noTestsAction).

Catch2: an entry is a Catch2 entry when its command carries `--reporter XML::out=FILE` (tests/CMakeLists.txt,
fdtd_catch2_test); a known Catch2 binary (tests_cpu, tests_gpu, tests_tinygpu) without it fails. Each must
have run exactly the cases its filter lists (`--list-tests --reporter xml`, run with the test preset's and the
entry's environment), list at least its floor in scripts/test_counts.json, and skip only cases that file
names. A comma in a filter is Catch2's "or": "Scenario: a, b" lists nothing and runs nothing, so 0 == 0 alone
would pass (the trap of 2026-12-30); a dead half of an "or" ("[threads],[nosuchtag]") still lists the live
half, which the floor catches, and `--warn UnmatchedTestSpec` (fdtd_catch2_test, the by-hand mode) makes the
run fail.

pytest: a suite's JUnit XML (`--junitxml`) must show at least its floor of tests run (collected minus skipped)
for this platform (darwin, linux) in scripts/test_counts.json. pytest exits 5 when it collects nothing, which
check.sh already treats as a failure.

  test_counts.py ctest CTEST_ARGS...        clears the reports, runs ctest, then checks every entry it
                                            selected (ctest's own status wins when it failed)
  test_counts.py catch2 BINARY FILTER...    one filter by hand: lists, runs with an XML report, compares
  test_counts.py pytest JUNIT --suite NAME [--update]   the floor check (--update raises this platform's)
  test_counts.py --selftest                 planted mismatches (fakes, a toy ctest project) must fail
Exit status: 0 ok, 1 a count check failed, 2 usage, else the status of the ctest or Catch2 run that failed.
"""

import contextlib
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

HERE = pathlib.Path(__file__).resolve().parent
CONFIG = HERE / "test_counts.json"
ROOT = HERE.parent
PRESETS = ROOT / "CMakePresets.json"
# This script's own files: by-hand reports and ctest's JUnit outcome file (git-ignored build tree)
WORK_DIR = ROOT / "build" / "test-counts"
# The skipped lines go next to build/helper-suite-skipped.txt, the folder check.sh's end-of-run loop reads
SKIPPED_DIR = ROOT / "build"
REPORT_FLAG = "XML::out="
# Catch2 3.16.1: with this warning on, a run exits 3 when any part of its filter matched no case (measured
# 2026-12-30 on tests_cpu "[env],[nosuchtag]": exit 3, "No test cases matched '[nosuchtag]'"; without it, 0)
UNMATCHED_SPEC = ["--warn", "UnmatchedTestSpec"]
# Only to fail one of these that lacks the XML report flag; Catch2 entries are recognized by the flag itself
KNOWN_CATCH2 = ("tests_cpu", "tests_gpu", "tests_tinygpu")
# Catch2 exits with 4 when every case it ran was skipped (tests/CMakeLists.txt, tg_card)
ALL_SKIPPED_STATUS = 4
# A listing takes about 1 s under the sanitizers (tests_cpu, 2026-12-30); the limit is generous so a loaded
# machine never fails it, and finite so a hung binary cannot hold the CPU queue
LIST_TIMEOUT_S = 600


def load_config(path=CONFIG):
    """The allowed skips and the floors, as a dict (scripts/test_counts.json)."""
    return json.loads(pathlib.Path(path).read_text())


def platform_key():
    """'darwin', 'linux' or 'win32': the key of this platform's pytest floors."""
    return "linux" if sys.platform.startswith("linux") else sys.platform


def split_command(command):
    """(binary, filter arguments, XML report path or None): the command without its --reporter pairs and its
    `--warn UnmatchedTestSpec`."""
    args, report, i = [], None, 1
    while i < len(command):
        if command[i] == "--reporter" and i + 1 < len(command):
            if command[i + 1].startswith(REPORT_FLAG):
                report = command[i + 1][len(REPORT_FLAG) :]
            i += 2
            continue
        if command[i : i + 2] == UNMATCHED_SPEC:
            i += 2
            continue
        args.append(command[i])
        i += 1
    return command[0], args, report


def binary_name(command):
    """The file name of a command's program, .exe stripped."""
    name = pathlib.Path(command[0]).name
    return name[:-4] if name.endswith(".exe") else name


def preset_environment(ctest_args, presets_path=PRESETS):
    """The environment a ctest test preset named in `ctest_args` (--preset X or --preset=X) gives its tests,
    following "inherits"; {} without a preset. Raises RuntimeError for a preset it cannot find."""
    name = None
    for i, a in enumerate(ctest_args):
        if a == "--preset" and i + 1 < len(ctest_args):
            name = ctest_args[i + 1]
        elif a.startswith("--preset="):
            name = a.split("=", 1)[1]
    if name is None:
        return {}
    presets = {
        p["name"]: p for p in json.loads(pathlib.Path(presets_path).read_text()).get("testPresets", [])
    }
    env, chain = {}, []
    while name:
        if name not in presets or name in chain:
            raise RuntimeError(f"test preset {name!r} not found in {presets_path} (or it inherits itself)")
        chain.append(name)
        p = presets[name]
        inherits = p.get("inherits")
        name = inherits[0] if isinstance(inherits, list) and inherits else inherits
    for n in reversed(chain):  # the base first, so a child's value wins
        env.update(presets[n].get("environment", {}))
    return env


def listed_cases(binary, args, env, cwd):
    """The test case names `binary args --list-tests --reporter xml` lists (as printed; raises RuntimeError
    when the listing fails or is not Catch2's XML)."""
    r = subprocess.run(
        [binary, *args, "--list-tests", "--reporter", "xml"],
        capture_output=True,
        text=True,
        env=env,
        cwd=cwd,
        timeout=LIST_TIMEOUT_S,
    )
    if r.returncode != 0:
        raise RuntimeError(f"--list-tests exited {r.returncode}: {r.stderr.strip()[-300:]}")
    try:
        root = ET.fromstring(r.stdout)
    except ET.ParseError as e:
        raise RuntimeError(f"--list-tests did not print Catch2's XML ({e})") from e
    if root.tag != "MatchingTests":
        raise RuntimeError(f"--list-tests printed <{root.tag}>, not <MatchingTests>")
    return [tc.findtext("Name", "") for tc in root.iter("TestCase")]


def report_cases(path):
    """{case name (as written): skipped?} from a Catch2 XML report, and the report's own case total
    (successes + failures + expectedFailures + skips of OverallResultsCases); raises RuntimeError when the
    report is missing or not a whole Catch2 run."""
    p = pathlib.Path(path)
    if not p.is_file():
        raise RuntimeError(f"no XML report at {p} (the run did not write it)")
    try:
        root = ET.parse(p).getroot()
    except (ET.ParseError, OSError) as e:  # OSError: removed or unreadable between the check and the read
        raise RuntimeError(f"the XML report {p} cannot be read whole ({e})") from e
    totals = root.find("OverallResultsCases")
    if root.tag != "Catch2TestRun" or totals is None:
        raise RuntimeError(f"{p} is not a finished Catch2 run (no OverallResultsCases)")
    cases = {}
    for tc in root.findall("TestCase"):
        result = tc.find("OverallResult")
        cases[tc.get("name", "")] = result is not None and int(result.get("skips", "0")) > 0
    total = sum(int(totals.get(k, "0")) for k in ("successes", "failures", "expectedFailures", "skips"))
    return cases, total


def compare(name, label, listed, ran, total, allowed, skip_status, floor=None):
    """Judges one entry: (ok, message lines). `listed` the names the filter lists, `ran` {name: skipped?}
    from the report, `total` the report's case total, `allowed` {case: reason} that may skip, `skip_status`
    the entry's SKIP_RETURN_CODE or None, `floor` the fewest cases the filter may list (None: no floor)."""
    head = f"test counts: {name} ({label})"
    # names are stripped on both sides here, the one place they are compared: the listing's <Name> text and
    # the report's name attribute come from different reporters, so a space at an end must not be a mismatch
    listed = [c.strip() for c in listed]
    ran = {c.strip(): s for c, s in ran.items()}
    if not listed:
        return False, [
            f"{head}: FAILED: the filter lists no test case (a comma in a filter is Catch2's 'or')"
        ]
    skipped = sorted(c for c, s in ran.items() if s)
    counts = f"{len(listed)} listed, {len(ran)} ran, {len(skipped)} skipped"
    missing = sorted(set(listed) - set(ran))
    extra = sorted(set(ran) - set(listed))
    bad = []
    if floor is not None and len(listed) < floor:
        bad.append(
            f"  the filter lists {len(listed)} cases, below its floor of {floor} in scripts/test_counts.json "
            "(a dead half of an 'or', or lost tests; lower the floor only in the change that removes tests)"
        )
    if missing:
        bad.append(
            f"  not run ({len(missing)}): " + "; ".join(missing[:5]) + (" ..." if len(missing) > 5 else "")
        )
    if extra:
        bad.append(f"  run but not listed ({len(extra)}): " + "; ".join(extra[:5]))
    if total != len(ran):
        bad.append(f"  the report's case total is {total}, its test cases {len(ran)}")
    if not bad and skipped and len(skipped) == len(listed) and skip_status == ALL_SKIPPED_STATUS:
        return True, [
            f"{head}: SKIPPED: every one of its {len(listed)} cases skipped (exit 4 is allowed here)"
        ]
    unexpected = [c for c in skipped if c not in allowed]
    if unexpected:
        bad.append("  skipped without an entry in scripts/test_counts.json: " + "; ".join(unexpected))
    if bad:
        return False, [f"{head}: FAILED: {counts}", *bad]
    notes = [f"  allowed skip: {c} ({allowed.get(c, '?')})" for c in skipped]
    return True, [f"{head}: ok, {counts}", *notes]


def check_entry(entry, config, need_floor=True):
    """Checks one Catch2 entry ({name, command, environment, cwd, skip_status}): (ok, message lines). Its
    floor comes from config["catch2_floors"]; an entry without one fails when `need_floor`."""
    binary, args, report = split_command(entry["command"])
    label = f"{pathlib.Path(binary).name} {' '.join(args) or '(no filter)'}"
    if report is None:
        return False, [
            f"test counts: {entry['name']} ({label}): FAILED: no --reporter {REPORT_FLAG}... "
            "(register it with fdtd_catch2_test in tests/CMakeLists.txt)"
        ]
    floor = config.get("catch2_floors", {}).get(entry["name"])
    if need_floor and not isinstance(floor, int):
        return False, [
            f"test counts: {entry['name']} ({label}): FAILED: no case-count floor in scripts/test_counts.json"
        ]
    env = dict(os.environ)
    env.update(entry.get("environment", {}))
    try:
        listed = listed_cases(binary, args, env, entry.get("cwd"))
        ran, total = report_cases(report)
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
        return False, [f"test counts: {entry['name']} ({label}): FAILED: {e}"]
    allowed = config.get("catch2_allowed_skips", {}).get(entry["name"], {})
    return compare(entry["name"], label, listed, ran, total, allowed, entry.get("skip_status"), floor)


def ctest_entries(ctest_args):
    """Every entry `ctest ARGS --show-only=json-v1` selects, as dicts ({name, command, labels, environment,
    cwd, skip_status, disabled, catch2}), and a list of problems found before any test runs (a known Catch2
    binary without the report flag, an ENVIRONMENT_MODIFICATION this script cannot reproduce for its
    listing). Raises RuntimeError when ctest cannot list them or the preset cannot be read."""
    r = subprocess.run(["ctest", *ctest_args, "--show-only=json-v1"], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ctest --show-only exited {r.returncode}: {r.stderr.strip()[-300:]}")
    base_env = preset_environment(ctest_args)
    out, problems = [], []
    for t in json.loads(r.stdout).get("tests", []):
        cmd = t.get("command") or []
        props = {p["name"]: p["value"] for p in t.get("properties", [])}
        env = dict(base_env)
        env.update(kv.split("=", 1) for kv in props.get("ENVIRONMENT", []) if "=" in kv)
        catch2 = any(a.startswith(REPORT_FLAG) for a in cmd)
        if cmd and not catch2 and binary_name(cmd) in KNOWN_CATCH2:
            problems.append(
                f"test counts: {t['name']}: FAILED: {binary_name(cmd)} runs without --reporter {REPORT_FLAG}"
                "... "
                "(register it with fdtd_catch2_test in tests/CMakeLists.txt)"
            )
        if catch2 and props.get("ENVIRONMENT_MODIFICATION"):
            problems.append(
                f"test counts: {t['name']}: FAILED: ENVIRONMENT_MODIFICATION is not reproduced for the "
                "listing (set ENVIRONMENT instead)"
            )
        out.append(
            {
                "name": t["name"],
                "command": cmd,
                "labels": props.get("LABELS", []),
                "environment": env,
                "cwd": props.get("WORKING_DIRECTORY"),
                "skip_status": props.get("SKIP_RETURN_CODE"),
                "disabled": bool(props.get("DISABLED")),
                "catch2": catch2,
            }
        )
    return out, problems


def label_alternatives(ctest_args):
    """[(alternative, regex)] for each `-L REGEX` in the arguments: `^(a|b)$` gives a and b, each as its own
    anchored regex; any other REGEX is one alternative. Nested groups are kept whole."""
    out = []
    for i, a in enumerate(ctest_args):
        if a in ("-L", "--label-regex") and i + 1 < len(ctest_args):
            regex = ctest_args[i + 1]
            m = re.fullmatch(r"(\^?)\(([^()]*)\)(\$?)", regex)
            if m:
                out += [(alt, f"{m[1]}(?:{alt}){m[3]}") for alt in m[2].split("|")]
            else:
                out.append((regex, regex))
    return out


def ctest_outcomes(junit):
    """{entry name: status} from ctest's --output-junit file: run, fail, disabled or notrun (a skip)."""
    try:
        root = ET.parse(junit).getroot()
    except (ET.ParseError, OSError) as e:
        raise RuntimeError(f"ctest's JUnit file {junit} cannot be read ({e})") from e
    return {tc.get("name", ""): tc.get("status", "") for tc in root.iter("testcase")}


def slug(text):
    """`text` as a file-name fragment: runs of anything but letters and digits become one underscore."""
    return re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_") or "all"


def skipped_file_for(ctest_args):
    """build/ctest-PRESET-LABELS-skipped.txt for these ctest arguments (one per check.sh ctest line)."""
    preset = next((ctest_args[i + 1] for i, a in enumerate(ctest_args[:-1]) if a == "--preset"), "nopreset")
    labels = "-".join(slug(ctest_args[i + 1]) for i, a in enumerate(ctest_args[:-1]) if a == "-L") or "all"
    return SKIPPED_DIR / f"ctest-{slug(preset)}-{labels}-skipped.txt"


def run_ctest(ctest_args, config, skipped_file=None, ctest_output=None):
    """Clears the selected entries' reports, runs ctest with --output-junit, checks every entry it selected;
    prints its lines and returns the exit status. `ctest_output`: where ctest's own output goes (None: this
    process's; the self-test passes subprocess.DEVNULL)."""
    skipped_file = pathlib.Path(skipped_file or skipped_file_for(ctest_args))
    skipped_file.unlink(missing_ok=True)  # a line from an earlier run must not be repeated for this one
    try:
        entries, problems = ctest_entries(ctest_args)
    except RuntimeError as e:
        print(f"test counts: FAILED: {e}", file=sys.stderr)
        return 1
    if not entries:
        print("test counts: FAILED: ctest selected no entry at all", file=sys.stderr)
        return 1
    for alt, regex in label_alternatives(ctest_args):
        if not any(re.search(regex, lbl) for e in entries for lbl in e["labels"]):
            problems.append(f"test counts: FAILED: the label alternative {alt!r} selected no entry")
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    for e in entries:  # a report from an earlier run must never be read as this run's
        report = split_command(e["command"])[2] if e["catch2"] else None
        if report:
            pathlib.Path(report).unlink(missing_ok=True)
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    junit = WORK_DIR / f"ctest-junit-{os.getpid()}.xml"
    junit.unlink(missing_ok=True)
    try:
        rc = subprocess.run(
            ["ctest", *ctest_args, "--output-junit", str(junit)], stdout=ctest_output, stderr=ctest_output
        ).returncode
        if rc != 0:
            return rc
        try:
            outcomes = ctest_outcomes(junit)
        except RuntimeError as e:
            print(f"test counts: FAILED: {e}", file=sys.stderr)
            return 1
    finally:
        junit.unlink(missing_ok=True)
    ok, skipped_lines = True, []
    allowed = config.get("ctest_allowed_skips", {})
    for e in entries:
        status = outcomes.get(e["name"], "missing")
        if status != "run":
            what = {
                "disabled": "is DISABLED",
                "notrun": f"skipped (SKIP_RETURN_CODE {e['skip_status']})",
            }.get(status, f"did not run (ctest status {status!r})")
            if e["name"] in allowed:
                line = f"check.sh: ctest entry {e['name']} {what}, allowed: {allowed[e['name']]}"
                print(line)
                skipped_lines.append(line)
            else:
                ok = False
                print(
                    f"test counts: {e['name']}: FAILED: {what}, and scripts/test_counts.json does not "
                    "allow it",
                    file=sys.stderr,
                )
            continue
        if e["catch2"]:
            good, lines = check_entry(e, config)
            ok &= good
            print("\n".join(lines), file=sys.stdout if good else sys.stderr)
    if skipped_lines:
        skipped_file.parent.mkdir(parents=True, exist_ok=True)
        skipped_file.write_text("\n".join(skipped_lines) + "\n")
    return 0 if ok else 1


def run_catch2(binary, args, config):
    """Runs one Catch2 filter by hand, with `--warn UnmatchedTestSpec` and an XML report in WORK_DIR, and
    checks it (no floor: a by-hand filter has none)."""
    report = WORK_DIR / "by-hand.xml"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.unlink(missing_ok=True)
    cmd = [binary, *args, *UNMATCHED_SPEC, "--reporter", "console", "--reporter", REPORT_FLAG + str(report)]
    rc = subprocess.run(cmd).returncode
    entry = {"name": "by hand", "command": cmd, "environment": {}, "cwd": None, "skip_status": None}
    good, lines = check_entry(entry, config, need_floor=False)
    print("\n".join(lines), file=sys.stdout if good else sys.stderr)
    if rc != 0:  # the counts can agree while the run failed (exit 3: a part of the filter matched no case)
        print(f"test counts: by hand: FAILED: the run itself exited {rc}", file=sys.stderr)
    return rc if rc != 0 else (0 if good else 1)


def junit_counts(path):
    """(collected, skipped) from a pytest JUnit XML file (failures and errors count as collected); raises
    RuntimeError when the file is missing or not JUnit XML."""
    p = pathlib.Path(path)
    if not p.is_file():
        raise RuntimeError(f"no JUnit XML at {p}")
    try:
        root = ET.parse(p).getroot()
    except (ET.ParseError, OSError) as e:  # OSError: removed or unreadable between the check and the read
        raise RuntimeError(f"{p} cannot be read whole ({e})") from e
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    if not suites:
        raise RuntimeError(f"{p} has no <testsuite>")
    return sum(int(s.get("tests", "0")) for s in suites), sum(int(s.get("skipped", "0")) for s in suites)


def check_pytest(path, suite, config, update=False, config_path=CONFIG, platform=None):
    """The floor check of one pytest suite on this platform: tests run (collected minus skipped) must reach
    config["pytest_floors"][suite][platform]. Prints its line, returns 0 or 1; --update raises the floor."""
    platform = platform or platform_key()
    try:
        collected, skipped = junit_counts(path)
    except RuntimeError as e:
        print(f"test counts: pytest {suite}: FAILED: {e}", file=sys.stderr)
        return 1
    floors = config.setdefault("pytest_floors", {}).setdefault(suite, {})
    floor = floors.get(platform)
    ran = collected - skipped
    line = f"test counts: pytest {suite} ({platform}): {collected} collected, {skipped} skipped, {ran} ran"
    if collected == 0 or ran <= 0:
        print(f"{line}: FAILED: no test ran", file=sys.stderr)
        return 1
    if not isinstance(floor, int):
        print(f"{line}: FAILED: no {platform} floor in scripts/test_counts.json", file=sys.stderr)
        return 1
    if ran < floor:
        print(
            f"{line}: FAILED: {floor - ran} fewer run than the floor of {floor} (a test file not collected, "
            "or "
            "new skips? if tests were removed on purpose, lower the floor in the same change)",
            file=sys.stderr,
        )
        return 1
    if update and ran > floor:
        floors[platform] = ran
        pathlib.Path(config_path).write_text(json.dumps(config, indent=1) + "\n")
        print(f"{line}: floor raised from {floor} to {ran}")
    elif ran > floor:
        print(f"{line}: ok, floor {floor} (above it: `--update` raises it)")
    else:
        print(f"{line}: ok, floor {floor}")
    return 0


def presets_without_no_tests_error(path=PRESETS):
    """The test presets that do not set "noTestsAction": "error": ctest exits 0 with "No tests were found!!!"
    when a label matches nothing (a typo, a label that left the build), so without it such a run passes."""
    presets = json.loads(pathlib.Path(path).read_text()).get("testPresets", [])
    bad = [p["name"] for p in presets if p.get("execution", {}).get("noTestsAction") != "error"]
    return bad if presets else ["(no test preset at all)"]


FAKE_CATCH2 = r"""
import os, sys
cases = [c for c in os.environ.get("FAKE_LIST", "").split("|") if c]
ran = [c for c in os.environ.get("FAKE_RAN", "").split("|") if c]
skip = [c for c in os.environ.get("FAKE_SKIP", "").split("|") if c]
if "--list-tests" in sys.argv:
    print("<?xml version='1.0'?><MatchingTests>" + "".join(
        f"<TestCase><Name>{c}</Name></TestCase>" for c in cases) + "</MatchingTests>")
    sys.exit(0)
out = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("XML::out=")), None)
if os.environ.get("FAKE_NO_REPORT") or out is None:
    sys.exit(0)
body = "".join(f"<TestCase name='{c}'><OverallResult success='true' skips='{int(c in skip)}'/></TestCase>"
               for c in ran)
n_skip = sum(c in skip for c in ran)
with open(out, "w") as f:
    f.write(f"<Catch2TestRun>{body}<OverallResultsCases successes='{len(ran) - n_skip}' failures='0' "
            f"expectedFailures='0' skips='{n_skip}'/></Catch2TestRun>")
sys.exit(4 if ran and n_skip == len(ran) else (2 if not ran else 0))
"""


def toy_project(work, fake):
    """Configures a toy ctest project in work/project (no compiler: project NONE) whose entries plant each
    ctest-level case; returns its build folder. Raises CalledProcessError when cmake cannot configure it."""
    src, build = work / "project-src", work / "project"
    src.mkdir(parents=True, exist_ok=True)
    renamed = work / "unit_tests"  # a Catch2 stand-in under a name KNOWN_CATCH2 does not hold
    shutil.copy(fake, renamed)
    renamed.chmod(0o755)

    def catch2(name, binary, labels, env):
        """One add_test line for a Catch2 stand-in with the report flag, and its properties."""
        rep = f'--reporter console --reporter "XML::out={work}/{name}.xml"'
        return (
            f"add_test(NAME {name} COMMAND {binary} x {rep})\n"
            f'set_tests_properties({name} PROPERTIES LABELS "{labels}" ENVIRONMENT "{env}")\n'
        )

    (src / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.20)\nproject(t NONE)\nenable_testing()\n"
        'add_test(NAME ok COMMAND /bin/sh -c "exit 0")\nset_tests_properties(ok PROPERTIES LABELS good)\n'
        'add_test(NAME off COMMAND /bin/sh -c "exit 0")\n'
        "set_tests_properties(off PROPERTIES LABELS disabled DISABLED TRUE)\n"
        'add_test(NAME skip77 COMMAND /bin/sh -c "exit 77")\n'
        "set_tests_properties(skip77 PROPERTIES LABELS skip77 SKIP_RETURN_CODE 77)\n"
        + catch2("full", renamed, "good", "FAKE_LIST=A|B;FAKE_RAN=A|B")
        + catch2("short", renamed, "short", "FAKE_LIST=A|B;FAKE_RAN=A")
        + f"add_test(NAME bare COMMAND {fake} x)\nset_tests_properties(bare PROPERTIES LABELS bare)\n"
        + catch2("envmod", renamed, "envmod", "FAKE_LIST=A;FAKE_RAN=A")
        + 'set_tests_properties(envmod PROPERTIES ENVIRONMENT_MODIFICATION "X=set:1")\n'
    )
    subprocess.run(["cmake", "-S", str(src), "-B", str(build)], check=True, capture_output=True)
    return build


def selftest():
    """Planted mismatches against a fake Catch2 binary, fake JUnit files and a toy ctest project: each must
    give the expected verdict; and every test preset in CMakePresets.json must fail a ctest run that matches
    no test. Scratch files in build/test-counts-selftest (made fresh). Returns 0 when every case agrees."""
    work = ROOT / "build" / "test-counts-selftest"
    shutil.rmtree(work, ignore_errors=True)  # this function's own folder, made fresh each run
    work.mkdir(parents=True)
    fake = work / "tests_cpu"  # named like a real binary
    fake.write_text(f"#!{sys.executable}\n{FAKE_CATCH2}")
    fake.chmod(0o755)
    report = work / "fake.xml"
    cmd = [str(fake), "~[slow]", "--reporter", "console", "--reporter", REPORT_FLAG + str(report)]
    config = {
        "catch2_allowed_skips": {"fake": {"C": "allowed in the self-test"}},
        "catch2_floors": {"fake": 3, "full": 2, "short": 2, "envmod": 1},
        "pytest_floors": {"s": {"testos": 3}},
    }
    abc = "A|B|C"
    catch2_cases = [  # (what, environment, skip status, expected verdict)
        ("all listed cases ran", {"FAKE_LIST": abc, "FAKE_RAN": abc}, None, True),
        ("the filter lists nothing (the comma trap)", {"FAKE_LIST": "", "FAKE_RAN": ""}, None, False),
        ("fewer cases ran than listed", {"FAKE_LIST": abc, "FAKE_RAN": "A|B"}, None, False),
        ("a case ran that is not listed", {"FAKE_LIST": "A|B", "FAKE_RAN": abc}, None, False),
        (
            "fewer listed than the floor (a dead half of an 'or')",
            {"FAKE_LIST": "A|B", "FAKE_RAN": "A|B"},
            None,
            False,
        ),
        ("names that differ only in spaces", {"FAKE_LIST": "A |B| C", "FAKE_RAN": abc}, None, True),
        ("no report written", {"FAKE_LIST": abc, "FAKE_RAN": abc, "FAKE_NO_REPORT": "1"}, None, False),
        ("an allowed case skipped", {"FAKE_LIST": abc, "FAKE_RAN": abc, "FAKE_SKIP": "C"}, None, True),
        (
            "a case skipped that is not allowed",
            {"FAKE_LIST": abc, "FAKE_RAN": abc, "FAKE_SKIP": "B"},
            None,
            False,
        ),
        ("all skipped, SKIP_RETURN_CODE 4", {"FAKE_LIST": abc, "FAKE_RAN": abc, "FAKE_SKIP": abc}, 4, True),
        (
            "all skipped, no SKIP_RETURN_CODE",
            {"FAKE_LIST": abc, "FAKE_RAN": abc, "FAKE_SKIP": abc},
            None,
            False,
        ),
    ]
    failures = 0
    for what, env, skip_status, want in catch2_cases:
        report.unlink(missing_ok=True)
        subprocess.run(cmd, env={**os.environ, **env}, capture_output=True)
        entry = {"name": "fake", "command": cmd, "environment": env, "cwd": None, "skip_status": skip_status}
        got, lines = check_entry(entry, config)
        failures += got != want
        say(
            got == want,
            f"catch2: {what}: {'pass' if got else 'fail'} (expected {'pass' if want else 'fail'}): "
            + lines[0],
        )
    # a by-hand filter has no floor, so only the "lists at least one" rule catches an empty listing there
    report.unlink(missing_ok=True)
    subprocess.run(cmd, env={**os.environ, "FAKE_LIST": "", "FAKE_RAN": ""}, capture_output=True)
    hand = {"name": "by hand", "command": cmd, "environment": {"FAKE_LIST": "", "FAKE_RAN": ""}, "cwd": None}
    got, lines = check_entry(hand, config, need_floor=False)
    failures += got
    say(not got, f"catch2: a by-hand filter that lists nothing: {'pass' if got else 'fail'} (expected fail)")

    # ctest level, on the toy project (run_ctest and ctest_entries end to end)
    build = toy_project(work, fake)
    allow = {"ctest_allowed_skips": {"off": "allowed in the self-test", "skip77": "allowed in the self-test"}}
    ctest_cases = [  # (what, ctest arguments, extra config, expected status, expected skipped line)
        ("a passing script and a Catch2 entry with any name", ["-L", "^good$"], {}, 0, False),
        ("a DISABLED entry", ["-L", "^disabled$"], {}, 1, False),
        ("a DISABLED entry the file allows", ["-L", "^disabled$"], allow, 0, True),
        ("an entry exiting its SKIP_RETURN_CODE", ["-L", "^skip77$"], {}, 1, False),
        ("a SKIP_RETURN_CODE entry the file allows", ["-L", "^skip77$"], allow, 0, True),
        ("a Catch2 entry under another name running fewer cases", ["-L", "^short$"], {}, 1, False),
        ("a known Catch2 binary without the report flag", ["-L", "^bare$"], {}, 1, False),
        (
            "an alternative of the label regex that selects nothing",
            ["-L", "^(good|nosuchlabel)$"],
            {},
            1,
            False,
        ),
        ("a Catch2 entry with ENVIRONMENT_MODIFICATION", ["-L", "^envmod$"], {}, 1, False),
    ]
    skipped = work / "skipped.txt"
    for what, args, extra, want, want_line in ctest_cases:
        buf = io.StringIO()  # the run's own lines are shown only when its verdict is not the expected one
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            got = run_ctest(
                ["--test-dir", str(build), *args],
                {**config, **extra},
                skipped_file=skipped,
                ctest_output=subprocess.DEVNULL,
            )
        line_ok = skipped.is_file() == want_line
        good = (got == 0) == (want == 0) and line_ok
        failures += not good
        say(
            good,
            f"ctest: {what}: status {got} (expected {want})" + ("" if line_ok else ", skipped line wrong"),
        )
        if not good:
            print("     " + buf.getvalue().strip().replace("\n", "\n     "), file=sys.stderr)
    presets = work / "presets.json"
    presets.write_text(
        json.dumps(
            {
                "testPresets": [
                    {"name": "base", "hidden": True, "environment": {"A": "1", "B": "base"}},
                    {"name": "child", "inherits": "base", "environment": {"B": "child"}},
                ]
            }
        )
    )
    env = preset_environment(["--preset", "child"], presets)
    good = env == {"A": "1", "B": "child"}
    failures += not good
    say(good, f"the listing gets the test preset's environment, inherited: {env}")

    junit = work / "junit.xml"
    pytest_cases = [  # (what, tests, skipped, expected status)
        ("pytest collected nothing (exit 5)", 0, 0, 1),
        ("pytest every test skipped", 3, 3, 1),
        ("pytest enough collected but too many skipped", 4, 2, 1),
        ("pytest at the floor of tests run", 4, 1, 0),
        ("pytest with no JUnit file", None, None, 1),
    ]
    for what, tests, nskip, want in pytest_cases:
        junit.unlink(missing_ok=True)
        if tests is not None:
            junit.write_text(f"<testsuites><testsuite tests='{tests}' skipped='{nskip}'/></testsuites>")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            got = check_pytest(junit, "s", json.loads(json.dumps(config)), platform="testos")
        failures += got != want
        say(got == want, f"{what}: status {got} (expected {want})")
        if got != want:
            print("     " + buf.getvalue().strip(), file=sys.stderr)
    bad_presets = presets_without_no_tests_error()
    failures += bool(bad_presets)
    say(not bad_presets, "every test preset fails when no test matches: " + (", ".join(bad_presets) or "yes"))
    say(failures == 0, f"test_counts selftest: {'ok' if failures == 0 else f'{failures} FAILED'}")
    return 0 if failures == 0 else 1


def say(good, line):
    """A self-test line: 'ok' lines on stdout, 'FAIL' lines on stderr (seen when check.sh hides stdout)."""
    print(("ok   " if good else "FAIL ") + line, file=sys.stdout if good else sys.stderr)


def main(argv):
    """Dispatches the subcommands in the module docstring; returns the exit status."""
    if argv[:1] == ["--selftest"]:
        return selftest()
    if len(argv) >= 1 and argv[0] == "ctest":
        return run_ctest(argv[1:], load_config())
    if len(argv) >= 2 and argv[0] == "catch2":
        return run_catch2(argv[1], argv[2:], load_config())
    if len(argv) >= 4 and argv[0] == "pytest" and argv[2] == "--suite":
        return check_pytest(argv[1], argv[3], load_config(), update="--update" in argv[4:])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
