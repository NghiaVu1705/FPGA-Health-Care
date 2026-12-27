"""Bit-exact BioTF-MinGRU verification for cnn_top (dual-tap 1D TCN + Bi-MinGRU + 2D CNN).

Verifies cnn_top against `ml/common/cnn_reference.py` implementing the
LOCKED BioTF-MinGRU Bit-Exact Hardware Contract:
  - Tap 1: 2,048 signed INT16 raw waveform via 1-cycle sync `raw_rd_en/raw_rd_addr/raw_rd_data`
  - Tap 2: 32x32 (1,024 B) UINT8 AC-Sqrt + Hop-Log2 spectrogram ingress
  - 32,768 B (32 KB) external weight tile via 64-bit aligned 1-cycle sync `wgt_rd_en/wgt_rd_addr/wgt_rd_data`
  - Outputs: `class_out` (0..5), `max_score` (signed INT8), `logits_flat` (6xINT8),
    `top1_top2_margin` (UINT8 over `active_classes`), 1-cycle `done`, `busy`, `cycle_count`
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, First, RisingEdge, Timer
from coverage.functional_coverage import cover

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT / "ml") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "ml"))

from common.cnn_reference import cnn_forward  # noqa: E402
from common.weight_image import (  # noqa: E402
    CnnParams,
    FIXED_LAYERS,
    IMAGE_BYTES,
    LAYER_NAMES,
    MODE_IN_CH_1CH,
    MODE_IN_CH_4CH,
    OodEnvelope,
    STEM_4CH_SHAPE,
    decode_weight_image,
    encode_weight_image,
    read_hex_image,
)
from preprocess.stft_transform import spectrogram  # noqa: E402

MODALITY_HEX = {
    "eeg": PROJECT_ROOT / "rtl/roms/eeg/cnn_weights.hex",
    "ecg": PROJECT_ROOT / "rtl/roms/ecg/cnn_weights.hex",
    "emg": PROJECT_ROOT / "rtl/roms/emg/cnn_weights.hex",
}

TILE_BYTES = IMAGE_BYTES  # 26,624 B


def _to_int8(b: int) -> int:
    b &= 0xFF
    return b - 256 if b >= 128 else b


def _unpack_logits_flat(raw48: int) -> list[int]:
    return [_to_int8((raw48 >> (8 * i)) & 0xFF) for i in range(6)]


def _unpack_fc1_flat(raw384: int) -> list[int]:
    return [(raw384 >> (8 * i)) & 0xFF for i in range(48)]


def make_zero_params(
    *,
    fc2_b: np.ndarray | None = None,
    shifts: dict[str, int] | None = None,
    ood_envelope: OodEnvelope | None = None,
) -> CnnParams:
    """Create a valid zero-weight 6-class BioTF-MinGRU CnnParams for targeted corner tests."""
    kw: dict = {}
    for lname, shape, blen in FIXED_LAYERS:
        kw[f"{lname}_w"] = np.zeros(shape, dtype=np.int8)
        kw[f"{lname}_b"] = np.zeros((blen,), dtype=np.int32)
    kw["fc2_w"] = np.zeros((6, 48), dtype=np.int8)
    kw["fc2_b"] = np.zeros((6,), dtype=np.int32) if fc2_b is None else np.asarray(fc2_b, dtype=np.int32)
    sh_map = shifts or {}
    for lname in LAYER_NAMES:
        kw[f"shift_{lname}"] = int(sh_map.get(lname, 0))
    kw["ood_envelope"] = ood_envelope if ood_envelope is not None else OodEnvelope()
    return CnnParams(**kw)


def make_random_params(
    rng: np.random.Generator,
    shift_val_range: tuple[int, int] = (5, 11),
    ood_envelope: OodEnvelope | None = None,
    *,
    mode_in_ch: int = MODE_IN_CH_1CH,
    ch_pool_2d: bool = False,
) -> CnnParams:
    """Create a randomized 6-class BioTF-MinGRU CnnParams exercising all 20 layers (1-ch or 4-ch)."""
    lo, hi = shift_val_range
    kw: dict = {}
    for lname, shape, blen in FIXED_LAYERS:
        kw[f"{lname}_w"] = rng.integers(-64, 65, size=shape, dtype=np.int8)
        kw[f"{lname}_b"] = rng.integers(-4000, 4001, size=(blen,), dtype=np.int32)
    kw["fc2_w"] = rng.integers(-64, 65, size=(6, 48), dtype=np.int8)
    kw["fc2_b"] = rng.integers(-8000, 8001, size=(6,), dtype=np.int32)
    for lname in LAYER_NAMES:
        kw[f"shift_{lname}"] = int(rng.integers(lo, hi + 1))
    kw["ood_envelope"] = ood_envelope if ood_envelope is not None else OodEnvelope()
    kw["mode_in_ch"] = mode_in_ch
    kw["ch_pool_2d"] = ch_pool_2d
    if mode_in_ch == MODE_IN_CH_4CH:
        kw["shift_stem_k3"] = kw["shift_stem_k7"]
        kw["stem_g0_w"] = rng.integers(-64, 65, size=STEM_4CH_SHAPE, dtype=np.int8)
        kw["stem_g1_w"] = rng.integers(-64, 65, size=STEM_4CH_SHAPE, dtype=np.int8)
    return CnnParams(**kw)


# ── Cocotb Drivers ────────────────────────────────────────────────────────────
async def _reset(dut) -> None:
    dut.rst_n.value = 0
    dut.raw_rd_data.value = 0
    dut.spec_in.value = 0
    dut.spec_valid.value = 0
    dut.spec_start.value = 0
    dut.wgt_rd_data.value = 0
    for _ in range(6):
        await RisingEdge(dut.sys_clk)
    await FallingEdge(dut.sys_clk)
    dut.rst_n.value = 1
    for _ in range(3):
        await RisingEdge(dut.sys_clk)


async def _drive_external_bsrams(dut, raw_holder: list[np.ndarray], tile_qwords_holder: list[list[int]]) -> None:
    """Exact 1-cycle synchronous Tap-1 raw (2048x16) and 32 KB weight (4096x64) BSRAM models."""
    dut.raw_rd_data.value = 0
    dut.wgt_rd_data.value = 0
    raw_en = dut.raw_rd_en
    raw_addr = dut.raw_rd_addr
    raw_data = dut.raw_rd_data
    wgt_en = dut.wgt_rd_en
    wgt_addr = dut.wgt_rd_addr
    wgt_data = dut.wgt_rd_data
    clk = dut.sys_clk

    while True:
        await RisingEdge(clk)
        if raw_en.value.is_resolvable and int(raw_en.value):
            raddr = int(raw_addr.value) & 0x7FF
            raw_data.value = int(raw_holder[0][raddr]) & 0xFFFF
        if wgt_en.value.is_resolvable and int(wgt_en.value):
            qidx = (int(wgt_addr.value) & 0x7FFF) >> 3
            wgt_data.value = tile_qwords_holder[0][qidx]


def tile_to_qwords(tile: bytes) -> list[int]:
    assert len(tile) == TILE_BYTES
    qwords = list(struct.unpack(f"<{TILE_BYTES // 8}Q", tile))
    return qwords + [0] * (4096 - len(qwords))


async def _run_inference(
    dut,
    spec: np.ndarray,
    *,
    early_start: bool = False,
    valid_gaps: set[int] | None = None,
) -> dict:
    assert int(dut.spec_ready.value) == 1, "cnn_top not ready before inference"
    assert int(dut.busy.value) == 0, "cnn_top busy before inference"

    flat = np.asarray(spec, dtype=np.uint8).reshape(-1)
    assert flat.size == 1024
    if early_start:
        await FallingEdge(dut.sys_clk)
        dut.spec_start.value = 1
        dut.spec_valid.value = 0
        await RisingEdge(dut.sys_clk)
        await FallingEdge(dut.sys_clk)
        dut.spec_start.value = 0

    for idx, val in enumerate(flat):
        if valid_gaps and idx in valid_gaps:
            await FallingEdge(dut.sys_clk)
            dut.spec_valid.value = 0
            dut.spec_start.value = 0
            await RisingEdge(dut.sys_clk)
            cover("cnn.valid_gap")
        await FallingEdge(dut.sys_clk)
        dut.spec_in.value = int(val) & 0xFF
        dut.spec_valid.value = 1
        dut.spec_start.value = 1 if (not early_start and idx == 0) else 0
        await RisingEdge(dut.sys_clk)
        if idx == 0:
            cover("cnn.first_byte_start")

    await FallingEdge(dut.sys_clk)
    dut.spec_valid.value = 0
    dut.spec_start.value = 0

    # Must go busy and drop spec_ready during inference
    await RisingEdge(dut.sys_clk)
    assert int(dut.busy.value) == 1, "busy did not assert during inference"
    assert int(dut.spec_ready.value) == 0, "spec_ready stayed high during inference"

    if int(dut.done.value) == 0:
        await First(RisingEdge(dut.done), Timer(8, unit="ms"))
    assert int(dut.done.value) == 1, "Timed out waiting for cnn_top done"

    logits = _unpack_logits_flat(int(dut.logits_flat.value))
    fc1 = _unpack_fc1_flat(int(dut.fc1_flat.value))
    result = {
        "class_out": int(dut.class_out.value),
        "max_score": dut.max_score.value.to_signed(),
        "logits": logits,
        "fc1": fc1,
        "tile_mode": int(dut.tile_mode.value) & 0xFF,
        "margin": int(dut.top1_top2_margin.value),
        "cycle_count": int(dut.cycle_count.value),
    }

    # done must be a 1-cycle pulse and busy must deassert cleanly on the next clock edge
    await RisingEdge(dut.sys_clk)
    await FallingEdge(dut.sys_clk)
    assert int(dut.done.value) == 0, "done stayed high >1 cycle"
    assert int(dut.busy.value) == 0, "busy stayed high after done"
    assert int(dut.spec_ready.value) == 1, "spec_ready did not return high after done"
    return result


# ── Test Cases ────────────────────────────────────────────────────────────────
@cocotb.test()
async def test_cnn_top_random_multi_seed_and_shifts(dut):
    """Test randomized BioTF-MinGRU models covering dynamic shifts 0..23 and streaming modes."""
    raw_holder = [np.zeros(2048, dtype=np.int16)]
    tile_holder = [tile_to_qwords(bytes(TILE_BYTES))]
    cocotb.start_soon(Clock(dut.sys_clk, 10, unit="ns").start())
    cocotb.start_soon(_drive_external_bsrams(dut, raw_holder, tile_holder))
    await _reset(dut)

    configs = [
        (101, (6, 10), False, {17, 511}, OodEnvelope(enabled=True, active_classes=6), MODE_IN_CH_1CH, False),
        (202, (12, 23), True, {0, 1023}, OodEnvelope(enabled=True, active_classes=5), MODE_IN_CH_1CH, False),
        (303, (6, 11), False, {64, 512}, OodEnvelope(enabled=True, active_classes=6), MODE_IN_CH_4CH, True),
    ]

    for seed, sh_range, early_start, gaps, ood, mode_in_ch, ch_pool_2d in configs:
        rng = np.random.default_rng(seed)
        raw = rng.integers(-2048, 2048, size=(2048,), dtype=np.int16)
        spec = rng.integers(0, 128, size=(32, 32), dtype=np.uint8)
        params = make_random_params(
            rng, sh_range, ood_envelope=ood, mode_in_ch=mode_in_ch, ch_pool_2d=ch_pool_2d
        )
        tile = encode_weight_image(params)
        raw_holder[0] = raw
        tile_holder[0] = tile_to_qwords(tile)

        ref = cnn_forward(spec, params, raw_samples=raw)
        rtl = await _run_inference(dut, spec, early_start=early_start, valid_gaps=gaps)

        ref_logits = [int(v) for v in ref["logits"]]
        ref_fc1 = [int(v) for v in ref["fc1"]]
        ref_class = int(ref["class"])
        ref_max = ref_logits[ref_class]
        ref_margin = int(ref["top1_top2_margin"])

        dut._log.info(
            "seed=%d mode=%d chpool=%d shifts=%s cycles=%d rtl_class=%d ref_class=%d margin=%d tile_mode=0x%02x",
            seed, mode_in_ch, int(ch_pool_2d), sh_range, rtl["cycle_count"],
            rtl["class_out"], ref_class, rtl["margin"], rtl["tile_mode"],
        )
        assert rtl["fc1"] == ref_fc1, f"seed {seed}: fc1[48] mismatch"
        assert rtl["tile_mode"] == (params.tile_mode_flags & 0xFF), f"seed {seed}: tile_mode mismatch"
        assert rtl["logits"] == ref_logits, f"seed {seed}: logits mismatch rtl={rtl['logits']} ref={ref_logits}"
        assert rtl["class_out"] == ref_class, f"seed {seed}: class_out mismatch"
        assert rtl["max_score"] == ref_max, f"seed {seed}: max_score mismatch"
        assert rtl["margin"] == ref_margin, f"seed {seed}: margin mismatch rtl={rtl['margin']} ref={ref_margin}"
        expected_cyc = 246613 if mode_in_ch == MODE_IN_CH_4CH else 256837
        assert rtl["cycle_count"] == expected_cyc, f"unexpected latency {rtl['cycle_count']} != {expected_cyc}"

    cover("cnn.numpy_match", cases=len(configs))


@cocotb.test()
async def test_cnn_top_corner_clamp_ties_and_active_classes_margin(dut):
    """Exercise ±127 clamp, negative biases, lowest-index tie-breaking, and active_classes margin."""
    raw_holder = [np.zeros(2048, dtype=np.int16)]
    tile_holder = [tile_to_qwords(bytes(TILE_BYTES))]
    cocotb.start_soon(Clock(dut.sys_clk, 10, unit="ns").start())
    cocotb.start_soon(_drive_external_bsrams(dut, raw_holder, tile_holder))
    await _reset(dut)

    z_spec = np.zeros((32, 32), dtype=np.uint8)

    # Case A: Extreme clamp (-127 / +127) and spread=254 margin with active_classes=5
    params_a = make_zero_params(
        fc2_b=np.array([-50000, -127, 50000, -200, -100, 127], dtype=np.int32),
        shifts={"fc2": 0},
        ood_envelope=OodEnvelope(enabled=True, active_classes=5),
    )
    tile_holder[0] = tile_to_qwords(encode_weight_image(params_a))
    ref_a = cnn_forward(z_spec, params_a, raw_samples=raw_holder[0])
    rtl_a = await _run_inference(dut, z_spec)
    assert rtl_a["logits"] == [-127, -127, 127, -127, -100, 127]
    assert rtl_a["logits"] == [int(v) for v in ref_a["logits"]]
    assert rtl_a["class_out"] == 2  # tie between 2 and 5 -> lowest index 2 wins
    assert rtl_a["max_score"] == 127
    # active_classes=5 excludes class 5 (+127), so top1=+127 (c2), top2=-100 (c4) -> margin=227
    assert rtl_a["margin"] == int(ref_a["top1_top2_margin"]) == 227

    # Case B: All-negative logits with tie between class 2 and class 4 at -5 -> picks 2, margin=0
    params_b = make_zero_params(
        fc2_b=np.array([-120, -100, -5, -50, -5, -127], dtype=np.int32),
        shifts={"fc2": 0},
        ood_envelope=OodEnvelope(enabled=True, active_classes=6),
    )
    tile_holder[0] = tile_to_qwords(encode_weight_image(params_b))
    rtl_b = await _run_inference(dut, z_spec)
    assert rtl_b["logits"] == [-120, -100, -5, -50, -5, -127]
    assert rtl_b["class_out"] == 2
    assert rtl_b["max_score"] == -5
    assert rtl_b["margin"] == 0


@cocotb.test()
async def test_cnn_top_exported_modality_tiles(dut):
    """Cross-verify real 26,624 B BioTF-MinGRU v5 EEG/ECG/EMG tiles + real replay waveforms."""
    raw_holder = [np.zeros(2048, dtype=np.int16)]
    tile_holder = [tile_to_qwords(bytes(TILE_BYTES))]
    cocotb.start_soon(Clock(dut.sys_clk, 10, unit="ns").start())
    cocotb.start_soon(_drive_external_bsrams(dut, raw_holder, tile_holder))
    await _reset(dut)

    # Window 2 (Case 3 Critical): EEG c3=STAGE N3, ECG c1=AFIB AFL, EMG c5=HND CLOS
    expected_replay_cls = {"eeg": 3, "ecg": 1, "emg": 5}
    expected_tile_mode = {"eeg": 0x28, "ecg": 0x28, "emg": 0x36}
    expected_cycles = {"eeg": 256837, "ecg": 256837, "emg": 246613}

    for mod, path in MODALITY_HEX.items():
        raw_tile = read_hex_image(path)
        assert len(raw_tile) == TILE_BYTES
        cover(f"cnn.rom_{mod}")

        sample_hex = PROJECT_ROOT / f"rtl/roms/replay_{mod}.hex"
        words = [int(line.strip(), 16) for line in sample_hex.read_text().splitlines() if line.strip()]
        win2 = words[2 * 2048 : 3 * 2048]
        samples = np.array([w - 0x10000 if w & 0x8000 else w for w in win2], dtype=np.int16)
        spec = spectrogram(samples)

        params = decode_weight_image(raw_tile, n_classes=6)
        ref_sw = cnn_forward(spec, params, raw_samples=samples)

        raw_holder[0] = samples
        tile_holder[0] = tile_to_qwords(bytes(raw_tile))
        rtl = await _run_inference(dut, spec)

        ref_logits = [int(v) for v in ref_sw["logits"]]
        ref_fc1 = [int(v) for v in ref_sw["fc1"]]
        assert rtl["fc1"] == ref_fc1, f"{mod}: RTL vs cnn_reference fc1[48] mismatch"
        assert rtl["tile_mode"] == expected_tile_mode[mod], f"{mod}: tile_mode mismatch"
        assert rtl["cycle_count"] == expected_cycles[mod], f"{mod}: cycle_count {rtl['cycle_count']} != {expected_cycles[mod]}"
        assert rtl["logits"] == ref_logits, f"{mod}: RTL vs cnn_reference logits mismatch"
        assert rtl["class_out"] == int(ref_sw["class"]) == expected_replay_cls[mod], f"{mod}: class_out mismatch"
        assert rtl["max_score"] == ref_logits[rtl["class_out"]], f"{mod}: max_score mismatch"
        assert rtl["margin"] == int(ref_sw["top1_top2_margin"]), f"{mod}: margin mismatch"
        dut._log.info(
            "EXACT BioTF-MinGRU v5 parity %s: class=%d max_score=%d margin=%d tile_mode=0x%02x cycles=%d logits=%s",
            mod, rtl["class_out"], rtl["max_score"], rtl["margin"], rtl["tile_mode"], rtl["cycle_count"], rtl["logits"],
        )
