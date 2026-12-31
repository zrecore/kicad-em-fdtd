"""Step definitions for features/quiesce.feature (tinygpu_helper/quiesce.py and the places that call it). A
fake card records, in one ordered list, every config read and write, every register write and read, its close,
the helper's replies and the SIGTERM handler, so the order of the quiesce's steps is checked without a card, a
GPU or tinygrad. The card scenarios run the helper's real TinyGpuDevice (devices.py) against a stand-in for
the parts of tinygrad 0.14.0 it imports (put in sys.modules for the scenario only): Device["NV"] builds the
card's NVDev through ops_nv.NVDev, as PCIIface does, and lists the device for the exit teardown only once it
is built, as tinygrad's Device does (device.py:33-37). The run scenarios drive the real EngineServer over real
pipes."""

import contextlib
import json
import os
import pathlib
import signal
import struct
import subprocess
import sys
import time
import types

import numpy as np
import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from tinygpu_helper import __main__ as M
from tinygpu_helper import access_guard as G
from tinygpu_helper import boot_trace as BT
from tinygpu_helper import devices as D
from tinygpu_helper import kernels as K
from tinygpu_helper import overrides as O
from tinygpu_helper import protocol as P
from tinygpu_helper import quiesce as Q
from tinygpu_helper import server as S
from tinygpu_helper import trace as T
from tinygpu_helper import watchdog as W

from support import PKG_ROOT, Run

scenarios("features/quiesce.feature")
GUARD_DATA = pathlib.Path(__file__).resolve().parents[4] / "data" / "card_guard.json"  # the card guard's

WRITES = ("config write", "register write")
ADA_UUID = "746710de2803aaaa"  # an RTX 4060 Ti (AD106, 10de:2803) in a box whose UID ends in aaaa (synthetic)
BLACKWELL_UUID = "746710de2c05ab12"  # an RTX 5070 Ti (GB203, 10de:2c05)
SUBSYSTEM = 0x1427196E  # subsystem 1427, subsystem vendor 196e (config offset 0x2c)


class FakePci:
    """tinygrad's PCI device object as the helper uses it: config reads (PCI ids at 0x00 and 0x2c, PCI_COMMAND
    at 0x04), write_config_flush (writes, then reads back, as tinygrad's PCIDevice does) and close() for the
    end of the connection. Every access lands in the shared ordered list."""

    def __init__(
        self, events, command, device_id, config_fails=False, gone=False, leaves_on_write=False, vendor16=None
    ):
        """`command` is what PCI_COMMAND reads, `device_id` the PCI device id the card answers with;
        `config_fails` makes every config write raise (a server that refuses it); `gone` makes every config
        read return all ones (the card has left the bus), and `leaves_on_write` sets it when PCI_COMMAND is
        written."""
        self.events, self.command, self.device_id = events, command, device_id
        self.config_fails, self.gone, self.leaves_on_write = config_fails, gone, leaves_on_write
        self.status = 0x0010  # PCI Status: capability list only
        # what a 2-byte vendor-ID read returns, when set (CRS: 0x0001); the 4-byte identity read is unchanged
        self.vendor16 = vendor16

    def read_config(self, offset, size):
        """The register at `offset`; all ones from a card that has left the bus (recorded as such)."""
        if self.gone:
            self.events.append(("config read", offset, size, "all ones"))
            return (1 << (8 * size)) - 1
        self.events.append(("config read", offset, size))
        if offset == 0x00 and size == 2:
            if isinstance(self.vendor16, Exception):  # a server that refuses the read
                raise self.vendor16
            if isinstance(self.vendor16, list):  # one value per read, the last one repeated
                return self.vendor16.pop(0) if len(self.vendor16) > 1 else self.vendor16[0]
            return 0x10DE if self.vendor16 is None else self.vendor16
        if offset == 0x00:
            return (self.device_id << 16) | 0x10DE
        if offset == 0x2C:
            return SUBSYSTEM
        if offset == 0x06:
            return self.status
        return self.command

    def write_config_flush(self, offset, value, size):
        """Records the write (or raises when config writes fail), then reads back."""
        if self.config_fails:
            raise RuntimeError("RPC failed: config write refused")
        self.events.append(("config write", offset, value, size))
        self.command = value
        self.gone = self.gone or self.leaves_on_write

    def close(self):
        """The helper lets go of the card (its socket closes and the server frees its memory)."""
        self.events.append(("close",))


class FakeNVDev:
    """Stands for tinygrad's NVDev: maps BAR0 (mmio) and then boots. The boot runs the scenario's
    `during_boot` (a SIGTERM in the middle of a request) and raises the scenario's `boot_error`, if any; wreg
    and rreg record into the card's ordered list, fini() is tinygrad's GSP unload."""

    boot_error = None
    during_boot = None
    fmc_boot = False
    chip_name = "AD106"
    vram_size = 16 << 30
    initial_regs = {}  # registers that read non-zero before the boot (WPR2 on a warm card)
    leaves_on = None  # a register whose write makes the card leave the bus

    def __init__(self, pci_dev):
        """Keeps the PCI device and a register file, runs tinygrad's early init, then boots."""
        self.pci_dev, self.mmio, self.regs = pci_dev, object(), dict(self.initial_regs)
        self._early_ip_init()
        if self.during_boot is not None:
            self.during_boot(pci_dev.events)
        if self.boot_error is not None:
            raise self.boot_error

    def _early_ip_init(self):
        """tinygrad's early init (nvdev.py:97-121), recorded: a card whose WPR2 is up gets bus master off
        and a full PCI reset (nvdev.py:105-109)."""
        self.pci_dev.events.append(("tinygrad early init",))
        if self.regs.get(0x1FA828, 0):
            self.pci_dev.write_config_flush(Q.PCI_COMMAND, 0x0402, 2)
            self.pci_dev.events.append(("pci reset",))

    def wreg(self, addr, value):
        """A BAR0 register write (to a card that has left the bus, it goes nowhere)."""
        self.pci_dev.events.append(("register write", addr, value))
        self.regs[addr] = value
        if addr == self.leaves_on:
            self.pci_dev.gone = True

    def rreg(self, addr):
        """A BAR0 register read (what was last written, as the ENGINE registers do; all ones from a card that
        has left the bus)."""
        self.pci_dev.events.append(("register read", addr))
        return 0xFFFFFFFF if self.pci_dev.gone else self.regs.get(addr, 0)

    def fini(self):
        """tinygrad's GSP unload at exit."""
        self.pci_dev.events.append(("gsp unload",))


class FakeNVDevice:
    """Stands for tinygrad's NVDevice after a good open: iface (pci_dev, dev_impl), arch, runtime() and the
    renderer cache TinyGpuDevice fills."""

    def __init__(self, impl, arch):
        """A device around `impl` (the card's NVDev) reporting `arch`."""
        self.iface = types.SimpleNamespace(pci_dev=impl.pci_dev, dev_impl=impl)
        self.arch = arch
        self.cached_renderer = {}

    @property
    def renderer(self):
        """The one renderer TinyGpuDevice put in the cache."""
        return next(iter(self.cached_renderer.values()))

    def runtime(self, elf):
        """A loaded program (no thread limit below 1024)."""
        return types.SimpleNamespace(max_threads=1024)


class FakeRegistry:
    """Stands for tinygrad's Device: Device["NV"] builds the card's NVDev through ops_nv.NVDev (the guard's
    recording class during a boot), then the device, and only then lists it for the exit teardown."""

    def __init__(self, st, ops_nv):
        """Opens the card in `st` through `ops_nv`."""
        self.st, self.ops_nv = st, ops_nv
        self._opened_devices = set()

    def __getitem__(self, name):
        """The NV device; raises what the boot raises."""
        impl = self.ops_nv.NVDev(self.st["pci"])
        self.last_impl = impl  # what tinygrad's teardown would call fini() on
        dev = FakeNVDevice(impl, self.st["arch"])
        self._opened_devices.add(name)
        return dev


def install_fake_tinygrad(monkeypatch, st):
    """Puts a stand-in for the tinygrad 0.14.0 modules TinyGpuDevice and the guard import into sys.modules
    (for this scenario only); returns the fake Device registry."""
    ops_nv = types.ModuleType("tinygrad.runtime.ops_nv")
    during = staticmethod(st["during"]) if st["during"] else None  # a plain function, not a method
    ops_nv.NVDev = type(
        "NVDev",
        (FakeNVDev,),
        {
            "boot_error": st["boot_error"],
            "during_boot": during,
            "initial_regs": st["regs"],
            "leaves_on": st["leaves_on"],
        },
    )
    registry = FakeRegistry(st, ops_nv)
    nvdev = types.ModuleType("tinygrad.runtime.support.nv.nvdev")
    nvdev.NVDev = ops_nv.NVDev  # where overrides.install finds tinygrad's own class (ops_nv.py:15)
    nv = types.ModuleType("tinygrad.runtime.support.nv")
    nv.nvdev = nvdev
    mods = {
        "tinygrad": types.ModuleType("tinygrad"),
        "tinygrad.device": types.ModuleType("tinygrad.device"),
        "tinygrad.helpers": types.ModuleType("tinygrad.helpers"),
        "tinygrad.runtime": types.ModuleType("tinygrad.runtime"),
        "tinygrad.runtime.ops_nv": ops_nv,
        "tinygrad.runtime.support": types.ModuleType("tinygrad.runtime.support"),
        "tinygrad.runtime.support.nv": nv,
        "tinygrad.runtime.support.nv.nvdev": nvdev,
        "tinygrad.renderer": types.ModuleType("tinygrad.renderer"),
        "tinygrad.renderer.cstyle": types.ModuleType("tinygrad.renderer.cstyle"),
    }
    mods["tinygrad.device"].Device = registry
    mods["tinygrad.device"].BufferSpec = object
    mods["tinygrad.device"].TinyELF = lambda *a: a
    mods["tinygrad.helpers"].Target = lambda *a: a
    mods["tinygrad.helpers"].DEV = types.SimpleNamespace(target=lambda *a, **k: (a, tuple(sorted(k.items()))))
    mods["tinygrad.runtime"].ops_nv = ops_nv
    mods["tinygrad.renderer.cstyle"].CUDARenderer = type("CUDARenderer", (), {})
    for name, mod in mods.items():
        monkeypatch.setitem(sys.modules, name, mod)
    st["ops_nv"] = ops_nv
    return registry


def kernel_cache_for(path, uuid, overrides=None):
    """A kernel cache in which setup recorded card `uuid` as sm_89 (with `overrides`, its switches) and left a
    (fake) cubin for every kernel."""
    record = {"arch": "sm_89", "pci": f"10de:{uuid[8:12]}"}
    if overrides:
        record["overrides"] = overrides
    K.update_card_record(path, uuid, record)
    for name in K.KERNELS:
        K.cubin_path(path, name, "sm_89", K.source()).write_bytes(b"not a real cubin")
    return path


@pytest.fixture
def st(tmp_path):
    """The scenario's state: the card's ordered events, the helper's log lines and what the scenario sets."""
    s = {
        "events": [],
        "log": [],
        "forgot": [],
        "tmp": tmp_path,
        "uuid": ADA_UUID,
        "attached": True,
        "boot_error": None,
        "during": None,
        "config_fails": False,
        "answer_id": None,
        "arch": "sm_89",
        "gone": False,
        "leaves_on_write": False,
        "leaves_on": None,
        "regs": {},
        "overrides": None,
    }
    yield s
    T.stop()
    for fd in s.get("fds", ()):
        os.close(fd)


def _guard(st):
    """A guard logging into the state, with the fake card's teardown switch."""
    return Q.Guard(say=st["log"].append, forget=lambda: st["forgot"].append(1))


def _logged(st, text):
    """Whether a log line contains `text`."""
    return any(text in line for line in st["log"])


def _writes(st):
    """The writes, the close, the replies and the SIGTERM handler, in order (reads left out)."""
    kinds = WRITES + ("close", "frame", "SIGTERM handler", "setup failed line")
    return [e for e in st["events"] if e[0] in kinds]


def _make_pci(st):
    """The fake card of the scenario."""
    device_id = st["answer_id"] or int(st["uuid"][8:12], 16)
    st["pci"] = FakePci(
        st["events"],
        st["command"],
        device_id,
        st["config_fails"],
        st["gone"],
        st["leaves_on_write"],
        vendor16=st.get("vendor16"),
    )
    st["pci"].status = st.get("status", 0x0010)
    return st["pci"]


def _open_tinygpu(st, monkeypatch):
    """Builds the helper's TinyGpuDevice on the fake card; returns it, or keeps what it raised in
    st["raised"]."""
    install_fake_tinygrad(monkeypatch, st)
    cache = kernel_cache_for(st["tmp"] / "cache", st["uuid"], st["overrides"])
    monkeypatch.setattr(O, "check_files", lambda *a, **k: [])  # the stand-in is "tinygrad 0.14.0"
    listing = [
        {"uuid": st["uuid"], "device": st["uuid"][8:12], "subsystem_vendor": "196e", "subsystem": "1427"}
    ]
    monkeypatch.setattr(Q, "forget_tinygrad_device", lambda name="NV": st["forgot"].append(1))

    class SeenGuard(Q.Guard):
        """The helper's Guard, kept in the state so a step can reach it."""

        def __init__(self, *args, **kwargs):
            """Q.Guard's, then remembered."""
            super().__init__(*args, **kwargs)
            st["guard"] = self

    monkeypatch.setattr(Q, "Guard", SeenGuard)
    real_arm = D.G.arm

    def arm(flags, pci, data, say=None, test_path=None):
        """The card guard's arming (guard.arm); a record with no sensor source counts as guard_unwatched:
        these scenarios are not about the guard (card_guard.feature is)."""
        flags = dict(flags or {})
        if not (flags.get("card_power_page") or flags.get("card_temp_control")):
            flags["guard_unwatched"] = True
        return real_arm(flags, pci, data, say=lambda text: None, test_path=test_path)

    if not st.get("real_arm"):  # a scenario about the guard's own refusal keeps the real one
        monkeypatch.setattr(D.G, "arm", arm)
    return D.TinyGpuDevice(
        cache,
        st["uuid"],
        say=st["log"].append,
        lister=lambda: listing if st["attached"] else [],
        guard_data=GUARD_DATA,
    )


# ---- givens --------------------------------------------------------------------------------
@given(parsers.re(r"a fake (?P<kind>Ada|Blackwell) card whose PCI_COMMAND reads (?P<value>0x[0-9a-f]+)"))
def _g_card(st, kind, value):
    """An Ada (AD106) or Blackwell (GB203) card with that PCI_COMMAND value."""
    st["uuid"] = BLACKWELL_UUID if kind == "Blackwell" else ADA_UUID
    st["command"] = int(value, 16)


@given(parsers.parse('its GSP boot fails with "{message}"'))
def _g_boot_fails(st, message):
    """The boot raises as tinygrad's does when the GSP does not answer."""
    st["boot_error"] = RuntimeError(message)


@given("its GSP boot is interrupted by a SystemExit")
def _g_boot_exit(st):
    """A SystemExit(143) raised in the middle of the boot, as the SIGTERM handler would without held
    signals."""
    st["boot_error"] = SystemExit(143)


@given("a fake Ada card that has left the bus")
def _g_gone(st):
    """Every config read returns all ones (PCI_COMMAND reads 0xffff)."""
    st["uuid"], st["command"], st["gone"] = ADA_UUID, 0x0406, True


@given("the card leaves the bus when its PCI_COMMAND is written")
def _g_leaves_on_write(st):
    """Config reads return all ones from the PCI_COMMAND write on."""
    st["leaves_on_write"] = True


@given("the card leaves the bus when its GSP reset is written")
def _g_leaves_on_gsp(st):
    """Config and register reads return all ones from the GSP ENGINE write on."""
    st["leaves_on"] = Q.GSP_FALCON_ENGINE


@given(parsers.parse("its record has refuse_warm_open on and its WPR2 reads {value}"))
def _g_warm(st, value):
    """The card's setup record turns refuse_warm_open on; NV_PFB_PRI_MMU_WPR2_ADDR_HI reads `value`."""
    st["overrides"] = {"refuse_warm_open": True}
    st["regs"] = {O.NV_PFB_PRI_MMU_WPR2_ADDR_HI: int(value, 16)}


@given("the helper's trace is on")
def _g_trace(st, monkeypatch):
    """EMFDTD_TINYGPU_TRACE names a file in the scenario's folder (no atexit hook; os.fsync as the sync)."""
    monkeypatch.setattr(G, "CURRENT", None)
    monkeypatch.setattr(BT, "install", lambda **kwargs: False)  # the stand-in tinygrad has no ip module
    st["trace"] = st["tmp"] / "trace.jsonl"
    T.start(environ={T.ENV: str(st["trace"])}, sync=os.fsync, at_exit=False, mode="test")


@given("a card-access guard counts the card's requests")
def _g_counting_guard(st, monkeypatch):
    """access_guard.CURRENT with some counts (the stand-in card does not go through RemotePCIDevice)."""
    guard = G.AccessGuard((6, 7))
    guard.requests, guard.checks = 11, 4
    monkeypatch.setattr(G, "CURRENT", guard)


@given(parsers.parse("its PCI Status reads {value}"))
def _g_status(st, value):
    """PCI Status (config 0x06); 0x2010 has Received Master Abort (bit 13) set."""
    st["status"] = int(value, 16)


@given("its config writes fail")
def _g_config_fails(st):
    """Every config write raises."""
    st["config_fails"] = True


@given("the card answers with another card's PCI device id")
def _g_other_id(st):
    """The open succeeds, but the card reads as 10de:2c05 where its uuid says 10de:2803."""
    st["answer_id"] = 0x2C05


@given("no card is attached")
def _g_no_card(st):
    """The listing finds no card."""
    st["attached"], st["command"] = False, 0x0406


@given("a SIGTERM arrives in the middle of one of the boot's requests to the server")
def _g_sigterm_mid_request(st):
    """During the boot: a request is sent, the process gets SIGTERM, and only then does the reply come."""

    def during(events):
        """One request with a SIGTERM between its send and its reply."""
        events.append(("request sent",))
        os.kill(os.getpid(), signal.SIGTERM)
        for _ in range(1000):  # bytecodes run here; a handler that raised would stop this request
            pass
        events.append(("reply read",))

    st["during"] = during


@given(parsers.parse("a helper serving a fake Ada card that opened cleanly, whose PCI_COMMAND reads {value}"))
def _g_serving(st, value, monkeypatch):
    """A fake card opened through tinygrad's Device["NV"] under the guard without error."""
    st["command"] = int(value, 16)
    registry = install_fake_tinygrad(monkeypatch, st)
    _make_pci(st)
    st["guard"] = _guard(st)
    st["guard"].boot(lambda: registry["NV"])
    st["registry"] = registry


# ---- whens ---------------------------------------------------------------------------------
@when("the helper opens it as a run does")
def _w_open(st, monkeypatch):
    """TinyGpuDevice on the fake card, then the card closed, as the helper's exit does."""
    pci = _make_pci(st)
    try:
        st["device"] = _open_tinygpu(st, monkeypatch)
    except BaseException as e:  # noqa: BLE001 (the scenario checks what came out)
        st["raised"] = e
    finally:
        pci.close()
    st["registry"] = sys.modules["tinygrad.device"].Device
    restored = "EmfdtdNVDev" if (st["overrides"] or {}).get("refuse_warm_open") else "NVDev"
    assert st["ops_nv"].NVDev.__name__ == restored, "the guard must give back the class it found"


@when("the helper opens it with signals held, as --serve does")
def _w_open_held(st, monkeypatch):
    """__main__.open_held around TinyGpuDevice, with the helper's own SIGTERM handler installed (it raises
    SystemExit(143), recorded in the card's list); keeps what came out."""
    pci = _make_pci(st)

    def handler(signum, frame):
        """The helper's SIGTERM handler (__main__._exit_on_sigterm), recorded."""
        st["events"].append(("SIGTERM handler",))
        M._exit_on_sigterm(signum, frame)

    previous = signal.signal(signal.SIGTERM, handler)
    stderr = []
    monkeypatch.setattr(M, "_say", lambda text: stderr.append(text))
    monkeypatch.setattr(Q, "_stderr_line", lambda text: stderr.append(text))
    st["stderr"] = stderr
    try:
        st["result"] = M.open_held(lambda: _open_tinygpu(st, monkeypatch))
    except BaseException as e:  # noqa: BLE001 (SystemExit, or the recorded abort)
        st["raised"] = e
    finally:
        signal.signal(signal.SIGTERM, previous)
        pci.close()
    st["registry"] = sys.modules["tinygrad.device"].Device


@when("the helper quiesces the card a second time")
def _w_again(st):
    """A second quiesce through the open's own guard (only "already done" may happen)."""
    events_before = len(st["events"])
    st["guard"].quiesce("again")
    assert len(st["events"]) == events_before
    assert st["log"][-1] == "quiesce: already done"


def _serve(st, requests, fail_at=None):
    """Runs one EngineServer on the fake card over real pipes with `requests` [(opcode, payload)] already
    written and the request pipe then closed; replies are read back into st["replies"]. P.write_frame is
    wrapped so every reply also lands in the card's ordered list."""
    c2h_r, c2h_w = os.pipe()
    h2c_r, h2c_w = os.pipe()
    st["fds"] = [c2h_r, h2c_r]
    for code, payload in requests:
        P.write_request(c2h_w, code, 0, payload)
    os.close(c2h_w)
    real = S.P.write_frame

    def recording(fd, code, *parts):
        """The server's reply, recorded in order, then written."""
        st["events"].append(("frame", code, b"".join(bytes(memoryview(p).cast("B")) for p in parts)))
        real(fd, code, *parts)

    S.P.write_frame = recording
    try:
        S.EngineServer(FakeCardDevice(fail_at)).serve(c2h_r, h2c_w)
    finally:
        S.P.write_frame = real
        os.close(h2c_w)
    st["replies"] = []
    while True:
        try:
            st["replies"].append(P.read_frame(h2c_r))
        except EOFError:
            break


class FakeCardDevice(D.Device):
    """A helper device for EngineServer: buffers in host memory, run() does nothing except raise at the
    `fail_at`-th call."""

    backend = "fake"

    def __init__(self, fail_at=None):
        """Run number `fail_at` (1-based) raises."""
        self.fail_at, self.runs = fail_at, 0

    def alloc(self, nbytes, host=False):
        """A zeroed bytearray."""
        return bytearray(max(int(nbytes), 4))

    def write(self, handle, data, offset=0):
        """Copies bytes in."""
        b = bytes(memoryview(data).cast("B"))
        handle[offset : offset + len(b)] = b

    def read(self, handle, nbytes):
        """The first nbytes."""
        return bytes(handle[: int(nbytes)])

    def run(self, launches):
        """Counts the submission; raises a device fault at the fail_at-th."""
        self.runs += 1
        if self.runs == self.fail_at:
            raise RuntimeError("Device fault detected")


def _run_requests(steps):
    """HELLO, INIT of a small synthetic run (no CPML: small enough for the pipe's buffer) and `steps`
    STEPs."""
    run = Run(nn=(6, 5, 4), pml=0)
    words = run.port_table()
    out = [(P.HELLO, b""), (P.INIT, run.init_payload())]
    for s in range(steps):
        out.append((P.STEP, struct.pack("<I", 1) + run.waveform(words, s, 1).astype(np.float32).tobytes()))
    return out


@when(parsers.parse('the second STEP of a run fails on the card with "{message}"'))
def _w_run_fails(st, message):
    """HELLO, INIT, two STEPs; the second STEP's submission raises (run number 2)."""
    _serve(st, _run_requests(2), fail_at=2)


@when("a run of two STEPs succeeds and emfdtd sends QUIT")
def _w_run_ok(st):
    """HELLO, INIT, two STEPs that succeed, then QUIT."""
    _serve(st, _run_requests(2) + [(P.QUIT, b"")])


# ---- thens ---------------------------------------------------------------------------------
_GSP = ("register write", Q.GSP_FALCON_ENGINE, 1)
_SEC2 = ("register write", Q.SEC2_FALCON_ENGINE, 1)


def _bus_master(value):
    """The PCI_COMMAND write expected."""
    return ("config write", Q.PCI_COMMAND, int(value, 16), 2)


@then(
    parsers.re(
        r"the card saw PCI_COMMAND written as (?P<value>0x[0-9a-f]+), then 1 written to 0x1103c0, "
        r"then 1 written to 0x8403c0, then its close"
    )
)
def _t_full_order(st, value):
    """Bus master off (the other bits kept), GSP reset, SEC2 reset, close: in that order and nothing else."""
    assert _writes(st) == [_bus_master(value), _GSP, _SEC2, ("close",)]


@then(
    parsers.re(
        r"the card saw PCI_COMMAND written as (?P<value>0x[0-9a-f]+), then 1 written to 0x1103c0, "
        r"then its close"
    )
)
def _t_gsp_only(st, value):
    """Bus master off, the GSP's reset, the close: no SEC2 write."""
    assert _writes(st) == [_bus_master(value), _GSP, ("close",)]


@then("the card saw 1 written to 0x1103c0, then 1 written to 0x8403c0, then its close")
def _t_falcons_only(st):
    """No config write got through; both falcon resets did, before the close."""
    assert _writes(st) == [_GSP, _SEC2, ("close",)]


@then(parsers.re(r"the card saw PCI_COMMAND written as (?P<value>0x[0-9a-f]+), then its close"))
def _t_bus_master_only(st, value):
    """Bus master off and the close, no register write."""
    assert _writes(st) == [_bus_master(value), ("close",)]


@then(
    parsers.re(
        r"the card saw PCI_COMMAND written as (?P<value>0x[0-9a-f]+), then 1 written to 0x1103c0, "
        r"then 1 written to 0x8403c0, then the SIGTERM handler"
    )
)
def _t_order_then_signal(st, value):
    """The quiesce's three writes, then the held SIGTERM's handler, then the close."""
    assert _writes(st) == [_bus_master(value), _GSP, _SEC2, ("SIGTERM handler",), ("close",)]


@then("the request finished before anything else touched the card")
def _t_request_whole(st):
    """Between the request's send and its reply nothing happened: no access, no handler."""
    i = st["events"].index(("request sent",))
    assert st["events"][i + 1] == ("reply read",), st["events"]


@then("the helper exits with status 143, having printed the boot's error")
def _t_exit_143_failed(st):
    """SystemExit(143) out of the open, after the boot's error went to stderr."""
    assert isinstance(st.get("raised"), SystemExit) and st["raised"].code == 143
    assert st["stderr"] == [Q.HeldSignals.WAITING, "RuntimeError: " + str(st["boot_error"])]


@then("the helper exits with status 143 after the open returned, with tinygrad's teardown still to run")
def _t_exit_143_opened(st):
    """SystemExit(143) once the device was built: tinygrad lists it, so its exit teardown unloads the GSP."""
    assert isinstance(st.get("raised"), SystemExit) and st["raised"].code == 143
    assert "NV" in st["registry"]._opened_devices and st["forgot"] == []
    assert st["events"][-1] == ("close",)
    assert ("SIGTERM handler",) in st["events"]


@then(parsers.parse('the ERROR reply reads "{text}"'))
def _t_error_text(st, text):
    """The reply emfdtd gets is the device error's own text (the farm's markers read it), as before."""
    status, payload = st["replies"][-1]
    assert status == P.ERROR
    assert payload.decode() == text


@then("the error the helper reports is the boot's own, unchanged")
def _t_boot_error(st):
    """The very exception the boot raised, so describe_error reports what it reported before the quiesce."""
    assert st["raised"] is st["boot_error"]
    assert M.describe_error(st["raised"]) == "RuntimeError: " + str(st["boot_error"])


@then("the error the helper reports is a CardMismatch")
def _t_mismatch(st):
    """check_identity's refusal, naming the device id the card answered with."""
    assert isinstance(st["raised"], D.CardMismatch)
    assert "device 2c05 (expected 2803)" in str(st["raised"])


@then("the error the helper reports is the listing's refusal")
def _t_listing_error(st):
    """preflight's CardMismatch: no card attached."""
    assert isinstance(st["raised"], D.CardMismatch) and "no TinyGPU card is attached" in str(st["raised"])


@then(parsers.parse('the helper logged "{first}" and "{second}"'))
def _t_logged_two(st, first, second):
    """Both lines are in the log."""
    assert _logged(st, first) and _logged(st, second), st["log"]


@when("tinygrad unloads the card at exit")
def _w_unload(st):
    """tinygrad's exit teardown: the card's NVDev (the guard's recording class) unloads the GSP."""
    st["registry"].last_impl.fini()


def _trace_lines(st):
    """The trace file's lines as dicts."""
    return [json.loads(line) for line in st["trace"].read_text().splitlines()]


@then(parsers.parse("the trace's phases after start are {names}"))
def _t_trace_phases(st, names):
    """The phases after start, in order ("a, b and c")."""
    want = [n.strip() for n in names.replace(" and ", ", ").split(",")]
    assert [r["phase"] for r in _trace_lines(st)][1:] == want, _trace_lines(st)


@then(parsers.parse('the open_failed line names "{text}"'))
def _t_open_failed(st, text):
    """The boot's error in the failure line."""
    row = _trace_lines(st)[-1]
    assert row["phase"] == "open_failed" and text in row["error"], row


@then("the open_pci_status line has PCI Status 0x2010, read before tinygrad's own early init")
def _t_open_status(st):
    """The status the previous run left, read before any reset."""
    row = next(r for r in _trace_lines(st) if r["phase"] == "open_pci_status")
    assert row["pci_status"] == "0x2010", row
    ev = st["events"]
    assert ev.index(("config read", 0x06, 2)) < ev.index(("tinygrad early init",)), ev


@then("the unload_begin and unload_done lines have PCI Status 0x2010")
def _t_unload_status(st):
    """Before and after the unload."""
    rows = {r["phase"]: r for r in _trace_lines(st)}
    assert rows["unload_begin"]["pci_status"] == rows["unload_done"]["pci_status"] == "0x2010", rows


@then("the unload_done line carries the guard's counters")
def _t_unload_guard(st):
    """Written after the unload returned, so the unload's requests are in it."""
    row = _trace_lines(st)[-1]
    assert row["phase"] == "unload_done" and row["guard"]["requests"] == 11 and row["guard"]["checks"] == 4, (
        row
    )


@then("tinygrad never listed the card for its exit teardown")
def _t_never_listed(st):
    """The boot raised, so tinygrad's Device never listed it (its teardown would do nothing anyway)."""
    assert "NV" not in st["registry"]._opened_devices


@then("tinygrad's own exit teardown of the card still runs")
def _t_teardown_runs(st):
    """tinygrad lists the card, nothing took it out, and the card's NVDev still unloads the GSP at exit."""
    registry = st["registry"]
    assert "NV" in registry._opened_devices and st["forgot"] == []
    registry.last_impl.fini()
    assert st["events"][-1] == ("gsp unload",)


@then("the card saw its close only, with no write")
def _t_close_no_write(st):
    """Reads (the PCI ids) but no write at all, then the close."""
    assert _writes(st) == [("close",)]


@then("the helper logged why bus master could not be turned off")
def _t_logged_bm_failed(st):
    """The failed step is named with its exception."""
    assert _logged(st, "bus master could not be turned off (RuntimeError: RPC failed: config write refused)")


@then("nothing was written to any card")
def _t_nothing_written(st):
    """No config or register write at all (replies may be there)."""
    assert [e for e in st["events"] if e[0] in WRITES] == []


@then("the helper logged why the falcons were not held in reset")
def _t_logged_blackwell(st):
    """The GB20x skip is said."""
    assert _logged(st, "GSP and SEC2 not held in reset: a GB20x card boots through its FSP"), st["log"]


@then("after the first all-ones config read the card saw nothing but its close")
def _t_nothing_after_gone(st):
    """No write and no register access after the read that came back all ones: at most one more vendor-ID
    config read (it only names the case in the log; a read of a card that left is answered with all ones,
    about 50 ms on a lost Thunderbolt card, measured on the Intel Mac), then the close."""
    ev = st["events"]
    first = next(i for i, e in enumerate(ev) if e[-1] == "all ones")
    after = ev[first + 1 :]
    if after and after[0][:3] == ("config read", Q.PCI_VENDOR_ID, 2):
        after = after[1:]
    assert after == [("close",)], ev[first:]


@then("the helper logged that the card has left the bus and is not touched again")
def _t_logged_gone(st):
    """One line says so; the exit teardown is still taken off (not a card access)."""
    assert _logged(st, "has left the bus"), st["log"]
    assert _logged(st, "no further access to it"), st["log"]
    assert st["forgot"] == [1]


@then("no register was read after the GSP's reset write")
def _t_no_read_after_gsp(st):
    """The card left during that write: the vendor-ID read said so, and no BAR read reached the gone card."""
    ev = st["events"]
    after = ev[ev.index(_GSP) + 1 :]
    assert not [e for e in after if e[0] == "register read"], after


@then("each register write and read came right after a vendor-ID config read")
def _t_vendor_before_bar(st):
    """Before each BAR0 write and each read-back the card was asked its vendor ID (a config read of offset
    0): two writes and two reads."""
    ev = st["events"]
    bar = [i for i, e in enumerate(ev) if e[0] in ("register write", "register read")]
    assert len(bar) == 4, ev
    assert all(ev[i - 1] == ("config read", Q.PCI_VENDOR_ID, 2) for i in bar), ev


@then("the card was never reset and tinygrad's early init never ran")
def _t_not_reset(st):
    """The refusal came before tinygrad's own WPR2 test and full reset."""
    assert ("pci reset",) not in st["events"] and ("tinygrad early init",) not in st["events"], st["events"]


@then(parsers.parse('the error the helper reports says "{text}"'))
def _t_error_says(st, text):
    """The refusal, through describe_error as emfdtd gets it."""
    assert isinstance(st["raised"], O.OverrideError), st.get("raised")
    assert text in M.describe_error(st["raised"])


@then("the card saw its close only")
def _t_close_only(st):
    """Not a single config or register access, read or write, after the boot began: only the close."""
    assert _writes(st) == [("close",)]
    assert not any(e[0] == "config read" and e[1] == Q.PCI_COMMAND for e in st["events"])


@then("the SystemExit is what the helper raises, unchanged")
def _t_sigterm_raised(st):
    """The very SystemExit, so the helper still exits with status 143."""
    assert st["raised"] is st["boot_error"] and st["raised"].code == 143


@then("the helper logged that the quiesce was not attempted and why")
def _t_logged_not_attempted(st):
    """The skip names the interruption and the untrusted socket; tinygrad's teardown is left as it was."""
    assert _logged(st, "quiesce: not attempted: SystemExit interrupted the boot"), st["log"]
    assert _logged(st, "its socket cannot be trusted"), st["log"]
    assert st["forgot"] == []


class Aborted(BaseException):
    """What the recorded abort raises in place of ending the test process."""


@given("two SIGTERMs arrive in the middle of one of the boot's requests to the server")
def _g_two_sigterms(st):
    """During the boot: a request is sent, the process gets SIGTERM twice, and only then would the reply
    come."""

    def during(events):
        """One request with two SIGTERMs between its send and its reply."""
        events.append(("request sent",))
        for _ in range(2):
            os.kill(os.getpid(), signal.SIGTERM)
            for _ in range(1000):  # bytecodes run here, so the handler runs
                pass
        events.append(("reply read",))

    st["during"] = during


@given("an abort is recorded instead of ending the test process")
def _g_recorded_abort(st, monkeypatch):
    """HeldSignals' abort (the signal's default action) replaced by one that records and raises Aborted."""

    def abort(signum):
        """Records the abort and leaves the open at once."""
        st["events"].append(("abort", signum))
        raise Aborted()

    monkeypatch.setattr(Q, "_abort_now", abort)


@then("the open stopped at once, inside that request")
def _t_stopped_inside(st):
    """The request never got its reply: the abort came first, and nothing ran after it."""
    assert ("reply read",) not in st["events"]
    assert isinstance(st.get("raised"), Aborted)
    assert st["events"].index(("request sent",)) < st["events"].index(("abort", signal.SIGTERM))


@then("the helper printed the waiting line once")
def _t_waiting_once(st):
    """The first signal's line, once."""
    assert st["stderr"].count(Q.HeldSignals.WAITING) == 1


@then("the abort was for SIGTERM")
def _t_abort_sigterm(st):
    """One abort, for the second SIGTERM; no quiesce was attempted, and the guard says so."""
    assert [e for e in st["events"] if e[0] == "abort"] == [("abort", signal.SIGTERM)]
    assert not st["guard"].quiesced


HOLDER = """
import os, signal, sys, time
sys.path.insert(0, sys.argv[1])
from tinygpu_helper import quiesce as Q
with Q.HeldSignals():
    print("holding", flush=True)
    time.sleep(5)  # the open
    print("open finished", flush=True)
print("after", flush=True)
"""


@given("a process that holds its signals for an open that takes 5 seconds")
def _g_holder(st):
    """A Python process in HeldSignals around a 5 s sleep, the real abort in place."""
    st["proc"] = subprocess.Popen(
        [sys.executable, "-I", "-c", HOLDER, str(PKG_ROOT)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert st["proc"].stdout.readline().strip() == "holding"


@when("it gets Ctrl-C twice")
def _w_two_ctrl_c(st):
    """SIGINT, a pause for its handler, SIGINT again; times how long it takes to end."""
    proc = st["proc"]
    proc.send_signal(signal.SIGINT)
    time.sleep(0.3)
    t0 = time.monotonic()
    proc.send_signal(signal.SIGINT)
    try:
        out, err = proc.communicate(timeout=10)
    finally:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
    st["elapsed"], st["out"], st["err"] = time.monotonic() - t0, out, err


@then("it ends by SIGINT within 2 seconds, before the open finished")
def _t_ended_by_sigint(st):
    """Killed by the signal's default action (exit status -SIGINT), with the open's end never printed."""
    assert st["proc"].returncode == -signal.SIGINT, (st["proc"].returncode, st["err"])
    assert st["elapsed"] < 2.0
    assert "open finished" not in st["out"] and "after" not in st["out"]


@then("it printed the waiting line once")
def _t_holder_waiting(st):
    """The line on stderr, once, with the helper's prefix."""
    assert st["err"].count("tinygpu_helper: " + Q.HeldSignals.WAITING) == 1, st["err"]


@when("setup opens it to record it")
def _w_setup(st, monkeypatch):
    """__main__.setup (it opens the card to read it: no --arch), on the stand-in for tinygrad, with the
    TinyGPU lock replaced by nothing and the helper's SIGTERM handler installed (recorded); keeps what came
    out."""
    pci = _make_pci(st)
    install_fake_tinygrad(monkeypatch, st)
    cache = st["tmp"] / "cache"
    cache.mkdir()
    listing = [{"uuid": st["uuid"], "device": st["uuid"][8:12], "vendor": "10de", "subsystem_vendor": "196e"}]
    monkeypatch.setattr(M.C, "card_turn", lambda say: contextlib.nullcontext())
    monkeypatch.setattr(M, "_say", lambda text: st["log"].append(text))
    monkeypatch.setattr(Q, "_stderr_line", lambda text: st["log"].append(text))
    real_line = M.setup_failed_line

    def line(e):
        """setup's failure line, recorded in the card's list when it is made."""
        st["events"].append(("setup failed line",))
        st["setup_line"] = real_line(e)
        return st["setup_line"]

    monkeypatch.setattr(M, "setup_failed_line", line)

    def handler(signum, frame):
        """The SIGTERM handler, recorded (setup has none of its own; this stands for the default action)."""
        st["events"].append(("SIGTERM handler",))
        raise SystemExit(128 + signum)

    previous = signal.signal(signal.SIGTERM, handler)
    try:
        M.setup(cache, None, card=st["uuid"], compile_kernels=False, lister=lambda: listing)
    except BaseException as e:  # noqa: BLE001 (the scenario checks what came out)
        st["raised"] = e
    finally:
        signal.signal(signal.SIGTERM, previous)
        pci.close()


@then(
    parsers.re(
        r"the card saw PCI_COMMAND written as (?P<value>0x[0-9a-f]+), then 1 written to 0x1103c0, "
        r"then 1 written to 0x8403c0, then setup's failure line, then the SIGTERM handler"
    )
)
def _t_setup_order(st, value):
    """The quiesce, setup's failure line, then the held SIGTERM, then the close."""
    expected = [_bus_master(value), _GSP, _SEC2, ("setup failed line",), ("SIGTERM handler",), ("close",)]
    assert _writes(st) == expected
    assert isinstance(st["raised"], SystemExit) and st["raised"].code == 143


@then("setup's failure line names the boot's error")
def _t_setup_line(st):
    """The same line setup prints when no signal is held."""
    assert st["setup_line"] == "setup failed: RuntimeError: " + str(st["boot_error"])


@given("the test variables EMFDTD_TINYGPU_TESTING=1 and EMFDTD_TINYGPU_TEST_HOOK=fail:BOOT")
def _g_hook_vars(monkeypatch):
    """Both variables, for this scenario only."""
    monkeypatch.setenv(W.TESTING_VARIABLE, "1")
    monkeypatch.setenv(W.HOOK_VARIABLE, "fail:BOOT")


@given("the test variable EMFDTD_TINYGPU_TEST_HOOK=fail:BOOT alone")
def _g_hook_alone(monkeypatch):
    """The hook without the testing variable."""
    monkeypatch.delenv(W.TESTING_VARIABLE, raising=False)
    monkeypatch.setenv(W.HOOK_VARIABLE, "fail:BOOT")


class FakeRpcQueue:
    """Stands for tinygrad 0.14.0's NVRpcQueue (ip.py:19-30): its __init__ waits for the GSP to set the queue
    up."""

    def __init__(self, gsp, view, completion_q_view=None):
        """The queue is up (a healthy GSP)."""
        self.view = view


def _fake_ip():
    """A stand-in for tinygrad's runtime/support/nv/ip module with its own NVRpcQueue class."""
    return types.SimpleNamespace(NVRpcQueue=type("NVRpcQueue", (FakeRpcQueue,), {}))


@given("the boot waits for the GSP's status queue after the booter has run")
def _g_boot_waits(st):
    """The fake boot builds the command queue (NV_GSP.init_sw, ip.py:387), runs the booter (NV_FLCN.init_hw),
    then builds the status queue with its completion view (NV_GSP.init_hw, ip.py:511), in tinygrad's order
    (nvdev.py:85-86)."""
    st["ip"] = _fake_ip()

    def during(events):
        """The command queue, the booter, the status queue."""
        st["ip"].NVRpcQueue(None, "cmd queue", None)
        events.append(("command queue up",))
        events.append(("booter ran",))
        st["ip"].NVRpcQueue(None, "status queue", "cmd queue")
        events.append(("status queue up",))

    st["during"] = during


@when("the helper arms its test hook and opens the card as --serve does")
def _w_hook_open(st, monkeypatch):
    """The hook read from the environment and armed (__main__.apply_test_hook) on the stand-in ip module, then
    TinyGpuDevice, then the card closed."""
    monkeypatch.setattr(M, "_say", lambda text: st["log"].append(text))
    hook = W.TestHook.from_environment(P.NAMES)
    M.apply_test_hook(hook, "tinygpu", ip=st["ip"])
    _w_open(st, monkeypatch)


@then("the error says the failure was forced by the test hook")
def _t_forced_error(st):
    """tinygrad's own message for the queue wait, marked as forced; the boot never reached the status
    queue."""
    assert isinstance(st["raised"], TimeoutError)
    assert str(st["raised"]) == "RPC queue not initialized: " + Q.FORCED
    assert ("command queue up",) in st["events"] and ("booter ran",) in st["events"]
    assert ("status queue up",) not in st["events"]


@then("the helper logged that the hook was armed and that the boot failed on purpose")
def _t_forced_logged(st):
    """Both lines, before the quiesce's."""
    armed = next(i for i, x in enumerate(st["log"]) if x.startswith("test hook armed"))
    forced = next(i for i, x in enumerate(st["log"]) if "fails here on purpose" in x)
    first_quiesce = next(i for i, x in enumerate(st["log"]) if x.startswith("quiesce:"))
    assert armed < forced < first_quiesce, st["log"]


@when("the helper reads its test hook")
def _w_read_hook(st):
    """TestHook.from_environment, keeping what it raised."""
    try:
        st["hook"] = W.TestHook.from_environment(P.NAMES)
    except W.HookRefused as e:
        st["raised"] = e


@then("the hook is refused, naming EMFDTD_TINYGPU_TESTING")
def _t_hook_refused(st):
    """HookRefused, naming the testing variable."""
    assert isinstance(st.get("raised"), W.HookRefused) and W.TESTING_VARIABLE in str(st["raised"])


@then(
    "arming the forced failure directly without the variable is refused too, "
    "leaving tinygrad's queue as it was"
)
def _t_force_refused(st):
    """force_boot_failure refuses without EMFDTD_TINYGPU_TESTING=1 and does not touch NVRpcQueue."""
    ip = _fake_ip()
    original = ip.NVRpcQueue.__init__
    with pytest.raises(RuntimeError, match=W.TESTING_VARIABLE):
        Q.force_boot_failure(st["log"].append, ip=ip, environ={})
    assert ip.NVRpcQueue.__init__ is original


@then("fail:BOOT on the reference device is refused")
def _t_reference_refused(st, monkeypatch):
    """With the testing variable set, the hook still refuses the reference backend, which has no boot."""
    monkeypatch.setenv(W.TESTING_VARIABLE, "1")
    hook = W.TestHook.from_environment(P.NAMES)
    assert hook.action == "fail" and hook.opcode == "BOOT"
    with pytest.raises(RuntimeError, match="needs --backend tinygpu"):
        M.apply_test_hook(hook, "reference", ip=_fake_ip())


@given(parsers.re(r"its vendor ID reads (?P<value>0x[0-9a-f]+) in a 2-byte read"))
def _g_vendor16(st, value):
    """A 2-byte vendor-ID config read returns `value`: 0x0001 is what a card still initializing after a reset
    answers (CRS, read in the PCI Express spec, not measured here), any other value is not NVIDIA's."""
    st["vendor16"] = int(value, 16)


@given(parsers.parse('its 2-byte vendor-ID read fails with "{text}"'))
def _g_vendor16_fails(st, text):
    """Each 2-byte vendor-ID read raises `text` (the server refusing it, not the card leaving)."""
    st["vendor16"] = RuntimeError(text)


@given(
    parsers.re(
        r"its 2-byte vendor-ID reads answer "
        r"(?P<values>0x[0-9a-f]+(?:, 0x[0-9a-f]+)*, then 0x[0-9a-f]+)"
    )
)
def _g_vendor16_sequence(st, values):
    """The 2-byte vendor-ID reads answer these values in order, the last one from then on."""
    st["vendor16"] = [int(v, 16) for v in values.replace(", then", ",").split(", ")]


@then("the helper logged that the card is not ready because its vendor-ID read failed, with bus master off")
def _t_logged_vendor_read_failed(st):
    """The not-ready line names the failed read; bus master was turned off just before, so there is no
    switch-off advice (the main safeguard ran)."""
    assert _logged(st, "not ready"), st["log"]
    assert _logged(st, "vendor-ID read before the GSP reset failed"), st["log"]
    assert _logged(st, "bus master off (PCI_COMMAND"), st["log"]
    assert not _logged(st, "switch the enclosure off"), st["log"]
    assert not _logged(st, "falcons are not held"), st["log"]
    assert _logged(st, "no further register access"), st["log"]


@then(
    "the helper logged that neither safeguard ran and to switch the enclosure off, shutting an Intel Mac "
    "down first"
)
def _t_logged_switch_off(st):
    """Bus master not confirmed off and no falcon held: the line says so and gives the person's step."""
    assert _logged(st, "neither safeguard ran"), st["log"]
    assert _logged(st, "switch the enclosure off (on an Intel Mac, shut the Mac down first)"), st["log"]


@then("the helper logged that bus master was not confirmed off with only GSP held, and to switch off")
def _t_logged_partial_switch_off(st):
    """One falcon held is not enough when bus master may still be on: SEC2 could still reach host memory."""
    assert _logged(st, "bus master not confirmed off and only GSP held"), st["log"]
    assert _logged(st, "switch the enclosure off (on an Intel Mac, shut the Mac down first)"), st["log"]


@then("the GSP reset was written and read back, and the SEC2 reset was not written")
def _t_gsp_only(st):
    """One register write and its read-back, both at the GSP's ENGINE register; nothing at the SEC2's."""
    bar = [e for e in st["events"] if e[0] in ("register write", "register read")]
    assert [e[0] for e in bar] == ["register write", "register read"], st["events"]
    assert all(e[1] == Q.GSP_FALCON_ENGINE for e in bar), st["events"]


@then("the helper logged that only GSP is held in reset and the card gets no further register access")
def _t_logged_gsp_only(st):
    """The partial result and the not-ready line, which no longer claims that no register was touched, and no
    line that contradicts "only GSP held"."""
    assert _logged(st, "only GSP held in reset"), st["log"]
    assert not _logged(st, "falcons are not held"), st["log"]
    assert not _logged(st, "neither safeguard ran"), st["log"]
    assert _logged(st, "no further register access"), st["log"]
    assert not _logged(st, "no register read or write"), st["log"]


@then("no register was written or read")
def _t_no_bar(st):
    """Not one BAR access."""
    assert not [e for e in st["events"] if e[0] in ("register write", "register read")], st["events"]


@then(
    parsers.re(
        r"the helper logged that the card is not ready and is not touched again, naming "
        r"(?P<value>0x[0-9a-f]+)"
    )
)
def _t_logged_not_ready(st, value):
    """The not-ready line names the vendor value read and says nothing more touches the card."""
    assert _logged(st, f"vendor ID reads {value}"), st["log"]
    assert _logged(st, "not ready"), st["log"]
    assert _logged(st, "no further register access"), st["log"]


@then("the helper logged that PCI_COMMAND read all ones while the vendor ID read 0x10de")
def _t_logged_misread(st):
    """The message tells the misread apart from a card that left: the vendor value is named."""
    assert _logged(st, "PCI_COMMAND reads 0xffff while its vendor ID reads 0x10de"), st["log"]


@then("the helper logged the vendor ID 0x10de before each of the four register accesses")
def _t_logged_vendor_each(st):
    """Each vendor read before a BAR access is logged with its value (four: two writes, two read-backs)."""
    lines = [line for line in st["log"] if "vendor ID 0x10de before" in line]
    assert len(lines) == 4, st["log"]
