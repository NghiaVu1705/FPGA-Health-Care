"""Deterministic unit & integration tests for sensor HAL, drivers, and ESP32 reader."""

from __future__ import annotations

import json
import math
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from firmware.sensors.drivers import (  # noqa: E402
    Ads1299_4Driver,
    Ads131m04Driver,
    CALIBRATION_STATUS_UNVALIDATED,
    DerivedSpo2Estimate,
    HalI2cBusAdapter,
    HalSpiBusAdapter,
    I2cBus,
    Lm75Driver,
    Max30102RefDriver,
    Mcp3204Driver,
    RawPpgSample,
    SpiBus,
    Tmp117Driver,
    crc16_ccitt,
    estimate_spo2_empirical,
)
from firmware.sensors.drivers.ads1299_4 import (  # noqa: E402
    CMD_RDATA,
    CMD_RDATAC,
    CMD_SDATAC,
    CMD_START,
    CMD_STOP,
    REG_CH1SET,
    REG_CONFIG1,
    REG_ID as ADS1299_REG_ID,
)
from firmware.sensors.drivers.ads131m04 import (  # noqa: E402
    CMD_RESET_ACK,
    REG_CLOCK,
    REG_GAIN1,
    sign_extend_24,
)
from firmware.sensors.drivers.mcp3204 import (  # noqa: E402
    CONSERVATIVE_3V3_MAX_SPS,
    MAX_SPS_AT_2V7,
    MAX_SPS_AT_5V0,
    max_sample_rate_for_vdd,
)
from firmware.sensors.drivers.ppg_spo2 import (  # noqa: E402
    MAX30102_I2C_ADDR,
    MAX30102_PART_ID_EXPECTED,
    REG_FIFO_DATA,
    REG_OVF_COUNTER,
    REG_PART_ID,
)
from firmware.sensors.drivers.temp_sensors import (  # noqa: E402
    TMP117_DEVICE_ID_EXPECTED,
    TMP117_REG_DEVICE_ID,
    TMP117_REG_TEMP,
)
from firmware.sensors.esp32 import (  # noqa: E402
    MULTI_RATE_SPEC_HZ,
    NodeMode,
    SensorNodeConfig,
    SensorReadScheduler,
    SensorStreamCallbacks,
)
from firmware.sensors.hal import (  # noqa: E402
    AsicApbConfig,
    BusTimeoutError,
    FaultCounters,
    FpgaMmioConfig,
    I2C_MASTER_BASE,
    I2cMasterHal,
    I2cNackError,
    MockRegisterBus,
    Provenance,
    RawSampleRecord,
    RawSampleRingBuffer,
    RecordingHeader,
    SENSOR_ACQ_BASE,
    SPI_MASTER_BASE,
    SampleFlag,
    SensorAcqHal,
    SpiMasterHal,
    UNASSIGNED_PIN_TBD,
    WATCHDOG_BASE,
    WATCHDOG_KICK_KEY,
    WatchdogHal,
    decode_records_binary,
    default_reference_profiles,
    encode_records_binary,
    records_to_jsonl,
)
from firmware.sensors.hal.reg_hal import (  # noqa: E402
    ACQ_CTRL_CHAN_MASK,
    ACQ_CTRL_CHAN_MASK_MASK,
    ACQ_CTRL_CHAN_MASK_SHIFT,
    ACQ_REG_CLIP_THRESH,
    ACQ_REG_CTRL,
    ACQ_REG_FIFO_DATA,
    ACQ_REG_FIFO_LEVEL,
    ACQ_REG_SEQ_NUM,
    ACQ_REG_STATUS,
    ACQ_REG_TIMESTAMP_HI,
    ACQ_REG_TIMESTAMP_LO,
    ACQ_STAT_CLIP_ERR,
    ACQ_STAT_DISCONNECT_ERR,
    ACQ_STAT_DRDY_IRQ,
    ACQ_STAT_FIFO_OVF,
    ACQ_STAT_TIMEOUT_ERR,
    ACQ_STAT_W1C_MASK,
    CTRL_CHAN_MASK_MASK,
    I2C_REG_CMD,
    I2C_REG_RXDATA,
    I2C_REG_STATUS,
    I2C_STAT_DONE,
    I2C_STAT_RX_ACK_ERR,
    SPI_REG_RXDATA,
    SPI_REG_STATUS,
    SPI_REG_TXDATA,
    SPI_REG_XFER_LEN,
    SPI_STAT_TIMEOUT_ERR,
    WDT_REG_KICK,
    WDT_REG_STATUS,
    WDT_STAT_ACTIVE,
    WDT_STAT_TIMEOUT_IRQ,
)
from firmware.sensors.hal.sensor_profile import (  # noqa: E402
    BIOSIGNAL_CH_ECG,
    BIOSIGNAL_CH_EEG,
    BIOSIGNAL_CH_EMG,
    BIOSIGNAL_CH_SPO2_PPG,
    BIOSIGNAL_CH_TEMP,
    DEFAULT_BIOSIGNAL_CHANNEL_MAP,
    DEFAULT_BIOSIGNAL_CHAN_MASK,
)


# ---------------------------------------------------------------------------
# Deterministic mock SPI / I2C transports
# ---------------------------------------------------------------------------
class ScriptedSpiBus(SpiBus):
    def __init__(self, handler=None):
        self.handler = handler
        self.mode = None
        self.max_hz = None
        self.cs_index = None
        self.tx_history = []
        self.rx_queue = []

    def configure(self, *, mode: int, max_hz: int, cs_index: int = 0) -> None:
        self.mode = mode
        self.max_hz = max_hz
        self.cs_index = cs_index

    def transfer(self, tx_bytes: bytes) -> bytes:
        self.tx_history.append(tx_bytes)
        if self.handler is not None:
            return self.handler(tx_bytes)
        return self.rx_queue.pop(0)


class MockI2cBus(I2cBus):
    def __init__(self):
        self.regs = {}
        self.nack_addrs = set()
        self.timeout_addrs = set()
        self.writes = []

    def seed_reg(self, addr7: int, reg: int, data: bytes) -> None:
        self.regs[(addr7, reg)] = bytes(data)

    def write_bytes(self, addr7: int, payload: bytes) -> None:
        if addr7 in self.nack_addrs:
            raise I2cNackError(f"Mock NACK @ 0x{addr7:02X}")
        if addr7 in self.timeout_addrs:
            raise BusTimeoutError(f"Mock timeout @ 0x{addr7:02X}")
        self.writes.append((addr7, bytes(payload)))
        if len(payload) >= 2:
            self.regs[(addr7, payload[0])] = bytes(payload[1:])

    def read_reg(self, addr7: int, reg: int, length: int) -> bytes:
        if addr7 in self.nack_addrs:
            raise I2cNackError(f"Mock NACK @ 0x{addr7:02X}")
        if addr7 in self.timeout_addrs:
            raise BusTimeoutError(f"Mock timeout @ 0x{addr7:02X}")
        data = self.regs.get((addr7, reg), b"\x00" * length)
        if len(data) < length:
            data = data + b"\x00" * (length - len(data))
        return data[:length]


# ---------------------------------------------------------------------------
# 1. Shared FPGA/ASIC Register HAL tests
# ---------------------------------------------------------------------------
def test_csr_offsets_match_contract():
    assert WATCHDOG_BASE == 0x0100
    assert SPI_MASTER_BASE == 0x0200
    assert I2C_MASTER_BASE == 0x0300
    assert SENSOR_ACQ_BASE == 0x0400

    fpga = FpgaMmioConfig(base_addr=0x4000_0000)
    asic = AsicApbConfig(base_addr=0x5000_0000)
    assert fpga.watchdog_base == 0x4000_0100
    assert asic.sensor_acq_base == 0x5000_0400
    assert fpga.bus_protocol == "wishbone_b4"
    assert asic.bus_protocol == "apb3"


def test_watchdog_spi_i2c_hal_operations():
    bus = MockRegisterBus()
    counters = FaultCounters()
    cfg = FpgaMmioConfig()

    # Watchdog
    wdt = WatchdogHal(bus, cfg.watchdog_base, counters)
    bus.seed(cfg.watchdog_base + WDT_REG_STATUS, WDT_STAT_ACTIVE | WDT_STAT_TIMEOUT_IRQ)
    bus.set_w1c_mask(cfg.watchdog_base + WDT_REG_STATUS, 0x3)
    wdt.configure(load_ticks=1000, window_min_ticks=100, lock=False)
    assert wdt.is_active()
    wdt.kick()
    assert bus.raw_get(cfg.watchdog_base + WDT_REG_KICK) == WATCHDOG_KICK_KEY
    assert counters.watchdog_kicks == 1
    wdt.clear_status(timeout_irq=True, reset_latched=False)
    assert wdt.read_status() == WDT_STAT_ACTIVE

    # SPI Master loopback + timeout
    spi_tx = []
    bus.on_write(cfg.spi_base + SPI_REG_TXDATA, lambda _cur, v: spi_tx.append(v & 0xFF))
    bus.on_read(cfg.spi_base + SPI_REG_RXDATA, lambda _cur: (spi_tx.pop(0) ^ 0xFF))
    bus.seed(cfg.spi_base + SPI_REG_STATUS, 0)
    spi = SpiMasterHal(bus, cfg.spi_base, counters)
    spi.configure(mode=1, clk_div=3, cs_sel=2)
    rx = spi.transfer(bytes([0x12, 0x34]))
    assert rx == bytes([0xED, 0xCB])
    assert (bus.raw_get(cfg.spi_base + SPI_REG_XFER_LEN) & 0xFFFF) == 2

    bus.seed(cfg.spi_base + SPI_REG_STATUS, SPI_STAT_TIMEOUT_ERR)
    bus.set_w1c_mask(cfg.spi_base + SPI_REG_STATUS, SPI_STAT_TIMEOUT_ERR)
    with pytest.raises(BusTimeoutError):
        spi.transfer(b"\xAA")
    assert counters.timeouts == 1

    # I2C Master done & NACK
    bus.seed(cfg.i2c_base + I2C_REG_STATUS, I2C_STAT_DONE)
    bus.set_w1c_mask(cfg.i2c_base + I2C_REG_STATUS, I2C_STAT_DONE | I2C_STAT_RX_ACK_ERR)
    bus.on_write(
        cfg.i2c_base + I2C_REG_CMD,
        lambda _cur, _v: bus.seed(cfg.i2c_base + I2C_REG_STATUS, I2C_STAT_DONE),
    )
    bus.seed(cfg.i2c_base + I2C_REG_RXDATA, 0x42)
    i2c = I2cMasterHal(bus, cfg.i2c_base, counters)
    i2c.configure(prescale=124, timeout_ticks=1000)
    assert i2c.read_reg(0x48, 0x00, 1) == b"\x42"

    bus.on_write(
        cfg.i2c_base + I2C_REG_CMD,
        lambda _cur, _v: bus.seed(cfg.i2c_base + I2C_REG_STATUS, I2C_STAT_RX_ACK_ERR),
    )
    with pytest.raises(I2cNackError):
        i2c.write_bytes(0x48, b"\x00")
    assert counters.disconnects == 1


def test_sensor_acq_hal_fifo_timestamp_clip_and_status():
    bus = MockRegisterBus()
    counters = FaultCounters()
    base = FpgaMmioConfig().sensor_acq_base
    acq = SensorAcqHal(bus, base, counters)

    # 8-bit channel mask constants & 5-biosignal default (0x1F)
    assert ACQ_CTRL_CHAN_MASK_SHIFT == 4
    assert ACQ_CTRL_CHAN_MASK_MASK == (0xFF << 4)
    assert ACQ_CTRL_CHAN_MASK == (0xFF << 4)
    assert CTRL_CHAN_MASK_MASK == (0xFF << 4)
    assert DEFAULT_BIOSIGNAL_CHAN_MASK == 0x1F
    assert (
        BIOSIGNAL_CH_EEG,
        BIOSIGNAL_CH_ECG,
        BIOSIGNAL_CH_EMG,
        BIOSIGNAL_CH_SPO2_PPG,
        BIOSIGNAL_CH_TEMP,
    ) == (0, 1, 2, 3, 4)
    assert set(DEFAULT_BIOSIGNAL_CHANNEL_MAP) == {0, 1, 2, 3, 4}

    # Default configure enables 5 biosignal channels (ch 0..4 => 0x1F)
    acq.configure(
        sample_period_ticks=100_000,
        timeout_limit_ticks=250_000,
        clip_hi_s16=30000,
        clip_lo_s16=-30000,
    )
    assert (bus.raw_get(base + ACQ_REG_CTRL) & ACQ_CTRL_CHAN_MASK_MASK) == (0x1F << 4)

    # Explicit 8-bit mask with ch 0..4 + ch 7 (0x9F)
    acq.configure(
        sample_period_ticks=100_000,
        timeout_limit_ticks=250_000,
        clip_hi_s16=30000,
        clip_lo_s16=-30000,
        chan_mask=0x9F,
    )
    assert (bus.raw_get(base + ACQ_REG_CTRL) & ACQ_CTRL_CHAN_MASK_MASK) == (0x9F << 4)
    with pytest.raises(ValueError, match="chan_mask"):
        acq.configure(
            sample_period_ticks=100_000,
            timeout_limit_ticks=250_000,
            chan_mask=0x100,
        )
    assert acq.get_clip_thresholds() == (-30000, 30000)

    # Seed FIFO entry: sample=-1234, ch=2, flags=0x5, seq_lsb8=0xAB
    sample_u16 = (-1234) & 0xFFFF
    word = sample_u16 | (2 << 16) | (0x5 << 20) | (0xAB << 24)
    bus.seed(base + ACQ_REG_FIFO_DATA, word)
    bus.seed(base + ACQ_REG_FIFO_LEVEL, 1 | (7 << 16))
    entries = acq.drain_fifo()
    assert len(entries) == 1
    assert entries[0].sample_s16 == -1234
    assert entries[0].ch_id == 2
    assert entries[0].flags == 0x5
    assert entries[0].seq_lsb8 == 0xAB
    assert counters.dropped_samples == 7

    # Torn-read safe 64-bit timestamp
    hi_reads = [0x1, 0x2, 0x2, 0x2]
    bus.on_read(base + ACQ_REG_TIMESTAMP_HI, lambda _cur: hi_reads.pop(0))
    bus.seed(base + ACQ_REG_TIMESTAMP_LO, 0xDEADBEEF)
    assert acq.read_timestamp64() == ((0x2 << 32) | 0xDEADBEEF)

    # W1C fault status accounting
    bus.set_w1c_mask(base + ACQ_REG_STATUS, ACQ_STAT_W1C_MASK)
    bus.seed(
        base + ACQ_REG_STATUS,
        ACQ_STAT_DRDY_IRQ | ACQ_STAT_FIFO_OVF | ACQ_STAT_TIMEOUT_ERR | ACQ_STAT_CLIP_ERR | ACQ_STAT_DISCONNECT_ERR,
    )
    acq.service_status_and_clear()
    assert counters.fifo_overflows == 1
    assert counters.timeouts == 1
    assert counters.clip_events == 1
    assert counters.disconnects == 1
    assert bus.raw_get(base + ACQ_REG_STATUS) == 0

    bus.seed(base + ACQ_REG_SEQ_NUM, 99)
    assert acq.read_seq_num() == 99
    assert acq.check_seq_monotonic(99, 100)
    assert not acq.check_seq_monotonic(99, 101)
    assert acq.check_seq_monotonic(0xFFFFFFFF, 0)
    assert acq.check_clip(30000, -30000, 30000)
    assert not acq.check_clip(0, -30000, 30000)


# ---------------------------------------------------------------------------
# 2. Sensor profiles & raw high-res recorder tests
# ---------------------------------------------------------------------------
def test_profiles_unpinned_and_raw_recorder_lossless():
    profiles = default_reference_profiles()
    assert {"mcp3204_3v3", "ads131m04", "ads1299_4", "ppg_max30102_ref", "tmp117", "lm75"} <= set(profiles)
    for prof in profiles.values():
        assert prof.reference_only is True
        assert "human" in prof.safety_notice.lower()
        for pin in prof.pins:
            assert pin.assignment == UNASSIGNED_PIN_TBD
            assert not pin.is_assigned
    assert math.isclose(profiles["ads1299_4"].lsb_uv, (4.5 / 24.0) * 1e6 / (1 << 23), rel_tol=1e-9)

    rb = RawSampleRingBuffer(capacity=3)
    codes = [-8388608, 0, 8388607, 4095]  # overflow evicts first
    for i, c in enumerate(codes):
        rb.push(RawSampleRecord(seq=i, timestamp_us=1000 + i, ch_id=i % 4, raw_code=c, bit_width=24, flags=i))
    assert len(rb) == 3
    assert rb.dropped_count == 1
    recs = rb.drain()
    assert [r.raw_code for r in recs] == [0, 8388607, 4095]

    blob = encode_records_binary(recs)
    decoded = decode_records_binary(blob)
    assert decoded == recs
    with pytest.raises(ValueError):
        decode_records_binary(b"XX" + blob[2:])

    hdr = RecordingHeader(
        stream_id="eeg_bench_0",
        provenance=Provenance.MOCK,
        datasheet_ref="TI SBAS499",
        modality="eeg",
        sample_rate_hz=256.0,
        resolution_bits=24,
        vref_volts=4.5,
        pga_gain=24.0,
        lsb_uv=profiles["ads1299_4"].lsb_uv,
        signed_codes=True,
    )
    lines = [json.loads(line) for line in records_to_jsonl(hdr, recs).strip().splitlines()]
    assert lines[0]["provenance"] == "MOCK"
    assert lines[1]["raw_code"] == 0


# ---------------------------------------------------------------------------
# 3. MCP3204 (DS21298E) tests
# ---------------------------------------------------------------------------
def test_mcp3204_vdd_rate_limits_and_transaction():
    spi = ScriptedSpiBus(lambda _tx: bytes((0x00, 0x0A, 0xBC)))  # 0xABC = 2748
    assert max_sample_rate_for_vdd(2.7) == MAX_SPS_AT_2V7
    assert max_sample_rate_for_vdd(5.0) == MAX_SPS_AT_5V0
    assert max_sample_rate_for_vdd(3.3) == CONSERVATIVE_3V3_MAX_SPS

    # STRICT: 96 kSPS @ 3.3 V MUST be rejected
    with pytest.raises(ValueError, match="96000 SPS rejected"):
        Mcp3204Driver(spi, vdd_volts=3.3, vref_volts=3.3, target_sps=96_000, sclk_hz=1_000_000)

    # STRICT: 51 kSPS @ 2.7 V rejected, 50 kSPS @ 1 MHz allowed
    with pytest.raises(ValueError):
        Mcp3204Driver(spi, vdd_volts=2.7, vref_volts=2.7, target_sps=51_000, sclk_hz=1_000_000)
    Mcp3204Driver(spi, vdd_volts=2.7, vref_volts=2.7, target_sps=50_000, sclk_hz=1_000_000)

    # 96 kSPS & 100 kSPS @ 5.0 V allowed
    Mcp3204Driver(spi, vdd_volts=5.0, vref_volts=5.0, target_sps=96_000, sclk_hz=2_000_000)
    Mcp3204Driver(spi, vdd_volts=5.0, vref_volts=5.0, target_sps=100_000, sclk_hz=2_000_000)

    # Reject invalid SPI mode
    with pytest.raises(ValueError):
        Mcp3204Driver(spi, vdd_volts=3.3, target_sps=1000, spi_mode=1)

    drv = Mcp3204Driver(spi, vdd_volts=3.3, vref_volts=3.3, target_sps=1000, sclk_hz=1_000_000)
    s = drv.read_channel(2, single_ended=True)
    assert s.tx_frame == bytes((0x06, 0x80, 0x00))
    assert s.raw_code == 0xABC
    assert not s.clipped

    # Clipping at 0 and 4095
    spi.handler = lambda _tx: bytes((0x00, 0x00, 0x00))
    assert drv.read_channel(0).clipped
    spi.handler = lambda _tx: bytes((0x00, 0x0F, 0xFF))
    assert drv.read_channel(0).clipped


# ---------------------------------------------------------------------------
# 4. ADS131M04 (SBAS890) tests
# ---------------------------------------------------------------------------
def test_ads131m04_crc_sign_extension_and_commands():
    assert sign_extend_24(0x800000) == -8_388_608
    assert sign_extend_24(0xFFFFFF) == -1
    assert sign_extend_24(0x7FFFFF) == 8_388_607

    ch_raw = [0x800000, 0xFFFFFF, 0x000123, 0x7FFFFF]
    status = 0x0500
    payload = status.to_bytes(2, "big") + b"\x00"
    for c in ch_raw:
        payload += c.to_bytes(3, "big")
    good_crc = crc16_ccitt(payload)
    good_frame = payload + good_crc.to_bytes(2, "big") + b"\x00"

    corrupt_crc = bytearray(good_frame)
    corrupt_crc[6] ^= 0x01  # flip bit inside channel 1

    ack_reset = CMD_RESET_ACK.to_bytes(2, "big") + b"\x00" * 16
    spi = ScriptedSpiBus()
    spi.rx_queue = [b"\x00" * 18, ack_reset, b"\x00" * 18, b"\x00" * 18, b"\x00" * 18, b"\x00" * 18, good_frame, bytes(corrupt_crc)]

    drv = Ads131m04Driver(spi, word_bytes=3, enable_crc=True)
    assert spi.mode == 1
    assert drv.reset() == CMD_RESET_ACK
    assert drv.set_osr(4096) & 0x1C == (0b101 << 2)
    assert drv.set_gains((1, 4, 16, 128)) == (0 | (2 << 4) | (4 << 8) | (7 << 12))
    assert spi.tx_history[4][:2] == drv.encode_wreg(REG_GAIN1, 1).to_bytes(2, "big")
    assert spi.tx_history[2][:2] == drv.encode_wreg(REG_CLOCK, 1).to_bytes(2, "big")

    f_ok = drv.read_sample_frame()
    assert f_ok.crc_valid
    assert f_ok.channels_s24 == (-8_388_608, -1, 0x123, 8_388_607)
    assert f_ok.flags & SampleFlag.CLIPPED
    assert not (f_ok.flags & SampleFlag.CRC_ERROR)

    f_bad = drv.read_sample_frame()
    assert not f_bad.crc_valid
    assert f_bad.flags & SampleFlag.CRC_ERROR


# ---------------------------------------------------------------------------
# 5. ADS1299-4 (SBAS499) tests
# ---------------------------------------------------------------------------
def test_ads1299_4_id_header_leadoff_and_rates():
    def pack_frame(hdr_nibble: int, loff_p: int, loff_n: int, gpio: int, chs):
        st = (hdr_nibble << 20) | (loff_p << 12) | (loff_n << 4) | (gpio & 0xF)
        b = bytearray(st.to_bytes(3, "big"))
        for c in chs:
            b.extend((c & 0xFFFFFF).to_bytes(3, "big"))
        return bytes(b)

    spi = ScriptedSpiBus()
    spi.rx_queue = [
        b"\x00\x00\x3C",  # valid ADS1299-4 ID (low 5 bits == 0x1C)
        b"\x00\x00\x3E",  # invalid (8-ch ADS1299)
        b"\x00",          # SDATAC
        b"\x00\x00\x00",  # WREG CONFIG1
        b"\x00\x00\x00",  # WREG CH1SET
        b"\x00" + pack_frame(0b1100, 0x02, 0x01, 0x5, [-5000, 0, 5000, 1234]),
        pack_frame(0b0101, 0x00, 0x00, 0x0, [0, 0, 0, 0]),
    ]
    drv = Ads1299_4Driver(spi)
    assert spi.mode == 1
    assert "human" in drv.safety_notice.lower()
    assert drv.verify_device_id() == 0x3C
    with pytest.raises(RuntimeError):
        drv.verify_device_id()

    drv.exit_rdatac()
    assert spi.tx_history[-1] == bytes([CMD_SDATAC])
    assert drv.set_data_rate(500) == 0x95
    assert spi.tx_history[-1] == bytes([0x40 | REG_CONFIG1, 0x00, 0x95])
    ch_val = drv.configure_channel(0, gain=24, mux=0)
    assert ch_val == 0x60
    assert spi.tx_history[-1] == bytes([0x40 | REG_CH1SET, 0x00, 0x60])

    fr = drv.read_data_rdata()
    assert fr.header_valid
    assert fr.lead_off_detected
    assert fr.loff_statp == 0x02 and fr.loff_statn == 0x01 and fr.gpio_nibble == 0x5
    assert fr.channels_s24 == (-5000, 0, 5000, 1234)
    assert fr.flags & SampleFlag.LEAD_OFF_P
    assert fr.flags & SampleFlag.LEAD_OFF_N

    fr_bad = drv.read_data_rdatac()
    assert not fr_bad.header_valid
    assert fr_bad.flags & SampleFlag.DISCONNECT


# ---------------------------------------------------------------------------
# 6. Optical PPG / SpO2 strict separation tests
# ---------------------------------------------------------------------------
def test_ppg_raw_strictly_separated_from_spo2():
    i2c = MockI2cBus()
    i2c.seed_reg(MAX30102_I2C_ADDR, REG_PART_ID, bytes([MAX30102_PART_ID_EXPECTED]))
    i2c.seed_reg(MAX30102_I2C_ADDR, REG_OVF_COUNTER, bytes([0]))
    # Pack 18-bit Red=100000, IR=120000 with upper junk bits to verify 18-bit masking
    red_word = (0xC00000 | 100_000).to_bytes(3, "big")
    ir_word = (0x800000 | 120_000).to_bytes(3, "big")
    i2c.seed_reg(MAX30102_I2C_ADDR, REG_FIFO_DATA, red_word + ir_word)

    drv = Max30102RefDriver(i2c)
    assert drv.reference_profile_only is True
    assert drv.verify_part_id() == MAX30102_PART_ID_EXPECTED
    raw = drv.read_raw_sample(seq=0, timestamp_us=1000)
    assert isinstance(raw, RawPpgSample)
    assert raw.red_raw == 100_000 and raw.ir_raw == 120_000
    assert not hasattr(raw, "spo2_pct")

    # Good pulsatile window -> unvalidated empirical estimate
    window = [
        RawPpgSample(
            seq=i,
            timestamp_us=i * 10_000,
            red_raw=100_000 + int(1_000 * math.sin(2 * math.pi * i / 20)),
            ir_raw=120_000 + int(2_000 * math.sin(2 * math.pi * i / 20)),
        )
        for i in range(40)
    ]
    est = estimate_spo2_empirical(window)
    assert isinstance(est, DerivedSpo2Estimate)
    assert est.calibration_status == CALIBRATION_STATUS_UNVALIDATED
    assert est.quality_ok and est.spo2_pct is not None
    assert 90.0 <= est.spo2_pct <= 100.0

    # Finger-off rejected
    fo = estimate_spo2_empirical([RawPpgSample(i, i * 10_000, 1000, 2000) for i in range(30)])
    assert not fo.quality_ok and fo.spo2_pct is None and (fo.flags & SampleFlag.FINGER_OFF)

    # Saturation rejected
    sat = estimate_spo2_empirical([RawPpgSample(i, i * 10_000, 0x3FF00, 120_000) for i in range(30)])
    assert not sat.quality_ok and sat.spo2_pct is None and (sat.flags & SampleFlag.SATURATED)


# ---------------------------------------------------------------------------
# 7. TMP117 & LM75 tests
# ---------------------------------------------------------------------------
def test_tmp117_and_lm75_math_and_disconnect():
    i2c = MockI2cBus()
    i2c.seed_reg(0x48, TMP117_REG_DEVICE_ID, TMP117_DEVICE_ID_EXPECTED.to_bytes(2, "big"))
    tmp = Tmp117Driver(i2c, addr7=0x48)
    assert tmp.verify_device_id() == 0x0117

    # +37.5 °C = 37.5 / 0.0078125 = 4800
    i2c.seed_reg(0x48, TMP117_REG_TEMP, (4800).to_bytes(2, "big", signed=True))
    s_pos = tmp.read_temperature()
    assert s_pos.valid and math.isclose(s_pos.temp_c, 37.5, abs_tol=1e-6)

    # -10.25 °C = -1312
    i2c.seed_reg(0x48, TMP117_REG_TEMP, (-1312).to_bytes(2, "big", signed=True))
    s_neg = tmp.read_temperature()
    assert s_neg.valid and math.isclose(s_neg.temp_c, -10.25, abs_tol=1e-6)

    # Out-of-range
    i2c.seed_reg(0x48, TMP117_REG_TEMP, (25000).to_bytes(2, "big", signed=True))
    assert not tmp.read_temperature().valid

    # NACK disconnect
    i2c.nack_addrs.add(0x48)
    s_disc = tmp.read_temperature()
    assert not s_disc.valid and (s_disc.flags & SampleFlag.DISCONNECT)

    # LM75A 11-bit (0.125 °C/LSB) & LM75B 9-bit (0.5 °C/LSB)
    i2c2 = MockI2cBus()
    lm11 = Lm75Driver(i2c2, addr7=0x49, bits=11)
    # -25.125 °C -> -201 << 5
    i2c2.seed_reg(0x49, 0x00, ((-201 << 5) & 0xFFFF).to_bytes(2, "big"))
    r11 = lm11.read_temperature()
    assert r11.valid and math.isclose(r11.temp_c, -25.125, abs_tol=1e-6)

    lm9 = Lm75Driver(i2c2, addr7=0x4A, bits=9)
    # -0.5 °C -> -1 << 7 = 0xFF80
    i2c2.seed_reg(0x4A, 0x00, ((-1 << 7) & 0xFFFF).to_bytes(2, "big"))
    r9 = lm9.read_temperature()
    assert r9.valid and math.isclose(r9.temp_c, -0.5, abs_tol=1e-6)


# ---------------------------------------------------------------------------
# 8. ESP32 independent multi-rate scheduler & header checks
# ---------------------------------------------------------------------------
def test_esp32_scheduler_modes_cadence_and_fault_injection():
    # STIMULUS_REPLAY coexistence: refuses live polling
    sched_replay = SensorReadScheduler(
        SensorNodeConfig(mode=NodeMode.STIMULUS_REPLAY),
        SensorStreamCallbacks(),
    )
    with pytest.raises(RuntimeError, match="STIMULUS_REPLAY"):
        sched_replay.step(0)

    kicks = [0]
    def _kick():
        kicks[0] += 1

    cb = SensorStreamCallbacks(
        read_eeg=lambda t: (int(500 * math.sin(t * 1e-4)), 24, int(SampleFlag.MOCK_DATA)),
        read_ecg=lambda t: (1000, 24, int(SampleFlag.MOCK_DATA)),
        read_emg=lambda t: (-300, 12, int(SampleFlag.MOCK_DATA)),
        read_ppg_raw=lambda seq, t: RawPpgSample(
            seq=seq,
            timestamp_us=t,
            red_raw=100_000 + int(1000 * math.sin(seq * 0.4)),
            ir_raw=120_000 + int(2000 * math.sin(seq * 0.4)),
        ),
        read_temp=lambda _t: Tmp117Driver(MockI2cBus()).read_temperature(),
        kick_watchdog=_kick,
    )
    # Use a seeded TMP117 temp callback
    temp_i2c = MockI2cBus()
    temp_i2c.seed_reg(0x48, TMP117_REG_TEMP, (4672).to_bytes(2, "big", signed=True))  # 36.5 °C
    tmp_drv = Tmp117Driver(temp_i2c)
    cb.read_temp = lambda _t: tmp_drv.read_temperature()

    sched = SensorReadScheduler(SensorNodeConfig(mode=NodeMode.LIVE_SENSOR_READ), cb)
    # Step cleanly through [0, 999_000] µs at 1 ms resolution (1000 ticks = 1.0 s)
    for ms in range(1000):
        sched.step(ms * 1000)

    assert sched.stats.stream_counts["eeg"] == MULTI_RATE_SPEC_HZ["eeg"]
    assert sched.stats.stream_counts["ecg"] == MULTI_RATE_SPEC_HZ["ecg"]
    assert sched.stats.stream_counts["emg"] == MULTI_RATE_SPEC_HZ["emg"]
    assert sched.stats.stream_counts["ppg_raw"] == MULTI_RATE_SPEC_HZ["ppg_raw"]
    assert sched.stats.stream_counts["spo2_summary"] == MULTI_RATE_SPEC_HZ["spo2_summary"]
    assert sched.stats.stream_counts["temp_summary"] == MULTI_RATE_SPEC_HZ["temp_summary"]
    assert kicks[0] == 1000
    assert math.isclose(sched.temp_samples[0].temp_c, 36.5, abs_tol=1e-6)
    assert sched.spo2_estimates[0].calibration_status == CALIBRATION_STATUS_UNVALIDATED

    # Fault injection: stuck DRDY triggers timeout & suppresses watchdog kick
    fault_kicks = [0]
    sched_fault = SensorReadScheduler(
        SensorNodeConfig(drdy_timeout_us=2000, max_consecutive_faults_before_wdt_hold=2),
        SensorStreamCallbacks(
            read_eeg=lambda _t: (0, 24, 0),
            drdy_eeg=lambda: False,
            kick_watchdog=lambda: fault_kicks.__setitem__(0, fault_kicks[0] + 1),
        ),
    )
    for ms in range(10):
        sched_fault.step(ms * 1000)
    assert sched_fault.stats.faults.timeouts >= 2
    assert sched_fault.stats.watchdog_suppressed > 0


def test_hal_bus_adapters_and_ads131m04_word_lengths():
    bus = MockRegisterBus()
    cfg = AsicApbConfig()
    spi_tx = []
    bus.on_write(cfg.spi_base + SPI_REG_TXDATA, lambda _c, v: spi_tx.append(v & 0xFF))
    bus.on_read(cfg.spi_base + SPI_REG_RXDATA, lambda _c: spi_tx.pop(0))
    bus.seed(cfg.spi_base + SPI_REG_STATUS, 0)
    spi_adapter = HalSpiBusAdapter(SpiMasterHal(bus, cfg.spi_base), sys_clk_hz=50_000_000, cs_index=1)
    spi_adapter.configure(mode=1, max_hz=4_000_000)
    assert spi_adapter.transfer(b"\x11\x22\x33") == b"\x11\x22\x33"

    bus.seed(cfg.i2c_base + I2C_REG_STATUS, I2C_STAT_DONE)
    bus.set_w1c_mask(cfg.i2c_base + I2C_REG_STATUS, I2C_STAT_DONE)
    bus.on_write(
        cfg.i2c_base + I2C_REG_CMD,
        lambda _c, _v: bus.seed(cfg.i2c_base + I2C_REG_STATUS, I2C_STAT_DONE),
    )
    bus.seed(cfg.i2c_base + I2C_REG_RXDATA, 0x15)
    i2c_adapter = HalI2cBusAdapter(I2cMasterHal(bus, cfg.i2c_base))
    assert i2c_adapter.read_reg(MAX30102_I2C_ADDR, REG_PART_ID, 1) == b"\x15"

    # ADS131M04 16-bit and 32-bit framing lengths
    for wb in (2, 4):
        sp = ScriptedSpiBus(lambda tx: b"\x00" * len(tx))
        d = Ads131m04Driver(sp, word_bytes=wb, enable_crc=False)
        fr = d.read_sample_frame()
        assert len(fr.raw_frame) == 6 * wb
        assert fr.crc_valid


def test_esp32_c_header_syntax_if_compiler_available():
    hdr = REPO_ROOT / "firmware" / "sensors" / "esp32" / "esp32_sensor_node.h"
    text = hdr.read_text()
    assert "ESP32_SENSOR_PIN_TBD" in text
    assert "BENCH_PHANTOM_ONLY" in text
    assert "HC_NODE_MODE_STIMULUS_REPLAY" in text
    assert "HC_NODE_MODE_LIVE_SENSOR_READ" in text
    cc = shutil.which("clang")
    if cc:
        c_src = (
            f'#include "{hdr}"\n'
            "int hc_smoke(void) {\n"
            "  hc_sensor_pinmap_t p = HC_SENSOR_PINMAP_TBD_INIT;\n"
            "  (void)p;\n"
            "  return hc_should_kick_watchdog(1u, 8u) && !hc_should_kick_watchdog(8u, 8u) ? 0 : 1;\n"
            "}\n"
        )
        res = subprocess.run(
            [cc, "-std=c99", "-Wall", "-Wextra", "-Werror", "-fsyntax-only", "-x", "c", "-"],
            input=c_src,
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0, res.stderr
