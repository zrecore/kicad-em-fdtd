// The wire protocol between TinyGpuEngine and the TinyGPU helper (src/fdtd_tg/py/tinygpu_helper/protocol.py,
// which documents every payload and must change with this file): length-prefixed frames on a dedicated fd
// pair.
#pragma once
#include <cstdint>

namespace fdtd_tg::protocol {

constexpr std::uint32_t kHello = 1;   // () -> JSON {backend, name, arch, vram_bytes, tinygrad}
constexpr std::uint32_t kInit = 2;    // u32 json length, JSON layout, StepParams, buffers -> ()
constexpr std::uint32_t kStep = 3;    // u32 steps, port words -> port words
constexpr std::uint32_t kField = 4;   // u32 component -> nodes floats
constexpr std::uint32_t kAddList = 5; // u32 channels, u32 freqs, channel words -> u32 list id
constexpr std::uint32_t kAccum = 6;   // u32 list, trig floats -> ()
constexpr std::uint32_t kPhasors = 7; // u32 list -> re floats, im floats
constexpr std::uint32_t kSave = 8;    // () -> 6 fields, psi, port words
constexpr std::uint32_t kRestore = 9; // 6 fields, psi, port words -> ()
constexpr std::uint32_t kQuit = 10;   // () -> ()

constexpr std::uint32_t kOk = 0;
constexpr std::uint32_t kError = 1;

} // namespace fdtd_tg::protocol
