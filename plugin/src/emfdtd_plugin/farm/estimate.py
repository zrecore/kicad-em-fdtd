"""How big a job is, before it is sent: the submitting machine asks its own solver for a dry run on the CPU
(`--cpu --dry-run --json`: no GPU turn, nothing written next to the board), so the scheduler can skip workers
whose time ceiling the job would outrun.

The solver's dry run says how many steps it expects (src/sim/ring_down.hpp: the pulse, the ring-down of a
matched antenna to `decay_threshold`, and the span that is judged), so its number is sent as it is. Until
2026-11-30 the dry run gave an upper bound of three pulses and runs ended earlier than they should have,
and the bound was scaled by measured shares; those measurements do not hold for the present stop rule. The
scheduler adds its own 25 % margin on the time. An antenna that rings for longer takes longer: the
estimate is a hint for placement, and the worker enforces its own ceilings whatever it says.
"""

import json
import subprocess
import tempfile
from pathlib import Path

from . import config, jobs

DRY_RUN_TIMEOUT_S = 180.0


def _model_args(spec, folder=None):
    """The model's flags from a job spec: jobs.model_args of the validated job, the worker's own list (fixed
    lines, if any, written to `folder`, the dry run's scratch project folder; a job with fixed lines and no
    folder is a JobError)."""
    return jobs.model_args(jobs.validate(spec, None, {"max_steps": 10**9, "max_tier": "expert"}), folder)


def dry_run(solver, snapshot, spec, timeout=DRY_RUN_TIMEOUT_S):
    """(document, why): the solver's dry run of the job as a dict (`--cpu --dry-run --json`, in a scratch
    project
    folder), or (None, why not). Never raises."""
    try:
        jobs.validate(spec, None, {"max_steps": 10**9, "max_tier": "expert"})
    except jobs.JobError as e:
        return None, f"the job is not valid: {e}"
    config.ensure_home()
    work = config.home() / "estimate"
    work.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=str(work)) as project:
        argv = [str(solver), str(snapshot), "--cpu", "--dry-run", "--json", "--project-dir", project]
        argv += _model_args(spec, project)
        try:
            done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
        except (OSError, subprocess.TimeoutExpired) as e:
            return None, f"the solver's dry run could not run: {e}"
    if done.returncode != 0:
        tail = (done.stderr or done.stdout).strip().splitlines()[-1:] or [f"exit {done.returncode}"]
        return None, f"the solver's dry run failed: {tail[0][:160]}"
    try:
        doc = json.loads(done.stdout)
    except ValueError:
        return None, "the solver's dry run did not print the expected JSON"
    if not isinstance(doc, dict):
        return None, "the solver's dry run did not print the expected JSON"
    return doc, ""


def estimate_from(doc):
    """(estimate, why): {"cells", "steps", "bound_steps", "memory_bytes"?, "host_bytes"?, "field_bytes"?}
    from a dry run's document, or (None, why not)."""
    try:
        cells = float(doc["grid"]["cell_count"])
        bound = float(doc["estimate"]["steps"])
    except (ValueError, KeyError, TypeError):
        return None, "the solver's dry run did not print the expected JSON"
    if not (cells > 0 and bound > 0):
        return None, "the solver's dry run gave an empty estimate"
    est = {"cells": cells, "steps": round(bound), "bound_steps": round(bound)}
    memory = doc["estimate"].get("memory_bytes")  # the solver's own estimate of the device memory it needs
    if isinstance(memory, (int, float)) and not isinstance(memory, bool) and memory > 0:
        est["memory_bytes"] = float(memory)
    host = doc["estimate"].get(
        "host_bytes"
    )  # host memory at the peak per backend (cpu, gpu_unified, gpu_discrete)
    if isinstance(host, dict):
        clean = {
            k: float(v)
            for k, v in host.items()
            if k in ("cpu", "gpu_unified", "gpu_discrete", "checkpoint_cpu", "checkpoint_gpu")
            and isinstance(v, (int, float))
            and not isinstance(v, bool)
            and v > 0
        }
        if clean:
            est["host_bytes"] = clean
    fields = doc["estimate"].get("field_bytes")  # what --keep-fields would add to the result
    if isinstance(fields, (int, float)) and not isinstance(fields, bool) and fields > 0:
        est["field_bytes"] = float(fields)
    return est, ""


# The stop rule's constants (src/sim/simulation.cpp runOnePort, src/sim/ring_down.hpp): the pulse lasts 8 tau
# with tau = 1.1 / (excitation width), and the decay is judged over kRingDownPeriods periods of the slowest
# signal. Copied here because the dry run's JSON does not print the floor (a solver change, kept apart).
PULSE_TAUS, TAU_WIDTHS, RING_DOWN_PERIODS = 8.0, 1.1, 3.0


def floor_steps(doc):
    """(steps, slowest Hz, span s): the fewest steps a run of this dry run can end at, or None when the
    document does not say. A run ends once it is past the pulse and the largest port voltage over the last
    span is under the decay level; that span starts after the voltage's peak, so no run ends before
    max(pulse, span), however fast it decays. The step estimate adds a guessed ring-down to this (runs on the
    coupons ended 2.7 times sooner than it), so only the floor says a run cannot end."""
    try:
        dt = float(doc["time_step_s"])
        ex_min, ex_max = (float(v) for v in doc["excitation_hz"])
        sweep_min = float(doc["sweep_hz"][0])
    except (KeyError, TypeError, ValueError, IndexError):
        return None
    if not (dt > 0 and ex_max > ex_min):
        return None
    slowest = max(ex_min, 0.5 * sweep_min)  # sim::slowestHz
    if slowest <= 0:
        slowest = 0.1 * ex_max
    span = RING_DOWN_PERIODS / slowest
    pulse = PULSE_TAUS * TAU_WIDTHS / (ex_max - ex_min)
    return max(pulse, span) / dt, slowest, span


def cannot_end(doc, spec):
    """The reason `submit` does not send a job whose run cannot end by itself (docs/lessons.md 36), or "": its
    floor (floor_steps) is over max_steps, so it would be cut short with S11 incomplete. A job that sets
    max_steps itself goes as sent: the submitter chose where it stops."""
    if "max_steps" in (spec.get("sets") or {}):
        return ""
    got = floor_steps(doc) if doc else None
    if got is None:
        return ""
    steps, slowest, span = got
    cap = jobs.SOLVER_MAX_STEPS
    if steps <= cap:
        return ""
    return (
        f"this run cannot end by itself: its stop rule judges the last {span * 1e9:.0f} ns (3 periods of "
        f"{slowest / 1e9:g} GHz, the slowest signal), so it needs at least {round(steps)} steps of "
        f"{float(doc['time_step_s']) * 1e12:.4g} ps, over max_steps {cap}; it would be cut short with S11 "
        "incomplete (docs/lessons.md 36). Raise band_min_ghz (the span is 3 / max(excitation start, half the "
        "sweep start)), or set max_steps yourself to send a run that stops there"
    )


def estimate_job(solver, snapshot, spec, timeout=DRY_RUN_TIMEOUT_S):
    """(estimate, why) for the job, or (None, why not). Never raises: a job with no estimate is simply placed
    as
    before."""
    doc, why = dry_run(solver, snapshot, spec, timeout)
    return estimate_from(doc) if doc is not None else (None, why)


def default_solver():
    """The solver this machine would run a dry run with: EMFDTD_BIN, else the plugin's usual places, else the
    solver the worker agent is configured with. RuntimeError if there is none (the farm bundle has no
    launcher.py: a client that only has the bundle submits without an estimate, or gives EMFDTD_BIN)."""
    import os

    if os.environ.get("EMFDTD_BIN"):
        return os.environ["EMFDTD_BIN"]
    try:
        from .. import launcher
    except ImportError:
        launcher = None
    if launcher is not None:
        return launcher.find_solver(Path(__file__).resolve().parents[3])
    from . import agent

    cfg = agent.load()
    if cfg and cfg.get("solver"):
        return cfg["solver"]
    raise RuntimeError("no solver to run a dry run with (set EMFDTD_BIN to the emfdtd program)")
