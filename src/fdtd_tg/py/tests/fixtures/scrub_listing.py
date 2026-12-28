"""Turns a real Mac's two listings (`ioreg -a -r -c IOPCIDevice` and `system_profiler SPThunderboltDataType
-json`) into the small, scrubbed fixtures the identity scenarios read (features/identity.feature, "real
listings").

Kept: only the PCI entries (IOPCIDevice, the bridges between them) and, of each, only the keys
tinygpu_helper/iokit.py reads (names, class, slot name, PCI ids, link status, "Thunderbolt Path", "Tunnel
Endpoint GUID", the first 9 bytes of an NHI's "ThunderboltDROM"); of the Thunderbolt listing only the bus
names, device names, makers and switch UIDs. Dropped: every Thunderbolt service object and driver below the
PCI entries, serial numbers, domain UUIDs, receptacle details, registry ids (renumbered from 1). Every
Thunderbolt UID (the host's switches and the enclosure's) is replaced by the synthetic one given in `--uid
OLD=NEW`, the same way in both files and inside DROM and GUID bytes, so the join still works and no real
machine or box is named. A UID found in the input but not mapped stops the script.

    python3 scrub_listing.py IOREG.plist SP_TB.json OUT_PREFIX --uid 0xAAAA0000BBBB0001=0x1111222233334401 ...

Writes OUT_PREFIX.ioreg.plist (XML) and OUT_PREFIX.tb.json.
"""

import argparse
import json
import plistlib
import re
import sys

# The keys of an ioreg entry the identity code reads (iokit.parse_pci and its joins); everything else is
# dropped.
KEEP = (
    "IORegistryEntryName",
    "IOObjectClass",
    "AAPL,slot-name",
    "vendor-id",
    "device-id",
    "class-code",
    "subsystem-vendor-id",
    "subsystem-id",
    "IOPCIExpressLinkStatus",
    "Thunderbolt Path",
    "Tunnel Endpoint GUID",
    "ThunderboltDROM",
)
# Entries kept below a PCI device: the device itself and the bridge objects that hold its children.
PCI_CLASSES = ("IOPCIDevice", "IOPCI2PCIBridge", "ApplePCIEHostBridge", "ApplePCIECHostBridge")


def parse_uid(text):
    """A Thunderbolt UID given as hex text ("0x0008..." or "0008...") as an int."""
    return int(text, 16)


def scrub_bytes(value, uids):
    """`value` with every mapped UID, as 8 little-endian bytes, replaced by its synthetic one."""
    out = bytes(value)
    for old, new in uids.items():
        out = out.replace(old.to_bytes(8, "little"), new.to_bytes(8, "little"))
    return out


def scrub_entry(entry, uids, ids):
    """A copy of one ioreg entry with only the kept keys and its kept children (PCI classes only); the DROM is
    cut to its first 9 bytes (CRC byte and UID) and UIDs are replaced; registry ids come from `ids` (a counter
    list). Raises SystemExit when a GUID or DROM UID is not mapped."""
    out = {}
    for k in KEEP:
        if k not in entry:
            continue
        v = entry[k]
        if k == "ThunderboltDROM":
            v = bytes(v[:9])
            uid = int.from_bytes(v[1:9], "little")
            if uid not in uids:
                sys.exit(f"scrub_listing: DROM UID {uid:#018x} is not mapped (--uid)")
        if k == "Tunnel Endpoint GUID" and int.from_bytes(bytes(v[:8]), "little") not in uids:
            sys.exit(f"scrub_listing: tunnel GUID {int.from_bytes(bytes(v[:8]), 'little'):#018x} not mapped")
        out[k] = scrub_bytes(v, uids) if isinstance(v, (bytes, bytearray)) else v
    ids[0] += 1
    out["IORegistryEntryID"] = ids[0]
    kids = [c for c in entry.get("IORegistryEntryChildren") or [] if c.get("IOObjectClass") in PCI_CLASSES]
    if kids:
        out["IORegistryEntryChildren"] = [scrub_entry(c, uids, ids) for c in kids]
    return out


def scrub_tb(doc, uids):
    """The Thunderbolt listing with only bus names, device names, makers and (mapped) switch UIDs. Raises
    SystemExit on an unmapped UID."""

    def uid(text):
        """The synthetic UID for a listed one, in system_profiler's spelling."""
        n = parse_uid(text)
        if n not in uids:
            sys.exit(f"scrub_listing: Thunderbolt UID {text} is not mapped (--uid)")
        return f"0x{uids[n]:016X}"

    def item(d):
        """One device and the ones chained behind it."""
        o = {k: d[k] for k in ("_name", "device_name_key", "vendor_name_key") if k in d}
        if d.get("switch_uid_key"):
            o["switch_uid_key"] = uid(d["switch_uid_key"])
        if d.get("_items"):
            o["_items"] = [item(x) for x in d["_items"]]
        return o

    return {"SPThunderboltDataType": [item(b) for b in doc["SPThunderboltDataType"]]}


def _values(node):
    """Every value in a scrubbed entry tree as bytes (data as is, text lower-cased), for the last check."""
    if isinstance(node, dict):
        for v in node.values():
            yield from _values(v)
    elif isinstance(node, list):
        for v in node:
            yield from _values(v)
    elif isinstance(node, (bytes, bytearray)):
        yield bytes(node)
    else:
        yield str(node).lower().encode()


def main(argv):
    """Reads the two listings, scrubs them, writes the two fixtures."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("ioreg")
    ap.add_argument("tb")
    ap.add_argument("out_prefix")
    ap.add_argument("--uid", action="append", default=[], help="OLD=NEW, hex")
    a = ap.parse_args(argv)
    uids = {parse_uid(o): parse_uid(n) for o, n in (s.split("=", 1) for s in a.uid)}
    with open(a.ioreg, "rb") as f:
        roots = plistlib.load(f)
    roots = roots if isinstance(roots, list) else [roots]
    ids = [0]
    pci = [scrub_entry(r, uids, ids) for r in roots]
    with open(a.tb) as f:
        tb = scrub_tb(json.load(f), uids)
    text = plistlib.dumps(pci, fmt=plistlib.FMT_XML)
    # last check: no real UID may survive anywhere, as bytes or as hex text in either case
    blob = b"".join(_values(pci)) + json.dumps(tb).lower().encode()
    for old in uids:
        for needle in (old.to_bytes(8, "little"), f"{old:016x}".encode()):
            if needle in blob:
                sys.exit(f"scrub_listing: {old:#018x} survived the scrub")
    if re.search(rb"domain_uuid|serial", text + json.dumps(tb).encode(), re.I):
        sys.exit("scrub_listing: a serial or domain UUID survived")
    with open(a.out_prefix + ".ioreg.plist", "wb") as f:
        f.write(text)
    with open(a.out_prefix + ".tb.json", "w") as f:
        json.dump(tb, f, indent=1)
        f.write("\n")


if __name__ == "__main__":
    main(sys.argv[1:])
