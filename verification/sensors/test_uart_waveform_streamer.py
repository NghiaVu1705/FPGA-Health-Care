"""cocotb verification suite for rtl/display/uart_waveform_streamer.v.

Covers:
  - Bit-level 8N1 UART RX monitor checking start bit, 8 LSB-first data bits,
    stop bit integrity, and exact baud-divider bit timing.
  - CRC-8/SMBUS (poly 0x07) verification and host Python decoder round-trip
    parity (`firmware/sensors/display_uart_decoder.py`).
  - APB3 register read/write, W1C status bits, unmapped address pslverr,
    TX_SAMPLE manual injection, FRAME_COUNT, DROP_COUNT, SEQ_NUM, and cnt_clr.
  - Hardware streaming sample burst (`sample_valid_i`) + 16-entry FIFO
    buffering + overflow drop accounting + FIFO clear.
  - `priority_pause_i` yielding: verifies in-flight byte finishes stop bit
    cleanly without corruption, stream pauses with `uart_tx_o == 1` and
    `STATUS[4] == 1` while `priority_pause_i == 1`, samples keep buffering,
    and stream resumes seamlessly with zero lost/corrupted frames.
  - Mid-frame reset recovery (`presetn` asserted mid-byte -> clean idle).
"""

from __future__ import annotations

import sys
from pathlib import Path

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "verification") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "verification"))

from coverage.functional_coverage import cover
from firmware.sensors.display_uart_decoder import (
    FRAME_LEN,
    UartWaveformDecoder,
    crc8_poly07,
    encode_frame,
)

# Register map offsets
ADDR_CTRL = 0x00
ADDR_STATUS = 0x04
ADDR_BAUD_DIV = 0x08
ADDR_TX_SAMPLE = 0x0C
ADDR_FRAME_COUNT = 0x10
ADDR_DROP_COUNT = 0x14
ADDR_SEQ_NUM = 0x18

CTRL_EN = 1 << 0
CTRL_STREAM_EN = 1 << 1
CTRL_PAUSE_EN = 1 << 2
CTRL_IRQ_EN = 1 << 3
CTRL_FIFO_CLR = 1 << 4
CTRL_CNT_CLR = 1 << 5

STATUS_BUSY = 1 << 0
STATUS_FRAME_DONE_IRQ = 1 << 1
STATUS_FIFO_EMPTY = 1 << 2
STATUS_FIFO_FULL = 1 << 3
STATUS_PAUSED = 1 << 4
STATUS_DROP_STICKY = 1 << 5


async def init_signals(dut):
    dut.presetn.value = 0
    dut.psel.value = 0
    dut.penable.value = 0
    dut.pwrite.value = 0
    dut.paddr.value = 0
    dut.pwdata.value = 0
    dut.sample_valid_i.value = 0
    dut.sample_data_i.value = 0
    dut.sample_ch_i.value = 0
    dut.tech_status_i.value = 0
    dut.priority_pause_i.value = 0


async def reset_dut(dut, cycles=5):
    await init_signals(dut)
    for _ in range(cycles):
        await RisingEdge(dut.pclk)
    dut.presetn.value = 1
    await RisingEdge(dut.pclk)


async def apb_write(dut, addr, data, expect_err=False):
    await FallingEdge(dut.pclk)
    dut.psel.value = 1
    dut.penable.value = 0
    dut.pwrite.value = 1
    dut.paddr.value = addr
    dut.pwdata.value = data & 0xFFFFFFFF
    await RisingEdge(dut.pclk)
    await FallingEdge(dut.pclk)
    dut.penable.value = 1
    await RisingEdge(dut.pclk)
    err = int(dut.pslverr.value)
    assert int(dut.pready.value) == 1
    assert err == (1 if expect_err else 0), (hex(addr), err, expect_err)
    await FallingEdge(dut.pclk)
    dut.psel.value = 0
    dut.penable.value = 0
    dut.pwrite.value = 0


async def apb_read(dut, addr, expect_err=False):
    await FallingEdge(dut.pclk)
    dut.psel.value = 1
    dut.penable.value = 0
    dut.pwrite.value = 0
    dut.paddr.value = addr
    await RisingEdge(dut.pclk)
    await FallingEdge(dut.pclk)
    dut.penable.value = 1
    await RisingEdge(dut.pclk)
    val = int(dut.prdata.value)
    err = int(dut.pslverr.value)
    assert int(dut.pready.value) == 1
    assert err == (1 if expect_err else 0), (hex(addr), err, expect_err)
    await FallingEdge(dut.pclk)
    dut.psel.value = 0
    dut.penable.value = 0
    return val


async def uart_rx_monitor(dut, baud_div, rx_bytes, rx_events, errors, active_flag):
    """Bit-accurate 8N1 UART receiver sampling uart_tx_o on every pclk cycle."""
    cycle = 0
    state = "IDLE"
    timer = 0
    bit_idx = 0
    cur_byte = 0
    start_cycle = 0
    prev_tx = 1

    while True:
        await FallingEdge(dut.pclk)
        cycle += 1
        if int(dut.presetn.value) == 0:
            state = "IDLE"
            prev_tx = 1
            active_flag[0] = False
            continue
        tx = int(dut.uart_tx_o.value)

        if state == "IDLE":
            active_flag[0] = False
            if prev_tx == 1 and tx == 0:
                state = "START"
                start_cycle = cycle
                # Sample each bit near its center (baud_div // 2 cycles in).
                timer = baud_div // 2
                active_flag[0] = True
        elif state == "START":
            if timer == 0:
                if tx != 0:
                    errors.append((cycle, "false_start_bit"))
                    state = "IDLE"
                else:
                    state = "DATA"
                    bit_idx = 0
                    cur_byte = 0
                    timer = baud_div - 1
            else:
                timer -= 1
        elif state == "DATA":
            if timer == 0:
                cur_byte |= (tx & 1) << bit_idx
                bit_idx += 1
                if bit_idx == 8:
                    state = "STOP"
                timer = baud_div - 1
            else:
                timer -= 1
        elif state == "STOP":
            if timer == 0:
                if tx != 1:
                    errors.append((cycle, f"bad_stop_bit_byte_{cur_byte:#04x}"))
                else:
                    rx_bytes.append(cur_byte)
                    rx_events.append((start_cycle, cycle, cur_byte))
                state = "IDLE"
                active_flag[0] = False
            else:
                timer -= 1

        prev_tx = tx


async def wait_for_bytes(dut, rx_bytes, target_count, timeout=20000):
    for _ in range(timeout):
        if len(rx_bytes) >= target_count:
            return
        await RisingEdge(dut.pclk)
    raise AssertionError(
        f"Timed out waiting for {target_count} UART bytes, got {len(rx_bytes)}"
    )


async def push_hw_sample(dut, sample, ch, tech_status):
    await FallingEdge(dut.pclk)
    dut.sample_data_i.value = sample & 0xFFFF
    dut.sample_ch_i.value = ch & 0x0F
    dut.tech_status_i.value = tech_status & 0xFF
    dut.sample_valid_i.value = 1
    await RisingEdge(dut.pclk)
    await FallingEdge(dut.pclk)
    dut.sample_valid_i.value = 0


@cocotb.test()
async def test_apb_registers_and_manual_injection(dut):
    """Verify APB3 register map, pslverr, manual TX_SAMPLE, CRC-8 & host decoder."""
    cocotb.start_soon(Clock(dut.pclk, 10, unit="ns").start())
    await reset_dut(dut)

    assert int(dut.uart_tx_o.value) == 1
    assert int(dut.busy_o.value) == 0
    assert int(dut.frame_done_irq_o.value) == 0

    # Check default BAUD_DIV and unmapped address pslverr
    assert await apb_read(dut, ADDR_BAUD_DIV) == 217
    assert await apb_read(dut, 0xFC, expect_err=True) == 0
    await apb_write(dut, 0xFC, 0xDEADBEEF, expect_err=True)

    # Check live tech_status_i visibility in STATUS[23:16]
    dut.tech_status_i.value = 0xA5
    await RisingEdge(dut.pclk)
    st = await apb_read(dut, ADDR_STATUS)
    assert ((st >> 16) & 0xFF) == 0xA5, hex(st)
    assert (st & STATUS_FIFO_EMPTY) != 0

    # Configure fast baud_div = 6 cycles/bit and enable with IRQ
    baud_div = 6
    rx_bytes = []
    rx_events = []
    errors = []
    rx_active = [False]
    cocotb.start_soon(
        uart_rx_monitor(dut, baud_div, rx_bytes, rx_events, errors, rx_active)
    )

    await apb_write(dut, ADDR_BAUD_DIV, baud_div)
    assert await apb_read(dut, ADDR_BAUD_DIV) == baud_div
    await apb_write(dut, ADDR_CTRL, CTRL_EN | CTRL_IRQ_EN)

    # Inject two samples via APB TX_SAMPLE: (ch=2, flags=0x5, sample=0x1234)
    # and (ch=9, flags=0xA, sample=0xFF80 = -128 signed)
    w0 = (0x5 << 20) | (0x2 << 16) | 0x1234
    w1 = (0xA << 20) | (0x9 << 16) | 0xFF80
    await apb_write(dut, ADDR_TX_SAMPLE, w0)
    assert await apb_read(dut, ADDR_TX_SAMPLE) == w0
    await apb_write(dut, ADDR_TX_SAMPLE, w1)

    await wait_for_bytes(dut, rx_bytes, 2 * FRAME_LEN)
    for _ in range(30):
        await RisingEdge(dut.pclk)

    assert errors == [], errors
    expected_raw = encode_frame(0, 2, 0x5, 0x1234) + encode_frame(1, 9, 0xA, 0xFF80)
    assert bytes(rx_bytes) == expected_raw, (bytes(rx_bytes).hex(), expected_raw.hex())

    # Round-trip decode through host Python decoder
    decoder = UartWaveformDecoder()
    frames = decoder.feed(bytes(rx_bytes))
    assert len(frames) == 2
    assert frames[0].seq == 0 and frames[0].channel == 2 and frames[0].status_flags == 0x5
    assert frames[0].sample_u16 == 0x1234 and frames[0].sample_i16 == 0x1234
    assert frames[1].seq == 1 and frames[1].channel == 9 and frames[1].status_flags == 0xA
    assert frames[1].sample_u16 == 0xFF80 and frames[1].sample_i16 == -128
    assert decoder.stats.crc_errors == 0 and decoder.stats.seq_gaps == 0

    # Verify IRQ, FRAME_COUNT, SEQ_NUM, and W1C clearing
    assert int(dut.frame_done_irq_o.value) == 1
    assert await apb_read(dut, ADDR_FRAME_COUNT) == 2
    assert await apb_read(dut, ADDR_DROP_COUNT) == 0
    assert await apb_read(dut, ADDR_SEQ_NUM) == 2
    await apb_write(dut, ADDR_STATUS, STATUS_FRAME_DONE_IRQ)
    assert int(dut.frame_done_irq_o.value) == 0

    # Measure simulated cycles for 1 frame (7 bytes * 10 bits * baud_div)
    frame0_cycles = rx_events[6][1] - rx_events[0][0]
    cocotb.log.info(
        "UART streamer simulated frame0 span = %d pclk cycles (baud_div=%d)",
        frame0_cycles,
        baud_div,
    )
    assert frame0_cycles >= 6 * 10 * baud_div, frame0_cycles
    cover("display.uart_streamer_apb_inject")
    cover("display.uart_streamer_crc8_parity")


@cocotb.test()
async def test_streaming_burst_and_overflow_drop(dut):
    """Verify hardware sample_valid_i burst, 16-entry FIFO, drop counter, and decoder parity."""
    cocotb.start_soon(Clock(dut.pclk, 10, unit="ns").start())
    await reset_dut(dut)

    baud_div = 4
    rx_bytes = []
    rx_events = []
    errors = []
    rx_active = [False]
    cocotb.start_soon(
        uart_rx_monitor(dut, baud_div, rx_bytes, rx_events, errors, rx_active)
    )

    await apb_write(dut, ADDR_BAUD_DIV, baud_div)
    # Pause enabled and asserted while we prefill FIFO to deterministic overflow
    await apb_write(dut, ADDR_CTRL, CTRL_EN | CTRL_STREAM_EN | CTRL_PAUSE_EN)
    dut.priority_pause_i.value = 1
    await RisingEdge(dut.pclk)

    # Push 19 hardware samples while paused: 16 enter FIFO, 3 must drop
    total_pushed = 19
    for idx in range(total_pushed):
        sample = ((idx * 1024) - 8192) & 0xFFFF
        ch = idx % 4
        flags = idx & 0x0F
        await push_hw_sample(dut, sample, ch, flags)

    st = await apb_read(dut, ADDR_STATUS)
    assert (st & STATUS_FIFO_FULL) != 0, hex(st)
    assert (st & STATUS_DROP_STICKY) != 0, hex(st)
    assert ((st >> 8) & 0x1F) == 16, hex(st)
    assert await apb_read(dut, ADDR_DROP_COUNT) == 3

    # Clear drop_sticky W1C and release pause -> all 16 buffered frames must stream cleanly
    await apb_write(dut, ADDR_STATUS, STATUS_DROP_STICKY)
    st2 = await apb_read(dut, ADDR_STATUS)
    assert (st2 & STATUS_DROP_STICKY) == 0

    dut.priority_pause_i.value = 0
    await wait_for_bytes(dut, rx_bytes, 16 * FRAME_LEN, timeout=40000)
    for _ in range(40):
        await RisingEdge(dut.pclk)

    assert errors == [], errors
    assert await apb_read(dut, ADDR_FRAME_COUNT) == 16
    assert int(dut.busy_o.value) == 0

    decoder = UartWaveformDecoder()
    frames = decoder.feed(bytes(rx_bytes))
    assert len(frames) == 16
    assert decoder.stats.crc_errors == 0
    assert decoder.stats.seq_gaps == 0

    for idx, frame in enumerate(frames):
        exp_sample = ((idx * 1024) - 8192) & 0xFFFF
        assert frame.seq == idx
        assert frame.channel == (idx % 4)
        assert frame.status_flags == (idx & 0x0F)
        assert frame.sample_u16 == exp_sample
        assert frame.crc == crc8_poly07(frame.raw[2:6])

    wf = decoder.extract_waveforms(frames, signed=True)
    assert sorted(wf.keys()) == [0, 1, 2, 3]
    assert all(len(v) == 4 for v in wf.values())

    # Test cnt_clr resets FRAME_COUNT, DROP_COUNT, SEQ_NUM
    await apb_write(dut, ADDR_CTRL, CTRL_EN | CTRL_STREAM_EN | CTRL_CNT_CLR)
    assert await apb_read(dut, ADDR_FRAME_COUNT) == 0
    assert await apb_read(dut, ADDR_DROP_COUNT) == 0
    assert await apb_read(dut, ADDR_SEQ_NUM) == 0
    cover("display.uart_streamer_burst_fifo")
    cover("display.uart_streamer_overflow_drop")


@cocotb.test()
async def test_priority_pause_mid_frame_clean_yield_and_resume(dut):
    """Assert priority_pause_i mid-frame; verify byte completes cleanly, TX idles, then resumes."""
    cocotb.start_soon(Clock(dut.pclk, 10, unit="ns").start())
    await reset_dut(dut)

    baud_div = 8
    rx_bytes = []
    rx_events = []
    errors = []
    rx_active = [False]
    cocotb.start_soon(
        uart_rx_monitor(dut, baud_div, rx_bytes, rx_events, errors, rx_active)
    )

    await apb_write(dut, ADDR_BAUD_DIV, baud_div)
    await apb_write(dut, ADDR_CTRL, CTRL_EN | CTRL_STREAM_EN | CTRL_PAUSE_EN)

    # Queue 3 samples
    samples = [(0x1122, 0, 0x1), (0x3344, 1, 0x2), (0x5566, 2, 0x4)]
    for s, ch, fl in samples:
        await push_hw_sample(dut, s, ch, fl)

    # Wait until 2 bytes of frame 0 (SOF0, SOF1) have been received and byte 2 is in flight
    await wait_for_bytes(dut, rx_bytes, 2)
    for _ in range(baud_div * 3):
        await RisingEdge(dut.pclk)

    # Assert priority_pause_i right in the middle of transmitting SEQ byte!
    await FallingEdge(dut.pclk)
    dut.priority_pause_i.value = 1

    # Wait until STATUS[4] (paused) goes high (current byte must finish cleanly first)
    for _ in range(baud_div * 20):
        st = await apb_read(dut, ADDR_STATUS)
        if st & STATUS_PAUSED:
            break
    else:
        raise AssertionError("STATUS[4] (paused) never asserted after priority_pause_i")

    # Verify UART TX line stays idle high and ZERO new bytes arrive while paused
    count_when_paused = len(rx_bytes)
    assert count_when_paused < FRAME_LEN, count_when_paused
    for _ in range(baud_div * 25):
        await RisingEdge(dut.pclk)
        assert int(dut.uart_tx_o.value) == 1
    assert len(rx_bytes) == count_when_paused

    # Push a 4th sample while paused to confirm buffering still works
    await push_hw_sample(dut, 0x7788, 3, 0x8)
    samples.append((0x7788, 3, 0x8))

    # Release priority_pause_i and verify ALL 4 frames arrive intact with 0 errors
    await FallingEdge(dut.pclk)
    dut.priority_pause_i.value = 0
    await wait_for_bytes(dut, rx_bytes, len(samples) * FRAME_LEN, timeout=40000)
    for _ in range(40):
        await RisingEdge(dut.pclk)

    assert errors == [], errors
    decoder = UartWaveformDecoder()
    frames = decoder.feed(bytes(rx_bytes))
    assert len(frames) == len(samples)
    assert decoder.stats.crc_errors == 0
    assert decoder.stats.seq_gaps == 0
    for idx, ((s, ch, fl), frame) in enumerate(zip(samples, frames)):
        assert frame.seq == idx
        assert frame.sample_u16 == s
        assert frame.channel == ch
        assert frame.status_flags == fl
    cover("display.uart_streamer_priority_pause")


@cocotb.test()
async def test_mid_frame_reset_recovery(dut):
    """Assert presetn mid-transmission and confirm clean reset and post-reset framing."""
    cocotb.start_soon(Clock(dut.pclk, 10, unit="ns").start())
    await reset_dut(dut)

    baud_div = 6
    rx_bytes = []
    rx_events = []
    errors = []
    rx_active = [False]
    cocotb.start_soon(
        uart_rx_monitor(dut, baud_div, rx_bytes, rx_events, errors, rx_active)
    )

    await apb_write(dut, ADDR_BAUD_DIV, baud_div)
    await apb_write(dut, ADDR_CTRL, CTRL_EN | CTRL_STREAM_EN)
    await push_hw_sample(dut, 0xCAFE, 1, 0x3)
    await wait_for_bytes(dut, rx_bytes, 2)
    for _ in range(baud_div * 2):
        await RisingEdge(dut.pclk)

    # Assert reset mid-byte
    await reset_dut(dut, cycles=5)
    assert int(dut.uart_tx_o.value) == 1
    assert int(dut.busy_o.value) == 0
    assert await apb_read(dut, ADDR_FRAME_COUNT) == 0
    assert await apb_read(dut, ADDR_SEQ_NUM) == 0

    # Re-enable and send a fresh frame; decoder must see clean seq=0
    rx_bytes.clear()
    errors.clear()
    await apb_write(dut, ADDR_BAUD_DIV, baud_div)
    await apb_write(dut, ADDR_CTRL, CTRL_EN | CTRL_STREAM_EN)
    await push_hw_sample(dut, 0xBEEF, 7, 0x9)
    await wait_for_bytes(dut, rx_bytes, FRAME_LEN)
    for _ in range(20):
        await RisingEdge(dut.pclk)

    assert errors == [], errors
    decoder = UartWaveformDecoder()
    frames = decoder.feed(bytes(rx_bytes))
    assert len(frames) == 1
    assert frames[0].seq == 0
    assert frames[0].channel == 7
    assert frames[0].status_flags == 0x9
    assert frames[0].sample_u16 == 0xBEEF
    cover("display.uart_streamer_reset_recovery")
