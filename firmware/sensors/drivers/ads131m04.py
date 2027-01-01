"""TI ADS131M04 4-channel 24-bit simultaneous-sampling ΔΣ ADC driver (SBAS890).

Key datasheet facts (TI SBAS890):
- SPI Mode 1 (CPOL=0, CPHA=1)
- Word framing: 16-bit (2 bytes), 24-bit (3 bytes, default), or 32-bit (4 bytes)
- Frame layout (6 words): STATUS + CH0 + CH1 + CH2 + CH3 + CRC
- Channel coding: 24-bit signed two's complement, VFS = ±1.2 V / PGA_GAIN
- CRC-16-CCITT: polynomial 0x1021, initial value 0xFFFF, MSB-first
- Commands:
    * NULL    = 0x0000
    * RESET   = 0x0011 (ACK response 0xFF24)
    * STANDBY = 0x0022
    * WAKEUP  = 0x0033
    * LOCK    = 0x0555
    * UNLOCK  = 0x0655
    * RREG    = 101a_aaaa_annn_nnnn (0xA000 | (addr<<7) | (count-1))
    * WREG    = 011a_aaaa_annn_nnnn (0x6000 | (addr<<7) | (count-1))
- Key registers: ID=0x00 (0x24xx), STATUS=0x01, MODE=0x02, CLOCK=0x03, GAIN1=0x04
- OSR options in CLOCK[4:2]: 128, 256, 512, 1024, 2048, 4096, 8192, 16256
- PGA gains in GAIN1: 1, 2, 4, 8, 16, 32, 64, 128
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional, Tuple

from ..hal.sensor_profile import SampleFlag
from . import SpiBus

DATASHEET_ID = "TI SBAS890"
VREF_INTERNAL_V = 1.2
FMOD_DEFAULT_HZ = 4_096_000  # With fCLKIN = 8.192 MHz (high-resolution mode)

# SPI Opcodes
CMD_NULL = 0x0000
CMD_RESET = 0x0011
CMD_RESET_ACK = 0xFF24
CMD_STANDBY = 0x0022
CMD_WAKEUP = 0x0033
CMD_LOCK = 0x0555
CMD_UNLOCK = 0x0655

# Register addresses
REG_ID = 0x00
REG_STATUS = 0x01
REG_MODE = 0x02
REG_CLOCK = 0x03
REG_GAIN1 = 0x04
REG_CFG = 0x06

# MODE register bits (0x02)
MODE_RX_CRC_EN = 1 << 12
MODE_CRC_TYPE_ANSI = 1 << 11  # 0 = CCITT (0x1021), 1 = ANSI
MODE_WLENGTH_SHIFT = 8
MODE_WLENGTH_16B = 0b00 << MODE_WLENGTH_SHIFT
MODE_WLENGTH_24B = 0b01 << MODE_WLENGTH_SHIFT
MODE_WLENGTH_32B_ZPAD = 0b10 << MODE_WLENGTH_SHIFT

# CLOCK register OSR[2:0] (bits [4:2])
CLOCK_OSR_SHIFT = 2
CLOCK_OSR_MASK = 0x7 << CLOCK_OSR_SHIFT
OSR_TO_BITS = {
    128: 0b000,
    256: 0b001,
    512: 0b010,
    1024: 0b011,
    2048: 0b100,
    4096: 0b101,
    8192: 0b110,
    16256: 0b111,
}

# PGA gain encodings (GAIN1 register 0x04)
GAIN_TO_BITS = {
    1: 0b000,
    2: 0b001,
    4: 0b010,
    8: 0b011,
    16: 0b100,
    32: 0b101,
    64: 0b110,
    128: 0b111,
}

CLIP_MAX_24B = (1 << 23) - 1
CLIP_MIN_24B = -(1 << 23)


def crc16_ccitt(data: bytes, init: int = 0xFFFF) -> int:
    """Compute ADS131M04 CRC-16-CCITT (poly 0x1021, init 0xFFFF, MSB-first)."""
    crc = init & 0xFFFF
    for byte in data:
        crc ^= (byte & 0xFF) << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def sign_extend_24(raw_u24: int) -> int:
    """Convert unsigned 24-bit two's-complement word to signed Python int."""
    val = raw_u24 & 0xFFFFFF
    return val - 0x1000000 if val & 0x800000 else val


@dataclass(frozen=True)
class Ads131m04Frame:
    """Decoded 4-channel simultaneous frame from ADS131M04."""

    status_word: int
    channels_s24: Tuple[int, int, int, int]
    crc_rx: Optional[int]
    crc_calc: Optional[int]
    crc_valid: bool
    flags: int
    raw_frame: bytes


class Ads131m04Driver:
    """Reference driver for TI ADS131M04 (SBAS890)."""

    datasheet_id = DATASHEET_ID

    def __init__(
        self,
        spi: SpiBus,
        *,
        word_bytes: int = 3,
        enable_crc: bool = True,
        sclk_hz: int = 4_000_000,
        cs_index: int = 0,
        drdy_fn: Optional[Callable[[], bool]] = None,
    ) -> None:
        if word_bytes not in (2, 3, 4):
            raise ValueError(f"ADS131M04 word_bytes must be 2, 3, or 4, got {word_bytes}")
        self.spi = spi
        self.word_bytes = word_bytes
        self.enable_crc = enable_crc
        self.sclk_hz = sclk_hz
        self.cs_index = cs_index
        self.drdy_fn = drdy_fn
        self.gains: Tuple[int, int, int, int] = (1, 1, 1, 1)
        self.spi.configure(mode=1, max_hz=sclk_hz, cs_index=cs_index)

    def _pack_word16(self, val16: int) -> bytes:
        """MSB-align a 16-bit command/register word into ``word_bytes``."""
        hi = (val16 >> 8) & 0xFF
        lo = val16 & 0xFF
        if self.word_bytes == 2:
            return bytes((hi, lo))
        if self.word_bytes == 3:
            return bytes((hi, lo, 0x00))
        return bytes((hi, lo, 0x00, 0x00))

    def _build_frame(self, cmd16: int, extra_words16: Tuple[int, ...] = ()) -> bytes:
        """Pack a 6-word SPI frame (cmd + data/pad + optional CRC-16-CCITT)."""
        words = [self._pack_word16(cmd16)]
        for w in extra_words16:
            words.append(self._pack_word16(w))
        while len(words) < 5:
            words.append(b"\x00" * self.word_bytes)
        payload = b"".join(words[:5])
        if self.enable_crc:
            crc = crc16_ccitt(payload)
            crc_word = self._pack_word16(crc)
        else:
            crc_word = b"\x00" * self.word_bytes
        return payload + crc_word

    @staticmethod
    def encode_rreg(addr: int, count: int = 1) -> int:
        if not (0 <= addr <= 0x3F) or not (1 <= count <= 128):
            raise ValueError("Invalid RREG addr/count")
        return 0xA000 | ((addr & 0x3F) << 7) | ((count - 1) & 0x7F)

    @staticmethod
    def encode_wreg(addr: int, count: int = 1) -> int:
        if not (0 <= addr <= 0x3F) or not (1 <= count <= 128):
            raise ValueError("Invalid WREG addr/count")
        return 0x6000 | ((addr & 0x3F) << 7) | ((count - 1) & 0x7F)

    def drdy_asserted(self) -> bool:
        """Return True if active-low DRDY is asserted (or no callback supplied)."""
        return True if self.drdy_fn is None else bool(self.drdy_fn())

    def _unpack_word_u24(self, raw: bytes, word_idx: int) -> int:
        start = word_idx * self.word_bytes
        chunk = raw[start : start + self.word_bytes]
        if self.word_bytes == 2:
            # 16-bit mode: left-align into 24-bit container? Keep exact 16->24 sign bit
            val16 = (chunk[0] << 8) | chunk[1]
            return val16 << 8
        # 24-bit or 32-bit (MSB-aligned in first 3 bytes)
        return (chunk[0] << 16) | (chunk[1] << 8) | chunk[2]

    def _unpack_word16(self, raw: bytes, word_idx: int) -> int:
        start = word_idx * self.word_bytes
        return (raw[start] << 8) | raw[start + 1]

    def reset(self) -> int:
        """Issue RESET (0x0011) and clock NULL to retrieve ACK (expect 0xFF24)."""
        self.spi.transfer(self._build_frame(CMD_RESET))
        rx = self.spi.transfer(self._build_frame(CMD_NULL))
        return self._unpack_word16(rx, 0)

    def standby(self) -> int:
        self.spi.transfer(self._build_frame(CMD_STANDBY))
        rx = self.spi.transfer(self._build_frame(CMD_NULL))
        return self._unpack_word16(rx, 0)

    def wakeup(self) -> int:
        self.spi.transfer(self._build_frame(CMD_WAKEUP))
        rx = self.spi.transfer(self._build_frame(CMD_NULL))
        return self._unpack_word16(rx, 0)

    def read_reg(self, addr: int) -> int:
        """Read a single 16-bit register via RREG followed by NULL frame."""
        self.spi.transfer(self._build_frame(self.encode_rreg(addr, 1)))
        rx = self.spi.transfer(self._build_frame(CMD_NULL))
        return self._unpack_word16(rx, 0)

    def write_reg(self, addr: int, value16: int) -> int:
        """Write a single 16-bit register via WREG and return echoed ACK word."""
        self.spi.transfer(self._build_frame(self.encode_wreg(addr, 1), (value16 & 0xFFFF,)))
        rx = self.spi.transfer(self._build_frame(CMD_NULL))
        return self._unpack_word16(rx, 0)

    def set_osr(self, osr: int, *, clock_base: int = 0x0F00) -> int:
        """Configure OSR in CLOCK[4:2] (returns written register word)."""
        if osr not in OSR_TO_BITS:
            raise ValueError(f"Unsupported ADS131M04 OSR={osr}; valid: {sorted(OSR_TO_BITS)}")
        val = (clock_base & ~CLOCK_OSR_MASK) | (OSR_TO_BITS[osr] << CLOCK_OSR_SHIFT) | 0x0002
        self.write_reg(REG_CLOCK, val)
        return val

    def set_gains(self, gains: Tuple[int, int, int, int]) -> int:
        """Configure per-channel PGA gains (1..128) in GAIN1 (0x04)."""
        word = 0
        for ch, g in enumerate(gains):
            if g not in GAIN_TO_BITS:
                raise ValueError(f"Invalid ADS131M04 PGA gain {g} for CH{ch}")
            word |= GAIN_TO_BITS[g] << (ch * 4)
        self.write_reg(REG_GAIN1, word)
        self.gains = gains
        return word

    def read_sample_frame(self) -> Ads131m04Frame:
        """Clock one NULL frame to read STATUS + 4×24-bit signed channels + CRC."""
        tx = self._build_frame(CMD_NULL)
        rx = self.spi.transfer(tx)
        expected_len = 6 * self.word_bytes
        if len(rx) != expected_len:
            raise RuntimeError(f"Expected {expected_len} bytes from ADS131M04, got {len(rx)}")

        status_word = self._unpack_word16(rx, 0)
        ch_vals = []
        flags = SampleFlag.NONE
        for ch in range(4):
            s24 = sign_extend_24(self._unpack_word_u24(rx, 1 + ch))
            if s24 >= CLIP_MAX_24B or s24 <= CLIP_MIN_24B:
                flags |= SampleFlag.CLIPPED
            ch_vals.append(s24)

        if self.enable_crc:
            payload = rx[: 5 * self.word_bytes]
            crc_calc = crc16_ccitt(payload)
            crc_rx = self._unpack_word16(rx, 5)
            crc_valid = crc_rx == crc_calc
            if not crc_valid:
                flags |= SampleFlag.CRC_ERROR
        else:
            crc_calc = None
            crc_rx = None
            crc_valid = True

        return Ads131m04Frame(
            status_word=status_word,
            channels_s24=(ch_vals[0], ch_vals[1], ch_vals[2], ch_vals[3]),
            crc_rx=crc_rx,
            crc_calc=crc_calc,
            crc_valid=crc_valid,
            flags=int(flags),
            raw_frame=rx,
        )

    def code_to_microvolts(self, s24_code: int, channel: int) -> float:
        gain = self.gains[channel]
        return (s24_code / float(1 << 23)) * (VREF_INTERNAL_V / gain) * 1e6
