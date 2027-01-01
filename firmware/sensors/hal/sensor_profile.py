"""Hardware-agnostic sensor profile descriptors and fault/flag definitions.

Physical board pin assignments are intentionally NOT hardcoded as final truth;
all pins default to ``UNASSIGNED_PIN_TBD`` so profiles remain portable across
FPGA dev boards, ESP32 nodes, and future ASIC bring-up PCBs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, IntFlag
from typing import Dict, Tuple

UNASSIGNED_PIN_TBD = "UNASSIGNED_PIN_TBD"

BENCH_SAFETY_NOTICE = (
    "BENCH_PHANTOM_ONLY: For laboratory signal-generator or phantom testing only. "
    "NEVER connect non-isolated development hardware or electrodes to a real human."
)


class SensorModality(str, Enum):
    EEG = "eeg"
    ECG = "ecg"
    EMG = "emg"
    PPG_RAW = "ppg_raw"
    SPO2_DERIVED = "spo2_derived"
    TEMP = "temp"


# Default 5-channel biosignal slot allocation matching sensor_acq_ctrl CTRL[11:4]
BIOSIGNAL_CH_EEG = 0
BIOSIGNAL_CH_ECG = 1
BIOSIGNAL_CH_EMG = 2
BIOSIGNAL_CH_SPO2_PPG = 3
BIOSIGNAL_CH_TEMP = 4
DEFAULT_BIOSIGNAL_CHAN_MASK = 0x1F  # ch 0..4 enabled (ch 5..7 expansion)

DEFAULT_BIOSIGNAL_CHANNEL_MAP: Dict[int, SensorModality] = {
    BIOSIGNAL_CH_EEG: SensorModality.EEG,
    BIOSIGNAL_CH_ECG: SensorModality.ECG,
    BIOSIGNAL_CH_EMG: SensorModality.EMG,
    BIOSIGNAL_CH_SPO2_PPG: SensorModality.PPG_RAW,
    BIOSIGNAL_CH_TEMP: SensorModality.TEMP,
}


class SampleFlag(IntFlag):
    """Per-sample quality/fault flags preserved in raw records."""

    NONE = 0
    CLIPPED = 1 << 0
    DISCONNECT = 1 << 1
    TIMEOUT = 1 << 2
    CRC_ERROR = 1 << 3
    LEAD_OFF_P = 1 << 4
    LEAD_OFF_N = 1 << 5
    OVERFLOW = 1 << 6
    SATURATED = 1 << 7
    LOW_SIGNAL_QUALITY = 1 << 8
    FINGER_OFF = 1 << 9
    STALE_SAMPLE = 1 << 10
    MOCK_DATA = 1 << 11


@dataclass(frozen=True)
class PinDescriptor:
    """Symbolic bus/signal slot descriptor with unpinned default."""

    signal_name: str
    bus_role: str
    assignment: str = UNASSIGNED_PIN_TBD
    active_low: bool = False
    notes: str = ""

    @property
    def is_assigned(self) -> bool:
        return self.assignment != UNASSIGNED_PIN_TBD


@dataclass(frozen=True)
class SensorProfile:
    """Datasheet-grounded configuration profile for one biomedical front-end."""

    profile_id: str
    part_family: str
    datasheet_id: str
    modality: SensorModality
    bus_type: str  # "SPI" | "I2C"
    resolution_bits: int
    signed_codes: bool
    channels: int
    target_sample_rate_hz: float
    vref_volts: float
    pga_gain: float
    supply_volts: float
    spi_mode: int = 0
    i2c_addr_range: Tuple[int, ...] = ()
    pins: Tuple[PinDescriptor, ...] = ()
    reference_only: bool = True
    safety_notice: str = BENCH_SAFETY_NOTICE
    metadata: Dict[str, str] = field(default_factory=dict)

    @property
    def lsb_uv(self) -> float:
        """Ideal input-referred LSB size in microvolts for voltage-input ADCs."""
        if self.signed_codes:
            full_scale_steps = 1 << (self.resolution_bits - 1)
        else:
            full_scale_steps = 1 << self.resolution_bits
        return (self.vref_volts / self.pga_gain) * 1e6 / full_scale_steps


def default_reference_profiles() -> Dict[str, SensorProfile]:
    """Return unpinned reference profiles keyed by profile_id.

    These are datasheet-grounded reference profiles, NOT assertions that a
    specific unbought IC is already soldered on a final PCB.
    """
    return {
        "mcp3204_3v3": SensorProfile(
            profile_id="mcp3204_3v3",
            part_family="MCP3204",
            datasheet_id="Microchip DS21298E",
            modality=SensorModality.EMG,
            bus_type="SPI",
            resolution_bits=12,
            signed_codes=False,
            channels=4,
            target_sample_rate_hz=1000.0,
            vref_volts=3.3,
            pga_gain=1.0,
            supply_volts=3.3,
            spi_mode=0,
            pins=(
                PinDescriptor("CS_N", "SPI_CS", active_low=True),
                PinDescriptor("SCLK", "SPI_SCLK"),
                PinDescriptor("MOSI", "SPI_DIN"),
                PinDescriptor("MISO", "SPI_DOUT"),
            ),
            metadata={"max_sps_2v7": "50000", "max_sps_5v0": "100000"},
        ),
        "ads131m04": SensorProfile(
            profile_id="ads131m04",
            part_family="ADS131M04",
            datasheet_id="TI SBAS890",
            modality=SensorModality.ECG,
            bus_type="SPI",
            resolution_bits=24,
            signed_codes=True,
            channels=4,
            target_sample_rate_hz=500.0,
            vref_volts=1.2,
            pga_gain=1.0,
            supply_volts=3.3,
            spi_mode=1,
            pins=(
                PinDescriptor("CS_N", "SPI_CS", active_low=True),
                PinDescriptor("SCLK", "SPI_SCLK"),
                PinDescriptor("DIN", "SPI_MOSI"),
                PinDescriptor("DOUT", "SPI_MISO"),
                PinDescriptor("DRDY_N", "IRQ_DRDY", active_low=True),
                PinDescriptor("SYNC_RESET_N", "CTRL_RESET", active_low=True),
            ),
        ),
        "ads1299_4": SensorProfile(
            profile_id="ads1299_4",
            part_family="ADS1299-4",
            datasheet_id="TI SBAS499",
            modality=SensorModality.EEG,
            bus_type="SPI",
            resolution_bits=24,
            signed_codes=True,
            channels=4,
            target_sample_rate_hz=256.0,
            vref_volts=4.5,
            pga_gain=24.0,
            supply_volts=3.3,
            spi_mode=1,
            pins=(
                PinDescriptor("CS_N", "SPI_CS", active_low=True),
                PinDescriptor("SCLK", "SPI_SCLK"),
                PinDescriptor("DIN", "SPI_MOSI"),
                PinDescriptor("DOUT", "SPI_MISO"),
                PinDescriptor("DRDY_N", "IRQ_DRDY", active_low=True),
                PinDescriptor("START", "CTRL_START"),
                PinDescriptor("RESET_N", "CTRL_RESET", active_low=True),
            ),
            metadata={"safety_note": "BENCH_PHANTOM_ONLY_NO_HUMAN_ELECTRODES"},
        ),
        "ppg_max30102_ref": SensorProfile(
            profile_id="ppg_max30102_ref",
            part_family="MAX30102_REF_TEMPLATE",
            datasheet_id="Analog Devices/Maxim MAX30102 Rev 1 (19-7740)",
            modality=SensorModality.PPG_RAW,
            bus_type="I2C",
            resolution_bits=18,
            signed_codes=False,
            channels=2,
            target_sample_rate_hz=100.0,
            vref_volts=1.8,
            pga_gain=1.0,
            supply_volts=3.3,
            i2c_addr_range=(0x57,),
            pins=(
                PinDescriptor("SDA", "I2C_SDA"),
                PinDescriptor("SCL", "I2C_SCL"),
                PinDescriptor("INT_N", "IRQ_INT", active_low=True),
            ),
            metadata={"calibration_status": "UNVALIDATED_EMPIRICAL_APPROX"},
        ),
        "tmp117": SensorProfile(
            profile_id="tmp117",
            part_family="TMP117",
            datasheet_id="TI SNOSCY3",
            modality=SensorModality.TEMP,
            bus_type="I2C",
            resolution_bits=16,
            signed_codes=True,
            channels=1,
            target_sample_rate_hz=1.0,
            vref_volts=1.0,
            pga_gain=1.0,
            supply_volts=3.3,
            i2c_addr_range=(0x48, 0x49, 0x4A, 0x4B),
            pins=(
                PinDescriptor("SDA", "I2C_SDA"),
                PinDescriptor("SCL", "I2C_SCL"),
                PinDescriptor("ALERT", "IRQ_ALERT", active_low=True),
            ),
            metadata={"lsb_deg_c": "0.0078125"},
        ),
        "lm75": SensorProfile(
            profile_id="lm75",
            part_family="LM75A/B",
            datasheet_id="NXP LM75A / TI LM75B",
            modality=SensorModality.TEMP,
            bus_type="I2C",
            resolution_bits=11,
            signed_codes=True,
            channels=1,
            target_sample_rate_hz=1.0,
            vref_volts=1.0,
            pga_gain=1.0,
            supply_volts=3.3,
            i2c_addr_range=tuple(range(0x48, 0x50)),
            pins=(
                PinDescriptor("SDA", "I2C_SDA"),
                PinDescriptor("SCL", "I2C_SCL"),
                PinDescriptor("OS", "IRQ_OS", active_low=True),
            ),
            metadata={"lsb_deg_c_11bit": "0.125", "lsb_deg_c_9bit": "0.5"},
        ),
    }
