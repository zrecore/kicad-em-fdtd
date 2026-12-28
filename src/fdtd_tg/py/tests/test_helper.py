"""Step definitions for features/helper.feature (the TinyGPU helper's protocol and semantics). The @tinygpu
scenario runs only with EMFDTD_TINYGPU_TESTS=1 and EMFDTD_TINYGPU_PYTHON naming a Python with tinygrad 0.14.0,
an eGPU attached and the kernels compiled by setup; it is skipped otherwise."""

import os
import struct
import subprocess

import numpy as np
import pytest
from pytest_bdd import given, scenarios, then, when
from tinygpu_helper import protocol as P

from support import Client, Run, fields, step

scenarios("features/helper.feature")


@pytest.fixture
def ctx():
    """The scenario's state; every helper started is closed at the end."""
    c = {"clients": []}
    yield c
    for cl in c["clients"]:
        cl.close()


def _client(ctx, cache, backend="reference"):
    """A started helper, closed with the scenario."""
    python = os.environ.get("EMFDTD_TINYGPU_PYTHON") if backend == "tinygpu" else None
    cl = Client(backend, cache, python=python)
    ctx["clients"].append(cl)
    return cl


def _list_payload(run, channels=20, freqs=3, seed=11):
    """ADD_LIST's payload: `channels` (field id, node) pairs chosen with a fixed seed."""
    rng = np.random.default_rng(seed)
    pairs = np.stack([rng.integers(0, 6, channels), rng.integers(0, run.nodes, channels)], 1).astype(
        np.uint32
    )
    return struct.pack("<II", channels, freqs) + pairs.tobytes(), freqs


def _trig(freqs, sample):
    """One sample's trig table: 2 kinds x freqs x (cos, sin) * weight."""
    t = np.arange(2 * freqs, dtype=np.float64) * 0.37 + 0.11 * sample
    return np.stack([np.cos(t), np.sin(t)], 1).astype(np.float32).ravel() * np.float32(1e-3)


# ---- givens --------------------------------------------------------------------------------
@given("a helper for the eGPU started with an empty kernel cache")
def _g_no_setup(ctx, tmp_path):
    """A tinygpu-backend helper whose cache has no setup record (this test's Python: tinygrad is not needed,
    since the cache is checked before tinygrad is imported)."""
    empty = tmp_path / "empty-cache"
    empty.mkdir()
    ctx["a"] = Client("tinygpu", empty)
    ctx["clients"].append(ctx["a"])


@given("a helper on the eGPU with the synthetic run")
def _g_gpu_run(ctx, kernel_cache):
    """One eGPU helper with the synthetic run."""
    ctx["run"] = Run()
    ctx["a"] = _client(ctx, kernel_cache, backend="tinygpu")
    ctx["a"].ok(P.INIT, ctx["run"].init_payload())


@given("a helper on the reference device")
def _g_ref(ctx, kernel_cache):
    """One reference helper."""
    ctx["a"] = _client(ctx, kernel_cache)


@given("a synthetic run with a 2-layer CPML and two ports, initialized with random fields")
def _g_run(ctx):
    """INIT with the synthetic run."""
    ctx["run"] = Run()
    ctx["a"].ok(P.INIT, ctx["run"].init_payload())


@given("a synthetic wideband run with 2 poles in a box, initialized with random fields")
def _g_wide_run(ctx):
    """INIT with the synthetic run and 2 poles (support.Run, poles=2)."""
    ctx["run"] = Run(poles=2)
    ctx["a"].ok(P.INIT, ctx["run"].init_payload())


@given("two helpers on the reference device, one with the synthetic wideband run and one without its poles")
def _g_wide_and_plain(ctx, kernel_cache):
    """Helper a with the run and 2 poles, b with the same run and none (same fields, palette, tables)."""
    ctx["run"] = Run(poles=2)
    ctx["plain"] = Run()
    ctx["a"] = _client(ctx, kernel_cache)
    ctx["b"] = _client(ctx, kernel_cache)
    ctx["a"].ok(P.INIT, ctx["run"].init_payload())
    ctx["b"].ok(P.INIT, ctx["plain"].init_payload())


@given("two helpers on the reference device with the same synthetic run")
def _g_two(ctx, kernel_cache):
    """Two reference helpers with the same run."""
    ctx["run"] = Run()
    for k in ("a", "b"):
        ctx[k] = _client(ctx, kernel_cache)
        ctx[k].ok(P.INIT, ctx["run"].init_payload())


@given(
    "two helpers on the reference device with the same synthetic run "
    "and a phasor list of 20 channels at 3 frequencies"
)
def _g_two_list(ctx, kernel_cache):
    """Two reference helpers, each with the run and the same phasor list."""
    _g_two(ctx, kernel_cache)
    payload, ctx["freqs"] = _list_payload(ctx["run"])
    for k in ("a", "b"):
        ctx["lid"] = struct.unpack("<I", ctx[k].ok(P.ADD_LIST, payload))[0]


@given("a helper on the eGPU and one on the reference device with the same synthetic run and a phasor list")
def _g_gpu_ref(ctx, kernel_cache):
    """An eGPU helper ("a") and a reference helper ("b") with the run and the same list."""
    _gpu_and_reference(ctx, kernel_cache, 0)


def _gpu_and_reference(ctx, kernel_cache, poles):
    """An eGPU helper ("a") and a reference helper ("b") with the run (`poles` poles) and the same list."""
    ctx["run"] = Run(poles=poles)
    ctx["a"] = _client(ctx, kernel_cache, "tinygpu")
    ctx["b"] = _client(ctx, kernel_cache)
    payload, ctx["freqs"] = _list_payload(ctx["run"])
    for k in ("a", "b"):
        ctx[k].ok(P.INIT, ctx["run"].init_payload())
        ctx["lid"] = struct.unpack("<I", ctx[k].ok(P.ADD_LIST, payload))[0]


@given(
    "a helper on the eGPU and one on the reference device with the same synthetic wideband run "
    "and a phasor list"
)
def _g_gpu_ref_wide(ctx, kernel_cache):
    """As the constant run's given, with 2 poles."""
    _gpu_and_reference(ctx, kernel_cache, 2)


# ---- whens --------------------------------------------------------------------------------
@when("the six fields are read back")
def _w_read(ctx):
    """FIELD x 6."""
    ctx["got"] = fields(ctx["a"], ctx["run"].nodes)


@when("one runs 10 steps in one STEP and the other 10 STEPs of 1 step")
def _w_chunks(ctx):
    """a: one STEP of 10; b: ten STEPs of 1 (the counter restarts each STEP, as the C++ side zeroes it)."""
    run = ctx["run"]
    ctx["wa"] = step(ctx["a"], run, run.port_table(), 0, 10)
    w = run.port_table()
    logs = []
    for s in range(10):
        w = step(ctx["b"], run, w, s, 1)
        logs.append(w[4 + 8 * 2 + 64 * 2])  # row 0 of b's log: E of the driven port after step s
    ctx["blog"] = np.array(logs, np.float32)
    ctx["wb"] = w


@when("it runs 5 steps in one STEP")
def _w_five(ctx):
    """One STEP of 5."""
    ctx["w"] = step(ctx["a"], ctx["run"], ctx["run"].port_table(), 0, 5)


@when("one queues a sample and then steps, and the other takes the sample, reads the phasors, then steps")
def _w_queue(ctx):
    """a: ACCUM then STEP (the sample runs at the start of the STEP); b: ACCUM, PHASORS (runs it at once),
    STEP."""
    run, lid = ctx["run"], ctx["lid"]
    for k in ("a", "b"):
        ctx[k].ok(P.ACCUM, struct.pack("<I", lid), _trig(ctx["freqs"], 0).tobytes())
        if k == "b":
            ctx[k].ok(P.PHASORS, struct.pack("<I", lid))
        step(ctx[k], run, run.port_table(), 0, 4)
        ctx[k].ok(P.ACCUM, struct.pack("<I", lid), _trig(ctx["freqs"], 1).tobytes())
        ctx["ph_" + k] = ctx[k].ok(P.PHASORS, struct.pack("<I", lid))


@when("it runs 5 steps, saves, runs 5 more, restores the save and runs the same 5 again")
def _w_ckpt(ctx):
    """Steps, SAVE, steps (A), RESTORE, the same steps (B)."""
    run, cl = ctx["run"], ctx["a"]
    w = step(cl, run, run.port_table(), 0, 5)
    saved = cl.ok(P.SAVE)
    ctx["saved"] = saved
    wa = step(cl, run, w, 5, 5)
    fa = fields(cl, run.nodes)
    cl.ok(P.RESTORE, saved)
    wsaved = np.frombuffer(saved[-4 * run.port_words_n :], np.float32).copy()
    wb = step(cl, run, wsaved, 5, 5)
    fb = fields(cl, run.nodes)
    ctx["pair"] = (fa, wa, fb, wb)


@when("both run 20 steps in one STEP")
def _w_twenty(ctx):
    """One STEP of 20 on each helper."""
    for k, run in (("a", ctx["run"]), ("b", ctx["plain"])):
        step(ctx[k], run, run.port_table(), 0, 20)


@when("it is asked to step before INIT")
def _w_early(ctx):
    """STEP with no run."""
    ctx["reply"] = ctx["a"].call(P.STEP, struct.pack("<I", 1))


@when("both run 3 submissions of 64 steps with a phasor sample before each")
def _w_gpu(ctx):
    """The same requests to the eGPU helper and the reference helper."""
    run, lid = ctx["run"], ctx["lid"]
    for k in ("a", "b"):
        w = run.port_table()
        for sub in range(3):
            ctx[k].ok(P.ACCUM, struct.pack("<I", lid), _trig(ctx["freqs"], sub).tobytes())
            w = step(ctx[k], run, w, 64 * sub, 64)
        ctx["w_" + k] = w
        ctx["f_" + k] = fields(ctx[k], run.nodes)
        ctx["ph_" + k] = ctx[k].ok(P.PHASORS, struct.pack("<I", lid))
        ctx["state_" + k] = None


# ---- thens --------------------------------------------------------------------------------
@when("it is sent HELLO")
def _w_hello(ctx):
    """HELLO, keeping the reply."""
    ctx["reply"] = ctx["a"].call(P.HELLO)


@when("it runs one submission of 64 steps")
def _w_one_chunk(ctx):
    """One STEP of 64 steps."""
    step(ctx["a"], ctx["run"], ctx["run"].port_table(), 0, 64)


@then("the reply is an error telling to run the TinyGPU setup")
def _t_no_setup(ctx):
    """ERROR, naming the setup."""
    status, payload = ctx["reply"]
    assert status == P.ERROR
    assert "run the TinyGPU setup" in payload.decode()


@then("the helper has exited within 10 seconds")
def _t_exited(ctx):
    """The process ended with a failure status."""
    assert ctx["a"].proc.wait(timeout=10) != 0


@then("the helper's only child is its watcher (tinygrad's Docker compile server is never started)")
def _t_no_children(ctx):
    """pgrep -P lists one child of the helper: the watcher HELLO names (a fork of the helper, watchdog.py)."""
    import json

    watcher = json.loads(ctx["a"].ok(P.HELLO).decode())["watcher"]
    r = subprocess.run(["pgrep", "-P", str(ctx["a"].proc.pid)], capture_output=True, text=True)
    assert [int(p) for p in r.stdout.split()] == [watcher], f"children: {r.stdout.split()}"


@then("they equal the fields that were sent, bit for bit")
def _t_same_fields(ctx):
    """Read back == sent."""
    for got, sent in zip(ctx["got"], ctx["run"].fields):
        assert got.tobytes() == sent.tobytes()


@then("HELLO names the reference backend")
def _t_hello(ctx):
    """HELLO's backend."""
    import json

    assert json.loads(ctx["a"].ok(P.HELLO).decode())["backend"] == "reference"


@then("the fields of both are identical bit for bit")
def _t_chunks_fields(ctx):
    """One STEP of 10 == ten of 1."""
    fa, fb = fields(ctx["a"], ctx["run"].nodes), fields(ctx["b"], ctx["run"].nodes)
    assert all(x.tobytes() == y.tobytes() for x, y in zip(fa, fb))


@then("the driven port's logged E rows and its inductor state are identical")
def _t_chunks_log(ctx):
    """a's ten log rows == the row 0 of each of b's STEPs; the port state words agree."""
    wa, wb = ctx["wa"], ctx["wb"]
    log_a = wa[4 + 8 * 2 + 64 * 2 :][0:20:2]
    assert log_a.tobytes() == ctx["blog"].tobytes()
    assert wa[4 + 6 : 4 + 8].tobytes() == wb[4 + 6 : 4 + 8].tobytes()


@then("every field component differs from what was sent")
def _t_changed(ctx):
    """The step did something to every component."""
    got = fields(ctx["a"], ctx["run"].nodes)
    for g, s in zip(got, ctx["run"].fields):
        assert g.tobytes() != s.tobytes()


@then("the port words' counter reads 5")
def _t_counter(ctx):
    """Word 0 counts the steps of the submission."""
    assert ctx["w"].view(np.uint32)[0] == 5


@then("both lists' phasors are identical bit for bit after a second sample each")
def _t_queue(ctx):
    """Queued == at once."""
    assert ctx["ph_a"] == ctx["ph_b"]


@then("the fields and port words after both continuations are identical bit for bit")
def _t_ckpt(ctx):
    """A == B."""
    fa, wa, fb, wb = ctx["pair"]
    assert all(x.tobytes() == y.tobytes() for x, y in zip(fa, fb))
    assert wa.tobytes() == wb.tobytes()


@then("the save holds the six fields, psi, the pole state and the port words, in that order")
def _t_save_layout(ctx):
    """SAVE's length is 6 fields + psi + pole state + port words, and the pole state (between psi and the
    words) is not all zero after 5 steps (the poles were advanced)."""
    run, saved = ctx["run"], ctx["saved"]
    state = run.disp[1]
    assert len(saved) == 4 * (6 * run.nodes + run.psi_floats + state + run.port_words_n)
    at = 4 * (6 * run.nodes + run.psi_floats)
    s = np.frombuffer(saved[at : at + 4 * state], np.float32)
    assert np.isfinite(s).all() and np.any(s != 0)


@then("every E component differs between the two and every H component too")
def _t_poles_act(ctx):
    """The pole terms reach E (and through it H) on the dispersive edges."""
    fa, fb = fields(ctx["a"], ctx["run"].nodes), fields(ctx["b"], ctx["run"].nodes)
    assert all(np.isfinite(f).all() for f in fa)
    assert all(x.tobytes() != y.tobytes() for x, y in zip(fa, fb))


@then("the reply is an error saying INIT comes first")
def _t_early(ctx):
    """STEP before INIT."""
    status, payload = ctx["reply"]
    assert status == P.ERROR and b"INIT first" in payload


@then("after INIT, a STEP of 65 steps is refused as more than a submission holds")
def _t_65(ctx):
    """65 > kMaxStepsPerSubmit."""
    ctx["run"] = Run()
    ctx["a"].ok(P.INIT, ctx["run"].init_payload())
    status, payload = ctx["a"].call(P.STEP, struct.pack("<I", 65), ctx["run"].port_table().tobytes())
    assert status == P.ERROR and b"1 to 64" in payload


@then("a STEP with the wrong number of port words is refused naming the expected size")
def _t_words(ctx):
    """Port words of the wrong length."""
    status, payload = ctx["a"].call(P.STEP, struct.pack("<I", 1), b"\0" * 8)
    assert status == P.ERROR and str(4 * ctx["run"].port_words_n).encode() in payload


@then("a phasor list with a channel outside the grid is refused")
def _t_bad_list(ctx):
    """A node past the grid."""
    bad = struct.pack("<II", 1, 1) + struct.pack("<II", 0, ctx["run"].nodes)
    status, payload = ctx["a"].call(P.ADD_LIST, bad)
    assert status == P.ERROR and b"outside" in payload


@then("the fields, the port words and the phasors are identical bit for bit")
def _t_gpu(ctx):
    """eGPU == reference (the CPML psi feeds the fields, so a psi difference shows there); the run stayed
    finite, so the comparison is of numbers, not of NaN encodings."""
    assert all(np.isfinite(f).all() for f in ctx["f_b"])
    assert all(x.tobytes() == y.tobytes() for x, y in zip(ctx["f_a"], ctx["f_b"]))
    assert ctx["w_a"].tobytes() == ctx["w_b"].tobytes()
    assert ctx["ph_a"] == ctx["ph_b"]
