"""T-VID-01 digital timing only, declared nominal model, no PLL/board proof."""
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, FallingEdge, ReadOnly
from coverage.functional_coverage import cover


@cocotb.test()
async def exact_720p_active_coordinates(dut):
    cocotb.start_soon(Clock(dut.clk, 13468, unit="ps").start())
    dut.rst.value = 1
    for _ in range(3): await FallingEdge(dut.clk)
    dut.rst.value = 0
    # Count coordinates independently from visible DE, across one full active
    # frame plus the first line of the next; first active pixel MUST be x=0.
    line = 0
    col = 0
    active_pixels = 0
    prev_de = 0
    first_pixel_tick = None
    first_frame_period = None
    hs_run = 0
    hs_widths = []
    vs_run = 0
    vs_widths = []
    # Independent absolute raster schedule. The public timing contract begins
    # horizontal FP at reset phase0; vertical lines advance at the HSync edge.
    # No hierarchical DUT counters are read. Keep the original DE-driven x/y
    # oracle below as a second check, so this schedule cannot hide shifted DE.
    h_phase_counts = dict(front=0, sync=0, back=0, active=0)
    v_phase_counts = dict(front=0, sync=0, back=0, active=0)
    vertical_lines_seen = set()
    for tick in range(2 * 1650 * 750):
        await RisingEdge(dut.clk)
        await ReadOnly()
        de, hs, vs = int(dut.de.value), int(dut.hs.value), int(dut.vs.value)
        elapsed = tick + 1
        raster_x = elapsed % 1650
        raster_line = ((elapsed - 110) // 1650 + 1) % 750
        expect_hs = int(110 <= raster_x < 150)
        expect_vs = int(5 <= raster_line < 10)
        expect_de = int(raster_x >= 370 and raster_line >= 30)
        assert hs == expect_hs, ('HS position/polarity', tick, raster_x, hs, expect_hs)
        assert vs == expect_vs, ('VS position/polarity', tick, raster_line, vs, expect_vs)
        assert de == expect_de, ('DE absolute porches', tick, raster_x, raster_line, de, expect_de)
        h_phase = 'front' if raster_x < 110 else 'sync' if raster_x < 150 else 'back' if raster_x < 370 else 'active'
        v_phase = 'front' if raster_line < 5 else 'sync' if raster_line < 10 else 'back' if raster_line < 30 else 'active'
        # One complete horizontal line, wholly inside vertical active video.
        if elapsed // 1650 == 34:
            h_phase_counts[h_phase] += 1
        # Sample at a known line boundary after the actual pin checks; exactly
        # one occurrence of each of the750 line phases is counted.
        if raster_x == 110 and raster_line not in vertical_lines_seen:
            vertical_lines_seen.add(raster_line)
            v_phase_counts[v_phase] += 1
        if hs: hs_run += 1
        elif hs_run:
            hs_widths.append(hs_run)
            hs_run = 0
        if vs: vs_run += 1
        elif vs_run:
            vs_widths.append(vs_run)
            vs_run = 0
        if de:
            x, y = int(dut.active_x.value), int(dut.active_y.value)
            assert x == col, f"tick={tick} active coordinate x={x}, expected {col}"
            assert y == line, f"tick={tick} active coordinate y={y}, expected {line}"
            if col == 0 and line == 0:
                if first_pixel_tick is None: first_pixel_tick = tick
                else:
                    first_frame_period = tick - first_pixel_tick
                    break
            active_pixels += 1
            col += 1
        elif prev_de:
            assert col == 1280
            col = 0
            line = (line + 1) % 720
        prev_de = de
    assert first_frame_period == 1650 * 750
    cover('completion.video_timing.frame_period')
    assert active_pixels == 1280 * 720
    cover('completion.video_timing.active_coordinates')
    assert hs_widths and set(hs_widths) == {40}
    cover('completion.video_timing.hsync_width')
    assert vs_widths and set(vs_widths) == {5 * 1650}
    cover('completion.video_timing.vsync_width')
    assert h_phase_counts == dict(front=110, sync=40, back=220, active=1280)
    assert len(vertical_lines_seen) == 750
    assert v_phase_counts == dict(front=5, sync=5, back=20, active=720)
    for phase in ('front','sync','back','active'):
        cover('completion.video_timing.horizontal.'+phase)
        cover('completion.video_timing.vertical.'+phase)
    cover('completion.video_timing.hsync_positive_polarity')
    cover('completion.video_timing.vsync_positive_polarity')
    cover('completion.video_timing.absolute_de_positions')
    dut._log.info('Absolute raster oracle PASS: H110/40/220/1280,V5/5/20/720; active-high HS/VS, VS8250pixel clocks; no internal counters read')
    dut._log.info("Measured frame=%d pixel cycles, active=%d, HSync=40; model period=13.468ns => %.6fHz; PLL not validated",
                  first_frame_period, active_pixels, 1e9/(13468e-3*1650*750))
