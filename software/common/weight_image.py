"""512-byte CNN weight-image layout: decode / encode, generalised to N classes.

The byte layout is dictated by the BSRAM load FSM in
``rtl/healthcare_core/cnn_accelerator/cnn_top.v``.  For the shipped 3-class
models the offsets are exactly:

    bytes   0.. 8   dw1_w  (9  int8)        [bytes 9..15 unused gap]
    bytes  16..23   pw1_w  (8  int8)
    bytes  24..95   dw2_w  (72 int8)
    bytes  96..223   pw2_w  (128 int8)
    bytes 224..271   fc_w   (3*16 int8)      <- grows with N classes
    bytes 272..415   biases (36 int32 LE):  dw1(1) pw1(8) dw2(8) pw2(16) fc(3)
    bytes 416..420   shifts (5 uint8): dw1 pw1 dw2 pw2 fc

Everything from ``fc_w`` onward slides when the class count N changes.  The
weight-region offsets (dw1..pw2, fc_w@224) are kept identical so the same
encoder produces byte-identical images to the ones already in
``rtl/gowin_bsram`` when N == 3.

HARDWARE NOTE — conv shifts are NOT free.  ``conv2d_engine`` takes SHIFT as a
compile-time parameter: dw1=7, pw1=7, dw2=7, pw2=6.  Bytes for shift_dw1..
shift_pw2 are loaded but ignored by the conv engines; only shift_fc actually
drives the FC layer.  Export MUST therefore write 7,7,7,6 for the conv shifts,
and QAT must train weights that are correct under those fixed shifts.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

IMAGE_BYTES = 512

# Fixed weight-region offsets (independent of N).
OFF_DW1_W = 0          # len 9
OFF_PW1_W = 16         # len 8   (bytes 9..15 are an unused gap)
OFF_DW2_W = 24         # len 72
OFF_PW2_W = 96         # len 128
OFF_FC_W = 224         # len 16 * N

# Channel counts (fixed topology).
DW1_N, PW1_N, DW2_N, PW2_N = 9, 8, 72, 128
GAP_FEATURES = 16      # GlobalMaxPool feature width feeding FC

# Hardware-fixed conv shifts (see module docstring).
FIXED_CONV_SHIFTS = (7, 7, 7, 6)   # dw1, pw1, dw2, pw2


def bias_offset(n_classes: int) -> int:
    return OFF_FC_W + GAP_FEATURES * n_classes


def shift_offset(n_classes: int) -> int:
    # 33 fixed biases (dw1 1 + pw1 8 + dw2 8 + pw2 16) + N fc biases, 4 bytes each.
    return bias_offset(n_classes) + 4 * (33 + n_classes)


def image_used_bytes(n_classes: int) -> int:
    return shift_offset(n_classes) + 5


@dataclass
class CnnParams:
    """Decoded INT8 parameters of the Tiny CNN (numpy arrays)."""

    dw1_w: np.ndarray   # (1, 3, 3)  int8
    pw1_w: np.ndarray   # (8, 1)     int8
    dw2_w: np.ndarray   # (8, 3, 3)  int8
    pw2_w: np.ndarray   # (16, 8)    int8
    fc_w: np.ndarray    # (N, 16)    int8
    dw1_b: np.ndarray   # (1,)   int32
    pw1_b: np.ndarray   # (8,)   int32
    dw2_b: np.ndarray   # (8,)   int32
    pw2_b: np.ndarray   # (16,)  int32
    fc_b: np.ndarray    # (N,)   int32
    shift_dw1: int
    shift_pw1: int
    shift_dw2: int
    shift_pw2: int
    shift_fc: int

    @property
    def n_classes(self) -> int:
        return int(self.fc_w.shape[0])


def _int8(byte: int) -> int:
    byte &= 0xFF
    return byte - 256 if byte >= 128 else byte


def _int32_le(data) -> int:
    value = 0
    for idx, byte in enumerate(data):
        value |= (byte & 0xFF) << (8 * idx)
    return value - (1 << 32) if value & (1 << 31) else value


def _i32_to_le(value: int) -> list[int]:
    value &= 0xFFFFFFFF
    return [(value >> (8 * i)) & 0xFF for i in range(4)]


def decode_weight_image(mem, n_classes: int) -> CnnParams:
    """Decode a 512-byte image (sequence of 0..255 ints) into CnnParams."""
    mem = list(mem)
    if len(mem) < IMAGE_BYTES:
        mem = mem + [0] * (IMAGE_BYTES - len(mem))

    signed = np.array([_int8(b) for b in mem], dtype=np.int32)
    b_off = bias_offset(n_classes)
    s_off = shift_offset(n_classes)

    biases = [_int32_le(mem[b_off + 4 * i: b_off + 4 * i + 4]) for i in range(33 + n_classes)]

    return CnnParams(
        dw1_w=signed[OFF_DW1_W:OFF_DW1_W + DW1_N].reshape(1, 3, 3),
        pw1_w=signed[OFF_PW1_W:OFF_PW1_W + PW1_N].reshape(8, 1),
        dw2_w=signed[OFF_DW2_W:OFF_DW2_W + DW2_N].reshape(8, 3, 3),
        pw2_w=signed[OFF_PW2_W:OFF_PW2_W + PW2_N].reshape(16, 8),
        fc_w=signed[OFF_FC_W:OFF_FC_W + GAP_FEATURES * n_classes].reshape(n_classes, 16),
        dw1_b=np.array([biases[0]], dtype=np.int32),
        pw1_b=np.array(biases[1:9], dtype=np.int32),
        dw2_b=np.array(biases[9:17], dtype=np.int32),
        pw2_b=np.array(biases[17:33], dtype=np.int32),
        fc_b=np.array(biases[33:33 + n_classes], dtype=np.int32),
        shift_dw1=mem[s_off + 0] & 0x1F,
        shift_pw1=mem[s_off + 1] & 0x1F,
        shift_dw2=mem[s_off + 2] & 0x1F,
        shift_pw2=mem[s_off + 3] & 0x1F,
        shift_fc=mem[s_off + 4] & 0x1F,
    )


def encode_weight_image(params: CnnParams) -> bytes:
    """Encode CnnParams back into a 512-byte image (inverse of decode)."""
    n = params.n_classes
    mem = bytearray(IMAGE_BYTES)

    def put_i8(off, arr):
        flat = np.asarray(arr).reshape(-1).astype(np.int64)
        for i, v in enumerate(flat):
            mem[off + i] = int(v) & 0xFF

    put_i8(OFF_DW1_W, params.dw1_w)
    put_i8(OFF_PW1_W, params.pw1_w)
    put_i8(OFF_DW2_W, params.dw2_w)
    put_i8(OFF_PW2_W, params.pw2_w)
    put_i8(OFF_FC_W, params.fc_w)

    b_off = bias_offset(n)
    bias_seq = (
        [int(params.dw1_b[0])]
        + [int(v) for v in params.pw1_b]
        + [int(v) for v in params.dw2_b]
        + [int(v) for v in params.pw2_b]
        + [int(v) for v in params.fc_b]
    )
    for i, v in enumerate(bias_seq):
        mem[b_off + 4 * i: b_off + 4 * i + 4] = bytes(_i32_to_le(v))

    s_off = shift_offset(n)
    mem[s_off + 0] = params.shift_dw1 & 0x1F
    mem[s_off + 1] = params.shift_pw1 & 0x1F
    mem[s_off + 2] = params.shift_dw2 & 0x1F
    mem[s_off + 3] = params.shift_pw2 & 0x1F
    mem[s_off + 4] = params.shift_fc & 0x1F
    return bytes(mem)


def read_hex_image(path) -> list[int]:
    """Read a cnn_weights.hex file (one byte per line) padded to 512 bytes."""
    from pathlib import Path

    data = [int(line.strip(), 16) for line in Path(path).read_text().splitlines() if line.strip()]
    return data + [0] * (IMAGE_BYTES - len(data))
