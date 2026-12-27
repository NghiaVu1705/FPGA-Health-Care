"""Bit-exact software reference model of the BioTF-MinGRU hardware accelerator.

Strictly implements the LOCKED BioTF-MinGRU v5 HW/SW contract (26,624 B tile):
  - Tap 1 input: 2048 signed int16 raw samples ``raw[0..2047]``
  - Tap 2 input: 32x32 uint8 AC-Sqrt + Col-0 Hop Log2-Gain spectrogram ``spec[0..31, 0..31]``
  - Universal integer arithmetic:
      * Signed INT32 MAC accumulators wrap modulo 2^32 two's-complement, initialized to INT32 bias
      * 5-bit unsigned shifts ``s in 0..23`` with two's-complement floor right shift ``acc >> s``
      * relu_u8(acc, s) = clamp(acc >> s, 0, 127)
      * clip_i8(acc, s) = clamp(acc >> s, -127, 127)
      * gate_u8(acc, s) = clamp((acc >> s) + 64, 0, 128)   (Q0.7 hard-sigmoid, 0 LUTs)
  - 1D Temporal Branch:
      1. Stem -> (16, 512):
         - mode_in_ch == 0 (1-ch): Multi-scale stem (k=3->4ch, k=7->4ch, k=15->8ch, stride=2) + MaxPool1d(2)
         - mode_in_ch == 2 (4-ch): 4x512 block-packed raw -> G0(4->8, k=3, d=1, pad=1, s=1)
                                   + G1(4->8, k=3, d=2, pad=2, s=1) (no MaxPool1d(2))
      2. Stage 1 (d=1): DW(16, k=7) -> PW(16->32) + Fused MaxPool1d(2) -> (32, 256)
      3. Stage 2 Residual (d=2): DW(32, k=7, d=2) -> PW(32->32, clip_i8) + skip -> [0,127] -> MaxPool1d(2) -> (32, 128)
      4. Stage 3 (d=4): DW(32, k=7, d=4) -> PW(32->48) + Fused MaxPool1d(2) -> (48, 64)
      5. Stage 4 Residual (d=8): DW(48, k=5, d=8) -> PW(48->48, clip_i8) + skip -> [0,127] -> (48, 64)
         tcn_max[c] = max_{t=0..63} FM[c, t] (48 uint8)
      6. Q0.7 Shift-Convex Bi-MinGRU (H=24 fwd + 24 bwd over T=64):
         state = ((128 - z) * state + z * h_tilde + 64) >> 7
         u = max(0, state) -> gru_max (48 uint8) + gru_avg (sum >> 6, 48 uint8)
  - 2D Spectral Branch:
      7. Conv2d(1->8, 3x3) + MaxPool2d(2x2) -> DW2d(8, 3x3) -> PW2d(8->16) + MaxPool2d(2x2)
         -> ch_pool_2d == False: 4-band Dual Time-Only Frequency-Preserving Pool (max + sum>>4) -> 128 uint8
         -> ch_pool_2d == True:  4-ch Block-Preserving Freq+Subtime Pool (max + sum>>4) -> 128 uint8
  - Fusion Head:
      8. feat[0..271] = concat(gru_max[48], gru_avg[48], tcn_max[48], spec_feat[128])
         fc1 (272 -> 48, relu_u8) -> fc2 (48 -> N, clip_i8) -> sequential argmax + top1_top2_margin
"""

from __future__ import annotations

import numpy as np

from common.weight_image import CnnParams, MODE_IN_CH_4CH

# ── Geometry constants ────────────────────────────────────────────────────────
RAW_SAMPLES = 2048
RAW_4CH_LEN = 512
INPUT_H, INPUT_W = 32, 32
POOL1_H, POOL1_W = 16, 16
POOL2_H, POOL2_W = 8, 8
FREQ_BANDS = 4
SPEC_FEATURES = 128
FUSION_FEATURES = 272


# ── Exact fixed-width integer helpers ─────────────────────────────────────────
def to_int16(value: int) -> int:
    val = int(value) & 0xFFFF
    return val - 0x10000 if val & 0x8000 else val


def to_int32(value: int) -> int:
    val = int(value) & 0xFFFFFFFF
    return val - 0x100000000 if val & 0x80000000 else val


def _wrap_int16(arr: np.ndarray) -> np.ndarray:
    u = (arr.astype(np.int64) + (1 << 15)) & 0xFFFF
    return (u - (1 << 15)).astype(np.int16)


def _wrap_int32(arr: np.ndarray) -> np.ndarray:
    """Wrap arbitrary int64 sums modulo 2^32 to signed int32 (exact 32-bit MAC)."""
    u = (arr.astype(np.int64) + (1 << 31)) & 0xFFFFFFFF
    return (u - (1 << 31)).astype(np.int32)


def _shift_relu_u8(acc: np.ndarray, shift: int) -> np.ndarray:
    acc32 = _wrap_int32(acc)
    shifted = np.right_shift(acc32, np.int32(shift))
    return np.clip(shifted, 0, 127).astype(np.uint8)


def _shift_clip_i8(acc: np.ndarray, shift: int) -> np.ndarray:
    acc32 = _wrap_int32(acc)
    shifted = np.right_shift(acc32, np.int32(shift))
    return np.clip(shifted, -127, 127).astype(np.int8)


def _shift_gate_u8(acc: np.ndarray, shift: int) -> np.ndarray:
    acc32 = _wrap_int32(acc)
    shifted = np.right_shift(acc32, np.int32(shift)).astype(np.int32) + 64
    return np.clip(shifted, 0, 128).astype(np.uint8)


# ── 1D Convolution, Pooling & Bi-MinGRU primitives ────────────────────────────
def conv1d_stem_relu(raw: np.ndarray, w: np.ndarray, b: np.ndarray, shift: int) -> np.ndarray:
    """1D Stem Conv (C_in=1 -> C_out, stride=2, pad=K//2, ReLU uint8).

    raw: (2048,) int16
    w: (C_out, K) int8
    b: (C_out,) int32
    returns: (C_out, 1024) uint8
    """
    c_out, k = w.shape
    pad = k // 2
    out_len = RAW_SAMPLES // 2  # 1024
    padded = np.pad(raw.astype(np.int64), (pad, pad), mode="constant", constant_values=0)
    w64 = w.astype(np.int64)
    acc = np.broadcast_to(b.astype(np.int64)[:, None], (c_out, out_len)).copy()
    for kx in range(k):
        patch = padded[kx : kx + 2 * out_len : 2]  # (1024,)
        acc = _wrap_int32(acc + w64[:, kx : kx + 1] * patch[None, :]).astype(np.int64)
    return _shift_relu_u8(acc, shift)


def conv1d_stem_4ch_relu(
    raw: np.ndarray,
    w: np.ndarray,
    b: np.ndarray,
    shift: int,
    *,
    dilation: int = 1,
) -> np.ndarray:
    """4-ch Block-Packed 1D Stem Conv (C_in=4 -> C_out=8, k=3, s=1, pad=dilation, ReLU uint8).

    raw: (2048,) int16 laid out as 4 contiguous 512-sample channels [ch0, ch1, ch2, ch3]
    w: (8, 3, 4) int8 in [out_c, kx, in_c] order (matches RTL sp_k={kx[1:0], in_c[1:0]})
    b: (8,) int32
    returns: (8, 512) uint8
    """
    ch4 = raw.reshape(4, RAW_4CH_LEN).astype(np.int64)
    pad = dilation
    padded = np.pad(ch4, ((0, 0), (pad, pad)), mode="constant", constant_values=0)
    w64 = w.astype(np.int64)  # (8, 3, 4)
    acc = np.broadcast_to(b.astype(np.int64)[:, None], (8, RAW_4CH_LEN)).copy()
    for kx in range(3):
        off = kx * dilation
        for ic in range(4):
            patch = padded[ic, off : off + RAW_4CH_LEN]
            acc = _wrap_int32(acc + w64[:, kx, ic : ic + 1] * patch[None, :]).astype(np.int64)
    return _shift_relu_u8(acc, shift)


def conv1d_dw_relu(
    x: np.ndarray,
    w: np.ndarray,
    b: np.ndarray,
    shift: int,
    *,
    dilation: int = 1,
) -> np.ndarray:
    """1D Depthwise Conv (C -> C, stride=1, pad=(K//2)*dilation, ReLU uint8)."""
    c, length = x.shape
    k = w.shape[1]
    pad = (k // 2) * dilation
    padded = np.pad(x.astype(np.int64), ((0, 0), (pad, pad)), mode="constant", constant_values=0)
    w64 = w.astype(np.int64)
    acc = np.broadcast_to(b.astype(np.int64)[:, None], (c, length)).copy()
    for kx in range(k):
        off = kx * dilation
        acc = _wrap_int32(acc + w64[:, kx : kx + 1] * padded[:, off : off + length]).astype(np.int64)
    return _shift_relu_u8(acc, shift)


def conv1d_pw(
    x: np.ndarray,
    w: np.ndarray,
    b: np.ndarray,
    shift: int,
    *,
    mode: str = "relu_u8",
) -> np.ndarray:
    """1D Pointwise Conv (C_in -> C_out across L tokens) with exact 32-bit MAC wrap."""
    c_out, c_in = w.shape
    _, length = x.shape
    x64 = x.astype(np.int64)
    w64 = w.astype(np.int64)
    acc = np.broadcast_to(b.astype(np.int64)[:, None], (c_out, length)).copy()
    for ic in range(c_in):
        acc = _wrap_int32(acc + w64[:, ic : ic + 1] * x64[ic : ic + 1, :]).astype(np.int64)
    if mode == "relu_u8":
        return _shift_relu_u8(acc, shift)
    if mode == "clip_i8":
        return _shift_clip_i8(acc, shift)
    if mode == "gate_u8":
        return _shift_gate_u8(acc, shift)
    raise ValueError(f"unknown mode {mode!r}")


def maxpool1d_2(x: np.ndarray) -> np.ndarray:
    """1D MaxPool(kernel=2, stride=2): (C, 2*P) -> (C, P) uint8."""
    c, length = x.shape
    return x.reshape(c, length // 2, 2).max(axis=2).astype(np.uint8)


def bimingru_q07(
    fm: np.ndarray,
    params: CnnParams,
) -> tuple[np.ndarray, np.ndarray]:
    """0-LUT Q0.7 Shift-Convex Bidirectional MinGRU over (48, 64) uint8 tokens."""
    zf = conv1d_pw(fm, params.zf_w, params.zf_b, params.shift_zf, mode="gate_u8").astype(np.int32)
    hf = conv1d_pw(fm, params.hf_w, params.hf_b, params.shift_hf, mode="clip_i8").astype(np.int32)
    zb = conv1d_pw(fm, params.zb_w, params.zb_b, params.shift_zb, mode="gate_u8").astype(np.int32)
    hb = conv1d_pw(fm, params.hb_w, params.hb_b, params.shift_hb, mode="clip_i8").astype(np.int32)

    hidden, steps = zf.shape  # 24, 64
    uf = np.empty((hidden, steps), dtype=np.uint8)
    state_f = np.zeros(hidden, dtype=np.int32)
    for t in range(steps):
        z_t = zf[:, t]
        h_t = hf[:, t]
        state_f = np.right_shift((128 - z_t) * state_f + z_t * h_t + 64, np.int32(7)).astype(np.int32)
        uf[:, t] = np.maximum(0, state_f).astype(np.uint8)

    ub = np.empty((hidden, steps), dtype=np.uint8)
    state_b = np.zeros(hidden, dtype=np.int32)
    for t in range(steps - 1, -1, -1):
        z_t = zb[:, t]
        h_t = hb[:, t]
        state_b = np.right_shift((128 - z_t) * state_b + z_t * h_t + 64, np.int32(7)).astype(np.int32)
        ub[:, t] = np.maximum(0, state_b).astype(np.uint8)

    u_bi = np.concatenate([uf, ub], axis=0)  # (48, 64) uint8
    gru_max = u_bi.max(axis=1).astype(np.uint8)
    gru_avg = np.right_shift(u_bi.astype(np.int32).sum(axis=1), np.int32(6)).astype(np.uint8)
    return gru_max, gru_avg


# ── 2D Spectral Branch primitives ─────────────────────────────────────────────
def conv1_3x3_relu(x: np.ndarray, w: np.ndarray, b: np.ndarray, shift: int) -> np.ndarray:
    """3x3 Conv2d (1->8, pad=1, ReLU uint8)."""
    h, w_len = x.shape
    c_out = w.shape[0]
    padded = np.pad(x.astype(np.int64), ((1, 1), (1, 1)), mode="constant", constant_values=0)
    w64 = w.astype(np.int64)
    acc = np.broadcast_to(b.astype(np.int64)[None, None, :], (h, w_len, c_out)).copy()
    for ky in range(3):
        for kx in range(3):
            patch = padded[ky : ky + h, kx : kx + w_len]
            acc = _wrap_int32(acc + patch[:, :, None] * w64[:, ky, kx][None, None, :]).astype(np.int64)
    return _shift_relu_u8(acc, shift)


def conv2d_dw_relu(x: np.ndarray, w: np.ndarray, b: np.ndarray, shift: int) -> np.ndarray:
    """3x3 Depthwise Conv2d (C->C, groups=C, pad=1, ReLU uint8)."""
    h, w_len, c = x.shape
    padded = np.pad(x.astype(np.int64), ((1, 1), (1, 1), (0, 0)), mode="constant", constant_values=0)
    w64 = w.astype(np.int64)
    acc = np.broadcast_to(b.astype(np.int64)[None, None, :], (h, w_len, c)).copy()
    for ky in range(3):
        for kx in range(3):
            acc = _wrap_int32(acc + padded[ky : ky + h, kx : kx + w_len, :] * w64[:, ky, kx][None, None, :]).astype(
                np.int64
            )
    return _shift_relu_u8(acc, shift)


def conv2d_pw_relu(x: np.ndarray, w: np.ndarray, b: np.ndarray, shift: int) -> np.ndarray:
    """1x1 Pointwise Conv2d (C_in->C_out, ReLU uint8)."""
    h, w_len, c_in = x.shape
    c_out = w.shape[0]
    x64 = x.astype(np.int64)
    w64 = w.astype(np.int64)
    acc = np.broadcast_to(b.astype(np.int64)[None, None, :], (h, w_len, c_out)).copy()
    for ic in range(c_in):
        acc = _wrap_int32(acc + x64[:, :, ic : ic + 1] * w64[None, None, :, ic]).astype(np.int64)
    return _shift_relu_u8(acc, shift)


def maxpool2d(x: np.ndarray) -> np.ndarray:
    """2x2 MaxPool, stride=2: (H, W, C) -> (H/2, W/2, C) uint8."""
    h, w, c = x.shape
    return x.reshape(h // 2, 2, w // 2, 2, c).max(axis=(1, 3)).astype(np.uint8)


def dual_freq_pool(x: np.ndarray, *, ch_pool_2d: bool = False) -> np.ndarray:
    """Dual 2D Pool (8x8x16 -> 128 uint8): frequency-preserving (default) or 4-ch block-preserving."""
    h, w, c = x.shape
    if (h, w, c) != (POOL2_H, POOL2_W, 16):
        raise ValueError(f"expected (8, 8, 16) feature map, got {x.shape}")
    if ch_pool_2d:
        # 4 channel blocks (y[2:1]) x 2 sub-time rows (y[0]) x 8 freq bins (x[2:0])
        blocks = x.reshape(4, 2, POOL2_W, 16)
        max_bc = blocks.max(axis=(1, 2)).astype(np.uint8)
        sum_bc = blocks.astype(np.int32).sum(axis=(1, 2))
        avg_bc = np.right_shift(sum_bc, np.int32(4)).astype(np.uint8)
    else:
        bands = x.reshape(POOL2_H, FREQ_BANDS, 2, 16)
        max_bc = bands.max(axis=(0, 2)).astype(np.uint8)
        sum_bc = bands.astype(np.int32).sum(axis=(0, 2))
        avg_bc = np.right_shift(sum_bc, np.int32(4)).astype(np.uint8)
    return np.concatenate([max_bc.reshape(64), avg_bc.reshape(64)], axis=0)


# ── Linear, Argmax & Margin helpers ───────────────────────────────────────────
def linear_layer(
    feat: np.ndarray,
    w: np.ndarray,
    b: np.ndarray,
    shift: int,
    *,
    relu: bool,
) -> np.ndarray:
    """Linear layer with exact sequential 32-bit MAC wrap."""
    c_out, c_in = w.shape
    f64 = feat.astype(np.int64)
    w64 = w.astype(np.int64)
    acc = b.astype(np.int64).copy()
    for k in range(c_in):
        acc = _wrap_int32(acc + w64[:, k] * f64[k]).astype(np.int64)
    return _shift_relu_u8(acc, shift) if relu else _shift_clip_i8(acc, shift)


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


def compute_top1_top2_margin(logits: np.ndarray, active_classes: int) -> int:
    """Exact uint8 (top1 - top2) margin evaluated over ``logits[0 .. active_classes-1]``."""
    k = int(active_classes)
    if not 2 <= k <= len(logits):
        k = len(logits)
    vals = sorted((int(v) for v in logits[:k]), reverse=True)
    return int(vals[0] - vals[1]) & 0xFF


# ── Top-level forward pass ────────────────────────────────────────────────────
def cnn_forward(
    spec: np.ndarray,
    params: CnnParams,
    raw_samples: np.ndarray | None = None,
) -> dict[str, np.ndarray | int]:
    """Execute the full BioTF-MinGRU inference pipeline, bit-exact with RTL."""
    if raw_samples is None:
        raw_samples = getattr(spec, "raw_samples", None)
    if raw_samples is None:
        raw_i16 = np.zeros(RAW_SAMPLES, dtype=np.int16)
    else:
        raw_arr = np.asarray(raw_samples).reshape(-1)
        if raw_arr.shape[0] != RAW_SAMPLES:
            raise ValueError(f"expected {RAW_SAMPLES} raw samples, got {raw_arr.shape[0]}")
        raw_i16 = _wrap_int16(raw_arr)

    arr = np.asarray(spec, dtype=np.uint8)
    if arr.shape != (INPUT_H, INPUT_W):
        raise ValueError(f"expected (32, 32) spectrogram, got {arr.shape}")

    # 1. 1D Stem -> (16, 512)
    if params.mode_in_ch == MODE_IN_CH_4CH:
        assert params.stem_g0_w is not None and params.stem_g1_w is not None
        g0 = conv1d_stem_4ch_relu(raw_i16, params.stem_g0_w, params.stem_g0_b, params.shift_stem_k7, dilation=1)
        g1 = conv1d_stem_4ch_relu(raw_i16, params.stem_g1_w, params.stem_g1_b, params.shift_stem_k15, dilation=2)
        fm_stem = np.concatenate([g0, g1], axis=0)  # (16, 512)
    else:
        s3 = maxpool1d_2(conv1d_stem_relu(raw_i16, params.stem_k3_w, params.stem_k3_b, params.shift_stem_k3))
        s7 = maxpool1d_2(conv1d_stem_relu(raw_i16, params.stem_k7_w, params.stem_k7_b, params.shift_stem_k7))
        s15 = maxpool1d_2(conv1d_stem_relu(raw_i16, params.stem_k15_w, params.stem_k15_b, params.shift_stem_k15))
        fm_stem = np.concatenate([s3, s7, s15], axis=0)  # (16, 512)

    # 2. 1D Stage 1 (d=1) + Fused MaxPool1d(2) -> (32, 256)
    dw1 = conv1d_dw_relu(fm_stem, params.dw1_w, params.dw1_b, params.shift_dw1, dilation=1)
    fm_s1 = maxpool1d_2(conv1d_pw(dw1, params.pw1_w, params.pw1_b, params.shift_pw1, mode="relu_u8"))

    # 3. 1D Stage 2 Residual (d=2) + Fused MaxPool1d(2) -> (32, 128)
    dw2 = conv1d_dw_relu(fm_s1, params.dw2_w, params.dw2_b, params.shift_dw2, dilation=2)
    pw2_delta = conv1d_pw(dw2, params.pw2_w, params.pw2_b, params.shift_pw2, mode="clip_i8")
    res2 = np.clip(fm_s1.astype(np.int32) + pw2_delta.astype(np.int32), 0, 127).astype(np.uint8)
    fm_s2 = maxpool1d_2(res2)

    # 4. 1D Stage 3 (d=4) + Fused MaxPool1d(2) -> (48, 64)
    dw3 = conv1d_dw_relu(fm_s2, params.dw3_w, params.dw3_b, params.shift_dw3, dilation=4)
    fm_s3 = maxpool1d_2(conv1d_pw(dw3, params.pw3_w, params.pw3_b, params.shift_pw3, mode="relu_u8"))

    # 5. 1D Stage 4 Residual (d=8) -> (48, 64) + tcn_max[48]
    dw4 = conv1d_dw_relu(fm_s3, params.dw4_w, params.dw4_b, params.shift_dw4, dilation=8)
    pw4_delta = conv1d_pw(dw4, params.pw4_w, params.pw4_b, params.shift_pw4, mode="clip_i8")
    fm_s4 = np.clip(fm_s3.astype(np.int32) + pw4_delta.astype(np.int32), 0, 127).astype(np.uint8)
    tcn_max = fm_s4.max(axis=1).astype(np.uint8)

    # 6. 0-LUT Q0.7 Shift-Convex Bi-MinGRU -> gru_max[48], gru_avg[48]
    gru_max, gru_avg = bimingru_q07(fm_s4, params)

    # 7. 2D AC-Log Spectral Branch -> spec_feat[128]
    c2d1_out = conv1_3x3_relu(arr, params.c2d1_w, params.c2d1_b, params.shift_c2d1)
    mp1_out = maxpool2d(c2d1_out)
    dw2d2_out = conv2d_dw_relu(mp1_out, params.dw2d2_w, params.dw2d2_b, params.shift_dw2d2)
    pw2d2_out = conv2d_pw_relu(dw2d2_out, params.pw2d2_w, params.pw2d2_b, params.shift_pw2d2)
    mp2_out = maxpool2d(pw2d2_out)
    spec_feat = dual_freq_pool(mp2_out, ch_pool_2d=params.ch_pool_2d)

    # 8. Time-Frequency Bottleneck Fusion Head (272 -> 48 -> N)
    feat = np.concatenate([gru_max, gru_avg, tcn_max, spec_feat], axis=0)
    fc1_out = linear_layer(feat, params.fc1_w, params.fc1_b, params.shift_fc1, relu=True)
    logits = linear_layer(fc1_out, params.fc2_w, params.fc2_b, params.shift_fc2, relu=False)
    predicted_class = argmax_sequential(logits)
    margin = compute_top1_top2_margin(logits, params.active_classes)

    return {
        "stem": fm_stem,
        "stage1": fm_s1,
        "stage2": fm_s2,
        "stage3": fm_s3,
        "stage4": fm_s4,
        "gru_max": gru_max,
        "gru_avg": gru_avg,
        "tcn_max": tcn_max,
        "spec_feat": spec_feat,
        "pool": feat,
        "fc1": fc1_out,
        "logits": logits,
        "class": predicted_class,
        "top1_top2_margin": margin,
    }


def cnn_forward_batch(
    specs: np.ndarray,
    params: CnnParams,
    raw_samples: np.ndarray | None = None,
) -> dict[str, np.ndarray]:
    """Vectorized bit-exact BioTF-MinGRU inference over a batch of N frames (no PyTorch)."""
    sp_arr = np.asarray(specs, dtype=np.uint8)
    if sp_arr.ndim != 3 or sp_arr.shape[1:] != (INPUT_H, INPUT_W):
        raise ValueError(f"expected (N, 32, 32) spectrograms, got {sp_arr.shape}")
    n = sp_arr.shape[0]
    if n == 0:
        return {
            "pool": np.empty((0, FUSION_FEATURES), dtype=np.uint8),
            "fc1": np.empty((0, 48), dtype=np.uint8),
            "logits": np.empty((0, params.n_classes), dtype=np.int8),
            "class": np.empty((0,), dtype=np.uint8),
            "top1_top2_margin": np.empty((0,), dtype=np.uint8),
        }

    if raw_samples is None:
        raw_i16 = np.zeros((n, RAW_SAMPLES), dtype=np.int16)
    else:
        raw_arr = np.asarray(raw_samples)
        if raw_arr.shape != (n, RAW_SAMPLES):
            raise ValueError(f"expected ({n}, {RAW_SAMPLES}) raw_samples, got {raw_arr.shape}")
        raw_i16 = _wrap_int16(raw_arr)

    def _stem_1ch_b(w: np.ndarray, b: np.ndarray, shift: int) -> np.ndarray:
        c_out, k = w.shape
        pad = k // 2
        out_len = RAW_SAMPLES // 2
        padded = np.pad(raw_i16.astype(np.int64), ((0, 0), (pad, pad)), mode="constant", constant_values=0)
        acc = np.broadcast_to(b.astype(np.int64)[None, :, None], (n, c_out, out_len)).copy()
        w64 = w.astype(np.int64)
        for kx in range(k):
            patch = padded[:, kx : kx + 2 * out_len : 2]
            acc += patch[:, None, :] * w64[None, :, kx : kx + 1]
        y = _shift_relu_u8(acc, shift)
        return y.reshape(n, c_out, out_len // 2, 2).max(axis=3).astype(np.uint8)

    def _stem_4ch_b(w: np.ndarray, b: np.ndarray, shift: int, dilation: int) -> np.ndarray:
        ch4 = raw_i16.reshape(n, 4, RAW_4CH_LEN).astype(np.int64)
        pad = dilation
        padded = np.pad(ch4, ((0, 0), (0, 0), (pad, pad)), mode="constant", constant_values=0)
        acc = np.broadcast_to(b.astype(np.int64)[None, :, None], (n, 8, RAW_4CH_LEN)).copy()
        w64 = w.astype(np.int64)  # (8, 3, 4)
        for kx in range(3):
            off = kx * dilation
            for ic in range(4):
                patch = padded[:, ic, off : off + RAW_4CH_LEN]
                acc += patch[:, None, :] * w64[None, :, kx, ic : ic + 1]
        return _shift_relu_u8(acc, shift)

    def _dw1d_b(x: np.ndarray, w: np.ndarray, b: np.ndarray, shift: int, dilation: int) -> np.ndarray:
        _, c, length = x.shape
        k = w.shape[1]
        pad = (k // 2) * dilation
        padded = np.pad(x.astype(np.int64), ((0, 0), (0, 0), (pad, pad)), mode="constant", constant_values=0)
        acc = np.broadcast_to(b.astype(np.int64)[None, :, None], (n, c, length)).copy()
        w64 = w.astype(np.int64)
        for kx in range(k):
            off = kx * dilation
            acc += padded[:, :, off : off + length] * w64[None, :, kx : kx + 1]
        return _shift_relu_u8(acc, shift)

    def _pw1d_b(x: np.ndarray, w: np.ndarray, b: np.ndarray, shift: int, mode: str) -> np.ndarray:
        acc = np.einsum("ncl,oc->nol", x.astype(np.int64), w.astype(np.int64)) + b.astype(np.int64)[None, :, None]
        if mode == "relu_u8":
            return _shift_relu_u8(acc, shift)
        if mode == "clip_i8":
            return _shift_clip_i8(acc, shift)
        if mode == "gate_u8":
            return _shift_gate_u8(acc, shift)
        raise ValueError(mode)

    def _pool1d_b(x: np.ndarray) -> np.ndarray:
        _, c, length = x.shape
        return x.reshape(n, c, length // 2, 2).max(axis=3).astype(np.uint8)

    if params.mode_in_ch == MODE_IN_CH_4CH:
        assert params.stem_g0_w is not None and params.stem_g1_w is not None
        fm_stem = np.concatenate(
            [
                _stem_4ch_b(params.stem_g0_w, params.stem_g0_b, params.shift_stem_k7, 1),
                _stem_4ch_b(params.stem_g1_w, params.stem_g1_b, params.shift_stem_k15, 2),
            ],
            axis=1,
        )
    else:
        fm_stem = np.concatenate(
            [
                _stem_1ch_b(params.stem_k3_w, params.stem_k3_b, params.shift_stem_k3),
                _stem_1ch_b(params.stem_k7_w, params.stem_k7_b, params.shift_stem_k7),
                _stem_1ch_b(params.stem_k15_w, params.stem_k15_b, params.shift_stem_k15),
            ],
            axis=1,
        )

    fm_s1 = _pool1d_b(
        _pw1d_b(
            _dw1d_b(fm_stem, params.dw1_w, params.dw1_b, params.shift_dw1, 1),
            params.pw1_w,
            params.pw1_b,
            params.shift_pw1,
            "relu_u8",
        )
    )
    dw2 = _dw1d_b(fm_s1, params.dw2_w, params.dw2_b, params.shift_dw2, 2)
    d2 = _pw1d_b(dw2, params.pw2_w, params.pw2_b, params.shift_pw2, "clip_i8")
    fm_s2 = _pool1d_b(np.clip(fm_s1.astype(np.int32) + d2.astype(np.int32), 0, 127).astype(np.uint8))

    fm_s3 = _pool1d_b(
        _pw1d_b(
            _dw1d_b(fm_s2, params.dw3_w, params.dw3_b, params.shift_dw3, 4),
            params.pw3_w,
            params.pw3_b,
            params.shift_pw3,
            "relu_u8",
        )
    )
    dw4 = _dw1d_b(fm_s3, params.dw4_w, params.dw4_b, params.shift_dw4, 8)
    d4 = _pw1d_b(dw4, params.pw4_w, params.pw4_b, params.shift_pw4, "clip_i8")
    fm_s4 = np.clip(fm_s3.astype(np.int32) + d4.astype(np.int32), 0, 127).astype(np.uint8)
    tcn_max = fm_s4.max(axis=2).astype(np.uint8)

    zf = _pw1d_b(fm_s4, params.zf_w, params.zf_b, params.shift_zf, "gate_u8").astype(np.int32)
    hf = _pw1d_b(fm_s4, params.hf_w, params.hf_b, params.shift_hf, "clip_i8").astype(np.int32)
    zb = _pw1d_b(fm_s4, params.zb_w, params.zb_b, params.shift_zb, "gate_u8").astype(np.int32)
    hb = _pw1d_b(fm_s4, params.hb_w, params.hb_b, params.shift_hb, "clip_i8").astype(np.int32)

    hidden, steps = zf.shape[1], zf.shape[2]
    uf = np.empty((n, hidden, steps), dtype=np.uint8)
    sf = np.zeros((n, hidden), dtype=np.int32)
    for t in range(steps):
        sf = np.right_shift((128 - zf[:, :, t]) * sf + zf[:, :, t] * hf[:, :, t] + 64, np.int32(7)).astype(np.int32)
        uf[:, :, t] = np.maximum(0, sf).astype(np.uint8)

    ub = np.empty((n, hidden, steps), dtype=np.uint8)
    sb = np.zeros((n, hidden), dtype=np.int32)
    for t in range(steps - 1, -1, -1):
        sb = np.right_shift((128 - zb[:, :, t]) * sb + zb[:, :, t] * hb[:, :, t] + 64, np.int32(7)).astype(np.int32)
        ub[:, :, t] = np.maximum(0, sb).astype(np.uint8)

    u_bi = np.concatenate([uf, ub], axis=1)
    gru_max = u_bi.max(axis=2).astype(np.uint8)
    gru_avg = np.right_shift(u_bi.astype(np.int32).sum(axis=2), np.int32(6)).astype(np.uint8)

    # 2D spectral branch
    pad2d_1 = np.pad(sp_arr.astype(np.int64), ((0, 0), (1, 1), (1, 1)), mode="constant", constant_values=0)
    acc_c1 = np.broadcast_to(params.c2d1_b.astype(np.int64)[None, None, None, :], (n, 32, 32, 8)).copy()
    w_c1 = params.c2d1_w.astype(np.int64)
    for ky in range(3):
        for kx in range(3):
            acc_c1 += pad2d_1[:, ky : ky + 32, kx : kx + 32, None] * w_c1[None, None, None, :, ky, kx]
    mp1 = _shift_relu_u8(acc_c1, params.shift_c2d1).reshape(n, 16, 2, 16, 2, 8).max(axis=(2, 4)).astype(np.uint8)

    pad2d_2 = np.pad(mp1.astype(np.int64), ((0, 0), (1, 1), (1, 1), (0, 0)), mode="constant", constant_values=0)
    acc_dw2 = np.broadcast_to(params.dw2d2_b.astype(np.int64)[None, None, None, :], (n, 16, 16, 8)).copy()
    w_dw2 = params.dw2d2_w.astype(np.int64)
    for ky in range(3):
        for kx in range(3):
            acc_dw2 += pad2d_2[:, ky : ky + 16, kx : kx + 16, :] * w_dw2[None, None, None, :, ky, kx]
    dw2_2d = _shift_relu_u8(acc_dw2, params.shift_dw2d2)

    acc_pw2 = dw2_2d.astype(np.int64) @ params.pw2d2_w.astype(np.int64).T + params.pw2d2_b.astype(np.int64)[
        None, None, None, :
    ]
    mp2 = _shift_relu_u8(acc_pw2, params.shift_pw2d2).reshape(n, 8, 2, 8, 2, 16).max(axis=(2, 4)).astype(np.uint8)

    if params.ch_pool_2d:
        blocks = mp2.reshape(n, 4, 2, 8, 16)
        spec_max = blocks.max(axis=(2, 3)).astype(np.uint8).reshape(n, 64)
        spec_avg = np.right_shift(blocks.astype(np.int32).sum(axis=(2, 3)), np.int32(4)).astype(np.uint8).reshape(n, 64)
    else:
        bands = mp2.reshape(n, 8, 4, 2, 16)
        spec_max = bands.max(axis=(1, 3)).astype(np.uint8).reshape(n, 64)
        spec_avg = np.right_shift(bands.astype(np.int32).sum(axis=(1, 3)), np.int32(4)).astype(np.uint8).reshape(n, 64)
    spec_feat = np.concatenate([spec_max, spec_avg], axis=1)

    feat = np.concatenate([gru_max, gru_avg, tcn_max, spec_feat], axis=1)
    acc_fc1 = feat.astype(np.int64) @ params.fc1_w.astype(np.int64).T + params.fc1_b.astype(np.int64)[None, :]
    fc1_out = _shift_relu_u8(acc_fc1, params.shift_fc1)
    acc_fc2 = fc1_out.astype(np.int64) @ params.fc2_w.astype(np.int64).T + params.fc2_b.astype(np.int64)[None, :]
    logits = _shift_clip_i8(acc_fc2, params.shift_fc2)

    classes = np.argmax(logits, axis=1).astype(np.uint8)
    act_k = params.active_classes
    if not 2 <= act_k <= logits.shape[1]:
        act_k = logits.shape[1]
    sorted_act = np.sort(logits[:, :act_k].astype(np.int32), axis=1)
    margins = ((sorted_act[:, -1] - sorted_act[:, -2]) & 0xFF).astype(np.uint8)

    return {
        "pool": feat,
        "fc1": fc1_out,
        "logits": logits,
        "class": classes,
        "top1_top2_margin": margins,
    }
