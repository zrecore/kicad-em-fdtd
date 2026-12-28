// The wire protocol between TinyGpuEngine and the TinyGPU helper (src/fdtd_tg/py/tinygpu_helper/protocol.py,
// which documents every payload and must change with this file): length-prefixed frames on a dedicated fd
// pair. A request is u32 length (of what follows), u32 opcode, u32 deadline in milliseconds (0: none; the
// helper stops itself when it has not answered in time, watchdog.py), payload; a reply is u32 length, u32
// status, payload.
#pragma once
#include <cstdint>

namespace fdtd_tg::protocol {

constexpr std::uint32_t kHello = 1; // () -> JSON {backend, name, arch, vram_bytes, tinygrad, watcher}
// u32 json length, JSON layout, StepParams, mat, tables, palette, port words[, dispersion table][, 6 fields]
// -> ()
constexpr std::uint32_t kInit = 2;
constexpr std::uint32_t kStep = 3;    // u32 steps, port words -> port words
constexpr std::uint32_t kField = 4;   // u32 component -> nodes floats
constexpr std::uint32_t kAddList = 5; // u32 channels, u32 freqs, channel words -> u32 list id
constexpr std::uint32_t kAccum = 6;   // u32 list, trig floats -> ()
constexpr std::uint32_t kPhasors = 7; // u32 list -> re floats, im floats
constexpr std::uint32_t kSave = 8;    // () -> 6 fields, psi[, pole state], port words
constexpr std::uint32_t kRestore = 9; // 6 fields, psi[, pole state], port words -> ()
constexpr std::uint32_t kQuit = 10;   // () -> ()
// () -> JSON {lines: [text, ...]}: the run summary's lines from the card sensors (empty when they are off)
constexpr std::uint32_t kSensors = 11;

constexpr std::uint32_t kOk = 0;
constexpr std::uint32_t kError = 1;

// The name of an opcode, for messages ("request 12" for an unknown one).
inline const char* opcodeName(std::uint32_t op) {
  constexpr const char* names[] = {"?",     "HELLO",   "INIT", "STEP",    "FIELD", "ADD_LIST",
                                   "ACCUM", "PHASORS", "SAVE", "RESTORE", "QUIT",  "SENSORS"};
  return op < sizeof names / sizeof names[0] ? names[op] : "request";
}

} // namespace fdtd_tg::protocol
