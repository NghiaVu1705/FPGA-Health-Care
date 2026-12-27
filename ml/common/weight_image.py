"""26,624-byte BioTF-MinGRU weight-image layout: encode / decode, generalised to N classes.

The byte layout is LOCKED across ML export, ``cnn_reference.py``, and
``rtl/ai/cnn_engine.v`` (26,624 x 8-bit BSRAM weight tile = 832 x 32 B DDR3 beats,
packed into 80 KB ``BMEDWGT1`` version 5 boot ROM).

For the shipped 6-class models the exact byte offsets are:

  Weights (uniform 192 B stem slot + 17 downstream tensors, signed INT8, bytes 0..24591):
    bytes     0..  191   Uniform 192 B Stem Slot:
      - mode_in_ch == 0 (1-ch multi-scale stem):
          bytes   0..  11   stem_k3_w  (4, 3)         12 B
          bytes  12..  39   stem_k7_w  (4, 7)         28 B
          bytes  40.. 159   stem_k15_w (8, 15)       120 B
          bytes 160.. 191   zero padding              32 B (MUST be 0x00)
      - mode_in_ch == 2 (4-ch 4x512 multi-channel stem, row-major [out_c, kx, in_c]):
          bytes   0..  95   stem_g0_w  (8, 3, 4)      96 B (d=1, pad=1, s=1)
          bytes  96.. 191   stem_g1_w  (8, 3, 4)      96 B (d=2, pad=2, s=1)
    bytes   192..  303   dw1_w      (16, 7)       112 B
    bytes   304..  815   pw1_w      (32, 16)      512 B
    bytes   816.. 1039   dw2_w      (32, 7)       224 B
    bytes  1040.. 2063   pw2_w      (32, 32)    1,024 B
    bytes  2064.. 2287   dw3_w      (32, 7)       224 B
    bytes  2288.. 3823   pw3_w      (48, 32)    1,536 B
    bytes  3824.. 4063   dw4_w      (48, 5)       240 B
    bytes  4064.. 6367   pw4_w      (48, 48)    2,304 B
    bytes  6368.. 7519   zf_w       (24, 48)    1,152 B
    bytes  7520.. 8671   hf_w       (24, 48)    1,152 B
    bytes  8672.. 9823   zb_w       (24, 48)    1,152 B
    bytes  9824..10975   hb_w       (24, 48)    1,152 B
    bytes 10976..11047   c2d1_w     (8, 3, 3)      72 B
    bytes 11048..11119   dw2d2_w    (8, 3, 3)      72 B
    bytes 11120..11247   pw2d2_w    (16, 8)       128 B
    bytes 11248..24303   fc1_w      (48, 272)  13,056 B
    bytes 24304..24591   fc2_w      (6, 48)       288 B

  Biases (20 arrays in exact same order, 486 x signed INT32 LE = 1,944 B):
    bytes 24592..26535  (in 4-ch mode: stem_k3_b[0..3]+stem_k7_b[0..3] = stem_g0_b[0..7],
                         stem_k15_b[0..7] = stem_g1_b[0..7])

  Layer Shifts (20 x uint8 in 0..23, exact same order = 20 B):
    bytes 26536..26555  (in 4-ch mode: shift_stem_k3 == shift_stem_k7 == shift_stem_g0,
                         shift_stem_k15 == shift_stem_g1)

  Tile Mode Flags (4 B uint32 LE at 26556..26559 = 0x67BC..0x67BF):
    bits [1:0]  mode_in_ch        (0 = 1-ch stem, 2 = 4-ch stem; 1 & 3 reserved)
    bit  [2]    ch_pool_2d        (0 = 4-band freq pool, 1 = 4-ch block-preserving pool)
    bits [7:3]  n_active_classes  (2..6, mirrored from OOD envelope)
    bits [31:8] reserved          (MUST be 0)

  Zero Padding (48 bytes for 6-class, MUST be 0x00):
    bytes 26560..26607

  OOD Calibration Envelope (16 bytes at 26608..26623 = 0x67F0..0x67FF):
    struct "<HBBHHHHHBB" (all zeros when uncalibrated, or magic=0x4F44):
      magic=0x4F44 (u16), margin_min (u8), margin_max (u8),
      ac_q4_min (u16), ac_q4_max (u16), mav_min (u16), mav_max (u16),
      max_rail_cnt (u16), active_classes (u8 in 2..6), reserved=0 (u8).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from numbers import Integral
from pathlib import Path
import struct

import numpy as np

IMAGE_BYTES = 26624
STEM_SLOT_BYTES = 192
STEM_G0_OFFSET = 0
STEM_G1_OFFSET = 96
STEM_4CH_SHAPE = (8, 3, 4)  # [out_c, kx, in_c] row-major for divider-free RTL addressing
MODE_FLAGS_BYTES = 4
OOD_OFFSET = 26608
OOD_BYTES = 16
OOD_MAGIC = 0x4F44
OOD_STRUCT = struct.Struct("<HBBHHHHHBB")

MODE_IN_CH_1CH = 0
MODE_IN_CH_4CH = 2
VALID_MODE_IN_CH = (MODE_IN_CH_1CH, MODE_IN_CH_4CH)

SHIFT_MIN = 0
SHIFT_MAX = 23
MAX_CLASSES = 12

# Fixed 19 layers preceding fc2: (name, nominal_1ch_weight_shape, bias_len)
FIXED_LAYERS: tuple[tuple[str, tuple[int, ...], int], ...] = (
    ("stem_k3", (4, 3), 4),
    ("stem_k7", (4, 7), 4),
    ("stem_k15", (8, 15), 8),
    ("dw1", (16, 7), 16),
    ("pw1", (32, 16), 32),
    ("dw2", (32, 7), 32),
    ("pw2", (32, 32), 32),
    ("dw3", (32, 7), 32),
    ("pw3", (48, 32), 48),
    ("dw4", (48, 5), 48),
    ("pw4", (48, 48), 48),
    ("zf", (24, 48), 24),
    ("hf", (24, 48), 24),
    ("zb", (24, 48), 24),
    ("hb", (24, 48), 24),
    ("c2d1", (8, 3, 3), 8),
    ("dw2d2", (8, 3, 3), 8),
    ("pw2d2", (16, 8), 16),
    ("fc1", (48, 272), 48),
)
LAYER_NAMES: tuple[str, ...] = tuple(name for name, _, _ in FIXED_LAYERS) + ("fc2",)
NUM_LAYERS = len(LAYER_NAMES)  # 20
FC2_IN_FEATURES = 48
FUSION_FEATURES = 272

# Uniform 192 B stem slot + downstream fixed layers = 24,304 B
POST_STEM_LAYERS = FIXED_LAYERS[3:]
FIXED_WEIGHT_BYTES = STEM_SLOT_BYTES + sum(int(np.prod(shape)) for _, shape, _ in POST_STEM_LAYERS)  # 24,304
FIXED_BIASES = sum(blen for _, _, blen in FIXED_LAYERS)  # 480

# Exact byte offsets for each weight tensor (all post-stem offsets are 8-byte aligned)
WEIGHT_OFFSETS: dict[str, int] = {
    "stem_k3": 0,
    "stem_k7": 12,
    "stem_k15": 40,
    "stem_g0": STEM_G0_OFFSET,
    "stem_g1": STEM_G1_OFFSET,
}
_cursor = STEM_SLOT_BYTES
for _lname, _lshape, _ in POST_STEM_LAYERS:
    WEIGHT_OFFSETS[_lname] = _cursor
    _cursor += int(np.prod(_lshape))
WEIGHT_OFFSETS["fc2"] = _cursor  # 24,304


def _is_int(value: object) -> bool:
    return isinstance(value, Integral) and not isinstance(value, bool)


def _validate_classes(n_classes: int) -> None:
    if not _is_int(n_classes) or not 1 <= n_classes <= MAX_CLASSES:
        raise ValueError(f"class count must be 1..{MAX_CLASSES} and fit the {IMAGE_BYTES}-byte tile")
    if image_used_bytes(int(n_classes)) > OOD_OFFSET:
        raise ValueError(f"{n_classes} classes exceed available {OOD_OFFSET}-byte payload before OOD envelope")


def bias_offset(n_classes: int = 6) -> int:
    if not _is_int(n_classes) or not 1 <= n_classes <= MAX_CLASSES:
        raise ValueError(f"class count must be 1..{MAX_CLASSES}")
    return FIXED_WEIGHT_BYTES + FC2_IN_FEATURES * int(n_classes)


def shift_offset(n_classes: int = 6) -> int:
    return bias_offset(n_classes) + 4 * (FIXED_BIASES + int(n_classes))


def mode_flags_offset(n_classes: int = 6) -> int:
    return shift_offset(n_classes) + NUM_LAYERS


def image_used_bytes(n_classes: int = 6) -> int:
    return mode_flags_offset(n_classes) + MODE_FLAGS_BYTES


@dataclass
class OodEnvelope:
    """16-byte hardware/firmware OOD calibration envelope stored at 0x67F0..0x67FF."""

    enabled: bool = False
    margin_min: int = 0
    margin_max: int = 255
    ac_q4_min: int = 0
    ac_q4_max: int = 65535
    mav_min: int = 0
    mav_max: int = 65535
    max_rail_cnt: int = 2048
    active_classes: int = 6

    def to_bytes(self) -> bytes:
        if not self.enabled:
            return bytes(OOD_BYTES)
        fields_u8 = ("margin_min", "margin_max")
        fields_u16 = ("ac_q4_min", "ac_q4_max", "mav_min", "mav_max", "max_rail_cnt")
        for fn in fields_u8:
            v = getattr(self, fn)
            if not _is_int(v) or not 0 <= int(v) <= 255:
                raise ValueError(f"OodEnvelope.{fn} must be uint8 (0..255), got {v!r}")
        for fn in fields_u16:
            v = getattr(self, fn)
            if not _is_int(v) or not 0 <= int(v) <= 65535:
                raise ValueError(f"OodEnvelope.{fn} must be uint16 (0..65535), got {v!r}")
        if not _is_int(self.active_classes) or not 2 <= int(self.active_classes) <= MAX_CLASSES:
            raise ValueError(f"OodEnvelope.active_classes must be in 2..{MAX_CLASSES}, got {self.active_classes!r}")
        return OOD_STRUCT.pack(
            OOD_MAGIC,
            int(self.margin_min),
            int(self.margin_max),
            int(self.ac_q4_min),
            int(self.ac_q4_max),
            int(self.mav_min),
            int(self.mav_max),
            int(self.max_rail_cnt),
            int(self.active_classes),
            0,
        )

    @classmethod
    def from_bytes(cls, raw: bytes | list[int], default_classes: int = 6) -> "OodEnvelope":
        b = bytes(raw)
        if len(b) != OOD_BYTES:
            raise ValueError(f"OOD envelope must be {OOD_BYTES} bytes, got {len(b)}")
        if b == bytes(OOD_BYTES):
            return cls(enabled=False, active_classes=min(max(int(default_classes), 2), MAX_CLASSES))
        (
            magic,
            margin_min,
            margin_max,
            ac_q4_min,
            ac_q4_max,
            mav_min,
            mav_max,
            max_rail_cnt,
            active_classes,
            rsv,
        ) = OOD_STRUCT.unpack(b)
        if magic != OOD_MAGIC or rsv != 0 or not 2 <= active_classes <= MAX_CLASSES:
            raise ValueError(
                f"malformed OOD calibration envelope at 0x{OOD_OFFSET:04X}..0x{OOD_OFFSET + OOD_BYTES - 1:04X} "
                f"(magic=0x{magic:04x}, active_classes={active_classes}, rsv={rsv})"
            )
        return cls(
            enabled=True,
            margin_min=int(margin_min),
            margin_max=int(margin_max),
            ac_q4_min=int(ac_q4_min),
            ac_q4_max=int(ac_q4_max),
            mav_min=int(mav_min),
            mav_max=int(mav_max),
            max_rail_cnt=int(max_rail_cnt),
            active_classes=int(active_classes),
        )


@dataclass
class CnnParams:
    """Decoded INT8/INT32 parameters of BioTF-MinGRU (20 layers + tile mode flags + OOD envelope)."""

    # 20 nominal INT8 weight tensors (stem_k3/k7/k15 used when mode_in_ch == 0)
    stem_k3_w: np.ndarray   # (4, 3)
    stem_k7_w: np.ndarray   # (4, 7)
    stem_k15_w: np.ndarray  # (8, 15)
    dw1_w: np.ndarray       # (16, 7)
    pw1_w: np.ndarray       # (32, 16)
    dw2_w: np.ndarray       # (32, 7)
    pw2_w: np.ndarray       # (32, 32)
    dw3_w: np.ndarray       # (32, 7)
    pw3_w: np.ndarray       # (48, 32)
    dw4_w: np.ndarray       # (48, 5)
    pw4_w: np.ndarray       # (48, 48)
    zf_w: np.ndarray        # (24, 48)
    hf_w: np.ndarray        # (24, 48)
    zb_w: np.ndarray        # (24, 48)
    hb_w: np.ndarray        # (24, 48)
    c2d1_w: np.ndarray      # (8, 3, 3)
    dw2d2_w: np.ndarray     # (8, 3, 3)
    pw2d2_w: np.ndarray     # (16, 8)
    fc1_w: np.ndarray       # (48, 272)
    fc2_w: np.ndarray       # (N, 48)

    # 20 INT32 bias arrays
    stem_k3_b: np.ndarray   # (4,)
    stem_k7_b: np.ndarray   # (4,)
    stem_k15_b: np.ndarray  # (8,)
    dw1_b: np.ndarray       # (16,)
    pw1_b: np.ndarray       # (32,)
    dw2_b: np.ndarray       # (32,)
    pw2_b: np.ndarray       # (32,)
    dw3_b: np.ndarray       # (32,)
    pw3_b: np.ndarray       # (48,)
    dw4_b: np.ndarray       # (48,)
    pw4_b: np.ndarray       # (48,)
    zf_b: np.ndarray        # (24,)
    hf_b: np.ndarray        # (24,)
    zb_b: np.ndarray        # (24,)
    hb_b: np.ndarray        # (24,)
    c2d1_b: np.ndarray      # (8,)
    dw2d2_b: np.ndarray     # (8,)
    pw2d2_b: np.ndarray     # (16,)
    fc1_b: np.ndarray       # (48,)
    fc2_b: np.ndarray       # (N,)

    # 20 layer shifts (0..23)
    shift_stem_k3: int
    shift_stem_k7: int
    shift_stem_k15: int
    shift_dw1: int
    shift_pw1: int
    shift_dw2: int
    shift_pw2: int
    shift_dw3: int
    shift_pw3: int
    shift_dw4: int
    shift_pw4: int
    shift_zf: int
    shift_hf: int
    shift_zb: int
    shift_hb: int
    shift_c2d1: int
    shift_dw2d2: int
    shift_pw2d2: int
    shift_fc1: int
    shift_fc2: int

    ood_envelope: OodEnvelope = field(default_factory=OodEnvelope)
    mode_in_ch: int = MODE_IN_CH_1CH
    ch_pool_2d: bool = False
    # 4-ch stem weights in [out_c=8, kx=3, in_c=4] row-major order (required when mode_in_ch == 2)
    stem_g0_w: np.ndarray | None = None
    stem_g1_w: np.ndarray | None = None

    @property
    def n_classes(self) -> int:
        return int(self.fc2_w.shape[0])

    @property
    def active_classes(self) -> int:
        if self.ood_envelope.enabled and 2 <= self.ood_envelope.active_classes <= self.n_classes:
            return int(self.ood_envelope.active_classes)
        return self.n_classes

    @property
    def tile_mode_flags(self) -> int:
        return (
            (int(self.mode_in_ch) & 0x3)
            | ((1 if self.ch_pool_2d else 0) << 2)
            | ((int(self.active_classes) & 0x1F) << 3)
        )

    @property
    def stem_g0_b(self) -> np.ndarray:
        return np.concatenate([self.stem_k3_b, self.stem_k7_b], axis=0)

    @property
    def stem_g1_b(self) -> np.ndarray:
        return self.stem_k15_b

    def shift_dict(self) -> dict[str, int]:
        return {name: int(getattr(self, f"shift_{name}")) for name in LAYER_NAMES}


def _int8(byte: int) -> int:
    byte &= 0xFF
    return byte - 256 if byte >= 128 else byte


def _int32_le(data) -> int:
    value = 0
    for idx, byte in enumerate(data):
        value |= (byte & 0xFF) << (8 * idx)
    return value - (1 << 32) if value & (1 << 31) else value


def _uint32_le(data) -> int:
    value = 0
    for idx, byte in enumerate(data):
        value |= (byte & 0xFF) << (8 * idx)
    return value


def _i32_to_le(value: int) -> list[int]:
    value &= 0xFFFFFFFF
    return [(value >> (8 * i)) & 0xFF for i in range(4)]


def decode_weight_image(mem, n_classes: int = 6) -> CnnParams:
    """Decode a 26,624-byte BioTF-MinGRU image into CnnParams."""
    _validate_classes(n_classes)
    mem = list(mem)
    if len(mem) != IMAGE_BYTES or any(not _is_int(v) or not 0 <= v <= 255 for v in mem):
        raise ValueError(f"weight image must contain exactly {IMAGE_BYTES} byte values (0..255)")

    used = image_used_bytes(n_classes)
    if any(mem[used:OOD_OFFSET]):
        raise ValueError("unused tile padding bytes must be zero")

    ood_env = OodEnvelope.from_bytes(mem[OOD_OFFSET : OOD_OFFSET + OOD_BYTES], default_classes=n_classes)

    s_off = shift_offset(n_classes)
    shifts = mem[s_off : s_off + NUM_LAYERS]
    if any(not (SHIFT_MIN <= sh <= SHIFT_MAX) for sh in shifts):
        raise ValueError(f"all {NUM_LAYERS} shifts must be in {SHIFT_MIN}..{SHIFT_MAX}, got {shifts}")

    f_off = mode_flags_offset(n_classes)
    flags = _uint32_le(mem[f_off : f_off + MODE_FLAGS_BYTES])
    if flags >> 8:
        raise ValueError(f"tile_mode_flags reserved bits [31:8] must be zero, got 0x{flags:08x}")
    mode_in_ch = flags & 0x3
    if mode_in_ch not in VALID_MODE_IN_CH:
        raise ValueError(f"unsupported mode_in_ch={mode_in_ch}; expected one of {VALID_MODE_IN_CH}")
    ch_pool_2d = bool((flags >> 2) & 0x1)
    flags_active = (flags >> 3) & 0x1F
    if flags_active != 0:
        if not 2 <= flags_active <= MAX_CLASSES:
            raise ValueError(f"tile_mode_flags n_active_classes={flags_active} out of range 2..{MAX_CLASSES}")
        if ood_env.enabled and flags_active != ood_env.active_classes:
            raise ValueError(
                f"tile_mode_flags n_active_classes={flags_active} disagrees with "
                f"OOD envelope active_classes={ood_env.active_classes}"
            )

    b_off = bias_offset(n_classes)
    signed = np.array([_int8(b) for b in mem[:b_off]], dtype=np.int8)

    total_biases = FIXED_BIASES + int(n_classes)
    biases = [_int32_le(mem[b_off + 4 * i : b_off + 4 * i + 4]) for i in range(total_biases)]

    weights_kw: dict[str, np.ndarray] = {}
    biases_kw: dict[str, np.ndarray] = {}
    b_cur = 0
    for lname, lshape, blen in FIXED_LAYERS:
        biases_kw[f"{lname}_b"] = np.array(biases[b_cur : b_cur + blen], dtype=np.int32)
        b_cur += blen
        if lname in ("stem_k3", "stem_k7", "stem_k15"):
            continue
        woff = WEIGHT_OFFSETS[lname]
        wnum = int(np.prod(lshape))
        weights_kw[f"{lname}_w"] = signed[woff : woff + wnum].reshape(lshape).copy()

    stem_g0_w: np.ndarray | None = None
    stem_g1_w: np.ndarray | None = None
    if mode_in_ch == MODE_IN_CH_1CH:
        if any(mem[160:STEM_SLOT_BYTES]):
            raise ValueError("1-ch stem slot padding bytes 160..191 must be zero")
        weights_kw["stem_k3_w"] = signed[0:12].reshape(4, 3).copy()
        weights_kw["stem_k7_w"] = signed[12:40].reshape(4, 7).copy()
        weights_kw["stem_k15_w"] = signed[40:160].reshape(8, 15).copy()
    else:
        if shifts[0] != shifts[1]:
            raise ValueError(
                f"4-ch mode requires shift_stem_k3 == shift_stem_k7 (got {shifts[0]} != {shifts[1]})"
            )
        stem_g0_w = signed[0:96].reshape(STEM_4CH_SHAPE).copy()
        stem_g1_w = signed[96:192].reshape(STEM_4CH_SHAPE).copy()
        weights_kw["stem_k3_w"] = np.zeros((4, 3), dtype=np.int8)
        weights_kw["stem_k7_w"] = np.zeros((4, 7), dtype=np.int8)
        weights_kw["stem_k15_w"] = np.zeros((8, 15), dtype=np.int8)

    fc2_off = WEIGHT_OFFSETS["fc2"]
    fc2_num = int(n_classes) * FC2_IN_FEATURES
    weights_kw["fc2_w"] = signed[fc2_off : fc2_off + fc2_num].reshape(int(n_classes), FC2_IN_FEATURES).copy()
    biases_kw["fc2_b"] = np.array(biases[b_cur : b_cur + int(n_classes)], dtype=np.int32)

    shifts_kw = {f"shift_{lname}": int(shifts[i]) for i, lname in enumerate(LAYER_NAMES)}

    return CnnParams(
        **weights_kw,
        **biases_kw,
        **shifts_kw,
        ood_envelope=ood_env,
        mode_in_ch=mode_in_ch,
        ch_pool_2d=ch_pool_2d,
        stem_g0_w=stem_g0_w,
        stem_g1_w=stem_g1_w,
    )


def _check_i8_tensor(name: str, arr: object, shape: tuple[int, ...]) -> np.ndarray:
    w_arr = np.asarray(arr)
    if (
        w_arr.shape != shape
        or not np.issubdtype(w_arr.dtype, np.integer)
        or np.any(w_arr < -128)
        or np.any(w_arr > 127)
    ):
        raise ValueError(f"{name} must have shape {shape} and integer range -128..127")
    return w_arr


def encode_weight_image(params: CnnParams) -> bytes:
    """Encode CnnParams into a locked 26,624-byte BioTF-MinGRU image (inverse of decode)."""
    n = params.n_classes
    _validate_classes(n)
    if not _is_int(params.mode_in_ch) or int(params.mode_in_ch) not in VALID_MODE_IN_CH:
        raise ValueError(f"mode_in_ch must be in {VALID_MODE_IN_CH}, got {params.mode_in_ch!r}")
    if not isinstance(params.ch_pool_2d, (bool, np.bool_)):
        raise ValueError(f"ch_pool_2d must be bool, got {params.ch_pool_2d!r}")

    layer_specs = list(FIXED_LAYERS) + [("fc2", (n, FC2_IN_FEATURES), n)]
    for lname, wshape, blen in layer_specs:
        if params.mode_in_ch == MODE_IN_CH_1CH or lname not in ("stem_k3", "stem_k7", "stem_k15"):
            _check_i8_tensor(f"{lname}_w", getattr(params, f"{lname}_w"), wshape)
        b_arr = np.asarray(getattr(params, f"{lname}_b"))
        if (
            b_arr.shape != (blen,)
            or not np.issubdtype(b_arr.dtype, np.integer)
            or np.any(b_arr < -(1 << 31))
            or np.any(b_arr > (1 << 31) - 1)
        ):
            raise ValueError(f"{lname}_b must have shape {(blen,)} and signed 32-bit integer range")

    if params.mode_in_ch == MODE_IN_CH_4CH:
        if params.stem_g0_w is None or params.stem_g1_w is None:
            raise ValueError("mode_in_ch=2 (4-ch) requires stem_g0_w and stem_g1_w of shape (8, 3, 4)")
        _check_i8_tensor("stem_g0_w", params.stem_g0_w, STEM_4CH_SHAPE)
        _check_i8_tensor("stem_g1_w", params.stem_g1_w, STEM_4CH_SHAPE)
        if int(params.shift_stem_k3) != int(params.shift_stem_k7):
            raise ValueError(
                f"mode_in_ch=2 requires shift_stem_k3 == shift_stem_k7 "
                f"(got {params.shift_stem_k3} != {params.shift_stem_k7})"
            )

    shifts = [getattr(params, f"shift_{lname}") for lname in LAYER_NAMES]
    if any(not _is_int(v) or not (SHIFT_MIN <= int(v) <= SHIFT_MAX) for v in shifts):
        raise ValueError(f"all {NUM_LAYERS} shifts must be integers in {SHIFT_MIN}..{SHIFT_MAX}, got {shifts}")

    mem = bytearray(IMAGE_BYTES)

    def put_i8(off: int, arr: np.ndarray) -> None:
        flat = np.asarray(arr).reshape(-1).astype(np.int64)
        mem[off : off + flat.size] = bytes(int(v) & 0xFF for v in flat)

    if params.mode_in_ch == MODE_IN_CH_1CH:
        put_i8(WEIGHT_OFFSETS["stem_k3"], params.stem_k3_w)
        put_i8(WEIGHT_OFFSETS["stem_k7"], params.stem_k7_w)
        put_i8(WEIGHT_OFFSETS["stem_k15"], params.stem_k15_w)
    else:
        assert params.stem_g0_w is not None and params.stem_g1_w is not None
        put_i8(STEM_G0_OFFSET, params.stem_g0_w)
        put_i8(STEM_G1_OFFSET, params.stem_g1_w)

    for lname, _, _ in POST_STEM_LAYERS:
        put_i8(WEIGHT_OFFSETS[lname], getattr(params, f"{lname}_w"))
    put_i8(WEIGHT_OFFSETS["fc2"], params.fc2_w)

    b_off = bias_offset(n)
    bias_seq: list[int] = []
    for lname, _, _ in layer_specs:
        bias_seq.extend(int(v) for v in getattr(params, f"{lname}_b"))
    for i, v in enumerate(bias_seq):
        mem[b_off + 4 * i : b_off + 4 * i + 4] = bytes(_i32_to_le(v))

    s_off = shift_offset(n)
    for idx, sh in enumerate(shifts):
        mem[s_off + idx] = int(sh) & 0xFF

    f_off = mode_flags_offset(n)
    mem[f_off : f_off + MODE_FLAGS_BYTES] = bytes(_i32_to_le(params.tile_mode_flags))

    ood = params.ood_envelope if params.ood_envelope is not None else OodEnvelope()
    mem[OOD_OFFSET : OOD_OFFSET + OOD_BYTES] = ood.to_bytes()
    return bytes(mem)


def read_hex_image(path: str | Path) -> list[int]:
    """Read exactly 26,624 byte-width hex words; reject missing/truncated ROM."""
    data = []
    for raw in Path(path).read_text(encoding="ascii").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        data.append(int(line, 16))
    if len(data) != IMAGE_BYTES or any(not 0 <= v <= 255 for v in data):
        raise ValueError(f"CNN ROM must contain exactly {IMAGE_BYTES} byte-width hex words")
    return data
