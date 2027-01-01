"""Cocotb testbench for asic/rtl/sram_wrapper_sky130.v."""
import random
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, ReadOnly


async def init_ports(dut):
    dut.csb0.value = 1
    dut.web0.value = 1
    dut.wmask0.value = 0
    dut.addr0.value = 0
    dut.din0.value = 0
    dut.csb1.value = 1
    dut.addr1.value = 0
    await FallingEdge(dut.clk0)


async def sram_write(dut, addr, data, wmask=0xF):
    await FallingEdge(dut.clk0)
    dut.csb0.value = 0
    dut.web0.value = 0
    dut.wmask0.value = wmask
    dut.addr0.value = addr
    dut.din0.value = data
    await RisingEdge(dut.clk0)
    await FallingEdge(dut.clk0)
    dut.csb0.value = 1
    dut.web0.value = 1
    dut.wmask0.value = 0


async def sram_read_p0(dut, addr):
    await FallingEdge(dut.clk0)
    dut.csb0.value = 0
    dut.web0.value = 1
    dut.addr0.value = addr
    await RisingEdge(dut.clk0)
    await ReadOnly()
    val = int(dut.dout0.value)
    await FallingEdge(dut.clk0)
    dut.csb0.value = 1
    return val


async def sram_read_p1(dut, addr):
    await FallingEdge(dut.clk1)
    dut.csb1.value = 0
    dut.addr1.value = addr
    await RisingEdge(dut.clk1)
    await ReadOnly()
    val = int(dut.dout1.value)
    await FallingEdge(dut.clk1)
    dut.csb1.value = 1
    return val


@cocotb.test()
async def test_word_rw_and_byte_masks(dut):
    cocotb.start_soon(Clock(dut.clk0, 40, unit="ns").start())
    cocotb.start_soon(Clock(dut.clk1, 40, unit="ns").start())
    await init_ports(dut)

    num_ports = int(dut.NUM_PORTS.value) if hasattr(dut, "NUM_PORTS") else 2
    depth = 1 << len(dut.addr0)
    addrs = [0, 1, 7, 255, 511] if depth >= 512 else [0, 1, depth - 1]
    if depth >= 1024:
        addrs.extend([512, 513, depth - 2, depth - 1])

    model = {}
    rng = random.Random(42)
    for a in addrs:
        val = rng.getrandbits(32)
        await sram_write(dut, a, val, wmask=0xF)
        model[a] = val

    # Verify via port 0 (and port 1 when NUM_PORTS >= 2)
    for a in addrs:
        v0 = await sram_read_p0(dut, a)
        assert v0 == model[a], f"P0 mismatch @ {a}: got 0x{v0:08x}, exp 0x{model[a]:08x}"
        if num_ports >= 2:
            v1 = await sram_read_p1(dut, a)
            assert v1 == model[a], f"P1 mismatch @ {a}: got 0x{v1:08x}, exp 0x{model[a]:08x}"

    # Byte-mask partial updates
    base_addr = addrs[-1]
    await sram_write(dut, base_addr, 0x1122_3344, wmask=0xF)
    await sram_write(dut, base_addr, 0xAA00_0055, wmask=0x9)
    assert await sram_read_p0(dut, base_addr) == 0xAA22_3355
    await sram_write(dut, base_addr, 0x00CC_DD00, wmask=0x6)
    if num_ports >= 2:
        assert await sram_read_p1(dut, base_addr) == 0xAACC_DD55
    else:
        assert await sram_read_p0(dut, base_addr) == 0xAACC_DD55
    # Zero wmask leaves word untouched
    await sram_write(dut, base_addr, 0xFFFF_FFFF, wmask=0x0)
    assert await sram_read_p0(dut, base_addr) == 0xAACC_DD55


@cocotb.test()
async def test_concurrent_p0_write_p1_read(dut):
    cocotb.start_soon(Clock(dut.clk0, 40, unit="ns").start())
    cocotb.start_soon(Clock(dut.clk1, 40, unit="ns").start())
    await init_ports(dut)

    num_ports = int(dut.NUM_PORTS.value) if hasattr(dut, "NUM_PORTS") else 2
    await sram_write(dut, 10, 0xCAFE_BABE, wmask=0xF)
    await sram_write(dut, 20, 0x1234_5678, wmask=0xF)

    if num_ports < 2:
        # 1RW backend (e.g., CF_SRAM_1024x32): verify dout1 tied 0 and P0 write/read
        await sram_write(dut, 20, 0x8765_4321, wmask=0xF)
        assert await sram_read_p0(dut, 10) == 0xCAFE_BABE
        assert await sram_read_p0(dut, 20) == 0x8765_4321
        assert int(dut.dout1.value) == 0
        return

    # Simultaneously write addr 20 on P0 and read addr 10 on P1
    await FallingEdge(dut.clk0)
    dut.csb0.value = 0
    dut.web0.value = 0
    dut.wmask0.value = 0xF
    dut.addr0.value = 20
    dut.din0.value = 0x8765_4321
    dut.csb1.value = 0
    dut.addr1.value = 10
    await RisingEdge(dut.clk0)
    await ReadOnly()
    assert int(dut.dout1.value) == 0xCAFE_BABE
    await FallingEdge(dut.clk0)
    dut.csb0.value = 1
    dut.web0.value = 1
    dut.csb1.value = 1

    assert await sram_read_p1(dut, 20) == 0x8765_4321
