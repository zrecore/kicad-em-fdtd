"""Step definitions for features/overrides.feature: the opt-in Blackwell overrides (tinygpu_helper.overrides)
against stand-ins for tinygrad's ip and nvdev modules, the per-card switch in the cache, and one check of the
installed tinygrad (skipped without EMFDTD_TINYGPU_PYTHON). No card is opened."""

import json
import os
import subprocess
import types

import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from tinygpu_helper import __main__ as M
from tinygpu_helper import kernels as K
from tinygpu_helper import overrides as O

from support import PKG_ROOT

scenarios("features/overrides.feature")

OFFSET = 104  # where tinygrad 0.14.0's GspFwWprMeta keeps nonWprHeapSize (read from the wheel 2026-12-26)


class FakeView:
    """A slice of a bytearray that answers view(offset, size, fmt) as tinygrad's MMIOInterface does."""

    def __init__(self, buf):
        """Wraps `buf` (a bytearray)."""
        self.buf = buf

    def view(self, offset, size, fmt="B"):
        """A writable memoryview of `size` bytes at `offset`, cast to `fmt`."""
        return memoryview(self.buf)[offset : offset + size].cast(fmt)


def fake_modules():
    """Stand-ins for ip (NV_GSP, fetch_fw, nv) and nvdev (NV_GSP); NV_GSP records unloads and writes a boot
    record holding 0.14.0's heap size."""

    class NvGsp:
        """tinygrad's NV_GSP as far as the overrides touch it."""

        def __init__(self, nvdev):
            """A GSP of a fake device."""
            self.nvdev, self.unloaded = nvdev, False

        def init_wpr_meta(self):
            """A 256-byte boot record with 0x220000 (FMC boot) or 0x100000 at the heap size's place."""
            buf = bytearray(256)
            value = O.NON_WPR_HEAP_0_14_0 if self.nvdev.fmc_boot else 0x100000
            buf[OFFSET : OFFSET + 8] = value.to_bytes(8, "little")
            self.wpr_meta = FakeView(buf)

        def fini_hw(self):
            """The unload tinygrad does at exit."""
            self.unloaded = True

    field = types.SimpleNamespace(offset=OFFSET, size=8)
    nv = types.SimpleNamespace(GspFwWprMeta=types.SimpleNamespace(nonWprHeapSize=field))

    def original_fetch_fw(path, name, sha256):
        """0.14.0's fetch (never reached under the override)."""
        return b"original"

    ip = types.SimpleNamespace(NV_GSP=NvGsp, fetch_fw=original_fetch_fw, nv=nv)
    nvdev = types.SimpleNamespace(NV_GSP=NvGsp)
    return ip, nvdev


@pytest.fixture
def st(tmp_path):
    """The scenario's state."""
    return {"tmp": tmp_path, "fetched": []}


def _install(st, flags, device):
    """overrides.install on the stand-ins with a fetch that records its calls; keeps the error."""
    files = tmp = st["tmp"] / "fw"
    tmp.mkdir(exist_ok=True)

    def fetch(url, subdir=None, sha256=None):
        """Records the call and returns a file holding the URL."""
        st["fetched"].append((url, subdir, sha256))
        p = files / f"f{len(st['fetched'])}"
        p.write_bytes(url.encode())
        return p

    try:
        st["applied"] = O.install(flags, device, ip=st["ip"], nvdev=st["nvdev"], fetch=fetch, files_ok=True)
        st["error"] = None
    except O.OverrideError as e:
        st["applied"], st["error"] = None, e


@given("stand-ins for tinygrad's ip and nvdev modules")
def _g_fakes(st):
    """Fresh stand-ins, and what they hold before anything is installed."""
    st["ip"], st["nvdev"] = fake_modules()
    st["before"] = (st["ip"].fetch_fw, st["nvdev"].NV_GSP)


@when(parsers.parse("the overrides of a card with none on are installed for PCI device {dev}"))
def _w_none(st, dev):
    """All switches off."""
    _install(st, {"gsp_fw_570_190": False, "gsp_resident_at_exit": False}, dev)


@when(parsers.parse("{name} is installed for PCI device {dev}"))
def _w_one(st, name, dev):
    """One switch on."""
    _install(st, {name: True}, dev)


@then("no override is applied and both modules are unchanged")
def _t_untouched(st):
    """Nothing installed."""
    assert st["applied"] == [] and (st["ip"].fetch_fw, st["nvdev"].NV_GSP) == st["before"]


@then(parsers.parse('it is refused naming "{a}" and "{b}", and both modules are unchanged'))
def _t_refused(st, a, b):
    """Refused before anything changed."""
    assert st["error"] is not None and a in str(st["error"]) and b in str(st["error"]), st["error"]
    assert (st["ip"].fetch_fw, st["nvdev"].NV_GSP) == st["before"]


@given("a tinygrad folder whose ip.py differs from 0.14.0's")
def _g_tree(st):
    """A folder with only a changed ip.py."""
    root = st["tmp"] / "tinygrad"
    (root / "runtime/support/nv").mkdir(parents=True)
    (root / "runtime/support/nv/ip.py").write_text("# not 0.14.0\n")
    st["root"] = root


@when("its files are checked")
def _w_check(st):
    """check_files on that folder."""
    st["bad"] = O.check_files(st["root"])


@then(parsers.parse('the check names "{rel}" and the other three files as missing'))
def _t_bad(st, rel):
    """ip.py differs; nvdev.py, system.py and ops_nv.py are missing."""
    got = {f: g for f, _w, g in st["bad"]}
    assert set(got) == set(O.TINYGRAD_FILES) and got[rel] != "missing", got
    assert sum(1 for g in got.values() if g == "missing") == 3, got


@then("ip's fmc, bootloader and GSP image fetches go to the 570.190 release with their recorded SHA-256")
def _t_fw(st):
    """The three files, by URL and digest."""
    fw = st["ip"].fetch_fw
    for path, name in O.FIRMWARE_570_190:
        assert (
            fw(path, name, "0.14.0's digest")
            == f"{O.FIRMWARE_SOURCE}/{O.FIRMWARE_570_190[(path, name)][0]}".encode()
        )
    assert [(u.rsplit("/", 1)[1], s, d) for u, s, d in st["fetched"]] == [
        (file, "fw", digest) for file, digest in O.FIRMWARE_570_190.values()
    ]


@then("a fetch of booter_load-570.144.bin is refused")
def _t_other(st):
    """No mixed versions."""
    with pytest.raises(O.OverrideError):
        st["ip"].fetch_fw("nvidia/ad102/gsp", "booter_load-570.144.bin", "x")


def _device(chip, fmc_boot):
    """A fake NVDev as far as the GSP subclass reads it."""
    return types.SimpleNamespace(chip_name=chip, fmc_boot=fmc_boot)


@when("a GSP built from nvdev's class makes its boot record on an FMC-booted card")
def _w_wpr(st):
    """The class nvdev would build, on a GB203."""
    st["gsp"] = st["nvdev"].NV_GSP(_device("GB203", True))
    st["gsp"].init_wpr_meta()


@then("the record's nonWprHeapSize reads 0x230000")
def _t_heap(st):
    """Blackwell's 570.190 value."""
    assert int(st["gsp"].wpr_meta.view(OFFSET, 8, "Q")[0]) == 0x230000


@then("on a card that is not FMC-booted it keeps what tinygrad wrote")
def _t_heap_ada(st):
    """Untouched off the FMC path."""
    g = st["nvdev"].NV_GSP(_device("AD106", False))
    g.init_wpr_meta()
    assert int(g.wpr_meta.view(OFFSET, 8, "Q")[0]) == 0x100000


@then("fini_hw on a chip read as GB203 does not unload the GSP")
def _t_resident(st):
    """Resident on Blackwell."""
    g = st["nvdev"].NV_GSP(_device("GB203", True))
    g.fini_hw()
    assert not g.unloaded


@then("fini_hw on a chip read as AD106 unloads it")
def _t_ada_unloads(st):
    """The chip decides, not only the switch."""
    g = st["nvdev"].NV_GSP(_device("AD106", False))
    g.fini_hw()
    assert g.unloaded


@given(parsers.parse("a kernel cache with card {uuid} set up"))
def _g_cache(st, uuid):
    """A card record."""
    st["cache"] = st["tmp"] / "cache"
    K.update_card_record(st["cache"], uuid, {"arch": "sm_120"})
    st["card"] = uuid


@when("gsp_fw_570_190 is turned on for that card")
def _w_turn_on(st):
    """--override gsp_fw_570_190=on with a recording download."""
    st["downloads"] = []
    M.set_overrides(
        st["cache"], st["card"], ["gsp_fw_570_190=on"], prefetch=lambda: st["downloads"].append(1)
    )


@then("its record says gsp_fw_570_190 on and the firmware download ran once")
def _t_record(st):
    """Recorded per card."""
    assert K.card_record(st["cache"], st["card"])["overrides"] == {"gsp_fw_570_190": True}
    assert st["downloads"] == [1]


@then(parsers.parse("turning any override on for card {uuid} is refused"))
def _t_ada_refused(st, uuid):
    """Not a GB20x card."""
    with pytest.raises(O.OverrideError):
        M.set_overrides(st["cache"], uuid, ["gsp_resident_at_exit=on"], prefetch=lambda: None)


@then("an unknown override name is refused")
def _t_unknown(st):
    """Only the two names."""
    with pytest.raises(O.OverrideError):
        M.set_overrides(st["cache"], st["card"], ["fast_boot=on"], prefetch=lambda: None)


REAL_CHECK = """
import json
from tinygpu_helper import overrides as O
bad = O.check_files()
from tinygrad.runtime.support.nv import ip, nvdev
before = nvdev.NV_GSP
# host given as Apple silicon: this checks the Blackwell switches' seams, not the Intel Mac guard rule (which
# refuses any open without guard_card_access there; the Intel session's review, 2026-12-28)
names = O.install({"gsp_fw_570_190": True, "gsp_resident_at_exit": True}, "2c05", fetch=lambda *a, **k: None,
                  host=("Darwin", "arm64"))
# the heap rewrite on tinygrad's own struct and MMIO view: a 0.14.0 FMC record rewritten, then parsed back
import ctypes, types
from tinygrad.runtime.autogen import nv
from tinygrad.runtime.support.hcq import MMIOInterface
buf = (ctypes.c_ubyte * ctypes.sizeof(nv.GspFwWprMeta)).from_buffer_copy(
    bytes(nv.GspFwWprMeta(nonWprHeapSize=0x220000, pmuReservedSize=0x1820000, gspFwHeapSize=0x8700000)))
before_bytes = bytes(buf)
class Base:
    def __init__(self, nvdev): self.nvdev = nvdev
    def init_wpr_meta(self): self.wpr_meta = MMIOInterface(ctypes.addressof(buf), len(buf))
g = O.gsp_class(Base, nv, heap=True, resident=False)(types.SimpleNamespace(fmc_boot=True, chip_name="GB203"))
g.init_wpr_meta()
back = nv.GspFwWprMeta.from_buffer_copy(bytes(buf))
changed = [i for i in range(len(buf)) if bytes(buf)[i] != before_bytes[i]]
print(json.dumps({"bad": bad, "names": names, "subclass": issubclass(nvdev.NV_GSP, ip.NV_GSP),
                  "replaced": nvdev.NV_GSP is not before, "fetch_wrapped": ip.fetch_fw.__module__,
                  "heap": back.nonWprHeapSize, "pmu": back.pmuReservedSize, "changed": changed}))
"""


@given("the helper's Python with tinygrad 0.14.0 (EMFDTD_TINYGPU_PYTHON)")
def _g_real(st):
    """Skipped without it (CI has no tinygrad)."""
    st["python"] = os.environ.get("EMFDTD_TINYGPU_PYTHON")
    if not st["python"]:
        pytest.skip("needs EMFDTD_TINYGPU_PYTHON (a Python with tinygrad 0.14.0); no card is opened")


@when("the overrides are checked and installed there for a GB20x PCI id without opening a card")
def _w_real(st):
    """In a process of its own, from an empty folder (a tinygrad folder in the working directory would shadow
    the package)."""
    env = dict(os.environ, PYTHONPATH=str(PKG_ROOT), PYTHONNOUSERSITE="1")
    p = subprocess.run(
        [st["python"], "-c", REAL_CHECK],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=str(st["tmp"]),
        env=env,
    )
    assert p.returncode == 0, p.stderr
    st["real"] = json.loads(p.stdout.strip().splitlines()[-1])


@then("no file differs, and nvdev builds its GSP from the overrides' class")
def _t_real(st):
    """The seams exist as the overrides expect."""
    r = st["real"]
    assert r["bad"] == [] and r["names"] == ["gsp_fw_570_190", "gsp_resident_at_exit"], r
    assert r["subclass"] and r["replaced"] and r["fetch_wrapped"].endswith("overrides"), r


@then("the heap rewrite on tinygrad's own struct reads back 0x230000 and changes nothing else")
def _t_real_heap(st):
    """Only the bytes of nonWprHeapSize changed (0x220000 -> 0x230000 differ in one byte)."""
    r = st["real"]
    assert r["heap"] == 0x230000 and r["pmu"] == 0x1820000, r
    assert r["changed"] and all(104 <= i < 112 for i in r["changed"]), r
