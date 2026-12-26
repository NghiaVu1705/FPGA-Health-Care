"""All binary packets here are synthetic fixtures; no captured board logs."""
import functools
import json
import operator
from pathlib import Path
import re
import subprocess
import sys

import pytest

from verification.hil.telemetry import StreamDecoder, decode_packet, load_schema

ROOT = Path(__file__).resolve().parents[3]
SCHEMA = Path(__file__).resolve().parents[1] / "telemetry_schema.json"


def fixture_packet(seq=0, tick=100):
    payload = bytearray(128)
    payload[0:4] = seq.to_bytes(4, "little")
    payload[4:8] = (0x10203040).to_bytes(4, "little")
    payload[8:16] = tick.to_bytes(8, "little")
    payload[23] = 7
    payload[96:100] = (0x12345678).to_bytes(4, "little")
    payload[100:104] = bytes((2, 1, 4, 5))
    payload[104:108] = (0x11223344).to_bytes(4, "little")
    payload[116:120] = (0x55667788).to_bytes(4, "little")
    payload[120:124] = (0x99aabbcc).to_bytes(4, "little")
    payload[124:128] = bytes((3, 31, 2, 0b110101))
    body = bytes.fromhex("c33c0180") + payload
    return body + bytes((functools.reduce(operator.xor, body),))


def test_definitive_offsets_little_endian_and_flags():
    schema = load_schema(SCHEMA)
    p = decode_packet(fixture_packet(tick=0x0102030405060708), schema)
    f = p["fields"]
    assert f["timestamp_ms"] == 0x10203040 and f["cycle_tick"] == 0x0102030405060708
    assert f["last_result_timestamp"] == 0x12345678
    assert [f[n] for n in ("last_result_channel", "eeg_class_core", "ecg_class_core", "emg_class_core")] == [2, 1, 4, 5]
    assert f["spi_protocol_error_count"] == 0x11223344
    assert f["mode_epoch"] == 0x55667788 and f["total_flushed_samples"] == 0x99aabbcc
    assert f["final_class"] == 3 and f["triggered_sensors"] == 31 and f["confidence"] == 2
    assert all(p["readiness"].values())
    assert p["faults"] == dict(ddr_bridge_error=True, cnn_timeout_error=False,
                              sensor_overflow_error=True, vitals_input_invalid=False, invalid_code_fault=True,
                              cnn_invalid_class_error=True, model_integrity_error=False)


def test_final_schema_matches_parent_and_wave_counter_is_outside_payload():
    schema = load_schema(SCHEMA)
    # Verify canonical schema directly against RTL telemetry_snapshot packing in top_shared_ai.v.
    top_rtl = (ROOT / "rtl/top/healthcare_soc_top.v").read_text(encoding="utf-8")
    compact = re.sub(r"\s+", "", top_rtl)
    # Explicit Wave-2 AE350 muxed display/telemetry signal aliases in top_shared_ai.v:
    scalar_aliases = {
        "eeg_class_core": "disp_eeg_cls",
        "ecg_class_core": "disp_ecg_cls",
        "emg_class_core": "disp_emg_cls",
        "final_class": "disp_final_cls",
        "triggered_sensors": "disp_triggered",
        "confidence": "disp_confidence",
    }
    bitfield_aliases = {
        "ai_model_ready": ("ai_model_ready", "disp_ai_ready_r"),
        "1'd0": ("1'd0", "1'b0"),
    }
    for byte_off, field_expr in schema["fields_by_byte_offset"].items():
        bit_off = int(byte_off) * 8
        m = re.search(rf"telemetry_snapshot\[{bit_off}\+:\d+\]=([^;]+);", compact)
        assert m is not None, f"missing offset {byte_off} in top_shared_ai.v"
        rhs = m.group(1)
        if field_expr.startswith("{") and field_expr.endswith("}"):
            pos = 0
            for tok in field_expr[1:-1].split(","):
                opts = bitfield_aliases.get(tok, (tok,))
                hits = [rhs.find(opt, pos) for opt in opts if rhs.find(opt, pos) != -1]
                assert hits, f"missing bitfield token {tok} at offset {byte_off} (rhs={rhs})"
                pos = min(hits) + 1
        else:
            expected_sig = scalar_aliases.get(field_expr, field_expr)
            assert (field_expr in rhs) or (expected_sig in rhs), (
                f"missing field {field_expr} (alias {expected_sig}) at offset {byte_off} (rhs={rhs})"
            )
    assert schema["waveform_drop_count"] == "separate u_wave counter, GAO/debug observable; not included in v1 UART payload"
    assert not any("waveform_drop" in name for name in schema["fields_by_byte_offset"].values())


@pytest.mark.parametrize("bit,name", enumerate(("ddr_bridge_error", "cnn_timeout_error", "sensor_overflow_error",
    "vitals_input_invalid", "invalid_code_fault", "cnn_invalid_class_error", "model_integrity_error")))
def test_fault_bits_one_hot_including_integrity(bit, name):
    raw = bytearray(fixture_packet())
    raw[4+127] = 1 << bit
    raw[-1] = functools.reduce(operator.xor, raw[:-1])
    faults = decode_packet(raw, load_schema(SCHEMA))["faults"]
    assert [key for key, value in faults.items() if value] == [name]


@pytest.mark.parametrize("fault_field", [
    "{2'd0,cnn_invalid_class_error,invalid_code_fault,vitals_input_invalid,sensor_overflow_error,cnn_timeout_error,ddr_bridge_error}",
    "{1'd0,cnn_invalid_class_error,model_integrity_error,invalid_code_fault,vitals_input_invalid,sensor_overflow_error,cnn_timeout_error,ddr_bridge_error}"])
def test_stale_or_reordered_fault_schema_is_rejected(tmp_path, fault_field):
    schema = json.loads(SCHEMA.read_text())
    schema["fields_by_byte_offset"]["127"] = fault_field
    stale = tmp_path / "wrong_schema.json"
    stale.write_text(json.dumps(schema))
    with pytest.raises(ValueError, match="semantics"):
        load_schema(stale)


@pytest.mark.parametrize("name,offset", [("valid", 17), ("stale", 18), ("error", 19)])
@pytest.mark.parametrize("bit,source", [(4, "EEG"), (3, "ECG"), (2, "EMG"), (1, "SpO2"), (0, "temperature")])
def test_source_mask_order_one_hot(name, offset, bit, source):
    packet = bytearray(fixture_packet())
    packet[4+offset] = 1 << bit
    packet[-1] = functools.reduce(operator.xor, packet[:-1])
    decoded = decode_packet(packet, load_schema(SCHEMA))
    active = [key for key, value in decoded["source_masks"][name].items() if value]
    assert active == [source]


def test_result_timestamp_is_acquisition_ms_and_old_semantics_rejected(tmp_path):
    s = load_schema(SCHEMA)
    assert decode_packet(fixture_packet(), s)["result_timestamp_unit"] == "milliseconds; last acquisition timestamp of committed frame"
    del s["source_mask_order"]
    stale = tmp_path / "old_schema.json"
    stale.write_text(json.dumps(s))
    with pytest.raises(ValueError, match="semantics"):
        load_schema(stale)


def test_all_schema_fields_have_nonoverlapping_byte_sentinels():
    schema = load_schema(SCHEMA)
    offsets = sorted(map(int, schema["fields_by_byte_offset"]))
    for a, b in zip(offsets, offsets[1:] + [128]):
        data = bytearray(fixture_packet())
        # Packed reserved bits have only 3 / 7 permitted bits.
        value = 7 if a == 23 else 127 if a == 127 else (1 << (8*(b-a))) - 1
        data[4+a:4+b] = value.to_bytes(b-a, "little")
        data[-1] = functools.reduce(operator.xor, data[:-1])
        p = decode_packet(bytes(data), schema)
        assert p["fields"][schema["fields_by_byte_offset"][str(a)]] == value


@pytest.mark.parametrize("chunk_size", [1, 2, 3, 4, 17, 132, 133, 134, 4096])
def test_stream_chunk_boundaries(chunk_size):
    raw = fixture_packet(0) + fixture_packet(1, 200)
    d = StreamDecoder(load_schema(SCHEMA)); packets = []
    for i in range(0, len(raw), chunk_size):
        packets.extend(d.feed(raw[i:i+chunk_size]))
    assert [p["fields"]["telemetry_sequence"] for p in packets] == [0, 1]
    assert not d.buffer and d.skipped_bytes == d.bad_packets == 0


def test_corrupt_packet_resync_and_partial_tail():
    raw = bytearray(fixture_packet()); raw[50] ^= 1
    d = StreamDecoder(load_schema(SCHEMA))
    result = d.feed(b"noise" + raw + fixture_packet(1, 200) + fixture_packet(2, 300)[:17])
    assert len(result) == 1 and d.bad_packets == 1 and d.skipped_bytes == 138
    assert len(d.buffer) == 17


@pytest.mark.parametrize("mutation", ["checksum", "version", "length", "truncate", "reserved", "fault_reserved_bit7"])
def test_packet_rejects_malformed(mutation):
    raw = bytearray(fixture_packet())
    if mutation == "checksum": raw[-1] ^= 1
    if mutation == "version": raw[2] = 2
    if mutation == "length": raw[3] = 127
    if mutation == "truncate": raw.pop()
    if mutation == "reserved":
        raw[27] |= 0x80
        raw[-1] = functools.reduce(operator.xor, raw[:-1])
    if mutation == "fault_reserved_bit7":
        raw[4+127] |= 0x80
        raw[-1] = functools.reduce(operator.xor, raw[:-1])
    with pytest.raises(ValueError):
        decode_packet(bytes(raw), load_schema(SCHEMA))


@pytest.mark.parametrize("seqs,code", [([0, 1], 0), ([0, 2], 1), ([0, 0], 1), ([2**32-1, 0], 0)])
def test_cli_sequence_gap_duplicate_and_wrap(tmp_path, seqs, code):
    raw, out, summary = [tmp_path / n for n in ("TEST_FIXTURE.bin", "decoded.jsonl", "summary.json")]
    raw.write_bytes(b"".join(fixture_packet(s, (i+1)*100) for i, s in enumerate(seqs)))
    result = subprocess.run([sys.executable, "-m", "verification.hil.telemetry", str(raw),
                             "--evidence-kind", "TEST_FIXTURE", "--out", str(out), "--summary", str(summary)],
                            cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == code, result.stderr
    assert json.loads(summary.read_text())["l3_signoff"] is False
    assert len(out.read_text().splitlines()) == 2


def test_cli_reset_candidate_is_not_counted_as_observed_reset(tmp_path):
    raw, out, summary = [tmp_path / n for n in ("TEST_FIXTURE.bin", "decoded.jsonl", "summary.json")]
    # One sequence gap, then tick/sequence rollback. Neither confirms a reset.
    raw.write_bytes(fixture_packet(8, 1000) + fixture_packet(10, 2000) + fixture_packet(0, 0))
    result = subprocess.run([sys.executable, "-m", "verification.hil.telemetry", str(raw),
                             "--evidence-kind", "TEST_FIXTURE", "--out", str(out), "--summary", str(summary)],
                            cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 1
    s = json.loads(summary.read_text())
    assert s["reset_candidates"] == s["data_anomalies"] == 1
    assert s["sequence_or_clock_discontinuities"] == 2
    assert s["on_chip_retained_reset_count"] is None
    assert s["reset_count_source"] == "NONE_FROM_TELEMETRY"
    assert s["board_reset_count_verification"] == "PENDING"


@pytest.mark.parametrize("data", [b"", b"garbage", fixture_packet()[:-1]])
def test_cli_empty_garbage_and_truncated_are_not_success(tmp_path, data):
    raw, out, summary = [tmp_path / n for n in ("TEST_FIXTURE.bin", "decoded.jsonl", "summary.json")]
    raw.write_bytes(data)
    result = subprocess.run([sys.executable, "-m", "verification.hil.telemetry", str(raw),
                             "--evidence-kind", "TEST_FIXTURE", "--out", str(out), "--summary", str(summary)],
                            cwd=ROOT, capture_output=True)
    assert result.returncode == 1
    assert json.loads(summary.read_text())["status"] == "INCOMPLETE_OR_CORRUPT"
