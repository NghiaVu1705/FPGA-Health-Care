"""Bit-exact software model of the hardware Tiny CNN.

This mirrors the RTL CNN accelerator implementation exactly, including
integer truncation, stage shifts, 16-bit multiplication wrap, global maxpool,
and FC logic.
"""

from __future__ import annotations

import numpy as np
from common.weight_image import CnnParams


# ── Geometry and constraints ──────────────────────────────────────────────────
C1_H, C1_W = 32, 32
C2_H, C2_W = 16, 16
GAP_SIZE = 8


# ── Fixed-width integer helpers (matching RTL bit-widths exactly) ──────────────
def to_int16(value: int) -> int:
    val = int(value) & 0xFFFF
    return val - 0x10000 if val & 0x8000 else val


def to_int32(value: int) -> int:
    val = int(value) & 0xFFFFFFFF
    return val - 0x100000000 if val & 0x80000000 else val


def imul16(a: int, b: int) -> int:
    """Multiplies two signed integers and truncates the product to signed 16-bit.

    This mirrors the hardware behavior (in conv2d_engine.v and fc_layer.v) where
    the product of a signed 16-bit input and an 8-bit weight is assigned to a
    16-bit signed register (e.g., s2_prod / mac_prod), wrapping higher bits.
    """
    prod = (int(a) * int(b)) & 0xFFFF
    return prod - 0x10000 if prod & 0x8000 else prod


def clip16_to_int8(value: int) -> int:
    """Clips a signed 32-bit accumulator to signed 8-bit [-127, 127] (clip16/ST_CLIP)."""
    val32 = to_int32(value)
    if val32 > 127:
        return 127
    elif val32 < -127:
        return -127
    return val32


def bounded_relu(value: int) -> int:
    """Bounded ReLU: clamp(x, 0, 127) matching relu_unit.v."""
    v = to_int16(value)
    if v < 0:
        return 0
    elif v > 127:
        return 127
    return v


# ── Layer implementations ─────────────────────────────────────────────────────
def conv2d_dw(x: np.ndarray, w: np.ndarray, b: np.ndarray, shift: int) -> np.ndarray:
    """3x3 Depthwise Convolution with padding=1, bit-exact with conv2d_engine.v.

    x: (H, W, C) int16
    w: (C, 3, 3) int8
    b: (C,) int32
    returns: (H, W, C) int16 (after shift and clip16)
    """
    h, w_len, c = x.shape
    out = np.zeros_like(x, dtype=np.int16)

    for ch in range(c):
        bias = int(b[ch])
        for r in range(h):
            for col in range(w_len):
                acc = bias
                for kr in range(3):
                    for kc in range(3):
                        rr = r + kr - 1
                        cc = col + kc - 1
                        if 0 <= rr < h and 0 <= cc < w_len:
                            val = int(x[rr, cc, ch])
                        else:
                            val = 0  # Zero padding

                        # imul16 and sign-extend to 32-bit
                        prod = imul16(val, w[ch, kr, kc])
                        acc = to_int32(acc + prod)

                # Arithmetic shift right
                val_shifted = to_int32(acc >> shift)
                out[r, col, ch] = clip16_to_int8(val_shifted)

    return out


def conv2d_pw(x: np.ndarray, w: np.ndarray, b: np.ndarray, shift: int) -> np.ndarray:
    """1x1 Pointwise Convolution, bit-exact with conv2d_engine.v.

    x: (H, W, C_IN) int16
    w: (C_OUT, C_IN) int8
    b: (C_OUT,) int32
    returns: (H, W, C_OUT) int16 (after shift and clip16)
    """
    h, w_len, c_in = x.shape
    c_out = w.shape[0]
    out = np.zeros((h, w_len, c_out), dtype=np.int16)

    for co in range(c_out):
        bias = int(b[co])
        for r in range(h):
            for col in range(w_len):
                acc = bias
                for ci in range(c_in):
                    val = int(x[r, col, ci])
                    prod = imul16(val, w[co, ci])
                    acc = to_int32(acc + prod)

                val_shifted = to_int32(acc >> shift)
                out[r, col, co] = clip16_to_int8(val_shifted)

    return out


def maxpool2d(x: np.ndarray) -> np.ndarray:
    """2x2 Max Pooling, stride=2, bit-exact with maxpool_unit.v.

    x: (H, W, C) int16
    returns: (H/2, W/2, C) int16
    """
    h, w, c = x.shape
    h_out, w_out = h // 2, w // 2
    out = np.zeros((h_out, w_out, c), dtype=np.int16)

    for r in range(h_out):
        for col in range(w_out):
            for ch in range(c):
                v0 = x[2 * r, 2 * col, ch]
                v1 = x[2 * r, 2 * col + 1, ch]
                v2 = x[2 * r + 1, 2 * col, ch]
                v3 = x[2 * r + 1, 2 * col + 1, ch]
                out[r, col, ch] = max(v0, v1, v2, v3)

    return out


def global_maxpool(x: np.ndarray) -> np.ndarray:
    """Global Max Pooling over HxW spatial dimensions, bit-exact with global_maxpool_unit.v.

    x: (H, W, C) int16
    returns: (C,) int16
    """
    h, w, c = x.shape
    out = np.zeros(c, dtype=np.int16)

    # HARDWARE QUIRK — gap_out registers are initialized to 0, not -32768.
    # If all inputs are negative, the output for that channel is clamped to 0.
    for ch in range(c):
        max_val = 0
        for r in range(h):
            for col in range(w):
                val = x[r, col, ch]
                if val > max_val:
                    max_val = val
        out[ch] = max_val

    return out


def fully_connected(gap_in: np.ndarray, w: np.ndarray, b: np.ndarray, shift: int) -> np.ndarray:
    """Fully Connected layer, bit-exact with fc_layer.v.

    gap_in: (C_IN,) int16
    w: (C_OUT, C_IN) int8
    b: (C_OUT,) int32
    returns: (C_OUT,) int8 (logits)
    """
    c_out, c_in = w.shape
    logits = np.zeros(c_out, dtype=np.int8)

    for co in range(c_out):
        acc = int(b[co])
        for ci in range(c_in):
            val = int(gap_in[ci])
            # HARDWARE QUIRK — 16-bit multiplication wrap.
            prod = imul16(val, w[co, ci])
            acc = to_int32(acc + prod)

        val_shifted = to_int32(acc >> shift)
        logits[co] = clip16_to_int8(val_shifted)

    return logits


def argmax_sequential(logits: np.ndarray) -> int:
    """Argmax operator matching ST_ARG_A / ST_ARG_B serial comparison logic.

    In case of ties, the smaller index is preferred.
    """
    best_val = logits[0]
    best_idx = 0
    for i in range(1, len(logits)):
        if logits[i] > best_val:
            best_val = logits[i]
            best_idx = i
    return best_idx


# ── Top-level forward pass ────────────────────────────────────────────────────
def cnn_forward(spec: np.ndarray, params: CnnParams) -> dict[str, np.ndarray | int]:
    """Execute the full Tiny CNN inference pipeline, bit-exact with the hardware.

    spec: (32, 32) uint8 spectrogram
    params: CnnParams
    returns: dict containing intermediate activations, logits, and predicted class.
    """
    # Head constraints
    assert spec.shape == (32, 32), f"expected (32, 32) spectrogram, got {spec.shape}"
    x = spec.astype(np.int16)[:, :, np.newaxis]  # shape (32, 32, 1)

    # ── Block 1 ──
    # 1. DW1 (Conv + shift + clip16)
    dw1_out = conv2d_dw(x, params.dw1_w, params.dw1_b, 7)  # HW fixed shift=7
    # 2. ReLU1
    relu1_out = np.vectorize(bounded_relu)(dw1_out).astype(np.int16)
    # 3. PW1 (Conv + shift + clip16)
    pw1_out = conv2d_pw(relu1_out, params.pw1_w, params.pw1_b, 7)  # HW fixed shift=7
    # 4. ReLU2
    relu2_out = np.vectorize(bounded_relu)(pw1_out).astype(np.int16)
    # 5. MaxPool1
    mp1_out = maxpool2d(relu2_out)

    # ── Block 2 ──
    # 6. DW2
    dw2_out = conv2d_dw(mp1_out, params.dw2_w, params.dw2_b, 7)  # HW fixed shift=7
    # 7. ReLU3
    relu3_out = np.vectorize(bounded_relu)(dw2_out).astype(np.int16)
    # 8. PW2
    pw2_out = conv2d_pw(relu3_out, params.pw2_w, params.pw2_b, 6)  # HW fixed shift=6
    # 9. ReLU4
    relu4_out = np.vectorize(bounded_relu)(pw2_out).astype(np.int16)
    # 10. MaxPool2
    mp2_out = maxpool2d(relu4_out)

    # ── Back-end ──
    # 11. GlobalMaxPool
    gap_out = global_maxpool(mp2_out)
    # 12. Fully Connected
    logits = fully_connected(gap_out, params.fc_w, params.fc_b, params.shift_fc)
    # 13. Argmax
    predicted_class = argmax_sequential(logits)

    return {
        "dw1": dw1_out,
        "relu1": relu1_out,
        "pw1": pw1_out,
        "relu2": relu2_out,
        "mp1": mp1_out,
        "dw2": dw2_out,
        "relu3": relu3_out,
        "pw2": pw2_out,
        "relu4": relu4_out,
        "mp2": mp2_out,
        "gap": gap_out,
        "logits": logits,
        "class": predicted_class,
    }
