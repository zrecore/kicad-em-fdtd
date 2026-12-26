"""Where the helper's kernels run: one interface, two implementations.

- ReferenceDevice: the kernels' plain-C++ build (kernels.reference_library) on host memory through ctypes. No
  GPU
  and no tinygrad: the hardware-free reference the tests and the C++ engine's scenarios use, bit-identical to
  the
  GPU because both are built without FMA contraction (docs/PLAN.md, "TinyGPU back end", advisor change 2).
- TinyGpuDevice: an NVIDIA eGPU through tinygrad 0.14.0 and TinyGPU. A run is one chained compute queue (exec
  after exec, no barrier between: the spike showed it equals per-call launches bit for bit,
  out/tinygpu-spike/RESULT.md); buffers the host reads every run (the ports words) live in host memory.
"""

import ctypes

from . import kernels as K

LOCAL = 256  # threads per block, written into the kernels (blockDim reads 0 under tinygrad's NV runtime)


class Device:
    """A place to keep buffers and run kernels. Handles are opaque; launches are (kernel name, [handles],
    elements) and run in order, each one thread per element."""

    backend = "?"
    name = "?"
    arch = "?"
    vram_bytes = 0

    def alloc(self, nbytes, host=False):
        """A zeroed buffer of nbytes; `host` asks for memory the host reads without a copy (if the device has
        it)."""
        raise NotImplementedError

    def write(self, handle, data, offset=0):
        """Copies the bytes-like data into the buffer from byte `offset` on."""
        raise NotImplementedError

    def read(self, handle, nbytes):
        """The buffer's first nbytes, after everything run so far has finished."""
        raise NotImplementedError

    def run(self, launches):
        """Runs the launches in order and returns once they are queued (read() waits for them)."""
        raise NotImplementedError

    def info(self):
        """What HELLO reports: backend, name, arch, vram_bytes and the tinygrad version (or None)."""
        return {
            "backend": self.backend,
            "name": self.name,
            "arch": self.arch,
            "vram_bytes": self.vram_bytes,
            "tinygrad": None,
        }

    def close(self):
        """Gives the device back (the GPU's GSP is torn down when the process exits)."""


class ReferenceDevice(Device):
    """The kernels' C++ build on host memory (ctypes arrays: no numpy, so any Python 3.9+ runs it), launched
    through ctypes."""

    backend = "reference"
    name = "reference (CPU, the TinyGPU kernels' C++ build)"
    arch = "reference"

    def __init__(self, cache):
        """Builds or loads the reference library from `cache`."""
        self.lib = ctypes.CDLL(str(K.reference_library(cache)))
        self.fn = {name: getattr(self.lib, "run_" + name) for name in K.KERNELS}
        for f in self.fn.values():
            f.restype = None

    def alloc(self, nbytes, host=False):
        """A zeroed host array standing for a device buffer: 8-byte words, so floats and words are aligned."""
        return (ctypes.c_uint64 * ((max(int(nbytes), 4) + 7) // 8))()

    def write(self, handle, data, offset=0):
        """Copies data (bytes-like) into the array at byte `offset`; raises if it does not fit."""
        b = bytes(memoryview(data).cast("B"))
        if offset + len(b) > ctypes.sizeof(handle):
            raise ValueError(
                f"write of {len(b)} bytes at {offset} past a {ctypes.sizeof(handle)}-byte buffer"
            )
        ctypes.memmove(ctypes.addressof(handle) + offset, b, len(b))

    def read(self, handle, nbytes):
        """The array's first nbytes."""
        return ctypes.string_at(ctypes.addressof(handle), int(nbytes))

    def run(self, launches):
        """Calls each kernel's run_ entry once, in order (each loops over its elements)."""
        for name, bufs, elements in launches:
            args = [ctypes.c_void_p(ctypes.addressof(b)) for b in bufs] + [ctypes.c_uint(int(elements))]
            self.fn[name](*args)


class TinyGpuDevice(Device):
    """An NVIDIA eGPU through tinygrad 0.14.0's NV runtime and TinyGPU."""

    backend = "tinygpu"

    def __init__(self, cache):
        """Reads the cubins setup compiled (FileNotFoundError at once, before the card is touched, when there
        are none: a run never compiles), then opens the card (boots its GSP; one process at a time) and
        loads them. Raises RuntimeError if the card is not the architecture setup compiled for."""
        arch = K.recorded_arch(cache)
        libs = K.load_cubins(cache, arch)
        from tinygrad.device import BufferSpec, TinyELF
        from tinygrad.device import Device as TgDevice
        from tinygrad.helpers import Target

        self._spec = BufferSpec
        self.dev = TgDevice["NV"]
        impl = self.dev.iface.dev_impl
        self.arch = self.dev.arch
        if self.arch != arch:
            raise RuntimeError(
                f"the card is {self.arch} but setup compiled for {arch}: run the TinyGPU setup again"
            )
        self.name = "NVIDIA {} (TinyGPU)".format(getattr(impl, "chip_name", "GPU"))
        self.vram_bytes = int(getattr(impl, "vram_size", 0))
        self._renderer_without_compiler()
        self.prg = {n: self.dev.runtime(TinyELF(lib, n, Target("NV"), ())) for n, lib in libs.items()}
        for n, p in self.prg.items():
            if getattr(p, "max_threads", LOCAL) < LOCAL:  # a raw queue skips NVProgram.__call__'s own check
                raise RuntimeError(f"kernel {n} allows {p.max_threads} threads per block, fewer than {LOCAL}")
        self._host = set()

    def _renderer_without_compiler(self):
        """Gives the device a renderer that has no compiler, before any program is loaded. tinygrad 0.14.0's
        NVProgram reads dev.renderer (only to ask whether it is NAK); building the default CUDA renderer
        constructs an NVRTCCompiler, which on macOS starts a Docker compile server (compiler_cuda.py) in every
        run, though nothing is compiled. A run must not need Docker (docs/PLAN.md, "TinyGPU back end"), so the
        renderer cache gets a CUDARenderer that is never initialized. Raises RuntimeError if tinygrad would
        still pick another renderer (a DEV or NV_* setting)."""
        from tinygrad.helpers import DEV
        from tinygrad.renderer.cstyle import CUDARenderer

        placeholder = CUDARenderer.__new__(CUDARenderer)  # no __init__: no compiler, no Docker
        self.dev.cached_renderer[(CUDARenderer, DEV.target("NV", arch=self.arch))] = placeholder
        if self.dev.renderer is not placeholder:
            raise RuntimeError("tinygrad chose another renderer for NV (is DEV or an NV_* variable set?)")

    def info(self):
        """HELLO's dict, with tinygrad's version."""
        import importlib.metadata

        d = super().info()
        d["tinygrad"] = importlib.metadata.version("tinygrad")
        return d

    def alloc(self, nbytes, host=False):
        """A device buffer, or host memory the GPU reaches (host=True: read without a DMA), zeroed."""
        n = max(int(nbytes), 4)
        b = self.dev.allocator.alloc(n, self._spec(host=True)) if host else self.dev.allocator.alloc(n)
        if host:
            self._host.add(id(b))
        self.write(b, bytes(n))
        return b

    def write(self, handle, data, offset=0):
        """Host memory: a plain copy; device memory: tinygrad's staged copy (ordered after queued work)."""
        mv = memoryview(data).cast("B")
        if id(handle) in self._host:
            self.dev.synchronize()
            view = handle.cpu_view().view(fmt="B")
            view[offset : offset + len(mv)] = mv
        elif offset == 0:
            self.dev.allocator._copyin(handle, mv)
        else:
            raise ValueError("partial writes go to host buffers only")

    def read(self, handle, nbytes):
        """Waits for queued work, then reads host memory directly or copies device memory out."""
        self.dev.synchronize()
        if id(handle) in self._host:
            return bytes(handle.cpu_view().view(fmt="B")[:nbytes])
        out = bytearray(nbytes)
        self.dev.allocator._copyout(memoryview(out), handle)
        return bytes(out)

    def run(self, launches):
        """One chained queue: every launch after the previous one, one submission (at most a few hundred
        launches, far below the ~6500 the kernel-argument ring holds between synchronizations)."""
        d = self.dev
        q = d.hw_compute_queue_t().wait(d.timeline_signal, d.timeline_value - 1).memory_barrier()
        for name, bufs, elements in launches:
            prg = self.prg[name]
            groups = (int(elements) + LOCAL - 1) // LOCAL
            if groups:
                q.exec(prg, prg.fill_kernargs(tuple(bufs)), (groups, 1, 1), (LOCAL, 1, 1))
        q.signal(d.timeline_signal, d.next_timeline()).submit(d)


def open_device(backend, cache):
    """The device for `backend` ("tinygpu" or "reference")."""
    if backend == "reference":
        return ReferenceDevice(cache)
    if backend == "tinygpu":
        return TinyGpuDevice(cache)
    raise ValueError(f"unknown backend {backend!r} (tinygpu or reference)")


# NVIDIA device ids that tinygrad 0.14.0's NV runtime accepts (ops_nv.py:560: GA10x, AD10x, GB20x).
NV_DEVICES = ((0xFF00, (0x2200, 0x2400, 0x2500, 0x2600, 0x2700, 0x2800, 0x2B00, 0x2C00, 0x2D00, 0x2F00)),)


def probe():
    """The TinyGPU-reachable NVIDIA cards, found by an IOKit scan without opening any (the farm lists devices
    before every job; opening one would boot its GSP, collide with a running job on tinygrad's non-waiting
    lock, or make ensure_app() restart the TinyGPU server). Returns a list of {"vendor", "device"} hex
    strings; empty when tinygrad is not installed."""
    try:
        from tinygrad.runtime.support.system import System
    except Exception:  # noqa: BLE001 (no tinygrad: nothing to list)
        return []
    found = System.pci_scan_bus(0x10DE, NV_DEVICES, 0x03)
    return [{"vendor": "10de", "device": s.split(":")[1] if ":" in s else s} for s in found]
