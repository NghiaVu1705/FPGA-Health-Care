"""Persistent host observations of board restarts, separate from telemetry anomalies.

SQLite transactions persist across host process restarts. This is NOT a retained
on-chip counter, and inferred telemetry rollback never increments reset counts.
"""
import argparse
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import uuid

from .compare import verify_raw_artifacts
from .wire import integer

KINDS = {"observed_reset", "observed_cold_boot", "reset_requested", "reset_candidate",
         "data_anomaly", "mode_change", "telemetry_baseline", "observation_resumed"}


def classify_transition(previous, current):
    """Classify host-tagged decoded packets. No branch confirms a physical reset."""
    if not isinstance(current, dict) or (previous is not None and not isinstance(previous, dict)):
        raise ValueError("current packet required; previous packet may be None")
    for row in (previous, current):
        if row is None:
            continue
        for field in ("run_id", "host_session_id"):
            if not isinstance(row[field], str) or not row[field]:
                raise ValueError("packet requires " + field)
        for field, hi in (("telemetry_sequence", 2**32-1), ("cycle_tick", 2**64-1), ("mode_epoch", 2**32-1)):
            integer(row[field], 0, hi, field)
    if previous is None:
        kind, reason = "telemetry_baseline", "first observation; earlier resets unknown"
    elif any(previous[f] != current[f] for f in ("run_id", "host_session_id")):
        kind, reason = "observation_resumed", "different run/host clock origin; continuity unknown"
    elif current["cycle_tick"] < previous["cycle_tick"]:
        kind, reason = "reset_candidate", "tick rollback; reset, stale/reordered capture or reconnect unresolved"
    elif current["cycle_tick"] == previous["cycle_tick"]:
        kind, reason = "data_anomaly", "duplicate/non-advancing telemetry tick"
    elif (current["telemetry_sequence"]-previous["telemetry_sequence"]) % 2**32 != 1:
        kind, reason = "data_anomaly", "sequence gap/duplicate/reorder; not proof of board reset"
    elif current["mode_epoch"] != previous["mode_epoch"]:
        kind, reason = "mode_change", "mode epoch changed; not a global reset counter"
    else:
        kind, reason = "CONTIGUOUS", "sequence advanced (including u32 wrap) and tick increased"
    return {"event_type": kind, "reason": reason, "reset_confirmed": False}


class ResetJournal:
    """One campaign/board/evidence kind per append-only event database.

    The caller records observations from external reset/power instrumentation.
    Retrying the same event_id is idempotent; reusing it with other data fails.
    Raw files are hash-checked, but their physical interpretation needs review.
    """
    def __init__(self, path, campaign_id, board_id, evidence_kind):
        if not campaign_id or not board_id or evidence_kind not in ("BOARD_CAPTURE", "TEST_FIXTURE"):
            raise ValueError("explicit campaign, board and evidence kind required")
        self.path = Path(path)
        self.identity = {"campaign_id": campaign_id, "board_id": board_id, "evidence_kind": evidence_kind}
        self.db = sqlite3.connect(str(self.path), timeout=10)
        self.db.execute("PRAGMA synchronous=FULL")
        try:
            with self.db:
                self.db.execute("CREATE TABLE IF NOT EXISTS identity (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)")
                self.db.execute("CREATE TABLE IF NOT EXISTS events (ordinal INTEGER PRIMARY KEY, event_id TEXT UNIQUE NOT NULL, event_type TEXT NOT NULL, host_session_id TEXT NOT NULL, monotonic_ns INTEGER NOT NULL, payload TEXT NOT NULL)")
                payload = json.dumps(dict(self.identity, reset_journal_id=str(uuid.uuid4())), sort_keys=True)
                self.db.execute("INSERT OR IGNORE INTO identity VALUES (1, ?)", (payload,))
                saved = json.loads(self.db.execute("SELECT payload FROM identity WHERE id=1").fetchone()[0])
                if any(saved.get(key) != value for key, value in self.identity.items()):
                    raise ValueError("journal identity mismatch; do not mix board/campaign/fixture")
                if not saved.get("reset_journal_id"):
                    raise ValueError("journal has no persistent identity")
                self.identity = saved
        except Exception:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def record(self, event):
        for field in ("event_id", "event_type", "run_id", "host_session_id", "utc", "reason"):
            if not isinstance(event.get(field), str) or not event[field]:
                raise ValueError("event requires nonempty " + field)
        if event["event_type"] not in KINDS:
            raise ValueError("unknown event type")
        if not event["utc"].endswith("Z"):
            raise ValueError("event UTC must end in Z")
        datetime.fromisoformat(event["utc"][:-1] + "+00:00")
        integer(event.get("monotonic_ns"), 0, 2**63-1, "host monotonic_ns")
        observed = event["event_type"] in ("observed_reset", "observed_cold_boot")
        if observed:
            if not isinstance(event.get("roster_ref"), str) or not event["roster_ref"]:
                raise ValueError("observed restart must reference run/boot roster")
            sources = {"power_trace"} if event["event_type"] == "observed_cold_boot" else {"reset_pin_trace", "power_trace", "gao_reset_trace"}
            if event.get("observation_source") not in sources:
                raise ValueError("reset requests/telemetry alone cannot confirm a physical restart")
            verify_raw_artifacts({"provenance": {"raw_artifacts": event.get("raw_artifacts", [])}}, self.path.parent)
        payload = json.dumps(event, sort_keys=True, separators=(",", ":"), allow_nan=False)
        with self.db:
            # Acquire the write lock before checking ID/time; concurrent writers serialize.
            self.db.execute("BEGIN IMMEDIATE")
            found = self.db.execute("SELECT payload FROM events WHERE event_id=?", (event["event_id"],)).fetchone()
            if found is not None:
                if found[0] != payload:
                    raise ValueError("event_id reused with different data")
                return self.summary()
            last = self.db.execute("SELECT MAX(monotonic_ns) FROM events WHERE host_session_id=?", (event["host_session_id"],)).fetchone()[0]
            if last is not None and event["monotonic_ns"] < last:
                raise ValueError("host monotonic time decreased; new clock origin needs new session ID")
            self.db.execute("INSERT INTO events(event_id,event_type,host_session_id,monotonic_ns,payload) VALUES (?,?,?,?,?)",
                            (event["event_id"], event["event_type"], event["host_session_id"], event["monotonic_ns"], payload))
        return self.summary()

    def summary(self):
        counts = dict(self.db.execute("SELECT event_type, COUNT(*) FROM events GROUP BY event_type"))
        return {"schema": "healthcare.host-reset-journal.v1", **self.identity,
                "host_observed_reset_count": counts.get("observed_reset", 0) + counts.get("observed_cold_boot", 0),
                "host_observed_cold_boot_count": counts.get("observed_cold_boot", 0),
                "event_counts": counts, "count_source": "HOST_OBSERVED_JOURNAL",
                "on_chip_retained_reset_count": None, "board_reset_count_verification": "PENDING",
                "coverage": "observed campaign events only; resets during monitoring gaps unknown",
                "l3_signoff": False}

    def events(self):
        return [json.loads(row[0]) for row in self.db.execute("SELECT payload FROM events ORDER BY ordinal")]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("record", "summary"))
    p.add_argument("journal", type=Path)
    p.add_argument("--campaign-id", required=True)
    p.add_argument("--board-id", required=True)
    p.add_argument("--evidence-kind", choices=("BOARD_CAPTURE", "TEST_FIXTURE"), required=True)
    p.add_argument("--event-json", type=Path)
    args = p.parse_args()
    journal = None
    try:
        if args.action == "summary" and not args.journal.is_file():
            raise ValueError("missing journal; do not interpret it as zero observed resets")
        if args.action == "record" and not args.event_json:
            raise ValueError("record requires --event-json")
        journal = ResetJournal(args.journal, args.campaign_id, args.board_id, args.evidence_kind)
        result = journal.record(json.loads(args.event_json.read_text())) if args.action == "record" else journal.summary()
        print(json.dumps(result, indent=2))
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as e:
        p.exit(2, "host reset journal error: {}\n".format(e))
    finally:
        if journal is not None:
            journal.close()


if __name__ == "__main__":
    main()
