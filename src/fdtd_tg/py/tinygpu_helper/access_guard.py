"""guard_card_access: no request reaches a card once it has left the bus (opt-in, per card; overrides.py).

Why: on an Intel Mac the card appeared to drop off the bus soon after the GSP started, and the CPU's next
access to the missing device froze the Mac (docs/trust.md, the Intel row; inferred, not proven). The quiesce
already stops touching such a card, but only after a failed boot; during the boot, a run and the unload
tinygrad 0.14.0 keeps sending requests. A review on that Mac let a stand-in card leave at each of 29 requests
of an open: in 20 of them requests went on to the missing card.

What: tinygrad 0.14.0's RemotePCIDevice (system.py:332-412; TinyGPU's APLRemotePCIDevice inherits these
methods unchanged) has five methods that reach the card: read_config, write_config, reset, _bulk_read and
_bulk_write (BAR registers for RemoteCmd.MMIO_READ and MMIO_WRITE; host memory for the SYSMEM commands, which
TinyGPU maps directly and never sends). Each is wrapped, in this process only:
- before each BAR request, one config read of the vendor ID (the check, counted);
- a config read of two bytes or more that returns all ones, or a vendor ID of all ones, marks the card GONE:
  logged once, and from then on every one of them raises CardGone without being sent;
- a 4-byte BAR read of all ones is confirmed with one vendor-ID read (counted): a register may really read all
  ones on an answering card;
- a BAR value of 0xbadfxxxx is an answering card refusing the read (a PRI error code): passed on, not GONE.
The other server requests (alloc_sysmem, bar_info, resize_bar: host memory and BAR addresses, not card
registers) get no check but are refused once the card is GONE too, so nothing at all reaches the server for
the card after that. A request the card left on, and a config write, a reset, a BAR write or a BAR read longer
than 4 bytes (the VBIOS read) to a card that has just left are sent: nothing says it has left until something
is read. On a stand-in card leaving at each request of an open and unload, at most 3 requests reached it after
it left and before the guard marked it GONE (the request it left on, a host-memory write, then the check that
saw it).

Cost: one extra config round trip per BAR request; the counters (stats()) and the line logged at exit let it
be measured. Only installed when the switch is on.
"""

import atexit

from .pci_regs import CONFIG_ABSENT, PCI_VENDOR_ID  # defined once, with the spec

GUARDED = ("read_config", "write_config", "reset", "_bulk_read", "_bulk_write")
# The other server requests of RemotePCIDevice (system.py:399-412) and APLRemotePCIDevice (:439-445): mapping
# host memory and asking for BAR addresses, not card registers, so no check is added; refused once gone.
REFUSE_ONLY = ("alloc_sysmem", "bar_info", "resize_bar")
ALL_ONES_32 = b"\xff\xff\xff\xff"
CURRENT = None  # the guard installed in this process (one card per helper), for its counters


class CardGone(RuntimeError):
    """A request that was not sent because the card has left the bus (guard_card_access)."""

    card_gone = True


class AccessGuard:
    """The guard's state and counters: `gone` (what showed the card left, or None), `requests` (requests it
    passed to the card), `checks` (vendor-ID reads it added, `confirms` of them after a BAR read of all ones),
    `refused` (requests raised unsent once the card was gone)."""

    def __init__(self, bar_cmds, say=None):
        """`bar_cmds`: the RemoteCmd values of BAR requests (MMIO_READ, MMIO_WRITE); `say(text)` logs."""
        self.bar_cmds = frozenset(int(c) for c in bar_cmds)
        self.say = say or (lambda text: None)
        self.gone = None
        self.requests = self.checks = self.confirms = self.refused = 0

    def stats(self):
        """The counters as a dict (gone: bool)."""
        return {
            "requests": self.requests,
            "checks": self.checks,
            "confirms": self.confirms,
            "refused": self.refused,
            "gone": self.gone is not None,
        }

    def summary(self):
        """One log line with the counters."""
        return (
            f"guard_card_access: {self.requests} requests passed, {self.checks} vendor-ID checks added "
            f"({self.confirms} confirming a BAR read of all ones), {self.refused} refused unsent; card gone: "
            + (self.gone or "no")
        )

    def _refuse_if_gone(self, what):
        """Raises CardGone (counted) when the card is gone; `what` names the request."""
        if self.gone is not None:
            self.refused += 1
            raise CardGone(f"guard_card_access: {what} not sent: the card has left the bus ({self.gone})")

    def _mark(self, why):
        """Records that the card has left the bus, logged once."""
        if self.gone is None:
            self.gone = why
            self.say(
                f"guard_card_access: the card has left the bus ({why}): no further request is sent to it"
            )

    def _vendor_answers(self, read_config, dev, before):
        """The check: one vendor-ID config read through tinygrad's own `read_config`; False (and the card
        marked gone) when it reads all ones."""
        self.checks += 1
        if int(read_config(dev, PCI_VENDOR_ID, 2)) == CONFIG_ABSENT:
            self._mark(f"its vendor ID reads 0xffff {before}")
            return False
        return True

    def wrap(self, cls):
        """Replaces the five methods of `cls` (tinygrad's RemotePCIDevice) with guarded ones. tinygrad's own
        are kept on the class (`_emfdtd_unguarded`), so a second install wraps them, not the first guard's."""
        orig = cls.__dict__.get("_emfdtd_unguarded") or {n: getattr(cls, n) for n in GUARDED}
        cls._emfdtd_unguarded = orig
        guard = self

        def read_config(dev, offset, size):
            """A config read; all ones (two bytes or more) marks the card gone and is passed on."""
            guard._refuse_if_gone(f"config read of {offset:#x}")
            guard.requests += 1
            value = orig["read_config"](dev, offset, size)
            if size >= 2 and int(value) == (1 << (8 * size)) - 1:
                guard._mark(f"a config read of {offset:#x} returns all ones")
            return value

        def write_config(dev, offset, value, size):
            """A config write, unless the card is gone."""
            guard._refuse_if_gone(f"config write of {offset:#x}")
            guard.requests += 1
            return orig["write_config"](dev, offset, value, size)

        def reset(dev):
            """The server's reset of the card, unless the card is gone."""
            guard._refuse_if_gone("reset")
            guard.requests += 1
            return orig["reset"](dev)

        def _bulk_read(dev, cmd, idx, offset, size):
            """A read; for a BAR, the vendor ID first, and a 4-byte all-ones value confirmed."""
            what = f"read of {size} bytes at {offset:#x} (BAR {idx})"
            guard._refuse_if_gone(what)
            bar = int(cmd) in guard.bar_cmds
            if bar and not guard._vendor_answers(orig["read_config"], dev, f"before a {what}"):
                guard._refuse_if_gone(what)
            guard.requests += 1
            data = orig["_bulk_read"](dev, cmd, idx, offset, size)
            if bar and size == 4 and bytes(data) == ALL_ONES_32:
                guard.confirms += 1
                if not guard._vendor_answers(orig["read_config"], dev, f"after a {what} gave 0xffffffff"):
                    guard._refuse_if_gone(what)
            return data

        def _bulk_write(dev, cmd, idx, offset, data):
            """A write; for a BAR, the vendor ID first."""
            what = f"write of {len(data)} bytes at {offset:#x} (BAR {idx})"
            guard._refuse_if_gone(what)
            if int(cmd) in guard.bar_cmds and not guard._vendor_answers(
                orig["read_config"], dev, f"before a {what}"
            ):
                guard._refuse_if_gone(what)
            guard.requests += 1
            return orig["_bulk_write"](dev, cmd, idx, offset, data)

        for fn in (read_config, write_config, reset, _bulk_read, _bulk_write):
            fn.emfdtd_guard = True
            setattr(cls, fn.__name__, fn)

    def wrap_refuse_only(self, cls):
        """Makes the server requests of `cls` that are not card registers (REFUSE_ONLY: alloc_sysmem, which
        PCIIface.alloc calls during a run, system.py:273; bar_info, cached, which the GSP's system info reads,
        ip.py:605; resize_bar) raise CardGone unsent once the card is gone; before that they pass unchecked
        and uncounted. Only the methods `cls` defines itself (APLRemotePCIDevice has its own alloc_sysmem), so
        each is wrapped once; tinygrad's own are kept on the class (`_emfdtd_unguarded_ro`)."""
        orig = cls.__dict__.get("_emfdtd_unguarded_ro") or {
            n: cls.__dict__[n] for n in REFUSE_ONLY if n in cls.__dict__
        }
        cls._emfdtd_unguarded_ro = orig
        guard = self

        def refusing(name, fn):
            """`fn` (tinygrad's method `name`), refused once the card is gone."""

            def method(dev, *args, **kwargs):
                """tinygrad's request, unless the card is gone."""
                guard._refuse_if_gone(name)
                return fn(dev, *args, **kwargs)

            method.emfdtd_guard = True
            method.__name__ = name
            return method

        for name, fn in orig.items():
            setattr(cls, name, refusing(name, fn))


def install(system, say=None, at_exit=True):
    """Wraps `system.RemotePCIDevice` (tinygrad 0.14.0's system module; overrides.install checks its file's
    hash first) with a new AccessGuard and returns it (also as CURRENT): the five card requests (GUARDED) on
    RemotePCIDevice, and the server requests that are not card registers (REFUSE_ONLY) on it and on
    APLRemotePCIDevice when that class is there. With `at_exit`, its counters are logged when the process
    exits. Since 2026-12-30 a serving helper gives the card back before its exit (__main__.finalize_devices),
    so that line comes after the unload and counts its requests; before, tinygrad's own atexit teardown ran
    after it (atexit runs callbacks last-registered first; read in tinygrad 0.14.0)."""
    global CURRENT
    cmd = system.RemoteCmd
    guard = AccessGuard((cmd.MMIO_READ, cmd.MMIO_WRITE), say=say)
    guard.wrap(system.RemotePCIDevice)
    for cls in (system.RemotePCIDevice, getattr(system, "APLRemotePCIDevice", None)):
        if cls is not None:
            guard.wrap_refuse_only(cls)
    CURRENT = guard
    if at_exit and say is not None:
        atexit.register(lambda: say(guard.summary()))
    return guard
