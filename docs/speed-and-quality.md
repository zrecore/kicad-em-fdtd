# Fast or accurate: setting up a run

This guide is for anyone who runs a simulation from the KiCad plugin or the `emfdtd` window, including people who are
new to antenna design. It explains what makes a run slow, what makes it accurate, which controls change each, and how
to choose. Every number below was measured with this program; where a number comes from one board only, it says so.

## The idea in one minute

The simulator cuts the space around your board into small boxes called **cells** (the **mesh** or **grid**). It then
steps a radio wave forward in time, cell by cell, until the wave has died out. From what comes back at the **port**
(the place where your radio chip would connect to the antenna), it computes **S11**: how much of the signal is
reflected instead of radiated, at each frequency.

Two things set how long that takes:

- **How many cells there are.** Smaller cells mean more of them, and more work in every time step.
- **How many time steps are needed.** The time step must be short enough that the wave does not skip a cell, so
  **the smallest cell anywhere in the model sets the time step for the whole run**. Halving the smallest cell roughly
  doubles the number of steps.

And one thing sets how accurate it is: **whether the cells are small enough where the field changes quickly.** That is
mostly near the antenna's open copper edges, inside narrow gaps between copper, and through the board's thickness.
Everywhere else larger cells do no harm.

So the art is to put small cells only where they matter. The program does most of that for you; the controls below
let you trade time for accuracy where you choose.

### A few words you will meet

- **Resonance:** the frequency where the antenna works best. On an S11 plot it is the bottom of the dip.
- **S11 in dB:** 0 dB means everything is reflected (nothing goes out); -10 dB means 90 % of the power goes into the
  antenna. "Below -10 dB across the band" is a common target.
- **Band:** the range of frequencies your radio uses. Wi-Fi 2.4 GHz is 2.400 to 2.4835 GHz: only 3.4 % wide. A
  resonance that is off by 3 % can miss the band, which is why accuracy matters.
- **Wavelength:** the length of one wave. At 2.4 GHz it is about 12.5 cm in air and about half that inside FR-4.
  Mesh settings are often given in fractions of a wavelength.
- **Feed line and gap:** the copper track from the chip to the antenna. When ground copper runs alongside it with a
  small gap (a "coplanar" feed), the field is squeezed into that gap.

## Where the controls are

### The estimate, before you run

Open the window (from KiCad: **EM FDTD window**, or **Simulate**). The **Preview** tab draws your board as the solver
sees it, the same way up as in KiCad, and the panel **Before you run: estimate and assumptions** shows the size of the
model and how long it will take. Every control in this guide changes these numbers immediately, so you can see the cost
before you pay it.

![The Preview tab with the estimate panel](images/speed-and-quality/preview.png)

- **Grid ... million cells, smallest cell ... mm:** the size of the model and the cell that sets the time step.
- **Estimate:** memory, the most steps the run may need, and a rough time. The run usually stops earlier, once the
  signal has died out. The time is for the device the run will use: a GPU is many times faster than the CPU path
  (the screenshot shows the CPU path).
- **The lines under Assumptions** list every place the program refined the mesh and why. Read them: they also warn you
  when something in the model is likely to be wrong.

### The settings

Click **Settings >>** at the top left. Type in the search box to find a setting; a group's less common settings are
behind its **Show ... more settings** button. **Save for this board** keeps your choices next to the board (never in the
KiCad files); **Save as my profile** keeps them for other boards.

![The Mesh settings, found by typing "mesh"](images/speed-and-quality/settings-mesh.png)

![The setting that decides when a run stops, found by typing "decay"](images/speed-and-quality/settings-decay.png)

### Fine cells in narrow gaps

On the Preview tab, below the estimate, the section **Fine cells in narrow gaps** lists every narrow gap between two
nets close to the port (for example a feed line and the ground beside it). Each one gets fine cells **by default**; you
can switch one off or type a different cell size.

![A narrow gap next to the port, refined by default](images/speed-and-quality/narrow-gaps.png)

## What each control costs and buys

The costs below were estimated by the program (`--dry-run`) on one example: a 2.4 GHz patch antenna on 1.6 mm FR-4,
fed by a probe. Time is relative to the default settings, which took about 25 minutes on a laptop GPU. The
accuracy column says what was measured, and on what.

| Control (Settings name) | Default | Change | Cells | Time | What it does to accuracy |
|---|---|---|---|---|---|
| **Mesh quality** | Medium | Coarse / Fine | 0.8x / 1.3x | 0.8x / 1.3x | Sets the size of the large cells away from the copper. On this patch it matters little because the fine cells at its edges (next row) dominate; on a board where most copper is far from the antenna it matters more. |
| **Fine cell at open copper ends** | 0.12 mm | 0 (off) | 0.08x | 0.03x | The biggest single lever. An antenna's open ends are where the field piles up; with large cells there the resonance reads about **3 % low** (60 mm patch, compared with another solver). With 0.12 mm the gap to that solver was 0.35 %. |
| | | 0.2 mm | 0.44x | 0.27x | In between; not measured for accuracy. |
| **Fine cells in narrow gaps** (Preview tab) | on, 6 cells across | off | 0.6x | 0.3x | With 3 cells across a feed line's gap, the line's impedance reads **15 % low**; with 5 cells, 8 % low. 6 cells is the default; the error left at 6 is not measured. (Example: a coplanar line with a 0.3 mm gap; time 3.5x with it on.) |
| **Cells across each dielectric layer** | 3 | 8 | 1.2x | 1.3x | With 3 cells through the board, a patch's frequencies read **0.6 to 0.7 % low**; 12 cells converged. On a coplanar feed over a 1.5 mm core, 8 cells explained most of the difference between coarse and fine runs. |
| **Free space around the board** | 0.25 wavelengths | 0.5 | 1.7x | 1.7x | On one antenna board, 0.25 read about 0.7 % high against larger boxes (provisional: one series). |
| **Stop when signal decays to** | 1e-5 | 1e-3 | 1x | 0.67x | Stops earlier. What still rings at that point is missing from S11: fine for a quick look at a broad dip, not for a sharp resonance. |
| **Mesh growth next to the board / away from refined areas** | 1.3 | 1.1 | more | more | How quickly cells grow from small to large. Smaller is smoother; 1.1 gave 0.2 % scatter on one antenna board. Rarely the first thing to change. |
| **Compute backend** | auto | (GPU) | 1x | GPU: 1x; CPU: many times slower | Does not change the result: GPU and CPU agree within 2 parts in ten million. Use the GPU. |

None of these settings changes your KiCad design. They change only the model the simulator builds from it.

## Two recipes

### For speed: a quick look

Use this to check that the run works, that the port is in the right place, and roughly where the resonance is.

1. **Mesh quality:** Coarse.
2. **Fine cell at open copper ends:** 0 (off). The run then warns that open ends use the coarse cell: that is expected
   here.
3. **Stop when signal decays to:** 1e-3.
4. Leave **Fine cells in narrow gaps** on if the run is still short enough; switch a gap off only for a first look.

On the example patch this is about **0.3 million cells instead of 8 million, and seconds instead of 25 minutes**. Expect
the resonance to be a few percent off. A quick look cannot tell you whether the antenna is in the band, and it cannot
resolve a change smaller than its own error: on one complex board, changing only the coarse cell moved the resonance by
about 3 % up or down with no trend.

### For quality: a result you will build on

Use this before you order boards or change a matching part.

1. Start from the defaults: they already refine the open copper ends (0.12 mm) and the narrow gaps near the port
   (6 cells across).
2. **Mesh quality:** Fine.
3. **Cells across each dielectric layer:** 8 (12 if the result still moves).
4. **Free space around the board:** 0.5 wavelengths.
5. **Stop when signal decays to:** keep 1e-5.

On the example patch this is about **21 million cells and 3 times the default time**. Then check the run (next
section) before you trust it.

## Is my result good enough? Check it twice

A single run cannot tell you how accurate it is. The reliable way is to run twice, the second time with finer cells
where it matters (for example the fine cell at open copper ends from 0.12 to 0.09 mm, or one quality step up), and
compare:

- If the resonance moves by much less than your band's width (for 2.4 GHz Wi-Fi, much less than 3.4 %), the mesh is
  good enough for this question.
- If it moves a lot, keep refining until two runs agree.

The **Sweep a setting** section on the Preview tab runs one setting at several values for you, and **Pin this S11 as
a reference** on the S11 tab overlays a run on the next one.

Also read the run's notes (in the window, and in `summary.txt` in the run's folder). Lines that start with
**WARNING** or **CHECK** point at something in the model that is likely wrong, for example a chip antenna whose inside
is not in the board file, so nothing in the model radiates. No mesh setting fixes that.

## When a run is too slow

- Look at **smallest cell** in the estimate. If it is much smaller than the cells you asked for, a refinement made it
  small: a narrow gap, an open copper end, or a box you added. The Assumptions lines name each one.
- Run on a faster GPU: the **Farm** tab sends runs to other computers' GPUs on your network (off by default; see
  `docs/farm.md`).
- For a first look, use the speed recipe above. Use the quality recipe for the run you will act on.

## When a run is too big for memory

The estimate says so before you run. Reduce the free space around the board, choose a coarser mesh quality, or limit
the model to the nets that matter (**Parts and nets in the model**, on the Preview tab).

## Where this comes from

The accuracy numbers are from the project's measurement record, `docs/trust.md` (statuses, evidence and the runs
behind each number) and `docs/PLAN.md`. The model has not yet been compared with a measured board; `docs/trust.md` says
how far it can be trusted today.
