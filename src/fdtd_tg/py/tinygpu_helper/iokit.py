"""Which TinyGPU cards are attached, and which is which, read from macOS without opening any (docs/tinygpu.md,
"Which card is which").

Two listings, both read-only:
- `ioreg -a -r -c IOPCIDevice`: the PCI tree as a plist. An NVIDIA display device (class 0x03) whose device id
  tinygrad 0.14.0 accepts is a card; its PCIe root is the ancestor port named "Slot-N" (pcicN-bridge), one per
  Thunderbolt port on Apple silicon (out/tinygpu-multi-20261226/PLAN.md, section 1, measured).
- `system_profiler SPThunderboltDataType -json`: the Thunderbolt buses, "..._bus_N", each with its host
  switch's UID and the devices on it. On Apple silicon the enclosure on bus N is the box whose PCIe tunnel
  ends at root N (the same N: seen on one Thunderbolt 3 box only, 2026-12-26; check it with two).

Which enclosure holds the card; the first join that answers wins (each seen in one real listing, scrubbed
copies in tests/fixtures/):
1. Tunnel GUID. The enclosure's own upstream PCI bridge above the card carries "Tunnel Endpoint GUID": 8
   bytes, little-endian, the enclosure's Thunderbolt UID (Intel MacBook Pro 2018, macOS 15.8.5: on UPS0 above
   the card; absent on the M1 Pro under macOS 27). It names the box itself, so a dock in front of it should
   not hide it (not tried: no dock was in the chain).
2. Host bus. The card's nearest "Thunderbolt Path" (on the host's downstream port above it) runs through the
   host's NHI, whose "ThunderboltDROM" holds the host switch's UID in bytes 1 to 8 (little-endian); that UID
   is one Thunderbolt bus's own `switch_uid_key`, and the single device on that bus is the enclosure (the same
   Intel Mac). There the slot names repeat on each of its two controllers ("Slot- 1", "Slot- 2", with a
   space), so a slot number is not a bus number and those names are deliberately not read as roots.
3. Root number. Root "Slot-N" to bus N (Apple silicon, where the Thunderbolt controller is not a PCI device).
On the Intel Mac joins 1 and 2 agree; when both answer and differ, 1 wins and the card's note says so. A UID
of all zeros or all ones counts as missing at every join (NO_UID), so the next join answers.

The card's uuid (B2): "7467" (ASCII "tg"), the PCI vendor and device ids, then 4 hex digits of a hash of the
enclosure's Thunderbolt UID (stable per box: the card normally stays in its box, and one box gives one uuid on
Apple silicon and on Intel), or of the root's number when no enclosure is found (stable per port only; before
joins 1 and 2 the Intel Mac hashed "root:None", which named the RTX 4060 Ti 746710de2803cb02 there instead of
...aaaa). Registry entry ids and PCI bus numbers change on every re-enumeration and repeat across roots, so
they are never part of it.

A listing that fails or times out fails the probe: falling back to the port would change a card's uuid between
two calls, and the farm keys a device's speed and turn by its uuid.
"""

import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess

# NVIDIA device ids that tinygrad 0.14.0's NV runtime accepts (ops_nv.py:560: GA10x, AD10x, GB20x): (mask,
# ids).
NV_VENDOR = 0x10DE
NV_DEVICES = ((0xFF00, (0x2200, 0x2400, 0x2500, 0x2600, 0x2700, 0x2800, 0x2B00, 0x2C00, 0x2D00, 0x2F00)),)
# Blackwell (GB20x) device ids, the only cards the firmware overrides may touch (overrides.py).
BLACKWELL = ((0xFF00, (0x2B00, 0x2C00, 0x2D00, 0x2F00)),)
UUID_PREFIX = "7467"
# Each command's bound: measured 0.07 s (ioreg) and 0.23 s (system_profiler) on this Mac; two of them stay
# under the 20 s emfdtd gives the whole probe (helper_process.hpp, probeDevices), so a slow listing fails the
# probe with its reason instead of being killed from outside.
LISTING_TIMEOUT_S = 8.0


class ListingError(RuntimeError):
    """A listing command failed, timed out or printed something that does not parse."""


def _le_int(value):
    """An IOKit property as an int: bytes are little-endian (vendor-id, device-id, class-code), ints as they
    are; None when missing."""
    if isinstance(value, (bytes, bytearray)):
        return int.from_bytes(bytes(value[:4]), "little")
    if isinstance(value, int):
        return value
    return None


def matches(device_id, table):
    """Whether the 16-bit PCI device id is in a (mask, ids) table such as NV_DEVICES."""
    return any((device_id & mask) in ids for mask, ids in table)


def _root_of(entry):
    """(root number, root name) of a PCIe root port entry ("Slot-2" or "pcic2-bridge" gives 2), else None. The
    Intel Mac's downstream ports "Slot- 1" and "Slot- 2" (with a space) do not match, on purpose: each of its
    two Thunderbolt controllers has both, so their number names no bus (the module docstring, join 2)."""
    slot = entry.get("AAPL,slot-name")
    if isinstance(slot, (bytes, bytearray)):
        slot = bytes(slot).split(b"\x00", 1)[0].decode("ascii", "replace")
    for text in (slot, entry.get("IORegistryEntryName")):
        m = re.search(r"(?:Slot-|pcic)(\d+)", str(text or ""))
        if m:
            return int(m.group(1)), str(slot or entry.get("IORegistryEntryName"))
    return None


# UIDs that name no device: a property left blank (all zero) or read from a device that has gone (all ones).
# Hashing them would give every such box the same uuid (746710de28032f91 and ...af62 for an RTX 4060 Ti, the
# mbp-intel review), so they count as missing and the next join answers.
NO_UID = ("0" * 16, "f" * 16)


def _uid_hex(value):
    """8 little-endian bytes (a Thunderbolt UID as IOKit stores it) as 16 lower-case hex digits; None when
    missing, short, all zero or all ones (NO_UID)."""
    if isinstance(value, (bytes, bytearray)) and len(value) >= 8:
        uid = f"{int.from_bytes(bytes(value[:8]), 'little'):016x}"
        return None if uid in NO_UID else uid
    return None


def _drom_uid(entry):
    """The host switch's UID in an NHI entry's "ThunderboltDROM" (bytes 1 to 8, after the CRC byte,
    little-endian; equal to its bus's `switch_uid_key` on the Intel MacBook Pro 2018), else None."""
    drom = entry.get("ThunderboltDROM")
    if isinstance(drom, (bytes, bytearray)) and len(drom) >= 9:
        return _uid_hex(bytes(drom[1:9]))
    return None


def _path_names(path):
    """The entry names along an IOService path ("IOService:/A/PEG2@1,2/IOPP" gives ["A", "PEG2", "IOPP"])."""
    return [seg.split("@", 1)[0] for seg in str(path or "").split("/")[1:] if seg]


def _contains(seq, sub):
    """Whether the list `sub` occurs in the list `seq` as a contiguous run (an empty `sub` never does)."""
    n = len(sub)
    return n > 0 and any(seq[i : i + n] == sub for i in range(len(seq) - n + 1))


def parse_pci(plist_bytes):
    """The NVIDIA cards in an `ioreg -a -r -c IOPCIDevice` plist: a list of dicts with vendor, device,
    subsystem_vendor, subsystem (4 hex digits each), registry_id (int), link_status (int or None), root (int
    or None), root_name, tunnel_uid (the nearest "Tunnel Endpoint GUID" above the card as 16 hex digits, or
    None: join 1 of the module docstring) and host_uid (the host switch UID of the one NHI on the card's
    "Thunderbolt Path", or None: join 2). Raises ListingError when the text is not that plist."""
    try:
        roots = plistlib.loads(plist_bytes)
    except Exception as e:  # noqa: BLE001 (any parse failure is a failed listing)
        raise ListingError(f"ioreg's PCI listing does not parse: {type(e).__name__}: {e}") from None
    if isinstance(roots, dict):
        roots = [roots]
    if not isinstance(roots, list):
        raise ListingError("ioreg's PCI listing is not a list of entries")
    cards, nhis = [], []

    def walk(entry, root, names, tunnel, tb_path):
        """Visits `entry` and its children, carrying the nearest root port, the entry names from the listing's
        top down to `entry`, and the nearest tunnel GUID and Thunderbolt path seen above."""
        if not isinstance(entry, dict):
            return
        root = _root_of(entry) or root
        names = names + [str(entry.get("IORegistryEntryName") or "")]
        tunnel = _uid_hex(entry.get("Tunnel Endpoint GUID")) or tunnel
        tb_path = entry.get("Thunderbolt Path") or tb_path
        if _drom_uid(entry):
            nhis.append((names, _drom_uid(entry)))
        vendor, device = _le_int(entry.get("vendor-id")), _le_int(entry.get("device-id"))
        klass = _le_int(entry.get("class-code"))
        if (
            vendor == NV_VENDOR
            and device is not None
            and klass is not None
            and (klass >> 16) & 0xFF == 0x03
            and matches(device & 0xFFFF, NV_DEVICES)
        ):
            sv, sd = _le_int(entry.get("subsystem-vendor-id")), _le_int(entry.get("subsystem-id"))
            cards.append(
                {
                    "vendor": f"{vendor:04x}",
                    "device": f"{device & 0xFFFF:04x}",
                    "subsystem_vendor": f"{sv & 0xFFFF:04x}" if sv is not None else None,
                    "subsystem": f"{sd & 0xFFFF:04x}" if sd is not None else None,
                    "registry_id": entry.get("IORegistryEntryID"),
                    "link_status": entry.get("IOPCIExpressLinkStatus"),
                    "root": root[0] if root else None,
                    "root_name": root[1] if root else None,
                    "tunnel_uid": tunnel,
                    "_tb_path": tb_path,
                }
            )
        for child in entry.get("IORegistryEntryChildren") or []:
            walk(child, root, names, tunnel, tb_path)

    for r in roots:
        walk(r, None, [], None, None)
    for card in cards:
        # join 2: the NHIs whose own chain of entry names lies on the card's Thunderbolt path; exactly one
        # counts
        path = _path_names(card.pop("_tb_path"))
        hosts = {uid for chain, uid in nhis if _contains(path, chain)}
        card["host_uid"] = hosts.pop() if len(hosts) == 1 else None
    return cards


def _flatten(items):
    """Every Thunderbolt device in a system_profiler `_items` list, daisy-chained ones included."""
    out = []
    for it in items or []:
        if isinstance(it, dict):
            out.append(it)
            out.extend(_flatten(it.get("_items")))
    return out


def _norm_uid(text):
    """A Thunderbolt UID as system_profiler spells it ("0x0008000012345600") as 16 lower-case hex digits; ""
    when missing, not hex, all zero or all ones (NO_UID)."""
    try:
        uid = f"{int(str(text or '').strip(), 16):016x}"
    except ValueError:
        return ""
    return "" if uid in NO_UID or len(uid) != 16 else uid


def _tb_buses(json_text):
    """The bus entries of `system_profiler SPThunderboltDataType -json`, as (bus number, entry) pairs. Raises
    ListingError when the text is not that document."""
    try:
        doc = json.loads(json_text)
        buses = doc["SPThunderboltDataType"]
    except Exception as e:  # noqa: BLE001 (any parse failure is a failed listing)
        raise ListingError(
            f"system_profiler's Thunderbolt listing does not parse: {type(e).__name__}: {e}"
        ) from None
    out = []
    for bus in buses if isinstance(buses, list) else []:
        m = re.search(r"_bus_(\d+)$", str(bus.get("_name", "")))
        if m:
            out.append((int(m.group(1)), bus))
    return out


def parse_thunderbolt(json_text):
    """Bus number -> the devices on it ([{"uid", "name", "vendor"}]) from `system_profiler
    SPThunderboltDataType -json`. Raises ListingError when the text is not that document."""
    return {
        n: [
            {
                "uid": str(d.get("switch_uid_key") or ""),
                "name": str(d.get("device_name_key") or d.get("_name") or ""),
                "vendor": str(d.get("vendor_name_key") or ""),
            }
            for d in _flatten(bus.get("_items"))
        ]
        for n, bus in _tb_buses(json_text)
    }


def parse_thunderbolt_hosts(json_text):
    """Host switch UID (lower-case hex, no 0x) -> bus number, from each bus entry's own `switch_uid_key` in
    the same listing (join 2 of the module docstring). Raises ListingError when the text is not that
    document."""
    return {
        _norm_uid(bus.get("switch_uid_key")): n
        for n, bus in _tb_buses(json_text)
        if _norm_uid(bus.get("switch_uid_key"))
    }


def _suffix(key):
    """The uuid's last 4 hex digits: a hash of `key` (the enclosure or the port)."""
    return hashlib.sha256(key.encode()).hexdigest()[:4]


def _enclosure(card, buses, hosts):
    """(enclosure UID, its listed name or None, note) of one parsed card, by the joins of the module docstring
    in order; (None, None, note) when none names a single enclosure."""
    by_host = hosts.get(card["host_uid"]) if card.get("host_uid") else None
    on_host = buses.get(by_host, []) if by_host is not None else None
    if card.get("tunnel_uid"):
        uid, note = card["tunnel_uid"], ""
        named = [d for devs in buses.values() for d in devs if _norm_uid(d["uid"]) == uid]
        if on_host is not None and not any(_norm_uid(d["uid"]) == uid for d in on_host):
            note = f"the enclosure {uid} is not listed on Thunderbolt bus {by_host}, the card's host bus"
        return uid, (named[0]["name"] if named else None), note
    if on_host is not None:
        listed, where = on_host, f"bus {by_host}"
    else:
        listed = buses.get(card["root"], []) if card.get("root") is not None else []
        where = f"bus {card['root']}" if card.get("root") is not None else "its port"
    if len(listed) == 1 and _norm_uid(listed[0]["uid"]):
        return _norm_uid(listed[0]["uid"]), listed[0]["name"], ""
    note = (
        f"{len(listed)} Thunderbolt devices on {where}: the uuid follows the port, not the box"
        if listed
        else f"no Thunderbolt enclosure found on {where}: the uuid follows the port, not the box"
    )
    return None, None, note


def identify(pci_cards, buses, hosts=None):
    """Joins the cards with their enclosures and gives each its uuid. The enclosure ("enclosure_uid",
    "enclosure_name") comes from the card's tunnel GUID, else from the single device on its host's bus
    (`hosts`: host switch UID -> bus number, parse_thunderbolt_hosts), else from the single device on the bus
    of its root's number (the module docstring); with none it has no enclosure and a note, and its uuid hashes
    the port. Cards that would share a uuid are all marked "duplicate" (a run or setup refuses them). Returns
    new dicts."""
    out = []
    for c in pci_cards:
        uid, name, note = _enclosure(c, buses, hosts or {})
        card = dict(c, enclosure_uid=uid, enclosure_name=name, note=note)
        key = "enclosure:" + uid if uid else f"root:{c.get('root')}"
        card["uuid"] = UUID_PREFIX + c["vendor"] + c["device"] + _suffix(key)
        out.append(card)
    seen = {}
    for card in out:
        seen.setdefault(card["uuid"], []).append(card)
    for same in seen.values():
        for card in same if len(same) > 1 else []:
            card["duplicate"] = True
            card["note"] = (card["note"] + "; " if card["note"] else "") + (
                f"{len(same)} attached cards share the uuid {card['uuid']}: unplug all but one"
            )
    return out


def tool(name):
    """The macOS command `name` from PATH, else from /usr/sbin (both listing tools live there, and a farm
    job's or a launchd agent's PATH may lack it)."""
    return shutil.which(name) or os.path.join("/usr/sbin", name)


def _run(argv, run, timeout):
    """stdout (bytes) of `argv`; raises ListingError on a failure or a timeout."""
    try:
        r = run(argv, capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        raise ListingError(f"{argv[0]} failed: {type(e).__name__}: {e}") from None
    if r.returncode != 0:
        raise ListingError(f"{' '.join(argv)} exited {r.returncode}")
    return r.stdout


def list_cards(run=subprocess.run, timeout=LISTING_TIMEOUT_S):
    """The attached TinyGPU-reachable cards, identified (identify()); opens no card. The Thunderbolt listing
    is read only when a card is found. Raises ListingError when a listing fails."""
    cards = parse_pci(_run([tool("ioreg"), "-a", "-r", "-c", "IOPCIDevice"], run, timeout))
    if not cards:
        return []
    text = _run([tool("system_profiler"), "SPThunderboltDataType", "-json"], run, timeout)
    text = text.decode("utf-8", "replace")
    return identify(cards, parse_thunderbolt(text), parse_thunderbolt_hosts(text))
