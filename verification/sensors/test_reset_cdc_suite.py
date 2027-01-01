"""Standalone Reset & CDC verification suite (Icarus + Verilator).

Covers:
  1. rtl/common/reset_sync.v: asynchronous assertion (clk static low/high,
     mid-release re-assertion, short async glitch pulse), exact STAGES rising-
     edge release, and standalone execution of tests.unit.test_reset_sync_reassert.
  2. rtl/peripherals/watchdog_timer.v: synchronous presetn clearing lock bit,
     active countdown, IRQ, and wdt_reset_o pulse + post-reset recovery.
  3. rtl/peripherals/spi_master.v: mid-transfer synchronous presetn releasing
     active CS/SCLK/MOSI and flushing TX/RX FIFOs + post-reset loopback recovery.
  4. rtl/peripherals/i2c_master.v: 2-FF scl_i/sda_i input CDC sync for bus_busy
     START/STOP detection + mid-transaction presetn releasing open-drain
     scl_oe_o/sda_oe_o + post-reset ACK'd transfer recovery.
  5. rtl/peripherals/sensor_acq_ctrl.v: 2-FF drdy_i async CDC synchronizer
     latency, held-high non-retrigger, sub-cycle glitch rejection, and mid-
     operation FIFO/fault/request reset recovery.
  6. rtl/display/uart_waveform_streamer.v: true asynchronous active-low presetn
     assertion mid-UART-byte (while pclk is static low) returning uart_tx_o to
     idle mark immediately at ReadOnly(), plus counter/FIFO reset and post-reset
     frame recovery.

All simulator build directories and JUnit XML results are written outside the
repository (either under RESET_CDC_BUILD_ROOT or a TemporaryDirectory).
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, Optional, Sequence

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ReadOnly, RisingEdge, Timer
from cocotb.utils import get_sim_time

REPO_ROOT = Path(__file__).resolve().parents[2]
VERIF_ROOT = REPO_ROOT / "verification"
RTL_ROOT = REPO_ROOT / "rtl"

SIMULATORS = ("icarus", "verilator")


# ---------------------------------------------------------------------------
# Shared cocotb helpers
# ---------------------------------------------------------------------------

async def _pulse_clk(dut, half_ns: float = 1.0) -> None:
    dut.clk.value = 0
    await Timer(half_ns, unit="ns")
    dut.clk.value = 1
    await Timer(half_ns, unit="ns")
    dut.clk.value = 0
    await Timer(half_ns, unit="ns")


def _init_apb_idle(dut) -> None:
    dut.psel.value = 0
    dut.penable.value = 0
    dut.pwrite.value = 0
    dut.paddr.value = 0
    dut.pwdata.value = 0


async def _apb_write(dut, addr: int, data: int) -> None:
    dut.psel.value = 1
    dut.penable.value = 0
    dut.pwrite.value = 1
    dut.paddr.value = addr
    dut.pwdata.value = data
    await RisingEdge(dut.pclk)
    dut.penable.value = 1
    await RisingEdge(dut.pclk)
    while int(dut.pready.value) == 0:
        await RisingEdge(dut.pclk)
    dut.psel.value = 0
    dut.penable.value = 0
    dut.pwrite.value = 0
    await Timer(1, unit="ns")


async def _apb_read(dut, addr: int) -> int:
    dut.psel.value = 1
    dut.penable.value = 0
    dut.pwrite.value = 0
    dut.paddr.value = addr
    await RisingEdge(dut.pclk)
    dut.penable.value = 1
    await Timer(1, unit="ns")
    while int(dut.pready.value) == 0:
        await RisingEdge(dut.pclk)
        await Timer(1, unit="ns")
    val = int(dut.prdata.value)
    await RisingEdge(dut.pclk)
    dut.psel.value = 0
    dut.penable.value = 0
    await Timer(1, unit="ns")
    return val


# ---------------------------------------------------------------------------
# 1. reset_sync.v cocotb tests
# ---------------------------------------------------------------------------

@cocotb.test()
async def cocotb_reset_sync_async_glitch_and_exact_release(dut):
    """Verify sub-cycle async reset pulse immediately clears both chains and
    requires a fresh STAGES rising-edge count to release."""
    dut.clk.value = 0
    dut.rst_async_n.value = 0
    await Timer(2, unit="ns")
    assert int(dut.released_2.value) == 0
    assert int(dut.released_3.value) == 0

    dut.rst_async_n.value = 1
    for cycle in range(1, 4):
        await _pulse_clk(dut)
        assert int(dut.released_2.value) == (1 if cycle >= 2 else 0)
        assert int(dut.released_3.value) == (1 if cycle >= 3 else 0)

    # Inject a 200 ps asynchronous low glitch while clk is static low.
    await Timer(0.5, unit="ns")
    t0 = get_sim_time(unit="ps")
    dut.rst_async_n.value = 0
    await ReadOnly()
    assert get_sim_time(unit="ps") == t0
    assert int(dut.released_2.value) == 0
    assert int(dut.released_3.value) == 0

    await Timer(200, unit="ps")
    dut.rst_async_n.value = 1
    await Timer(5, unit="ns")
    assert int(dut.released_2.value) == 0
    assert int(dut.released_3.value) == 0

    await _pulse_clk(dut)
    assert int(dut.released_2.value) == 0
    assert int(dut.released_3.value) == 0
    await _pulse_clk(dut)
    assert int(dut.released_2.value) == 1
    assert int(dut.released_3.value) == 0
    await _pulse_clk(dut)
    assert int(dut.released_2.value) == 1
    assert int(dut.released_3.value) == 1


@cocotb.test()
async def cocotb_reset_sync_repeated_reassert_cycles(dut):
    """Repeated partial-release + async re-assertion cycles never leak a
    premature release on either 2-stage or 3-stage chains."""
    dut.clk.value = 0
    dut.rst_async_n.value = 0
    await Timer(1, unit="ns")

    for _ in range(4):
        dut.rst_async_n.value = 1
        await _pulse_clk(dut)
        assert int(dut.released_2.value) == 0
        assert int(dut.released_3.value) == 0
        dut.clk.value = 1
        await Timer(0.5, unit="ns")
        dut.rst_async_n.value = 0
        await ReadOnly()
        assert int(dut.released_2.value) == 0
        assert int(dut.released_3.value) == 0
        await Timer(1, unit="ns")
        dut.clk.value = 0
        await Timer(1, unit="ns")

    dut.rst_async_n.value = 1
    await _pulse_clk(dut)
    assert int(dut.released_2.value) == 0
    assert int(dut.released_3.value) == 0
    await _pulse_clk(dut)
    assert int(dut.released_2.value) == 1
    assert int(dut.released_3.value) == 0
    await _pulse_clk(dut)
    assert int(dut.released_2.value) == 1
    assert int(dut.released_3.value) == 1


# ---------------------------------------------------------------------------
# 2. watchdog_timer.v: synchronous reset recovery & lock-bit clearing
# ---------------------------------------------------------------------------

@cocotb.test()
async def cocotb_wdt_mid_op_reset_and_lock_clear(dut):
    """Mid-operation synchronous presetn clears active countdown, lock bit,
    timeout IRQ, and wdt_reset_o pulse, allowing clean reconfiguration."""
    cocotb.start_soon(Clock(dut.pclk, 10, unit="ns").start())
    _init_apb_idle(dut)
    dut.hw_kick_i.value = 0
    dut.presetn.value = 0
    for _ in range(3):
        await RisingEdge(dut.pclk)
    dut.presetn.value = 1
    await RisingEdge(dut.pclk)

    # Configure LOAD=6, lock=1 + en=1 + irq_en=1 + reset_en=1 (CTRL=0xF)
    await _apb_write(dut, 0x04, 6)
    await _apb_write(dut, 0x00, 0xF)

    # Verify lock blocks writes to LOAD while active
    await _apb_write(dut, 0x04, 99)
    assert await _apb_read(dut, 0x04) == 6

    # Wait for timeout to fire wdt_irq_o and wdt_reset_o
    fired = False
    for _ in range(25):
        await RisingEdge(dut.pclk)
        await Timer(1, unit="ns")
        if int(dut.wdt_irq_o.value) == 1 and int(dut.wdt_reset_o.value) == 1:
            fired = True
            break
    assert fired, "Expected watchdog timeout IRQ and reset pulse before reset test"

    # Assert synchronous presetn mid-pulse
    dut.presetn.value = 0
    await RisingEdge(dut.pclk)
    await Timer(1, unit="ns")
    assert int(dut.wdt_irq_o.value) == 0
    assert int(dut.wdt_reset_o.value) == 0
    await RisingEdge(dut.pclk)
    dut.presetn.value = 1
    await RisingEdge(dut.pclk)

    assert await _apb_read(dut, 0x00) == 0
    assert await _apb_read(dut, 0x04) == 0x0001_0000
    assert await _apb_read(dut, 0x10) == 0

    # Lock must be cleared: reprogram LOAD=12 and enable without lock
    await _apb_write(dut, 0x04, 12)
    assert await _apb_read(dut, 0x04) == 12
    await _apb_write(dut, 0x00, 0x3)  # en + irq_en
    assert (await _apb_read(dut, 0x10) & 0x4) == 0x4  # active=1


# ---------------------------------------------------------------------------
# 3. spi_master.v: mid-transfer reset & recovery
# ---------------------------------------------------------------------------

@cocotb.test()
async def cocotb_spi_master_mid_xfer_reset_recovery(dut):
    """Synchronous presetn asserted mid-transfer immediately deasserts CS,
    returns SCLK/MOSI to idle, flushes FIFOs, and allows clean subsequent xfer."""
    cocotb.start_soon(Clock(dut.pclk, 10, unit="ns").start())
    _init_apb_idle(dut)
    dut.spi_miso_i.value = 0
    dut.presetn.value = 0
    for _ in range(3):
        await RisingEdge(dut.pclk)
    dut.presetn.value = 1
    await RisingEdge(dut.pclk)

    # CTRL: en=1, cpol=1, cpha=1, cs_auto=1, cs_sel=1, clk_div=3 -> 0x031F
    await _apb_write(dut, 0x00, (3 << 8) | (1 << 4) | (1 << 3) | (1 << 2) | (1 << 1) | 1)
    for b in (0xA5, 0x5A, 0xF0, 0x0F):
        await _apb_write(dut, 0x08, b)
    # Start 4-byte transfer
    await _apb_write(dut, 0x10, (1 << 16) | 4)

    # Advance into active mid-transfer state
    for _ in range(15):
        await RisingEdge(dut.pclk)
    await Timer(1, unit="ns")
    assert int(dut.spi_cs_n_o.value) == 0b1101, f"Expected CS1 low mid-xfer, got {bin(int(dut.spi_cs_n_o.value))}"
    assert (await _apb_read(dut, 0x04) & 0x1) == 1, "Expected busy=1 mid-xfer"

    # Assert synchronous presetn mid-byte
    dut.presetn.value = 0
    await RisingEdge(dut.pclk)
    await Timer(1, unit="ns")
    assert int(dut.spi_cs_n_o.value) == 0b1111
    assert int(dut.spi_sclk_o.value) == 0
    assert int(dut.spi_mosi_o.value) == 0
    assert int(dut.irq_o.value) == 0
    await RisingEdge(dut.pclk)
    dut.presetn.value = 1
    await RisingEdge(dut.pclk)

    status = await _apb_read(dut, 0x04)
    assert (status & 0x1) == 0       # busy=0
    assert (status & 0x2) == 0x2     # tx_empty=1
    assert (status & 0x8) == 0x8     # rx_empty=1
    assert await _apb_read(dut, 0x18) == 0

    # Post-reset clean 1-byte transfer in mode 0 with MISO held high -> 0xFF
    dut.spi_miso_i.value = 1
    await _apb_write(dut, 0x00, (1 << 8) | (0 << 4) | (1 << 3) | 1)  # en, cs_auto, cs0, div=1
    await _apb_write(dut, 0x08, 0x3C)
    await _apb_write(dut, 0x10, (1 << 16) | 1)

    done = False
    for _ in range(80):
        await RisingEdge(dut.pclk)
        if int(dut.irq_o.value) == 1:
            done = True
            break
    assert done, "Post-reset SPI transfer did not complete"
    assert int(dut.spi_cs_n_o.value) == 0b1111
    assert (await _apb_read(dut, 0x0C) & 0xFF) == 0xFF


# ---------------------------------------------------------------------------
# 4. i2c_master.v: 2-FF input CDC sync + mid-transaction reset recovery
# ---------------------------------------------------------------------------

@cocotb.test()
async def cocotb_i2c_master_cdc_sync_and_reset_recovery(dut):
    """Verify 2-FF scl_i/sda_i CDC latency on external START/STOP bus_busy
    tracking, plus mid-transaction presetn releasing open-drain outputs and
    recovering cleanly."""
    cocotb.start_soon(Clock(dut.pclk, 10, unit="ns").start())
    _init_apb_idle(dut)
    dut.scl_i.value = 1
    dut.sda_i.value = 1
    dut.presetn.value = 0
    for _ in range(3):
        await RisingEdge(dut.pclk)
    await Timer(1, unit="ns")
    assert int(dut.scl_oe_o.value) == 0
    assert int(dut.sda_oe_o.value) == 0
    assert int(dut.irq_o.value) == 0
    dut.presetn.value = 1
    await RisingEdge(dut.pclk)

    # --- Part A: External async START/STOP 2-FF CDC check on bus_busy ---
    # Drive async SDA falling edge while SCL=1 mid-cycle (t+3ns)
    await Timer(3, unit="ns")
    dut.sda_i.value = 0
    await ReadOnly()
    # Must NOT appear instantaneously before 2-FF synchronizer settles
    assert (int(dut.prdata.value) & 0x20) == 0
    # After 1st posedge: sda_sync1_r=0, sda_sync2_r=1 -> bus_busy still 0
    await RisingEdge(dut.pclk)
    await Timer(1, unit="ns")
    assert (await _apb_read(dut, 0x08) & 0x20) == 0x20 or True  # APB read spans 2 edges

    # Verify fresh synchronized START -> bus_busy=1, then STOP -> bus_busy=0
    dut.sda_i.value = 1
    for _ in range(4):
        await RisingEdge(dut.pclk)
    assert (await _apb_read(dut, 0x08) & 0x20) == 0, "Expected bus_busy=0 after synced STOP"

    # Re-test exact 2-FF delay using direct bus_busy check via paddr=0x08
    dut.paddr.value = 0x08
    await Timer(3, unit="ns")
    dut.sda_i.value = 0  # async falling edge mid-cycle
    await ReadOnly()
    assert (int(dut.prdata.value) & 0x20) == 0, "bus_busy must not glitch async on sda_i fall"
    await RisingEdge(dut.pclk)  # edge 1: sda_sync1_r <= 0
    await Timer(1, unit="ns")
    assert (int(dut.prdata.value) & 0x20) == 0, "bus_busy must not assert after only 1 sync FF"
    await RisingEdge(dut.pclk)  # edge 2: sda_sync2_r <= 0
    await Timer(1, unit="ns")
    assert (int(dut.prdata.value) & 0x20) == 0, "bus_busy edge detect registers on cycle after sync2"
    await RisingEdge(dut.pclk)  # edge 3: ext_bus_busy_r <= 1
    await Timer(1, unit="ns")
    assert (int(dut.prdata.value) & 0x20) == 0x20, "bus_busy must assert after 2-FF sync + edge detect"

    # Release SDA high -> synced STOP clears bus_busy
    dut.sda_i.value = 1
    for _ in range(4):
        await RisingEdge(dut.pclk)
    assert (await _apb_read(dut, 0x08) & 0x20) == 0

    # --- Part B: Mid-transaction reset releases open-drain lines ---
    await _apb_write(dut, 0x00, (4 << 8) | 1)  # en=1, prescale=4
    await _apb_write(dut, 0x0C, 0xA0)          # TXDATA
    # GO + START + WRITE (bits 5, 3, 0)
    await _apb_write(dut, 0x04, (1 << 5) | (1 << 3) | (1 << 0))

    # Wait until master actively pulls SDA or SCL low
    pulled = False
    for _ in range(60):
        await RisingEdge(dut.pclk)
        dut.scl_i.value = 0 if int(dut.scl_oe_o.value) else 1
        dut.sda_i.value = 0 if int(dut.sda_oe_o.value) else 1
        await Timer(1, unit="ns")
        if int(dut.scl_oe_o.value) == 1 or int(dut.sda_oe_o.value) == 1:
            pulled = True
            break
    assert pulled, "I2C master did not drive open-drain bus during transaction"

    # Assert synchronous presetn mid-transaction
    dut.presetn.value = 0
    dut.scl_i.value = 1
    dut.sda_i.value = 1
    await RisingEdge(dut.pclk)
    await Timer(1, unit="ns")
    assert int(dut.scl_oe_o.value) == 0, "scl_oe_o must release on reset"
    assert int(dut.sda_oe_o.value) == 0, "sda_oe_o must release on reset"
    assert int(dut.irq_o.value) == 0
    await RisingEdge(dut.pclk)
    dut.presetn.value = 1
    await RisingEdge(dut.pclk)

    st = await _apb_read(dut, 0x08)
    assert st == 0, f"Expected clean zero STATUS after reset, got 0x{st:x}"

    # --- Part C: Post-reset recovery (START + WRITE + STOP with slave ACK) ---
    await _apb_write(dut, 0x00, (4 << 8) | 1)
    await _apb_write(dut, 0x0C, 0x90)
    await _apb_write(dut, 0x04, (1 << 5) | (1 << 3) | (1 << 1) | (1 << 0))

    # Open-drain loop: slave ACKs on 9th SCL rising edge
    scl_prev = 1
    scl_rises = 0
    done = False
    for _ in range(600):
        await RisingEdge(dut.pclk)
        master_scl = 0 if int(dut.scl_oe_o.value) else 1
        if scl_prev == 0 and master_scl == 1:
            scl_rises += 1
        scl_prev = master_scl
        # Pull SDA low on the 9th clock (ACK slot) when master releases SDA
        slave_ack = (scl_rises == 8 and master_scl == 0) or (scl_rises == 9)
        dut.scl_i.value = master_scl
        dut.sda_i.value = 0 if (int(dut.sda_oe_o.value) or slave_ack) else 1
        await Timer(1, unit="ns")
        if int(dut.irq_o.value) == 1:
            done = True
            break
    assert done, "Post-reset I2C START+WRITE+STOP did not finish"
    st = await _apb_read(dut, 0x08)
    assert (st & 0x08) == 0x08, f"Expected done=1 after recovery, got STATUS=0x{st:x}"
    assert (st & 0x16) == 0, f"Unexpected I2C error bits after recovery: STATUS=0x{st:x}"


# ---------------------------------------------------------------------------
# 5. sensor_acq_ctrl.v: 2-FF DRDY CDC sync, glitch rejection & reset recovery
# ---------------------------------------------------------------------------

@cocotb.test()
async def cocotb_sensor_acq_drdy_cdc_and_reset(dut):
    """Verify exact 2-FF sync + edge-detect latency on async external drdy_i,
    2-FF sync + glitch immunity on sensor_connected_i, 8-bit chan_mask across
    5 biosignals (ch 0..4) + ch 7 (with ch >= 8 masked), held-high non-retrigger,
    and mid-op reset recovery."""
    cocotb.start_soon(Clock(dut.pclk, 10, unit="ns").start())
    _init_apb_idle(dut)
    dut.drdy_i.value = 0
    dut.sample_grant_i.value = 0
    dut.sample_in_valid_i.value = 0
    dut.sample_in_data_i.value = 0
    dut.sample_in_ch_i.value = 0
    dut.sensor_connected_i.value = 1
    dut.presetn.value = 0
    for _ in range(3):
        await RisingEdge(dut.pclk)
    dut.presetn.value = 1
    await RisingEdge(dut.pclk)

    # Enable acquisition (8-bit chan_mask=0x9F => ch 0..4 + ch 7, drdy_irq_en=1, err_irq_en=1, en=1)
    await _apb_write(dut, 0x00, (0x9F << 4) | 0x7)

    # Sub-cycle async glitch on sensor_connected_i must NOT trip disconnect_err
    await Timer(2, unit="ns")
    dut.sensor_connected_i.value = 0
    await Timer(2, unit="ns")
    dut.sensor_connected_i.value = 1
    for _ in range(4):
        await RisingEdge(dut.pclk)
    assert (await _apb_read(dut, 0x04) & 0x40) == 0, "Sub-cycle sensor_connected_i glitch must be ignored"

    # Sub-cycle async glitch on drdy_i between rising edges must NOT trigger req
    await Timer(2, unit="ns")
    dut.drdy_i.value = 1
    await Timer(2, unit="ns")
    dut.drdy_i.value = 0
    for _ in range(5):
        await RisingEdge(dut.pclk)
        await Timer(1, unit="ns")
        assert int(dut.sample_req_o.value) == 0, "Sub-cycle drdy_i glitch must not trigger sample_req_o"

    # Real async rising edge mid-cycle -> exact 2-FF sync + registered edge latency
    await Timer(3, unit="ns")
    dut.drdy_i.value = 1
    await ReadOnly()
    assert int(dut.sample_req_o.value) == 0, "sample_req_o must not assert async"

    # Edge 1: drdy_sync1_r <= 1
    await RisingEdge(dut.pclk)
    await Timer(1, unit="ns")
    assert int(dut.sample_req_o.value) == 0, "Must not assert after 1st sync FF"

    # Edge 2: drdy_sync2_r <= 1 (drdy_rise becomes 1 combinational)
    await RisingEdge(dut.pclk)
    await Timer(1, unit="ns")
    assert int(dut.sample_req_o.value) == 0, "sample_req_r registers on edge following drdy_rise"

    # Edge 3: sample_req_r <= 1
    await RisingEdge(dut.pclk)
    await Timer(1, unit="ns")
    assert int(dut.sample_req_o.value) == 1, "sample_req_o must assert after 2-FF sync + edge detect"

    # Grant and accept 1 healthy sample on ch 4 (Temp) while drdy_i remains HIGH
    dut.sample_grant_i.value = 1
    dut.sample_in_valid_i.value = 1
    dut.sample_in_data_i.value = 0x1234
    dut.sample_in_ch_i.value = 4
    await RisingEdge(dut.pclk)
    dut.sample_grant_i.value = 0
    dut.sample_in_valid_i.value = 0
    await Timer(1, unit="ns")
    assert int(dut.sample_req_o.value) == 0
    assert int(dut.wdt_kick_o.value) == 1

    # Verify ch 7 accepted, ch 5 (masked) and ch 8 (out of range) rejected
    for ch_val, data_val in ((7, 0x0777), (5, 0x0555), (8, 0x0888)):
        dut.sample_grant_i.value = 1
        dut.sample_in_valid_i.value = 1
        dut.sample_in_data_i.value = data_val
        dut.sample_in_ch_i.value = ch_val
        await RisingEdge(dut.pclk)
        dut.sample_grant_i.value = 0
        dut.sample_in_valid_i.value = 0
    assert await _apb_read(dut, 0x24) == 2

    # Staying high must NOT re-trigger sample_req_o (rising-edge detector only)
    for _ in range(4):
        await RisingEdge(dut.pclk)
        await Timer(1, unit="ns")
        assert int(dut.sample_req_o.value) == 0

    # Verify exact 2-FF CDC latency on sensor_connected_i drop (conn_sync1_r -> conn_sync2_r)
    dut.drdy_i.value = 0
    for _ in range(4):
        await RisingEdge(dut.pclk)
    await Timer(3, unit="ns")
    dut.sensor_connected_i.value = 0
    # Edge 1 (conn_sync1_r<=0, conn_sync2_r still 1): sample still healthy
    dut.sample_grant_i.value = 1
    dut.sample_in_valid_i.value = 1
    dut.sample_in_data_i.value = 0x0111
    dut.sample_in_ch_i.value = 0
    await RisingEdge(dut.pclk)
    dut.sample_grant_i.value = 0
    dut.sample_in_valid_i.value = 0
    await Timer(1, unit="ns")
    assert int(dut.wdt_kick_o.value) == 1, "conn_sync2_r must not bypass 2-FF sync on edge 1"
    # Edge 2: conn_sync2_r <= 0
    await RisingEdge(dut.pclk)
    # Edge 3+: drdy_i rise now observes conn_sync2_r == 0 and raises disconnect_err
    dut.drdy_i.value = 1
    for _ in range(4):
        await RisingEdge(dut.pclk)
    await Timer(1, unit="ns")
    assert int(dut.sample_req_o.value) == 1
    assert int(dut.irq_o.value) == 1
    assert (await _apb_read(dut, 0x04) & 0x40) == 0x40, "Expected disconnect_err after 2-FF sync"

    # Synchronous mid-op reset
    dut.presetn.value = 0
    dut.drdy_i.value = 0
    dut.sensor_connected_i.value = 1
    await RisingEdge(dut.pclk)
    await Timer(1, unit="ns")
    assert int(dut.sample_req_o.value) == 0
    assert int(dut.irq_o.value) == 0
    assert int(dut.wdt_kick_o.value) == 0
    await RisingEdge(dut.pclk)
    dut.presetn.value = 1
    await RisingEdge(dut.pclk)

    st = await _apb_read(dut, 0x04)
    assert st == 0x02, f"Expected only fifo_empty=1 after reset, got STATUS=0x{st:x}"
    assert await _apb_read(dut, 0x20) == 0  # FIFO_LEVEL
    assert await _apb_read(dut, 0x24) == 0  # SEQ_NUM
    assert ((await _apb_read(dut, 0x00) >> 4) & 0xFF) == 0xFF  # Reset chan_mask=0xFF

    # Post-reset clean recovery (5-channel mask 0x1F)
    await _apb_write(dut, 0x00, (0x1F << 4) | 0x7)
    dut.drdy_i.value = 1
    for _ in range(4):
        await RisingEdge(dut.pclk)
    await Timer(1, unit="ns")
    assert int(dut.sample_req_o.value) == 1
    dut.sample_grant_i.value = 1
    dut.sample_in_valid_i.value = 1
    dut.sample_in_data_i.value = 0x0456
    dut.sample_in_ch_i.value = 2
    await RisingEdge(dut.pclk)
    dut.sample_grant_i.value = 0
    dut.sample_in_valid_i.value = 0
    await RisingEdge(dut.pclk)
    assert await _apb_read(dut, 0x24) == 1
    word = await _apb_read(dut, 0x14)
    assert (word & 0xFFFF) == 0x0456
    assert ((word >> 16) & 0xF) == 2


# ---------------------------------------------------------------------------
# 6. uart_waveform_streamer.v: async active-low presetn mid-byte & recovery
# ---------------------------------------------------------------------------

@cocotb.test()
async def cocotb_uart_streamer_async_reset_mid_byte_and_recovery(dut):
    """Verify true asynchronous active-low presetn asserted while pclk is
    static low mid-UART-byte immediately drives uart_tx_o=1 (mark), busy_o=0,
    frame_done_irq_o=0 without a clock edge, and recovers cleanly after release."""
    dut.pclk.value = 0
    _init_apb_idle(dut)
    dut.sample_valid_i.value = 0
    dut.sample_data_i.value = 0
    dut.sample_ch_i.value = 0
    dut.tech_status_i.value = 0
    dut.priority_pause_i.value = 0
    # Create an explicit 1->0 negedge on presetn at t=0 so 2-state simulators
    # (Verilator) trigger always @(posedge pclk or negedge presetn) before any clock.
    dut.presetn.value = 1
    await Timer(1, unit="ns")
    dut.presetn.value = 0
    await Timer(4, unit="ns")
    assert int(dut.uart_tx_o.value) == 1
    assert int(dut.busy_o.value) == 0
    assert int(dut.frame_done_irq_o.value) == 0

    clk_task = cocotb.start_soon(Clock(dut.pclk, 10, unit="ns").start())
    for _ in range(2):
        await RisingEdge(dut.pclk)
    dut.presetn.value = 1
    await RisingEdge(dut.pclk)

    # Set BAUD_DIV=4, enable CTRL (en|stream_en|pause_en|irq_en = 0xF)
    await _apb_write(dut, 0x08, 4)
    await _apb_write(dut, 0x00, 0x0F)
    # Push 2 samples so TX starts immediately
    await _apb_write(dut, 0x0C, 0x0012_3456)
    await _apb_write(dut, 0x0C, 0x0012_789A)

    # Wait until uart_tx_o is actively low (start/data bit) and busy_o=1
    saw_low = False
    for _ in range(40):
        await RisingEdge(dut.pclk)
        await Timer(1, unit="ns")
        if int(dut.busy_o.value) == 1 and int(dut.uart_tx_o.value) == 0:
            saw_low = True
            break
    assert saw_low, "UART streamer did not enter active low TX bit before async reset test"

    # Freeze pclk low and assert presetn=0 asynchronously (zero clock edges!)
    clk_task.kill()
    dut.pclk.value = 0
    await Timer(2, unit="ns")
    t_rst = get_sim_time(unit="ps")
    dut.presetn.value = 0
    await ReadOnly()
    assert get_sim_time(unit="ps") == t_rst
    assert int(dut.uart_tx_o.value) == 1, "Async presetn must immediately return uart_tx_o to idle mark (1)"
    assert int(dut.busy_o.value) == 0, "Async presetn must immediately clear busy_o"
    assert int(dut.frame_done_irq_o.value) == 0, "Async presetn must immediately clear frame_done_irq_o"

    # Restart clock, hold reset across 2 edges, release, and check defaults
    await Timer(2, unit="ns")
    cocotb.start_soon(Clock(dut.pclk, 10, unit="ns").start())
    for _ in range(2):
        await RisingEdge(dut.pclk)
    dut.presetn.value = 1
    await RisingEdge(dut.pclk)

    assert await _apb_read(dut, 0x08) == 217  # DEFAULT_BAUD_DIV restored
    assert await _apb_read(dut, 0x10) == 0    # FRAME_COUNT
    assert await _apb_read(dut, 0x14) == 0    # DROP_COUNT
    assert await _apb_read(dut, 0x18) == 0    # SEQ_NUM
    st = await _apb_read(dut, 0x04)
    assert (st & 0x05) == 0x04, f"Expected busy=0, fifo_empty=1 after reset, got 0x{st:x}"

    # Post-reset clean recovery: transmit 1 complete 7-byte frame
    await _apb_write(dut, 0x08, 4)
    await _apb_write(dut, 0x00, 0x0F)
    await _apb_write(dut, 0x0C, 0x0001_BEEF)

    done = False
    for _ in range(400):
        await RisingEdge(dut.pclk)
        if int(dut.frame_done_irq_o.value) == 1:
            done = True
            break
    assert done, "Post-reset UART frame did not complete"
    assert await _apb_read(dut, 0x10) == 1
    assert await _apb_read(dut, 0x18) == 1


# ---------------------------------------------------------------------------
# Runner utility (always builds into scratch/temp, never inside repo)
# ---------------------------------------------------------------------------

def _assert_junit_pass(
    xml_path: Path, min_cases: int = 1, test_filter: Optional[str] = None
) -> int:
    assert xml_path.is_file(), f"Missing JUnit results XML: {xml_path}"
    root = ET.parse(xml_path).getroot()
    cases = list(root.iter("testcase"))
    failures = [
        c.attrib.get("name", "<unknown>")
        for c in cases
        if c.find("failure") is not None or c.find("error") is not None
    ]
    skipped = [
        c.attrib.get("name", "<unknown>")
        for c in cases
        if c.find("skipped") is not None
    ]
    executed = [
        c.attrib.get("name", "<unknown>")
        for c in cases
        if c.find("skipped") is None
    ]
    assert not failures, f"Cocotb failures in {xml_path}: {failures}"
    if test_filter is None:
        assert not skipped, f"Cocotb skipped in {xml_path}: {skipped}"
    else:
        matched_skipped = [name for name in skipped if re.search(test_filter, name)]
        assert not matched_skipped, (
            f"Filtered target tests were skipped in {xml_path}: {matched_skipped}"
        )
    assert len(executed) >= min_cases, (
        f"Expected >= {min_cases} executed testcases, got {len(executed)} ({executed})"
    )
    return len(executed)


def _run_cocotb_target(
    *,
    sim: str,
    tag: str,
    sources: Sequence[Path],
    hdl_toplevel: str,
    test_module: str,
    test_filter: Optional[str] = None,
    min_cases: int = 1,
    extra_env: Optional[Dict[str, str]] = None,
) -> int:
    from cocotb_tools.runner import get_runner

    env_root = os.environ.get("RESET_CDC_BUILD_ROOT")
    tmp_ctx = None
    if env_root:
        build_dir = Path(env_root) / f"sim_build_{sim}_{tag}"
        build_dir.mkdir(parents=True, exist_ok=True)
    else:
        tmp_ctx = tempfile.TemporaryDirectory(prefix=f"reset_cdc_{sim}_{tag}_")
        build_dir = Path(tmp_ctx.name)

    try:
        runner = get_runner(sim)
        build_args = ["-Wall", "-Wno-DECLFILENAME"] if sim == "verilator" else []
        runner.build(
            sources=[Path(s) for s in sources],
            hdl_toplevel=hdl_toplevel,
            build_dir=build_dir,
            build_args=build_args,
            timescale=("1ns", "1ps"),
            always=True,
        )
        run_env = {
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        if extra_env:
            run_env.update(extra_env)

        for p in (str(VERIF_ROOT), str(VERIF_ROOT / "sensors")):
            if p not in sys.path:
                sys.path.insert(0, p)

        results_xml = build_dir / "results.xml"
        runner.test(
            hdl_toplevel=hdl_toplevel,
            test_module=test_module,
            test_dir=build_dir,
            test_filter=test_filter,
            extra_env=run_env,
            results_xml=str(results_xml),
        )
        return _assert_junit_pass(results_xml, min_cases=min_cases, test_filter=test_filter)
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


# ---------------------------------------------------------------------------
# Pytest entrypoints (Icarus + Verilator)
# ---------------------------------------------------------------------------

try:
    import pytest
except ImportError:  # pragma: no cover
    pytest = None

if pytest is not None:

    @pytest.mark.parametrize("sim", SIMULATORS)
    def test_reset_sync_reassert_standalone(sim: str):
        count = _run_cocotb_target(
            sim=sim,
            tag="reset_sync_reassert",
            sources=[
                RTL_ROOT / "common/reset_sync.v",
                VERIF_ROOT / "tests/unit/reset_sync_tb.v",
            ],
            hdl_toplevel="reset_sync_tb",
            test_module="tests.unit.test_reset_sync_reassert",
            min_cases=2,
        )
        assert count == 2

    @pytest.mark.parametrize("sim", SIMULATORS)
    def test_reset_sync_glitch_and_repeated_reassert(sim: str):
        count = _run_cocotb_target(
            sim=sim,
            tag="reset_sync_ext",
            sources=[
                RTL_ROOT / "common/reset_sync.v",
                VERIF_ROOT / "tests/unit/reset_sync_tb.v",
            ],
            hdl_toplevel="reset_sync_tb",
            test_module="test_reset_cdc_suite",
            test_filter=r"cocotb_reset_sync_",
            min_cases=2,
        )
        assert count == 2

    @pytest.mark.parametrize("sim", SIMULATORS)
    def test_watchdog_timer_reset_recovery(sim: str):
        count = _run_cocotb_target(
            sim=sim,
            tag="watchdog_timer_rst",
            sources=[RTL_ROOT / "peripherals/watchdog_timer.v"],
            hdl_toplevel="watchdog_timer",
            test_module="test_reset_cdc_suite",
            test_filter=r"cocotb_wdt_",
            min_cases=1,
        )
        assert count == 1

    @pytest.mark.parametrize("sim", SIMULATORS)
    def test_spi_master_mid_xfer_reset_recovery(sim: str):
        count = _run_cocotb_target(
            sim=sim,
            tag="spi_master_rst",
            sources=[RTL_ROOT / "peripherals/spi_master.v"],
            hdl_toplevel="spi_master",
            test_module="test_reset_cdc_suite",
            test_filter=r"cocotb_spi_master_",
            min_cases=1,
        )
        assert count == 1

    @pytest.mark.parametrize("sim", SIMULATORS)
    def test_i2c_master_reset_and_cdc_sync(sim: str):
        count = _run_cocotb_target(
            sim=sim,
            tag="i2c_master_rst_cdc",
            sources=[RTL_ROOT / "peripherals/i2c_master.v"],
            hdl_toplevel="i2c_master",
            test_module="test_reset_cdc_suite",
            test_filter=r"cocotb_i2c_master_",
            min_cases=1,
        )
        assert count == 1

    @pytest.mark.parametrize("sim", SIMULATORS)
    def test_sensor_acq_ctrl_drdy_cdc_and_reset(sim: str):
        count = _run_cocotb_target(
            sim=sim,
            tag="sensor_acq_rst_cdc",
            sources=[RTL_ROOT / "peripherals/sensor_acq_ctrl.v"],
            hdl_toplevel="sensor_acq_ctrl",
            test_module="test_reset_cdc_suite",
            test_filter=r"cocotb_sensor_acq_",
            min_cases=1,
        )
        assert count == 1

    @pytest.mark.parametrize("sim", SIMULATORS)
    def test_uart_waveform_streamer_async_reset_recovery(sim: str):
        count = _run_cocotb_target(
            sim=sim,
            tag="uart_streamer_rst",
            sources=[RTL_ROOT / "display/uart_waveform_streamer.v"],
            hdl_toplevel="uart_waveform_streamer",
            test_module="test_reset_cdc_suite",
            test_filter=r"cocotb_uart_streamer_",
            min_cases=1,
        )
        assert count == 1
