"""Stopping a card whose boot did not complete, while this process still holds its memory (the quiesce).

Why: after a failed GSP boot tinygrad 0.14.0 leaves the card running. NVDev.__init__ raises, so NVDevice never
gets an `iface` and its finalize() (tinygrad/device.py:406-410) does nothing: no GSP unload, no reset, bus
mastering left on. The TinyGPU server frees every host buffer and completes every DMA mapping when the
helper's socket closes, so a GSP or SEC2 falcon that keeps running can DMA into memory that is freed and
reused. On an Intel Mac a failed open was followed 2.5 min later by a fatal CPU error, and a public report
(tinygrad discussion 18213) saw a resident GSP keep DMA-ing into unmapped host memory and panic macOS
(out/tinygpu-intel-research-20261227/FINDINGS.md, "Safety").

When: only when the boot did not complete, i.e. tinygrad's `Device["NV"]` raised (inside NVDev.__init__, the
GSP boot, or the rest of NVDevice's construction), which is exactly when tinygrad has no object to clean up.
Every path after a good open is left as it was, with tinygrad's own teardown and its clean GSP unload at exit:
a refusal after the open (CardMismatch, an arch mismatch), a missing or bad program, a device error during a
run. Holding a healthy card's falcons in reset instead of unloading its GSP might leave it unopenable for a
while (a killed helper did, docs/tinygpu.md); widen this only once hardware has shown that a card reopens
after a quiesce (decided 2026-12-27).

What, in this order, each step best-effort (a step that raises is logged and the next one still runs):
1. Bus Master Enable off: PCI_COMMAND read, bit 2 cleared, the other bits kept, written back and read back,
   the same calls tinygrad makes before its own full reset (nvdev.py:106,
   `pci_dev.write_config_flush(pci.PCI_COMMAND, pci_dev.read_config(pci.PCI_COMMAND, 2) & ~MASTER, 2)`).
   With it off the card can no longer start a DMA to host memory.
2. The GSP and SEC2 falcons held in reset: 1 written to their ENGINE registers. This is the first half of
   tinygrad's NV_FLCN.reset (ip.py:271-275: `engine_reg.write(reset=1)`, sleep, `engine_reg.write(reset=0)`);
   the next open's own NV_FLCN.init_hw resets them (ip.py:189, :196 and :203, deasserting it), and on Ada the
   next open also finds WPR2 up and resets the card fully first (nvdev.py:105-109). Only on the chips tinygrad
   boots through NV_FLCN (GA10x, AD10x): a GB20x card boots through its FSP (NV_FLCN_COT, ip.py:285-345),
   which never writes these registers, so nothing would release them on the next open; there only step 1 is
   done, and the log says so.
3. tinygrad's exit teardown of the card is skipped: the card is taken out of Device._opened_devices (a no-op
   when the boot failed, since tinygrad only lists a device it finished building, device.py:33-37) and the
   recording NVDev's fini() returns. Kept as a guard for a later, wider quiesce: tinygrad's teardown would
   wait up to 30 s for the queue (hcq.py:282-288, 500-503) and 10 s for a GSP unload reply (ip.py:87-91,
   611-614) from a GSP held in reset or cut off from the bus.

A card that has left the bus is not touched again (added 2026-12-27, after an Intel Mac whose card appeared to
drop off the bus after the GSP started): when a config read of PCI_COMMAND (step 1, before or after its write)
or of the vendor ID (read before each BAR0 access of step 2) returns all ones, the guard records it and makes
no further config write, BAR read or BAR write; step 3 still runs (it touches only tinygrad's bookkeeping). A
BAR read of 0xbadfxxxx is different: an answering card refusing the read (a PRI error), not a missing one.

Then the helper exits as before, and only then does the TinyGPU server free the memory.

The next open after a quiesce, and why bus mastering does not come back to a running falcon with stale
addresses (read in tinygrad 0.14.0, not shown on hardware): nvdev.py:105-109 turns Bus Master Enable off,
resets the card (pci_dev.reset(): the server's CMD_RESET, server.c:231-232, the dext's ResetDevice, an FLR and
a hot reset if that fails, TinyGPUDriver.cpp:188-193) and waits 0.1 s, but only when WPR2 is up
(NV_PFB_PRI_MMU_WPR2_ADDR_HI != 0); nvdev.py:111 then turns Bus Master Enable on in every case, before the
boot. On GA10x and AD10x this does not matter: the GSP and SEC2 are held in reset by step 2 and stay so until
NV_FLCN.init_hw resets them itself (ip.py:189, :196, :203), after bus mastering is back and the new session's
memory is mapped. On GB20x it depends on WPR2: a GSP that got as far as running GSP-RM (anything that answered
an RPC, as "RPC call 4097 failed" did) runs from WPR2, which is then up (inferred, not read for GB20x: on
Ada tinygrad asserts WPR2 is up before it starts GSP-RM, ip.py:194), so the next open resets the card
before bus mastering returns (the same thing overrides.gsp_resident_at_exit relies on); a boot that failed
before WPR2 was set up gets no reset, and whatever the FSP or the GSP's boot code was still doing has bus
mastering back from nvdev.py:111 until NV_FLCN_COT.init_hw restarts the boot. Its stale addresses were
released with the old session's mappings: on Apple silicon the card's own IOMMU (DART) then maps only the new
session's buffers, so a stale access faults or lands in them; on an Intel Mac all system-mapper devices share
one VT-d space (FINDINGS.md), so it could land in another device's buffer. Not covered by this code; a reset
before nvdev.py:111 on every open would close it.

How the card is reached: the device calls go through a small seam, the Guard, which holds tinygrad's PCI
device object (config space) and its NVDev (BAR0 registers, NVDev.wreg and rreg: nvdev.py:92-95). A failed
boot raises inside NVDev.__init__, so no tinygrad object keeps either; Guard.boot() therefore puts a
recording subclass of NVDev where ops_nv.py looks the class up when it builds the interface
(`dev_impl_t=NVDev`, ops_nv.py:561, the name imported at ops_nv.py:15; the same in-process technique as
overrides.py, nothing of tinygrad changed on disk). Its __init__ hands the guard both objects before
tinygrad's runs, and the guard's references keep the server socket, and with it every mapping, open until the
quiesce has run. Tests pass fakes for both objects.

Signals: SIGTERM and SIGINT are held while the card opens (HeldSignals), so no Python handler runs in the
middle of one of tinygrad's requests to the TinyGPU server; a held signal acts once the open has returned or
failed (and the quiesce, if the boot failed, has run).

Not covered: a helper killed by SIGKILL, or stopped by the request deadline (faulthandler's _exit on its own C
thread, watchdog.arm), runs no Python, so it cannot quiesce. With the signed TinyGPU driver nothing covers
these ends; the driver-extension patch in out/tinygpu-quiesce-20261227/ (self-built drivers only) clears Bus
Master Enable from the kernel side when the helper's connection ends.
"""

import contextlib
import signal

from . import trace as T
from .access_guard import CardGone
from .pci_regs import PCI_COMMAND, PCI_COMMAND_MASTER, PCI_VENDOR_ID  # defined once, with the spec

# tinygrad 0.14.0's register definitions, the ones NV_FLCN.init_sw includes for GA10x and AD10x alike
# (ip.py:99 `include("dev_gsp", "ga102")`, ip.py:104 `include("dev_sec_pri", "ga102")`; there is no
# Ada-specific set): tinygrad/runtime/autogen/nv_regs/dev_gsp.py:4 `'NV_PGSP_FALCON_ENGINE': (0x0, 0x1103c0,
# {'reset': (0, 0)})` and dev_sec_pri.py:2 `'NV_PSEC_FALCON_ENGINE': (0x0, 0x008403c0, {'reset': (0, 0)})`.
# The falcons' bases match: ip.py:187 `self.falcon, self.sec2 = 0x00110000, 0x00840000`.
GSP_FALCON_ENGINE = 0x1103C0
SEC2_FALCON_ENGINE = 0x8403C0
ENGINE_RESET = 0x1  # the `reset` field, bit 0 (NV_P*_FALCON_ENGINE_RESET_TRUE)
# The only vendor ID that counts as the card answering before a BAR access: an allow-list, not "anything
# but all ones". 0x0001 is what a card still initializing after a reset answers with CRS Software Visibility
# on (the vendor half of a 32-bit 0xFFFF0001; read in the PCI Express Base Specification and Apple's
# IOPCIFamily, not measured on our cards); no BAR access is made to it, or to a card naming another vendor.
NVIDIA_VENDOR_ID = 0x10DE
CRS_VENDOR_ID = 0x0001
# What a person should do when neither safeguard ran (bus master not confirmed off, no falcon held). On an
# Intel Mac a register access to a missing card stopped the machine hard (hazards.md H5), so the Mac goes
# down first.
SWITCH_OFF = "switch the enclosure off (on an Intel Mac, shut the Mac down first)"
# A BAR0 read of 0xbadfxxxx is an answering card refusing the read (a PRI error code), not a missing card:
# only an all-ones config read says the card has left the bus.
PRI_ERROR_PREFIX = 0xBADF


def _words(e):
    """`Type: message` of an exception, for a log line."""
    return f"{type(e).__name__}: {e}"


def all_ones(value, size):
    """Whether a `size`-byte config read returned all ones (0xffff, 0xffffffff): the card has left the bus."""
    return int(value) == (1 << (8 * size)) - 1


def _pci_status(pci):
    """PCI Status (config 0x06, 2 bytes) as "0x....", for the trace; None when the read raises (with
    guard_card_access on it goes through the guard like any request)."""
    try:
        return f"{int(pci.read_config(0x06, 2)):#06x}"
    except Exception:  # noqa: BLE001 (the trace must not change the open or the unload)
        return None


def forget_tinygrad_device(name="NV"):
    """Takes tinygrad's device `name` out of the devices its exit handler finalizes (tinygrad/device.py:36
    adds it, :57 finalizes every one at exit). Does nothing when tinygrad was never imported or the device
    never opened (a failed open is not in the set)."""
    import sys

    mod = sys.modules.get("tinygrad.device")
    if mod is not None:
        mod.Device._opened_devices.discard(name)


# The close steps that failed during this process's unload, as one text each: overrides.py's falcon fini_hw
# records one when bus_master_off_at_exit cannot confirm bus mastering off at close (a card that has left
# the bus reads PCI_COMMAND 0xffff: overrides.bm_off_at_exit_fini). They are recorded, not raised, because
# the falcon's fini_hw is the last step of NVDev.fini (nvdev.py:89) and an exception there would also skip
# whatever tinygrad's device finalize does after it; finalize_devices clears the record when it starts and
# fails when one was recorded (the 2026-12-31 review, HIGH: the False of the close was dropped, so the
# helper exited 0 and emfdtd said the card closed).
CLOSE_FAILURES = []
# The helper's exit status when the card's close failed (its unload raised, a close step failed, or a resident
# power page's close was not confirmed): EX_OSERR (sysexits.h), not 0, so emfdtd (HelperProcess's destructor)
# prints no card-closed line. One definition: __main__.UNLOAD_FAILED_STATUS and power_page's exit backstop.
CLOSE_FAILED_STATUS = 71


def record_close_failure(text):
    """Records that a step of the card's close failed (`text` says which and why), for finalize_devices."""
    CLOSE_FAILURES.append(str(text))


def finalize_devices(say, hook=None, modules=None):
    """Gives the card back now, as tinygrad's atexit handler would (tinygrad/device.py:57: finalize() of every
    opened device, which for the TinyGPU device is the GSP unload and the falcons' fini_hw, with this helper's
    ordered close inside it: overrides.py's fini_hw paths), and takes each device out of
    Device._opened_devices so that handler does not repeat it. Called after serving, so the order inside the
    unload is tinygrad's own; what changes is only that a failure is seen: True when every finalize returned
    and no close step failed, False (and the error logged) when one raised or a close step recorded a failure
    (record_close_failure: bus mastering not confirmed off). `hook` (the test hook) may fail or crash the
    unload first; `modules` replaces sys.modules in tests. Nothing is finalized when tinygrad was never
    imported (the reference device)."""
    import sys

    del CLOSE_FAILURES[:]  # only this unload's close steps count
    ok = True
    try:
        if hook is not None:
            hook.at_unload()
    except Exception as e:  # noqa: BLE001 (the test hook's failure stands for the unload's)
        say(f"the card's unload failed ({type(e).__name__}: {e}): the card may not have been given back")
        ok = False
    mod = (modules if modules is not None else sys.modules).get("tinygrad.device")
    for name in list(mod.Device._opened_devices) if mod is not None else []:
        try:
            mod.Device[name].finalize()
        except Exception as e:  # noqa: BLE001 (a card gone mid-unload: tinygrad raises, e.g. an RPC timeout)
            say(f"the card's unload failed ({type(e).__name__}: {e}): the card may not have been given back")
            ok = False
        finally:
            mod.Device._opened_devices.discard(name)
    if CLOSE_FAILURES:
        say(f"the card's close failed ({'; '.join(CLOSE_FAILURES)}): the card may not have been given back")
        ok = False
    return ok


class Guard:
    """The seam between the helper and a card it may have to stop: holds the card's PCI device object and its
    NVDev once tinygrad has made them, and quiesces the card at most once."""

    def __init__(self, say=None, blackwell=False, forget=None):
        """`say(text)` logs one line (stderr in the helper); `blackwell` is True for a GB20x card (step 2 is
        then skipped; known from the PCI id before the card is opened: overrides.is_blackwell_pci); `forget()`
        takes the card out of tinygrad's exit teardown (default forget_tinygrad_device)."""
        self._say = say or (lambda text: None)
        self.blackwell = bool(blackwell)
        self._forget = forget or forget_tinygrad_device
        self.pci = None
        self.impl = None
        self.quiesced = False
        self.gone = None  # what showed the card has left the bus (a config read of all ones), once it has
        # what showed the card is not ready for a BAR access (a vendor ID neither all ones nor NVIDIA's)
        self.not_ready = None
        self.bm_off = False  # bus master written off and read back clear (step 1 confirmed)
        self.held = []  # the falcons step 2 held in reset (read back with the reset bit set)

    def bind(self, pci, impl=None):
        """Records the card's PCI device object (read_config, write_config_flush) and its NVDev (wreg, rreg),
        as soon as tinygrad has them; the references keep the card's connection open until the quiesce."""
        self.pci, self.impl = pci, impl

    def recording_class(self, base):
        """A subclass of tinygrad's NVDev `base` that binds itself and its PCI device to this guard before
        tinygrad's __init__ runs (so a boot that raises halfway is still reachable), and whose fini()
        (tinygrad's GSP unload at exit, through PCIIface.device_fini) does nothing once the card has been
        quiesced."""
        guard = self

        class GuardedNVDev(base):
            """tinygrad's NVDev, reachable by the helper's quiesce guard (quiesce.py)."""

            def __init__(self, pci_dev, *args, **kwargs):
                """Binds to the guard, then tinygrad's own __init__ (which boots the GSP and may raise)."""
                guard.bind(pci_dev, self)
                if T.active():  # the status the previous run left, before tinygrad's reset (nvdev.py:105-109)
                    T.phase("open_pci_status", pci_status=_pci_status(pci_dev))
                super().__init__(pci_dev, *args, **kwargs)

            def fini(self):
                """tinygrad's GSP unload, unless the card was quiesced (its GSP is then held in reset or cut
                off from the bus and would never answer)."""
                if guard.quiesced:
                    guard._say("quiesce: tinygrad's GSP unload at exit skipped (the card was quiesced)")
                    T.phase("unload_skipped")
                    return
                # synced before the unload, so a freeze in it falls after this line
                T.phase("unload_begin", pci_status=_pci_status(self.pci_dev) if T.active() else None)
                try:
                    super().fini()
                except Exception as e:
                    T.phase("unload_failed", error=f"{type(e).__name__}: {e}")
                    raise
                # with guard_card_access on, its counters now include the unload
                T.phase("unload_done", pci_status=_pci_status(self.pci_dev) if T.active() else None)

        return GuardedNVDev

    def boot(self, opener, why="the card's boot did not complete", ops_nv=None):
        """Returns opener() (tinygrad's `Device["NV"]`: the open and GSP boot, nothing after it), run while
        tinygrad's ops_nv module (`ops_nv`, imported when None) builds the card's NVDev through
        recording_class(). An Exception from it first quiesces the card (`why` names the failure in the log)
        and is then re-raised unchanged; what the caller does with the device afterwards is not watched (the
        module's docstring says why).

        A SystemExit or KeyboardInterrupt that still reaches the boot (HeldSignals holds SIGTERM and SIGINT
        during the helper's opens, so only a caller without it, or another handler, gets here) is re-raised
        without touching the card, and the log says so: a signal raises wherever the main thread is, which
        during a boot is almost always inside one of tinygrad's requests to the TinyGPU server
        (RemotePCIDevice._rpc, system.py:374-383: sendall, then the reply read; _bulk_write, :397, a sendall
        alone). Its reply may still be on the socket, so a config read would take it for PCI_COMMAND and write
        back a wrong value; or the request was only partly sent, so the server would read the quiesce's own
        request as the rest of it (for a BAR write: bytes written to the card). tinygrad raises its own errors
        between whole requests, so an Exception's quiesce finds the stream in step."""
        if ops_nv is None:
            from tinygrad.runtime import ops_nv
        original = ops_nv.NVDev
        ops_nv.NVDev = self.recording_class(original)
        try:
            return opener()
        except Exception:
            self.quiesce(why)
            raise
        except BaseException as e:
            self.skip(
                f"{type(e).__name__} interrupted the boot, possibly inside a request to the TinyGPU server"
            )
            raise
        finally:
            ops_nv.NVDev = original  # the device built keeps its class; later opens are tinygrad's own

    def quiesce(self, why):
        """Stops the card, once: bus master off, then (not on GB20x) the GSP and SEC2 falcons held in reset,
        then tinygrad's exit teardown skipped. Logs one line per step and why a step was skipped; never raises
        (the caller's own error is the one reported)."""
        try:
            self._quiesce(why)
        except Exception as e:  # noqa: BLE001 (a fault in the logging must not hide the caller's error)
            with contextlib.suppress(Exception):
                self._say(f"quiesce: stopped by {_words(e)}")

    def skip(self, why):
        """Logs that the card is not quiesced and why (`why`), when a card was reached; writes nothing and
        leaves tinygrad's exit teardown as it was. Never raises."""
        if self.pci is not None and not self.quiesced:
            with contextlib.suppress(Exception):
                self._say(f"quiesce: not attempted: {why}; its socket cannot be trusted (left to the dext)")

    def _quiesce(self, why):
        """quiesce()'s steps, each in its own try."""
        if self.quiesced:
            self._say("quiesce: already done")
            return
        self.quiesced = True  # first: a second call, even from inside a failing step, does nothing
        if self.pci is None:
            self._say(f"quiesce: skipped, no card was opened ({why})")
            return
        self._say(f"quiesce: {why}")
        self._bus_master_off()
        if self.gone is None and self.not_ready is None:
            self._hold_falcons()
        T.phase("quiesce_done", why=why, gone=self.gone, not_ready=self.not_ready)
        if self.gone is None and self.not_ready is not None:
            self._say(f"quiesce: the card is not ready ({self.not_ready}): no further register access")
        if self.gone is not None:
            self._say(
                f"quiesce: the card has left the bus ({self.gone}): no further access to it, no further "
                "config write or register access"
            )
        if not self.bm_off and len(self.held) < 2:  # decided once, whichever path got here
            if self.held:  # the other falcon may still reach host memory with bus mastering on
                self._say(f"quiesce: bus master not confirmed off and only {self.held[0]} held: {SWITCH_OFF}")
            else:
                self._say(
                    "quiesce: neither safeguard ran (bus master not confirmed off, no falcon held): "
                    + SWITCH_OFF
                )
        try:
            self._forget()
            self._say("quiesce: tinygrad's exit teardown of the card skipped")
        except Exception as e:  # noqa: BLE001 (best-effort, logged)
            self._say(f"quiesce: could not skip tinygrad's exit teardown ({_words(e)})")

    def _bus_master_off(self):
        """Step 1: PCI_COMMAND with Bus Master Enable cleared and every other bit kept, written and read back
        (write_config_flush). A card whose PCI_COMMAND reads all ones, before or after the write, has left the
        bus: that is recorded (self.gone) and nothing more is done to it (a write of all ones would turn every
        command bit on, and a BAR access to a missing card can stall or fault the host)."""
        try:
            cmd = int(self.pci.read_config(PCI_COMMAND, 2))
            if all_ones(cmd, 2):
                # never a write computed from an all-ones read (it would turn every command bit on), and no
                # register access after it; the vendor ID is read again only to say which case this is
                vendor = self._vendor_or_none()
                if vendor is not None and vendor == NVIDIA_VENDOR_ID:
                    self.not_ready = "PCI_COMMAND reads 0xffff while its vendor ID reads 0x10de (a misread)"
                    self._say(
                        "quiesce: bus master not changed: PCI_COMMAND reads 0xffff while its vendor ID reads "
                        "0x10de; no write and no register access"
                    )
                else:
                    seen = "unreadable" if vendor is None else f"{vendor:#06x}"
                    self.gone = f"PCI_COMMAND reads 0xffff (vendor ID {seen})"
                    self._say(
                        f"quiesce: bus master not changed: the card did not answer its config read (0xffff; "
                        f"vendor ID {seen})"
                    )
                return
            new = cmd & ~PCI_COMMAND_MASTER & 0xFFFF
            self.pci.write_config_flush(PCI_COMMAND, new, 2)
            back = int(self.pci.read_config(PCI_COMMAND, 2))  # logged, so a run on a card shows what stuck
            if all_ones(back, 2):
                self.gone = f"PCI_COMMAND reads back 0xffff after {new:#06x} was written"
                self._say(f"quiesce: PCI_COMMAND {cmd:#06x} -> {new:#06x} written, reads back 0xffff")
            elif back & PCI_COMMAND_MASTER:
                self._say(
                    f"quiesce: bus master still on after the write (PCI_COMMAND reads back {back:#06x})"
                )
            else:
                self.bm_off = True
                self._say(
                    f"quiesce: bus master off (PCI_COMMAND {cmd:#06x} -> {new:#06x}, reads back {back:#06x})"
                )
        except CardGone as e:  # guard_card_access had already seen the card leave: nothing was sent
            self.gone = str(e)
        except Exception as e:  # noqa: BLE001 (best-effort: the falcon resets still follow)
            self._say(f"quiesce: bus master could not be turned off ({_words(e)}); the falcon resets follow")

    def _card_answers(self, before):
        """A vendor-ID config read before a BAR0 access (`before` names it), logged with its value: True only
        for NVIDIA's 0x10de; False, with the card recorded as gone, for all ones; False, with it recorded
        as not ready, for anything else (0x0001: CRS) and for a read that raises: no ID seen means no BAR
        access (the server refusing a config read is not the card leaving the bus, so it is "not ready",
        not "gone"); CardGone (guard_card_access: the card has left, and nothing was sent) is "gone"."""
        try:
            vendor = int(self.pci.read_config(PCI_VENDOR_ID, 2))
        except CardGone as e:
            self.gone = str(e)
            return False
        except Exception as e:  # noqa: BLE001 (no ID seen: no BAR access; logged)
            self.not_ready = f"the vendor-ID read before {before} failed ({_words(e)})"
            return False
        vendor &= 0xFFFF
        self._say(f"quiesce: vendor ID {vendor:#06x} before {before}")
        if all_ones(vendor, 2):
            self.gone = f"its vendor ID reads 0xffff before {before}"
            return False
        if vendor != NVIDIA_VENDOR_ID:
            kind = "a card still initializing (CRS)" if vendor == CRS_VENDOR_ID else "not NVIDIA's 0x10de"
            self.not_ready = f"its vendor ID reads {vendor:#06x} before {before}: {kind}"
            return False
        return True

    def _vendor_or_none(self):
        """The vendor ID from a 2-byte config read (low 16 bits), or None when the read raises (logged, best
        effort). Used only to name a case in a message, never to decide a write."""
        try:
            return int(self.pci.read_config(PCI_VENDOR_ID, 2)) & 0xFFFF
        except Exception as e:  # noqa: BLE001 (best-effort, logged)
            self._say(f"quiesce: the vendor-ID read failed ({_words(e)})")
            return None

    def _hold_falcons(self):
        """Step 2: 1 written to the GSP's, then the SEC2's ENGINE register (each in its own try), each read
        back so the write has reached the card before the helper goes on (a BAR write through the TinyGPU
        server is not answered; a read is). Before each write and before each read-back the card's vendor ID
        is read (_card_answers): one that reads all ones stops the step with no further BAR access (a card
        that leaves during a write gets no read-back). A read-back of 0xbadfxxxx is the card
        refusing the read, not a missing card. Skipped on GB20x and when tinygrad never mapped BAR0."""
        if self.blackwell or getattr(self.impl, "fmc_boot", False):
            self._say(
                "quiesce: GSP and SEC2 not held in reset: a GB20x card boots through its FSP, and tinygrad "
                "0.14.0 never writes these registers on it, so the next open would not release them"
            )
            return
        if self.impl is None or getattr(self.impl, "mmio", None) is None:
            self._say("quiesce: GSP and SEC2 not held in reset: tinygrad never mapped the card's registers")
            return
        held, backs = self.held, []
        for name, addr in (("GSP", GSP_FALCON_ENGINE), ("SEC2", SEC2_FALCON_ENGINE)):
            if not self._card_answers(f"the {name} reset"):
                if held:
                    self._say(f"quiesce: only {held[0]} held in reset")
                return
            try:
                self.impl.wreg(addr, ENGINE_RESET)
                if not self._card_answers(f"the {name} reset's read-back"):  # left during the write
                    if held:
                        self._say(f"quiesce: only {held[0]} held in reset")
                    return
                back = int(self.impl.rreg(addr))
                if back == 0xFFFFFFFF:
                    self._say(
                        f"quiesce: {name} reset written, reads back 0xffffffff (the card may have left)"
                    )
                elif back >> 16 == PRI_ERROR_PREFIX:
                    self._say(
                        f"quiesce: {name} reset written, reads back {back:#x} (the card refused the read)"
                    )
                elif back & ENGINE_RESET:
                    held.append(name)
                    backs.append(f"{back:#x}")
                else:
                    self._say(f"quiesce: {name} reset written, reads back {back:#x}")
            except CardGone as e:  # guard_card_access saw the card leave: stop, nothing more is sent
                self.gone = str(e)
                return
            except Exception as e:  # noqa: BLE001 (best-effort: the next falcon still follows)
                self._say(f"quiesce: {name} could not be held in reset ({_words(e)})")
        if held == ["GSP", "SEC2"]:
            self._say(
                f"quiesce: GSP and SEC2 held in reset ({GSP_FALCON_ENGINE:#x} reads back {backs[0]}, "
                f"{SEC2_FALCON_ENGINE:#x} reads back {backs[1]})"
            )
        elif held:
            self._say(f"quiesce: only {held[0]} held in reset")


def _stderr_line(text):
    """One `tinygpu_helper: ...` line on stderr, written with os.write (safe inside a signal handler); a
    closed stderr is ignored."""
    import os

    with contextlib.suppress(OSError):
        os.write(2, f"tinygpu_helper: {text}\n".encode())


def _abort_now(signum):
    """A second signal while the open is held: the signal's default action at once (the process ends; the card
    is left as it is, with no quiesce and no tinygrad teardown)."""
    signal.signal(signum, signal.SIG_DFL)
    signal.raise_signal(signum)


class HeldSignals:
    """`with HeldSignals():` around opening a card: the first SIGTERM or SIGINT is recorded instead of acted
    on, so no Python handler (the helper's SIGTERM handler raises SystemExit, Ctrl-C raises KeyboardInterrupt)
    runs in the middle of one of tinygrad's requests to the TinyGPU server, and one line (WAITING) says so on
    stderr. A second SIGTERM or SIGINT before the open ends aborts at once (`abort(signum)`, default: the
    signal's default action), so a stuck open never needs kill -9. On leaving, the previous handlers come back
    and the held signal is raised again, so it acts then (after the quiesce of a boot that did not complete,
    which runs inside the block). Python handlers are swapped rather than the signals blocked: Python runs
    every handler in the main thread whichever thread the kernel picks, and a blocked mask covers one thread
    only. Main thread only (signal.signal's rule). How long the open can take: docs/tinygpu.md, "The
    quiesce"."""

    SIGNALS = (signal.SIGTERM, signal.SIGINT)
    WAITING = (
        "waiting for the card open to finish so the card can be stopped safely; "
        "press Ctrl-C again to abort now (the card is then left as it is)"
    )

    def __init__(self, say=None, abort=None):
        """`say(text)` prints the WAITING line (default: stderr, signal-safe); `abort(signum)` ends the
        process on a second signal (default _abort_now; tests pass their own)."""
        self._say = say or _stderr_line
        self._abort = abort or _abort_now
        self.pending = []
        self.aborted = False

    def __enter__(self):
        """Installs the recording handler for each signal; returns self (`pending`: the signal held)."""
        self.pending = []
        self.aborted = False
        self._previous = {}
        for sig in self.SIGNALS:
            self._previous[sig] = signal.signal(sig, self._record)
        return self

    def _record(self, signum, frame):
        """The handler while held: the first signal is noted, WAITING printed, and the interrupted call goes
        on; a second one aborts."""
        if self.pending:
            self.aborted = True
            self._abort(signum)
            return
        self.pending.append(signum)
        self._say(self.WAITING)

    def __exit__(self, kind, value, traceback):
        """Restores the previous handlers (SIG_DFL where Python had none), then raises the held signal again:
        the restored handler acts now (SystemExit or KeyboardInterrupt from here, replacing an exception the
        block may have raised, which stays as its __context__). Returns False: the block's own exception, if
        no signal was held, propagates. After an abort (which ends the process, so this runs only when a
        test's abort returns) nothing is raised again."""
        for sig, handler in self._previous.items():
            signal.signal(sig, signal.SIG_DFL if handler is None else handler)
        for sig in [] if self.aborted else self.pending:
            signal.raise_signal(sig)
        return False


# The forced boot failure (a test hook, EMFDTD_TINYGPU_TEST_HOOK=fail:BOOT with EMFDTD_TINYGPU_TESTING=1), so
# the quiesce can be run once on a real card on purpose.
FORCED = "FORCED by the test hook EMFDTD_TINYGPU_TEST_HOOK=fail:BOOT (not a card fault)"


def force_boot_failure(say, ip=None, environ=None):
    """Makes this process's next GSP boot fail after the booter has run, inside the guarded open, the way
    out/tinygpu-intel-research-20261227/diag/gsp_boot_diag.py's status-queue timeout did: tinygrad 0.14.0's
    NV_GSP.init_hw builds the status queue as NVRpcQueue(self, stat_q_view, cmd_q_view) (ip.py:511) after
    NV_FLCN.init_hw has run the booter (nvdev.py:86), and NVRpcQueue.__init__ (ip.py:20-22) first waits for
    the GSP to initialize that queue; the replacement raises TimeoutError there at once, for the status queue
    only (the command queue, ip.py:387, has no completion view). In process only, nothing on disk changes.
    `ip` is tinygrad's runtime/support/nv/ip module (imported when None). Raises RuntimeError unless
    EMFDTD_TINYGPU_TESTING=1 is in `environ` (default os.environ), so it cannot be armed by a stray
    variable."""
    import os

    env = os.environ if environ is None else environ
    if env.get("EMFDTD_TINYGPU_TESTING") != "1":
        raise RuntimeError("the fail:BOOT test hook needs EMFDTD_TINYGPU_TESTING=1")
    if ip is None:
        from tinygrad.runtime.support.nv import ip
    original = ip.NVRpcQueue.__init__

    def forced(self, gsp, view, completion_q_view=None):
        """tinygrad's NVRpcQueue.__init__, except that the status queue's wait fails at once."""
        if completion_q_view is not None:
            say(f"test hook: the GSP boot fails here on purpose, after the booter ran: {FORCED}")
            raise TimeoutError(f"RPC queue not initialized: {FORCED}")
        original(self, gsp, view, completion_q_view)

    ip.NVRpcQueue.__init__ = forced
    say(f"test hook armed: this process's GSP boot will fail at the status queue wait; {FORCED}")
