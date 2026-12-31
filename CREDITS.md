# Credits and third-party notices

kicad-em-fdtd is MIT-licensed (see `LICENSE`). It stands on the work below. License texts for everything
linked into a release binary ship in the release archive under `share/doc/emfdtd/licenses/`. The decisions
behind each choice, and what was and was not checked, are in `docs/PLAN.md` (Licensing, References).

## Libraries in the binary

| Component | Version | License | Copyright |
|---|---|---|---|
| [Dear ImGui](https://github.com/ocornut/imgui) (with its bundled `stb_rect_pack`, `stb_textedit`, `stb_truetype`) | 1.91.9 | MIT | 2014-2025 Omar Cornut |
| [GLFW](https://www.glfw.org) | 3.4 | zlib/libpng | 2002-2006 Marcus Geelnard, 2006-2019 Camilla Löwy |
| [nlohmann/json](https://github.com/nlohmann/json) | 3.12.0 | MIT | 2013-2025 Niels Lohmann |
| [AccessKit](https://github.com/AccessKit/accesskit-c) C bindings (prebuilt; macOS only for now) | 0.23.2 | MIT OR Apache-2.0, plus BSD-3-Clause for Chromium-derived code | The AccessKit contributors; The Chromium Authors |

## Runtime, not bundled

[Vulkan loader](https://github.com/KhronosGroup/Vulkan-Loader) (Apache-2.0) and
[MoltenVK](https://github.com/KhronosGroup/MoltenVK) (Apache-2.0) are installed by the user (Homebrew on
macOS). If a future release bundles them, their license and NOTICE files must ship with it.

The optional TinyGPU back end (an NVIDIA eGPU on a Mac; `docs/tinygpu.md`) uses
[tinygrad](https://github.com/tinygrad/tinygrad) 0.14.0 (MIT, the tiny corp) as a runtime dependency, installed by
the user into its own Python environment. The TinyGPU.app driver (no license stated, signed by tinygrad, Corp.),
NVIDIA's GSP firmware and tinygrad's CUDA compiler image are fetched by the user's machine at setup; this project
does not ship or redistribute any of them. The power page's control IDs and struct offsets come from NVIDIA's
[open-gpu-kernel-modules](https://github.com/NVIDIA/open-gpu-kernel-modules) headers `cl00de.h` and
`ctrl2080internal.h` (MIT, NVIDIA CORPORATION & AFFILIATES): interface constants only, no code copied, the headers
not redistributed.

## Build and test only (not shipped)

[Catch2](https://github.com/catchorg/Catch2) (BSL-1.0), [shaderc / glslc](https://github.com/google/shaderc)
(Apache-2.0), Vulkan-Headers (Apache-2.0 OR MIT), pytest, pytest-bdd and ruff (MIT), and
[NumPy](https://numpy.org) (BSD-3-Clause; its wheels bundle OpenBLAS, BSD-3-Clause, and the GCC Fortran runtime,
GPL-3.0 with the GCC Runtime Library Exception) for the Gerber tools in `scripts/gerber/`, and
[Shapely](https://github.com/shapely/shapely) (BSD-3-Clause; its wheels bundle GEOS, LGPL-2.1, as a shared library)
for the Eagle board converter in `scripts/eagle/`. The NanoVNA V2 reader
(`scripts/vna/`) uses [pyserial](https://github.com/pyserial/pyserial) (BSD-3-Clause) when it is installed.
The KiCAD plugin uses [kicad-python](https://gitlab.com/kicad/code/kicad-python) (MIT).
The experimental Intel Mac TinyGPU path keeps three patches to tinygrad's TinyGPU driver source in
`scripts/tinygpu/intel/patches/`, MIT like the files they modify, with tinygrad's notice (Copyright (c) 2024, the
tiny corp) in that folder; the user applies them to their own tinygrad checkout and builds the driver, and no
TinyGPU.app or built binary is shipped.
Local builds use [ccache](https://ccache.dev) (GPL-3.0-or-later) as a compiler cache when it is installed; it only
runs the compiler and is never linked or shipped. [ShellCheck](https://www.shellcheck.net) (GPL-3.0) lints our shell
scripts in development and CI; it only reads them and is never linked or shipped.
Fuzz testing (`docs/fuzzing.md`) uses [libFuzzer](https://llvm.org/docs/LibFuzzer.html), part of LLVM's compiler-rt
(Apache-2.0 with LLVM Exceptions), linked only into the hand-built `fuzz_*` executables, and
[Hypothesis](https://hypothesis.works) (MPL-2.0) for the farm protocol's property tests; neither is shipped.

## Methods

The solver is written from the published papers listed in `docs/PLAN.md`, References (each with a DOI):
Yee (1966) for the FDTD scheme, Roden and Gedney (2000) for the CPML boundary, Sui et al. (1992) and
Piket-May et al. (1994) for lumped ports, Maloney and Smith (1992) for thin sheets, Monk and Suli (1994) for
non-uniform grids, Furse (2000) for the running DFT, Kruger and Westermann (2003) for volume rendering, and
others. Color-blind-safe field colors follow Wong, "Points of view: Color blindness", Nature Methods 8:441
(2011), doi:10.1038/nmeth.1618 (Okabe-Ito palette).

**Clean-room acknowledgement.** openEMS, MEEP and gprMax (all GPL) were used only as behavioral references
for validation, through their documentation and by running them. No code was copied, translated or used as an
implementation template.

## Data

- **Fabrication stackups** (`data/fab_profiles.json`): published specifications of
  [OSH Park](https://docs.oshpark.com/services/) and [PCBWay](https://www.pcbway.com/capabilities.html).
  Laminate values come from the Kingboard KB-6167F and Isola FR408HR datasheets that OSH Park links. Every
  value the fabricator does not publish is marked `assumed` in the file. Fabricator and material names belong
  to their owners and appear only to identify the published data.
- **Radio bands and channels** (`data/radio_profiles.json`): each profile names its source and whether it
  was verified.

- **Color maps** (`data/colormaps.json`): viridis, magma, inferno and plasma, the matplotlib colormaps by
  Nathaniel J. Smith, Stefan van der Walt and (viridis) Eric Firing, from
  [BIDS/colormap](https://github.com/BIDS/colormap). Released under CC0 1.0 (public domain dedication, stated in
  the header of the source file); they ask for credit, given here. Data only, regenerated by
  `scripts/make_colormaps.py`; no code from that project is used.

## Contributing a credit

Add a dependency to the table above and to the Licensing table in `docs/PLAN.md`, and make
`cmake/Package.cmake` install its license file.
