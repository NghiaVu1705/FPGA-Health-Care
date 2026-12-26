"""Direct unit tests for cnn_engine (layer isolation, padding, DualPool, FC, Argmax)."""

from __future__ import annotations

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge

from tests.subsystem.test_cnn_top import TILE_BYTES, pack_tile, tinycnn_v2_ref


async def _reset(dut):
    dut.rst_n.value = 0
    dut.start.value = 0
    dut.spec_rd_data.value = 0
    dut.wgt_rd_data.value = 0
    for _ in range(5):
        await RisingEdge(dut.sys_clk)
    dut.rst_n.value = 1
    for _ in range(2):
        await RisingEdge(dut.sys_clk)


async def _drive_rams(dut, spec_holder: list[bytes], tile_holder: list[bytes]):
    dut.spec_rd_data.value = 0
    dut.wgt_rd_data.value = 0
    while True:
        await RisingEdge(dut.sys_clk)
        if dut.spec_rd_en.value.is_resolvable and int(dut.spec_rd_en.value):
            saddr = int(dut.spec_rd_addr.value) & 0x3FF
            dut.spec_rd_data.value = spec_holder[0][saddr]
        if dut.wgt_rd_en.value.is_resolvable and int(dut.wgt_rd_en.value):
            waddr = int(dut.wgt_rd_addr.value) & 0x7FF
            dut.wgt_rd_data.value = tile_holder[0][waddr]


async def _run_engine(dut, spec: np.ndarray, tile: bytes, spec_holder, tile_holder) -> dict:
    spec_holder[0] = spec.astype(np.uint8).tobytes()
    tile_holder[0] = tile

    assert int(dut.busy.value) == 0
    dut.start.value = 1
    await RisingEdge(dut.sys_clk)
    dut.start.value = 0

    cycles = 0
    done = False
    for _ in range(160000):
        await RisingEdge(dut.sys_clk)
        cycles += 1
        if int(dut.done.value):
            done = True
            break
    assert done, "cnn_engine timed out"

    raw48 = int(dut.logits_flat.value)
    logits = [((raw48 >> (8 * i)) & 0xFF) for i in range(6)]
    logits = [v - 256 if v >= 128 else v for v in logits]
    return {
        "class_out": int(dut.class_out.value),
        "max_score": dut.max_score.value.to_signed(),
        "logits": logits,
        "cycles": cycles,
    }


@cocotb.test()
async def test_engine_border_impulses_dw_isolation_and_avg_rounding(dut):
    """Test 4 corner impulses, DW2 channel isolation, and DualPool exact >>4 truncation."""
    spec_holder = [bytes(1024)]
    tile_holder = [bytes(TILE_BYTES)]
    cocotb.start_soon(Clock(dut.sys_clk, 10, unit="ns").start())
    cocotb.start_soon(_drive_rams(dut, spec_holder, tile_holder))
    await _reset(dut)

    # 1. Corner impulse at (0,0), (0,31), (31,0), (31,31) with asymmetric 3x3 kernels
    spec_corners = np.zeros((32, 32), dtype=np.uint8)
    spec_corners[0, 0] = 100
    spec_corners[0, 31] = 80
    spec_corners[31, 0] = 60
    spec_corners[31, 31] = 40

    rng = np.random.default_rng(77)
    c1_w = rng.integers(-64, 65, size=(8, 3, 3), dtype=np.int32)
    dw2_w = rng.integers(-64, 65, size=(8, 3, 3), dtype=np.int32)
    pw2_w = rng.integers(-64, 65, size=(16, 8), dtype=np.int32)
    fc_w = rng.integers(-64, 65, size=(6, 128), dtype=np.int32)
    tile = pack_tile(
        c1_w, dw2_w, pw2_w, fc_w,
        rng.integers(-500, 500, size=8, dtype=np.int32),
        rng.integers(-500, 500, size=8, dtype=np.int32),
        rng.integers(-500, 500, size=16, dtype=np.int32),
        rng.integers(-1000, 1000, size=6, dtype=np.int32),
        shifts=(5, 5, 6, 7),
    )
    ref = tinycnn_v2_ref(spec_corners, tile)
    rtl = await _run_engine(dut, spec_corners, tile, spec_holder, tile_holder)
    assert rtl["logits"] == ref["logits"].tolist()
    assert rtl["class_out"] == ref["class_out"]
    assert rtl["max_score"] == ref["max_score"]

    # 2. Exact DualPool >>4 truncation: 15 ones -> sum=15 -> 15>>4 == 0, while max == 1
    spec_avg = np.zeros((32, 32), dtype=np.uint8)
    # Fill 15 of the 16 4x4 blocks in band b=0 (cols 0..7) with 1, leave last 4x4 block 0
    spec_avg[0:28, 0:8] = 1
    spec_avg[28:32, 0:4] = 1  # 14 + 1 = 15 active 4x4 tiles in band 0 -> sum=15, max=1
    spec_avg[:, 8:16] = 1     # all 16 active 4x4 tiles in band 1 -> sum=16, max=1 -> avg=1
    id_c1 = np.zeros((8, 3, 3), dtype=np.int32)
    id_c1[0, 1, 1] = 1
    id_dw2 = np.zeros((8, 3, 3), dtype=np.int32)
    id_dw2[0, 1, 1] = 1
    id_pw2 = np.zeros((16, 8), dtype=np.int32)
    id_pw2[0, 0] = 1
    fc_id = np.zeros((6, 128), dtype=np.int32)
    fc_id[0, 0] = 10     # band 0 max (should be 1 -> +10)
    fc_id[1, 64] = 10    # band 0 avg (15 >> 4 == 0 -> 0)
    fc_id[2, 80] = 10    # band 1 avg (16 >> 4 == 1 -> +10)
    tile_avg = pack_tile(
        id_c1, id_dw2, id_pw2, fc_id,
        np.zeros(8, dtype=np.int32),
        np.zeros(8, dtype=np.int32),
        np.zeros(16, dtype=np.int32),
        np.zeros(6, dtype=np.int32),
        shifts=(0, 0, 0, 0),
    )
    ref_avg = tinycnn_v2_ref(spec_avg, tile_avg)
    rtl_avg = await _run_engine(dut, spec_avg, tile_avg, spec_holder, tile_holder)
    assert rtl_avg["logits"] == [10, 0, 10, 0, 0, 0]
    assert rtl_avg["logits"] == ref_avg["logits"].tolist()
    assert rtl_avg["class_out"] == 0  # tie between class 0 and class 2 -> lowest wins

    # Verify DW2 channel isolation: channels 1..15 in band 0/1 must be strictly 0
    feat_b0_max = [int(dut.u_fm_b.mem[c].value) for c in range(16)]
    feat_b0_avg = [int(dut.u_fm_b.mem[64 + c].value) for c in range(16)]
    feat_b1_avg = [int(dut.u_fm_b.mem[80 + c].value) for c in range(16)]
    assert feat_b0_max == [1] + [0] * 15
    assert feat_b0_avg == [0] * 16
    assert feat_b1_avg == [1] + [0] * 15


@cocotb.test()
async def test_engine_negative_arith_right_shift_exact(dut):
    """Verify exact floor arithmetic right shift on negative FC accumulators (-1>>4=-1, -17>>4=-2)."""
    spec_holder = [bytes(1024)]
    tile_holder = [bytes(TILE_BYTES)]
    cocotb.start_soon(Clock(dut.sys_clk, 10, unit="ns").start())
    cocotb.start_soon(_drive_rams(dut, spec_holder, tile_holder))
    await _reset(dut)

    z = np.zeros((32, 32), dtype=np.uint8)
    tile = pack_tile(
        np.zeros((8, 3, 3), dtype=np.int32),
        np.zeros((8, 3, 3), dtype=np.int32),
        np.zeros((16, 8), dtype=np.int32),
        np.zeros((6, 128), dtype=np.int32),
        np.zeros(8, dtype=np.int32),
        np.zeros(8, dtype=np.int32),
        np.zeros(16, dtype=np.int32),
        np.array([-1, -16, -17, -32, -33, 15], dtype=np.int32),
        shifts=(0, 0, 0, 4),
    )
    ref = tinycnn_v2_ref(z, tile)
    rtl = await _run_engine(dut, z, tile, spec_holder, tile_holder)
    assert rtl["logits"] == [-1, -1, -2, -2, -3, 0]
    assert rtl["logits"] == ref["logits"].tolist()
    assert rtl["class_out"] == 5 and rtl["max_score"] == 0
