"""Independent ESP32 multi-rate biomedical sensor-read scheduler & runtime.

Coexists cleanly with ``firmware/esp32_stimulus/`` without modifying or
importing it:
- ``NodeMode.STIMULUS_REPLAY``: defers to the existing stimulus/replay node.
- ``NodeMode.LIVE_SENSOR_READ``: executes the multi-rate bench sensor scheduler.

Default biomedical acquisition cadence (exact integer microsecond accumulators):
- EEG:           256 Hz  (3906.25 µs average period, zero cumulative drift)
- ECG:           500 Hz  (2000 µs period)
- EMG:          1000 Hz  (1000 µs period)
- PPG raw:       100 Hz  (10000 µs period, raw Red/IR ADC counts only)
- SpO2 summary:    1 Hz  (derived from buffered raw PPG, UNVALIDATED)
- Temp summary:    1 Hz  (TMP117 / LM75)

SAFETY: BENCH_PHANTOM_ONLY — never connect electrodes to a real human.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Dict, List, Optional, Tuple

from ..drivers.ppg_spo2 import (
    CALIBRATION_STATUS_UNVALIDATED,
    DerivedSpo2Estimate,
    RawPpgSample,
    estimate_spo2_empirical,
)
from ..drivers.temp_sensors import TempSample
from ..hal.raw_recorder import RawSampleRecord, RawSampleRingBuffer
from ..hal.reg_hal import BusTimeoutError, FaultCounters, I2cNackError
from ..hal.sensor_profile import BENCH_SAFETY_NOTICE, SampleFlag

MULTI_RATE_SPEC_HZ: Dict[str, int] = {
    "eeg": 256,
    "ecg": 500,
    "emg": 1000,
    "ppg_raw": 100,
    "spo2_summary": 1,
    "temp_summary": 1,
}


class NodeMode(str, Enum):
    """Explicit operating mode preserving non-intrusive stimulus coexistence."""

    STIMULUS_REPLAY = "STIMULUS_REPLAY"
    LIVE_SENSOR_READ = "LIVE_SENSOR_READ"


@dataclass(frozen=True)
class SensorNodeConfig:
    """Hardware-agnostic scheduler & safety configuration."""

    mode: NodeMode = NodeMode.LIVE_SENSOR_READ
    eeg_hz: int = 256
    ecg_hz: int = 500
    emg_hz: int = 1000
    ppg_raw_hz: int = 100
    spo2_summary_hz: int = 1
    temp_summary_hz: int = 1
    ring_capacity: int = 4096
    ppg_window_size: int = 100
    drdy_timeout_us: int = 5000
    max_consecutive_faults_before_wdt_hold: int = 8
    safety_notice: str = BENCH_SAFETY_NOTICE


@dataclass
class SensorStreamCallbacks:
    """Pluggable acquisition callbacks decoupling scheduler from concrete buses.

    Each biopotential callback returns ``(raw_code, bit_width, flags)`` or
    raises ``BusTimeoutError`` / ``I2cNackError`` on transport failure.
    ``drdy_*`` callbacks return True when data is ready (optional).
    """

    read_eeg: Optional[Callable[[int], Tuple[int, int, int]]] = None
    read_ecg: Optional[Callable[[int], Tuple[int, int, int]]] = None
    read_emg: Optional[Callable[[int], Tuple[int, int, int]]] = None
    read_ppg_raw: Optional[Callable[[int, int], RawPpgSample]] = None
    read_temp: Optional[Callable[[int], TempSample]] = None
    drdy_eeg: Optional[Callable[[], bool]] = None
    drdy_ecg: Optional[Callable[[], bool]] = None
    drdy_emg: Optional[Callable[[], bool]] = None
    kick_watchdog: Optional[Callable[[], None]] = None


@dataclass
class SchedulerStats:
    """Per-stream acquisition counts and fault totals."""

    ticks: int = 0
    stream_counts: Dict[str, int] = field(
        default_factory=lambda: {
            "eeg": 0,
            "ecg": 0,
            "emg": 0,
            "ppg_raw": 0,
            "spo2_summary": 0,
            "temp_summary": 0,
        }
    )
    consecutive_faults: int = 0
    watchdog_suppressed: int = 0
    faults: FaultCounters = field(default_factory=FaultCounters)


class _RateAccumulator:
    """Exact rational microsecond scheduler (fires N times per 1_000_000 µs)."""

    def __init__(self, rate_hz: int) -> None:
        if rate_hz <= 0 or rate_hz > 100_000:
            raise ValueError(f"Invalid rate_hz: {rate_hz}")
        self.rate_hz = rate_hz
        self._last_t_us: Optional[int] = None
        self._acc: int = 0

    def due_count(self, now_us: int) -> int:
        if self._last_t_us is None:
            self._last_t_us = now_us
            return 1  # Fire immediately at t = 0
        if now_us < self._last_t_us:
            raise ValueError(f"Non-monotonic timestamp: {now_us} < {self._last_t_us}")
        dt = now_us - self._last_t_us
        self._last_t_us = now_us
        self._acc += dt * self.rate_hz
        fires = self._acc // 1_000_000
        self._acc %= 1_000_000
        return fires


class SensorReadScheduler:
    """Deterministic cooperative multi-rate sensor acquisition scheduler."""

    def __init__(
        self,
        config: SensorNodeConfig,
        callbacks: SensorStreamCallbacks,
    ) -> None:
        self.config = config
        self.callbacks = callbacks
        self.stats = SchedulerStats()

        # Monotonic per-stream sequence numbers
        self._seq: Dict[str, int] = {k: 0 for k in MULTI_RATE_SPEC_HZ}
        self._drdy_wait_since_us: Dict[str, Optional[int]] = {
            "eeg": None,
            "ecg": None,
            "emg": None,
        }

        self._rates: Dict[str, _RateAccumulator] = {
            "eeg": _RateAccumulator(config.eeg_hz),
            "ecg": _RateAccumulator(config.ecg_hz),
            "emg": _RateAccumulator(config.emg_hz),
            "ppg_raw": _RateAccumulator(config.ppg_raw_hz),
            "spo2_summary": _RateAccumulator(config.spo2_summary_hz),
            "temp_summary": _RateAccumulator(config.temp_summary_hz),
        }

        # High-resolution raw sample ring buffers (no lossy scaling)
        self.raw_buffers: Dict[str, RawSampleRingBuffer] = {
            "eeg": RawSampleRingBuffer(config.ring_capacity),
            "ecg": RawSampleRingBuffer(config.ring_capacity),
            "emg": RawSampleRingBuffer(config.ring_capacity),
        }
        # Raw PPG strictly separated from derived SpO2 estimates
        self.ppg_raw_buffer: List[RawPpgSample] = []
        self.spo2_estimates: List[DerivedSpo2Estimate] = []
        self.temp_samples: List[TempSample] = []

    def _next_seq(self, stream: str) -> int:
        val = self._seq[stream]
        self._seq[stream] = (val + 1) & 0xFFFFFFFF
        return val

    def _record_flags(self, flags: int) -> bool:
        saw_fault = False
        if flags & SampleFlag.TIMEOUT:
            self.stats.faults.timeouts += 1
            saw_fault = True
        if flags & SampleFlag.DISCONNECT:
            self.stats.faults.disconnects += 1
            saw_fault = True
        if flags & SampleFlag.CRC_ERROR:
            self.stats.faults.crc_errors += 1
            saw_fault = True
        if flags & SampleFlag.CLIPPED:
            self.stats.faults.clip_events += 1
        if flags & SampleFlag.OVERFLOW:
            self.stats.faults.fifo_overflows += 1
        return saw_fault

    def _poll_biopotential(
        self,
        stream: str,
        ch_id: int,
        now_us: int,
        reader: Optional[Callable[[int], Tuple[int, int, int]]],
        drdy_fn: Optional[Callable[[], bool]],
    ) -> None:
        if reader is None:
            return
        if drdy_fn is not None and not drdy_fn():
            wait_start = self._drdy_wait_since_us[stream]
            if wait_start is None:
                self._drdy_wait_since_us[stream] = now_us
                return
            if (now_us - wait_start) >= self.config.drdy_timeout_us:
                self._drdy_wait_since_us[stream] = now_us
                self.stats.faults.timeouts += 1
                self.stats.consecutive_faults += 1
                self.raw_buffers[stream].push(
                    RawSampleRecord(
                        seq=self._next_seq(stream),
                        timestamp_us=now_us,
                        ch_id=ch_id,
                        raw_code=0,
                        bit_width=24,
                        flags=int(SampleFlag.TIMEOUT),
                    )
                )
            return

        self._drdy_wait_since_us[stream] = None
        try:
            raw_code, bit_width, flags = reader(now_us)
        except BusTimeoutError:
            self.stats.faults.timeouts += 1
            self.stats.consecutive_faults += 1
            self.raw_buffers[stream].push(
                RawSampleRecord(
                    seq=self._next_seq(stream),
                    timestamp_us=now_us,
                    ch_id=ch_id,
                    raw_code=0,
                    bit_width=24,
                    flags=int(SampleFlag.TIMEOUT),
                )
            )
            return
        except I2cNackError:
            self.stats.faults.disconnects += 1
            self.stats.consecutive_faults += 1
            self.raw_buffers[stream].push(
                RawSampleRecord(
                    seq=self._next_seq(stream),
                    timestamp_us=now_us,
                    ch_id=ch_id,
                    raw_code=0,
                    bit_width=24,
                    flags=int(SampleFlag.DISCONNECT),
                )
            )
            return

        saw_hard_fault = self._record_flags(flags)
        if saw_hard_fault:
            self.stats.consecutive_faults += 1
        else:
            self.stats.consecutive_faults = 0

        rec = RawSampleRecord(
            seq=self._next_seq(stream),
            timestamp_us=now_us,
            ch_id=ch_id,
            raw_code=raw_code,
            bit_width=bit_width,
            flags=flags & 0xFFFF,
        )
        ok = self.raw_buffers[stream].push(rec)
        if not ok:
            self.stats.faults.dropped_samples += 1
        self.stats.stream_counts[stream] += 1

    def step(self, now_us: int) -> None:
        """Advance scheduler to monotonic microsecond timestamp ``now_us``."""
        if self.config.mode != NodeMode.LIVE_SENSOR_READ:
            raise RuntimeError(
                f"SensorReadScheduler refuses to run in mode={self.config.mode.value}; "
                "use firmware/esp32_stimulus for STIMULUS_REPLAY."
            )
        self.stats.ticks += 1

        # 1. Biopotential streams (EEG 256 Hz, ECG 500 Hz, EMG 1000 Hz)
        for ch_id, (stream, reader, drdy_fn) in enumerate(
            (
                ("eeg", self.callbacks.read_eeg, self.callbacks.drdy_eeg),
                ("ecg", self.callbacks.read_ecg, self.callbacks.drdy_ecg),
                ("emg", self.callbacks.read_emg, self.callbacks.drdy_emg),
            )
        ):
            for _ in range(self._rates[stream].due_count(now_us)):
                self._poll_biopotential(stream, ch_id, now_us, reader, drdy_fn)

        # 2. Raw PPG optical stream (strictly Red/IR counts)
        if self.callbacks.read_ppg_raw is not None:
            for _ in range(self._rates["ppg_raw"].due_count(now_us)):
                seq = self._next_seq("ppg_raw")
                try:
                    sample = self.callbacks.read_ppg_raw(seq, now_us)
                except I2cNackError:
                    self.stats.faults.disconnects += 1
                    self.stats.consecutive_faults += 1
                    continue
                except BusTimeoutError:
                    self.stats.faults.timeouts += 1
                    self.stats.consecutive_faults += 1
                    continue
                self._record_flags(sample.flags)
                self.ppg_raw_buffer.append(sample)
                if len(self.ppg_raw_buffer) > self.config.ring_capacity:
                    self.ppg_raw_buffer.pop(0)
                    self.stats.faults.dropped_samples += 1
                self.stats.stream_counts["ppg_raw"] += 1

        # 3. 1 Hz derived SpO2 summary (strictly UNVALIDATED empirical estimate)
        for _ in range(self._rates["spo2_summary"].due_count(now_us)):
            if self.callbacks.read_ppg_raw is None:
                continue
            window = self.ppg_raw_buffer[-self.config.ppg_window_size :]
            est = estimate_spo2_empirical(window, timestamp_us=now_us)
            assert est.calibration_status == CALIBRATION_STATUS_UNVALIDATED
            self.spo2_estimates.append(est)
            self.stats.stream_counts["spo2_summary"] += 1

        # 4. 1 Hz temperature summary (TMP117 / LM75)
        if self.callbacks.read_temp is not None:
            for _ in range(self._rates["temp_summary"].due_count(now_us)):
                tsamp = self.callbacks.read_temp(now_us)
                self._record_flags(tsamp.flags)
                self.temp_samples.append(tsamp)
                self.stats.stream_counts["temp_summary"] += 1

        # 5. Watchdog feed gate: do NOT blindly kick if node is persistently faulted
        if self.callbacks.kick_watchdog is not None:
            if self.stats.consecutive_faults < self.config.max_consecutive_faults_before_wdt_hold:
                self.callbacks.kick_watchdog()
                self.stats.faults.watchdog_kicks += 1
            else:
                self.stats.watchdog_suppressed += 1
