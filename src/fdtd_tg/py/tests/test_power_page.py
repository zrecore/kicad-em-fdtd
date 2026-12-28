"""Step definitions for features/power_page.feature (tinygpu_helper/power_page.py). A fake card hands out one
4 KiB page (a bytearray behind tinygrad's MMIOInterface slicing) at a chosen bus address and records every
control sent to its subdevice; "the GSP" is the scenario writing sections into the page the way cl00de.h lays
them out, with a polled timestamp that advances at each write."""

import ctypes
import struct
import types

import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from tinygpu_helper import power_page as PP
from tinygpu_helper import trace as T

scenarios("features/power_page.feature")

LINK, POLL = 0x20800AFE, 0x20800AFF


class FakeView:
    """tinygrad's sysmem view as the helper uses it: view[a:b] reads bytes, view[a:b] = data writes. Records
    whether the page was all zeros when the first control came (`zero_at_first_control`)."""

    def __init__(self, fill=0xAB):
        """A page full of `fill` (TinyGPU's mapping starts with its own addresses)."""
        self.buf = bytearray([fill]) * PP.PAGE_BYTES

    def __getitem__(self, key):
        """The bytes of a slice."""
        return bytes(self.buf[key])

    def __setitem__(self, key, value):
        """Writes a slice."""
        self.buf[key] = value


class FakeCard:
    """tinygrad's NVDevice as PowerPage uses it: iface.rm_control on a subdevice, and the page from
    iface.dev_impl.pci_dev.alloc_sysmem. `controls` lists (cmd, params as a dict) in order; `fail_cmd` makes
    that control raise `fail_text`."""

    SUBDEVICE = 0xCAFE0002

    def __init__(self, addr):
        """A card whose page sits at bus address `addr`."""
        self.view, self.addr, self.controls = FakeView(), addr, []
        self.zero_at_first_control = None
        self.fail_cmd = self.fail_text = None
        # the firmware's state as the controls leave it: linked page, poll mask; `ignores_stop` keeps both as
        # they were when polling started (a firmware that goes on writing)
        self.linked, self.mask, self.ignores_stop = False, 0, False
        self.clears_on_unlink = False  # zero the watched timestamps a moment after an unlink (as on the M1)
        self.pending_clear = False
        self.subdevice = self.SUBDEVICE
        pci = types.SimpleNamespace(alloc_sysmem=lambda size: (self.view, [self.addr]))
        self.iface = types.SimpleNamespace(
            rm_control=self._rm_control, dev_impl=types.SimpleNamespace(pci_dev=pci)
        )

    def _rm_control(self, obj, cmd, params=None, **kwargs):
        """Records the control (on the subdevice only), then raises if told to."""
        assert obj == self.SUBDEVICE
        if self.zero_at_first_control is None:
            self.zero_at_first_control = not any(self.view.buf)
        fields = {name: getattr(params, name) for name, _ in params._fields_}
        self.controls.append((cmd, fields))
        if cmd == self.fail_cmd:
            raise RuntimeError(self.fail_text)
        stopping = (cmd == LINK and not fields["physAddr"]) or (cmd == POLL and not fields["polledDataMask"])
        if not (stopping and self.ignores_stop):
            if cmd == LINK:
                self.linked = bool(fields["physAddr"])
                self.pending_clear = self.clears_on_unlink and not self.linked
            elif cmd == POLL:
                self.mask = fields["polledDataMask"]
        return params


class Gsp:
    """Writes sections into the fake page as the firmware would: a polled timestamp (it advances at each
    write), then the data."""

    def __init__(self, view):
        """Writes into `view`."""
        self.view, self.stamp = view, 1000

    def write(self, avg_mw, inst_mw, temp, pstate, reasons):
        """Every section the helper reads, with a new timestamp."""
        self.stamp += 1
        for name, values in (
            ("avg_power", (avg_mw, 0, 0)),
            ("inst_power", (inst_mw, 0, 0)),
            ("temperature_gpu", (temp,)),
            ("pstate", (pstate,)),
            ("clk_throttle", (reasons,)),
        ):
            off, fmt = PP.SECTIONS[name]
            self.view[off : off + 8] = struct.pack("<Q", self.stamp)
            data = struct.pack(fmt, *values)
            self.view[off + 8 : off + 8 + len(data)] = data


@pytest.fixture
def st():
    """The scenario's state: the card, the page, the log, the sleeps."""
    s = {"log": [], "sleeps": []}
    yield s
    T.stop()


def _page(st):
    """A PowerPage on the state's card, logging into the state; its sleep records the wait and lets the fake
    firmware write once meanwhile when it would (the page linked, polling on, and the firmware not silent)."""

    def sleep(seconds):
        """Records the wait; the firmware writes meanwhile if it would."""
        st["sleeps"].append(seconds)
        card = st["card"]
        if card.pending_clear:  # the firmware clears the page shortly after the unlink returned
            card.pending_clear = False
            for name in PP.WATCHED:
                off = PP.SECTIONS[name][0]
                card.view[off : off + 8] = bytes(8)
        if st.get("firmware_writes") and card.linked and card.mask:
            st["gsp"].write(50000, 60000, 15000, 1, 0)

    return PP.PowerPage(
        st["card"], say=st["log"].append, keep=lambda view: None, sleep=sleep, clock=lambda: 0.0
    )


def _logged(st, text):
    """Whether a log line contains `text`."""
    return any(text in line for line in st["log"])


def _describe_controls(controls):
    """("link 0x...", "poll mask 0x.. every N ms") strings for the controls."""
    out = []
    for cmd, f in controls:
        if cmd == LINK:
            out.append(f"link {f['physAddr']:#x}")
        elif cmd == POLL:
            mask = f["polledDataMask"]
            out.append(f"poll mask {mask:#x} every {f['pollFrequencyMs']} ms" if mask else "poll mask 0")
        else:
            out.append(f"{cmd:#x}")
    return out


# ---- givens --------------------------------------------------------------------------------
@given(parsers.parse("a fake card whose page is at bus address {addr} and starts full of other bytes"))
def _g_card(st, addr):
    """A card whose page is at `addr`, full of 0xab."""
    st["card"] = FakeCard(int(addr, 16))
    st["page"] = _page(st)


@given(parsers.re(r"a started page on a fake card(?P<rest>.*)$"))
def _g_started(st, rest):
    """A started page at 0x123456789000. " whose GSP is writing": the fake firmware writes during each wait
    while linked and polling; " whose GSP keeps writing": it also ignores the stop controls; " whose GSP never
    writes" (or nothing said): it never writes by itself (the scenario may write)."""
    st["card"] = FakeCard(0x123456789000)
    st["card"].ignores_stop = "keeps writing" in rest
    st["card"].clears_on_unlink = "clears the page" in rest
    st["firmware_writes"] = "is writing" in rest or "keeps writing" in rest
    st["gsp"] = Gsp(st["card"].view)
    st["page"] = _page(st)
    st["page"].start()
    st["start_controls"] = len(st["card"].controls)


@given(
    parsers.parse(
        "the GSP has written average power {avg:d} mW, instant power {inst:d} mW, temperature {temp:d}, "
        "P-state {pstate} and clock reasons {reasons}"
    )
)
@when(
    parsers.parse(
        "the GSP has written average power {avg:d} mW, instant power {inst:d} mW, temperature {temp:d}, "
        "P-state {pstate} and clock reasons {reasons}"
    )
)
def _g_written(st, avg, inst, temp, pstate, reasons):
    """One write of every section."""
    st["gsp"].write(avg, inst, temp, int(pstate, 16), int(reasons, 16))


@given(parsers.parse("the temperature section's timestamp reads {stamp}"))
def _g_stamp(st, stamp):
    """Overwrites the temperature section's timestamp."""
    off = PP.SECTIONS["temperature_gpu"][0]
    st["card"].view[off : off + 8] = struct.pack("<Q", int(stamp, 16))


@given(parsers.parse('the card fails the poll control with "{text}"'))
def _g_fail_poll(st, text):
    """The poll control raises `text` from now on."""
    st["card"].fail_cmd, st["card"].fail_text = POLL, text


# ---- whens ---------------------------------------------------------------------------------
@when("the page is started")
def _w_start(st):
    """start(); keeps what it raised."""
    try:
        st["page"].start()
    except Exception as e:  # noqa: BLE001 (the scenario looks at it)
        st["raised"] = e


@when("the page is sampled")
def _w_sample(st):
    """poll() (always logs: the fake clock stands still, the first poll logs)."""
    st["sample"] = st["page"].poll()


@when(parsers.re(r"the page is stopped(?P<how>( in the order unlink-first| without confirming)?)$"))
def _w_stop(st, how):
    """stop() in the normal order, the rehearsal's, or without the confirming wait."""
    if "unlink-first" in how:
        st["stopped"] = st["page"].stop(order="unlink-first")
    elif "without" in how:
        st["stopped"] = st["page"].stop(confirm=False)
    else:
        st["stopped"] = st["page"].stop()


# ---- thens ---------------------------------------------------------------------------------
@then(
    "the sections sit at NVIDIA's offsets: throttle 96, utilization 112, P-state 264, power limit 280, "
    "temperature 296, average power 368, instant power 392"
)
def _t_offsets():
    """The offsets read with offsetof (out/telemetry-20261228/build/offsets.c)."""
    got = {k: v[0] for k, v in PP.SECTIONS.items()}
    assert got == {
        "clk_throttle": 96,
        "perf_util": 112,
        "pstate": 264,
        "power_limit": 280,
        "temperature_gpu": 296,
        "avg_power": 368,
        "inst_power": 392,
    }
    assert PP.SHARED_DATA_BYTES == 464


@then("the link block is 8 bytes and the poll block 16 bytes with the interval at offset 8")
def _t_blocks():
    """ctypes sizes equal to NVIDIA's (and tinygrad 0.14.0's autogen SIZE values)."""
    assert ctypes.sizeof(PP.InitParams) == 8
    assert ctypes.sizeof(PP.PollParams) == 16 and PP.PollParams.pollFrequencyMs.offset == 8


@then(parsers.parse("the controls sent were: {text}"))
def _t_controls(st, text):
    """Every control so far, described."""
    assert ", then ".join(_describe_controls(st["card"].controls)) == text


@then(parsers.parse("the controls after the start were: {text}"))
def _t_controls_after(st, text):
    """The controls after the start's two."""
    after = st["card"].controls[st["start_controls"] :]
    assert ", then ".join(_describe_controls(after)) == text


@then("the page was all zeros before the first control")
def _t_zeroed(st):
    """Zeroed before the link."""
    assert st["card"].zero_at_first_control is True


@then(parsers.parse('the start raises naming "{text}" and no control was sent'))
def _t_start_refused(st, text):
    """RuntimeError, nothing sent."""
    assert isinstance(st.get("raised"), RuntimeError) and text in str(st["raised"]), st.get("raised")
    assert st["card"].controls == []


@then(parsers.parse('the sample says "{text}"'))
def _t_says(st, text):
    """describe() of the sample."""
    assert PP.describe(st["sample"]) == text


@then(parsers.parse("the sample's instant power is {watts:g} W"))
def _t_inst(st, watts):
    """inst_power_w."""
    assert st["sample"]["inst_power_w"] == pytest.approx(watts)


@then(parsers.parse('the sample is empty and says "{text}"'))
def _t_empty(st, text):
    """No key at all, never zeros."""
    assert st["sample"] == {} and PP.describe(st["sample"]) == text


@then("the sample has no temperature but has the power")
def _t_no_temp(st):
    """The temperature section left out, the power section read."""
    assert "temperature_c" not in st["sample"] and st["sample"]["power_w"] == pytest.approx(52.3)


@then(parsers.parse('the summary is "{text}"'))
def _t_summary(st, text):
    """summary()."""
    assert st["page"].summary() == text


@then(
    parsers.parse("the stop waited {seconds:g} s to see the page written, then {second:g} s to see it still")
)
def _t_waited_two(st, seconds, second):
    """Two waits: the liveness check, then the stillness check."""
    assert st["sleeps"] == [pytest.approx(seconds), pytest.approx(second)]


@then(parsers.parse("the stop waited only {seconds:g} s, to see the page still"))
def _t_waited_one(st, seconds):
    """One wait: the samples had already seen the page written."""
    assert st["sleeps"] == [pytest.approx(seconds)]


@then(parsers.re(r'the stop returned (?P<value>true|false) and the helper logged "(?P<text>[^"]+)"'))
def _t_stop_result(st, value, text):
    """stop()'s value and a log line."""
    assert st["stopped"] is (value == "true"), st["log"]
    assert _logged(st, text), st["log"]


@then("the page still counts as polled")
def _t_still_polled(st):
    """A failed stop leaves `polling` set (a later stop would try again)."""
    assert st["page"].polling is True


@then(parsers.parse('the stop did not wait and the helper logged "{text}"'))
def _t_no_wait(st, text):
    """No sleep, None returned, the line logged."""
    assert st["sleeps"] == [] and st["stopped"] is None and _logged(st, text), st["log"]


@then(
    parsers.parse(
        "with EMFDTD_TINYGPU_RUSD_ORDER={order} and EMFDTD_TINYGPU_TESTING={testing} the stop order is {used}"
    )
)
def _t_order(order, testing, used):
    """stop_order() on that environment."""
    env = {"EMFDTD_TINYGPU_RUSD_ORDER": order, "EMFDTD_TINYGPU_TESTING": testing}
    assert PP.stop_order(env) == used


@then(parsers.parse('the helper logged "{text}"'))
def _t_logged(st, text):
    """A log line with `text`."""
    assert _logged(st, text), st["log"]


@given("the card times out on the poll control")
def _g_timeout(st):
    """The poll control raises tinygrad's timeout (ip.py:91)."""
    st["card"].fail_cmd = POLL
    st["card"].fail_text = "Timeout waiting for RPC response for command 76"


@then(parsers.parse("timestamps going from {before} to {after} count as {verdict}"))
def _t_still_rule(before, after, verdict):
    """stamps_still on one watched timestamp."""
    assert PP.stamps_still([int(before, 16)], [int(after, 16)]) is (verdict == "still")
