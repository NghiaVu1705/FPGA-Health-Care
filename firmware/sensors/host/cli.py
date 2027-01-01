"""Command-line interface for UART capture, parsing, and H01-H08 acceptance gates.

Usage:
    python3 -m firmware.sensors.host.cli capture ...
    python3 -m firmware.sensors.host.cli parse ...
    python3 -m firmware.sensors.host.cli run-h01-h08 ...
    python3 -m firmware.sensors.host.cli verify-manifest ...
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, List, Optional, Sequence

from .h01_h08_runner import EvidenceRecord, GateStatus, H01H08Runner, verify_manifest
from .protocol_parser import MsgType, Provenance, StreamParser, encode_binary_frame, encode_text_event
from .uart_logger import FileReplayTransport, MemoryTransport, SerialTransport, UartLogger


def _load_evidence(path: Optional[str]) -> List[EvidenceRecord]:
    if not path:
        return []
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return [EvidenceRecord.from_dict(item) for item in raw]
    if isinstance(raw, dict) and "records" in raw:
        return [EvidenceRecord.from_dict(item) for item in raw["records"]]
    if isinstance(raw, dict):
        return [EvidenceRecord.from_dict(raw)]
    raise ValueError(f"Unsupported evidence JSON structure in {path}")


def _cmd_capture(args: argparse.Namespace) -> int:
    if args.port:
        transport = SerialTransport(port=args.port, baudrate=args.baud, timeout_s=args.timeout)
        prov = Provenance(args.provenance) if args.provenance else Provenance.BOARD_CAPTURE
    elif args.replay:
        prov = Provenance(args.provenance) if args.provenance else Provenance.SIMULATION
        transport = FileReplayTransport(args.replay, chunk_size=args.chunk_size, provenance=prov)
    elif args.mock:
        prov = Provenance(args.provenance) if args.provenance else Provenance.MOCK
        sample = (
            encode_text_event(
                {"reason": "cold_boot", "BUILD": "0x20261226", "CHIP": "0xAE350001", "boot_latency_ms": 125.0},
                timestamp_us=125_000,
                tag="AE350 HealthCare SoC HCV2 ready",
            )
            + encode_binary_frame(MsgType.HEARTBEAT, 0, 150_000, b"mock")
            + encode_binary_frame(MsgType.HEARTBEAT, 1, 160_000, b"mock")
        )
        transport = MemoryTransport([sample], name="mock", provenance=prov)
    else:
        print("error: specify one of --port, --replay, or --mock", file=sys.stderr)
        return 2

    parser = StreamParser(mode=args.mode)
    logger = UartLogger(transport=transport, out_dir=args.out_dir, parser=parser, provenance=prov)
    summary = logger.run(duration_s=args.duration, stop_on_eof=not bool(args.port))
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


def _cmd_parse(args: argparse.Namespace) -> int:
    input_path = Path(args.input)
    raw = input_path.read_bytes()
    parser = StreamParser(mode=args.mode)
    events = parser.feed(raw, host_monotonic_s=0.0)
    stats = parser.stats().to_dict()
    output: dict[str, Any] = {
        "input": str(input_path),
        "mode": args.mode,
        "stats": stats,
        "event_count": len(events),
        "events": [e.to_dict() for e in events],
    }
    if args.out_dir:
        out_dir = Path(args.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / "parsed_events.json"
        out_file.write_text(json.dumps(output, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        output["output_file"] = str(out_file)
    if args.json:
        print(json.dumps(output, indent=2, sort_keys=True))
    else:
        print(
            f"Parsed {len(events)} events from {input_path} "
            f"(frames_ok={stats['frames_ok']}, telemetry_v1_ok={stats['telemetry_v1_ok']}, "
            f"text_lines_ok={stats['text_lines_ok']}, crc_errors={stats['crc_errors']}, "
            f"packet_loss={stats['packet_loss_count']}, resyncs={stats['resync_count']})"
        )
    return 0


def _cmd_run_h01_h08(args: argparse.Namespace) -> int:
    if args.mode == "board":
        print(
            json.dumps(
                {
                    "status": GateStatus.BLOCKED_HARDWARE.value,
                    "reason": (
                        "run-h01-h08 --mode board refuses to generate synthetic data; "
                        "run capture against a connected board first and pass real captures/evidence."
                    ),
                },
                indent=2,
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 2
    mode_to_prov = {
        "mock": Provenance.MOCK,
        "simulation": Provenance.SIMULATION,
    }
    prov = mode_to_prov[args.mode]
    evidence = _load_evidence(args.evidence)
    runner = H01H08Runner(out_dir=args.out_dir, provenance=prov, seed=args.seed)
    report = runner.run_all(
        external_evidence=evidence,
        target_boots=args.boots,
        burnin_hours=args.burnin_hours,
        accelerated=args.accelerated,
    )
    payload = report.to_dict()
    print(json.dumps(payload, indent=2, sort_keys=True))
    if report.failed_gates:
        return 1
    return 0


def _cmd_verify_manifest(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    ok, effective, issues = verify_manifest(manifest, require_physical=args.require_physical)
    result = {
        "manifest": str(manifest_path),
        "integrity_ok": ok,
        "effective_physical_signoff": effective.value,
        "issues": issues,
    }
    print(json.dumps(result, indent=2, sort_keys=True))
    if not ok or effective == GateStatus.FAIL:
        return 1
    if args.require_physical and effective == GateStatus.BLOCKED_HARDWARE:
        return 2
    return 0


def build_parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="firmware.sensors.host.cli",
        description="HealthCare System FPGA Host UART Logger & H01-H08 Acceptance CLI",
    )
    sub = root.add_subparsers(dest="command", required=True)

    cap = sub.add_parser("capture", help="Capture UART stream from serial, replay file, or mock")
    src = cap.add_mutually_exclusive_group(required=True)
    src.add_argument("--port", help="Serial device path (requires pyserial)")
    src.add_argument("--replay", help="Binary capture file to replay")
    src.add_argument("--mock", action="store_true", help="Run deterministic mock capture")
    cap.add_argument("--baud", type=int, default=115200)
    cap.add_argument("--timeout", type=float, default=0.1)
    cap.add_argument("--duration", type=float, default=None)
    cap.add_argument("--chunk-size", type=int, default=256)
    cap.add_argument("--mode", choices=["auto", "binary", "text", "telemetry_v1"], default="auto")
    cap.add_argument("--provenance", choices=[p.value for p in Provenance], default=None)
    cap.add_argument("--out-dir", required=True, help="Output directory (outside repo)")
    cap.set_defaults(func=_cmd_capture)

    prs = sub.add_parser("parse", help="Parse a raw UART capture file")
    prs.add_argument("--input", required=True, help="Input binary/text capture file")
    prs.add_argument("--out-dir", default=None, help="Optional directory to write parsed_events.json")
    prs.add_argument("--mode", choices=["auto", "binary", "text", "telemetry_v1"], default="auto")
    prs.add_argument("--json", action="store_true", help="Emit full JSON output")
    prs.set_defaults(func=_cmd_parse)

    run = sub.add_parser("run-h01-h08", help="Run H01-H08 acceptance suite and emit signed manifest")
    run.add_argument("--mode", choices=["mock", "simulation", "board"], default="simulation")
    run.add_argument("--out-dir", required=True, help="Output directory (outside repo)")
    run.add_argument("--evidence", default=None, help="Optional JSON file with EvidenceRecord(s)")
    run.add_argument("--boots", type=int, default=20)
    run.add_argument("--burnin-hours", type=float, default=8.0)
    run.add_argument("--accelerated", action="store_true", default=True)
    run.add_argument("--no-accelerated", dest="accelerated", action="store_false")
    run.add_argument("--seed", type=int, default=42)
    run.set_defaults(func=_cmd_run_h01_h08)

    ver = sub.add_parser("verify-manifest", help="Verify H01-H08 manifest hash and provenance gates")
    ver.add_argument("--manifest", required=True, help="Path to h01_h08_manifest.json")
    ver.add_argument(
        "--require-physical",
        action="store_true",
        help="Return exit code 2 if physical sign-off is BLOCKED_HARDWARE",
    )
    ver.set_defaults(func=_cmd_verify_manifest)

    return root


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
