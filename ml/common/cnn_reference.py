"""Bit-exact software reference model of the TinyCNN-v2 hardware accelerator.

Strictly implements the LOCKED TinyCNN-v2 HW/SW contract:
  - Input: 32x32 uint8 spectrogram X[t][f] (t=0..31 time hops, f=0..31 freq bins, 0..127)
  - Arithmetic: exact signed INT8 weight x UINT8 activation -> INT32 MAC + INT32 bias
    (NO 16-bit product wrap), arithmetic right shift (acc >> shift, shift in 0..15)
  - Conv1 (3x3, 1->8, pad=1, ReLU, shift_c1) -> clamp [0, 127] -> 32x32x8
  - MaxPool1 (2x2, stride=2) -> 16x16x8
  - DW2 (3x3, 8->8, groups=8, pad=1, ReLU, shift_dw2) -> clamp [0, 127] -> 16x16x8
  - PW2 (1x1, 8->16, ReLU, shift_pw2) -> clamp [0, 127] -> 16x16x16
  - MaxPool2 (2x2, stride=2) -> 8x8x16 (t=0..7, f=0..7, c=0..15)
  - Dual Time-Only Frequency-Preserving Pool (8x8x16 -> 128 uint8):
      b=0..3 (f in {2*b, 2*b+1}), pool over t=0..7 and df=0..1 (16 pixels):
        feat[0..63]   (b*16 + c)      = max(FM[0:8, 2*b:2*b+2, c])
        feat[64..127] (64 + b*16 + c) = sum(FM[0:8, 2*b:2*b+2, c]) >> 4
  - FC (128->N, shift_fc): clamp((bias + sum feat*W) >> shift_fc, -127, 127) -> int8
  - Argmax: lowest index with strictly greatest signed logit.
"""

from __future__ import annotations

import numpy as np

from common.weight_image import CnnParams


# ── Geometry constants ────────────────────────────────────────────────────────
INPUT_H, INPUT_W = 32, 32
POOL1_H, POOL1_W = 16, 16
POOL2_H, POOL2_W = 8, 8
FREQ_BANDS = 4
POOL_FEATURES = 128


# ── Exact fixed-width integer helpers ─────────────────────────────────────────
def to_int32(value: int) -> int:
    val = int(value) & 0xFFFFFFFF
    return val - 0x100000000 if val & 0x80000000 else val


def _wrap_int32(arr: np.ndarray) -> np.ndarray:
    """Wrap arbitrary int64 sums modulo 2^32 to signed int32 (exact 32-bit MAC)."""
    u = (arr.astype(np.int64) + (1 << 31)) & 0xFFFFFFFF
    return (u - (1 << 31)).astype(np.int32)


def _shift_relu_u8(acc: np.ndarray, shift: int) -> np.ndarray:
    """Arithmetic right shift of int32 accumulator and clamp to [0, 127] uint8."""
    acc32 = _wrap_int32(acc)
    shifted = np.right_shift(acc32, np.int32(shift))
    return np.clip(shifted, 0, 127).astype(np.uint8)


def _shift_clip_i8(acc: np.ndarray, shift: int) -> np.ndarray:
    """Arithmetic right shift of int32 accumulator and clamp to [-127, 127] int8."""
    acc32 = _wrap_int32(acc)
    shifted = np.right_shift(acc32, np.int32(shift))
    return np.clip(shifted, -127, 127).astype(np.int8)


# ── Layer implementations ─────────────────────────────────────────────────────
def conv1_3x3_relu(x: np.ndarray, w: np.ndarray, b: np.ndarray, shift: int) -> np.ndarray:
    """3x3 Conv1 (1->8, pad=1, ReLU, dynamic shift).

    x: (32, 32) uint8
    w: (8, 3, 3) int8
    b: (8,) int32
    returns: (32, 32, 8) uint8 in [0, 127]
    """
    h, w_len = x.shape
    c_out = w.shape[0]
    padded = np.pad(x.astype(np.int64), ((1, 1), (1, 1)), mode="constant", constant_values=0)
    w64 = w.astype(np.int64)
    acc = np.broadcast_to(b.astype(np.int64)[None, None, :], (h, w_len, c_out)).copy()
    for ky in range(3):
        for kx in range(3):
            patch = padded[ky : ky + h, kx : kx + w_len]  # (H, W)
            # patch[:, :, None] * w64[:, ky, kx][None, None, :]
            acc += patch[:, :, None] * w64[:, ky, kx][None, None, :]
    return _shift_relu_u8(acc, shift)


def conv2d_dw_relu(x: np.ndarray, w: np.ndarray, b: np.ndarray, shift: int) -> np.ndarray:
    """3x3 Depthwise Conv (C->C, groups=C, pad=1, ReLU, dynamic shift).

    x: (H, W, C) uint8
    w: (C, 3, 3) int8
    b: (C,) int32
    returns: (H, W, C) uint8 in [0, 127]
    """
    h, w_len, c = x.shape
    padded = np.pad(x.astype(np.int64), ((1, 1), (1, 1), (0, 0)), mode="constant", constant_values=0)
    w64 = w.astype(np.int64)
    acc = np.broadcast_to(b.astype(np.int64)[None, None, :], (h, w_len, c)).copy()
    for ky in range(3):
        for kx in range(3):
            acc += padded[ky : ky + h, kx : kx + w_len, :] * w64[:, ky, kx][None, None, :]
    return _shift_relu_u8(acc, shift)


def conv2d_pw_relu(x: np.ndarray, w: np.ndarray, b: np.ndarray, shift: int) -> np.ndarray:
    """1x1 Pointwise Conv (C_in->C_out, ReLU, dynamic shift).

    x: (H, W, C_in) uint8
    w: (C_out, C_in) int8
    b: (C_out,) int32
    returns: (H, W, C_out) uint8 in [0, 127]
    """
    acc = x.astype(np.int64) @ w.astype(np.int64).T + b.astype(np.int64)[None, None, :]
    return _shift_relu_u8(acc, shift)


def maxpool2d(x: np.ndarray) -> np.ndarray:
    """2x2 MaxPool, stride=2.

    x: (H, W, C) uint8
    returns: (H/2, W/2, C) uint8
    """
    h, w, c = x.shape
    return x.reshape(h // 2, 2, w // 2, 2, c).max(axis=(1, 3)).astype(np.uint8)


def dual_freq_pool(x: np.ndarray) -> np.ndarray:
    """Dual Time-Only Frequency-Preserving Pool (8x8x16 -> 128 uint8).

    Partitions f=0..7 into 4 bands b=0..3 (f in {2*b, 2*b+1}), pools across
    all t=0..7 and df=0..1 (16 pixels per (b, c)):
      feat[0..63]   (b*16 + c)      = max
      feat[64..127] (64 + b*16 + c) = sum >> 4
    """
    h, w, c = x.shape
    if (h, w, c) != (POOL2_H, POOL2_W, 16):
        raise ValueError(f"expected (8, 8, 16) feature map, got {x.shape}")
    # Reshape (t=8, f=8, c=16) -> (t=8, b=4, df=2, c=16)
    bands = x.reshape(POOL2_H, FREQ_BANDS, 2, 16)
    max_bc = bands.max(axis=(0, 2)).astype(np.uint8)                  # (4, 16)
    sum_bc = bands.astype(np.int32).sum(axis=(0, 2))                  # (4, 16)
    avg_bc = np.right_shift(sum_bc, np.int32(4)).astype(np.uint8)     # (4, 16)
    return np.concatenate([max_bc.reshape(64), avg_bc.reshape(64)], axis=0)


def fully_connected(feat: np.ndarray, w: np.ndarray, b: np.ndarray, shift: int) -> np.ndarray:
    """Fully Connected layer (128->N, dynamic shift, clip [-127, 127]).

    feat: (128,) uint8
    w: (N, 128) int8
    b: (N,) int32
    returns: (N,) int8
    """
    acc = b.astype(np.int64) + w.astype(np.int64) @ feat.astype(np.int64)
    return _shift_clip_i8(acc, shift)


def argmax_sequential(logits: np.ndarray) -> int:
    """Argmax operator: lowest index with strictly greatest signed logit."""
    best_val = int(logits[0])
    best_idx = 0
    for i in range(1, len(logits)):
        val = int(logits[i])
        if val > best_val:
            best_val = val
            best_idx = i
    return best_idx


# ── Top-level forward pass ────────────────────────────────────────────────────
def cnn_forward(spec: np.ndarray, params: CnnParams) -> dict[str, np.ndarray | int]:
    """Execute the full TinyCNN-v2 inference pipeline, bit-exact with RTL.

    spec: (32, 32) uint8 spectrogram X[t][f] (values 0..127)
    params: CnnParams (TinyCNN-v2)
    returns: dict containing intermediate activations, logits (int8), and predicted class.
    """
    arr = np.asarray(spec, dtype=np.uint8)
    if arr.shape != (INPUT_H, INPUT_W):
        raise ValueError(f"expected (32, 32) spectrogram, got {arr.shape}")

    # Block 1: Conv1 (3x3, 1->8, pad=1, ReLU, shift_c1) -> MaxPool1 (2x2)
    conv1_out = conv1_3x3_relu(arr, params.conv1_w, params.conv1_b, params.shift_c1)
    mp1_out = maxpool2d(conv1_out)

    # Block 2: DW2 (3x3, 8->8, pad=1, ReLU, shift_dw2) -> PW2 (1x1, 8->16, ReLU, shift_pw2) -> MaxPool2
    dw2_out = conv2d_dw_relu(mp1_out, params.dw2_w, params.dw2_b, params.shift_dw2)
    pw2_out = conv2d_pw_relu(dw2_out, params.pw2_w, params.pw2_b, params.shift_pw2)
    mp2_out = maxpool2d(pw2_out)

    # Head: Dual Time-Only Freq-Preserving Pool -> FC (128->N, shift_fc) -> Argmax
    pool_out = dual_freq_pool(mp2_out)
    logits = fully_connected(pool_out, params.fc_w, params.fc_b, params.shift_fc)
    predicted_class = argmax_sequential(logits)

    return {
        "conv1": conv1_out,
        "mp1": mp1_out,
        "dw2": dw2_out,
        "pw2": pw2_out,
        "mp2": mp2_out,
        "pool": pool_out,
        "logits": logits,
        "class": predicted_class,
    }
