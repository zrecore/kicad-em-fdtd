#!/usr/bin/env python3
"""A test run must not pass by running nothing, or fewer tests than it was asked for (docs/lessons.md 66).

Catch2: every Catch2 entry of a ctest run (tests_cpu, tests_gpu, tests_tinygpu; tests/CMakeLists.txt registers
them with fdtd_catch2_test, which also writes Catch2's XML report to <build>/test-counts/NAME.xml) must have
run exactly the test cases its filter lists (`BINARY FILTER --list-tests --reporter xml`, with the entry's own
environment), and its filter must list at least one. A comma in a filter is Catch2's "or": the filter
"Scenario: a, b" lists nothing and runs nothing, so 0 == 0 alone would pass (the trap of 2026-12-30). A case
that skipped is allowed only when scripts/test_counts.json names it for that entry, or when every case of an
entry with SKIP_RETURN_CODE 4 skipped (tg_card with no eGPU configured), which prints a SKIPPED line.

pytest: a suite's JUnit XML (`--junitxml`) must show at least one test run and at least the suite's floor in
scripts/test_counts.json collected. pytest itself exits 5 when it collects nothing, which check.sh already
treats as a failure; the floor catches a suite that quietly lost part of itself.

  test_counts.py ctest CTEST_ARGS...        clears the reports, runs ctest with these arguments, then checks
                                            every Catch2 entry it ran (ctest's status wins when it failed)
  test_counts.py catch2 BINARY FILTER...    one filter by hand: lists, runs with an XML report, compares
  test_counts.py pytest JUNIT --suite NAME [--update]   the floor check (--update raises the floor to now)
  test_counts.py --selftest                 planted mismatches against a fake Catch2 binary must fail
Exit status: 0 ok, 1 a count check failed, else the status of the ctest or Catch2 run that failed.
"""

import contextlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

HERE = pathlib.Path(__file__).resolve().parent
CONFIG = HERE / "test_counts.json"
ROOT = HERE.parent
CATCH2_BINARIES = ("tests_cpu", "tests_gpu", "tests_tinygpu")
REPORT_FLAG = "XML::out="
# Catch2 exits with 4 when every case it ran was skipped (tests/CMakeLists.txt, tg_card)
ALL_SKIPPED_STATUS = 4


def load_config(path=CONFIG):
    """The allowed skips and the pytest floors, as a dict (scripts/test_counts.json)."""
    return json.loads(pathlib.Path(path).read_text())


def is_catch2(command):
    """Whether a ctest command line runs one of our Catch2 binaries (by its file name, .exe stripped)."""
    name = pathlib.Path(command[0]).name
    if name.endswith(".exe"):
        name = name[:-4]
    return name in CATCH2_BINARIES


def split_command(command):
    """(binary, filter arguments, XML report path or None): the command without its --reporter pairs."""
    args, report, i = [], None, 1
    while i < len(command):
        if command[i] == "--reporter" and i + 1 < len(command):
            if command[i + 1].startswith(REPORT_FLAG):
                report = command[i + 1][len(REPORT_FLAG) :]
            i += 2
            continue
        args.append(command[i])
        i += 1
    return command[0], args, report


def listed_cases(binary, args, env, cwd):
    """The test case names `binary args --list-tests --reporter xml` lists (a list; raises RuntimeError when
    the listing fails or is not Catch2's XML)."""
    r = subprocess.run(
        [binary, *args, "--list-tests", "--reporter", "xml"],
        capture_output=True,
        text=True,
        env=env,
        cwd=cwd,
        timeout=600,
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
    """{case name: skipped?} from a Catch2 XML report, and the report's own case total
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


def compare(name, label, listed, ran, total, allowed, skip_status):
    """Judges one entry: (ok, message lines). `listed` the names the filter lists, `ran` {name: skipped?}
    from the report, `total` the report's case total, `allowed` {case: reason} that may skip, `skip_status`
    the entry's SKIP_RETURN_CODE or None."""
    head = f"test counts: {name} ({label})"
    if not listed:
        return False, [
            f"{head}: FAILED: the filter lists no test case (a comma in a filter is Catch2's 'or')"
        ]
    skipped = sorted(c for c, s in ran.items() if s)
    counts = f"{len(listed)} listed, {len(ran)} ran, {len(skipped)} skipped"
    missing = sorted(set(listed) - set(ran))
    extra = sorted(set(ran) - set(listed))
    bad = []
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


def check_entry(entry, config):
    """Checks one ctest entry ({name, command, environment, cwd, skip_status}): (ok, message lines)."""
    binary, args, report = split_command(entry["command"])
    label = f"{pathlib.Path(binary).name} {' '.join(args) or '(no filter)'}"
    if report is None:
        return False, [
            f"test counts: {entry['name']} ({label}): FAILED: no --reporter {REPORT_FLAG}... "
            "(register it with fdtd_catch2_test in tests/CMakeLists.txt)"
        ]
    env = dict(os.environ)
    env.update(entry.get("environment", {}))
    try:
        listed = listed_cases(binary, args, env, entry.get("cwd"))
        ran, total = report_cases(report)
    except RuntimeError as e:
        return False, [f"test counts: {entry['name']} ({label}): FAILED: {e}"]
    allowed = config.get("catch2_allowed_skips", {}).get(entry["name"], {})
    return compare(entry["name"], label, listed, ran, total, allowed, entry.get("skip_status"))


def ctest_entries(ctest_args):
    """The entries `ctest ARGS --show-only=json-v1` selects, as dicts for check_entry (Catch2 ones only), and
    the number of all entries; raises RuntimeError when ctest cannot list them."""
    r = subprocess.run(["ctest", *ctest_args, "--show-only=json-v1"], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ctest --show-only exited {r.returncode}: {r.stderr.strip()[-300:]}")
    tests = json.loads(r.stdout).get("tests", [])
    out = []
    for t in tests:
        cmd = t.get("command") or []
        if not cmd or not is_catch2(cmd):
            continue
        props = {p["name"]: p["value"] for p in t.get("properties", [])}
        if props.get("DISABLED"):
            continue
        env = dict(kv.split("=", 1) for kv in props.get("ENVIRONMENT", []) if "=" in kv)
        out.append(
            {
                "name": t["name"],
                "command": cmd,
                "environment": env,
                "cwd": props.get("WORKING_DIRECTORY"),
                "skip_status": props.get("SKIP_RETURN_CODE"),
            }
        )
    return out, len(tests)


def run_ctest(ctest_args, config):
    """Clears the selected entries' reports, runs ctest, checks every Catch2 entry; returns the exit
    status."""
    try:
        entries, n_all = ctest_entries(ctest_args)
    except RuntimeError as e:
        print(f"test counts: FAILED: {e}", file=sys.stderr)
        return 1
    if n_all == 0:
        print("test counts: FAILED: ctest selected no entry at all", file=sys.stderr)
        return 1
    for e in entries:  # a report from an earlier run must never be read as this run's
        report = split_command(e["command"])[2]
        if report:
            pathlib.Path(report).unlink(missing_ok=True)
    rc = subprocess.run(["ctest", *ctest_args]).returncode
    if rc != 0:
        return rc
    ok = True
    for e in entries:
        good, lines = check_entry(e, config)
        ok &= good
        print("\n".join(lines), file=sys.stdout if good else sys.stderr)
    if not entries:
        print("test counts: no Catch2 entry in this selection (scripts only)")
    return 0 if ok else 1


def run_catch2(binary, args, config):
    """Runs one Catch2 filter by hand with an XML report in build/test-counts/by-hand.xml and checks it."""
    report = ROOT / "build" / "test-counts" / "by-hand.xml"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.unlink(missing_ok=True)
    cmd = [binary, *args, "--reporter", "console", "--reporter", REPORT_FLAG + str(report)]
    rc = subprocess.run(cmd).returncode
    entry = {"name": "by hand", "command": cmd, "environment": {}, "cwd": None, "skip_status": None}
    good, lines = check_entry(entry, config)
    print("\n".join(lines), file=sys.stdout if good else sys.stderr)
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


def check_pytest(path, suite, config, update=False, config_path=CONFIG):
    """The floor check of one pytest suite; prints its line, returns 0 or 1. --update raises the floor."""
    try:
        collected, skipped = junit_counts(path)
    except RuntimeError as e:
        print(f"test counts: pytest {suite}: FAILED: {e}", file=sys.stderr)
        return 1
    floors = config.setdefault("pytest_floors", {})
    floor = floors.get(suite)
    if floor is None:
        print(f"test counts: pytest {suite}: FAILED: no floor in scripts/test_counts.json", file=sys.stderr)
        return 1
    ran = collected - skipped
    line = f"test counts: pytest {suite}: {collected} collected, {skipped} skipped, floor {floor}"
    if collected == 0 or ran <= 0:
        print(f"{line}: FAILED: no test ran", file=sys.stderr)
        return 1
    if collected < floor:
        print(
            f"{line}: FAILED: {floor - collected} fewer than the floor (a test file not collected? "
            "if tests were removed on purpose, lower the floor in the same change)",
            file=sys.stderr,
        )
        return 1
    if update and collected > floor:
        floors[suite] = collected
        pathlib.Path(config_path).write_text(json.dumps(config, indent=1) + "\n")
        print(f"{line}: floor raised to {collected}")
    elif collected > floor:
        print(f"{line}: ok (above the floor: `--update` raises it)")
    else:
        print(f"{line}: ok")
    return 0


FAKE_CATCH2 = r"""
import os, sys
cases = [c for c in os.environ.get("FAKE_LIST", "").split("|") if c]
ran = [c for c in os.environ.get("FAKE_RAN", "").split("|") if c]
skip = [c for c in os.environ.get("FAKE_SKIP", "").split("|") if c]
if "--list-tests" in sys.argv:
    print("<?xml version='1.0'?><MatchingTests>" + "".join(
        f"<TestCase><Name>{c}</Name></TestCase>" for c in cases) + "</MatchingTests>")
    sys.exit(0)
out = next(a.split("=", 1)[1] for a in sys.argv if a.startswith("XML::out="))
if os.environ.get("FAKE_NO_REPORT"):
    sys.exit(0)
body = "".join(f"<TestCase name='{c}'><OverallResult success='true' skips='{int(c in skip)}'/></TestCase>"
               for c in ran)
n_skip = sum(c in skip for c in ran)
with open(out, "w") as f:
    f.write(f"<Catch2TestRun>{body}<OverallResultsCases successes='{len(ran) - n_skip}' failures='0' "
            f"expectedFailures='0' skips='{n_skip}'/></Catch2TestRun>")
sys.exit(4 if ran and n_skip == len(ran) else (2 if not ran else 0))
"""


def presets_without_no_tests_error(path=ROOT / "CMakePresets.json"):
    """The test presets that do not set "noTestsAction": "error": ctest exits 0 with "No tests were found!!!"
    when a label matches nothing (a typo, a label that left the build), so without it such a run passes."""
    presets = json.loads(pathlib.Path(path).read_text()).get("testPresets", [])
    bad = [p["name"] for p in presets if p.get("execution", {}).get("noTestsAction") != "error"]
    return bad if presets else ["(no test preset at all)"]


def selftest():
    """Planted mismatches against a fake Catch2 binary and fake JUnit files: each must give the expected
    verdict; and every test preset in CMakePresets.json must fail a ctest run that matches no test. Scratch
    files in build/test-counts-selftest (made fresh). Returns 0 when every case agrees."""
    work = ROOT / "build" / "test-counts-selftest"
    shutil.rmtree(work, ignore_errors=True)  # this function's own folder, made fresh each run
    work.mkdir(parents=True)
    fake = work / "tests_cpu"  # named like a real binary, so is_catch2 accepts it
    fake.write_text(f"#!{sys.executable}\n{FAKE_CATCH2}")
    fake.chmod(0o755)
    report = work / "fake.xml"
    cmd = [str(fake), "~[slow]", "--reporter", "console", "--reporter", REPORT_FLAG + str(report)]
    config = {"catch2_allowed_skips": {"fake": {"C": "allowed in the self-test"}}, "pytest_floors": {"s": 3}}
    abc = "A|B|C"
    catch2_cases = [  # (what, environment, skip status, expected verdict)
        ("all listed cases ran", {"FAKE_LIST": abc, "FAKE_RAN": abc}, None, True),
        ("the filter lists nothing (the comma trap)", {"FAKE_LIST": "", "FAKE_RAN": ""}, None, False),
        ("fewer cases ran than listed", {"FAKE_LIST": abc, "FAKE_RAN": "A|B"}, None, False),
        ("a case ran that is not listed", {"FAKE_LIST": "A|B", "FAKE_RAN": abc}, None, False),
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
        full_env = {**os.environ, **env}
        subprocess.run(cmd, env=full_env, capture_output=True)
        entry = {"name": "fake", "command": cmd, "environment": env, "cwd": None, "skip_status": skip_status}
        got, lines = check_entry(entry, config)
        failures += got != want
        say(
            got == want,
            f"catch2: {what}: {'pass' if got else 'fail'} (expected {'pass' if want else 'fail'}): "
            + lines[0],
        )
    junit = work / "junit.xml"
    pytest_cases = [  # (what, tests, skipped, expected status)
        ("pytest collected nothing (exit 5)", 0, 0, 1),
        ("pytest every test skipped", 3, 3, 1),
        ("pytest below the floor", 2, 0, 1),
        ("pytest at the floor", 3, 1, 0),
    ]
    pytest_cases.append(("pytest with no JUnit file", None, None, 1))
    for what, tests, skipped, want in pytest_cases:
        junit.unlink(missing_ok=True)
        if tests is not None:
            junit.write_text(f"<testsuites><testsuite tests='{tests}' skipped='{skipped}'/></testsuites>")
        buf = io.StringIO()  # the check's own line is shown only when its verdict is not the expected one
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            got = check_pytest(junit, "s", json.loads(json.dumps(config)))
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
