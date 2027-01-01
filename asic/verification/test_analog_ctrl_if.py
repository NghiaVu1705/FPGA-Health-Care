"""Self-checking cocotb testbench for asic/rtl/analog_ctrl_if.v (Icarus + Verilator)."""
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ReadOnly, RisingEdge

ADDR_AFE_CTRL      = 0x00
ADDR_ADC_CTRL      = 0x04
ADDR_ADC_DATA      = 0x08
ADDR_ANALOG_STATUS = 0x0C
ADDR_ANALOG_TRIM   = 0x10
ADDR_ANALOG_ID     = 0x14

ANALOG_ID_VAL = 0x414E_4131  # "ANA1"


async def reset_dut(dut):
    dut.presetn.value = 0
    dut.psel.value = 0
    dut.penable.value = 0
    dut.pwrite.value = 0
    dut.paddr.value = 0
    dut.pwdata.value = 0
    dut.adc_eoc_i.value = 0
    dut.adc_data_i.value = 0
    dut.clip_flag_i.value = 0
    dut.lead_off_flag_i.value = 0
    dut.por_ok_i.value = 1
    dut.bgr_ok_i.value = 1
    for _ in range(5):
        await RisingEdge(dut.pclk)
    dut.presetn.value = 1
    await RisingEdge(dut.pclk)


async def apb_write(dut, addr, data):
    dut.psel.value = 1
    dut.penable.value = 0
    dut.pwrite.value = 1
    dut.paddr.value = addr
    dut.pwdata.value = data
    await RisingEdge(dut.pclk)
    dut.penable.value = 1
    await ReadOnly()
    assert int(dut.pready.value) == 1
    slverr = int(dut.pslverr.value)
    await RisingEdge(dut.pclk)
    dut.psel.value = 0
    dut.penable.value = 0
    dut.pwrite.value = 0
    return slverr


async def apb_read(dut, addr):
    dut.psel.value = 1
    dut.penable.value = 0
    dut.pwrite.value = 0
    dut.paddr.value = addr
    await RisingEdge(dut.pclk)
    dut.penable.value = 1
    await ReadOnly()
    assert int(dut.pready.value) == 1
    data = int(dut.prdata.value)
    slverr = int(dut.pslverr.value)
    await RisingEdge(dut.pclk)
    dut.psel.value = 0
    dut.penable.value = 0
    return data, slverr


@cocotb.test()
async def test_reset_defaults_csrs_and_unmapped_pslverr(dut):
    cocotb.start_soon(Clock(dut.pclk, 40, unit="ns").start())
    await reset_dut(dut)

    # Check safe cold-reset defaults on outputs (bias_en=0, ldo_en=0, trims=4'd8)
    await ReadOnly()
    assert int(dut.afe_en_o.value) == 0
    assert int(dut.pga_gain_sel_o.value) == 0
    assert int(dut.rld_en_o.value) == 0
    assert int(dut.afe_bypass_o.value) == 0
    assert int(dut.afe_bypass_n_o.value) == 1
    assert int(dut.cal_mux_sel_o.value) == 0
    assert int(dut.ldo_en_o.value) == 0
    assert int(dut.bias_en_o.value) == 0
    assert int(dut.bias_trim_o.value) == 8
    assert int(dut.bgr_trim_o.value) == 8
    assert int(dut.ldo_trim_o.value) == 8
    assert int(dut.adc_en_o.value) == 0
    assert int(dut.adc_start_o.value) == 0
    assert int(dut.adc_clk_o.value) == 0
    assert int(dut.adc_to_acq_en_o.value) == 0
    assert int(dut.irq_o.value) == 0
    await RisingEdge(dut.pclk)

    # Read ID & default CSRs
    aid, err = await apb_read(dut, ADDR_ANALOG_ID)
    assert err == 0 and aid == ANALOG_ID_VAL

    afe_def, err = await apb_read(dut, ADDR_AFE_CTRL)
    assert err == 0 and afe_def == 0x0000_0000  # ldo_en=0, bias_en=0 (safe sequenced startup)

    trim_def, err = await apb_read(dut, ADDR_ANALOG_TRIM)
    assert err == 0 and trim_def == 0x0000_0888  # mid-code trims 4'd8

    adc_def, err = await apb_read(dut, ADDR_ADC_CTRL)
    assert err == 0 and adc_def == 0x0000_0400  # adc_clk_div=4

    stat_def, err = await apb_read(dut, ADDR_ANALOG_STATUS)
    assert err == 0 and stat_def == 0x0000_000C  # por_ok=1, bgr_ok=1, no stickies

    # Write AFE_CTRL: afe_en=1, pga_gain=1(60dB), rld_en=1, bypass=1, cal_mux=2,
    # ldo_en=1, bias_en=0, ch_id=3, adc_to_acq_en=1
    afe_val = (1 << 12) | (3 << 8) | (0 << 7) | (1 << 6) | (2 << 4) | (1 << 3) | (1 << 2) | (1 << 1) | 1
    assert await apb_write(dut, ADDR_AFE_CTRL, afe_val) == 0
    await ReadOnly()
    assert int(dut.afe_en_o.value) == 1
    assert int(dut.pga_gain_sel_o.value) == 1
    assert int(dut.rld_en_o.value) == 1
    assert int(dut.afe_bypass_o.value) == 1
    assert int(dut.afe_bypass_n_o.value) == 0
    assert int(dut.cal_mux_sel_o.value) == 2
    assert int(dut.ldo_en_o.value) == 1
    assert int(dut.bias_en_o.value) == 0
    assert int(dut.adc_sample_ch_o.value) == 3
    assert int(dut.adc_to_acq_en_o.value) == 1
    await RisingEdge(dut.pclk)
    afe_rb, err = await apb_read(dut, ADDR_AFE_CTRL)
    assert err == 0 and afe_rb == afe_val

    # Flip bypass back to 0 and check complementary afe_bypass_n_o
    assert await apb_write(dut, ADDR_AFE_CTRL, afe_val & ~(1 << 3)) == 0
    await ReadOnly()
    assert int(dut.afe_bypass_o.value) == 0
    assert int(dut.afe_bypass_n_o.value) == 1
    await RisingEdge(dut.pclk)

    # Write ANALOG_TRIM
    trim_val = (0xA << 8) | (0x5 << 4) | 0xC
    assert await apb_write(dut, ADDR_ANALOG_TRIM, trim_val) == 0
    await ReadOnly()
    assert int(dut.bias_trim_o.value) == 0xC
    assert int(dut.bgr_trim_o.value) == 0x5
    assert int(dut.ldo_trim_o.value) == 0xA
    await RisingEdge(dut.pclk)
    trim_rb, err = await apb_read(dut, ADDR_ANALOG_TRIM)
    assert err == 0 and trim_rb == trim_val

    # Unmapped addresses must return pslverr == 1
    for bad_addr in (0x18, 0x20, 0xFC):
        _, err = await apb_read(dut, bad_addr)
        assert err == 1, f"Expected pslverr on read 0x{bad_addr:02x}"
        err = await apb_write(dut, bad_addr, 0x1234)
        assert err == 1, f"Expected pslverr on write 0x{bad_addr:02x}"


@cocotb.test()
async def test_2ff_synchronizers_sticky_w1c_and_fault_irq(dut):
    cocotb.start_soon(Clock(dut.pclk, 40, unit="ns").start())
    await reset_dut(dut)

    # Enable fault IRQ
    assert await apb_write(dut, ADDR_ADC_CTRL, (4 << 8) | (1 << 4)) == 0

    # Assert clip_flag_i and lead_off_flag_i, drop por_ok_i and bgr_ok_i
    dut.clip_flag_i.value = 1
    dut.lead_off_flag_i.value = 1
    dut.por_ok_i.value = 0
    dut.bgr_ok_i.value = 0

    # After 1 rising edge, 2-FF sync MUST NOT have updated output yet
    await RisingEdge(dut.pclk)
    await ReadOnly()
    assert int(dut.irq_o.value) == 0
    # After 2nd rising edge, sync2 updates
    await RisingEdge(dut.pclk)
    # Check status via APB read (takes 2 cycles, sync2 definitely updated)
    stat, err = await apb_read(dut, ADDR_ANALOG_STATUS)
    assert err == 0
    assert (stat & 0x0F) == 0x03, f"Expected clip=1, lead_off=1, por=0, bgr=0, got 0x{stat:08x}"
    assert (stat & 0x70) == 0x70, f"Expected clip/lead_off/por_drop stickies set, got 0x{stat:08x}"
    await RisingEdge(dut.pclk)
    await ReadOnly()
    assert int(dut.irq_o.value) == 1
    await RisingEdge(dut.pclk)

    # W1C clears sticky bits even while fault inputs remain active (edge-triggered)
    assert await apb_write(dut, ADDR_ANALOG_STATUS, 0x70) == 0
    stat2, err = await apb_read(dut, ADDR_ANALOG_STATUS)
    assert err == 0
    assert (stat2 & 0x0F) == 0x03, f"Live synced bits must stay 0x3, got 0x{stat2:08x}"
    assert (stat2 & 0x70) == 0x00, f"Sticky bits must clear via W1C, got 0x{stat2:08x}"
    await RisingEdge(dut.pclk)
    await ReadOnly()
    assert int(dut.irq_o.value) == 0
    await RisingEdge(dut.pclk)

    # Restore healthy levels -> 1-cycle clip pulse must still be caught by 2-FF sync
    dut.clip_flag_i.value = 0
    dut.lead_off_flag_i.value = 0
    dut.por_ok_i.value = 1
    dut.bgr_ok_i.value = 1
    for _ in range(4):
        await RisingEdge(dut.pclk)

    dut.clip_flag_i.value = 1
    await RisingEdge(dut.pclk)
    dut.clip_flag_i.value = 0
    for _ in range(4):
        await RisingEdge(dut.pclk)

    stat3, err = await apb_read(dut, ADDR_ANALOG_STATUS)
    assert err == 0
    assert (stat3 & 0x0F) == 0x0C, f"Expected healthy live bits 0xC, got 0x{stat3:08x}"
    assert (stat3 & 0x70) == 0x10, f"Expected clip_sticky caught from 1-cycle pulse, got 0x{stat3:08x}"
    await RisingEdge(dut.pclk)
    await ReadOnly()
    assert int(dut.irq_o.value) == 1
    await RisingEdge(dut.pclk)


@cocotb.test()
async def test_adc_single_continuous_overrun_and_clk_div(dut):
    cocotb.start_soon(Clock(dut.pclk, 40, unit="ns").start())
    await reset_dut(dut)

    # Set channel ID = 2
    assert await apb_write(dut, ADDR_AFE_CTRL, (2 << 8) | 0xC1) == 0

    # 1. Verify adc_clk_o divider (div=4 -> toggles every 4 cycles)
    assert await apb_write(dut, ADDR_ADC_CTRL, (4 << 8) | 0x01) == 0  # adc_en=1, div=4
    clk_vals = []
    for _ in range(16):
        await RisingEdge(dut.pclk)
        await ReadOnly()
        clk_vals.append(int(dut.adc_clk_o.value))
    edges = sum(1 for i in range(1, len(clk_vals)) if clk_vals[i] != clk_vals[i - 1])
    assert 3 <= edges <= 5, f"Expected ~4 edges in 16 cycles for div=4, got {edges}: {clk_vals}"
    await RisingEdge(dut.pclk)

    # Writing div=0 clamps to div=1 (toggles every cycle)
    assert await apb_write(dut, ADDR_ADC_CTRL, (0 << 8) | 0x01) == 0
    adc_rb, _ = await apb_read(dut, ADDR_ADC_CTRL)
    assert ((adc_rb >> 8) & 0xFF) == 1, f"div=0 must clamp to 1, got 0x{adc_rb:08x}"
    clk_fast = []
    for _ in range(8):
        await RisingEdge(dut.pclk)
        await ReadOnly()
        clk_fast.append(int(dut.adc_clk_o.value))
    fast_edges = sum(1 for i in range(1, len(clk_fast)) if clk_fast[i] != clk_fast[i - 1])
    assert fast_edges >= 6, f"Expected toggle every cycle for div=1, got {clk_fast}"
    await RisingEdge(dut.pclk)

    # 2. Single-shot conversion + irq_en + auto-clear on ADC_DATA read
    assert await apb_write(dut, ADDR_ADC_CTRL, (4 << 8) | (1 << 3) | (1 << 1) | 1) == 0
    # adc_start_o should pulse high for exactly 1 cycle
    saw_start = 0
    saw_busy = False
    for _ in range(4):
        await ReadOnly()
        if int(dut.adc_start_o.value) == 1:
            saw_start += 1
        await RisingEdge(dut.pclk)
    # Wait one cycle and verify start self-cleared & busy is 1
    d_mid, _ = await apb_read(dut, ADDR_ADC_DATA)
    saw_busy = bool((d_mid >> 14) & 1)
    assert saw_busy, f"Expected adc_busy=1 before EOC, got 0x{d_mid:08x}"
    adc_rb, _ = await apb_read(dut, ADDR_ADC_CTRL)
    assert (adc_rb & 0x02) == 0, "adc_start must self-clear and read 0"

    # Drive SAR EOC with 12-bit code 0xABC
    dut.adc_data_i.value = 0xABC
    dut.adc_eoc_i.value = 1
    saw_sample_pulse = False
    for _ in range(6):
        await RisingEdge(dut.pclk)
        await ReadOnly()
        if int(dut.adc_sample_valid_o.value) == 1:
            saw_sample_pulse = True
            assert int(dut.adc_sample_data_o.value) == 0xABC0
            assert int(dut.adc_sample_ch_o.value) == 2
            break
    assert saw_sample_pulse, "Expected 1-cycle adc_sample_valid_o pulse"
    await RisingEdge(dut.pclk)
    dut.adc_eoc_i.value = 0
    await RisingEdge(dut.pclk)
    await ReadOnly()
    assert int(dut.adc_sample_valid_o.value) == 0
    assert int(dut.irq_o.value) == 1
    await RisingEdge(dut.pclk)

    # Read ADC_DATA -> auto-clears adc_valid & irq_o
    d0, err = await apb_read(dut, ADDR_ADC_DATA)
    assert err == 0
    assert (d0 & 0xFFF) == 0xABC
    assert ((d0 >> 12) & 1) == 1  # valid on this read
    assert ((d0 >> 14) & 1) == 0  # busy cleared
    assert ((d0 >> 15) & 1) == 0  # no overrun
    assert ((d0 >> 16) & 0xFFFF) == 1

    d0_after, _ = await apb_read(dut, ADDR_ADC_DATA)
    assert ((d0_after >> 12) & 1) == 0, "adc_valid must auto-clear after ADC_DATA read"
    assert int(dut.irq_o.value) == 0

    # 3. Overrun detection + W1C clear of adc_valid and overrun
    assert await apb_write(dut, ADDR_ADC_CTRL, (4 << 8) | (1 << 4) | (1 << 3) | 1) == 0
    for code in (0x111, 0x222):
        dut.adc_data_i.value = code
        dut.adc_eoc_i.value = 1
        for _ in range(4):
            await RisingEdge(dut.pclk)
        dut.adc_eoc_i.value = 0
        for _ in range(4):
            await RisingEdge(dut.pclk)

    # Clear valid via ANALOG_STATUS[8], check overrun sticky at [7]
    st, _ = await apb_read(dut, ADDR_ANALOG_STATUS)
    assert (st & (1 << 7)) != 0, f"Expected adc_overrun_sticky=1, got 0x{st:08x}"
    assert int(dut.irq_o.value) == 1
    assert await apb_write(dut, ADDR_ANALOG_STATUS, (1 << 8) | (1 << 7)) == 0
    st_clr, _ = await apb_read(dut, ADDR_ANALOG_STATUS)
    assert (st_clr & (1 << 7)) == 0
    d_clr, _ = await apb_read(dut, ADDR_ADC_DATA)
    assert (d_clr & 0xFFF) == 0x222
    assert ((d_clr >> 12) & 1) == 0  # already cleared by W1C[8]
    assert ((d_clr >> 15) & 1) == 0  # overrun cleared
    assert ((d_clr >> 16) & 0xFFFF) == 3

    # 4. Continuous mode with conv_gap=3: verify >= 3 auto-starts triggered
    starts = 0
    codes = [0x301, 0x302, 0x303]

    async def sar_mock():
        idx = 0
        while idx < len(codes):
            await RisingEdge(dut.pclk)
            await ReadOnly()
            if int(dut.adc_start_o.value) == 1:
                await RisingEdge(dut.pclk)
                dut.adc_data_i.value = codes[idx]
                idx += 1
                for _ in range(2):
                    await RisingEdge(dut.pclk)
                dut.adc_eoc_i.value = 1
                for _ in range(3):
                    await RisingEdge(dut.pclk)
                dut.adc_eoc_i.value = 0

    mock_task = cocotb.start_soon(sar_mock())
    # adc_en=1, adc_cont=1, div=2, conv_gap=3
    assert await apb_write(dut, ADDR_ADC_CTRL, (3 << 16) | (2 << 8) | (1 << 2) | 1) == 0
    for _ in range(80):
        await RisingEdge(dut.pclk)
        await ReadOnly()
        if int(dut.adc_start_o.value) == 1:
            starts += 1
        if starts >= 3:
            break
    await mock_task
    assert starts >= 3, f"Expected >=3 continuous ADC starts, got {starts}"
    await RisingEdge(dut.pclk)

    # Disable ADC -> adc_clk_o returns to 0
    assert await apb_write(dut, ADDR_ADC_CTRL, (4 << 8) | 0) == 0
    await RisingEdge(dut.pclk)
    await ReadOnly()
    assert int(dut.adc_clk_o.value) == 0


@cocotb.test()
async def test_sar_auto_rearm_sticky_eoc_and_cold_enable_settle(dut):
    """Verify SAR auto-rearm breaks real u_sup/sar_10b sticky-EOC deadlock across
    one-shot back-to-back AND continuous mode, and enforces 160ns cold-enable settle."""
    cocotb.start_soon(Clock(dut.pclk, 40, unit="ns").start())
    await reset_dut(dut)

    # 1. Cold enable + simultaneous adc_start=1 must hold adc_en_o=1 for >=4 cycles BEFORE adc_start_o
    assert await apb_write(dut, ADDR_ADC_CTRL, (2 << 8) | (1 << 3) | (1 << 1) | 1) == 0
    en_high_before_start = 0
    saw_start = False
    for _ in range(12):
        await ReadOnly()
        en = int(dut.adc_en_o.value)
        st = int(dut.adc_start_o.value)
        if st == 1:
            saw_start = True
            assert en == 1, "adc_en_o must be 1 when adc_start_o fires"
            break
        if en == 1:
            en_high_before_start += 1
        await RisingEdge(dut.pclk)
    assert saw_start, "Delayed cold-enable adc_start_o never fired"
    assert en_high_before_start >= 4, (
        f"Expected >=4 settle cycles (160ns) before adc_start_o, got {en_high_before_start}"
    )
    await RisingEdge(dut.pclk)

    # Disable ADC to start fresh with sticky-EOC analog SAR responder (exact V5_sar model)
    assert await apb_write(dut, ADDR_ADC_CTRL, (2 << 8) | 0) == 0
    await RisingEdge(dut.pclk)

    sticky_codes = [0x1A5, 0x2B6, 0x3C7, 0x4D8]
    rearm_low_pulses = []

    async def sticky_eoc_sar_model():
        """Models real sar_10b + u_sup: adc_eoc_i stays HIGH after conversion until adc_en_o drops LOW."""
        idx = 0
        eoc_latched = False
        low_run = 0
        while idx < len(sticky_codes) or eoc_latched:
            await RisingEdge(dut.pclk)
            await ReadOnly()
            en = int(dut.adc_en_o.value)
            start = int(dut.adc_start_o.value)
            if en == 0:
                if idx > 0:
                    low_run += 1
                if eoc_latched:
                    await RisingEdge(dut.pclk)
                    dut.adc_eoc_i.value = 0
                    eoc_latched = False
                    low_run += 1
            else:
                if low_run > 0:
                    rearm_low_pulses.append(low_run)
                    low_run = 0
                if start == 1 and not eoc_latched and idx < len(sticky_codes):
                    code = sticky_codes[idx]
                    idx += 1
                    for _ in range(3):
                        await RisingEdge(dut.pclk)
                    dut.adc_data_i.value = code
                    dut.adc_eoc_i.value = 1
                    eoc_latched = True

    model_task = cocotb.start_soon(sticky_eoc_sar_model())

    # 2. One-shot back-to-back 2 samples (with sticky EOC!): must NOT deadlock or repeat stale code
    got_oneshot = []
    for _ in range(2):
        assert await apb_write(dut, ADDR_ADC_CTRL, (2 << 8) | (1 << 3) | (1 << 1) | 1) == 0
        for _ in range(40):
            d, err = await apb_read(dut, ADDR_ADC_DATA)
            assert err == 0
            if (d >> 12) & 1:
                got_oneshot.append(d & 0xFFF)
                break
        else:
            raise AssertionError(f"One-shot sticky-EOC conversion timed out; got {got_oneshot}")
    assert got_oneshot == sticky_codes[:2], f"One-shot back-to-back mismatch: {got_oneshot}"

    # 3. Continuous mode (cont=1) for remaining 2 samples (with sticky EOC!): must auto-rearm & capture both
    assert await apb_write(dut, ADDR_ADC_CTRL, (2 << 16) | (2 << 8) | (1 << 3) | (1 << 2) | 1) == 0
    got_cont = []
    for _ in range(120):
        d, err = await apb_read(dut, ADDR_ADC_DATA)
        assert err == 0
        if (d >> 12) & 1:
            got_cont.append(d & 0xFFF)
            if len(got_cont) == 2:
                break
    assert got_cont == sticky_codes[2:], f"Continuous sticky-EOC mismatch: {got_cont}"

    # Wait for final re-arm pulse to complete
    for _ in range(15):
        await RisingEdge(dut.pclk)
    await model_task
    assert len(rearm_low_pulses) >= 3, f"Expected >=3 hardware re-arm low pulses, got {rearm_low_pulses}"
    assert all(w >= 4 for w in rearm_low_pulses), (
        f"Expected every re-arm adc_en_o=0 pulse >=4 cycles (160ns), got {rearm_low_pulses}"
    )
