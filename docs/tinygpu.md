# Running the solver on an eGPU attached to a Mac (TinyGPU)

On an Apple silicon Mac, macOS has no driver that lets Vulkan or Metal use an external NVIDIA or AMD card. The one
way in is **TinyGPU**, tinygrad's Apple-approved DriverKit extension: it hands the card to tinygrad's Python runtime
and nothing else. This project's optional **TinyGPU back end** runs the same FDTD step as the Vulkan solver as CUDA
kernels launched through tinygrad, from a helper process the solver starts. The plan, the measurements behind it and
the decisions are in `docs/PLAN.md`, section "TinyGPU back end".

**Status (2026-12-25): being built.** What works today is marked *built*; the rest is *planned*.

| Piece | Status |
|---|---|
| TinyGPU driver, tinygrad 0.14.0, the card answering on this Mac | built: verified on an RTX 4060 Ti in a Sonnet Breakaway Box 650 OC over Thunderbolt 4 |
| Hand-written FDTD kernels through tinygrad's runtime | built as a prototype: 3365 to 3417 Mcells/s, bit-identical to a NumPy reference (`out/tinygpu-20261225/PROTOTYPE.md`, private) |
| The back end in `emfdtd` (`--device` on the eGPU, the window, checkpoints) | planned |
| The eGPU as a farm device | planned |

## What you need

- An Apple silicon Mac with a Thunderbolt 4/5 or USB4 port, macOS 13 or later.
- An NVIDIA card of the Ampere generation or newer (RTX 30, 40, 50) in a Thunderbolt eGPU enclosure with its own
  power supply. AMD RDNA3/4 cards work in tinygrad but are not part of this back end yet.
- Docker Desktop (it runs NVIDIA's compiler once, at setup) and Homebrew's Python 3.12.

## Setup (built; done by hand today)

1. **Install TinyGPU.app and approve its driver.**
   - Download tinygrad's signed build (the one tinygrad 0.14.0 pins):
     `https://github.com/tinygrad/tinygpu_releases/raw/c0d024f9ff0e1dc8fdf217f255da7101d91e8323/TinyGPU.zip`
     (sha256 `0c47285e2232643210555cf30ce08289b9e55da261c300e0c82e8448a359a21f`).
   - Unpack it and check it before running it:
     `codesign --verify --deep --strict TinyGPU.app` and `spctl -a -vv -t exec TinyGPU.app` (must say "Notarized
     Developer ID", "tinygrad, Corp.").
   - Copy it to `/Applications` and run `/Applications/TinyGPU.app/Contents/MacOS/TinyGPU install`.
   - In System Settings > General > Login Items & Extensions, click the ⓘ next to **Driver Extensions** and turn
     **TinyGPU** on (your password or Touch ID).
   - Check: `systemextensionsctl list | grep -i tiny` shows `[activated enabled]`.
   - TinyGPU.app has no license stated by its publisher; this project never redistributes it.
2. **A Python for tinygrad.** tinygrad's development branch removed the macOS TinyGPU path in September 2026 and its
   maintainers point users to the released version, so the back end pins **tinygrad 0.14.0** from PyPI by hash
   (0.15.0 no longer has TinyGPU):
   ```
   /opt/homebrew/opt/python@3.12/bin/python3.12 -m venv ~/emfdtd-tinygpu-venv
   ~/emfdtd-tinygpu-venv/bin/pip install --require-hashes -r src/fdtd_tg/py/requirements.txt
   ```
3. **NVIDIA's compiler, once.** tinygrad compiles CUDA with `nvcc` inside Docker (`extra/setup_nvcc_osx.sh` in
   tinygrad puts an `nvcc` shim in `~/.local/bin`). The back end compiles its kernels at setup, never during a run.
4. **Plug the eGPU in and switch it on.** System Information > Thunderbolt/USB should list the enclosure, and
   System Information > PCI the card with "Driver Installed: Yes".

A setup script (`scripts/tinygpu/setup.sh`) that does steps 2 and 3 and pre-seeds tinygrad's caches is *planned*.

## Things that bite

- **Do not run Python from a folder that contains a folder named `tinygrad`**: Python imports that folder instead of
  the installed package and `from tinygrad import Tensor` fails.
- **tinygrad reinstalls TinyGPU.app if its own download cache lacks the zip** (`~/Library/Caches/tinygrad/downloads/`),
  and on the way it stops a running TinyGPU server. Keep the zip there.
- **One process at a time owns the card.** A second process fails at once instead of waiting.
- **In hand-written CUDA kernels, `blockDim` and `gridDim` read 0** under tinygrad's runtime: the block size is
  written into the kernels.
- **The first run downloads NVIDIA's GSP firmware** (once); an offline first run fails.
- **There is no `nvidia-smi` on macOS**, so no power limit. Mind the 16-pin power connector of high-power cards on
  long unattended runs (docs/PLAN.md, section I of the hardware notes).

## Removing it

Turn TinyGPU off in System Settings > General > Login Items & Extensions > Driver Extensions, delete
`/Applications/TinyGPU.app` (macOS removes its driver with it), and delete the venv.
