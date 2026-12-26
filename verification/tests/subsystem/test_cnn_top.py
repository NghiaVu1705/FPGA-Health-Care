"""Bit-exact TinyCNN-v2 verification for cnn_top (all 6 layers + corners).

Verifies cnn_top against an independent Python reference implementing the
LOCKED TinyCNN-v2 Bit-Exact Contract:
  - 2,048 B external weight tile (1-cycle sync BSRAM read, LE32 biases)
  - Conv1 (3x3, 1->8, pad=1, ReLU, shift_c1) + MaxPool1 (2x2, s=2) -> 16x16x8
  - DW2   (3x3, 8->8, groups=8, pad=1, ReLU, shift_dw2)            -> 16x16x8
  - PW2   (1x1, 8->16, ReLU, shift_pw2) + MaxPool2 (2x2, s=2)      -> 8x8x16
  - Dual Time-Only Freq-Preserving Pool (8x8x16 -> 128 B: max[0..63], avg[64..127])
  - FC (128->6, shift_fc) -> 6 signed INT8 logits clamped to [-127, 127]
  - Argmax: lowest index 0..5 with strictly greatest signed logit
"""

from __future__ import annotations

import struct
from pathlib import Path

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge
from coverage.functional_coverage import cover

PROJECT_ROOT = Path(__file__).resolve().parents[3]
MODALITY_HEX = {
    "eeg": PROJECT_ROOT / "rtl/roms/eeg/cnn_weights.hex",
    "ecg": PROJECT_ROOT / "rtl/roms/ecg/cnn_weights.hex",
    "emg": PROJECT_ROOT / "rtl/roms/emg/cnn_weights.hex",
}

TILE_BYTES = 2048


# ── Exact TinyCNN-v2 Python Reference (independent of ml/common) ────────
def _to_int8(b: int) -> int:
    b &= 0xFF
    return b - 256 if b >= 128 else b


def _to_int32(v: int) -> int:
    v &= 0xFFFFFFFF
    return v - 0x100000000 if v & 0x80000000 else v


def _clamp_relu(v: int) -> int:
    if v <= 0:
        return 0
    return 127 if v > 127 else int(v)


def _clamp_int8(v: int) -> int:
    if v > 127:
        return 127
    if v < -127:
        return -127
    return int(v)


def pack_tile(
    conv1_w: np.ndarray,
    dw2_w: np.ndarray,
    pw2_w: np.ndarray,
    fc_w: np.ndarray,
    conv1_b: np.ndarray,
    dw2_b: np.ndarray,
    pw2_b: np.ndarray,
    fc_b: np.ndarray,
    shifts: tuple[int, int, int, int],
) -> bytes:
    """Pack TinyCNN-v2 parameters into the LOCKED 2,048 B weight tile layout."""
    buf = bytearray(TILE_BYTES)

    # 0..71: conv1_w[oc][ky][kx]
    for oc in range(8):
        for ky in range(3):
            for kx in range(3):
                buf[oc * 9 + ky * 3 + kx] = int(conv1_w[oc, ky, kx]) & 0xFF

    # 72..143: dw2_w[c][ky][kx]
    for c in range(8):
        for ky in range(3):
            for kx in range(3):
                buf[72 + c * 9 + ky * 3 + kx] = int(dw2_w[c, ky, kx]) & 0xFF

    # 144..271: pw2_w[oc][ic]
    for oc in range(16):
        for ic in range(8):
            buf[144 + oc * 8 + ic] = int(pw2_w[oc, ic]) & 0xFF

    # 272..1039: fc_w[oc][k]
    for oc in range(6):
        for k in range(128):
            buf[272 + oc * 128 + k] = int(fc_w[oc, k]) & 0xFF

    # Biases (INT32 LE)
    struct.pack_into("<8i", buf, 1040, *[int(v) for v in conv1_b])
    struct.pack_into("<8i", buf, 1072, *[int(v) for v in dw2_b])
    struct.pack_into("<16i", buf, 1104, *[int(v) for v in pw2_b])
    struct.pack_into("<6i", buf, 1168, *[int(v) for v in fc_b])

    # Shifts (0..15)
    for i, s in enumerate(shifts):
        buf[1192 + i] = int(s) & 0x0F

    return bytes(buf)


def tinycnn_v2_ref(spec: np.ndarray, tile: bytes) -> dict:
    """Bit-exact TinyCNN-v2 reference decoded directly from raw 2,048 B tile."""
    assert spec.shape == (32, 32)
    assert len(tile) == TILE_BYTES

    conv1_w = np.array([_to_int8(b) for b in tile[0:72]], dtype=np.int32).reshape(8, 3, 3)
    dw2_w = np.array([_to_int8(b) for b in tile[72:144]], dtype=np.int32).reshape(8, 3, 3)
    pw2_w = np.array([_to_int8(b) for b in tile[144:272]], dtype=np.int32).reshape(16, 8)
    fc_w = np.array([_to_int8(b) for b in tile[272:1040]], dtype=np.int32).reshape(6, 128)

    conv1_b = np.array(struct.unpack_from("<8i", tile, 1040), dtype=np.int32)
    dw2_b = np.array(struct.unpack_from("<8i", tile, 1072), dtype=np.int32)
    pw2_b = np.array(struct.unpack_from("<16i", tile, 1104), dtype=np.int32)
    fc_b = np.array(struct.unpack_from("<6i", tile, 1168), dtype=np.int32)

    shift_c1 = tile[1192] & 0x0F
    shift_dw2 = tile[1193] & 0x0F
    shift_pw2 = tile[1194] & 0x0F
    shift_fc = tile[1195] & 0x0F

    x = spec.astype(np.int32)

    # 1. Conv1 (3x3, 1->8, pad=1, ReLU, shift_c1) + MaxPool1 (2x2, stride=2)
    c1 = np.zeros((32, 32, 8), dtype=np.int32)
    for oc in range(8):
        b_val = int(conv1_b[oc])
        for y in range(32):
            for col in range(32):
                acc = b_val
                for ky in range(3):
                    yy = y + ky - 1
                    if 0 <= yy < 32:
                        for kx in range(3):
                            xx = col + kx - 1
                            if 0 <= xx < 32:
                                acc = _to_int32(acc + int(x[yy, xx]) * int(conv1_w[oc, ky, kx]))
                c1[y, col, oc] = _clamp_relu(acc >> shift_c1)
    fm_a = c1.reshape(16, 2, 16, 2, 8).max(axis=(1, 3))

    # 2. DW2 (3x3, 8->8, groups=8, pad=1, ReLU, shift_dw2)
    fm_b = np.zeros((16, 16, 8), dtype=np.int32)
    for c in range(8):
        b_val = int(dw2_b[c])
        for y in range(16):
            for col in range(16):
                acc = b_val
                for ky in range(3):
                    yy = y + ky - 1
                    if 0 <= yy < 16:
                        for kx in range(3):
                            xx = col + kx - 1
                            if 0 <= xx < 16:
                                acc = _to_int32(acc + int(fm_a[yy, xx, c]) * int(dw2_w[c, ky, kx]))
                fm_b[y, col, c] = _clamp_relu(acc >> shift_dw2)

    # 3. PW2 (1x1, 8->16, ReLU, shift_pw2) + MaxPool2 (2x2, stride=2)
    pw2 = np.zeros((16, 16, 16), dtype=np.int32)
    for oc in range(16):
        b_val = int(pw2_b[oc])
        for y in range(16):
            for col in range(16):
                acc = b_val
                for ic in range(8):
                    acc = _to_int32(acc + int(fm_b[y, col, ic]) * int(pw2_w[oc, ic]))
                pw2[y, col, oc] = _clamp_relu(acc >> shift_pw2)
    fm_c = pw2.reshape(8, 2, 8, 2, 16).max(axis=(1, 3))

    # 4. Dual Time-Only Freq-Preserving Pool (8x8x16 -> 128 B)
    feat = np.zeros(128, dtype=np.int32)
    for b in range(4):
        band = fm_c[:, 2 * b : 2 * b + 2, :]  # (8, 2, 16)
        for c in range(16):
            vals = band[:, :, c].reshape(-1)
            feat[b * 16 + c] = int(vals.max())
            feat[64 + b * 16 + c] = int(vals.sum()) >> 4

    # 5. FC (128->6, shift_fc)
    logits = np.zeros(6, dtype=np.int32)
    for oc in range(6):
        acc = int(fc_b[oc])
        for k in range(128):
            acc = _to_int32(acc + int(feat[k]) * int(fc_w[oc, k]))
        logits[oc] = _clamp_int8(acc >> shift_fc)

    # 6. Argmax (lowest index on tie)
    best_idx = 0
    best_val = int(logits[0])
    for oc in range(1, 6):
        if int(logits[oc]) > best_val:
            best_val = int(logits[oc])
            best_idx = oc

    return {
        "fm_a": fm_a,
        "fm_b": fm_b,
        "fm_c": fm_c,
        "feat": feat,
        "logits": logits,
        "class_out": best_idx,
        "max_score": best_val,
    }


def _random_tile(rng: np.random.Generator, shifts: tuple[int, int, int, int]) -> bytes:
    conv1_w = rng.integers(-127, 128, size=(8, 3, 3), dtype=np.int32)
    dw2_w = rng.integers(-127, 128, size=(8, 3, 3), dtype=np.int32)
    pw2_w = rng.integers(-127, 128, size=(16, 8), dtype=np.int32)
    fc_w = rng.integers(-127, 128, size=(6, 128), dtype=np.int32)
    conv1_b = rng.integers(-8000, 8000, size=(8,), dtype=np.int32)
    dw2_b = rng.integers(-8000, 8000, size=(8,), dtype=np.int32)
    pw2_b = rng.integers(-8000, 8000, size=(16,), dtype=np.int32)
    fc_b = rng.integers(-12000, 12000, size=(6,), dtype=np.int32)
    return pack_tile(conv1_w, dw2_w, pw2_w, fc_w, conv1_b, dw2_b, pw2_b, fc_b, shifts)


# ── Cocotb Drivers ────────────────────────────────────────────────────────────
async def _reset(dut):
    dut.rst_n.value = 0
    dut.spec_in.value = 0
    dut.spec_valid.value = 0
    dut.spec_start.value = 0
    dut.wgt_rd_data.value = 0
    for _ in range(6):
        await RisingEdge(dut.sys_clk)
    dut.rst_n.value = 1
    for _ in range(3):
        await RisingEdge(dut.sys_clk)


async def _drive_weight_bsram(dut, tile_holder: list[bytes]):
    """Exact 1-cycle synchronous BSRAM read model honoring wgt_rd_en."""
    dut.wgt_rd_data.value = 0
    while True:
        await RisingEdge(dut.sys_clk)
        if dut.wgt_rd_en.value.is_resolvable and int(dut.wgt_rd_en.value):
            addr = int(dut.wgt_rd_addr.value) & 0x7FF
            dut.wgt_rd_data.value = tile_holder[0][addr]


def _unpack_logits_flat(raw48: int) -> list[int]:
    return [_to_int8((raw48 >> (8 * i)) & 0xFF) for i in range(6)]


async def _run_inference(
    dut,
    spec: np.ndarray,
    *,
    early_start: bool = False,
    valid_gaps: set[int] | None = None,
) -> dict:
    assert int(dut.spec_ready.value) == 1, "cnn_top not ready before inference"
    assert int(dut.busy.value) == 0, "cnn_top busy before inference"

    flat = spec.reshape(-1)
    if early_start:
        dut.spec_start.value = 1
        dut.spec_valid.value = 0
        await RisingEdge(dut.sys_clk)
        dut.spec_start.value = 0

    for idx, val in enumerate(flat):
        if valid_gaps and idx in valid_gaps:
            dut.spec_valid.value = 0
            dut.spec_start.value = 0
            await RisingEdge(dut.sys_clk)
            cover("cnn.valid_gap")
        dut.spec_in.value = int(val) & 0xFF
        dut.spec_valid.value = 1
        dut.spec_start.value = 1 if (not early_start and idx == 0) else 0
        await RisingEdge(dut.sys_clk)
        if idx == 0:
            cover("cnn.first_byte_start")

    dut.spec_valid.value = 0
    dut.spec_start.value = 0

    # Must go busy and drop spec_ready during inference
    await RisingEdge(dut.sys_clk)
    assert int(dut.busy.value) == 1, "busy did not assert during inference"
    assert int(dut.spec_ready.value) == 0, "spec_ready stayed high during inference"

    done_seen = False
    for _ in range(160000):
        await RisingEdge(dut.sys_clk)
        if int(dut.done.value):
            done_seen = True
            break

    assert done_seen, "Timed out waiting for cnn_top done"
    logits = _unpack_logits_flat(int(dut.logits_flat.value))
    result = {
        "class_out": int(dut.class_out.value),
        "max_score": dut.max_score.value.to_signed(),
        "logits": logits,
        "cycle_count": int(dut.cycle_count.value),
    }

    # done must be a 1-cycle pulse and busy must deassert cleanly
    await RisingEdge(dut.sys_clk)
    assert int(dut.done.value) == 0, "done stayed high >1 cycle"
    assert int(dut.busy.value) == 0, "busy stayed high after done"
    assert int(dut.spec_ready.value) == 1, "spec_ready did not return high after done"
    return result


# ── Test Cases ────────────────────────────────────────────────────────────────
@cocotb.test()
async def test_cnn_top_random_multi_seed_and_shifts(dut):
    """Test 5 randomized models/spectrograms covering dynamic shifts 0..15 and streaming modes."""
    tile_holder = [bytes(TILE_BYTES)]
    cocotb.start_soon(Clock(dut.sys_clk, 10, unit="ns").start())
    cocotb.start_soon(_drive_weight_bsram(dut, tile_holder))
    await _reset(dut)

    configs = [
        (101, (6, 6, 7, 8), False, {17, 511}),
        (202, (4, 5, 6, 7), True, {0, 1023}),
        (303, (0, 2, 4, 10), False, None),
        (404, (9, 8, 9, 12), True, {33, 64, 999}),
        (505, (15, 14, 13, 15), False, None),
    ]

    for seed, shifts, early_start, gaps in configs:
        rng = np.random.default_rng(seed)
        spec = rng.integers(0, 128, size=(32, 32), dtype=np.uint8)
        tile = _random_tile(rng, shifts)
        tile_holder[0] = tile

        ref = tinycnn_v2_ref(spec, tile)
        rtl = await _run_inference(dut, spec, early_start=early_start, valid_gaps=gaps)

        dut._log.info(
            "seed=%d shifts=%s cycles=%d rtl_class=%d ref_class=%d rtl_logits=%s ref_logits=%s",
            seed, shifts, rtl["cycle_count"], rtl["class_out"], ref["class_out"],
            rtl["logits"], ref["logits"].tolist(),
        )
        assert rtl["logits"] == ref["logits"].tolist(), f"seed {seed}: logits mismatch"
        assert rtl["class_out"] == ref["class_out"], f"seed {seed}: class_out mismatch"
        assert rtl["max_score"] == ref["max_score"], f"seed {seed}: max_score mismatch"
        assert rtl["cycle_count"] <= 150000, f"latency {rtl['cycle_count']} exceeds 3 ms @ 50 MHz"

    cover("cnn.numpy_match", cases=len(configs))


@cocotb.test()
async def test_cnn_top_corner_zeros_saturation_and_neg_bias(dut):
    """Exercise all-zero input, all-127 input, ±127 saturation, and negative biases."""
    tile_holder = [bytes(TILE_BYTES)]
    cocotb.start_soon(Clock(dut.sys_clk, 10, unit="ns").start())
    cocotb.start_soon(_drive_weight_bsram(dut, tile_holder))
    await _reset(dut)

    # Case A: All-zero input with mixed positive & negative biases -> tests negative ReLU & FC clamp
    z = np.zeros((32, 32), dtype=np.uint8)
    fc_w_zero = np.full((6, 128), 20, dtype=np.int32)
    fc_w_zero[0, :] = -20  # drives logit[0] strongly negative -> tests -127 clamp
    tile_zero = pack_tile(
        conv1_w=np.full((8, 3, 3), 50, dtype=np.int32),
        dw2_w=np.full((8, 3, 3), 40, dtype=np.int32),
        pw2_w=np.full((16, 8), 30, dtype=np.int32),
        fc_w=fc_w_zero,
        conv1_b=np.array([-500, 100, -1, 0, 2000, -9999, 64, 128], dtype=np.int32),
        dw2_b=np.array([10, -20, 30, -40, 50, -60, 70, -80], dtype=np.int32),
        pw2_b=np.arange(-8, 8, dtype=np.int32) * 32,
        fc_b=np.array([-50000, -200, -17, -1, 0, 50000], dtype=np.int32),
        shifts=(3, 2, 4, 4),
    )
    tile_holder[0] = tile_zero
    ref_z = tinycnn_v2_ref(z, tile_zero)
    rtl_z = await _run_inference(dut, z)
    assert rtl_z["logits"] == ref_z["logits"].tolist()
    assert rtl_z["class_out"] == ref_z["class_out"]
    assert rtl_z["max_score"] == ref_z["max_score"]
    assert rtl_z["logits"][0] == -127, "expected negative clamp to -127 (not -128)"
    assert rtl_z["logits"][5] == 127, "expected positive clamp to +127"

    # Case B: All-127 input with max ±127 weights and shift=0 -> extreme saturation
    full = np.full((32, 32), 127, dtype=np.uint8)
    fc_w_sat = np.full((6, 128), -127, dtype=np.int32)
    fc_w_sat[2, :] = 127
    fc_w_sat[4, :] = 0
    tile_sat = pack_tile(
        conv1_w=np.full((8, 3, 3), 127, dtype=np.int32),
        dw2_w=np.full((8, 3, 3), 127, dtype=np.int32),
        pw2_w=np.full((16, 8), 127, dtype=np.int32),
        fc_w=fc_w_sat,
        conv1_b=np.zeros(8, dtype=np.int32),
        dw2_b=np.zeros(8, dtype=np.int32),
        pw2_b=np.zeros(16, dtype=np.int32),
        fc_b=np.array([0, 0, 0, 0, -500, 0], dtype=np.int32),
        shifts=(0, 0, 0, 0),
    )
    tile_holder[0] = tile_sat
    ref_sat = tinycnn_v2_ref(full, tile_sat)
    rtl_sat = await _run_inference(dut, full)
    assert rtl_sat["logits"] == ref_sat["logits"].tolist()
    assert rtl_sat["class_out"] == 2 and rtl_sat["max_score"] == 127
    assert rtl_sat["logits"][0] == -127 and rtl_sat["logits"][4] == -127


@cocotb.test()
async def test_cnn_top_corner_ties_and_all_negative_argmax(dut):
    """Verify lowest-index tie-breaking and signed argmax when all logits are negative."""
    tile_holder = [bytes(TILE_BYTES)]
    cocotb.start_soon(Clock(dut.sys_clk, 10, unit="ns").start())
    cocotb.start_soon(_drive_weight_bsram(dut, tile_holder))
    await _reset(dut)

    z = np.zeros((32, 32), dtype=np.uint8)

    # All-negative logits with tie between class 2 and class 4 at -5 -> must pick class 2
    tile_neg_tie = pack_tile(
        conv1_w=np.zeros((8, 3, 3), dtype=np.int32),
        dw2_w=np.zeros((8, 3, 3), dtype=np.int32),
        pw2_w=np.zeros((16, 8), dtype=np.int32),
        fc_w=np.zeros((6, 128), dtype=np.int32),
        conv1_b=np.zeros(8, dtype=np.int32),
        dw2_b=np.zeros(8, dtype=np.int32),
        pw2_b=np.zeros(16, dtype=np.int32),
        fc_b=np.array([-120, -100, -5, -50, -5, -127], dtype=np.int32),
        shifts=(0, 0, 0, 0),
    )
    tile_holder[0] = tile_neg_tie
    rtl = await _run_inference(dut, z)
    assert rtl["logits"] == [-120, -100, -5, -50, -5, -127]
    assert rtl["class_out"] == 2
    assert rtl["max_score"] == -5

    # All 6 classes tied at -127 -> must pick class 0
    tile_all_tie = pack_tile(
        conv1_w=np.zeros((8, 3, 3), dtype=np.int32),
        dw2_w=np.zeros((8, 3, 3), dtype=np.int32),
        pw2_w=np.zeros((16, 8), dtype=np.int32),
        fc_w=np.zeros((6, 128), dtype=np.int32),
        conv1_b=np.zeros(8, dtype=np.int32),
        dw2_b=np.zeros(8, dtype=np.int32),
        pw2_b=np.zeros(16, dtype=np.int32),
        fc_b=np.full(6, -127, dtype=np.int32),
        shifts=(0, 0, 0, 0),
    )
    tile_holder[0] = tile_all_tie
    rtl2 = await _run_inference(dut, z)
    assert rtl2["logits"] == [-127] * 6
    assert rtl2["class_out"] == 0
    assert rtl2["max_score"] == -127


@cocotb.test()
async def test_cnn_top_freq_preserving_dual_pool_and_border_padding(dut):
    """Verify frequency-band sensitivity of Dual Pool (band 0 vs band 3) and exact feat[0..127]."""
    tile_holder = [bytes(TILE_BYTES)]
    cocotb.start_soon(Clock(dut.sys_clk, 10, unit="ns").start())
    cocotb.start_soon(_drive_weight_bsram(dut, tile_holder))
    await _reset(dut)

    # Identity-like conv kernels on center tap (ky=1, kx=1) so energy stays localized in frequency
    c1_w = np.zeros((8, 3, 3), dtype=np.int32)
    c1_w[:, 1, 1] = 1
    dw2_w = np.zeros((8, 3, 3), dtype=np.int32)
    dw2_w[:, 1, 1] = 1
    pw2_w = np.zeros((16, 8), dtype=np.int32)
    for c in range(8):
        pw2_w[c, c] = 1
        pw2_w[c + 8, c] = 1

    # Class 0 rewards low-freq band b=0 (feat[0..15] & feat[64..79])
    # Class 3 rewards high-freq band b=3 (feat[48..63] & feat[112..127])
    fc_w = np.zeros((6, 128), dtype=np.int32)
    fc_w[0, 0:16] = 2
    fc_w[0, 64:80] = 3
    fc_w[3, 48:64] = 2
    fc_w[3, 112:128] = 3

    tile = pack_tile(
        c1_w, dw2_w, pw2_w, fc_w,
        np.zeros(8, dtype=np.int32),
        np.zeros(8, dtype=np.int32),
        np.zeros(16, dtype=np.int32),
        np.zeros(6, dtype=np.int32),
        shifts=(0, 0, 0, 3),
    )
    tile_holder[0] = tile

    # Low-frequency band stimulus (cols 0..7)
    spec_low = np.zeros((32, 32), dtype=np.uint8)
    spec_low[:, 0:4] = 64
    ref_low = tinycnn_v2_ref(spec_low, tile)
    rtl_low = await _run_inference(dut, spec_low)
    assert rtl_low["logits"] == ref_low["logits"].tolist()
    assert rtl_low["class_out"] == 0
    # Verify exact 128-byte Dual Pool feature vector stored in u_fm_b[0..127]
    rtl_feat = [int(dut.u_engine.u_fm_b.mem[k].value) for k in range(128)]
    assert rtl_feat == ref_low["feat"].tolist(), "Dual Pool feat[0..127] mismatch"

    # High-frequency band stimulus (cols 28..31, touching right/top/bottom borders)
    spec_hi = np.zeros((32, 32), dtype=np.uint8)
    spec_hi[:, 28:32] = 64
    ref_hi = tinycnn_v2_ref(spec_hi, tile)
    rtl_hi = await _run_inference(dut, spec_hi)
    assert rtl_hi["logits"] == ref_hi["logits"].tolist()
    assert rtl_hi["class_out"] == 3
    rtl_feat_hi = [int(dut.u_engine.u_fm_b.mem[k].value) for k in range(128)]
    assert rtl_feat_hi == ref_hi["feat"].tolist(), "Dual Pool high-band feat mismatch"


@cocotb.test()
async def test_cnn_top_exported_modality_tiles_if_v2(dut):
    """Cross-verify real 2,048 B TinyCNN-v2 EEG/ECG/EMG tiles + real replay spectrograms
    against BOTH independent reference AND ml/common/cnn_reference.py."""
    import sys

    sys.path.insert(0, str(PROJECT_ROOT / "ml"))
    from common.cnn_reference import cnn_forward
    from common.weight_image import decode_weight_image
    from preprocess.stft_transform import spectrogram

    tile_holder = [bytes(TILE_BYTES)]
    cocotb.start_soon(Clock(dut.sys_clk, 10, unit="ns").start())
    cocotb.start_soon(_drive_weight_bsram(dut, tile_holder))
    await _reset(dut)

    for mod, path in MODALITY_HEX.items():
        if not path.exists():
            continue
        raw = [int(line.strip(), 16) for line in path.read_text().splitlines() if line.strip()]
        cover(f"cnn.rom_{mod}")
        if len(raw) != TILE_BYTES:
            dut._log.info("Skipping %s tile (length %d != %d; v2 export pending)", mod, len(raw), TILE_BYTES)
            continue

        sample_hex = PROJECT_ROOT / f"rtl/roms/replay_{mod}.hex"
        if sample_hex.exists():
            words = [int(line.strip(), 16) for line in sample_hex.read_text().splitlines() if line.strip()][:2048]
            samples = np.array([w - 0x10000 if w & 0x8000 else w for w in words], dtype=np.int16)
            spec = spectrogram(samples)
        else:
            spec = np.random.default_rng(2026).integers(0, 128, size=(32, 32), dtype=np.uint8)

        tile = bytes(raw)
        tile_holder[0] = tile

        ref_indep = tinycnn_v2_ref(spec, tile)
        params = decode_weight_image(raw, n_classes=6)
        ref_sw = cnn_forward(spec, params)
        rtl = await _run_inference(dut, spec)

        assert rtl["logits"] == ref_indep["logits"].tolist(), f"{mod}: RTL vs indep ref logits mismatch"
        assert rtl["logits"] == [int(v) for v in ref_sw["logits"]], f"{mod}: RTL vs software cnn_reference logits mismatch"
        assert rtl["class_out"] == ref_indep["class_out"] == int(ref_sw["class"]), f"{mod}: class_out mismatch"
        assert rtl["max_score"] == ref_indep["max_score"], f"{mod}: max_score mismatch"
        dut._log.info(
            "EXACT cross-agent parity %s: class=%d max_score=%d logits=%s cycles=%d",
            mod, rtl["class_out"], rtl["max_score"], rtl["logits"], rtl["cycle_count"],
        )
