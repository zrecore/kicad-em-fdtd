"""Building the TinyGPU back end's kernels (src/fdtd_tg/kernels/fdtd_step.cu) in their two forms, cached by
the hash of their source and build options:

- CUDA cubins, one module per kernel, compiled by tinygrad's nvcc (Docker) with --fmad=false. Only `setup`
  compiles; a run that finds no cubin fails with a message instead of starting Docker (docs/PLAN.md, "TinyGPU
  back end", advisor change 6).
- The hardware-free reference: the same source as plain C++ (FDTD_TG_REFERENCE) in one shared library, built
  with the system compiler and -ffp-contract=off, loaded through ctypes.
"""

import hashlib
import json
import os
import pathlib
import subprocess
import tempfile

# The kernels, in the order a step runs them, and the accumulator. Each becomes its own CUDA module. A
# wideband dielectric run takes fdtd_e_disp (the pole terms) in place of fdtd_e.
KERNELS = ("fdtd_h", "fdtd_e", "fdtd_e_disp", "fdtd_ports", "fdtd_counter", "fdtd_accum")
# The define that selects one kernel in fdtd_step.cu.
DEFINE = {
    "fdtd_h": "FDTD_TG_KERNEL_H",
    "fdtd_e": "FDTD_TG_KERNEL_E",
    "fdtd_e_disp": "FDTD_TG_KERNEL_E_DISP",
    "fdtd_ports": "FDTD_TG_KERNEL_PORTS",
    "fdtd_counter": "FDTD_TG_KERNEL_COUNTER",
    "fdtd_accum": "FDTD_TG_KERNEL_ACCUM",
}
NVCC_OPTIONS = ("--fmad=false",)
REFERENCE_FLAGS = ("-std=c++17", "-O2", "-ffp-contract=off", "-fno-strict-aliasing", "-shared", "-fPIC")


def _candidates(here):
    """Where fdtd_step.cu and fdtd_params.h may be, relative to this package: the installed layout
    (share/emfdtd/tinygpu/{kernels,shared}) first, then the source tree (src/fdtd_tg/kernels, src/shared)."""
    return [
        (here.parent / "kernels", here.parent / "shared"),
        (here.parent.parent / "kernels", here.parent.parent.parent / "shared"),
    ]


def source():
    """The kernel source as the compilers see it: fdtd_params.h, then fdtd_step.cu. Raises FileNotFoundError
    naming the places searched."""
    here = pathlib.Path(__file__).resolve().parent
    for kdir, sdir in _candidates(here):
        k, s = kdir / "fdtd_step.cu", sdir / "fdtd_params.h"
        if k.is_file() and s.is_file():
            return s.read_text() + "\n" + k.read_text()
    raise FileNotFoundError(f"fdtd_step.cu and fdtd_params.h not found near {here}")


def default_cache_dir():
    """The kernel cache: $EMFDTD_TINYGPU_CACHE, else ~/Library/Caches/emfdtd/tinygpu (macOS) or
    ~/.cache/emfdtd/tinygpu."""
    if os.environ.get("EMFDTD_TINYGPU_CACHE"):
        return pathlib.Path(os.environ["EMFDTD_TINYGPU_CACHE"])
    base = "~/Library/Caches" if os.uname().sysname == "Darwin" else "~/.cache"
    return pathlib.Path(os.path.expanduser(base)) / "emfdtd" / "tinygpu"


def _key(*parts):
    """A short stable hash of the parts (strings)."""
    return hashlib.sha256("\x00".join(parts).encode()).hexdigest()[:16]


def cubin_path(cache, name, arch, src):
    """Where the cubin of kernel `name` for `arch` built from `src` is cached."""
    return pathlib.Path(cache) / (f"{name}_{arch}_{_key(src, name, arch, *NVCC_OPTIONS)}.cubin")


def compile_cubins(cache, arch):
    """Compiles every kernel for `arch` (for example "sm_89") into the cache with tinygrad's nvcc and
    --fmad=false; returns their paths. Needs Docker and tinygrad's nvcc shim on PATH (docs/tinygpu.md)."""
    from tinygrad.runtime.support.compiler_cuda import NVCCCompiler

    src = source()
    compiler = NVCCCompiler(arch, ptx=False, extra_options=list(NVCC_OPTIONS))
    pathlib.Path(cache).mkdir(parents=True, exist_ok=True)
    paths = {}
    for name in KERNELS:
        out = cubin_path(cache, name, arch, src)
        if not out.is_file():
            lib = compiler.compile(f"#define {DEFINE[name]}\n{src}")
            tmp = out.with_suffix(".tmp")
            tmp.write_bytes(lib)
            tmp.replace(out)
        paths[name] = out
    return paths


DEVICE_RECORD = (
    "devices.json"  # what setup learned about the card (name, arch, VRAM), read by --probe and runs
)


def read_record(cache):
    """What setup recorded about the card in `cache` (a dict; empty before setup)."""
    path = pathlib.Path(cache) / DEVICE_RECORD
    return json.loads(path.read_text()) if path.is_file() else {}


def recorded_arch(cache):
    """The architecture setup compiled the kernels for; raises FileNotFoundError telling to run setup when
    there is none (checked before the card is opened, so a run without setup fails at once)."""
    arch = read_record(cache).get("arch")
    if not arch:
        raise FileNotFoundError(
            f"no TinyGPU setup in {cache} (no {DEVICE_RECORD}): run the TinyGPU setup "
            "(python -m tinygpu_helper --setup)"
        )
    return arch


def load_cubins(cache, arch):
    """The cached cubins (bytes) of every kernel for `arch`; raises FileNotFoundError telling to run setup
    when one is missing (a run never compiles)."""
    src = source()
    libs = {}
    for name in KERNELS:
        p = cubin_path(cache, name, arch, src)
        if not p.is_file():
            raise FileNotFoundError(
                f"no compiled kernel {name} for {arch} in {cache}: run the TinyGPU setup "
                "(python -m tinygpu_helper --setup)"
            )
        libs[name] = p.read_bytes()
    return libs


def reference_library(cache, compiler=None):
    """Builds (once per source and compiler) the reference shared library and returns its path. `compiler` is
    the C++ compiler (default $CXX, else c++). Raises subprocess.CalledProcessError with the compiler's
    output."""
    cxx = compiler or os.environ.get("CXX", "c++")
    src = source()
    version = subprocess.run([cxx, "--version"], capture_output=True, text=True).stdout.splitlines()[:1]
    suffix = ".dylib" if os.uname().sysname == "Darwin" else ".so"
    out = pathlib.Path(cache) / (f"fdtd_tg_reference_{_key(src, cxx, *version, *REFERENCE_FLAGS)}{suffix}")
    if out.is_file():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=str(out.parent)) as d:
        cpp = pathlib.Path(d) / "fdtd_tg_reference.cpp"
        cpp.write_text("#define FDTD_TG_REFERENCE\n" + src)
        tmp = pathlib.Path(d) / out.name
        r = subprocess.run([cxx, *REFERENCE_FLAGS, str(cpp), "-o", str(tmp)], capture_output=True, text=True)
        if r.returncode:
            raise subprocess.CalledProcessError(r.returncode, r.args, r.stdout, r.stderr)
        tmp.replace(out)
    return out
