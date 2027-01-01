"""Opt-in changes to how tinygrad 0.14.0 boots and leaves a card, each off by default and recorded per card in
the kernel cache's devices.json (docs/tinygpu.md, "Blackwell overrides" and "Boot overrides").

Three for a Blackwell (GB20x) card, an RTX 50 card that fails its TinyGPU gates (the first two approved by the
user 2026-12-26, the third tested attended 2026-12-30):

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
- bus_master_off_at_exit (GB20x only, off by default in code; setup turns it on with gsp_resident_at_exit,
  set_overrides in __main__.py): the card's bus mastering turned off at the close even when its GSP stays
  resident (without it the resident close leaves it on). Why: with the GSP resident and bus mastering on, an
  RTX 5070 Ti (GB203) on the M1 made about 2 IOMMU (DART) faults a second after every close, for as long as
  the enclosure stayed on; with this switch, 0 in every phase, every reopen worked and gave the same S11
  (attended, 2026-12-30; docs/tinygpu.md, "Blackwell overrides"). Only a close that runs tinygrad's exit
  handlers reaches the write: a SIGKILL or the deadline's _exit leaves bus mastering on (docs/hazards.md H4).

Three boot overrides, from an Intel MacBook Pro 2018 on which an RTX 4060 Ti (AD106) crashed the Mac at every
GSP start; one cold start came up with the first two done before the boot, both of which tinygrad 0.14.0
omits (which of them mattered is unknown; tested here with fakes only):

- sysmem_flush_page (GA10x and AD10x only): NV_PFB_NISO_FLUSH_SYSMEM_ADDR and _HI pointed at a zeroed 4 KiB
  host page before the first falcon reset, and back at 0 after a clean unload. NVIDIA's driver does this in
  GSP-client mode at kmemsysConstructEngine (open-gpu-kernel-modules 570.144, kern_mem_sys.c:74-81,
  kern_mem_sys_ga100.c:44-66 writes the registers, :98-125 allocates the page: the sysmembar flush does a
  zero-byte read of sysmem at that address, and "the actual memory does have to be valid"); tinygrad leaves
  the reset value 0 (read 0x0 on an M1 after a good open). A page address of 0 is refused (it cannot be told
  from "not set"). The registers are ga100's (dev_fb.h); GB20x flushes through
  NV_PFB_FBHUB0_PCIE_FLUSH_SYSMEM_ADDR and boots through its FSP (NV_FLCN_COT), so the switch is refused
  there.
- pcie_link_pin: the card's own PCIe Link Control 2 set to the link's current speed with Hardware
  Autonomous Speed Disable on, before the GSP starts, so the card does not change the link's speed by itself
  during the boot. Only the card's end: the bridge above it belongs to macOS. A link below 8 GT/s is not
  pinned: the boot is refused with "power-cycle the enclosure" (a warm card's link sits at 2.5 GT/s after a
  previous session; the Intel session's gsp_watch refuses the same, 2026-12-27).
- refuse_warm_open: a card whose WPR2 is up (booted before and not power-cycled) is refused before tinygrad's
  full PCI reset of it (nvdev.py:105-109), with "power-cycle the enclosure".

And guard_card_access (any card): every request of tinygrad's RemotePCIDevice goes through a guard that stops
them all once the card has left the bus, in the boot, a run and the unload (access_guard.py says how).

And card_sensors (any card): read-only readings of the open card asked of its GSP (sensors.py: its P-state
just after the open and before the close); nothing of tinygrad is replaced for it, and a reading that fails
never fails the run. And card_power_page (any card; on an Intel Mac only with guard_card_access and
sysmem_flush_page on and TinyGPU driver build 4 or later; with gsp_resident_at_exit only when
bus_master_off_at_exit is on too): the GSP's shared data page with power, temperature and P-state
(power_page.py); the GSP writes it on its own, so the close also turns bus mastering off after the unload
(flcn_class's bm_off), even with sysmem_flush_page off. On a resident GB20x GSP nothing unloads, so
bus_master_off_at_exit's close and the next open's reset before bus mastering returns are what keep the freed
page unwritten (out/power-page-gb20x/DESIGN.md, private; power_page.py says how its stop is checked there).
And guard_unwatched (any card; never with card_power_page): the person says this card has no sensors, so it
runs without the card guard (guard.py); without it a card with no sensor source is refused before it opens.

How (our own code; nothing of tinygrad is copied or patched on disk): subclasses of tinygrad's classes put
where tinygrad looks them up when it builds a device (NV_GSP, NV_FLCN and NV_FLCN_COT in nvdev.py, NVDev in
ops_nv.py), a wrapper around ip.py's firmware fetch and one around RemotePCIDevice's requests (system.py),
installed in this process before the card is opened
and only for the switches that are on. They rely on how those files behave, so install() refuses unless every
file it relies on has the SHA-256 of tinygrad 0.14.0's wheel (the wheel's RECORD stays true, `pip check` stays
meaningful, and a different tinygrad stops the run instead of half-applying an override).
"""

import contextlib
import hashlib
import importlib.util
import pathlib
import platform
import re
import subprocess

from . import access_guard, iokit
from . import power_page as PP
from . import quiesce as Q
from . import trace as T
from .pci_regs import (
    CONFIG_ABSENT,
    PCI_CAPABILITY_LIST,
    PCI_COMMAND,
    PCI_COMMAND_MASTER,
    PCI_COMMAND_MEMORY,
    PCI_STATUS,
    PCI_STATUS_CAP_LIST,
)

# The switches, by the name devices.json and the command lines use, with what each does.
OVERRIDES = {
    "gsp_fw_570_190": "GSP firmware 570.190 and Blackwell nonWprHeapSize 0x230000 (tinygrad 16e34206b)",
    "gsp_resident_at_exit": "leave a GB20x card's GSP running when the helper exits (never on Ada)",
    "bus_master_off_at_exit": "a GB20x card's bus mastering off at the close, even with its GSP resident",
    "sysmem_flush_page": "point the sysmem flush at a zeroed host page before the GSP starts (not GB20x)",
    "pcie_link_pin": "pin the card's PCIe link at its current speed before the GSP starts",
    "refuse_warm_open": "refuse a card whose WPR2 is up instead of resetting it (power-cycle the enclosure)",
    "guard_card_access": "send nothing more to a card that has left the bus (vendor ID read per BAR request)",
    "card_sensors": "read the card's P-state at the open and before the close (read-only; sensors.py)",
    "card_power_page": "the GSP's shared data page: power, temperature, P-state during runs (power_page.py)",
    "card_temp_control": "the GPU temperature asked of the GSP on demand, for the card guard (thermal.py)",
    "guard_unwatched": "a card with no sensors: run it without the card guard (guard.py; not with the page)",
}
BM_EXIT = "bus_master_off_at_exit"  # the switch's name, in its lines, its trace phases and setup's default
# Which cards each switch may touch, by the PCI device id (known before the card is opened).
BLACKWELL_ONLY = ("gsp_fw_570_190", "gsp_resident_at_exit", BM_EXIT)
NOT_BLACKWELL = ("sysmem_flush_page", "pcie_link_pin")  # flush: ga100 dev_fb.h registers, GB20x has its own;
# pin: tried only on an AD106 (the Intel Mac, 2026-12-27); GB20x cards boot through their FSP, untested
# tinygrad 0.14.0's files the overrides rely on (path in the package -> SHA-256 of the wheel's file, equal to
# its RECORD; read 2026-12-26): ip.py (fetch_fw by name, NV_GSP.init_wpr_meta and fini_hw; NV_FLCN.init_sw,
# NV_FLCN.init_hw whose first statement is the GSP falcon's reset, ip.py:189, NV_IP's empty fini_hw and
# NV_FLCN_COT.init_hw), nvdev.py (NV_GSP, NV_FLCN and NV_FLCN_COT looked up by name when a device is built,
# nvdev.py:118-119; chip_name; NVDev maps BAR0 at :76 before _early_ip_init, whose WPR2 test and full reset
# are :105-109; fini unloads the GSP before the falcon's fini_hw, :89), system.py (the TinyGPU device:
# alloc_sysmem, read_config, write_config_flush) and ops_nv.py (NVDev looked up by name, :15 and :561;
# device_fini -> fini).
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

# sysmem_flush_page: open-gpu-kernel-modules 570.144, src/common/inc/swref/published/ampere/ga100/dev_fb.h
# (NV_PFB_NISO_FLUSH_SYSMEM_ADDR 0x00100C10, address bits 39:8; _HI 0x00100C40, address bits 46:40), written
# as kern_mem_sys_ga100.c:44-66 writes them: _HI first, then _ADDR (:98-125 allocates the page). tinygrad
# 0.14.0's register files do not define them.
NV_PFB_NISO_FLUSH_SYSMEM_ADDR = 0x100C10
NV_PFB_NISO_FLUSH_SYSMEM_ADDR_HI = 0x100C40
FLUSH_PAGE_BYTES = 0x1000
# refuse_warm_open: tinygrad 0.14.0's own WPR2 register (autogen/nv_regs/dev_fb.py, tu102:
# 'NV_PFB_PRI_MMU_WPR2_ADDR_HI': (0x0, 0x001FA828, ...)), read whole as nvdev.py:105 does.
NV_PFB_PRI_MMU_WPR2_ADDR_HI = 0x1FA828
# pcie_link_pin: the PCI Express Capability (PCI Express Base Specification; the values of Linux's
# pci_regs.h, which tinygrad's autogen/pci.py reproduces); the header registers and bits (PCI_COMMAND, its
# Bus Master Enable bit, PCI_STATUS, CONFIG_ABSENT) are pci_regs.py's, defined once. Only 2-byte config
# reads are used, the size tinygrad itself uses for PCI_COMMAND through the TinyGPU server.
PCI_CAP_ID_EXP = 0x10
PCI_EXP_LNKSTA = 0x12  # Link Status: Current Link Speed 3:0, Negotiated Link Width 9:4
PCI_EXP_LNKCTL2 = 0x30  # Link Control 2: Target Link Speed 3:0, Hardware Autonomous Speed Disable bit 5
LNKSTA_SPEED = 0x000F
LNKSTA_LINK = 0x03FF  # speed and width, what a retrain changes (bits 10-15 are status bits that come and go)
LNKCTL2_TLS = 0x000F
LNKCTL2_HASD = 0x0020
LINK_SPEEDS = {1: "2.5 GT/s", 2: "5 GT/s", 3: "8 GT/s", 4: "16 GT/s", 5: "32 GT/s", 6: "64 GT/s"}
# The slowest link the pin keeps: 8 GT/s, the speed of the one Intel start that came up; a slower link (a warm
# card sits at 2.5 GT/s) refuses the boot, as the Intel session's gsp_watch does (2026-12-27).
PIN_MIN_SPEED = 3
# The flush pages handed to cards in this process, held for the process's life: a falcon or NVDev dropped by a
# failed boot must not free a page the card may still flush to. The TinyGPU server frees them when the
# helper's connection closes (after the quiesce, if any).
KEPT_PAGES = []


class OverrideError(RuntimeError):
    """An override that cannot be applied or that refuses the boot: an unknown name, a card it is not for, a
    tinygrad whose files differ from 0.14.0's, a register that does not read back what was written, a warm
    card under refuse_warm_open."""


def parse_flags(flags):
    """{name: bool} from a record's "overrides" dict; raises OverrideError naming an unknown switch.

    An unknown name is refused, never ignored (fail closed; decided again 2026-12-30 for
    bus_master_off_at_exit): a switch this build does not know may be a safety switch, so ignoring it would
    run the card in the very state the record asks to avoid (an older build that skipped
    bus_master_off_at_exit would leave a resident GB20x card faulting after every close) while every row reads
    OK. The cost is that a record holding a new key, even set to false, stops every older build: re-pin first,
    then write the key (docs/tinygpu.md, "Blackwell overrides")."""
    out = {}
    for name, value in (flags or {}).items():
        if name not in OVERRIDES:
            raise OverrideError(f"unknown TinyGPU override {name!r} (known: {', '.join(OVERRIDES)})")
        out[name] = bool(value)
    return out


def resident_default_applies(recorded, named, device_hex):
    """Whether setup's default turns bus_master_off_at_exit on with gsp_resident_at_exit: this call (`named`,
    {name: bool} of the switches it names) turns gsp_resident_at_exit on from off (the record, `recorded`, its
    "overrides" dict before the call, does not have it on) and names no state for bus_master_off_at_exit, the
    record holds no value for it either (an off the person set stays off), and the card's PCI device id
    (`device_hex`, 4 hex digits) is GB20x. Why the pairing: the post-close IOMMU faults were measured only
    with the GSP resident and bus mastering on (an RTX 5070 Ti on the M1, 2026-12-30: about 2 a second after
    every close; 0 with this switch). Only the call that switches resident on applies it, never an unrelated
    switch or a repeat of gsp_resident_at_exit=on on a card already resident, so no setup run writes a key
    that an older pinned build would refuse (parse_flags) unless the person names it."""
    return (
        named.get("gsp_resident_at_exit") is True
        and not (recorded or {}).get("gsp_resident_at_exit")
        and BM_EXIT not in named
        and BM_EXIT not in (recorded or {})
        and is_blackwell_pci(device_hex)
    )


def enabled(flags):
    """The names of the switches that are on, in OVERRIDES' order."""
    on = parse_flags(flags)
    return [n for n in OVERRIDES if on.get(n)]


def describe(flags):
    """One line naming every switch and its state, for --check and the logs."""
    on = parse_flags(flags)
    return ", ".join(f"{n} {'on' if on.get(n) else 'off'}" for n in OVERRIDES)


def arch_problems(names, device_hex):
    """[why] for each switch in `names` that cannot apply to a card whose PCI device id is `device_hex` (4 hex
    digits): a Blackwell switch on any other card, sysmem_flush_page or pcie_link_pin on a GB20x card. []
    when all can."""
    blackwell = is_blackwell_pci(device_hex)
    bad = []
    for name in names:
        if name in BLACKWELL_ONLY and not blackwell:
            bad.append(f"{name} is for GB20x (RTX 50) cards only")
        if name in NOT_BLACKWELL and blackwell:
            bad.append(
                f"{name} is for GA10x and AD10x (RTX 30, 40) cards only, not GB20x (which flushes through "
                "other registers, boots through its FSP, and has not been tried with the link pin)"
            )
    return bad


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


def gsp_class(base, nv, heap, resident, say=None, bm_off_on_failure=None):
    """A subclass of tinygrad's NV_GSP `base`: with `heap`, init_wpr_meta writes Blackwell's nonWprHeapSize
    (NON_WPR_HEAP_570_190) over 0.14.0's in the boot record it just built (the field's place read from
    tinygrad's own struct `nv.GspFwWprMeta`); with `resident`, fini_hw leaves the GSP running on a chip read
    as GB20x and unloads it on any other; with `bm_off_on_failure` (the name of the switch that asks for it:
    sysmem_flush_page or card_power_page), an unload that raises turns the card's bus mastering off (a config
    write, no GSP needed; bus_master_off_at_close) and then raises the same error, because tinygrad's
    teardown stops at a failed unload (nvdev.py:89) and the falcon's fini_hw, which turns it off after a clean
    unload, never runs. `say(text)` reports what it did."""
    offset = None
    if heap:  # the layout is read only when the heap is written (the stand-ins in tests have no nv)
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
            """Leaves the GSP running on a GB20x chip (gsp_resident_at_exit); unloads it on any other chip;
            after an unload that raises, bus mastering off first (bm_off_on_failure), then the same error."""
            if resident and is_blackwell_chip(self.nvdev.chip_name):
                if say:
                    say(f"gsp_resident_at_exit: the GSP of {self.nvdev.chip_name} stays running")
                return
            if not bm_off_on_failure:
                super().fini_hw()
                return
            try:
                super().fini_hw()
            except Exception:
                # bus_master_off_at_close logs and returns False itself on a failed read or write (a card
                # gone: CardGone); the suppress only makes sure a second error never hides the unload's own
                with contextlib.suppress(Exception):
                    bus_master_off_at_close(
                        self.nvdev.pci_dev,
                        say or (lambda text: None),
                        who=f"{bm_off_on_failure} (GSP unload failed)",
                    )
                raise

    return EmfdtdGsp


def flush_fields(addr):
    """(_ADDR value, _HI value) that point NV_PFB_NISO_FLUSH_SYSMEM_ADDR at a page whose bus address is
    `addr`: bits 39:8 and bits 46:40 (kern_mem_sys_ga100.c:44-66). Raises OverrideError for an address that
    is not 4 KiB aligned or that the two fields cannot hold (2^47 or more)."""
    addr = int(addr)
    if addr == 0:  # the registers' reset value: a flush pointed at 0 cannot be told from one never set
        raise OverrideError(
            "sysmem_flush_page: the page's bus address is 0, which cannot be told from 'not set'"
        )
    if addr & (FLUSH_PAGE_BYTES - 1):
        raise OverrideError(f"sysmem_flush_page: the page's bus address {addr:#x} is not 4 KiB aligned")
    lo, hi = (addr >> 8) & 0xFFFFFFFF, (addr >> 40) & 0x7F
    if (hi << 40) | (lo << 8) != addr:
        raise OverrideError(
            f"sysmem_flush_page: the page's bus address {addr:#x} does not fit the flush registers' "
            "47-bit address"
        )
    return lo, hi


def point_flush(dev, addr, say):
    """Points the card's sysmem flush at the page at bus address `addr`: _HI, then _ADDR written through `dev`
    (tinygrad's NVDev: wreg, rreg), then both read back. Raises OverrideError, before the boot goes on, when
    either reads back something else. `say(text)` logs the old and new values."""
    lo, hi = flush_fields(addr)
    a_hi, a_lo = NV_PFB_NISO_FLUSH_SYSMEM_ADDR_HI, NV_PFB_NISO_FLUSH_SYSMEM_ADDR
    old_hi, old_lo = int(dev.rreg(a_hi)), int(dev.rreg(a_lo))
    dev.wreg(a_hi, hi)
    dev.wreg(a_lo, lo)
    back_hi, back_lo = int(dev.rreg(a_hi)), int(dev.rreg(a_lo))
    if (back_hi, back_lo) != (hi, lo):
        raise OverrideError(
            f"sysmem_flush_page: NV_PFB_NISO_FLUSH_SYSMEM_ADDR_HI {a_hi:#x} reads back {back_hi:#x} (written "
            f"{hi:#x}), NV_PFB_NISO_FLUSH_SYSMEM_ADDR {a_lo:#x} reads back {back_lo:#x} (written {lo:#x}): "
            "the card is not booted"
        )
    T.phase("sysmem_flush_page", page=addr, hi_old=old_hi, hi_new=hi, addr_old=old_lo, addr_new=lo)
    say(
        f"sysmem_flush_page: NV_PFB_NISO_FLUSH_SYSMEM_ADDR_HI {a_hi:#x} {old_hi:#x} -> {hi:#x}, "
        f"NV_PFB_NISO_FLUSH_SYSMEM_ADDR {a_lo:#x} {old_lo:#x} -> {lo:#x} (page {addr:#x}), read back"
    )


def clear_flush(dev, say):
    """After a clean unload: both flush registers back to 0 (_HI, then _ADDR), as nova does when it drops the
    page, so nothing points at a page the TinyGPU server is about to free. Logs what reads back; never raises
    (it runs in tinygrad's exit teardown)."""
    try:
        dev.wreg(NV_PFB_NISO_FLUSH_SYSMEM_ADDR_HI, 0)
        dev.wreg(NV_PFB_NISO_FLUSH_SYSMEM_ADDR, 0)
        hi = int(dev.rreg(NV_PFB_NISO_FLUSH_SYSMEM_ADDR_HI))
        lo = int(dev.rreg(NV_PFB_NISO_FLUSH_SYSMEM_ADDR))
        T.phase("flush_cleared", hi=hi, addr=lo)
        say(
            "sysmem_flush_page: flush registers back to 0 after the clean unload "
            f"(read back {hi:#x}, {lo:#x})"
        )
    except Exception as e:  # noqa: BLE001 (logged; the exit teardown goes on)
        say(f"sysmem_flush_page: the flush registers could not be put back to 0 ({type(e).__name__}: {e})")


def pci_status_text(pci):
    """PCI Status (config 0x06, 2 bytes) of `pci` as "0x....", for the trace; None when the read raises (with
    guard_card_access on, the read goes through the guard like any request)."""
    try:
        return f"{int(pci.read_config(PCI_STATUS, 2)):#06x}"
    except Exception:  # noqa: BLE001 (the trace must not change what the close does)
        return None


def bus_master_off_at_close(pci, say, who="sysmem_flush_page", result=None):
    """At a clean close, before the flush registers go to 0: Bus Master Enable cleared in PCI_COMMAND (read,
    written with bit 2 cleared and the other bits kept through tinygrad's write_config, read back), so no
    sysmembar flush read or late DMA reaches host memory after that point; tinygrad turns it back on at the
    next open (nvdev.py:111). Why: on the Intel Mac, before both warm runs that lost the card, PCI Status had
    Received Master Abort set (0x2010), and the run that passed began at 0x0010 (session 9, 2026-12-27); the
    suspect is a flush aimed at 0 (or at a buffer already unmapped) while the card could still master the bus.
    Returns True when bit 2 reads back clear. A PCI_COMMAND that reads all ones is not written (the card has
    left the bus) and False is returned; so is a read or write that raises. Logs, and writes the synced trace
    line bus_master_off_at_close with the command before and after and PCI Status. `result`, a dict when
    given, gets "before" and "after" (the PCI_COMMAND values read, None when not read) and "error" (the raised
    error's text, else None), for a caller that logs the bits itself (bus_master_off_at_exit)."""
    got = result if result is not None else {}
    got.update(before=None, after=None, error=None)
    try:
        cmd = int(pci.read_config(PCI_COMMAND, 2))
        got["before"] = cmd
        if cmd == CONFIG_ABSENT:
            say(
                f"{who}: bus mastering and the flush registers left as they are at close: "
                "PCI_COMMAND reads 0xffff (the card has left the bus)"
            )
            T.phase("bus_master_off_at_close", command_before="0xffff", command_after=None, pci_status=None)
            return False
        new = cmd & ~PCI_COMMAND_MASTER & 0xFFFF
        pci.write_config(PCI_COMMAND, new, 2)
        back = int(pci.read_config(PCI_COMMAND, 2))
        got["after"] = back
    except Exception as e:  # noqa: BLE001 (logged; the flush registers are then left as they are)
        got["error"] = f"{type(e).__name__}: {e}"
        say(f"{who}: bus master could not be turned off at close ({type(e).__name__}: {e})")
        return False
    status = pci_status_text(pci)
    T.phase(
        "bus_master_off_at_close",
        command_before=f"{cmd:#06x}",
        command_after=f"{back:#06x}",
        pci_status=status,
    )
    off = back != CONFIG_ABSENT and not back & PCI_COMMAND_MASTER
    say(
        f"{who}: bus master {'off' if off else 'NOT off'} at close (PCI_COMMAND {cmd:#06x} -> "
        f"{new:#06x}, reads back {back:#06x}, PCI Status {status})"
    )
    return off


def command_bits(value):
    """The text "bus_master=B memory=M" of a PCI_COMMAND value (bit 2 Bus Master Enable, bit 1 Memory Space
    Enable): the one format of bus_master_off_at_exit's open and close lines, so a session compares them."""
    master, memory = int(bool(value & PCI_COMMAND_MASTER)), int(bool(value & PCI_COMMAND_MEMORY))
    return f"bus_master={master} memory={memory}"


def _bits_fields(value):
    """The trace fields of a PCI_COMMAND value: the command as hex and its two bits."""
    return {
        "command": f"{value:#06x}",
        "bus_master": int(bool(value & PCI_COMMAND_MASTER)),
        "memory": int(bool(value & PCI_COMMAND_MEMORY)),
    }


def bm_off_at_exit_close(nvdev, say):
    """bus_master_off_at_exit's close (the falcon's fini_hw, after the GSP was left resident or unloaded): on
    a chip that reads as GB20x only, bus mastering off through bus_master_off_at_close (read, write, read
    back), then the read-back's two bits on one line ("bus_master_off_at_exit: command at close: bus_master=0
    memory=1 (PCI_COMMAND 0x....)") and the trace line bm_off_at_exit_close. Anything else is said loudly:
    a chip that is not GB20x (nothing written), a write or read that raised, a card that left the bus, or a
    read-back with bus mastering still on each give a "bus_master_off_at_exit: FAILED at close: ..." line and
    the trace line bm_off_at_exit_failed. When this process started card_power_page's page on the resident
    GSP (power_page.resident_page_used), a failure also raises the card guard's R7 alarm
    (power_page.close_alarm, CLOSE_BUS_MASTER): bus mastering off is what keeps the freed page unwritten
    there; a success is recorded for the page's close (power_page.note_bus_master_off, read by
    check_after_unload). `say` is the helper's stderr line. Returns whether bus mastering reads back off;
    never raises (the exit teardown goes on). The falcon's fini_hw calls it through bm_off_at_exit_fini,
    which records a False as a failed close, so the helper exits 71."""
    chip = getattr(nvdev, "chip_name", None)
    if not is_blackwell_chip(chip):
        say(
            f"{BM_EXIT}: FAILED at close: not applied, the chip reads {chip}, not GB20x; bus mastering left "
            "as it is"
        )
        T.phase("bm_off_at_exit_failed", reason="not GB20x", chip=str(chip))
        _page_alarm(f"bus mastering not turned off: the chip reads {chip}, not GB20x")
        return False
    got = {}
    try:
        off = bus_master_off_at_close(nvdev.pci_dev, say, who=BM_EXIT, result=got)
    except Exception as e:  # noqa: BLE001 (bus_master_off_at_close catches its own; never stop the teardown)
        off, got["error"] = False, f"{type(e).__name__}: {e}"
    after = got.get("after")
    if off:
        say(f"{BM_EXIT}: command at close: {command_bits(after)} (PCI_COMMAND {after:#06x})")
        T.phase("bm_off_at_exit_close", **_bits_fields(after))
        PP.note_bus_master_off()  # a resident page's close asks (power_page.check_after_unload)
        return True
    if got.get("error"):
        detail = got["error"]
    elif CONFIG_ABSENT in (got.get("before"), after):
        detail = "PCI_COMMAND reads 0xffff: the card has left the bus"
    elif after is not None:
        detail = f"command at close: {command_bits(after)}, PCI_COMMAND {after:#06x}"
    else:
        detail = "PCI_COMMAND was not read back"
    say(f"{BM_EXIT}: FAILED at close: bus mastering NOT confirmed off ({detail})")
    before = got.get("before")
    T.phase(
        "bm_off_at_exit_failed",
        reason=detail,
        command_before=None if before is None else f"{before:#06x}",
        command_after=None if after is None else f"{after:#06x}",
    )
    _page_alarm(f"bus mastering NOT confirmed off: {detail}")
    return False


def bm_off_at_exit_fini(nvdev, say):
    """bus_master_off_at_exit's close as the falcon's fini_hw runs it: bm_off_at_exit_close, and when that
    cannot confirm bus mastering off, the card's close is recorded as failed (quiesce.record_close_failure),
    so the helper exits 71 and emfdtd prints no card-closed line (the 2026-12-31 review: the False was
    dropped and the helper exited 0). Recorded, not raised: the falcon's fini_hw is NVDev.fini's last step
    (nvdev.py:89). Returns bm_off_at_exit_close's answer."""
    off = bm_off_at_exit_close(nvdev, say)
    if not off:
        Q.record_close_failure(f"{BM_EXIT}: bus mastering NOT confirmed off at close")
    return off


def _page_alarm(detail):
    """The card guard's R7 alarm for a bus mastering off that failed, only when this process started the power
    page on a resident GSP (power_page.resident_page_used); nothing otherwise (bus_master_off_at_exit alone
    keeps its FAILED line, as before). Never raises."""
    with contextlib.suppress(Exception):
        if PP.resident_page_used():
            PP.close_alarm(PP.CLOSE_BUS_MASTER, detail)


def watch_command_at_open(system, say):
    """For bus_master_off_at_exit: logs the first 2-byte PCI_COMMAND read of this process, the one tinygrad's
    open makes before its own write (nvdev.py:105-111: read, bit 2 set, written), as "bus_master_off_at_exit:
    command at open: bus_master=B memory=M (PCI_COMMAND 0x....)" and the trace line bm_off_at_exit_open; so a
    session sees whether bus mastering was still off when the next client opened the card. It observes
    tinygrad's own read through `system.RemotePCIDevice.read_config` (which TinyGPU's APLRemotePCIDevice
    inherits) and makes no request of its own; the value goes back unchanged and a logging error never
    reaches tinygrad. tinygrad's method is kept on the class, so a second install wraps it, not this one."""
    cls = system.RemotePCIDevice
    orig = cls.__dict__.get("_emfdtd_unwatched_read_config") or cls.read_config
    cls._emfdtd_unwatched_read_config = orig
    seen = []

    def read_config(dev, offset, size):
        """tinygrad's config read; the first PCI_COMMAND value is logged once."""
        value = orig(dev, offset, size)
        if not seen and offset == PCI_COMMAND and size == 2:
            seen.append(value)
            with contextlib.suppress(Exception):
                v = int(value)
                if v == CONFIG_ABSENT:
                    say(f"{BM_EXIT}: command at open: PCI_COMMAND reads 0xffff (the card is not answering)")
                    T.phase("bm_off_at_exit_open", command="0xffff", bus_master=None, memory=None)
                else:
                    say(f"{BM_EXIT}: command at open: {command_bits(v)} (PCI_COMMAND {v:#06x})")
                    T.phase("bm_off_at_exit_open", **_bits_fields(v))
        return value

    read_config.emfdtd_command_watch = True
    cls.read_config = read_config


def find_pcie_capability(pci):
    """The config-space offset of the card's PCI Express capability, found by walking its capability list from
    0x34 (`pci`: tinygrad's PCI device object, read_config). Raises OverrideError when the card has none or a
    read returns all ones (the card is not answering)."""
    status = int(pci.read_config(PCI_STATUS, 2))
    if status == CONFIG_ABSENT:
        raise OverrideError("pcie_link_pin: the card does not answer config reads (status reads 0xffff)")
    if not status & PCI_STATUS_CAP_LIST:
        raise OverrideError("pcie_link_pin: the card has no capability list, so no PCI Express capability")
    ptr, seen = int(pci.read_config(PCI_CAPABILITY_LIST, 2)) & 0xFC, set()
    while ptr >= 0x40 and ptr not in seen:  # capabilities live after the 64-byte header; `seen` stops a loop
        seen.add(ptr)
        header = int(pci.read_config(ptr, 2))
        if header == CONFIG_ABSENT:
            raise OverrideError(
                f"pcie_link_pin: the card does not answer config reads ({ptr:#x} reads 0xffff)"
            )
        if header & 0xFF == PCI_CAP_ID_EXP:
            return ptr
        ptr = (header >> 8) & 0xFC
    raise OverrideError("pcie_link_pin: no PCI Express capability in the card's capability list")


def pin_link(pci, say):
    """Pins the card's end of its PCIe link at the speed it runs at now: Link Control 2's Target Link Speed
    set to Link Status's Current Link Speed and Hardware Autonomous Speed Disable set, the other bits kept;
    written, then Link Control 2 and Link Status read back. Raises OverrideError, before the boot goes on,
    when the link is below 8 GT/s (PIN_MIN_SPEED; nothing is written then), when the pin did not take, when
    the link's speed or width changed, or when the card has no PCI Express capability or does not answer.
    `say(text)` logs the values."""
    cap = find_pcie_capability(pci)
    status = int(pci.read_config(cap + PCI_EXP_LNKSTA, 2))
    control = int(pci.read_config(cap + PCI_EXP_LNKCTL2, 2))
    if CONFIG_ABSENT in (status, control):
        raise OverrideError(
            f"pcie_link_pin: the card does not answer config reads (Link Status {status:#06x}, "
            f"Link Control 2 {control:#06x})"
        )
    speed = status & LNKSTA_SPEED
    if speed not in LINK_SPEEDS:
        raise OverrideError(
            f"pcie_link_pin: Link Status {status:#06x} names no link speed: the link is not up"
        )
    if speed < PIN_MIN_SPEED:
        raise OverrideError(
            f"pcie_link_pin: the link is at {LINK_SPEEDS[speed]} (Link Status {status:#06x}), below "
            f"{LINK_SPEEDS[PIN_MIN_SPEED]}, and is not pinned there (a warm card's link sits at 2.5 GT/s "
            "after a previous session): power-cycle the enclosure, then open it again"
        )
    keep = ~(LNKCTL2_TLS | LNKCTL2_HASD) & 0xFFFF
    pinned = (control & keep) | speed | LNKCTL2_HASD
    pci.write_config_flush(cap + PCI_EXP_LNKCTL2, pinned, 2)
    back = int(pci.read_config(cap + PCI_EXP_LNKCTL2, 2))
    after = int(pci.read_config(cap + PCI_EXP_LNKSTA, 2))
    if back & ~keep & 0xFFFF != pinned & ~keep & 0xFFFF:
        raise OverrideError(
            f"pcie_link_pin: the pin did not take (Link Control 2 written {pinned:#06x}, reads back "
            f"{back:#06x}): the card is not booted"
        )
    if after & LNKSTA_LINK != status & LNKSTA_LINK:
        raise OverrideError(
            f"pcie_link_pin: Link Status changed when the link was pinned ({status:#06x} -> {after:#06x}): "
            "the card is not booted"
        )
    T.phase("pcie_link_pin", control_old=control, control_new=pinned, status=status, status_after=after)
    say(
        f"pcie_link_pin: Link Control 2 {control:#06x} -> {pinned:#06x} (target {LINK_SPEEDS[speed]}, "
        f"hardware autonomous speed changes off), Link Status {status:#06x}"
    )


def flcn_class(base, flush, pin, say=None, bm_off=None):
    """A subclass of tinygrad's NV_FLCN or NV_FLCN_COT `base`: with `flush`, init_sw also takes a 4 KiB host
    page (tinygrad's pci_dev.alloc_sysmem, so the page is in the session's own mappings), zeroes it and keeps
    it for the process's life (KEPT_PAGES), init_hw points the sysmem flush at it before tinygrad's init_hw
    (whose first statement is the first falcon reset, ip.py:189), and fini_hw puts the registers back to 0
    after a clean unload (NVDev.fini unloads the GSP first, nvdev.py:89, so a failed unload never gets here);
    with `pin`, init_hw first pins the PCIe link (pin_link); with `bm_off` (the name of the switch that asks
    for it: card_power_page or bus_master_off_at_exit; None: none), fini_hw turns bus mastering off after the
    clean unload (or after a GSP left resident) even without the flush page, so a GSP that still writes its
    shared data page cannot reach host memory once the helper exits. `say(text)` logs."""
    loud = say or T._stderr  # bus_master_off_at_exit's lines reach stderr even without a `say`
    say = say or (lambda text: None)

    class EmfdtdFlcn(base):
        """tinygrad's falcon boot with the switches given to flcn_class."""

        flush_page_addr = None

        def init_sw(self):
            """tinygrad's preparation, then the flush page (allocated, kept, zeroed, its address checked)."""
            super().init_sw()
            if flush:
                view, addrs = self.nvdev.pci_dev.alloc_sysmem(FLUSH_PAGE_BYTES)
                KEPT_PAGES.append(view)
                view[0:FLUSH_PAGE_BYTES] = bytes(
                    FLUSH_PAGE_BYTES
                )  # TinyGPU's mapping starts with its addresses
                flush_fields(addrs[0])
                self.flush_page_addr = int(addrs[0])

        def init_hw(self):
            """The flush pointed at the page, then the link pinned (the order of the one Intel start that came
            up, gsp_watch.py v4, 2026-12-27), then tinygrad's boot."""
            if flush:
                try:
                    point_flush(self.nvdev, self.flush_page_addr, say)
                except OverrideError as e:
                    T.phase("sysmem_flush_page_refused", error=str(e))
                    raise
            if pin:
                try:
                    pin_link(self.nvdev.pci_dev, say)
                except OverrideError as e:
                    T.phase("pcie_link_pin_refused", error=str(e))
                    # a refused pin (e.g. a warm card below 8 GT/s) must not leave the flush aimed at a page
                    # the TinyGPU server frees when this helper exits; nothing has started yet. Bus mastering
                    # goes off first, as at a clean close, so the flush never points at 0 while the card can
                    # still reach host memory (the Received Master Abort finding, bus_master_off_at_close)
                    if flush and bus_master_off_at_close(self.nvdev.pci_dev, say):
                        clear_flush(self.nvdev, say)
                    raise
            super().init_hw()

        def fini_hw(self):
            """tinygrad's (nothing for the falcon; the GSP was unloaded just before, nvdev.py:89), then bus
            mastering off, then the flush registers back to 0: in that order, so no flush read or late DMA
            reaches host memory once the flush aims at 0 (bus_master_off_at_close). When bus mastering cannot
            be confirmed off, the flush registers are left as they are (and the log says why); for
            every such close (bus_master_off_at_exit's own, the flush page's, a bus_master_off setting) that
            also fails the card's close (quiesce.record_close_failure, the helper's exit status 71)."""
            super().fini_hw()
            page = flush and self.flush_page_addr is not None
            if bm_off == BM_EXIT and not page:  # its own close: GB20x chips only, the read-back logged
                bm_off_at_exit_fini(self.nvdev, loud)
                return
            if page or bm_off:
                who = "sysmem_flush_page" if page else bm_off
                if bus_master_off_at_close(self.nvdev.pci_dev, say, who=who):
                    if page:
                        clear_flush(self.nvdev, say)
                else:
                    if page:
                        left = "flush registers left as they are (bus master not confirmed off)"
                        say(f"sysmem_flush_page: {left}")
                    # the 2026-12-31 review: like bus_master_off_at_exit's own close, a close that cannot
                    # confirm bus mastering off fails the card's close (the helper exits 71, emfdtd prints
                    # no card-closed line, the farm stands the eGPU down); with the flush page it is also
                    # still aimed at a page the TinyGPU server frees when this helper exits
                    Q.record_close_failure(f"{who}: bus mastering NOT confirmed off at close")

    return EmfdtdFlcn


def warm_refusing_class(base, say=None):
    """A subclass of tinygrad's NVDev `base` whose _early_ip_init first reads NV_PFB_PRI_MMU_WPR2_ADDR_HI
    (BAR0 is mapped by then, nvdev.py:76) and raises OverrideError when it is not 0, before tinygrad's own
    test of the same register would reset the card (nvdev.py:105-109); on a cold card tinygrad's runs
    unchanged. All ones and a 0xbadf.... value are refused too, with what they mean. `say(text)` logs."""
    say = say or (lambda text: None)

    class EmfdtdNVDev(base):
        """tinygrad's NVDev, refusing a warm card (refuse_warm_open)."""

        def _early_ip_init(self):
            """Refuses a card whose WPR2 is up; then tinygrad's early init."""
            addr = NV_PFB_PRI_MMU_WPR2_ADDR_HI
            wpr2 = int(self.rreg(addr))
            T.phase("refuse_warm_open", wpr2_hi=wpr2, refused=wpr2 != 0)
            if wpr2 != 0:
                note = ""
                if wpr2 == 0xFFFFFFFF:
                    note = "; all ones: the card may have left the bus"
                elif wpr2 >> 16 == 0xBADF:
                    note = "; a 0xbadf value is the card refusing the read"
                raise OverrideError(
                    f"refuse_warm_open: the card's WPR2 is up (NV_PFB_PRI_MMU_WPR2_ADDR_HI {addr:#x} reads "
                    f"{wpr2:#x}{note}), so tinygrad would reset the card, which this card's refuse_warm_open "
                    "forbids: power-cycle the enclosure, then open it again"
                )
            say(
                f"refuse_warm_open: WPR2 is down (NV_PFB_PRI_MMU_WPR2_ADDR_HI {addr:#x} reads 0x0): "
                "a cold card, opened as usual"
            )
            super()._early_ip_init()

    return EmfdtdNVDev


def is_intel_mac(host=None):
    """Whether `host` ((system, machine); default this one, from platform) is an Intel Mac."""
    system, machine = host or (platform.system(), platform.machine())
    return system == "Darwin" and machine == "x86_64"


def require_guard_on_intel_mac(names, host=None):
    """Raises OverrideError on an Intel Mac (is_intel_mac(host)) unless guard_card_access is among `names`:
    the Intel Mac's card drops off the bus intermittently, and the CPU's next access to the missing card froze
    the Mac (docs/trust.md, the Intel row), so there a card is opened only behind the guard. Apple silicon and
    Linux are unchanged."""
    if is_intel_mac(host) and "guard_card_access" not in names:
        raise OverrideError(
            "on an Intel Mac a TinyGPU card is opened only with guard_card_access on: its card drops off the "
            "bus intermittently, and without the guard the next access to it can freeze the Mac; turn it on "
            "with scripts/tinygpu/setup.sh --card UUID --override guard_card_access=on --skip-compile"
        )


# On an Intel Mac card_power_page needs these switches on too, and the self-built TinyGPU driver at build 4 or
# later: build 4 turns the card's bus mastering off when its client goes away, so a helper killed with the
# page linked cannot leave the firmware writing freed host memory. The Intel session's series (session 14,
# 2026-12-28, RTX 4060 Ti on mbp-intel): 30 of 30 warm runs with the page on, a 60,000-step run at no
# measurable cost, and a helper SIGKILLed mid-run with "bus master off" logged by the driver in the same
# second; S11 identical in all 38 runs. The test-only gate (EMFDTD_TINYGPU_TESTING=1) it needed until then is
# lifted.
POWER_PAGE_INTEL_NEEDS = ("guard_card_access", "sysmem_flush_page")
POWER_PAGE_INTEL_DRIVER_BUILD = 4
TINYGPU_DRIVER_ID = "org.tinygrad.tinygpu.driver2"
# The driver extension's IOUserServerName, which is not its bundle id: read from the dext's Info.plist
# (IOKitPersonalities) and seen as each running instance's IOUserServer node "<this>-0x<registry id>" and its
# "IOUserServerName" property in `ioreg -r -d 1 -c IOUserServer`, on this M1 with tinygrad's team-signed
# driver (systemextensionsctl: 1.0.0/3), 2026-12-31. Not checked on the self-built Intel driver, whose
# patches keep tinygrad's bundle id (docs/PLAN.md). checks.driver_instances counts the nodes.
TINYGPU_SERVER_NAME = "org.tinygrad.tinygpu.Driver"


SYSTEMEXTENSIONSCTL = "/usr/bin/systemextensionsctl"  # by full path: the check must not depend on PATH


def intel_driver_build(listing=None):
    """The build number N of the self-built, enabled TinyGPU driver extension, from `systemextensionsctl
    list`: a tab-separated line whose team ID column is "-" (ad hoc signed: our own build, not one signed
    by a team), whose bundle column names TINYGPU_DRIVER_ID with a version "(X.Y.Z/N)", and whose state is
    "[activated enabled]". With more than one such line the LOWEST build is returned (the listing does not
    say which one holds the card). None when no such line is listed or the listing cannot be read.
    `listing` is that command's text (tests pass their own); by default SYSTEMEXTENSIONSCTL is run (10 s
    timeout; it reads macOS's records and touches no card). Limit: a later tinygrad source built here
    without our patch, at build 4 or more, would pass too; the real fix is our own bundle id at the next
    driver change (docs/tinygpu.md)."""
    if listing is None:
        try:
            listing = subprocess.run(
                [SYSTEMEXTENSIONSCTL, "list"], capture_output=True, text=True, timeout=10, check=False
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return None
    builds = []
    for line in listing.splitlines():
        cols = [c.strip() for c in line.split("\t")]
        if len(cols) < 6 or cols[2] != "-" or cols[-1] != "[activated enabled]":
            continue
        found = re.fullmatch(re.escape(TINYGPU_DRIVER_ID) + r" \(\d+(?:\.\d+)*/(\d+)\)", cols[3])
        if found:
            builds.append(int(found.group(1)))
    return min(builds) if builds else None


def refuse_power_page_where_unsafe(names, host=None, driver_build=None):
    """Raises OverrideError for card_power_page with gsp_resident_at_exit but not bus_master_off_at_exit
    (refuse_page_resident_without_bm), and on an Intel Mac unless POWER_PAGE_INTEL_NEEDS are
    on and `driver_build()` (default this module's intel_driver_build, looked up at the call; asked only
    on an Intel Mac) is POWER_PAGE_INTEL_DRIVER_BUILD or later: there the card's firmware writes host
    memory on its own, so it needs the guard, the flush page and a driver that stops the card's DMA when a
    client dies (the message names what is missing)."""
    if "card_power_page" not in names:
        return
    if is_intel_mac(host):
        missing = [n for n in POWER_PAGE_INTEL_NEEDS if n not in names]
        build = (driver_build or intel_driver_build)()
        if build is None or build < POWER_PAGE_INTEL_DRIVER_BUILD:
            missing.append(
                f"the TinyGPU driver at build {POWER_PAGE_INTEL_DRIVER_BUILD} or later, enabled "
                f"(systemextensionsctl list shows {'none' if build is None else f'build {build}'}; "
                "rebuild and record it: scripts/tinygpu/intel-setup.sh)"
            )
        if missing:
            raise OverrideError(
                "card_power_page on an Intel Mac needs " + ", ".join(missing) + " (the card's firmware "
                "writes host memory on its own there)"
            )
    refuse_page_resident_without_bm(names)


def refuse_page_resident_without_bm(names):
    """Raises OverrideError for card_power_page with gsp_resident_at_exit when bus_master_off_at_exit is off,
    naming the switch to turn on. Why: a GSP left running at exit is never unloaded, so what keeps it from
    writing the page after the TinyGPU server frees it is bus mastering off at the close
    (bus_master_off_at_exit, measured on an RTX 5070 Ti 2026-12-30: 0 DART faults after the close) and the
    next open's reset before bus mastering returns (tinygrad 0.14.0 nvdev.py:105-111); the page's own stop is
    only detection (out/power-page-gb20x/DESIGN.md, private). Called at the install, by setup and by the
    doctor."""
    if "card_power_page" in names and "gsp_resident_at_exit" in names and BM_EXIT not in names:
        raise OverrideError(
            f"card_power_page with gsp_resident_at_exit needs {BM_EXIT} on: a GSP left running at exit would "
            "go on writing a page that is freed when the helper exits, unless bus mastering is off at the "
            f"close; turn it on (setup.sh --card UUID --override {BM_EXIT}=on) or card_power_page off"
        )


def resident_page(names):
    """Whether the switches `names` put the power page on a GSP that stays running at exit: card_power_page,
    gsp_resident_at_exit and bus_master_off_at_exit all on (power_page.PowerPage's `resident`)."""
    return all(n in names for n in ("card_power_page", "gsp_resident_at_exit", BM_EXIT))


def refuse_bm_without_resident(names):
    """Raises OverrideError for bus_master_off_at_exit without gsp_resident_at_exit. Why refused rather than
    covered: the switch was measured only with the GSP resident (2026-12-30), and without it a failed GSP
    unload stops tinygrad's teardown before the falcon's fini_hw (nvdev.py:89), so the switch would neither
    write nor say anything there; a GB20x card also cannot reopen after a clean unload (measured 2026-12-29),
    which is why the resident switch is on for it in the first place."""
    if BM_EXIT in names and "gsp_resident_at_exit" not in names:
        raise OverrideError(
            f"{BM_EXIT} needs gsp_resident_at_exit (it was measured only with the GSP resident): turn "
            f"gsp_resident_at_exit on, or {BM_EXIT}=off (setup.sh --card UUID --override {BM_EXIT}=off)"
        )


def close_switch(names):
    """The switch whose close turns bus mastering off in the falcon's fini_hw (flcn_class's bm_off), or None:
    bus_master_off_at_exit first, so its close (the GB20x chip check, the FAILED line, the bm_off_at_exit_*
    trace) is kept whatever else is on, then card_power_page. With both on (the page on a resident GSP,
    resident_page) the close is bus_master_off_at_exit's, whose failure also raises the page's R7 alarm
    (bm_off_at_exit_close)."""
    if BM_EXIT in names:
        return BM_EXIT
    return "card_power_page" if "card_power_page" in names else None


def refuse_unwatched_with_sensors(names):
    """Raises OverrideError for guard_unwatched with card_power_page: the opt-in says the card has no
    sensors, and a card whose sensors are on is always watched (the card guard, guard.py; docs/tinygpu.md
    "Card guard")."""
    for sensor in ("card_power_page", "card_temp_control"):
        if "guard_unwatched" in names and sensor in names:
            raise OverrideError(
                f"guard_unwatched cannot be used with {sensor}: the card's sensors are on, so the card "
                "guard watches it; turn guard_unwatched off (setup.sh --card UUID --override "
                "guard_unwatched=off)"
            )


def install(
    flags,
    pci_device,
    ip=None,
    nvdev=None,
    fetch=None,
    files_ok=None,
    say=None,
    ops_nv=None,
    system=None,
    host=None,
):
    """Applies the switches that are on in `flags` for a card whose PCI device id is `pci_device` (4 hex
    digits), before it is opened; returns the names applied ([] when all are off, and then nothing is
    touched). Only the seams of the switches that are on are replaced. Raises OverrideError for a switch the
    card is not for (arch_problems) or a tinygrad whose files are not 0.14.0's, before anything is replaced.
    `ip`, `nvdev`, `ops_nv` and `fetch` default to tinygrad's modules and fetch (each imported only when a
    switch that is on needs it); `files_ok` to check_files() == [] (tests pass their own).
    """
    names = enabled(flags)
    require_guard_on_intel_mac(names, host)
    refuse_unwatched_with_sensors(names)
    refuse_power_page_where_unsafe(names, host)
    if not names:
        return []
    wrong = arch_problems(names, pci_device)
    if wrong:
        raise OverrideError(
            f"the TinyGPU overrides cannot apply to this card (PCI device {pci_device}): {'; '.join(wrong)}: "
            "turn them off (setup.sh --card UUID --override NAME=off)"
        )
    refuse_bm_without_resident(names)
    bad = check_files() if files_ok is None else ([] if files_ok else [("tinygrad", "0.14.0", "other")])
    if bad:
        detail = "; ".join(f"{f}: sha256 {g[:12]}, expected {w[:12]}" for f, w, g in bad)
        raise OverrideError(
            f"the TinyGPU overrides were written for tinygrad 0.14.0's files and these differ: {detail} "
            "(reinstall tinygrad by hash: scripts/tinygpu/setup.sh)"
        )
    fw, resident = "gsp_fw_570_190" in names, "gsp_resident_at_exit" in names
    flush, pin, warm = "sysmem_flush_page" in names, "pcie_link_pin" in names, "refuse_warm_open" in names
    power = "card_power_page" in names
    # card_temp_control's controls must never leave bus mastering on after a failed GSP unload either
    temp = "card_temp_control" in names
    bm = BM_EXIT in names
    # the switch whose close turns bus mastering off on NV_FLCN_COT (flcn_class's bm_off; close_switch:
    # bus_master_off_at_exit's own close first). bus_master_off_at_exit reaches NV_FLCN_COT only (a GB20x card
    # boots through it, nvdev.py:118), not the failed-unload path (it needs the resident GSP, which does not
    # unload: refuse_bm_without_resident): NV_FLCN and NV_GSP stay as card_power_page, sysmem_flush_page and
    # card_temp_control make them, so the Ada path is untouched (the 2026-12-30 experiment build)
    page_name = "card_power_page" if power else None
    bm_name = close_switch(names)
    if ip is None and (fw or resident or flush or pin or power or temp or bm):
        from tinygrad.runtime.support.nv import ip
    if nvdev is None:
        from tinygrad.runtime.support.nv import nvdev
    if fetch is None and fw:
        from tinygrad.helpers import fetch
    if ops_nv is None and warm:
        from tinygrad.runtime import ops_nv
    if fw:
        ip.fetch_fw = firmware_fetch(fetch)
    if fw or resident or flush or power or temp:  # bus mastering off even after a failed unload
        failure = page_name or ("sysmem_flush_page" if flush else ("card_temp_control" if temp else None))
        nvdev.NV_GSP = gsp_class(
            ip.NV_GSP, ip.nv, heap=fw, resident=resident, say=say, bm_off_on_failure=failure
        )
    if flush or pin or power:  # built from ip's classes, tinygrad's own, so a second install does not stack
        nvdev.NV_FLCN = flcn_class(ip.NV_FLCN, flush=flush, pin=pin, say=say, bm_off=page_name)
    if pin or power or bm:  # GB20x boots through NV_FLCN_COT: the pin and bus master off only (no flush)
        nvdev.NV_FLCN_COT = flcn_class(ip.NV_FLCN_COT, flush=False, pin=pin, say=say, bm_off=bm_name)
    _install_system_hooks(names, system, say)
    if warm:  # nvdev.NVDev is tinygrad's own class; ops_nv.py:561 builds the device from its own name
        ops_nv.NVDev = warm_refusing_class(nvdev.NVDev, say=say)
    return names


def _install_system_hooks(names, system, say):
    """install()'s seams on system.py's RemotePCIDevice (which TinyGPU's device inherits), imported only when
    a switch that is on needs it: bus_master_off_at_exit's watch of the open's first PCI_COMMAND read (logging
    only, no request of its own), then guard_card_access (which then wraps the watch). `system` defaults to
    tinygrad's module, and only then does the guard log its counters at exit."""
    bm, guard = "bus_master_off_at_exit" in names, "guard_card_access" in names
    real = system is None
    if real and (bm or guard):
        from tinygrad.runtime.support import system
    if bm:
        watch_command_at_open(system, say or T._stderr)
    if guard:
        access_guard.install(system, say=say, at_exit=real)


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
