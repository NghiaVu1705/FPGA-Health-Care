"""Reference biomedical sensor drivers and minimal SPI/I2C transport protocols."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from ..hal.reg_hal import I2cMasterHal, SpiMasterHal


class SpiBus(ABC):
    """Minimal synchronous full-duplex SPI byte-transfer abstraction."""

    def configure(self, *, mode: int, max_hz: int, cs_index: int = 0) -> None:
        """Optional hook to update SPI CPOL/CPHA, clock rate, and CS slot."""

    @abstractmethod
    def transfer(self, tx_bytes: bytes) -> bytes:
        """Clock out ``tx_bytes`` and return equal-length received bytes."""


class I2cBus(ABC):
    """Minimal 7-bit-addressed I2C register/stream abstraction."""

    @abstractmethod
    def write_bytes(self, addr7: int, payload: bytes) -> None:
        """Write ``payload`` to 7-bit target address ``addr7``."""

    @abstractmethod
    def read_reg(self, addr7: int, reg: int, length: int) -> bytes:
        """Write register pointer ``reg`` then repeated-start read ``length`` bytes."""

    def write_reg(self, addr7: int, reg: int, data: bytes) -> None:
        """Convenience register write (pointer byte followed by payload bytes)."""
        self.write_bytes(addr7, bytes([reg & 0xFF]) + bytes(data))


class HalSpiBusAdapter(SpiBus):
    """Adapter binding any SPI sensor driver onto ``SpiMasterHal``."""

    def __init__(self, hal: SpiMasterHal, sys_clk_hz: int = 50_000_000, cs_index: int = 0) -> None:
        self.hal = hal
        self.sys_clk_hz = sys_clk_hz
        self.cs_index = cs_index

    def configure(self, *, mode: int, max_hz: int, cs_index: Optional[int] = None) -> None:
        cs = self.cs_index if cs_index is None else cs_index
        # Conservative integer divider so SCLK <= max_hz
        div = max(0, (self.sys_clk_hz + (2 * max_hz) - 1) // (2 * max_hz) - 1)
        div = min(div, 0xFF)
        self.hal.configure(mode=mode, clk_div=div, cs_sel=cs, cs_auto=True, enable=True)

    def transfer(self, tx_bytes: bytes) -> bytes:
        return self.hal.transfer(tx_bytes)


class HalI2cBusAdapter(I2cBus):
    """Adapter binding any I2C sensor driver onto ``I2cMasterHal``."""

    def __init__(self, hal: I2cMasterHal) -> None:
        self.hal = hal

    def write_bytes(self, addr7: int, payload: bytes) -> None:
        self.hal.write_bytes(addr7, payload)

    def read_reg(self, addr7: int, reg: int, length: int) -> bytes:
        return self.hal.read_reg(addr7, reg, length)


from .ads1299_4 import Ads1299_4Driver, Ads1299Frame  # noqa: E402
from .ads131m04 import Ads131m04Driver, Ads131m04Frame, crc16_ccitt  # noqa: E402
from .mcp3204 import Mcp3204Driver, Mcp3204Sample  # noqa: E402
from .ppg_spo2 import (  # noqa: E402
    CALIBRATION_STATUS_UNVALIDATED,
    DerivedSpo2Estimate,
    Max30102RefDriver,
    OpticalPpgDriver,
    RawPpgSample,
    estimate_spo2_empirical,
)
from .temp_sensors import Lm75Driver, TempSample, Tmp117Driver  # noqa: E402

__all__ = [
    "Ads1299Frame",
    "Ads1299_4Driver",
    "Ads131m04Driver",
    "Ads131m04Frame",
    "CALIBRATION_STATUS_UNVALIDATED",
    "DerivedSpo2Estimate",
    "HalI2cBusAdapter",
    "HalSpiBusAdapter",
    "I2cBus",
    "Lm75Driver",
    "Max30102RefDriver",
    "Mcp3204Driver",
    "Mcp3204Sample",
    "OpticalPpgDriver",
    "RawPpgSample",
    "SpiBus",
    "TempSample",
    "Tmp117Driver",
    "crc16_ccitt",
    "estimate_spo2_empirical",
]
