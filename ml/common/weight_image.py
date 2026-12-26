"""2,048-byte TinyCNN-v2 weight-image layout: encode / decode, generalised to N classes.

The byte layout is LOCKED across ML export, ``cnn_reference.py``, and
``rtl/healthcare_core/cnn_accelerator/cnn_engine_v2.v`` (2048 x 8-bit BSRAM tile).
For the shipped 6-class models the exact byte offsets are:

    bytes    0..  71   conv1_w  (72  int8)     conv1_w[oc][ky][kx], oc=0..7
    bytes   72.. 143   dw2_w    (72  int8)     dw2_w[c][ky][kx],    c=0..7
    bytes  144.. 271   pw2_w    (128 int8)     pw2_w[oc][ic],       oc=0..15, ic=0..7
    bytes  272..1039   fc_w     (768 int8)     fc_w[oc][k],         oc=0..5,  k=0..127
    bytes 1040..1071   conv1_b  (8   int32 LE)
    bytes 1072..1103   dw2_b    (8   int32 LE)
    bytes 1104..1167   pw2_b    (16  int32 LE)
    bytes 1168..1191   fc_b     (6   int32 LE)
    byte  1192         shift_c1  (uint8 in 0..15)
    byte  1193         shift_dw2 (uint8 in 0..15)
    byte  1194         shift_pw2 (uint8 in 0..15)
    byte  1195         shift_fc  (uint8 in 0..15)
    bytes 1196..2047   zero pad (852 bytes, MUST be 0x00)

All 4 layer shifts are dynamic 4-bit right shifts (0..15) applied directly by
the hardware barrel shifter.
"""

from __future__ import annotations

from dataclasses import dataclass
from numbers import Integral
from pathlib import Path

import numpy as np

IMAGE_BYTES = 2048

# Fixed weight-region offsets (independent of N).
OFF_CONV1_W = 0        # len 72   (8 * 3 * 3)
OFF_DW2_W = 72         # len 72   (8 * 3 * 3)
OFF_PW2_W = 144        # len 128  (16 * 8)
OFF_FC_W = 272         # len 128 * N

# Channel / feature counts (locked TinyCNN-v2 topology).
CONV1_N = 72
DW2_N = 72
PW2_N = 128
POOL_FEATURES = 128    # Dual Time-Only Frequency-Preserving Pool width (64 max + 64 avg)
FIXED_BIASES = 32      # conv1(8) + dw2(8) + pw2(16)

SHIFT_MIN = 0
SHIFT_MAX = 15
MAX_CLASSES = 12       # 272 + 128*12 + 4*(32+12) + 4 = 1988 <= 2048


def _is_int(value: object) -> bool:
    return isinstance(value, Integral) and not isinstance(value, bool)


def _validate_classes(n_classes: int) -> None:
    if not _is_int(n_classes) or not 1 <= n_classes <= MAX_CLASSES:
        raise ValueError(f"class count must be 1..{MAX_CLASSES} and fit the 2048-byte tile")


def bias_offset(n_classes: int) -> int:
    _validate_classes(n_classes)
    return OFF_FC_W + POOL_FEATURES * n_classes


def shift_offset(n_classes: int) -> int:
    return bias_offset(n_classes) + 4 * (FIXED_BIASES + n_classes)


def image_used_bytes(n_classes: int) -> int:
    return shift_offset(n_classes) + 4


@dataclass
class CnnParams:
    """Decoded INT8/INT32 parameters of TinyCNN-v2 (numpy arrays)."""

    conv1_w: np.ndarray   # (8, 3, 3)  int8
    dw2_w: np.ndarray     # (8, 3, 3)  int8
    pw2_w: np.ndarray     # (16, 8)    int8
    fc_w: np.ndarray      # (N, 128)   int8
    conv1_b: np.ndarray   # (8,)       int32
    dw2_b: np.ndarray     # (8,)       int32
    pw2_b: np.ndarray     # (16,)      int32
    fc_b: np.ndarray      # (N,)       int32
    shift_c1: int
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


def decode_weight_image(mem, n_classes: int = 6) -> CnnParams:
    """Decode a 2,048-byte image (sequence of 0..255 ints) into CnnParams."""
    _validate_classes(n_classes)
    mem = list(mem)
    if len(mem) != IMAGE_BYTES or any(not _is_int(v) or not 0 <= v <= 255 for v in mem):
        raise ValueError(f"weight image must contain exactly {IMAGE_BYTES} byte values (0..255)")
    used = image_used_bytes(n_classes)
    if any(mem[used:]):
        raise ValueError("unused tile padding bytes must be zero")

    s_off = shift_offset(n_classes)
    shifts = mem[s_off : s_off + 4]
    if any(not (SHIFT_MIN <= sh <= SHIFT_MAX) for sh in shifts):
        raise ValueError(f"all 4 shifts must be in {SHIFT_MIN}..{SHIFT_MAX}, got {shifts}")

    signed = np.array([_int8(b) for b in mem[: bias_offset(n_classes)]], dtype=np.int8)
    b_off = bias_offset(n_classes)
    biases = [
        _int32_le(mem[b_off + 4 * i : b_off + 4 * i + 4])
        for i in range(FIXED_BIASES + n_classes)
    ]

    return CnnParams(
        conv1_w=signed[OFF_CONV1_W : OFF_CONV1_W + CONV1_N].reshape(8, 3, 3).copy(),
        dw2_w=signed[OFF_DW2_W : OFF_DW2_W + DW2_N].reshape(8, 3, 3).copy(),
        pw2_w=signed[OFF_PW2_W : OFF_PW2_W + PW2_N].reshape(16, 8).copy(),
        fc_w=signed[OFF_FC_W : OFF_FC_W + POOL_FEATURES * n_classes].reshape(n_classes, POOL_FEATURES).copy(),
        conv1_b=np.array(biases[0:8], dtype=np.int32),
        dw2_b=np.array(biases[8:16], dtype=np.int32),
        pw2_b=np.array(biases[16:32], dtype=np.int32),
        fc_b=np.array(biases[32 : 32 + n_classes], dtype=np.int32),
        shift_c1=int(shifts[0]),
        shift_dw2=int(shifts[1]),
        shift_pw2=int(shifts[2]),
        shift_fc=int(shifts[3]),
    )


def encode_weight_image(params: CnnParams) -> bytes:
    """Encode CnnParams into a locked 2,048-byte image (inverse of decode)."""
    n = params.n_classes
    _validate_classes(n)
    expected_shapes = {
        "conv1_w": (8, 3, 3),
        "dw2_w": (8, 3, 3),
        "pw2_w": (16, 8),
        "fc_w": (n, POOL_FEATURES),
        "conv1_b": (8,),
        "dw2_b": (8,),
        "pw2_b": (16,),
        "fc_b": (n,),
    }
    for field, shape in expected_shapes.items():
        arr = np.asarray(getattr(params, field))
        low, high = (-128, 127) if field.endswith("_w") else (-(1 << 31), (1 << 31) - 1)
        if (
            arr.shape != shape
            or not np.issubdtype(arr.dtype, np.integer)
            or np.any(arr < low)
            or np.any(arr > high)
        ):
            raise ValueError(f"{field} must have shape {shape} and integer range {low}..{high}")

    shifts = (params.shift_c1, params.shift_dw2, params.shift_pw2, params.shift_fc)
    if any(not _is_int(v) or not (SHIFT_MIN <= int(v) <= SHIFT_MAX) for v in shifts):
        raise ValueError(f"all 4 shifts must be integers in {SHIFT_MIN}..{SHIFT_MAX}, got {shifts}")

    mem = bytearray(IMAGE_BYTES)

    def put_i8(off: int, arr: np.ndarray) -> None:
        flat = np.asarray(arr).reshape(-1).astype(np.int64)
        for i, v in enumerate(flat):
            mem[off + i] = int(v) & 0xFF

    put_i8(OFF_CONV1_W, params.conv1_w)
    put_i8(OFF_DW2_W, params.dw2_w)
    put_i8(OFF_PW2_W, params.pw2_w)
    put_i8(OFF_FC_W, params.fc_w)

    b_off = bias_offset(n)
    bias_seq = (
        [int(v) for v in params.conv1_b]
        + [int(v) for v in params.dw2_b]
        + [int(v) for v in params.pw2_b]
        + [int(v) for v in params.fc_b]
    )
    for i, v in enumerate(bias_seq):
        mem[b_off + 4 * i : b_off + 4 * i + 4] = bytes(_i32_to_le(v))

    s_off = shift_offset(n)
    for idx, sh in enumerate(shifts):
        mem[s_off + idx] = int(sh) & 0xFF
    return bytes(mem)


def read_hex_image(path: str | Path) -> list[int]:
    """Read exactly 2,048 byte-width hex words; reject missing/truncated ROM."""
    data = []
    for raw in Path(path).read_text(encoding="ascii").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        data.append(int(line, 16))
    if len(data) != IMAGE_BYTES or any(not 0 <= v <= 255 for v in data):
        raise ValueError(f"CNN ROM must contain exactly {IMAGE_BYTES} byte-width hex words")
    return data
