"""Step definitions for features/boot_overrides.feature: the opt-in boot overrides sysmem_flush_page,
pcie_link_pin and refuse_warm_open (tinygpu_helper/overrides.py) against stand-ins for tinygrad 0.14.0's ip,
nvdev and ops_nv modules. A fake card records every config read and write, every BAR0 register read and write,
the flush page's allocation and zeroing, its PCI reset and the falcon base class's first reset in one ordered
list, so the order the overrides promise is checked without a card, a GPU or tinygrad. The last scenario reads
the installed tinygrad without opening a card (skipped without EMFDTD_TINYGPU_PYTHON)."""

import gc
import json
import os
import subprocess
import sys
import types
import weakref

import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from tinygpu_helper import __main__ as M
from tinygpu_helper import kernels as K
from tinygpu_helper import overrides as O
from tinygpu_helper import power_page as PP
from tinygpu_helper import trace as T

from support import PKG_ROOT

scenarios("features/boot_overrides.feature")

CAP = 0x68  # where the fake card's PCI Express capability sits (after a power-management one at 0x60)
LNKSTA = CAP + O.PCI_EXP_LNKSTA
LNKCTL2 = CAP + O.PCI_EXP_LNKCTL2
FLUSH_HI, FLUSH_LO = O.NV_PFB_NISO_FLUSH_SYSMEM_ADDR_HI, O.NV_PFB_NISO_FLUSH_SYSMEM_ADDR


class FakePage:
    """The host page alloc_sysmem hands out: starts non-zero (tinygrad's TinyGPU mapping begins with its
    address table, system.py:443-445) and records a slice assignment that zeroes it whole."""

    def __init__(self, events, size):
        """A page of `size` bytes of 0xab."""
        self.events, self.buf = events, bytearray(b"\xab" * size)

    def __setitem__(self, key, value):
        """view[a:b] = data, as tinygrad's MMIOInterface takes it; records a zeroing of the whole page."""
        self.buf[key] = value
        if not any(self.buf):
            self.events.append(("page zeroed",))


class FakeCard:
    """A card's config space, BAR0 registers and host page, every access recorded in `events` in order."""

    def __init__(self, page=0x123456789000, lnksta=0x1043, lnkctl2=0x0004, has_pcie=True):
        """Config space: vendor 10de, PCI_COMMAND 0x0406, status with the capability list bit, the capability
        list 0x60 (power management) -> 0x68 (PCI Express, or MSI when `has_pcie` is False)."""
        self.events, self.page_addr, self.regs = [], page, {}
        self.config = {
            0x00: 0x10DE,
            0x02: 0x2803,
            0x04: 0x0406,
            0x06: 0x0010,
            0x34: 0x0060,
            0x60: 0x6801,
            CAP: 0x0010 if has_pcie else 0x0005,
            LNKSTA: lnksta,
            LNKCTL2: lnkctl2,
        }
        self.flush_ignores = self.lnkctl2_ignores = self.retrain = False
        self.command_write_raises = self.command_ignores = False  # PCI_COMMAND (bus_master_off_at_exit)
        self.pages = []

    # config space (tinygrad's PCI device object)
    def read_config(self, offset, size):
        """A 2- or 4-byte config read."""
        self.events.append(("config read", offset, size))
        value = self.config.get(offset, 0)
        if size == 4:
            value |= self.config.get(offset + 2, 0) << 16
        return value

    def write_config(self, offset, value, size):
        """tinygrad's plain config write (recorded like write_config_flush; the caller reads back itself)."""
        self.write_config_flush(offset, value, size)

    def write_config_flush(self, offset, value, size):
        """A config write (then a read back, as tinygrad's PCIDevice does)."""
        self.events.append(("config write", offset, value, size))
        if offset == 0x04 and self.command_write_raises:
            raise OSError("the TinyGPU server did not answer the config write")
        if offset == LNKCTL2 and self.lnkctl2_ignores:
            return
        if offset == 0x04 and self.command_ignores:
            return
        self.config[offset] = value
        if offset == LNKCTL2 and self.retrain:
            self.config[LNKSTA] = (self.config[LNKSTA] & ~0xF) | 1  # retrained to 2.5 GT/s

    def alloc_sysmem(self, size, vaddr=0, contiguous=False):
        """A host page and its bus address, as tinygrad's alloc_sysmem returns them."""
        self.events.append(("alloc sysmem", size))
        page = FakePage(self.events, size)
        self.pages.append(page)
        return page, [self.page_addr]

    def reset(self):
        """tinygrad's full PCI reset of the card."""
        self.events.append(("pci reset",))

    # BAR0 (tinygrad's NVDev.wreg and rreg)
    def wreg(self, addr, value):
        """A register write (ignored by the flush registers when `flush_ignores`)."""
        self.events.append(("register write", addr, value))
        if not (self.flush_ignores and addr in (FLUSH_HI, FLUSH_LO)):
            self.regs[addr] = value

    def rreg(self, addr):
        """A register read: what was last written, else 0."""
        self.events.append(("register read", addr))
        return self.regs.get(addr, 0)


def fake_modules(card):
    """Stand-ins for ip (NV_FLCN, NV_FLCN_COT, NV_GSP, fetch_fw, nv), nvdev (the same names and NVDev) and
    ops_nv (NVDev). The falcon classes record tinygrad's init_sw and, as the first thing init_hw does, the
    first falcon reset (ip.py:189) or the FSP boot (ip.py:311-327); NVDev maps BAR0 and runs its early init,
    which resets a card whose WPR2 is up (nvdev.py:105-109)."""

    class NvIp:
        """tinygrad's NV_IP."""

        def __init__(self, nvdev):
            """An IP of a device."""
            self.nvdev = nvdev

        def fini_hw(self):
            """NV_IP's: nothing."""

    class NvFlcn(NvIp):
        """tinygrad's NV_FLCN as far as the overrides touch it."""

        def init_sw(self):
            """tinygrad's preparation (VBIOS read, booter fetch)."""
            card.events.append(("tinygrad init_sw",))

        def init_hw(self):
            """Its first statement: the GSP falcon's reset."""
            card.events.append(("falcon reset",))

    class NvFlcnCot(NvFlcn):
        """tinygrad's NV_FLCN_COT (GB20x): the boot goes through the FSP."""

        def init_hw(self):
            """The FSP boot."""
            card.events.append(("fsp boot",))

    class NvGsp(NvIp):
        """tinygrad's NV_GSP (untouched by these switches)."""

    class NvDev:
        """tinygrad's NVDev up to its early init."""

        def __init__(self, pci_dev):
            """Maps BAR0, then the early init."""
            self.pci_dev, self.mmio = pci_dev, object()
            self._early_ip_init()

        def rreg(self, addr):
            """A BAR0 read."""
            return card.rreg(addr)

        def wreg(self, addr, value):
            """A BAR0 write."""
            card.wreg(addr, value)

        def _early_ip_init(self):
            """tinygrad's: a card whose WPR2 is up gets bus master off and a full reset."""
            card.events.append(("tinygrad early init",))
            if self.rreg(O.NV_PFB_PRI_MMU_WPR2_ADDR_HI) != 0:
                self.pci_dev.write_config_flush(0x04, 0x0402, 2)
                self.pci_dev.reset()

    def fetch_fw(path, name, sha256):
        """0.14.0's firmware fetch (never reached here)."""
        return b""

    ip = types.SimpleNamespace(
        NV_FLCN=NvFlcn, NV_FLCN_COT=NvFlcnCot, NV_GSP=NvGsp, fetch_fw=fetch_fw, nv=None
    )
    nvdev = types.SimpleNamespace(NV_FLCN=NvFlcn, NV_FLCN_COT=NvFlcnCot, NV_GSP=NvGsp, NVDev=NvDev)
    ops_nv = types.SimpleNamespace(NVDev=NvDev)
    return ip, nvdev, ops_nv


def _seams(st):
    """What install() may replace, in one tuple."""
    ip, nvdev, ops_nv = st["ip"], st["nvdev"], st["ops_nv"]
    return (ip.fetch_fw, nvdev.NV_GSP, nvdev.NV_FLCN, nvdev.NV_FLCN_COT, ops_nv.NVDev)


@pytest.fixture
def st(tmp_path):
    """The scenario's state: the card, the helper's log lines, what was raised."""
    return {"tmp": tmp_path, "log": [], "error": None}


def _install(st, flags, device, files_ok=True):
    """overrides.install on the stand-ins; keeps the OverrideError (None when this install was accepted)."""
    st["error"] = None
    try:
        st["applied"] = O.install(
            flags,
            device,
            ip=st["ip"],
            nvdev=st["nvdev"],
            ops_nv=st["ops_nv"],
            fetch=lambda *a, **k: pytest.fail("no download for these switches"),
            files_ok=files_ok,
            say=st["log"].append,
            system=st.get("system") or guard_system(),  # never tinygrad's own system module
        )
    except O.OverrideError as e:
        st["applied"], st["error"] = None, e


def _logged(st, text):
    """Whether a log line is `text` exactly."""
    return text in st["log"]


# ---- givens --------------------------------------------------------------------------------
@given("a card record with sysmem_flush_page on and pcie_link_pin off")
def _g_record(st):
    """A record's overrides dict."""
    st["flags"] = {"sysmem_flush_page": True, "pcie_link_pin": False}


@given("stand-ins for tinygrad's ip, nvdev and ops_nv modules")
def _g_fakes(st):
    """Fresh stand-ins on a fake card, and what they hold before anything is installed."""
    st["card"] = FakeCard()
    st["ip"], st["nvdev"], st["ops_nv"] = fake_modules(st["card"])
    st["before"] = _seams(st)


@given(parsers.parse("a fake Ada card whose flush page is at host address {address}"))
def _g_flush_card(st, address):
    """An AD106 card whose alloc_sysmem returns that bus address."""
    st["card"] = FakeCard(page=int(address, 16))
    st["device"], st["chip"] = "2803", "AD106"


@given("its flush registers ignore writes")
def _g_flush_ignores(st):
    """Both flush registers keep reading 0."""
    st["card"].flush_ignores = True


@given(
    parsers.re(
        r"a fake (?P<kind>Ada|Blackwell) card whose Link Status reads (?P<sta>0x[0-9a-f]+) "
        r"and Link Control 2 reads (?P<ctl>0x[0-9a-f]+)"
    )
)
def _g_link_card(st, kind, sta, ctl):
    """An AD106 (2803) or GB203 (2c05) card with that link."""
    st["card"] = FakeCard(lnksta=int(sta, 16), lnkctl2=int(ctl, 16))
    st["device"], st["chip"] = ("2c05", "GB203") if kind == "Blackwell" else ("2803", "AD106")


@given("its Link Control 2 ignores writes")
def _g_lnkctl2_ignores(st):
    """The pin does not take."""
    st["card"].lnkctl2_ignores = True


@given("its link retrains to 2.5 GT/s when Link Control 2 is written")
def _g_retrain(st):
    """Link Status changes under the write."""
    st["card"].retrain = True


@given("a fake Ada card with no PCI Express capability")
def _g_no_pcie(st):
    """The capability list holds power management and MSI only."""
    st["card"] = FakeCard(has_pcie=False)
    st["device"], st["chip"] = "2803", "AD106"


@given(parsers.parse("a fake Ada card whose WPR2 reads {value}"))
def _g_wpr2(st, value):
    """NV_PFB_PRI_MMU_WPR2_ADDR_HI reads `value` (non-zero: the card was booted before)."""
    st["card"] = FakeCard()
    st["card"].regs[O.NV_PFB_PRI_MMU_WPR2_ADDR_HI] = int(value, 16)
    st["device"], st["chip"] = "2803", "AD106"


@given(
    parsers.parse(
        "a kernel cache with an Ada card {ada} and a Blackwell card {bw} set up",
    )
)
def _g_cache(st, ada, bw):
    """Two card records."""
    st["cache"] = st["tmp"] / "cache"
    K.update_card_record(st["cache"], ada, {"arch": "sm_89"})
    K.update_card_record(st["cache"], bw, {"arch": "sm_120"})
    st["ada"], st["bw"], st["downloads"] = ada, bw, []


# ---- whens ---------------------------------------------------------------------------------
INTEL_MAC, APPLE_SILICON, LINUX_X86 = ("Darwin", "x86_64"), ("Darwin", "arm64"), ("Linux", "x86_64")


def guard_system():
    """A stand-in for tinygrad's system module as far as guard_card_access wraps it."""

    def request(*args, **kwargs):
        """A request (never sent here)."""

    names = ("read_config", "write_config", "reset", "_bulk_read", "_bulk_write")
    remote = type("RemotePCIDevice", (), dict.fromkeys(names, request))
    return types.SimpleNamespace(
        RemotePCIDevice=remote, RemoteCmd=types.SimpleNamespace(MMIO_READ=6, MMIO_WRITE=7)
    )


def _install_on(st, flags, host):
    """overrides.install for an AD106 on `host` (system, machine); returns the names or the OverrideError."""
    try:
        return O.install(
            flags,
            "2803",
            ip=st["ip"],
            nvdev=st["nvdev"],
            ops_nv=st["ops_nv"],
            system=guard_system(),
            files_ok=True,
            host=host,
        )
    except O.OverrideError as e:
        return e


@when("the overrides of a card with none on are installed on an Intel Mac")
def _w_intel(st):
    """No switch on, on an x86_64 Mac."""
    got = _install_on(st, {}, INTEL_MAC)
    st["error"] = got if isinstance(got, O.OverrideError) else None


@then("with guard_card_access on the same card is accepted on an Intel Mac")
def _t_intel_guarded(st):
    """The guard is what the refusal asks for."""
    assert _install_on(st, {"guard_card_access": True}, INTEL_MAC) == ["guard_card_access"]


@then("with none on it is accepted on Apple silicon and on Linux x86_64")
def _t_other_hosts(st):
    """Only an Intel Mac is refused (CI's Linux runners are x86_64 too)."""
    assert _install_on(st, {}, APPLE_SILICON) == [] and _install_on(st, {}, LINUX_X86) == []


@when(parsers.parse("{name} is installed for PCI device {dev} on a tinygrad whose files are not 0.14.0's"))
def _w_install_bad_files(st, name, dev):
    """One switch on, tinygrad's files differing."""
    _install(st, {name: True}, dev, files_ok=False)


def _names(text):
    """The switch names of a step: "a", "a and b" or "a, b and c"."""
    return [n.strip() for n in text.replace(" and ", ", ").split(",") if n.strip()]


@when(parsers.re(r"(?P<names>[\w, ]+?) (?:is|are) installed for PCI device (?P<dev>[0-9a-f]{4})$"))
def _w_install(st, names, dev):
    """The named switches on (one, or several joined by commas and "and")."""
    _install(st, dict.fromkeys(_names(names), True), dev)


@when(parsers.parse("the card boots with {name} on"))
def _w_boot(st, name):
    """install() for the card, then the falcon nvdev builds (NV_FLCN, or NV_FLCN_COT on GB20x) prepared and
    started as NVDev.__init__ does (nvdev.py:85-86); keeps the falcon and what was raised."""
    card = st["card"]
    st["ip"], st["nvdev"], st["ops_nv"] = fake_modules(card)
    _install(st, dict.fromkeys((n.strip() for n in name.split(" and ")), True), st["device"])
    assert st["error"] is None, st["error"]
    dev = types.SimpleNamespace(
        pci_dev=card, wreg=card.wreg, rreg=card.rreg, chip_name=st["chip"], fmc_boot=st["chip"] == "GB203"
    )
    cls = st["nvdev"].NV_FLCN_COT if dev.fmc_boot else st["nvdev"].NV_FLCN
    st["flcn"] = cls(dev)
    st["dev"] = dev
    st["booted_at"] = None
    try:
        st["flcn"].init_sw()
        st["flcn"].init_hw()
        st["booted_at"] = len(card.events)
    except O.OverrideError as e:
        st["error"] = e


@given("the helper's trace is on for the boot overrides")
def _g_trace(st):
    """EMFDTD_TINYGPU_TRACE names a file in the scenario's folder (no atexit hook)."""
    st["trace"] = st["tmp"] / "trace.jsonl"
    T.start(environ={T.ENV: str(st["trace"])}, sync=os.fsync, at_exit=False, mode="test")


def _trace(st):
    """The trace file's lines as dicts, by phase."""
    return [json.loads(line) for line in st["trace"].read_text().splitlines()]


@then(
    "the trace's boot override lines are sysmem_flush_page, pcie_link_pin, bus_master_off_at_close and "
    "flush_cleared"
)
def _t_trace_lines(st):
    """One line each, in the order the boot and the unload reached them."""
    T.stop()
    want = ["sysmem_flush_page", "pcie_link_pin", "bus_master_off_at_close", "flush_cleared"]
    assert [r["phase"] for r in _trace(st)][1:] == want


@then("the bus_master_off_at_close line has PCI_COMMAND 0x0406 before, 0x0402 after and PCI Status 0x0010")
def _t_trace_bus_master(st):
    """The close's command and status, as hex."""
    row = next(r for r in _trace(st) if r["phase"] == "bus_master_off_at_close")
    assert (row["command_before"], row["command_after"], row["pci_status"]) == (
        "0x0406",
        "0x0402",
        "0x0010",
    ), row


def _after_unload(st):
    """The card's events after the GSP's unload."""
    ev = st["card"].events
    return ev[ev.index(("gsp unload",)) + 1 :]


@when("the card leaves the bus before tinygrad unloads it cleanly at exit")
def _w_gone_unload(st):
    """Every config register reads all ones from now on; then NVDev.fini's order (nvdev.py:89)."""
    card = st["card"]
    card.config = dict.fromkeys(card.config, 0xFFFF)
    card.events.append(("gsp unload",))
    st["flcn"].fini_hw()


@then(
    "after the GSP's unload the card saw PCI_COMMAND written 0x0402 and read back, then 0 written to "
    "0x100c40, then 0 written to 0x100c10"
)
def _t_close_order(st):
    """Bus master off first (written, read back), then the flush registers."""
    after = [
        e
        for e in _after_unload(st)
        if e[0] in ("config write", "register write") or e == ("config read", 0x04, 2)
    ]
    assert after[:3] == [
        ("config read", 0x04, 2),
        ("config write", 0x04, 0x0402, 2),
        ("config read", 0x04, 2),
    ], after
    assert [e for e in after if e[0] == "register write"] == [
        ("register write", FLUSH_HI, 0),
        ("register write", FLUSH_LO, 0),
    ], after


@then("no flush register was written after the GSP's unload while bus mastering was on")
def _t_no_flush_while_master(st):
    """Every flush register write comes after the PCI_COMMAND write that cleared bit 2."""
    after = _after_unload(st)
    off = after.index(("config write", 0x04, 0x0402, 2))
    assert not [e for e in after[:off] if e[0] == "register write"], after


@then("nothing was written to the card after the GSP's unload")
def _t_nothing_after_unload(st):
    """No config write and no register write."""
    assert not [e for e in _after_unload(st) if e[0] in ("config write", "register write")], _after_unload(st)


@then(
    "the helper logged that bus mastering and the flush registers were left alone because PCI_COMMAND reads "
    "0xffff"
)
def _t_logged_gone_close(st):
    """Said once."""
    assert any("PCI_COMMAND reads 0xffff" in line and "left" in line for line in st["log"]), st["log"]


@then(
    "the sysmem_flush_page line has _HI 0x0 -> 0x12 and _ADDR 0x0 -> 0x34567890, and the pin line 0x4 -> 0x23"
)
def _t_trace_values(st):
    """Old and new values, as numbers."""
    rows = {r["phase"]: r for r in _trace(st)}
    f, pin = rows["sysmem_flush_page"], rows["pcie_link_pin"]
    assert (f["hi_old"], f["hi_new"], f["addr_old"], f["addr_new"]) == (0, 0x12, 0, 0x34567890), f
    assert f["page"] == 0x123456789000 and (pin["control_old"], pin["control_new"]) == (0x4, 0x23), pin


@when("tinygrad unloads the card cleanly at exit")
def _w_unload(st):
    """NVDev.fini's order (nvdev.py:89): the GSP's unload, then the falcon's fini_hw."""
    st["card"].events.append(("gsp unload",))
    st["flcn"].fini_hw()


@when("tinygrad's GSP unload at exit fails")
def _w_unload_fails(st):
    """NVDev.fini's loop (nvdev.py:89, `for ip in [self.gsp, self.flcn]: ip.fini_hw()`) with a GSP whose
    unload raises, as tinygrad's does when the GSP does not answer (ip.py:87-91)."""

    def gsp_unload():
        """The GSP's fini_hw, timing out."""
        raise RuntimeError("Timeout waiting for RPC response for command 4097")

    with pytest.raises(RuntimeError):
        for fini_hw in (gsp_unload, st["flcn"].fini_hw):
            fini_hw()


@when("the card's device is built with refuse_warm_open on")
def _w_build(st):
    """install() with refuse_warm_open, then ops_nv's NVDev built on the card, as PCIIface does."""
    card = st["card"]
    st["ip"], st["nvdev"], st["ops_nv"] = fake_modules(card)
    _install(st, {"refuse_warm_open": True}, st["device"])
    assert st["error"] is None, st["error"]
    try:
        st["built"] = st["ops_nv"].NVDev(card)
    except O.OverrideError as e:
        st["error"] = e


@when("sysmem_flush_page, pcie_link_pin and refuse_warm_open are turned on for the Ada card")
def _w_turn_on(st):
    """--override for the three switches, with a recording download."""
    M.set_overrides(
        st["cache"],
        st["ada"],
        ["sysmem_flush_page=on", "pcie_link_pin=on", "refuse_warm_open=on"],
        prefetch=lambda: st["downloads"].append(1),
    )


# ---- thens ---------------------------------------------------------------------------------
@then(
    "its description names gsp_fw_570_190 off, gsp_resident_at_exit off, bus_master_off_at_exit off, "
    "sysmem_flush_page on, pcie_link_pin off, refuse_warm_open off, guard_card_access off, card_sensors off, "
    "card_power_page off, card_temp_control off and guard_unwatched off"
)
def _t_describe(st):
    """All eleven, in OVERRIDES' order."""
    assert O.describe(st["flags"]) == (
        "gsp_fw_570_190 off, gsp_resident_at_exit off, bus_master_off_at_exit off, sysmem_flush_page on, "
        "pcie_link_pin off, refuse_warm_open off, guard_card_access off, card_sensors off, "
        "card_power_page off, card_temp_control off, guard_unwatched off"
    )
    assert O.enabled(st["flags"]) == ["sysmem_flush_page"]


class _OpenedCard:
    """A stand-in for the TinyGPU device tinygrad opened: finalize() runs NVDev.fini's loop (nvdev.py:89,
    `for ip in [self.gsp, self.flcn]: ip.fini_hw()`) over the overrides' GSP and falcon classes on the fake
    card, as tinygrad's device finalize reaches it (tinygrad/device.py:57)."""

    def __init__(self, st):
        """The scenario's booted falcon and device."""
        self.st = st

    def finalize(self):
        """The GSP's fini_hw (with gsp_resident_at_exit it returns without unloading), then the falcon's."""
        st = self.st
        st["card"].events.append(("gsp fini",))
        for ip in (st["nvdev"].NV_GSP(st["dev"]), st["flcn"]):
            ip.fini_hw()


class _DeviceTable(dict):
    """A stand-in for tinygrad's Device (tinygrad/device.py): a lookup by name and the set of opened names
    its atexit handler finalizes."""


@when("tinygrad closes the card at exit with its GSP left resident")
def _w_close_resident(st):
    """The helper's unload after serving (__main__.unload_exit_status, which calls quiesce.finalize_devices)
    on a stand-in for tinygrad's device module holding the one opened card, whose finalize is NVDev.fini's
    order on a GB20x card; keeps the helper's exit status."""
    table = _DeviceTable(NV=_OpenedCard(st))
    table._opened_devices = {"NV"}
    modules = {"tinygrad.device": types.SimpleNamespace(Device=table)}
    st["exit_status"] = M.unload_exit_status(st["log"].append, None, modules=modules)
    assert table._opened_devices == set(), table._opened_devices  # nothing left for tinygrad's atexit


class _UnloadsCleanly:
    """A stand-in for the opened TinyGPU device whose finalize is NVDev.fini's order on an Ada card
    (nvdev.py:89): the GSP's unload, which succeeds, then the overrides' falcon fini_hw."""

    def __init__(self, st):
        """The scenario's booted falcon."""
        self.st = st

    def finalize(self):
        """The GSP's unload, then the falcon's fini_hw."""
        _w_unload(self.st)


@when("the helper's unload after serving unloads the card cleanly")
def _w_helper_unload_clean(st):
    """The helper's unload after serving (__main__.unload_exit_status) on a stand-in for tinygrad's device
    module holding the one opened Ada card, whose GSP unload succeeds; keeps the helper's exit status."""
    table = _DeviceTable(NV=_UnloadsCleanly(st))
    table._opened_devices = {"NV"}
    modules = {"tinygrad.device": types.SimpleNamespace(Device=table)}
    st["exit_status"] = M.unload_exit_status(st["log"].append, None, modules=modules)
    assert table._opened_devices == set(), table._opened_devices


@when("the card's PCI_COMMAND reads 0xffff from now on")
def _w_command_gone(st):
    """The card has left the bus: its PCI_COMMAND reads all ones (writes are recorded, never take)."""
    st["card"].config[0x04] = 0xFFFF
    st["card"].command_ignores = True


@then(parsers.parse("the helper's exit status after serving is {status:d}"))
def _t_exit_status(st, status):
    """The status the helper exits with once serving is over (0, or 71: the card's close failed)."""
    assert st["exit_status"] == status, (st["exit_status"], st["log"])


def _after_fini(st):
    """The card's events after the GSP's fini."""
    ev = st["card"].events
    return ev[ev.index(("gsp fini",)) + 1 :]


@then("after the GSP's fini the card saw PCI_COMMAND written 0x0402 and read back, and no register written")
def _t_resident_bm_off(st):
    """Bus master off (read, written with bit 2 clear, read back) after the GSP was left resident; no
    register write."""
    after = _after_fini(st)
    writes = [e for e in after if e[0] in ("config write", "register write")]
    assert writes == [("config write", 0x04, 0x0402, 2)], after
    i = after.index(("config write", 0x04, 0x0402, 2))
    assert after[i - 1] == ("config read", 0x04, 2) and after[i + 1] == ("config read", 0x04, 2), after


@then("after the GSP's fini the card saw no config or register write")
def _t_resident_bm_on(st):
    """The resident close as it was: nothing written."""
    after = _after_fini(st)
    assert not [e for e in after if e[0] in ("config write", "register write")], after


@given("a kernel cache with a Blackwell card and an Ada card set up")
def _g_two_cards(st):
    """Records for a GB203 and an AD106 card (synthetic uuids)."""
    st["cache"] = st["tmp"] / "cache"
    st["blackwell"], st["ada"] = "746710de2c05aaaa", "746710de2803aaaa"
    for uuid, arch in ((st["blackwell"], "sm_120"), (st["ada"], "sm_89")):
        K.update_card_record(st["cache"], uuid, {"arch": arch})


@when("bus_master_off_at_exit is turned on with gsp_resident_at_exit for the Blackwell card")
def _w_bm_on(st):
    """--override gsp_resident_at_exit=on --override bus_master_off_at_exit=on (no download)."""
    M.set_overrides(
        st["cache"],
        st["blackwell"],
        ["gsp_resident_at_exit=on", "bus_master_off_at_exit=on"],
        prefetch=lambda: None,
    )


@then(
    parsers.parse('turning bus_master_off_at_exit on alone for the Blackwell card is refused naming "{text}"')
)
def _t_bm_alone_refused(st, text):
    """Without the resident GSP the switch is refused at setup; nothing is recorded."""
    with pytest.raises(O.OverrideError, match=text):
        M.set_overrides(st["cache"], st["blackwell"], ["bus_master_off_at_exit=on"], prefetch=lambda: None)
    assert not K.card_record(st["cache"], st["blackwell"]).get("overrides")


@then(
    parsers.parse(
        'turning gsp_resident_at_exit off on the Blackwell card with both on is refused naming "{text}"'
    )
)
def _t_resident_off_refused(st, text):
    """Turning the resident GSP off alone would leave the switch on without it: refused, the record kept."""
    both = {"gsp_resident_at_exit": True, "bus_master_off_at_exit": True}
    K.update_card_record(st["cache"], st["blackwell"], {"overrides": dict(both)})
    with pytest.raises(O.OverrideError, match=text):
        M.set_overrides(st["cache"], st["blackwell"], ["gsp_resident_at_exit=off"], prefetch=lambda: None)
    assert K.card_record(st["cache"], st["blackwell"])["overrides"] == both


@then("turning both off on the Blackwell card is recorded")
def _t_both_off(st):
    """Both switches off together is allowed."""
    M.set_overrides(
        st["cache"],
        st["blackwell"],
        ["gsp_resident_at_exit=off", "bus_master_off_at_exit=off"],
        prefetch=lambda: None,
    )
    flags = K.card_record(st["cache"], st["blackwell"])["overrides"]
    assert flags == {"gsp_resident_at_exit": False, "bus_master_off_at_exit": False}, flags


@then(
    "the overrides check fails for a Blackwell record with bus_master_off_at_exit on and "
    "gsp_resident_at_exit off"
)
def _t_check_bm_alone(st):
    """A record written by hand (or an older experiment build) is caught by --tinygpu-check too."""
    from tinygpu_helper import checks as C

    cache, card = st["tmp"] / "alone-cache", {"uuid": "746710de2c05cccc", "device": "2c05"}
    K.update_card_record(
        cache, card["uuid"], {"arch": "sm_120", "overrides": {"bus_master_off_at_exit": True}}
    )
    row = C.check_overrides(cache, [card], files_bad=[])
    assert not row["ok"] and "gsp_resident_at_exit" in row["detail"], row


@then("NV_GSP and NV_FLCN_COT are replaced, and NV_FLCN and ops_nv's NVDev are tinygrad's own")
def _t_gsp_and_cot(st):
    """The resident switch's GSP class and this switch's falcon class; the Ada falcon and the device class
    untouched."""
    assert st["error"] is None, st["error"]
    fetch, gsp, flcn, cot, nvdev = _seams(st)
    b_fetch, b_gsp, b_flcn, b_cot, b_nvdev = st["before"]
    assert (fetch, flcn, nvdev) == (b_fetch, b_flcn, b_nvdev)
    assert gsp is not b_gsp and issubclass(gsp, b_gsp)
    assert cot is not b_cot and issubclass(cot, b_cot)


@then(
    "with card_power_page and bus_master_off_at_exit both on, the falcon's close would be "
    "bus_master_off_at_exit's"
)
def _t_close_switch(st):
    """Should the pair ever be allowed, the close keeps this switch's chip check, FAILED line and trace."""
    assert O.close_switch(["card_power_page", "bus_master_off_at_exit"]) == "bus_master_off_at_exit"
    assert O.close_switch(["card_power_page"]) == "card_power_page"
    assert O.close_switch(["gsp_resident_at_exit"]) is None


@then(parsers.parse('turning bus_master_off_at_exit on for the Ada card is refused naming "{text}"'))
def _t_bm_ada(st, text):
    """Not a GB20x card: refused, nothing recorded."""
    with pytest.raises(O.OverrideError, match=text):
        M.set_overrides(st["cache"], st["ada"], ["bus_master_off_at_exit=on"], prefetch=lambda: None)
    assert not K.card_record(st["cache"], st["ada"]).get("overrides")


def _set_and_hear(st, capsys, settings):
    """set_overrides for the Blackwell card (no download); keeps what it said on stderr in st["said"]."""
    capsys.readouterr()
    M.set_overrides(st["cache"], st["blackwell"], settings, prefetch=lambda: None)
    st["said"] = capsys.readouterr().err


@when("gsp_resident_at_exit is turned on for the Blackwell card")
def _w_resident_on(st, capsys):
    """--override gsp_resident_at_exit=on alone, as setup.sh passes it."""
    _set_and_hear(st, capsys, ["gsp_resident_at_exit=on"])


@when(
    "the helper runs as setup.sh's override step runs it, turning gsp_resident_at_exit on for the "
    "Blackwell card"
)
def _w_setup_step(st):
    """`python -m tinygpu_helper --override gsp_resident_at_exit=on --card UUID --cache CACHE`, setup.sh's
    step 4 (the package on PYTHONPATH, user site off, run from an empty folder), in a process of its own."""
    run = st["tmp"] / "run"
    run.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("EMFDTD_")}
    env.update(PYTHONPATH=str(PKG_ROOT), PYTHONNOUSERSITE="1")
    st["proc"] = subprocess.run(
        [
            sys.executable, "-m", "tinygpu_helper", "--override", "gsp_resident_at_exit=on",
            "--card", st["blackwell"], "--cache", str(st["cache"]),
        ],
        cwd=run, env=env, capture_output=True, text=True, timeout=120, check=False,
    )  # fmt: skip


@then("the helper process exited 0")
def _t_proc_ok(st):
    """The override step succeeded."""
    assert st["proc"].returncode == 0, (st["proc"].stdout, st["proc"].stderr)


@then(parsers.parse('the helper process\'s stderr says "{text}"'))
def _t_proc_stderr(st, text):
    """The added switch is said on stderr, the stream setup.sh does not discard."""
    assert text in st["proc"].stderr, st["proc"].stderr


@then("setup.sh's override step runs that command with its stdout discarded and its stderr shown")
def _t_setup_step_form(st):
    """setup.sh's step 4 is that helper command, stdout to /dev/null and stderr left alone, so the line is
    seen."""
    script = (PKG_ROOT.parent.parent.parent / "scripts" / "tinygpu" / "setup.sh").read_text()
    line = 'helper $OVERRIDES --card "$CARD" --cache "$CACHE" >/dev/null ||'
    assert line in script, "setup.sh's override step changed: does the helper's stderr still reach the user?"
    assert '-m tinygpu_helper "$@"' in script


@when("gsp_resident_at_exit is turned on with bus_master_off_at_exit off for the Blackwell card")
def _w_resident_on_bm_off(st, capsys):
    """--override gsp_resident_at_exit=on --override bus_master_off_at_exit=off in one call."""
    _set_and_hear(st, capsys, ["gsp_resident_at_exit=on", "bus_master_off_at_exit=off"])


@given("the Blackwell card's record has gsp_resident_at_exit on, written by a setup from before the switch")
def _g_old_resident_record(st):
    """The record an older setup.sh wrote: gsp_resident_at_exit on, no bus_master_off_at_exit key at all."""
    K.update_card_record(st["cache"], st["blackwell"], {"overrides": {"gsp_resident_at_exit": True}})


@when("card_sensors is turned on for the Blackwell card")
def _w_sensors_on(st, capsys):
    """--override card_sensors=on, an unrelated switch."""
    _set_and_hear(st, capsys, ["card_sensors=on"])


@then(
    parsers.parse(
        "the Blackwell card's record says gsp_resident_at_exit on and bus_master_off_at_exit {state}"
    )
)
def _t_resident_bm_record(st, state):
    """Both switches recorded, bus_master_off_at_exit with the state the scenario names."""
    flags = K.card_record(st["cache"], st["blackwell"])["overrides"]
    assert flags.get("gsp_resident_at_exit") is True, flags
    assert flags.get("bus_master_off_at_exit") is (state == "on"), flags


@then(parsers.parse('setting the overrides said "{text}"'))
def _t_said(st, text):
    """The added switch is said on stderr (setup.sh discards the helper's stdout and echoes only what was
    typed)."""
    assert text in st["said"], st["said"]


@then("setting the overrides said nothing about bus_master_off_at_exit")
def _t_said_nothing(st):
    """No default applied, so nothing to say."""
    assert "bus_master_off_at_exit" not in st["said"], st["said"]


@then("the Blackwell card's record has no bus_master_off_at_exit key")
def _t_no_bm_key(st):
    """The record stays readable by a build from before the switch."""
    flags = K.card_record(st["cache"], st["blackwell"])["overrides"]
    assert "bus_master_off_at_exit" not in flags and flags.get("card_sensors") is True, flags


@then("the Blackwell card's record has gsp_resident_at_exit on and no bus_master_off_at_exit key")
def _t_resident_no_bm_key(st):
    """A repeat of the resident switch writes nothing new: the record stays readable by an older build."""
    flags = K.card_record(st["cache"], st["blackwell"])["overrides"]
    assert flags == {"gsp_resident_at_exit": True}, flags


@given("the switch list of a build from before bus_master_off_at_exit")
def _g_old_switch_list(st, monkeypatch):
    """OVERRIDES as a build from before the switch had it: the same list without bus_master_off_at_exit."""
    old = {k: v for k, v in O.OVERRIDES.items() if k != "bus_master_off_at_exit"}
    monkeypatch.setattr(O, "OVERRIDES", old)


@then(parsers.parse('a record with bus_master_off_at_exit false is refused naming "{text}"'))
def _t_old_refuses(st, text):
    """Expected, not a bug: an unknown key stops the run, even set to false (fail closed)."""
    with pytest.raises(O.OverrideError, match=text):
        O.parse_flags({"gsp_resident_at_exit": True, "bus_master_off_at_exit": False})


@then("that build's overrides check fails for a Blackwell card whose record holds it")
def _t_old_check_fails(st):
    """--tinygpu-check (and so the farm doctor) of an older build fails on the record, naming the key."""
    from tinygpu_helper import checks as C

    cache, card = st["tmp"] / "old-cache", {"uuid": "746710de2c05bbbb", "device": "2c05"}
    K.update_card_record(
        cache,
        card["uuid"],
        {"arch": "sm_120", "overrides": {"gsp_resident_at_exit": True, "bus_master_off_at_exit": False}},
    )
    row = C.check_overrides(cache, [card], files_bad=[])
    assert not row["ok"] and "bus_master_off_at_exit" in row["detail"], row


@then("this build refuses a record naming an unknown switch future_switch set to false the same way")
def _t_unknown_refused(st, monkeypatch):
    """The decision pinned for this build too: unknown keys are refused, never ignored."""
    monkeypatch.undo()
    assert "bus_master_off_at_exit" in O.OVERRIDES
    with pytest.raises(O.OverrideError, match="future_switch"):
        O.parse_flags({"future_switch": False})


@then(
    "PCI_COMMAND is offset 0x04, Bus Master Enable is bit 2 (mask 0x4) and Memory Space is bit 1 (mask 0x2)"
)
def _t_pci_values(st):
    """The PCI Local Bus Specification 3.0's values (section 6.1, Figure 6-1; section 6.2.2), written out here
    from the spec, not from pci_regs."""
    from tinygpu_helper import pci_regs as R

    assert (R.PCI_COMMAND, R.PCI_COMMAND_MASTER_BIT, R.PCI_COMMAND_MASTER) == (0x04, 2, 0x4)
    assert (R.PCI_COMMAND_MEMORY_BIT, R.PCI_COMMAND_MEMORY) == (1, 0x2)
    assert (R.PCI_VENDOR_ID, R.PCI_STATUS, R.CONFIG_ABSENT) == (0x00, 0x06, 0xFFFF)
    assert (R.PCI_CAPABILITY_LIST, R.PCI_STATUS_CAP_LIST_BIT, R.PCI_STATUS_CAP_LIST) == (0x34, 4, 0x10)


@then(
    "the overrides, the quiesce and the card access guard use pci_regs' objects, and no other helper module "
    "defines them"
)
def _t_pci_one_definition(st):
    """One definition: no module other than pci_regs assigns them (the source scan is the check: an `is` test
    cannot tell, small ints are shared objects in CPython), and the modules hold pci_regs' values."""
    import re

    from tinygpu_helper import access_guard as A
    from tinygpu_helper import pci_regs as R
    from tinygpu_helper import quiesce as Q

    assert (O.PCI_COMMAND, O.PCI_COMMAND_MASTER, Q.PCI_COMMAND, Q.PCI_COMMAND_MASTER) == (
        R.PCI_COMMAND,
        R.PCI_COMMAND_MASTER,
        R.PCI_COMMAND,
        R.PCI_COMMAND_MASTER,
    )
    assert A.PCI_VENDOR_ID == R.PCI_VENDOR_ID == Q.PCI_VENDOR_ID
    names = (
        r"^(PCI_VENDOR_ID|PCI_COMMAND|PCI_COMMAND_MASTER|PCI_COMMAND_MEMORY|PCI_STATUS|PCI_STATUS_CAP_LIST"
        r"|PCI_CAPABILITY_LIST|CONFIG_ABSENT)\s*="
    )
    files = [p for p in (PKG_ROOT / "tinygpu_helper").glob("*.py") if p.name != "pci_regs.py"]
    defined = [p.name for p in files if re.search(names, p.read_text(), re.M)]
    assert defined == [], defined


@then(parsers.parse('it is refused naming "{a}" and "{b}", and every module is unchanged'))
def _t_refused(st, a, b):
    """Refused before any seam changed."""
    assert st["error"] is not None and a in str(st["error"]) and b in str(st["error"]), st["error"]
    assert _seams(st) == st["before"]


@then("nvdev builds both falcon classes from the overrides' subclasses")
def _t_falcons(st):
    """NV_FLCN and NV_FLCN_COT replaced by subclasses of tinygrad's."""
    ip, nvdev = st["ip"], st["nvdev"]
    assert nvdev.NV_FLCN is not ip.NV_FLCN and issubclass(nvdev.NV_FLCN, ip.NV_FLCN)
    assert nvdev.NV_FLCN_COT is not ip.NV_FLCN_COT and issubclass(nvdev.NV_FLCN_COT, ip.NV_FLCN_COT)


@then("nvdev's GSP class, ip's firmware fetch and ops_nv's NVDev are unchanged")
def _t_rest_unchanged(st):
    """Only the falcon seams moved."""
    before, now = st["before"], _seams(st)
    assert (now[0], now[1], now[4]) == (before[0], before[1], before[4])


@then("its record says all three on and nothing was downloaded")
def _t_record(st):
    """Recorded per card; no firmware fetch for these switches."""
    assert K.card_record(st["cache"], st["ada"])["overrides"] == {
        "sysmem_flush_page": True,
        "pcie_link_pin": True,
        "refuse_warm_open": True,
    }
    assert st["downloads"] == []


@then("turning sysmem_flush_page on for the Blackwell card is refused")
def _t_bw_flush_refused(st):
    """GB20x flushes through other registers."""
    with pytest.raises(O.OverrideError, match="GB20x"):
        M.set_overrides(st["cache"], st["bw"], ["sysmem_flush_page=on"], prefetch=lambda: None)
    assert not K.card_record(st["cache"], st["bw"]).get("overrides")


@then("turning pcie_link_pin on for the Blackwell card is refused")
def _t_bw_pin_refused(st):
    """The pin was tried only on an AD106; GB20x cards boot through their FSP and stay untested."""
    with pytest.raises(O.OverrideError, match="GB20x"):
        M.set_overrides(st["cache"], st["bw"], ["pcie_link_pin=on"], prefetch=lambda: None)
    assert not K.card_record(st["cache"], st["bw"]).get("overrides")


@then("turning refuse_warm_open on for the Blackwell card is recorded")
def _t_bw_ok(st):
    """The warm refusal does not depend on the architecture."""
    got = M.set_overrides(st["cache"], st["bw"], ["refuse_warm_open=on"], prefetch=lambda: None)
    assert got == {"refuse_warm_open": True}


def _boot_events(st):
    """The card's events up to the end of the boot (or all of them after a refusal)."""
    ev = st["card"].events
    return ev if st["booted_at"] is None else ev[: st["booted_at"]]


@then(
    "the card saw the page allocated and zeroed in init_sw, then 0x12 written to 0x100c40, then 0x34567890 "
    "written to 0x100c10, then both read back, then the first falcon reset"
)
def _t_flush_order(st):
    """tinygrad's init_sw, the page, then in init_hw: the old values read, _HI then _ADDR written, both read
    back, and only then tinygrad's init_hw (its first falcon reset)."""
    assert st["error"] is None, st["error"]
    assert _boot_events(st) == [
        ("tinygrad init_sw",),
        ("alloc sysmem", 0x1000),
        ("page zeroed",),
        ("register read", FLUSH_HI),
        ("register read", FLUSH_LO),
        ("register write", FLUSH_HI, 0x12),
        ("register write", FLUSH_LO, 0x34567890),
        ("register read", FLUSH_HI),
        ("register read", FLUSH_LO),
        ("falcon reset",),
    ]


@then(parsers.parse('the helper logged "{text}"'))
def _t_logged(st, text):
    """That exact line."""
    assert _logged(st, text), st["log"]


@then("the page is still referenced after the falcon object is gone")
def _t_kept(st):
    """The module keeps the page: a falcon (or NVDev) dropped by a failed boot does not free it."""
    ref = weakref.ref(st["card"].pages[0])
    st["card"].pages.clear()
    del st["flcn"]
    gc.collect()
    assert ref() is not None


@then(parsers.parse('the boot is refused naming "{a}" and "{b}"'))
def _t_boot_refused2(st, a, b):
    """The OverrideError names both."""
    assert st["error"] is not None and a in str(st["error"]) and b in str(st["error"]), st["error"]


@then(parsers.re(r'the boot is refused naming "(?P<a>[^"]+)"$'))
def _t_boot_refused1(st, a):
    """The OverrideError names it."""
    assert st["error"] is not None and a in str(st["error"]), st["error"]


@then("the first falcon reset never happened")
def _t_no_reset(st):
    """tinygrad's init_hw was not reached."""
    assert ("falcon reset",) not in st["card"].events


@then("no register was written")
def _t_no_register_write(st):
    """No BAR0 write at all."""
    assert not [e for e in st["card"].events if e[0] == "register write"], st["card"].events


@then("no config register was written")
def _t_no_config_write(st):
    """No config write at all."""
    assert not [e for e in st["card"].events if e[0] == "config write"], st["card"].events


@then("after the GSP's unload the card saw 0 written to 0x100c40, then 0 written to 0x100c10")
def _t_zeroed(st):
    """The writes after the unload: _HI then _ADDR back to 0."""
    ev = st["card"].events
    after = ev[ev.index(("gsp unload",)) + 1 :]
    assert [e for e in after if e[0] == "register write"] == [
        ("register write", FLUSH_HI, 0),
        ("register write", FLUSH_LO, 0),
    ], after


@then("no register was written after the boot")
def _t_nothing_after(st):
    """The flush registers keep the page's address (the falcon's fini_hw never ran)."""
    assert st["card"].events[st["booted_at"] :] == []
    assert st["card"].regs[FLUSH_LO] == 0x34567890


@then(
    parsers.re(
        r"the card saw (?P<value>0x[0-9a-f]+) written to Link Control 2 before "
        r"(?P<what>the first falcon reset|its FSP boot), and read back with Link Status"
    )
)
def _t_pinned(st, value, what):
    """The capability walked, Link Status and Link Control 2 read, the pin written, both read back, then
    tinygrad's init_hw."""
    assert st["error"] is None, st["error"]
    first = ("falcon reset",) if what == "the first falcon reset" else ("fsp boot",)
    ev = _boot_events(st)
    i = ev.index(("config write", LNKCTL2, int(value, 16), 2))
    assert ev[i + 1 :] == [("config read", LNKCTL2, 2), ("config read", LNKSTA, 2), first], ev
    assert ev[i - 2 : i] == [("config read", LNKSTA, 2), ("config read", LNKCTL2, 2)], ev
    assert [e for e in ev if e[0].endswith("write")] == [("config write", LNKCTL2, int(value, 16), 2)]


@then(parsers.parse('the build is refused naming "{a}" and "{b}"'))
def _t_build_refused(st, a, b):
    """The OverrideError names both."""
    assert st["error"] is not None and a in str(st["error"]) and b in str(st["error"]), st["error"]


@then("the card was neither reset nor had its PCI_COMMAND written, and tinygrad's early init never ran")
def _t_untouched_warm(st):
    """Only the WPR2 read reached the card."""
    assert st["card"].events == [("register read", O.NV_PFB_PRI_MMU_WPR2_ADDR_HI)], st["card"].events


@then("tinygrad's early init ran")
def _t_early_init(st):
    """The WPR2 read, then tinygrad's own early init."""
    ev = st["card"].events
    assert ev[:2] == [("register read", O.NV_PFB_PRI_MMU_WPR2_ADDR_HI), ("tinygrad early init",)], ev
    assert ("pci reset",) not in ev


REAL_CHECK = """
import json
from tinygpu_helper import overrides as O
from tinygrad.runtime.support.nv import ip, nvdev
from tinygrad.runtime import ops_nv
from tinygrad.runtime.autogen import nv_regs
bad = O.check_files()
flags = dict.fromkeys(("sysmem_flush_page", "pcie_link_pin", "refuse_warm_open", "guard_card_access"), True)
names = O.install(flags, "2803")
from tinygrad.runtime.support import system
from tinygpu_helper import access_guard as G
sub = lambda a, b: a is not b and issubclass(a, b)
is_guard = lambda cls, n: getattr(cls.__dict__.get(n), "emfdtd_guard", False)
guarded = all(is_guard(system.RemotePCIDevice, n) for n in G.GUARDED + G.REFUSE_ONLY)
apl = system.APLRemotePCIDevice
inherited = not any(n in apl.__dict__ for n in G.GUARDED) and is_guard(apl, "alloc_sysmem")
cmds = [int(system.RemoteCmd.MMIO_READ), int(system.RemoteCmd.MMIO_WRITE)]
import inspect
own = lambda cls, n: n in cls.__dict__
hs = inspect.signature(ip.NV_FLCN.execute_hs).parameters
q = inspect.signature(ip.NVRpcQueue.__init__).parameters
bt = (own(ip.NV_FLCN, "execute_hs") and list(hs)[:2] == ["self", "base"] and "mailbox" in hs
      and own(ip.NVRpcQueue, "__init__") and list(q) == ["self", "gsp", "view", "completion_q_view"]
      and own(system.RemotePCIDevice, "reset") and own(system.APLRemotePCIDevice, "alloc_sysmem")
      and "self.sec2" in inspect.getsource(ip.NV_FLCN.init_hw))
print(json.dumps({"bad": bad, "names": names, "guarded": guarded, "inherited": inherited, "cmds": cmds,
                  "bt": bt,
                  "flcn": sub(nvdev.NV_FLCN, ip.NV_FLCN), "cot": sub(nvdev.NV_FLCN_COT, ip.NV_FLCN_COT),
                  "gsp": sub(nvdev.NV_GSP, ip.NV_GSP) and own(nvdev.NV_GSP, "fini_hw"),
                  "nvdev": sub(ops_nv.NVDev, nvdev.NVDev), "early": callable(nvdev.NVDev._early_ip_init),
                  "wpr2": nv_regs.dev_fb.tu102["NV_PFB_PRI_MMU_WPR2_ADDR_HI"][1]}))
"""


@given("the helper's Python with tinygrad 0.14.0 (EMFDTD_TINYGPU_PYTHON) for the boot overrides")
def _g_real(st):
    """Skipped without it (CI has no tinygrad)."""
    st["python"] = os.environ.get("EMFDTD_TINYGPU_PYTHON")
    if not st["python"]:
        pytest.skip("needs EMFDTD_TINYGPU_PYTHON (a Python with tinygrad 0.14.0); no card is opened")


@when("the boot overrides are installed there for an AD106 PCI id without opening a card")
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


@then(
    "nvdev builds NV_FLCN and NV_FLCN_COT from the overrides' subclasses and ops_nv builds the "
    "overrides' NVDev"
)
def _t_real(st):
    """The seams exist as the overrides expect, and tinygrad's files are 0.14.0's."""
    r = st["real"]
    names = ["sysmem_flush_page", "pcie_link_pin", "refuse_warm_open", "guard_card_access"]
    assert r["bad"] == [] and r["names"] == names, r
    assert r["flcn"] and r["cot"] and r["nvdev"] and r["early"], r
    # with sysmem_flush_page on, NV_GSP is the overrides' subclass too (bus master off after a failed unload)
    assert r["gsp"], r
    # the guard wraps RemotePCIDevice, whose five methods TinyGPU's APLRemotePCIDevice inherits unchanged
    assert r["guarded"] and r["inherited"] and r["cmds"] == [6, 7], r
    # boot_trace.py's hook targets: execute_hs(self, base, ...), the queue's completion view, the reset,
    # TinyGPU's own alloc_sysmem, and init_hw naming self.sec2 (how the booter is told from FWSEC)
    assert r["bt"], r


@then("RemotePCIDevice's requests are the card-access guard's, inherited unchanged by TinyGPU's device")
def _t_real_guard(st):
    """Checked in _t_real's process; said here so the scenario names it."""
    assert st["real"]["guarded"] and st["real"]["inherited"], st["real"]


@then("tinygrad's own WPR2 register is at 0x1fa828")
def _t_real_wpr2(st):
    """The address the warm refusal reads is the one tinygrad's own check reads (nvdev.py:105)."""
    assert st["real"]["wpr2"] == O.NV_PFB_PRI_MMU_WPR2_ADDR_HI == 0x1FA828


@then(
    "after the GSP's unload the card saw PCI_COMMAND written 0x0402 and read back, and no flush register was "
    "written"
)
def _t_power_close(st):
    """card_power_page's close: bus master off (read, written with bit 2 clear, read back) after the unload,
    and no register write at all (no flush page to clear)."""
    after = _after_unload(st)
    writes = [e for e in after if e[0] in ("config write", "register write")]
    assert writes == [("config write", 0x04, 0x0402, 2)], after
    i = after.index(("config write", 0x04, 0x0402, 2))
    assert after[i - 1] == ("config read", 0x04, 2) and after[i + 1] == ("config read", 0x04, 2), after


@when(
    parsers.parse(
        "card_power_page is installed on an Intel Mac with {switches} on and TinyGPU driver build {build}"
    )
)
def _w_power_intel(st, monkeypatch, switches, build):
    """card_power_page and `switches` on, on an x86_64 Mac whose enabled TinyGPU driver is at `build` ("none":
    no enabled driver listed); the listing is replaced, so no system command runs."""
    monkeypatch.setattr(O, "intel_driver_build", lambda: None if build == "none" else int(build))
    flags = dict.fromkeys(["card_power_page"] + [n.strip() for n in switches.split(" and ")], True)
    got = _install_on(st, flags, INTEL_MAC)
    st["error"] = got if isinstance(got, O.OverrideError) else None


@then(parsers.re(r'it is (?P<verdict>accepted|refused naming "(?P<missing>[^"]+)")$'))
def _t_power_intel(st, verdict, missing):
    """Accepted (no error), or refused naming what is missing, with every module unchanged."""
    if verdict == "accepted":
        assert st["error"] is None, st["error"]
    else:
        assert st["error"] is not None and missing in str(st["error"]), st["error"]
        assert _seams(st) == st["before"]


@when(parsers.parse("the system extension listing is {listing}"))
def _w_listing(st, listing):
    """Reads the driver build from `listing` (quoted; \\t stands for a tab and \\n for a line break, as
    systemextensionsctl prints)."""
    st["build"] = O.intel_driver_build(listing.strip('"').replace("\\t", "\t").replace("\\n", "\n"))


@then(parsers.parse("the driver build read is {build}"))
def _t_listing(st, build):
    """The build read equals `build` ("none": None)."""
    assert st["build"] == (None if build == "none" else int(build)), st["build"]


@when("card_power_page and gsp_resident_at_exit are installed for a Blackwell card")
def _w_power_resident(st):
    """Both on, for a GB203 (2c05), on Apple silicon."""
    try:
        O.install(
            {"card_power_page": True, "gsp_resident_at_exit": True},
            "2c05",
            ip=st["ip"],
            nvdev=st["nvdev"],
            ops_nv=st["ops_nv"],
            files_ok=True,
            host=APPLE_SILICON,
        )
        st["error"] = None
    except O.OverrideError as e:
        st["error"] = e


@when("the card leaves the bus, then the GSP's unload fails at exit through the overrides' GSP class")
def _w_gone_then_unload_fails(st, monkeypatch):
    """The card's PCI_COMMAND reads all ones (it has left the bus), then the failed unload as below."""
    st["card"].config[0x04] = 0xFFFF
    _w_gsp_unload_fails(st, monkeypatch)


@when("the GSP's unload fails at exit through the overrides' GSP class")
def _w_gsp_unload_fails(st, monkeypatch):
    """nvdev's GSP class (the overrides' subclass) built for the card, its base unload raising as tinygrad's
    does when the GSP does not answer (ip.py:87-91); the unload is recorded among the card's events."""
    base = st["ip"].NV_GSP

    def failing_unload(self):
        """tinygrad's unload, timing out."""
        st["card"].events.append(("gsp unload",))
        raise RuntimeError("Timeout waiting for RPC response for command 4097")

    monkeypatch.setattr(base, "fini_hw", failing_unload)
    gsp = st["nvdev"].NV_GSP(st["dev"])
    try:
        gsp.fini_hw()
        st["unload_error"] = None
    except RuntimeError as e:
        st["unload_error"] = e


@then("the unload's error is raised unchanged")
def _t_unload_error(st):
    """The base unload's own RuntimeError came through."""
    assert st["unload_error"] is not None and "Timeout waiting for RPC response" in str(st["unload_error"])


@then("nvdev's GSP class is the overrides' subclass, with its own fini_hw")
def _t_real_gsp(st):
    """Checked in _t_real's process (sysmem_flush_page on arms the failed-unload step); said here so the
    scenario names it."""
    assert st["real"]["gsp"], st["real"]


# ---- bus_master_off_at_exit: the read-back, loud failures, the chip check, the open's first read ----------
@given("its PCI_COMMAND write raises")
def _g_command_raises(st):
    """A config write of PCI_COMMAND raises (a server that stopped answering)."""
    st["card"].command_write_raises = True


@given("its PCI_COMMAND ignores writes")
def _g_command_ignores(st):
    """PCI_COMMAND keeps reading 0x0406 (bus mastering on) after the write."""
    st["card"].command_ignores = True


@given("its PCI_COMMAND takes writes")
def _g_command_takes(st):
    """PCI_COMMAND reads back what was written (the fake card's default)."""
    st["card"].command_ignores = False


@given("this helper started the power page on a resident GSP")
def _g_resident_page_started(st, capsys):
    """A power_page.PowerPage with `resident` started in this process on a stand-in card (a 4 KiB bytearray
    page at a synthetic bus address, controls accepted), as devices.py starts one with all three switches on;
    its exit check is kept, not registered with atexit. `capsys` is taken here so stderr is captured from the
    start of the scenario (a fixture first requested by a later step would miss what came before)."""
    page_bytes = bytearray(PP.PAGE_BYTES)
    pci = types.SimpleNamespace(alloc_sysmem=lambda size: (page_bytes, [0x123456789000]))
    dev = types.SimpleNamespace(
        subdevice=1,
        iface=types.SimpleNamespace(
            rm_control=lambda obj, cmd, params=None: params, dev_impl=types.SimpleNamespace(pci_dev=pci)
        ),
    )
    st["exit_checks"] = []
    page = PP.PowerPage(dev, resident=True, at_exit=st["exit_checks"].append)
    page.start()
    # as a confirmed stop leaves it (before_close ran; the stop's own checks are power_page.feature's), so
    # the close's check for a page still polled (power_page.check_at_close) has nothing to say here
    page.polling = False
    assert PP.resident_page_used()


@given("this helper never started the power page")
def _g_no_page(st, capsys):
    """Nothing to do: the close state is fresh for every scenario (conftest's fresh_close_state); `capsys`
    is taken here so stderr is captured from the start of the scenario."""
    assert not PP.resident_page_used()


@then(
    "the install applied gsp_resident_at_exit, bus_master_off_at_exit and card_power_page, the page on a "
    "resident GSP"
)
def _t_applied_resident_page(st):
    """No refusal; the three switches applied, and overrides.resident_page says the page sits on a resident
    GSP (devices.py then builds the page with `resident`)."""
    assert st["error"] is None, st["error"]
    assert set(st["applied"]) == {"gsp_resident_at_exit", "bus_master_off_at_exit", "card_power_page"}
    assert O.resident_page(st["applied"])
    assert not O.resident_page(["card_power_page", "gsp_resident_at_exit"])
    assert not O.resident_page(["gsp_resident_at_exit", "bus_master_off_at_exit"])


@then("NV_GSP and NV_FLCN_COT are replaced, and the falcon's close is bus_master_off_at_exit's")
def _t_resident_page_seams(st):
    """The resident GSP class and the GB20x falcon class are the overrides'; the falcon's close turns bus
    mastering off as bus_master_off_at_exit (its chip check and FAILED line), checked by booting the class on
    a stand-in GB203 card and closing it."""
    fetch, gsp, flcn, cot, nvdev = _seams(st)
    b_fetch, b_gsp, b_flcn, b_cot, b_nvdev = st["before"]
    assert gsp is not b_gsp and issubclass(gsp, b_gsp)
    assert cot is not b_cot and issubclass(cot, b_cot)
    assert O.close_switch(st["applied"]) == O.BM_EXIT


def _set_overrides_blackwell(st, settings):
    """setup.sh's override step for the Blackwell card (no download)."""
    return M.set_overrides(st["cache"], st["blackwell"], settings, prefetch=lambda: None)


@then(
    parsers.parse(
        "turning card_power_page on for the Blackwell card resident with bus_master_off_at_exit off is "
        'refused naming "{text}"'
    )
)
def _t_page_resident_no_bm_refused(st, text):
    """gsp_resident_at_exit on, bus_master_off_at_exit explicitly off, then the page: refused at setup, the
    record as it was."""
    _set_overrides_blackwell(st, ["gsp_resident_at_exit=on", "bus_master_off_at_exit=off"])
    before = dict(K.card_record(st["cache"], st["blackwell"])["overrides"])
    with pytest.raises(O.OverrideError, match=text):
        _set_overrides_blackwell(st, ["card_power_page=on"])
    assert K.card_record(st["cache"], st["blackwell"])["overrides"] == before


@then("turning card_power_page on for the Blackwell card resident with bus_master_off_at_exit on is recorded")
def _t_page_resident_bm_recorded(st):
    """With both resident switches on the page is recorded."""
    got = _set_overrides_blackwell(st, ["bus_master_off_at_exit=on", "card_power_page=on"])
    assert got == {"gsp_resident_at_exit": True, "bus_master_off_at_exit": True, "card_power_page": True}, got


@then(
    parsers.parse(
        "turning bus_master_off_at_exit off on the Blackwell card with the page resident is refused "
        'naming "{text}"'
    )
)
def _t_bm_off_with_page_refused(st, text):
    """Turning bus mastering off at the close off again, with the page on a resident GSP, is refused; the
    record is kept."""
    before = dict(K.card_record(st["cache"], st["blackwell"])["overrides"])
    with pytest.raises(O.OverrideError, match=text):
        _set_overrides_blackwell(st, ["bus_master_off_at_exit=off"])
    assert K.card_record(st["cache"], st["blackwell"])["overrides"] == before


def _check_blackwell_record(st, flags, name):
    """--tinygpu-check's overrides row for a Blackwell record with `flags` (its own cache `name`)."""
    from tinygpu_helper import checks as C

    cache, card = st["tmp"] / name, {"uuid": "746710de2c05dddd", "device": "2c05"}
    K.update_card_record(cache, card["uuid"], {"arch": "sm_120", "overrides": flags})
    return C.check_overrides(cache, [card], files_bad=[])


@then(
    "the overrides check fails for a Blackwell record with card_power_page and gsp_resident_at_exit on but "
    "not bus_master_off_at_exit"
)
def _t_check_page_resident_no_bm(st):
    """A record written by hand (or by an older build) is caught by --tinygpu-check, naming the switch."""
    row = _check_blackwell_record(
        st, {"card_power_page": True, "gsp_resident_at_exit": True}, "page-no-bm-cache"
    )
    assert not row["ok"] and "bus_master_off_at_exit=on" in row["detail"], row


@then(
    "the overrides check passes for a Blackwell record with card_power_page, gsp_resident_at_exit and "
    "bus_master_off_at_exit on"
)
def _t_check_page_resident_bm(st):
    """All three on: the row passes."""
    flags = {"card_power_page": True, "gsp_resident_at_exit": True, "bus_master_off_at_exit": True}
    row = _check_blackwell_record(st, flags, "page-bm-cache")
    assert row["ok"], row


@then(parsers.parse('the refusal names "{text}"'))
def _t_refusal_names(st, text):
    """The refusal's message contains `text` (what to run)."""
    assert st["error"] is not None and text in str(st["error"]), st["error"]


@when("the chip reads AD106 at the close")
def _w_chip_ada(st):
    """tinygrad's chip name, read from the card, is not GB20x when the close comes (the layer behind the PCI
    id check at install)."""
    st["dev"].chip_name = "AD106"


@then(parsers.parse('the helper logged a line starting "{text}"'))
def _t_logged_start(st, text):
    """A line that begins with `text`."""
    assert any(line.startswith(text) for line in st["log"]), st["log"]


@then(parsers.parse('the helper logged "{text}" once'))
def _t_logged_once(st, text):
    """That exact line, once."""
    assert st["log"].count(text) == 1, st["log"]


@then(
    parsers.parse("the trace has a {phase} line with command {command}, bus_master {bm:d} and memory {mem:d}")
)
def _t_trace_bits(st, phase, command, bm, mem):
    """The phase's line names the command and its two bits."""
    T.stop()
    row = next(r for r in _trace(st) if r["phase"] == phase)
    assert (row["command"], row["bus_master"], row["memory"]) == (command, bm, mem), row


@then(parsers.re(r"the trace has a (?P<phase>\w+) line$"))
def _t_trace_phase(st, phase):
    """At least one line of that phase."""
    T.stop()
    assert any(r["phase"] == phase for r in _trace(st)), _trace(st)


def command_system(command):
    """A stand-in for tinygrad's system module whose RemotePCIDevice answers config reads (PCI_COMMAND reads
    `command`, the vendor ID 0x10de); returns it, the list that counts every request, and its read_config."""
    requests = []

    def read_config(dev, offset, size):
        """A config read, counted."""
        requests.append(("config read", offset, size))
        return {0x04: command, 0x00: 0x10DE}.get(offset, 0)

    def request(*args, **kwargs):
        """Any other request (never made here)."""
        requests.append(("other",))

    names = ("write_config", "reset", "_bulk_read", "_bulk_write")
    remote = type("RemotePCIDevice", (), {"read_config": read_config, **dict.fromkeys(names, request)})
    cmd = types.SimpleNamespace(MMIO_READ=6, MMIO_WRITE=7)
    return types.SimpleNamespace(RemotePCIDevice=remote, RemoteCmd=cmd), requests, read_config


@given(parsers.parse("a stand-in for tinygrad's system module whose PCI_COMMAND reads {value}"))
def _g_system(st, value):
    """The system module install() is given (and fresh stand-ins for the other modules when none yet)."""
    if "ip" not in st:
        st["card"] = FakeCard()
        st["ip"], st["nvdev"], st["ops_nv"] = fake_modules(st["card"])
        st["before"] = _seams(st)
    st["system"], st["requests"], st["tinygrad_read_config"] = command_system(int(value, 16))


@when(
    parsers.re(
        r"(?P<names>[\w, ]+?) (?:is|are) installed for PCI device (?P<dev>[0-9a-f]{4}) "
        r"with that system module$"
    )
)
def _w_install_system(st, names, dev):
    """The named switches on, with the scenario's system module."""
    _install(st, dict.fromkeys(_names(names), True), dev)
    assert st["error"] is None, st["error"]


@when("tinygrad's open reads PCI_COMMAND twice and the vendor ID once")
def _w_open_reads(st):
    """nvdev.py:105-111 as far as config reads go: PCI_COMMAND (before its write), the vendor ID, then
    PCI_COMMAND again."""
    dev = st["system"].RemotePCIDevice()
    st["read_back"] = [dev.read_config(0x04, 2), dev.read_config(0x00, 2), dev.read_config(0x04, 2)]


@then("the system module answered exactly the three reads tinygrad made")
def _t_three_reads(st):
    """The open's log line made no request of its own, and the values went back unchanged."""
    assert st["requests"] == [("config read", 0x04, 2), ("config read", 0x00, 2), ("config read", 0x04, 2)]
    assert st["read_back"] == [0x0402, 0x10DE, 0x0402]


@then("the system module's read_config is tinygrad's own")
def _t_system_untouched(st):
    """Not wrapped."""
    assert st["error"] is None, st["error"]
    assert st["system"].RemotePCIDevice.read_config is st["tinygrad_read_config"]
