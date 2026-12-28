# Patches to tinygrad's TinyGPU driver, for the experimental Intel Mac path

**This is an independent project. It is not affiliated with, endorsed by or supported by tinygrad or the tiny corp.
tinygrad does not support Intel Macs. Please do not report problems with this Intel path, these patches or a driver
built from them to tinygrad: report them here.**

**Experimental, for a machine you can afford to lose data on.** Read docs/tinygpu.md, "Intel Mac (experimental)",
first. These patches are applied to a user's own checkout of tinygrad's MIT-licensed driver source
(`extra/usbgpu/tbgpu`) before the user builds it on their own Intel Mac with SIP off. This project ships no
TinyGPU.app and no built binary; the emfdtd package does not contain these files (build-time input for a user's own
build only). `scripts/tinygpu/intel-setup.sh verify-source` applies them in a copy and checks every file.

## What they apply to

| Input | Value |
|---|---|
| tinygrad repository | https://github.com/tinygrad/tinygrad (MIT, Copyright (c) 2024, the tiny corp: [LICENSE](LICENSE)) |
| tinygrad release used at run time | 0.14.0 (tag `v0.14.0` = `6f87158d77f66a36d5f8bbe915170b24e2acabe8`; PyPI wheel sha256 `d2a5bea33c637fdf105963632329876b3d3253d38295ac1ffd2ff81646d93be3`) |
| Driver source | `extra/usbgpu/tbgpu` at tinygrad PR 17776, commit `4ccc1000e692be577ab3d9fee191fdd0c5ae44f8` (tree `c543e0798e3b0ab3cbccb9f3b3b8756c1be2df6c`; its base, master `54d69f439fa371506e5daa6600067ec22a8e8f55`, has the same `tbgpu` as `v0.14.0`) |
| PR 17776 | "map sysmem read+write for the GPU (device writes were dropped on Intel Macs)": four files under `installer/`. Not merged; upstream declined Intel Mac support ("Intel Macs are not supported"). |

The per-file SHA-256 of the PR tree before and after the patches are in `../provenance.json` (`source_pr17776`,
`source_as_built`). Checked 2026-12-27: `v0.14.0`'s `tbgpu` plus `gh pr diff 17776 -R tinygrad/tinygrad` gives
`source_pr17776` exactly, and the three patches below on top give `source_as_built` exactly (all 28 files).

## The patches, in order

| File | SHA-256 | Apply in | What it changes |
|---|---|---|---|
| `nvidia-only.patch` | `034fd1b48535db186f39f014ad5ac95925eb803b25b42f8556943023f737d5f8` | `extra/usbgpu/tbgpu`, `patch -p1` (its paths start `orig/installer/`) | The driver matches NVIDIA display controllers only (`IOPCIPrimaryMatch 0x000010de&0x0000FFFF` in `Info.plist` and in `TinyGPUDriver.NoSIP.entitlements`). Upstream's dev build matches any display controller (class 0x03), so on an Intel Mac it would also match the Mac's own AMD or Intel GPU. |
| `dext-stop-busmaster.patch` | `b0ecacaca56b49c349dcfbcb87c24dcef41867eaaa7e5e159b553123c1c10bcd` | the tinygrad checkout's root, `patch -p1` | The driver clears Bus Master Enable (PCI_COMMAND bit 2, read back; left alone when the register reads 0xffff) when its last user client stops and when the driver stops, before the user client completes and frees its DMA buffers. It covers the ends the helper cannot quiesce itself (a SIGKILL, a crash, the request deadline). |
| `dext-version-4.patch` | `03839f5ba7db8dad357c78ecaaa71c54dd1a725724600793ed8066a4b6d1c1fb` | the tinygrad checkout's root, `patch -p1` | `CURRENT_PROJECT_VERSION` 3 -> 4 for the driver extension, so this build can be told from upstream's in `systemextensionsctl list` (`1.0.0/4`). |

By hand, from a tinygrad checkout at `4ccc1000e` (or `v0.14.0` with `gh pr diff 17776 -R tinygrad/tinygrad | patch -p1`):
```
(cd extra/usbgpu/tbgpu && patch -p1 --no-backup-if-mismatch --dry-run < PATCHES/nvidia-only.patch && patch -p1 --no-backup-if-mismatch < PATCHES/nvidia-only.patch)
patch -p1 --no-backup-if-mismatch --dry-run < PATCHES/dext-stop-busmaster.patch && patch -p1 --no-backup-if-mismatch < PATCHES/dext-stop-busmaster.patch
patch -p1 --no-backup-if-mismatch --dry-run < PATCHES/dext-version-4.patch && patch -p1 --no-backup-if-mismatch < PATCHES/dext-version-4.patch
```

## What was built from them and run

Build 2 on the Intel MacBook Pro 2018 (2026-12-27): `./install_nosip.sh --build` in `installer/` (Debug, ad hoc
signed), Xcode 26.3 (17C529), DriverKit SDK 25.2, macOS 15.8.5 (24H350), SIP off. It ran the Intel sessions 4 to 11
(a full open, 3,000- and 60,000-step solves byte-identical to the M1, 1 cold + 94 warm runs with no card lost, among them one after 45 min idle and three 60,000-step runs;
docs/tinygpu.md, "Intel Mac (experimental)"). Its hashes are recorded in `../provenance.json` (`as_tested`) as a
record only: rebuilds were never shown to be byte-reproducible, so a user's own build is checked by its source, and
its CDHashes are recorded on that Mac and checked from then on (`intel-setup.sh record-build`).

The Stop patch's limits (it cannot hold the falcons in reset, cannot stop DMA already posted, does not run when the
driver process itself dies or the Mac crashes, and leaves a small race if a new client starts while it runs) are
those of its design; tinygrad sets Bus Master Enable again on every open, so later sessions are not affected. On the
card its log showed bus master 0x0007 -> 0x0003 at Stop after a clean close (session 6), and `command register
unreadable (0xffff), bus master left` after the card had left the bus (session 8).

## License

tinygrad is MIT (`LICENSE` in this folder, copied from tinygrad's `v0.14.0` tree: "Copyright (c) 2024, the tiny
corp"). These patches modify those MIT files and carry the same license; keep tinygrad's notice with any build made
from them. They are local patches for our own test machines and are not offered upstream.
