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


def _model_args(spec):
    """The model's flags from a job spec: jobs.model_args of the validated job, the worker's own list."""
    return jobs.model_args(jobs.validate(spec, None, {"max_steps": 10**9, "max_tier": "expert"}))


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
        argv += _model_args(spec)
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
    """(estimate, why): {"cells", "steps", "bound_steps", "memory_bytes"?, "field_bytes"?} from a dry run's
    document, or (None, why not)."""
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
    fields = doc["estimate"].get("field_bytes")  # what --keep-fields would add to the result
    if isinstance(fields, (int, float)) and not isinstance(fields, bool) and fields > 0:
        est["field_bytes"] = float(fields)
    return est, ""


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
