# SPDX-FileCopyrightText: 2026 HealthCare_System Contributors
# SPDX-License-Identifier: Apache-2.0
"""Caravan Cold-Reset Boot, Ownership Handover & Bring-Up DV Regression.

Models the full Caravan Management SoC bring-up sequence defined by
`asic/rtl/user_defines.v` and `asic/firmware/caravan_boot/caravan_boot.c` on
`user_analog_project_wrapper.v`:
  1. Cold reset + Management HKSPI (mprj_io[1..4]) & Management UART
     (mprj_io[5..6]) activity: asserts 0 contention (io_oeb[6:0]==7'h7F,
     io_out[6:0]==7'h00) on EVERY clock cycle.
  2. Cross-checks EVERY `USER_CONFIG_GPIO_*_INIT` entry in `asic/rtl/user_defines.v`
     against live `io_oeb` / `io_out` of `user_analog_project_wrapper`.
  3. Wishbone enable & non-hang fault self-test strictly on Caravan master
     ports (`wbs_ack_o`, `wbs_dat_o`, `user_irq`) — zero `la_data_out` exit!
  4. Scratch SRAM March-C- + Checkerboard BIST + direct SRAM read/write.
  5. Safe analog startup sequencing (`POR_OK=1 -> BIAS_EN=1 -> BGR_OK=1 ->
     LDO_EN=1 -> AFE_EN=1 -> ADC_EN=1`) with mid-code reset trims `0x888`,
     followed by 2x one-shot + 2x continuous back-to-back SAR conversions
     against the sticky-EOC analog stub (proving 0 deadlock and 4 distinct codes).
"""
import re
from pathlib import Path

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ReadOnly, RisingEdge

REPO_ROOT = Path(__file__).resolve().parents[2]
USER_DEFINES_V = REPO_ROOT / "asic" / "rtl" / "user_defines.v"

BASE_BOOT   = 0x3000_0000
BASE_ANALOG = 0x3000_0800
BASE_SRAM   = 0x3000_1000
BASE_AI     = 0x3001_0000

REG_CHIP_ID        = BASE_BOOT + 0x00
REG_BIST_CTRL      = BASE_BOOT + 0x24
REG_BIST_STATUS    = BASE_BOOT + 0x28
REG_WB_ERR_STATUS  = BASE_BOOT + 0x50
REG_WB_ERR_ADDR    = BASE_BOOT + 0x54
REG_CARAVAN_PINMUX = BASE_BOOT + 0x58

REG_AFE_CTRL       = BASE_ANALOG + 0x00
REG_ADC_CTRL       = BASE_ANALOG + 0x04
REG_ADC_DATA       = BASE_ANALOG + 0x08
REG_ANALOG_STATUS  = BASE_ANALOG + 0x0C
REG_ANALOG_TRIM    = BASE_ANALOG + 0x10
REG_ANALOG_ID      = BASE_ANALOG + 0x14

ERR_RDATA = 0xDEAD_BEEF


def parse_user_defines() -> dict:
    """Parse USER_CONFIG_GPIO_<n>_INIT -> symbolic GPIO_MODE_* from user_defines.v."""
    text = USER_DEFINES_V.read_text(encoding="utf-8")
    defs = {}
    for m in re.finditer(r"`define\s+USER_CONFIG_GPIO_(\d+)_INIT\s+`(\w+)", text):
        defs[int(m.group(1))] = m.group(2)
    return defs


async def wb_caravan_rw(dut, addr, we=0, data=0, sel=0xF, max_cycles=120):
    """Strict Caravan master Wishbone cycle using ONLY wbs_ack_o / wbs_dat_o / user_irq."""
    dut.wbs_adr_i.value = addr
    dut.wbs_we_i.value = we
    dut.wbs_dat_i.value = data
    dut.wbs_sel_i.value = sel
    dut.wbs_cyc_i.value = 1
    dut.wbs_stb_i.value = 1
    for _ in range(max_cycles):
        await RisingEdge(dut.wb_clk_i)
        await ReadOnly()
        if int(dut.wbs_ack_o.value):
            rdata = int(dut.wbs_dat_o.value)
            irq = int(dut.user_irq.value)
            break
    else:
        raise AssertionError(f"Caravan WB hang (no wbs_ack_o) @ 0x{addr:08x}")

    await RisingEdge(dut.wb_clk_i)
    dut.wbs_cyc_i.value = 0
    dut.wbs_stb_i.value = 0
    await ReadOnly()
    assert int(dut.wbs_ack_o.value) == 0, f"Duplicate wbs_ack_o @ 0x{addr:08x}"
    await RisingEdge(dut.wb_clk_i)
    return rdata, irq


@cocotb.test()
async def test_caravan_cold_reset_boot_handover_and_bringup(dut):
    cocotb.start_soon(Clock(dut.wb_clk_i, 40, unit="ns").start())

    # -------------------------------------------------------------------------
    # Phase 1: Cold Reset + Management HKSPI (mprj_io[1..4]) & UART (mprj_io[5..6])
    #          Verify 0 contention from user wrapper on EVERY cycle!
    # -------------------------------------------------------------------------
    dut.wb_rst_i.value = 1
    dut.wbs_stb_i.value = 0
    dut.wbs_cyc_i.value = 0
    dut.wbs_we_i.value = 0
    dut.wbs_sel_i.value = 0
    dut.wbs_adr_i.value = 0
    dut.wbs_dat_i.value = 0
    dut.la_data_in.value = (32 << 25) | (1 << 21)
    dut.la_oenb.value = 0
    dut.io_in_3v3.value = 0
    dut.user_clock2.value = 0

    # Toggle mprj_io[0..6] inputs simulating active JTAG / HKSPI boot flash / UART traffic
    for cyc in range(16):
        await RisingEdge(dut.wb_clk_i)
        hk_pattern = ((cyc & 1) << 4) | (((cyc >> 1) & 1) << 2) | ((cyc & 1) << 5)
        dut.io_in.value = (1 << 23) | (1 << 21) | (1 << 20) | hk_pattern
        if cyc == 8:
            dut.wb_rst_i.value = 0
        await ReadOnly()
        oeb = int(dut.io_oeb.value)
        out = int(dut.io_out.value)
        assert (oeb & 0x7F) == 0x7F, (
            f"Cycle {cyc}: Contention on mprj_io[0..6]! io_oeb[6:0]=0x{oeb & 0x7F:02x}"
        )
        assert (out & 0x7F) == 0x00, (
            f"Cycle {cyc}: Non-zero drive on mprj_io[0..6]! io_out[6:0]=0x{out & 0x7F:02x}"
        )
        assert (int(dut.la_data_out.value) >> 32) == 0, "la_data_out[127:32] must stay 0"

    await RisingEdge(dut.wb_clk_i)
    dut.io_in.value = (1 << 23) | (1 << 21) | (1 << 20)

    # -------------------------------------------------------------------------
    # Phase 2: GPIO Ownership Handover Consistency vs asic/rtl/user_defines.v
    # -------------------------------------------------------------------------
    udefs = parse_user_defines()
    assert set(udefs.keys()) == set(range(5, 38)), f"Missing GPIO defines: {set(range(5, 38)) - set(udefs.keys())}"
    assert udefs[5] == "GPIO_MODE_MGMT_STD_INPUT_NOPULL", "mprj_io[5] must stay MGMT UART RX"
    assert udefs[6] == "GPIO_MODE_MGMT_STD_OUTPUT", "mprj_io[6] must stay MGMT UART TX"
    for a_idx in range(14, 25):
        assert udefs[a_idx] == "GPIO_MODE_USER_STD_ANALOG", f"mprj_io[{a_idx}] must be analog"

    await ReadOnly()
    oeb = int(dut.io_oeb.value)
    out = int(dut.io_out.value)
    # Map Caravan mprj_io[7..13] -> io[7..13], mprj_io[25..37] -> io[14..26]
    mprj_to_io = {p: p for p in range(7, 14)}
    mprj_to_io.update({p: p - 11 for p in range(25, 38)})
    for mprj_idx, io_idx in mprj_to_io.items():
        mode = udefs[mprj_idx]
        bit_oeb = (oeb >> io_idx) & 1
        bit_out = (out >> io_idx) & 1
        if mode == "GPIO_MODE_USER_STD_OUTPUT":
            assert bit_oeb == 0, f"mprj_io[{mprj_idx}] (io[{io_idx}]) is OUTPUT in user_defines.v but oeb=1"
        elif mode in ("GPIO_MODE_USER_STD_INPUT_NOPULL", "GPIO_MODE_USER_STD_INPUT_PULLDOWN", "GPIO_MODE_USER_STD_INPUT_PULLUP"):
            assert bit_oeb == 1, f"mprj_io[{mprj_idx}] (io[{io_idx}]) is INPUT in user_defines.v but oeb=0"
        elif mode == "GPIO_MODE_USER_STD_BIDIRECTIONAL":
            # Open-drain I2C idle state: out=0, oeb=1
            assert bit_out == 0 and bit_oeb == 1, (
                f"mprj_io[{mprj_idx}] (io[{io_idx}]) BIDIR/OD idle expected out=0,oeb=1; got {bit_out},{bit_oeb}"
            )
        else:
            raise AssertionError(f"Unexpected mode {mode} for mprj_io[{mprj_idx}]")
    await RisingEdge(dut.wb_clk_i)

    # Confirm CARAVAN_PINMUX_CTRL resets to 0 and cleanly gates user HKSPI handover
    pmux, irq = await wb_caravan_rw(dut, REG_CARAVAN_PINMUX)
    assert pmux == 0 and irq == 0
    await wb_caravan_rw(dut, REG_CARAVAN_PINMUX, we=1, data=1)  # enable user HKSPI briefly
    await ReadOnly()
    oeb_hk = int(dut.io_oeb.value)
    assert (oeb_hk & 0x1B) == 0x01, f"Expected io[1,3,4] driven when user_hkspi_en=1, oeb=0x{oeb_hk:07x}"
    assert ((oeb_hk >> 5) & 0x3) == 0x3, "MGMT UART mprj_io[5..6] must ALWAYS stay Hi-Z from user!"
    await RisingEdge(dut.wb_clk_i)
    await wb_caravan_rw(dut, REG_CARAVAN_PINMUX, we=1, data=0)  # hand back to MGMT HKSPI
    await ReadOnly()
    assert (int(dut.io_oeb.value) & 0x7F) == 0x7F
    await RisingEdge(dut.wb_clk_i)

    # -------------------------------------------------------------------------
    # Phase 3: Wishbone ID Check & Non-Hang Error Self-Test (caravan_boot.c)
    # -------------------------------------------------------------------------
    cid, irq = await wb_caravan_rw(dut, REG_CHIP_ID)
    assert cid == 0x4843_5331 and (irq & 0x4) == 0
    aid, irq = await wb_caravan_rw(dut, REG_ANALOG_ID)
    assert aid == 0x414E_4131 and (irq & 0x4) == 0

    # Probe unmapped Slot 7 and AI keepout — must ACK with 0xDEAD_BEEF + user_irq[2]
    for bad_addr, exp_off in ((0x3000_0700, 0x00700), (BASE_AI + 0x0000, 0x10000)):
        val, irq = await wb_caravan_rw(dut, bad_addr)
        assert val == ERR_RDATA and ((irq >> 2) & 1) == 1
        est, _ = await wb_caravan_rw(dut, REG_WB_ERR_STATUS)
        eaddr, _ = await wb_caravan_rw(dut, REG_WB_ERR_ADDR)
        assert (est & 0x1) == 1 and eaddr == exp_off
        await wb_caravan_rw(dut, REG_WB_ERR_STATUS, we=1, data=0x03)
        await ReadOnly()
        assert ((int(dut.user_irq.value) >> 2) & 1) == 0
        await RisingEdge(dut.wb_clk_i)

    # -------------------------------------------------------------------------
    # Phase 4: Hardware SRAM BIST (March-C- + Checkerboard) + Scratch SRAM R/W
    # -------------------------------------------------------------------------
    # Sweep 32 words (0..31) with mode=2 (March-C- + Checkerboard) for fast DV
    await wb_caravan_rw(dut, REG_BIST_CTRL, we=1, data=(31 << 16) | (1 << 3) | (2 << 1) | 1)
    for _ in range(5000):
        bst, _ = await wb_caravan_rw(dut, REG_BIST_STATUS)
        if bst & 0x2:
            break
    else:
        raise AssertionError("SRAM BIST did not complete during Caravan boot DV")
    assert (bst & 0x4) != 0 and (bst & 0x8) == 0, f"SRAM BIST failed: 0x{bst:08x}"

    await wb_caravan_rw(dut, BASE_SRAM + 0x000, we=1, data=0x5A5A_A5A5)
    await wb_caravan_rw(dut, BASE_SRAM + 0x004, we=1, data=0x1122_3344)
    await wb_caravan_rw(dut, BASE_SRAM + 0x7FC, we=1, data=0xCAFE_0511)
    # Byte-mask partial write (tests both 64x256 wmask0 and CF_SRAM_1024x32 BEN[31:0])
    await wb_caravan_rw(dut, BASE_SRAM + 0x004, we=1, data=0x00EE_0099, sel=0x5)
    rb0, _ = await wb_caravan_rw(dut, BASE_SRAM + 0x000)
    rb1, _ = await wb_caravan_rw(dut, BASE_SRAM + 0x004)
    rb_end, _ = await wb_caravan_rw(dut, BASE_SRAM + 0x7FC)
    assert rb0 == 0x5A5A_A5A5 and rb1 == 0x11EE_3399 and rb_end == 0xCAFE_0511, (
        f"SRAM R/W mismatch: 0x{rb0:08x}, 0x{rb1:08x}, 0x{rb_end:08x}"
    )

    # Strict 512-word (0x1000..0x17FF) NO-ALIAS check: 0x1800, 0x1FFC, and unaligned
    # 0x1002 MUST return ERR_RDATA + user_irq[2] and NEVER alias/corrupt 0x1000/0x17FC!
    for alias_addr in (BASE_SRAM + 0x800, BASE_SRAM + 0xFFC, BASE_SRAM + 0x002):
        # Attempt write to out-of-window / unaligned address
        _, irq_w = await wb_caravan_rw(dut, alias_addr, we=1, data=0xBAD0_BAD0)
        assert ((irq_w >> 2) & 1) == 1, f"Expected WB error on alias write @ 0x{alias_addr:08x}"
        await wb_caravan_rw(dut, REG_WB_ERR_STATUS, we=1, data=0x03)
        # Attempt read from out-of-window / unaligned address
        val_r, irq_r = await wb_caravan_rw(dut, alias_addr, we=0)
        assert val_r == ERR_RDATA and ((irq_r >> 2) & 1) == 1, (
            f"Expected ERR_RDATA+irq2 on alias read @ 0x{alias_addr:08x}, got 0x{val_r:08x}"
        )
        await wb_caravan_rw(dut, REG_WB_ERR_STATUS, we=1, data=0x03)
    # Confirm word 0 and word 511 were untouched (0 aliasing!)
    rb0_chk, _ = await wb_caravan_rw(dut, BASE_SRAM + 0x000)
    rb_end_chk, _ = await wb_caravan_rw(dut, BASE_SRAM + 0x7FC)
    assert rb0_chk == 0x5A5A_A5A5 and rb_end_chk == 0xCAFE_0511, "SRAM aliasing detected!"

    # Verify BIST priority over host SRAM access (pslverr_sram -> ERR_RDATA + irq2, 0 hang)
    await wb_caravan_rw(dut, REG_BIST_CTRL, we=1, data=(31 << 16) | (1 << 3) | (0 << 1) | 1)
    coll_val, coll_irq = await wb_caravan_rw(dut, BASE_SRAM + 0x000, we=0)
    assert coll_val == ERR_RDATA and ((coll_irq >> 2) & 1) == 1, "BIST-priority rejection failed!"
    await wb_caravan_rw(dut, REG_WB_ERR_STATUS, we=1, data=0x83)
    for _ in range(3000):
        bst2, _ = await wb_caravan_rw(dut, REG_BIST_STATUS)
        if bst2 & 0x2:
            break
    else:
        raise AssertionError("Second BIST run did not finish")
    assert (bst2 & 0x4) != 0 and (bst2 & 0x8) == 0

    # -------------------------------------------------------------------------
    # Phase 5: Safe Analog Startup Sequencing & Back-to-Back + Continuous SAR
    # -------------------------------------------------------------------------
    # 5a. Confirm safe cold-reset defaults: trims=0x888, AFE_CTRL=0, POR_OK=1, BGR_OK=0
    trim_def, _ = await wb_caravan_rw(dut, REG_ANALOG_TRIM)
    afe_def, _ = await wb_caravan_rw(dut, REG_AFE_CTRL)
    ast0, _ = await wb_caravan_rw(dut, REG_ANALOG_STATUS)
    assert trim_def == 0x0000_0888, f"Expected mid-code reset trims 0x888, got 0x{trim_def:08x}"
    assert afe_def == 0x0000_0000, f"Expected BIAS_EN=0/LDO_EN=0 at reset, got 0x{afe_def:08x}"
    assert (ast0 & 0x7C) == 0x04, f"Expected POR_OK=1, BGR_OK=0, 0 stickies; got 0x{ast0:08x}"

    # 5b. Sequence: BIAS_EN=1 -> wait BGR_OK=1 -> LDO_EN=1 -> AFE_EN=1 | RLD_EN=1 | PGA=60dB
    await wb_caravan_rw(dut, REG_AFE_CTRL, we=1, data=(1 << 7))
    for _ in range(10):
        ast1, _ = await wb_caravan_rw(dut, REG_ANALOG_STATUS)
        if ast1 & (1 << 3):
            break
    else:
        raise AssertionError("BGR_OK did not assert after BIAS_EN=1")
    await wb_caravan_rw(dut, REG_AFE_CTRL, we=1, data=(1 << 7) | (1 << 6))
    await wb_caravan_rw(dut, REG_AFE_CTRL, we=1, data=(1 << 7) | (1 << 6) | (1 << 2) | (1 << 1) | 1)

    # 5c. Enable ADC and acquire 2x back-to-back one-shot samples (sticky-EOC stub!)
    await wb_caravan_rw(dut, REG_ADC_CTRL, we=1, data=(1 << 8) | (1 << 3) | 1)
    oneshot_samples = []
    for _ in range(2):
        await wb_caravan_rw(dut, REG_ADC_CTRL, we=1, data=(1 << 8) | (1 << 3) | (1 << 1) | 1)
        for _ in range(60):
            d, _ = await wb_caravan_rw(dut, REG_ADC_DATA)
            if (d >> 12) & 1:
                oneshot_samples.append(d & 0xFFF)
                break
        else:
            raise AssertionError(f"One-shot SAR deadlocked; captured {oneshot_samples}")
    assert oneshot_samples == [0x5A0, 0x5A1], f"Expected [0x5A0, 0x5A1], got {[hex(x) for x in oneshot_samples]}"

    # 5d. Continuous mode (cont=1, gap=2): acquire 2 more back-to-back samples with 0 deadlock!
    await wb_caravan_rw(dut, REG_ADC_CTRL, we=1, data=(2 << 16) | (1 << 8) | (1 << 3) | (1 << 2) | 1)
    cont_samples = []
    for _ in range(120):
        d, _ = await wb_caravan_rw(dut, REG_ADC_DATA)
        if (d >> 12) & 1:
            cont_samples.append(d & 0xFFF)
            if len(cont_samples) == 2:
                break
    assert cont_samples == [0x5A2, 0x5A3], f"Expected [0x5A2, 0x5A3], got {[hex(x) for x in cont_samples]}"
