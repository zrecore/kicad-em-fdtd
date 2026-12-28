"""Two opt-in changes to how tinygrad 0.14.0 boots and leaves a Blackwell (GB20x) card, for an RTX 50 card
that fails its TinyGPU gates (docs/tinygpu.md, "Blackwell overrides"; approved by the user 2026-12-26, off by
default, recorded per card in the kernel cache's devices.json):

- gsp_fw_570_190: GSP firmware 570.190 instead of 0.14.0's 570.144, and Blackwell's nonWprHeapSize 0x230000
  instead of 0x220000. These are upstream tinygrad's values (commit 16e34206b, 2026-11-07); an RTX 5060 Ti
  that failed GSP_INIT_DONE on 570.144 booted with them (tinygrad discussion 18213). The firmware comes from
  tinygrad's own release "firmware-570.190" (open-gpu-kernel-modules); the SHA-256 of each file was checked
  2026-12-26 against GitHub's asset digests of that release.
- gsp_resident_at_exit: on a GB20x card, leave the GSP running when the helper exits instead of unloading it.
  Two Blackwell cards could not be reopened after a clean unload without power-cycling their enclosure, and
  one kept reopening for 5 sessions with the GSP left resident (deacix field notes, tinygrad PR 18199). The
  next open then finds WPR2 up and tinygrad resets the card itself. Never on Ada: a GSP left resident on an
  Ada card kept reading host memory and macOS 27 panicked (same notes), so the chip is read before the GSP is
  left running.

How (our own code; nothing of tinygrad is copied or patched on disk): a subclass of tinygrad's NV_GSP put
where nvdev.py looks the class up when it builds a device, and a wrapper around ip.py's firmware fetch, both
installed in this process before the card is opened. They rely on how those files behave, so install() refuses
unless every file it relies on has the SHA-256 of tinygrad 0.14.0's wheel (the wheel's RECORD stays true, `pip
check` stays meaningful, and a different tinygrad stops the run instead of half-applying an override).
"""

import hashlib
import importlib.util
import pathlib

from . import iokit

# The switches, by the name devices.json and the command lines use, with what each does.
OVERRIDES = {
    "gsp_fw_570_190": "GSP firmware 570.190 and Blackwell nonWprHeapSize 0x230000 (tinygrad 16e34206b)",
    "gsp_resident_at_exit": "leave a GB20x card's GSP running when the helper exits (never on Ada)",
}
# tinygrad 0.14.0's files the overrides rely on (path in the package -> SHA-256 of the wheel's file, equal to
# its RECORD; read 2026-12-26): ip.py (fetch_fw by name, NV_GSP.init_wpr_meta and fini_hw), nvdev.py (NV_GSP
# looked up by name when a device is built; chip_name), system.py (the TinyGPU device) and ops_nv.py
# (device_fini -> fini).
TINYGRAD_FILES = {
    "runtime/support/nv/ip.py": "bab7e6b3c3a77d78ba7c90346cb6cea240a91eb2b4e049e17e960c9db9b0bbb1",
    "runtime/support/nv/nvdev.py": "5d2a670d2025e52be3189c1274cc545468bac36dbe8e89dbaf35fb123204efed",
    "runtime/support/system.py": "eccec3e48e67658188864304ef6c66f57450a4a8d6212966f6b438204c3805d3",
    "runtime/ops_nv.py": "0805cca501092102234c14ad5b72ae386f96427f35003a5a5dbe7307edf5ec8d",
}
FIRMWARE_SOURCE = "https://github.com/tinygrad/open-gpu-kernel-modules/releases/download/firmware-570.190"
# The firmware files a GB20x card boots from, 0.14.0's name -> the 570.190 release file and its SHA-256. A
# card under the override that asks for any other 570.144 file is refused rather than booted from mixed
# versions.
FIRMWARE_570_190 = {
    ("nvidia/gb202/gsp", "fmc-570.144.bin"): (
        "gb202-fmc-570.190.bin",
        "e0950cdd16fe7045adbce11543f5b6d13146fca89e78158a9ab07d28dcbe576a",
    ),
    ("nvidia/gb202/gsp", "bootloader-570.144.bin"): (
        "gb202-bootloader-570.190.bin",
        "e5e505fb453bcd618a4966464aa601e97a1ced2b1d450cab5bcb69e4043dc7f2",
    ),
    ("nvidia/ga102/gsp", "gsp-570.144.bin"): (  # the GSP image itself is one file for every architecture
        "ga102-gsp-570.190.bin",
        "eb92d12eef04eafac12e31f50ebef097aa236cb389ac651496f8f12e38d1aadd",
    ),
}
NON_WPR_HEAP_0_14_0 = 0x220000  # what 0.14.0 writes for an FMC-booted (Blackwell) card
NON_WPR_HEAP_570_190 = 0x230000


class OverrideError(RuntimeError):
    """An override that cannot be applied: an unknown name, a card that is not GB20x, or a tinygrad whose
    files
    differ from 0.14.0's."""


def parse_flags(flags):
    """{name: bool} from a record's "overrides" dict; raises OverrideError naming an unknown switch."""
    out = {}
    for name, value in (flags or {}).items():
        if name not in OVERRIDES:
            raise OverrideError(f"unknown TinyGPU override {name!r} (known: {', '.join(OVERRIDES)})")
        out[name] = bool(value)
    return out


def enabled(flags):
    """The names of the switches that are on, in OVERRIDES' order."""
    on = parse_flags(flags)
    return [n for n in OVERRIDES if on.get(n)]


def describe(flags):
    """One line naming every switch and its state, for --check and the logs."""
    on = parse_flags(flags)
    return ", ".join(f"{n} {'on' if on.get(n) else 'off'}" for n in OVERRIDES)


def tinygrad_root():
    """The installed tinygrad package's folder (found without importing it), or None."""
    spec = importlib.util.find_spec("tinygrad")
    if spec is None or not spec.submodule_search_locations:
        return None
    return pathlib.Path(list(spec.submodule_search_locations)[0])


def check_files(root=None, hashes=None):
    """[(file, expected, found)] for every file the overrides rely on whose SHA-256 differs ("missing" when it
    is not there); [] when all are tinygrad 0.14.0's."""
    root = pathlib.Path(root) if root is not None else tinygrad_root()
    bad = []
    for rel, want in (hashes or TINYGRAD_FILES).items():
        path = (root / rel) if root is not None else None
        if path is None or not path.is_file():
            bad.append((rel, want, "missing"))
            continue
        got = hashlib.sha256(path.read_bytes()).hexdigest()
        if got != want:
            bad.append((rel, want, got))
    return bad


def is_blackwell_pci(device_hex):
    """Whether a PCI device id (4 hex digits) is a GB20x card."""
    try:
        return iokit.matches(int(device_hex, 16), iokit.BLACKWELL)
    except (TypeError, ValueError):
        return False


def is_blackwell_chip(chip_name):
    """Whether tinygrad's chip name (read from the card: "GB203", "AD106") is a GB20x chip."""
    return str(chip_name or "").upper().startswith("GB2")


def firmware_fetch(fetch):
    """A replacement for ip.py's fetch_fw(path, name, sha256): the GB20x boot files come from the 570.190
    release (FIRMWARE_570_190) through `fetch(url, subdir=, sha256=)` (tinygrad's, which checks the SHA-256);
    any other 570.144 file raises OverrideError."""

    def fetch_fw(path, name, sha256):
        """Returns the bytes of the 570.190 file that replaces 0.14.0's (path, name)."""
        key = (path, name)
        if key not in FIRMWARE_570_190:
            raise OverrideError(f"gsp_fw_570_190: tinygrad asked for {path}/{name}: no 570.190 file for it")
        file, digest = FIRMWARE_570_190[key]
        return pathlib.Path(fetch(f"{FIRMWARE_SOURCE}/{file}", subdir="fw", sha256=digest)).read_bytes()

    return fetch_fw


def gsp_class(base, nv, heap, resident, say=None):
    """A subclass of tinygrad's NV_GSP `base`: with `heap`, init_wpr_meta writes Blackwell's nonWprHeapSize
    (NON_WPR_HEAP_570_190) over 0.14.0's in the boot record it just built (the field's place read from
    tinygrad's own struct `nv.GspFwWprMeta`); with `resident`, fini_hw leaves the GSP running on a chip read
    as GB20x and unloads it on any other. `say(text)` reports what it did."""
    field = nv.GspFwWprMeta.nonWprHeapSize
    offset, size = int(field.offset), int(field.size)
    if size != 8:
        raise OverrideError(
            f"GspFwWprMeta.nonWprHeapSize is {size} bytes, not 8: not tinygrad 0.14.0's layout"
        )

    class EmfdtdGsp(base):
        """NV_GSP with the switches given to gsp_class."""

        def init_wpr_meta(self):
            """tinygrad's boot record, then Blackwell's 570.190 heap size (FMC boot only)."""
            super().init_wpr_meta()
            if heap and self.nvdev.fmc_boot:
                view = self.wpr_meta.view(offset, 8, fmt="Q")
                if int(view[0]) != NON_WPR_HEAP_0_14_0:
                    raise OverrideError(
                        f"nonWprHeapSize is {int(view[0]):#x}, not tinygrad 0.14.0's {NON_WPR_HEAP_0_14_0:#x}"
                    )
                view[0] = NON_WPR_HEAP_570_190
                if say:
                    say(f"gsp_fw_570_190: nonWprHeapSize {NON_WPR_HEAP_570_190:#x}")

        def fini_hw(self):
            """Leaves the GSP running on a GB20x chip (gsp_resident_at_exit); unloads it on any other chip."""
            if resident and is_blackwell_chip(self.nvdev.chip_name):
                if say:
                    say(f"gsp_resident_at_exit: the GSP of {self.nvdev.chip_name} stays running")
                return
            super().fini_hw()

    return EmfdtdGsp


def install(flags, pci_device, ip=None, nvdev=None, fetch=None, files_ok=None, say=None):
    """Applies the switches that are on in `flags` for a card whose PCI device id is `pci_device` (4 hex
    digits), before it is opened; returns the names applied ([] when all are off, and then nothing is
    touched). Raises OverrideError for a card that is not GB20x or a tinygrad whose files are not 0.14.0's.
    `ip`, `nvdev` and `fetch` default to tinygrad's modules and fetch; `files_ok` to check_files() == []
    (tests pass their own).
    """
    names = enabled(flags)
    if not names:
        return []
    if not is_blackwell_pci(pci_device):
        raise OverrideError(
            f"the TinyGPU overrides {', '.join(names)} are for GB20x (RTX 50) cards only; this card is "
            f"PCI device {pci_device}: turn them off (setup.sh --card UUID --override NAME=off)"
        )
    bad = check_files() if files_ok is None else ([] if files_ok else [("tinygrad", "0.14.0", "other")])
    if bad:
        detail = "; ".join(f"{f}: sha256 {g[:12]}, expected {w[:12]}" for f, w, g in bad)
        raise OverrideError(
            f"the TinyGPU overrides were written for tinygrad 0.14.0's files and these differ: {detail} "
            "(reinstall tinygrad by hash: scripts/tinygpu/setup.sh)"
        )
    if ip is None or nvdev is None or fetch is None:
        from tinygrad.helpers import fetch as tg_fetch
        from tinygrad.runtime.support.nv import ip as tg_ip
        from tinygrad.runtime.support.nv import nvdev as tg_nvdev

        ip, nvdev, fetch = ip or tg_ip, nvdev or tg_nvdev, fetch or tg_fetch
    fw = "gsp_fw_570_190" in names
    if fw:
        ip.fetch_fw = firmware_fetch(fetch)
    nvdev.NV_GSP = gsp_class(ip.NV_GSP, ip.nv, heap=fw, resident="gsp_resident_at_exit" in names, say=say)
    return names


def prefetch_firmware(fetch=None):
    """Downloads the 570.190 files into tinygrad's firmware cache (checked by SHA-256), so runs with
    gsp_fw_570_190 work offline; returns their paths. Raises what fetch raises (no network, a different file).
    """
    if fetch is None:
        from tinygrad.helpers import fetch
    return [
        pathlib.Path(fetch(f"{FIRMWARE_SOURCE}/{file}", subdir="fw", sha256=digest))
        for file, digest in FIRMWARE_570_190.values()
    ]
