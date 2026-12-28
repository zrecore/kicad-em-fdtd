"""Step definitions for features/intel_setup.feature: scripts/tinygpu/intel-setup.sh run against stand-ins
(shell scripts first on PATH that record every call), a synthetic driver source, synthetic patches and a
synthetic manifest; the first scenario reads the repository's own patches and provenance.json. No card, no
driver, no install."""

import difflib
import hashlib
import json
import pathlib
import subprocess
import sys

import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from tinygpu_helper import kernels as K

from support import PKG_ROOT

scenarios("features/intel_setup.feature")

REPO = PKG_ROOT.parent.parent.parent
SCRIPT = REPO / "scripts" / "tinygpu" / "intel-setup.sh"
INTEL = REPO / "scripts" / "tinygpu" / "intel"
FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures"
APP_ZIP = "TinyGPU_c0d024f9ff0e1dc8fdf217f255da7101d91e8323.zip"
# Commands the script must never run: building, installing, approving, changing SIP or boot security
FORBIDDEN = ("xcodebuild", "sudo", "nvram", "spctl", "kmutil", "bputil", "installer")
APP_CD, DEXT_CD = "a" * 40, "d" * 40

# One stand-in: logs its name and arguments, then answers from the files in its folder.
FAKE = r"""#!/bin/sh
F=$(dirname "$0")
echo "$(basename "$0") $*" >> "$F/calls.log"
case "$(basename "$0")" in
uname) [ "$1" = -s ] && cat "$F/uname_s" || cat "$F/uname_m" ;;
sysctl) [ -f "$F/sysctl_arm64" ] && cat "$F/sysctl_arm64" || exit 1 ;;
csrutil) cat "$F/csrutil_status" ;;
codesign)
  for last; do :; done
  while read -r sub hash; do
    case "$last" in *"$sub"*) echo "Executable=$last"; echo "CDHash=$hash"; exit 0 ;; esac
  done < "$F/cdhash.txt"
  echo "$last: code object is not signed at all" >&2; exit 1 ;;
systemextensionsctl) cat "$F/sext.txt" 2>/dev/null ;;
ioreg) cat "$F/ioreg.plist" ;;
system_profiler) cat "$F/tb.json" ;;
*) exit 1 ;;
esac
"""


def _sha(data):
    """SHA-256 hex of bytes."""
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def env(tmp_path):
    """The scenario's folders: stand-ins, a home folder, a work folder, a synthetic source, patches and a
    manifest."""
    fakes = tmp_path / "fakes"
    fakes.mkdir()
    for name in (
        "uname",
        "sysctl",
        "csrutil",
        "codesign",
        "systemextensionsctl",
        "ioreg",
        "system_profiler",
    ) + (FORBIDDEN):
        (fakes / name).write_text(FAKE)
        (fakes / name).chmod(0o755)
    (fakes / "python3").symlink_to(sys.executable)
    (fakes / "cdhash.txt").write_text("")
    home = tmp_path / "home"
    home.mkdir()
    st = {
        "tmp": tmp_path,
        "fakes": fakes,
        "home": home,
        "work": tmp_path / "work",
        "src": tmp_path / "tinygrad",
        "patches": tmp_path / "patches",
        "manifest": tmp_path / "provenance.json",
        "app": tmp_path / "Applications" / "TinyGPU.app",
        "sysext": tmp_path / "sysext",
        "cache": tmp_path / "cache",
        "record": home / "Library" / "Application Support" / "kicad-em-fdtd" / "tinygpu-intel-build.json",
    }
    st["work"].mkdir()
    return st


def _write(path, text):
    """Writes `text`, making the folders."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _calls(st):
    """The stand-ins' call log, one "name args" line per call."""
    log = st["fakes"] / "calls.log"
    return log.read_text().splitlines() if log.exists() else []


# ---- the repository's own files ----------------------------------------------------------------
@given("the repository's scripts/tinygpu/intel folder")
def _g_repo(env):
    """provenance.json as committed."""
    env["doc"] = json.loads((INTEL / "provenance.json").read_text())


@then("every patch's SHA-256 is the one in provenance.json and in the patches README")
def _t_patch_hashes(env):
    """Byte-exact patches: the hashes the Intel build was made from."""
    readme = (INTEL / "patches" / "README.md").read_text()
    assert len(env["doc"]["patches"]) == 3
    for p in env["doc"]["patches"]:
        got = _sha((INTEL / p["file"]).read_bytes())
        assert got == p["sha256"] and got in readme, (p["file"], got)


@then("provenance.json has no placeholder and names tinygrad v0.14.0 6f87158d and PR 17776 4ccc1000")
def _t_provenance(env):
    """The pinned inputs."""
    flat = json.dumps(env["doc"])
    assert '"PLACEHOLDER' not in flat, "a value starts with PLACEHOLDER"
    t = env["doc"]["tinygrad"]
    assert t["tag"] == "v0.14.0" and t["tag_commit"].startswith("6f87158d")
    assert t["driver_source_pr"] == 17776 and t["driver_source_commit"].startswith("4ccc1000")
    assert len(env["doc"]["source_pr17776"]) == len(env["doc"]["source_as_built"]) == 28


@then("the patches folder holds tinygrad's MIT license notice")
def _t_license(env):
    """tinygrad's LICENSE, as in its tree."""
    text = (INTEL / "patches" / "LICENSE").read_text()
    assert text.startswith("Copyright (c) 2024, the tiny corp") and "Permission is hereby granted" in text


# ---- the Mac the stand-ins describe ------------------------------------------------------------
def _mac(env, machine, arm64, sip):
    """uname -m, sysctl hw.optional.arm64 (None: unknown, as on an Intel Mac) and csrutil's status line."""
    f = env["fakes"]
    (f / "uname_s").write_text("Darwin\n")
    (f / "uname_m").write_text(machine + "\n")
    if arm64 is not None:
        (f / "sysctl_arm64").write_text(arm64 + "\n")
    (f / "csrutil_status").write_text(f"System Integrity Protection status: {sip}.\n")


@given("an Intel Mac with SIP disabled")
def _g_intel_sip_off(env):
    """The Mac this path is for."""
    _mac(env, "x86_64", None, "disabled")


@given("an Intel Mac with SIP enabled")
def _g_intel_sip_on(env):
    """SIP still on."""
    _mac(env, "x86_64", None, "enabled")


@given("an Apple silicon Mac")
def _g_arm(env):
    """Native arm64."""
    _mac(env, "arm64", "1", "disabled")


@given("an Apple silicon Mac whose shell runs under Rosetta")
def _g_rosetta(env):
    """uname says x86_64, sysctl says Apple silicon."""
    _mac(env, "x86_64", "1", "disabled")


# ---- synthetic source, patches, manifest ---------------------------------------------------------
SOURCE = {
    "installer/a.txt": "one\ntwo\n",
    "installer/Ext/Info.plist": "match any\n",
    "kill_tinygpu.sh": "k\n",
}
BUILT = {
    "installer/a.txt": "one\ntwo\nthree\n",
    "installer/Ext/Info.plist": "match nvidia\n",
    "kill_tinygpu.sh": "k\n",
}


def _diff(old, new, a, b):
    """A unified diff of two texts with the given file labels."""
    return "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), a, b))


@given("a synthetic driver source, patch and manifest")
def _g_synthetic(env):
    """A three-file tbgpu tree, one patch applied inside tbgpu (-p1, orig/ new/) and one at the checkout's
    root (-p1, a/extra/usbgpu/tbgpu/...), and the manifest of both trees."""
    for rel, text in SOURCE.items():
        _write(env["src"] / "extra/usbgpu/tbgpu" / rel, text)
    env["patches"].mkdir(exist_ok=True)
    plist = "installer/Ext/Info.plist"
    p1 = _diff(SOURCE[plist], BUILT[plist], "orig/" + plist, "new/" + plist)
    rel = "extra/usbgpu/tbgpu/installer/a.txt"
    p2 = _diff(SOURCE["installer/a.txt"], BUILT["installer/a.txt"], "a/" + rel, "b/" + rel)
    (env["patches"] / "one.patch").write_text(p1)
    (env["patches"] / "two.patch").write_text(p2)
    doc = {
        "schema": 1,
        "patches": [
            {
                "file": "patches/one.patch",
                "sha256": _sha(p1.encode()),
                "apply_in": "extra/usbgpu/tbgpu",
                "strip": 1,
            },
            {"file": "patches/two.patch", "sha256": _sha(p2.encode()), "apply_in": ".", "strip": 1},
        ],
        "source_pr17776": {k: _sha(v.encode()) for k, v in SOURCE.items()},
        "source_as_built": {k: _sha(v.encode()) for k, v in BUILT.items()},
    }
    env["manifest"].write_text(json.dumps(doc, indent=1))


@given("the manifest has a PLACEHOLDER value")
def _g_placeholder(env):
    """A value not filled in yet."""
    doc = json.loads(env["manifest"].read_text())
    doc["source_as_built"]["installer/a.txt"] = "PLACEHOLDER"
    env["manifest"].write_text(json.dumps(doc))


@given("the patch file was changed after the manifest was written")
def _g_patch_changed(env):
    """A patch that is not the recorded one."""
    p = env["patches"] / "two.patch"
    p.write_text(p.read_text() + "\n")


@given("the driver source has one file changed")
def _g_source_changed(env):
    """Not the PR tree any more."""
    (env["src"] / "extra/usbgpu/tbgpu/kill_tinygpu.sh").write_text("changed\n")


def _cdhash_map(env, built_dext=DEXT_CD, running=DEXT_CD):
    """codesign's answers: the driver extension macOS runs (the system extension folder), the installed app
    and driver extension, and those of the build in the work folder."""
    lines = [
        f"sysext/ {running}",
        f"build/Debug/TinyGPU.app/Contents/Library {built_dext}",
        f"build/Debug/TinyGPU.app {APP_CD}",
        f"Applications/TinyGPU.app/Contents/Library {DEXT_CD}",
        f"Applications/TinyGPU.app {APP_CD}",
    ]
    (env["fakes"] / "cdhash.txt").write_text("\n".join(lines) + "\n")


def _enabled(env):
    """systemextensionsctl lists the self-built driver, version 1.0.0/4, enabled, and macOS keeps one copy of
    it in the system extension folder."""
    (env["sysext"] / "0A1B2C3D-0000-0000-0000-000000000000" / "org.tinygrad.tinygpu.driver2.dext").mkdir(
        parents=True, exist_ok=True
    )
    (env["fakes"] / "sext.txt").write_text(
        "*\t*\t-\torg.tinygrad.tinygpu.driver2 (1.0.0/4)\tTinyGPUDriver\t[activated enabled]\n"
    )


@given("verify-source has made the patched copy and the user built and installed it, version 1.0.0/4 enabled")
def _g_built(env):
    """verify-source run for real, then a stand-in build in that copy and a stand-in install."""
    r = _run(env, "verify-source", True)
    assert r.returncode == 0, r.stderr
    (dest,) = list(env["work"].glob("tinygrad-src-*"))
    env["dest"] = dest
    (dest / "extra/usbgpu/tbgpu/installer/build/Debug/TinyGPU.app/Contents/Library").mkdir(parents=True)
    (env["app"] / "Contents/Library").mkdir(parents=True)
    _cdhash_map(env)
    _enabled(env)


@given("the installed driver extension is not the one built from the checked source")
def _g_other_build(env):
    """The build folder's driver extension has another CDHash than the installed one."""
    _cdhash_map(env, built_dext="e" * 40)


@given("a recorded build that is installed and enabled, with tinygrad's TinyGPU zip cached")
def _g_recorded(env):
    """The record of this Mac's build, the app in place, the driver enabled, the zip in tinygrad's cache."""
    (env["app"] / "Contents/Library").mkdir(parents=True)
    _write(env["record"], json.dumps({"app_cdhash": APP_CD, "dext_cdhash": DEXT_CD}))
    _cdhash_map(env)
    _enabled(env)
    _write(env["home"] / "Library/Caches/tinygrad/downloads" / APP_ZIP, "zip")


@given("tinygrad's TinyGPU zip is not cached")
def _g_no_zip(env):
    """Its download cache lost it."""
    (env["home"] / "Library/Caches/tinygrad/downloads" / APP_ZIP).unlink()


@given("tinygrad's TinyGPU zip is cached")
def _g_zip(env):
    """Back in place."""
    _write(env["home"] / "Library/Caches/tinygrad/downloads" / APP_ZIP, "zip")


@given("the installed app is no longer the recorded build")
def _g_replaced(env):
    """tinygrad's ensure_app() put its release app back: another CDHash."""
    (env["fakes"] / "cdhash.txt").write_text(
        f"Applications/TinyGPU.app/Contents/Library {'f' * 40}\nApplications/TinyGPU.app {'b' * 40}\n"
    )


@given(
    parsers.parse("the installed app is the recorded build but the enabled driver extension is version {v}")
)
def _g_other_driver(env, v):
    """The app on disk matches the record, but macOS lists another version of the driver extension enabled."""
    _cdhash_map(env)
    (env["fakes"] / "sext.txt").write_text(
        f"*\t*\t-\torg.tinygrad.tinygpu.driver2 {v}\tTinyGPUDriver\t[activated enabled]\n"
    )


@given("the installed driver extension is the one built, but macOS runs another copy")
def _g_built_running_other(env):
    """The build folder and the installed app agree, the copy macOS runs does not."""
    _cdhash_map(env, running="9" * 40)


@given("the driver extension macOS runs is not the recorded build")
def _g_running_other(env):
    """The app on disk and the enabled version match, but the copy in the system extension folder differs."""
    _enabled(env)
    _cdhash_map(env, running="9" * 40)


@given("the Intel Mac's card attached as 746710de28031b37")
def _g_card(env):
    """ioreg and system_profiler answer with the scrubbed Intel listings."""
    (env["fakes"] / "ioreg.plist").write_bytes((FIXTURES / "intel_mbp2018.ioreg.plist").read_bytes())
    (env["fakes"] / "tb.json").write_bytes((FIXTURES / "intel_mbp2018.tb.json").read_bytes())


# ---- running it ------------------------------------------------------------------------------------
def _run(env, action, accept):
    """intel-setup.sh ACTION [--i-accept-the-risks] with the stand-ins first on PATH and the scenario's
    home."""
    argv = ["sh", str(SCRIPT)] + action.split()
    if accept:
        argv.append("--i-accept-the-risks")
    argv += ["--manifest", str(env["manifest"]), "--patches", str(env["patches"]), "--app", str(env["app"])]
    argv += ["--sysext-dir", str(env["sysext"])]
    if action.split()[0] == "verify-source":
        argv += ["--tinygrad", str(env["src"]), "--work", str(env["work"])]
    if action.split()[0] == "record-build":
        argv += ["--source", str(env["dest"])]
    if action.split()[0] == "configure":
        argv += ["--python", sys.executable, "--cache", str(env["cache"]), "--package", str(PKG_ROOT)]
    run_env = {
        "PATH": f"{env['fakes']}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(env["home"]),
        "TMPDIR": str(env["tmp"]),
        "LC_ALL": "C",
    }
    return subprocess.run(argv, capture_output=True, text=True, timeout=120, env=run_env, cwd=str(env["tmp"]))


@when(parsers.parse('the user runs "{action}" without --i-accept-the-risks'))
def _w_run_no(env, action):
    """No acknowledgment."""
    env["r"] = _run(env, action, False)


@when(parsers.parse('the user runs "{action}" with --i-accept-the-risks'))
def _w_run_yes(env, action):
    """Acknowledged."""
    (env["fakes"] / "calls.log").unlink(missing_ok=True)
    env["r"] = _run(env, action, True)


def _out(env):
    """stdout and stderr together."""
    return env["r"].stdout + env["r"].stderr


@then(parsers.parse('it exits 2 with the warning, naming "{a}" and "{b}"'))
def _t_warned(env, a, b):
    """The warning came, then the refusal."""
    assert env["r"].returncode == 2 and a in env["r"].stderr and b in env["r"].stderr, _out(env)
    assert "add --i-accept-the-risks" in env["r"].stderr


@then("no stand-in was called")
def _t_no_calls(env):
    """Nothing was asked of the Mac."""
    assert _calls(env) == []


@then(parsers.parse('it exits {code:d} saying "{text}"'))
def _t_exit_saying(env, code, text):
    """That exit status and that text."""
    assert env["r"].returncode == code and text in _out(env), (env["r"].returncode, _out(env))


@then("csrutil was only asked for its status")
def _t_csrutil(env):
    """SIP is read, never changed."""
    calls = [c for c in _calls(env) if c.startswith("csrutil")]
    assert calls == ["csrutil status"], calls


@then('it exits 0 and the patched copy holds SOURCE-VERIFIED.json and prints "./install_nosip.sh --build"')
def _t_verified(env):
    """The patched copy, its stamp and the next steps."""
    assert env["r"].returncode == 0, _out(env)
    (dest,) = list(env["work"].glob("tinygrad-src-*"))
    assert (dest / "SOURCE-VERIFIED.json").is_file()
    for rel, text in BUILT.items():
        assert (dest / "extra/usbgpu/tbgpu" / rel).read_text() == text
    assert "./install_nosip.sh --build" in env["r"].stdout


@then("no build or install command was run")
def _t_no_build(env):
    """Neither a build tool nor an installer, and not sudo."""
    assert not [c for c in _calls(env) if c.split()[0] in FORBIDDEN], _calls(env)
    assert not env["app"].exists()


@then("it exits 0 and the record holds the installed app's and driver extension's CDHashes")
def _t_recorded(env):
    """The record of this Mac's own build."""
    assert env["r"].returncode == 0, _out(env)
    rec = json.loads(env["record"].read_text())
    assert (rec["app_cdhash"], rec["dext_cdhash"]) == (APP_CD, DEXT_CD), rec
    assert "1.0.0/4" in rec["systemextension"] and rec["source_verified"]["manifest_sha256"]


@then(
    parsers.parse(
        "it exits 0 and card {uuid}'s overrides are guard_card_access, sysmem_flush_page, pcie_link_pin "
        "and refuse_warm_open on"
    )
)
def _t_overrides_on(env, uuid):
    """All four recorded on (--refuse-warm-open)."""
    assert env["r"].returncode == 0, _out(env)
    flags = K.card_record(env["cache"], uuid)["overrides"]
    names = ("guard_card_access", "sysmem_flush_page", "pcie_link_pin", "refuse_warm_open")
    assert flags == dict.fromkeys(names, True), flags


@then(parsers.parse("it exits 0 and card {uuid}'s refuse_warm_open is off and guard_card_access on"))
def _t_warm(env, uuid):
    """The default (since session 11): refuse_warm_open off, the guard on."""
    assert env["r"].returncode == 0, _out(env)
    flags = K.card_record(env["cache"], uuid)["overrides"]
    assert flags["refuse_warm_open"] is False and flags["guard_card_access"] is True, flags


@then("no command but listings, hashes and the helper was run")
def _t_only_reads(env):
    """Only the read-only stand-ins were called, each in its read-only form."""
    for c in _calls(env):
        name, _, args = c.partition(" ")
        assert name in (
            "uname",
            "sysctl",
            "csrutil",
            "codesign",
            "systemextensionsctl",
            "ioreg",
            "system_profiler",
        ), c
        assert name != "csrutil" or args == "status", c
        assert name != "systemextensionsctl" or args == "list", c
        assert name != "codesign" or args.startswith("-dvvv "), c


@then(
    'it exits 0 printing the removal order, the lost-card power cycle and the UNTESTED undo ending "csrutil enable"'  # noqa: E501
)
def _t_undo(env):
    """The undo text, in order."""
    out = env["r"].stdout
    assert env["r"].returncode == 0, _out(env)
    order = [
        out.index(s)
        for s in ("stop the TinyGPU server", "switch the box off", "unplug the Thunderbolt cable")
    ]
    assert order == sorted(order), out
    assert "switch the box off and on; the Mac may stay running" in out and "csrutil enable" in out
    assert "UNTESTED" in out and out.index("TinyGPU uninstall") < out.index("csrutil enable"), out
