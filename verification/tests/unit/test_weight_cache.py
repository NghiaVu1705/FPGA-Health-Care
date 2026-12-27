"""weight_cache: 1-cycle BSRAM 64-bit SIMD + 8-bit scalar readback & 32-bit APB3 window R/W.

Verifies the dual-access 8-lane BSRAM weight cache (32,768 B = 32 KB):
  - 8-bit DDR3 prefetcher write port (`wr_en/wr_addr[14:0]/wr_data[7:0]`)
  - 64-bit SIMD + 8-bit scalar 1-cycle sync CNN read port (`rd_en/rd_addr[14:0]/rd_data64/rd_data`)
  - 32-bit APB3 window (`0x8000..0xFFFF`, `apb_we/apb_re/apb_addr[12:0]/apb_wstrb/apb_wdata/apb_rdata`)
"""

import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge

from coverage.functional_coverage import cover

CACHE_BYTES = 32768


async def _clk(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    dut.wr_en.value = 0
    dut.wr_addr.value = 0
    dut.wr_data.value = 0
    dut.apb_we.value = 0
    dut.apb_re.value = 0
    dut.apb_addr.value = 0
    dut.apb_wstrb.value = 0
    dut.apb_wdata.value = 0
    dut.rd_en.value = 0
    dut.rd_addr.value = 0
    await RisingEdge(dut.clk)


async def _write(dut, addr, data):
    await FallingEdge(dut.clk)
    dut.wr_en.value = 1
    dut.wr_addr.value = addr
    dut.wr_data.value = data
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.wr_en.value = 0


async def _read(dut, addr):
    # Registered 1-cycle read: present rd_en + rd_addr, capture after rising edge.
    await FallingEdge(dut.clk)
    dut.rd_en.value = 1
    dut.rd_addr.value = addr
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.rd_en.value = 0
    return int(dut.rd_data.value)


async def _read64(dut, addr):
    await FallingEdge(dut.clk)
    dut.rd_en.value = 1
    dut.rd_addr.value = addr
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.rd_en.value = 0
    return int(dut.rd_data64.value)


async def _apb_write(dut, word_addr, wdata, wstrb=0xF):
    await FallingEdge(dut.clk)
    dut.apb_we.value = 1
    dut.apb_addr.value = word_addr
    dut.apb_wstrb.value = wstrb
    dut.apb_wdata.value = wdata
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.apb_we.value = 0


async def _apb_read(dut, word_addr):
    await FallingEdge(dut.clk)
    dut.apb_re.value = 1
    dut.apb_addr.value = word_addr
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.apb_re.value = 0
    return int(dut.apb_rdata.value)


@cocotb.test()
async def test_registered_readback(dut):
    await _clk(dut)

    # Write boundary + OOD envelope + random 32,768-byte addresses via DDR3 prefetcher port.
    ref = {}
    boundary_addrs = (
        0, 1, 2, 3, 4, 5, 6, 7,
        255, 256, 511, 2047, 2048, 16383, 16384,
        26608, 26609, 26620, 26621, 26622, 26623,
        32752, 32753, 32754, 32755, 32764, 32765, 32766, 32767,
    )
    for addr in boundary_addrs:
        data = (addr * 7 + 3) & 0xFF
        await _write(dut, addr, data)
        ref[addr] = data
    rng = random.Random(1234)
    for _ in range(96):
        addr = rng.randrange(CACHE_BYTES)
        data = rng.randrange(256)
        await _write(dut, addr, data)
        ref[addr] = data

    for addr, data in ref.items():
        got = await _read(dut, addr)
        assert got == data, f"addr {addr}: read {got} != {data}"
    cover("weight_cache.readback")

    # Verify 64-bit SIMD read port sees all 8 little-endian lanes of qword 0.
    exp_qword0 = sum((ref[i] & 0xFF) << (8 * i) for i in range(8))
    got_qword0 = await _read64(dut, 0)
    assert got_qword0 == exp_qword0, f"qword0: 0x{got_qword0:016x} != 0x{exp_qword0:016x}"

    # Verify 32-bit APB3 reads see both low (word 0) and high (word 1) halves of qword 0,
    # and the final OOD envelope word (word 8191 @ bytes 32764..32767).
    exp_word0 = ref[0] | (ref[1] << 8) | (ref[2] << 16) | (ref[3] << 24)
    exp_word1 = ref[4] | (ref[5] << 8) | (ref[6] << 16) | (ref[7] << 24)
    exp_last = ref[32764] | (ref[32765] << 8) | (ref[32766] << 16) | (ref[32767] << 24)
    assert await _apb_read(dut, 0) == exp_word0
    assert await _apb_read(dut, 1) == exp_word1
    assert await _apb_read(dut, 8191) == exp_last

    # Verify APB3 byte-strobed write updates only selected lanes on upper half (odd word) too.
    await _apb_write(dut, 8189, 0x11223344, wstrb=0xF)
    await _apb_write(dut, 8189, 0xAABBCCDD, wstrb=0x5)  # lanes 0 and 2 only -> 0x11BB33DD
    assert await _apb_read(dut, 8189) == 0x11BB33DD
    base_b = 8189 * 4
    assert await _read(dut, base_b + 0) == 0xDD
    assert await _read(dut, base_b + 1) == 0x33
    assert await _read(dut, base_b + 2) == 0xBB
    assert await _read(dut, base_b + 3) == 0x11

    # Write-then-immediate-read of a fresh address still returns the new byte.
    await _write(dut, base_b, 0xA5)
    assert await _read(dut, base_b) == 0xA5
    cover("weight_cache.write_read")
