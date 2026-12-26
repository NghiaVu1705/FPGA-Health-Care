"""Reusable pyuvm Serial Peripheral Agents: SPI (EEG/ECG), UART (EMG+TX), I2C (SpO2/Temp).

Each interface provides:
  - Constrained-random sequence items supporting jitter, inter-frame gaps, and negative fault injection
  - Active `uvm_driver` driving real pin-level serial protocols on `FallingEdge(clk)`
  - Purely passive `uvm_monitor` decoding wire-level waveforms + DUT response pins and broadcasting
    observed transactions on `uvm_analysis_port` (never peeking at driver items!)
  - `uvm_sequencer` and `uvm_agent` wrapper configurable via `ConfigDB`
"""

from __future__ import annotations

import cocotb
from cocotb.triggers import FallingEdge, RisingEdge
from cocotb.utils import get_sim_time
from pyuvm import (
    ConfigDB,
    uvm_active_passive_enum,
    uvm_agent,
    uvm_analysis_port,
    uvm_driver,
    uvm_monitor,
    uvm_sequence_item,
    uvm_sequencer,
)


def _sig_int(sig, default: int = 0) -> int:
    val = sig.value
    if not val.is_resolvable:
        return default
    return int(val)


def _sig_signed(sig, default: int = 0) -> int:
    val = sig.value
    if not val.is_resolvable:
        return default
    return val.to_signed()


async def _wait_cycles(clk, n: int) -> None:
    for _ in range(max(1, n)):
        await RisingEdge(clk)


# =============================================================================
# 1. SPI Agent (EEG / ECG Mode-0 MSB-first 16-bit ADC frame)
# =============================================================================
class SpiSeqItem(uvm_sequence_item):
    """SPI Mode-0 transaction with optional jitter & negative fault injection."""

    def __init__(
        self,
        name: str = "spi_item",
        channel: int = 0,
        adc_code: int = 2048,
        fault_type: str = "valid",
        sck_half_cycles: int = 4,
        inter_frame_gap: int = 6,
        bad_prefix: int = 0x5,
        fault_bits: int = 10,
    ) -> None:
        super().__init__(name)
        self.channel: int = channel & 1
        self.adc_code: int = adc_code & 0xFFF
        self.fault_type: str = fault_type  # valid | short_cs | long_cs | bad_header
        self.sck_half_cycles: int = max(3, int(sck_half_cycles))
        self.inter_frame_gap: int = max(4, int(inter_frame_gap))
        self.bad_prefix: int = bad_prefix & 0xF
        self.fault_bits: int = int(fault_bits)

    def build_wire_bits(self) -> list[int]:
        prefix = 0x8 if self.channel else 0x0
        if self.fault_type == "bad_header":
            prefix = self.bad_prefix if self.bad_prefix not in (0x0, 0x8) else 0x5
        word16 = ((prefix & 0xF) << 12) | (self.adc_code & 0xFFF)
        if self.fault_type == "short_cs":
            nbits = max(1, min(15, self.fault_bits))
            return [(word16 >> (15 - i)) & 1 for i in range(nbits)]
        if self.fault_type == "long_cs":
            extra = max(1, min(6, self.fault_bits - 16 if self.fault_bits > 16 else 2))
            bits = [(word16 >> (15 - i)) & 1 for i in range(16)]
            return bits + [0] * extra
        return [(word16 >> (15 - i)) & 1 for i in range(16)]

    def expected_sample(self) -> int:
        return (self.adc_code & 0xFFF) - 2048


class SpiObsItem(uvm_sequence_item):
    """Passively observed SPI transaction reconstructed solely from DUT pins."""

    def __init__(self, name: str = "spi_obs") -> None:
        super().__init__(name)
        self.proto: str = "spi"
        self.bit_count: int = 0
        self.wire_word: int = 0
        self.wire_prefix: int = 0
        self.wire_adc: int = 0
        self.wire_channel: int = 0
        self.fault_type: str = "valid"
        self.dut_rx_valid: bool = False
        self.dut_rx_data: int = 0
        self.dut_channel: int = 0
        self.dut_protocol_error: bool = False
        self.timestamp_ns: int = 0


class SpiSequencer(uvm_sequencer):
    pass


class SpiDriver(uvm_driver):
    """Pin-level SPI Mode-0 driver supporting randomized SCK jitter and fault injection."""

    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)
        self.dut = None
        self.clk = None
        self.rst_n = None
        self.prefix: str = ""

    def _get_cfg(self, key: str, default):
        try:
            return ConfigDB().get(self, "", key)
        except Exception:
            return default

    def build_phase(self) -> None:
        super().build_phase()
        self.dut = ConfigDB().get(self, "", "dut")
        self.clk = getattr(self.dut, self._get_cfg("serial_clk_name", "sys_clk"))
        self.rst_n = getattr(self.dut, self._get_cfg("serial_rst_name", "rst_n"))
        self.prefix = self._get_cfg("spi_prefix", "")
        self.sig_map: dict[str, str] = dict(self._get_cfg("spi_sig_map", {}))

    def _sig(self, name: str):
        mapped = self.sig_map.get(name, f"{self.prefix}{name}")
        return getattr(self.dut, mapped)

    async def run_phase(self) -> None:
        self._sig("spi_cs_n").value = 1
        self._sig("spi_sck").value = 0
        self._sig("spi_mosi").value = 0
        while True:
            item: SpiSeqItem = await self.seq_item_port.get_next_item()
            while _sig_int(self.rst_n, 0) == 0:
                await RisingEdge(self.clk)

            bits = item.build_wire_bits()
            half = item.sck_half_cycles
            await FallingEdge(self.clk)
            self._sig("spi_cs_n").value = 0
            self._sig("spi_sck").value = 0
            await _wait_cycles(self.clk, half)

            for bit in bits:
                await FallingEdge(self.clk)
                self._sig("spi_mosi").value = bit
                await _wait_cycles(self.clk, half)
                await FallingEdge(self.clk)
                self._sig("spi_sck").value = 1
                await _wait_cycles(self.clk, half)
                await FallingEdge(self.clk)
                self._sig("spi_sck").value = 0
                await _wait_cycles(self.clk, half)

            await FallingEdge(self.clk)
            self._sig("spi_cs_n").value = 1
            self._sig("spi_mosi").value = 0
            await _wait_cycles(self.clk, max(8, item.inter_frame_gap))
            self.seq_item_port.item_done()


class SpiMonitor(uvm_monitor):
    """Purely passive SPI wire + DUT commit/error monitor."""

    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)
        self.ap: uvm_analysis_port | None = None
        self.dut = None
        self.clk = None
        self.rst_n = None
        self.prefix: str = ""
        self.obs_count: int = 0

    def _get_cfg(self, key: str, default):
        try:
            return ConfigDB().get(self, "", key)
        except Exception:
            return default

    def build_phase(self) -> None:
        super().build_phase()
        self.ap = uvm_analysis_port("ap", self)
        self.dut = ConfigDB().get(self, "", "dut")
        self.clk = getattr(self.dut, self._get_cfg("serial_clk_name", "sys_clk"))
        self.rst_n = getattr(self.dut, self._get_cfg("serial_rst_name", "rst_n"))
        self.prefix = self._get_cfg("spi_prefix", "")
        self.sig_map: dict[str, str] = dict(self._get_cfg("spi_sig_map", {}))

    def _sig(self, name: str):
        mapped = self.sig_map.get(name, f"{self.prefix}{name}")
        return getattr(self.dut, mapped)

    async def run_phase(self) -> None:
        prev_cs = 1
        prev_sck = 0
        bit_cnt = 0
        shift_reg = 0
        pending_obs: SpiObsItem | None = None
        pending_cycles = 0

        while True:
            await RisingEdge(self.clk)
            if _sig_int(self.rst_n, 0) == 0:
                prev_cs = 1
                prev_sck = 0
                bit_cnt = 0
                shift_reg = 0
                pending_obs = None
                pending_cycles = 0
                continue

            cs_n = _sig_int(self._sig("spi_cs_n"), 1)
            sck = _sig_int(self._sig("spi_sck"), 0)
            mosi = _sig_int(self._sig("spi_mosi"), 0)
            rx_valid = _sig_int(self._sig("rx_valid"), 0)
            rx_data = _sig_signed(self._sig("rx_data"), 0)
            rx_ch = _sig_int(self._sig("channel"), 0)
            proto_err = _sig_int(self._sig("protocol_error"), 0)

            # Capture delayed DUT response (3-cycle synchronizer pipeline) for recently closed CS frame
            if pending_obs is not None:
                if rx_valid:
                    pending_obs.dut_rx_valid = True
                    pending_obs.dut_rx_data = rx_data
                    pending_obs.dut_channel = rx_ch
                if proto_err:
                    pending_obs.dut_protocol_error = True
                pending_cycles += 1
                if pending_obs.dut_rx_valid or pending_obs.dut_protocol_error or pending_cycles >= 6:
                    self.ap.write(pending_obs)
                    pending_obs = None
                    pending_cycles = 0

            if prev_cs == 1 and cs_n == 0:
                bit_cnt = 0
                shift_reg = 0
            elif cs_n == 0 and prev_sck == 0 and sck == 1:
                if bit_cnt < 16:
                    shift_reg = ((shift_reg << 1) | mosi) & 0xFFFF
                bit_cnt += 1
            elif prev_cs == 0 and cs_n == 1:
                # Flush any prior pending obs immediately before starting new one
                if pending_obs is not None:
                    self.ap.write(pending_obs)
                obs = SpiObsItem(f"spi_obs_{self.obs_count}")
                self.obs_count += 1
                obs.bit_count = bit_cnt
                obs.wire_word = shift_reg
                obs.wire_prefix = (shift_reg >> 12) & 0xF
                obs.wire_adc = shift_reg & 0xFFF
                obs.wire_channel = (shift_reg >> 15) & 1
                obs.timestamp_ns = int(get_sim_time(unit="ns"))
                if bit_cnt < 16:
                    obs.fault_type = "short_cs"
                elif bit_cnt > 16:
                    obs.fault_type = "long_cs"
                elif obs.wire_prefix not in (0x0, 0x8):
                    obs.fault_type = "bad_header"
                else:
                    obs.fault_type = "valid"
                pending_obs = obs
                pending_cycles = 0

            prev_cs = cs_n
            prev_sck = sck


class SpiAgent(uvm_agent):
    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)
        self.driver: SpiDriver | None = None
        self.sequencer: SpiSequencer | None = None
        self.monitor: SpiMonitor | None = None
        self.ap: uvm_analysis_port | None = None

    def build_phase(self) -> None:
        super().build_phase()
        self.ap = uvm_analysis_port("ap", self)
        try:
            self.is_active = ConfigDB().get(self, "", "spi_is_active")
        except Exception:
            self.is_active = uvm_active_passive_enum.UVM_ACTIVE
        self.monitor = SpiMonitor("monitor", self)
        if self.is_active == uvm_active_passive_enum.UVM_ACTIVE:
            self.sequencer = SpiSequencer("sequencer", self)
            self.driver = SpiDriver("driver", self)

    def connect_phase(self) -> None:
        super().connect_phase()
        self.monitor.ap.connect(self.ap)
        if self.is_active == uvm_active_passive_enum.UVM_ACTIVE:
            self.driver.seq_item_port.connect(self.sequencer.seq_item_export)


# =============================================================================
# 2. UART Agent (EMG RX 4-byte XOR frames + Telemetry/Debug TX)
# =============================================================================
class UartSeqItem(uvm_sequence_item):
    """UART EMG RX frame or TX byte transaction with jitter & fault injection."""

    def __init__(
        self,
        name: str = "uart_item",
        hi: int = 0x12,
        lo: int = 0x34,
        fault_type: str = "valid",
        inter_byte_gap: int = 2,
        inter_frame_gap: int = 12,
        tx_byte: int | None = None,
    ) -> None:
        super().__init__(name)
        self.hi: int = hi & 0xFF
        self.lo: int = lo & 0xFF
        self.fault_type: str = fault_type  # valid | bad_xor | bad_header | framing_err
        self.inter_byte_gap: int = max(0, int(inter_byte_gap))
        self.inter_frame_gap: int = max(6, int(inter_frame_gap))
        self.tx_byte: int | None = None if tx_byte is None else (tx_byte & 0xFF)


class UartObsItem(uvm_sequence_item):
    """Passively observed UART RX frame (or TX byte) reconstructed from wire pins."""

    def __init__(self, name: str = "uart_obs") -> None:
        super().__init__(name)
        self.proto: str = "uart"
        self.direction: str = "rx"  # rx | tx
        self.wire_bytes: list[int] = []
        self.expected_sample: int = 0
        self.fault_type: str = "valid"
        self.dut_emg_valid: bool = False
        self.dut_emg_sample: int = 0
        self.dut_protocol_error: bool = False
        self.tx_decoded_byte: int | None = None
        self.timestamp_ns: int = 0


class UartSequencer(uvm_sequencer):
    pass


class UartDriver(uvm_driver):
    """Pin-level UART 8N1 driver for EMG RX frames and optional debug TX stimulus."""

    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)
        self.dut = None
        self.clk = None
        self.rst_n = None
        self.prefix: str = ""
        self.bit_cycles: int = 10

    def _get_cfg(self, key: str, default):
        try:
            return ConfigDB().get(self, "", key)
        except Exception:
            return default

    def build_phase(self) -> None:
        super().build_phase()
        self.dut = ConfigDB().get(self, "", "dut")
        self.clk = getattr(self.dut, self._get_cfg("serial_clk_name", "sys_clk"))
        self.rst_n = getattr(self.dut, self._get_cfg("serial_rst_name", "rst_n"))
        self.prefix = self._get_cfg("uart_prefix", "")
        self.bit_cycles = int(self._get_cfg("uart_bit_cycles", 10))
        self.sig_map: dict[str, str] = dict(self._get_cfg("uart_sig_map", {}))

    def _sig(self, name: str):
        mapped = self.sig_map.get(name, f"{self.prefix}{name}")
        return getattr(self.dut, mapped)

    async def _send_byte(self, byte_val: int, bad_stop: bool = False) -> None:
        await FallingEdge(self.clk)
        self._sig("uart_rx").value = 0  # start bit
        await _wait_cycles(self.clk, self.bit_cycles)
        for bit in range(8):
            await FallingEdge(self.clk)
            self._sig("uart_rx").value = (byte_val >> bit) & 1
            await _wait_cycles(self.clk, self.bit_cycles)
        await FallingEdge(self.clk)
        self._sig("uart_rx").value = 0 if bad_stop else 1  # stop bit
        await _wait_cycles(self.clk, self.bit_cycles)
        if bad_stop:
            await FallingEdge(self.clk)
            self._sig("uart_rx").value = 1
            await _wait_cycles(self.clk, self.bit_cycles * 2)

    async def _send_tx_byte(self, byte_val: int) -> None:
        while _sig_int(self._sig("dbg_ready"), 0) == 0:
            await RisingEdge(self.clk)
        await FallingEdge(self.clk)
        self._sig("dbg_data").value = byte_val & 0xFF
        self._sig("dbg_valid").value = 1
        await RisingEdge(self.clk)
        await FallingEdge(self.clk)
        self._sig("dbg_valid").value = 0
        await _wait_cycles(self.clk, self.bit_cycles * 12)

    async def run_phase(self) -> None:
        self._sig("uart_rx").value = 1
        self._sig("dbg_data").value = 0
        self._sig("dbg_valid").value = 0
        while True:
            item: UartSeqItem = await self.seq_item_port.get_next_item()
            while _sig_int(self.rst_n, 0) == 0:
                await RisingEdge(self.clk)

            if item.tx_byte is not None:
                await self._send_tx_byte(item.tx_byte)
                self.seq_item_port.item_done()
                continue

            if item.fault_type == "framing_err":
                await self._send_byte(0xAA, bad_stop=True)
                await _wait_cycles(self.clk, max(12, item.inter_frame_gap))
            elif item.fault_type == "bad_header":
                # Non-0xAA header bytes (avoid 0xAA in payload)
                bad_hdr = 0x55
                for b in (bad_hdr, item.hi & 0x7F, item.lo & 0x7F):
                    await self._send_byte(b)
                    if item.inter_byte_gap:
                        await _wait_cycles(self.clk, item.inter_byte_gap)
                await _wait_cycles(self.clk, max(12, item.inter_frame_gap))
            else:
                xor_chk = item.hi ^ item.lo
                if item.fault_type == "bad_xor":
                    xor_chk ^= 0xFF
                for b in (0xAA, item.hi, item.lo, xor_chk):
                    await self._send_byte(b)
                    if item.inter_byte_gap:
                        await _wait_cycles(self.clk, item.inter_byte_gap)
                await _wait_cycles(self.clk, max(12, item.inter_frame_gap))

            self.seq_item_port.item_done()


class UartMonitor(uvm_monitor):
    """Purely passive UART RX + TX wire decoder and DUT output observer."""

    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)
        self.ap: uvm_analysis_port | None = None
        self.dut = None
        self.clk = None
        self.rst_n = None
        self.prefix: str = ""
        self.bit_cycles: int = 10
        self.obs_count: int = 0
        self.tx_bytes_observed: list[int] = []

    def _get_cfg(self, key: str, default):
        try:
            return ConfigDB().get(self, "", key)
        except Exception:
            return default

    def build_phase(self) -> None:
        super().build_phase()
        self.ap = uvm_analysis_port("ap", self)
        self.dut = ConfigDB().get(self, "", "dut")
        self.clk = getattr(self.dut, self._get_cfg("serial_clk_name", "sys_clk"))
        self.rst_n = getattr(self.dut, self._get_cfg("serial_rst_name", "rst_n"))
        self.prefix = self._get_cfg("uart_prefix", "")
        self.bit_cycles = int(self._get_cfg("uart_bit_cycles", 10))
        self.sig_map: dict[str, str] = dict(self._get_cfg("uart_sig_map", {}))

    def _sig(self, name: str):
        mapped = self.sig_map.get(name, f"{self.prefix}{name}")
        return getattr(self.dut, mapped)

    async def run_phase(self) -> None:
        cocotb.start_soon(self._watch_tx_pin())
        await self._watch_rx_and_dut()

    async def _watch_tx_pin(self) -> None:
        """Passively decode 8N1 bytes emitted on `uart_tx`."""
        half = max(1, self.bit_cycles // 2)
        prev_tx = 1
        while True:
            await RisingEdge(self.clk)
            if _sig_int(self.rst_n, 0) == 0:
                prev_tx = 1
                continue
            tx = _sig_int(self._sig("uart_tx"), 1)
            if prev_tx == 1 and tx == 0:
                # Start bit detected: move to center of start bit, then sample 8 data bits
                await _wait_cycles(self.clk, half)
                val = 0
                for bit in range(8):
                    await _wait_cycles(self.clk, self.bit_cycles)
                    val |= (_sig_int(self._sig("uart_tx"), 1) & 1) << bit
                await _wait_cycles(self.clk, self.bit_cycles)  # stop bit
                self.tx_bytes_observed.append(val)
                obs = UartObsItem(f"uart_tx_obs_{self.obs_count}")
                self.obs_count += 1
                obs.direction = "tx"
                obs.fault_type = "valid"
                obs.tx_decoded_byte = val
                obs.timestamp_ns = int(get_sim_time(unit="ns"))
                self.ap.write(obs)
                prev_tx = _sig_int(self._sig("uart_tx"), 1)
            else:
                prev_tx = tx

    async def _watch_rx_and_dut(self) -> None:
        """Passively decode 8N1 bytes on `uart_rx` and correlate with DUT outputs."""
        half = max(1, self.bit_cycles // 2)
        emg_events: list[tuple[int, int]] = []
        err_events: list[int] = []

        async def _sample_dut_pulses() -> None:
            while True:
                await RisingEdge(self.clk)
                if _sig_int(self.rst_n, 0) == 0:
                    emg_events.clear()
                    err_events.clear()
                    continue
                if _sig_int(self._sig("emg_valid"), 0):
                    emg_events.append((int(get_sim_time(unit="ns")), _sig_int(self._sig("emg_sample"), 0)))
                if _sig_int(self._sig("protocol_error"), 0):
                    err_events.append(int(get_sim_time(unit="ns")))

        cocotb.start_soon(_sample_dut_pulses())

        frame_state = 0  # 0=SYNC, 1=HI, 2=LO, 3=CHK
        frame_bytes: list[int] = []
        prev_rx = 1

        async def _publish_after_sync(obs: UartObsItem) -> None:
            # Wait 5 cycles past stop-bit mid-point so DUT 2-FF sync + uart_top FSM settles
            await _wait_cycles(self.clk, 5)
            if obs.fault_type == "valid":
                if emg_events:
                    obs.dut_emg_valid = True
                    obs.dut_emg_sample = emg_events.pop(0)[1]
                if err_events:
                    obs.dut_protocol_error = True
                    err_events.pop(0)
            elif obs.fault_type in ("bad_xor", "framing_err"):
                if err_events:
                    obs.dut_protocol_error = True
                    err_events.pop(0)
                if emg_events:
                    obs.dut_emg_valid = True
                    obs.dut_emg_sample = emg_events.pop(0)[1]
            else:
                # bad_header: should neither emit emg_valid nor protocol_error
                if emg_events:
                    obs.dut_emg_valid = True
                    obs.dut_emg_sample = emg_events.pop(0)[1]
            self.ap.write(obs)

        while True:
            await RisingEdge(self.clk)
            if _sig_int(self.rst_n, 0) == 0:
                frame_state = 0
                frame_bytes.clear()
                prev_rx = 1
                continue

            rx = _sig_int(self._sig("uart_rx"), 1)
            if prev_rx == 1 and rx == 0:
                await _wait_cycles(self.clk, half)
                byte_val = 0
                for bit in range(8):
                    await _wait_cycles(self.clk, self.bit_cycles)
                    byte_val |= (_sig_int(self._sig("uart_rx"), 1) & 1) << bit
                await _wait_cycles(self.clk, self.bit_cycles)
                stop_bit = _sig_int(self._sig("uart_rx"), 1)

                if stop_bit == 0:
                    obs = UartObsItem(f"uart_rx_obs_{self.obs_count}")
                    self.obs_count += 1
                    obs.wire_bytes = [byte_val]
                    obs.fault_type = "framing_err"
                    obs.timestamp_ns = int(get_sim_time(unit="ns"))
                    cocotb.start_soon(_publish_after_sync(obs))
                    frame_state = 0
                    frame_bytes.clear()
                    # Wait for line to return high after bad stop bit
                    while _sig_int(self._sig("uart_rx"), 1) == 0:
                        await RisingEdge(self.clk)
                    prev_rx = 1
                    continue

                if frame_state == 0:
                    if byte_val == 0xAA:
                        frame_bytes = [byte_val]
                        frame_state = 1
                    else:
                        obs = UartObsItem(f"uart_rx_obs_{self.obs_count}")
                        self.obs_count += 1
                        obs.wire_bytes = [byte_val]
                        obs.fault_type = "bad_header"
                        obs.timestamp_ns = int(get_sim_time(unit="ns"))
                        cocotb.start_soon(_publish_after_sync(obs))
                elif frame_state in (1, 2):
                    frame_bytes.append(byte_val)
                    frame_state += 1
                else:
                    frame_bytes.append(byte_val)
                    hi, lo, chk = frame_bytes[1], frame_bytes[2], frame_bytes[3]
                    obs = UartObsItem(f"uart_rx_obs_{self.obs_count}")
                    self.obs_count += 1
                    obs.wire_bytes = list(frame_bytes)
                    obs.expected_sample = (hi << 8) | lo
                    obs.fault_type = "valid" if chk == (hi ^ lo) else "bad_xor"
                    obs.timestamp_ns = int(get_sim_time(unit="ns"))
                    cocotb.start_soon(_publish_after_sync(obs))
                    frame_state = 0
                    frame_bytes.clear()

                prev_rx = _sig_int(self._sig("uart_rx"), 1)
            else:
                prev_rx = rx


class UartAgent(uvm_agent):
    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)
        self.driver: UartDriver | None = None
        self.sequencer: UartSequencer | None = None
        self.monitor: UartMonitor | None = None
        self.ap: uvm_analysis_port | None = None

    def build_phase(self) -> None:
        super().build_phase()
        self.ap = uvm_analysis_port("ap", self)
        try:
            self.is_active = ConfigDB().get(self, "", "uart_is_active")
        except Exception:
            self.is_active = uvm_active_passive_enum.UVM_ACTIVE
        self.monitor = UartMonitor("monitor", self)
        if self.is_active == uvm_active_passive_enum.UVM_ACTIVE:
            self.sequencer = UartSequencer("sequencer", self)
            self.driver = UartDriver("driver", self)

    def connect_phase(self) -> None:
        super().connect_phase()
        self.monitor.ap.connect(self.ap)
        if self.is_active == uvm_active_passive_enum.UVM_ACTIVE:
            self.driver.seq_item_port.connect(self.sequencer.seq_item_export)


# =============================================================================
# 3. I2C Agent (SpO2 / Temp slave @ 7'h48, open-drain SDA)
# =============================================================================
class I2cSeqItem(uvm_sequence_item):
    """I2C register write transaction with timing jitter & negative fault injection."""

    def __init__(
        self,
        name: str = "i2c_item",
        slave_addr: int = 0x48,
        reg_addr: int = 0x00,
        data: int = 97,
        fault_type: str = "valid",
        scl_half_cycles: int = 5,
        inter_frame_gap: int = 12,
    ) -> None:
        super().__init__(name)
        self.slave_addr: int = slave_addr & 0x7F
        self.reg_addr: int = reg_addr & 0xFF
        self.data: int = data & 0xFF
        self.fault_type: str = fault_type  # valid | bad_i2c_addr | bad_reg_addr | invalid_spo2
        self.scl_half_cycles: int = max(4, int(scl_half_cycles))
        self.inter_frame_gap: int = max(8, int(inter_frame_gap))


class I2cObsItem(uvm_sequence_item):
    """Passively observed I2C bus transaction reconstructed solely from SCL/SDA/DUT pins."""

    def __init__(self, name: str = "i2c_obs") -> None:
        super().__init__(name)
        self.proto: str = "i2c"
        self.addr_byte: int = 0
        self.reg_addr: int = 0
        self.data_byte: int = 0
        self.acks: list[int] = []  # 0=ACK, 1=NAK per byte
        self.fault_type: str = "valid"
        self.dut_data_updated: bool = False
        self.dut_spo2_raw: int = 0
        self.dut_temp_raw: int = 0
        self.dut_input_invalid: bool = False
        self.dut_proto_err_delta: int = 0
        self.timestamp_ns: int = 0


class I2cSequencer(uvm_sequencer):
    pass


class I2cDriver(uvm_driver):
    """Pin-level open-drain I2C master driver (`scl`, `sda_drive_low`, `sda_in`)."""

    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)
        self.dut = None
        self.clk = None
        self.rst_n = None
        self.prefix: str = ""

    def _get_cfg(self, key: str, default):
        try:
            return ConfigDB().get(self, "", key)
        except Exception:
            return default

    def build_phase(self) -> None:
        super().build_phase()
        self.dut = ConfigDB().get(self, "", "dut")
        self.clk = getattr(self.dut, self._get_cfg("serial_clk_name", "sys_clk"))
        self.rst_n = getattr(self.dut, self._get_cfg("serial_rst_name", "rst_n"))
        self.prefix = self._get_cfg("i2c_prefix", "")
        self.sig_map: dict[str, str] = dict(self._get_cfg("i2c_sig_map", {}))

    def _sig(self, name: str):
        mapped = self.sig_map.get(name, f"{self.prefix}{name}")
        return getattr(self.dut, mapped)

    def _set_sda(self, level: int) -> None:
        # Open-drain: drive_low=1 pulls SDA low; drive_low=0 releases SDA (pulled high by tri1).
        self._sig("sda_drive_low").value = 0 if level else 1

    async def _start(self, half: int) -> None:
        await FallingEdge(self.clk)
        self._set_sda(1)
        self._sig("scl").value = 1
        await _wait_cycles(self.clk, half)
        await FallingEdge(self.clk)
        self._set_sda(0)
        await _wait_cycles(self.clk, half)
        await FallingEdge(self.clk)
        self._sig("scl").value = 0
        await _wait_cycles(self.clk, half)

    async def _stop(self, half: int) -> None:
        await FallingEdge(self.clk)
        self._set_sda(0)
        self._sig("scl").value = 0
        await _wait_cycles(self.clk, half)
        await FallingEdge(self.clk)
        self._sig("scl").value = 1
        await _wait_cycles(self.clk, half)
        await FallingEdge(self.clk)
        self._set_sda(1)
        await _wait_cycles(self.clk, half)

    async def _clock_byte(self, byte_val: int, half: int) -> int:
        for bit in range(7, -1, -1):
            await FallingEdge(self.clk)
            self._sig("scl").value = 0
            self._set_sda((byte_val >> bit) & 1)
            await _wait_cycles(self.clk, half)
            await FallingEdge(self.clk)
            self._sig("scl").value = 1
            await _wait_cycles(self.clk, half)

        # 9th clock: release SDA for slave ACK
        await FallingEdge(self.clk)
        self._sig("scl").value = 0
        self._set_sda(1)
        await _wait_cycles(self.clk, max(6, half + 2))
        await FallingEdge(self.clk)
        self._sig("scl").value = 1
        await _wait_cycles(self.clk, max(6, half + 2))
        ack = _sig_int(self._sig("sda_in"), 1)
        await FallingEdge(self.clk)
        self._sig("scl").value = 0
        await _wait_cycles(self.clk, max(5, half))
        return ack

    async def run_phase(self) -> None:
        self._sig("scl").value = 1
        self._set_sda(1)
        while True:
            item: I2cSeqItem = await self.seq_item_port.get_next_item()
            while _sig_int(self.rst_n, 0) == 0:
                await RisingEdge(self.clk)

            half = item.scl_half_cycles
            addr = item.slave_addr
            reg = item.reg_addr
            data = item.data
            if item.fault_type == "bad_i2c_addr":
                addr = 0x49 if addr == 0x48 else (addr ^ 0x1)
            elif item.fault_type == "bad_reg_addr":
                reg = 0x7F if reg in (0, 1) else reg
            elif item.fault_type == "invalid_spo2":
                reg = 0x00
                data = max(101, data if data > 100 else 155)

            await self._start(half)
            await self._clock_byte((addr << 1) & 0xFE, half)
            if item.fault_type != "bad_i2c_addr":
                await self._clock_byte(reg, half)
                await self._clock_byte(data, half)
            await self._stop(half)
            await _wait_cycles(self.clk, max(10, item.inter_frame_gap))
            self.seq_item_port.item_done()


class I2cMonitor(uvm_monitor):
    """Purely passive I2C wire + ACK + DUT vitals/error monitor."""

    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)
        self.ap: uvm_analysis_port | None = None
        self.dut = None
        self.clk = None
        self.rst_n = None
        self.prefix: str = ""
        self.slave_addr: int = 0x48
        self.obs_count: int = 0

    def _get_cfg(self, key: str, default):
        try:
            return ConfigDB().get(self, "", key)
        except Exception:
            return default

    def build_phase(self) -> None:
        super().build_phase()
        self.ap = uvm_analysis_port("ap", self)
        self.dut = ConfigDB().get(self, "", "dut")
        self.clk = getattr(self.dut, self._get_cfg("serial_clk_name", "sys_clk"))
        self.rst_n = getattr(self.dut, self._get_cfg("serial_rst_name", "rst_n"))
        self.prefix = self._get_cfg("i2c_prefix", "")
        self.slave_addr = int(self._get_cfg("i2c_slave_addr", 0x48))

    def _sig(self, name: str):
        return getattr(self.dut, f"{self.prefix}{name}")

    async def run_phase(self) -> None:
        prev_scl = 1
        prev_sda = 1
        active = False
        bit_cnt = 0
        shift_reg = 0
        raw_bytes: list[int] = []
        raw_acks: list[int] = []
        err_cnt_start = 0
        updated_seen = False

        while True:
            await RisingEdge(self.clk)
            if _sig_int(self.rst_n, 0) == 0:
                prev_scl = 1
                prev_sda = 1
                active = False
                bit_cnt = 0
                shift_reg = 0
                raw_bytes.clear()
                raw_acks.clear()
                updated_seen = False
                continue

            scl = _sig_int(self._sig("scl"), 1)
            sda = _sig_int(self._sig("sda_in"), 1)
            if _sig_int(self._sig("data_updated"), 0):
                updated_seen = True

            is_start = (prev_scl == 1 and scl == 1 and prev_sda == 1 and sda == 0)
            is_stop = (prev_scl == 1 and scl == 1 and prev_sda == 0 and sda == 1)
            scl_rise = (prev_scl == 0 and scl == 1)

            if is_start:
                active = True
                bit_cnt = 0
                shift_reg = 0
                raw_bytes.clear()
                raw_acks.clear()
                updated_seen = False
                err_cnt_start = _sig_int(self._sig("protocol_error_count"), 0)
            elif active and scl_rise:
                if bit_cnt < 8:
                    shift_reg = ((shift_reg << 1) | sda) & 0xFF
                    bit_cnt += 1
                    if bit_cnt == 8:
                        raw_bytes.append(shift_reg)
                else:
                    # 9th clock: sample ACK/NAK directly from SDA bus
                    raw_acks.append(sda)
                    bit_cnt = 0
                    shift_reg = 0
            elif active and is_stop:
                active = False
                # Allow 4 cycles for 2-FF sync to commit stop & counters
                for _ in range(4):
                    await RisingEdge(self.clk)
                    if _sig_int(self._sig("data_updated"), 0):
                        updated_seen = True

                obs = I2cObsItem(f"i2c_obs_{self.obs_count}")
                self.obs_count += 1
                obs.addr_byte = raw_bytes[0] if len(raw_bytes) >= 1 else 0
                obs.reg_addr = raw_bytes[1] if len(raw_bytes) >= 2 else 0
                obs.data_byte = raw_bytes[2] if len(raw_bytes) >= 3 else 0
                obs.acks = list(raw_acks)
                obs.dut_data_updated = updated_seen
                obs.dut_spo2_raw = _sig_int(self._sig("spo2_raw"), 0)
                obs.dut_temp_raw = _sig_int(self._sig("temp_raw"), 0)
                obs.dut_input_invalid = bool(_sig_int(self._sig("input_invalid"), 0))
                obs.dut_proto_err_delta = _sig_int(self._sig("protocol_error_count"), 0) - err_cnt_start
                obs.timestamp_ns = int(get_sim_time(unit="ns"))

                if (obs.addr_byte >> 1) != self.slave_addr:
                    obs.fault_type = "bad_i2c_addr"
                elif len(raw_bytes) >= 2 and obs.reg_addr not in (0, 1):
                    obs.fault_type = "bad_reg_addr"
                elif len(raw_bytes) >= 3 and obs.reg_addr == 0 and obs.data_byte > 100:
                    obs.fault_type = "invalid_spo2"
                else:
                    obs.fault_type = "valid"

                self.ap.write(obs)

            prev_scl = scl
            prev_sda = sda


class I2cAgent(uvm_agent):
    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)
        self.driver: I2cDriver | None = None
        self.sequencer: I2cSequencer | None = None
        self.monitor: I2cMonitor | None = None
        self.ap: uvm_analysis_port | None = None

    def build_phase(self) -> None:
        super().build_phase()
        self.ap = uvm_analysis_port("ap", self)
        try:
            self.is_active = ConfigDB().get(self, "", "i2c_is_active")
        except Exception:
            self.is_active = uvm_active_passive_enum.UVM_ACTIVE
        self.monitor = I2cMonitor("monitor", self)
        if self.is_active == uvm_active_passive_enum.UVM_ACTIVE:
            self.sequencer = I2cSequencer("sequencer", self)
            self.driver = I2cDriver("driver", self)

    def connect_phase(self) -> None:
        super().connect_phase()
        self.monitor.ap.connect(self.ap)
        if self.is_active == uvm_active_passive_enum.UVM_ACTIVE:
            self.driver.seq_item_port.connect(self.sequencer.seq_item_export)
