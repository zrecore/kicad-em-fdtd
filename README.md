# kicad-em-fdtd

[![ci](https://github.com/zrecore/kicad-em-fdtd/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/zrecore/kicad-em-fdtd/actions/workflows/ci.yml) [![Support on Ko-fi](https://img.shields.io/badge/Ko--fi-support%20the%20plugin-FF5E5B?logo=ko-fi&logoColor=white)](https://ko-fi.com/zrecore)

**See the radio waves on your own KiCad board.** Free, open source (MIT) electromagnetic simulation that runs from inside KiCad, shows how the fields move across your PCB as an animation, and gives you S11 for antennas and RF traces.

![Animated 3D view of a simulated patch antenna: the electric field's strength around the board pulses from bright orange near the patch to dark purple and back, drawn in the magma colour map](docs/media/patch-field-magma.webp)

*The field around the project's sample patch antenna (a 36.9 x 28.5 mm patch designed for 2.45 GHz, on a 60 x 60 mm board of 1.6 mm FR-4 with a ground plane under it; `tests/data/bit_identical/patch_2g45.json`), solved on a Mac's GPU and drawn by the solver window's 3D view: the size of the electric field (dark weak, bright strong) through one pulse. Rendered from a saved run with `emfdtd ... --open-run RUN --set volume_colour_map=magma --ui-phase DEG --ui-screenshot ...`, 40 stills 4.5 degrees apart.*

### Why choose it (each point is backed by a check you can rerun)
- **Your board, as drawn.** The plugin exports the open board: the outline with its arcs and cutouts, vias and stackup, not a simplified rectangle. The plugin's test scenarios check it (a rounded corner is followed along its arc; a circle, slot or grip cutout inside the board stays a cutout).
- **Physics checked against exact answers.** A closed cavity resonates within 0.17 % of its exact frequency, and a permittivity change moves it +3.48 to +3.56 % against the exact +3.51 %.
- **The same answer everywhere.** With the Vulkan solver, three GPUs from three vendors (Apple, NVIDIA, AMD) agree within 5e-8 on S11; the NVIDIA eGPU back end agrees with Vulkan within 4.3e-7 on the benchmark case. The threaded CPU solver is byte-identical at any thread count, and a run paused and resumed on the same machine is bit-identical.
- **Fast on hardware you have.** It runs on your Mac's own GPU, optionally on an NVIDIA eGPU (Apple silicon only; about 3 billion cell updates a second measured on an RTX 4060 Ti and 6.5 to 8 billion on an RTX 5070 Ti, [docs/tinygpu.md](docs/tinygpu.md), which also documents an experimental, unsupported Intel Mac path with its warnings), and can share work across the GPUs on your network ([docs/farm.md](docs/farm.md)).
- **Honest about what it knows.** [docs/trust.md](docs/trust.md) lists what is established, provisional and open. Comparisons with real boards are written down and hashed *before* the measurement, and any later change to a rule is dated and kept beside the original.
- **Accessible.** Every control has a name a screen reader can announce, and an automatic check fails the build if one doesn't. The window follows your system's contrast, motion and text-size settings.

**Limits today:** a working prototype for macOS on Apple silicon with KiCad 10, installed from source. It has not yet been judged against a bench measurement (the test boards are built, and the session is being redone). On the test antenna, one mesh's simulated resonance scatters about 0.73 % (one standard deviation; about one mesh in eight is 2 to 3 % off) with where the grid lines fall, and the mean has not yet converged as the cells shrink; board materials such as FR-4 vary more than that from fab to fab.

**Sponsors:** none yet. Organizations can support the project with money, hardware or test equipment. Sponsors are thanked, but never get a say in results, the trust ledger or the tool's defaults: [docs/sponsors.md](docs/sponsors.md).

**Support the plugin's development:** donations on [Ko-fi (ko-fi.com/zrecore)](https://ko-fi.com/zrecore) help cover the cost of equipment (GPUs for the solver, test boards, measurement gear), software development tools, and testing.

Real-time 3D electromagnetic wave simulator for KiCAD boards: an FDTD solver of Maxwell's equations (Vulkan GPU, on macOS through a Vulkan-on-Metal driver: KosmicKrisp, with MoltenVK as the fallback; an optional NVIDIA eGPU back end on Apple silicon Macs, docs/tinygpu.md; plus a CPU reference) with an animated field viewer, packaged as a cross-platform (macOS, Windows, Linux) KiCAD IPC plugin.

Status: working prototype on macOS (Apple silicon, KiCAD 10). A board snapshot goes through the voxelizer to the solver (CPML absorbing boundary, lumped ports) and comes out as S11 (Touchstone) plus an animated field view. The KiCAD plugin runs inside KiCAD 10 (its Simulate button exports the open board and starts the solver); its interface is still a minimal flow. An optional GPU farm (off by default, [docs/farm.md](docs/farm.md)) sends jobs to GPUs on other machines on your network; [docs/farm-setup.md](docs/farm-setup.md) is the guide for setting a machine up as a worker, and `scripts/package_farm_agent.sh` builds the self-contained bundle for it. An optional back end runs the solver on an NVIDIA eGPU attached to a Mac through tinygrad's TinyGPU driver ([docs/tinygpu.md](docs/tinygpu.md); Apple silicon Macs only, new: a test on an Intel Mac failed and the Mac crashed afterwards). The solver builds with Visual Studio on Windows and its CPU tests run there in CI; a Windows PC and an Intel Mac (macOS, AMD GPU through MoltenVK) have served as farm workers. Other Windows and Linux work comes later. [docs/trust.md](docs/trust.md) says how far the results can be trusted today. The solver reproduces itself across three GPU vendors (within 5e-8 on S11) and a closed cavity within 0.17 % of the exact answer. On the test antenna, one mesh's resonance carries a grid-placement uncertainty of 0.73 % (one standard deviation, December 2026; about one mesh in eight is 2 to 3 % off). There is no comparison with a measurement yet: the test boards are built, the first bench session was void (moving the cable shifted the resonance 0.3 %), a later check (moving the cable with the antenna board attached) still moved it 0.3 to 0.4 %, and the session will be redone once the cable is choked. A measurement, not another solver, will judge the absolute accuracy, but the first antenna coupon cannot do it to 1 %: its limits, frozen before the boards arrived, are wider (2.37 % on the resonance), so a session can show agreement within them, not 1 % accuracy. A low-band test of the dielectric-loss model, whose prediction is hashed, is expected to tell the two loss models apart ([docs/trust.md](docs/trust.md)). See [docs/PLAN.md](docs/PLAN.md) for decisions and measurements and [docs/ux.md](docs/ux.md) for the interface. New to this, or wondering why a run takes long? [docs/speed-and-quality.md](docs/speed-and-quality.md) explains, with screenshots, how to set up a run for speed or for accuracy and what each choice costs.

## Build and run

```
scripts/check.sh                 # build, CPU tests, clang-format, ruff, pytest
scripts/check.sh --fast          # the same without the slow solver suite (for UI, farm and plugin changes)
                                 # check.sh compiles through ccache when it is installed; EMFDTD_NO_CCACHE=1 turns it off
cmake --preset release && cmake --build --preset release
build/release/apps/emfdtd/emfdtd SNAPSHOT.json --ui     # the window: setup, settings, run, results
build/release/apps/emfdtd/emfdtd --list-settings        # every setting, with help
build/release/apps/emfdtd/emfdtd --list-settings --json  # the same as JSON (also --list-devices, --dry-run, --run-info RUNDIR; docs/cli-json.md)
build/release/apps/emfdtd/emfdtd BOARD.json --checkpoint-dir DIR [--resume]   # checkpoint and resume a headless run (docs/checkpoint.md)
```

PCB properties are editable in Settings, PCB: use the board's own stackup or start from a fab profile (OSH Park 2, 4, 6 layers; PCBWay 2, 4 layers) and change any layer's thickness, permittivity or loss tangent. Values a fab does not publish are marked as assumed. A layer's loss is exact at the band center by default; the setting `dielectric_model = wideband` (on the CPU, a Vulkan GPU and a TinyGPU card) makes it a causal Djordjevic-Sarkar permittivity across the whole sweep.

Results go to `<KiCAD project>/em-fdtd/results/`, with the field data, so a past run can be reopened without solving ("Open run..." in the window, or `--open-run DIR`; `--prune-runs N` frees disk space). The window's Antenna tab checks a chip antenna's keepout, ground and stackup against rules in `data/antenna_rules.json` (how to configure it: `docs/ux.md`, "Antenna tab"). The plugin only reads the board. A board drawn inside a panel is modeled without its frame unless the setting "Board outline" is set to whole.

## Versions and releases

Versions follow [Semantic Versioning](https://semver.org) (0.x: anything may change in a minor release). The version lives only in `VERSION`; `emfdtd --version` prints it, and `CHANGELOG.md` lists the changes.

- **Branches (since 2026-12-26):** `main` holds released code only; every commit on it is a tagged release or a hotfix. Work happens on `develop`: changes arrive as pull requests into `develop` (small docs-only fixes may go straight to `develop`). Pre-releases (`vX.Y.Z-rc.N`) are tagged on `develop`; a release is a pull request from `develop` into `main`, tagged `vX.Y.Z` there. A hotfix branches from `main`, merges into `main` with a patch tag, and is merged back into `develop`. `main` is protected: changes reach it only by pull request (admins included), and it cannot be force-pushed or deleted.

- **CI** (`.github/workflows/ci.yml`; **paused 2026-12-26 over the holidays**: GitHub's macOS arm64 runners were short of capacity and jobs were cancelled before they started, so the local checks below gate pushes until it is re-enabled): on every push to `develop` or `main` and every pull request that changes more than docs, four jobs: macOS (Apple silicon) builds with warnings as errors and sanitizers and runs the CPU tests and the format check; a ThreadSanitizer build on macOS; a Windows (MSVC) build with the CPU tests; the plugin's Python lint and tests on Python 3.9 (KiCAD's interpreter) on Linux. No GPU on the runners, so GPU tests stay local (`scripts/check.sh --gpu`).
- **Release** (`.github/workflows/release.yml`): pushing a tag `vX.Y.Z` (or `vX.Y.Z-rc.1`, published as a pre-release) builds the release preset, runs the tests, packs `emfdtd-X.Y.Z-macos-arm64.tar.gz` with its SHA-256 and publishes a GitHub release whose notes are the changelog section.
- To cut a release: on `develop`, `scripts/version.sh bump 0.2.0-rc.1`, add a `## [0.2.0-rc.1]` section to `CHANGELOG.md`, commit, `git tag v0.2.0-rc.1 && git push origin v0.2.0-rc.1` (a pre-release); when it checks out, bump to `0.2.0`, merge `develop` into `main` by pull request, then `git tag v0.2.0 && git push origin v0.2.0` on `main`. The workflow refuses a tag that does not match `VERSION` or has no changelog section.
- The archive holds `bin/emfdtd`, `share/emfdtd/{data,shaders,plugin}` and licenses; it works wherever it is unpacked. It is **not signed or notarised** and needs the Vulkan loader and a Vulkan driver for Metal: MoltenVK (`brew install vulkan-loader molten-vk`) or KosmicKrisp (in LunarG's Vulkan SDK). Windows and Linux archives come with those ports.

## Accessibility

**What is checked, and what is not yet.** Automated checks confirm that every control has an accessible name and that all recorded text can be drawn (`--ui-a11y-dump`, `scripts/a11y_lint.py`), and key paths can be exercised without a screen reader (`--ui-a11y-act`, `--ui-keys`). What VoiceOver actually says has not yet been checked end to end, and **no disabled user has tested the window yet**. Please report anything that does not work for you.

The window respects the system's Reduce Motion, Increase Contrast, Reduce Transparency and text-size settings (macOS exercised; Windows and GNOME readers are written but untested). In Settings, View you can override them: Appearance (Auto, Light, Dark), Text size (follow the system or 100 % to 250 %), Reduce motion, High contrast, and the field colors.

**Screen readers.** The window is drawn by our own renderer, so it builds its own accessibility tree (role, name, value and help for every control) and hands it to the operating system through [AccessKit](https://github.com/AccessKit/accesskit-c). VoiceOver on macOS is wired up; Windows (Narrator, NVDA) and Linux (Orca) need only an adapter branch in `src/viz/screen_reader.cpp`. A screen reader can press controls, set setting values, step a slider up or down, and move the keyboard focus to a control (the focus ring follows; a control scrolled out of view is scrolled in first). The tree has structure: panes, headed setting groups, a tab list, and long lists named with their count.

**Keyboard.** Keyboard navigation is on, using Dear ImGui's standard keys (not yet tried by hand in the window; please report anything that does not work):

| Key | Does |
|---|---|
| Arrow keys | move focus between neighboring controls (Settings, tab strip, buttons) |
| Space or Enter | press a button, toggle a checkbox, open a drop-down (arrows pick, Enter confirms) |
| Esc | close a drop-down or leave a text field |
| Tab, Shift+Tab | the next or previous control, across both panes |
| Ctrl+Tab | cycle panels; with the tab strip focused, switch tabs |
| Space, then arrows; or Ctrl+click | adjust a focused slider (Ctrl + arrows alone do not step it yet), or type its value |

**Known gap (measured 2027-01-01, being fixed):** the field slice, the 3D view and the S11, Smith and impedance plots cannot yet be reached with Tab or the arrow keys, and once a screen reader moves focus onto a plot, Tab does not leave it. When one of them does have focus (today only through a screen reader), the keys work: in the field slice the arrows pan, + and - zoom and Home resets; in the 3D view the arrows rotate 15°, Shift+arrows pan, + and - zoom, Home refits and 1 to 6 and 0 snap to standard views; on the plots the arrows move a readout cursor that is read aloud. With a pointer: drag rotates the 3D view, right-drag or Shift+drag pans it, the wheel zooms, double-click refits; in the field slice drag pans and the wheel zooms.

**Checking it.** `emfdtd SNAPSHOT.json --ui-screenshot out.png --ui-a11y-dump tree.txt` writes what a screen reader is told and exits 1 if any control has no name. Not yet tried with VoiceOver itself (Cmd+F5 on macOS).

License: MIT (see LICENSE). Credits, dependency licenses and data sources are in [CREDITS.md](CREDITS.md); the reasoning is in docs/PLAN.md.
