"""H01-H08 physical/bench acceptance suite framework with strict provenance gating.

Hard rule: Never claim MOCK or SIMULATION results as physical board measurements.
Physical-board-dependent gates report BLOCKED_HARDWARE when no genuine
PHYSICAL_MEASUREMENT / BOARD_CAPTURE evidence is supplied, and FAIL if forged
provenance metadata is detected.

Note: Never connect sensor electrodes to a real human during H01-H08 validation;
use calibrated bench phantoms, signal generators, or digital simulators only.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import struct
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from .protocol_parser import (
    MsgType,
    ParsedEvent,
    Provenance,
    ResetEvent,
    StreamParser,
    encode_binary_frame,
    encode_text_event,
)
from .uart_logger import MemoryTransport, ResetJournal, UartLogger


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _canonical_sha256(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class GateStatus(str, Enum):
    """Acceptance gate verdict."""

    PASS = "PASS"
    FAIL = "FAIL"
    BLOCKED_HARDWARE = "BLOCKED_HARDWARE"
    SKIP = "SKIP"


_SIM_MODE_TOKENS = ("mock", "sim", "simulation", "simulated", "synthetic", "accelerated", "replay")

# Nominal sampling rates for H07 cadence checks (bench/phantom/simulator only).
NOMINAL_SENSOR_RATES_HZ: Dict[str, float] = {
    "EEG": 256.0,
    "ECG": 500.0,
    "EMG": 1000.0,
    "SPO2": 1.0,
    "TEMP": 1.0,
}

# Nominal power rail bounds for H01 physical measurement checks.
DEFAULT_RAIL_BOUNDS: Dict[str, Tuple[float, float]] = {
    "3v3_v": (3.135, 3.465),
    "1v8_v": (1.710, 1.890),
    "1v2_v": (1.140, 1.260),
}


@dataclass
class EvidenceRecord:
    """External or captured evidence bound to an acceptance gate."""

    gate_id: str
    provenance: Provenance
    source_mode: str
    measured_at_utc: str = field(default_factory=_utc_now_iso)
    instrument: Optional[str] = None
    claimed_provenance: Optional[str] = None
    metrics: Dict[str, Any] = field(default_factory=dict)
    artifact_sha256: Optional[str] = None
    notes: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "gate_id": self.gate_id,
            "provenance": self.provenance.value,
            "source_mode": self.source_mode,
            "measured_at_utc": self.measured_at_utc,
            "instrument": self.instrument,
            "claimed_provenance": self.claimed_provenance,
            "metrics": dict(self.metrics),
            "artifact_sha256": self.artifact_sha256,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "EvidenceRecord":
        prov_raw = data.get("provenance", "")
        provenance = Provenance(prov_raw)
        return cls(
            gate_id=str(data["gate_id"]),
            provenance=provenance,
            source_mode=str(data.get("source_mode", "")),
            measured_at_utc=str(data.get("measured_at_utc", _utc_now_iso())),
            instrument=data.get("instrument"),
            claimed_provenance=data.get("claimed_provenance"),
            metrics=dict(data.get("metrics", {})),
            artifact_sha256=data.get("artifact_sha256"),
            notes=str(data.get("notes", "")),
        )


@dataclass
class GateResult:
    """Outcome of a single acceptance gate (H01..H08)."""

    gate_id: str
    name: str
    status: GateStatus
    provenance: Provenance
    checks: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    metrics: Dict[str, Any] = field(default_factory=dict)
    reasons: List[str] = field(default_factory=list)
    evidence_hash: str = ""
    timestamp_utc: str = field(default_factory=_utc_now_iso)
    physical_gate_status: Optional[GateStatus] = None

    def finalize_hash(self) -> "GateResult":
        payload = {
            "gate_id": self.gate_id,
            "name": self.name,
            "status": self.status.value,
            "provenance": self.provenance.value,
            "checks": self.checks,
            "metrics": self.metrics,
            "reasons": self.reasons,
            "physical_gate_status": self.physical_gate_status.value if self.physical_gate_status else None,
        }
        self.evidence_hash = _canonical_sha256(payload)
        return self

    def to_dict(self) -> Dict[str, Any]:
        return {
            "gate_id": self.gate_id,
            "name": self.name,
            "status": self.status.value,
            "provenance": self.provenance.value,
            "checks": self.checks,
            "metrics": self.metrics,
            "reasons": self.reasons,
            "evidence_hash": self.evidence_hash,
            "timestamp_utc": self.timestamp_utc,
            "physical_gate_status": (
                self.physical_gate_status.value if self.physical_gate_status is not None else None
            ),
        }


@dataclass
class H01H08Report:
    """Aggregated H01-H08 run report and signed manifest."""

    run_id: str
    mode: str
    provenance: Provenance
    generated_at_utc: str
    gates: Dict[str, GateResult]
    physical_signoff_status: GateStatus
    logic_checks_passed: bool
    blocked_hardware_gates: List[str]
    failed_gates: List[str]
    manifest_sha256: str = ""

    def to_dict(self) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            "schema": "healthcare.h01_h08.manifest.v1",
            "run_id": self.run_id,
            "mode": self.mode,
            "provenance": self.provenance.value,
            "generated_at_utc": self.generated_at_utc,
            "physical_signoff_status": self.physical_signoff_status.value,
            "logic_checks_passed": self.logic_checks_passed,
            "blocked_hardware_gates": list(self.blocked_hardware_gates),
            "failed_gates": list(self.failed_gates),
            "gates": {k: v.to_dict() for k, v in sorted(self.gates.items())},
        }
        body["manifest_sha256"] = self.manifest_sha256 or _canonical_sha256(body)
        return body


def _validate_provenance_integrity(record: EvidenceRecord) -> List[str]:
    """Detect invalid, forged, or self-contradictory provenance metadata."""
    errors: List[str] = []
    if record.claimed_provenance is not None:
        if record.claimed_provenance != record.provenance.value:
            errors.append(
                f"{record.gate_id}: provenance mismatch "
                f"(actual={record.provenance.value}, claimed={record.claimed_provenance})"
            )
    effective_claim = record.claimed_provenance or record.provenance.value
    source_lower = record.source_mode.strip().lower()
    is_sim_source = any(tok in source_lower for tok in _SIM_MODE_TOKENS)
    if effective_claim in (Provenance.PHYSICAL_MEASUREMENT.value, Provenance.BOARD_CAPTURE.value):
        if is_sim_source:
            errors.append(
                f"{record.gate_id}: forged provenance — source_mode={record.source_mode!r} "
                f"cannot claim {effective_claim}"
            )
    if effective_claim == Provenance.PHYSICAL_MEASUREMENT.value:
        if not record.instrument or not record.instrument.strip():
            errors.append(
                f"{record.gate_id}: PHYSICAL_MEASUREMENT requires non-empty instrument metadata"
            )
    return errors


def _manifest_body_without_hash(manifest: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in manifest.items() if k != "manifest_sha256"}


def verify_manifest(
    manifest: Dict[str, Any], require_physical: bool = False
) -> Tuple[bool, GateStatus, List[str]]:
    """Verify H01-H08 manifest integrity and provenance sign-off rules.

    Returns (hash_and_schema_ok, effective_signoff_status, issues).
    """
    issues: List[str] = []
    if manifest.get("schema") != "healthcare.h01_h08.manifest.v1":
        issues.append(f"unexpected schema: {manifest.get('schema')!r}")
        return (False, GateStatus.FAIL, issues)

    expected_hash = manifest.get("manifest_sha256", "")
    computed_hash = _canonical_sha256(_manifest_body_without_hash(manifest))
    if not expected_hash or expected_hash != computed_hash:
        issues.append(f"manifest_sha256 mismatch (expected={expected_hash!r}, computed={computed_hash!r})")
        return (False, GateStatus.FAIL, issues)

    gates = manifest.get("gates", {})
    required_ids = [f"H0{i}" for i in range(1, 9)]
    missing = [gid for gid in required_ids if gid not in gates]
    if missing:
        issues.append(f"missing required gates: {missing}")
        return (False, GateStatus.FAIL, issues)

    any_fail = False
    any_blocked = False
    for gid in required_ids:
        g = gates[gid]
        try:
            prov = Provenance(g["provenance"])
            status = GateStatus(g["status"])
        except Exception as exc:
            issues.append(f"{gid}: invalid provenance/status enum: {exc}")
            return (False, GateStatus.FAIL, issues)

        if status == GateStatus.FAIL:
            any_fail = True
            issues.append(f"{gid}: status=FAIL ({g.get('reasons', [])})")
        elif status == GateStatus.BLOCKED_HARDWARE:
            any_blocked = True
            issues.append(f"{gid}: status=BLOCKED_HARDWARE")

        # Hard physical sign-off enforcement for H01..H07.
        if gid == "H01":
            phys_rail = g.get("checks", {}).get("rail_voltage_current", {})
            rail_prov = phys_rail.get("provenance")
            rail_status = phys_rail.get("status")
            if rail_status == GateStatus.PASS.value:
                if rail_prov != Provenance.PHYSICAL_MEASUREMENT.value:
                    issues.append(
                        f"H01: rail_voltage_current PASS requires PHYSICAL_MEASUREMENT, got {rail_prov!r}"
                    )
                    return (False, GateStatus.FAIL, issues)
                if not str(phys_rail.get("instrument") or "").strip():
                    issues.append(
                        "H01: rail_voltage_current PASS requires non-empty instrument metadata"
                    )
                    return (False, GateStatus.FAIL, issues)
            if rail_prov != Provenance.PHYSICAL_MEASUREMENT.value:
                any_blocked = True
        elif gid in ("H02", "H03", "H04", "H05", "H06", "H07"):
            if prov in (Provenance.MOCK, Provenance.SIMULATION):
                any_blocked = True
            if gid == "H04":
                metrics = g.get("metrics", {})
                if prov == Provenance.BOARD_CAPTURE and (
                    metrics.get("accelerated") or float(metrics.get("wall_clock_duration_s", 0.0)) < 28800.0
                ):
                    issues.append(
                        "H04: BOARD_CAPTURE burn-in cannot be accelerated or < 28800s wall-clock"
                    )
                    return (False, GateStatus.FAIL, issues)

    claimed_signoff = manifest.get("physical_signoff_status")
    if any_fail:
        effective = GateStatus.FAIL
    elif any_blocked:
        effective = GateStatus.BLOCKED_HARDWARE
    else:
        effective = GateStatus.PASS

    if claimed_signoff == GateStatus.PASS.value and effective != GateStatus.PASS:
        issues.append(
            f"manifest claims physical_signoff_status=PASS, but enforced verdict is {effective.value}"
        )
        return (False, GateStatus.FAIL, issues)

    if require_physical and effective != GateStatus.PASS:
        return (True, effective, issues)
    return (True, effective, issues)


class H01H08Runner:
    """Executes H01-H08 acceptance checks with honest provenance separation."""

    def __init__(
        self,
        out_dir: Optional[Union[str, Path]] = None,
        provenance: Provenance = Provenance.SIMULATION,
        seed: int = 42,
    ) -> None:
        self.out_dir = (
            Path(out_dir)
            if out_dir is not None
            else Path(tempfile.gettempdir()) / "healthcare_h01_h08"
        )
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.provenance = provenance
        self.rng = random.Random(seed)

    def run_h01(
        self,
        boot_stream: bytes,
        physical_evidence: Optional[EvidenceRecord] = None,
        rail_bounds: Optional[Dict[str, Tuple[float, float]]] = None,
    ) -> GateResult:
        """H01: Power-rail & clock/boot banner sanity check."""
        bounds = rail_bounds or DEFAULT_RAIL_BOUNDS
        parser = StreamParser(mode="auto")
        events = parser.feed(boot_stream, host_monotonic_s=0.0)
        boot_events = [e for e in events if e.reset_event is not None]
        banner_ok = len(boot_events) >= 1 and bool(boot_events[0].reset_event.build_id)
        checks: Dict[str, Dict[str, Any]] = {
            "boot_banner_parse": {
                "status": GateStatus.PASS.value if banner_ok else GateStatus.FAIL.value,
                "provenance": self.provenance.value,
                "build_id": boot_events[0].reset_event.build_id if boot_events else None,
                "boot_event_count": len(boot_events),
            }
        }
        reasons: List[str] = []
        if not banner_ok:
            reasons.append("missing valid boot banner with build_id")

        rail_status = GateStatus.BLOCKED_HARDWARE
        rail_prov = Provenance.PHYSICAL_MEASUREMENT
        rail_metrics: Dict[str, Any] = {}
        if physical_evidence is None:
            checks["rail_voltage_current"] = {
                "status": GateStatus.BLOCKED_HARDWARE.value,
                "provenance": self.provenance.value,
                "reason": "no PHYSICAL_MEASUREMENT rail evidence supplied",
            }
            reasons.append("power-rail voltage/current requires PHYSICAL_MEASUREMENT evidence")
        else:
            prov_errors = _validate_provenance_integrity(physical_evidence)
            if prov_errors:
                rail_status = GateStatus.FAIL
                rail_prov = physical_evidence.provenance
                reasons.extend(prov_errors)
                checks["rail_voltage_current"] = {
                    "status": GateStatus.FAIL.value,
                    "provenance": physical_evidence.provenance.value,
                    "errors": prov_errors,
                }
            elif physical_evidence.provenance != Provenance.PHYSICAL_MEASUREMENT:
                rail_status = GateStatus.FAIL
                rail_prov = physical_evidence.provenance
                msg = (
                    f"H01: rail_voltage_current requires PHYSICAL_MEASUREMENT, "
                    f"got {physical_evidence.provenance.value}"
                )
                reasons.append(msg)
                checks["rail_voltage_current"] = {
                    "status": GateStatus.FAIL.value,
                    "provenance": physical_evidence.provenance.value,
                    "errors": [msg],
                }
            else:
                rail_metrics = dict(physical_evidence.metrics)
                out_of_bounds: List[str] = []
                for rail_name, (lo, hi) in bounds.items():
                    if rail_name not in rail_metrics:
                        out_of_bounds.append(f"missing {rail_name}")
                    else:
                        val = float(rail_metrics[rail_name])
                        if not (lo <= val <= hi):
                            out_of_bounds.append(f"{rail_name}={val}V outside [{lo}, {hi}]")
                if "current_ma" in rail_metrics and float(rail_metrics["current_ma"]) <= 0:
                    out_of_bounds.append(f"invalid current_ma={rail_metrics['current_ma']}")
                if out_of_bounds:
                    rail_status = GateStatus.FAIL
                    reasons.extend(out_of_bounds)
                else:
                    rail_status = GateStatus.PASS
                checks["rail_voltage_current"] = {
                    "status": rail_status.value,
                    "provenance": physical_evidence.provenance.value,
                    "instrument": physical_evidence.instrument,
                    "measurements": rail_metrics,
                    "errors": out_of_bounds,
                }

        if not banner_ok or rail_status == GateStatus.FAIL:
            overall = GateStatus.FAIL
        elif rail_status == GateStatus.BLOCKED_HARDWARE:
            overall = GateStatus.BLOCKED_HARDWARE
        else:
            overall = GateStatus.PASS

        return GateResult(
            gate_id="H01",
            name="Power-Rail & Clock/Boot Banner Sanity",
            status=overall,
            provenance=rail_prov if rail_status == GateStatus.PASS else self.provenance,
            checks=checks,
            metrics={"boot_events": len(boot_events), **rail_metrics},
            reasons=reasons,
            physical_gate_status=rail_status,
        ).finalize_hash()

    def run_h02(
        self,
        stream_bytes: bytes,
        expected_loopback_payloads: Optional[Sequence[bytes]] = None,
        min_frames: int = 10,
    ) -> GateResult:
        """H02: Peripheral/host link connectivity & framing integrity."""
        parser = StreamParser(mode="binary")
        events = parser.feed(stream_bytes, host_monotonic_s=0.0)
        stats = parser.stats()
        loopback_ok = True
        loopback_checked = 0
        if expected_loopback_payloads is not None:
            loopback_rx = [e.payload for e in events if e.msg_type == MsgType.LOOPBACK.value]
            loopback_checked = len(expected_loopback_payloads)
            loopback_ok = loopback_rx == list(expected_loopback_payloads)

        checks = {
            "framing_integrity": {
                "status": GateStatus.PASS.value if (
                    stats.frames_ok >= min_frames
                    and stats.crc_errors == 0
                    and stats.packet_loss_count == 0
                ) else GateStatus.FAIL.value,
                "frames_ok": stats.frames_ok,
                "crc_errors": stats.crc_errors,
                "packet_loss_count": stats.packet_loss_count,
            },
            "loopback_parity": {
                "status": GateStatus.PASS.value if loopback_ok else GateStatus.FAIL.value,
                "checked": loopback_checked,
            },
        }
        reasons: List[str] = []
        if stats.frames_ok < min_frames:
            reasons.append(f"frames_ok={stats.frames_ok} < min_frames={min_frames}")
        if stats.crc_errors != 0:
            reasons.append(f"crc_errors={stats.crc_errors} != 0")
        if stats.packet_loss_count != 0:
            reasons.append(f"packet_loss_count={stats.packet_loss_count} != 0")
        if not loopback_ok:
            reasons.append("loopback payload mismatch")

        status = GateStatus.PASS if not reasons else GateStatus.FAIL
        phys = status if self.provenance in (Provenance.BOARD_CAPTURE, Provenance.PHYSICAL_MEASUREMENT) else GateStatus.BLOCKED_HARDWARE
        return GateResult(
            gate_id="H02",
            name="Peripheral/Host Link Connectivity & Framing Integrity",
            status=status,
            provenance=self.provenance,
            checks=checks,
            metrics=stats.to_dict(),
            reasons=reasons,
            physical_gate_status=phys,
        ).finalize_hash()

    def run_h03(
        self,
        boot_stream: bytes,
        target_boots: int = 20,
        max_boot_latency_ms: float = 5000.0,
    ) -> GateResult:
        """H03: 20x Cold-Boot Reliability Campaign via ResetJournal."""
        journal_path = self.out_dir / "h03_reset_journal.jsonl"
        if journal_path.exists():
            journal_path.unlink()
        transport = MemoryTransport([boot_stream], name="h03", provenance=self.provenance)
        logger = UartLogger(
            transport=transport,
            out_dir=self.out_dir / "h03_capture",
            parser=StreamParser(mode="auto"),
            provenance=self.provenance,
        )
        session = logger.run(stop_on_eof=True)
        jsum = session["reset_journal"]

        reasons: List[str] = []
        if jsum["cold_boot_count"] < target_boots:
            reasons.append(f"cold_boot_count={jsum['cold_boot_count']} < {target_boots}")
        if jsum["unexpected_reset_count"] != 0:
            reasons.append(f"unexpected_reset_count={jsum['unexpected_reset_count']}")
        if not jsum["build_id_consistent"]:
            reasons.append(f"inconsistent build_ids={jsum['build_ids']}")
        if not jsum["chip_id_consistent"]:
            reasons.append(f"inconsistent chip_ids={jsum['chip_ids']}")
        max_lat = jsum["max_boot_latency_ms"]
        if max_lat is not None and max_lat > max_boot_latency_ms:
            reasons.append(f"max_boot_latency_ms={max_lat} > {max_boot_latency_ms}")

        status = GateStatus.PASS if not reasons else GateStatus.FAIL
        phys = status if self.provenance in (Provenance.BOARD_CAPTURE, Provenance.PHYSICAL_MEASUREMENT) else GateStatus.BLOCKED_HARDWARE
        return GateResult(
            gate_id="H03",
            name=f"{target_boots}x Cold-Boot Reliability Campaign",
            status=status,
            provenance=self.provenance,
            checks={
                "boot_count": {"status": GateStatus.PASS.value if jsum["cold_boot_count"] >= target_boots else GateStatus.FAIL.value, "count": jsum["cold_boot_count"], "target": target_boots},
                "id_consistency": {"status": GateStatus.PASS.value if (jsum["build_id_consistent"] and jsum["chip_id_consistent"]) else GateStatus.FAIL.value, "build_ids": jsum["build_ids"], "chip_ids": jsum["chip_ids"]},
                "boot_latency": {"status": GateStatus.PASS.value if (max_lat is None or max_lat <= max_boot_latency_ms) else GateStatus.FAIL.value, "max_ms": max_lat, "limit_ms": max_boot_latency_ms},
                "unexpected_resets": {"status": GateStatus.PASS.value if jsum["unexpected_reset_count"] == 0 else GateStatus.FAIL.value, "count": jsum["unexpected_reset_count"]},
            },
            metrics=jsum,
            reasons=reasons,
            physical_gate_status=phys,
        ).finalize_hash()

    def run_h04(
        self,
        stream_bytes: bytes,
        target_duration_s: float = 28800.0,
        wall_clock_duration_s: float = 0.0,
        accelerated: bool = True,
        expected_frame_period_us: Optional[float] = None,
        max_drift_ppm: float = 100.0,
        max_loss_rate: float = 0.0,
    ) -> GateResult:
        """H04: 8-Hour Continuous Burn-In Stability Runner."""
        parser = StreamParser(mode="auto")
        events = parser.feed(stream_bytes, host_monotonic_s=0.0)
        stats = parser.stats()
        frames = [e for e in events if e.event_type == "frame" and e.timestamp_us is not None]
        span_s = 0.0
        drift_ppm = 0.0
        max_buf_pct = 0.0
        if len(frames) >= 2:
            t0 = int(frames[0].timestamp_us or 0)
            t1 = int(frames[-1].timestamp_us or 0)
            span_s = (t1 - t0) / 1_000_000.0
            if expected_frame_period_us is not None and len(frames) > 1:
                expected_span_us = expected_frame_period_us * (len(frames) - 1)
                if expected_span_us > 0:
                    drift_ppm = abs((t1 - t0) - expected_span_us) / expected_span_us * 1_000_000.0
        for ev in events:
            if "buf_pct" in ev.fields and isinstance(ev.fields["buf_pct"], (int, float)):
                max_buf_pct = max(max_buf_pct, float(ev.fields["buf_pct"]))

        total_expected = stats.frames_ok + stats.packet_loss_count
        loss_rate = (stats.packet_loss_count / total_expected) if total_expected > 0 else 0.0
        unexpected_resets = sum(
            1
            for e in events
            if e.reset_event is not None and e.reset_event.reason in ("wdt_reset", "brownout", "unknown")
        )

        reasons: List[str] = []
        if span_s < target_duration_s:
            reasons.append(f"timestamp_span_s={span_s:.3f} < target_duration_s={target_duration_s:.3f}")
        if stats.crc_errors != 0:
            reasons.append(f"crc_errors={stats.crc_errors} != 0")
        if loss_rate > max_loss_rate:
            reasons.append(f"loss_rate={loss_rate:.6f} > {max_loss_rate:.6f}")
        if unexpected_resets != 0:
            reasons.append(f"unexpected_resets={unexpected_resets} != 0")
        if drift_ppm > max_drift_ppm:
            reasons.append(f"timestamp_drift_ppm={drift_ppm:.2f} > {max_drift_ppm:.2f}")
        if max_buf_pct > 90.0:
            reasons.append(f"max_buffer_occupancy_pct={max_buf_pct:.1f} > 90.0")

        is_real_burnin = (
            self.provenance == Provenance.BOARD_CAPTURE
            and not accelerated
            and wall_clock_duration_s >= target_duration_s
        )
        status = GateStatus.PASS if not reasons else GateStatus.FAIL
        phys = status if is_real_burnin else GateStatus.BLOCKED_HARDWARE

        return GateResult(
            gate_id="H04",
            name="8-Hour Continuous Burn-In Stability",
            status=status,
            provenance=self.provenance,
            checks={
                "duration_span": {"status": GateStatus.PASS.value if span_s >= target_duration_s else GateStatus.FAIL.value, "span_s": span_s, "target_s": target_duration_s, "accelerated": accelerated},
                "loss_and_crc": {"status": GateStatus.PASS.value if (loss_rate <= max_loss_rate and stats.crc_errors == 0) else GateStatus.FAIL.value, "loss_rate": loss_rate, "crc_errors": stats.crc_errors},
                "unexpected_resets": {"status": GateStatus.PASS.value if unexpected_resets == 0 else GateStatus.FAIL.value, "count": unexpected_resets},
                "timestamp_drift": {"status": GateStatus.PASS.value if drift_ppm <= max_drift_ppm else GateStatus.FAIL.value, "drift_ppm": round(drift_ppm, 3), "limit_ppm": max_drift_ppm},
                "buffer_health": {"status": GateStatus.PASS.value if max_buf_pct <= 90.0 else GateStatus.FAIL.value, "max_buf_pct": max_buf_pct},
            },
            metrics={
                "accelerated": accelerated,
                "timestamp_span_s": span_s,
                "wall_clock_duration_s": wall_clock_duration_s,
                "frames_ok": stats.frames_ok,
                "packet_loss_count": stats.packet_loss_count,
                "loss_rate": loss_rate,
                "crc_errors": stats.crc_errors,
                "unexpected_resets": unexpected_resets,
                "timestamp_drift_ppm": round(drift_ppm, 3),
                "max_buffer_occupancy_pct": max_buf_pct,
            },
            reasons=reasons,
            physical_gate_status=phys,
        ).finalize_hash()

    def run_h05(
        self,
        captured_vectors: Sequence[int],
        reference_vectors: Sequence[int],
        max_abs_err: int = 0,
    ) -> GateResult:
        """H05: Golden Reference Vector Parity."""
        cap = list(captured_vectors)
        ref = list(reference_vectors)
        cap_sha = hashlib.sha256(json.dumps(cap).encode("utf-8")).hexdigest()
        ref_sha = hashlib.sha256(json.dumps(ref).encode("utf-8")).hexdigest()

        reasons: List[str] = []
        mismatches = 0
        worst_err = 0
        if len(cap) != len(ref):
            reasons.append(f"length mismatch: captured={len(cap)} reference={len(ref)}")
        else:
            for c, r in zip(cap, ref):
                err = abs(int(c) - int(r))
                if err > worst_err:
                    worst_err = err
                if err > max_abs_err:
                    mismatches += 1
            if mismatches > 0:
                reasons.append(f"mismatches={mismatches}, max_abs_err={worst_err} > {max_abs_err}")

        status = GateStatus.PASS if not reasons else GateStatus.FAIL
        phys = status if self.provenance in (Provenance.BOARD_CAPTURE, Provenance.PHYSICAL_MEASUREMENT) else GateStatus.BLOCKED_HARDWARE
        return GateResult(
            gate_id="H05",
            name="Golden Reference Vector Parity",
            status=status,
            provenance=self.provenance,
            checks={
                "vector_parity": {
                    "status": status.value,
                    "sample_count": len(ref),
                    "mismatches": mismatches,
                    "max_abs_err": worst_err,
                    "tolerance": max_abs_err,
                    "exact_hash_match": cap_sha == ref_sha,
                }
            },
            metrics={
                "captured_sha256": cap_sha,
                "reference_sha256": ref_sha,
                "mismatches": mismatches,
                "max_abs_err": worst_err,
            },
            reasons=reasons,
            physical_gate_status=phys,
        ).finalize_hash()

    def run_h06(
        self,
        expected_crc_errors: int = 2,
        expected_lost_packets: int = 4,
        expected_duplicates: int = 1,
    ) -> GateResult:
        """H06: Fault Injection — CRC corruption, burst loss, dup & disconnect/reconnect."""
        parser = StreamParser(mode="binary", disconnect_timeout_s=1.0)
        events: List[ParsedEvent] = []

        # Clean baseline frames 0..2
        for seq in range(3):
            events.extend(
                parser.feed(
                    encode_binary_frame(MsgType.HEARTBEAT, seq, seq * 10_000, b"ok"),
                    host_monotonic_s=seq * 0.01,
                )
            )
        # 1) Inject garbage prefix + 1 single-bit CRC error (seq 3) + 1 multi-byte CRC error (seq 4)
        bad_single = bytearray(encode_binary_frame(MsgType.HEARTBEAT, 3, 30_000, b"sbit"))
        bad_single[10] ^= 0x01
        bad_multi = bytearray(encode_binary_frame(MsgType.HEARTBEAT, 4, 40_000, b"mbad"))
        bad_multi[6] ^= 0xFF
        bad_multi[12] ^= 0xAA
        events.extend(parser.feed(b"\xDE\xAD\xBE" + bytes(bad_single) + bytes(bad_multi), host_monotonic_s=0.04))

        # 2) Duplicate of seq 2
        events.extend(
            parser.feed(
                encode_binary_frame(MsgType.HEARTBEAT, 2, 20_000, b"ok"),
                host_monotonic_s=0.05,
            )
        )

        # 3) Burst loss: jump from seq 2 -> seq 7 (missing 3, 4, 5, 6 = 4 frames)
        events.extend(
            parser.feed(
                encode_binary_frame(MsgType.HEARTBEAT, 7, 70_000, b"after_burst"),
                host_monotonic_s=0.06,
            )
        )

        # 4) Cable disconnect (silence timeout) -> reconnect
        timeout_ev = parser.check_timeout(host_monotonic_s=2.5)
        if timeout_ev is not None:
            events.append(timeout_ev)
        for seq in (8, 9):
            events.extend(
                parser.feed(
                    encode_binary_frame(MsgType.HEARTBEAT, seq, seq * 10_000 + 2_500_000, b"rec"),
                    host_monotonic_s=2.6 + (seq - 8) * 0.01,
                )
            )

        stats = parser.stats()
        reasons: List[str] = []
        if stats.crc_errors != expected_crc_errors:
            reasons.append(f"crc_errors={stats.crc_errors} != {expected_crc_errors}")
        if stats.packet_loss_count != expected_lost_packets:
            reasons.append(f"packet_loss_count={stats.packet_loss_count} != {expected_lost_packets}")
        if stats.duplicate_count != expected_duplicates:
            reasons.append(f"duplicate_count={stats.duplicate_count} != {expected_duplicates}")
        if stats.disconnect_count != 1:
            reasons.append(f"disconnect_count={stats.disconnect_count} != 1")
        if stats.reconnect_count != 1:
            reasons.append(f"reconnect_count={stats.reconnect_count} != 1")
        if stats.recovery_count < 2:
            reasons.append(f"recovery_count={stats.recovery_count} < 2")

        status = GateStatus.PASS if not reasons else GateStatus.FAIL
        phys = status if self.provenance in (Provenance.BOARD_CAPTURE, Provenance.PHYSICAL_MEASUREMENT) else GateStatus.BLOCKED_HARDWARE
        return GateResult(
            gate_id="H06",
            name="Fault Injection & Disconnect/Reconnect Recovery",
            status=status,
            provenance=self.provenance,
            checks={
                "crc_detection": {"status": GateStatus.PASS.value if stats.crc_errors == expected_crc_errors else GateStatus.FAIL.value, "detected": stats.crc_errors},
                "burst_loss": {"status": GateStatus.PASS.value if stats.packet_loss_count == expected_lost_packets else GateStatus.FAIL.value, "lost": stats.packet_loss_count, "max_burst": stats.max_burst_loss},
                "duplicate_detection": {"status": GateStatus.PASS.value if stats.duplicate_count == expected_duplicates else GateStatus.FAIL.value, "duplicates": stats.duplicate_count},
                "disconnect_reconnect": {"status": GateStatus.PASS.value if (stats.disconnect_count == 1 and stats.reconnect_count == 1) else GateStatus.FAIL.value, "disconnects": stats.disconnect_count, "reconnects": stats.reconnect_count},
                "resync_recovery": {"status": GateStatus.PASS.value if stats.recovery_count >= 2 else GateStatus.FAIL.value, "resync_count": stats.resync_count, "recovery_count": stats.recovery_count},
            },
            metrics=stats.to_dict(),
            reasons=reasons,
            physical_gate_status=phys,
        ).finalize_hash()

    def run_h07(
        self,
        channel_timestamps_us: Dict[str, Sequence[int]],
        channel_flags: Optional[Dict[str, Sequence[int]]] = None,
        rate_tol_pct: float = 2.0,
        max_jitter_us: float = 2000.0,
    ) -> GateResult:
        """H07: Sensor acquisition cadence & timestamp jitter check (phantom/simulator only)."""
        flags_map = channel_flags or {}
        checks: Dict[str, Dict[str, Any]] = {}
        reasons: List[str] = []
        metrics: Dict[str, Any] = {}

        for ch, nominal_hz in NOMINAL_SENSOR_RATES_HZ.items():
            ts = list(channel_timestamps_us.get(ch, []))
            ch_flags = list(flags_map.get(ch, []))
            clip_cnt = sum(1 for f in ch_flags if f & 0x01)
            disc_cnt = sum(1 for f in ch_flags if f & 0x02)
            if len(ts) < 2:
                checks[ch] = {
                    "status": GateStatus.FAIL.value,
                    "reason": "insufficient timestamps",
                    "sample_count": len(ts),
                }
                reasons.append(f"{ch}: insufficient timestamps ({len(ts)})")
                continue
            deltas = [ts[i] - ts[i - 1] for i in range(1, len(ts))]
            mean_dt = sum(deltas) / len(deltas)
            measured_hz = (1_000_000.0 / mean_dt) if mean_dt > 0 else 0.0
            err_pct = abs(measured_hz - nominal_hz) / nominal_hz * 100.0
            nominal_dt = 1_000_000.0 / nominal_hz
            jitter_us = max(abs(d - nominal_dt) for d in deltas)
            ok = (err_pct <= rate_tol_pct) and (jitter_us <= max_jitter_us)
            if not ok:
                reasons.append(
                    f"{ch}: rate={measured_hz:.3f}Hz (nom={nominal_hz}Hz, err={err_pct:.2f}%), "
                    f"max_jitter={jitter_us:.1f}us"
                )
            checks[ch] = {
                "status": GateStatus.PASS.value if ok else GateStatus.FAIL.value,
                "nominal_hz": nominal_hz,
                "measured_hz": round(measured_hz, 4),
                "rate_error_pct": round(err_pct, 4),
                "max_jitter_us": round(jitter_us, 2),
                "sample_count": len(ts),
                "clip_count": clip_cnt,
                "disconnect_flag_count": disc_cnt,
            }
            metrics[f"{ch}_hz"] = round(measured_hz, 4)
            metrics[f"{ch}_max_jitter_us"] = round(jitter_us, 2)
            metrics[f"{ch}_clip_count"] = clip_cnt
            metrics[f"{ch}_disconnect_flag_count"] = disc_cnt

        status = GateStatus.PASS if not reasons else GateStatus.FAIL
        phys = status if self.provenance in (Provenance.BOARD_CAPTURE, Provenance.PHYSICAL_MEASUREMENT) else GateStatus.BLOCKED_HARDWARE
        return GateResult(
            gate_id="H07",
            name="Sensor Acquisition Cadence & Timestamp Jitter Check",
            status=status,
            provenance=self.provenance,
            checks=checks,
            metrics=metrics,
            reasons=reasons,
            physical_gate_status=phys,
        ).finalize_hash()

    def run_h08(
        self,
        gates_h01_h07: Dict[str, GateResult],
        extra_evidence: Optional[Sequence[EvidenceRecord]] = None,
    ) -> GateResult:
        """H08: End-to-End Evidence Manifest & Sign-Off Gate."""
        reasons: List[str] = []
        checks: Dict[str, Dict[str, Any]] = {}
        blocked: List[str] = []
        failed: List[str] = []

        for gid in [f"H0{i}" for i in range(1, 8)]:
            if gid not in gates_h01_h07:
                failed.append(gid)
                reasons.append(f"missing gate {gid}")
                checks[gid] = {"status": GateStatus.FAIL.value, "reason": "missing"}
                continue
            res = gates_h01_h07[gid]
            if res.status == GateStatus.FAIL:
                failed.append(gid)
                reasons.append(f"{gid} failed: {res.reasons}")
            if res.physical_gate_status != GateStatus.PASS:
                blocked.append(gid)
            checks[gid] = {
                "status": res.status.value,
                "provenance": res.provenance.value,
                "physical_gate_status": (
                    res.physical_gate_status.value if res.physical_gate_status else GateStatus.BLOCKED_HARDWARE.value
                ),
                "evidence_hash": res.evidence_hash,
            }

        for rec in (extra_evidence or []):
            errs = _validate_provenance_integrity(rec)
            if errs:
                failed.append(rec.gate_id)
                reasons.extend(errs)
                checks[f"evidence_{rec.gate_id}"] = {
                    "status": GateStatus.FAIL.value,
                    "errors": errs,
                }

        if failed:
            status = GateStatus.FAIL
            phys_status = GateStatus.FAIL
        elif blocked:
            status = GateStatus.BLOCKED_HARDWARE
            phys_status = GateStatus.BLOCKED_HARDWARE
            reasons.append(
                f"physical sign-off blocked: gates lacking physical/board evidence = {blocked}"
            )
        else:
            status = GateStatus.PASS
            phys_status = GateStatus.PASS

        return GateResult(
            gate_id="H08",
            name="End-to-End Evidence Manifest & Sign-Off Gate",
            status=status,
            provenance=self.provenance,
            checks=checks,
            metrics={
                "blocked_hardware_gates": sorted(set(blocked)),
                "failed_gates": sorted(set(failed)),
                "evaluated_gate_count": len(gates_h01_h07),
            },
            reasons=reasons,
            physical_gate_status=phys_status,
        ).finalize_hash()

    def build_simulated_inputs(
        self, target_boots: int = 20, burnin_hours: float = 8.0
    ) -> Dict[str, Any]:
        """Build deterministic synthetic UART/sensor inputs for MOCK/SIMULATION CI runs."""
        # H01 single boot banner
        h01_boot = encode_text_event(
            {"reason": "cold_boot", "BUILD": "0x20261226", "CHIP": "0xAE350001", "boot_latency_ms": 142.5},
            timestamp_us=142_500,
            tag="AE350 HealthCare SoC HCV2 ready",
        )
        # H02 link frames + loopback
        loopback_payloads = [f"LB{i:02d}".encode("ascii") for i in range(5)]
        h02_stream = bytearray()
        seq = 0
        for i in range(10):
            h02_stream.extend(encode_binary_frame(MsgType.HEARTBEAT, seq, seq * 10_000, b"hb"))
            seq += 1
        for lp in loopback_payloads:
            h02_stream.extend(encode_binary_frame(MsgType.LOOPBACK, seq, seq * 10_000, lp))
            seq += 1
        # H03 20x cold boots
        h03_stream = bytearray()
        for i in range(target_boots):
            lat = 120.0 + (i % 5) * 4.2
            h03_stream.extend(
                encode_text_event(
                    {"reason": "cold_boot", "BUILD": "0x20261226", "CHIP": "0xAE350001", "boot_latency_ms": round(lat, 2)},
                    timestamp_us=int(lat * 1000),
                    tag=f"BOOT cycle={i + 1}",
                )
            )
        # H04 accelerated 8h burn-in (virtual 28800s span in 1s virtual frame steps -> 28801 samples would be bulky; use 60s steps)
        total_s = burnin_hours * 3600.0
        step_s = 60.0
        count = int(total_s // step_s) + 1
        h04_stream = bytearray()
        for i in range(count):
            ts_us = int(i * step_s * 1_000_000)
            payload = struct.pack("<II", i, int(25 + (i % 20)))
            h04_stream.extend(encode_binary_frame(MsgType.TELEMETRY, i % 65536, ts_us, payload))
        # H05 golden vectors
        ref_vectors = [int(round(1000 * math.sin(2 * math.pi * i / 32))) for i in range(64)]
        # H07 cadence timestamps
        ch_ts: Dict[str, List[int]] = {}
        ch_flags: Dict[str, List[int]] = {}
        for ch, hz in NOMINAL_SENSOR_RATES_HZ.items():
            period_us = 1_000_000.0 / hz
            n = 20 if hz >= 10.0 else 6
            ch_ts[ch] = [int(round(i * period_us + (self.rng.uniform(-50, 50) if hz >= 10 else 0))) for i in range(n)]
            ch_flags[ch] = [0] * n
        # Inject one benign flag count sample on ECG to exercise accounting
        ch_flags["ECG"][3] = 0x01  # clip flag
        return {
            "h01_boot": h01_boot,
            "h02_stream": bytes(h02_stream),
            "h02_loopback": loopback_payloads,
            "h03_stream": bytes(h03_stream),
            "h04_stream": bytes(h04_stream),
            "h04_expected_period_us": step_s * 1_000_000.0,
            "h04_target_duration_s": total_s,
            "h05_ref": ref_vectors,
            "h05_cap": list(ref_vectors),
            "h07_ts": ch_ts,
            "h07_flags": ch_flags,
        }

    def run_all(
        self,
        external_evidence: Optional[Sequence[EvidenceRecord]] = None,
        target_boots: int = 20,
        burnin_hours: float = 8.0,
        accelerated: bool = True,
        run_id: Optional[str] = None,
    ) -> H01H08Report:
        """Run full H01-H08 suite and persist signed manifest JSON.

        Refuses to synthesize mock inputs under BOARD_CAPTURE/PHYSICAL_MEASUREMENT.
        """
        if self.provenance in (Provenance.BOARD_CAPTURE, Provenance.PHYSICAL_MEASUREMENT):
            raise ValueError(
                f"Cannot run synthetic H01-H08 inputs with provenance={self.provenance.value}; "
                "use MOCK/SIMULATION or supply captured board streams to individual gate methods."
            )
        ev_by_gate: Dict[str, EvidenceRecord] = {}
        for rec in (external_evidence or []):
            ev_by_gate[rec.gate_id] = rec

        sim = self.build_simulated_inputs(target_boots=target_boots, burnin_hours=burnin_hours)
        gates: Dict[str, GateResult] = {}
        gates["H01"] = self.run_h01(sim["h01_boot"], physical_evidence=ev_by_gate.get("H01"))
        gates["H02"] = self.run_h02(sim["h02_stream"], expected_loopback_payloads=sim["h02_loopback"])
        gates["H03"] = self.run_h03(sim["h03_stream"], target_boots=target_boots)
        gates["H04"] = self.run_h04(
            sim["h04_stream"],
            target_duration_s=sim["h04_target_duration_s"],
            wall_clock_duration_s=0.0 if accelerated else sim["h04_target_duration_s"],
            accelerated=accelerated,
            expected_frame_period_us=sim["h04_expected_period_us"],
        )
        gates["H05"] = self.run_h05(sim["h05_cap"], sim["h05_ref"])
        gates["H06"] = self.run_h06()
        gates["H07"] = self.run_h07(sim["h07_ts"], channel_flags=sim["h07_flags"])
        gates["H08"] = self.run_h08(gates, extra_evidence=external_evidence)

        h08 = gates["H08"]
        logic_ok = all(
            gates[gid].status != GateStatus.FAIL
            for gid in ("H01", "H02", "H03", "H04", "H05", "H06", "H07")
        )
        report = H01H08Report(
            run_id=run_id or f"h01_h08_{self.provenance.value.lower()}",
            mode="accelerated_sim" if accelerated else "realtime",
            provenance=self.provenance,
            generated_at_utc=_utc_now_iso(),
            gates=gates,
            physical_signoff_status=h08.physical_gate_status or GateStatus.BLOCKED_HARDWARE,
            logic_checks_passed=logic_ok,
            blocked_hardware_gates=list(h08.metrics.get("blocked_hardware_gates", [])),
            failed_gates=list(h08.metrics.get("failed_gates", [])),
        )
        manifest_dict = report.to_dict()
        report.manifest_sha256 = manifest_dict["manifest_sha256"]

        manifest_path = self.out_dir / "h01_h08_manifest.json"
        manifest_path.write_text(
            json.dumps(manifest_dict, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        return report
