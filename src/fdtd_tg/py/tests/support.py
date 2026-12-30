"""Test support for the TinyGPU helper: a synthetic run (a small grid with a CPML, two materials and two
ports, laid out as src/fdtd/device_model.hpp lays a real one) and a client that talks to the helper over real
pipes. The physics of the kernels is checked from C++ against the Vulkan and CPU solvers (tests/tinygpu); here
the helper's protocol, its queueing and checkpoint semantics and its two devices' agreement are."""

import contextlib
import json
import os
import pathlib
import struct
import subprocess
import sys

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
PKG_ROOT = HERE.parent  # src/fdtd_tg/py, holding the tinygpu_helper package
sys.path.insert(0, str(PKG_ROOT))

from tinygpu_helper import protocol as P  # noqa: E402

PORT_HEADER, PORT_STRIDE, MAX_STEPS = 4, 8, 64
DISP_HEADER, MAX_POLES = 16, 4  # src/fdtd/device_model.hpp: kDispHeader, core::kMaxPoles


class Run:
    """A synthetic run: nn nodes per axis, `pml` CPML layers, two ports (one driven, one passive) and, with
    `poles`, the wideband dielectric: that many Debye poles on the lossy material's edges inside a box of the
    grid (the dispersion table and pole state of src/fdtd/device_model.hpp)."""

    def __init__(self, nn=(12, 10, 9), pml=2, seed=5, poles=0):
        """Builds every buffer's content with a fixed random seed (the same run every time)."""
        rng = np.random.default_rng(seed)
        self.nn, self.pml = nn, pml
        self.nodes = nn[0] * nn[1] * nn[2]
        cells = [n - 1 for n in nn]
        tables, off = [], 0
        ic, idd = [], []
        for a in range(3):
            ic.append(off)
            tables.append(
                np.full(cells[a], 1.0 / 1e-3, np.float32)
                * (1 + 0.05 * rng.random(cells[a]).astype(np.float32))
            )
            off += cells[a]
        for a in range(3):
            idd.append(off)
            tables.append(np.full(nn[a], 1.0 / 1e-3, np.float32))
            off += nn[a]
        bh, ah, be, ae = [], [], [], []
        if pml:
            for a in range(3):
                for kind, count, dest in (
                    ("b", cells[a], bh),
                    ("a", cells[a], ah),
                    ("b", nn[a], be),
                    ("a", nn[a], ae),
                ):
                    dest.append(off)
                    v = np.zeros(count, np.float32)
                    layer = np.r_[0:pml, count - pml : count]
                    v[layer] = (
                        (0.9 - 0.1 * rng.random(layer.size))
                        if kind == "b"
                        else (0.05 + 0.01 * rng.random(layer.size))
                    )
                    tables.append(v.astype(np.float32))
                    off += count
        else:
            bh = ah = be = ae = [0, 0, 0]
        self.tables = np.concatenate(tables).astype(np.float32)
        self.ports = [
            (nn[0] // 2, nn[1] // 2, nn[2] // 2, 2, True),
            (nn[0] // 2 + 1, nn[1] // 2, nn[2] // 2 - 1, 1, False),
        ]
        self.port_words_n = PORT_HEADER + PORT_STRIDE * 2 + 2 * MAX_STEPS * 2
        # dt/mu and cb times 1/cell (1000 per metre) near 0.25: a stable leapfrog (0.2 x 1000 = 200 gave NaN
        # within 8 steps, and GPU and CPU NaNs have different bits, which hid nothing but proved nothing).
        self.params = struct.pack(
            "<4If6I1I12I2I",
            nn[0],
            nn[1],
            nn[2],
            0,
            np.float32(2.5e-4),
            *ic,
            *idd,
            pml,
            *bh,
            *ah,
            *be,
            *ae,
            2,
            MAX_STEPS,
        )
        assert len(self.params) == 104
        self.palette = np.zeros(512, np.float32)
        self.palette[:4] = [1.0, 2.5e-4, 0.98, 1.0e-4]  # (ca, cb): vacuum-like and a lossy dielectric
        idx = rng.integers(0, 2, size=(self.nodes, 3)).astype(np.uint32)
        self.mat = (idx[:, 0] | (idx[:, 1] << 8) | (idx[:, 2] << 16)).astype(np.uint32)
        self.fields = [(rng.standard_normal(self.nodes) * 0.01).astype(np.float32) for _ in range(6)]
        self.psi_floats = sum(4 * 2 * pml * nn[u] * nn[v] for u, v in ((1, 2), (0, 2), (0, 1))) if pml else 1
        self.disp = self._dispersion(poles, idx) if poles else None

    def _dispersion(self, poles, idx):
        """The dispersion table for `poles` poles on palette entry 1 (the lossy material) inside the box of
        nodes 1 .. nn-2 per axis, and marks those edges' bits 24 + c in the material words; returns
        (table floats, pole state floats). g, c and d are chosen so the run stays finite: the kernels'
        arithmetic is checked against the Vulkan and CPU solvers from C++, here the helper's plumbing and its
        devices' agreement."""
        nn = self.nn
        lo, size = (1, 1, 1), tuple(n - 2 for n in nn)
        box_nodes = size[0] * size[1] * size[2]
        table = np.zeros(DISP_HEADER + MAX_POLES * 256, np.float32)
        words = table.view(np.uint32)
        words[0] = poles
        words[1:4] = lo
        words[4:7] = size
        words[7] = box_nodes
        g = [0.02, 0.3, 0.1, 0.05][:poles]
        table[8 : 8 + poles] = g
        table[12 : 12 + poles] = [50.0, 20.0, 10.0, 5.0][:poles]
        entry1 = DISP_HEADER + MAX_POLES * 1  # d_p of palette entry 1
        table[entry1 : entry1 + poles] = [0.01, 0.005, 0.002, 0.001][:poles]
        n = np.arange(self.nodes)
        ijk = (n % nn[0], (n // nn[0]) % nn[1], n // (nn[0] * nn[1]))
        inside = np.ones(self.nodes, bool)
        for a in range(3):
            inside &= (ijk[a] >= lo[a]) & (ijk[a] < lo[a] + size[a])
        for c in range(3):
            marked = inside & (idx[:, c] == 1)
            self.mat[marked] |= np.uint32(1 << (24 + c))
        return table, 3 * poles * box_nodes

    def port_table(self):
        """The ports buffer with its table and no waveform (counter zero)."""
        w = np.zeros(self.port_words_n, np.float32)
        u = w.view(np.uint32)
        for p, (i, j, k, comp, _rec) in enumerate(self.ports):
            e = PORT_HEADER + PORT_STRIDE * p
            u[e] = i + self.nn[0] * (j + self.nn[1] * k)
            u[e + 1] = comp
            w[e + 2], w[e + 4], w[e + 5] = 0.01, 0.002 if p == 0 else 0.0, 2.0
        return w

    def waveform(self, words, start, steps):
        """Fills the counter (zero) and the waveform rows of steps start..start+steps-1 (the driven port
        only)."""
        w = words.copy()
        w.view(np.uint32)[0] = 0
        wave = PORT_HEADER + PORT_STRIDE * 2
        for s in range(steps):
            t = start + s
            w[wave + 2 * s] = np.float32(np.sin(0.3 * t))
            w[wave + 2 * s + 1] = 0.0
        return w

    def init_payload(self, with_fields=True):
        """INIT's payload for this run."""
        lay = {
            "nodes": self.nodes,
            "nn": list(self.nn),
            "pml": self.pml,
            "portCount": 2,
            "portWords": self.port_words_n,
            "tableFloats": int(self.tables.size),
            "psiFloats": self.psi_floats,
            "dispCoefFloats": int(self.disp[0].size) if self.disp else 0,
            "dispStateFloats": self.disp[1] if self.disp else 0,
            "stepsPerSubmit": 64,
            "hasFields": with_fields,
        }
        j = json.dumps(lay).encode()
        parts = [
            struct.pack("<I", len(j)),
            j,
            self.params,
            self.mat.tobytes(),
            self.tables.tobytes(),
            self.palette.tobytes(),
            self.port_table().tobytes(),
        ]
        if self.disp:
            parts.append(self.disp[0].tobytes())
        if with_fields:
            parts += [f.tobytes() for f in self.fields]
        return b"".join(parts)


class Client:
    """emfdtd's side, in Python: starts the helper with a protocol pipe pair and a lifeline; sends frames."""

    def __init__(self, backend, cache, python=None, env=None, extra_args=()):
        """Starts `python -m tinygpu_helper --serve` on fresh pipes (protocol never on stdin/stdout), with the
        read end of a lifeline whose write end this object keeps (as emfdtd does); `env` adds variables and
        `extra_args` arguments (e.g. --orphan-grace)."""
        self.c2h_r, self.c2h_w = os.pipe()
        self.h2c_r, self.h2c_w = os.pipe()
        self.life_r, self.life_w = os.pipe()
        env = dict(os.environ, PYTHONPATH=str(PKG_ROOT), **(env or {}))
        self.proc = subprocess.Popen(
            [
                python or sys.executable,
                "-m",
                "tinygpu_helper",
                "--serve",
                "--fd-in",
                str(self.c2h_r),
                "--fd-out",
                str(self.h2c_w),
                "--fd-life",
                str(self.life_r),
                "--backend",
                backend,
                "--cache",
                str(cache),
                *extra_args,
            ],
            pass_fds=(self.c2h_r, self.h2c_w, self.life_r),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        os.close(self.c2h_r)
        os.close(self.h2c_w)
        os.close(self.life_r)

    def call(self, code, *parts, deadline_ms=0):
        """Sends one request (with a deadline in milliseconds, 0: none); returns (status, payload)."""
        P.write_request(self.c2h_w, code, deadline_ms, *parts)
        return P.read_frame(self.h2c_r)

    def cut_lifeline(self):
        """Closes the lifeline's write end, as the kernel does when emfdtd dies."""
        if self.life_w is not None:
            os.close(self.life_w)
            self.life_w = None

    def die(self):
        """Closes every pipe end emfdtd holds (requests, replies, lifeline), as its death does."""
        for name in ("c2h_w", "h2c_r"):
            fd = getattr(self, name)
            if fd is not None:
                os.close(fd)
                setattr(self, name, None)
        self.cut_lifeline()

    def ok(self, code, *parts):
        """Sends one request and returns its payload; fails the test with the helper's message on an error."""
        status, payload = self.call(code, *parts)
        assert status == P.OK, payload.decode(errors="replace")
        return payload

    def close(self):
        """QUIT, then waits for the helper to exit (only then is the lifeline cut, as emfdtd does: the watcher
        must not kill a helper on its way out); returns its exit status."""
        if self.c2h_w is None:
            return self.proc.returncode
        with contextlib.suppress(EOFError, OSError):
            self.call(P.QUIT)
        os.close(self.c2h_w)
        os.close(self.h2c_r)
        self.c2h_w = self.h2c_r = None
        try:
            status = self.proc.wait(timeout=60)
        finally:
            self.cut_lifeline()
        if self.proc.stderr:
            self.proc.stderr.close()
        return status


def port_words(run, payload):
    """The port words of a STEP reply: its first portWords floats (the card guard's words follow them,
    tinygpu_helper/guard.py)."""
    return np.frombuffer(payload[: 4 * run.port_words_n], np.float32).copy()


def step(client, run, words, start, steps):
    """One STEP of `steps` steps from step `start`; returns the port words after."""
    out = client.ok(P.STEP, struct.pack("<I", steps), run.waveform(words, start, steps).tobytes())
    return port_words(run, out)


def fields(client, nodes):
    """The six fields as float32 arrays."""
    return [np.frombuffer(client.ok(P.FIELD, struct.pack("<I", c)), np.float32).copy() for c in range(6)]
