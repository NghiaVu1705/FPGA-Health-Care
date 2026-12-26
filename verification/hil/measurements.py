"""Offline calculations on supplied measurements, never a board-run generator."""
import math

from .wire import integer


def latency_ticks(events, clock_hz):
    """Same-domain extended ticks only; report endpoint differences, no phase sum."""
    integer(clock_hz, 1, 10**12, "clock_hz")
    required = ("first_sample", "last_sample", "frame_ready", "reserve", "model_ready",
                "first_spec", "last_spec", "result", "decision", "display")
    for key in required:
        integer(events[key], 0, 2**64-1, key)
    pairs = {"acquisition": ("first_sample", "last_sample"),
             "queue_wait": ("frame_ready", "reserve"),
             "reservation_to_result": ("reserve", "result"),
             "last_sample_to_result": ("last_sample", "result"),
             "first_sample_to_display": ("first_sample", "display"),
             "decision_to_display": ("decision", "display"),
             "spec_stream_span": ("first_spec", "last_spec")}
    # STFT and CNN can overlap. These are causality checks, not disjoint phases.
    chains = [("first_sample", "last_sample", "frame_ready", "reserve", "result", "decision", "display"),
              ("reserve", "model_ready", "first_spec", "last_spec", "result")]
    for chain in chains:
        if any(events[a] > events[b] for a, b in zip(chain, chain[1:])):
            raise ValueError("non-causal or wrapped timestamp sequence")
    return {name: {"ticks": events[b] - events[a], "seconds": (events[b] - events[a]) / clock_hz}
            for name, (a, b) in pairs.items()}


def power_summary(samples, u_voltage_v, u_current_a, timebase_fraction=0.0):
    """Trapezoid integral of V*I, nonuniform times; conservative instrument bounds.

    samples: [{t_ns: integer, voltage_v: number, current_a: number}, ...]
    Accuracy inputs are absolute bounds, not standard deviations. This function
    does not claim a confidence interval or account for unobserved transients.
    """
    bounds = (u_voltage_v, u_current_a, timebase_fraction)
    if any(not math.isfinite(x) or x < 0 for x in bounds) or timebase_fraction >= 1:
        raise ValueError("invalid uncertainty bounds")
    if len(samples) < 2:
        raise ValueError("at least two power samples required")
    values = []
    for row in samples:
        t = integer(row["t_ns"], 0, 2**64-1, "t_ns")
        v, i = row["voltage_v"], row["current_a"]
        if not math.isfinite(v) or not math.isfinite(i) or v < 0 or i < 0:
            raise ValueError("power samples require finite nonnegative V and I")
        error = abs(v)*u_current_a + abs(i)*u_voltage_v + u_voltage_v*u_current_a
        values.append((t, v*i, error))
    energy = error_energy = 0.0
    for a, b in zip(values, values[1:]):
        if b[0] <= a[0]:
            raise ValueError("power timestamps must strictly increase")
        dt = (b[0]-a[0])*1e-9
        energy += dt*(a[1]+b[1])/2
        error_energy += dt*(a[2]+b[2])/2
    duration = (values[-1][0]-values[0][0])*1e-9
    return {"duration_s": duration, "energy_j": energy, "mean_power_w": energy/duration,
            "sampled_peak_power_w": max(p[1] for p in values),
            "energy_instrument_bound_j": error_energy + timebase_fraction*(energy+error_energy),
            "mean_power_instrument_bound_w": error_energy/duration,
            "excluded_uncertainty": "sampling bandwidth, missed transients, probe loading, idle subtraction"}


def check_soak(heartbeats, max_gap_ns, minimum_ns=28800_000_000_000):
    """Audit an uninterrupted interval of supplied host-monotonic observations.

    This validates elapsed time/continuity only, not signal accounting or L3.
    Session identity is a host clock origin, not the FPGA resettable tick.
    """
    integer(max_gap_ns, 1, 2**64-1, "max_gap_ns")
    integer(minimum_ns, 28800_000_000_000, 2**64-1, "minimum_ns")
    if len(heartbeats) < 2:
        raise ValueError("missing soak observations")
    session = heartbeats[0]["session_id"]
    if not isinstance(session, str) or not session:
        raise ValueError("host monotonic session identity required")
    prev = None
    initial_reset = heartbeats[0].get("host_observed_reset_count")
    journal_id = heartbeats[0].get("reset_journal_id")
    if not isinstance(journal_id, str) or not journal_id:
        raise ValueError("persistent host reset journal identity required")
    for row in heartbeats:
        integer(row["monotonic_ns"], 0, 2**64-1, "monotonic_ns")
        integer(row.get("host_observed_reset_count"), 0, 2**63-1, "host_observed_reset_count")
        if row.get("reset_count_source") != "HOST_OBSERVED_JOURNAL" or row.get("reset_journal_id") != journal_id:
            raise ValueError("reset count must come from the same persistent host journal")
        if row["session_id"] != session or row["host_observed_reset_count"] != initial_reset:
            raise ValueError("soak interrupted by host/board reset")
        for field in ("unexpected_drop", "duplicate", "reorder", "error_count", "monitor_unlock", "logger_loss"):
            if integer(row[field], 0, 2**32-1, field) != 0:
                raise ValueError("nonzero soak fault: " + field)
        if row["nominal_rates_verified"] is not True:
            raise ValueError("nominal wire rates not verified")
        if prev is not None and not 0 < row["monotonic_ns"] - prev <= max_gap_ns:
            raise ValueError("nonmonotonic time or unobserved soak gap")
        prev = row["monotonic_ns"]
    elapsed = heartbeats[-1]["monotonic_ns"] - heartbeats[0]["monotonic_ns"]
    return {"elapsed_ns": elapsed, "minimum_ns": minimum_ns, "duration_met": elapsed >= minimum_ns,
            "reset_journal_id": journal_id, "host_observed_reset_count": initial_reset,
            "reset_count_source": "HOST_OBSERVED_JOURNAL", "board_reset_count_verification": "PENDING",
            "on_chip_retained_reset_count": None,
            "scope": "supplied observations only; raw evidence and conservation need review", "l3_signoff": False}


def check_boot_roster(rows, minimum_off_ns):
    """Check 20 ordered cold boots; raw rail/programmer/readback logs reviewed separately."""
    integer(minimum_off_ns, 1, 2**64-1, "minimum_off_ns from verified discharge profile")
    if len(rows) != 20 or [r["cold_boot_id"] for r in rows] != list(range(1, 21)):
        raise ValueError("requires ordered boot IDs 1..20, without gaps or duplicates")
    previous_on = None
    for r in rows:
        integer(r["cold_boot_id"], 1, 20, "cold_boot_id")
        off = integer(r["power_off_monotonic_ns"], 0, 2**64-1, "power off")
        on = integer(r["power_on_monotonic_ns"], 0, 2**64-1, "power on")
        if on-off < minimum_off_ns or (previous_on is not None and off <= previous_on):
            raise ValueError("invalid cold boot ordering/discharge interval")
        previous_on = on
        if r["rails_deenergized_confirmed"] is not True or r["status"] != "PASS":
            raise ValueError("unverified cold boot or failed/not-run attempt")
        for field in ("power_trace", "programming_log", "calibration_log", "readback_log", "status_log"):
            if not isinstance(r[field], str) or not r[field]:
                raise ValueError("missing boot evidence reference: " + field)
    return {"boots_checked": 20, "roster_complete": True, "l3_signoff": False,
            "scope": "supplied roster only; physical authenticity and raw hashes need review"}


def main():
    import argparse
    import json
    from pathlib import Path
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("kind", choices=("latency", "power", "soak", "boots"))
    p.add_argument("input_json", type=Path)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    try:
        data = json.loads(args.input_json.read_text())
        if data["evidence_kind"] not in ("BOARD_CAPTURE", "TEST_FIXTURE"):
            raise ValueError("explicit evidence_kind required")
        if args.kind == "latency":
            result = latency_ticks(data["events"], data["clock_hz"])
        elif args.kind == "power":
            result = power_summary(data["samples"], data["u_voltage_v"], data["u_current_a"], data["timebase_fraction"])
        elif args.kind == "soak":
            result = check_soak(data["heartbeats"], data["max_gap_ns"])
        else:
            result = check_boot_roster(data["boots"], data["minimum_off_ns"])
        report = {"evidence_kind": data["evidence_kind"], "calculation": args.kind, "l3_signoff": False, "result": result}
        code = 1 if result.get("duration_met") is False else 0
        with args.out.open("x", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
            f.write("\n")
        print(json.dumps(report))
        raise SystemExit(code)
    except (ValueError, KeyError, TypeError, OSError) as e:
        p.exit(2, "measurement input error: {}\n".format(e))


if __name__ == "__main__":
    main()
