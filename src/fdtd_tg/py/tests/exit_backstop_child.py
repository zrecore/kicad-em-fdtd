"""A helper process that leaves through atexit with a power page on a resident GSP, for power_page.feature's
exit backstop scenarios (test_power_page.py runs it with `python -I`). No card is opened: the card is
fake_pci_card's stand-in and "tinygrad" is an atexit unload registered as tinygrad's would be, after
power_page was imported (tinygrad's device module is imported lazily, devices.py).

Usage: exit_backstop_child.py PACKAGE_DIR CASE UNLOAD
  CASE    failed-open: the page's start fails on the resident GSP and the open fails (main's `return 1`);
          sigterm-held: the page was started and stopped, then a SIGTERM held during the close steps acts
          (SystemExit 143) before the helper's own close
  UNLOAD  raises: tinygrad's unload raises before the falcon's fini_hw (bus mastering stays on);
          bus-master-off: it reaches fini_hw, whose bus_master_off_at_exit close turns bus mastering off
With EMFDTD_TINYGPU_TRACE set the helper's trace starts before tinygrad's unload is registered, as in the
helper.
"""

import pathlib
import sys

POLL_CONTROL = 0x20800AFF  # NV2080_CTRL_CMD_INTERNAL_USER_SHARED_DATA_SET_DATA_POLL (ctrl2080internal.h)


def main(package, case, unload):
    """Builds the scenario's process state, then leaves by its CASE's exit (atexit runs afterwards)."""
    sys.path.insert(0, package)
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
    import atexit
    import types

    from tinygpu_helper import overrides as O
    from tinygpu_helper import power_page as PP
    from tinygpu_helper import trace as T

    import fake_pci_card as F

    pci = F.ConfigSpace()
    T.start(mode="serve")  # with EMFDTD_TINYGPU_TRACE set, as __main__.start_trace does before the open

    def tinygrad_unload():
        """tinygrad's atexit unload of the opened card, as UNLOAD says."""
        if unload == "raises":
            raise RuntimeError("RPC call 76 timed out")
        O.bm_off_at_exit_fini(F.nvdev(pci), lambda text: print(text, file=sys.stderr))

    atexit.register(tinygrad_unload)  # after power_page's import, as tinygrad's device module registers it

    page_bytes = bytearray(PP.PAGE_BYTES)
    dev = types.SimpleNamespace(
        subdevice=1,
        iface=types.SimpleNamespace(
            dev_impl=types.SimpleNamespace(
                pci_dev=types.SimpleNamespace(alloc_sysmem=lambda size: (page_bytes, [0x123456789000]))
            )
        ),
    )

    def send(cmd, params, timeout_ms):
        """The GSP's status path: every control accepted, but the poll control fails for a failed open."""
        if case == "failed-open" and cmd == POLL_CONTROL:
            raise RuntimeError("RPC call 76 failed with result 0x1")
        return 0, params, cmd, len(params)

    page = PP.PowerPage(dev, resident=True, send=send, control_timeout_s=10.0)
    if case == "failed-open":
        try:
            page.start()
        except RuntimeError as e:
            print("tinygpu_helper: " + page.abandon_failed_start(e), file=sys.stderr)
        return 1
    page.start()
    page.polling = False  # as a stop that was confirmed leaves it (the stop's checks are other scenarios')
    raise SystemExit(143)


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:4]))
