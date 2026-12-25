#!/usr/bin/env python3
"""Read S11 from a NanoVNA V2 over USB into Touchstone files, with an OPEN-SHORT-LOAD calibration done on this
computer (docs/nanovna-v2.md). Written from the maker's documentation only (nanorfe.com, NanoVNA V2 user
manual UG1101, Appendix II "USB data interface"), never from another program's source: the device firmware
and the usual host programs are GPL, this project is MIT.

  python3 scripts/vna/nanovna_v2.py info [--port PORT]
  python3 scripts/vna/nanovna_v2.py cal open|short|load|thru|isolation --cal DIR --start HZ --stop HZ
        --points N [--average N]
  python3 scripts/vna/nanovna_v2.py sweep --out FILE.s1p --start HZ --stop HZ --points N [--average N]
        [--cal DIR] [--s21]

What the manual says and this follows: the device is a USB serial port (CDC); the host sends one-byte opcodes
and the device answers only those that read; registers are little endian; writing the sweep registers ends
the on-device screen's own sweep ("USB data mode": power-cycle the device to get its screen back); the sweep
never stops, so the FIFO is cleared before a read and a read may start mid-sweep; each FIFO record is 32
bytes (fwd0, rev0, rev1 as int32 pairs, then freqIndex); the data are raw: "You can not access the on-device
user calibrations or calibrated data over USB", so this tool calibrates itself. S11 = rev0 / fwd0 (fwd0 is
the reference channel).

`sweep` always writes the raw S11 (FILE.raw.s1p), and the calibrated one (FILE.s1p) when --cal names a folder
of standards taken with the same sweep (a calibration on other frequencies is refused: error terms are not
interpolated). Standard definitions are ideal (+1, -1, 0), as on the device; a measurement that de-embeds
with its own standards (a board's OPEN, SHORT and LOAD) can use the raw files directly.

Port 2 (the manual's second receiver, rev1; the V2 measures S11 and S21 only): S21 = rev1 / fwd0, in every sweep.
`cal thru` stores the raw S21 with port 1 joined straight to port 2 (cal_dir/thru.s1p) and `cal isolation` the raw
S21 with nothing joining them (cal_dir/isolation.s1p: the leakage between the ports); `sweep --s21` writes the raw
S21 (FILE.s21.raw.s1p) and, when the folder has a thru, the normalized S21 (FILE.s21.s1p):
(raw - isolation) / (thru - isolation), or raw / thru without an isolation reading. This is a response
(through) normalization only: the source and load match of the ports are not corrected (a full two-port
calibration needs S22 and S12, which the V2 does not measure), so S21 is good to a few tenths of a dB on a
well-matched path and best used to compare one setup against another. Serial port: pyserial
when installed (needed on Windows), else termios (macOS, Linux; standard library only).
"""

import argparse
import datetime
import glob
import json
import os
import struct
import sys
import time

# opcodes and registers: UG1101 Appendix II, "Host to device command list" and "Register descriptions"
OP_INDICATE, OP_READ, OP_READ2, OP_READ4, OP_READFIFO = 0x0D, 0x10, 0x11, 0x12, 0x18
OP_WRITE, OP_WRITE2, OP_WRITE4 = 0x20, 0x21, 0x22
REG_START, REG_STEP, REG_POINTS, REG_VPF, REG_FIFO = 0x00, 0x10, 0x20, 0x22, 0x30
REG_VARIANT, REG_PROTOCOL, REG_HW, REG_FW_MAJOR, REG_FW_MINOR = 0xF0, 0xF1, 0xF2, 0xF3, 0xF4
RECORD = struct.Struct("<6iH6x")  # fwd0 re, im; rev0 re, im; rev1 re, im; freqIndex; 6 reserved bytes = 32
MAX_FIFO_READ = 255  # READFIFO's count is one byte
Z0 = 50.0


class VNAError(Exception):
    """An expected failure (no device, a wrong device, no answer, a calibration that does not fit), with
    the reason."""


class _Termios:
    """A raw serial port through termios (macOS, Linux)."""

    def __init__(self, path):
        """Opens path raw: no echo, no line discipline, 8 bits."""
        import termios
        import tty

        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY)
        tty.setraw(self.fd)
        attrs = termios.tcgetattr(self.fd)
        attrs[3] &= ~termios.ECHO
        termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
        termios.tcflush(self.fd, termios.TCIOFLUSH)

    def write(self, data):
        """Writes all of data."""
        while data:
            data = data[os.write(self.fd, data) :]

    def read(self, n, timeout):
        """Exactly n bytes, or VNAError after timeout seconds without them."""
        import select

        out, end = b"", time.time() + timeout
        while len(out) < n:
            left = end - time.time()
            if left <= 0 or not select.select([self.fd], [], [], left)[0]:
                raise VNAError(f"no answer from the device ({len(out)} of {n} bytes in {timeout:.1f} s)")
            out += os.read(self.fd, n - len(out))
        return out

    def read_quiet(self, quiet, limit):
        """Whatever arrives until `quiet` seconds pass without a byte, for at most `limit` seconds."""
        import select

        out, end = b"", time.time() + limit
        while time.time() < end and select.select([self.fd], [], [], quiet)[0]:
            chunk = os.read(self.fd, 4096)
            if not chunk:
                break
            out += chunk
        return out

    def close(self):
        """Closes the port."""
        os.close(self.fd)


class _PySerial:
    """A serial port through pyserial (any platform, Windows included)."""

    def __init__(self, path):
        """Opens path."""
        import serial  # pyserial: optional

        self.s = serial.Serial(path, timeout=0.1)
        self.s.reset_input_buffer()

    def write(self, data):
        """Writes all of data."""
        self.s.write(data)

    def read(self, n, timeout):
        """Exactly n bytes, or VNAError after timeout seconds without them."""
        out, end = b"", time.time() + timeout
        while len(out) < n:
            if time.time() > end:
                raise VNAError(f"no answer from the device ({len(out)} of {n} bytes in {timeout:.1f} s)")
            out += self.s.read(n - len(out))
        return out

    def read_quiet(self, quiet, limit):
        """Whatever arrives until `quiet` seconds pass without a byte, for at most `limit` seconds."""
        out, end, last = b"", time.time() + limit, time.time()
        while time.time() < end and time.time() - last < quiet:
            chunk = self.s.read(4096)
            if chunk:
                out += chunk
                last = time.time()
        return out

    def close(self):
        """Closes the port."""
        self.s.close()


def open_port(path):
    """The serial port at path: pyserial when installed, else termios. VNAError when neither can open it."""
    try:
        import serial  # noqa: F401

        return _PySerial(path)
    except ImportError:
        pass
    if os.name != "posix":
        raise VNAError("on this platform the reader needs pyserial: pip install pyserial")
    try:
        return _Termios(path)
    except OSError as e:
        raise VNAError(f"cannot open {path}: {e}") from None


def candidate_ports():
    """Serial ports a NanoVNA V2 may be on (it is a USB CDC device): macOS and Linux names."""
    return sorted(glob.glob("/dev/cu.usbmodem*")) + sorted(glob.glob("/dev/ttyACM*"))


class NanoVNAV2:
    """A NanoVNA V2 on an open port (UG1101 Appendix II)."""

    def __init__(self, port, timeout=3.0):
        """port: an object with write(bytes), read(n, timeout) and close() (open_port)."""
        self.port, self.timeout = port, timeout

    def close(self):
        """Closes the port. The device stays in USB data mode until it is power-cycled."""
        self.port.close()

    def _read(self, op, addr, n):
        """The n-byte little-endian register at addr."""
        self.port.write(bytes([op, addr]))
        return int.from_bytes(self.port.read(n, self.timeout), "little")

    def _sync(self):
        """Gets the port to a clean start. Bytes an earlier session left behind could arrive before the
        first answer (a precaution: none were seen on a real V2); the device answers in order, so the
        answer to INDICATE is the last byte, and a second INDICATE must then answer exactly '2'. VNAError:
        no answer, or not a V2."""
        self.port.read_quiet(0.15, 2.0)  # whatever is already waiting
        got = b""
        for _ in range(3):
            self.port.write(bytes([OP_INDICATE]))
            got = self.port.read_quiet(0.2, self.timeout)
            if got.endswith(b"2"):
                self.port.write(bytes([OP_INDICATE]))
                if self.port.read_quiet(0.2, self.timeout) == b"2":
                    return
        if not got:
            raise VNAError(f"no answer from the device (INDICATE, {self.timeout:.1f} s)")
        raise VNAError(
            f"the device answered INDICATE with {got[-8:]!r}, not '2': not a NanoVNA V2 in normal mode"
        )

    def identify(self):
        """{variant, protocol, hardware, firmware[, note]}; VNAError when the device does not answer or is not
        a V2. deviceVariant must read 0x02, except that 0x00 is taken with protocol 1 after INDICATE answered
        '2': a V2_2 with firmware git-20200602 reads 0x00 there once a sweep register was written (USB data
        mode) until it is power-cycled (seen 2026-12-07; the manual gives 0x02 only)."""
        self._sync()
        variant = self._read(OP_READ, REG_VARIANT, 1)
        protocol = self._read(OP_READ, REG_PROTOCOL, 1)
        info = {
            "variant": variant,
            "protocol": protocol,
            "hardware": self._read(OP_READ, REG_HW, 1),
            "firmware": f"{self._read(OP_READ, REG_FW_MAJOR, 1)}.{self._read(OP_READ, REG_FW_MINOR, 1)}",
        }
        if variant == 0x00 and protocol == 0x01:
            info["note"] = (
                "deviceVariant reads 0x00: the device is in USB data mode (power-cycle for its screen)"
            )
        elif variant != 0x02:
            raise VNAError(f"deviceVariant is {variant:#04x}, not 0x02: not a NanoVNA V2")
        return info

    def sweep(self, start_hz, stop_hz, points, average=1):
        """(frequencies Hz, raw S11, raw S21): points from start to stop (the step is rounded to whole Hz,
        so the last
        frequency may differ from stop by under points Hz), each the mean of `average` values."""
        if not (2 <= points <= 65535 and 1 <= average <= 255 and stop_hz > start_hz > 0):
            raise VNAError("need 2 to 65535 points, 1 to 255 averages and 0 < start < stop")
        step = round((stop_hz - start_hz) / (points - 1))
        start = round(start_hz)
        # the 64-bit registers as two WRITE4 (low half, then high half), equivalent to one WRITE8: the form
        # the live checks on a real V2_2 (git-20200602) used, where a 2.5-3.0 GHz, 51-point request was swept
        # as asked (its deviceVariant reading changes in USB data mode with either form: see identify)
        for reg, value in ((REG_START, start), (REG_STEP, step)):
            raw = value.to_bytes(8, "little")
            self.port.write(bytes([OP_WRITE4, reg]) + raw[:4])
            self.port.write(bytes([OP_WRITE4, reg + 4]) + raw[4:])
        self.port.write(bytes([OP_WRITE2, REG_POINTS]) + points.to_bytes(2, "little"))
        self.port.write(bytes([OP_WRITE2, REG_VPF]) + average.to_bytes(2, "little"))
        self.port.write(bytes([OP_WRITE, REG_FIFO, 0]))  # any write clears the FIFO: no stale data
        s11 = [[] for _ in range(points)]
        s21 = [[] for _ in range(points)]
        reads = 0
        while any(len(v) < average for v in s11):
            reads += 1
            if reads > 4 * (points * average // MAX_FIFO_READ + 2) + 8:
                raise VNAError("the sweep did not deliver every frequency (check the cable and the device)")
            n = min(MAX_FIFO_READ, sum(max(0, average - len(v)) for v in s11) + average)
            self.port.write(bytes([OP_READFIFO, REG_FIFO, n]))
            data = self.port.read(n * RECORD.size, self.timeout + n * 0.01)
            for k in range(n):
                f0r, f0i, r0r, r0i, r1r, r1i, idx = RECORD.unpack_from(data, k * RECORD.size)
                fwd = complex(f0r, f0i)
                if idx >= points and reads > 1:
                    # the first read may still hold the old sweep's records; after it, an index beyond the
                    # points asked for means the device kept its own sweep, and these frequencies would be
                    # mislabelled
                    raise VNAError(
                        f"the device sent frequency index {idx} for a {points}-point sweep: it did not take "
                        "the sweep settings (power-cycle it and try again)"
                    )
                if idx >= points or fwd == 0 or len(s11[idx]) >= average:
                    continue
                s11[idx].append(complex(r0r, r0i) / fwd)
                s21[idx].append(complex(r1r, r1i) / fwd)
        freqs = [start + i * step for i in range(points)]
        return freqs, [sum(v) / len(v) for v in s11], [sum(v) / len(v) for v in s21]


def error_terms(o, s, l):  # noqa: E741
    """One-port error terms (e00, e11, delta) from the raw readings of ideal OPEN (+1), SHORT (-1) and LOAD
    (0):
    measured = (e00 - delta G) / (1 - e11 G) for an actual reflection G."""
    a, b = o - l, s - l
    e11 = (a + b) / (a - b)
    t = a * (1 - e11)
    return l, e11, l * e11 - t


def correct(raw, terms):
    """The actual reflection behind a raw reading, through error_terms."""
    e00, e11, delta = terms
    return (raw - e00) / (raw * e11 - delta)


def write_s1p(path, freqs, s11, comments=()):
    """A one-port Touchstone file (RI, 50 ohm) with comment lines first; its folder is made when missing (`sweep
    --out runs/x.s1p` into a new folder crashed before; `cal` already made its own)."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w") as f:
        for c in comments:
            f.write(f"! {c}\n")
        f.write(f"# Hz S RI R {Z0:g}\n")
        for fr, v in zip(freqs, s11):
            f.write(f"{fr} {v.real:.9f} {v.imag:.9f}\n")


def read_s1p(path):
    """{frequency Hz: S11} from a one-port Touchstone file in Hz and RI (as write_s1p writes it)."""
    out = {}
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line[0] in "!#":
                continue
            fr, re_, im = line.split()[:3]
            out[float(fr)] = complex(float(re_), float(im))
    return out


def _stamp(dev_info):
    """Comment lines naming the device and the time."""
    now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    return [f"NanoVNA V2 (hardware {dev_info['hardware']}, firmware {dev_info['firmware']}), {now}",
            "scripts/vna/nanovna_v2.py (docs/nanovna-v2.md)"]  # fmt: skip


S21_STANDARDS = ("thru", "isolation")  # read on port 2: the through and the leakage between the ports


def save_standard(dev, cal_dir, name, start, stop, points, average=1):
    """Sweeps the standard `name` and stores it in cal_dir/NAME.s1p: open, short or load on port 1 (raw S11), or
    thru (port 1 joined straight to port 2) or isolation (nothing joining them), both as raw S21."""
    if name not in ("open", "short", "load") + S21_STANDARDS:
        raise VNAError("the standards are open, short, load, thru and isolation")
    info = dev.identify()
    freqs, s11, s21 = dev.sweep(start, stop, points, average)
    os.makedirs(cal_dir, exist_ok=True)
    if name in S21_STANDARDS:
        what = "port 1 joined to port 2" if name == "thru" else "nothing joining port 1 and port 2"
        write_s1p(os.path.join(cal_dir, f"{name}.s1p"), freqs, s21,
                  [f"raw S21 {name.upper()} ({what}), average {average}"] + _stamp(info))  # fmt: skip
    else:
        write_s1p(os.path.join(cal_dir, f"{name}.s1p"), freqs, s11,
                  [f"raw {name.upper()} standard on port 1, average {average}"] + _stamp(info))  # fmt: skip
    return freqs


def load_cal(cal_dir, freqs):
    """The error terms per frequency from cal_dir's open, short and load; VNAError when one is missing or
    was taken
    on another sweep."""
    std = {}
    for name in ("open", "short", "load"):
        path = os.path.join(cal_dir, f"{name}.s1p")
        if not os.path.isfile(path):
            raise VNAError(f"the calibration has no {name}: run `cal {name}` first ({path})")
        std[name] = read_s1p(path)
        if sorted(std[name]) != [float(f) for f in freqs]:
            raise VNAError(f"the {name} standard was taken on another sweep: calibrate again with this one")
    return [error_terms(std["open"][f], std["short"][f], std["load"][f]) for f in map(float, freqs)]


def has_s11_cal(cal_dir):
    """True when cal_dir holds all three one-port standards (open, short, load)."""
    return all(os.path.isfile(os.path.join(cal_dir, f"{n}.s1p")) for n in ("open", "short", "load"))


def load_thru(cal_dir, freqs):
    """(thru, isolation or None): cal_dir's raw S21 standards on these frequencies; VNAError when the thru is
    missing or either was taken on another sweep."""
    out = []
    for name in S21_STANDARDS:
        path = os.path.join(cal_dir, f"{name}.s1p")
        if not os.path.isfile(path):
            if name == "thru":
                raise VNAError(f"the calibration has no thru: run `cal thru` first ({path})")
            out.append(None)
            continue
        std = read_s1p(path)
        if sorted(std) != [float(f) for f in freqs]:
            raise VNAError(f"the {name} was taken on another sweep: take it again with this one")
        out.append([std[float(f)] for f in freqs])
    return out[0], out[1]


def normalize_s21(raw, thru, isolation=None):
    """S21 normalized by the through: (raw - isolation) / (thru - isolation), or raw / thru without an isolation
    reading; per frequency."""
    iso = isolation if isolation is not None else [0j] * len(thru)
    if any(abs(t - i) < 1e-9 for t, i in zip(thru, iso)):
        # a thru no larger than the leakage: it was taken with nothing joining the ports (or a broken lead)
        raise VNAError(
            "the thru reads no more than the isolation: take `cal thru` again with the ports joined"
        )
    return [(r - i) / (t - i) for r, t, i in zip(raw, thru, iso)]


def measure(dev, start, stop, points, average=1, cal=None):
    """(frequencies, calibrated S11 or None, raw S11, error terms or None) of what is on port 1."""
    freqs, raw, _ = dev.sweep(start, stop, points, average)
    if not cal:
        return freqs, None, raw, None
    terms = load_cal(cal, freqs)
    return freqs, [correct(r, t) for r, t in zip(raw, terms)], raw, terms


def _connect(port, candidates=None):
    """An identified NanoVNAV2 on port, or on the first candidate port that answers; VNAError naming each port
    tried and what it answered."""
    tried = []
    for path in [port] if port else (candidates if candidates is not None else candidate_ports()):
        dev = None
        try:
            dev = NanoVNAV2(open_port(path))
            return dev, dev.identify(), path
        except VNAError as e:
            if dev is not None:
                dev.close()
            if port:
                raise
            tried.append(f"{path}: {e}")
    if tried:
        raise VNAError("no NanoVNA V2 found; tried " + "; ".join(tried))
    raise VNAError(
        "no NanoVNA V2 found: no USB serial port (is it switched on and connected by USB? give --port)"
    )


def sweep_s21(dev, info, a):
    """`sweep --s21`: S11 as usual (calibrated only when the folder has open, short and load) and S21, raw and,
    when the folder has a thru, normalized; prints each file written."""
    freqs, raw11, raw21 = dev.sweep(a.start, a.stop, a.points, a.average)
    stem = a.out[:-4] if a.out.endswith(".s1p") else a.out
    stamp = _stamp(info)
    write_s1p(stem + ".raw.s1p", freqs, raw11, [f"raw S11, port 1, average {a.average}"] + stamp)
    write_s1p(
        stem + ".s21.raw.s1p",
        freqs,
        raw21,
        [f"raw S21 (port 2 / port 1 reference), average {a.average}"] + stamp,
    )
    print(f"raw: {stem}.raw.s1p, {stem}.s21.raw.s1p")
    if not a.cal:
        return
    name = os.path.basename(os.path.normpath(a.cal))
    if has_s11_cal(a.cal):
        terms = load_cal(a.cal, freqs)
        s11 = [correct(r, t) for r, t in zip(raw11, terms)]
        head = f"S11 calibrated with {name} (ideal OPEN, SHORT, LOAD), average {a.average}"
        write_s1p(stem + ".s1p", freqs, s11, [head] + stamp)
        print(f"calibrated: {stem}.s1p")
    thru, iso = load_thru(a.cal, freqs)
    s21 = normalize_s21(raw21, thru, iso)
    how = "thru and isolation" if iso is not None else "thru"
    head = f"S21 normalized with {name} ({how}; source and load match not corrected), average {a.average}"
    write_s1p(stem + ".s21.s1p", freqs, s21, [head] + stamp)
    print(f"normalized: {stem}.s21.s1p")


def main(argv=None):
    """Command line; returns the exit code (0 ok, 1 a VNAError)."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_info = sub.add_parser("info", help="identify the device")
    p_cal = sub.add_parser("cal", help="sweep one standard on port 1 and store it")
    p_cal.add_argument("standard", choices=["open", "short", "load", "thru", "isolation"])
    p_sw = sub.add_parser("sweep", help="sweep port 1 into Touchstone files")
    p_sw.add_argument("--out", required=True)
    for p in (p_cal, p_sw):
        p.add_argument("--start", type=float, required=True, help="Hz")
        p.add_argument("--stop", type=float, required=True, help="Hz")
        p.add_argument("--points", type=int, default=101)
        p.add_argument("--average", type=int, default=1, help="values per frequency, averaged (1 to 255)")
    p_cal.add_argument("--cal", required=True, help="folder for the standards")
    p_sw.add_argument("--cal", help="folder of standards taken with the same sweep")
    p_sw.add_argument(
        "--s21", action="store_true", help="also write port 2's S21 (normalized by the folder's thru)"
    )
    for p in (p_info, p_cal, p_sw):
        p.add_argument("--port", help="serial port (default: the first that answers)")
    a = ap.parse_args(argv)
    try:
        dev, info, path = _connect(a.port)
        try:
            if a.cmd == "info":
                print(json.dumps({**info, "port": path}))
            elif a.cmd == "cal":
                freqs = save_standard(dev, a.cal, a.standard, a.start, a.stop, a.points, a.average)
                print(f"{a.standard}: {len(freqs)} points saved in {a.cal}")
            elif a.s21:
                sweep_s21(dev, info, a)
            else:
                freqs, cal_s11, raw, _ = measure(dev, a.start, a.stop, a.points, a.average, a.cal)
                stem = a.out[:-4] if a.out.endswith(".s1p") else a.out
                write_s1p(
                    stem + ".raw.s1p", freqs, raw, [f"raw S11, port 1, average {a.average}"] + _stamp(info)
                )
                print(f"raw: {stem}.raw.s1p")
                if cal_s11 is not None:
                    # the calibration by its folder name: a shared file should not carry this computer's paths
                    name = os.path.basename(os.path.normpath(a.cal))
                    head = f"S11 calibrated with {name} (ideal OPEN, SHORT, LOAD), average {a.average}"
                    write_s1p(stem + ".s1p", freqs, cal_s11, [head] + _stamp(info))
                    print(f"calibrated: {stem}.s1p")
        finally:
            dev.close()
    except VNAError as e:
        print(f"nanovna_v2: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
