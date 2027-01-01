"""High-resolution raw sample ring buffer and binary/JSONL serializers.

Preserves exact signed/unsigned integer ADC codes (12-bit, 16-bit, 18-bit,
24-bit, up to 32-bit) with zero lossy normalization or silent truncation.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from enum import Enum
import json
import struct
from typing import Deque, Iterable, List, Tuple

# Binary wire format (little-endian, 28 bytes per record):
#   <magic=b"SM":2s, version=1:u8, chan_id:u8, bit_width:u8,
#    seq:u32, timestamp_us:u64, raw_code:i64, flags:u16, check_meta:u16>
_BIN_STRUCT = struct.Struct("<2sBBBIQqHH")
_BIN_MAGIC = b"SM"
_BIN_VERSION = 1


class Provenance(str, Enum):
    MOCK = "MOCK"
    SIMULATION = "SIMULATION"
    BOARD_CAPTURE = "BOARD_CAPTURE"


@dataclass(frozen=True)
class RecordingHeader:
    """Self-describing metadata header for a raw sample stream."""

    stream_id: str
    provenance: Provenance
    datasheet_ref: str
    modality: str
    sample_rate_hz: float
    resolution_bits: int
    vref_volts: float
    pga_gain: float
    lsb_uv: float
    signed_codes: bool
    calibration_status: str = "RAW_UNCALIBRATED_ADC_CODE"
    notes: str = ""

    def to_dict(self) -> dict:
        return {
            "record_type": "header",
            "stream_id": self.stream_id,
            "provenance": self.provenance.value,
            "datasheet_ref": self.datasheet_ref,
            "modality": self.modality,
            "sample_rate_hz": self.sample_rate_hz,
            "resolution_bits": self.resolution_bits,
            "vref_volts": self.vref_volts,
            "pga_gain": self.pga_gain,
            "lsb_uv": self.lsb_uv,
            "signed_codes": self.signed_codes,
            "calibration_status": self.calibration_status,
            "notes": self.notes,
        }


@dataclass(frozen=True)
class RawSampleRecord:
    """Exact high-resolution raw integer ADC code with seq, timestamp, and flags."""

    seq: int
    timestamp_us: int
    ch_id: int
    raw_code: int
    bit_width: int
    flags: int = 0

    def __post_init__(self) -> None:
        if self.seq < 0 or self.seq > 0xFFFFFFFF:
            raise ValueError(f"seq out of uint32 range: {self.seq}")
        if self.timestamp_us < 0 or self.timestamp_us > 0xFFFFFFFFFFFFFFFF:
            raise ValueError(f"timestamp_us out of uint64 range: {self.timestamp_us}")
        if not (0 <= self.ch_id <= 0xFF):
            raise ValueError(f"ch_id out of uint8 range: {self.ch_id}")
        if not (1 <= self.bit_width <= 32):
            raise ValueError(f"bit_width must be 1..32, got {self.bit_width}")
        if not (-0x80000000 <= self.raw_code <= 0xFFFFFFFF):
            raise ValueError(f"raw_code out of 32-bit container range: {self.raw_code}")
        if not (0 <= self.flags <= 0xFFFF):
            raise ValueError(f"flags out of uint16 range: {self.flags}")

    def to_dict(self) -> dict:
        return {
            "record_type": "sample",
            "seq": self.seq,
            "timestamp_us": self.timestamp_us,
            "ch_id": self.ch_id,
            "raw_code": self.raw_code,
            "bit_width": self.bit_width,
            "flags": self.flags,
        }


class RawSampleRingBuffer:
    """Bounded ring buffer preserving exact integer ADC codes and drop count."""

    def __init__(self, capacity: int) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be > 0")
        self.capacity = capacity
        self._buf: Deque[RawSampleRecord] = deque()
        self.dropped_count: int = 0
        self.total_pushed: int = 0

    def __len__(self) -> int:
        return len(self._buf)

    def push(self, record: RawSampleRecord) -> bool:
        """Append ``record``; evict oldest and increment drop count when full."""
        evicted = False
        if len(self._buf) >= self.capacity:
            self._buf.popleft()
            self.dropped_count += 1
            evicted = True
        self._buf.append(record)
        self.total_pushed += 1
        return not evicted

    def pop(self) -> RawSampleRecord:
        if not self._buf:
            raise IndexError("Ring buffer is empty")
        return self._buf.popleft()

    def drain(self) -> List[RawSampleRecord]:
        items = list(self._buf)
        self._buf.clear()
        return items

    def peek_all(self) -> List[RawSampleRecord]:
        return list(self._buf)


def encode_records_binary(records: Iterable[RawSampleRecord]) -> bytes:
    """Serialize raw sample records losslessly into little-endian binary frames."""
    chunks: List[bytes] = []
    # Note: raw_code packed as signed int64 in <2sBBBQqIH to preserve both
    # full signed 24/32-bit codes AND unsigned 32-bit codes without loss.
    for rec in records:
        packed_meta = ((rec.ch_id & 0xFF) << 8) | (rec.bit_width & 0xFF)
        chunks.append(
            _BIN_STRUCT.pack(
                _BIN_MAGIC,
                _BIN_VERSION,
                rec.ch_id & 0xFF,
                rec.bit_width & 0xFF,
                rec.seq & 0xFFFFFFFF,
                rec.timestamp_us & 0xFFFFFFFFFFFFFFFF,
                rec.raw_code,
                rec.flags & 0xFFFF,
                packed_meta & 0xFFFF,  # check tag
            )
        )
    return b"".join(chunks)


def decode_records_binary(data: bytes) -> List[RawSampleRecord]:
    """Decode binary frames produced by ``encode_records_binary``."""
    size = _BIN_STRUCT.size
    if len(data) % size != 0:
        raise ValueError(f"Binary payload size {len(data)} is not a multiple of {size}")
    records: List[RawSampleRecord] = []
    for offset in range(0, len(data), size):
        magic, ver, ch_id, bit_width, seq, ts_us, raw_code, flags, check_meta = (
            _BIN_STRUCT.unpack_from(data, offset)
        )
        if magic != _BIN_MAGIC:
            raise ValueError(f"Bad record magic at offset {offset}: {magic!r}")
        if ver != _BIN_VERSION:
            raise ValueError(f"Unsupported record version at offset {offset}: {ver}")
        if check_meta != (((ch_id & 0xFF) << 8) | (bit_width & 0xFF)):
            raise ValueError(f"Metadata check mismatch at offset {offset}")
        records.append(
            RawSampleRecord(
                seq=seq,
                timestamp_us=ts_us,
                ch_id=ch_id,
                raw_code=raw_code,
                bit_width=bit_width,
                flags=flags,
            )
        )
    return records


def records_to_jsonl(header: RecordingHeader, records: Iterable[RawSampleRecord]) -> str:
    """Serialize metadata header + raw sample records as newline-delimited JSON."""
    lines = [json.dumps(header.to_dict(), sort_keys=True)]
    for rec in records:
        lines.append(json.dumps(rec.to_dict(), sort_keys=True))
    return "\n".join(lines) + "\n"
