"""cocotb tests for the independent ST7789V SPI TFT reference path.

The SPI monitor samples SCK/CS/DC/MOSI once per clk cycle (mid-cycle)
and records (dc, byte) pairs plus start/end cycle per byte. It also
fails the test on protocol violations: SCK high while CS is high, CS
released mid-byte, DC changing mid-byte, or MOSI changing while SCK is
high / mid-byte while SCK is low (MOSI may only move coincident with
the falling SCK edge or at a byte boundary). All stimulus is synthetic
(hand-picked RGB565 values and the deterministic spi_tft_waveform
pattern); no dataset, ROM, weight or AI output is involved.
"""
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, Timer
from coverage.functional_coverage import cover

# SLPOUT, MADCTL=00, COLMOD=55, PORCTRL=0C 0C 00 33 33,
# CASET 0..239, RASET 0..319, DISPON
EXPECTED_INIT = [
    (0, 0x11),
    (0, 0x36), (1, 0x00),
    (0, 0x3A), (1, 0x55),
    (0, 0xB2), (1, 0x0C), (1, 0x0C), (1, 0x00), (1, 0x33), (1, 0x33),
    (0, 0x2A), (1, 0x00), (1, 0x00), (1, 0x00), (1, 0xEF),
    (0, 0x2B), (1, 0x00), (1, 0x00), (1, 0x01), (1, 0x3F),
    (0, 0x29),
]


def window_bytes(x0, x1, y0, y1):
    return [
        (0, 0x2A), (1, x0 >> 8), (1, x0 & 0xFF), (1, x1 >> 8), (1, x1 & 0xFF),
        (0, 0x2B), (1, y0 >> 8), (1, y0 & 0xFF), (1, y1 >> 8), (1, y1 & 0xFF),
        (0, 0x2C),
    ]


def pixel_bytes(pixels):
    out = []
    for pix in pixels:
        out.append((1, (pix >> 8) & 0xFF))
        out.append((1, pix & 0xFF))
    return out


# Hand-computed 4x3 oracle from the spi_tft_waveform header description
# (white border, red diagonal, green centre row), NOT copied from the
# RTL expression. Rows y=0..2, x=0..3:
#   y=0: border everywhere
#   y=1: border, diagonal (x==y), centre row (y==h//2), border
#   y=2: border everywhere
EXPECTED_4X3 = [
    0xFFFF, 0xFFFF, 0xFFFF, 0xFFFF,
    0xFFFF, 0xF800, 0x07E0, 0xFFFF,
    0xFFFF, 0xFFFF, 0xFFFF, 0xFFFF,
]


def pixels_from_sink(sink):
    """Decode RGB565 pixels from monitor entries after the 11-byte header."""
    body = sink[len(window_bytes(0, 0, 0, 0)):]
    assert len(body) % 2 == 0, body
    assert all(entry[0] == 1 for entry in body), body
    return [(body[i][1] << 8) | body[i + 1][1] for i in range(0, len(body), 2)]


def assert_pattern_properties(pixels, width, height):
    """Property oracle from the header description (no RTL formula copy)."""
    assert len(pixels) == width * height, len(pixels)
    for y in range(height):
        for x in range(width):
            pix = pixels[y * width + x]
            if x == 0 or y == 0 or x == width - 1 or y == height - 1:
                assert pix == 0xFFFF, (x, y, hex(pix))  # white border
            elif x == y:
                assert pix == 0xF800, (x, y, hex(pix))  # red diagonal
            elif y == height // 2:
                assert pix == 0x07E0, (x, y, hex(pix))  # green centre row
            elif (((x >> 3) ^ (y >> 3)) & 1) == 1:
                assert pix == 0x0841, (x, y, hex(pix))  # dark odd checker tile
            else:
                # Even checker tile: grey ramp repeating every 32 columns.
                # Verify all three RGB565 channels (R5, G6, B5) completely
                # so no G6 or channel mismatch can slip through.
                ramp = x & 0x1F
                r5 = (pix >> 11) & 0x1F
                g6 = (pix >> 5) & 0x3F
                b5 = pix & 0x1F
                assert r5 == ramp, (x, y, hex(pix), r5, ramp)
                assert g6 == ramp, (x, y, hex(pix), g6, ramp)
                assert b5 == ramp, (x, y, hex(pix), b5, ramp)
                assert pix != 0x0841, (x, y, hex(pix))


async def spi_monitor(dut, sink, events, errors, bursts=None):
    bits = []
    cur_dc = 0
    start_cycle = 0
    cycle = 0
    prev = None  # (sck, cs_n, dc, mosi) at the previous mid-cycle sample
    cur_burst = None
    while True:
        await FallingEdge(dut.clk)
        cycle += 1
        if int(dut.rst.value):
            bits = []
            prev = None
            cur_burst = None
            continue
        sck = int(dut.sck.value)
        cs = int(dut.cs_n.value)
        dc = int(dut.dc.value)
        mosi = int(dut.mosi.value)
        if prev is not None:
            p_sck, p_cs, p_dc, p_mosi = prev
            partial = len(bits) > 0
            if p_cs == 1 and cs == 0:
                cur_burst = []
            if cs == 1 and sck == 1:
                errors.append((cycle, "sck_high_while_cs_high"))
            if partial and dc != cur_dc:
                errors.append((cycle, "dc_changed_midbyte"))
            if p_cs == 0 and cs == 1:
                if partial:
                    errors.append((cycle, "cs_released_midbyte"))
                if cur_burst is not None:
                    if len(cur_burst) == 0:
                        errors.append((cycle, "empty_cs_pulse"))
                    elif bursts is not None:
                        bursts.append(list(cur_burst))
                    cur_burst = None
            if mosi != p_mosi and partial:
                if p_sck == 1 and sck == 1:
                    errors.append((cycle, "mosi_changed_while_sck_high"))
                elif p_sck == 0 and sck == 0:
                    errors.append((cycle, "mosi_changed_midbyte_while_sck_low"))
                elif not (p_sck == 1 and sck == 0):
                    errors.append((cycle, "mosi_changed_midbyte_no_falling_sck"))
            if p_sck == 0 and sck == 1:
                if cs == 1:
                    errors.append((cycle, "sck_rising_while_cs_high"))
                else:
                    if not bits:
                        cur_dc = dc
                        start_cycle = cycle
                    elif dc != cur_dc:
                        errors.append((cycle, "dc_changed_midbyte"))
                    bits.append(mosi)
                    if len(bits) == 8:
                        value = 0
                        for bit in bits:
                            value = (value << 1) | bit
                        if cur_burst is None:
                            errors.append((cycle, "byte_without_cs_low"))
                            cur_burst = []
                        if cur_dc == 0 and len(cur_burst) > 0:
                            errors.append((cycle, "cmd_without_cs_deassert"))
                        elif cur_dc == 1 and len(cur_burst) == 0:
                            errors.append((cycle, "data_without_cmd_under_cs"))
                        cur_burst.append((cur_dc, value))
                        sink.append((cur_dc, value))
                        events.append((start_cycle, cycle, cur_dc, value))
                        bits = []
        prev = (sck, cs, dc, mosi)


async def set_defaults(dut):
    dut.clk.value = 0
    dut.rst.value = 0
    dut.sample_req.value = 0
    dut.start_req.value = 0
    dut.wf_start_req.value = 0
    dut.win_x0.value = 0
    dut.win_y0.value = 0
    dut.win_w.value = 0
    dut.win_h.value = 0
    dut.pix_src_ext.value = 0
    dut.ext_pix_valid.value = 0
    dut.ext_pix_data.value = 0


async def wait_cycles(dut, count):
    for _ in range(count):
        await RisingEdge(dut.clk)


async def reset_and_init(dut):
    await set_defaults(dut)
    dut.rst.value = 1
    await wait_cycles(dut, 6)
    dut.rst.value = 0
    for _ in range(4000):
        await RisingEdge(dut.clk)
        if int(dut.init_done.value):
            break
    else:
        raise AssertionError("init_done never asserted")


async def start_window(dut, x0, y0, w, h, also_waveform=False):
    await FallingEdge(dut.clk)
    dut.win_x0.value = x0
    dut.win_y0.value = y0
    dut.win_w.value = w
    dut.win_h.value = h
    dut.start_req.value = 1
    dut.wf_start_req.value = 1 if also_waveform else 0
    await FallingEdge(dut.clk)
    dut.start_req.value = 0
    dut.wf_start_req.value = 0


async def await_accept_current(dut):
    """ext_pix_valid/data already driven; wait for the handshake edge.

    Ready is sampled mid-cycle (after a falling edge plus 1 ns settle),
    which predicts the handshake at the next rising edge. Returns True
    if ready was seen low at least once while waiting (backpressure).
    """
    saw_not_ready = False
    await Timer(1, unit="ns")
    for _ in range(2000):
        if int(dut.pix_ready.value):
            await RisingEdge(dut.clk)
            return saw_not_ready
        saw_not_ready = True
        await FallingEdge(dut.clk)
        await Timer(1, unit="ns")
    raise AssertionError("pix_ready never asserted")


async def drop_ext_valid(dut):
    await FallingEdge(dut.clk)
    dut.ext_pix_valid.value = 0


async def send_pixel(dut, value):
    await FallingEdge(dut.clk)
    dut.ext_pix_data.value = value
    dut.ext_pix_valid.value = 1
    saw_not_ready = await await_accept_current(dut)
    await drop_ext_valid(dut)
    return saw_not_ready


async def wait_pulse(dut, signal, timeout=4000):
    for _ in range(timeout):
        await FallingEdge(dut.clk)
        if int(signal.value):
            return
    raise AssertionError(f"{signal} pulse never observed")


async def begin(dut, sink, events, errors, bursts=None):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    cocotb.start_soon(spi_monitor(dut, sink, events, errors, bursts=bursts))
    await reset_and_init(dut)


@cocotb.test()
async def test_reset_and_init_sequence(dut):
    sink = []
    events = []
    errors = []
    bursts = []
    await begin(dut, sink, events, errors, bursts=bursts)
    assert int(dut.tft_rst_n.value) == 1
    assert int(dut.ready.value) == 1
    assert int(dut.busy.value) == 0
    await wait_cycles(dut, 80)
    assert sink == EXPECTED_INIT, sink
    assert errors == [], errors
    # Verify CS stayed continuously low across every command+param burst
    # and deasserted cleanly between the 7 distinct init commands.
    assert bursts == [
        [(0, 0x11)],
        [(0, 0x36), (1, 0x00)],
        [(0, 0x3A), (1, 0x55)],
        [(0, 0xB2), (1, 0x0C), (1, 0x0C), (1, 0x00), (1, 0x33), (1, 0x33)],
        [(0, 0x2A), (1, 0x00), (1, 0x00), (1, 0x00), (1, 0xEF)],
        [(0, 0x2B), (1, 0x00), (1, 0x00), (1, 0x01), (1, 0x3F)],
        [(0, 0x29)],
    ], bursts
    # SLPOUT settle: first byte is SLPOUT, second is MADCTL, and the gap
    # from SLPOUT completion to MADCTL start must cover the wait
    # (SLPOUT_WAIT_CYCLES=8 in spi_tft_ctrl.mk).
    assert events[0][2:] == (0, 0x11), events[:2]
    assert events[1][2:] == (0, 0x36), events[:2]
    slpout_gap = events[1][0] - events[0][1]
    assert slpout_gap >= 8, (slpout_gap, events[:2])
    cover("display.spi_tft_init")
    cover("display.spi_tft_colmod_madctl")


@cocotb.test()
async def test_window_pixels_and_backpressure(dut):
    sink = []
    events = []
    errors = []
    bursts = []
    await begin(dut, sink, events, errors, bursts=bursts)
    sink.clear()
    bursts.clear()
    dut.pix_src_ext.value = 1
    pixels = [0xF800, 0x07E0, 0x001F, 0xFFFF]

    # Present the first pixel before the window exists: it must be held
    # off by backpressure (pix_ready low) while CASET/RASET are sent.
    await FallingEdge(dut.clk)
    dut.ext_pix_data.value = pixels[0]
    dut.ext_pix_valid.value = 1
    await start_window(dut, 2, 1, 2, 2)
    assert int(dut.pix_ready.value) == 0
    saw_backpressure = await await_accept_current(dut)
    await drop_ext_valid(dut)
    assert saw_backpressure

    for pix in pixels[1:]:
        if await send_pixel(dut, pix):
            saw_backpressure = True
    await wait_pulse(dut, dut.frame_done)
    await drop_ext_valid(dut)
    await wait_cycles(dut, 40)
    assert sink == window_bytes(2, 3, 1, 2) + pixel_bytes(pixels), sink
    assert len(bursts) == 3, bursts
    assert bursts[0] == [(0, 0x2A), (1, 0), (1, 2), (1, 0), (1, 3)], bursts[0]
    assert bursts[1] == [(0, 0x2B), (1, 0), (1, 1), (1, 0), (1, 2)], bursts[1]
    assert bursts[2] == [(0, 0x2C)] + pixel_bytes(pixels), bursts[2]
    assert errors == [], errors
    cover("display.spi_tft_window")
    cover("display.spi_tft_pixel_backpressure")


@cocotb.test()
async def test_sample_request_pauses_pixel_stream(dut):
    sink = []
    events = []
    errors = []
    await begin(dut, sink, events, errors)
    sink.clear()
    dut.pix_src_ext.value = 1
    pixels = [0x1111, 0x2222, 0x3333, 0x4444]
    await start_window(dut, 0, 0, 4, 1)

    await send_pixel(dut, pixels[0])
    # Ask for sampling right after the first pixel handshake. That pixel
    # must finish both bytes, then the stream must freeze (no new bytes,
    # pix_ready low, grant/pause asserted) until the request drops.
    await FallingEdge(dut.clk)
    dut.sample_req.value = 1
    dut.ext_pix_data.value = pixels[1]
    dut.ext_pix_valid.value = 1

    header_len = len(window_bytes(0, 3, 0, 0))
    for _ in range(1000):
        await FallingEdge(dut.clk)
        if len(sink) >= header_len + 2:
            break
    else:
        raise AssertionError("first pixel bytes never completed")
    frozen = list(sink)
    await wait_cycles(dut, 60)
    assert int(dut.sample_grant.value) == 1
    assert int(dut.pix_pause.value) == 1
    assert int(dut.pix_ready.value) == 0
    assert sink == frozen, sink
    cover("display.spi_tft_sample_pause")

    await FallingEdge(dut.clk)
    dut.sample_req.value = 0
    for _ in range(1000):
        await FallingEdge(dut.clk)
        if int(dut.sample_grant.value) == 0:
            break
    else:
        raise AssertionError("sample_grant never released")

    await await_accept_current(dut)
    await drop_ext_valid(dut)
    for pix in pixels[2:]:
        await send_pixel(dut, pix)
    await wait_pulse(dut, dut.frame_done)
    await wait_cycles(dut, 40)
    assert sink == window_bytes(0, 3, 0, 0) + pixel_bytes(pixels), sink
    assert errors == [], errors
    cover("display.spi_tft_sample_resume")


@cocotb.test()
async def test_synthetic_waveform_pattern(dut):
    sink = []
    events = []
    errors = []
    await begin(dut, sink, events, errors)
    sink.clear()
    events.clear()
    dut.pix_src_ext.value = 0
    width, height = 4, 3
    await start_window(dut, 0, 0, width, height, also_waveform=True)
    await wait_pulse(dut, dut.wf_done)
    await wait_pulse(dut, dut.frame_done)
    await wait_cycles(dut, 40)

    # Exact hand-computed literal oracle for the 4x3 window.
    expected = window_bytes(0, width - 1, 0, height - 1) + pixel_bytes(EXPECTED_4X3)
    assert sink == expected, sink
    assert errors == [], errors
    cover("display.spi_tft_waveform_pattern")

    # Larger window: property oracle (border/diagonal/centre/checker),
    # which also reaches interior checker tiles the 4x3 window cannot.
    # 20x12 = 240 pixels = 480 data bytes + 11 header bytes; at SPI_DIV=2
    # (~36 cycles/byte), the frame needs ~18k cycles, so scale timeout.
    sink.clear()
    events.clear()
    width, height = 20, 12
    frame_timeout = max(4000, width * height * 120 + 2000)
    await start_window(dut, 0, 0, width, height, also_waveform=True)
    await wait_pulse(dut, dut.wf_done, timeout=frame_timeout)
    await wait_pulse(dut, dut.frame_done, timeout=4000)
    await wait_cycles(dut, 40)
    assert sink[: len(window_bytes(0, 0, 0, 0))] == window_bytes(
        0, width - 1, 0, height - 1
    ), sink[:11]
    assert_pattern_properties(pixels_from_sink(sink), width, height)
    assert errors == [], errors
    frame_cycles = events[-1][1] - events[0][0]
    cocotb.log.info(
        "SPI TFT simulated %dx%d frame span = %d clk cycles (%d bytes, %.2f clk/pix)",
        width,
        height,
        frame_cycles,
        len(sink),
        frame_cycles / (width * height),
    )
    cover("display.spi_tft_waveform_properties")


@cocotb.test()
async def test_window_bounds_and_single_pixel(dut):
    sink = []
    events = []
    errors = []
    await begin(dut, sink, events, errors)
    sink.clear()
    events.clear()
    dut.pix_src_ext.value = 1

    # x1 = 240 is outside a 240-wide panel (max 239): refused, no bytes.
    await start_window(dut, 239, 0, 2, 1)
    await wait_cycles(dut, 200)
    assert sink == [], sink
    assert int(dut.busy.value) == 0
    assert int(dut.ready.value) == 1

    # Clear the held (refused) BFM request via reset, then y1 = 320.
    await reset_and_init(dut)
    sink.clear()
    events.clear()
    errors.clear()
    dut.pix_src_ext.value = 1
    await start_window(dut, 0, 319, 1, 2)
    await wait_cycles(dut, 200)
    assert sink == [], sink
    assert int(dut.busy.value) == 0

    await reset_and_init(dut)
    sink.clear()
    events.clear()
    errors.clear()
    dut.pix_src_ext.value = 1

    # 1x1 window at the far corner is in range and streams one pixel.
    await start_window(dut, 239, 319, 1, 1)
    await send_pixel(dut, 0xBEEF)
    await wait_pulse(dut, dut.frame_done)
    await wait_cycles(dut, 40)
    assert sink == window_bytes(239, 239, 319, 319) + pixel_bytes([0xBEEF]), sink
    assert errors == [], errors
    cover("display.spi_tft_window_bounds")
    cover("display.spi_tft_window_1x1")


@cocotb.test()
async def test_sample_req_blocks_window_when_idle(dut):
    sink = []
    events = []
    errors = []
    await begin(dut, sink, events, errors)
    sink.clear()
    events.clear()
    dut.pix_src_ext.value = 1

    await FallingEdge(dut.clk)
    dut.sample_req.value = 1
    await wait_cycles(dut, 10)
    assert int(dut.sample_grant.value) == 1
    assert int(dut.pix_pause.value) == 1
    assert int(dut.ready.value) == 0

    await start_window(dut, 0, 0, 2, 1)
    await wait_cycles(dut, 150)
    assert sink == [], sink
    assert int(dut.busy.value) == 0

    # Releasing the request lets the held window through exactly once.
    await FallingEdge(dut.clk)
    dut.sample_req.value = 0
    for _ in range(1000):
        await FallingEdge(dut.clk)
        if len(sink) >= len(window_bytes(0, 1, 0, 0)):
            break
    else:
        raise AssertionError("held window never accepted after sample_req drop")
    pixels = [0xAAAA, 0x5555]
    for pix in pixels:
        await send_pixel(dut, pix)
    await wait_pulse(dut, dut.frame_done)
    await wait_cycles(dut, 40)
    assert sink == window_bytes(0, 1, 0, 0) + pixel_bytes(pixels), sink
    assert errors == [], errors
    cover("display.spi_tft_sample_idle_block")


@cocotb.test()
async def test_window_held_while_busy_accepted_once(dut):
    sink = []
    events = []
    errors = []
    await begin(dut, sink, events, errors)
    sink.clear()
    events.clear()
    dut.pix_src_ext.value = 1

    pixels_a = [0x1234, 0x5678]
    await start_window(dut, 0, 0, 2, 1)
    await send_pixel(dut, pixels_a[0])

    # Request a second window while frame A is still streaming: it must
    # not be latched mid-frame (no second CASET yet, not ready). Also
    # mutate the top-level window coordinate inputs immediately after
    # start_req drops to prove the BFM latched (5, 6, 1, 1) on accept.
    await start_window(dut, 5, 6, 1, 1)
    await FallingEdge(dut.clk)
    dut.win_x0.value = 99
    dut.win_y0.value = 88
    dut.win_w.value = 7
    dut.win_h.value = 7
    assert int(dut.ready.value) == 0
    await wait_cycles(dut, 10)
    assert sink.count((0, 0x2A)) == 1, sink

    await send_pixel(dut, pixels_a[1])
    await wait_pulse(dut, dut.frame_done)
    for _ in range(1000):
        await FallingEdge(dut.clk)
        if sink.count((0, 0x2A)) == 2:
            break
    else:
        raise AssertionError("held window never accepted after frame A")

    await send_pixel(dut, 0x9876)
    await wait_pulse(dut, dut.frame_done)
    await wait_cycles(dut, 40)
    expected = (
        window_bytes(0, 1, 0, 0)
        + pixel_bytes(pixels_a)
        + window_bytes(5, 5, 6, 6)
        + pixel_bytes([0x9876])
    )
    assert sink == expected, sink
    assert errors == [], errors
    cover("display.spi_tft_window_held_busy")


@cocotb.test()
async def test_reset_midframe_reinits_cleanly(dut):
    sink = []
    events = []
    errors = []
    await begin(dut, sink, events, errors)
    sink.clear()
    events.clear()
    dut.pix_src_ext.value = 1
    await start_window(dut, 0, 0, 4, 1)
    await send_pixel(dut, 0x1111)
    await FallingEdge(dut.clk)
    dut.ext_pix_data.value = 0x2222
    dut.ext_pix_valid.value = 1
    for _ in range(1000):
        await FallingEdge(dut.clk)
        if len(sink) >= len(window_bytes(0, 3, 0, 0)) + 2:
            break
    else:
        raise AssertionError("mid-frame setup never reached first pixel")

    # Reset in the middle of the frame, then expect a clean re-init.
    await FallingEdge(dut.clk)
    dut.ext_pix_valid.value = 0
    dut.sample_req.value = 0
    dut.rst.value = 1
    sink.clear()
    events.clear()
    errors.clear()
    await wait_cycles(dut, 6)
    dut.rst.value = 0
    assert int(dut.tft_rst_n.value) == 0
    for _ in range(4000):
        await RisingEdge(dut.clk)
        if int(dut.init_done.value):
            break
    else:
        raise AssertionError("init_done never re-asserted after mid-frame reset")
    await wait_cycles(dut, 80)
    assert sink == EXPECTED_INIT, sink
    assert errors == [], errors
    assert int(dut.tft_rst_n.value) == 1
    assert int(dut.busy.value) == 0
    assert int(dut.ready.value) == 1
    cover("display.spi_tft_reset_midframe")
