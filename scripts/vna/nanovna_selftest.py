#!/usr/bin/env python3
"""Scenarios of the NanoVNA V2 reader (scripts/vna/nanovna_v2.py) against a fake device on a pseudo-terminal.
The fake speaks the USB protocol as the maker's manual documents it (nanorfe.com, NanoVNA V2 user manual
UG1101, Appendix II): one-byte opcodes, little-endian registers, a 32-byte FIFO record (fwd0, rev0, rev1 as
int32 pairs, then freqIndex), a sweep that never stops (a read starts wherever the sweep is), and raw data
with no calibration. Each check is GIVEN / WHEN / THEN with its tolerance in the THEN. POSIX only (a
pseudo-terminal); standard library. Run: python3 scripts/vna/nanovna_selftest.py"""

import cmath
import math
import os
import shutil
import struct
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import nanovna_v2 as nv  # noqa: E402

if os.name != "posix":
    print("nanovna selftest: skipped (needs a POSIX pseudo-terminal)")
    sys.exit(0)


def check(name, ok, detail=""):
    """One scenario's verdict; stops at the first failure."""
    print(("ok   " if ok else "FAIL ") + name + (" [" + detail + "]" if detail else ""))
    if not ok:
        sys.exit(1)


def box(f):
    """The fake's error box at f (Hz): directivity e00, source match e11, tracking e01e10 (made up,
    smooth in f)."""
    x = f / 3e9
    return 0.05 * cmath.exp(1j * 2 * x), 0.08 * cmath.exp(-1j * 3 * x), 0.7 * cmath.exp(-1j * 9 * x)


def track21(f):
    """The fake's port-2 transmission tracking at f (Hz): the receiver's gain and the leads' delay (made up)."""
    return 0.6 * cmath.exp(-1j * 11 * f / 3e9)


def leak21(f):
    """The fake's leakage from port 1 into port 2 at f (Hz), about -60 dB (made up)."""
    return 1e-3 * cmath.exp(1j * 5 * f / 3e9)


class FakeV2:
    """A NanoVNA V2 on the master side of a pseudo-terminal. `standard` is a function f -> the true
    reflection of
    what is on port 1; `variant` the deviceVariant register (0x02 for a V2); `silent` never answers."""

    def __init__(
        self,
        standard,
        variant=0x02,
        silent=False,
        noise=0.0,
        stale=b"",
        usb_mode_variant=None,
        ignore_sweep=False,
        through=None,
    ):
        """Opens the pseudo-terminal and starts answering on a thread. `through` is a function f -> the true S21
        between port 1 and port 2 (None: nothing joins them, only the leakage arrives at port 2)."""
        self.through = through
        # the slave side stays open for the fake's whole life: on Linux, reading the master while no process
        # holds the slave fails with EIO, which would end the fake before the reader opened the port
        self.master, self.slave = os.openpty()
        self.port = os.ttyname(self.slave)
        self.standard, self.variant, self.silent, self.noise = standard, variant, silent, noise
        self.reg = bytearray(256)
        self.reg[0xF0], self.reg[0xF1], self.reg[0xF2], self.reg[0xF3], self.reg[0xF4] = variant, 1, 2, 1, 9
        # its own sweep, as its screen left it (2 to 3 GHz, 101 points); ignore_sweep: a device that does not
        # take the host's sweep settings
        self.reg[0x00:0x08] = int(2e9).to_bytes(8, "little")
        self.reg[0x10:0x18] = int(1e7).to_bytes(8, "little")
        self.reg[0x20:0x22] = (101).to_bytes(2, "little")
        self.reg[0x22:0x24] = (1).to_bytes(2, "little")
        self.ignore_sweep = ignore_sweep
        self.cursor = 37  # where the never-stopping sweep is: a read starts mid-sweep
        self.reads = 0
        self.alive = True
        self.thread = threading.Thread(target=self.serve, daemon=True)
        # bytes an earlier session could leave behind (the tail of a FIFO read): they would arrive after the
        # reader opened and flushed the port, just before the first answer. A precaution: none were seen on
        # the real V2 (its failures were the deviceVariant reading below)
        self.stale = stale
        # what deviceVariant reads once a sweep register is written (USB data mode): 0x00 on a real V2_2 with
        # firmware git-20200602, until it is power-cycled (seen 2026-12-07)
        self.usb_mode_variant = usb_mode_variant
        self.thread.start()

    def u(self, addr, size):
        """A little-endian register value."""
        return int.from_bytes(self.reg[addr : addr + size], "little")

    def record(self, k):
        """The 32-byte FIFO record for sweep position k (frequency index k // valuesPerFrequency)."""
        points, vpf = max(1, self.u(0x20, 2)), max(1, self.u(0x22, 2))
        i = (k // vpf) % points
        f = self.u(0x00, 8) + i * self.u(0x10, 8)
        e00, e11, t = box(f)
        g = self.standard(f)
        raw = e00 + t * g / (1 - e11 * g)
        n = (
            self.noise * math.sin(7.3 * k) * cmath.exp(1j * 1.7 * k)
        )  # deterministic "noise", zero mean over a few
        fwd = 1.2e6 * cmath.exp(1j * 0.4 * i)
        rev = (raw + n) * fwd
        t21 = self.through(f) if self.through else 0
        rev1 = (track21(f) * t21 + leak21(f)) * fwd
        q = [round(v) for v in (fwd.real, fwd.imag, rev.real, rev.imag, rev1.real, rev1.imag)]
        return struct.pack("<6iH6x", *q, i)

    # bytes per command, opcode included (UG1101 Appendix II)
    NEED = {0x00: 1, 0x0D: 1, 0x10: 2, 0x11: 2, 0x12: 2, 0x18: 3, 0x20: 3, 0x21: 4, 0x22: 6, 0x23: 10}

    def serve(self):
        """Reads commands from the master side and answers each as the manual says."""
        import select

        buf = b""
        while self.alive:
            if not select.select([self.master], [], [], 0.05)[0]:
                continue
            try:
                buf += os.read(self.master, 4096)
            except OSError:
                return
            while buf:
                op = buf[0]
                if op not in self.NEED:
                    buf = buf[1:]
                    continue
                if len(buf) < self.NEED[op]:
                    break
                cmd, buf = buf[: self.NEED[op]], buf[self.NEED[op] :]
                if not self.silent:
                    self.answer(op, cmd)

    def answer(self, op, cmd):
        """Answers (or applies) one complete command."""
        if self.stale:
            os.write(self.master, self.stale)
            self.stale = b""
        if op == 0x0D:
            os.write(self.master, b"2")
        elif op in (0x10, 0x11, 0x12):
            n = {0x10: 1, 0x11: 2, 0x12: 4}[op]
            os.write(self.master, bytes(self.reg[cmd[1] : cmd[1] + n]))
        elif op == 0x18:
            self.reads += 1
            out = b"".join(self.record(self.cursor + j) for j in range(cmd[2]))
            self.cursor += cmd[2]
            os.write(self.master, out)
        elif op in (0x20, 0x21, 0x22, 0x23):
            addr, data = cmd[1], cmd[2:]
            if addr == 0x30 or (addr < 0x24 and self.ignore_sweep):
                return  # a write to the FIFO clears it (the sweep goes on); or a device ignoring settings
            self.reg[addr : addr + len(data)] = data
            if addr < 0x24 and self.usb_mode_variant is not None:
                self.reg[0xF0] = self.usb_mode_variant

    def close(self):
        """Stops the fake: ends its thread first, then closes both sides."""
        self.alive = False
        self.thread.join(2.0)
        os.close(self.master)
        os.close(self.slave)


def with_fake(standard, fn, **kw):
    """Runs fn(device, fake) against a fresh fake and closes both."""
    fake = FakeV2(standard, **kw)
    dev = nv.NanoVNAV2(nv.open_port(fake.port), timeout=2.0)
    try:
        return fn(dev, fake)
    finally:
        dev.close()
        fake.close()


def main():
    """The scenarios."""
    # scratch in the repository's out/ (git-ignored), not the system temp folder (the 2026-12-28 audit, 3.6);
    # only regular files go in it (the fake device is a pty, not a path here)
    repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    root = os.path.join(repo, "out", "selftest")
    os.makedirs(root, exist_ok=True)
    out = tempfile.mkdtemp(prefix="nanovna-selftest-", dir=root)
    try:
        info = with_fake(lambda f: 0, lambda d, fk: d.identify())
        check(
            "GIVEN a NanoVNA V2 WHEN identified THEN it says variant 2, protocol 1, hardware 2, firmware 1.9",
            info == {"variant": 2, "protocol": 1, "hardware": 2, "firmware": "1.9"},
            str(info),
        )

        try:
            with_fake(lambda f: 0, lambda d, fk: d.identify(), variant=0x01)
            check("GIVEN a device that is not a V2 (variant 1) WHEN identified THEN it is refused", False)
        except nv.VNAError as e:
            check(
                "GIVEN a device that is not a V2 (variant 1) WHEN identified THEN it is refused, naming why",
                "not a NanoVNA V2" in str(e),
                str(e),
            )

        try:
            with_fake(lambda f: 0, lambda d, fk: d.identify(), silent=True)
            check("GIVEN a device that never answers WHEN identified THEN it times out", False)
        except nv.VNAError as e:
            check(
                "GIVEN a device that never answers WHEN identified THEN it fails with a timeout, not a hang",
                "no answer" in str(e),
                str(e),
            )

        junk = bytes(range(7, 7 + 200))  # the tail of a FIFO read from a session that ended
        info = with_fake(lambda f: 0, lambda d, fk: d.identify(), stale=junk)
        check(
            "GIVEN 200 stale bytes from an earlier session arriving before the first answer WHEN identified "
            "THEN they are drained and the device identifies (a precaution: not seen on the real V2)",
            info["variant"] == 2,
            str(info),
        )

        fake = FakeV2(lambda f: 0, variant=0x01)
        try:
            nv._connect(None, candidates=[fake.port])
            check("GIVEN auto-detection and no port that is a V2 WHEN connecting THEN it fails", False)
        except nv.VNAError as e:
            check(
                "GIVEN auto-detection and no port that is a V2 WHEN connecting THEN the message names each "
                "port and what it answered, not only 'none found'",
                fake.port in str(e) and "not a NanoVNA V2" in str(e),
                str(e),
            )
        finally:
            fake.close()

        def again(d, fk):
            """Identify, sweep (USB data mode), identify again: two runs of the tool, no power cycle."""
            first = d.identify()
            d.sweep(2.0e9, 3.0e9, 11)
            return first, d.identify()

        first, second = with_fake(lambda f: 0, again, usb_mode_variant=0x00)
        check(
            "GIVEN a V2 whose deviceVariant reads 0x00 once in USB data mode (firmware git-20200602) WHEN "
            "identified before and after a sweep THEN both pass: 2 before, 0 after, said as USB data mode",
            first["variant"] == 2 and second["variant"] == 0 and "USB data mode" in second.get("note", ""),
            f"{first} / {second}",
        )

        try:
            with_fake(lambda f: 0, lambda d, fk: d.sweep(2.0e9, 2.5e9, 51), ignore_sweep=True)
            check("GIVEN a device that ignores the sweep settings WHEN swept THEN it fails", False)
        except nv.VNAError as e:
            check(
                "GIVEN a device that keeps its own 101-point sweep and ignores the host's 51-point setting "
                "WHEN swept THEN it fails saying the settings were not taken (no silently mislabelled "
                "frequencies)",
                "did not take the sweep settings" in str(e),
                str(e),
            )

        dut = cmath.rect(0.3, math.radians(40))

        def raw_sweep(d, fk):
            """A 301-point sweep (more than one 255-value READFIFO) from a mid-sweep start."""
            return d.sweep(2.0e9, 3.0e9, 301), fk.reads

        (fr, s11, _), reads = with_fake(lambda f: dut, raw_sweep)
        exp = [box(f)[0] + box(f)[2] * dut / (1 - box(f)[1] * dut) for f in fr]
        err = max(abs(a - b) for a, b in zip(s11, exp))
        check(
            "GIVEN a 301-point sweep starting mid-sweep WHEN read THEN every point is there once, at "
            "start + i x "
            "step (the step is whole Hz: 1 GHz / 300 = 3333333 Hz, so the last is 100 Hz under 3 GHz), "
            "raw S11 = "
            "rev0/fwd0 within 1e-5 (int32 rounding), in at least two FIFO reads",
            len(fr) == 301
            and fr[0] == 2.0e9
            and fr[-1] == 2.0e9 + 300 * 3333333
            and err < 1e-5
            and reads >= 2,
            f"points {len(fr)}, last {fr[-1]}, max |dS11| {err:.2e}, reads {reads}",
        )

        cal = os.path.join(out, "cal")
        for name, g in (("open", 1.0), ("short", -1.0), ("load", 0.0)):
            with_fake(
                lambda f, g=g: g, lambda d, fk, name=name: nv.save_standard(d, cal, name, 2.0e9, 3.0e9, 101)
            )
        f2, cal_s11, raw2, terms = with_fake(
            lambda f: dut, lambda d, fk: nv.measure(d, 2.0e9, 3.0e9, 101, cal=cal)
        )
        err = max(abs(v - dut) for v in cal_s11)
        rawerr = max(abs(v - dut) for v in raw2)
        check(
            "GIVEN OPEN, SHORT and LOAD measured through the device's error box WHEN a DUT of 0.3 at 40 "
            "deg is "
            "swept with that calibration THEN calibrated S11 is the DUT within 1e-4, while the raw S11 is "
            "off by "
            "more than 0.05",
            err < 1e-4 and rawerr > 0.05,
            f"calibrated {err:.2e}, raw {rawerr:.3f}",
        )

        try:
            with_fake(lambda f: dut, lambda d, fk: nv.measure(d, 2.0e9, 3.1e9, 101, cal=cal))
            check("GIVEN a calibration taken on another sweep WHEN used THEN it is refused", False)
        except nv.VNAError as e:
            check(
                "GIVEN a calibration taken on 2.0-3.0 GHz WHEN a 2.0-3.1 GHz sweep uses it THEN it is "
                "refused (no "
                "interpolation of error terms)",
                "another sweep" in str(e),
                str(e),
            )

        def averaged(d, fk):
            """One and four values per frequency."""
            return d.sweep(2.0e9, 3.0e9, 51, average=1)[1], d.sweep(2.0e9, 3.0e9, 51, average=4)[1]

        one, four = with_fake(lambda f: dut, averaged, noise=0.01)
        e1 = max(
            abs(a - b)
            for a, b in zip(
                one,
                (
                    box(f)[0] + box(f)[2] * dut / (1 - box(f)[1] * dut)
                    for f in [2.0e9 + i * 2e7 for i in range(51)]
                ),
            )
        )
        e4 = max(
            abs(a - b)
            for a, b in zip(
                four,
                (
                    box(f)[0] + box(f)[2] * dut / (1 - box(f)[1] * dut)
                    for f in [2.0e9 + i * 2e7 for i in range(51)]
                ),
            )
        )
        check(
            "GIVEN a noisy device WHEN four values per frequency are averaged THEN the error is smaller "
            "than with "
            "one (valuesPerFrequency = 4, the mean of the four ratios)",
            e4 < e1,
            f"one {e1:.4f}, four {e4:.4f}",
        )

        path = os.path.join(out, "dut.s1p")
        nv.write_s1p(path, f2, cal_s11, ["device NanoVNA V2 hw 2 fw 1.9", "calibration " + cal])
        back = nv.read_s1p(path)
        with open(path) as fh:
            text = fh.read()
        check(
            "GIVEN a calibrated sweep WHEN written as Touchstone THEN it reads back to 1e-9 with '# Hz S "
            "RI R 50' "
            "and the device and calibration in comment lines",
            "# Hz S RI R 50" in text
            and "! device NanoVNA V2" in text
            and "! calibration" in text
            and len(back) == 101
            and max(abs(back[f] - v) for f, v in zip(f2, cal_s11)) < 1e-9,
            f"{len(back)} points",
        )
        # port 2: thru, isolation and a known transmission (an attenuator-like DUT: 0.25 at -70 deg)
        s21dut = cmath.rect(0.25, math.radians(-70))
        with_fake(
            lambda f: 0,
            lambda d, fk: nv.save_standard(d, cal, "thru", 2.0e9, 3.0e9, 101),
            through=lambda f: 1,
        )
        with_fake(lambda f: 0, lambda d, fk: nv.save_standard(d, cal, "isolation", 2.0e9, 3.0e9, 101))
        fr21, _, raw21 = with_fake(
            lambda f: 0, lambda d, fk: d.sweep(2.0e9, 3.0e9, 101), through=lambda f: s21dut
        )
        thru, iso = nv.load_thru(cal, fr21)
        both = nv.normalize_s21(raw21, thru, iso)
        only = nv.normalize_s21(raw21, thru)
        e_both = max(abs(v - s21dut) for v in both)
        e_only = max(abs(v - s21dut) for v in only)
        e_raw = max(abs(v - s21dut) for v in raw21)
        check(
            "GIVEN a thru and an isolation taken through the fake's port-2 tracking and -60 dB leakage WHEN a DUT "
            "of 0.25 at -70 deg is swept THEN S21 normalized by thru and isolation is the DUT within 1e-4, by the "
            "thru alone within 5e-3 (the leakage left in), while the raw S21 is off by more than 0.1",
            e_both < 1e-4 and e_only < 5e-3 and e_raw > 0.1,
            f"thru+isolation {e_both:.2e}, thru only {e_only:.2e}, raw {e_raw:.3f}",
        )
        lk = max(abs(v) for v in iso)
        check(
            "GIVEN nothing joining the ports WHEN the isolation is stored THEN it reads the leakage, about -60 dB "
            "of the -4.4 dB tracking (|raw| 1e-3 within 1e-5)",
            abs(lk - 1e-3) < 1e-5,
            f"max |isolation| {lk:.2e}",
        )
        try:
            nv.normalize_s21(raw21, iso, iso)
            check("GIVEN a thru equal to the isolation WHEN S21 is normalized THEN it is refused", False)
        except nv.VNAError as e:
            check(
                "GIVEN a thru that reads the same as the isolation (taken with nothing joining the ports) WHEN S21 is "
                "normalized THEN it is refused, saying to take the thru again, not a division by zero",
                "cal thru" in str(e),
                str(e),
            )
        os.remove(os.path.join(cal, "thru.s1p"))
        try:
            nv.load_thru(cal, fr21)
            check("GIVEN no thru WHEN S21 is normalized THEN it is refused", False)
        except nv.VNAError as e:
            check(
                "GIVEN a calibration folder with an isolation but no thru WHEN S21 is normalized THEN it is refused, "
                "naming `cal thru`",
                "cal thru" in str(e),
                str(e),
            )

        # the command line: sweep --s21 into a folder that has only S21 standards (no open, short, load)
        s21cal = os.path.join(out, "s21cal")
        with_fake(
            lambda f: 0,
            lambda d, fk: nv.save_standard(d, s21cal, "thru", 2.0e9, 3.0e9, 51),
            through=lambda f: 1,
        )
        fake = FakeV2(lambda f: 0, through=lambda f: s21dut)
        try:
            stem = os.path.join(out, "fix")
            rc = nv.main(["sweep", "--out", stem + ".s1p", "--start", "2e9", "--stop", "3e9", "--points", "51",
                          "--cal", s21cal, "--s21", "--port", fake.port])  # fmt: skip
        finally:
            fake.close()
        made = sorted(os.path.basename(x) for x in os.listdir(out) if x.startswith("fix"))
        got = nv.read_s1p(stem + ".s21.s1p")
        e_cli = max(abs(v - s21dut) for v in got.values())
        check(
            "GIVEN a folder with only a thru WHEN `sweep --s21` runs THEN it writes the raw S11, the raw S21 and the "
            "normalized S21 (no calibrated S11: no open, short, load), and the normalized S21 is the DUT within 5e-3",
            rc == 0 and made == ["fix.raw.s1p", "fix.s21.raw.s1p", "fix.s21.s1p"] and e_cli < 5e-3,
            f"rc {rc}, files {made}, max |dS21| {e_cli:.2e}",
        )
        # the output folder need not exist (it crashed with a traceback before 2026-12-24)
        fake = FakeV2(lambda f: 0.2)
        try:
            deep = os.path.join(out, "new", "runs", "x.s1p")
            rc = nv.main(["sweep", "--out", deep, "--start", "2e9", "--stop", "3e9", "--points", "11",
                          "--port", fake.port])  # fmt: skip
        finally:
            fake.close()
        check(
            "GIVEN an output folder that does not exist WHEN `sweep --out` runs THEN it makes the folder and writes the file",
            rc == 0 and os.path.isfile(os.path.join(out, "new", "runs", "x.raw.s1p")),
            f"rc {rc}",
        )
        print("nanovna selftest: ok")
    finally:
        shutil.rmtree(out, ignore_errors=True)


if __name__ == "__main__":
    main()
