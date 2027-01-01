"""UART capture/replay logger with Reset Journal and pluggable transports.

Supports real serial ports when `pyserial` is installed, plus deterministic
in-memory, file-replay, and pipe transports for CI/simulation.
"""

from __future__ import annotations

import json
import tempfile
import time
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, Callable, Deque, Dict, Iterable, List, Optional, Tuple, Union

from .protocol_parser import ParsedEvent, Provenance, ResetEvent, StreamParser


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class UartTransport(ABC):
    """Abstract bidirectional byte transport for UART capture/replay."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Human-readable transport identifier."""

    @property
    @abstractmethod
    def is_open(self) -> bool:
        """True if transport is currently open."""

    @property
    @abstractmethod
    def provenance(self) -> Provenance:
        """Evidence provenance produced by this transport."""

    @abstractmethod
    def open(self) -> None:
        """Open transport."""

    @abstractmethod
    def close(self) -> None:
        """Close transport."""

    @abstractmethod
    def read(self, max_bytes: int = 4096, timeout_s: float = 0.1) -> bytes:
        """Read up to max_bytes. Empty bytes may indicate EOF or timeout."""

    @abstractmethod
    def write(self, data: bytes) -> int:
        """Write bytes and return number of bytes written."""

    def eof(self) -> bool:
        """Return True if transport has reached deterministic end-of-stream."""
        return False

    def __enter__(self) -> "UartTransport":
        self.open()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


class MemoryTransport(UartTransport):
    """Deterministic chunked in-memory transport for tests and simulation."""

    def __init__(
        self,
        chunks: Iterable[Union[bytes, Tuple[bytes, float]]] = (),
        name: str = "memory",
        provenance: Provenance = Provenance.MOCK,
    ) -> None:
        self._queue: Deque[Tuple[bytes, float]] = deque()
        for item in chunks:
            if isinstance(item, tuple):
                self._queue.append((bytes(item[0]), float(item[1])))
            else:
                self._queue.append((bytes(item), 0.0))
        self._name = name
        self._provenance = provenance
        self._open = False
        self.tx_buffer = bytearray()

    @property
    def name(self) -> str:
        return self._name

    @property
    def is_open(self) -> bool:
        return self._open

    @property
    def provenance(self) -> Provenance:
        return self._provenance

    def push(self, data: bytes, delay_s: float = 0.0) -> None:
        self._queue.append((bytes(data), float(delay_s)))

    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self._open = False

    def eof(self) -> bool:
        return len(self._queue) == 0

    def read(self, max_bytes: int = 4096, timeout_s: float = 0.1) -> bytes:
        if not self._open:
            raise RuntimeError("MemoryTransport is not open")
        if not self._queue:
            return b""
        data, delay_s = self._queue.popleft()
        if delay_s > 0.0:
            time.sleep(min(delay_s, timeout_s))
        if len(data) > max_bytes:
            self._queue.appendleft((data[max_bytes:], 0.0))
            return data[:max_bytes]
        return data

    def write(self, data: bytes) -> int:
        if not self._open:
            raise RuntimeError("MemoryTransport is not open")
        self.tx_buffer.extend(data)
        return len(data)


class FileReplayTransport(UartTransport):
    """Deterministic binary capture file replay transport."""

    def __init__(
        self,
        path: Union[str, Path],
        chunk_size: int = 256,
        provenance: Provenance = Provenance.SIMULATION,
    ) -> None:
        self._path = Path(path)
        self._chunk_size = max(1, int(chunk_size))
        self._provenance = provenance
        self._fh: Optional[BinaryIO] = None
        self._eof = False

    @property
    def name(self) -> str:
        return f"file:{self._path.name}"

    @property
    def is_open(self) -> bool:
        return self._fh is not None

    @property
    def provenance(self) -> Provenance:
        return self._provenance

    def open(self) -> None:
        self._fh = self._path.open("rb")
        self._eof = False

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None

    def eof(self) -> bool:
        return self._eof

    def read(self, max_bytes: int = 4096, timeout_s: float = 0.1) -> bytes:
        if self._fh is None:
            raise RuntimeError("FileReplayTransport is not open")
        n = min(self._chunk_size, max(1, max_bytes))
        data = self._fh.read(n)
        if not data:
            self._eof = True
        return data

    def write(self, data: bytes) -> int:
        raise NotImplementedError("FileReplayTransport is read-only")


class PipeTransport(UartTransport):
    """Binary stream/pipe transport wrapping readable/writable file-like objects."""

    def __init__(
        self,
        reader: BinaryIO,
        writer: Optional[BinaryIO] = None,
        name: str = "pipe",
        provenance: Provenance = Provenance.SIMULATION,
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._name = name
        self._provenance = provenance
        self._open = False
        self._eof = False

    @property
    def name(self) -> str:
        return self._name

    @property
    def is_open(self) -> bool:
        return self._open

    @property
    def provenance(self) -> Provenance:
        return self._provenance

    def open(self) -> None:
        self._open = True
        self._eof = False

    def close(self) -> None:
        self._open = False

    def eof(self) -> bool:
        return self._eof

    def read(self, max_bytes: int = 4096, timeout_s: float = 0.1) -> bytes:
        if not self._open:
            raise RuntimeError("PipeTransport is not open")
        data = self._reader.read(max_bytes)
        if not data:
            self._eof = True
            return b""
        return bytes(data)

    def write(self, data: bytes) -> int:
        if not self._open:
            raise RuntimeError("PipeTransport is not open")
        if self._writer is None:
            raise NotImplementedError("PipeTransport has no writer")
        written = self._writer.write(data)
        self._writer.flush()
        return written


class SerialTransport(UartTransport):
    """Real hardware serial port transport via optional `pyserial` dependency."""

    def __init__(
        self,
        port: str,
        baudrate: int = 115200,
        timeout_s: float = 0.1,
    ) -> None:
        self._port = port
        self._baudrate = int(baudrate)
        self._timeout_s = float(timeout_s)
        self._ser: Any = None

    @property
    def name(self) -> str:
        return f"serial:{self._port}@{self._baudrate}"

    @property
    def is_open(self) -> bool:
        return self._ser is not None and bool(getattr(self._ser, "is_open", False))

    @property
    def provenance(self) -> Provenance:
        return Provenance.BOARD_CAPTURE

    def open(self) -> None:
        try:
            import serial  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "pyserial is required for SerialTransport; install pyserial or use replay/mock transport"
            ) from exc
        self._ser = serial.Serial(
            port=self._port,
            baudrate=self._baudrate,
            timeout=self._timeout_s,
        )

    def close(self) -> None:
        if self._ser is not None:
            self._ser.close()
            self._ser = None

    def read(self, max_bytes: int = 4096, timeout_s: float = 0.1) -> bytes:
        if self._ser is None:
            raise RuntimeError("SerialTransport is not open")
        if getattr(self._ser, "timeout", None) != timeout_s:
            self._ser.timeout = timeout_s
        return bytes(self._ser.read(max_bytes))

    def write(self, data: bytes) -> int:
        if self._ser is None:
            raise RuntimeError("SerialTransport is not open")
        return int(self._ser.write(data))


@dataclass
class ResetJournalEntry:
    """Single logged boot/reset event with dual host timestamps."""

    index: int
    reason: str
    host_monotonic_s: float
    host_utc_iso: str
    device_timestamp_us: Optional[int]
    build_id: Optional[str]
    chip_id: Optional[str]
    boot_latency_ms: Optional[float]
    provenance: str
    raw_message: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class ResetJournal:
    """Persistent append-only journal of device boot/reset events."""

    def __init__(self, path: Optional[Union[str, Path]] = None) -> None:
        self.path = Path(path) if path is not None else None
        self.entries: List[ResetJournalEntry] = []

    def record(
        self,
        event: ResetEvent,
        provenance: Provenance,
        host_monotonic_s: Optional[float] = None,
        host_utc_iso: Optional[str] = None,
    ) -> ResetJournalEntry:
        entry = ResetJournalEntry(
            index=len(self.entries) + 1,
            reason=event.reason,
            host_monotonic_s=(
                host_monotonic_s
                if host_monotonic_s is not None
                else (event.host_monotonic_s if event.host_monotonic_s is not None else time.monotonic())
            ),
            host_utc_iso=host_utc_iso or _utc_now_iso(),
            device_timestamp_us=event.device_timestamp_us,
            build_id=event.build_id,
            chip_id=event.chip_id,
            boot_latency_ms=event.boot_latency_ms,
            provenance=provenance.value,
            raw_message=event.raw_message,
        )
        self.entries.append(entry)
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry.to_dict(), sort_keys=True) + "\n")
        return entry

    def summary(self) -> Dict[str, Any]:
        reason_counts: Dict[str, int] = {}
        build_ids = set()
        chip_ids = set()
        latencies: List[float] = []
        for entry in self.entries:
            reason_counts[entry.reason] = reason_counts.get(entry.reason, 0) + 1
            if entry.build_id is not None:
                build_ids.add(entry.build_id)
            if entry.chip_id is not None:
                chip_ids.add(entry.chip_id)
            if entry.boot_latency_ms is not None:
                latencies.append(entry.boot_latency_ms)
        return {
            "total_events": len(self.entries),
            "reason_counts": reason_counts,
            "cold_boot_count": reason_counts.get("cold_boot", 0),
            "unexpected_reset_count": (
                reason_counts.get("wdt_reset", 0)
                + reason_counts.get("brownout", 0)
                + reason_counts.get("unknown", 0)
            ),
            "build_ids": sorted(build_ids),
            "chip_ids": sorted(chip_ids),
            "build_id_consistent": len(build_ids) <= 1,
            "chip_id_consistent": len(chip_ids) <= 1,
            "max_boot_latency_ms": max(latencies) if latencies else None,
            "mean_boot_latency_ms": (sum(latencies) / len(latencies)) if latencies else None,
        }


class UartLogger:
    """Captures raw UART bytes, parsed JSONL events, and Reset Journal."""

    def __init__(
        self,
        transport: UartTransport,
        out_dir: Optional[Union[str, Path]] = None,
        parser: Optional[StreamParser] = None,
        provenance: Optional[Provenance] = None,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.transport = transport
        self.out_dir = (
            Path(out_dir)
            if out_dir is not None
            else Path(tempfile.gettempdir()) / "healthcare_host_logs"
        )
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.parser = parser or StreamParser(mode="auto")
        self.provenance = provenance or transport.provenance
        self.clock_fn = clock_fn

        self.raw_path = self.out_dir / "raw_capture.bin"
        self.events_path = self.out_dir / "events.jsonl"
        self.reset_journal_path = self.out_dir / "reset_journal.jsonl"
        self.summary_path = self.out_dir / "session_summary.json"
        self.reset_journal = ResetJournal(self.reset_journal_path)
        self.events: List[ParsedEvent] = []
        self._total_bytes = 0

    def _write_event(self, event: ParsedEvent, utc_iso: str) -> None:
        self.events.append(event)
        record = event.to_dict()
        record["host_utc_iso"] = utc_iso
        record["provenance"] = self.provenance.value
        with self.events_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")
        if event.reset_event is not None:
            self.reset_journal.record(
                event.reset_event,
                provenance=self.provenance,
                host_monotonic_s=event.host_monotonic_s,
                host_utc_iso=utc_iso,
            )

    def run(
        self,
        duration_s: Optional[float] = None,
        max_bytes: Optional[int] = None,
        max_events: Optional[int] = None,
        read_size: int = 4096,
        poll_timeout_s: float = 0.1,
        stop_on_eof: bool = True,
    ) -> Dict[str, Any]:
        """Run capture loop and persist raw, JSONL events, reset journal, and summary."""
        start_mono = self.clock_fn()
        start_utc = _utc_now_iso()
        # Start fresh session files in out_dir.
        self.raw_path.write_bytes(b"")
        self.events_path.write_text("", encoding="utf-8")
        self.reset_journal_path.write_text("", encoding="utf-8")
        self.reset_journal.entries.clear()
        self.events.clear()
        self._total_bytes = 0

        with self.transport:
            while True:
                now_mono = self.clock_fn()
                if duration_s is not None and (now_mono - start_mono) >= duration_s:
                    break
                if max_bytes is not None and self._total_bytes >= max_bytes:
                    break
                if max_events is not None and len(self.events) >= max_events:
                    break

                remaining = read_size
                if max_bytes is not None:
                    remaining = min(remaining, max_bytes - self._total_bytes)

                chunk = self.transport.read(max_bytes=remaining, timeout_s=poll_timeout_s)
                rx_mono = self.clock_fn()
                rx_utc = _utc_now_iso()
                if chunk:
                    with self.raw_path.open("ab") as raw_fh:
                        raw_fh.write(chunk)
                    self._total_bytes += len(chunk)
                    for event in self.parser.feed(chunk, host_monotonic_s=rx_mono):
                        self._write_event(event, rx_utc)
                else:
                    timeout_ev = self.parser.check_timeout(rx_mono)
                    if timeout_ev is not None:
                        self._write_event(timeout_ev, rx_utc)
                    if stop_on_eof and self.transport.eof():
                        break

        end_mono = self.clock_fn()
        end_utc = _utc_now_iso()
        summary: Dict[str, Any] = {
            "transport": self.transport.name,
            "provenance": self.provenance.value,
            "start_utc": start_utc,
            "end_utc": end_utc,
            "elapsed_s": round(end_mono - start_mono, 6),
            "total_bytes": self._total_bytes,
            "total_events": len(self.events),
            "parser_stats": self.parser.stats().to_dict(),
            "reset_journal": self.reset_journal.summary(),
            "files": {
                "raw_capture": str(self.raw_path),
                "events_jsonl": str(self.events_path),
                "reset_journal_jsonl": str(self.reset_journal_path),
                "session_summary_json": str(self.summary_path),
            },
        }
        self.summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return summary


def replay_file(
    input_path: Union[str, Path],
    out_dir: Union[str, Path],
    mode: str = "auto",
    chunk_size: int = 256,
    provenance: Provenance = Provenance.SIMULATION,
) -> Dict[str, Any]:
    """Convenience helper to replay a raw binary capture into structured logs."""
    transport = FileReplayTransport(input_path, chunk_size=chunk_size, provenance=provenance)
    logger = UartLogger(
        transport=transport,
        out_dir=out_dir,
        parser=StreamParser(mode=mode),
        provenance=provenance,
    )
    return logger.run(stop_on_eof=True)
