---
name: antenna-debug
description: Troubleshoot an antenna that is detuned, poorly matched, inefficient, or whose simulation and measurement disagree, starting from the symptom. Use when S11 is off band, a dip is shallow or double, a change does nothing, efficiency is poor in the product, or measurement and simulation differ.
---

# Antenna troubleshooting

Start from what you see; each row lists causes in the order to check them. Tools: `python3 scripts/antenna/match.py summary FILE.s1p --band F0 F1` to read a result, the Antenna tab for layout rules, the skills `antenna-matching`, `antenna-placement`, `antenna-reference-compare`, `fdtd-control-check`.

| Symptom | Check in this order |
|---|---|
| Dip at the wrong frequency, shape fine | 1. Surroundings not as the reference (enclosure, hand, battery, cable). 2. Ground plane size or shape differs from the vendor board. 3. Metal or copper in the keepout (any layer). 4. Board thickness or permittivity differs from the one the vendor tuned on. 5. A part's tolerance. Matching moves it only a little. |
| Right frequency, shallow dip | `summary` reading: R far from the reference (match it, see `antenna-matching`); or loss (a dip that radiates little: check efficiency); or the reference plane is not where you think (a cable or line rotates the locus). |
| Dip is deep but narrow | Antenna Q is high; matching cannot widen it. Larger antenna volume, a better ground, or accept it. |
| Two dips | Ground-plane or cable resonance next to the antenna's own; or a stub on the feed; or a second radiating path. Move or shorten the suspect and watch the second dip move. |
| Good S11, short range | Match is loss, not radiation: lossy substrate, lossy match part, antenna detuned by the case or a hand (S11 on the bench is free space), or poor ground. Measure radiated power or compare with a reference antenna in the same place. |
| Works on the bench, not in the product | Enclosure, battery, cables, hands, a nearby metal part. Re-measure inside the enclosure. |
| Simulation and measurement disagree | See below. |
| A change (part value, permittivity, geometry) does not change the simulated S11 | The part is not in the circuit or a feature is unresolved. Run `fdtd-control-check`: known loads (open and short), then a halved cell. Never report this as "no dependence". |

## Measurement pitfalls
- Calibrate at the plane you will interpret (SOL at the match pad or connector), not at the VNA port; cable flexing changes the result.
- A cable that radiates (no ferrite, no battery power) changes the antenna's ground; if moving the cable moves the dip, the measurement is of the cable too.
- A probe tap or U.FL connector adds its own stub and capacitance: leave the tap unfitted when measuring the antenna through the other port, or de-embed it.
- Measure with the same surroundings you will simulate.
- Instruments and files: a NanoVNA V2 reads S11 over USB into Touchstone files, calibrated on the computer (`scripts/vna/nanovna_v2.py info|cal open|short|load|sweep`; picture guide `docs/nanovna-v2.md`; general checklist `docs/vna-measurement.md`). The on-device calibration cannot be read over USB: calibrate with the tool, with the sweep you will measure with (a calibration from another sweep is refused). Check it before trusting it: the LOAD read back through it near zero, and a cable with its far end open whose phase falls with frequency and extrapolates to about 0 degrees at 0 Hz (a LOAD cannot reveal a wrong phase sign).
- **An adapter in the calibration but out of the measurement is not corrected.** The NanoVNA's kit standards are male;
  on a male cable end they need a female-female barrel, and removing it before mating a board leaves its loss and
  mismatch in every reading (2026-12-26). Quantities de-embedded through the board's own standards cancel it; raw
  calibrated magnitudes (an OPEN's |S11|, a loss term) do not. Calibrate with standards that mate the board's connector
  (female standards on a male cable), or bound the removed adapter from its datasheet (VSWR, insertion loss) as a 0 /
  maximum corner: `out/w3008-coupons/jack-bound-20261226/JACK.md`, coupon D's Amendment 17.
- **The kit's standards are taken as ideal (+1, -1, 0)**, so their own error is in every reading and unbudgeted.
  Cheapest check: the kit LOAD's DC resistance with a meter (50.0 +- 0.5 ohm). A professional kit's "+-1 degree" is
  against its own published definitions (open and short offsets of about 30 ps, 30 to 80 degrees off ideal at 2.4 GHz),
  so using one needs those definitions in the calibration; even the best kit priced (40 dB load, +-1 degree) can move a
  high-reflection |S11| by up to about 0.04 worst case over phase (out/hardware-research/kitcheck/).
- **The NanoVNA V2 changes its source at 140 MHz** (Si5351 below, ADF4350 above; firmware main2.cpp): keep a judged
  window on one source (the low-band dielectric test uses 0.20-0.30 GHz).
- Two tiers when a board carries its own standards (a calibration coupon's OPEN, SHORT and LOAD): the kit calibrates the cable end, the board's standards remove the connector and launch. Keep the raw file (`FILE.raw.s1p`) for that second step. A second, independent instrument on the same board is the cheapest check that a disagreement with the simulation is not the measurement.

## Simulation pitfalls (this project)
- Known-load control first (the `fdtd-control-check` skill): open must read about 0 degrees, short about 180 at zero frequency. A coplanar gap narrower than a cell joins nets on the grid: refine around the feed; read the run notes (nets touching, port terminals joined, floating port).
- A chip antenna's internals are usually unknown: simulated S11 is not predictive, only the rule checks and the feed are (see `antenna-reference-compare`).
- Convergence: halve the cell, widen the boundary, lengthen the decay before quoting a number.
- Ports: place the control port where the line ends; a port in a line sees both directions.
- A matching part or port that reads low, or a match that does nothing: read the `CHECK part strips` / `CHECK port
  strips` notes. A pad in a pour that reaches into the part's gap used to put the part's cells over copper, so it held
  a fraction of its value (a 49.9 ohm part read 16.7 ohm; fixed 2026-12-26: those cells are now left out and noted). A
  `WARNING: ... shorted in the model` means copper joins both pads in the mesh: keep pours out of the gap.

## Report
State the symptom, the evidence (S11 summary, impedance reading), the single most likely cause, the test that would confirm it (one change, one measurement), and what you assumed. Do not hand back a list of ten possibilities without ranking them.
