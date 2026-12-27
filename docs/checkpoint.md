# Checkpoint and resume

A headless solve can write its state to disk now and then, and be continued later from the newest checkpoint instead of starting over. The use is the job farm (a job that hits a time ceiling, a worker that restarts), but the flags work on any machine. **A checkpoint resumes only on the machine, device, driver and binary that wrote it, with the same inputs.** Anything else is refused with the reason. Moving a checkpoint to another machine is not supported yet.

## Use

```
emfdtd BOARD.json [options] --checkpoint-dir DIR [--checkpoint-every SECONDS]
emfdtd BOARD.json [the same options] --checkpoint-dir DIR --resume
```

- `--checkpoint-dir DIR`: write checkpoints into `DIR` (created if needed). A run without `--resume` first clears `DIR` of the files of an earlier run.
- `--checkpoint-every SECONDS`: wall-clock time between checkpoints (default 300), counted from the first step (since 2026-12-13; before, from the start of the setup, so a run whose setup was longer wrote one at step 16 that saved nothing: a resume sets the model up again). A checkpoint of the real board (about 20 M cells) is roughly 0.55 GB; see "Sizes" for the measured write time.
- `--resume`: continue the run saved in `DIR`. It writes into the results folder the run started in, and `summary.txt` says `resumed at step N`.
- **Pausing a running solve:** create the file `DIR/stop`, or send `SIGTERM` (POSIX). The run writes a checkpoint at its next quiet point (every 16 steps), prints `paused: checkpoint at step N` and exits with status **75**. That is not an error: resume it with `--resume`. The stop file is removed when the run is resumed, and a fresh run clears an old one.
- `--json`: a paused run prints `{"paused": true, "checkpoint_step": N, "checkpoint_dir": ..., "results_dir": ..., "exit_status": 75}`; a resumed run's document has `"resumed_from_step": N` (otherwise `null`).

Not allowed together with `--checkpoint-dir` (exit 2, with the reason): the window (`--ui`), `--view`, `--frames`, `--sweep`, `--dry-run`. The animation views keep phasor lists, which are not part of a checkpoint (they are 60 MB to 1 GB more state and the farm does not use them); a checkpoint is never silently skipped.

## What is saved

- The six field arrays, the CPML auxiliary arrays, a wideband dielectric run's pole state, the lumped-port state (inductor current and previous E), the step counter. GPU and CPU backends have their own layouts of the CPML state.
- The driver's own state: steps, progress, the decay window, and the whole port voltage, source and strip histories (S11 is computed from them at the end; there are no partial sums to save).
- Not saved, rebuilt from the same inputs: materials, update coefficients, CPML tables, PEC edges, port constants, the source waveform (a function of the step).

A resumed run gives **bit-identical** results to the same run left alone: the port voltage, source, every strip voltage, all six field arrays and S11 (tests: CPU in `tests/cpu/checkpoint_test.cpp`, GPU in `tests/gpu/checkpoint_gpu_test.cpp`, command line in `scripts/checkpoint_check.sh`).

## File format

`DIR/ckpt.a` and `DIR/ckpt.b`, written alternately (temporary file, flushed to disk, renamed over the older one), so a crash while writing leaves the previous checkpoint. On resume the newest intact generation that matches is used; a damaged or cut-short one is ignored and named in the message if nothing can be used.

```
magic "EMFDCKPT" | u32 format version (1) | META | HOST | ENGN
section: u32 tag | u64 length | u32 CRC-32C of the bytes | bytes
META: run hash, backend, device uuid and name, driver, emfdtd version, grid nodes, dt, steps, results folder
HOST: the driver state    ENGN: the backend state (fields, CPML, ports, histories)
```

Values are in the machine's own byte order. The **run hash** (128 bits, a change detector, not a security hash) covers the post-voxelizer model (grid edges, cell materials, material table, PEC edges, every port edge; with `dielectric_model = wideband` on a lossy board also the dielectric poles and each material's pole weights) and the resolved run options (frequency range, CPML cells, Courant factor, step limit, decay threshold, sample interval).

The CPU backend's state inside ENGN has its own format version: 2 since 2026-12-25, when it gained the dielectric pole count, the box of dispersive edges and the pole state of a wideband run (empty for the constant model). A state of another version is refused with both version numbers, and a state of another dielectric model (pole count or box) with both described. The GPU backends' state ("GPUS", `src/fdtd/device_model.hpp`, shared by Vulkan and TinyGPU) is version 4 since 2026-12-26: its header holds the pole state's size (3 components x poles x box nodes, 0 for the constant model) and a wideband run's pole state follows the CPML state. A version-3 state is refused with both version numbers ("has format version 3; this build reads version 4"), a state of another dielectric model with both sizes; a wideband GPU resume is bit-identical like any other (`tests/gpu/checkpoint_gpu_test.cpp`, "A wideband GPU run that is checkpointed and resumed...").

## Refusals

A resume fails with exit status 1 and one of these, per file: `is damaged: ...` (not a checkpoint, a checksum does not match, cut short), `was written by emfdtd X, this is Y`, `was written by the cpu backend, this run uses the gpu backend`, `was written on DEVICE (uuid), this run uses DEVICE (uuid): a checkpoint resumes only on the device that wrote it`, `was written with the driver ...`, `was written for other inputs (the board, the settings or the options differ)`, `is missing`.

## What a resume costs

**Memory (2026-12-13):** a checkpoint is streamed from the engine to the file (the section's length and checksum are filled in at the end; the file is the same as before), so writing one costs at most one GPU buffer's host copy. A resume reads the state into memory once and frees it when the engine has it. Measured on this Mac at 41 M nodes with the separate-GPU path forced (a 1.1 GB state): a run writing checkpoints peaked at 1.82 GB (4.09 GB before; 1.82 GB with no checkpoints), a resume at 2.93 GB (5.13 GB before); on the PC the largest job (239 M cells, a 6.07 GB state) peaked at 7.75 GiB while writing one instead of 19.07 (out/ckpt-stream-20261213, private). The engine's bytes pass through a 4 MiB buffer before the checksum and the write read them: on a discrete NVIDIA GPU the staging memory is uncached for the CPU, and reading it byte by byte made the first streamed version write at 10 MB/s on the PC (6.07 GB in 606 s, against 30.5 s before); one sequential copy reads it at full speed. The dry run's `estimate.host_bytes.checkpoint_*` is the resume's figure.

A resume reads the checkpoint (the fields, the CPML state, the ports, the host's decay state: about 600 MB for a 22 M cell board, written in about 2 s), but it **rebuilds the model first**: voxelizing, the grid, the update coefficients and the GPU buffers are prepared again, because the checkpoint holds the state and not the prepared model. For a normal board that is seconds to a minute or two; a model with many lumped-load edges used to take 40 minutes (fixed 2026-11-26), and a job whose preparation is close to the farm worker's time ceiling makes no progress. Real use: the 0.25 mm board run paused twice at the RTX's 45 minute ceiling and finished in a third segment; the checkpoint interval is 5 minutes by default, so a crash loses at most that.

## Field data (`--keep-fields`)

`--keep-fields` (docs/ux.md, "Saved runs") accumulates the field data of the views during the solve. Those accumulators are not part of a checkpoint, and the solver refuses phasor lists together with checkpoints, so a run that uses `--checkpoint-dir` (fresh or resumed) keeps no field data and does not accumulate: `run.json` says `fields: false`, `summary.txt` says `note: fields requested but not kept: the run was resumed from a checkpoint, and the field accumulators are not part of a checkpoint ...`, and `--json` has `fields.kept: false` with the same text. To get the fields of a job, run it without `--checkpoint-dir`. The farm worker therefore does not checkpoint a job submitted with `--keep-fields`: it cannot be paused or resumed, and a job that outruns the worker's time ceiling fails as before.

## Not covered (yet)

Another machine or device (needs a backend-neutral layout: the CPML layouts differ between CPU and GPU, and float results differ slightly between GPUs), animation views and the window's own runs, sweeps (each point would need its own folder), and the farm side (a paused job state, `resume` and automatic resume after a worker restart: `docs/PLAN.md`, "Checkpoint and resume").
