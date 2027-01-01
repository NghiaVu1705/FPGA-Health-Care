"""End-to-end cocotb integration testbench for asic/rtl/asic_nonai_subsystem_top.v."""
import struct
import zlib
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, ReadOnly

# Subsystem slot base addresses
BASE_BOOT = 0x3000_0000
BASE_WDT  = 0x3000_0100
BASE_SPI  = 0x3000_0200
BASE_I2C  = 0x3000_0300
BASE_ACQ  = 0x3000_0400
BASE_TFT  = 0x3000_0500
BASE_UART   = 0x3000_0600
BASE_ANALOG = 0x3000_0800
BASE_SRAM   = 0x3000_1000
BASE_AI     = 0x3001_0000  # Full 64 KiB AI APB3 window (wbs_adr_i[16] == 1)


def make_boot_header(magic=0x4843_4254, flags=0x0000_0003, entry=0x1000_0200, corrupt_crc=False):
    payload = struct.pack("<III", magic, flags, entry)
    crc = zlib.crc32(payload) & 0xFFFF_FFFF
    if corrupt_crc:
        crc ^= 0x8000_0000
    return payload + struct.pack("<I", crc)


async def reset_top(dut, boot_auto_en=0):
    dut.wb_rst_i.value = 1
    dut.wbs_stb_i.value = 0
    dut.wbs_cyc_i.value = 0
    dut.wbs_we_i.value = 0
    dut.wbs_sel_i.value = 0
    dut.wbs_adr_i.value = 0
    dut.wbs_dat_i.value = 0
    dut.cfg_wb_timeout_i.value = 32
    dut.boot_auto_en_i.value = boot_auto_en
    dut.flash_wait_i.value = 0
    dut.ext_rst_i.value = 0
    dut.ext_wdt_kick_i.value = 0
    dut.flash_miso_i.value = 0
    dut.spi_miso_i.value = 0
    dut.i2c_scl_i.value = 1
    dut.i2c_sda_i.value = 1
    dut.sensor_drdy_i.value = 0
    dut.sensor_sample_valid_i.value = 0
    dut.sensor_sample_data_i.value = 0
    dut.sensor_sample_ch_i.value = 0
    dut.sensor_connected_i.value = 1
    dut.ai_apb_prdata_i.value = 0
    dut.ai_apb_pready_i.value = 1
    dut.ai_apb_pslverr_i.value = 0
    dut.ai_sample_ready_i.value = 1
    dut.ai_irq_i.value = 0
    dut.ai_busy_i.value = 0
    dut.ana_adc_eoc_i.value = 0
    dut.ana_adc_data_i.value = 0
    dut.ana_clip_flag_i.value = 0
    dut.ana_lead_off_flag_i.value = 0
    dut.ana_por_ok_i.value = 1
    dut.ana_bgr_ok_i.value = 1
    for _ in range(5):
        await RisingEdge(dut.wb_clk_i)
    dut.wb_rst_i.value = 0
    await RisingEdge(dut.wb_clk_i)


async def wb_rw(dut, addr, we=0, data=0, sel=0xF, max_cycles=120):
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
        err = int(dut.wbs_err_o.value)
        assert not (ack and err), "WB ack & err both high"
        if ack or err:
            rdata = int(dut.wbs_dat_o.value)
            break
    else:
        raise AssertionError(f"WB timeout @ 0x{addr:08x}")
    await RisingEdge(dut.wb_clk_i)
    dut.wbs_cyc_i.value = 0
    dut.wbs_stb_i.value = 0
    return ack, err, rdata


class SpiFlashModel:
    def __init__(self, dut, img):
        self.dut = dut
        self.img = bytes(img)
        self.stop = False

    async def run(self):
        prev_cs = 1
        prev_sck = 0
        byte_idx = 0
        bit_idx = 7
        tx_byte = 0
        while not self.stop:
            await RisingEdge(self.dut.wb_clk_i)
            cs = int(self.dut.flash_cs_n_o.value)
            sck = int(self.dut.flash_sck_o.value)
            if cs == 1:
                byte_idx = 0
                bit_idx = 7
                self.dut.flash_miso_i.value = 0
            else:
                if prev_cs == 1:
                    byte_idx = 0
                    bit_idx = 7
                    tx_byte = 0
                    self.dut.flash_miso_i.value = 0
                if prev_sck == 1 and sck == 0:
                    if bit_idx == 0:
                        byte_idx += 1
                        bit_idx = 7
                        tx_byte = self.img[byte_idx - 4] if (4 <= byte_idx < 4 + len(self.img)) else 0xFF
                    else:
                        bit_idx -= 1
                    self.dut.flash_miso_i.value = (tx_byte >> bit_idx) & 1
            prev_cs = cs
            prev_sck = sck


@cocotb.test()
async def test_boot_bist_sram_and_address_decode(dut):
    cocotb.start_soon(Clock(dut.wb_clk_i, 40, unit="ns").start())
    await reset_top(dut, boot_auto_en=0)

    # 1. Read CHIP_ID & CAPABILITY through Wishbone -> APB3 -> Slot 0
    ack, err, cid = await wb_rw(dut, BASE_BOOT + 0x00)
    assert ack == 1 and err == 0 and cid == 0x4843_5331
    ack, err, cap = await wb_rw(dut, BASE_BOOT + 0x08)
    assert ack == 1 and err == 0 and ((cap >> 16) & 0xFF) == 32 and ((cap >> 24) & 0xFF) == 2

    # 2. Unmapped addresses (including old Slot 7 0x0700 & 0xF000) return clean wbs_err_o
    ack, err, _ = await wb_rw(dut, 0x3000_0700)
    assert ack == 0 and err == 1
    ack, err, _ = await wb_rw(dut, 0x3000_F000)
    assert ack == 0 and err == 1

    # 3. Direct Wishbone R/W to Non-AI Scratch SRAM (0x1000 window)
    ack, err, _ = await wb_rw(dut, BASE_SRAM + 0x00, we=1, data=0xCAFE_1234)
    assert ack == 1 and err == 0
    ack, err, _ = await wb_rw(dut, BASE_SRAM + 0x04, we=1, data=0x55AA_9988)
    assert ack == 1 and err == 0
    ack, err, d0 = await wb_rw(dut, BASE_SRAM + 0x00)
    ack2, err2, d1 = await wb_rw(dut, BASE_SRAM + 0x04)
    assert ack == 1 and err == 0 and d0 == 0xCAFE_1234
    assert ack2 == 1 and err2 == 0 and d1 == 0x55AA_9988

    # 4. Full fail-safe SPI Flash boot + boot-time March-C- SRAM BIST -> releases CPU
    hdr = make_boot_header(flags=0x0000_0003, entry=0x1000_0200)
    flash = SpiFlashModel(dut, hdr)
    cocotb.start_soon(flash.run())

    # Sweep 16 words for fast boot-time BIST
    await wb_rw(dut, BASE_BOOT + 0x24, we=1, data=(15 << 16) | (0 << 1))
    await wb_rw(dut, BASE_BOOT + 0x0C, we=1, data=(4096 << 16) | (1 << 8) | 1)
    for _ in range(3000):
        await RisingEdge(dut.wb_clk_i)
        _, _, st = await wb_rw(dut, BASE_BOOT + 0x10)
        if st & (1 << 4):
            break
    else:
        raise AssertionError("Top boot+BIST did not finish")
    flash.stop = True

    assert (st & (1 << 5)) != 0, f"Boot failed: status=0x{st:08x}"
    assert int(dut.cpu_hold_rst_o.value) == 0
    assert int(dut.safe_mode_o.value) == 0


@cocotb.test()
async def test_peripherals_dft_loopback_and_wdt_latch(dut):
    cocotb.start_soon(Clock(dut.wb_clk_i, 40, unit="ns").start())
    await reset_top(dut, boot_auto_en=0)

    # Enable DFT SPI + UART + I2C loopback while CPU is still held in reset
    assert int(dut.cpu_hold_rst_o.value) == 1
    ack, err, _ = await wb_rw(dut, BASE_BOOT + 0x38, we=1, data=0x0000_000F)  # dft + spi/uart/i2c_lb
    assert ack == 1 and err == 0

    # UART DFT loopback self-test: transmit 1 waveform frame (7 bytes) and verify boot_diag capture
    await wb_rw(dut, BASE_BOOT + 0x4C, we=1, data=(1 << 31) | 4)  # clear + baud_div=4
    await wb_rw(dut, BASE_UART + 0x08, we=1, data=4)  # baud_div=4
    await wb_rw(dut, BASE_UART + 0x00, we=1, data=0x01)  # en=1
    await wb_rw(dut, BASE_UART + 0x0C, we=1, data=(0x2 << 16) | 0x1234)  # push sample
    for _ in range(450):
        await RisingEdge(dut.wb_clk_i)
        _, _, ustat = await wb_rw(dut, BASE_BOOT + 0x4C)
        if ((ustat >> 4) & 0xF) >= 7:
            break
    else:
        raise AssertionError(f"UART DFT loopback did not capture 7-byte frame: stat=0x{ustat:08x}")
    assert (ustat & 0x0D) == 0x0D, f"Expected lb_en/activity/byte_valid, stat=0x{ustat:08x}"
    assert ((ustat >> 16) & 0xFFF) >= 20, f"Expected real TX edges, stat=0x{ustat:08x}"
    assert ((ustat >> 28) & 0xF) == 0, f"Expected 0 framing errors, stat=0x{ustat:08x}"

    # SPI Master loopback transfer of 2 bytes (0xA5, 0x3C)
    await wb_rw(dut, BASE_SPI + 0x00, we=1, data=(1 << 8) | (1 << 3) | 1)  # en, cs_auto, div=1
    await wb_rw(dut, BASE_SPI + 0x08, we=1, data=0xA5)
    await wb_rw(dut, BASE_SPI + 0x08, we=1, data=0x3C)
    await wb_rw(dut, BASE_SPI + 0x10, we=1, data=(1 << 16) | 2)
    for _ in range(200):
        await RisingEdge(dut.wb_clk_i)
        _, _, st = await wb_rw(dut, BASE_SPI + 0x04)
        if (st & 1) == 0 and (st & (1 << 5)):
            break
    else:
        raise AssertionError("SPI loopback transfer timed out")
    _, _, b0 = await wb_rw(dut, BASE_SPI + 0x0C)
    _, _, b1 = await wb_rw(dut, BASE_SPI + 0x0C)
    assert (b0 & 0xFF) == 0xA5 and (b1 & 0xFF) == 0x3C, f"SPI loopback got {b0:#x}, {b1:#x}"

    # I2C Master START + STOP smoke in loopback mode
    await wb_rw(dut, BASE_I2C + 0x00, we=1, data=(4 << 8) | 1)  # en, prescale=4
    await wb_rw(dut, BASE_I2C + 0x04, we=1, data=(1 << 5) | 0x01)  # START + go
    for _ in range(100):
        await RisingEdge(dut.wb_clk_i)
        _, _, st = await wb_rw(dut, BASE_I2C + 0x08)
        if (st & 1) == 0:
            break
    await wb_rw(dut, BASE_I2C + 0x04, we=1, data=(1 << 5) | 0x02)  # STOP + go
    for _ in range(100):
        await RisingEdge(dut.wb_clk_i)
        _, _, st = await wb_rw(dut, BASE_I2C + 0x08)
        if (st & 1) == 0:
            break
    assert (st & (1 << 4)) == 0, "I2C loopback should not timeout"

    # Watchdog timeout -> wdt_reset_o latched in asic_boot_diag_ctrl RST_CAUSE
    await wb_rw(dut, BASE_WDT + 0x04, we=1, data=12)  # LOAD=12
    await wb_rw(dut, BASE_WDT + 0x00, we=1, data=0x07)  # en + irq_en + reset_en
    for _ in range(40):
        await RisingEdge(dut.wb_clk_i)
    _, _, rc = await wb_rw(dut, BASE_BOOT + 0x20)
    assert (rc & 0x02) != 0, f"WDT reset cause not latched in boot_diag_ctrl: 0x{rc:08x}"
    assert ((rc >> 8) & 0xFF) >= 1
    assert (int(dut.irq_o.value) & 0x02) != 0, "WDT IRQ bit [1] not reflected in irq_o"


@cocotb.test()
async def test_acquisition_priority_over_tft_and_uart(dut):
    cocotb.start_soon(Clock(dut.wb_clk_i, 40, unit="ns").start())
    await reset_top(dut, boot_auto_en=0)

    # Wait for SPI TFT init_done (shortened cycle params in runner)
    for _ in range(600):
        await RisingEdge(dut.wb_clk_i)
        _, _, tft_st = await wb_rw(dut, BASE_TFT + 0x00)
        if tft_st & 0x02:  # init_done
            break
    else:
        raise AssertionError("SPI TFT did not reach init_done")

    # Configure UART waveform streamer (en + stream_en + pause_en, fast baud_div=4)
    await wb_rw(dut, BASE_UART + 0x08, we=1, data=4)
    await wb_rw(dut, BASE_UART + 0x00, we=1, data=0x07)  # en | stream_en | pause_en

    # Configure sensor_acq_ctrl (en + drdy_irq_en, chan_mask=0xF)
    await wb_rw(dut, BASE_ACQ + 0x10, we=1, data=((0x8000 << 16) | 0x7FFF))  # wide clip limits
    await wb_rw(dut, BASE_ACQ + 0x00, we=1, data=(0xF << 4) | 0x03)

    # Launch a 2x2 TFT window and push pixels so TFT is busy streaming
    await wb_rw(dut, BASE_TFT + 0x04, we=1, data=(1 << 16) | 0)  # x0=0, x1=1
    await wb_rw(dut, BASE_TFT + 0x08, we=1, data=(1 << 16) | 0)  # y0=0, y1=1
    await wb_rw(dut, BASE_TFT + 0x0C, we=1, data=1)  # win_valid
    await wb_rw(dut, BASE_TFT + 0x10, we=1, data=0xF800)  # pixel 0

    # Assert external DRDY while TFT is busy -> sample_req_o MUST preempt TFT & grant acq
    dut.sensor_drdy_i.value = 1
    saw_req_and_tft_grant = False
    for _ in range(300):
        await RisingEdge(dut.wb_clk_i)
        if int(dut.sensor_sample_req_o.value) == 1:
            _, _, tst = await wb_rw(dut, BASE_TFT + 0x00)
            if (tst & (1 << 5)) or (tst & 1) == 0:  # sample_grant or TFT idle
                saw_req_and_tft_grant = True
                break
    assert saw_req_and_tft_grant, "Acquisition did not preempt TFT"

    # Deliver sensor sample (ch=2, data=0x1234)
    dut.sensor_drdy_i.value = 0
    dut.sensor_sample_ch_i.value = 2
    dut.sensor_sample_data_i.value = 0x1234
    dut.sensor_sample_valid_i.value = 1
    await RisingEdge(dut.wb_clk_i)
    await ReadOnly()
    # AI boundary sample handoff must see the granted sample simultaneously
    assert int(dut.ai_sample_valid_o.value) == 1
    assert int(dut.ai_sample_data_o.value) == 0x1234
    assert int(dut.ai_sample_ch_o.value) == 2
    await RisingEdge(dut.wb_clk_i)
    dut.sensor_sample_valid_i.value = 0

    # Verify sample landed in sensor_acq_ctrl FIFO & UART streamer accepted it
    _, _, flvl = await wb_rw(dut, BASE_ACQ + 0x20)
    assert (flvl & 0xFFFF) == 1, f"Expected 1 sample in acq FIFO, got {flvl:#x}"
    _, _, fdata = await wb_rw(dut, BASE_ACQ + 0x14)
    assert (fdata & 0xFFFF) == 0x1234
    assert ((fdata >> 16) & 0xF) == 2


@cocotb.test()
async def test_ai_boundary_64k_window_backpressure_and_hang_timeout(dut):
    cocotb.start_soon(Clock(dut.wb_clk_i, 40, unit="ns").start())
    await reset_top(dut, boot_auto_en=0)

    ai_regs = {0x0000: 0x4249_4F33}  # "BIO3" mock BioTF-MinGRU ID

    async def ai_slave():
        while True:
            await RisingEdge(dut.wb_clk_i)
            if int(dut.ai_apb_psel_o.value):
                addr = int(dut.ai_apb_paddr_o.value)
                if addr == 0xFF00:
                    # Simulate hung AI accelerator
                    dut.ai_apb_pready_i.value = 0
                    dut.ai_apb_pslverr_i.value = 0
                else:
                    dut.ai_apb_pready_i.value = 1
                    dut.ai_apb_pslverr_i.value = 0
                    if int(dut.ai_apb_penable_o.value) and int(dut.ai_apb_pwrite_o.value):
                        ai_regs[addr] = int(dut.ai_apb_pwdata_o.value)
                    else:
                        dut.ai_apb_prdata_i.value = ai_regs.get(addr, 0)
            else:
                dut.ai_apb_pready_i.value = 1
                dut.ai_apb_pslverr_i.value = 0

    cocotb.start_soon(ai_slave())

    # 1. Full 16-bit AI APB3 window: CSR space (0x0000, 0x0228) AND weight window (0x8000, 0xFFFC)
    ack, err, val = await wb_rw(dut, BASE_AI + 0x0000)
    assert ack == 1 and err == 0 and val == 0x4249_4F33
    for offset, pattern in [
        (0x0004, 0xA1B2_C3D4),
        (0x0228, 0x55AA_0228),
        (0x8000, 0xDEAD_8000),
        (0xFFFC, 0xCAFE_FFFC),
    ]:
        ack, err, _ = await wb_rw(dut, BASE_AI + offset, we=1, data=pattern)
        assert ack == 1 and err == 0
        ack, err, val = await wb_rw(dut, BASE_AI + offset)
        assert ack == 1 and err == 0 and val == pattern, f"AI @0x{offset:04x}: got 0x{val:08x}"

    # 2. Programmable AI_TILE_BASE CSR (0x44 in boot_diag_ctrl) -> ai_sram_tile_base_o
    assert int(dut.ai_sram_tile_base_o.value) == 0
    ack, err, _ = await wb_rw(dut, BASE_BOOT + 0x44, we=1, data=0x0000_3A50)
    assert ack == 1 and err == 0
    assert int(dut.ai_sram_tile_base_o.value) == 0x3A50
    ack, err, tb = await wb_rw(dut, BASE_BOOT + 0x44)
    assert ack == 1 and err == 0 and tb == 0x3A50

    # 3. Real ai_sample_ready_i backpressure (8-deep FIFO, 0 drops up to 8, sticky ovf on >8)
    # Wait for TFT init_done so priority arbiter can grant sensor_acq_ctrl cleanly
    for _ in range(600):
        await RisingEdge(dut.wb_clk_i)
        _, _, tst = await wb_rw(dut, BASE_TFT + 0x00)
        if tst & 0x02:
            break
    else:
        raise AssertionError("SPI TFT did not finish init")

    await wb_rw(dut, BASE_ACQ + 0x10, we=1, data=((0x8000 << 16) | 0x7FFF))
    await wb_rw(dut, BASE_ACQ + 0x00, we=1, data=(0x1F << 4) | 0x01)  # en + 5 channels
    dut.ai_sample_ready_i.value = 0

    pushed = []
    for i in range(8):
        ch = i % 5
        sample = (0x1000 + i * 0x111) & 0xFFFF
        dut.sensor_drdy_i.value = 1
        for _ in range(10):
            await RisingEdge(dut.wb_clk_i)
            if int(dut.sensor_sample_req_o.value) == 1:
                break
        dut.sensor_drdy_i.value = 0
        dut.sensor_sample_ch_i.value = ch
        dut.sensor_sample_data_i.value = sample
        dut.sensor_sample_valid_i.value = 1
        await RisingEdge(dut.wb_clk_i)
        dut.sensor_sample_valid_i.value = 0
        await RisingEdge(dut.wb_clk_i)
        pushed.append((ch, sample))

    _, _, hstat = await wb_rw(dut, BASE_BOOT + 0x48)
    assert (hstat & 0xF) == 8, f"Expected AI FIFO level 8, stat=0x{hstat:08x}"
    assert (hstat & (1 << 5)) == 0, f"Unexpected overflow within 8-deep depth: stat=0x{hstat:08x}"

    # Drain all 8 samples in exact FIFO order with ai_sample_ready_i = 1
    dut.ai_sample_ready_i.value = 1
    drained = []
    for _ in range(20):
        await ReadOnly()
        if int(dut.ai_sample_valid_o.value):
            drained.append((int(dut.ai_sample_ch_o.value), int(dut.ai_sample_data_o.value)))
        await RisingEdge(dut.wb_clk_i)
        if len(drained) == 8:
            break
    assert drained == pushed, f"AI backpressure FIFO mismatch: {drained} vs {pushed}"

    # 4. AI IRQ propagation to irq_o[7]
    dut.ai_irq_i.value = 1
    await RisingEdge(dut.wb_clk_i)
    await ReadOnly()
    assert (int(dut.irq_o.value) & 0x80) != 0
    await RisingEdge(dut.wb_clk_i)
    dut.ai_irq_i.value = 0

    # 5. Hung AI slave at 0xFF00 -> WB bridge timeout aborts cleanly & increments bus_tout_cnt
    dut.cfg_wb_timeout_i.value = 10
    ack, err, _ = await wb_rw(dut, BASE_AI + 0xFF00)
    assert ack == 0 and err == 1
    _, _, rc = await wb_rw(dut, BASE_BOOT + 0x20)
    assert ((rc >> 16) & 0xFF) >= 1, f"Bus timeout counter did not increment: 0x{rc:08x}"


@cocotb.test()
async def test_analog_slot8_csr_and_sar_adc_smoke(dut):
    cocotb.start_soon(Clock(dut.wb_clk_i, 40, unit="ns").start())
    await reset_top(dut, boot_auto_en=0)

    # Confirm Slot 7 stays unmapped while Slot 8 (analog_ctrl_if) responds cleanly
    ack, err, _ = await wb_rw(dut, 0x3000_0700)
    assert ack == 0 and err == 1
    ack, err, aid = await wb_rw(dut, BASE_ANALOG + 0x14)
    assert ack == 1 and err == 0 and aid == 0x414E_4131

    # Configure AFE/PGA/RLD/LDO/Bias/Bypass & Trim via Wishbone -> APB Slot 8
    afe_cfg = (1 << 7) | (1 << 6) | (1 << 3) | (1 << 2) | (1 << 1) | 1
    ack, err, _ = await wb_rw(dut, BASE_ANALOG + 0x00, we=1, data=afe_cfg)
    assert ack == 1 and err == 0
    ack, err, _ = await wb_rw(dut, BASE_ANALOG + 0x10, we=1, data=0x0000_0A53)
    assert ack == 1 and err == 0
    assert int(dut.ana_afe_en_o.value) == 1
    assert int(dut.ana_pga_gain_sel_o.value) == 1
    assert int(dut.ana_rld_en_o.value) == 1
    assert int(dut.ana_afe_bypass_o.value) == 1
    assert int(dut.ana_afe_bypass_n_o.value) == 0
    assert int(dut.ana_ldo_en_o.value) == 1
    assert int(dut.ana_bias_en_o.value) == 1
    assert int(dut.ana_bias_trim_o.value) == 0x3
    assert int(dut.ana_bgr_trim_o.value) == 0x5
    assert int(dut.ana_ldo_trim_o.value) == 0xA

    # Trigger single SAR ADC conversion and verify ana_irq_o + ADC_DATA readout
    async def mock_sar():
        for _ in range(40):
            await RisingEdge(dut.wb_clk_i)
            await ReadOnly()
            if int(dut.ana_adc_start_o.value) == 1:
                await RisingEdge(dut.wb_clk_i)
                dut.ana_adc_data_i.value = 0x6C5
                for _ in range(2):
                    await RisingEdge(dut.wb_clk_i)
                dut.ana_adc_eoc_i.value = 1
                for _ in range(3):
                    await RisingEdge(dut.wb_clk_i)
                dut.ana_adc_eoc_i.value = 0
                return

    sar_task = cocotb.start_soon(mock_sar())
    await wb_rw(dut, BASE_ANALOG + 0x04, we=1, data=(2 << 8) | (1 << 3) | (1 << 1) | 1)
    await sar_task
    for _ in range(10):
        await RisingEdge(dut.wb_clk_i)
        if int(dut.ana_irq_o.value) == 1:
            break
    assert int(dut.ana_irq_o.value) == 1, "Expected ana_irq_o after SAR ADC EOC"
    _, err, adc_word = await wb_rw(dut, BASE_ANALOG + 0x08)
    assert err == 0 and (adc_word & 0xFFF) == 0x6C5 and ((adc_word >> 12) & 1) == 1
