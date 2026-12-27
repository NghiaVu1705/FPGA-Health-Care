"""Direct unit tests for BioTF-MinGRU cnn_engine (dual-branch, Bi-MinGRU, DualPool, shift/argmax)."""

from __future__ import annotations

import sys
from pathlib import Path

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, First, ReadOnly, RisingEdge, Timer

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT / "ml") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "ml"))

from common.cnn_reference import cnn_forward
from common.weight_image import MODE_IN_CH_4CH, OodEnvelope, encode_weight_image
from tests.subsystem.test_cnn_top import (
    TILE_BYTES,
    make_random_params,
    make_zero_params,
    tile_to_qwords,
)


async def _reset(dut) -> None:
    dut.rst_n.value = 0
    dut.start.value = 0
    dut.raw_rd_data.value = 0
    dut.spec_rd_data.value = 0
    dut.wgt_rd_data.value = 0
    for _ in range(5):
        await RisingEdge(dut.sys_clk)
    await FallingEdge(dut.sys_clk)
    dut.rst_n.value = 1
    for _ in range(2):
        await RisingEdge(dut.sys_clk)


async def _drive_rams(
    dut,
    raw_holder: list[np.ndarray],
    spec_holder: list[bytes],
    tile_qwords_holder: list[list[int]],
) -> None:
    dut.raw_rd_data.value = 0
    dut.spec_rd_data.value = 0
    dut.wgt_rd_data.value = 0
    clk = dut.sys_clk
    raw_en, raw_addr, raw_data = dut.raw_rd_en, dut.raw_rd_addr, dut.raw_rd_data
    spec_en, spec_addr, spec_data = dut.spec_rd_en, dut.spec_rd_addr, dut.spec_rd_data
    wgt_en, wgt_addr, wgt_data = dut.wgt_rd_en, dut.wgt_rd_addr, dut.wgt_rd_data

    while True:
        await RisingEdge(clk)
        if raw_en.value.is_resolvable and int(raw_en.value):
            raw_data.value = int(raw_holder[0][int(raw_addr.value) & 0x7FF]) & 0xFFFF
        if spec_en.value.is_resolvable and int(spec_en.value):
            spec_data.value = spec_holder[0][int(spec_addr.value) & 0x3FF]
        if wgt_en.value.is_resolvable and int(wgt_en.value):
            wgt_data.value = tile_qwords_holder[0][(int(wgt_addr.value) & 0x7FFF) >> 3]


async def _run_engine(
    dut,
    raw: np.ndarray,
    spec: np.ndarray,
    tile: bytes,
    raw_holder,
    spec_holder,
    tile_qwords_holder,
) -> dict:
    raw_holder[0] = np.asarray(raw, dtype=np.int16)
    spec_holder[0] = np.asarray(spec, dtype=np.uint8).tobytes()
    tile_qwords_holder[0] = tile_to_qwords(tile)

    assert int(dut.busy.value) == 0
    await FallingEdge(dut.sys_clk)
    dut.start.value = 1
    await RisingEdge(dut.sys_clk)
    await FallingEdge(dut.sys_clk)
    dut.start.value = 0

    if int(dut.done.value) == 0:
        await First(RisingEdge(dut.done), Timer(8, unit="ms"))
    await ReadOnly()
    assert int(dut.done.value) == 1, "cnn_engine timed out"

    raw48 = int(dut.logits_flat.value)
    logits = [((raw48 >> (8 * i)) & 0xFF) for i in range(6)]
    logits = [v - 256 if v >= 128 else v for v in logits]
    raw384 = int(dut.fc1_flat.value)
    fc1 = [((raw384 >> (8 * i)) & 0xFF) for i in range(48)]
    res = {
        "class_out": int(dut.class_out.value),
        "max_score": dut.max_score.value.to_signed(),
        "logits": logits,
        "fc1": fc1,
        "tile_mode": int(dut.tile_mode.value) & 0xFF,
        "margin": int(dut.top1_top2_margin.value),
    }
    await RisingEdge(dut.sys_clk)
    await FallingEdge(dut.sys_clk)
    return res


@cocotb.test()
async def test_engine_border_impulses_and_dual_branch_exact(dut):
    """Test Tap-1 1D impulses + Tap-2 4-corner impulses across all 20 BioTF-MinGRU layers."""
    raw_holder = [np.zeros(2048, dtype=np.int16)]
    spec_holder = [bytes(1024)]
    tile_holder = [tile_to_qwords(bytes(TILE_BYTES))]
    cocotb.start_soon(Clock(dut.sys_clk, 10, unit="ns").start())
    cocotb.start_soon(_drive_rams(dut, raw_holder, spec_holder, tile_holder))
    await _reset(dut)

    # 1. Corner impulses at (0,0), (0,31), (31,0), (31,31) + boundary raw impulses at 0 and 2047
    raw_imp = np.zeros(2048, dtype=np.int16)
    raw_imp[0] = 2047
    raw_imp[1] = -1024
    raw_imp[1024] = 1500
    raw_imp[2047] = -2048

    spec_corners = np.zeros((32, 32), dtype=np.uint8)
    spec_corners[0, 0] = 100
    spec_corners[0, 31] = 80
    spec_corners[31, 0] = 60
    spec_corners[31, 31] = 40

    rng = np.random.default_rng(77)
    params = make_random_params(rng, (5, 9), ood_envelope=OodEnvelope(enabled=True, active_classes=6))
    tile = encode_weight_image(params)

    ref = cnn_forward(spec_corners, params, raw_samples=raw_imp)
    rtl = await _run_engine(dut, raw_imp, spec_corners, tile, raw_holder, spec_holder, tile_holder)
    assert rtl["fc1"] == [int(v) for v in ref["fc1"]]
    assert rtl["tile_mode"] == (params.tile_mode_flags & 0xFF)
    assert rtl["logits"] == [int(v) for v in ref["logits"]]
    assert rtl["class_out"] == int(ref["class"])
    assert rtl["max_score"] == int(ref["logits"][int(ref["class"])])
    assert rtl["margin"] == int(ref["top1_top2_margin"])


@cocotb.test()
async def test_engine_4ch_stem_and_ch_pool_2d_exact(dut):
    """Test 4-ch block-packed stem (mode_in_ch=2) + ch_pool_2d=1 + fc1[48] + tile_mode bit-exact."""
    raw_holder = [np.zeros(2048, dtype=np.int16)]
    spec_holder = [bytes(1024)]
    tile_holder = [tile_to_qwords(bytes(TILE_BYTES))]
    cocotb.start_soon(Clock(dut.sys_clk, 10, unit="ns").start())
    cocotb.start_soon(_drive_rams(dut, raw_holder, spec_holder, tile_holder))
    await _reset(dut)

    rng = np.random.default_rng(404)
    raw_4ch = rng.integers(-2048, 2048, size=(2048,), dtype=np.int16)
    spec_4ch = rng.integers(0, 128, size=(32, 32), dtype=np.uint8)
    params = make_random_params(
        rng,
        (6, 10),
        ood_envelope=OodEnvelope(enabled=True, active_classes=6),
        mode_in_ch=MODE_IN_CH_4CH,
        ch_pool_2d=True,
    )
    tile = encode_weight_image(params)

    ref = cnn_forward(spec_4ch, params, raw_samples=raw_4ch)
    rtl = await _run_engine(dut, raw_4ch, spec_4ch, tile, raw_holder, spec_holder, tile_holder)
    assert rtl["fc1"] == [int(v) for v in ref["fc1"]]
    assert rtl["tile_mode"] == 0x36
    assert rtl["logits"] == [int(v) for v in ref["logits"]]
    assert rtl["class_out"] == int(ref["class"])
    assert rtl["max_score"] == int(ref["logits"][int(ref["class"])])
    assert rtl["margin"] == int(ref["top1_top2_margin"])


@cocotb.test()
async def test_engine_negative_arith_right_shift_and_tie_exact(dut):
    """Verify exact floor arithmetic right shift on negative FC2 accumulators (-1>>4=-1, -17>>4=-2)."""
    raw_holder = [np.zeros(2048, dtype=np.int16)]
    spec_holder = [bytes(1024)]
    tile_holder = [tile_to_qwords(bytes(TILE_BYTES))]
    cocotb.start_soon(Clock(dut.sys_clk, 10, unit="ns").start())
    cocotb.start_soon(_drive_rams(dut, raw_holder, spec_holder, tile_holder))
    await _reset(dut)

    z_raw = np.zeros(2048, dtype=np.int16)
    z_spec = np.zeros((32, 32), dtype=np.uint8)
    params = make_zero_params(
        fc2_b=np.array([-1, -16, -17, -32, -33, 15], dtype=np.int32),
        shifts={"fc2": 4},
        ood_envelope=OodEnvelope(enabled=True, active_classes=6),
    )
    tile = encode_weight_image(params)
    ref = cnn_forward(z_spec, params, raw_samples=z_raw)
    rtl = await _run_engine(dut, z_raw, z_spec, tile, raw_holder, spec_holder, tile_holder)
    assert rtl["logits"] == [-1, -1, -2, -2, -3, 0]
    assert rtl["logits"] == [int(v) for v in ref["logits"]]
    assert rtl["class_out"] == 5 and rtl["max_score"] == 0 and rtl["margin"] == 1
