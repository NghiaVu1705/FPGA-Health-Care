"""Microchip MCP3204 12-bit 4-channel SAR ADC reference driver (DS21298E).

Key datasheet limits (Microchip DS21298E):
- Resolution: 12-bit unsigned (codes 0..4095)
- Channels: 4 single-ended (or 2 pseudo-differential pairs)
- Supply range: 2.7 V .. 5.5 V
- SPI modes supported: Mode 0 (CPOL=0, CPHA=0) and Mode 3 (CPOL=1, CPHA=1)
- Sampling rate / clock limits:
    * VDD = 2.7 V: max 50 kSPS, max fCLK = 1.0 MHz
    * VDD = 5.0 V: max 100 kSPS, max fCLK = 2.0 MHz
    * 3.3 V (between datasheet characterization points): conservative derated
      ceiling of 60 kSPS / 1.2 MHz is enforced. Requesting 96 kSPS at 3.3 V is
      explicitly REJECTED with ``ValueError`` unless VDD >= 5.0 V (or >= 4.5 V
      high-supply operating point).
- 3-byte SPI framing (24 clocks):
    * Byte 0: ``0b0000_0100 | (sgl << 1) | ((ch >> 2) & 0x1)``
    * Byte 1: ``(ch & 0x3) << 6``
    * Byte 2: ``0x00``
    * Result: ``((rx[1] & 0x0F) << 8) | rx[2]``
- Clipping detection: exact rail codes ``0`` and ``4095``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List

from ..hal.sensor_profile import SampleFlag
from . import SpiBus

DATASHEET_ID = "Microchip DS21298E"
MAX_CODE_12B = 4095
MIN_CODE_12B = 0

VDD_MIN_V = 2.7
VDD_MAX_V = 5.5

# Official DS21298E points
MAX_SPS_AT_2V7 = 50_000
MAX_FCLK_AT_2V7_HZ = 1_000_000
MAX_SPS_AT_5V0 = 100_000
MAX_FCLK_AT_5V0_HZ = 2_000_000

# Conservative derated limit for 3.3 V (strictly rejects 96 kSPS @ 3.3 V)
CONSERVATIVE_3V3_MAX_SPS = 60_000
CONSERVATIVE_3V3_MAX_FCLK_HZ = 1_200_000


def max_sample_rate_for_vdd(vdd_volts: float) -> int:
    """Return conservative maximum allowed sample rate (SPS) for ``vdd_volts``."""
    if vdd_volts < VDD_MIN_V or vdd_volts > VDD_MAX_V:
        raise ValueError(
            f"MCP3204 VDD={vdd_volts:.2f} V outside DS21298E range "
            f"[{VDD_MIN_V}, {VDD_MAX_V}] V"
        )
    if vdd_volts >= 4.5:
        return MAX_SPS_AT_5V0
    if vdd_volts <= 2.7:
        return MAX_SPS_AT_2V7
    if vdd_volts <= 3.6:
        return CONSERVATIVE_3V3_MAX_SPS
    # Conservative linear interpolation only above 3.6 V up to 4.5 V
    frac = (vdd_volts - 3.6) / (4.5 - 3.6)
    return int(CONSERVATIVE_3V3_MAX_SPS + frac * (MAX_SPS_AT_5V0 - CONSERVATIVE_3V3_MAX_SPS))


def max_fclk_for_vdd(vdd_volts: float) -> int:
    """Return conservative maximum SPI clock frequency (Hz) for ``vdd_volts``."""
    if vdd_volts < VDD_MIN_V or vdd_volts > VDD_MAX_V:
        raise ValueError(
            f"MCP3204 VDD={vdd_volts:.2f} V outside DS21298E range "
            f"[{VDD_MIN_V}, {VDD_MAX_V}] V"
        )
    if vdd_volts >= 4.5:
        return MAX_FCLK_AT_5V0_HZ
    if vdd_volts <= 2.7:
        return MAX_FCLK_AT_2V7_HZ
    if vdd_volts <= 3.6:
        return CONSERVATIVE_3V3_MAX_FCLK_HZ
    frac = (vdd_volts - 3.6) / (4.5 - 3.6)
    return int(
        CONSERVATIVE_3V3_MAX_FCLK_HZ
        + frac * (MAX_FCLK_AT_5V0_HZ - CONSERVATIVE_3V3_MAX_FCLK_HZ)
    )


@dataclass(frozen=True)
class Mcp3204Sample:
    """Single 12-bit conversion result preserving exact integer ADC code."""

    channel: int
    single_ended: bool
    raw_code: int
    volts: float
    flags: int
    tx_frame: bytes
    rx_frame: bytes

    @property
    def clipped(self) -> bool:
        return bool(self.flags & SampleFlag.CLIPPED)


class Mcp3204Driver:
    """Driver for Microchip MCP3204 with strict VDD vs sample-rate enforcement."""

    datasheet_id = DATASHEET_ID

    def __init__(
        self,
        spi: SpiBus,
        *,
        vdd_volts: float = 3.3,
        vref_volts: float = 3.3,
        target_sps: int = 1000,
        sclk_hz: int = 1_000_000,
        spi_mode: int = 0,
        cs_index: int = 0,
    ) -> None:
        if spi_mode not in (0, 3):
            raise ValueError(f"MCP3204 supports SPI Mode 0 or 3 only, got {spi_mode}")
        if vref_volts <= 0.0 or vref_volts > vdd_volts + 0.05:
            raise ValueError(
                f"MCP3204 VREF ({vref_volts:.2f} V) must be in (0, VDD={vdd_volts:.2f} V]"
            )
        sps_limit = max_sample_rate_for_vdd(vdd_volts)
        fclk_limit = max_fclk_for_vdd(vdd_volts)
        if target_sps <= 0 or target_sps > sps_limit:
            raise ValueError(
                f"MCP3204 {target_sps} SPS rejected at VDD={vdd_volts:.2f} V "
                f"(conservative DS21298E limit: {sps_limit} SPS; "
                f"100 kSPS requires VDD >= 5.0 V)"
            )
        if sclk_hz <= 0 or sclk_hz > fclk_limit:
            raise ValueError(
                f"MCP3204 fCLK={sclk_hz} Hz rejected at VDD={vdd_volts:.2f} V "
                f"(limit: {fclk_limit} Hz)"
            )

        self.spi = spi
        self.vdd_volts = vdd_volts
        self.vref_volts = vref_volts
        self.target_sps = target_sps
        self.sclk_hz = sclk_hz
        self.spi_mode = spi_mode
        self.cs_index = cs_index
        self.spi.configure(mode=spi_mode, max_hz=sclk_hz, cs_index=cs_index)

    @staticmethod
    def build_command(channel: int, *, single_ended: bool = True) -> bytes:
        """Build 3-byte DS21298E SPI command frame: Start=1, SGL/DIFF, D2..D0."""
        if not (0 <= channel <= 3):
            raise ValueError(f"MCP3204 channel must be 0..3, got {channel}")
        sgl_bit = 1 if single_ended else 0
        b0 = 0x04 | (sgl_bit << 1) | ((channel >> 2) & 0x01)
        b1 = (channel & 0x03) << 6
        b2 = 0x00
        return bytes((b0, b1, b2))

    def read_channel(self, channel: int, *, single_ended: bool = True) -> Mcp3204Sample:
        """Perform one 3-byte SPI conversion read on ``channel``."""
        tx = self.build_command(channel, single_ended=single_ended)
        rx = self.spi.transfer(tx)
        if len(rx) != 3:
            raise RuntimeError(f"Expected 3 SPI bytes from MCP3204, got {len(rx)}")
        raw_code = ((rx[1] & 0x0F) << 8) | (rx[2] & 0xFF)
        flags = SampleFlag.NONE
        if raw_code == MIN_CODE_12B or raw_code == MAX_CODE_12B:
            flags |= SampleFlag.CLIPPED
        volts = (raw_code / 4096.0) * self.vref_volts
        return Mcp3204Sample(
            channel=channel,
            single_ended=single_ended,
            raw_code=raw_code,
            volts=volts,
            flags=int(flags),
            tx_frame=tx,
            rx_frame=rx,
        )

    def read_all_single_ended(self) -> List[Mcp3204Sample]:
        return [self.read_channel(ch, single_ended=True) for ch in range(4)]
