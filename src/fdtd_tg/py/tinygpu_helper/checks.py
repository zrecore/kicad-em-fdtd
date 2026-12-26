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
import subprocess
import sys

from . import kernels as K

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


def check_kernels(cache):
    """Setup compiled this helper's kernels for the card it recorded (cubins named by the kernel source's
    hash,
    so a newer solver with other kernels needs setup again). Setup opened the card to read it, which also
    fetched its GSP firmware into tinygrad's cache."""
    try:
        arch = K.recorded_arch(cache)
        K.load_cubins(cache, arch)
    except (FileNotFoundError, OSError, ValueError) as e:
        return check("kernels", False, str(e), "compile them once: " + SETUP_FIX)
    return check("kernels", True, f"compiled for {arch} in {cache}")


def check_card(probe):
    """A card answers the IOKit scan (`probe()`: the helper's own, which opens nothing)."""
    try:
        found = probe()
    except Exception as e:  # noqa: BLE001 (report it as the check's detail)
        found, err = [], f"{type(e).__name__}: {e}"
    else:
        err = ""
    detail = ", ".join(f"PCI {c['vendor']}:{c['device']}" for c in found) or err or "no card found"
    return check(
        "card",
        bool(found),
        detail,
        "plug in the eGPU and switch it on; System Information > PCI must list it with a driver installed",
    )


def run_checks(
    cache, probe, app=APP_PATH, listing=None, downloads=None, version_of=importlib.metadata.version
):
    """Every check in a fixed order: {"python": this interpreter, "checks": [rows]}. `listing` and `downloads`
    default to the real ones (asked only here, so a test passes its own)."""
    tg = check_tinygrad(version_of)
    rows = [check_python(), tg, check_app(app)]
    rows.append(check_driver(driver_listing() if listing is None else listing))
    rows.append(check_app_zip(downloads_dir() if downloads is None and tg["ok"] else downloads))
    rows.append(check_kernels(cache))
    rows.append(check_card(probe))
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
