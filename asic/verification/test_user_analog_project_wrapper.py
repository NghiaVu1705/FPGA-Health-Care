# SPDX-FileCopyrightText: 2026 HealthCare_System Contributors
# SPDX-License-Identifier: Apache-2.0
"""Cocotb verification testbench for pure structural user_analog_project_wrapper.v.

Verifies Caravan Wishbone non-hang mode (`ACK_ON_ERR=1`) strictly using ONLY
official Caravan master signals (`wbs_ack_o`, `wbs_dat_o`, `user_irq` — NEVER
exiting transactions on `la_data_out`), zero-contention `mprj_io[0..6]` boot
pinmux, `asic_la_tie_bank` tie-low on `la_data_out[127:32]`, OpenRAM 2 KiB
adapter, and back-to-back SAR ADC re-arm with sticky-EOC analog stub.
"""
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ReadOnly, RisingEdge

BASE_BOOT   = 0x3000_0000
BASE_WDT    = 0x3000_0100
BASE_SPI    = 0x3000_0200
BASE_I2C    = 0x3000_0300
BASE_ACQ    = 0x3000_0400
BASE_TFT    = 0x3000_0500
BASE_UART   = 0x3000_0600
BASE_ANALOG = 0x3000_0800
BASE_SRAM   = 0x3000_1000
BASE_AI     = 0x3001_0000

REG_WB_ERR_STATUS  = BASE_BOOT + 0x50
REG_WB_ERR_ADDR    = BASE_BOOT + 0x54
REG_CARAVAN_PINMUX = BASE_BOOT + 0x58
ERR_RDATA          = 0xDEAD_BEEF


async def reset_wrap(dut):
    dut.wb_rst_i.value = 1
    dut.wbs_stb_i.value = 0
    dut.wbs_cyc_i.value = 0
    dut.wbs_we_i.value = 0
    dut.wbs_sel_i.value = 0
    dut.wbs_adr_i.value = 0
    dut.wbs_dat_i.value = 0
    dut.la_data_in.value = (32 << 25) | (1 << 21)  # cfg_wb_timeout=32, flash_wait=0, ai_sample_ready=1
    dut.la_oenb.value = 0
    # io_in[23]=sensor_connected=1 (mprj_io[34]), io_in[20..21]=I2C SCL/SDA idle high
    dut.io_in.value = (1 << 23) | (1 << 21) | (1 << 20)
    dut.io_in_3v3.value = 0
    dut.user_clock2.value = 0
    for _ in range(6):
        await RisingEdge(dut.wb_clk_i)
    dut.wb_rst_i.value = 0
    for _ in range(2):
        await RisingEdge(dut.wb_clk_i)


async def wb_caravan_rw(dut, addr, we=0, data=0, sel=0xF, max_cycles=120):
    """Official Caravan Wishbone master transfer using ONLY wbs_ack_o / wbs_dat_o / user_irq.

    NEVER inspects la_data_out to exit: any missing wbs_ack_o hangs and fails!
    Also verifies zero duplicate ACK on the following clock edge.
    """
    dut.wbs_adr_i.value = addr
    dut.wbs_we_i.value = we
    dut.wbs_dat_i.value = data
    dut.wbs_sel_i.value = sel
    dut.wbs_cyc_i.value = 1
    dut.wbs_stb_i.value = 1
    for _ in range(max_cycles):
        await RisingEdge(dut.wb_clk_i)
        await ReadOnly()
        ack = int(dut.wbs_ack_o.value)
        if ack:
            rdata = int(dut.wbs_dat_o.value)
            irq2 = (int(dut.user_irq.value) >> 2) & 1
            break
    else:
        raise AssertionError(f"CARAVAN WISHBONE HANG (no wbs_ack_o) @ 0x{addr:08x}")

    # Release cyc/stb on the next clock edge and assert zero duplicate ACK
    await RisingEdge(dut.wb_clk_i)
    dut.wbs_cyc_i.value = 0
    dut.wbs_stb_i.value = 0
    await ReadOnly()
    assert int(dut.wbs_ack_o.value) == 0, f"Duplicate wbs_ack_o detected @ 0x{addr:08x}!"
    await RisingEdge(dut.wb_clk_i)
    return ack, irq2, rdata


@cocotb.test()
async def test_wrapper_macros_openram_64x256_and_caravan_pins(dut):
    cocotb.start_soon(Clock(dut.wb_clk_i, 40, unit="ns").start())
    await reset_wrap(dut)

    # 1. Verify boot-safe Caravan io_oeb polarity:
    #    mprj_io[0..6] (JTAG/HKSPI/MGMT UART) MUST ALL be oeb=1, out=0 at reset!
    await ReadOnly()
    oeb = int(dut.io_oeb.value)
    out = int(dut.io_out.value)
    expected_oeb = (
        (1 << 0) | (1 << 1) | (1 << 2) | (1 << 3) | (1 << 4) | (1 << 5) | (1 << 6) |
        (1 << 9) | (1 << 13) |
        (1 << 20) | (1 << 21) | (1 << 23) | (1 << 24) | (1 << 25)
    )
    assert oeb == expected_oeb, f"io_oeb mismatch: got 0x{oeb:07x}, exp 0x{expected_oeb:07x}"
    assert (out & 0x7F) == 0, f"mprj_io[0..6] io_out must be 0 at reset, got 0x{out & 0x7F:02x}"
    assert ((out >> 20) & 0x3) == 0, "I2C io_out[21:20] must stay 0"
    assert (int(dut.la_data_out.value) >> 32) == 0, "la_data_out[127:32] tie-bank must be 0"
    await RisingEdge(dut.wb_clk_i)

    # 2. Boot/Diag CHIP_ID (Slot 0) & Analog ID (Slot 8) via pure Caravan WB master
    ack, irq2, cid = await wb_caravan_rw(dut, BASE_BOOT + 0x00)
    assert ack == 1 and irq2 == 0 and cid == 0x4843_5331
    ack, irq2, aid = await wb_caravan_rw(dut, BASE_ANALOG + 0x14)
    assert ack == 1 and irq2 == 0 and aid == 0x414E_4131

    # 3. Exercise 32b <-> 64b adapter into sky130_sram_1rw1r_64x256_8 (even/odd words + byte masks)
    patterns = [
        (0x000, 0x1357_9BDF),
        (0x004, 0xCAFE_BABE),
        (0x008, 0x1234_5678),
        (0x00C, 0x8765_4321),
        (0x7F8, 0xAABB_CCDD),
        (0x7FC, 0x1122_3344),
    ]
    for off, val in patterns:
        ack, irq2, _ = await wb_caravan_rw(dut, BASE_SRAM + off, we=1, data=val)
        assert ack == 1 and irq2 == 0
    for off, val in patterns:
        ack, irq2, rb = await wb_caravan_rw(dut, BASE_SRAM + off)
        assert ack == 1 and irq2 == 0 and rb == val, f"OpenRAM @0x{off:03x}: got 0x{rb:08x}"

    # Byte-mask write on upper half (odd 32b word 0x004)
    ack, irq2, _ = await wb_caravan_rw(dut, BASE_SRAM + 0x004, we=1, data=0x00FF_00AA, sel=0x5)
    assert ack == 1 and irq2 == 0
    _, irq2, rb = await wb_caravan_rw(dut, BASE_SRAM + 0x004)
    assert irq2 == 0 and rb == 0xCAFF_BAAA, f"Byte-masked odd word got 0x{rb:08x}"

    # 4. Safe sequenced analog startup + 2x back-to-back SAR ADC conversions ->
    #    verify user_irq[1] (analog IRQ) & sensor_acq_ctrl handoff (0x5A00, 0x5A10)!
    _, _, trim_def = await wb_caravan_rw(dut, BASE_ANALOG + 0x10)
    assert trim_def == 0x0000_0888, f"Expected mid-code reset trims 0x888, got 0x{trim_def:08x}"

    await wb_caravan_rw(dut, BASE_ACQ + 0x10, we=1, data=((0x8000 << 16) | 0x7FFF))
    await wb_caravan_rw(dut, BASE_ACQ + 0x00, we=1, data=(0x1F << 4) | 0x03)  # en + drdy_irq_en

    # Sequenced startup: POR_OK -> BIAS_EN -> BGR_OK -> LDO_EN -> AFE_EN
    _, _, ast0 = await wb_caravan_rw(dut, BASE_ANALOG + 0x0C)
    assert (ast0 & 0x0C) == 0x04, f"Before BIAS_EN, expected POR_OK=1 & BGR_OK=0, got 0x{ast0:08x}"
    await wb_caravan_rw(dut, BASE_ANALOG + 0x00, we=1, data=(1 << 7))
    for _ in range(5):
        await RisingEdge(dut.wb_clk_i)
    _, _, ast1 = await wb_caravan_rw(dut, BASE_ANALOG + 0x0C)
    assert (ast1 & 0x0C) == 0x0C, f"After BIAS_EN, expected POR_OK=1 & BGR_OK=1, got 0x{ast1:08x}"

    # afe_en=1, pga_gain=1, rld_en=1, ldo_en=1, bias_en=1, ch_id=0, adc_to_acq_en=1
    await wb_caravan_rw(dut, BASE_ANALOG + 0x00, we=1, data=(1 << 12) | (1 << 7) | (1 << 6) | (1 << 2) | (1 << 1) | 1)

    # Trigger 2 back-to-back conversions (proves sticky-EOC hardware re-arm!)
    expected_codes = [0x5A0, 0x5A1]
    for exp_code in expected_codes:
        await wb_caravan_rw(dut, BASE_ANALOG + 0x04, we=1, data=(1 << 8) | (1 << 3) | (1 << 1) | 1)
        for _ in range(60):
            await RisingEdge(dut.wb_clk_i)
            await ReadOnly()
            if (int(dut.user_irq.value) & 0x2) != 0:
                break
        else:
            raise AssertionError(f"user_irq[1] did not assert for expected SAR code 0x{exp_code:03x}")
        await RisingEdge(dut.wb_clk_i)

        _, irq2, adc_word = await wb_caravan_rw(dut, BASE_ANALOG + 0x08)
        assert irq2 == 0 and (adc_word & 0xFFF) == exp_code, (
            f"SAR back-to-back got 0x{adc_word:08x}, expected 0x{exp_code:03x}"
        )

    # Verify both samples landed inside sensor_acq_ctrl FIFO (left-aligned 0x5A00, 0x5A10)
    for _ in range(20):
        await RisingEdge(dut.wb_clk_i)
    _, _, flvl = await wb_caravan_rw(dut, BASE_ACQ + 0x20)
    assert (flvl & 0xFFFF) == 2, f"Expected 2 samples in acq FIFO, got 0x{flvl:08x}"
    for exp_code in expected_codes:
        _, _, fdata = await wb_caravan_rw(dut, BASE_ACQ + 0x14)
        assert (fdata & 0xFFFF) == (exp_code << 4), f"Expected 0x{exp_code << 4:04x}, got 0x{fdata:08x}"

    # Verify non-AI peripheral IRQ visible on user_irq[0] (acq drdy_irq)
    await ReadOnly()
    assert (int(dut.user_irq.value) & 0x1) != 0, f"Expected user_irq[0]=1, got {int(dut.user_irq.value):#b}"
    await RisingEdge(dut.wb_clk_i)

    # 5. Exercise SPI Master + UART loopback smoke via Wishbone
    await wb_caravan_rw(dut, BASE_BOOT + 0x38, we=1, data=0x0000_000F)
    await wb_caravan_rw(dut, BASE_SPI + 0x00, we=1, data=(1 << 8) | (1 << 3) | 1)
    await wb_caravan_rw(dut, BASE_SPI + 0x08, we=1, data=0x9B)
    await wb_caravan_rw(dut, BASE_SPI + 0x10, we=1, data=(1 << 16) | 1)
    for _ in range(120):
        await RisingEdge(dut.wb_clk_i)
        _, _, st = await wb_caravan_rw(dut, BASE_SPI + 0x04)
        if (st & 1) == 0 and (st & (1 << 5)):
            break
    else:
        raise AssertionError("SPI loopback timeout inside wrapper")
    _, _, rx = await wb_caravan_rw(dut, BASE_SPI + 0x0C)
    assert (rx & 0xFF) == 0x9B

    # 6. Check TFT APB adapter (Slot 5) RW
    await wb_caravan_rw(dut, BASE_TFT + 0x04, we=1, data=(10 << 16) | 2)
    _, irq2, xrb = await wb_caravan_rw(dut, BASE_TFT + 0x04)
    assert irq2 == 0 and xrb == ((10 << 16) | 2)


@cocotb.test()
async def test_caravan_wishbone_non_hang_errors_abort_reset_and_recovery(dut):
    """Mandatory Caravan-port-only regression: unmapped Slot 7, AI keepout 0x10000,
    bad offsets, BIST-collision pslverr, master abort, mid-transfer reset, and clean
    follow-up transactions — strictly via wbs_ack_o / wbs_dat_o / user_irq ONLY."""
    cocotb.start_soon(Clock(dut.wb_clk_i, 40, unit="ns").start())
    await reset_wrap(dut)

    fault_cases = [
        ("slot7_rd",      0x3000_0700, 0, 0x00700),
        ("slot7_wr",      0x3000_0704, 1, 0x00704),
        ("ai_keepout_0",  BASE_AI + 0x0000, 0, 0x10000),
        ("ai_keepout_hi", BASE_AI + 0x8004, 1, 0x18004),
        ("boot_bad_off",  BASE_BOOT + 0xFC, 0, 0x000FC),
        ("tft_bad_off",   BASE_TFT + 0xFC,  0, 0x005FC),
        ("ana_bad_off",   BASE_ANALOG + 0xFC, 0, 0x008FC),
    ]

    for label, addr, we, exp_off in fault_cases:
        ack, irq2, rdata = await wb_caravan_rw(dut, addr, we=we, data=0x1234_5678)
        assert ack == 1, f"{label}: must ACK on error to avoid Caravan CPU hang!"
        assert irq2 == 1, f"{label}: user_irq[2] must assert on error!"
        if we == 0:
            assert rdata == ERR_RDATA, f"{label}: expected 0x{ERR_RDATA:08x}, got 0x{rdata:08x}"

        # Verify user_irq[2] stays level-held until software W1C clears WB_ERR_STATUS
        await ReadOnly()
        assert ((int(dut.user_irq.value) >> 2) & 1) == 1, f"{label}: user_irq[2] must stay latched!"
        await RisingEdge(dut.wb_clk_i)

        _, _, est = await wb_caravan_rw(dut, REG_WB_ERR_STATUS)
        _, _, eaddr = await wb_caravan_rw(dut, REG_WB_ERR_ADDR)
        assert (est & 0x1) == 1, f"{label}: WB_ERR_STATUS sticky bit missing: 0x{est:08x}"
        assert eaddr == exp_off, f"{label}: WB_ERR_ADDR got 0x{eaddr:05x}, exp 0x{exp_off:05x}"

        # Clear sticky error -> user_irq[2] must drop to 0
        await wb_caravan_rw(dut, REG_WB_ERR_STATUS, we=1, data=0x03)
        await ReadOnly()
        assert ((int(dut.user_irq.value) >> 2) & 1) == 0, f"{label}: user_irq[2] did not clear after W1C!"
        await RisingEdge(dut.wb_clk_i)

        # Immediate valid follow-up transaction must succeed cleanly
        ack_ok, irq2_ok, cid = await wb_caravan_rw(dut, BASE_BOOT + 0x00)
        assert ack_ok == 1 and irq2_ok == 0 and cid == 0x4843_5331

    # Verify total error count matches exactly len(fault_cases)
    _, _, est_final = await wb_caravan_rw(dut, REG_WB_ERR_STATUS)
    assert ((est_final >> 8) & 0xFF) == len(fault_cases), (
        f"Expected wb_err_cnt={len(fault_cases)}, got 0x{est_final:08x}"
    )

    # BIST-active SRAM collision (pslverr_sram=1): must ACK cleanly without hang!
    await wb_caravan_rw(dut, BASE_BOOT + 0x24, we=1, data=(63 << 16) | (1 << 3) | (0 << 1) | 1)
    ack, irq2, rdata = await wb_caravan_rw(dut, BASE_SRAM + 0x00, we=0)
    assert ack == 1 and irq2 == 1 and rdata == ERR_RDATA
    await wb_caravan_rw(dut, REG_WB_ERR_STATUS, we=1, data=0x83)  # clear sticky + cnt
    for _ in range(3000):
        _, _, bst = await wb_caravan_rw(dut, BASE_BOOT + 0x28)
        if bst & 0x2:
            break
    else:
        raise AssertionError("BIST did not finish after SRAM collision")
    assert (bst & 0x4) != 0 and (bst & 0x8) == 0

    # Master abort mid-transaction: must NOT emit spurious ACK
    dut.wbs_adr_i.value = BASE_BOOT + 0x00
    dut.wbs_we_i.value = 0
    dut.wbs_sel_i.value = 0xF
    dut.wbs_cyc_i.value = 1
    dut.wbs_stb_i.value = 1
    await RisingEdge(dut.wb_clk_i)
    dut.wbs_cyc_i.value = 0
    dut.wbs_stb_i.value = 0
    for _ in range(6):
        await RisingEdge(dut.wb_clk_i)
        await ReadOnly()
        assert int(dut.wbs_ack_o.value) == 0, "Spurious ACK after master abort!"
    await RisingEdge(dut.wb_clk_i)

    # Mid-transaction synchronous reset recovery
    dut.wbs_adr_i.value = 0x3000_0700
    dut.wbs_cyc_i.value = 1
    dut.wbs_stb_i.value = 1
    await RisingEdge(dut.wb_clk_i)
    dut.wb_rst_i.value = 1
    dut.wbs_cyc_i.value = 0
    dut.wbs_stb_i.value = 0
    for _ in range(3):
        await RisingEdge(dut.wb_clk_i)
        await ReadOnly()
        assert int(dut.wbs_ack_o.value) == 0
    await RisingEdge(dut.wb_clk_i)
    dut.wb_rst_i.value = 0
    await RisingEdge(dut.wb_clk_i)

    # Clean normal transaction right after abort + reset
    ack, irq2, cid = await wb_caravan_rw(dut, BASE_BOOT + 0x00)
    assert ack == 1 and irq2 == 0 and cid == 0x4843_5331
