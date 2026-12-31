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
    "devices.json"  # what setup learned about each card, keyed by its uuid (read by --probe and runs)
)
RECORD_SCHEMA = 2  # 1 (no "schema" key): one record for whatever card was attached, before per-card records
# The fields a record of schema 1 held; such a record is kept under "legacy" until `--adopt` gives it to a
# card.
LEGACY_FIELDS = ("name", "vram_bytes", "arch")


def read_records(cache):
    """Everything setup recorded in `cache`: {"cards": {uuid: record}, "legacy": the schema-1 record or None}.
    A schema-1 file (one record, no uuid: before 2026-12-26) belongs to no card until a person adopts it
    (`setup.sh --card UUID --adopt`): giving it to whatever card is attached is how a new card read as the old
    one (out/tinygpu-multi-20261226/PLAN.md, B4). Raises ValueError on a file that is not a JSON object."""
    path = pathlib.Path(cache) / DEVICE_RECORD
    if not path.is_file():
        return {"cards": {}, "legacy": None}
    doc = json.loads(path.read_text())
    if not isinstance(doc, dict):
        raise ValueError(f"{path} is not a JSON object")
    if "schema" not in doc:
        return {"cards": {}, "legacy": {k: doc[k] for k in LEGACY_FIELDS if k in doc} or None}
    cards = doc.get("cards") if isinstance(doc.get("cards"), dict) else {}
    return {
        "cards": {str(k): dict(v) for k, v in cards.items() if isinstance(v, dict)},
        "legacy": doc.get("legacy") or None,
    }


def card_record(cache, uuid):
    """What setup recorded about card `uuid` in `cache` ({} before setup)."""
    return dict(read_records(cache)["cards"].get(uuid, {}))


def _write_records(cache, records):
    """Writes the records (read_records' shape) atomically, as schema 2."""
    path = pathlib.Path(cache) / DEVICE_RECORD
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {"schema": RECORD_SCHEMA, "cards": records["cards"]}
    if records.get("legacy"):
        doc["legacy"] = records["legacy"]
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=True))
    tmp.replace(path)


def update_card_record(cache, uuid, fields):
    """Merges `fields` into card `uuid`'s record (a None value removes the field) and returns the record."""
    records = read_records(cache)
    rec = records["cards"].setdefault(uuid, {})
    for k, v in fields.items():
        if v is None:
            rec.pop(k, None)
        else:
            rec[k] = v
    _write_records(cache, records)
    return dict(rec)


def adopt_legacy(cache, uuid):
    """Gives the schema-1 record (name, VRAM, arch) to card `uuid` and drops it; returns the card's record.
    The one-time migration of a cache set up before 2026-12-26. Raises FileNotFoundError when there is none.
    """
    records = read_records(cache)
    legacy = records.get("legacy")
    if not legacy:
        raise FileNotFoundError(f"no record from before per-card records in {cache}: nothing to adopt")
    rec = records["cards"].setdefault(uuid, {})
    for k, v in legacy.items():
        rec.setdefault(k, v)
    records["legacy"] = None
    _write_records(cache, records)
    return dict(rec)


def rekey_record(cache, old, new):
    """Moves card `old`'s record (overrides, GPU UUID and all) to card `new` and returns it: the one-time
    migration of a record made under a uuid that followed the port, for a card that now lists under its
    enclosure's uuid (the Intel Mac's 746710de2803cb02 became ...aaaa, 2026-12-27; iokit's module docstring).
    Raises ValueError when `old` has no record, when `new` already has one with an arch (never overwritten),
    or when the two uuids name different PCI ids (characters 4 to 11: vendor and device)."""
    records = read_records(cache)
    rec = records["cards"].get(old)
    if not rec:
        raise ValueError(f"no record for card {old} in {cache}: nothing to adopt")
    if old[4:12] != new[4:12]:
        raise ValueError(f"card {old} (PCI {old[4:8]}:{old[8:12]}) is not the same model as {new}")
    if records["cards"].get(new, {}).get("arch"):
        raise ValueError(f"card {new} already has a record in {cache}; it is not replaced")
    records["cards"][new] = dict(records["cards"].get(new, {}), **rec)
    del records["cards"][old]
    _write_records(cache, records)
    return dict(records["cards"][new])


def port_keyed_records(cache, uuid, attached=()):
    """The uuids of records that may be card `uuid`'s from before its enclosure was found: same PCI ids,
    recorded with no enclosure (the uuid followed the port), not `uuid` itself and not an attached card's
    (`attached`: uuids). Sorted; for the probe's note, never adopted without a person (rekey_record)."""
    out = []
    for u, rec in read_records(cache)["cards"].items():
        if u != uuid and u not in attached and u[4:12] == uuid[4:12] and not rec.get("enclosure_uid"):
            out.append(u)
    return sorted(out)


def recorded_arch(cache, card=None):
    """The architecture setup compiled the kernels for: card `card`'s (a uuid), or the only recorded card's
    when `card` is None. Raises FileNotFoundError telling to run setup when there is none, or when `card` is
    None and several cards are recorded (checked before the card is opened, so a run without setup fails at
    once).
    """
    records = read_records(cache)
    cards = records["cards"]
    if card is None:
        if len(cards) > 1:
            raise FileNotFoundError(
                f"{len(cards)} cards are set up in {cache} ({', '.join(sorted(cards))}): say which (--card)"
            )
        rec = next(iter(cards.values()), {})
    else:
        rec = cards.get(card, {})
    arch = rec.get("arch")
    if not arch:
        who = f"card {card}" if card else "any card"
        hint = (
            f"; the record from before per-card records there is adopted by scripts/tinygpu/setup.sh "
            f"--card {card or 'UUID'} --adopt"
            if records.get("legacy")
            else ""
        )
        raise FileNotFoundError(
            f"no TinyGPU setup for {who} in {cache}{hint}: run the TinyGPU setup "
            f"(scripts/tinygpu/setup.sh --card {card or 'UUID'})"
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
