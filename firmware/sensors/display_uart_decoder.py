"""Host-side UART waveform/status frame decoder matching uart_waveform_streamer.v.

Frame layout (7 bytes, 8N1 UART):
    Byte 0: SOF0      = 0xAA
    Byte 1: SOF1      = 0x55
    Byte 2: SEQ       = 8-bit wrapping sequence number
    Byte 3: CH_STATUS = (status_flags << 4) | (channel & 0x0F)
    Byte 4: SAMPLE_LO = sample[7:0]
    Byte 5: SAMPLE_HI = sample[15:8]
    Byte 6: CRC8      = CRC-8/SMBUS (poly 0x07, init 0x00, MSB-first) over
                        bytes [SEQ, CH_STATUS, SAMPLE_LO, SAMPLE_HI]
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence

SOF0 = 0xAA
SOF1 = 0x55
FRAME_LEN = 7
CRC8_POLY = 0x07
CRC8_INIT = 0x00


def crc8_poly07(data: Sequence[int] | bytes | bytearray) -> int:
    """Compute CRC-8/SMBUS (poly=0x07, init=0x00, MSB-first, xorout=0x00)."""
    crc = CRC8_INIT
    for byte in data:
        crc ^= byte & 0xFF
        for _ in range(8):
            if crc & 0x80:
                crc = ((crc << 1) & 0xFF) ^ CRC8_POLY
            else:
                crc = (crc << 1) & 0xFF
    return crc


def encode_frame(
    seq: int,
    channel: int,
    status_flags: int,
    sample: int,
) -> bytes:
    """Encode a single 7-byte waveform/status frame matching the RTL."""
    seq_b = seq & 0xFF
    ch_status = ((status_flags & 0x0F) << 4) | (channel & 0x0F)
    sample_u16 = sample & 0xFFFF
    lo = sample_u16 & 0xFF
    hi = (sample_u16 >> 8) & 0xFF
    payload = bytes((seq_b, ch_status, lo, hi))
    crc = crc8_poly07(payload)
    return bytes((SOF0, SOF1)) + payload + bytes((crc,))


def to_signed_i16(value: int) -> int:
    """Interpret a 16-bit integer as signed two's complement."""
    v = value & 0xFFFF
    return v - 0x10000 if (v & 0x8000) else v


@dataclass(frozen=True)
class DecodedFrame:
    """Validated 7-byte waveform/status frame."""

    seq: int
    channel: int
    status_flags: int
    sample_u16: int
    sample_i16: int
    crc: int
    raw: bytes


@dataclass
class DecoderStats:
    """Cumulative link and framing statistics."""

    frames_ok: int = 0
    crc_errors: int = 0
    resync_bytes: int = 0
    seq_gaps: int = 0
    missing_frames: int = 0
    duplicate_seqs: int = 0


class UartWaveformDecoder:
    """Streaming decoder with garbage resync, CRC-8 check, and seq-gap tracking."""

    def __init__(self) -> None:
        self._buf = bytearray()
        self._last_seq: Optional[int] = None
        self.stats = DecoderStats()

    def reset(self) -> None:
        """Clear internal byte buffer, sequence state, and counters."""
        self._buf.clear()
        self._last_seq = None
        self.stats = DecoderStats()

    @property
    def buffered_bytes(self) -> int:
        return len(self._buf)

    def feed(self, chunk: bytes | bytearray | Iterable[int]) -> List[DecodedFrame]:
        """Feed raw UART bytes and return all newly decoded valid frames."""
        if isinstance(chunk, (bytes, bytearray)):
            self._buf.extend(chunk)
        else:
            self._buf.extend(b & 0xFF for b in chunk)

        decoded: List[DecodedFrame] = []
        while len(self._buf) >= FRAME_LEN:
            if self._buf[0] != SOF0:
                del self._buf[0]
                self.stats.resync_bytes += 1
                continue
            if self._buf[1] != SOF1:
                del self._buf[0]
                self.stats.resync_bytes += 1
                continue

            candidate = bytes(self._buf[:FRAME_LEN])
            payload = candidate[2:6]
            expected_crc = crc8_poly07(payload)
            if candidate[6] != expected_crc:
                # Advance by 1 byte only so an embedded real SOF inside noise
                # is never skipped.
                del self._buf[0]
                self.stats.crc_errors += 1
                self.stats.resync_bytes += 1
                continue

            del self._buf[:FRAME_LEN]
            seq = candidate[2]
            ch_status = candidate[3]
            channel = ch_status & 0x0F
            status_flags = (ch_status >> 4) & 0x0F
            sample_u16 = candidate[4] | (candidate[5] << 8)
            sample_i16 = to_signed_i16(sample_u16)

            if self._last_seq is not None:
                delta = (seq - self._last_seq) & 0xFF
                if delta == 0:
                    self.stats.duplicate_seqs += 1
                elif delta > 1:
                    self.stats.seq_gaps += 1
                    self.stats.missing_frames += delta - 1
            self._last_seq = seq
            self.stats.frames_ok += 1

            decoded.append(
                DecodedFrame(
                    seq=seq,
                    channel=channel,
                    status_flags=status_flags,
                    sample_u16=sample_u16,
                    sample_i16=sample_i16,
                    crc=candidate[6],
                    raw=candidate,
                )
            )

        # Discard leading non-SOF0 bytes even when fewer than FRAME_LEN remain
        while self._buf and self._buf[0] != SOF0:
            del self._buf[0]
            self.stats.resync_bytes += 1

        return decoded

    @staticmethod
    def extract_waveforms(
        frames: Sequence[DecodedFrame],
        signed: bool = True,
    ) -> Dict[int, List[int]]:
        """Group decoded sample values by channel ID (0..15)."""
        channels: Dict[int, List[int]] = {}
        for frame in frames:
            val = frame.sample_i16 if signed else frame.sample_u16
            channels.setdefault(frame.channel, []).append(val)
        return channels
