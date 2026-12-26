"""Decode binary telemetry from the integration schema; never emit captures."""
import argparse
import functools
import json
import operator
from pathlib import Path

from .compare import sha256

FAULT_NAMES = ("ddr_bridge_error", "cnn_timeout_error", "sensor_overflow_error",
               "vitals_input_invalid", "invalid_code_fault", "cnn_invalid_class_error",
               "model_integrity_error")


def load_schema(path):
    schema = json.loads(Path(path).read_text())
    if (schema["version"], schema["prefix_hex"], schema["payload_bytes"], schema["total_bytes"],
            schema["endian"], schema["checksum"]) != (1, "c33c0180", 128, 133, "little", "xor of first132bytes"):
        raise ValueError("unsupported telemetry schema")
    offsets = sorted(int(x) for x in schema["fields_by_byte_offset"])
    if not offsets or offsets[0] != 0 or offsets[-1] != 127:
        raise ValueError("invalid payload coverage")
    widths = [b-a for a, b in zip(offsets, offsets[1:]+[128])]
    if any(w not in (1, 4, 8) for w in widths):
        raise ValueError("unsupported field widths")
    if (schema.get("source_mask_order") != "bit4 EEG, bit3 ECG, bit2 EMG, bit1 SpO2, bit0 temperature"
            or schema.get("result_timestamp_unit") != "milliseconds; last acquisition timestamp of committed frame"
            or schema["fields_by_byte_offset"]["127"] != "{1'd0," + ",".join(reversed(FAULT_NAMES)) + "}"
            or schema["fields_by_byte_offset"]["23"] != "{5'd0,ai_model_ready,boot_run_enable,ddr_calib_sys}"):
        raise ValueError("unsupported mask/timestamp/fault semantics; use frozen integration schema")
    return schema


def decode_packet(packet, schema):
    if len(packet) != 133 or packet[:4] != bytes.fromhex(schema["prefix_hex"]):
        raise ValueError("invalid packet size/header/version/length")
    if functools.reduce(operator.xor, packet, 0) != 0:
        raise ValueError("telemetry XOR mismatch")
    payload = packet[4:132]
    offsets = sorted(int(x) for x in schema["fields_by_byte_offset"])
    fields = {}
    for start, end in zip(offsets, offsets[1:]+[128]):
        fields[schema["fields_by_byte_offset"][str(start)]] = int.from_bytes(payload[start:end], "little")
    if payload[23] & 0xf8 or payload[127] & 0x80:
        raise ValueError("nonzero reserved bits in v1 payload")
    return {"fields": fields, "payload_hex": payload.hex(),
            "result_timestamp_unit": schema["result_timestamp_unit"],
            "source_masks": {name: {source: bool(payload[offset] & (1 << bit)) for bit, source in enumerate(
                ("temperature", "SpO2", "EMG", "ECG", "EEG"))} for name, offset in (
                    ("valid", 17), ("stale", 18), ("error", 19))},
            "readiness": {"ddr_calib_sys": bool(payload[23] & 1),
                          "boot_run_enable": bool(payload[23] & 2),
                          "ai_model_ready": bool(payload[23] & 4)},
            "faults": {name: bool(payload[127] & (1 << i)) for i, name in enumerate(FAULT_NAMES)}}


class StreamDecoder:
    """Resynchronize for diagnostics but count every skipped/corrupt byte."""
    def __init__(self, schema):
        self.schema = schema
        self.buffer = bytearray()
        self.skipped_bytes = 0
        self.bad_packets = 0

    def feed(self, data):
        self.buffer.extend(data)
        result, prefix = [], bytes.fromhex(self.schema["prefix_hex"])
        while self.buffer:
            pos = self.buffer.find(prefix)
            if pos < 0:
                keep = next((n for n in (3, 2, 1) if self.buffer.endswith(prefix[:n])), 0)
                discard = len(self.buffer)-keep
                self.skipped_bytes += discard
                del self.buffer[:discard]
                break
            if pos:
                self.skipped_bytes += pos
                del self.buffer[:pos]
            if len(self.buffer) < 133:
                break
            try:
                result.append(decode_packet(bytes(self.buffer[:133]), self.schema))
                del self.buffer[:133]
            except ValueError:
                self.bad_packets += 1
                self.skipped_bytes += 1
                del self.buffer[0]
        return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("capture_bin", type=Path)
    p.add_argument("--schema", type=Path, default=Path(__file__).with_name("telemetry_schema.json"))
    p.add_argument("--evidence-kind", choices=("BOARD_CAPTURE", "TEST_FIXTURE"), required=True)
    p.add_argument("--out", type=Path, required=True, help="decoded JSONL (new file)")
    p.add_argument("--summary", type=Path, required=True)
    args = p.parse_args()
    try:
        if args.out.exists() or args.summary.exists() or args.out.resolve() == args.summary.resolve():
            raise ValueError("output files must be distinct and new")
        decoder = StreamDecoder(load_schema(args.schema))
        capture_hash_before = sha256(args.capture_bin)
        count = discontinuities = reset_candidates = data_anomalies = 0
        last_seq = last_tick = None
        with args.capture_bin.open("rb") as raw, args.out.open("x", encoding="utf-8") as out:
            for chunk in iter(lambda: raw.read(4096), b""):
                for packet in decoder.feed(chunk):
                    fields = packet["fields"]
                    seq, tick = fields["telemetry_sequence"], fields["cycle_tick"]
                    if last_seq is not None and ((seq-last_seq) % 2**32 != 1 or tick <= last_tick):
                        discontinuities += 1
                        if tick < last_tick:
                            reset_candidates += 1
                        else:
                            data_anomalies += 1
                    last_seq, last_tick = seq, tick
                    count += 1
                    packet.update(evidence_kind=args.evidence_kind, record_number=count)
                    out.write(json.dumps(packet)+"\n")
        if sha256(args.capture_bin) != capture_hash_before:
            raise ValueError("capture file changed during offline decoding")
        clean = count > 0 and not (decoder.skipped_bytes or decoder.bad_packets or decoder.buffer or discontinuities)
        summary = {"status": "DECODE_OK" if clean else "INCOMPLETE_OR_CORRUPT",
                   "evidence_kind": args.evidence_kind, "l3_signoff": False,
                   "scope": "framing/checksum/sequence only; provenance and board behavior need separate review",
                   "capture_sha256": capture_hash_before, "schema_sha256": sha256(args.schema),
                   "packets": count, "bad_packets": decoder.bad_packets, "skipped_bytes": decoder.skipped_bytes,
                   "trailing_bytes": len(decoder.buffer), "sequence_or_clock_discontinuities": discontinuities}
        summary.update(reset_candidates=reset_candidates, data_anomalies=data_anomalies,
                       reset_count_source="NONE_FROM_TELEMETRY",
                       on_chip_retained_reset_count=None,
                       board_reset_count_verification="PENDING")
        with args.summary.open("x", encoding="utf-8") as f:
            json.dump(summary, f, indent=2)
            f.write("\n")
        print(json.dumps(summary))
        raise SystemExit(0 if clean else 1)
    except (ValueError, KeyError, TypeError, OSError) as e:
        p.exit(2, "telemetry error: {}\n".format(e))


if __name__ == "__main__":
    main()
