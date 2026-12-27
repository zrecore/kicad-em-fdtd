"""Which TinyGPU cards are attached, and which is which, read from macOS without opening any (docs/tinygpu.md,
"Which card is which").

Two listings, both read-only:
- `ioreg -a -r -c IOPCIDevice`: the PCI tree as a plist. An NVIDIA display device (class 0x03) whose device id
  tinygrad 0.14.0 accepts is a card; its PCIe root is the ancestor port named "Slot-N" (pcicN-bridge), one per
  Thunderbolt port on Apple silicon (out/tinygpu-multi-20261226/PLAN.md, section 1, measured).
- `system_profiler SPThunderboltDataType -json`: the Thunderbolt buses, "..._bus_N", and the devices on each.
  The enclosure on bus N is the box whose PCIe tunnel ends at root N (the same N: seen on one Thunderbolt 3
  box only, 2026-12-26; check it with two).

The card's uuid (B2): "7467" (ASCII "tg"), the PCI vendor and device ids, then 4 hex digits of a hash of the
enclosure's Thunderbolt UID (stable per box: the card normally stays in its box), or of the root's number when
the bus holds no single enclosure (stable per port only). Registry entry ids and PCI bus numbers change on
every re-enumeration and repeat across roots, so they are never part of it.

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
    """(root number, root name) of a PCIe root port entry ("Slot-2" or "pcic2-bridge" gives 2), else None."""
    slot = entry.get("AAPL,slot-name")
    if isinstance(slot, (bytes, bytearray)):
        slot = bytes(slot).split(b"\x00", 1)[0].decode("ascii", "replace")
    for text in (slot, entry.get("IORegistryEntryName")):
        m = re.search(r"(?:Slot-|pcic)(\d+)", str(text or ""))
        if m:
            return int(m.group(1)), str(slot or entry.get("IORegistryEntryName"))
    return None


def parse_pci(plist_bytes):
    """The NVIDIA cards in an `ioreg -a -r -c IOPCIDevice` plist: a list of dicts with vendor, device,
    subsystem_vendor, subsystem (4 hex digits each), registry_id (int), link_status (int or None), root (int
    or None) and root_name. Raises ListingError when the text is not that plist."""
    try:
        roots = plistlib.loads(plist_bytes)
    except Exception as e:  # noqa: BLE001 (any parse failure is a failed listing)
        raise ListingError(f"ioreg's PCI listing does not parse: {type(e).__name__}: {e}") from None
    if isinstance(roots, dict):
        roots = [roots]
    if not isinstance(roots, list):
        raise ListingError("ioreg's PCI listing is not a list of entries")
    cards = []

    def walk(entry, root):
        """Visits `entry` and its children, carrying the nearest root port seen above."""
        if not isinstance(entry, dict):
            return
        root = _root_of(entry) or root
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
                }
            )
        for child in entry.get("IORegistryEntryChildren") or []:
            walk(child, root)

    for r in roots:
        walk(r, None)
    return cards


def _flatten(items):
    """Every Thunderbolt device in a system_profiler `_items` list, daisy-chained ones included."""
    out = []
    for it in items or []:
        if isinstance(it, dict):
            out.append(it)
            out.extend(_flatten(it.get("_items")))
    return out


def parse_thunderbolt(json_text):
    """Bus number -> the devices on it ([{"uid", "name", "vendor"}]) from `system_profiler
    SPThunderboltDataType -json`. Raises ListingError when the text is not that document."""
    try:
        doc = json.loads(json_text)
        buses = doc["SPThunderboltDataType"]
    except Exception as e:  # noqa: BLE001 (any parse failure is a failed listing)
        raise ListingError(
            f"system_profiler's Thunderbolt listing does not parse: {type(e).__name__}: {e}"
        ) from None
    out = {}
    for bus in buses if isinstance(buses, list) else []:
        m = re.search(r"_bus_(\d+)$", str(bus.get("_name", "")))
        if not m:
            continue
        out[int(m.group(1))] = [
            {
                "uid": str(d.get("switch_uid_key") or ""),
                "name": str(d.get("device_name_key") or d.get("_name") or ""),
                "vendor": str(d.get("vendor_name_key") or ""),
            }
            for d in _flatten(bus.get("_items"))
        ]
    return out


def _suffix(key):
    """The uuid's last 4 hex digits: a hash of `key` (the enclosure or the port)."""
    return hashlib.sha256(key.encode()).hexdigest()[:4]


def identify(pci_cards, buses):
    """Joins the cards with their enclosures and gives each its uuid. A card on root N takes the single
    Thunderbolt device on bus N as its enclosure ("enclosure_uid", "enclosure_name"); with none or several
    there it has no enclosure and a note, and its uuid hashes the port. Cards that would share a uuid are all
    marked "duplicate" (a run or setup refuses them). Returns new dicts."""
    out = []
    for c in pci_cards:
        card = dict(c, enclosure_uid=None, enclosure_name=None, note="")
        on_bus = buses.get(c["root"], []) if c.get("root") is not None else []
        if len(on_bus) == 1 and on_bus[0]["uid"]:
            card["enclosure_uid"] = on_bus[0]["uid"].lower().replace("0x", "")
            card["enclosure_name"] = on_bus[0]["name"]
            key = "enclosure:" + card["enclosure_uid"]
        else:
            where = f"bus {c['root']}" if c.get("root") is not None else "its port"
            card["note"] = (
                f"{len(on_bus)} Thunderbolt devices on {where}: the uuid follows the port, not the box"
                if on_bus
                else f"no Thunderbolt enclosure found on {where}: the uuid follows the port, not the box"
            )
            key = f"root:{c.get('root')}"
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
    out = _run([tool("system_profiler"), "SPThunderboltDataType", "-json"], run, timeout)
    return identify(cards, parse_thunderbolt(out.decode("utf-8", "replace")))
