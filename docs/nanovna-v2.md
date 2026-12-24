# NanoVNA V2: the calibration parts, a one-port calibration step by step, and sweeps over USB

A picture guide for the NanoVNA V2 (V2_2 board, 2.8 inch screen), written 2026-12-07 while calibrating one for the
first time, with its own screens. The general checklist is `docs/vna-measurement.md`; this page shows what each
step looks like. Menu names can differ between firmware versions (this unit: `git-20200602`), the order and the
idea do not. The photos are re-encoded from their pixels only (no location or device data).

## The kit

![The kit: a blue semi-flexible test cable, a thin black cable, a stylus and a bag of SMA parts](images/nanovna-v2/kit.jpg)

Two male-male SMA cables (the blue semi-flexible one is the test cable: stiffer, so it moves less between
readings; what the cable does to a reading and how to keep it out: `docs/vna-measurement.md`, section 7), a stylus for the touch screen, and a bag with the calibration standards and an adapter:

![The four SMA parts, labelled: LOAD, SHORT, OPEN, barrel](images/nanovna-v2/parts-labelled.jpg)

| Part | How to tell it | What it is |
|---|---|---|
| **LOAD** | the red one; under the red dust cap, a pin in **white** insulation (PTFE) | a 50 ohm termination |
| **SHORT** | a small **pin** in a **solid gold** face | the pin is joined to the body: a short circuit |
| **OPEN** | **hollow**: no pin at all | the line just ends |
| barrel | threads on both ends | a female-female adapter: not a standard; it lets the (male) standards go on the end of a (male) cable |

The red part on the LOAD is only a dust cap; the connector is under it. Put it back whenever the LOAD is off the
instrument.

![The LOAD with its red dust cap off: a centre pin in white insulation](images/nanovna-v2/load-without-dust-cap.jpg)

If a multimeter is at hand it settles which is which in seconds, from the centre to the outer body: SHORT about 0
ohm, LOAD about 50 ohm, OPEN no reading.

**Fitting an SMA part.** Push it straight on, hold its **body still**, and turn only the **hex nut** (the six-sided
ring at its open end, which spins freely) until finger-tight. Turning the body scrapes the centre pin round inside
the port and makes readings jump from one connection to the next. Undo it the same way.

## 0. Power and identity

The V2 has a slide switch on its edge. On this unit the screen stayed dark, and the computer saw no USB device,
until the switch or the cable was changed. General advice, not tested here: some V2 boards take no power from a
USB-C to USB-C cable, and a USB-A to USB-C cable works. The About screen (CONFIG menu) gives the board and firmware:

![About screen: NanoVNA V2_2, firmware git-20200602, GD32F303](images/nanovna-v2/about-screen.jpg)

A V2_2 sweeps "50kHz - 3GHz" (the maker's manual, UG1101, Specifications, for V2_2 and V2 Plus; the Plus4 reaches
4.4 GHz): a comparison with a simulation stops at 3 GHz. Let it warm up 5 to 10 minutes before
calibrating. Port 1 (CH0) is the one used for reflection (S11).

## 1. The sweep

Menu, STIMULUS, START: type `2`, tap `G` (the unit also enters the number). STIMULUS, STOP: `3`, `G`. The bottom line
then reads START 2000 MHz, STOP 3000 MHz, with the number of points (101 here) between them.

## 2. Calibrate on port 1

Menu, CAL, RESET (clears an old calibration), then CALIBRATE. The standards go **directly on port 1** for a check of
the instrument itself; for a measurement, on the end of the cable that will reach the board (through the barrel),
so that the cable is calibrated out too.

![The CALIBRATE menu: OPEN, SHORT, LOAD, THRU, DONE, BACK. Taken just after OPEN was tapped, which did not register here: OPEN has no highlight. The readings above are not calibrated yet](images/nanovna-v2/cal-menu-start.jpg)

1. **OPEN** on port 1, tap **OPEN**.
2. **SHORT** on port 1, tap **SHORT**. A measured step is shown highlighted. In this picture SHORT is highlighted
   and OPEN is **not**: the OPEN tap had not registered. After a good OPEN and SHORT, both are highlighted (compare
   the picture in step 4); tap OPEN again with the OPEN fitted before going on.

   ![SHORT highlighted, OPEN not: the OPEN tap did not register in this attempt](images/nanovna-v2/cal-menu-open-missed.jpg)

3. **LOAD** on port 1, tap **LOAD**.
4. **Check that all three are highlighted** before DONE (here OPEN, SHORT and LOAD all have the dark box):

   ![OPEN, SHORT and LOAD all highlighted: ready for DONE](images/nanovna-v2/cal-menu-all-three-done.jpg)

5. **DONE**, then SAVE to a slot (0). THRU is for port 2: a one-port measurement skips it. This firmware has no
   ISOLN step.

Mistakes made on the way, and what they mean:
- **A tap that did not register:** the step stays without its highlight (OPEN in the picture of step 2). Tap it
  again with its standard fitted.
- **DONE tapped too early** (before all three): the calibration is incomplete. RESET and do it again; nothing is
  harmed. (Measuring a step again is expected to replace it, as on the original NanoVNA firmware; not tested on
  this unit, which was recalibrated from RESET.)
- **A part removed before DONE**: no harm. Each standard is measured when its button is tapped; DONE only computes
  the correction from the three stored measurements.
- The numbers at the top are not calibrated until DONE: they are meaningless during the steps.

## 3. Check it

With the **LOAD** back on port 1, after DONE. A `C*` at the left edge says the calibration is on.

![After calibration, LOAD on port 1: -63.89 dB and 49.9 ohm at the 2.3 GHz marker](images/nanovna-v2/after-cal-load.jpg)

The marker reads -63.9 dB (|Gamma| 0.0006) and 49.9 ohm. The LOAD is the standard the calibration used, so this
bounds the noise and the repeatability of refitting a connector, not the accuracy of the kit. MARKER, SEARCH,
MAXIMUM moves the marker to the worst point of the band:

![Marker at the band's maximum: -37.64 dB at 2.71 GHz, 50.1 ohm](images/nanovna-v2/after-cal-load-marker-max.jpg)

-37.6 dB at 2.71 GHz (|Gamma| 0.013): the trace jumps from point to point, which is noise (it grows toward 3 GHz on
a V2), not a mismatch, which would be a smooth curve. Averaging lowers it.

Then the OPEN and the SHORT, each about 0 dB and on opposite sides:

![OPEN on port 1: 0.01 dB, -13.6 kohm (a huge impedance), phase flat near 0 degrees](images/nanovna-v2/check-open.jpg)

![SHORT on port 1: -0.08 dB, 0.24 ohm, phase on plus or minus 180 degrees (the trace wraps)](images/nanovna-v2/check-short.jpg)

The OPEN reads a huge impedance and a phase near 0 degrees; the SHORT reads a fraction of an ohm and a phase on
+-180 degrees, where the smallest noise crosses the wrap and the phase trace jumps from top to bottom. If they come
out the other way round, OPEN and SHORT were swapped during the calibration: do it again.

## 4. Sweeps over USB into Touchstone files

`scripts/vna/nanovna_v2.py` reads S11 over USB, written from the maker's description of the USB interface
(nanorfe.com, NanoVNA V2 user manual UG1101, Appendix II), standard library only (pyserial if installed, and on
Windows; the Windows path has not been run yet). The manual is plain that the USB data are raw: the on-device calibration (section 2) **cannot** be read or
applied over USB, so the tool calibrates on the computer the same way, with the same parts:

```
python3 scripts/vna/nanovna_v2.py info
python3 scripts/vna/nanovna_v2.py cal open  --cal out/vna/cal-1 --start 2e9 --stop 3e9 --points 101 --average 4
python3 scripts/vna/nanovna_v2.py cal short --cal out/vna/cal-1 --start 2e9 --stop 3e9 --points 101 --average 4
python3 scripts/vna/nanovna_v2.py cal load  --cal out/vna/cal-1 --start 2e9 --stop 3e9 --points 101 --average 4
python3 scripts/vna/nanovna_v2.py sweep --out out/vna/board.s1p --cal out/vna/cal-1 --start 2e9 --stop 3e9 \
    --points 101 --average 4
```

Each `cal` sweeps the part now on the port (fit OPEN before `cal open`, and so on). `sweep` writes the raw S11
(`board.raw.s1p`) always, and the calibrated one (`board.s1p`) with `--cal`; each file names the device, firmware,
time and calibration in comment lines. A calibration taken on another sweep is refused (error terms are not
interpolated): calibrate again with the sweep you measure with. A measurement that de-embeds with its own
standards (a board's own OPEN, SHORT and LOAD) can use the raw files directly.

Good to know:
- **The first sweep over USB ends the screen's own sweep** (the manual: "USB data mode"). Switch the unit off and on
  to get the screen back. `info` only reads its identity and leaves the screen as it is.
- The step is a whole number of Hz, so the last frequency can be a few Hz below `--stop` (1 GHz in 300 steps ends
  100 Hz short); the files give the frequencies the device used.
- `--average N` asks the device for N values per frequency and stores their mean (the manual's
  `valuesPerFrequency`).
- Tests: `scripts/vna/nanovna_selftest.py` runs the tool against a fake V2 on a pseudo-terminal (in
  `scripts/check.sh`); it needs no hardware.
- Firmware `git-20200602` on a V2_2 reads its deviceVariant register as 0 instead of 2 once it is in USB data mode,
  until it is switched off and on. `info` then still identifies it (it also checks the INDICATE answer and the
  protocol version) and says the device is in USB data mode. Seen with both ways of setting the sweep, so it is the
  firmware, not the tool.

**Checked on a real V2_2 (2026-12-07):** the sweep settings are taken as sent: a 2.5 to 3.0 GHz, 51-point request,
read raw with the LOAD on, matched the stored 2 to 3 GHz LOAD at the same frequencies within 0.006 and differed by
0.066 from the frequencies 0.5 GHz lower, and the point register read back 51. A calibration over USB (OPEN, SHORT, LOAD directly on port 1, 2 to 3 GHz,
101 points, `--average 4`), then the LOAD read back through it: -69.5 dB and 49.97 ohm at 2.30 GHz, at most -50.3 dB
over 2.3 to 2.6 GHz and -47.6 dB (|Gamma| 0.004) over 2 to 3 GHz: about 10 dB under the screen's own calibration
without averaging (section 3). Two OPEN sweeps taken in separate sessions agreed within 0.012 in raw |S11|.
The sign of the phase is right: the blue test cable on port 1 with its far end open, read through that
calibration, has its phase falling with frequency at a constant round-trip delay (2.878 ns over 2.0 to 2.5 GHz,
2.882 ns over 2.5 to 3.0 GHz, 2.879 ns over the whole band), |S11| 0.89 to 0.96 (its loss); the phase line
extrapolates to +0.7 deg at 0 Hz, as an open's should (a swapped OPEN and SHORT would put it near 180 deg). The
delay is about 30 cm of cable if its insulation is PTFE (an assumed 0.70 c; the cable was not measured). (A LOAD read through its own calibration is near zero whatever the sign, so this needs a
cable.) Not run yet: the Windows path.

## 5. Port 2: S21 with a through normalization

The V2's second receiver (port 2, the manual's `rev1`) reads what arrives from port 1, so the tool can also read
S21 = rev1 / fwd0. The V2 measures S11 and S21 only (no S22 or S12), so a full two-port calibration is not
possible; the tool offers the response ("through") normalization instead:

```
python3 scripts/vna/nanovna_v2.py cal thru      --cal out/vna/s21-1 --start 2e9 --stop 3e9 --points 101 --average 64
python3 scripts/vna/nanovna_v2.py cal isolation --cal out/vna/s21-1 --start 2e9 --stop 3e9 --points 101 --average 64
python3 scripts/vna/nanovna_v2.py sweep --s21 --out out/vna/dut.s1p --cal out/vna/s21-1 --start 2e9 --stop 3e9 \
    --points 101 --average 64
```

`cal thru` sweeps with port 1 joined straight to port 2 (the two leads through a female-female barrel), `cal
isolation` with nothing joining them (the leakage between the ports). `sweep --s21` writes the raw S11 and the raw
S21 (`dut.raw.s1p`, `dut.s21.raw.s1p`) always and, when the folder has a thru, the normalized S21 (`dut.s21.s1p`):
(raw - isolation) / (thru - isolation), or raw / thru without an isolation reading; with open, short and load in
the same folder it also writes the calibrated S11. A thru that reads no more than the isolation is refused (it was
taken with the ports apart). The ports' own mismatch is not corrected, so S21 is good to a few tenths of a dB on a
well-matched path: use it to compare setups measured the same way (one part against another in one fixture),
not as an absolute value. The fake device of the selftest has a port-2 path (tracking and -60 dB leakage) and
checks all of this; a thru and an isolation on the real device need the two leads joined and apart.
