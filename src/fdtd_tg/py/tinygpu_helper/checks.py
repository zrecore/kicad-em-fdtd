"""Is this Mac ready to run the TinyGPU back end? The helper's own checks (`python -m tinygpu_helper --check`,
run by `emfdtd --tinygpu-check` and the farm agent's doctor), the download that keeps tinygrad from
reinstalling TinyGPU.app (`--prefetch`), and the card's turn that `--setup` takes (docs/tinygpu.md).

Nothing here opens the card: the farm asks before jobs, and opening would boot its GSP, collide with a running
job on tinygrad's non-waiting lock, or let ensure_app() restart the TinyGPU server (docs/PLAN.md, "TinyGPU
back end", advisor change 5). Each check is a plain function whose inputs a test can replace.
"""

import contextlib
import importlib.metadata
import os
import pathlib
import re
import subprocess
import sys

from . import kernels as K
from . import overrides as O

# The tinygrad release the back end runs on (requirements.txt pins it by hash; 0.15.0 dropped TinyGPU).
TINYGRAD_PIN = "0.14.0"
# The TinyGPU.app build tinygrad 0.14.0 installs (APLRemotePCIDevice.ensure_app in its
# runtime/support/system.py):
# the commit names the zip in tinygrad's download cache; the SHA-256 is the zip's (docs/tinygpu.md, Setup).
APP_COMMIT = "c0d024f9ff0e1dc8fdf217f255da7101d91e8323"
APP_SHA256 = "0c47285e2232643210555cf30ce08289b9e55da261c300e0c82e8448a359a21f"
APP_URL = f"https://github.com/tinygrad/tinygpu_releases/raw/{APP_COMMIT}/TinyGPU.zip"
APP_ZIP = f"TinyGPU_{APP_COMMIT}.zip"
APP_PATH = pathlib.Path("/Applications/TinyGPU.app")
SETUP_FIX = "run scripts/tinygpu/setup.sh (docs/tinygpu.md, Setup)"
OVERRIDE_FIX = (
    "scripts/tinygpu/setup.sh --card UUID --override NAME=off "
    "(docs/tinygpu.md, Blackwell overrides, Boot overrides)"
)


def check(cid, ok, detail, fix=""):
    """One check's row: {"id", "ok", "detail", "fix"} (the fix only matters when it failed)."""
    return {"id": cid, "ok": bool(ok), "detail": detail, "fix": "" if ok else fix}


def check_python(version=None, executable=None):
    """This Python is 3.9 or newer (the helper's code needs nothing newer; setup makes a 3.12 venv)."""
    version = tuple(version or sys.version_info[:3])
    executable = executable or sys.executable
    name = f"{executable} (Python {'.'.join(map(str, version))})"
    return check("python", version >= (3, 9), name, "use a Python 3.9 or newer: " + SETUP_FIX)


def check_tinygrad(version_of=importlib.metadata.version):
    """tinygrad is installed in this Python at the pinned release (read from its metadata: importing it is not
    needed, and a folder named tinygrad in the working directory would shadow the package)."""
    try:
        found = version_of("tinygrad")
    except importlib.metadata.PackageNotFoundError:
        return check("tinygrad", False, "tinygrad is not installed in this Python", SETUP_FIX)
    ok = found == TINYGRAD_PIN
    return check(
        "tinygrad",
        ok,
        f"tinygrad {found}" + ("" if ok else f" (the back end needs {TINYGRAD_PIN})"),
        f"install tinygrad {TINYGRAD_PIN} by hash: {SETUP_FIX}",
    )


def check_app(app=APP_PATH):
    """TinyGPU.app is in /Applications (installed by hand: it has no stated license, so it is never
    shipped)."""
    return check(
        "app",
        pathlib.Path(app).is_dir(),
        str(app) if pathlib.Path(app).is_dir() else f"{app} is missing",
        "install TinyGPU.app by hand (docs/tinygpu.md, Setup step 1)",
    )


def driver_listing(run=subprocess.run):
    """The text of `systemextensionsctl list` ("" when the command is missing or fails)."""
    try:
        r = run(["systemextensionsctl", "list"], capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout or ""


def check_driver(listing):
    """TinyGPU's DriverKit extension is activated and enabled, from the text of `systemextensionsctl list`."""
    rows = [ln for ln in listing.splitlines() if "tinygpu" in ln.lower()]
    ok = any("[activated enabled]" in ln for ln in rows)
    best = next((ln for ln in rows if "[activated enabled]" in ln), rows[0] if rows else "")
    words = " ".join(p.strip() for p in best.split("\t") if p.strip() not in ("", "*"))
    if not rows:
        detail = "no TinyGPU driver extension is listed"
    elif ok:
        detail = "TinyGPU's driver extension: " + words
    else:
        detail = "TinyGPU's driver extension is not enabled: " + words
    return check(
        "driver",
        ok,
        detail,
        "System Settings > General > Login Items & Extensions > Driver Extensions: turn TinyGPU on",
    )


# The listings the driver_instances row reads, by full path (as overrides.SYSTEMEXTENSIONSCTL: the check must
# not depend on PATH), each with a short timeout: the real --check process must end within 30 s in its
# scenario, and driver_listing alone may take 30 (both listings took about 0.03 s on this M1, 2026-12-31).
PS = "/bin/ps"
IOREG = "/usr/sbin/ioreg"
INSTANCE_LISTING_TIMEOUT_S = 5
# An IOUserServer node line of `ioreg -r -d 1 -c IOUserServer` for one TinyGPU driver instance; the
# "IOUserServerName" property lines and the driver's IOUserService node do not match.
_SERVER_NODE = re.compile(r"\+-o IOUserServer\(" + re.escape(O.TINYGPU_SERVER_NAME) + r"-0x[0-9a-fA-F]+\)")


def _listing_text(cmd, run):
    """The stdout of `cmd` run through `run` (subprocess.run's signature), or None when the tool is missing,
    times out or exits nonzero (the caller then says "unavailable"). Never raises."""
    try:
        r = run(cmd, capture_output=True, text=True, timeout=INSTANCE_LISTING_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return (r.stdout or "") if r.returncode == 0 else None


def driver_instances(run=subprocess.run):
    """{"processes", "servers"}: how many TinyGPU driver extension processes are running (rows of `ps -ww -axo
    pid=,comm=` whose executable's file name is overrides.TINYGPU_DRIVER_ID, so TinyGPU.app or a grep for the
    id is not counted; -ww so no COLUMNS cuts the path) and how many of its IOUserServer objects are
    registered (`ioreg -w0 -r -d 1 -c IOUserServer` node lines named overrides.TINYGPU_SERVER_NAME-0x...).
    Each is None when its listing cannot be read. Reads macOS's process table and registry only."""
    procs = _listing_text([PS, "-ww", "-axo", "pid=,comm="], run)
    if procs is not None:
        cols = [ln.split(None, 1) for ln in procs.splitlines()]
        procs = sum(1 for c in cols if len(c) == 2 and os.path.basename(c[1].strip()) == O.TINYGPU_DRIVER_ID)
    servers = _listing_text([IOREG, "-w0", "-r", "-d", "1", "-c", "IOUserServer"], run)
    if servers is not None:
        servers = sum(1 for ln in servers.splitlines() if _SERVER_NODE.search(ln))
    return {"processes": procs, "servers": servers}


def check_driver_instances(found):
    """The driver_instances row from driver_instances()'s answer: always passes (information only, no
    threshold). TinyGPU's driver extension leaves one process per enclosure power-on, and none exits when the
    box is switched off; with 50 running, warm opens of an RTX 5070 Ti failed and passed after a reboot, but a
    morning with about 46 was clean, so the cause is not shown (this M1, 2026-12-31; docs/tinygpu.md, "Is it
    ready?"). The detail is kept short: the farm doctor lists the row's id."""
    procs, servers = found.get("processes"), found.get("servers")
    p = "unknown (ps unavailable)" if procs is None else procs
    s = "unknown (ioreg unavailable)" if servers is None else servers
    return check(
        "driver_instances",
        True,
        f"TinyGPU driver processes running: {p}; TinyGPU IOUserServer objects registered: {s} (information "
        "only, no threshold: a reboot clears them; 50 were seen while warm opens failed, cause not shown)",
    )


def downloads_dir():
    """tinygrad's own download cache (its helpers._ensure_downloads_dir), or None without tinygrad."""
    try:
        from tinygrad.helpers import _ensure_downloads_dir
    except Exception:  # noqa: BLE001 (no tinygrad, or one that moved it: the tinygrad check says so)
        return None
    return pathlib.Path(_ensure_downloads_dir())


def check_app_zip(downloads):
    """The TinyGPU.app zip is in tinygrad's download cache. Without it tinygrad's ensure_app() stops a running
    TinyGPU server (pkill) and reinstalls the app the first time a card is opened."""
    if downloads is None:
        return check("app_zip", False, "tinygrad's download cache is not known (no tinygrad)", SETUP_FIX)
    path = pathlib.Path(downloads) / APP_ZIP
    return check(
        "app_zip",
        path.is_file(),
        str(path) if path.is_file() else f"{path} is missing",
        "seed it: " + SETUP_FIX,
    )


def check_kernels(cache, cards=None):
    """Setup compiled this helper's kernels for every attached card (`cards`: the probe's rows; None or empty:
    every card recorded in the cache), each for its own recorded arch (cubins named by arch and by the kernel
    source's hash, so one cache holds sm_89 and sm_120 side by side, and a newer solver with other kernels
    needs setup again). Setup opened the card to read it, which also fetched its GSP firmware into tinygrad's
    cache."""
    try:
        records = K.read_records(cache)
        uuids = [c["uuid"] for c in cards] if cards else sorted(records["cards"])
        if not uuids:
            K.recorded_arch(cache)  # raises the message telling to run setup (and to adopt a legacy record)
        done = []
        for u in uuids:
            arch = K.recorded_arch(cache, u)
            K.load_cubins(cache, arch)
            done.append(f"{u}: {arch}")
    except (FileNotFoundError, OSError, ValueError) as e:
        return check("kernels", False, str(e), "compile them once: " + SETUP_FIX)
    return check("kernels", True, f"compiled in {cache} for " + ", ".join(done))


def _card_words(c):
    """One card for the card check's detail: uuid, PCI ids, root and enclosure."""
    where = c.get("root_name") or "an unknown root"
    box = f", enclosure {c['enclosure_name']}" if c.get("enclosure_name") else ""
    note = f" ({c['note']})" if c.get("note") else ""
    return f"{c['uuid']} (PCI {c['vendor']}:{c['device']} on {where}{box}){note}"


def check_card(probe, app_commit=APP_COMMIT):
    """Exactly one card answers the IOKit listing (`probe()`: the helper's own, which opens nothing), each
    listed by uuid, root and enclosure. More than one fails while TinyGPU.app is the single-device build this
    tinygrad pins (`app_commit`): its server opens the first card whatever is asked (B6); so does a uuid two
    attached cards share."""
    try:
        found = probe()
    except Exception as e:  # noqa: BLE001 (report it as the check's detail)
        found, err = [], f"{type(e).__name__}: {e}"
    else:
        err = ""
    detail = "; ".join(_card_words(c) for c in found) or err or "no card found"
    fix = "plug in the eGPU and switch it on; System Information > PCI must list it with a driver installed"
    ok = bool(found)
    if len(found) > 1 and app_commit == APP_COMMIT:
        ok, detail = False, f"{len(found)} TinyGPU cards attached: {detail}"
        fix = "only the first card can be used with this TinyGPU.app (it serves one card): unplug the others"
    elif any(c.get("duplicate") for c in found):
        ok, fix = (
            False,
            "two attached cards share a uuid: unplug all but one (docs/tinygpu.md, one card per Mac)",
        )
    return check("card", ok, detail, fix)


def check_overrides(cache, cards, files_bad=None):
    """The overrides (overrides.py: the Blackwell and the boot overrides) of every attached card, named with
    their state. Passes when all are off, or when the ones that are on can apply: a card they are for
    (overrides.arch_problems), in a combination the install accepts (refuse_bm_without_resident,
    refuse_page_resident_without_bm) and tinygrad 0.14.0's files (`files_bad`: the differing files; None:
    checked here)."""
    try:
        records = K.read_records(cache)["cards"]
        rows, problems = [], []
        for c in cards or []:
            flags = records.get(c["uuid"], {}).get("overrides")
            rows.append(f"{c['uuid']}: {O.describe(flags)}")
            if O.enabled(flags):
                problems.extend(f"{c['uuid']}: {w}" for w in O.arch_problems(O.enabled(flags), c["device"]))
                for refuse in (O.refuse_bm_without_resident, O.refuse_page_resident_without_bm):
                    try:
                        refuse(O.enabled(flags))
                    except O.OverrideError as e:
                        problems.append(f"{c['uuid']}: {e}")
                bad = O.check_files() if files_bad is None else files_bad
                problems.extend(f"tinygrad's {f} is not 0.14.0's" for f, _w, _g in bad)
    except (OSError, ValueError, O.OverrideError) as e:
        return check("overrides", False, str(e), "fix the card's overrides: " + OVERRIDE_FIX)
    detail = "; ".join(rows) or "no card attached"
    if problems:
        return check("overrides", False, detail + ": " + "; ".join(problems), OVERRIDE_FIX)
    return check("overrides", True, detail)


def check_bus_master(cache, cards):
    """For each attached GB20x card (overrides.is_blackwell_pci) whose record has gsp_resident_at_exit on,
    whether bus_master_off_at_exit is on too; None when there is no such card or the records cannot be read
    (the overrides row then fails on its own). The row always passes: it warns rather than refuses, because a
    failing row would make --tinygpu-check exit 1 and keep the card out of the farm, while the cost of the
    switch being off is IOMMU (DART) faults the M1 logs and ignores (about 2 a second after every close with
    the GSP resident and bus mastering on, an RTX 5070 Ti, 2026-12-30; docs/tinygpu.md, "Blackwell
    overrides"). The farm doctor relays its detail, which is kept short for the doctor's 400 characters."""
    try:
        records = K.read_records(cache)["cards"]
        resident = []
        for c in cards or []:
            flags = O.parse_flags(records.get(c["uuid"], {}).get("overrides"))
            if flags.get("gsp_resident_at_exit") and O.is_blackwell_pci(c.get("device")):
                resident.append((c["uuid"], bool(flags.get(O.BM_EXIT))))
    except (OSError, ValueError, O.OverrideError):
        return None
    if not resident:
        return None
    words = []
    for uuid, on in resident:
        if on:
            words.append(f"{uuid}: gsp_resident_at_exit with {O.BM_EXIT} on")
        else:
            words.append(
                f"WARNING {uuid}: gsp_resident_at_exit on with {O.BM_EXIT} off: about 2 DART faults a second "
                "after each close; turn it on after re-pinning older solvers (docs/tinygpu.md, Bus mastering "
                "off at close)"
            )
    return check("bus_master", True, "; ".join(words))


INTEL_FIX = (
    "scripts/tinygpu/intel-setup.sh --i-accept-the-risks configure --card UUID "
    "(docs/tinygpu.md, Intel Mac (experimental))"
)


def check_intel_mac(cache, cards, host=None):
    """On an Intel Mac only (overrides.is_intel_mac(host)), the row that says the TinyGPU path there is
    experimental and whether guard_card_access is on for each attached card; None elsewhere. Fails when it is
    off for an attached card: the helper refuses to open an Intel Mac card without it (overrides.
    require_guard_on_intel_mac), and without it a card that leaves the bus can freeze the Mac."""
    if not O.is_intel_mac(host):
        return None
    head = "Intel Mac: experimental TinyGPU path (not supported; docs/tinygpu.md, Intel Mac (experimental))"
    try:
        records = K.read_records(cache)["cards"]
    except (OSError, ValueError) as e:
        return check("intel_mac", False, f"{head}; guard_card_access required: unknown ({e})", INTEL_FIX)
    states = {
        c["uuid"]: bool((records.get(c["uuid"], {}).get("overrides") or {}).get("guard_card_access"))
        for c in cards or []
    }
    if not states:
        return check("intel_mac", True, f"{head}; guard_card_access required: no card attached")
    words = ", ".join(f"{'on' if on else 'off'} for {u}" for u, on in states.items())
    return check("intel_mac", all(states.values()), f"{head}; guard_card_access required: {words}", INTEL_FIX)


def run_checks(
    cache,
    probe,
    app=APP_PATH,
    listing=None,
    downloads=None,
    version_of=importlib.metadata.version,
    host=None,
    instances=driver_instances,
):
    """Every check in a fixed order: {"python": this interpreter, "checks": [rows]}, with the information-only
    driver_instances row right after the driver row, the bus_master row right after the overrides row when an
    attached GB20x card keeps its GSP resident, and the intel_mac row last on an Intel Mac (`host`: (system,
    machine), default this one). `listing` and `downloads` default to the real ones (asked only here, so a
    test passes its own); `instances()` is asked for the driver's counts (default the real driver_instances).
    The probe runs once."""
    tg = check_tinygrad(version_of)
    rows = [check_python(), tg, check_app(app)]
    rows.append(check_driver(driver_listing() if listing is None else listing))
    rows.append(check_driver_instances(instances()))
    rows.append(check_app_zip(downloads_dir() if downloads is None and tg["ok"] else downloads))
    try:
        cards, err = probe(), None
    except Exception as e:  # noqa: BLE001 (the card check reports it)
        cards, err = [], e
    rows.append(check_kernels(cache, cards))

    def listed():
        """The probe's answer again (or its error)."""
        if err is not None:
            raise err
        return cards

    rows.append(check_card(listed))
    rows.append(check_overrides(cache, cards, files_bad=None if tg["ok"] else []))
    bus_master = check_bus_master(cache, cards)
    if bus_master is not None:
        rows.append(bus_master)
    intel = check_intel_mac(cache, cards, host)
    if intel is not None:
        rows.append(intel)
    return {"python": sys.executable, "checks": rows}


def prefetch():
    """Puts the TinyGPU.app zip into tinygrad's download cache through tinygrad's own fetch, under the name
    its ensure_app() looks for and checked against the pinned SHA-256; returns the path. Raises what fetch
    raises (no network, a different file)."""
    from tinygrad.helpers import fetch

    return fetch(APP_URL, name=APP_ZIP, sha256=APP_SHA256)


def lock_path():
    """emfdtd's TinyGPU lock (src/fdtd_tg/helper_process.cpp, tinygpuLockPath): this user's temporary folder
    as macOS gives it (confstr _CS_DARWIN_USER_TEMP_DIR, 65537), whatever TMPDIR says, then the file name."""
    folder = ""
    if sys.platform == "darwin":
        with contextlib.suppress(OSError, ValueError):
            folder = os.confstr(65537) or ""
    folder = folder or os.environ.get("TMPDIR") or "/tmp/"
    return os.path.join(folder, "emfdtd_tinygpu.lock")


@contextlib.contextmanager
def card_turn(say=print, path=None):
    """Holds emfdtd's TinyGPU lock (waiting for a run that has it, and saying who) while the body opens the
    card: setup opens it outside any emfdtd, and tinygrad's own lock would fail a farm job at once."""
    import fcntl

    path = path or lock_path()
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            holder = os.pread(fd, 256, 0).decode("utf-8", "replace").strip() or "another run"
            say(f"waiting for the eGPU: {holder} has it ({path})")
            fcntl.flock(fd, fcntl.LOCK_EX)
        os.ftruncate(fd, 0)
        os.pwrite(fd, f"tinygpu_helper --setup pid {os.getpid()}".encode(), 0)
        yield path
    finally:
        os.close(fd)  # closing the file releases the flock
