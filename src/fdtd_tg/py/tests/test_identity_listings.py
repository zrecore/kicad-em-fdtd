"""Step definitions for features/identity_listings.feature: the card's uuid from the real (scrubbed) listings
of the Intel MacBook Pro 2018 and the M1 Pro (tinygpu_helper.iokit), and the one-time move of a record kept
under the port's uuid (kernels.rekey_record, __main__.adopt with --from). The fixtures are made by
tests/fixtures/scrub_listing.py; no command runs and no card is opened."""

import json
import pathlib
import plistlib

import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from tinygpu_helper import __main__ as M
from tinygpu_helper import iokit
from tinygpu_helper import kernels as K

scenarios("features/identity_listings.feature")

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures"


def _load(name):
    """(the parsed ioreg plist's entry list, the Thunderbolt listing as a dict) of fixture `name`."""
    pci = plistlib.loads((FIXTURES / f"{name}.ioreg.plist").read_bytes())
    tb = json.loads((FIXTURES / f"{name}.tb.json").read_text())
    return pci, tb


def _strip(entries, keys):
    """Removes every key in `keys` from the entry tree, in place."""
    for e in entries:
        for k in keys:
            e.pop(k, None)
        _strip(e.get("IORegistryEntryChildren") or [], keys)


def _find(entries, name, parents=()):
    """[(entry, its ancestor chain)] for every entry named `name` in the tree."""
    out = []
    for e in entries:
        chain = parents + (e,)
        if e.get("IORegistryEntryName") == name:
            out.append((e, chain))
        out.extend(_find(e.get("IORegistryEntryChildren") or [], name, chain))
    return out


def _box_on_bus(tb, bus):
    """Moves the enclosure (the one device on any bus) to thunderbolt_bus_`bus`, in place."""
    box = None
    for b in tb["SPThunderboltDataType"]:
        if b.get("_items"):
            box = b.pop("_items")
    for b in tb["SPThunderboltDataType"]:
        if b["_name"].endswith(f"_bus_{bus}"):
            b["_items"] = box


@pytest.fixture
def st(tmp_path):
    """The scenario's state."""
    return {"tmp": tmp_path, "cache": tmp_path / "cache"}


# ---- listings ------------------------------------------------------------------------------------
@given("the scrubbed listings of the Intel MacBook Pro 2018")
def _g_intel(st):
    """The Intel Mac's two listings as captured (scrubbed)."""
    st["pci"], st["tb"] = _load("intel_mbp2018")


@given("the scrubbed listings of the M1 Pro")
def _g_m1(st):
    """The M1 Pro's two listings as captured (scrubbed)."""
    st["pci"], st["tb"] = _load("m1pro")


@given('the scrubbed listings of the Intel MacBook Pro 2018 without any "Tunnel Endpoint GUID"')
def _g_intel_no_guid(st):
    """Join 1 taken away: only the host's bus can name the box."""
    st["pci"], st["tb"] = _load("intel_mbp2018")
    _strip(st["pci"], ["Tunnel Endpoint GUID"])


FILL = {"all zeros": b"\x00" * 8, "all ones": b"\xff" * 8}


def _set_all(entries, key, value, offset=0):
    """Writes the 8 bytes `value` at `offset` of every `key` property in the entry tree, in place."""
    for e in entries:
        if key in e:
            data = bytearray(e[key])
            data[offset : offset + 8] = value
            e[key] = bytes(data)
        _set_all(e.get("IORegistryEntryChildren") or [], key, value, offset)


@given(
    parsers.parse("the scrubbed listings of the Intel MacBook Pro 2018 with the tunnel GUID set to {fill}")
)
def _g_intel_guid_fill(st, fill):
    """Join 1's GUID blanked (zeros) or read from a gone device (ones)."""
    st["pci"], st["tb"] = _load("intel_mbp2018")
    _set_all(st["pci"], "Tunnel Endpoint GUID", FILL[fill])


@given(parsers.parse("the scrubbed Intel listings without any tunnel GUID and with {what} set to {fill}"))
def _g_intel_uid_fill(st, what, fill):
    """Join 1 gone, and join 2's DROM UID (bytes 1 to 8) or the box's system_profiler UID set to a non-UID."""
    st["pci"], st["tb"] = _load("intel_mbp2018")
    _strip(st["pci"], ["Tunnel Endpoint GUID"])
    if what == "the host NHIs' DROM UIDs":
        _set_all(st["pci"], "ThunderboltDROM", FILL[fill], offset=1)
    else:
        hexed = "0x" + FILL[fill].hex().upper()
        for bus in st["tb"]["SPThunderboltDataType"]:
            for item in bus.get("_items") or []:
                item["switch_uid_key"] = hexed


@then("its tunnel GUID is missing")
def _t_no_guid(st):
    """The non-UID was not taken as the box's."""
    assert st["cards"][0]["tunnel_uid"] is None, st["cards"][0]


@given(
    'the scrubbed listings of the Intel MacBook Pro 2018 without any "Tunnel Endpoint GUID" or "ThunderboltDROM"'  # noqa: E501
)
def _g_intel_neither(st):
    """Both Intel joins taken away: what the helper did before them."""
    st["pci"], st["tb"] = _load("intel_mbp2018")
    _strip(st["pci"], ["Tunnel Endpoint GUID", "ThunderboltDROM"])


@given(
    "the scrubbed Intel listings with the box moved under the first controller's "
    '"Slot- 1" and no tunnel GUID'
)
def _g_intel_moved(st):
    """The box's subtree (UPS0 and below) moved from the second controller's DSB1 to the first's, whose
    "Thunderbolt Path" runs through the other NHI; both DSB1s are named "Slot- 1"."""
    st["pci"], st["tb"] = _load("intel_mbp2018")
    _strip(st["pci"], ["Tunnel Endpoint GUID"])
    dsb1 = [e for e, chain in _find(st["pci"], "DSB1")]
    assert len(dsb1) == 2 and all(bytes(e["AAPL,slot-name"]).startswith(b"Slot- 1") for e in dsb1)
    first, second = sorted(dsb1, key=lambda e: "PEG2" in e["Thunderbolt Path"])
    assert "PEG1" in first["Thunderbolt Path"] and "PEG2" in second["Thunderbolt Path"]
    first["IORegistryEntryChildren"] = second.pop("IORegistryEntryChildren")
    # the box's own upstream port (UPS0) carries a Thunderbolt path too, through its host's NHI: now the
    # first controller's
    for e, _chain in _find(first["IORegistryEntryChildren"], "UPS0"):
        e["Thunderbolt Path"] = e["Thunderbolt Path"].replace("/PEG2@1,2/", "/PEG1@1,1/")
        assert "/PEG1@1,1/" in e["Thunderbolt Path"]


@given("the Thunderbolt listing showing the box on bus 0")
def _g_box_bus0(st):
    """system_profiler says the box hangs off the first controller's bus."""
    _box_on_bus(st["tb"], 0)


@when("the helper identifies the cards")
def _w_identify(st):
    """Both listings through the parsers and the joins, as list_cards does."""
    text = json.dumps(st["tb"])
    st["cards"] = iokit.identify(
        iokit.parse_pci(plistlib.dumps(st["pci"])),
        iokit.parse_thunderbolt(text),
        iokit.parse_thunderbolt_hosts(text),
    )


@then(parsers.parse('there is one card, {uuid}, in the enclosure "{name}" with no note'))
def _t_one(st, uuid, name):
    """One card, that uuid, that box, nothing said."""
    assert len(st["cards"]) == 1, st["cards"]
    c = st["cards"][0]
    assert (c["uuid"], c["enclosure_uid"], c["enclosure_name"], c["note"]) == (
        uuid,
        "0008000012345600",
        name,
        "",
    ), c


@then(
    parsers.parse(
        "its tunnel GUID is {guid} and its host switch is {host}, the switch of Thunderbolt bus {bus:d}"
    )
)
def _t_both(st, guid, host, bus):
    """Join 1 and join 2 both answered, and the host is that bus's switch."""
    c = st["cards"][0]
    assert (c["tunnel_uid"], c["host_uid"]) == (guid, host), c
    assert iokit.parse_thunderbolt_hosts(json.dumps(st["tb"]))[host] == bus


@then(parsers.parse("its host switch is {host}, the switch of Thunderbolt bus {bus:d}"))
def _t_host(st, host, bus):
    """Join 2 found the other controller's NHI."""
    c = st["cards"][0]
    assert c["host_uid"] == host and c["tunnel_uid"] is None, c
    assert iokit.parse_thunderbolt_hosts(json.dumps(st["tb"]))[host] == bus


@then("it is on root Slot-2 with no tunnel GUID and no host switch")
def _t_m1(st):
    """Apple silicon: join 3, unchanged."""
    c = st["cards"][0]
    assert (c["root"], c["root_name"], c["tunnel_uid"], c["host_uid"]) == (2, "Slot-2", None, None), c


@then(parsers.parse('the card is {uuid} and its note says "{text}"'))
def _t_note(st, uuid, text):
    """That uuid, and the note."""
    c = st["cards"][0]
    assert c["uuid"] == uuid and text in c["note"], c


# ---- the record kept under the port's uuid -----------------------------------------------------
OLD = "746710de2803cb02"
NEW = "746710de28031b37"


def _cubins(cache, arch):
    """Fake cubins for every kernel of the current source, as setup leaves them."""
    cache.mkdir(parents=True, exist_ok=True)
    src = K.source()
    for name in K.KERNELS:
        K.cubin_path(cache, name, arch, src).write_bytes(b"cubin")


@given(
    "a kernel cache with the Intel Mac's record under 746710de2803cb02 "
    "(sm_89, guard_card_access on, no enclosure)"
)
def _g_old_record(st):
    """devices.json in the shape the Intel Mac's cache had (root and enclosure null), with one override on."""
    _cubins(st["cache"], "sm_89")
    rec = {
        "arch": "sm_89",
        "enclosure_name": None,
        "enclosure_uid": None,
        "gpu_uuid": "GPU-00000000-0000-0000-0000-000000000000",
        "name": "NVIDIA AD106 (TinyGPU)",
        "pci": "10de:2803",
        "root": None,
        "subsystem": "196e:13fd",
        "vram_bytes": 17175674880,
        "overrides": {"guard_card_access": True},
    }
    (st["cache"] / K.DEVICE_RECORD).write_text(json.dumps({"schema": 2, "cards": {OLD: rec}}))


@given("the Intel Mac's card attached, listed as 746710de28031b37")
def _g_new_card(st):
    """The card as the fixed listing names it."""
    pci, tb = _load("intel_mbp2018")
    text = json.dumps(tb)
    st["card"] = iokit.identify(
        iokit.parse_pci(plistlib.dumps(pci)),
        iokit.parse_thunderbolt(text),
        iokit.parse_thunderbolt_hosts(text),
    )[0]
    assert st["card"]["uuid"] == NEW


@when("the probe lists the cards")
def _w_probe(st):
    """The probe with that card attached."""
    st["rows"] = M.probe(st["cache"], lister=lambda: [st["card"]])


@then(parsers.parse('the card needs setup and its note says "{text}"'))
def _t_needs(st, text):
    """Named, not given."""
    r = st["rows"][0]
    assert r["needs_setup"] and "arch" not in r and text in r["note"], r
    assert OLD in K.read_records(st["cache"])["cards"]


@when("the record is adopted for the card from 746710de2803cb02")
def _w_adopt(st):
    """--adopt --card NEW --from OLD."""
    M.adopt(st["cache"], NEW, lister=lambda: [st["card"]], old=OLD)
    st["rows"] = M.probe(st["cache"], lister=lambda: [st["card"]])


@then(
    "the card shows arch sm_89 with guard_card_access on, its enclosure recorded, "
    "and 746710de2803cb02 is gone"
)
def _t_adopted(st):
    """The old record, overrides and all, now the card's, with where it is attached."""
    r = st["rows"][0]
    assert (r["arch"], r["needs_setup"], r["overrides"]) == ("sm_89", False, {"guard_card_access": True}), r
    cards = K.read_records(st["cache"])["cards"]
    assert OLD not in cards and cards[NEW]["enclosure_uid"] == "0008000012345600", cards


@then(parsers.parse('adopting from 746710de2803cb02 again fails with "{text}"'))
def _t_again(st, text):
    """Nothing left to move."""
    with pytest.raises(ValueError, match=text):
        M.adopt(st["cache"], NEW, lister=lambda: [st["card"]], old=OLD)


@then(parsers.parse('adopting from a card of another model fails with "{text}"'))
def _t_other_model(st, text):
    """A 10de:2c05 record never becomes a 10de:2803 card's."""
    K.update_card_record(st["cache"], "746710de2c05aaaa", {"arch": "sm_120"})
    with pytest.raises(ValueError, match=text):
        K.rekey_record(st["cache"], "746710de2c05aaaa", "746710de2803ffff")
