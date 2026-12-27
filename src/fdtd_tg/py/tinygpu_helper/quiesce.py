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

# tinygrad 0.14.0, tinygrad/runtime/autogen/pci.py:13 and :16 (Linux's pci_regs.h values).
PCI_COMMAND = 0x04
PCI_COMMAND_MASTER = 0x4
# tinygrad 0.14.0's register definitions, the ones NV_FLCN.init_sw includes for GA10x and AD10x alike
# (ip.py:99 `include("dev_gsp", "ga102")`, ip.py:104 `include("dev_sec_pri", "ga102")`; there is no
# Ada-specific set): tinygrad/runtime/autogen/nv_regs/dev_gsp.py:4 `'NV_PGSP_FALCON_ENGINE': (0x0, 0x1103c0,
# {'reset': (0, 0)})` and dev_sec_pri.py:2 `'NV_PSEC_FALCON_ENGINE': (0x0, 0x008403c0, {'reset': (0, 0)})`.
# The falcons' bases match: ip.py:187 `self.falcon, self.sec2 = 0x00110000, 0x00840000`.
GSP_FALCON_ENGINE = 0x1103C0
SEC2_FALCON_ENGINE = 0x8403C0
ENGINE_RESET = 0x1  # the `reset` field, bit 0 (NV_P*_FALCON_ENGINE_RESET_TRUE)
CONFIG_ABSENT = 0xFFFF  # what a config read returns from a card that has left the bus


def _words(e):
    """`Type: message` of an exception, for a log line."""
    return f"{type(e).__name__}: {e}"


def forget_tinygrad_device(name="NV"):
    """Takes tinygrad's device `name` out of the devices its exit handler finalizes (tinygrad/device.py:36
    adds it, :57 finalizes every one at exit). Does nothing when tinygrad was never imported or the device
    never opened (a failed open is not in the set)."""
    import sys

    mod = sys.modules.get("tinygrad.device")
    if mod is not None:
        mod.Device._opened_devices.discard(name)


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
                super().__init__(pci_dev, *args, **kwargs)

            def fini(self):
                """tinygrad's GSP unload, unless the card was quiesced (its GSP is then held in reset or cut
                off from the bus and would never answer)."""
                if guard.quiesced:
                    guard._say("quiesce: tinygrad's GSP unload at exit skipped (the card was quiesced)")
                    return
                super().fini()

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
        self._hold_falcons()
        try:
            self._forget()
            self._say("quiesce: tinygrad's exit teardown of the card skipped")
        except Exception as e:  # noqa: BLE001 (best-effort, logged)
            self._say(f"quiesce: could not skip tinygrad's exit teardown ({_words(e)})")

    def _bus_master_off(self):
        """Step 1: PCI_COMMAND with Bus Master Enable cleared and every other bit kept, written and read back
        (write_config_flush). A card that reads all ones has left the bus; it is not written (all ones would
        turn every command bit on)."""
        try:
            cmd = int(self.pci.read_config(PCI_COMMAND, 2))
            if cmd == CONFIG_ABSENT:
                self._say("quiesce: bus master not changed: the card did not answer its config read (0xffff)")
                return
            new = cmd & ~PCI_COMMAND_MASTER & 0xFFFF
            self.pci.write_config_flush(PCI_COMMAND, new, 2)
            self._say(f"quiesce: bus master off (PCI_COMMAND {cmd:#06x} -> {new:#06x})")
        except Exception as e:  # noqa: BLE001 (best-effort: the falcon resets still follow)
            self._say(f"quiesce: bus master could not be turned off ({_words(e)}); the falcon resets follow")

    def _hold_falcons(self):
        """Step 2: 1 written to the GSP's, then the SEC2's ENGINE register (each in its own try), each read
        back so the write has reached the card before the helper goes on (a BAR write through the TinyGPU
        server is not answered; a read is). Skipped on GB20x and when tinygrad never mapped BAR0."""
        if self.blackwell or getattr(self.impl, "fmc_boot", False):
            self._say(
                "quiesce: GSP and SEC2 not held in reset: a GB20x card boots through its FSP, and tinygrad "
                "0.14.0 never writes these registers on it, so the next open would not release them"
            )
            return
        if self.impl is None or getattr(self.impl, "mmio", None) is None:
            self._say("quiesce: GSP and SEC2 not held in reset: tinygrad never mapped the card's registers")
            return
        held = []
        for name, addr in (("GSP", GSP_FALCON_ENGINE), ("SEC2", SEC2_FALCON_ENGINE)):
            try:
                self.impl.wreg(addr, ENGINE_RESET)
                back = int(self.impl.rreg(addr))
                if back & ENGINE_RESET:
                    held.append(name)
                else:
                    self._say(f"quiesce: {name} reset written, reads back {back:#x}")
            except Exception as e:  # noqa: BLE001 (best-effort: the next falcon still follows)
                self._say(f"quiesce: {name} could not be held in reset ({_words(e)})")
        if held == ["GSP", "SEC2"]:
            self._say("quiesce: GSP and SEC2 held in reset")
        elif held:
            self._say(f"quiesce: only {held[0]} held in reset")


class HeldSignals:
    """`with HeldSignals():` around opening a card: SIGTERM and SIGINT are recorded instead of acted on, so no
    Python handler (the helper's SIGTERM handler raises SystemExit, Ctrl-C raises KeyboardInterrupt) runs in
    the middle of one of tinygrad's requests to the TinyGPU server; on leaving, the previous handlers come
    back and each held signal is raised again, once, so it acts then (after the quiesce of a boot that did not
    complete, which runs inside the block). Python handlers are swapped rather than the signals blocked:
    Python runs every handler in the main thread whichever thread the kernel picks, and a blocked mask covers
    one thread only. Main thread only (signal.signal's rule). Bounded by the open itself: docs/tinygpu.md,
    "The quiesce"."""

    SIGNALS = (signal.SIGTERM, signal.SIGINT)

    def __enter__(self):
        """Installs the recording handler for each signal; returns self (`pending`: the signals held)."""
        self.pending = []
        self._previous = {}
        for sig in self.SIGNALS:
            self._previous[sig] = signal.signal(sig, self._record)
        return self

    def _record(self, signum, frame):
        """The handler while held: notes the signal (once) and returns, so the interrupted call goes on."""
        if signum not in self.pending:
            self.pending.append(signum)

    def __exit__(self, kind, value, traceback):
        """Restores the previous handlers (SIG_DFL where Python had none), then raises each held signal again:
        the restored handler acts now (SystemExit or KeyboardInterrupt from here, replacing an exception the
        block may have raised, which stays as its __context__). Returns False: the block's own exception, if
        no signal was held, propagates."""
        for sig, handler in self._previous.items():
            signal.signal(sig, signal.SIG_DFL if handler is None else handler)
        for sig in self.pending:
            signal.raise_signal(sig)
        return False
