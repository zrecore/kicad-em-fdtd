# Fuzzing

The program reads files it did not write: a board snapshot exported elsewhere, a settings file or selection
sidecar shared with a project, saved runs (phasor files, port records), checkpoints, `--fixed-lines` files,
and the farm's frames from other machines. Fuzzing feeds each reader inputs nobody wrote by hand and checks
that it either accepts them or refuses them the way it documents, never crashing, reading out of bounds or
allocating what a small file cannot justify. Added 2026-12-28 (the user approved it as its own change).

## What runs where

| What | Where | Deterministic |
|---|---|---|
| The corpus replay: every committed input of `fuzz/corpus/<target>/` through its target | every build, ctest `fuzz_replay` (label `cpu`), so `scripts/check.sh` and CI run it under the ci preset's ASan and UBSan | yes |
| The replay's self-test: an empty or missing corpus folder and an undocumented exception must each fail it | ctest `fuzz_replay_selftest` (label `cpu`) | yes |
| Random exploration with libFuzzer | by hand: `scripts/fuzz.sh TARGET SECONDS` on the `fuzz` preset's build | no |
| Property tests of the farm protocol (Hypothesis) | the plugin suite (`plugin/tests/test_farm_protocol_properties.py`) | yes (derandomized) |

`fuzz/` is formatted (clang-format) and comment-checked (`scripts/doc_check.py`) by `scripts/check.sh`; clang-tidy
(`scripts/tidy.sh`) covers `src/` and `apps/` only. The harness and the replay are in every configuration
(the debug, ci, release and fuzz presets build them; the tsan preset builds only `tests_cpu` and `tsan_canary`); so
far they have been compiled by Apple clang (ci) and Homebrew clang (fuzz), not yet by MSVC or GCC.

`scripts/check.sh` never fuzzes at random: a health gate that found a new input by chance would fail one run
and pass the next, and `--fast` would slow down.

## The targets

`fuzz_replay --list` prints them; they live in `fuzz/targets.cpp`.

| Target | Reader | Notes |
|---|---|---|
| `snapshot` | `board::parseSnapshot`, then `board::restrictToBoardProper` | |
| `voxelize` | `board::parseSnapshot`, then `board::voxelize` | a mesh capped at 100 lines per axis (requested cells 0.25 mm and up; snapping to the copper can add finer ones) and the memory budget of a 256 MiB machine; copper as a slab on odd-length inputs |
| `settings` | `app::Settings::fromJson` | what loaded must save and load back to the same settings (a round trip), or it is a finding |
| `selection` | `app::loadSelection` (through a scratch file) | |
| `port_record` | `app::parsePortRecord` (the bytes form of `readPortRecord`) | |
| `phasors` | `app::parsePhasors` (the bytes form of `loadPhasors`) | `fuzz::kFakeRam`, 256 MiB in all |
| `checkpoint` | `app::checkpoint::Store::load` (through `ckpt.a` and `ckpt.b`) | `ckpt.a` gets each whole section's CRC-32C recomputed, so inputs reach the identity reader; `ckpt.b` is the input as it is |
| `fixed_lines` | `app::readFixedLines` (through a scratch file) | |

The checkpoint target goes through the files and not a bytes split: the reader streams one section at a time
from an `std::ifstream` so a resume never holds the file twice, and turning it into a bytes reader would have
changed that for no gain. The selection and fixed-lines readers take a path for the same reason of keeping
their code as it is; the targets write the input to a scratch file of their own
(`$EMFDTD_FUZZ_SCRATCH/<target>-<pid>/`, by default `build/<preset>/test-tmp/fuzz/`).

## What counts as a finding

A reader may refuse an input only with the refusals it documents: `std::runtime_error` and its subclasses
(`app::SettingsError`, `board::MeshLimit`, `board::SnapshotError`, `app::checkpoint::Error`) and
`nlohmann::json::exception`. `fuzz::runOne` swallows exactly those. Everything else is a finding:

- any other exception (`std::invalid_argument`, `std::out_of_range`, `std::length_error`, `std::bad_alloc`, ...),
  which libFuzzer reports as a deadly signal and the replay as `FINDING`;
- a sanitizer report (ASan, UBSan: both stop the process);
- an input that takes more than 10 s (`-timeout=10`);
- more than 2 GiB resident or 1 GiB in one allocation (`-rss_limit_mb=2048 -malloc_limit_mb=1024`).

## Building and running

The fuzz preset builds with Homebrew's LLVM (`/opt/homebrew/opt/llvm/bin/clang++`), because Apple's clang ships
no libFuzzer. Everything in that build uses LLVM's compiler and LLVM's own libc++ (`-L .../llvm/lib/c++` and its
rpath in `CMAKE_EXE_LINKER_FLAGS`): Homebrew's clang reads its own libc++ headers, and linking them against the
system's older `/usr/lib/libc++.1.dylib` would mix two libc++ versions in one link (`otool -L
build/fuzz/fuzz/fuzz_snapshot` names only Homebrew's). The other presets are untouched: `FDTD_FUZZ` is off by
default and the build refuses it with any compiler but LLVM's clang.

```
cmake --preset fuzz && cmake --build --preset fuzz      # the eight fuzz_<target> binaries and fuzz_replay
scripts/fuzz.sh snapshot 600                             # ten minutes on one target
scripts/fuzz.sh --merge snapshot                         # merge, then pick the replay corpus (at most 40 + reproducers)
scripts/fuzz.sh --seeds                                  # synthetic seeds from the program's own writers
build/fuzz/fuzz/fuzz_replay --target snapshot FILE...    # replay a reproducer (any build has fuzz_replay)
```

`scripts/fuzz.sh` takes the CPU queue with 2 cores (`scripts/with_cpu_lock.sh -c 2`) and the memory guard
(`scripts/guard.py --stop-only`), and always passes libFuzzer's memory and time limits: the queue budgets cores,
not memory. The JSON targets get `fuzz/json.dict` (the formats' keys). New inputs go to
`out/fuzz/<target>/corpus/`, crashes to `out/fuzz/<target>/crashes/`, the log with libFuzzer's final stats to
`out/fuzz/<target>/run-<time>.log`; all of `out/` is git-ignored.

## Memory caps

Several readers size their limits from this computer's RAM (`app::hostRam`): on a 16 GiB Mac a legal phasor
file may ask for gigabytes, which libFuzzer's 2 GiB limit would report as a false crash. The phasor target
therefore passes `fuzz::kFakeRam` (256 MiB in all), and the voxelizer target its own `GridPlan` with 100 lines per
axis and the same 256 MiB budget, instead of `app::prepare`, which reads the real machine. A reader whose cap does
not scale this way (the port record, whose data must match its size exactly) needs no fake machine.

## The corpus

`fuzz/corpus/<target>/` holds a few dozen small inputs per target, picked by `scripts/fuzz.sh --merge` and
replaced by hand (`git rm -r fuzz/corpus/T`, copy the picked folder in). libFuzzer's own merge keeps hundreds of
inputs for the richer targets (1142 for the voxelizer on 2026-12-28), so the merge runs as
`-set_cover_merge=1 -use_counters=0`, whose control file lists every covered edge of each input, and
`scripts/fuzz_pick.py` keeps every `regress-*` reproducer plus at most 40 more inputs, each the one that covers
the most edges not yet covered; it prints how many edges that keeps of all the inputs cover. (A plain
`-merge=1` control file lists only the edges an input reaches first, so it cannot be picked from.)
A reproducer of every fixed finding stays in the corpus (named `regress-*`), so the replay keeps the fix.

**Only synthetic or public inputs are seeds**: inputs the harness makes (`--write-seeds`, from the program's own
writers), the hand-made boards in `tests/data/bit_identical/` and other committed test fixtures, committed files
under `boards/`, or the public MIT example boards. Never a private board (anything under `out/` from a real
design, the W3008, nRF52840 or IFA projects, the chip models): a corpus file is committed and public. Before a
commit, grep every commit of the branch for the private hardware identifiers (docs/lessons.md 62).

## Adding a target

1. Write `void fooTarget(const std::uint8_t* data, std::size_t size)` in `fuzz/targets.cpp` (declared in
   `fuzz/harness.hpp`), calling the reader the way the program does; if the reader takes a path, write the
   bytes to `scratchDir("foo")`; if its caps scale with the machine, pass a small fake one.
2. Add it to `fuzz::targets()`, to the `foreach` and the build preset's `targets` (`fuzz/CMakeLists.txt`,
   `CMakePresets.json`), and to the count in `fuzz_replay --selftest`.
3. Give it seeds in `writeSeeds` (`fuzz/replay_main.cpp`) and a committed corpus folder, or the replay fails.
4. Fuzz it for at least ten minutes, fix what it finds (each with a regression scenario that fails first), and
   merge the corpus.

## The farm protocol's property tests

`plugin/tests/features/farm_protocol_properties.feature` checks four properties over generated inputs:
any well-formed message survives framing; any byte stream read as frames gives a validated message, nothing or a
`ProtocolError`; any frame body decodes to a validated message or a `ProtocolError`; a received blob lands whole
under an allowed name inside its folder or is refused and leaves nothing. Hypothesis 6.141.1 is pinned (the last
release for Python 3.9, KiCad's interpreter) in `plugin/pyproject.toml`, the CI plugin job and
`scripts/plugin_linux_check.sh`; runs are derandomized with no example database, 200 examples per property.

## Findings so far

Found and fixed when fuzzing was added (2026-12-28), each with a scenario that failed first and its reproducer
in the corpus (`regress-*`):

| Reader | Finding | Reproducer |
|---|---|---|
| snapshot | a port corner `"a": []` was indexed past its end (UBSan) | `fuzz/corpus/snapshot/regress-port-corner-empty.json` |
| snapshot | `"version": 1e300` cast to `int` (UBSan, float-cast-overflow) | `fuzz/corpus/snapshot/regress-version-huge-float.json` |
| voxelize | no dielectric layer, or copper or a via on a layer the stackup lacks: `std::invalid_argument` | `fuzz/corpus/voxelize/regress-*` |
| port record | `"steps": 3.3e98` cast to `size_t` (UBSan, float-cast-overflow) | `fuzz/corpus/port_record/regress-steps-huge-float` |
| farm protocol | 100 000 nested brackets raised `RecursionError` from `decode` | the outline row "a deeply nested frame body" |
| farm protocol | a blob named `.` raised `OSError` from `recv_blob` | the blob property (Hypothesis) |
| farm protocol | a frame nested just under the recursion limit decoded, and could raise `RecursionError` when serialised again; frames are now capped at 64 levels (`protocol.MAX_JSON_DEPTH`) | the outline row "a frame nested 65 deep", the decode property |
| DRC result, farm status (review, no target) | `"schema"`, a running check's `"pid"`, a job's `"percent"` and `"attempts"`, an agent's `"pid"`: a huge float cast to an integer (UBSan) | scenarios in `drc_gate_test.cpp` and `farm_client_test.cpp` |

Ten minutes per target on the final code (2026-12-28, `scripts/fuzz.sh T 600`, 2 cores each, three at a
time on the M1 Pro), none with a finding: snapshot 2.08 M inputs (3456/s, 2516 edges), voxelize 1.08 M (1790/s,
8684), settings 0.67 M (1106/s, 2207), selection 0.19 M (318/s, 1635), port_record 2.77 M (4605/s, 1258),
phasors 4.71 M (7829/s, 183), checkpoint 1.09 M (1821/s, 469), fixed_lines 0.20 M (326/s, 1371). Peak resident
memory 316 to 508 MB.

Not reached: the checkpoint target stops at `Store::load`; the host and engine sections it returns are parsed
by the solver at a resume (`sim/`), which no target reaches.

Seen, not changed: the selection and fixed-lines targets run at about 320 inputs a second under ASan, against
about 1800 for the checkpoint target, which writes two files and reads them back. Likely (inferred, not
profiled): `app::readTextFile` zero-fills a 1 MiB buffer for every file it reads, however small. A cost, not a
fault. The
voxelizer still throws `std::invalid_argument` from `board::spliceFixedLines` for a `--fixed-lines` box with
fewer than two lines inside (documented in `board/voxelize.hpp`; the fixed-lines target reads the file only).
