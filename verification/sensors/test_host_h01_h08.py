"""Unit & integration tests for firmware.sensors.host UART tooling and H01-H08 framework."""

from __future__ import annotations

import io
import json
import struct
import sys
from pathlib import Path
from typing import List

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from firmware.sensors.host import (
    EvidenceRecord,
    FileReplayTransport,
    GateStatus,
    H01H08Runner,
    MemoryTransport,
    MsgType,
    PipeTransport,
    Provenance,
    ResetJournal,
    SerialTransport,
    StreamParser,
    UartLogger,
    crc16_ccitt_false,
    encode_binary_frame,
    encode_telemetry_v1_frame,
    encode_text_event,
    replay_file,
    verify_manifest,
)
from firmware.sensors.host.cli import main as cli_main
from firmware.sensors.host.h01_h08_runner import NOMINAL_SENSOR_RATES_HZ


class _FakeClock:
    def __init__(self, values: List[float]) -> None:
        self._values = list(values)
        self._idx = 0

    def __call__(self) -> float:
        if self._idx < len(self._values):
            val = self._values[self._idx]
            self._idx += 1
            return val
        return self._values[-1] if self._values else 0.0


def test_binary_frame_roundtrip_and_byte_by_byte_chunking() -> None:
    payload = struct.pack("<iB", -12345, 0x01)
    f0 = encode_binary_frame(MsgType.SENSOR_EEG, 0, 1000, payload)
    f1 = encode_binary_frame(MsgType.SENSOR_ECG, 1, 2000, struct.pack("<iB", 6789, 0x00))
    f2 = encode_binary_frame(MsgType.SENSOR_VITALS, 2, 3000, struct.pack("<HHB", 98, 366, 0x00))
    raw = f0 + f1 + f2

    parser = StreamParser(mode="binary")
    events = []
    for i in range(len(raw)):
        events.extend(parser.feed(raw[i : i + 1], host_monotonic_s=i * 0.001))

    assert len(events) == 3
    assert events[0].fields["channel"] == "EEG"
    assert events[0].fields["sample"] == -12345
    assert events[0].fields["clip"] is True
    assert events[0].fields["lead_off"] is False
    assert events[1].fields["channel"] == "ECG"
    assert events[1].fields["sample"] == 6789
    assert events[2].fields["channel"] == "VITALS"
    assert events[2].fields["spo2"] == 98
    assert events[2].fields["temp_c"] == pytest.approx(36.6)
    stats = parser.stats()
    assert stats.frames_ok == 3
    assert stats.crc_errors == 0
    assert stats.packet_loss_count == 0
    assert stats.buffered_bytes == 0


def test_telemetry_v1_and_text_mixed_auto_parsing() -> None:
    banner = b"AE350 HealthCare SoC HCV2 ready\r\n"
    kv_line = b"[12.5ms] BUILD=0x20261226 TICK_MS=500 HEALTH=1 SEQ=7\r\n"
    v1_frame = encode_telemetry_v1_frame(seq_num=42, timestamp_ms=500, cycle_tick=123456, health_state=3)
    bin_frame = encode_binary_frame(MsgType.HEARTBEAT, 0, 12500, b"ok")
    stream = banner + kv_line + v1_frame + bin_frame

    parser = StreamParser(mode="auto")
    # Feed in awkward 7-byte chunks to exercise partial SOF/prefix handling.
    events = []
    for i in range(0, len(stream), 7):
        events.extend(parser.feed(stream[i : i + 7], host_monotonic_s=i * 0.001))

    assert [e.event_type for e in events] == ["boot", "text", "telemetry_v1", "frame"]
    assert events[0].reset_event is not None
    assert events[0].reset_event.reason == "cold_boot"
    assert events[0].reset_event.build_id == "HCV2"
    assert events[1].timestamp_us == 12500
    assert events[1].fields["BUILD"] == 0x20261226
    assert events[1].seq_num == 7
    assert events[2].fields["telemetry_sequence"] == 42
    assert events[2].fields["health_state"] == 3
    assert events[3].msg_type == MsgType.HEARTBEAT.value


def test_garbage_prefix_resync_and_crc_corruption_recovery() -> None:
    good0 = encode_binary_frame(MsgType.HEARTBEAT, 10, 1000, b"zero")
    bad_single = bytearray(encode_binary_frame(MsgType.HEARTBEAT, 11, 2000, b"one!"))
    bad_single[12] ^= 0x04  # single-bit flip
    bad_multi = bytearray(encode_binary_frame(MsgType.HEARTBEAT, 12, 3000, b"two!"))
    bad_multi[5] ^= 0xFF   # corrupt seq_num high byte
    bad_multi[17] ^= 0x55  # corrupt payload byte (keep payload_len intact)
    bad_len = bytearray(encode_binary_frame(MsgType.HEARTBEAT, 13, 3500, b"len!"))
    bad_len[14] = 0x55     # corrupt payload_len > max_payload_len (4096)
    bad_len[15] = 0x55
    good_after = encode_binary_frame(MsgType.HEARTBEAT, 14, 4000, b"rec!")
    # Include printable ASCII junk before first SOF in auto mode.
    raw = b"\x00\xff\xaa\x01junk" + good0 + bytes(bad_single) + bytes(bad_multi) + bytes(bad_len) + good_after

    parser = StreamParser(mode="auto")
    events = parser.feed(raw, host_monotonic_s=1.0)
    ok_frames = [e for e in events if e.event_type == "frame"]
    crc_errs = [e for e in events if e.event_type == "crc_error"]

    assert [e.seq_num for e in ok_frames] == [10, 14]
    assert len(crc_errs) == 3  # 2 CRC mismatches + 1 payload_len_exceeded
    stats = parser.stats()
    assert stats.frames_ok == 2
    assert stats.crc_errors == 2
    assert stats.length_errors == 1
    assert stats.packet_loss_count == 3  # seq 11, 12, 13 lost between 10 and 14
    assert stats.garbage_bytes_discarded > 0
    assert stats.resync_count >= 1
    assert stats.recovery_count >= 2

    # Verify known CRC-16/CCITT-FALSE check value ("123456789" -> 0x29B1).
    assert crc16_ccitt_false(b"123456789") == 0x29B1


def test_sequence_wrap_burst_loss_duplicate_and_out_of_order() -> None:
    parser = StreamParser(mode="binary", seq_modulus=65536)
    seqs = [
        65534,
        65535,
        0,       # clean wrap-around
        1,
        1,       # duplicate
        0,       # out-of-order / stale
        6,       # burst loss: 2, 3, 4, 5 missing (4 packets)
        8,       # single loss: 7 missing (1 packet)
    ]
    raw = b"".join(encode_binary_frame(MsgType.HEARTBEAT, s, i * 1000, b"") for i, s in enumerate(seqs))
    events = parser.feed(raw, host_monotonic_s=0.0)
    stats = parser.stats()
    assert stats.frames_ok == len(seqs)
    assert stats.duplicate_count == 1
    assert stats.out_of_order_count == 1
    assert stats.packet_loss_count == 5
    assert stats.gap_events == 2
    assert stats.max_burst_loss == 4
    assert events[4].is_duplicate is True
    assert events[5].is_out_of_order is True
    assert events[6].seq_gap == 4
    assert events[7].seq_gap == 1


def test_embedded_valid_frame_after_corrupt_header_and_reset_seq_restart() -> None:
    bad_outer = bytearray(encode_binary_frame(MsgType.HEARTBEAT, 5, 5000, b"XX"))
    # Corrupt length/byte so CRC fails, and embed a valid frame inside the payload area.
    embedded = encode_binary_frame(MsgType.HEARTBEAT, 6, 6000, b"in")
    bad_outer = bad_outer[:10] + embedded
    # First frame is seq 10, then reset event, then seq 0 must NOT look out-of-order.
    rst = encode_binary_frame(MsgType.RESET_EVENT, 11, 7000, b"reason=wdt_reset BUILD=0xABCD CHIP=0x1")
    after_rst = encode_binary_frame(MsgType.HEARTBEAT, 0, 8000, b"fresh")

    parser = StreamParser(mode="binary")
    events = parser.feed(bytes(bad_outer) + rst + after_rst, host_monotonic_s=0.1)
    good = [e for e in events if e.event_type in ("frame", "reset")]
    assert [e.seq_num for e in good] == [6, 11, 0]
    assert good[1].reset_event is not None
    assert good[1].reset_event.reason == "wdt_reset"
    assert good[2].is_out_of_order is False
    assert parser.stats().crc_errors == 1


def test_uart_logger_disconnect_reconnect_and_reset_journal(tmp_path: Path) -> None:
    boot = encode_text_event(
        {"reason": "cold_boot", "BUILD": "0x1111", "CHIP": "0x2222", "boot_latency_ms": 95.0},
        timestamp_us=95_000,
        tag="BOOT",
    )
    f0 = encode_binary_frame(MsgType.HEARTBEAT, 0, 100_000, b"a")
    wdt = encode_text_event(
        {"reason": "wdt_reset", "BUILD": "0x1111", "CHIP": "0x2222", "boot_latency_ms": 110.0},
        timestamp_us=110_000,
        tag="RESET",
    )
    f1 = encode_binary_frame(MsgType.HEARTBEAT, 1, 200_000, b"b")

    # Sequence of reads: chunk1 -> empty (timeout disconnect) -> chunk2 (reconnect) -> EOF
    transport = MemoryTransport([boot + f0, b"", wdt + f1], provenance=Provenance.SIMULATION)
    clock = _FakeClock([0.0, 0.0, 0.1, 0.1, 3.5, 3.6, 3.7, 3.7, 3.8])
    logger = UartLogger(
        transport=transport,
        out_dir=tmp_path / "capture",
        parser=StreamParser(mode="auto", disconnect_timeout_s=1.0),
        clock_fn=clock,
    )
    summary = logger.run(stop_on_eof=True)

    assert summary["provenance"] == Provenance.SIMULATION.value
    assert summary["parser_stats"]["disconnect_count"] == 1
    assert summary["parser_stats"]["reconnect_count"] == 1
    assert summary["parser_stats"]["recovery_count"] == 1
    assert summary["reset_journal"]["total_events"] == 2
    assert summary["reset_journal"]["cold_boot_count"] == 1
    assert summary["reset_journal"]["unexpected_reset_count"] == 1
    assert (tmp_path / "capture" / "raw_capture.bin").exists()
    assert (tmp_path / "capture" / "events.jsonl").exists()
    assert (tmp_path / "capture" / "reset_journal.jsonl").exists()

    # Verify FileReplayTransport and PipeTransport produce identical event counts.
    replay_sum = replay_file(tmp_path / "capture" / "raw_capture.bin", tmp_path / "replay", chunk_size=13)
    assert replay_sum["total_bytes"] == summary["total_bytes"]
    assert replay_sum["reset_journal"]["total_events"] == 2

    raw_bytes = (tmp_path / "capture" / "raw_capture.bin").read_bytes()
    pipe_tx = io.BytesIO()
    pipe_logger = UartLogger(
        transport=PipeTransport(io.BytesIO(raw_bytes), pipe_tx),
        out_dir=tmp_path / "pipe",
    )
    pipe_sum = pipe_logger.run(stop_on_eof=True)
    assert pipe_sum["total_bytes"] == summary["total_bytes"]
    with PipeTransport(io.BytesIO(b""), pipe_tx) as pt:
        assert pt.write(b"ping") == 4
    assert pipe_tx.getvalue() == b"ping"

    # SerialTransport gracefully reports missing pyserial if not installed.
    ser = SerialTransport("/dev/nonexistent")
    assert ser.provenance == Provenance.BOARD_CAPTURE


def test_h01_h08_full_simulation_reports_blocked_hardware_honestly(tmp_path: Path) -> None:
    runner = H01H08Runner(out_dir=tmp_path / "h01_h08", provenance=Provenance.SIMULATION, seed=7)
    report = runner.run_all(target_boots=20, burnin_hours=8.0, accelerated=True)

    assert report.logic_checks_passed is True
    assert report.failed_gates == []
    assert report.physical_signoff_status == GateStatus.BLOCKED_HARDWARE

    # H01 boot banner passes, but physical power-rail gate is BLOCKED_HARDWARE.
    assert report.gates["H01"].status == GateStatus.BLOCKED_HARDWARE
    assert report.gates["H01"].checks["boot_banner_parse"]["status"] == "PASS"
    assert report.gates["H01"].checks["rail_voltage_current"]["status"] == "BLOCKED_HARDWARE"

    # H02..H07 simulation/logic checks pass, but physical_gate_status remains BLOCKED_HARDWARE.
    for gid in ("H02", "H03", "H04", "H05", "H06", "H07"):
        assert report.gates[gid].status == GateStatus.PASS
        assert report.gates[gid].provenance == Provenance.SIMULATION
        assert report.gates[gid].physical_gate_status == GateStatus.BLOCKED_HARDWARE

    # H04 explicitly marks accelerated=True and wall_clock_duration_s=0.0.
    assert report.gates["H04"].metrics["accelerated"] is True
    assert report.gates["H04"].metrics["timestamp_span_s"] == pytest.approx(28800.0)
    assert report.gates["H04"].metrics["wall_clock_duration_s"] == 0.0

    # H07 verifies exact nominal rates and clip flag accounting.
    for ch, hz in NOMINAL_SENSOR_RATES_HZ.items():
        assert report.gates["H07"].checks[ch]["nominal_hz"] == hz
        assert report.gates["H07"].checks[ch]["status"] == "PASS"
    assert report.gates["H07"].metrics["ECG_clip_count"] == 1

    # H08 refuses to sign off physical hardware.
    assert report.gates["H08"].status == GateStatus.BLOCKED_HARDWARE
    assert len(report.blocked_hardware_gates) == 7

    manifest_path = tmp_path / "h01_h08" / "h01_h08_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    ok, eff, _issues = verify_manifest(manifest, require_physical=True)
    assert ok is True
    assert eff == GateStatus.BLOCKED_HARDWARE


def test_h01_and_h08_reject_forged_physical_provenance(tmp_path: Path) -> None:
    runner = H01H08Runner(out_dir=tmp_path / "forge", provenance=Provenance.MOCK, seed=1)
    boot = encode_text_event({"reason": "cold_boot", "BUILD": "0x1"}, tag="BOOT")

    # Case 1: MOCK evidence claiming PHYSICAL_MEASUREMENT.
    forged_mock = EvidenceRecord(
        gate_id="H01",
        provenance=Provenance.MOCK,
        source_mode="mock_bench",
        claimed_provenance=Provenance.PHYSICAL_MEASUREMENT.value,
        instrument="Keysight DMM",
        metrics={"3v3_v": 3.3, "1v8_v": 1.8, "1v2_v": 1.2, "current_ma": 120.0},
    )
    res1 = runner.run_h01(boot, physical_evidence=forged_mock)
    assert res1.status == GateStatus.FAIL
    assert any("mismatch" in r or "forged" in r for r in res1.reasons)

    # Case 2: PHYSICAL_MEASUREMENT with simulated source_mode.
    forged_sim = EvidenceRecord(
        gate_id="H01",
        provenance=Provenance.PHYSICAL_MEASUREMENT,
        source_mode="accelerated_simulation",
        instrument="Keysight DMM",
        metrics={"3v3_v": 3.3, "1v8_v": 1.8, "1v2_v": 1.2, "current_ma": 120.0},
    )
    res2 = runner.run_h01(boot, physical_evidence=forged_sim)
    assert res2.status == GateStatus.FAIL
    assert any("forged" in r for r in res2.reasons)

    # Case 3: PHYSICAL_MEASUREMENT missing instrument metadata.
    no_inst = EvidenceRecord(
        gate_id="H01",
        provenance=Provenance.PHYSICAL_MEASUREMENT,
        source_mode="bench_dmm",
        instrument="",
        metrics={"3v3_v": 3.3, "1v8_v": 1.8, "1v2_v": 1.2, "current_ma": 120.0},
    )
    res3 = runner.run_h01(boot, physical_evidence=no_inst)
    assert res3.status == GateStatus.FAIL
    assert any("instrument" in r for r in res3.reasons)

    # Case 4: Valid PHYSICAL_MEASUREMENT passes H01 cleanly, yet H08 still blocks on H02..H07.
    valid_phys = EvidenceRecord(
        gate_id="H01",
        provenance=Provenance.PHYSICAL_MEASUREMENT,
        source_mode="bench_dmm",
        instrument="Keysight 34465A S/N MY12345",
        metrics={"3v3_v": 3.30, "1v8_v": 1.80, "1v2_v": 1.20, "current_ma": 145.0},
    )
    rep = runner.run_all(external_evidence=[valid_phys])
    assert rep.gates["H01"].status == GateStatus.PASS
    assert rep.gates["H01"].provenance == Provenance.PHYSICAL_MEASUREMENT
    assert rep.gates["H08"].status == GateStatus.BLOCKED_HARDWARE
    assert "H01" not in rep.blocked_hardware_gates

    # Case 5: Tampered manifest flipping sign-off to PASS is rejected by verify_manifest.
    manifest = rep.to_dict()
    manifest["physical_signoff_status"] = "PASS"
    ok_tampered, eff_tampered, _issues = verify_manifest(manifest, require_physical=True)
    assert ok_tampered is False
    assert eff_tampered == GateStatus.FAIL

    # Case 6: BOARD_CAPTURE runner refuses synthetic run_all.
    with pytest.raises(ValueError):
        H01H08Runner(out_dir=tmp_path / "bad_board", provenance=Provenance.BOARD_CAPTURE).run_all()


def test_cli_end_to_end_smoke(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cap_dir = tmp_path / "cli_cap"
    rc = cli_main(["capture", "--mock", "--out-dir", str(cap_dir)])
    assert rc == 0
    cap_out = json.loads(capsys.readouterr().out)
    assert cap_out["provenance"] == "MOCK"

    rc = cli_main(["parse", "--input", str(cap_dir / "raw_capture.bin"), "--json", "--out-dir", str(tmp_path / "cli_parse")])
    assert rc == 0
    parse_out = json.loads(capsys.readouterr().out)
    assert parse_out["stats"]["frames_ok"] == 2
    assert parse_out["stats"]["reset_event_count"] == 1

    run_dir = tmp_path / "cli_h01_h08"
    rc = cli_main(["run-h01-h08", "--mode", "simulation", "--out-dir", str(run_dir)])
    assert rc == 0
    run_out = json.loads(capsys.readouterr().out)
    assert run_out["physical_signoff_status"] == "BLOCKED_HARDWARE"

    # verify-manifest with --require-physical exits 2 on BLOCKED_HARDWARE.
    rc = cli_main(["verify-manifest", "--manifest", str(run_dir / "h01_h08_manifest.json"), "--require-physical"])
    assert rc == 2
    ver_out = json.loads(capsys.readouterr().out)
    assert ver_out["integrity_ok"] is True
    assert ver_out["effective_physical_signoff"] == "BLOCKED_HARDWARE"

    # --mode board refuses synthetic data (exit code 2).
    rc = cli_main(["run-h01-h08", "--mode", "board", "--out-dir", str(tmp_path / "cli_board")])
    assert rc == 2
