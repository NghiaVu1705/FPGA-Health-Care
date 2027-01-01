"""Digital I2C temperature sensor drivers: TI TMP117 (SNOSCY3) & LM75A/B.

- ``Tmp117Driver`` (TI SNOSCY3):
    * I2C 7-bit address range: 0x48..0x4B
    * Register 0x00: Temp_Result (16-bit signed two's complement, 7.8125 m°C/LSB)
    * Register 0x01: Configuration
    * Register 0x0F: Device_ID (expected 0x0117)
    * Operating range: -55.0 °C .. +150.0 °C
- ``Lm75Driver`` (NXP LM75A / TI LM75B):
    * I2C 7-bit address range: 0x48..0x4F
    * Register 0x00: Temp (11-bit signed [15:5] @ 0.125 °C/LSB or 9-bit [15:7] @ 0.5 °C/LSB)
    * Register 0x01: Conf, 0x02: Thyst, 0x03: Tos
    * Operating range: -55.0 °C .. +125.0 °C
"""

from __future__ import annotations

from dataclasses import dataclass

from ..hal.reg_hal import BusTimeoutError, I2cNackError
from ..hal.sensor_profile import SampleFlag
from . import I2cBus

TMP117_DATASHEET_ID = "TI SNOSCY3"
TMP117_ADDR_RANGE = (0x48, 0x49, 0x4A, 0x4B)
TMP117_REG_TEMP = 0x00
TMP117_REG_CONFIG = 0x01
TMP117_REG_THIGH = 0x02
TMP117_REG_TLOW = 0x03
TMP117_REG_DEVICE_ID = 0x0F
TMP117_DEVICE_ID_EXPECTED = 0x0117
TMP117_LSB_DEG_C = 0.0078125  # 7.8125 m°C/LSB = 1/128 °C/LSB
TMP117_MIN_C = -55.0
TMP117_MAX_C = 150.0

LM75_DATASHEET_ID = "NXP LM75A / TI LM75B"
LM75_ADDR_RANGE = tuple(range(0x48, 0x50))
LM75_REG_TEMP = 0x00
LM75_REG_CONF = 0x01
LM75_REG_THYST = 0x02
LM75_REG_TOS = 0x03
LM75_MIN_C = -55.0
LM75_MAX_C = 125.0


@dataclass(frozen=True)
class TempSample:
    """Raw integer code + decoded °C value + quality/fault flags."""

    sensor: str
    addr7: int
    raw_code: int
    bit_width: int
    temp_c: float
    flags: int

    @property
    def valid(self) -> bool:
        return not bool(
            self.flags & (SampleFlag.DISCONNECT | SampleFlag.TIMEOUT | SampleFlag.CLIPPED)
        )


def _to_signed(value: int, bits: int) -> int:
    mask = (1 << bits) - 1
    v = value & mask
    sign_bit = 1 << (bits - 1)
    return v - (1 << bits) if (v & sign_bit) else v


class Tmp117Driver:
    """Driver for TI TMP117 high-accuracy digital temperature sensor (SNOSCY3)."""

    datasheet_id = TMP117_DATASHEET_ID

    def __init__(self, i2c: I2cBus, addr7: int = 0x48) -> None:
        if addr7 not in TMP117_ADDR_RANGE:
            raise ValueError(f"TMP117 addr7 0x{addr7:02X} not in 0x48..0x4B")
        self.i2c = i2c
        self.addr7 = addr7

    def verify_device_id(self) -> int:
        raw = self.i2c.read_reg(self.addr7, TMP117_REG_DEVICE_ID, 2)
        dev_id = (raw[0] << 8) | raw[1]
        if (dev_id & 0x0FFF) != TMP117_DEVICE_ID_EXPECTED:
            raise RuntimeError(
                f"Unexpected TMP117 Device_ID=0x{dev_id:04X} "
                f"(expected lower 12 bits 0x{TMP117_DEVICE_ID_EXPECTED:04X})"
            )
        return dev_id

    def write_config(self, config_word: int) -> None:
        payload = bytes(((config_word >> 8) & 0xFF, config_word & 0xFF))
        self.i2c.write_reg(self.addr7, TMP117_REG_CONFIG, payload)

    def read_config(self) -> int:
        raw = self.i2c.read_reg(self.addr7, TMP117_REG_CONFIG, 2)
        return (raw[0] << 8) | raw[1]

    def read_temperature(self) -> TempSample:
        try:
            raw = self.i2c.read_reg(self.addr7, TMP117_REG_TEMP, 2)
        except I2cNackError:
            return TempSample("TMP117", self.addr7, 0, 16, float("nan"), int(SampleFlag.DISCONNECT))
        except BusTimeoutError:
            return TempSample("TMP117", self.addr7, 0, 16, float("nan"), int(SampleFlag.TIMEOUT))

        code_s16 = _to_signed((raw[0] << 8) | raw[1], 16)
        temp_c = code_s16 * TMP117_LSB_DEG_C
        flags = SampleFlag.NONE
        if code_s16 == -32768 or temp_c < TMP117_MIN_C or temp_c > TMP117_MAX_C:
            flags |= SampleFlag.CLIPPED
        return TempSample("TMP117", self.addr7, code_s16, 16, temp_c, int(flags))


class Lm75Driver:
    """Driver for LM75A (11-bit, 0.125 °C/LSB) and LM75B (9-bit, 0.5 °C/LSB)."""

    datasheet_id = LM75_DATASHEET_ID

    def __init__(self, i2c: I2cBus, addr7: int = 0x48, *, bits: int = 11) -> None:
        if addr7 not in LM75_ADDR_RANGE:
            raise ValueError(f"LM75 addr7 0x{addr7:02X} not in 0x48..0x4F")
        if bits not in (9, 11):
            raise ValueError(f"LM75 resolution must be 9 or 11 bits, got {bits}")
        self.i2c = i2c
        self.addr7 = addr7
        self.bits = bits
        self.lsb_deg_c = 0.125 if bits == 11 else 0.5

    def write_config(self, conf_byte: int) -> None:
        self.i2c.write_reg(self.addr7, LM75_REG_CONF, bytes((conf_byte & 0xFF,)))

    def read_temperature(self) -> TempSample:
        try:
            raw = self.i2c.read_reg(self.addr7, LM75_REG_TEMP, 2)
        except I2cNackError:
            return TempSample("LM75", self.addr7, 0, self.bits, float("nan"), int(SampleFlag.DISCONNECT))
        except BusTimeoutError:
            return TempSample("LM75", self.addr7, 0, self.bits, float("nan"), int(SampleFlag.TIMEOUT))

        word16 = (raw[0] << 8) | raw[1]
        shift = 16 - self.bits
        code_signed = _to_signed(word16 >> shift, self.bits)
        temp_c = code_signed * self.lsb_deg_c
        flags = SampleFlag.NONE
        if temp_c < LM75_MIN_C or temp_c > LM75_MAX_C:
            flags |= SampleFlag.CLIPPED
        return TempSample("LM75", self.addr7, code_signed, self.bits, temp_c, int(flags))
