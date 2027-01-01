"""Cocotb verification suite for rtl/peripherals/watchdog_timer.v."""

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, ReadOnly, Timer

ADDR_CTRL = 0x00
ADDR_LOAD = 0x04
ADDR_VALUE = 0x08
ADDR_KICK = 0x0C
ADDR_STATUS = 0x10
ADDR_WINDOW_MIN = 0x14

KICK_MAGIC = 0x5A5AA5A5

CTRL_EN = 1 << 0
CTRL_IRQ_EN = 1 << 1
CTRL_RESET_EN = 1 << 2
CTRL_LOCK = 1 << 3

STAT_TIMEOUT_IRQ = 1 << 0
STAT_RESET_LATCHED = 1 << 1
STAT_ACTIVE = 1 << 2
STAT_EARLY_KICK_ERR = 1 << 3


async def reset_dut(dut, cycles=4):
    dut.presetn.value = 0
    dut.psel.value = 0
    dut.penable.value = 0
    dut.pwrite.value = 0
    dut.paddr.value = 0
    dut.pwdata.value = 0
    dut.hw_kick_i.value = 0
    for _ in range(cycles):
        await RisingEdge(dut.pclk)
    dut.presetn.value = 1
    await RisingEdge(dut.pclk)


async def apb_write(dut, addr, data, expect_err=False):
    await RisingEdge(dut.pclk)
    dut.psel.value = 1
    dut.penable.value = 0
    dut.pwrite.value = 1
    dut.paddr.value = addr
    dut.pwdata.value = data
    await RisingEdge(dut.pclk)
    dut.penable.value = 1
    await ReadOnly()
    assert int(dut.pready.value) == 1
    err = int(dut.pslverr.value)
    assert bool(err) == expect_err, f"APB write 0x{addr:02X}: pslverr={err}, expected={expect_err}"
    await RisingEdge(dut.pclk)
    dut.psel.value = 0
    dut.penable.value = 0
    dut.pwrite.value = 0
    await Timer(1, unit="ns")


async def apb_read(dut, addr, expect_err=False):
    await RisingEdge(dut.pclk)
    dut.psel.value = 1
    dut.penable.value = 0
    dut.pwrite.value = 0
    dut.paddr.value = addr
    await RisingEdge(dut.pclk)
    dut.penable.value = 1
    await ReadOnly()
    assert int(dut.pready.value) == 1
    val = int(dut.prdata.value)
    err = int(dut.pslverr.value)
    assert bool(err) == expect_err, f"APB read 0x{addr:02X}: pslverr={err}, expected={expect_err}"
    await RisingEdge(dut.pclk)
    dut.psel.value = 0
    dut.penable.value = 0
    return val


@cocotb.test()
async def test_normal_countdown_and_magic_kick(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    # Check reset defaults
    assert await apb_read(dut, ADDR_LOAD) == 0x0001_0000
    assert await apb_read(dut, ADDR_VALUE) == 0x0001_0000
    assert await apb_read(dut, ADDR_STATUS) == 0

    # Configure LOAD=60 and enable
    await apb_write(dut, ADDR_LOAD, 60)
    assert await apb_read(dut, ADDR_VALUE) == 60
    await apb_write(dut, ADDR_CTRL, CTRL_EN | CTRL_IRQ_EN)

    for _ in range(15):
        await RisingEdge(dut.pclk)
    val1 = await apb_read(dut, ADDR_VALUE)
    assert 30 < val1 < 55, f"Expected countdown from 60, got {val1}"

    # Wrong kick key must NOT reload counter
    await apb_write(dut, ADDR_KICK, 0x12345678)
    val2 = await apb_read(dut, ADDR_VALUE)
    assert val2 < val1, f"Wrong kick key unexpectedly reloaded: {val1} -> {val2}"

    # Magic kick reloads counter cleanly
    await apb_write(dut, ADDR_KICK, KICK_MAGIC)
    val3 = await apb_read(dut, ADDR_VALUE)
    assert val3 > 50, f"Magic kick did not reload counter: {val3}"
    assert int(dut.wdt_irq_o.value) == 0
    assert int(dut.wdt_reset_o.value) == 0

    # Wait 25 cycles then pulse hw_kick_i
    for _ in range(25):
        await RisingEdge(dut.pclk)
    val_before_hw = await apb_read(dut, ADDR_VALUE)
    assert val_before_hw < 35

    await RisingEdge(dut.pclk)
    dut.hw_kick_i.value = 1
    await RisingEdge(dut.pclk)
    dut.hw_kick_i.value = 0
    val_after_hw = await apb_read(dut, ADDR_VALUE)
    assert val_after_hw > 50, f"hw_kick_i did not reload counter: {val_after_hw}"


@cocotb.test()
async def test_timeout_irq_and_reset_pulse(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    await apb_write(dut, ADDR_LOAD, 20)
    await apb_write(dut, ADDR_CTRL, CTRL_EN | CTRL_IRQ_EN | CTRL_RESET_EN)

    reset_high_cycles = 0
    irq_seen = False
    for _ in range(35):
        await RisingEdge(dut.pclk)
        await ReadOnly()
        if int(dut.wdt_reset_o.value) == 1:
            reset_high_cycles += 1
        if int(dut.wdt_irq_o.value) == 1:
            irq_seen = True

    assert irq_seen, "Expected wdt_irq_o to assert on timeout"
    assert reset_high_cycles == 4, f"Expected 4-cycle wdt_reset_o pulse, saw {reset_high_cycles}"

    status = await apb_read(dut, ADDR_STATUS)
    assert status & STAT_TIMEOUT_IRQ
    assert status & STAT_RESET_LATCHED
    assert status & STAT_ACTIVE

    # Disable before clearing so it doesn't immediately time out again
    await apb_write(dut, ADDR_CTRL, CTRL_IRQ_EN | CTRL_RESET_EN)
    await apb_write(dut, ADDR_STATUS, STAT_TIMEOUT_IRQ | STAT_RESET_LATCHED)
    status_after = await apb_read(dut, ADDR_STATUS)
    assert (status_after & (STAT_TIMEOUT_IRQ | STAT_RESET_LATCHED)) == 0
    assert int(dut.wdt_irq_o.value) == 0


@cocotb.test()
async def test_lock_bit_protection(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    await apb_write(dut, ADDR_LOAD, 100)
    await apb_write(dut, ADDR_WINDOW_MIN, 25)
    await apb_write(dut, ADDR_CTRL, CTRL_EN | CTRL_IRQ_EN | CTRL_LOCK)

    assert await apb_read(dut, ADDR_CTRL) == (CTRL_EN | CTRL_IRQ_EN | CTRL_LOCK)
    assert await apb_read(dut, ADDR_LOAD) == 100
    assert await apb_read(dut, ADDR_WINDOW_MIN) == 25

    # Attempt to overwrite protected registers while locked
    await apb_write(dut, ADDR_CTRL, 0)
    await apb_write(dut, ADDR_LOAD, 9999)
    await apb_write(dut, ADDR_WINDOW_MIN, 0)

    assert await apb_read(dut, ADDR_CTRL) == (CTRL_EN | CTRL_IRQ_EN | CTRL_LOCK)
    assert await apb_read(dut, ADDR_LOAD) == 100
    assert await apb_read(dut, ADDR_WINDOW_MIN) == 25

    # Valid kick inside window (VALUE <= 25) still works while locked
    while await apb_read(dut, ADDR_VALUE) > 22:
        await RisingEdge(dut.pclk)
    await apb_write(dut, ADDR_KICK, KICK_MAGIC)
    assert await apb_read(dut, ADDR_VALUE) > 80
    assert (await apb_read(dut, ADDR_STATUS) & STAT_EARLY_KICK_ERR) == 0


@cocotb.test()
async def test_windowed_early_kick_fault(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    await apb_write(dut, ADDR_LOAD, 80)
    await apb_write(dut, ADDR_WINDOW_MIN, 30)
    await apb_write(dut, ADDR_CTRL, CTRL_EN | CTRL_IRQ_EN | CTRL_RESET_EN)

    # Kick early while VALUE > 30
    val_now = await apb_read(dut, ADDR_VALUE)
    assert val_now > 30
    await apb_write(dut, ADDR_KICK, KICK_MAGIC)

    status = await apb_read(dut, ADDR_STATUS)
    assert status & STAT_EARLY_KICK_ERR, "Expected early_kick_err flag"
    assert status & STAT_TIMEOUT_IRQ, "Expected timeout_irq flag on early kick"
    assert status & STAT_RESET_LATCHED, "Expected wdt_reset_latched on early kick"
    assert int(dut.wdt_irq_o.value) == 1

    # Clear W1C flags
    await apb_write(dut, ADDR_STATUS, STAT_EARLY_KICK_ERR | STAT_TIMEOUT_IRQ | STAT_RESET_LATCHED)
    assert (await apb_read(dut, ADDR_STATUS) & (STAT_EARLY_KICK_ERR | STAT_TIMEOUT_IRQ | STAT_RESET_LATCHED)) == 0

    # Wait until VALUE <= 30, then kick cleanly
    while await apb_read(dut, ADDR_VALUE) > 25:
        await RisingEdge(dut.pclk)
    await apb_write(dut, ADDR_KICK, KICK_MAGIC)
    status_ok = await apb_read(dut, ADDR_STATUS)
    assert (status_ok & (STAT_EARLY_KICK_ERR | STAT_TIMEOUT_IRQ)) == 0
    assert await apb_read(dut, ADDR_VALUE) > 65


@cocotb.test()
async def test_mid_operation_reset_and_pslverr(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    # Check unmapped address triggers pslverr
    assert await apb_read(dut, 0xFC, expect_err=True) == 0
    await apb_write(dut, 0xFC, 0xDEADBEEF, expect_err=True)

    # Lock and trigger timeout
    await apb_write(dut, ADDR_LOAD, 10)
    await apb_write(dut, ADDR_CTRL, CTRL_EN | CTRL_IRQ_EN | CTRL_RESET_EN | CTRL_LOCK)
    for _ in range(16):
        await RisingEdge(dut.pclk)
    assert int(dut.wdt_irq_o.value) == 1

    # Assert synchronous reset mid-operation
    await reset_dut(dut, cycles=3)
    assert int(dut.wdt_irq_o.value) == 0
    assert int(dut.wdt_reset_o.value) == 0
    assert await apb_read(dut, ADDR_CTRL) == 0
    assert await apb_read(dut, ADDR_STATUS) == 0
    assert await apb_read(dut, ADDR_LOAD) == 0x0001_0000

    # Verify lock cleared and LOAD is writable again
    await apb_write(dut, ADDR_LOAD, 0x1234)
    assert await apb_read(dut, ADDR_LOAD) == 0x1234
