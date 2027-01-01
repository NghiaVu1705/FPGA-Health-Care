"""Host-side UART capture, protocol parsing, and H01-H08 acceptance tooling.

Strictly stdlib-first. Enforces explicit evidence provenance tags:
MOCK, SIMULATION, BOARD_CAPTURE, PHYSICAL_MEASUREMENT.
"""

from .protocol_parser import (
    BINARY_SOF,
    TELEMETRY_V1_FRAME_BYTES,
    TELEMETRY_V1_PREFIX,
    MsgType,
    ParsedEvent,
    ParserStats,
    Provenance,
    ResetEvent,
    StreamParser,
    crc16_ccitt_false,
    encode_binary_frame,
    encode_telemetry_v1_frame,
    encode_text_event,
    xor_checksum,
)
from .uart_logger import (
    FileReplayTransport,
    MemoryTransport,
    PipeTransport,
    ResetJournal,
    ResetJournalEntry,
    SerialTransport,
    UartLogger,
    UartTransport,
    replay_file,
)
from .h01_h08_runner import (
    EvidenceRecord,
    GateResult,
    GateStatus,
    H01H08Report,
    H01H08Runner,
    verify_manifest,
)

__all__ = [
    "BINARY_SOF",
    "TELEMETRY_V1_FRAME_BYTES",
    "TELEMETRY_V1_PREFIX",
    "EvidenceRecord",
    "FileReplayTransport",
    "GateResult",
    "GateStatus",
    "H01H08Report",
    "H01H08Runner",
    "MemoryTransport",
    "MsgType",
    "ParsedEvent",
    "ParserStats",
    "PipeTransport",
    "Provenance",
    "ResetEvent",
    "ResetJournal",
    "ResetJournalEntry",
    "SerialTransport",
    "StreamParser",
    "UartLogger",
    "UartTransport",
    "crc16_ccitt_false",
    "encode_binary_frame",
    "encode_telemetry_v1_frame",
    "encode_text_event",
    "replay_file",
    "verify_manifest",
    "xor_checksum",
]
