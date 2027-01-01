"""Streaming UART protocol parser for binary framed, telemetry.v1, and text logs.

Supports:
1. Binary framed packets:
   SOF(2B: 0xAA 0x55) | version(1B) | msg_type(1B) | seq_num(2B LE) |
   timestamp_us(8B LE) | payload_len(2B LE) | payload(N B) | crc16(2B LE)
   CRC-16/CCITT-FALSE computed over bytes [2 .. 16+N-1] (version through payload).
2. Existing AE350 `healthcare.telemetry.v1` 133-byte XOR-checksummed frames:
   Prefix(4B: 0xC3 0x3C 0x01 0x80) | payload(128B LE) | xor_checksum(1B)
3. Structured text UART logs:
   Optional `[TS]` prefix (`[12345]`, `[12.34ms]`, `[1.234s]`), key=value telemetry,
   and AE350 boot/reset banners.
"""

from __future__ import annotations

import re
import struct
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple


BINARY_SOF = b"\xAA\x55"
BINARY_HEADER_STRUCT = struct.Struct("<2sBBHQH")  # 16 bytes
BINARY_CRC_STRUCT = struct.Struct("<H")  # 2 bytes
BINARY_MIN_FRAME_BYTES = BINARY_HEADER_STRUCT.size + BINARY_CRC_STRUCT.size  # 18 bytes
BINARY_DEFAULT_VERSION = 1

TELEMETRY_V1_PREFIX = b"\xC3\x3C\x01\x80"
TELEMETRY_V1_PAYLOAD_BYTES = 128
TELEMETRY_V1_FRAME_BYTES = 133

_KV_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_.\[\],-]*)=([^\s]+)")
_TS_PREFIX_RE = re.compile(r"^\[\s*(\d+(?:\.\d+)?)\s*(us|ms|s)?\s*\]\s*(.*)$")
_AE350_READY_RE = re.compile(r"AE350\s+HealthCare\s+SoC\s+(\S+)\s+ready", re.IGNORECASE)
_RESET_BANNER_RE = re.compile(
    r"\b(?:BOOT|RESET|REBOOT|WDT_RESET|BROWNOUT|COLD_BOOT|SOFT_RESET)\b", re.IGNORECASE
)


class Provenance(str, Enum):
    """Hard evidence provenance tag; never mislabel mock/simulation as physical."""

    MOCK = "MOCK"
    SIMULATION = "SIMULATION"
    BOARD_CAPTURE = "BOARD_CAPTURE"
    PHYSICAL_MEASUREMENT = "PHYSICAL_MEASUREMENT"


class MsgType(int, Enum):
    """Binary framed packet message types."""

    BOOT_BANNER = 0x01
    RESET_EVENT = 0x02
    TELEMETRY = 0x10
    SENSOR_EEG = 0x20
    SENSOR_ECG = 0x21
    SENSOR_EMG = 0x22
    SENSOR_VITALS = 0x23
    HEARTBEAT = 0x30
    FAULT = 0x40
    LOOPBACK = 0x50
    RAW_TEXT = 0x60


SENSOR_MSG_TO_CHANNEL: Dict[int, str] = {
    MsgType.SENSOR_EEG.value: "EEG",
    MsgType.SENSOR_ECG.value: "ECG",
    MsgType.SENSOR_EMG.value: "EMG",
    MsgType.SENSOR_VITALS.value: "VITALS",
}


def crc16_ccitt_false(data: bytes, init: int = 0xFFFF) -> int:
    """Compute CRC-16/CCITT-FALSE (poly=0x1021, init=0xFFFF, xorout=0x0000)."""
    crc = init & 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def xor_checksum(data: bytes) -> int:
    """Compute byte-wise XOR checksum used by `healthcare.telemetry.v1`."""
    xsum = 0
    for byte in data:
        xsum ^= byte
    return xsum & 0xFF


def encode_binary_frame(
    msg_type: int,
    seq_num: int,
    timestamp_us: int,
    payload: bytes = b"",
    version: int = BINARY_DEFAULT_VERSION,
) -> bytes:
    """Encode a binary framed packet with CRC-16/CCITT-FALSE trailer."""
    header = BINARY_HEADER_STRUCT.pack(
        BINARY_SOF,
        version & 0xFF,
        int(msg_type) & 0xFF,
        seq_num & 0xFFFF,
        timestamp_us & 0xFFFFFFFFFFFFFFFF,
        len(payload) & 0xFFFF,
    )
    body = header[2:] + payload
    crc = crc16_ccitt_false(body)
    return header + payload + BINARY_CRC_STRUCT.pack(crc)


def encode_telemetry_v1_frame(
    seq_num: int,
    timestamp_ms: int = 0,
    cycle_tick: int = 0,
    health_state: int = 0,
    payload_overrides: Optional[Dict[int, int]] = None,
) -> bytes:
    """Encode a 133-byte `healthcare.telemetry.v1` XOR-checksummed frame."""
    payload = bytearray(TELEMETRY_V1_PAYLOAD_BYTES)
    struct.pack_into("<I", payload, 0, seq_num & 0xFFFFFFFF)
    struct.pack_into("<I", payload, 4, timestamp_ms & 0xFFFFFFFF)
    struct.pack_into("<Q", payload, 8, cycle_tick & 0xFFFFFFFFFFFFFFFF)
    payload[16] = health_state & 0x0F
    if payload_overrides:
        for offset, val in payload_overrides.items():
            if 0 <= offset < TELEMETRY_V1_PAYLOAD_BYTES:
                payload[offset] = val & 0xFF
    frame_body = TELEMETRY_V1_PREFIX + bytes(payload)
    return frame_body + bytes([xor_checksum(frame_body)])


def encode_text_event(
    fields: Dict[str, Any],
    timestamp_us: Optional[int] = None,
    tag: str = "",
) -> bytes:
    """Encode a structured text UART line terminated with CRLF."""
    parts: List[str] = []
    if tag:
        parts.append(tag)
    for key, val in fields.items():
        parts.append(f"{key}={val}")
    body = " ".join(parts)
    if timestamp_us is not None:
        return f"[{timestamp_us}] {body}\r\n".encode("ascii")
    return f"{body}\r\n".encode("ascii")


def _parse_scalar(raw: str) -> Any:
    text = raw.strip().rstrip(",;")
    if text.startswith(("0x", "0X")):
        try:
            return int(text, 16)
        except ValueError:
            return text
    try:
        return int(text, 10)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        pass
    return text


def _normalize_reset_reason(raw: str) -> str:
    lowered = raw.strip().lower()
    if any(tok in lowered for tok in ("cold", "por", "power_on", "poweron")):
        return "cold_boot"
    if any(tok in lowered for tok in ("wdt", "watchdog")):
        return "wdt_reset"
    if any(tok in lowered for tok in ("brown", "bor", "uvlo")):
        return "brownout"
    if any(tok in lowered for tok in ("soft", "sw_reset", "cmd")):
        return "soft_reset"
    return "unknown"


def _is_printable_ascii_line(raw: bytes) -> bool:
    if not raw:
        return False
    printable = sum(1 for b in raw if (0x20 <= b <= 0x7E) or b in (0x09, 0x0D, 0x0A))
    return (printable / len(raw)) >= 0.90


@dataclass
class ResetEvent:
    """Structured boot or reset banner extracted from a UART stream."""

    reason: str
    device_timestamp_us: Optional[int] = None
    build_id: Optional[str] = None
    chip_id: Optional[str] = None
    boot_latency_ms: Optional[float] = None
    raw_message: str = ""
    host_monotonic_s: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ParsedEvent:
    """Single parsed packet, text telemetry line, error, or link-state event."""

    event_type: str  # frame|telemetry_v1|text|boot|reset|crc_error|disconnect_timeout|reconnected
    protocol: str  # binary|telemetry_v1|text|link
    msg_type: Optional[int] = None
    seq_num: Optional[int] = None
    timestamp_us: Optional[int] = None
    version: Optional[int] = None
    payload: bytes = b""
    fields: Dict[str, Any] = field(default_factory=dict)
    raw_text: str = ""
    crc_valid: Optional[bool] = None
    crc_expected: Optional[int] = None
    crc_actual: Optional[int] = None
    seq_gap: int = 0
    is_duplicate: bool = False
    is_out_of_order: bool = False
    host_monotonic_s: Optional[float] = None
    reset_event: Optional[ResetEvent] = None

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "event_type": self.event_type,
            "protocol": self.protocol,
            "msg_type": self.msg_type,
            "seq_num": self.seq_num,
            "timestamp_us": self.timestamp_us,
            "version": self.version,
            "payload_hex": self.payload.hex() if self.payload else "",
            "payload_len": len(self.payload),
            "fields": dict(self.fields),
            "raw_text": self.raw_text,
            "crc_valid": self.crc_valid,
            "crc_expected": self.crc_expected,
            "crc_actual": self.crc_actual,
            "seq_gap": self.seq_gap,
            "is_duplicate": self.is_duplicate,
            "is_out_of_order": self.is_out_of_order,
            "host_monotonic_s": self.host_monotonic_s,
        }
        if self.reset_event is not None:
            out["reset_event"] = self.reset_event.to_dict()
        return out


@dataclass
class ParserStats:
    """Cumulative parser health and recovery counters."""

    bytes_received: int = 0
    frames_ok: int = 0
    telemetry_v1_ok: int = 0
    text_lines_ok: int = 0
    crc_errors: int = 0
    length_errors: int = 0
    packet_loss_count: int = 0
    gap_events: int = 0
    max_burst_loss: int = 0
    duplicate_count: int = 0
    out_of_order_count: int = 0
    garbage_bytes_discarded: int = 0
    resync_count: int = 0
    reset_event_count: int = 0
    disconnect_count: int = 0
    reconnect_count: int = 0
    recovery_count: int = 0
    buffered_bytes: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class _SeqState:
    last_seq: Optional[int] = None
    modulus: int = 65536


class StreamParser:
    """Incremental byte-by-byte / chunked UART stream parser with auto resync."""

    def __init__(
        self,
        mode: str = "auto",
        seq_modulus: int = 65536,
        max_payload_len: int = 4096,
        disconnect_timeout_s: float = 5.0,
        text_max_line_len: int = 1024,
        emit_errors: bool = True,
    ) -> None:
        if mode not in ("auto", "binary", "text", "telemetry_v1"):
            raise ValueError(f"Unsupported parser mode: {mode!r}")
        self.mode = mode
        self.seq_modulus = seq_modulus
        self.max_payload_len = max_payload_len
        self.disconnect_timeout_s = disconnect_timeout_s
        self.text_max_line_len = text_max_line_len
        self.emit_errors = emit_errors

        self._buf = bytearray()
        self._in_garbage = False
        self._needs_recovery = False
        self._disconnected = False
        self._last_rx_monotonic_s: Optional[float] = None
        self._seq_binary = _SeqState(modulus=seq_modulus)
        self._seq_v1 = _SeqState(modulus=2**32)
        self._stats = ParserStats()

    def stats(self) -> ParserStats:
        self._stats.buffered_bytes = len(self._buf)
        return ParserStats(**asdict(self._stats))

    def reset_sequence(self) -> None:
        """Reset sequence tracking (e.g., after an expected device reset)."""
        self._seq_binary = _SeqState(modulus=self.seq_modulus)
        self._seq_v1 = _SeqState(modulus=2**32)

    def reset_stats(self) -> None:
        self._stats = ParserStats()
        self._in_garbage = False
        self._needs_recovery = False
        self._disconnected = False
        self._last_rx_monotonic_s = None
        self.reset_sequence()
        self._buf.clear()

    def check_timeout(self, host_monotonic_s: float) -> Optional[ParsedEvent]:
        """Emit a disconnect timeout event when silence exceeds disconnect_timeout_s."""
        if self._last_rx_monotonic_s is None or self._disconnected:
            return None
        elapsed = host_monotonic_s - self._last_rx_monotonic_s
        if elapsed > self.disconnect_timeout_s:
            self._disconnected = True
            self._needs_recovery = True
            self._stats.disconnect_count += 1
            return ParsedEvent(
                event_type="disconnect_timeout",
                protocol="link",
                fields={"silence_s": round(elapsed, 6), "timeout_s": self.disconnect_timeout_s},
                host_monotonic_s=host_monotonic_s,
            )
        return None

    def _note_garbage_byte(self) -> None:
        self._stats.garbage_bytes_discarded += 1
        if not self._in_garbage:
            self._in_garbage = True
            self._stats.resync_count += 1
            self._needs_recovery = True

    def _note_valid_rx(self, host_monotonic_s: Optional[float], events: List[ParsedEvent]) -> None:
        self._in_garbage = False
        if self._disconnected:
            self._disconnected = False
            self._stats.reconnect_count += 1
            events.append(
                ParsedEvent(
                    event_type="reconnected",
                    protocol="link",
                    fields={"state": "recovered"},
                    host_monotonic_s=host_monotonic_s,
                )
            )
        if self._needs_recovery:
            self._stats.recovery_count += 1
            self._needs_recovery = False
        if host_monotonic_s is not None:
            self._last_rx_monotonic_s = host_monotonic_s

    def _track_sequence(
        self, state: _SeqState, seq_num: int
    ) -> Tuple[int, bool, bool]:
        """Return (seq_gap, is_duplicate, is_out_of_order)."""
        mod = state.modulus
        seq = seq_num % mod
        if state.last_seq is None:
            state.last_seq = seq
            return (0, False, False)

        expected = (state.last_seq + 1) % mod
        delta = (seq - expected) % mod
        if delta == 0:
            state.last_seq = seq
            return (0, False, False)
        if seq == state.last_seq:
            self._stats.duplicate_count += 1
            return (0, True, False)
        half = mod // 2
        if delta < half:
            self._stats.packet_loss_count += delta
            self._stats.gap_events += 1
            if delta > self._stats.max_burst_loss:
                self._stats.max_burst_loss = delta
            state.last_seq = seq
            return (delta, False, False)
        self._stats.out_of_order_count += 1
        return (0, False, True)

    def _decode_binary_payload(self, msg_type: int, payload: bytes) -> Tuple[Dict[str, Any], Optional[ResetEvent]]:
        fields: Dict[str, Any] = {}
        reset_ev: Optional[ResetEvent] = None
        if msg_type in SENSOR_MSG_TO_CHANNEL:
            fields["channel"] = SENSOR_MSG_TO_CHANNEL[msg_type]
            if msg_type in (MsgType.SENSOR_EEG.value, MsgType.SENSOR_ECG.value, MsgType.SENSOR_EMG.value):
                if len(payload) >= 5:
                    sample_val, flags = struct.unpack_from("<iB", payload, 0)
                    fields["sample"] = sample_val
                    fields["flags"] = flags
                    fields["clip"] = bool(flags & 0x01)
                    fields["lead_off"] = bool(flags & 0x02)
                elif len(payload) >= 4:
                    (sample_val,) = struct.unpack_from("<i", payload, 0)
                    fields["sample"] = sample_val
            elif msg_type == MsgType.SENSOR_VITALS.value and len(payload) >= 4:
                spo2, temp_x10 = struct.unpack_from("<HH", payload, 0)
                fields["spo2"] = spo2
                fields["temp_c"] = temp_x10 / 10.0
                if len(payload) >= 5:
                    flags = payload[4]
                    fields["flags"] = flags
                    fields["clip"] = bool(flags & 0x01)
                    fields["lead_off"] = bool(flags & 0x02)
        elif msg_type in (MsgType.BOOT_BANNER.value, MsgType.RESET_EVENT.value, MsgType.RAW_TEXT.value):
            text = payload.decode("utf-8", errors="replace").strip()
            fields["message"] = text
            fields.update(self._extract_kv(text))
            if msg_type in (MsgType.BOOT_BANNER.value, MsgType.RESET_EVENT.value):
                reason = _normalize_reset_reason(
                    str(fields.get("reason", fields.get("cause", text)))
                )
                reset_ev = ResetEvent(
                    reason=reason,
                    build_id=str(fields["BUILD"]) if "BUILD" in fields else (
                        str(fields["build_id"]) if "build_id" in fields else None
                    ),
                    chip_id=str(fields["CHIP"]) if "CHIP" in fields else (
                        str(fields["chip_id"]) if "chip_id" in fields else None
                    ),
                    boot_latency_ms=(
                        float(fields["boot_latency_ms"])
                        if "boot_latency_ms" in fields and isinstance(fields["boot_latency_ms"], (int, float))
                        else None
                    ),
                    raw_message=text,
                )
        elif msg_type == MsgType.LOOPBACK.value:
            fields["echo_len"] = len(payload)
        return fields, reset_ev

    def _try_parse_binary(
        self, host_monotonic_s: Optional[float], events: List[ParsedEvent]
    ) -> bool:
        """Attempt binary frame parse at offset 0. Returns True if more data needed (wait)."""
        if len(self._buf) < BINARY_MIN_FRAME_BYTES:
            return True
        sof, version, msg_type, seq_num, timestamp_us, payload_len = BINARY_HEADER_STRUCT.unpack_from(
            self._buf, 0
        )
        assert sof == BINARY_SOF
        if payload_len > self.max_payload_len:
            self._stats.length_errors += 1
            self._needs_recovery = True
            if self.emit_errors:
                events.append(
                    ParsedEvent(
                        event_type="crc_error",
                        protocol="binary",
                        msg_type=msg_type,
                        seq_num=seq_num,
                        timestamp_us=timestamp_us,
                        version=version,
                        crc_valid=False,
                        fields={"error": "payload_len_exceeded", "payload_len": payload_len},
                        host_monotonic_s=host_monotonic_s,
                    )
                )
            del self._buf[0]
            return False

        frame_len = BINARY_HEADER_STRUCT.size + payload_len + BINARY_CRC_STRUCT.size
        if len(self._buf) < frame_len:
            return True

        frame = bytes(self._buf[:frame_len])
        body = frame[2 : frame_len - 2]
        (crc_actual,) = BINARY_CRC_STRUCT.unpack_from(frame, frame_len - 2)
        crc_expected = crc16_ccitt_false(body)
        if crc_actual != crc_expected:
            self._stats.crc_errors += 1
            self._needs_recovery = True
            if self.emit_errors:
                events.append(
                    ParsedEvent(
                        event_type="crc_error",
                        protocol="binary",
                        msg_type=msg_type,
                        seq_num=seq_num,
                        timestamp_us=timestamp_us,
                        version=version,
                        crc_valid=False,
                        crc_expected=crc_expected,
                        crc_actual=crc_actual,
                        fields={"error": "crc16_mismatch"},
                        host_monotonic_s=host_monotonic_s,
                    )
                )
            # Advance by 1 byte so an embedded valid SOF immediately after is never skipped.
            del self._buf[0]
            return False

        del self._buf[:frame_len]
        payload = frame[BINARY_HEADER_STRUCT.size : frame_len - 2]
        self._note_valid_rx(host_monotonic_s, events)
        gap, is_dup, is_ooo = self._track_sequence(self._seq_binary, seq_num)
        fields, reset_ev = self._decode_binary_payload(msg_type, payload)
        event_type = "frame"
        if reset_ev is not None:
            reset_ev.device_timestamp_us = timestamp_us
            reset_ev.host_monotonic_s = host_monotonic_s
            self._stats.reset_event_count += 1
            event_type = "reset" if msg_type == MsgType.RESET_EVENT.value else "boot"
            # Allow the device to restart its sequence counter cleanly after a reset/boot event.
            self._seq_binary.last_seq = None
        self._stats.frames_ok += 1
        events.append(
            ParsedEvent(
                event_type=event_type,
                protocol="binary",
                msg_type=msg_type,
                seq_num=seq_num,
                timestamp_us=timestamp_us,
                version=version,
                payload=payload,
                fields=fields,
                crc_valid=True,
                crc_expected=crc_expected,
                crc_actual=crc_actual,
                seq_gap=gap,
                is_duplicate=is_dup,
                is_out_of_order=is_ooo,
                host_monotonic_s=host_monotonic_s,
                reset_event=reset_ev,
            )
        )
        return False

    def _try_parse_telemetry_v1(
        self, host_monotonic_s: Optional[float], events: List[ParsedEvent]
    ) -> bool:
        """Attempt 133-byte XOR frame parse at offset 0. Returns True if more data needed."""
        if len(self._buf) < TELEMETRY_V1_FRAME_BYTES:
            return True
        frame = bytes(self._buf[:TELEMETRY_V1_FRAME_BYTES])
        xsum = xor_checksum(frame)
        if xsum != 0:
            self._stats.crc_errors += 1
            self._needs_recovery = True
            if self.emit_errors:
                events.append(
                    ParsedEvent(
                        event_type="crc_error",
                        protocol="telemetry_v1",
                        crc_valid=False,
                        crc_expected=xor_checksum(frame[:-1]),
                        crc_actual=frame[-1],
                        fields={"error": "xor_mismatch"},
                        host_monotonic_s=host_monotonic_s,
                    )
                )
            del self._buf[0]
            return False

        del self._buf[:TELEMETRY_V1_FRAME_BYTES]
        payload = frame[4:132]
        seq_num, timestamp_ms, cycle_tick = struct.unpack_from("<IIQ", payload, 0)
        health_state = payload[16] & 0x0F
        source_valid = payload[17] & 0x1F
        source_stale = payload[18] & 0x1F
        source_error = payload[19] & 0x1F
        final_class = payload[124] & 0x03
        fault_mask = payload[127] & 0x7F

        self._note_valid_rx(host_monotonic_s, events)
        gap, is_dup, is_ooo = self._track_sequence(self._seq_v1, seq_num)
        self._stats.telemetry_v1_ok += 1
        events.append(
            ParsedEvent(
                event_type="telemetry_v1",
                protocol="telemetry_v1",
                seq_num=seq_num,
                timestamp_us=timestamp_ms * 1000,
                version=1,
                payload=payload,
                fields={
                    "telemetry_sequence": seq_num,
                    "timestamp_ms": timestamp_ms,
                    "cycle_tick": cycle_tick,
                    "health_state": health_state,
                    "source_valid": source_valid,
                    "source_stale": source_stale,
                    "source_error": source_error,
                    "final_class": final_class,
                    "fault_mask": fault_mask,
                },
                crc_valid=True,
                crc_expected=frame[-1],
                crc_actual=frame[-1],
                seq_gap=gap,
                is_duplicate=is_dup,
                is_out_of_order=is_ooo,
                host_monotonic_s=host_monotonic_s,
            )
        )
        return False

    @staticmethod
    def _extract_kv(text: str) -> Dict[str, Any]:
        fields: Dict[str, Any] = {}
        for match in _KV_RE.finditer(text):
            fields[match.group(1)] = _parse_scalar(match.group(2))
        return fields

    def _parse_text_line(
        self, raw_line: bytes, host_monotonic_s: Optional[float], events: List[ParsedEvent]
    ) -> None:
        text = raw_line.decode("utf-8", errors="replace").strip()
        if not text:
            return
        timestamp_us: Optional[int] = None
        body = text
        ts_match = _TS_PREFIX_RE.match(text)
        if ts_match:
            val = float(ts_match.group(1))
            unit = (ts_match.group(2) or "us").lower()
            if unit == "s":
                timestamp_us = int(round(val * 1_000_000))
            elif unit == "ms":
                timestamp_us = int(round(val * 1_000))
            else:
                timestamp_us = int(round(val))
            body = ts_match.group(3)

        fields = self._extract_kv(body)
        seq_num: Optional[int] = None
        for seq_key in ("SEQ", "seq", "seq_num"):
            if seq_key in fields and isinstance(fields[seq_key], int):
                seq_num = fields[seq_key]
                break

        self._note_valid_rx(host_monotonic_s, events)
        self._stats.text_lines_ok += 1

        reset_ev: Optional[ResetEvent] = None
        event_type = "text"
        ready_match = _AE350_READY_RE.search(body)
        if ready_match or _RESET_BANNER_RE.search(body):
            raw_reason = str(fields.get("reason", fields.get("cause", body)))
            reason = "cold_boot" if ready_match and "reason" not in fields and "cause" not in fields else _normalize_reset_reason(raw_reason)
            build_id: Optional[str] = None
            if ready_match:
                build_id = ready_match.group(1)
            for key in ("BUILD", "build_id", "build"):
                if key in fields:
                    build_id = hex(fields[key]) if isinstance(fields[key], int) else str(fields[key])
                    break
            chip_id: Optional[str] = None
            for key in ("CHIP", "chip_id", "chip"):
                if key in fields:
                    chip_id = hex(fields[key]) if isinstance(fields[key], int) else str(fields[key])
                    break
            boot_lat: Optional[float] = None
            for key in ("boot_latency_ms", "boot_ms", "latency_ms"):
                if key in fields and isinstance(fields[key], (int, float)):
                    boot_lat = float(fields[key])
                    break
            reset_ev = ResetEvent(
                reason=reason,
                device_timestamp_us=timestamp_us,
                build_id=build_id,
                chip_id=chip_id,
                boot_latency_ms=boot_lat,
                raw_message=text,
                host_monotonic_s=host_monotonic_s,
            )
            self._stats.reset_event_count += 1
            event_type = "boot" if reason == "cold_boot" else "reset"

        events.append(
            ParsedEvent(
                event_type=event_type,
                protocol="text",
                seq_num=seq_num,
                timestamp_us=timestamp_us,
                fields=fields,
                raw_text=text,
                crc_valid=None,
                host_monotonic_s=host_monotonic_s,
                reset_event=reset_ev,
            )
        )

    def _is_partial_prefix(self) -> bool:
        """True if current buffer could be the start of a binary/telemetry SOF."""
        b = bytes(self._buf)
        if not b:
            return False
        if self.mode in ("auto", "binary") and len(b) < len(BINARY_SOF):
            if BINARY_SOF.startswith(b):
                return True
        if self.mode in ("auto", "telemetry_v1") and len(b) < len(TELEMETRY_V1_PREFIX):
            if TELEMETRY_V1_PREFIX.startswith(b):
                return True
        return False

    def feed(
        self, chunk: bytes, host_monotonic_s: Optional[float] = None
    ) -> List[ParsedEvent]:
        """Feed arbitrary bytes into the parser and return newly decoded events."""
        if not chunk:
            return []
        self._stats.bytes_received += len(chunk)
        self._buf.extend(chunk)
        events: List[ParsedEvent] = []

        while self._buf:
            if self.mode in ("auto", "binary") and self._buf.startswith(BINARY_SOF):
                if self._try_parse_binary(host_monotonic_s, events):
                    break
                continue

            if self.mode in ("auto", "telemetry_v1") and self._buf.startswith(TELEMETRY_V1_PREFIX):
                if self._try_parse_telemetry_v1(host_monotonic_s, events):
                    break
                continue

            if self.mode == "binary":
                sof_idx = self._buf.find(BINARY_SOF, 1)
                if sof_idx > 0:
                    for _ in range(sof_idx):
                        self._note_garbage_byte()
                    del self._buf[:sof_idx]
                    continue
                if self._buf[-1] == BINARY_SOF[0]:
                    discard = len(self._buf) - 1
                    for _ in range(discard):
                        self._note_garbage_byte()
                    if discard:
                        del self._buf[:discard]
                    break
                for _ in range(len(self._buf)):
                    self._note_garbage_byte()
                self._buf.clear()
                break

            if self.mode == "telemetry_v1":
                idx = self._buf.find(TELEMETRY_V1_PREFIX, 1)
                if idx > 0:
                    for _ in range(idx):
                        self._note_garbage_byte()
                    del self._buf[:idx]
                    continue
                # Retain up to 3 trailing bytes if they match a prefix of TELEMETRY_V1_PREFIX.
                keep = 0
                for k in range(min(len(TELEMETRY_V1_PREFIX) - 1, len(self._buf)), 0, -1):
                    if bytes(self._buf[-k:]) == TELEMETRY_V1_PREFIX[:k]:
                        keep = k
                        break
                discard = len(self._buf) - keep
                for _ in range(discard):
                    self._note_garbage_byte()
                if discard:
                    del self._buf[:discard]
                break

            if self.mode == "text":
                nl_idx = self._buf.find(b"\n")
                if nl_idx >= 0:
                    line = bytes(self._buf[: nl_idx + 1])
                    del self._buf[: nl_idx + 1]
                    if _is_printable_ascii_line(line):
                        self._parse_text_line(line, host_monotonic_s, events)
                    else:
                        for _ in range(len(line)):
                            self._note_garbage_byte()
                    continue
                if len(self._buf) >= self.text_max_line_len:
                    line = bytes(self._buf)
                    self._buf.clear()
                    self._parse_text_line(line, host_monotonic_s, events)
                break

            # auto mode (neither BINARY_SOF nor TELEMETRY_V1_PREFIX at offset 0)
            if self._is_partial_prefix():
                break

            first = self._buf[0]
            if not ((0x20 <= first <= 0x7E) or first in (0x09, 0x0D, 0x0A)):
                self._note_garbage_byte()
                del self._buf[0]
                continue

            nl_idx = self._buf.find(b"\n")
            bin_idx = self._buf.find(BINARY_SOF)
            v1_idx = self._buf.find(TELEMETRY_V1_PREFIX)
            sof_candidates = [i for i in (bin_idx, v1_idx) if i >= 0]
            next_sof = min(sof_candidates) if sof_candidates else -1

            if nl_idx >= 0 and (next_sof < 0 or nl_idx < next_sof):
                line = bytes(self._buf[: nl_idx + 1])
                del self._buf[: nl_idx + 1]
                if _is_printable_ascii_line(line):
                    self._parse_text_line(line, host_monotonic_s, events)
                else:
                    for _ in range(len(line)):
                        self._note_garbage_byte()
                continue

            if next_sof > 0:
                for _ in range(next_sof):
                    self._note_garbage_byte()
                del self._buf[:next_sof]
                continue

            if len(self._buf) >= self.text_max_line_len:
                line = bytes(self._buf)
                self._buf.clear()
                if _is_printable_ascii_line(line):
                    self._parse_text_line(line, host_monotonic_s, events)
                else:
                    for _ in range(len(line)):
                        self._note_garbage_byte()
                continue
            break

        return events
