// The wire protocol between TinyGpuEngine and the TinyGPU helper (src/fdtd_tg/py/tinygpu_helper/protocol.py,
// which documents every payload and must change with this file): length-prefixed frames on a dedicated fd
// pair. A request is u32 length (of what follows), u32 opcode, u32 deadline in milliseconds (0: none; the
// helper stops itself when it has not answered in time, watchdog.py), payload; a reply is u32 length, u32
// status, payload.
#pragma once
#include <cstddef>
#include <cstdint>

namespace fdtd_tg::protocol {

constexpr std::uint32_t kHello = 1; // () -> JSON {backend, name, arch, vram_bytes, tinygrad, watcher}
// u32 json length, JSON layout, StepParams, mat, tables, palette, port words[, dispersion table][, 6 fields]
// -> ()
constexpr std::uint32_t kInit = 2;
// u32 steps, port words -> port words, then the card guard's words (kGuardWordsBytes; none from an older
// helper)
constexpr std::uint32_t kStep = 3;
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
// The card guard refused the request (tinygpu_helper/guard.py): the payload is the guard's words (a STOP).
// The helper still serves SAVE, SENSORS and QUIT and is never killed for it (docs/tinygpu.md, "Card guard").
constexpr std::uint32_t kGuard = 2;
// The card guard's words: u32 version (1), u32 action (0 none, 1 warn, 2 stop), u32 rule, u32 flags (bit 0:
// watts present, bit 1: degC present, bit 2: the guard watches temperature only, bit 3: refused before
// the card was opened, bit 4: with bit 3, its switch is card_power_page), i32 watts x 10, i32 degC x 10.
constexpr std::size_t kGuardWordsBytes = 24;
constexpr std::uint32_t kGuardWordsVersion = 1;

// The name of an opcode, for messages ("request 12" for an unknown one).
inline const char* opcodeName(std::uint32_t op) {
  constexpr const char* names[] = {"?",     "HELLO",   "INIT", "STEP",    "FIELD", "ADD_LIST",
                                   "ACCUM", "PHASORS", "SAVE", "RESTORE", "QUIT",  "SENSORS"};
  return op < sizeof names / sizeof names[0] ? names[op] : "request";
}

} // namespace fdtd_tg::protocol
