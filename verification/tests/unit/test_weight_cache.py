"""weight_cache: 1-cycle BSRAM byte readback + 32-bit APB3 window R/W.

Verifies the dual-access 4-lane BSRAM weight cache (2,048 B):
  - 8-bit DDR3 prefetcher write port (`wr_en/wr_addr/wr_data`)
  - 8-bit 1-cycle synchronous CNN read port (`rd_en/rd_addr/rd_data`)
  - 32-bit APB3 window (`0x1000..0x17FF`, `apb_we/apb_re/apb_addr/apb_wstrb/apb_wdata/apb_rdata`)
"""

import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge

from coverage.functional_coverage import cover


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

    # Write boundary + random 2,048-byte addresses via DDR3 prefetcher port.
    ref = {}
    for addr in (0, 1, 2, 3, 255, 256, 511, 1024, 1535, 2044, 2045, 2046, 2047):
        data = (addr * 7 + 3) & 0xFF
        await _write(dut, addr, data)
        ref[addr] = data
    rng = random.Random(1234)
    for _ in range(64):
        addr = rng.randrange(2048)
        data = rng.randrange(256)
        await _write(dut, addr, data)
        ref[addr] = data

    for addr, data in ref.items():
        got = await _read(dut, addr)
        assert got == data, f"addr {addr}: read {got} != {data}"
    cover("weight_cache.readback")

    # Verify 32-bit APB3 read sees the 4 little-endian byte lanes written via wr_en.
    exp_word0 = ref[0] | (ref[1] << 8) | (ref[2] << 16) | (ref[3] << 24)
    got_word0 = await _apb_read(dut, 0)
    assert got_word0 == exp_word0, f"APB word 0: 0x{got_word0:08x} != 0x{exp_word0:08x}"

    # Verify APB3 byte-strobed write updates only selected lanes, visible to CNN read.
    await _apb_write(dut, 25, 0x11223344, wstrb=0xF)
    await _apb_write(dut, 25, 0xAABBCCDD, wstrb=0x5)  # lanes 0 and 2 only -> 0x11BB33DD
    assert await _apb_read(dut, 25) == 0x11BB33DD
    assert await _read(dut, 100) == 0xDD
    assert await _read(dut, 101) == 0x33
    assert await _read(dut, 102) == 0xBB
    assert await _read(dut, 103) == 0x11

    # Write-then-immediate-read of a fresh address still returns the new byte.
    await _write(dut, 100, 0xA5)
    assert await _read(dut, 100) == 0xA5
    cover("weight_cache.write_read")
