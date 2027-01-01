"""Cocotb verification suite for rtl/peripherals/spi_master.v."""

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, ReadOnly, Timer

ADDR_CTRL = 0x00
ADDR_STATUS = 0x04
ADDR_TXDATA = 0x08
ADDR_RXDATA = 0x0C
ADDR_XFER_LEN = 0x10
ADDR_CS_CTRL = 0x14
ADDR_FIFO_LEVEL = 0x18

CTRL_EN = 1 << 0
CTRL_CPOL = 1 << 1
CTRL_CPHA = 1 << 2
CTRL_CS_AUTO = 1 << 3

STAT_BUSY = 1 << 0
STAT_TX_EMPTY = 1 << 1
STAT_TX_FULL = 1 << 2
STAT_RX_EMPTY = 1 << 3
STAT_RX_FULL = 1 << 4
STAT_DONE_IRQ = 1 << 5
STAT_TIMEOUT_ERR = 1 << 6

XFER_START = 1 << 16


async def reset_dut(dut, cycles=4):
    dut.presetn.value = 0
    dut.psel.value = 0
    dut.penable.value = 0
    dut.pwrite.value = 0
    dut.paddr.value = 0
    dut.pwdata.value = 0
    dut.spi_miso_i.value = 0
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


class SpiSlaveBfm:
    """Bit-accurate full-duplex SPI slave BFM supporting all 4 CPOL/CPHA modes."""

    def __init__(self, dut, cpol=0, cpha=0, cs_idx=0, tx_bytes=None):
        self.dut = dut
        self.cpol = cpol
        self.cpha = cpha
        self.cs_idx = cs_idx
        self.tx_queue = list(tx_bytes or [])
        self.rx_bytes = []
        self.cs_assert_count = 0
        self.sclk_half_periods = []
        self._stop = False
        self._task = None

    def start(self):
        self._stop = False
        self._task = cocotb.start_soon(self._run())

    def stop(self):
        self._stop = True
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _run(self):
        prev_cs_low = False
        prev_sclk = self.cpol
        edge_cycle = None
        cycle = 0

        tx_idx = 0
        tx_byte = self.tx_queue[0] if self.tx_queue else 0xFF
        tx_bit = 7
        rx_byte = 0
        rx_bit = 7

        while not self._stop:
            await RisingEdge(self.dut.pclk)
            cycle += 1
            cs_n = int(self.dut.spi_cs_n_o.value)
            cs_low = ((cs_n >> self.cs_idx) & 1) == 0
            sclk = int(self.dut.spi_sclk_o.value)
            mosi = int(self.dut.spi_mosi_o.value)

            if cs_low and not prev_cs_low:
                self.cs_assert_count += 1
                tx_idx = 0
                tx_byte = self.tx_queue[0] if self.tx_queue else 0xFF
                tx_bit = 7
                rx_byte = 0
                rx_bit = 7
                edge_cycle = None
                if self.cpha == 0:
                    self.dut.spi_miso_i.value = (tx_byte >> 7) & 1

            if cs_low and (sclk != prev_sclk):
                if edge_cycle is not None:
                    self.sclk_half_periods.append(cycle - edge_cycle)
                edge_cycle = cycle

                leading = (sclk != self.cpol)
                sample_edge = (leading and self.cpha == 0) or ((not leading) and self.cpha == 1)
                drive_edge = ((not leading) and self.cpha == 0) or (leading and self.cpha == 1)

                if drive_edge:
                    if self.cpha == 1:
                        # Drive current bit on leading edge
                        self.dut.spi_miso_i.value = (tx_byte >> tx_bit) & 1
                        if tx_bit == 0:
                            tx_bit = 7
                            tx_idx += 1
                            tx_byte = self.tx_queue[tx_idx] if tx_idx < len(self.tx_queue) else 0xFF
                        else:
                            tx_bit -= 1
                    else:
                        # CPHA=0: advance to next bit on trailing edge
                        if tx_bit == 0:
                            tx_bit = 7
                            tx_idx += 1
                            tx_byte = self.tx_queue[tx_idx] if tx_idx < len(self.tx_queue) else 0xFF
                        else:
                            tx_bit -= 1
                        self.dut.spi_miso_i.value = (tx_byte >> tx_bit) & 1

                if sample_edge:
                    rx_byte = ((rx_byte << 1) | (mosi & 1)) & 0xFF
                    if rx_bit == 0:
                        self.rx_bytes.append(rx_byte)
                        rx_byte = 0
                        rx_bit = 7
                    else:
                        rx_bit -= 1

            if (not cs_low) and prev_cs_low:
                edge_cycle = None

            prev_cs_low = cs_low
            prev_sclk = sclk


def make_ctrl(en=1, cpol=0, cpha=0, cs_auto=1, cs_sel=0, clk_div=2):
    return (
        (en & 1)
        | ((cpol & 1) << 1)
        | ((cpha & 1) << 2)
        | ((cs_auto & 1) << 3)
        | ((cs_sel & 0xF) << 4)
        | ((clk_div & 0xFF) << 8)
    )


async def wait_not_busy(dut, max_polls=500):
    for _ in range(max_polls):
        st = await apb_read(dut, ADDR_STATUS)
        if (st & STAT_BUSY) == 0:
            return st
    raise AssertionError("SPI master remained busy beyond poll limit")


@cocotb.test()
async def test_all_four_spi_modes(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    tx_data = [0xA5, 0x5A, 0x3C, 0xF0]
    slave_data = [0x12, 0x34, 0x56, 0x78]

    for cpol in (0, 1):
        for cpha in (0, 1):
            await apb_write(dut, ADDR_CTRL, make_ctrl(en=1, cpol=cpol, cpha=cpha, cs_auto=1, cs_sel=0, clk_div=2))
            await RisingEdge(dut.pclk)
            assert int(dut.spi_sclk_o.value) == cpol, f"Idle SCLK mismatch for CPOL={cpol}"

            bfm = SpiSlaveBfm(dut, cpol=cpol, cpha=cpha, cs_idx=0, tx_bytes=slave_data)
            bfm.start()

            for b in tx_data:
                await apb_write(dut, ADDR_TXDATA, b)
            await apb_write(dut, ADDR_XFER_LEN, len(tx_data) | XFER_START)

            st = await wait_not_busy(dut)
            assert st & STAT_DONE_IRQ, f"Mode ({cpol},{cpha}): done_irq not set"
            assert int(dut.irq_o.value) == 1
            assert bfm.cs_assert_count == 1, f"Mode ({cpol},{cpha}): CS glitched ({bfm.cs_assert_count})"
            assert bfm.rx_bytes == tx_data, f"Mode ({cpol},{cpha}): MOSI mismatch {bfm.rx_bytes} != {tx_data}"

            rx_got = [await apb_read(dut, ADDR_RXDATA) & 0xFF for _ in range(len(tx_data))]
            assert rx_got == slave_data, f"Mode ({cpol},{cpha}): MISO mismatch {rx_got} != {slave_data}"

            # Clear done_irq W1C
            await apb_write(dut, ADDR_STATUS, STAT_DONE_IRQ)
            assert int(dut.irq_o.value) == 0
            bfm.stop()


@cocotb.test()
async def test_multibyte_continuous_cs_and_cs_sel(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    tx_data = [0x11, 0x22, 0x33, 0x44, 0x55, 0x66]
    slave_data = [0xFE, 0xDC, 0xBA, 0x98, 0x76, 0x54]

    for cs_sel in range(4):
        await apb_write(dut, ADDR_CTRL, make_ctrl(en=1, cpol=0, cpha=0, cs_auto=1, cs_sel=cs_sel, clk_div=1))
        bfm = SpiSlaveBfm(dut, cpol=0, cpha=0, cs_idx=cs_sel, tx_bytes=slave_data)
        bfm.start()

        for b in tx_data:
            await apb_write(dut, ADDR_TXDATA, b)
        await apb_write(dut, ADDR_XFER_LEN, len(tx_data) | XFER_START)

        # Verify only selected CS is low during active transfer
        await RisingEdge(dut.pclk)
        await RisingEdge(dut.pclk)
        cs_val = int(dut.spi_cs_n_o.value)
        expected_cs = (~(1 << cs_sel)) & 0xF
        assert cs_val == expected_cs, f"cs_sel={cs_sel}: expected 0x{expected_cs:X}, got 0x{cs_val:X}"

        await wait_not_busy(dut)
        assert int(dut.spi_cs_n_o.value) == 0xF, "CS did not deassert after transfer"
        assert bfm.cs_assert_count == 1, f"CS pulsed multiple times ({bfm.cs_assert_count})"
        assert bfm.rx_bytes == tx_data
        rx_got = [await apb_read(dut, ADDR_RXDATA) & 0xFF for _ in range(len(tx_data))]
        assert rx_got == slave_data
        await apb_write(dut, ADDR_STATUS, STAT_DONE_IRQ)
        bfm.stop()


@cocotb.test()
async def test_manual_cs_control(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    await apb_write(dut, ADDR_CTRL, make_ctrl(en=1, cpol=0, cpha=0, cs_auto=0, cs_sel=0, clk_div=1))
    await apb_write(dut, ADDR_CS_CTRL, 0b1011)  # Manually assert CS2 low
    await RisingEdge(dut.pclk)
    assert int(dut.spi_cs_n_o.value) == 0b1011

    bfm = SpiSlaveBfm(dut, cpol=0, cpha=0, cs_idx=2, tx_bytes=[0xAA, 0x55])
    bfm.start()

    await apb_write(dut, ADDR_TXDATA, 0xC3)
    await apb_write(dut, ADDR_TXDATA, 0x3C)
    await apb_write(dut, ADDR_XFER_LEN, 2 | XFER_START)
    await wait_not_busy(dut)

    # CS2 must remain manually asserted even after transfer finishes
    assert int(dut.spi_cs_n_o.value) == 0b1011
    assert bfm.rx_bytes == [0xC3, 0x3C]
    assert [await apb_read(dut, ADDR_RXDATA), await apb_read(dut, ADDR_RXDATA)] == [0xAA, 0x55]

    await apb_write(dut, ADDR_CS_CTRL, 0b1111)
    await RisingEdge(dut.pclk)
    assert int(dut.spi_cs_n_o.value) == 0b1111
    bfm.stop()


@cocotb.test()
async def test_fifo_fill_drain_and_streaming(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    await apb_write(dut, ADDR_CTRL, make_ctrl(en=1, cpol=0, cpha=1, cs_auto=1, cs_sel=0, clk_div=2))

    # Fill TX FIFO to capacity (8 bytes)
    tx_all = [0x10 + i for i in range(10)]
    slave_all = [0xA0 + i for i in range(10)]
    for i in range(8):
        await apb_write(dut, ADDR_TXDATA, tx_all[i])

    st = await apb_read(dut, ADDR_STATUS)
    assert st & STAT_TX_FULL
    assert (st & STAT_TX_EMPTY) == 0
    lvl = await apb_read(dut, ADDR_FIFO_LEVEL)
    assert (lvl & 0xFF) == 8
    assert ((lvl >> 8) & 0xFF) == 0

    # 9th push while full must be ignored cleanly
    await apb_write(dut, ADDR_TXDATA, 0xFF)
    assert (await apb_read(dut, ADDR_FIFO_LEVEL) & 0xFF) == 8

    bfm = SpiSlaveBfm(dut, cpol=0, cpha=1, cs_idx=0, tx_bytes=slave_all)
    bfm.start()

    # Start 10-byte streaming transfer, push remaining 2 bytes and drain RX on the fly
    await apb_write(dut, ADDR_XFER_LEN, 10 | XFER_START)
    pushed = 8
    rx_got = []
    for _ in range(800):
        lvl = await apb_read(dut, ADDR_FIFO_LEVEL)
        tx_cnt = lvl & 0xFF
        rx_cnt = (lvl >> 8) & 0xFF
        if pushed < 10 and tx_cnt < 8:
            await apb_write(dut, ADDR_TXDATA, tx_all[pushed])
            pushed += 1
        if rx_cnt > 0:
            rx_got.append(await apb_read(dut, ADDR_RXDATA) & 0xFF)
        st = await apb_read(dut, ADDR_STATUS)
        if (st & STAT_BUSY) == 0 and len(rx_got) == 10:
            break

    assert pushed == 10
    assert bfm.rx_bytes == tx_all
    assert rx_got == slave_all
    assert bfm.cs_assert_count == 1
    assert await apb_read(dut, ADDR_FIFO_LEVEL) == 0
    bfm.stop()


@cocotb.test()
async def test_clk_div_timing(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    for clk_div in (1, 5):
        await apb_write(dut, ADDR_CTRL, make_ctrl(en=1, cpol=0, cpha=0, cs_auto=1, cs_sel=0, clk_div=clk_div))
        bfm = SpiSlaveBfm(dut, cpol=0, cpha=0, cs_idx=0, tx_bytes=[0x55])
        bfm.start()

        await apb_write(dut, ADDR_TXDATA, 0xAA)
        await apb_write(dut, ADDR_XFER_LEN, 1 | XFER_START)
        await wait_not_busy(dut)
        _ = await apb_read(dut, ADDR_RXDATA)
        await apb_write(dut, ADDR_STATUS, STAT_DONE_IRQ)

        expected_hp = clk_div + 1
        assert len(bfm.sclk_half_periods) == 15, f"Expected 15 half-periods in 1 byte, got {len(bfm.sclk_half_periods)}"
        assert all(hp == expected_hp for hp in bfm.sclk_half_periods), (
            f"clk_div={clk_div}: expected half-period {expected_hp}, got {bfm.sclk_half_periods}"
        )
        bfm.stop()


@cocotb.test()
async def test_stall_timeout_mid_reset_and_pslverr(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    # Unmapped APB pslverr check
    assert await apb_read(dut, 0xFC, expect_err=True) == 0
    await apb_write(dut, 0xFC, 0x1234, expect_err=True)

    # Start 2-byte transfer with only 1 byte queued -> triggers STALL_TIMEOUT_CYCLES
    await apb_write(dut, ADDR_CTRL, make_ctrl(en=1, cpol=0, cpha=0, cs_auto=1, cs_sel=0, clk_div=1))
    await apb_write(dut, ADDR_TXDATA, 0x99)
    await apb_write(dut, ADDR_XFER_LEN, 2 | XFER_START)

    st = await wait_not_busy(dut, max_polls=2000)
    assert st & STAT_TIMEOUT_ERR, "Expected timeout_err when TX FIFO starves"
    assert int(dut.irq_o.value) == 1
    assert int(dut.spi_cs_n_o.value) == 0xF, "CS must release cleanly on timeout abort"

    await apb_write(dut, ADDR_STATUS, STAT_TIMEOUT_ERR)
    assert int(dut.irq_o.value) == 0

    # Mid-transfer reset recovery
    await apb_write(dut, ADDR_TXDATA, 0xAB)
    await apb_write(dut, ADDR_TXDATA, 0xCD)
    await apb_write(dut, ADDR_XFER_LEN, 2 | XFER_START)
    for _ in range(5):
        await RisingEdge(dut.pclk)
    assert (await apb_read(dut, ADDR_STATUS) & STAT_BUSY) != 0

    await reset_dut(dut, cycles=3)
    assert (await apb_read(dut, ADDR_STATUS) & STAT_BUSY) == 0
    assert int(dut.spi_cs_n_o.value) == 0xF
    assert await apb_read(dut, ADDR_FIFO_LEVEL) == 0
