"""TI ADS1299-4 4-channel 24-bit low-noise biopotential ADC driver (SBAS499).

SAFETY DISCLAIMER (STRICT):
    BENCH_PHANTOM_ONLY — For laboratory signal-generator or resistive-phantom
    testing only. NEVER connect non-isolated development hardware or electrodes
    to a real human subject.

Key datasheet facts (TI SBAS499):
- SPI Mode 1 (CPOL=0, CPHA=1)
- ID register (0x00): bits [4:0] == 0b11100 (0x1C): bit4=1, DEV_ID=11, NU_CH=00 (4-ch)
- Frame format: 24-bit STATUS + 4 x 24-bit signed two's-complement channel words (15 bytes)
- STATUS word bits:
    * [23:20]: fixed header 0b1100 (0xC)
    * [19:12]: LOFF_STATP (positive lead-off status bits)
    * [11:4] : LOFF_STATN (negative lead-off status bits)
    * [3:0]  : GPIO[7:4]
- Commands: WAKEUP=0x02, STANDBY=0x04, RESET=0x06, START=0x08, STOP=0x0A,
            RDATAC=0x10, SDATAC=0x11, RDATA=0x12,
            RREG=0x20+addr, WREG=0x40+addr
- Data rates (CONFIG1 DR[2:0], fCLK = 2.048 MHz):
    * 250 SPS  -> DR = 0b110 (CONFIG1 default 0x96)
    * 500 SPS  -> DR = 0b101 (0x95)
    * 1000 SPS -> DR = 0b100 (0x94)
- PGA gains (CHnSET[6:4]): 1, 2, 4, 6, 8, 12, 24
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional, Tuple

from ..hal.sensor_profile import BENCH_SAFETY_NOTICE, SampleFlag
from . import SpiBus
from .ads131m04 import CLIP_MAX_24B, CLIP_MIN_24B, sign_extend_24

DATASHEET_ID = "TI SBAS499"
VREF_INTERNAL_V = 4.5
STATUS_HEADER_EXPECTED = 0b1100

# System commands
CMD_WAKEUP = 0x02
CMD_STANDBY = 0x04
CMD_RESET = 0x06
CMD_START = 0x08
CMD_STOP = 0x0A
CMD_RDATAC = 0x10
CMD_SDATAC = 0x11
CMD_RDATA = 0x12

# Register addresses
REG_ID = 0x00
REG_CONFIG1 = 0x01
REG_CONFIG2 = 0x02
REG_CONFIG3 = 0x03
REG_LOFF = 0x04
REG_CH1SET = 0x05
REG_CH2SET = 0x06
REG_CH3SET = 0x07
REG_CH4SET = 0x08
REG_BIAS_SENSP = 0x0D
REG_BIAS_SENSN = 0x0E
REG_LOFF_SENSP = 0x0F
REG_LOFF_SENSN = 0x10
REG_LOFF_STATP = 0x12
REG_LOFF_STATN = 0x13
REG_GPIO = 0x14
REG_MISC1 = 0x15
REG_CONFIG4 = 0x17

# ID register mask for ADS1299-4: bits [4:0] = 1_11_00 (0x1C)
ID_LOW5_MASK = 0x1F
ID_LOW5_ADS1299_4 = 0x1C

# CONFIG1 data rate encodings (fCLK = 2.048 MHz)
DR_SPS_TO_BITS = {
    250: 0b110,
    500: 0b101,
    1000: 0b100,
    2000: 0b011,
    4000: 0b010,
    8000: 0b001,
    16000: 0b000,
}

# PGA gain encodings (CHnSET bits [6:4])
GAIN_TO_BITS = {
    1: 0b000,
    2: 0b001,
    4: 0b010,
    6: 0b011,
    8: 0b100,
    12: 0b101,
    24: 0b110,
}


@dataclass(frozen=True)
class Ads1299Frame:
    """Decoded 15-byte STATUS + 4×24-bit sample frame from ADS1299-4."""

    status_u24: int
    header_nibble: int
    header_valid: bool
    loff_statp: int
    loff_statn: int
    gpio_nibble: int
    channels_s24: Tuple[int, int, int, int]
    flags: int
    raw_frame: bytes

    @property
    def lead_off_detected(self) -> bool:
        return bool((self.loff_statp & 0x0F) or (self.loff_statn & 0x0F))


class Ads1299_4Driver:
    """Reference driver for TI ADS1299-4 (SBAS499, bench/phantom use only)."""

    datasheet_id = DATASHEET_ID
    safety_notice = BENCH_SAFETY_NOTICE

    def __init__(
        self,
        spi: SpiBus,
        *,
        sclk_hz: int = 4_000_000,
        cs_index: int = 0,
        drdy_fn: Optional[Callable[[], bool]] = None,
    ) -> None:
        self.spi = spi
        self.sclk_hz = sclk_hz
        self.cs_index = cs_index
        self.drdy_fn = drdy_fn
        self.gains: Tuple[int, int, int, int] = (24, 24, 24, 24)
        self._rdatac_active = True  # Power-on default per SBAS499
        self.spi.configure(mode=1, max_hz=sclk_hz, cs_index=cs_index)

    def _send_cmd(self, opcode: int) -> None:
        self.spi.transfer(bytes((opcode & 0xFF,)))

    def wakeup(self) -> None:
        self._send_cmd(CMD_WAKEUP)

    def standby(self) -> None:
        self._send_cmd(CMD_STANDBY)

    def reset(self) -> None:
        self._send_cmd(CMD_RESET)
        self._rdatac_active = True

    def start(self) -> None:
        self._send_cmd(CMD_START)

    def stop(self) -> None:
        self._send_cmd(CMD_STOP)

    def enter_rdatac(self) -> None:
        self._send_cmd(CMD_RDATAC)
        self._rdatac_active = True

    def exit_rdatac(self) -> None:
        self._send_cmd(CMD_SDATAC)
        self._rdatac_active = False

    def read_regs(self, start_addr: int, count: int = 1) -> bytes:
        if not (0 <= start_addr <= 0x17) or not (1 <= count <= 24):
            raise ValueError("Invalid ADS1299-4 RREG range")
        cmd = bytes((0x20 | (start_addr & 0x1F), (count - 1) & 0x1F))
        rx = self.spi.transfer(cmd + b"\x00" * count)
        if len(rx) != 2 + count:
            raise RuntimeError(f"Expected {2 + count} bytes from RREG, got {len(rx)}")
        return rx[2:]

    def write_regs(self, start_addr: int, data: bytes) -> None:
        count = len(data)
        if not (0 <= start_addr <= 0x17) or not (1 <= count <= 24):
            raise ValueError("Invalid ADS1299-4 WREG range")
        cmd = bytes((0x40 | (start_addr & 0x1F), (count - 1) & 0x1F)) + bytes(data)
        self.spi.transfer(cmd)

    def verify_device_id(self) -> int:
        """Read ID register (0x00) and verify bits [4:0] == 0x1C (ADS1299-4)."""
        reg_id = self.read_regs(REG_ID, 1)[0]
        if (reg_id & ID_LOW5_MASK) != ID_LOW5_ADS1299_4:
            raise RuntimeError(
                f"Unexpected ADS1299-4 ID byte 0x{reg_id:02X} "
                f"(expected low 5 bits == 0x{ID_LOW5_ADS1299_4:02X})"
            )
        return reg_id

    def set_data_rate(self, sps: int, *, config1_upper: int = 0x90) -> int:
        """Set CONFIG1 DR[2:0] (supports 250, 500, 1000, ... 16000 SPS)."""
        if sps not in DR_SPS_TO_BITS:
            raise ValueError(
                f"Unsupported ADS1299-4 data rate {sps} SPS; valid: {sorted(DR_SPS_TO_BITS)}"
            )
        val = (config1_upper & 0xF8) | DR_SPS_TO_BITS[sps]
        self.write_regs(REG_CONFIG1, bytes((val,)))
        return val

    def configure_channel(
        self,
        channel: int,
        *,
        gain: int = 24,
        mux: int = 0,
        power_down: bool = False,
        srb2: bool = False,
    ) -> int:
        """Write CHnSET register (channels 0..3 -> 0x05..0x08)."""
        if not (0 <= channel <= 3):
            raise ValueError(f"ADS1299-4 channel must be 0..3, got {channel}")
        if gain not in GAIN_TO_BITS:
            raise ValueError(f"Invalid ADS1299-4 PGA gain {gain}")
        if not (0 <= mux <= 7):
            raise ValueError(f"Invalid ADS1299-4 MUX value {mux}")
        val = (
            ((1 if power_down else 0) << 7)
            | (GAIN_TO_BITS[gain] << 4)
            | ((1 if srb2 else 0) << 3)
            | (mux & 0x07)
        )
        self.write_regs(REG_CH1SET + channel, bytes((val,)))
        gains_list = list(self.gains)
        gains_list[channel] = gain
        self.gains = (gains_list[0], gains_list[1], gains_list[2], gains_list[3])
        return val

    def drdy_asserted(self) -> bool:
        return True if self.drdy_fn is None else bool(self.drdy_fn())

    def decode_frame(self, raw15: bytes) -> Ads1299Frame:
        """Decode 15-byte ADS1299-4 frame (24-bit STATUS + 4×24-bit channels)."""
        if len(raw15) != 15:
            raise ValueError(f"Expected 15-byte ADS1299-4 frame, got {len(raw15)}")
        status_u24 = (raw15[0] << 16) | (raw15[1] << 8) | raw15[2]
        header_nibble = (status_u24 >> 20) & 0xF
        header_valid = header_nibble == STATUS_HEADER_EXPECTED
        loff_statp = (status_u24 >> 12) & 0xFF
        loff_statn = (status_u24 >> 4) & 0xFF
        gpio_nibble = status_u24 & 0xF

        flags = SampleFlag.NONE
        if not header_valid:
            flags |= SampleFlag.DISCONNECT
        if loff_statp & 0x0F:
            flags |= SampleFlag.LEAD_OFF_P
        if loff_statn & 0x0F:
            flags |= SampleFlag.LEAD_OFF_N

        ch_vals = []
        for ch in range(4):
            off = 3 + ch * 3
            raw_u24 = (raw15[off] << 16) | (raw15[off + 1] << 8) | raw15[off + 2]
            s24 = sign_extend_24(raw_u24)
            if s24 >= CLIP_MAX_24B or s24 <= CLIP_MIN_24B:
                flags |= SampleFlag.CLIPPED
            ch_vals.append(s24)

        return Ads1299Frame(
            status_u24=status_u24,
            header_nibble=header_nibble,
            header_valid=header_valid,
            loff_statp=loff_statp,
            loff_statn=loff_statn,
            gpio_nibble=gpio_nibble,
            channels_s24=(ch_vals[0], ch_vals[1], ch_vals[2], ch_vals[3]),
            flags=int(flags),
            raw_frame=raw15,
        )

    def read_data_rdata(self) -> Ads1299Frame:
        """Issue RDATA (0x12) and read back 15-byte STATUS + 4×24-bit frame."""
        rx = self.spi.transfer(bytes((CMD_RDATA,)) + b"\x00" * 15)
        if len(rx) != 16:
            raise RuntimeError(f"Expected 16 bytes on RDATA transaction, got {len(rx)}")
        return self.decode_frame(rx[1:])

    def read_data_rdatac(self) -> Ads1299Frame:
        """Clock out 15-byte frame directly while in RDATAC mode."""
        rx = self.spi.transfer(b"\x00" * 15)
        return self.decode_frame(rx)

    def code_to_microvolts(self, s24_code: int, channel: int) -> float:
        gain = self.gains[channel]
        return (s24_code / float(1 << 23)) * (VREF_INTERNAL_V / gain) * 1e6
