"""Step definitions for features/power_page.feature (tinygpu_helper/power_page.py). A fake card hands out one
4 KiB page (a bytearray behind tinygrad's MMIOInterface slicing) at a chosen bus address and records every
control sent to its subdevice; "the GSP" is the scenario writing sections into the page the way cl00de.h lays
them out, with a polled timestamp that advances at each write."""

import ctypes
import os
import pathlib
import struct
import subprocess
import sys
import types

import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from tinygpu_helper import __main__ as M
from tinygpu_helper import guard as G
from tinygpu_helper import overrides as O
from tinygpu_helper import power_page as PP
from tinygpu_helper import trace as T

import fake_pci_card as F

scenarios("features/power_page.feature")

DATA = pathlib.Path(__file__).resolve().parents[4] / "data" / "card_guard.json"


def page_timeout_s():
    """The project's card guard data's page_control_timeout_s (seconds): how long a resident page's control
    waits for the GSP."""
    return G.rules(G.load_data(DATA))["page_control_timeout_s"]


LINK, POLL = 0x20800AFE, 0x20800AFF
# cl00de.h at 570.144 (offsets.c's run: shadowErrCont 40, 16 bytes): a section written outside polling
# ("Non-polled data, not tied to any specific RM API"), with a sequence number from RUSD_SEQ_START whose low
# bit is set while it is written
SHADOW_ERR_CONT, RUSD_SEQ_START = 40, 0xFF00000000000000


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
        # the status path (thermal.tinygpu_send's send): the GSP's status word per control, a reply naming
        # another control, and which controls came that way
        self.status_for, self.reply_cmd_for, self.via_send = {}, {}, []
        self.timeouts = []  # each status-path control's wait (ms), as the page asked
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
        self._apply(cmd, fields)
        return params

    def send(self, cmd, params, timeout_ms):
        """thermal.tinygpu_send's send as the GSP would answer: the parameter block decoded from its bytes by
        NVIDIA's 570.144 layouts (ctrl2080internal.h: INIT_USER_SHARED_DATA { NvU64 physAddr }, 8 bytes;
        USER_SHARED_DATA_SET_DATA_POLL { NvU64 polledDataMask; NvU32 pollFrequencyMs }, 16 bytes), recorded,
        applied to the firmware's state when accepted, and answered (status word, the block, the control the
        reply names, its size)."""
        if cmd == LINK:
            assert len(params) == 8, len(params)
            fields = {"physAddr": struct.unpack_from("<Q", params, 0)[0]}
        else:
            assert cmd == POLL and len(params) == 16, (cmd, len(params))
            mask, freq = struct.unpack_from("<QI", params, 0)
            fields = {"polledDataMask": mask, "pollFrequencyMs": freq}
        self.controls.append((cmd, fields))
        self.via_send.append(cmd)
        self.timeouts.append(timeout_ms)
        if cmd == self.fail_cmd:
            raise RuntimeError(self.fail_text)
        status = self.status_for.get(cmd, 0)
        if not status:  # a refused control changes nothing in the firmware
            self._apply(cmd, fields)
        return status, bytes(params), self.reply_cmd_for.get(cmd, cmd), len(params)

    def _apply(self, cmd, fields):
        """The firmware's state after an accepted control (unless it ignores the stop)."""
        stopping = (cmd == LINK and not fields["physAddr"]) or (cmd == POLL and not fields["polledDataMask"])
        if not (stopping and self.ignores_stop):
            if cmd == LINK:
                self.linked = bool(fields["physAddr"])
                self.pending_clear = self.clears_on_unlink and not self.linked
            elif cmd == POLL:
                self.mask = fields["polledDataMask"]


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
    s = {"log": [], "sleeps": [], "exit_checks": []}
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
        if st.get("nonpolled"):  # a write outside polling: the sequence number advanced by a whole write
            st["seq"] = st.get("seq", RUSD_SEQ_START) + 2
            card.view[SHADOW_ERR_CONT : SHADOW_ERR_CONT + 8] = struct.pack("<Q", st["seq"])

    resident = st.get("resident", False)
    return PP.PowerPage(
        st["card"],
        say=st["log"].append,
        keep=lambda view: None,
        sleep=sleep,
        clock=lambda: 0.0,
        resident=resident,
        at_exit=st["exit_checks"].append,
        send=st["card"].send if resident else None,
        control_timeout_s=page_timeout_s() if resident else None,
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
def _g_started(st, rest, capsys):
    """A started page at 0x123456789000. " whose GSP is writing": the fake firmware writes during each wait
    while linked and polling; " whose GSP keeps writing": it also ignores the stop controls; " whose GSP never
    writes" (or nothing said): it never writes by itself (the scenario may write); ", on a resident GSP": the
    page is built with `resident` and the card's status path as `send`. `capsys` is taken here so stderr is
    captured from the start (the R7 marker steps read it)."""
    _make_page(st, rest)
    st["page"].start()
    st["start_controls"] = len(st["card"].controls)


@given(parsers.re(r"a page on a fake card(?P<rest>.*), not yet started$"))
def _g_not_started(st, rest, capsys):
    """The page of _g_started (the same words), built but not started: the scenario starts it."""
    _make_page(st, rest)


def _make_page(st, rest):
    """The card at 0x123456789000 and its page, as the words in `rest` say (see _g_started)."""
    st["resident"] = ", on a resident GSP" in rest
    st["card"] = FakeCard(0x123456789000)
    st["card"].ignores_stop = "keeps writing" in rest
    st["card"].clears_on_unlink = "clears the page" in rest
    st["firmware_writes"] = "is writing" in rest or "keeps writing" in rest
    st["gsp"] = Gsp(st["card"].view)
    st["page"] = _page(st)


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


# ---- the page on a resident GSP (out/power-page-gb20x/DESIGN.md) -----------------------------------------
@given("the GSP also writes the non-polled shadowErrCont section at every wait")
def _g_nonpolled(st):
    """From now on each wait also sees a write of shadowErrCont (polling or not)."""
    st["nonpolled"] = True


@given(parsers.parse("the GSP answers polling off with status {status:d}"))
def _g_poll_status(st, status):
    """The status word of the poll control's reply."""
    st["card"].status_for[POLL] = status


@given(parsers.re(r"the GSP answers the (?:un)?link with status (?P<status>\d+)$"))
def _g_link_status(st, status):
    """The status word of the link control's reply (the start's link and the stop's unlink: one control)."""
    st["card"].status_for[LINK] = int(status)


@given(parsers.parse("the GSP's reply to polling off names the control {cmd}"))
def _g_poll_other_reply(st, cmd):
    """The reply matched by RPC function names another control (a late reply)."""
    st["card"].reply_cmd_for[POLL] = int(cmd, 16)


@when("serving ends with no stop")
def _w_no_stop():
    """A device error, a closed reply pipe or a signal: before_close never runs."""


@when("the helper process exits")
def _w_exit(st):
    """The exit checks the page registered, as atexit would run them."""
    for check in st["exit_checks"]:
        check()


@then("the stop's controls went through the status path, and the GSP answered each with status 0")
def _t_status_path(st):
    """The start's two controls, then both stop controls, through `send`; each status kept as 0; each waited
    the data file's page_control_timeout_s."""
    assert st["card"].via_send == [LINK, POLL, POLL, LINK], st["card"].via_send
    assert st["page"].start_statuses == {f"{LINK:#x}": 0, f"{POLL:#x}": 0}, st["page"].start_statuses
    assert st["page"].statuses == {POLL: 0, LINK: 0}, st["page"].statuses
    assert st["card"].timeouts == [round(page_timeout_s() * 1000)] * 4, st["card"].timeouts


@then(
    parsers.parse(
        "the stop waited {a:g} s to see the page written, then {b:g} s to see it still, then {c:g} s to see "
        "the whole page unchanged"
    )
)
def _t_waited_three(st, a, b, c):
    """Three waits: liveness, the timestamps' stillness, the whole struct's."""
    assert st["sleeps"] == [pytest.approx(a), pytest.approx(b), pytest.approx(c)], st["sleeps"]


@then("no exit check was registered")
def _t_no_exit_check(st):
    """A page that is not on a resident GSP registers nothing at exit (an Ada card's close as before)."""
    assert st["exit_checks"] == []


# The card guard marker's documented form (src/app/card_guard.hpp, docs/checkpoint.md, docs/tinygpu.md "Card
# guard"): "emfdtd card-guard: rule=R<n>" then space-separated key=N fields, integers only (docs/lessons.md
# 63). Parsed here from that text, not from the farm worker's regex, so the two are checked independently.
DOCUMENTED_PREFIX = "emfdtd card-guard: "


def parse_documented_marker(line):
    """(rule, {key: int}) of `line` read by the documented form above, or None when it is not of that form."""
    if not line.startswith(DOCUMENTED_PREFIX):
        return None
    first, *rest = line[len(DOCUMENTED_PREFIX) :].split(" ")
    if not first.startswith("rule=R") or not first[len("rule=R") :].isdigit():
        return None
    fields = {}
    for token in rest:
        key, eq, value = token.partition("=")
        if not (eq and key and value.lstrip("-").isdigit()):
            return None
        fields[key] = int(value)
    return int(first[len("rule=R") :]), fields


@then(
    parsers.parse(
        "the R7 marker for close {code:d} has the documented card guard marker form with rule {rule:d} and "
        "close {close:d}"
    )
)
def _t_marker_form(code, rule, close):
    """CLOSE_MARKER formatted, read by the documented form: the rule and the close code as integers, nothing
    else."""
    line = PP.CLOSE_MARKER.format(rule=PP.CLOSE_RULE, code=code)
    assert parse_documented_marker(line) == (rule, {"close": close}), line


@then(
    "the start raised nothing, its controls went through the status path, and it recorded the link's 86 and "
    "the poll's 0"
)
def _t_start_statuses(st):
    """start() went on as without `send`; both controls through it, their answers kept by control."""
    assert st.get("raised") is None, st.get("raised")
    assert st["card"].via_send == [LINK, POLL], st["card"].via_send
    assert st["page"].start_statuses == {f"{LINK:#x}": 86, f"{POLL:#x}": 0}, st["page"].start_statuses


# ---- the helper's close with a page on a resident GSP (D1, findings 3 and 4 of the 2026-12-31 review) ----
# sizeof and offsetof as clang printed them against NVIDIA's cl00de.h at 570.144
# (out/telemetry-20261228/build/offsets.c, rerun 2026-12-31): member, offset, size. Written from that output,
# not from power_page.LAYOUT.
CL00DE_570_144 = (
    ("bar1MemoryInfo", 0, 16),
    ("pmaMemoryInfo", 16, 24),
    ("shadowErrCont", 40, 16),
    ("grInfo", 56, 16),
    ("clkPublicDomainInfos", 72, 24),
    ("clkThrottleReason", 96, 16),
    ("perfDevUtil", 112, 48),
    ("memEcc", 160, 104),
    ("perfCurrentPstate", 264, 16),
    ("powerLimitGpu", 280, 16),
    ("temperatures", 296, 32),
    ("memRowRemap", 328, 40),
    ("avgPowerUsage", 368, 24),
    ("instPowerUsage", 392, 24),
    ("pciBusData", 416, 48),
)
CL00DE_570_144_SIZE = 464


@then("the struct is 464 bytes and its sections start at cl00de.h's offsets, the last ending at 464")
def _t_layout():
    """SHARED_DATA_BYTES and every LAYOUT entry against the offsets run; ALL_SECTIONS is LAYOUT in offset
    order; the sections tile the struct with no gap."""
    assert PP.SHARED_DATA_BYTES == CL00DE_570_144_SIZE
    assert {name: off for name, off, _size in CL00DE_570_144} == PP.LAYOUT, PP.LAYOUT
    assert tuple((off, name) for name, off, _size in CL00DE_570_144) == PP.ALL_SECTIONS, PP.ALL_SECTIONS
    for (_n, off, size), (_m, nxt, _s) in zip(CL00DE_570_144, CL00DE_570_144[1:]):
        assert off + size == nxt, (off, size, nxt)
    name, off, size = CL00DE_570_144[-1]
    assert off + size == CL00DE_570_144_SIZE, name


@given("a helper with no close alarm yet")
def _g_fresh_close(st, capsys):
    """A fresh helper process's close state (the autouse fixture reset it); stderr captured from here."""
    assert PP.close_failure() is None


@when(parsers.parse("the close alarms for close {first:d}, then close {second:d}"))
def _w_two_alarms(first, second):
    """close_alarm for two parts of the close, in that order."""
    PP.close_alarm(first, f"part {first}")
    PP.close_alarm(second, f"part {second}")


def _markers(capsys):
    """The close codes of the R7 markers on stderr so far, in order; each must be followed by the line for
    people."""
    lines = capsys.readouterr().err.splitlines()
    codes = []
    for i, line in enumerate(lines):
        parsed = parse_documented_marker(line)
        if parsed is not None:
            assert parsed[0] == 7 and set(parsed[1]) == {"close"}, line
            assert lines[i + 1].startswith("CARD GUARD STOP (R7)"), lines
            codes.append(parsed[1]["close"])
    return codes


@then(parsers.parse("stderr has R7 markers for {printed}, each once, in that order"))
def _t_markers(capsys, printed):
    """The markers' close codes, e.g. "1 then 3"."""
    assert _markers(capsys) == [int(x) for x in printed.split(" then ")]


@then(parsers.parse("the card's close failure is close {worst:d}"))
def _t_close_failure(worst):
    """power_page.close_failure: the most serious part recorded."""
    assert PP.close_failure() == worst


class _DeviceTable(dict):
    """A stand-in for tinygrad's Device (tinygrad/device.py): a lookup by name and the set of opened names
    the helper's unload finalizes."""


class _ResidentCard:
    """A stand-in for the opened TinyGPU device of a GB20x card with bus_master_off_at_exit: its finalize is
    NVDev.fini's order (nvdev.py:89) with the GSP left resident, so only the falcon's fini_hw acts, through
    the helper's real bus_master_off_at_exit close (overrides.bm_off_at_exit_fini) on fake_pci_card's
    configuration space; or an unload that raises before fini_hw is reached."""

    def __init__(self, raises, log):
        """`raises`: the unload raises (as tinygrad's does for a card gone) before bus mastering goes off;
        `log` gets the close's lines."""
        self.raises, self.log, self.pci = raises, log, F.ConfigSpace()

    def finalize(self):
        """Raises, or runs the falcon's close on the fake card."""
        if self.raises:
            raise RuntimeError("RPC call 76 timed out")
        O.bm_off_at_exit_fini(F.nvdev(self.pci), self.log.append)


@when(
    parsers.re(
        r"the helper's unload after serving (?P<how>turns bus mastering off and reads it back off|"
        r"raises before bus mastering goes off)$"
    )
)
def _w_helper_unload(st, how):
    """The helper's real unload after serving (__main__.unload_exit_status, as main() runs it after
    finish_serving) on a stand-in for tinygrad's device module holding one opened resident card; keeps the
    exit status and the log."""
    card = _ResidentCard(raises=how.startswith("raises"), log=st["log"])
    table = _DeviceTable(NV=card)
    table._opened_devices = {"NV"}
    modules = {"tinygrad.device": types.SimpleNamespace(Device=table)}
    st["exit_status"] = M.unload_exit_status(st["log"].append, None, modules=modules)
    # the fake card's own state agrees with what the close reported
    assert card.pci.bus_master_on() is how.startswith("raises"), card.pci.regs


# ---- the exit backstop (the second review of 2026-12-31, finding 1) -------------------------------------
CHILD = pathlib.Path(__file__).resolve().parent / "exit_backstop_child.py"
PACKAGE = pathlib.Path(__file__).resolve().parents[1]


@when(
    parsers.re(
        r"a helper process (?P<traced>with the trace on )?whose (?P<case>resident page's start fails at the "
        r"open|close steps are cut by a held SIGTERM) exits through atexit, tinygrad's unload "
        r"(?P<unload>raising before bus mastering goes off|turning bus mastering off)$"
    )
)
def _w_child(st, tmp_path, case, unload, traced):
    """exit_backstop_child.py in a process of its own (atexit's order is the point), with a fresh HOME and
    TMPDIR and none of the helper's variables but, `traced`, EMFDTD_TINYGPU_TRACE in the scenario's folder;
    keeps its exit status, stderr and the trace's phases."""
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path), "TMPDIR": str(tmp_path)}
    trace = tmp_path / "trace.jsonl"
    if traced:
        env[T.ENV] = str(trace)
    st["trace_file"] = trace
    args = [
        sys.executable,
        "-I",
        str(CHILD),
        str(PACKAGE),
        "failed-open" if case.startswith("resident") else "sigterm-held",
        "raises" if unload.startswith("raising") else "bus-master-off",
    ]
    done = subprocess.run(args, capture_output=True, text=True, env=env, timeout=60)
    st["child"] = (done.returncode, done.stderr)


@then(parsers.parse("the process exits with {status:d} and its stderr has R7 markers for {printed}"))
def _t_child(st, status, printed):
    """The child's exit status, and its markers' close codes in order ("none" for no marker)."""
    code, err = st["child"]
    lines = err.splitlines()
    got = [parse_documented_marker(x) for x in lines]
    codes = [p[1]["close"] for p in got if p is not None]
    want = [] if printed == "none" else [int(x) for x in printed.split(" then ")]
    assert (code, codes) == (status, want), err


@then(parsers.parse("its trace has the card_close_alarm line for close {code:d} before its exit line"))
def _t_child_trace(st, code):
    """The trace file's phases: a card_close_alarm with that close code, then the exit line (the backstop's
    line was written while the trace was still open)."""
    import json

    phases = [json.loads(x) for x in st["trace_file"].read_text().splitlines() if x.strip()]
    names = [p["phase"] for p in phases]
    assert "card_close_alarm" in names and "exit" in names, names
    alarm = names.index("card_close_alarm")
    assert phases[alarm]["close"] == code and alarm < names.index("exit"), names


# The helper's modules as __main__ imports them, in a process of its own (no test set the order): tinygrad is
# imported lazily (devices.py), never at module level, which the exit backstop's atexit order relies on.
@then("importing the helper's __main__ and every module it imports loads no tinygrad module")
def _t_no_tinygrad_at_import(tmp_path):
    """`python -I -c` imports tinygpu_helper.__main__ (without --serve its watcher is not forked) and lists
    every loaded module whose top-level name is tinygrad; power_page must be loaded (the backstop is
    registered) and the list empty."""
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); import tinygpu_helper.__main__; "
        "print('power_page' if 'tinygpu_helper.power_page' in sys.modules else 'no power_page'); "
        "print(sorted(m for m in sys.modules if m.split('.')[0] == 'tinygrad'))"
    )
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path), "TMPDIR": str(tmp_path)}
    done = subprocess.run(
        [sys.executable, "-I", "-c", code, str(PACKAGE)], capture_output=True, text=True, env=env, timeout=60
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == ["power_page", "[]"], done.stdout


@then(parsers.parse("the helper's close-failed status {status:d} is the solver's kHelperCloseFailedExit"))
def _t_status_pinned(status):
    """quiesce.CLOSE_FAILED_STATUS and the C++ constant in src/fdtd_tg/helper_process.hpp (read from its
    source: one definition per language, pinned here) are both `status`."""
    import re

    header = (PACKAGE.parent / "helper_process.hpp").read_text()
    m = re.search(r"kHelperCloseFailedExit = (\d+);", header)
    assert m and int(m.group(1)) == status == M.Q.CLOSE_FAILED_STATUS, m


@then(parsers.parse("the helper's exit status after serving is {status:d}"))
def _t_exit_status(st, status):
    """The status the helper exits with once serving is over (0, or 71: the card's close failed)."""
    assert st["exit_status"] == status, (st["exit_status"], st["log"])


@then(parsers.parse('the helper logged a line starting "{text}"'))
def _t_logged_start(st, text):
    """A log line that starts with `text`."""
    assert any(line.startswith(text) for line in st["log"]), st["log"]


@when("the card stops failing controls")
def _w_stop_failing(st):
    """No control raises from now on."""
    st["card"].fail_cmd = None


@when("the failed start is abandoned")
def _w_abandon(st):
    """abandon_failed_start after a start that raised; keeps its line and where the controls stood."""
    assert st.get("raised") is not None
    st["start_controls"] = len(st["card"].controls)
    st["abandoned"] = st["page"].abandon_failed_start(st["raised"])


@then(parsers.parse('the abandon\'s line says "{first}" and "{second}"'))
def _t_abandon_line(st, first, second):
    """Both texts in the line for the open's refusal."""
    assert first in st["abandoned"] and second in st["abandoned"], st["abandoned"]


@then("nothing waited")
def _t_no_waits(st):
    """No sleep was asked for."""
    assert st["sleeps"] == [], st["sleeps"]


@then("no control was sent after the start")
def _t_no_control_after(st):
    """The card saw no control after the start's own."""
    assert len(st["card"].controls) == st["start_controls"], st["card"].controls[st["start_controls"] :]
