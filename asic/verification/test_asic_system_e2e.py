"""Full End-to-End ASIC Non-AI Subsystem System Verification Testbench.

Proves the complete synchronous non-AI ASIC data & control pipeline inside
`asic_nonai_subsystem_top`:
  1. 5 biosignal channels (ch 0..4: EEG/ECG/EMG/SpO2/Temp) enabled via 8-bit
     `chan_mask = 0x1F` in `sensor_acq_ctrl` -> high-priority `sample_req_o`.
  2. ASIC-only `spi_tft_ctrl` pauses cleanly at pixel boundaries
     (`sample_grant` / `pix_pause` asserted while `tft_cs_n_o == 0`) with zero
     corrupted or dropped pixels across the full TFT frame.
  3. `uart_waveform_streamer` transmits real 8N1 CRC-8 waveform frames over
     `uart_stream_tx_o`, bit-sampled in simulation and decoded bit-for-bit by
     `firmware.sensors.display_uart_decoder.UartWaveformDecoder`, then logged
     and parsed through `firmware.sensors.host.protocol_parser` &
     `firmware.sensors.host.cli` into `<SCRATCH>` (zero repo writes).
  4. Real `ai_sample_valid_o` / `ai_sample_ready_i` backpressure across the
     8-deep synchronous handoff FIFO: zero drops within buffer depth, exact
     FIFO ordering under intermittent ready toggling, and sticky W1C
     `ai_sample_ovf` + overflow counter on deliberate overflow past depth 8.
  5. Full 16-bit AI APB3 64 KiB window (`0x10000..0x1FFFF` ->
     `ai_apb_paddr_o[15:0]`): CSR accesses (`0x0000`, `0x0228`) AND weight
     upload window (`0x8000`, `0xFFFC`), disjoint from non-AI peripherals
     (`0x0000..0x06FF`) and scratch SRAM (`0x1000..0x17FF`), plus dynamic
     `ai_sram_tile_base_o` driven by `asic_boot_diag_ctrl` CSR `0x44`.
  6. UART DFT loopback self-test (`UART_LOOPBACK_STAT` CSR `0x4C`) capturing
     real transitions and decoded 8N1 bytes with zero external pins.
"""
import json
import os
import struct
import sys
import tempfile
from pathlib import Path

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ReadOnly, RisingEdge

from firmware.sensors.display_uart_decoder import UartWaveformDecoder, crc8_poly07
from firmware.sensors.host import cli as host_cli
from firmware.sensors.host.protocol_parser import (
    MsgType,
    Provenance,
    StreamParser,
    encode_binary_frame,
    encode_text_event,
)

# Wishbone slave window offsets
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

# Boot/Diag CSR offsets
BOOT_RST_CAUSE      = 0x20
BOOT_DFT_CTRL       = 0x38
BOOT_AI_TILE_BASE   = 0x44
BOOT_AI_HANDOFF     = 0x48
BOOT_UART_LB_STAT   = 0x4C

# 5 biosignal channels (EEG=0, ECG=1, EMG=2, SpO2/PPG=3, Temp=4)
BIOSIGNAL_MASK_5CH = 0x1F


def _e2e_out_dir() -> Path:
    env_dir = os.environ.get("ASIC_E2E_OUT_DIR")
    base = Path(env_dir) if env_dir else (Path(tempfile.gettempdir()) / "asic_e2e_cli")
    base.mkdir(parents=True, exist_ok=True)
    return base


async def reset_top(dut):
    dut.wb_rst_i.value = 1
    dut.wbs_stb_i.value = 0
    dut.wbs_cyc_i.value = 0
    dut.wbs_we_i.value = 0
    dut.wbs_sel_i.value = 0
    dut.wbs_adr_i.value = 0
    dut.wbs_dat_i.value = 0
    dut.cfg_wb_timeout_i.value = 32
    dut.boot_auto_en_i.value = 0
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
    for _ in range(6):
        await RisingEdge(dut.wb_clk_i)
    dut.wb_rst_i.value = 0
    for _ in range(3):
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


class SpiTftMonitor:
    """Mode-0 4-line SPI TFT monitor verifying command/data bytes and CS continuity."""

    def __init__(self, dut):
        self.dut = dut
        self.events = []  # list of (dc, byte_val)
        self.ramwr_bytes = []
        self.in_ramwr = False
        self.ramwr_cs_glitch = False
        self.saw_pause_with_cs_low = False
        self.stop = False

    async def run(self):
        prev_sck = 0
        bit_cnt = 0
        cur_byte = 0
        cur_dc = 0
        while not self.stop:
            await RisingEdge(self.dut.wb_clk_i)
            await ReadOnly()
            cs_n = int(self.dut.tft_cs_n_o.value)
            sck = int(self.dut.tft_sck_o.value)
            dc = int(self.dut.tft_dc_o.value)
            mosi = int(self.dut.tft_mosi_o.value)

            if self.in_ramwr and cs_n == 1:
                if bit_cnt != 0:
                    self.ramwr_cs_glitch = True
                self.in_ramwr = False

            if self.in_ramwr and cs_n == 0 and int(self.dut.sensor_sample_req_o.value) == 1:
                self.saw_pause_with_cs_low = True

            if cs_n == 1:
                bit_cnt = 0
                cur_byte = 0
            elif prev_sck == 0 and sck == 1:
                if bit_cnt == 0:
                    cur_dc = dc
                cur_byte = ((cur_byte << 1) | mosi) & 0xFF
                bit_cnt += 1
                if bit_cnt == 8:
                    self.events.append((cur_dc, cur_byte))
                    if cur_dc == 0 and cur_byte == 0x2C:
                        self.in_ramwr = True
                    elif cur_dc == 1 and self.in_ramwr:
                        self.ramwr_bytes.append(cur_byte)
                    bit_cnt = 0
                    cur_byte = 0
            prev_sck = sck


class Uart8N1Monitor:
    """Bit-accurate 8N1 UART receiver sampling `dut.uart_stream_tx_o`."""

    def __init__(self, dut, baud_div=4):
        self.dut = dut
        self.baud_div = baud_div
        self.rx_bytes = bytearray()
        self.framing_errors = 0
        self.stop = False

    async def run(self):
        prev = 1
        while not self.stop:
            await RisingEdge(self.dut.wb_clk_i)
            await ReadOnly()
            tx = int(self.dut.uart_stream_tx_o.value)
            if prev == 1 and tx == 0:
                # Start bit detected: move to center of start bit
                for _ in range(self.baud_div // 2):
                    await RisingEdge(self.dut.wb_clk_i)
                await ReadOnly()
                if int(self.dut.uart_stream_tx_o.value) != 0:
                    prev = int(self.dut.uart_stream_tx_o.value)
                    continue
                val = 0
                for b in range(8):
                    for _ in range(self.baud_div):
                        await RisingEdge(self.dut.wb_clk_i)
                    await ReadOnly()
                    val |= (int(self.dut.uart_stream_tx_o.value) << b)
                # Stop bit
                for _ in range(self.baud_div):
                    await RisingEdge(self.dut.wb_clk_i)
                await ReadOnly()
                stop_bit = int(self.dut.uart_stream_tx_o.value)
                if stop_bit == 1:
                    self.rx_bytes.append(val)
                else:
                    self.framing_errors += 1
                prev = stop_bit
            else:
                prev = tx


@cocotb.test()
async def test_e2e_5ch_biosignal_tft_priority_uart_decoder_and_host_cli(dut):
    """Full 5-channel biosignal E2E: sensor_acq_ctrl -> TFT pause + UART -> decoder -> host CLI."""
    cocotb.start_soon(Clock(dut.wb_clk_i, 40, unit="ns").start())
    await reset_top(dut)

    baud_div = 4
    tft_mon = SpiTftMonitor(dut)
    uart_mon = Uart8N1Monitor(dut, baud_div=baud_div)
    cocotb.start_soon(tft_mon.run())
    cocotb.start_soon(uart_mon.run())

    # 1. Wait for ASIC-only SPI TFT init_done
    for _ in range(600):
        await RisingEdge(dut.wb_clk_i)
        _, _, tst = await wb_rw(dut, BASE_TFT + 0x00)
        if tst & 0x02:
            break
    else:
        raise AssertionError("ASIC SPI TFT did not finish init")

    # 2. Configure UART waveform streamer (en | stream_en | pause_en | irq_en, baud_div=4)
    await wb_rw(dut, BASE_UART + 0x08, we=1, data=baud_div)
    await wb_rw(dut, BASE_UART + 0x00, we=1, data=0x0F)

    # 3. Configure sensor_acq_ctrl with 8-bit chan_mask=0x1F (ch 0..4: EEG/ECG/EMG/SpO2/Temp)
    await wb_rw(dut, BASE_ACQ + 0x10, we=1, data=((0x8000 << 16) | 0x7FFF))
    await wb_rw(dut, BASE_ACQ + 0x00, we=1, data=(BIOSIGNAL_MASK_5CH << 4) | 0x07)
    _, _, acq_ctrl_rb = await wb_rw(dut, BASE_ACQ + 0x00)
    assert ((acq_ctrl_rb >> 4) & 0xFF) == BIOSIGNAL_MASK_5CH, (
        f"Expected 8-bit chan_mask=0x1F, read back 0x{acq_ctrl_rb:08x}"
    )

    # 4. Launch a 2x4 (8-pixel) RGB565 TFT frame so TFT stays actively streaming
    #    across all 5 biosignal priority-preemption interrupts
    expected_pixels = [0xF800, 0x07E0, 0x001F, 0xFFE0, 0xF81F, 0x07FF, 0xA55A, 0x5AA5]
    await wb_rw(dut, BASE_TFT + 0x04, we=1, data=(1 << 16) | 0)  # x0=0, x1=1
    await wb_rw(dut, BASE_TFT + 0x08, we=1, data=(3 << 16) | 0)  # y0=0, y1=3
    await wb_rw(dut, BASE_TFT + 0x0C, we=1, data=1)  # win_valid

    # Stream first 2 pixels into TFT
    for pix in expected_pixels[:2]:
        for _ in range(300):
            _, _, tst = await wb_rw(dut, BASE_TFT + 0x00)
            if tst & (1 << 4):  # pix_ready
                break
        await wb_rw(dut, BASE_TFT + 0x10, we=1, data=pix)

    # 5. Deliver 5 biosignal samples (ch 0..4, signed positive & negative values) while TFT is busy!
    #    EEG=ch0, ECG=ch1, EMG=ch2, SpO2/PPG=ch3, Temp=ch4
    biosig_samples = [
        (0,  1250),   # EEG (+1250)
        (1, -2048),   # ECG (-2048)
        (2,  4095),   # EMG (+4095)
        (3,   980),   # SpO2/PPG (98.0%)
        (4,   368),   # Temp (36.8 C x10)
    ]

    ai_captured = []
    saw_tft_grant_pause = False

    async def ai_consumer():
        while len(ai_captured) < len(biosig_samples):
            await RisingEdge(dut.wb_clk_i)
            await ReadOnly()
            if int(dut.ai_sample_valid_o.value) and int(dut.ai_sample_ready_i.value):
                ai_captured.append(
                    (int(dut.ai_sample_ch_o.value), int(dut.ai_sample_data_o.value))
                )

    ai_task = cocotb.start_soon(ai_consumer())

    for idx, (ch, sval) in enumerate(biosig_samples):
        u16 = sval & 0xFFFF
        dut.sensor_drdy_i.value = 1
        # Wait for high-priority sample_req_o AND TFT pixel-boundary pause/grant
        for _ in range(400):
            await RisingEdge(dut.wb_clk_i)
            if int(dut.sensor_sample_req_o.value) == 1:
                _, _, tst = await wb_rw(dut, BASE_TFT + 0x00)
                if (tst & (1 << 5)) and (tst & (1 << 6)):  # sample_grant & pix_pause
                    saw_tft_grant_pause = True
                    assert int(dut.tft_cs_n_o.value) == 0, "TFT CS must stay low during pixel pause!"
                    break
                if (tst & 1) == 0:
                    break
        dut.sensor_drdy_i.value = 0
        dut.sensor_sample_ch_i.value = ch
        dut.sensor_sample_data_i.value = u16
        dut.sensor_sample_valid_i.value = 1
        await RisingEdge(dut.wb_clk_i)
        dut.sensor_sample_valid_i.value = 0
        await RisingEdge(dut.wb_clk_i)

        # Interleave remaining TFT pixels between sensor bursts
        if idx + 2 < len(expected_pixels):
            for _ in range(300):
                _, _, tst = await wb_rw(dut, BASE_TFT + 0x00)
                if tst & (1 << 4):  # pix_ready
                    break
            await wb_rw(dut, BASE_TFT + 0x10, we=1, data=expected_pixels[idx + 2])

    await ai_task
    assert saw_tft_grant_pause, "Expected TFT to assert sample_grant & pix_pause while CS stayed low"
    assert tft_mon.saw_pause_with_cs_low, "Monitor did not observe CS low during sample_req pause"

    # Push the final remaining pixel (pixel 7) to finish the 2x4 frame cleanly
    for pix in expected_pixels[2 + len(biosig_samples):]:
        for _ in range(300):
            _, _, tst = await wb_rw(dut, BASE_TFT + 0x00)
            if tst & (1 << 4):  # pix_ready
                break
        await wb_rw(dut, BASE_TFT + 0x10, we=1, data=pix)

    # Wait for TFT frame_done
    for _ in range(500):
        await RisingEdge(dut.wb_clk_i)
        _, _, tst = await wb_rw(dut, BASE_TFT + 0x00)
        if tst & (1 << 2):  # frame_done_sticky
            break
    else:
        raise AssertionError("TFT frame did not complete after priority pauses")

    # Verify EVERY TFT pixel arrived bit-for-bit intact (zero corruption!)
    exp_tft_bytes = []
    for p in expected_pixels:
        exp_tft_bytes.extend([(p >> 8) & 0xFF, p & 0xFF])
    assert not tft_mon.ramwr_cs_glitch, "Mid-byte CS glitch detected during TFT pause!"
    assert tft_mon.ramwr_bytes == exp_tft_bytes, (
        f"TFT pixel stream corrupted: got {tft_mon.ramwr_bytes} vs exp {exp_tft_bytes}"
    )

    # Verify all 5 biosignal samples landed in sensor_acq_ctrl FIFO (including ch 4 = Temp!)
    _, _, flvl = await wb_rw(dut, BASE_ACQ + 0x20)
    assert (flvl & 0xFFFF) == 5, f"Expected 5 samples in sensor_acq FIFO, got {flvl:#x}"
    for exp_ch, exp_s in biosig_samples:
        _, _, word = await wb_rw(dut, BASE_ACQ + 0x14)
        got_s = word & 0xFFFF
        got_ch = (word >> 16) & 0xF
        assert got_ch == exp_ch and got_s == (exp_s & 0xFFFF), (
            f"ACQ FIFO mismatch: got (ch={got_ch}, 0x{got_s:04x}) vs ({exp_ch}, 0x{exp_s & 0xFFFF:04x})"
        )

    # Verify AI handoff received all 5 samples identically
    assert ai_captured == [(ch, s & 0xFFFF) for ch, s in biosig_samples], (
        f"AI handoff mismatch: {ai_captured}"
    )

    # 6. Wait for all 5 UART 7-byte CRC-8 frames (35 bytes) and decode via display_uart_decoder.py
    for _ in range(2500):
        await RisingEdge(dut.wb_clk_i)
        if len(uart_mon.rx_bytes) >= 5 * 7:
            break
    else:
        raise AssertionError(f"Expected 35 UART bytes, got {len(uart_mon.rx_bytes)}")

    tft_mon.stop = True
    uart_mon.stop = True
    assert uart_mon.framing_errors == 0, f"UART framing errors: {uart_mon.framing_errors}"

    decoder = UartWaveformDecoder()
    decoded = decoder.feed(bytes(uart_mon.rx_bytes))
    assert len(decoded) == 5, f"Expected 5 decoded UART frames, got {len(decoded)}"
    assert decoder.stats.crc_errors == 0 and decoder.stats.seq_gaps == 0
    for idx, (frame, (exp_ch, exp_s)) in enumerate(zip(decoded, biosig_samples)):
        assert frame.seq == idx, f"Expected seq {idx}, got {frame.seq}"
        assert frame.channel == exp_ch, f"Expected ch {exp_ch}, got {frame.channel}"
        assert frame.sample_i16 == exp_s, f"Expected sample {exp_s}, got {frame.sample_i16}"

    # 7. Log & parse the decoded simulation frames through firmware.sensors.host.protocol_parser + cli
    out_dir = _e2e_out_dir()
    ch_to_msg = {
        0: MsgType.SENSOR_EEG,
        1: MsgType.SENSOR_ECG,
        2: MsgType.SENSOR_EMG,
    }
    host_stream = bytearray()
    host_stream.extend(
        encode_text_event(
            {"reason": "cold_boot", "CHIP": "0x48435331", "CHANNELS": 5},
            timestamp_us=1000,
            tag="AE350 HealthCare SoC ASIC-E2E ready",
        )
    )
    bin_seq = 0
    for f in decoded:
        if f.channel in ch_to_msg:
            payload = struct.pack("<iB", f.sample_i16, f.status_flags & 0xFF)
            host_stream.extend(encode_binary_frame(ch_to_msg[f.channel], bin_seq, 2000 + bin_seq * 100, payload))
            bin_seq += 1
    # Pack SpO2 (ch3) + Temp (ch4) into SENSOR_VITALS
    vitals_payload = struct.pack("<HHB", decoded[3].sample_u16, decoded[4].sample_u16, 0)
    host_stream.extend(encode_binary_frame(MsgType.SENSOR_VITALS, bin_seq, 2500, vitals_payload))

    replay_bin = out_dir / "asic_e2e_stream.bin"
    replay_bin.write_bytes(bytes(host_stream))

    # Direct protocol_parser verification
    sp = StreamParser(mode="auto")
    parsed_evs = sp.feed(bytes(host_stream), host_monotonic_s=0.0)
    sp_stats = sp.stats()
    assert sp_stats.frames_ok == 4 and sp_stats.text_lines_ok == 1
    assert sp_stats.crc_errors == 0 and sp_stats.packet_loss_count == 0
    assert any(e.fields.get("channel") == "EEG" and e.fields.get("sample") == 1250 for e in parsed_evs)
    assert any(e.fields.get("channel") == "ECG" and e.fields.get("sample") == -2048 for e in parsed_evs)
    assert any(e.fields.get("channel") == "EMG" and e.fields.get("sample") == 4095 for e in parsed_evs)
    assert any(e.fields.get("channel") == "VITALS" and e.fields.get("spo2") == 980 for e in parsed_evs)

    # Host CLI replay capture + parse into <SCRATCH>
    cap_dir = out_dir / "cli_capture"
    rc_cap = host_cli.main(
        ["capture", "--replay", str(replay_bin), "--provenance", Provenance.SIMULATION.value, "--out-dir", str(cap_dir)]
    )
    assert rc_cap == 0, f"host_cli capture failed rc={rc_cap}"
    parse_dir = out_dir / "cli_parse"
    rc_prs = host_cli.main(["parse", "--input", str(replay_bin), "--out-dir", str(parse_dir)])
    assert rc_prs == 0, f"host_cli parse failed rc={rc_prs}"
    parsed_json = json.loads((parse_dir / "parsed_events.json").read_text(encoding="utf-8"))
    assert parsed_json["stats"]["frames_ok"] == 4
    assert parsed_json["stats"]["crc_errors"] == 0


@cocotb.test()
async def test_e2e_ai_backpressure_overflow_64k_window_and_uart_dft_loopback(dut):
    """Verify AI 8-deep backpressure & overflow, 64 KiB AI APB window, AI_TILE_BASE, and UART DFT loopback."""
    cocotb.start_soon(Clock(dut.wb_clk_i, 40, unit="ns").start())
    await reset_top(dut)

    # Mock AI slave across full 16-bit address space (0x0000..0xFFFF)
    ai_mem = {0x0000: 0x4249_4F33, 0x0228: 0x0000_0001}

    async def ai_slave():
        while True:
            await RisingEdge(dut.wb_clk_i)
            if int(dut.ai_apb_psel_o.value):
                addr = int(dut.ai_apb_paddr_o.value)
                dut.ai_apb_pready_i.value = 1
                dut.ai_apb_pslverr_i.value = 0
                if int(dut.ai_apb_penable_o.value) and int(dut.ai_apb_pwrite_o.value):
                    pstrb = int(dut.ai_apb_pstrb_o.value)
                    cur = ai_mem.get(addr, 0)
                    wdata = int(dut.ai_apb_pwdata_o.value)
                    for b in range(4):
                        if (pstrb >> b) & 1:
                            m = 0xFF << (8 * b)
                            cur = (cur & ~m) | (wdata & m)
                    ai_mem[addr] = cur
                else:
                    dut.ai_apb_prdata_i.value = ai_mem.get(addr, 0)
            else:
                dut.ai_apb_pready_i.value = 1
                dut.ai_apb_pslverr_i.value = 0

    cocotb.start_soon(ai_slave())

    # 1. Verify full 16-bit AI APB window (CSRs 0x0000, 0x0228 + weight upload 0x8000, 0xFFFC)
    for offset, val in [
        (0x0000, 0x4249_4F33),
        (0x0228, 0x1357_2468),
        (0x8000, 0xA5A5_8000),
        (0xC124, 0x5A5A_C124),
        (0xFFFC, 0xDEAD_BEEF),
    ]:
        ack, err, _ = await wb_rw(dut, BASE_AI + offset, we=1, data=val)
        assert ack == 1 and err == 0
        ack, err, rb = await wb_rw(dut, BASE_AI + offset)
        assert ack == 1 and err == 0 and rb == val, f"AI @0x{offset:04x}: got 0x{rb:08x}"

    # Verify non-AI scratch SRAM & old Slot 7 isolation
    ack, err, _ = await wb_rw(dut, BASE_SRAM + 0x10, we=1, data=0x9988_7766)
    assert ack == 1 and err == 0
    ack, err, srb = await wb_rw(dut, BASE_SRAM + 0x10)
    assert ack == 1 and err == 0 and srb == 0x9988_7766
    ack, err, _ = await wb_rw(dut, 0x3000_0700)
    assert ack == 0 and err == 1, "0x3000_0700 must be unmapped (disjoint from 64 KiB AI window)"

    # 2. Verify dynamic AI_TILE_BASE CSR -> ai_sram_tile_base_o
    for tb_val in (0x0000, 0x1234, 0x5A80, 0x7FFF):
        ack, err, _ = await wb_rw(dut, BASE_BOOT + BOOT_AI_TILE_BASE, we=1, data=tb_val)
        assert ack == 1 and err == 0
        assert int(dut.ai_sram_tile_base_o.value) == tb_val
        _, _, tb_rb = await wb_rw(dut, BASE_BOOT + BOOT_AI_TILE_BASE)
        assert tb_rb == tb_val

    # 3. Real AI backpressure: stall ai_sample_ready_i = 0, push 8 samples -> 0 drops,
    #    verify AXI-Stream head stability, drain with intermittent ready toggling,
    #    then push 10 samples while stalled -> verify sticky ai_sample_ovf & ovf_cnt == 2
    for _ in range(600):
        await RisingEdge(dut.wb_clk_i)
        _, _, tst = await wb_rw(dut, BASE_TFT + 0x00)
        if tst & 0x02:
            break
    else:
        raise AssertionError("SPI TFT did not finish init")

    await wb_rw(dut, BASE_ACQ + 0x10, we=1, data=((0x8000 << 16) | 0x7FFF))
    await wb_rw(dut, BASE_ACQ + 0x00, we=1, data=(BIOSIGNAL_MASK_5CH << 4) | 0x01)

    async def inject_sensor_sample(ch, data_u16):
        dut.sensor_drdy_i.value = 1
        for _ in range(12):
            await RisingEdge(dut.wb_clk_i)
            if int(dut.sensor_sample_req_o.value) == 1:
                break
        dut.sensor_drdy_i.value = 0
        dut.sensor_sample_ch_i.value = ch
        dut.sensor_sample_data_i.value = data_u16
        dut.sensor_sample_valid_i.value = 1
        await RisingEdge(dut.wb_clk_i)
        dut.sensor_sample_valid_i.value = 0
        await RisingEdge(dut.wb_clk_i)

    dut.ai_sample_ready_i.value = 0
    batch_8 = [(i % 5, (0x2000 + i * 0x101) & 0xFFFF) for i in range(8)]
    for idx, (ch, data_u16) in enumerate(batch_8):
        await inject_sensor_sample(ch, data_u16)
        await ReadOnly()
        # Head sample (batch_8[0]) must stay rock-solid while stalled!
        assert int(dut.ai_sample_valid_o.value) == 1
        assert int(dut.ai_sample_ch_o.value) == batch_8[0][0]
        assert int(dut.ai_sample_data_o.value) == batch_8[0][1]
        await RisingEdge(dut.wb_clk_i)

    _, _, hstat = await wb_rw(dut, BASE_BOOT + BOOT_AI_HANDOFF)
    assert (hstat & 0xF) == 8, f"Expected level=8, stat=0x{hstat:08x}"
    assert (hstat & (1 << 4)) != 0, "Expected full=1"
    assert (hstat & (1 << 5)) == 0, f"Unexpected ovf within depth 8: 0x{hstat:08x}"

    # Drain with intermittent ready (1, 0, 1, 0, ...)
    drained = []
    for cycle in range(30):
        dut.ai_sample_ready_i.value = 1 if (cycle % 2 == 0) else 0
        await ReadOnly()
        if int(dut.ai_sample_valid_o.value) and int(dut.ai_sample_ready_i.value):
            drained.append((int(dut.ai_sample_ch_o.value), int(dut.ai_sample_data_o.value)))
        await RisingEdge(dut.wb_clk_i)
        if len(drained) == 8:
            break
    assert drained == batch_8, f"FIFO order mismatch under backpressure: {drained} vs {batch_8}"

    # Deliberately overflow: stall and push 10 samples (8 kept + 2 overflowed)
    dut.ai_sample_ready_i.value = 0
    batch_10 = [(i % 5, (0x3000 + i * 0x11) & 0xFFFF) for i in range(10)]
    for ch, data_u16 in batch_10:
        await inject_sensor_sample(ch, data_u16)

    _, _, hstat = await wb_rw(dut, BASE_BOOT + BOOT_AI_HANDOFF)
    assert (hstat & 0xF) == 8, f"Expected full level=8, stat=0x{hstat:08x}"
    assert (hstat & (1 << 5)) != 0, f"Expected sticky ai_sample_ovf=1, stat=0x{hstat:08x}"
    assert ((hstat >> 8) & 0xFF) == 2, f"Expected ovf_cnt=2, stat=0x{hstat:08x}"

    # Drain first 8 preserved intact, then W1C clear overflow flag & counter
    dut.ai_sample_ready_i.value = 1
    drained_ovf = []
    for _ in range(16):
        await ReadOnly()
        if int(dut.ai_sample_valid_o.value):
            drained_ovf.append((int(dut.ai_sample_ch_o.value), int(dut.ai_sample_data_o.value)))
        await RisingEdge(dut.wb_clk_i)
        if len(drained_ovf) == 8:
            break
    assert drained_ovf == batch_10[:8], f"Overflow corrupted buffered head samples: {drained_ovf}"

    await wb_rw(dut, BASE_BOOT + BOOT_AI_HANDOFF, we=1, data=(1 << 7) | (1 << 5))
    _, _, hstat = await wb_rw(dut, BASE_BOOT + BOOT_AI_HANDOFF)
    assert (hstat & 0x3F) == 0 and ((hstat >> 8) & 0xFF) == 0, f"W1C clear failed: 0x{hstat:08x}"

    # 4. UART DFT loopback end-to-end self-test (zero external pins)
    baud_div = 4
    await wb_rw(dut, BASE_BOOT + BOOT_DFT_CTRL, we=1, data=0x0000_0005)  # dft_mode_en | uart_lb
    await wb_rw(dut, BASE_BOOT + BOOT_UART_LB_STAT, we=1, data=(1 << 31) | baud_div)
    await wb_rw(dut, BASE_UART + 0x08, we=1, data=baud_div)
    await wb_rw(dut, BASE_UART + 0x00, we=1, data=0x31)  # en | fifo_clr | cnt_clr
    await wb_rw(dut, BASE_UART + 0x00, we=1, data=0x01)  # en

    # Transmit a known sample (seq=0, flags=0x5, ch=0x4, sample=0xABCD)
    # Last byte of 7-byte frame is CRC-8([0x00, 0x54, 0xCD, 0xAB])
    exp_last_crc = crc8_poly07([0x00, 0x54, 0xCD, 0xAB])
    await wb_rw(dut, BASE_UART + 0x0C, we=1, data=(0x54 << 16) | 0xABCD)

    for _ in range(500):
        await RisingEdge(dut.wb_clk_i)
        _, _, ustat = await wb_rw(dut, BASE_BOOT + BOOT_UART_LB_STAT)
        if ((ustat >> 4) & 0xF) >= 7:
            break
    else:
        raise AssertionError(f"UART DFT loopback missed 7-byte frame: stat=0x{ustat:08x}")

    assert (ustat & 0x0D) == 0x0D, f"Expected lb_en+activity+byte_valid: 0x{ustat:08x}"
    assert ((ustat >> 4) & 0xF) == 7, f"Expected 7 bytes, got 0x{ustat:08x}"
    assert ((ustat >> 8) & 0xFF) == exp_last_crc, (
        f"Expected last captured byte=0x{exp_last_crc:02x}, got 0x{(ustat >> 8) & 0xFF:02x}"
    )
    assert ((ustat >> 16) & 0xFFF) >= 24, f"Expected >=24 TX edges, got 0x{ustat:08x}"
    assert ((ustat >> 28) & 0xF) == 0, f"Unexpected framing errors: 0x{ustat:08x}"


@cocotb.test()
async def test_e2e_analog_slot8_sar_adc_to_acq_uart_and_ai_handoff(dut):
    """E2E: Wishbone -> APB Slot 8 (AFE/PGA/LDO/Bypass + SAR ADC) -> sensor_acq_ctrl -> UART & AI FIFO."""
    cocotb.start_soon(Clock(dut.wb_clk_i, 40, unit="ns").start())
    await reset_top(dut)

    baud_div = 4
    uart_mon = Uart8N1Monitor(dut, baud_div=baud_div)
    cocotb.start_soon(uart_mon.run())

    # Wait for TFT init_done so priority arbiter grants immediately
    for _ in range(600):
        await RisingEdge(dut.wb_clk_i)
        _, _, tst = await wb_rw(dut, BASE_TFT + 0x00)
        if tst & 0x02:
            break
    else:
        raise AssertionError("ASIC SPI TFT did not finish init")

    # Configure UART streamer & sensor_acq_ctrl (channel mask 0x1F)
    await wb_rw(dut, BASE_UART + 0x08, we=1, data=baud_div)
    await wb_rw(dut, BASE_UART + 0x00, we=1, data=0x0F)
    await wb_rw(dut, BASE_ACQ + 0x10, we=1, data=((0x8000 << 16) | 0x7FFF))
    await wb_rw(dut, BASE_ACQ + 0x00, we=1, data=(BIOSIGNAL_MASK_5CH << 4) | 0x03)

    # Program AFE_CTRL: afe_en=1, pga_gain_sel=0 (40dB ECG), rld_en=1, afe_bypass=0,
    # ldo_en=1, bias_en=1, adc_ch_id=1 (ECG), adc_to_acq_en=1
    afe_cfg = (1 << 12) | (1 << 8) | (1 << 7) | (1 << 6) | (1 << 2) | 1
    ack, err, aid = await wb_rw(dut, BASE_ANALOG + 0x14)
    assert ack == 1 and err == 0 and aid == 0x414E_4131
    ack, err, _ = await wb_rw(dut, BASE_ANALOG + 0x00, we=1, data=afe_cfg)
    assert ack == 1 and err == 0
    assert int(dut.ana_afe_en_o.value) == 1
    assert int(dut.ana_ldo_en_o.value) == 1
    assert int(dut.ana_bias_en_o.value) == 1
    assert int(dut.ana_afe_bypass_o.value) == 0
    assert int(dut.ana_afe_bypass_n_o.value) == 1

    # Mock SAR ADC delivering 3 12-bit codes when triggered by ana_adc_start_o
    adc_codes = [0x123, 0x456, 0x7AB]
    expected_u16 = [(c << 4) & 0xFFFF for c in adc_codes]
    adc_clk_edges = 0
    ai_captured = []

    async def ai_consumer():
        while len(ai_captured) < len(adc_codes):
            await RisingEdge(dut.wb_clk_i)
            await ReadOnly()
            if int(dut.ai_sample_valid_o.value) and int(dut.ai_sample_ready_i.value):
                ai_captured.append((int(dut.ai_sample_ch_o.value), int(dut.ai_sample_data_o.value)))

    async def adc_clk_watcher():
        nonlocal adc_clk_edges
        prev = int(dut.ana_adc_clk_o.value)
        while len(ai_captured) < len(adc_codes):
            await RisingEdge(dut.wb_clk_i)
            await ReadOnly()
            cur = int(dut.ana_adc_clk_o.value)
            if cur != prev:
                adc_clk_edges += 1
                prev = cur

    ai_task = cocotb.start_soon(ai_consumer())
    clk_task = cocotb.start_soon(adc_clk_watcher())

    # Trigger 3 sequential conversions (en=1, start=1, adc_irq_en=1, fault_irq_en=1, div=2)
    adc_ctrl_start = (2 << 8) | (1 << 4) | (1 << 3) | (1 << 1) | 1
    for code in adc_codes:
        await wb_rw(dut, BASE_ANALOG + 0x04, we=1, data=adc_ctrl_start)
        for _ in range(4):
            await RisingEdge(dut.wb_clk_i)
        dut.ana_adc_data_i.value = code
        dut.ana_adc_eoc_i.value = 1
        for _ in range(4):
            await RisingEdge(dut.wb_clk_i)
        dut.ana_adc_eoc_i.value = 0
        # Allow sensor_acq_ctrl sync + handoff to drain cleanly before next sample
        for _ in range(12):
            await RisingEdge(dut.wb_clk_i)
        _, _, d = await wb_rw(dut, BASE_ANALOG + 0x08)
        assert (d & 0xFFF) == code, f"ADC_DATA mismatch: got 0x{d:08x}, exp 0x{code:03x}"

    await ai_task
    await clk_task
    assert adc_clk_edges >= 10, f"Expected ana_adc_clk_o toggling, got {adc_clk_edges} edges"

    # Verify AI handoff received all 3 left-aligned samples on ch=1
    assert ai_captured == [(1, s) for s in expected_u16], f"AI handoff got {ai_captured}"

    # Verify sensor_acq_ctrl FIFO received all 3 samples on ch=1
    _, _, flvl = await wb_rw(dut, BASE_ACQ + 0x20)
    assert (flvl & 0xFFFF) == 3, f"Expected 3 samples in acq FIFO, got {flvl:#x}"
    for exp_s in expected_u16:
        _, _, word = await wb_rw(dut, BASE_ACQ + 0x14)
        assert ((word >> 16) & 0xF) == 1 and (word & 0xFFFF) == exp_s

    # Verify UART waveform streamer emitted 3 valid CRC-8 frames matching ADC codes
    for _ in range(1500):
        await RisingEdge(dut.wb_clk_i)
        if len(uart_mon.rx_bytes) >= 3 * 7:
            break
    else:
        raise AssertionError(f"Expected 21 UART bytes, got {len(uart_mon.rx_bytes)}")
    uart_mon.stop = True
    assert uart_mon.framing_errors == 0
    dec = UartWaveformDecoder()
    frames = dec.feed(bytes(uart_mon.rx_bytes))
    assert len(frames) == 3 and dec.stats.crc_errors == 0 and dec.stats.seq_gaps == 0
    for f, exp_s in zip(frames, expected_u16):
        assert f.channel == 1 and f.sample_u16 == exp_s

    # Verify analog fault sticky -> ana_irq_o -> W1C clear
    dut.ana_clip_flag_i.value = 1
    dut.ana_por_ok_i.value = 0
    for _ in range(6):
        await RisingEdge(dut.wb_clk_i)
    assert int(dut.ana_irq_o.value) == 1
    _, _, st = await wb_rw(dut, BASE_ANALOG + 0x0C)
    assert (st & 0x50) == 0x50, f"Expected clip+por_drop stickies, got 0x{st:08x}"
    await wb_rw(dut, BASE_ANALOG + 0x0C, we=1, data=0x50)
    for _ in range(3):
        await RisingEdge(dut.wb_clk_i)
    assert int(dut.ana_irq_o.value) == 0
