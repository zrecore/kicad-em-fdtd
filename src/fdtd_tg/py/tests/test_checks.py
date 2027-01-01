"""Step definitions for features/checks.feature: the helper's readiness checks (tinygpu_helper.checks), each
fed fake inputs, plus one real `--check` process and the card turn setup takes."""

import importlib.metadata
import json
import os
import pathlib
import subprocess
import sys
import threading
import time

import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from tinygpu_helper import checks as C
from tinygpu_helper import kernels as K

scenarios("features/checks.feature")

ENABLED = (
    "1 extension(s)\n--- com.apple.system_extension.driver_extension\n"
    "enabled\tactive\tteamID\tbundleID (version)\tname\t[state]\n"
    "*\t*\t9YG3G8543N\torg.tinygrad.tinygpu.driver2 (1.0.0/3)\torg.tinygrad.tinygpu.driver2"
    "\t[activated enabled]\n"
)
# One attached card as the probe lists it (synthetic uuid and enclosure).
CARD = {
    "uuid": "746710de28031234",
    "vendor": "10de",
    "device": "2803",
    "root_name": "Slot-2",
    "enclosure_name": "Box",
    "note": "",
}
WAITING = ENABLED.replace("[activated enabled]", "[activated waiting for user]")


@pytest.fixture
def mac(tmp_path):
    """A fake Mac where everything is in place: the inputs run_checks takes, each replaceable by a step."""
    app = tmp_path / "Applications" / "TinyGPU.app"
    app.mkdir(parents=True)
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    (downloads / C.APP_ZIP).write_bytes(b"zip")
    cache = tmp_path / "cache"
    cache.mkdir()
    K.update_card_record(cache, CARD["uuid"], {"arch": "sm_89"})
    src = K.source()
    for name in K.KERNELS:
        K.cubin_path(cache, name, "sm_89", src).write_bytes(b"cubin")
    return {
        "app": app,
        "downloads": downloads,
        "cache": cache,
        "listing": ENABLED,
        "version": "0.14.0",
        "cards": [dict(CARD)],
        "instances": {"processes": 1, "servers": 1},
    }


@given(
    "a Mac with tinygrad 0.14.0, TinyGPU.app, its driver enabled, the app zip cached, the kernels compiled "
    "and a card attached"
)
def _g_mac(mac):
    """The fake Mac as built by the fixture."""


@given("tinygrad 0.15.0 is installed instead")
def _g_tg015(mac):
    """Another tinygrad release in the helper's Python."""
    mac["version"] = "0.15.0"


@given("tinygrad is not installed")
def _g_no_tg(mac):
    """No tinygrad at all."""
    mac["version"] = None


@given("TinyGPU.app is not in Applications")
def _g_no_app(mac):
    """The app folder is gone."""
    mac["app"].rmdir()


@given("the driver extension waits for the user")
def _g_waiting(mac):
    """Installed but not yet approved in System Settings."""
    mac["listing"] = WAITING


@given("the app zip is not in tinygrad's cache")
def _g_no_zip(mac):
    """tinygrad's download cache lacks the zip (ensure_app would pkill the server and reinstall)."""
    (mac["downloads"] / C.APP_ZIP).unlink()


@given("the kernels were compiled for an older source")
def _g_old_cubins(mac):
    """The cubins carry another source's hash: the current source's names are missing."""
    for p in mac["cache"].glob("*.cubin"):
        p.rename(p.with_name(p.name.replace("sm_89_", "sm_89_old")))


@given("a second TinyGPU card is attached")
def _g_second(mac):
    """Another card (set up too, so only the card check can fail)."""
    other = dict(CARD, uuid="746710de2c055678", device="2c05")
    K.update_card_record(mac["cache"], other["uuid"], {"arch": "sm_89"})
    mac["cards"].append(other)


@given("the card has an override on but is not GB20x")
def _g_override_ada(mac):
    """gsp_fw_570_190 on for the AD106 card."""
    K.update_card_record(mac["cache"], CARD["uuid"], {"overrides": {"gsp_fw_570_190": True}})


@given("the cache holds a single record of the old kind")
def _g_legacy(mac):
    """devices.json as setup wrote it before per-card records."""
    (mac["cache"] / K.DEVICE_RECORD).write_text(
        json.dumps({"arch": "sm_89", "name": "NVIDIA AD106 (TinyGPU)"})
    )


@given("no card answers the scan")
def _g_no_card(mac):
    """The IOKit scan finds nothing."""
    mac["cards"] = []


@when("the helper's checks run")
def _w_run(mac):
    """run_checks with the fake inputs."""

    def version_of(name):
        """The fake metadata lookup."""
        if mac["version"] is None:
            raise importlib.metadata.PackageNotFoundError(name)
        return mac["version"]

    mac["report"] = C.run_checks(
        mac["cache"],
        lambda: mac["cards"],
        app=mac["app"],
        listing=mac["listing"],
        downloads=mac["downloads"],
        version_of=version_of,
        instances=lambda: mac["instances"],
    )


@then(
    "the checks are python, tinygrad, app, driver, driver_instances, app_zip, kernels, card and overrides in "
    "that order"
)
def _t_order(mac):
    """The fixed order the doctor and emfdtd print."""
    ids = [c["id"] for c in mac["report"]["checks"]]
    want = ["python", "tinygrad", "app", "driver", "driver_instances", "app_zip", "kernels", "card"]
    want.append("overrides")
    assert ids == want, ids


@then(parsers.parse('its detail says "{text}"'))
def _t_detail(mac, text):
    """The failing row's detail names it."""
    row = next(c for c in mac["report"]["checks"] if not c["ok"])
    assert text in row["detail"], row


@then("the overrides check passes and names gsp_fw_570_190 off and gsp_resident_at_exit off")
def _t_overrides_row(mac):
    """Every switch named with its state."""
    row = next(c for c in mac["report"]["checks"] if c["id"] == "overrides")
    assert (
        row["ok"] and "gsp_fw_570_190 off" in row["detail"] and "gsp_resident_at_exit off" in row["detail"]
    ), row


BOOT_SWITCHES = {"sysmem_flush_page": True, "pcie_link_pin": True, "refuse_warm_open": True}


@when(
    "the attached Ada card has sysmem_flush_page, pcie_link_pin and refuse_warm_open on and tinygrad's files "
    "are 0.14.0's"
)
def _w_boot_switches(mac):
    """The three boot switches recorded for the AD106 card; the overrides check with no differing file."""
    K.update_card_record(mac["cache"], CARD["uuid"], {"overrides": dict(BOOT_SWITCHES)})
    mac["row"] = C.check_overrides(mac["cache"], mac["cards"], files_bad=[])


@then("the overrides check passes and names sysmem_flush_page on, pcie_link_pin on and refuse_warm_open on")
def _t_boot_row(mac):
    """Passes, each switch named on."""
    row = mac["row"]
    assert row["ok"], row
    for name in BOOT_SWITCHES:
        assert f"{name} on" in row["detail"], row


@then("the same switches on a Blackwell card fail the overrides check naming sysmem_flush_page and GB20x")
def _t_boot_row_blackwell(mac):
    """GB20x flushes through other registers: the flush page cannot apply there."""
    other = dict(CARD, uuid="746710de2c055678", device="2c05")
    K.update_card_record(mac["cache"], other["uuid"], {"arch": "sm_120", "overrides": dict(BOOT_SWITCHES)})
    row = C.check_overrides(mac["cache"], [other], files_bad=[])
    assert not row["ok"] and "sysmem_flush_page" in row["detail"] and "GB20x" in row["detail"], row
    assert "--override NAME=off" in row["fix"], row


@then("every check passes")
def _t_all_pass(mac):
    """No failing row."""
    assert all(c["ok"] for c in mac["report"]["checks"]), mac["report"]


@then(parsers.parse('only the check "{cid}" fails'))
def _t_only(mac, cid):
    """Exactly one row failed, the named one."""
    failed = [c["id"] for c in mac["report"]["checks"] if not c["ok"]]
    assert failed == [cid], mac["report"]


@then(parsers.parse('its fix says "{text}"'))
def _t_fix(mac, text):
    """The failing row's fix names what to do."""
    row = next(c for c in mac["report"]["checks"] if not c["ok"])
    assert text in row["fix"], row


@when(
    parsers.parse('"python -m tinygpu_helper --check" runs on this test\'s Python with an empty kernel cache')
)
def _w_process(mac, tmp_path):
    """The real command line, in a folder of its own, on a Python that has no tinygrad (CI's)."""
    empty = tmp_path / "empty-cache"
    empty.mkdir()
    env = dict(os.environ, PYTHONPATH=str(pathlib.Path(C.__file__).resolve().parent.parent))
    t0 = time.monotonic()
    mac["proc"] = subprocess.run(
        [sys.executable, "-m", "tinygpu_helper", "--check", "--cache", str(empty)],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(tmp_path),
        env=env,
    )
    mac["took"] = time.monotonic() - t0


@then("it exits 0 within 30 seconds with one JSON line")
def _t_process(mac):
    """Exit 0, quick, and its stdout is one JSON document on one line."""
    p = mac["proc"]
    assert p.returncode == 0 and mac["took"] < 30, (p.returncode, mac["took"], p.stderr)
    lines = p.stdout.strip().splitlines()
    assert len(lines) == 1, p.stdout
    mac["report"] = json.loads(lines[0])


@then("the tinygrad and kernels checks fail, each with a fix")
def _t_process_rows(mac):
    """Without tinygrad and setup those two cannot pass, and each says what to do (the card check reads
    macOS's
    own listings, so it passes when a card happens to be attached)."""
    rows = {c["id"]: c for c in mac["report"]["checks"]}
    try:
        importlib.metadata.version("tinygrad")
        must_fail = ("kernels",)
    except importlib.metadata.PackageNotFoundError:
        must_fail = ("tinygrad", "kernels")
    for cid in must_fail:
        assert not rows[cid]["ok"] and rows[cid]["fix"], rows[cid]


@then("the driver_instances check passes")
def _t_process_instances(mac):
    """The real process's row passes whatever this machine's ps and ioreg say (it reads them, read-only, and
    says "unavailable" where one cannot be read)."""
    row = next(c for c in mac["report"]["checks"] if c["id"] == "driver_instances")
    assert row["ok"] and "driver processes running:" in row["detail"], row


@given(parsers.parse('emfdtd\'s TinyGPU lock file held by "{holder}"'))
def _g_held(mac, tmp_path, holder):
    """A lock file in this test's folder, held by an open file of this process (as emfdtd holds it)."""
    import fcntl

    path = tmp_path / "emfdtd_tinygpu.lock"
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX)
    os.pwrite(fd, holder.encode(), 0)
    mac["lock"], mac["holder_fd"] = path, fd


@when("the card turn is asked for")
def _w_turn(mac):
    """card_turn in a thread (its own open file, so it waits like another process would)."""
    mac["said"], mac["got"], mac["release"] = [], threading.Event(), threading.Event()

    def take():
        """Takes the turn, reports it, holds it until released."""
        with C.card_turn(mac["said"].append, path=str(mac["lock"])):
            mac["got"].set()
            mac["release"].wait(10)

    mac["thread"] = threading.Thread(target=take, daemon=True)
    mac["thread"].start()


@then(parsers.parse('it has not got the turn after 0.5 seconds and has said "{text}"'))
def _t_waits(mac, text):
    """Still waiting, and it named the holder."""
    assert not mac["got"].wait(0.5)
    assert any(text in s for s in mac["said"]), mac["said"]


@when("the holder lets go")
def _w_release(mac):
    """The holder closes its file (which releases the flock)."""
    os.close(mac["holder_fd"])


@then("it gets the turn within 2 seconds and writes its own pid into the lock file")
def _t_got(mac):
    """The waiter got it and says so in the file, as emfdtd does."""
    assert mac["got"].wait(2)
    assert f"pid {os.getpid()}" in mac["lock"].read_text()
    mac["release"].set()
    mac["thread"].join(5)


INTEL = ("Darwin", "x86_64")


def _run_as(mac, host):
    """run_checks with the fake inputs as on the Mac `host` ((system, machine))."""
    mac["report"] = C.run_checks(
        mac["cache"],
        lambda: mac["cards"],
        app=mac["app"],
        listing=mac["listing"],
        downloads=mac["downloads"],
        version_of=lambda name: mac["version"],
        host=host,
        instances=lambda: mac["instances"],
    )


@when("the helper's checks run as on an Intel Mac")
def _w_run_intel(mac):
    """The same checks, the host an Intel Mac."""
    _run_as(mac, INTEL)


@when("the card's guard_card_access is on and the helper's checks run as on an Intel Mac")
def _w_guard_on(mac):
    """guard_card_access recorded on for the attached card, then the checks as on an Intel Mac."""
    K.update_card_record(mac["cache"], CARD["uuid"], {"overrides": {"guard_card_access": True}})
    _run_as(mac, INTEL)


@then(parsers.parse('the last check is "{cid}", {state}, saying "{a}" and "{b}"'))
def _t_last_row(mac, cid, state, a, b):
    """The row, its result and its detail."""
    row = mac["report"]["checks"][-1]
    assert row["id"] == cid and row["ok"] is (state == "passing"), row
    assert a in row["detail"] and b in row["detail"], row


@then("on Apple silicon there is no intel_mac check")
def _t_no_intel_row(mac):
    """The row exists only on an Intel Mac."""
    _run_as(mac, ("Darwin", "arm64"))
    assert "intel_mac" not in [c["id"] for c in mac["report"]["checks"]]


# A Blackwell card as the probe lists it (synthetic uuid, as CARD's).
BLACKWELL = dict(CARD, uuid="746710de2c051234", device="2c05")
BLACKWELL_STATES = {
    "with gsp_resident_at_exit and bus_master_off_at_exit on": {
        "gsp_resident_at_exit": True,
        "bus_master_off_at_exit": True,
    },
    "with gsp_resident_at_exit on and bus_master_off_at_exit off": {
        "gsp_resident_at_exit": True,
        "bus_master_off_at_exit": False,
    },
    "with no override on": {},
}


@when(parsers.parse("the attached card is a Blackwell card {state}"))
def _w_blackwell(mac, monkeypatch, state):
    """The attached card replaced by a GB203 (sm_120 cubins compiled, its record with the named switches),
    the tinygrad files taken as 0.14.0's (the suite's Python has no tinygrad), then the checks on Apple
    silicon."""
    K.update_card_record(
        mac["cache"], BLACKWELL["uuid"], {"arch": "sm_120", "overrides": BLACKWELL_STATES[state]}
    )
    src = K.source()
    for name in K.KERNELS:
        K.cubin_path(mac["cache"], name, "sm_120", src).write_bytes(b"cubin")
    mac["cards"] = [dict(BLACKWELL)]
    monkeypatch.setattr(C.O, "check_files", lambda *a, **k: [])
    _run_as(mac, ("Darwin", "arm64"))


@then(parsers.parse("the overrides check passes and names bus_master_off_at_exit {state}"))
def _t_overrides_names_bm(mac, state):
    """The overrides row (what --tinygpu-check prints) names the switch with its state."""
    row = next(c for c in mac["report"]["checks"] if c["id"] == "overrides")
    assert row["ok"] and f"bus_master_off_at_exit {state}" in row["detail"], row


@then(parsers.parse('the check "{cid}" passes, right after the overrides check, saying "{a}" and "{b}"'))
def _t_row_after_overrides(mac, cid, a, b):
    """The row passes, sits right after the overrides row, and its detail says both texts."""
    ids = [c["id"] for c in mac["report"]["checks"]]
    assert cid in ids and ids.index(cid) == ids.index("overrides") + 1, ids
    row = mac["report"]["checks"][ids.index(cid)]
    assert row["ok"] and a in row["detail"] and b in row["detail"], row


@then("there is no bus_master check")
def _t_no_bm_row(mac):
    """The row exists only for a GB20x card whose record keeps its GSP resident."""
    assert "bus_master" not in [c["id"] for c in mac["report"]["checks"]], mac["report"]


@when(
    parsers.parse(
        "the helper's checks run with {processes:d} TinyGPU driver processes running and {servers:d} TinyGPU "
        "servers registered"
    )
)
def _w_run_instances(mac, processes, servers):
    """The checks with the driver's counts replaced (as on Apple silicon)."""
    mac["instances"] = {"processes": processes, "servers": servers}
    _run_as(mac, ("Darwin", "arm64"))


@then(parsers.parse('the check "{cid}" passes, right after the driver check, saying "{a}" and "{b}"'))
def _t_row_after_driver(mac, cid, a, b):
    """The row passes, sits right after the driver row, and its detail says both texts."""
    ids = [c["id"] for c in mac["report"]["checks"]]
    assert cid in ids and ids.index(cid) == ids.index("driver") + 1, ids
    row = mac["report"]["checks"][ids.index(cid)]
    assert row["ok"] and a in row["detail"] and b in row["detail"], row


# Listings written from the tools' own output formats (ps -o pid=,comm= prints the executable's full path;
# ioreg prints one "+-o Name(...)  <class ...>" node line per object, then its properties), with synthetic
# folder and registry ids, and the driver's bundle id and server name as macOS lists them (not taken from
# the code under test).
DEXT = "/Library/SystemExtensions/00000000-0000-0000-0000-000000000001/org.tinygrad.tinygpu.driver2.dext"
PS_LISTING = (
    "    1 /sbin/launchd\n"
    f"  101 {DEXT}/org.tinygrad.tinygpu.driver2\n"
    f"  102 {DEXT}/org.tinygrad.tinygpu.driver2\n"
    "  103 /Applications/TinyGPU.app/Contents/MacOS/TinyGPU\n"
    "  104 grep org.tinygrad.tinygpu.driver2\n"
    f"  105 /usr/bin/codesign -dvvv {DEXT}\n"
)
IOREG_LISTING = (
    "+-o IOUserServer(com.example.other.Driver-0x100000a01)  "
    "<class IOUserServer, id 0x100000a02, registered>\n"
    "    {\n"
    '      "IOUserServerName" = "com.example.other.Driver"\n'
    "    }\n"
    "+-o IOUserServer(org.tinygrad.tinygpu.Driver-0x100000b01)  "
    "<class IOUserServer, id 0x100000b02, registered>\n"
    "    {\n"
    '      "IOUserServerName" = "org.tinygrad.tinygpu.Driver"\n'
    "    }\n"
    "+-o IOUserServer(org.tinygrad.tinygpu.Driver-0x100000c01)  "
    "<class IOUserServer, id 0x100000c02, registered>\n"
    "    {\n"
    '      "IOUserServerName" = "org.tinygrad.tinygpu.Driver"\n'
    "    }\n"
    "| +-o tinygpu  <class IOUserService, id 0x100000b01, registered, matched, active>\n"
)


class FakeRun:
    """A stand-in for subprocess.run that answers ps and ioreg, keyed by the tool's file name: a str is its
    stdout (exit 0), an int its exit status (no output), an exception instance is raised. Records every
    command and keyword arguments it was asked."""

    def __init__(self):
        """Both tools answer with their listing (PS_LISTING, IOREG_LISTING) until a step changes one."""
        self.answers = {"ps": PS_LISTING, "ioreg": IOREG_LISTING}
        self.asked = []

    def __call__(self, cmd, **kwargs):
        """One command: its answer as a CompletedProcess, or the set exception raised."""
        self.asked.append((list(cmd), kwargs))
        answer = self.answers[os.path.basename(cmd[0])]
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, int):
            return subprocess.CompletedProcess(cmd, answer, stdout="", stderr="failed")
        return subprocess.CompletedProcess(cmd, 0, stdout=answer, stderr="")


@given("ps lists two TinyGPU driver processes, TinyGPU.app and a grep for the driver's bundle id")
def _g_ps_listing(mac):
    """The fake ps answers with PS_LISTING."""
    mac.setdefault("run", FakeRun()).answers["ps"] = PS_LISTING


@given(
    "ioreg lists two TinyGPU servers, their server-name properties, a TinyGPU service and another driver's "
    "server"
)
def _g_ioreg_listing(mac):
    """The fake ioreg answers with IOREG_LISTING."""
    mac.setdefault("run", FakeRun()).answers["ioreg"] = IOREG_LISTING


# How each named listing problem fails, as subprocess.run would: a missing tool raises FileNotFoundError, a
# slow one TimeoutExpired, a failed one returns its exit status.
LISTING_PROBLEMS = {
    "ps is missing": {"ps": FileNotFoundError("/bin/ps")},
    "ps exits 1": {"ps": 1},
    "ioreg times out": {"ioreg": subprocess.TimeoutExpired("/usr/sbin/ioreg", 5)},
    "ioreg is missing and ps times out": {
        "ioreg": FileNotFoundError("/usr/sbin/ioreg"),
        "ps": subprocess.TimeoutExpired("/bin/ps", 5),
    },
}


@given(parsers.re("(?P<problem>" + "|".join(LISTING_PROBLEMS) + ")"))
def _g_listing_problem(mac, problem):
    """The fake tools fail as the scenario names (LISTING_PROBLEMS)."""
    mac.setdefault("run", FakeRun()).answers.update(LISTING_PROBLEMS[problem])


@when("the driver instances are counted")
def _w_count(mac):
    """driver_instances with the fake tools, then the row from its answer."""
    mac["found"] = C.driver_instances(run=mac.setdefault("run", FakeRun()))
    mac["row"] = C.check_driver_instances(mac["found"])


@then(parsers.parse("{processes:d} driver processes and {servers:d} servers are counted"))
def _t_counted(mac, processes, servers):
    """The counts, each tool asked by full path with a short timeout, and ps with -ww so no COLUMNS cuts a
    path."""
    assert mac["found"] == {"processes": processes, "servers": servers}, mac["found"]
    for cmd, kwargs in mac["run"].asked:
        assert os.path.isabs(cmd[0]) and 0 < kwargs["timeout"] <= 10, (cmd, kwargs)
    assert "-ww" in next(cmd for cmd, _ in mac["run"].asked if os.path.basename(cmd[0]) == "ps")


@then(parsers.parse('the driver_instances row passes saying "{a}" and "{b}"'))
def _t_instances_row(mac, a, b):
    """The row passes and its detail says both texts."""
    row = mac["row"]
    assert row["id"] == "driver_instances" and row["ok"], row
    assert a in row["detail"] and b in row["detail"], row
