"""Step definitions for features/card_access_guard.feature: the opt-in guard_card_access switch
(tinygpu_helper/access_guard.py, installed by overrides.install) on a stand-in for tinygrad 0.14.0's system
module. A stand-in card records every request it receives, with whether it was still on the bus, and the
guard's "gone" line lands in the same list, so "nothing was sent after the guard marked the card gone" is read
off one ordered list. The simulated open and unload use the helper's own point_flush, pin_link and clear_flush
on top of requests shaped like tinygrad's (nvdev.py:75-121, ip.py:186-210). No card, GPU or tinygrad is
needed."""

import contextlib
import struct
import types

import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from tinygpu_helper import access_guard as G
from tinygpu_helper import overrides as O
from tinygpu_helper import quiesce as Q

scenarios("features/card_access_guard.feature")

MMIO_READ, MMIO_WRITE, SYSMEM_WRITE = 6, 7, 10  # tinygrad 0.14.0's RemoteCmd values (system.py:309-310)
GUARDED = ("read_config", "write_config", "reset", "_bulk_read", "_bulk_write")
CAP = 0x68  # the stand-in card's PCI Express capability (after a power-management one at 0x60)


class StandInCard:
    """A card's config space and BAR0 registers. Every request lands in `sent` as (request, on the bus); the
    card leaves the bus on receiving request number `leave_at` (1-based), whose reply is already all ones."""

    def __init__(self, leave_at=None):
        """A card on the bus with vendor 10de, PCI_COMMAND 0x0406 and a PCI Express link at 8 GT/s x4."""
        self.sent, self.leave_at, self.present = [], leave_at, True
        self.regs = {}
        self.config = {0x00: 0x10DE, 0x02: 0x2803, 0x04: 0x0406, 0x06: 0x0010, 0x34: 0x0060, 0x3C: 0x00}
        self.config.update({0x60: 0x6801, CAP: 0x0010, CAP + 0x12: 0x1043, CAP + 0x30: 0x0004})

    def receive(self, request):
        """Records a request; returns whether the card answers it."""
        if self.leave_at is not None and len(self.sent) + 1 == self.leave_at:
            self.present = False
        self.sent.append((request, self.present))
        return self.present


def remote_class():
    """A fresh stand-in for tinygrad 0.14.0's RemotePCIDevice (system.py:332-412) as far as the guard wraps
    it: config reads and writes, reset, and BAR or host-memory requests by command (each test wraps its
    own)."""

    class RemotePCIDevice:
        """One card's connection."""

        def __init__(self, card):
            """Talks to `card`."""
            self.card = card

        def read_config(self, offset, size):
            """A config read: the card's value, all ones once it has left."""
            if not self.card.receive(("read_config", offset, size)):
                return (1 << (8 * size)) - 1
            value = self.card.config.get(offset, 0)
            if size == 4:
                value |= self.card.config.get(offset + 2, 0) << 16
            return value & ((1 << (8 * size)) - 1)

        def write_config(self, offset, value, size):
            """A config write (lost once the card has left)."""
            if self.card.receive(("write_config", offset, value, size)):
                self.card.config[offset] = value

        def write_config_flush(self, offset, value, size):
            """PCIDevice's: a write, then a read back (system.py:206-208)."""
            self.write_config(offset, value, size)
            self.read_config(offset, size)

        def reset(self):
            """The server's reset of the card."""
            self.card.receive(("reset",))

        def _bulk_read(self, cmd, idx, offset, size):
            """A read of `size` bytes (BAR registers for MMIO_READ): all ones once the card has left."""
            if not self.card.receive(("_bulk_read", cmd, idx, offset, size)):
                return b"\xff" * size
            if size == 4:
                return struct.pack("<I", self.card.regs.get(offset, 0))
            return bytes(size)

        def _bulk_write(self, cmd, idx, offset, data):
            """A write (to BAR registers for MMIO_WRITE)."""
            if self.card.receive(("_bulk_write", cmd, idx, offset, bytes(data))) and len(data) == 4:
                self.card.regs[offset] = struct.unpack("<I", bytes(data))[0]

        def alloc_sysmem(self, size, vaddr=0, contiguous=False):
            """The server maps host memory for the card (MAP_SYSMEM)."""
            self.card.receive(("alloc_sysmem", size))
            return bytearray(size), [0x1000]

        def bar_info(self, bar_idx):
            """The server reports a BAR's address and size (MAP_BAR)."""
            self.card.receive(("bar_info", bar_idx))
            return (0x80000000, 0x1000000)

        def resize_bar(self, bar_idx):
            """The server resizes a BAR."""
            self.card.receive(("resize_bar", bar_idx))

    class APLRemotePCIDevice(RemotePCIDevice):
        """TinyGPU's device: its own alloc_sysmem (MAP_SYSMEM_FD, system.py:439-445)."""

        def alloc_sysmem(self, size, vaddr=0, contiguous=False):
            """The server maps host memory and passes its fd."""
            self.card.receive(("alloc_sysmem fd", size))
            return bytearray(size), [0x1000]

    RemotePCIDevice.apl = APLRemotePCIDevice
    return RemotePCIDevice


def stand_in_system():
    """tinygrad's system module as far as the guard reads it: RemotePCIDevice and RemoteCmd."""
    cmd = types.SimpleNamespace(MMIO_READ=MMIO_READ, MMIO_WRITE=MMIO_WRITE, SYSMEM_WRITE=SYSMEM_WRITE)
    remote = remote_class()
    return types.SimpleNamespace(RemotePCIDevice=remote, APLRemotePCIDevice=remote.apl, RemoteCmd=cmd)


class Registers:
    """tinygrad's NVDev as the helper's code uses it (rreg, wreg, mmio, pci_dev), on BAR0 requests."""

    def __init__(self, dev):
        """Registers of the connection `dev`."""
        self.pci_dev, self.mmio = dev, object()

    def rreg(self, addr):
        """A 4-byte BAR0 read (RemoteMMIOInterface.__getitem__ -> _bulk_read)."""
        return struct.unpack("<I", self.pci_dev._bulk_read(MMIO_READ, 0, addr, 4))[0]

    def wreg(self, addr, value):
        """A 4-byte BAR0 write (RemoteMMIOInterface.__setitem__ -> _bulk_write)."""
        self.pci_dev._bulk_write(MMIO_WRITE, 0, addr, struct.pack("<I", value))


def open_and_unload(dev, say):
    """The requests of a warm open, a boot with the flush page and the link pin, and a clean unload, as one
    list of steps (each a callable): run in order, a caller that goes on after every error sees them all."""
    r = Registers(dev)
    return [
        lambda: r.rreg(O.NV_PFB_PRI_MMU_WPR2_ADDR_HI),  # nvdev.py:105
        lambda: dev.write_config_flush(0x04, dev.read_config(0x04, 2) & ~0x4, 2),  # :106
        dev.reset,  # :108
        lambda: dev.write_config_flush(0x04, dev.read_config(0x04, 2) | 0x4, 2),  # :111
        lambda: r.rreg(0x0),  # NV_PMC_BOOT_0, :112
        lambda: r.rreg(0xA00),  # NV_PMC_BOOT_42, :113
        lambda: dev._bulk_read(MMIO_READ, 0, 0x300000, 0x100000),  # the VBIOS, ip.py:111
        lambda: O.point_flush(r, 0x123456789000, say),
        lambda: O.pin_link(dev, say),
        lambda: r.wreg(Q.GSP_FALCON_ENGINE, 1),  # the first falcon reset, ip.py:273-275
        lambda: r.wreg(Q.GSP_FALCON_ENGINE, 0),
        lambda: dev._bulk_write(SYSMEM_WRITE, 3, 0, b"\0" * 64),  # host memory, not the card's BAR
        lambda: r.rreg(0x110040),  # a mailbox
        lambda: r.wreg(0x110C00, 1),  # the unload's doorbell
        lambda: r.rreg(0x110C04),
        lambda: O.clear_flush(r, say),
    ]


def run_steps(steps):
    """Runs every step, going on after any error (the worst caller)."""
    for step in steps:
        with contextlib.suppress(Exception):  # the scenario reads the card's list, not the errors
            step()


def guarded(st, leave_at=None):
    """A stand-in card behind a freshly installed guard; returns (card, connection, guard)."""
    system = stand_in_system()
    card = StandInCard(leave_at)
    guard = G.install(system, say=lambda text: card.sent.append((("GONE", text), None)), at_exit=False)
    st["system"] = system
    return card, system.RemotePCIDevice(card), guard


def _requests(card):
    """The card's requests, without the guard's log markers."""
    return [(req, on) for req, on in card.sent if req[0] != "GONE"]


@pytest.fixture
def st():
    """The scenario's state."""
    return {"log": []}


# ---- givens --------------------------------------------------------------------------------
@given("a stand-in for tinygrad's system module")
def _g_system(st):
    """A stand-in, and its methods before anything is installed."""
    st["system"] = stand_in_system()
    st["before"] = {n: getattr(st["system"].RemotePCIDevice, n) for n in GUARDED}


@given("a guarded stand-in card that stays on the bus")
def _g_staying(st):
    """No leave."""
    st["card"], st["dev"], st["guard"] = guarded(st)


@given("a guarded stand-in card")
def _g_any(st):
    """The scenario chooses when it leaves."""


@given(parsers.parse("a guarded stand-in card whose BAR0 register 0x100 reads {value}"))
def _g_reg(st, value):
    """BAR0 0x100 holds `value`."""
    st["card"], st["dev"], st["guard"] = guarded(st)
    st["card"].regs[0x100] = int(value, 16)


@given("a guarded stand-in card that leaves the bus during the read of BAR0 register 0x100")
def _g_leaves_during(st):
    """The vendor-ID check is request 1 and the read request 2: the card leaves on request 2."""
    st["card"], st["dev"], st["guard"] = guarded(st, leave_at=2)


@given(parsers.parse("a guarded stand-in card whose config byte 0x3c reads {value}"))
def _g_byte(st, value):
    """Config byte 0x3c holds `value`."""
    st["card"], st["dev"], st["guard"] = guarded(st)
    st["card"].config[0x3C] = int(value, 16)


@given("a guarded stand-in card that the guard has marked gone during the boot")
def _g_marked(st):
    """The card left at the first request; a BAR read then marked it gone."""
    st["card"], st["dev"], st["guard"] = guarded(st, leave_at=1)
    with pytest.raises(G.CardGone):
        Registers(st["dev"]).rreg(0x0)
    assert st["guard"].gone is not None


# ---- whens ---------------------------------------------------------------------------------
@when(parsers.parse("guard_card_access is installed for PCI device {dev}"))
def _w_install(st, dev):
    """overrides.install with only the guard on, on the stand-in."""
    ip, nvdev, ops_nv = (types.SimpleNamespace() for _ in range(3))
    st["applied"] = O.install(
        {"guard_card_access": True},
        dev,
        ip=ip,
        nvdev=nvdev,
        ops_nv=ops_nv,
        system=st["system"],
        files_ok=True,
        say=st["log"].append,
    )


@when("the simulated open and unload run")
def _w_run(st):
    """Every step once."""
    run_steps(open_and_unload(st["dev"], st["log"].append))


@when(
    "the card leaves the bus at each request of the simulated open and unload in turn, the caller going on "
    "after every error"
)
def _w_each(st):
    """One run per request number, with the guard and without it."""
    card, dev, _ = guarded(st)
    run_steps(open_and_unload(dev, st["log"].append))
    total = len(_requests(card))
    st["cases"], st["unguarded"] = [], []
    for k in range(1, total + 1):
        card, dev, guard = guarded(st, leave_at=k)
        run_steps(open_and_unload(dev, st["log"].append))
        st["cases"].append((k, card, guard))
        bare = StandInCard(leave_at=k)
        run_steps(open_and_unload(remote_class()(bare), st["log"].append))
        st["unguarded"].append(sum(1 for _req, on in bare.sent if not on))
    st["total"] = total


@when("a host buffer, a BAR address and a BAR resize are asked for, on the card and on TinyGPU's device")
def _w_refuse_only(st):
    """alloc_sysmem, bar_info and resize_bar on RemotePCIDevice, and APLRemotePCIDevice's own alloc_sysmem."""
    st["sent_before"] = len(st["card"].sent)
    apl = st["system"].APLRemotePCIDevice(st["card"])
    calls = [
        lambda: st["dev"].alloc_sysmem(0x1000),
        lambda: st["dev"].bar_info(1),
        lambda: st["dev"].resize_bar(1),
        lambda: apl.alloc_sysmem(0x1000),
        lambda: apl.bar_info(0),
    ]
    st["raised"] = []
    for call in calls:
        try:
            call()
            st["raised"].append(None)
        except G.CardGone as e:
            st["raised"].append(e)


@when("that register is read through the guard")
def _w_read_reg(st):
    """rreg(0x100) through the guarded connection; keeps the value or the error."""
    try:
        st["value"] = Registers(st["dev"]).rreg(0x100)
    except G.CardGone as e:
        st["error"] = e


@when("that config byte is read through the guard")
def _w_read_byte(st):
    """A one-byte config read of 0x3c."""
    st["value"] = st["dev"].read_config(0x3C, 1)


@when("the quiesce runs on it")
def _w_quiesce(st):
    """quiesce.Guard bound to the guarded connection and its registers."""
    st["sent_before"] = len(st["card"].sent)
    q = Q.Guard(say=st["log"].append, forget=lambda: None)
    q.bind(st["dev"], Registers(st["dev"]))
    q.quiesce("test")
    st["quiesce"] = q


# ---- thens ---------------------------------------------------------------------------------
@then("RemotePCIDevice's read_config, write_config, reset, _bulk_read and _bulk_write are the guard's")
def _t_wrapped(st):
    """All five replaced; the switch is accepted on a GB20x id."""
    assert st["applied"] == ["guard_card_access"]
    cls = st["system"].RemotePCIDevice
    for name in GUARDED:
        assert getattr(cls, name) is not st["before"][name], name
        assert getattr(getattr(cls, name), "emfdtd_guard", False), name


@then("with every switch off RemotePCIDevice keeps tinygrad's own methods")
def _t_off(st):
    """Nothing installed with all switches off."""
    system = stand_in_system()
    before = {n: getattr(system.RemotePCIDevice, n) for n in GUARDED}
    assert O.install({"guard_card_access": False}, "2803", system=system, files_ok=True) == []
    assert {n: getattr(system.RemotePCIDevice, n) for n in GUARDED} == before


@then("every BAR request came right after a vendor-ID config read, and no other request did")
def _t_vendor_first(st):
    """The check precedes each MMIO request, and only those."""
    reqs = [req for req, _on in _requests(st["card"])]
    vendor = ("read_config", 0x00, 2)
    bar = [
        i
        for i, r in enumerate(reqs)
        if r[0] in ("_bulk_read", "_bulk_write") and r[1] in (MMIO_READ, MMIO_WRITE)
    ]
    checks = [i for i, r in enumerate(reqs) if r == vendor]
    assert checks == [i - 1 for i in bar], reqs  # one check right before each BAR request, and nowhere else
    assert any(r[0] == "_bulk_write" and r[1] == SYSMEM_WRITE for r in reqs)  # host memory: no check
    st["bar"], st["reqs"] = len(bar), reqs


@then("the guard counted one check per BAR request, and every other request it passed")
def _t_counted(st):
    """checks = BAR requests; requests = everything sent but the checks; nothing refused, nothing gone."""
    s = st["guard"].stats()
    assert s["checks"] == st["bar"] == 19 and s["confirms"] == 0, s
    assert s["requests"] == len(st["reqs"]) - s["checks"] and s["refused"] == 0 and not s["gone"], s
    assert st["guard"].summary().startswith("guard_card_access: "), st["guard"].summary()


@then("in every case the guard marked the card gone once, and no request reached the card after that")
def _t_each(st):
    """The reviewer's test (2026-12-27): the card leaving at each request in turn."""
    assert st["total"] >= 29, st["total"]
    for k, card, guard in st["cases"]:
        marks = [i for i, (req, _on) in enumerate(card.sent) if req[0] == "GONE"]
        assert len(marks) == 1, (k, card.sent)
        assert card.sent[marks[0] + 1 :] == [], (k, card.sent[marks[0] :])
        assert guard.gone is not None and guard.stats()["gone"], k


@then("in every case at most 3 requests reached the card between its leaving and the guard marking it gone")
def _t_blind(st):
    """What the guard cannot see: the request the card left on, then writes (config, reset, BAR, host memory)
    and long BAR reads up to the first read that comes back all ones (measured 2026-12-27: at most 3)."""
    worst = 0
    for k, card, _guard in st["cases"]:
        mark = next(i for i, (req, _on) in enumerate(card.sent) if req[0] == "GONE")
        blind = [req for req, on in card.sent[:mark] if on is False]
        assert 1 <= len(blind) <= 3, (k, blind)
        worst = max(worst, len(blind))
    assert worst == 3, worst


@then("each raised CardGone and no request reached the card or the server")
def _t_refuse_only(st):
    """Refused unsent; the guard counted them."""
    assert all(isinstance(e, G.CardGone) for e in st["raised"]), st["raised"]
    assert st["card"].sent[st["sent_before"] :] == []
    assert st["guard"].stats()["refused"] >= 5


@then("without the guard, requests reach a card that has left in most of the same cases")
def _t_control(st):
    """The control: the stand-in is not trivially safe."""
    late = sum(1 for n in st["unguarded"] if n > 1)
    assert late > len(st["unguarded"]) // 2, st["unguarded"]
    st["log"].append(f"unguarded: {late} of {len(st['unguarded'])} cases sent requests after the card left")


@then("the read gives 0xbadf1234, the card is not marked gone, and no confirming read was made")
def _t_badf(st):
    """A PRI error is the card's answer."""
    assert st["value"] == 0xBADF1234 and st["guard"].gone is None
    assert st["guard"].stats()["confirms"] == 0 and st["guard"].stats()["checks"] == 1


@then("the read gives 0xffffffff after one confirming vendor-ID read, and the card is not marked gone")
def _t_confirmed(st):
    """A register that reads all ones on an answering card."""
    assert st["value"] == 0xFFFFFFFF and st["guard"].gone is None
    s = st["guard"].stats()
    assert s["confirms"] == 1 and s["checks"] == 2, s
    assert [req for req, _on in st["card"].sent][-1] == ("read_config", 0x00, 2)


@then("the read raises CardGone after one confirming vendor-ID read, and the card is marked gone")
def _t_confirm_gone(st):
    """The card left during the read: the confirmation says so."""
    assert isinstance(st.get("error"), G.CardGone) and st["guard"].gone is not None
    assert st["guard"].stats()["confirms"] == 1
    sent = [req for req, _on in st["card"].sent]
    assert sent[:3] == [
        ("read_config", 0x00, 2),
        ("_bulk_read", MMIO_READ, 0, 0x100, 4),
        ("read_config", 0x00, 2),
    ]
    assert len(sent) == 4 and sent[3][0] == "GONE", sent


@then("the read gives 0xff and the card is not marked gone")
def _t_byte(st):
    """Only reads of two bytes or more can say the card left."""
    assert st["value"] == 0xFF and st["guard"].gone is None


@then("no request reached the card during the quiesce")
def _t_nothing(st):
    """Every quiesce request was refused unsent."""
    assert st["card"].sent[st["sent_before"] :] == [], st["card"].sent[st["sent_before"] :]


@then("the quiesce logged that the card has left the bus and is not touched again")
def _t_quiesce_log(st):
    """The quiesce read CardGone as the card having left."""
    assert st["quiesce"].gone is not None
    assert any("has left the bus" in line and "no further access" in line for line in st["log"]), st["log"]
    assert not any("could not be turned off" in line for line in st["log"]), st["log"]
