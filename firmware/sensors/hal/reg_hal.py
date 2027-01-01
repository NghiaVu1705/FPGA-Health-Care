"""Shared FPGA/ASIC Register HAL matching the CSR map contract bit-for-bit.

Contract base offsets (relative to configurable ``base_addr`` for FPGA Wishbone
MMIO vs ASIC APB bridge mapping):
- ``WATCHDOG_BASE   = 0x0100``
- ``SPI_MASTER_BASE = 0x0200``
- ``I2C_MASTER_BASE = 0x0300``
- ``SENSOR_ACQ_BASE = 0x0400``

No board-specific physical base address or GPIO pinout is asserted as final;
``FpgaMmioConfig`` and ``AsicApbConfig`` expose parameterized base addresses.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Shared peripheral base offsets (identical across FPGA Wishbone & ASIC APB)
# ---------------------------------------------------------------------------
WATCHDOG_BASE = 0x0100
SPI_MASTER_BASE = 0x0200
I2C_MASTER_BASE = 0x0300
SENSOR_ACQ_BASE = 0x0400

# ---------------------------------------------------------------------------
# Watchdog Timer CSR map (WATCHDOG_BASE + offset)
# ---------------------------------------------------------------------------
WDT_REG_CTRL = 0x00        # [0]=en, [1]=irq_en, [2]=reset_en, [3]=lock
WDT_REG_LOAD = 0x04
WDT_REG_VALUE = 0x08       # RO
WDT_REG_KICK = 0x0C        # write WATCHDOG_KICK_KEY
WDT_REG_STATUS = 0x10      # [0]=timeout_irq W1C, [1]=wdt_reset_latched W1C, [2]=active
WDT_REG_WINDOW_MIN = 0x14

WATCHDOG_KICK_KEY = 0x5A5AA5A5

WDT_CTRL_EN = 1 << 0
WDT_CTRL_IRQ_EN = 1 << 1
WDT_CTRL_RESET_EN = 1 << 2
WDT_CTRL_LOCK = 1 << 3

WDT_STAT_TIMEOUT_IRQ = 1 << 0
WDT_STAT_RESET_LATCHED = 1 << 1
WDT_STAT_ACTIVE = 1 << 2

# ---------------------------------------------------------------------------
# SPI Master CSR map (SPI_MASTER_BASE + offset)
# ---------------------------------------------------------------------------
SPI_REG_CTRL = 0x00        # [0]=en, [1]=cpol, [2]=cpha, [3]=cs_auto, [7:4]=cs_sel, [15:8]=clk_div
SPI_REG_STATUS = 0x04      # [0]=busy,[1]=tx_empty,[2]=tx_full,[3]=rx_empty,[4]=rx_full,[5]=done_irq W1C,[6]=timeout_err W1C
SPI_REG_TXDATA = 0x08
SPI_REG_RXDATA = 0x0C
SPI_REG_XFER_LEN = 0x10    # [15:0]=len, [16]=start
SPI_REG_CS_CTRL = 0x14
SPI_REG_FIFO_LEVEL = 0x18  # [7:0]=tx, [15:8]=rx

SPI_CTRL_EN = 1 << 0
SPI_CTRL_CPOL = 1 << 1
SPI_CTRL_CPHA = 1 << 2
SPI_CTRL_CS_AUTO = 1 << 3
SPI_CTRL_CS_SEL_SHIFT = 4
SPI_CTRL_CS_SEL_MASK = 0xF << SPI_CTRL_CS_SEL_SHIFT
SPI_CTRL_CLK_DIV_SHIFT = 8
SPI_CTRL_CLK_DIV_MASK = 0xFF << SPI_CTRL_CLK_DIV_SHIFT

SPI_STAT_BUSY = 1 << 0
SPI_STAT_TX_EMPTY = 1 << 1
SPI_STAT_TX_FULL = 1 << 2
SPI_STAT_RX_EMPTY = 1 << 3
SPI_STAT_RX_FULL = 1 << 4
SPI_STAT_DONE_IRQ = 1 << 5
SPI_STAT_TIMEOUT_ERR = 1 << 6

SPI_XFER_LEN_MASK = 0xFFFF
SPI_XFER_START = 1 << 16

# ---------------------------------------------------------------------------
# I2C Master CSR map (I2C_MASTER_BASE + offset)
# ---------------------------------------------------------------------------
I2C_REG_CTRL = 0x00        # [0]=en, [15:8]=prescale
I2C_REG_CMD = 0x04         # [0]=start,[1]=stop,[2]=read,[3]=write,[4]=ack_nack,[5]=go
I2C_REG_STATUS = 0x08      # [0]=busy,[1]=rx_ack_err W1C,[2]=arb_lost W1C,[3]=done W1C,[4]=timeout_err W1C,[5]=bus_busy
I2C_REG_TXDATA = 0x0C
I2C_REG_RXDATA = 0x10
I2C_REG_TIMEOUT_CFG = 0x14

I2C_CTRL_EN = 1 << 0
I2C_CTRL_PRESCALE_SHIFT = 8
I2C_CTRL_PRESCALE_MASK = 0xFF << I2C_CTRL_PRESCALE_SHIFT

I2C_CMD_START = 1 << 0
I2C_CMD_STOP = 1 << 1
I2C_CMD_READ = 1 << 2
I2C_CMD_WRITE = 1 << 3
I2C_CMD_ACK_NACK = 1 << 4
I2C_CMD_GO = 1 << 5

I2C_STAT_BUSY = 1 << 0
I2C_STAT_RX_ACK_ERR = 1 << 1
I2C_STAT_ARB_LOST = 1 << 2
I2C_STAT_DONE = 1 << 3
I2C_STAT_TIMEOUT_ERR = 1 << 4
I2C_STAT_BUS_BUSY = 1 << 5

# ---------------------------------------------------------------------------
# Sensor Acquisition Controller CSR map (SENSOR_ACQ_BASE + offset)
# ---------------------------------------------------------------------------
ACQ_REG_CTRL = 0x00          # [0]=en,[1]=drdy_irq_en,[2]=err_irq_en,[3]=fifo_clr,[11:4]=chan_mask
ACQ_REG_STATUS = 0x04        # [0]=drdy_irq W1C,[1]=fifo_empty,[2]=fifo_full,[3]=fifo_ovf W1C,[4]=timeout_err W1C,[5]=clip_err W1C,[6]=disconnect_err W1C,[7]=sample_req_active
ACQ_REG_SAMPLE_PERIOD = 0x08
ACQ_REG_TIMEOUT_LIMIT = 0x0C
ACQ_REG_CLIP_THRESH = 0x10   # [15:0]=hi, [31:16]=lo signed
ACQ_REG_FIFO_DATA = 0x14     # [15:0]=sample,[19:16]=ch_id,[23:20]=flags,[31:24]=seq[7:0]
ACQ_REG_TIMESTAMP_LO = 0x18
ACQ_REG_TIMESTAMP_HI = 0x1C
ACQ_REG_FIFO_LEVEL = 0x20    # [15:0]=count,[31:16]=drop_count
ACQ_REG_SEQ_NUM = 0x24

ACQ_CTRL_EN = 1 << 0
ACQ_CTRL_DRDY_IRQ_EN = 1 << 1
ACQ_CTRL_ERR_IRQ_EN = 1 << 2
ACQ_CTRL_FIFO_CLR = 1 << 3
ACQ_CTRL_CHAN_MASK_SHIFT = 4
ACQ_CTRL_CHAN_MASK_MASK = 0xFF << ACQ_CTRL_CHAN_MASK_SHIFT
ACQ_CTRL_CHAN_MASK = ACQ_CTRL_CHAN_MASK_MASK
CTRL_CHAN_MASK_MASK = ACQ_CTRL_CHAN_MASK_MASK

ACQ_STAT_DRDY_IRQ = 1 << 0
ACQ_STAT_FIFO_EMPTY = 1 << 1
ACQ_STAT_FIFO_FULL = 1 << 2
ACQ_STAT_FIFO_OVF = 1 << 3
ACQ_STAT_TIMEOUT_ERR = 1 << 4
ACQ_STAT_CLIP_ERR = 1 << 5
ACQ_STAT_DISCONNECT_ERR = 1 << 6
ACQ_STAT_SAMPLE_REQ_ACTIVE = 1 << 7

ACQ_STAT_W1C_MASK = (
    ACQ_STAT_DRDY_IRQ
    | ACQ_STAT_FIFO_OVF
    | ACQ_STAT_TIMEOUT_ERR
    | ACQ_STAT_CLIP_ERR
    | ACQ_STAT_DISCONNECT_ERR
)


def _to_signed16(val: int) -> int:
    val &= 0xFFFF
    return val - 0x10000 if val & 0x8000 else val


class HalError(RuntimeError):
    """Base exception for HAL transport/protocol errors."""


class BusTimeoutError(HalError):
    """Raised when a peripheral busy/done poll or sensor DRDY wait times out."""


class I2cNackError(HalError):
    """Raised when an I2C target fails to acknowledge address or data."""


class I2cArbitrationLostError(HalError):
    """Raised when the I2C master loses bus arbitration."""


@dataclass(frozen=True)
class BusConfig:
    """Base configuration mapping peripheral CSR offsets onto a bus fabric."""

    name: str
    base_addr: int
    bus_protocol: str
    sys_clk_hz: int
    watchdog_offset: int = WATCHDOG_BASE
    spi_offset: int = SPI_MASTER_BASE
    i2c_offset: int = I2C_MASTER_BASE
    sensor_acq_offset: int = SENSOR_ACQ_BASE

    @property
    def watchdog_base(self) -> int:
        return self.base_addr + self.watchdog_offset

    @property
    def spi_base(self) -> int:
        return self.base_addr + self.spi_offset

    @property
    def i2c_base(self) -> int:
        return self.base_addr + self.i2c_offset

    @property
    def sensor_acq_base(self) -> int:
        return self.base_addr + self.sensor_acq_offset


@dataclass(frozen=True)
class FpgaMmioConfig(BusConfig):
    """Configurable FPGA Wishbone/MMIO peripheral mapping (not board-final)."""

    name: str = "fpga_wishbone_mmio"
    base_addr: int = 0x4000_0000
    bus_protocol: str = "wishbone_b4"
    sys_clk_hz: int = 50_000_000


@dataclass(frozen=True)
class AsicApbConfig(BusConfig):
    """Configurable ASIC APB bridge peripheral mapping (not tapeout-final)."""

    name: str = "asic_apb"
    base_addr: int = 0x4000_0000
    bus_protocol: str = "apb3"
    sys_clk_hz: int = 50_000_000


@dataclass
class FaultCounters:
    """Cumulative acquisition fault and integrity error counters."""

    timeouts: int = 0
    disconnects: int = 0
    crc_errors: int = 0
    clip_events: int = 0
    fifo_overflows: int = 0
    dropped_samples: int = 0
    watchdog_kicks: int = 0
    watchdog_resets: int = 0

    def total_errors(self) -> int:
        return (
            self.timeouts
            + self.disconnects
            + self.crc_errors
            + self.clip_events
            + self.fifo_overflows
        )


class RegisterBus(ABC):
    """Minimal 32-bit aligned MMIO register bus interface."""

    @abstractmethod
    def read32(self, addr: int) -> int:
        """Read an unsigned 32-bit word from ``addr``."""

    @abstractmethod
    def write32(self, addr: int, value: int) -> None:
        """Write an unsigned 32-bit word to ``addr``."""

    def _check_aligned(self, addr: int) -> None:
        if addr < 0 or (addr & 0x3) != 0:
            raise ValueError(f"Unaligned or negative register address: 0x{addr:X}")


class MockRegisterBus(RegisterBus):
    """Deterministic in-memory 32-bit register bus with optional callbacks."""

    def __init__(self) -> None:
        self._regs: Dict[int, int] = {}
        self._read_hooks: Dict[int, Callable[[int], int]] = {}
        self._write_hooks: Dict[int, Callable[[int, int], None]] = {}
        self._w1c_masks: Dict[int, int] = {}
        self.access_log: List[Tuple[str, int, int]] = []

    def seed(self, addr: int, value: int) -> None:
        self._check_aligned(addr)
        self._regs[addr] = value & 0xFFFFFFFF

    def raw_get(self, addr: int) -> int:
        return self._regs.get(addr, 0)

    def set_w1c_mask(self, addr: int, mask: int) -> None:
        self._check_aligned(addr)
        self._w1c_masks[addr] = mask & 0xFFFFFFFF

    def on_read(self, addr: int, fn: Callable[[int], int]) -> None:
        self._check_aligned(addr)
        self._read_hooks[addr] = fn

    def on_write(self, addr: int, fn: Callable[[int, int], None]) -> None:
        self._check_aligned(addr)
        self._write_hooks[addr] = fn

    def read32(self, addr: int) -> int:
        self._check_aligned(addr)
        if addr in self._read_hooks:
            val = self._read_hooks[addr](self._regs.get(addr, 0)) & 0xFFFFFFFF
        else:
            val = self._regs.get(addr, 0)
        self.access_log.append(("R", addr, val))
        return val

    def write32(self, addr: int, value: int) -> None:
        self._check_aligned(addr)
        val = value & 0xFFFFFFFF
        self.access_log.append(("W", addr, val))
        if addr in self._write_hooks:
            self._write_hooks[addr](self._regs.get(addr, 0), val)
            return
        if addr in self._w1c_masks:
            w1c = self._w1c_masks[addr]
            cur = self._regs.get(addr, 0)
            # Preserve non-W1C (e.g. RO active/empty/full) bits; clear W1C bits written as 1.
            self._regs[addr] = (cur & ~w1c) | (cur & w1c & ~val)
        else:
            self._regs[addr] = val


class WatchdogHal:
    """Typed HAL for the shared Watchdog Timer CSR block."""

    def __init__(
        self,
        bus: RegisterBus,
        base_addr: int,
        counters: Optional[FaultCounters] = None,
    ) -> None:
        self.bus = bus
        self.base = base_addr
        self.counters = counters if counters is not None else FaultCounters()

    def configure(
        self,
        load_ticks: int,
        window_min_ticks: int = 0,
        *,
        enable: bool = True,
        irq_enable: bool = True,
        reset_enable: bool = True,
        lock: bool = False,
    ) -> None:
        if load_ticks <= 0 or load_ticks > 0xFFFFFFFF:
            raise ValueError(f"load_ticks out of uint32 range: {load_ticks}")
        if window_min_ticks < 0 or window_min_ticks >= load_ticks:
            raise ValueError("window_min_ticks must be in [0, load_ticks)")
        self.bus.write32(self.base + WDT_REG_LOAD, load_ticks)
        self.bus.write32(self.base + WDT_REG_WINDOW_MIN, window_min_ticks)
        ctrl = 0
        if enable:
            ctrl |= WDT_CTRL_EN
        if irq_enable:
            ctrl |= WDT_CTRL_IRQ_EN
        if reset_enable:
            ctrl |= WDT_CTRL_RESET_EN
        if lock:
            ctrl |= WDT_CTRL_LOCK
        self.bus.write32(self.base + WDT_REG_CTRL, ctrl)

    def read_value(self) -> int:
        return self.bus.read32(self.base + WDT_REG_VALUE)

    def read_status(self) -> int:
        return self.bus.read32(self.base + WDT_REG_STATUS)

    def is_active(self) -> bool:
        return bool(self.read_status() & WDT_STAT_ACTIVE)

    def was_reset_latched(self) -> bool:
        return bool(self.read_status() & WDT_STAT_RESET_LATCHED)

    def kick(self) -> None:
        self.bus.write32(self.base + WDT_REG_KICK, WATCHDOG_KICK_KEY)
        self.counters.watchdog_kicks += 1

    def clear_status(self, *, timeout_irq: bool = True, reset_latched: bool = True) -> None:
        mask = 0
        if timeout_irq:
            mask |= WDT_STAT_TIMEOUT_IRQ
        if reset_latched:
            mask |= WDT_STAT_RESET_LATCHED
        if mask:
            self.bus.write32(self.base + WDT_REG_STATUS, mask)


class SpiMasterHal:
    """Typed HAL for the shared SPI Master CSR block."""

    def __init__(
        self,
        bus: RegisterBus,
        base_addr: int,
        counters: Optional[FaultCounters] = None,
    ) -> None:
        self.bus = bus
        self.base = base_addr
        self.counters = counters if counters is not None else FaultCounters()

    def configure(
        self,
        *,
        mode: int = 0,
        clk_div: int = 4,
        cs_sel: int = 0,
        cs_auto: bool = True,
        enable: bool = True,
    ) -> None:
        if mode not in (0, 1, 2, 3):
            raise ValueError(f"Invalid SPI mode: {mode}")
        if not (0 <= clk_div <= 0xFF):
            raise ValueError(f"clk_div out of range 0..255: {clk_div}")
        if not (0 <= cs_sel <= 0xF):
            raise ValueError(f"cs_sel out of range 0..15: {cs_sel}")
        ctrl = (clk_div << SPI_CTRL_CLK_DIV_SHIFT) | (cs_sel << SPI_CTRL_CS_SEL_SHIFT)
        if enable:
            ctrl |= SPI_CTRL_EN
        if mode & 0b10:
            ctrl |= SPI_CTRL_CPOL
        if mode & 0b01:
            ctrl |= SPI_CTRL_CPHA
        if cs_auto:
            ctrl |= SPI_CTRL_CS_AUTO
        self.bus.write32(self.base + SPI_REG_CTRL, ctrl)

    def read_status(self) -> int:
        return self.bus.read32(self.base + SPI_REG_STATUS)

    def fifo_levels(self) -> Tuple[int, int]:
        lvl = self.bus.read32(self.base + SPI_REG_FIFO_LEVEL)
        return (lvl & 0xFF, (lvl >> 8) & 0xFF)

    def set_cs_manual(self, cs_mask: int) -> None:
        self.bus.write32(self.base + SPI_REG_CS_CTRL, cs_mask & 0xF)

    def clear_errors(self) -> None:
        self.bus.write32(
            self.base + SPI_REG_STATUS,
            SPI_STAT_DONE_IRQ | SPI_STAT_TIMEOUT_ERR,
        )

    def transfer(self, tx_bytes: bytes, max_polls: int = 1024) -> bytes:
        n = len(tx_bytes)
        if n == 0 or n > SPI_XFER_LEN_MASK:
            raise ValueError(f"SPI transfer length must be 1..{SPI_XFER_LEN_MASK}, got {n}")
        for b in tx_bytes:
            self.bus.write32(self.base + SPI_REG_TXDATA, b & 0xFF)
        self.bus.write32(self.base + SPI_REG_XFER_LEN, (n & SPI_XFER_LEN_MASK) | SPI_XFER_START)

        for _ in range(max_polls):
            stat = self.read_status()
            if stat & SPI_STAT_TIMEOUT_ERR:
                self.counters.timeouts += 1
                self.bus.write32(self.base + SPI_REG_STATUS, SPI_STAT_TIMEOUT_ERR)
                raise BusTimeoutError("SPI master reported TIMEOUT_ERR")
            if (stat & SPI_STAT_BUSY) == 0:
                break
        else:
            self.counters.timeouts += 1
            raise BusTimeoutError(f"SPI master poll exceeded {max_polls} iterations")

        if self.read_status() & SPI_STAT_DONE_IRQ:
            self.bus.write32(self.base + SPI_REG_STATUS, SPI_STAT_DONE_IRQ)

        rx = bytearray()
        for _ in range(n):
            rx.append(self.bus.read32(self.base + SPI_REG_RXDATA) & 0xFF)
        return bytes(rx)


class I2cMasterHal:
    """Typed HAL for the shared I2C Master CSR block."""

    def __init__(
        self,
        bus: RegisterBus,
        base_addr: int,
        counters: Optional[FaultCounters] = None,
    ) -> None:
        self.bus = bus
        self.base = base_addr
        self.counters = counters if counters is not None else FaultCounters()

    def configure(
        self,
        *,
        prescale: int = 124,
        timeout_ticks: int = 50_000,
        enable: bool = True,
    ) -> None:
        if not (0 <= prescale <= 0xFF):
            raise ValueError(f"prescale out of range 0..255: {prescale}")
        self.bus.write32(self.base + I2C_REG_TIMEOUT_CFG, timeout_ticks & 0xFFFFFFFF)
        ctrl = (prescale << I2C_CTRL_PRESCALE_SHIFT) | (I2C_CTRL_EN if enable else 0)
        self.bus.write32(self.base + I2C_REG_CTRL, ctrl)

    def read_status(self) -> int:
        return self.bus.read32(self.base + I2C_REG_STATUS)

    def _exec_cmd(self, cmd: int, max_polls: int = 1024) -> None:
        self.bus.write32(self.base + I2C_REG_CMD, cmd | I2C_CMD_GO)
        for _ in range(max_polls):
            stat = self.read_status()
            if stat & I2C_STAT_TIMEOUT_ERR:
                self.counters.timeouts += 1
                self.bus.write32(self.base + I2C_REG_STATUS, I2C_STAT_TIMEOUT_ERR)
                raise BusTimeoutError("I2C master reported TIMEOUT_ERR")
            if stat & I2C_STAT_ARB_LOST:
                self.counters.disconnects += 1
                self.bus.write32(self.base + I2C_REG_STATUS, I2C_STAT_ARB_LOST)
                raise I2cArbitrationLostError("I2C arbitration lost")
            if stat & I2C_STAT_RX_ACK_ERR:
                self.counters.disconnects += 1
                self.bus.write32(self.base + I2C_REG_STATUS, I2C_STAT_RX_ACK_ERR)
                raise I2cNackError("I2C target did not ACK")
            if (stat & I2C_STAT_BUSY) == 0 and (stat & I2C_STAT_DONE):
                self.bus.write32(self.base + I2C_REG_STATUS, I2C_STAT_DONE)
                return
        self.counters.timeouts += 1
        raise BusTimeoutError(f"I2C master poll exceeded {max_polls} iterations")

    def write_bytes(self, addr7: int, payload: bytes) -> None:
        if not (0x08 <= addr7 <= 0x77):
            raise ValueError(f"7-bit I2C address out of valid range: 0x{addr7:02X}")
        self.bus.write32(self.base + I2C_REG_TXDATA, (addr7 << 1) & 0xFE)
        self._exec_cmd(I2C_CMD_START | I2C_CMD_WRITE)
        for idx, b in enumerate(payload):
            self.bus.write32(self.base + I2C_REG_TXDATA, b & 0xFF)
            cmd = I2C_CMD_WRITE | (I2C_CMD_STOP if idx == len(payload) - 1 else 0)
            self._exec_cmd(cmd)

    def read_reg(self, addr7: int, reg: int, length: int) -> bytes:
        if length <= 0:
            raise ValueError("length must be positive")
        if not (0x08 <= addr7 <= 0x77):
            raise ValueError(f"7-bit I2C address out of valid range: 0x{addr7:02X}")
        self.bus.write32(self.base + I2C_REG_TXDATA, (addr7 << 1) & 0xFE)
        self._exec_cmd(I2C_CMD_START | I2C_CMD_WRITE)
        self.bus.write32(self.base + I2C_REG_TXDATA, reg & 0xFF)
        self._exec_cmd(I2C_CMD_WRITE)
        self.bus.write32(self.base + I2C_REG_TXDATA, ((addr7 << 1) | 0x01) & 0xFF)
        self._exec_cmd(I2C_CMD_START | I2C_CMD_WRITE)
        out = bytearray()
        for idx in range(length):
            last = idx == length - 1
            cmd = I2C_CMD_READ | (I2C_CMD_ACK_NACK | I2C_CMD_STOP if last else 0)
            self._exec_cmd(cmd)
            out.append(self.bus.read32(self.base + I2C_REG_RXDATA) & 0xFF)
        return bytes(out)


@dataclass(frozen=True)
class SensorAcqFifoEntry:
    """Decoded 32-bit word from ``ACQ_REG_FIFO_DATA``."""

    sample_s16: int
    sample_u16: int
    ch_id: int
    flags: int
    seq_lsb8: int
    raw_word: int


class SensorAcqHal:
    """Typed HAL for the shared Sensor Acquisition Controller CSR block."""

    def __init__(
        self,
        bus: RegisterBus,
        base_addr: int,
        counters: Optional[FaultCounters] = None,
    ) -> None:
        self.bus = bus
        self.base = base_addr
        self.counters = counters if counters is not None else FaultCounters()
        self._last_seq_full: Optional[int] = None
        self._last_ts: Optional[int] = None

    def configure(
        self,
        *,
        sample_period_ticks: int,
        timeout_limit_ticks: int,
        clip_hi_s16: int = 32760,
        clip_lo_s16: int = -32760,
        chan_mask: int = 0x1F,
        enable: bool = True,
        drdy_irq_en: bool = True,
        err_irq_en: bool = True,
    ) -> None:
        if not (-32768 <= clip_lo_s16 < clip_hi_s16 <= 32767):
            raise ValueError("Invalid signed 16-bit clip thresholds")
        if not (0 <= chan_mask <= 0xFF):
            raise ValueError(f"chan_mask out of range 0..255: {chan_mask}")
        self.bus.write32(self.base + ACQ_REG_SAMPLE_PERIOD, sample_period_ticks & 0xFFFFFFFF)
        self.bus.write32(self.base + ACQ_REG_TIMEOUT_LIMIT, timeout_limit_ticks & 0xFFFFFFFF)
        clip_word = (clip_hi_s16 & 0xFFFF) | ((clip_lo_s16 & 0xFFFF) << 16)
        self.bus.write32(self.base + ACQ_REG_CLIP_THRESH, clip_word)
        ctrl = ((chan_mask & 0xFF) << ACQ_CTRL_CHAN_MASK_SHIFT)
        if enable:
            ctrl |= ACQ_CTRL_EN
        if drdy_irq_en:
            ctrl |= ACQ_CTRL_DRDY_IRQ_EN
        if err_irq_en:
            ctrl |= ACQ_CTRL_ERR_IRQ_EN
        self.bus.write32(self.base + ACQ_REG_CTRL, ctrl)

    def flush_fifo(self) -> None:
        cur = self.bus.read32(self.base + ACQ_REG_CTRL)
        self.bus.write32(self.base + ACQ_REG_CTRL, cur | ACQ_CTRL_FIFO_CLR)
        self.bus.write32(self.base + ACQ_REG_CTRL, cur & ~ACQ_CTRL_FIFO_CLR)

    def read_status(self) -> int:
        return self.bus.read32(self.base + ACQ_REG_STATUS)

    def is_drdy(self) -> bool:
        return bool(self.read_status() & ACQ_STAT_DRDY_IRQ)

    def fifo_level_and_drops(self) -> Tuple[int, int]:
        word = self.bus.read32(self.base + ACQ_REG_FIFO_LEVEL)
        return (word & 0xFFFF, (word >> 16) & 0xFFFF)

    def read_seq_num(self) -> int:
        seq = self.bus.read32(self.base + ACQ_REG_SEQ_NUM) & 0xFFFFFFFF
        self._last_seq_full = seq
        return seq

    def read_timestamp64(self, max_retries: int = 4) -> int:
        """Torn-read safe 64-bit timestamp fetch (HI/LO/HI loop)."""
        for _ in range(max_retries):
            hi1 = self.bus.read32(self.base + ACQ_REG_TIMESTAMP_HI)
            lo = self.bus.read32(self.base + ACQ_REG_TIMESTAMP_LO)
            hi2 = self.bus.read32(self.base + ACQ_REG_TIMESTAMP_HI)
            if hi1 == hi2:
                ts = ((hi1 & 0xFFFFFFFF) << 32) | (lo & 0xFFFFFFFF)
                self._last_ts = ts
                return ts
        self.counters.timeouts += 1
        raise BusTimeoutError("Timestamp64 torn-read retry limit exceeded")

    def read_fifo_entry(self) -> SensorAcqFifoEntry:
        word = self.bus.read32(self.base + ACQ_REG_FIFO_DATA)
        sample_u16 = word & 0xFFFF
        return SensorAcqFifoEntry(
            sample_s16=_to_signed16(sample_u16),
            sample_u16=sample_u16,
            ch_id=(word >> 16) & 0xF,
            flags=(word >> 20) & 0xF,
            seq_lsb8=(word >> 24) & 0xFF,
            raw_word=word,
        )

    def drain_fifo(self, max_entries: int = 256) -> List[SensorAcqFifoEntry]:
        count, drops = self.fifo_level_and_drops()
        if drops:
            self.counters.dropped_samples = max(self.counters.dropped_samples, drops)
        to_read = min(count, max_entries)
        entries = [self.read_fifo_entry() for _ in range(to_read)]
        return entries

    def service_status_and_clear(self) -> int:
        """Sample fault/DRDY status bits, update counters, and W1C latched flags."""
        stat = self.read_status()
        if stat & ACQ_STAT_FIFO_OVF:
            self.counters.fifo_overflows += 1
        if stat & ACQ_STAT_TIMEOUT_ERR:
            self.counters.timeouts += 1
        if stat & ACQ_STAT_CLIP_ERR:
            self.counters.clip_events += 1
        if stat & ACQ_STAT_DISCONNECT_ERR:
            self.counters.disconnects += 1
        w1c = stat & ACQ_STAT_W1C_MASK
        if w1c:
            self.bus.write32(self.base + ACQ_REG_STATUS, w1c)
        return stat

    def record_crc_error(self) -> None:
        self.counters.crc_errors += 1

    def check_seq_monotonic(self, prev_seq: int, new_seq: int) -> bool:
        """Return True when ``new_seq`` strictly advances ``prev_seq`` by 1 (mod 2^32)."""
        return ((prev_seq + 1) & 0xFFFFFFFF) == (new_seq & 0xFFFFFFFF)

    def check_clip(self, sample_s16: int, clip_lo_s16: int, clip_hi_s16: int) -> bool:
        clipped = sample_s16 <= clip_lo_s16 or sample_s16 >= clip_hi_s16
        if clipped:
            self.counters.clip_events += 1
        return clipped

    def get_clip_thresholds(self) -> Tuple[int, int]:
        word = self.bus.read32(self.base + ACQ_REG_CLIP_THRESH)
        return (_to_signed16((word >> 16) & 0xFFFF), _to_signed16(word & 0xFFFF))
