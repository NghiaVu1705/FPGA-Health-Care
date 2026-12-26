#!/usr/bin/env python3
"""Optional USB logger. Opens a real port only when invoked with --port; never flashes."""
import argparse
import datetime
import hashlib
import json
from pathlib import Path
import time


def parse_line(line):
    event = json.loads(line)
    if not isinstance(event, dict) or not isinstance(event.get("type"), str):
        raise ValueError("missing event type")
    if event["type"] == "telemetry":
        if not isinstance(event.get("hex"), str) or len(event["hex"]) > 64:
            raise ValueError("invalid telemetry chunk")
        data = bytes.fromhex(event["hex"])
        if event["hex"] != data.hex(): raise ValueError("noncanonical telemetry hex")
        return event, data
    return event, b""


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port", required=True, help="S3 native USB serial port, not a flashing action")
    p.add_argument("--out", required=True, type=Path, help="new directory; existing evidence is never overwritten")
    p.add_argument("--seconds", type=float, default=60)
    args = p.parse_args()
    if args.seconds <= 0: p.error("seconds must be positive")
    import serial  # optional pyserial; host codec/scheduler tests do not need it
    args.out.mkdir(parents=True, exist_ok=False)
    summary = {"kind": "UNVERIFIED_SERIAL_CAPTURE", "board_identity_verified": False,
               "l3_signoff": False, "port": args.port, "events": 0, "invalid_lines": 0,
               "telemetry_bytes": 0, "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    try:
        # Explicitly request inactive modem signals. Some OS/drivers can toggle on open;
        # record this capture as unverified and inspect firmware boot events.
        port = serial.Serial(port=None, baudrate=115200, timeout=0.1)
        port.dtr = False; port.rts = False; port.port = args.port
        with port, (args.out / "usb.raw").open("xb") as raw, (args.out / "events.jsonl").open("x") as events, (args.out / "telemetry.bin").open("xb") as telemetry:
            start = time.monotonic()
            pending = bytearray()
            while time.monotonic() - start < args.seconds:
                data = port.read(1024)
                raw.write(data); pending.extend(data)
                while b"\n" in pending:
                    line, _, rest = pending.partition(b"\n"); pending = bytearray(rest)
                    try:
                        event, packet = parse_line(line)
                        summary["events"] += 1; summary["telemetry_bytes"] += len(packet)
                        telemetry.write(packet)
                        events.write(json.dumps({"host_monotonic_ns": time.monotonic_ns(), "event": event})+"\n")
                    except (ValueError, UnicodeError): summary["invalid_lines"] += 1
                if len(pending) > 65536:
                    summary["invalid_lines"] += 1; pending.clear()
            summary["trailing_bytes"] = len(pending)
    finally:
        summary["sha256"] = {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in args.out.iterdir() if p.is_file()}
        (args.out / "session.json").write_text(json.dumps(summary, indent=2)+"\n")
    print(json.dumps(summary, indent=2))

if __name__ == "__main__": main()
