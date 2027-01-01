"""Cocotb verification suite for rtl/peripherals/sensor_acq_ctrl.v."""

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, ReadOnly, Timer

ADDR_CTRL = 0x00
ADDR_STATUS = 0x04
ADDR_SAMPLE_PERIOD = 0x08
ADDR_TIMEOUT_LIMIT = 0x0C
ADDR_CLIP_THRESH = 0x10
ADDR_FIFO_DATA = 0x14
ADDR_TIMESTAMP_LO = 0x18
ADDR_TIMESTAMP_HI = 0x1C
ADDR_FIFO_LEVEL = 0x20
ADDR_SEQ_NUM = 0x24

CTRL_EN = 1 << 0
CTRL_DRDY_IRQ_EN = 1 << 1
CTRL_ERR_IRQ_EN = 1 << 2
CTRL_FIFO_CLR = 1 << 3

STAT_DRDY_IRQ = 1 << 0
STAT_FIFO_EMPTY = 1 << 1
STAT_FIFO_FULL = 1 << 2
STAT_FIFO_OVF = 1 << 3
STAT_TIMEOUT_ERR = 1 << 4
STAT_CLIP_ERR = 1 << 5
STAT_DISCONNECT_ERR = 1 << 6
STAT_SAMPLE_REQ_ACTIVE = 1 << 7

FLAG_CLIP_HI = 1 << 0
FLAG_CLIP_LO = 1 << 1
FLAG_DISCONNECT = 1 << 2


def to_s16(val):
    val &= 0xFFFF
    return val - 0x10000 if val & 0x8000 else val


def pack_clip(clip_hi, clip_lo):
    return (clip_hi & 0xFFFF) | ((clip_lo & 0xFFFF) << 16)


def make_ctrl(en=1, drdy_irq_en=1, err_irq_en=1, fifo_clr=0, chan_mask=0xFF):
    return (
        (en & 1)
        | ((drdy_irq_en & 1) << 1)
        | ((err_irq_en & 1) << 2)
        | ((fifo_clr & 1) << 3)
        | ((chan_mask & 0xFF) << 4)
    )


async def reset_dut(dut, cycles=4):
    dut.presetn.value = 0
    dut.psel.value = 0
    dut.penable.value = 0
    dut.pwrite.value = 0
    dut.paddr.value = 0
    dut.pwdata.value = 0
    dut.drdy_i.value = 0
    dut.sample_grant_i.value = 0
    dut.sample_in_valid_i.value = 0
    dut.sample_in_data_i.value = 0
    dut.sample_in_ch_i.value = 0
    dut.sensor_connected_i.value = 1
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


async def push_sample(dut, sample_s16, ch=0, connected=None, granted=1):
    """Drive 1-cycle sample_in_valid_i and return whether wdt_kick_o pulsed."""
    await RisingEdge(dut.pclk)
    if connected is not None:
        dut.sensor_connected_i.value = connected
    dut.sample_grant_i.value = granted
    dut.sample_in_valid_i.value = 1
    dut.sample_in_data_i.value = sample_s16 & 0xFFFF
    dut.sample_in_ch_i.value = ch & 0xF
    await RisingEdge(dut.pclk)
    dut.sample_in_valid_i.value = 0
    dut.sample_grant_i.value = 0
    await ReadOnly()
    kick = int(dut.wdt_kick_o.value)
    await RisingEdge(dut.pclk)
    return kick


async def set_connected(dut, connected, settle_cycles=2):
    """Drive sensor_connected_i and wait for the 2-FF synchronizer to settle."""
    await RisingEdge(dut.pclk)
    dut.sensor_connected_i.value = connected
    for _ in range(settle_cycles):
        await RisingEdge(dut.pclk)


def decode_fifo_word(word):
    sample = to_s16(word & 0xFFFF)
    ch = (word >> 16) & 0xF
    flags = (word >> 20) & 0xF
    seq = (word >> 24) & 0xFF
    return sample, ch, flags, seq


@cocotb.test()
async def test_drdy_sync_priority_handshake_and_timestamp(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    await apb_write(dut, ADDR_CTRL, make_ctrl(en=1, drdy_irq_en=1, err_irq_en=1, chan_mask=0xF))

    # Pulse async drdy_i and verify 2-FF sync delay before sample_req_o asserts
    await RisingEdge(dut.pclk)
    dut.drdy_i.value = 1
    await ReadOnly()
    assert int(dut.sample_req_o.value) == 0, "sample_req_o must not bypass 2-FF synchronizer"

    await RisingEdge(dut.pclk)
    await ReadOnly()
    assert int(dut.sample_req_o.value) == 0, "sample_req_o asserted too early (1 FF)"

    await RisingEdge(dut.pclk)
    dut.drdy_i.value = 0
    await RisingEdge(dut.pclk)
    await ReadOnly()
    assert int(dut.sample_req_o.value) == 1, "Expected sample_req_o HIGH after 2-FF DRDY sync"

    st = await apb_read(dut, ADDR_STATUS)
    assert st & STAT_SAMPLE_REQ_ACTIVE

    # Sample without grant must be ignored
    kick_ng = await push_sample(dut, 1234, ch=0, connected=1, granted=0)
    assert kick_ng == 0
    assert await apb_read(dut, ADDR_SEQ_NUM) == 0
    assert int(dut.sample_req_o.value) == 1

    # Now grant & deliver 3 healthy samples with spacing
    samples_in = [(1000, 0), (-2500, 1), (4096, 2)]
    for val, ch in samples_in:
        kick = await push_sample(dut, val, ch=ch, connected=1, granted=1)
        assert kick == 1, f"Healthy sample ({val}, ch={ch}) must pulse wdt_kick_o"
        assert int(dut.sample_req_o.value) == 0
        for _ in range(5):
            await RisingEdge(dut.pclk)

    assert await apb_read(dut, ADDR_SEQ_NUM) == 3
    assert int(dut.irq_o.value) == 1

    prev_ts = -1
    for idx, (exp_val, exp_ch) in enumerate(samples_in, start=1):
        word = await apb_read(dut, ADDR_FIFO_DATA)
        ts_lo = await apb_read(dut, ADDR_TIMESTAMP_LO)
        ts_hi = await apb_read(dut, ADDR_TIMESTAMP_HI)
        ts = (ts_hi << 32) | ts_lo
        sample, ch, flags, seq = decode_fifo_word(word)
        assert (sample, ch, flags, seq) == (exp_val, exp_ch, 0, idx)
        assert ts > prev_ts, f"Timestamps must be strictly monotonic: {prev_ts} -> {ts}"
        prev_ts = ts

    assert await apb_read(dut, ADDR_FIFO_LEVEL) == 0
    await apb_write(dut, ADDR_STATUS, STAT_DRDY_IRQ)
    assert int(dut.irq_o.value) == 0


@cocotb.test()
async def test_signed_clipping_hi_and_lo(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    await apb_write(dut, ADDR_CLIP_THRESH, pack_clip(20000, -20000))
    await apb_write(dut, ADDR_CTRL, make_ctrl(en=1, drdy_irq_en=0, err_irq_en=1, chan_mask=0xF))

    # Healthy sample inside bounds
    assert await push_sample(dut, 15000, ch=0) == 1
    assert (await apb_read(dut, ADDR_STATUS) & STAT_CLIP_ERR) == 0
    assert int(dut.irq_o.value) == 0

    # Clip high (+20000 boundary and +25000)
    assert await push_sample(dut, 20000, ch=1) == 0
    assert (await apb_read(dut, ADDR_STATUS) & STAT_CLIP_ERR) != 0
    assert int(dut.irq_o.value) == 1
    await apb_write(dut, ADDR_STATUS, STAT_CLIP_ERR)
    assert int(dut.irq_o.value) == 0

    # Clip low (-25000)
    assert await push_sample(dut, -25000, ch=2) == 0
    assert (await apb_read(dut, ADDR_STATUS) & STAT_CLIP_ERR) != 0
    assert int(dut.irq_o.value) == 1

    # Verify per-sample flags
    _, _, f0, _ = decode_fifo_word(await apb_read(dut, ADDR_FIFO_DATA))
    _, _, f1, _ = decode_fifo_word(await apb_read(dut, ADDR_FIFO_DATA))
    _, _, f2, _ = decode_fifo_word(await apb_read(dut, ADDR_FIFO_DATA))
    assert f0 == 0
    assert f1 == FLAG_CLIP_HI
    assert f2 == FLAG_CLIP_LO


@cocotb.test()
async def test_disconnect_fault(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    await apb_write(dut, ADDR_CTRL, make_ctrl(en=1, drdy_irq_en=0, err_irq_en=1, chan_mask=0xFF))

    # Sub-cycle low glitch on sensor_connected_i must NOT trigger disconnect fault
    await RisingEdge(dut.pclk)
    await Timer(3, unit="ns")
    dut.sensor_connected_i.value = 0
    await Timer(3, unit="ns")
    dut.sensor_connected_i.value = 1
    for _ in range(3):
        await RisingEdge(dut.pclk)
    assert (await apb_read(dut, ADDR_STATUS) & STAT_DISCONNECT_ERR) == 0
    assert await push_sample(dut, 400, ch=0, connected=None, granted=1) == 1
    _, _, f_glitch, _ = decode_fifo_word(await apb_read(dut, ADDR_FIFO_DATA))
    assert f_glitch == 0, "Sub-cycle sensor_connected_i glitch must be ignored"

    # Real disconnect: verify 2-FF CDC latency (first cycle still reads connected=1)
    assert await push_sample(dut, 450, ch=0, connected=0, granted=1) == 1, (
        "Sample on same cycle as sensor_connected_i drop must still see conn_sync2_r==1"
    )
    _, _, f_pre, _ = decode_fifo_word(await apb_read(dut, ADDR_FIFO_DATA))
    assert f_pre == 0, "conn_sync2_r must not bypass 2-FF synchronizer"

    # Wait 2nd edge so conn_sync2_r updates to 0, then verify disconnect fault
    await set_connected(dut, 0, settle_cycles=2)
    assert await push_sample(dut, 500, ch=0, connected=0, granted=1) == 0
    st = await apb_read(dut, ADDR_STATUS)
    assert st & STAT_DISCONNECT_ERR
    assert int(dut.irq_o.value) == 1

    sample, ch, flags, _ = decode_fifo_word(await apb_read(dut, ADDR_FIFO_DATA))
    assert (sample, ch, flags) == (500, 0, FLAG_DISCONNECT)

    # Clear fault, reconnect through 2-FF synchronizer, and verify healthy WDT kick
    await set_connected(dut, 1, settle_cycles=2)
    await apb_write(dut, ADDR_STATUS, STAT_DISCONNECT_ERR)
    assert int(dut.irq_o.value) == 0
    assert await push_sample(dut, 500, ch=0, connected=1, granted=1) == 1
    assert (await apb_read(dut, ADDR_STATUS) & STAT_DISCONNECT_ERR) == 0


@cocotb.test()
async def test_timeout_fault_and_periodic_trigger(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    await apb_write(dut, ADDR_TIMEOUT_LIMIT, 30)
    await apb_write(dut, ADDR_CTRL, make_ctrl(en=1, drdy_irq_en=0, err_irq_en=1, chan_mask=0xF))

    # Pulse DRDY without ever granting -> timeout_err fires and releases sample_req_o
    await RisingEdge(dut.pclk)
    dut.drdy_i.value = 1
    await RisingEdge(dut.pclk)
    dut.drdy_i.value = 0

    for _ in range(35):
        await RisingEdge(dut.pclk)

    st = await apb_read(dut, ADDR_STATUS)
    assert st & STAT_TIMEOUT_ERR, "Expected timeout_err when sample grant/valid never arrives"
    assert int(dut.sample_req_o.value) == 0, "sample_req_o must release on timeout"
    assert int(dut.irq_o.value) == 1

    # Clear timeout and test SAMPLE_PERIOD automatic trigger
    await apb_write(dut, ADDR_TIMEOUT_LIMIT, 0)
    await apb_write(dut, ADDR_STATUS, STAT_TIMEOUT_ERR)
    await apb_write(dut, ADDR_SAMPLE_PERIOD, 15)

    req_seen = False
    for _ in range(25):
        await RisingEdge(dut.pclk)
        if int(dut.sample_req_o.value) == 1:
            req_seen = True
            break
    assert req_seen, "Expected SAMPLE_PERIOD to assert sample_req_o periodically"


@cocotb.test()
async def test_fifo_overflow_drop_counter_and_clear(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    await apb_write(dut, ADDR_CTRL, make_ctrl(en=1, drdy_irq_en=0, err_irq_en=1, chan_mask=0xF))

    # Push 20 healthy samples into 16-deep FIFO
    for i in range(20):
        kick = await push_sample(dut, 100 + i, ch=i % 4, connected=1, granted=1)
        if i < 16:
            assert kick == 1, f"Sample {i} should pulse WDT kick"
        else:
            assert kick == 0, f"Overflow sample {i} must NOT pulse WDT kick"

    st = await apb_read(dut, ADDR_STATUS)
    assert st & STAT_FIFO_FULL
    assert st & STAT_FIFO_OVF
    assert int(dut.irq_o.value) == 1

    lvl = await apb_read(dut, ADDR_FIFO_LEVEL)
    assert (lvl & 0xFFFF) == 16
    assert ((lvl >> 16) & 0xFFFF) == 4
    assert await apb_read(dut, ADDR_SEQ_NUM) == 20

    # Verify oldest 2 entries preserved in order
    s0, _, _, seq0 = decode_fifo_word(await apb_read(dut, ADDR_FIFO_DATA))
    s1, _, _, seq1 = decode_fifo_word(await apb_read(dut, ADDR_FIFO_DATA))
    assert (s0, seq0) == (100, 1)
    assert (s1, seq1) == (101, 2)

    # Clear FIFO via self-clearing CTRL[3]
    await apb_write(dut, ADDR_CTRL, make_ctrl(en=1, drdy_irq_en=0, err_irq_en=1, fifo_clr=1, chan_mask=0xF))
    assert (await apb_read(dut, ADDR_CTRL) & CTRL_FIFO_CLR) == 0, "fifo_clr must self-clear"
    assert await apb_read(dut, ADDR_FIFO_LEVEL) == 0
    assert (await apb_read(dut, ADDR_STATUS) & STAT_FIFO_EMPTY) != 0


@cocotb.test()
async def test_channel_mask_filtering(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    # Reset default enables all 8 channels (CTRL[11:4] == 0xFF)
    ctrl_rst = await apb_read(dut, ADDR_CTRL)
    assert ((ctrl_rst >> 4) & 0xFF) == 0xFF, f"Expected reset chan_mask=0xFF, got 0x{(ctrl_rst >> 4) & 0xFF:02X}"

    # 1) 5-biosignal default mask 0x1F (ch 0=EEG, 1=ECG, 2=EMG, 3=SpO2/PPG, 4=Temp)
    await apb_write(dut, ADDR_CTRL, make_ctrl(en=1, drdy_irq_en=1, err_irq_en=1, chan_mask=0x1F))
    ctrl_5ch = await apb_read(dut, ADDR_CTRL)
    assert ((ctrl_5ch >> 4) & 0xFF) == 0x1F

    for ch in (0, 1, 2, 3, 4, 5, 6, 7, 8, 15):
        await push_sample(dut, 1000 + ch, ch=ch, connected=1, granted=1)

    assert await apb_read(dut, ADDR_SEQ_NUM) == 5
    assert (await apb_read(dut, ADDR_FIFO_LEVEL) & 0xFFFF) == 5
    for exp_ch in range(5):
        s, c, _, _ = decode_fifo_word(await apb_read(dut, ADDR_FIFO_DATA))
        assert (s, c) == (1000 + exp_ch, exp_ch)

    # 2) Sparse 8-bit mask including ch 4 and ch 7: 0b1001_0101 (0x95 -> ch 0, 2, 4, 7)
    await apb_write(dut, ADDR_CTRL, make_ctrl(en=1, drdy_irq_en=1, err_irq_en=1, fifo_clr=1, chan_mask=0x95))
    ctrl_8b = await apb_read(dut, ADDR_CTRL)
    assert ((ctrl_8b >> 4) & 0xFF) == 0x95

    for ch in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9):
        await push_sample(dut, 2000 + ch, ch=ch, connected=1, granted=1)

    assert (await apb_read(dut, ADDR_FIFO_LEVEL) & 0xFFFF) == 4
    for exp_ch in (0, 2, 4, 7):
        s, c, _, _ = decode_fifo_word(await apb_read(dut, ADDR_FIFO_DATA))
        assert (s, c) == (2000 + exp_ch, exp_ch)

    # 3) All 8 enabled (0xFF): ch >= 8 still cleanly masked off
    await apb_write(dut, ADDR_CTRL, make_ctrl(en=1, drdy_irq_en=1, err_irq_en=1, fifo_clr=1, chan_mask=0xFF))
    for ch in (7, 8, 9, 12, 15):
        await push_sample(dut, 3000 + ch, ch=ch, connected=1, granted=1)
    assert (await apb_read(dut, ADDR_FIFO_LEVEL) & 0xFFFF) == 1
    s, c, _, _ = decode_fifo_word(await apb_read(dut, ADDR_FIFO_DATA))
    assert (s, c) == (3007, 7)


@cocotb.test()
async def test_mid_operation_reset_and_pslverr(dut):
    cocotb.start_soon(Clock(dut.pclk, 20, unit="ns").start())
    await reset_dut(dut)

    # Unmapped APB pslverr check
    assert await apb_read(dut, 0xFC, expect_err=True) == 0
    await apb_write(dut, 0xFC, 0xCAFEBABE, expect_err=True)

    await apb_write(dut, ADDR_CTRL, make_ctrl(en=1, drdy_irq_en=1, err_irq_en=1, chan_mask=0xF))
    await push_sample(dut, 42, ch=0, connected=1, granted=1)
    assert await apb_read(dut, ADDR_SEQ_NUM) == 1

    await reset_dut(dut, cycles=3)
    assert await apb_read(dut, ADDR_SEQ_NUM) == 0
    assert await apb_read(dut, ADDR_FIFO_LEVEL) == 0
    assert (await apb_read(dut, ADDR_STATUS) & STAT_FIFO_EMPTY) != 0
    assert int(dut.irq_o.value) == 0
    assert int(dut.sample_req_o.value) == 0
    assert int(dut.wdt_kick_o.value) == 0
