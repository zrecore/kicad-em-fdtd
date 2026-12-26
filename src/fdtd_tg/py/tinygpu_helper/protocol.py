"""The wire protocol between emfdtd's TinyGpuEngine (src/fdtd_tg) and this helper: length-prefixed binary
frames on a dedicated pair of file descriptors (never stdin/stdout, which tinygrad and Docker print on).

A request is u32 length (of what follows), u32 opcode, payload. A reply is u32 length, u32 status (OK or
ERROR), payload; an error's payload is a UTF-8 message. Every integer is little-endian; arrays are raw
little-endian float32 or uint32. The payloads, per opcode, are documented next to the opcodes below and in the
C++ client (src/fdtd_tg/protocol.hpp), which must change with this file.
"""

import os
import struct

# Opcodes. Payloads (request -> reply):
HELLO = 1  # () -> JSON {backend, name, arch, vram_bytes, tinygrad}
INIT = (
    2  # u32 json_len, JSON layout, StepParams (104 bytes), mat, tables, palette, port words[, 6 fields] -> ()
)
STEP = 3  # u32 steps, port words (header, table, waveform) -> port words after the steps (state and log)
FIELD = 4  # u32 index (0..5 = ex ey ez hx hy hz) -> nodes floats
ADD_LIST = 5  # u32 channels, u32 freqs, channels x (u32 field id, u32 node) -> u32 list id
ACCUM = 6  # u32 list, trig floats (2 kinds x freqs x (cos, sin) * weight) -> () (queued for the next run)
PHASORS = 7  # u32 list -> re floats (freqs x channels), im floats (freqs x channels)
SAVE = 8  # () -> 6 fields, psi, port words
RESTORE = 9  # 6 fields, psi, port words -> ()
QUIT = 10  # () -> () and the helper exits

OK = 0
ERROR = 1


def read_exact(fd, n):
    """Reads exactly n bytes from fd; raises EOFError if the other side closed first."""
    chunks, got = [], 0
    while got < n:
        b = os.read(fd, min(n - got, 1 << 24))
        if not b:
            raise EOFError("the other side closed the protocol pipe")
        chunks.append(b)
        got += len(b)
    return b"".join(chunks)


def write_all(fd, data):
    """Writes all of data to fd (os.write may write less than asked on a pipe)."""
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        view = view[n:]


def read_frame(fd):
    """One frame: returns (code, payload bytes), code being the opcode or the status."""
    length, code = struct.unpack("<II", read_exact(fd, 8))
    return code, read_exact(fd, length - 4) if length > 4 else b""


def write_frame(fd, code, *parts):
    """Writes one frame whose payload is the concatenation of parts (bytes-like objects)."""
    size = 4 + sum(len(memoryview(p).cast("B")) for p in parts)
    write_all(fd, struct.pack("<II", size, code))
    for p in parts:
        write_all(fd, memoryview(p).cast("B"))
