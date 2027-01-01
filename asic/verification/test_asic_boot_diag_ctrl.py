"""Cocotb testbench for asic/rtl/asic_boot_diag_ctrl.v."""
import struct
import zlib
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, ReadOnly

ADDR_CHIP_ID        = 0x00
ADDR_REV_ID         = 0x04
ADDR_CAPABILITY     = 0x08
ADDR_BOOT_CTRL      = 0x0C
ADDR_BOOT_STATUS    = 0x10
ADDR_BOOT_ENTRY     = 0x14
ADDR_BOOT_CRC_CALC  = 0x18
ADDR_BOOT_FLAGS     = 0x1C
ADDR_RST_CAUSE      = 0x20
ADDR_BIST_CTRL      = 0x24
ADDR_BIST_STATUS    = 0x28
ADDR_BIST_FAIL_ADDR = 0x2C
ADDR_BIST_FAIL_EXP  = 0x30
ADDR_BIST_FAIL_OBS  = 0x34
ADDR_DFT_CTRL           = 0x38
ADDR_DFT_STATUS         = 0x3C
ADDR_SW_RST_CTRL        = 0x40
ADDR_AI_TILE_BASE       = 0x44
ADDR_AI_HANDOFF_STAT    = 0x48
ADDR_UART_LOOPBACK_STAT = 0x4C


def make_boot_header(magic=0x4843_4254, flags=0x0000_0001, entry=0x1000_0100, corrupt_crc=False):
    payload = struct.pack("<III", magic, flags, entry)
    crc = zlib.crc32(payload) & 0xFFFF_FFFF
    if corrupt_crc:
        crc ^= 0x0000_0001
    return payload + struct.pack("<I", crc), crc


async def reset_dut(dut, boot_auto_en=0):
    dut.presetn.value = 0
    dut.psel.value = 0
    dut.penable.value = 0
    dut.pwrite.value = 0
    dut.paddr.value = 0
    dut.pwdata.value = 0
    dut.pstrb.value = 0
    dut.boot_auto_en_i.value = boot_auto_en
    dut.flash_wait_i.value = 0
    dut.wdt_reset_i.value = 0
    dut.wdt_irq_i.value = 0
    dut.ext_rst_i.value = 0
    dut.bus_timeout_i.value = 0
    dut.flash_miso_i.value = 0
    dut.bist_dout_i.value = 0
    dut.ai_handoff_level_i.value = 0
    dut.ai_sample_ovf_i.value = 0
    dut.uart_tx_lb_i.value = 1
    for _ in range(4):
        await RisingEdge(dut.pclk)
    dut.presetn.value = 1
    await RisingEdge(dut.pclk)


async def apb_read(dut, addr):
    dut.psel.value = 1
    dut.penable.value = 0
    dut.pwrite.value = 0
    dut.paddr.value = addr
    dut.pstrb.value = 0
    await RisingEdge(dut.pclk)
    dut.penable.value = 1
    await RisingEdge(dut.pclk)
    await ReadOnly()
    data = int(dut.prdata.value)
    err = int(dut.pslverr.value)
    await RisingEdge(dut.pclk)
    dut.psel.value = 0
    dut.penable.value = 0
    return data, err


async def apb_write(dut, addr, data, strb=0xF):
    dut.psel.value = 1
    dut.penable.value = 0
    dut.pwrite.value = 1
    dut.paddr.value = addr
    dut.pwdata.value = data
    dut.pstrb.value = strb
    await RisingEdge(dut.pclk)
    dut.penable.value = 1
    await RisingEdge(dut.pclk)
    await ReadOnly()
    err = int(dut.pslverr.value)
    await RisingEdge(dut.pclk)
    dut.psel.value = 0
    dut.penable.value = 0
    dut.pwrite.value = 0
    dut.pstrb.value = 0
    return err


class SpiFlashResponder:
    """Bit-accurate SPI Mode 0 NOR flash responding to 0x03 READ @ 0x000000."""

    def __init__(self, dut, image_bytes):
        self.dut = dut
        self.image = bytes(image_bytes)
        self.cmd_bytes = []
        self.stop = False

    async def run(self):
        prev_cs = 1
        prev_sck = 0
        byte_idx = 0
        bit_idx = 7
        rx_byte = 0
        tx_byte = 0
        while not self.stop:
            await RisingEdge(self.dut.pclk)
            cs = int(self.dut.flash_cs_n_o.value)
            sck = int(self.dut.flash_sck_o.value)
            mosi = int(self.dut.flash_mosi_o.value)

            if cs == 1:
                byte_idx = 0
                bit_idx = 7
                rx_byte = 0
                self.dut.flash_miso_i.value = 0
            else:
                if prev_cs == 1:
                    self.cmd_bytes = []
                    byte_idx = 0
                    bit_idx = 7
                    rx_byte = 0
                    tx_byte = 0
                    self.dut.flash_miso_i.value = 0
                if prev_sck == 0 and sck == 1:
                    # Rising edge: sample MOSI
                    rx_byte = ((rx_byte << 1) | mosi) & 0xFF
                    if bit_idx == 0:
                        if byte_idx < 4:
                            self.cmd_bytes.append(rx_byte)
                elif prev_sck == 1 and sck == 0:
                    # Falling edge: update MISO for next rising edge
                    if bit_idx == 0:
                        byte_idx += 1
                        bit_idx = 7
                        rx_byte = 0
                        if byte_idx >= 4 and (byte_idx - 4) < len(self.image):
                            tx_byte = self.image[byte_idx - 4]
                        else:
                            tx_byte = 0xFF
                    else:
                        bit_idx -= 1
                    self.dut.flash_miso_i.value = (tx_byte >> bit_idx) & 1

            prev_cs = cs
            prev_sck = sck


class SramBistModel:
    """Behavioral SRAM attached to BIST port with optional stuck-bit fault injection."""

    def __init__(self, dut, size=512, fault_addr=None, fault_xor=0):
        self.dut = dut
        self.mem = [0] * size
        self.fault_addr = fault_addr
        self.fault_xor = fault_xor
        self.stop = False

    async def run(self):
        while not self.stop:
            await RisingEdge(self.dut.pclk)
            if int(self.dut.bist_csb_o.value) == 0:
                addr = int(self.dut.bist_addr_o.value)
                if int(self.dut.bist_web_o.value) == 0:
                    din = int(self.dut.bist_din_o.value)
                    wmask = int(self.dut.bist_wmask_o.value)
                    cur = self.mem[addr]
                    for b in range(4):
                        if (wmask >> b) & 1:
                            mask = 0xFF << (8 * b)
                            cur = (cur & ~mask) | (din & mask)
                    self.mem[addr] = cur
                else:
                    val = self.mem[addr]
                    if self.fault_addr is not None and addr == self.fault_addr:
                        val ^= self.fault_xor
                    self.dut.bist_dout_i.value = val


@cocotb.test()
async def test_id_regs_and_dft_while_cpu_in_reset(dut):
    cocotb.start_soon(Clock(dut.pclk, 40, unit="ns").start())
    await reset_dut(dut, boot_auto_en=0)

    # CPU must be held in reset before boot succeeds
    assert int(dut.cpu_hold_rst_o.value) == 1

    chip_id, err = await apb_read(dut, ADDR_CHIP_ID)
    assert err == 0 and chip_id == 0x4843_5331
    rev_id, err = await apb_read(dut, ADDR_REV_ID)
    assert err == 0 and rev_id == 0x0130_0100
    cap, err = await apb_read(dut, ADDR_CAPABILITY)
    assert err == 0 and ((cap >> 16) & 0xFF) == 32 and ((cap >> 24) & 0xFF) == 2

    # Unmapped address triggers pslverr
    _, err = await apb_read(dut, 0xFC)
    assert err == 1

    # DFT/loopback controls work while CPU is held in reset
    err = await apb_write(dut, ADDR_DFT_CTRL, (0x5C << 8) | 0x3F)
    assert err == 0
    assert int(dut.dft_mode_o.value) == 1
    assert int(dut.spi_loopback_o.value) == 1
    assert int(dut.uart_loopback_o.value) == 1
    assert int(dut.i2c_loopback_o.value) == 1
    assert int(dut.cpu_hold_rst_o.value) == 1
    dft_st, err = await apb_read(dut, ADDR_DFT_STATUS)
    assert err == 0
    assert (dft_st & 0xFF) == (0x5C ^ 0xFF)
    assert ((dft_st >> 8) & 0xFF) == 0x5C


@cocotb.test()
async def test_boot_valid_header_and_bist_pass(dut):
    cocotb.start_soon(Clock(dut.pclk, 40, unit="ns").start())
    await reset_dut(dut, boot_auto_en=0)

    hdr, expected_crc = make_boot_header(flags=0x0000_0003, entry=0x2000_0400)  # release_cpu + run_bist_on_boot
    flash = SpiFlashResponder(dut, hdr)
    sram = SramBistModel(dut, size=512)
    cocotb.start_soon(flash.run())
    cocotb.start_soon(sram.run())

    # Limit BIST sweep to 16 words for fast boot-BIST verification
    await apb_write(dut, ADDR_BIST_CTRL, (15 << 16) | (0 << 1))
    # Trigger boot with spi_div=1, timeout=4096
    await apb_write(dut, ADDR_BOOT_CTRL, (4096 << 16) | (1 << 8) | 1)

    for _ in range(3000):
        await RisingEdge(dut.pclk)
        st, _ = await apb_read(dut, ADDR_BOOT_STATUS)
        if st & (1 << 4):  # boot_done
            break
    else:
        raise AssertionError("Boot FSM did not finish")

    flash.stop = True
    sram.stop = True
    assert flash.cmd_bytes == [0x03, 0x00, 0x00, 0x00], f"Bad SPI cmd: {flash.cmd_bytes}"
    assert (st & (1 << 5)) != 0, f"Expected boot_ok, status=0x{st:08x}"
    assert (st & (1 << 6)) == 0, "Should not be in safe_mode"
    assert int(dut.cpu_hold_rst_o.value) == 0, "CPU should be released after valid boot+BIST"

    crc_rd, _ = await apb_read(dut, ADDR_BOOT_CRC_CALC)
    entry_rd, _ = await apb_read(dut, ADDR_BOOT_ENTRY)
    assert crc_rd == expected_crc, f"CRC mismatch: 0x{crc_rd:08x} vs 0x{expected_crc:08x}"
    assert entry_rd == 0x2000_0400


@cocotb.test()
async def test_boot_bad_crc_and_timeout_safe_fallback(dut):
    cocotb.start_soon(Clock(dut.pclk, 40, unit="ns").start())
    await reset_dut(dut, boot_auto_en=0)

    # 1. Corrupt CRC -> safe diagnostic fallback
    hdr_bad, _ = make_boot_header(flags=0x0000_0001, corrupt_crc=True)
    flash = SpiFlashResponder(dut, hdr_bad)
    cocotb.start_soon(flash.run())
    await apb_write(dut, ADDR_BOOT_CTRL, (4096 << 16) | (1 << 8) | 1)
    for _ in range(1500):
        await RisingEdge(dut.pclk)
        st, _ = await apb_read(dut, ADDR_BOOT_STATUS)
        if st & (1 << 4):
            break
    flash.stop = True
    assert (st & (1 << 6)) != 0, "Expected safe_mode on bad CRC"
    assert (st & (1 << 9)) != 0, "Expected err_crc bit set"
    assert int(dut.cpu_hold_rst_o.value) == 1

    # 2. Boot timeout when flash stalls -> safe diagnostic fallback
    dut.flash_wait_i.value = 1
    await apb_write(dut, ADDR_BOOT_CTRL, (32 << 16) | (1 << 8) | 1)
    for _ in range(100):
        await RisingEdge(dut.pclk)
        st, _ = await apb_read(dut, ADDR_BOOT_STATUS)
        if st & (1 << 4):
            break
    dut.flash_wait_i.value = 0
    assert (st & (1 << 6)) != 0 and (st & (1 << 10)) != 0, f"Expected timeout safe fallback, st=0x{st:08x}"
    assert int(dut.safe_mode_o.value) == 1
    assert int(dut.cpu_hold_rst_o.value) == 1

    # Manual recovery via release_cpu_override bit [2]
    await apb_write(dut, ADDR_BOOT_CTRL, (4096 << 16) | (1 << 8) | (1 << 2))
    await RisingEdge(dut.pclk)
    assert int(dut.safe_mode_o.value) == 0
    assert int(dut.cpu_hold_rst_o.value) == 0


@cocotb.test()
async def test_bist_march_c_checkerboard_and_fault_detect(dut):
    cocotb.start_soon(Clock(dut.pclk, 40, unit="ns").start())
    await reset_dut(dut, boot_auto_en=0)

    # 1. Clean SRAM: run BOTH March-C- and Checkerboard (mode=2) over 32 words
    sram_ok = SramBistModel(dut, size=512)
    cocotb.start_soon(sram_ok.run())
    await apb_write(dut, ADDR_BIST_CTRL, (31 << 16) | (1 << 3) | (2 << 1) | 1)
    for _ in range(4000):
        await RisingEdge(dut.pclk)
        bst, _ = await apb_read(dut, ADDR_BIST_STATUS)
        if bst & (1 << 1):  # done
            break
    else:
        raise AssertionError("BIST did not finish")
    sram_ok.stop = True
    assert (bst & (1 << 2)) != 0 and (bst & (1 << 3)) == 0, f"Expected BIST pass, st=0x{bst:08x}"

    # 2. Faulty SRAM (bit 13 flipped at word 7): BIST must catch and report exact addr/exp/obs
    sram_bad = SramBistModel(dut, size=512, fault_addr=7, fault_xor=0x0000_2000)
    cocotb.start_soon(sram_bad.run())
    await apb_write(dut, ADDR_BIST_CTRL, (15 << 16) | (1 << 3) | (1 << 1) | 1)  # Checkerboard, stop_on_err
    for _ in range(2000):
        await RisingEdge(dut.pclk)
        bst, _ = await apb_read(dut, ADDR_BIST_STATUS)
        if bst & (1 << 1):
            break
    sram_bad.stop = True
    assert (bst & (1 << 3)) != 0 and (bst & (1 << 2)) == 0, f"Expected BIST fail, st=0x{bst:08x}"
    faddr, _ = await apb_read(dut, ADDR_BIST_FAIL_ADDR)
    fexp, _ = await apb_read(dut, ADDR_BIST_FAIL_EXP)
    fobs, _ = await apb_read(dut, ADDR_BIST_FAIL_OBS)
    assert faddr == 7, f"Expected fail addr 7, got {faddr}"
    assert (fexp ^ fobs) == 0x0000_2000, f"Expected diff 0x2000, got exp=0x{fexp:08x} obs=0x{fobs:08x}"


@cocotb.test()
async def test_wdt_reset_cause_latch_and_sw_reset(dut):
    cocotb.start_soon(Clock(dut.pclk, 40, unit="ns").start())
    await reset_dut(dut, boot_auto_en=0)

    rc, _ = await apb_read(dut, ADDR_RST_CAUSE)
    assert (rc & 0x1) == 1, "POR bit should be set after reset"

    # Pulse WDT reset, external reset, and bus timeout
    dut.wdt_reset_i.value = 1
    dut.wdt_irq_i.value = 1
    dut.ext_rst_i.value = 1
    dut.bus_timeout_i.value = 1
    await RisingEdge(dut.pclk)
    dut.wdt_reset_i.value = 0
    dut.ext_rst_i.value = 0
    dut.bus_timeout_i.value = 0
    await RisingEdge(dut.pclk)

    rc, _ = await apb_read(dut, ADDR_RST_CAUSE)
    assert (rc & 0x02) != 0, "WDT reset cause not latched"
    assert (rc & 0x08) != 0, "EXT reset cause not latched"
    assert (rc & 0x20) != 0, "WDT IRQ live bit missing"
    assert ((rc >> 8) & 0xFF) == 1, "WDT reset counter should be 1"
    assert ((rc >> 16) & 0xFF) == 1, "Bus timeout counter should be 1"

    # SW reset magic key
    await apb_write(dut, ADDR_SW_RST_CTRL, 0xA55A_5AA5)
    rc, _ = await apb_read(dut, ADDR_RST_CAUSE)
    assert (rc & 0x04) != 0, "SW reset cause not latched"

    # W1C clears sticky bits
    await apb_write(dut, ADDR_RST_CAUSE, 0x1F)
    rc, _ = await apb_read(dut, ADDR_RST_CAUSE)
    assert (rc & 0x1F) == 0, f"W1C failed to clear sticky cause bits: 0x{rc:08x}"


async def send_uart_8n1_byte(dut, byte_val, baud_div=4):
    # Start bit (0)
    dut.uart_tx_lb_i.value = 0
    for _ in range(baud_div):
        await RisingEdge(dut.pclk)
    # 8 data bits LSB first
    for bit in range(8):
        dut.uart_tx_lb_i.value = (byte_val >> bit) & 1
        for _ in range(baud_div):
            await RisingEdge(dut.pclk)
    # Stop bit (1)
    dut.uart_tx_lb_i.value = 1
    for _ in range(baud_div):
        await RisingEdge(dut.pclk)


@cocotb.test()
async def test_ai_tile_base_handoff_stat_and_uart_loopback(dut):
    cocotb.start_soon(Clock(dut.pclk, 40, unit="ns").start())
    await reset_dut(dut, boot_auto_en=0)

    # 1. AI_TILE_BASE default 0 and dynamic R/W + byte strobe update
    assert int(dut.ai_sram_tile_base_o.value) == 0
    val, err = await apb_read(dut, ADDR_AI_TILE_BASE)
    assert err == 0 and val == 0

    err = await apb_write(dut, ADDR_AI_TILE_BASE, 0x0000_5A3C, strb=0xF)
    assert err == 0
    await ReadOnly()
    assert int(dut.ai_sram_tile_base_o.value) == 0x5A3C
    await RisingEdge(dut.pclk)
    val, err = await apb_read(dut, ADDR_AI_TILE_BASE)
    assert err == 0 and val == 0x5A3C

    # Byte-lane 0 update only
    err = await apb_write(dut, ADDR_AI_TILE_BASE, 0x0000_00F1, strb=0x1)
    assert err == 0
    val, err = await apb_read(dut, ADDR_AI_TILE_BASE)
    assert err == 0 and val == 0x5AF1 and int(dut.ai_sram_tile_base_o.value) == 0x5AF1

    # 2. AI_HANDOFF_STAT live level + full + sticky W1C overflow + counter
    dut.ai_handoff_level_i.value = 8
    dut.ai_sample_ovf_i.value = 1
    await RisingEdge(dut.pclk)
    await RisingEdge(dut.pclk)
    dut.ai_sample_ovf_i.value = 0
    await RisingEdge(dut.pclk)

    hstat, err = await apb_read(dut, ADDR_AI_HANDOFF_STAT)
    assert err == 0
    assert (hstat & 0xF) == 8, f"Expected level 8, got {hstat:#x}"
    assert (hstat & (1 << 4)) != 0, "Expected full flag"
    assert (hstat & (1 << 5)) != 0, "Expected sticky ai_sample_ovf"
    assert ((hstat >> 8) & 0xFF) == 2, f"Expected ovf_cnt=2, got {hstat:#x}"
    assert ((hstat >> 16) & 0xFF) == 8, "Expected depth metadata=8"

    # W1C clear sticky flag [5] and W1P clear counter [7]
    dut.ai_handoff_level_i.value = 3
    await apb_write(dut, ADDR_AI_HANDOFF_STAT, (1 << 7) | (1 << 5))
    hstat, err = await apb_read(dut, ADDR_AI_HANDOFF_STAT)
    assert err == 0 and (hstat & 0xF) == 3
    assert (hstat & (1 << 4)) == 0 and (hstat & (1 << 5)) == 0
    assert ((hstat >> 8) & 0xFF) == 0

    # 3. UART DFT loopback 8N1 byte capture + edge counter
    await apb_write(dut, ADDR_DFT_CTRL, 0x0000_0005)  # dft_mode_en | uart_loopback
    await apb_write(dut, ADDR_UART_LOOPBACK_STAT, (1 << 31) | 4)  # clear + baud_div=4

    for b in (0xAA, 0x55, 0x3C):
        await send_uart_8n1_byte(dut, b, baud_div=4)

    for _ in range(4):
        await RisingEdge(dut.pclk)
    ustat, err = await apb_read(dut, ADDR_UART_LOOPBACK_STAT)
    assert err == 0
    assert (ustat & 0x1) == 1, "uart_loopback_o should be active"
    assert (ustat & (1 << 2)) != 0, "Expected uart_lb_activity"
    assert (ustat & (1 << 3)) != 0, "Expected uart_lb_byte_valid"
    assert ((ustat >> 4) & 0xF) == 3, f"Expected 3 captured bytes, stat=0x{ustat:08x}"
    assert ((ustat >> 8) & 0xFF) == 0x3C, f"Expected last_byte=0x3C, stat=0x{ustat:08x}"
    assert ((ustat >> 16) & 0xFFF) >= 16, f"Expected edge count >= 16, stat=0x{ustat:08x}"
    assert ((ustat >> 28) & 0xF) == 0, f"Unexpected framing errors: stat=0x{ustat:08x}"

    # Clear stats cleanly
    await apb_write(dut, ADDR_UART_LOOPBACK_STAT, 1 << 31)
    ustat, _ = await apb_read(dut, ADDR_UART_LOOPBACK_STAT)
    assert ((ustat >> 2) & 0x3FFFFFFF) == 0, f"Clear failed: 0x{ustat:08x}"
