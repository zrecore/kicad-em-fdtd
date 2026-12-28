"""Step definitions for features/identity.feature: the cards' identity (tinygpu_helper.iokit), the per-card
setup records (kernels.py, __main__.setup/adopt/probe), the checks before and after a card is opened
(devices.py) and one real helper refusing the wrong card. Every listing is synthetic (no enclosure of a real
machine)."""

import json
import os
import plistlib
import subprocess
import sys
import time

import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from tinygpu_helper import __main__ as M
from tinygpu_helper import checks as C
from tinygpu_helper import devices as D
from tinygpu_helper import iokit
from tinygpu_helper import kernels as K
from tinygpu_helper import protocol as P

from support import PKG_ROOT, Client

scenarios("features/identity.feature")


def le(value):
    """A 4-byte little-endian IOKit data property."""
    return int(value).to_bytes(4, "little")


def display(device, subsystem=(0x196E, 0x1427), registry=0x100000100):
    """An NVIDIA display device entry (class 0x030000) as ioreg -a prints it."""
    return {
        "IORegistryEntryName": "display",
        "vendor-id": le(0x10DE),
        "device-id": le(int(device, 16)),
        "class-code": le(0x030000),
        "subsystem-vendor-id": le(subsystem[0]),
        "subsystem-id": le(subsystem[1]),
        "IORegistryEntryID": registry,
        "IOPCIExpressLinkStatus": 0x1041,
    }


def root_port(n, *children):
    """A Thunderbolt PCIe root port "pcicN-bridge" (slot "Slot-N") holding `children` behind a bridge."""
    bridge = {
        "IORegistryEntryName": "pci-bridge",
        "IORegistryEntryChildren": [{"IORegistryEntryChildren": list(children)}],
    }
    return {
        "IORegistryEntryName": f"pcic{n}-bridge",
        "AAPL,slot-name": f"Slot-{n}".encode() + b"\x00\x00",
        "IORegistryEntryChildren": [{"IORegistryEntryName": "IOPP", "IORegistryEntryChildren": [bridge]}],
    }


def thunderbolt(buses):
    """system_profiler SPThunderboltDataType -json with {bus number: [(uid, name), ...]} (the first device
    on a bus, the others chained behind it)."""
    out = []
    for n, devs in buses.items():
        items, node = [], None
        for uid, name in devs:
            d = {"_name": name, "device_name_key": name, "switch_uid_key": uid, "vendor_name_key": "Maker"}
            if node is None:
                items.append(d)
            else:
                node["_items"] = [d]
            node = d
        out.append({"_name": f"thunderboltusb4_bus_{n}", "_items": items})
    return json.dumps({"SPThunderboltDataType": out})


@pytest.fixture
def st(tmp_path):
    """The scenario's state."""
    return {"tmp": tmp_path, "clients": [], "cache": tmp_path / "cache"}


@pytest.fixture(autouse=True)
def _close(st):
    """Closes every helper a scenario started."""
    yield
    for c in st["clients"]:
        c.close()


def card(device, uuid_suffix, subsystem=("196e", "1427")):
    """A listed card as iokit.identify() gives it (for the record and preflight steps)."""
    return {
        "uuid": "746710de" + device + uuid_suffix,
        "vendor": "10de",
        "device": device,
        "subsystem_vendor": subsystem[0],
        "subsystem": subsystem[1],
        "root": 2,
        "root_name": "Slot-2",
        "enclosure_uid": "00aa",
        "enclosure_name": "Box",
        "note": "",
    }


# ---- listings ------------------------------------------------------------------------------
@given("an IOKit listing with two 10de:2c05 display devices under Slot-0 and Slot-2")
def _g_two(st):
    """Two identical cards, one per port."""
    st["pci"] = plistlib.dumps(
        [root_port(0, display("2c05")), root_port(2, display("2c05", registry=0x100000200))]
    )


@given("an IOKit listing with one 10de:2c05 display device under Slot-0")
def _g_one0(st):
    """One card on port 0."""
    st["pci"] = plistlib.dumps([root_port(0, display("2c05"))])


@given("an IOKit listing with one 10de:2803 display device under Slot-1")
def _g_one1(st):
    """One card on port 1."""
    st["pci"] = plistlib.dumps([root_port(1, display("2803"))])


@given("a Thunderbolt listing with enclosure U0 on bus 0 and enclosure U2 on bus 2")
def _g_tb_two(st):
    """Two boxes, one per bus."""
    st["tb"] = thunderbolt({0: [("0x00AA000000000000", "Box A")], 2: [("0x00BB000000000000", "Box B")]})


@given("a Thunderbolt listing with enclosure U0 on bus 0")
def _g_tb_one(st):
    """One box on bus 0."""
    st["tb"] = thunderbolt({0: [("0x00AA000000000000", "Box A")]})


@given("a Thunderbolt listing with two devices daisy-chained on bus 1")
def _g_tb_chain(st):
    """A dock with the box behind it: which one holds the card is not known."""
    st["tb"] = thunderbolt({1: [("0x0011000000000000", "Dock"), ("0x00AA000000000000", "Box A")]})


@given("a Thunderbolt listing that reports the same enclosure UID on bus 0 and on bus 2")
def _g_tb_same(st):
    """An impossible listing that would give two cards one uuid."""
    st["tb"] = thunderbolt({0: [("0x00AA000000000000", "Box")], 2: [("0x00AA000000000000", "Box")]})


@when("the helper identifies the cards")
def _w_identify(st):
    """Parse both listings and join them."""
    st["cards"] = iokit.identify(iokit.parse_pci(st["pci"]), iokit.parse_thunderbolt(st["tb"]))


@when("the same box is plugged into the port of bus 2 instead")
def _w_moved(st):
    """The same card and box, now on port 2."""
    st["first"] = st["cards"][0]["uuid"]
    pci = plistlib.dumps([root_port(2, display("2c05", registry=0x100000999))])
    st["cards"] = iokit.identify(
        iokit.parse_pci(pci), iokit.parse_thunderbolt(thunderbolt({2: [("0x00AA000000000000", "Box A")]}))
    )


@then(parsers.parse('it lists two cards with different uuids, both starting "{prefix}"'))
def _t_two(st, prefix):
    """Two cards, two uuids, each 16 hex digits."""
    uuids = [c["uuid"] for c in st["cards"]]
    assert len(uuids) == 2 and uuids[0] != uuids[1], uuids
    assert all(u.startswith(prefix) and len(u) == 16 for u in uuids), uuids
    assert not any(c.get("duplicate") for c in st["cards"])


@then("each names its root (Slot-0, Slot-2) and its enclosure UID")
def _t_where(st):
    """Root and enclosure per card."""
    got = sorted((c["root_name"], c["enclosure_uid"]) for c in st["cards"])
    assert got == [("Slot-0", "00aa000000000000"), ("Slot-2", "00bb000000000000")], got


@then("the card's uuid is the same both times")
def _t_same(st):
    """The uuid follows the box."""
    assert st["cards"][0]["uuid"] == st["first"]


@then(parsers.parse('the card\'s uuid starts "{prefix}" and its note says "{text}"'))
def _t_port(st, prefix, text):
    """The port's uuid, said."""
    c = st["cards"][0]
    assert c["uuid"].startswith(prefix) and c["enclosure_uid"] is None and text in c["note"], c


@then("both cards are marked duplicate with a note to unplug all but one")
def _t_dup(st):
    """Both flagged."""
    assert all(c.get("duplicate") and "unplug all but one" in c["note"] for c in st["cards"]), st["cards"]


@given("system_profiler times out")
def _g_timeout(st):
    """A fake runner: ioreg answers with one card, system_profiler times out."""

    def run(argv, **kw):
        """ioreg's listing, or a timeout."""
        if os.path.basename(argv[0]) == "ioreg":
            return subprocess.CompletedProcess(argv, 0, plistlib.dumps([root_port(0, display("2c05"))]), b"")
        raise subprocess.TimeoutExpired(argv, kw.get("timeout", 1))

    st["run"] = run


@when("the helper lists the cards")
def _w_list(st):
    """list_cards through the fake runner, keeping the error."""
    try:
        st["cards"], st["error"] = iokit.list_cards(run=st["run"]), None
    except iokit.ListingError as e:
        st["error"] = e


@then("the listing raises an error naming system_profiler")
def _t_error(st):
    """No fallback: an error."""
    assert st["error"] is not None and "system_profiler" in str(st["error"]), st.get("cards")


@then(parsers.parse('"python -m tinygpu_helper --probe" exits 1 when ioreg fails'))
def _t_probe_exit(st):
    """The real probe with an ioreg first on PATH that fails (exit 1)."""
    bin_dir = st["tmp"] / "bin"
    bin_dir.mkdir()
    (bin_dir / "ioreg").write_text("#!/bin/sh\nexit 1\n")
    (bin_dir / "ioreg").chmod(0o755)
    env = dict(os.environ, PYTHONPATH=str(PKG_ROOT), PATH=f"{bin_dir}:{os.environ.get('PATH', '')}")
    p = subprocess.run(
        [sys.executable, "-m", "tinygpu_helper", "--probe", "--cache", str(st["cache"])],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(st["tmp"]),
        env=env,
    )
    assert p.returncode == 1 and "probe failed" in p.stderr and p.stdout.strip() == "", (
        p.returncode,
        p.stdout,
        p.stderr,
    )


# ---- records -------------------------------------------------------------------------------
def _cubins(cache, arch):
    """Fake cubins for every kernel of the current source, as setup leaves them."""
    cache.mkdir(parents=True, exist_ok=True)
    src = K.source()
    for name in K.KERNELS:
        K.cubin_path(cache, name, arch, src).write_bytes(b"cubin")


@given("card A (10de:2803) attached alone and set up for sm_89 without opening it")
def _g_setup_a(st):
    """setup --arch sm_89 with A attached (no compile: the cubins are made by hand)."""
    st["A"] = card("2803", "7a3f")
    _cubins(st["cache"], "sm_89")
    M.setup(st["cache"], "sm_89", None, compile_kernels=False, lister=lambda: [st["A"]])


@given("card B (10de:2c05) attached alone and set up for sm_120 in the same cache")
def _g_setup_b(st):
    """setup --arch sm_120 with B attached."""
    st["B"] = card("2c05", "77e0")
    _cubins(st["cache"], "sm_120")
    M.setup(st["cache"], "sm_120", None, compile_kernels=False, lister=lambda: [st["B"]])


@when("the probe lists A and then B")
def _w_probe_ab(st):
    """The probe with A attached, then with B attached."""
    st["rows"] = M.probe(st["cache"], lister=lambda: [st["A"]]) + M.probe(
        st["cache"], lister=lambda: [st["B"]]
    )


@then("A shows arch sm_89 and B shows arch sm_120, neither needing setup")
def _t_arches(st):
    """Each card's own arch."""
    got = {r["uuid"]: (r.get("arch"), r["needs_setup"]) for r in st["rows"]}
    assert got == {st["A"]["uuid"]: ("sm_89", False), st["B"]["uuid"]: ("sm_120", False)}, got


@then("both cubin sets are in the cache side by side and the kernels check passes for each")
def _t_both_cubins(st):
    """The kernels check for each card."""
    for c in (st["A"], st["B"]):
        row = C.check_kernels(st["cache"], [c])
        assert row["ok"], row
    assert C.check_kernels(st["cache"])["ok"]  # no card attached: every recorded card


@given("a kernel cache with a single record of the old kind (NVIDIA AD106, sm_89)")
def _g_legacy(st):
    """devices.json as setup wrote it before 2026-12-26, and its cubins."""
    _cubins(st["cache"], "sm_89")
    (st["cache"] / K.DEVICE_RECORD).write_text(
        json.dumps({"name": "NVIDIA AD106 (TinyGPU)", "vram_bytes": 17175674880, "arch": "sm_89"})
    )


@given("card A (10de:2803) attached alone")
def _g_a(st):
    """A, listed."""
    st["A"] = card("2803", "7a3f")


@when("the probe lists the cards")
def _w_probe(st):
    """The probe with A attached."""
    st["rows"] = M.probe(st["cache"], lister=lambda: [st["A"]])


@then(parsers.parse('A needs setup and its note says "{text}"'))
def _t_needs(st, text):
    """Not given to A by itself."""
    r = st["rows"][0]
    assert r["needs_setup"] and "arch" not in r and text in r["note"], r


@when("the record is adopted for A")
def _w_adopt(st):
    """--adopt --card A."""
    M.adopt(st["cache"], st["A"]["uuid"], lister=lambda: [st["A"]])
    st["rows"] = M.probe(st["cache"], lister=lambda: [st["A"]])


@then("A shows arch sm_89 and the name NVIDIA AD106 (TinyGPU)")
def _t_adopted(st):
    """The old record, now A's."""
    r = st["rows"][0]
    assert (r["arch"], r["name"], r["needs_setup"]) == ("sm_89", "NVIDIA AD106 (TinyGPU)", False), r
    assert K.read_records(st["cache"])["legacy"] is None


# ---- before and after opening ----------------------------------------------------------------
@given("two TinyGPU cards attached")
def _g_two_attached(st):
    """Two listed cards."""
    st["listed"] = [card("2c05", "1111"), card("2c05", "2222")]


@when("a run asks for the first of them")
def _w_ask_first(st):
    """preflight for the first."""
    try:
        D.preflight(st["listed"][0]["uuid"], st["listed"])
        st["error"] = None
    except D.CardMismatch as e:
        st["error"] = e


@then(parsers.parse('it is refused before opening with "{text}"'))
def _t_refused(st, text):
    """The single-device app's rule."""
    assert st["error"] is not None and text in str(st["error"]), st["error"]


@then("with one other card attached, a run asking for a card that is not there is refused naming both uuids")
def _t_not_there(st):
    """Asked for a card that is not attached."""
    other, asked = st["listed"][1], st["listed"][0]["uuid"]
    with pytest.raises(D.CardMismatch) as e:
        D.preflight(asked, [other])
    assert asked in str(e.value) and other["uuid"] in str(e.value)


@given("the setup record for card X has GPU UUID G1")
def _g_record_g1(st):
    """Card X's record in the cache."""
    st["X"] = "746710de2c05abcd"
    st["G1"] = "GPU-11111111-1111-1111-1111-111111111111"
    K.update_card_record(st["cache"], st["X"], {"gpu_uuid": st["G1"]})


@given("the reference helper reports GPU UUID G2 after opening")
def _g_hook_g2(st):
    """The identity test hook."""
    st["G2"] = "GPU-22222222-2222-2222-2222-222222222222"
    st["env"] = {D.IDENTITY_HOOK: json.dumps({"gpu_uuid": st["G2"]}), "EMFDTD_TINYGPU_TESTING": "1"}


@when("a run asks for card X")
def _w_run_x(st):
    """A reference helper started with --card X, sent HELLO."""
    cl = Client("reference", st["cache"], env=st["env"], extra_args=("--card", st["X"]))
    st["clients"].append(cl)
    st["t0"] = time.monotonic()
    st["reply"] = cl.call(P.HELLO)
    st["client"] = cl


@then("HELLO is refused naming X, G1 and G2")
def _t_refused_hello(st):
    """The error names all three."""
    status, payload = st["reply"]
    text = payload.decode(errors="replace")
    assert status == P.ERROR and st["X"] in text and st["G1"] in text and st["G2"] in text, text


@then("the helper has exited by itself within 10 seconds")
def _t_exited(st):
    """Nobody killed it."""
    st["client"].proc.wait(timeout=10)
    assert st["client"].proc.returncode == 1 and time.monotonic() - st["t0"] < 10


@given(parsers.parse("a card X listed with subsystem {sub}"))
def _g_sub(st, sub):
    """X as the listing gives it."""
    v, d = sub.split(":")
    st["X"] = card("2c05", "abcd", (v, d))


@when(parsers.parse("the card that opens says subsystem {sub}"))
def _w_opens(st, sub):
    """check_identity against the other maker's ids."""
    v, d = sub.split(":")
    got = {"vendor": "10de", "device": "2c05", "subsystem_vendor": v, "subsystem": d}
    try:
        D.check_identity(st["X"]["uuid"], D.expected_identity(st["X"]["uuid"], {}, st["X"]), got)
        st["error"] = None
    except D.CardMismatch as e:
        st["error"] = e


@then("the identity check refuses it naming both subsystems")
def _t_sub(st):
    """Both makers' ids in the message."""
    text = str(st["error"])
    assert st["error"] is not None and "1427" in text and "89f4" in text, text


@given("card A (10de:2803) set up for sm_89 and card B (10de:2c05) set up for sm_120 in one cache")
def _g_two_records(st):
    """Two records and both cubin sets, written as setup --arch leaves them."""
    st["A"], st["B"] = card("2803", "7a3f"), card("2c05", "77e0")
    for c, arch in ((st["A"], "sm_89"), (st["B"], "sm_120")):
        _cubins(st["cache"], arch)
        K.update_card_record(
            st["cache"], c["uuid"], {"arch": arch, "overrides": {"gsp_fw_570_190": arch == "sm_120"}}
        )


@when("B alone is attached and a run names no card")
def _w_resolve_b(st):
    """resolve_card as TinyGpuDevice calls it before opening."""
    st["resolved"] = D.resolve_card(st["cache"], None, lambda: [st["B"]])


@then("the run resolves to B with arch sm_120 and B's own record")
def _t_resolved_b(st):
    """B's uuid, arch and overrides, never A's."""
    uuid, listed, record, arch = st["resolved"]
    assert (uuid, listed["uuid"], arch) == (st["B"]["uuid"], st["B"]["uuid"], "sm_120")
    assert record["overrides"] == {"gsp_fw_570_190": True}


@when("a card C (10de:2c05) with no record is attached alone and a run names no card")
def _w_resolve_c(st):
    """resolve_card with an unrecorded card attached; keeps the error."""
    st["C"] = card("2c05", "0c0c")
    try:
        D.resolve_card(st["cache"], None, lambda: [st["C"]])
        st["error"] = None
    except FileNotFoundError as e:
        st["error"] = e


@then("the run is refused before opening, telling to set up card C")
def _t_refused_c(st):
    """The setup command names C."""
    assert st["error"] is not None and "setup.sh --card " + st["C"]["uuid"] in str(st["error"]), st["error"]


class Grouped(RuntimeError):
    """An exception that groups others as tinygrad's ExceptionGroup does (`exceptions`; any Python
    version)."""

    def __init__(self, message, inner):
        """`message`, grouping the exceptions `inner`."""
        super().__init__(message)
        self.exceptions = tuple(inner)


@given(parsers.parse('tinygrad\'s "{outer}" grouping a GSP boot failure "{inner}"'))
def _g_grouped(st, outer, inner):
    """The open's failure as tinygrad raises it."""
    st["exc"] = Grouped(outer, [RuntimeError(inner), Grouped("second interface", [KeyError("x")])])


@when("the helper describes the error")
def _w_describe(st):
    """__main__.describe_error."""
    st["text"] = M.describe_error(st["exc"])


@then(parsers.parse('the description starts with "{first}" and contains "{reason}"'))
def _t_described(st, first, reason):
    """The marker first, the reason after it, nested groups too."""
    assert st["text"].startswith("Grouped: " + first) and reason in st["text"] and "KeyError" in st["text"], (
        st["text"]
    )
