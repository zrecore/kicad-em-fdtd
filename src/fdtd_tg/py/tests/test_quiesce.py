"""Step definitions for features/quiesce.feature (tinygpu_helper/quiesce.py and the places that call it). A
fake card records, in one ordered list, every config read and write, every register write and read, its close,
the helper's replies and the SIGTERM handler, so the order of the quiesce's steps is checked without a card, a
GPU or tinygrad. The card scenarios run the helper's real TinyGpuDevice (devices.py) against a stand-in for
the parts of tinygrad 0.14.0 it imports (put in sys.modules for the scenario only): Device["NV"] builds the
card's NVDev through ops_nv.NVDev, as PCIIface does, and lists the device for the exit teardown only once it
is built, as tinygrad's Device does (device.py:33-37). The run scenarios drive the real EngineServer over real
pipes."""

import os
import signal
import struct
import sys
import types

import numpy as np
import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from tinygpu_helper import __main__ as M
from tinygpu_helper import devices as D
from tinygpu_helper import kernels as K
from tinygpu_helper import protocol as P
from tinygpu_helper import quiesce as Q
from tinygpu_helper import server as S

from support import Run

scenarios("features/quiesce.feature")

WRITES = ("config write", "register write")
ADA_UUID = "746710de2803c51d"  # an RTX 4060 Ti (AD106, 10de:2803) in a box whose UID ends c51d
BLACKWELL_UUID = "746710de2c05ab12"  # an RTX 5070 Ti (GB203, 10de:2c05)
SUBSYSTEM = 0x1427196E  # subsystem 1427, subsystem vendor 196e (config offset 0x2c)


class FakePci:
    """tinygrad's PCI device object as the helper uses it: config reads (PCI ids at 0x00 and 0x2c, PCI_COMMAND
    at 0x04), write_config_flush (writes, then reads back, as tinygrad's PCIDevice does) and close() for the
    end of the connection. Every access lands in the shared ordered list."""

    def __init__(self, events, command, device_id, config_fails=False):
        """`command` is what PCI_COMMAND reads, `device_id` the PCI device id the card answers with;
        `config_fails` makes every config write raise (a server that refuses it)."""
        self.events, self.command, self.device_id = events, command, device_id
        self.config_fails = config_fails

    def read_config(self, offset, size):
        """The register at `offset`."""
        self.events.append(("config read", offset, size))
        if offset == 0x00:
            return (self.device_id << 16) | 0x10DE
        if offset == 0x2C:
            return SUBSYSTEM
        return self.command

    def write_config_flush(self, offset, value, size):
        """Records the write (or raises when config writes fail), then reads back."""
        if self.config_fails:
            raise RuntimeError("RPC failed: config write refused")
        self.events.append(("config write", offset, value, size))
        self.command = value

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

    def __init__(self, pci_dev):
        """Keeps the PCI device and a register file, then boots."""
        self.pci_dev, self.mmio, self.regs = pci_dev, object(), {}
        if self.during_boot is not None:
            self.during_boot(pci_dev.events)
        if self.boot_error is not None:
            raise self.boot_error

    def wreg(self, addr, value):
        """A BAR0 register write."""
        self.pci_dev.events.append(("register write", addr, value))
        self.regs[addr] = value

    def rreg(self, addr):
        """A BAR0 register read (what was last written, as the ENGINE registers do)."""
        self.pci_dev.events.append(("register read", addr))
        return self.regs.get(addr, 0)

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
    ops_nv.NVDev = type("NVDev", (FakeNVDev,), {"boot_error": st["boot_error"], "during_boot": during})
    registry = FakeRegistry(st, ops_nv)
    mods = {
        "tinygrad": types.ModuleType("tinygrad"),
        "tinygrad.device": types.ModuleType("tinygrad.device"),
        "tinygrad.helpers": types.ModuleType("tinygrad.helpers"),
        "tinygrad.runtime": types.ModuleType("tinygrad.runtime"),
        "tinygrad.runtime.ops_nv": ops_nv,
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


def kernel_cache_for(path, uuid):
    """A kernel cache in which setup recorded card `uuid` as sm_89 and left a (fake) cubin for every
    kernel."""
    K.update_card_record(path, uuid, {"arch": "sm_89", "pci": f"10de:{uuid[8:12]}"})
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
    }
    yield s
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
    return [e for e in st["events"] if e[0] in WRITES + ("close", "frame", "SIGTERM handler")]


def _make_pci(st):
    """The fake card of the scenario."""
    device_id = st["answer_id"] or int(st["uuid"][8:12], 16)
    st["pci"] = FakePci(st["events"], st["command"], device_id, st["config_fails"])
    return st["pci"]


def _open_tinygpu(st, monkeypatch):
    """Builds the helper's TinyGpuDevice on the fake card; returns it, or keeps what it raised in
    st["raised"]."""
    install_fake_tinygrad(monkeypatch, st)
    cache = kernel_cache_for(st["tmp"] / "cache", st["uuid"])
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
    return D.TinyGpuDevice(
        cache, st["uuid"], say=st["log"].append, lister=lambda: listing if st["attached"] else []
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
    assert st["ops_nv"].NVDev.__name__ == "NVDev", "the guard must give tinygrad its class back"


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
    st["stderr"] = stderr
    try:
        st["result"] = M.open_held(lambda: _open_tinygpu(st, monkeypatch))
    except SystemExit as e:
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
    assert st["stderr"] == ["RuntimeError: " + str(st["boot_error"])]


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


@then("the helper logged that the card did not answer its config read")
def _t_logged_absent(st):
    """The all-ones read is said, and nothing was written to PCI_COMMAND."""
    assert _logged(st, "the card did not answer its config read (0xffff)"), st["log"]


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
