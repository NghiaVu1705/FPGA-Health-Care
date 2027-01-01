"""Reference optical PPG/SpO2 I2C AFE interface & MAX30102 register template.

IMPORTANT HARDWARE HONESTY NOTE:
    This module provides a generic ``OpticalPpgDriver`` interface plus a
    reference ``Max30102RefDriver`` register-profile template (I2C ``0x57``,
    Analog Devices / Maxim MAX30102 Rev 1, 19-7740). It does NOT claim an
    unbought optical sensor IC is soldered on a final PCB.

CRITICAL DATA SEPARATION:
    Raw ADC counts (``RawPpgSample``: exact 18-bit Red & IR integers) are
    STRICTLY separated from derived SpO2 estimates (``DerivedSpo2Estimate``).
    Empirical R-curve SpO2 calculation is ALWAYS tagged:
        ``calibration_status = "UNVALIDATED_EMPIRICAL_APPROX"``
    and includes saturation, finger-off, and low-perfusion quality flags.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional, Sequence

from ..hal.sensor_profile import SampleFlag
from . import I2cBus

DATASHEET_ID = "Analog Devices/Maxim MAX30102 Rev 1 (19-7740) [REFERENCE TEMPLATE]"
CALIBRATION_STATUS_UNVALIDATED = "UNVALIDATED_EMPIRICAL_APPROX"

MAX30102_I2C_ADDR = 0x57
MAX30102_PART_ID_EXPECTED = 0x15
MAX30102_ADC_MAX_18B = 0x3FFFF

# MAX30102 register map
REG_INTR_STATUS_1 = 0x00
REG_INTR_STATUS_2 = 0x01
REG_INTR_ENABLE_1 = 0x02
REG_INTR_ENABLE_2 = 0x03
REG_FIFO_WR_PTR = 0x04
REG_OVF_COUNTER = 0x05
REG_FIFO_RD_PTR = 0x06
REG_FIFO_DATA = 0x07
REG_FIFO_CONFIG = 0x08
REG_MODE_CONFIG = 0x09
REG_SPO2_CONFIG = 0x0A
REG_LED1_PA = 0x0C  # Red LED pulse amplitude (0.2 mA/LSB)
REG_LED2_PA = 0x0D  # IR LED pulse amplitude (0.2 mA/LSB)
REG_REV_ID = 0xFE
REG_PART_ID = 0xFF

MODE_RESET = 0x40
MODE_HEART_RATE = 0x02
MODE_SPO2 = 0x03


@dataclass(frozen=True)
class RawPpgSample:
    """Unprocessed optical Red & IR ADC counts (NO %SpO2 value mixed in)."""

    seq: int
    timestamp_us: int
    red_raw: int
    ir_raw: int
    bit_width: int = 18
    overflow_count: int = 0
    flags: int = 0

    def __post_init__(self) -> None:
        max_code = (1 << self.bit_width) - 1
        if not (0 <= self.red_raw <= max_code):
            raise ValueError(f"red_raw={self.red_raw} out of {self.bit_width}-bit range")
        if not (0 <= self.ir_raw <= max_code):
            raise ValueError(f"ir_raw={self.ir_raw} out of {self.bit_width}-bit range")


@dataclass(frozen=True)
class DerivedSpo2Estimate:
    """Derived empirical SpO2 % estimate, strictly separate from raw PPG counts."""

    timestamp_us: int
    spo2_pct: Optional[float]
    ratio_of_ratios_r: Optional[float]
    red_dc: float
    ir_dc: float
    red_ac_pp: float
    ir_ac_pp: float
    perfusion_index_ir: float
    window_samples: int
    quality_ok: bool
    flags: int
    calibration_status: str = CALIBRATION_STATUS_UNVALIDATED


class OpticalPpgDriver(ABC):
    """Generic hardware-agnostic optical PPG front-end interface."""

    reference_profile_only: bool = True

    @abstractmethod
    def verify_part_id(self) -> int:
        """Read and validate the sensor's part identifier."""

    @abstractmethod
    def read_raw_sample(self, *, seq: int, timestamp_us: int) -> RawPpgSample:
        """Read one raw Red/IR ADC sample without converting it to %SpO2."""


class Max30102RefDriver(OpticalPpgDriver):
    """MAX30102 reference template I2C driver (NOT asserting populated BOM)."""

    datasheet_id = DATASHEET_ID
    reference_profile_only = True

    def __init__(
        self,
        i2c: I2cBus,
        *,
        addr7: int = MAX30102_I2C_ADDR,
        saturation_code: int = 0x3F800,
        finger_off_ir_thresh: int = 20_000,
    ) -> None:
        self.i2c = i2c
        self.addr7 = addr7
        self.saturation_code = saturation_code
        self.finger_off_ir_thresh = finger_off_ir_thresh

    def verify_part_id(self) -> int:
        part_id = self.i2c.read_reg(self.addr7, REG_PART_ID, 1)[0]
        if part_id != MAX30102_PART_ID_EXPECTED:
            raise RuntimeError(
                f"Unexpected MAX30102 PART_ID=0x{part_id:02X} "
                f"(expected 0x{MAX30102_PART_ID_EXPECTED:02X})"
            )
        return part_id

    def configure_spo2_mode(
        self,
        *,
        fifo_config: int = 0x4F,
        spo2_config: int = 0x27,
        led_red_pa: int = 0x24,
        led_ir_pa: int = 0x24,
    ) -> None:
        """Configure reference SpO2 dual-LED acquisition registers."""
        self.i2c.write_reg(self.addr7, REG_FIFO_WR_PTR, b"\x00")
        self.i2c.write_reg(self.addr7, REG_OVF_COUNTER, b"\x00")
        self.i2c.write_reg(self.addr7, REG_FIFO_RD_PTR, b"\x00")
        self.i2c.write_reg(self.addr7, REG_FIFO_CONFIG, bytes((fifo_config & 0xFF,)))
        self.i2c.write_reg(self.addr7, REG_SPO2_CONFIG, bytes((spo2_config & 0xFF,)))
        self.i2c.write_reg(self.addr7, REG_LED1_PA, bytes((led_red_pa & 0xFF,)))
        self.i2c.write_reg(self.addr7, REG_LED2_PA, bytes((led_ir_pa & 0xFF,)))
        self.i2c.write_reg(self.addr7, REG_MODE_CONFIG, bytes((MODE_SPO2,)))

    def read_overflow_count(self) -> int:
        return self.i2c.read_reg(self.addr7, REG_OVF_COUNTER, 1)[0] & 0x1F

    def read_raw_sample(self, *, seq: int, timestamp_us: int) -> RawPpgSample:
        """Read 6 bytes (Red[23:0], IR[23:0]) from FIFO_DATA and mask to 18 bits."""
        ovf = self.read_overflow_count()
        raw6 = self.i2c.read_reg(self.addr7, REG_FIFO_DATA, 6)
        if len(raw6) != 6:
            raise RuntimeError(f"Expected 6 FIFO bytes from MAX30102, got {len(raw6)}")
        red = ((raw6[0] << 16) | (raw6[1] << 8) | raw6[2]) & MAX30102_ADC_MAX_18B
        ir = ((raw6[3] << 16) | (raw6[4] << 8) | raw6[5]) & MAX30102_ADC_MAX_18B

        flags = SampleFlag.NONE
        if ovf > 0:
            flags |= SampleFlag.OVERFLOW
        if red >= self.saturation_code or ir >= self.saturation_code:
            flags |= SampleFlag.SATURATED
        if ir < self.finger_off_ir_thresh:
            flags |= SampleFlag.FINGER_OFF

        return RawPpgSample(
            seq=seq,
            timestamp_us=timestamp_us,
            red_raw=red,
            ir_raw=ir,
            bit_width=18,
            overflow_count=ovf,
            flags=int(flags),
        )


def estimate_spo2_empirical(
    samples: Sequence[RawPpgSample],
    *,
    timestamp_us: Optional[int] = None,
    min_samples: int = 16,
    finger_off_ir_dc: float = 20_000.0,
    min_perfusion_index: float = 0.002,
    saturation_code: int = 0x3F800,
) -> DerivedSpo2Estimate:
    """Compute an UNVALIDATED empirical SpO2 % estimate from raw Red/IR samples.

    Uses standard textbook linear placeholder ``SpO2 ≈ 110 - 25 * R`` where
    ``R = (AC_red / DC_red) / (AC_ir / DC_ir)``. This is NOT clinically
    calibrated and MUST NOT be used for medical decisions.
    """
    ts = samples[-1].timestamp_us if (timestamp_us is None and samples) else (timestamp_us or 0)
    n = len(samples)
    if n == 0:
        return DerivedSpo2Estimate(
            timestamp_us=ts,
            spo2_pct=None,
            ratio_of_ratios_r=None,
            red_dc=0.0,
            ir_dc=0.0,
            red_ac_pp=0.0,
            ir_ac_pp=0.0,
            perfusion_index_ir=0.0,
            window_samples=0,
            quality_ok=False,
            flags=int(SampleFlag.LOW_SIGNAL_QUALITY | SampleFlag.FINGER_OFF),
            calibration_status=CALIBRATION_STATUS_UNVALIDATED,
        )

    reds = [float(s.red_raw) for s in samples]
    irs = [float(s.ir_raw) for s in samples]
    red_dc = sum(reds) / n
    ir_dc = sum(irs) / n
    red_ac_pp = max(reds) - min(reds)
    ir_ac_pp = max(irs) - min(irs)
    pi_ir = (ir_ac_pp / ir_dc) if ir_dc > 0.0 else 0.0

    flags = SampleFlag.NONE
    if any(s.flags & SampleFlag.SATURATED for s in samples) or max(reds) >= saturation_code or max(irs) >= saturation_code:
        flags |= SampleFlag.SATURATED
    if ir_dc < finger_off_ir_dc:
        flags |= SampleFlag.FINGER_OFF
    if n < min_samples or pi_ir < min_perfusion_index or red_dc <= 0.0 or ir_dc <= 0.0:
        flags |= SampleFlag.LOW_SIGNAL_QUALITY

    if flags & (SampleFlag.FINGER_OFF | SampleFlag.SATURATED | SampleFlag.LOW_SIGNAL_QUALITY):
        return DerivedSpo2Estimate(
            timestamp_us=ts,
            spo2_pct=None,
            ratio_of_ratios_r=None,
            red_dc=red_dc,
            ir_dc=ir_dc,
            red_ac_pp=red_ac_pp,
            ir_ac_pp=ir_ac_pp,
            perfusion_index_ir=pi_ir,
            window_samples=n,
            quality_ok=False,
            flags=int(flags),
            calibration_status=CALIBRATION_STATUS_UNVALIDATED,
        )

    r_val = (red_ac_pp / red_dc) / (ir_ac_pp / ir_dc)
    spo2 = max(0.0, min(100.0, 110.0 - 25.0 * r_val))
    return DerivedSpo2Estimate(
        timestamp_us=ts,
        spo2_pct=spo2,
        ratio_of_ratios_r=r_val,
        red_dc=red_dc,
        ir_dc=ir_dc,
        red_ac_pp=red_ac_pp,
        ir_ac_pp=ir_ac_pp,
        perfusion_index_ir=pi_ir,
        window_samples=n,
        quality_ok=True,
        flags=int(flags),
        calibration_status=CALIBRATION_STATUS_UNVALIDATED,
    )
