"""Synthetic TEST_FIXTURE observations only; no physical reset measurements."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from verification.hil.measurements import check_soak
from verification.hil.reset_journal import ResetJournal, classify_transition

ROOT = Path(__file__).resolve().parents[3]


def open_journal(path):
    return ResetJournal(path, "TEST_FIXTURE_campaign", "TEST_FIXTURE_board", "TEST_FIXTURE")


def event(kind="data_anomaly", event_id="event_1", tick=100, **extra):
    return dict(event_id=event_id, event_type=kind, run_id="TEST_FIXTURE_run",
                host_session_id="TEST_FIXTURE_session", utc="2026-09-10T00:00:00Z",
                monotonic_ns=tick, reason="TEST_FIXTURE synthetic observation", **extra)


def observation(tmp_path, kind="observed_reset", event_id="reset_1", tick=200):
    raw = tmp_path / "TEST_FIXTURE_power.txt"
    raw.write_text("TEST_FIXTURE only; this is not an instrument capture\n")
    return event(kind, event_id, tick, roster_ref="TEST_FIXTURE_roster:1",
                 observation_source="power_trace", raw_artifacts=[
                     dict(path=raw.name, sha256=hashlib.sha256(raw.read_bytes()).hexdigest())])


def packet(seq=8, tick=100, epoch=0, session="s1", run="r1"):
    return dict(telemetry_sequence=seq, cycle_tick=tick, mode_epoch=epoch,
                host_session_id=session, run_id=run)


@pytest.mark.parametrize("previous,current,kind", [
    (None, packet(), "telemetry_baseline"),
    (packet(), packet(9, 200), "CONTIGUOUS"),
    (packet(2**32-1), packet(0, 200), "CONTIGUOUS"),
    (packet(), packet(10, 200), "data_anomaly"),
    (packet(), packet(8, 100), "data_anomaly"),
    (packet(), packet(0, 0), "reset_candidate"),
    (packet(), packet(7, 99), "reset_candidate"),
    (packet(), packet(9, 200, epoch=1), "mode_change"),
    (packet(), packet(0, 0, session="s2"), "observation_resumed"),
    (packet(), packet(0, 0, run="r2"), "observation_resumed"),
])
def test_transitions_never_confirm_physical_reset(previous, current, kind):
    result = classify_transition(previous, current)
    assert result["event_type"] == kind
    assert result["reset_confirmed"] is False


def test_persistent_counts_idempotency_and_host_session_restart(tmp_path):
    path = tmp_path / "TEST_FIXTURE.sqlite"
    reset = observation(tmp_path)
    j = open_journal(path)
    for i, kind in enumerate(("data_anomaly", "reset_candidate", "reset_requested", "mode_change")):
        assert j.record(event(kind, kind, i))["host_observed_reset_count"] == 0
    first = j.record(reset)
    assert first["host_observed_reset_count"] == 1
    assert j.record(reset)["host_observed_reset_count"] == 1
    j.close()
    j = open_journal(path)
    assert j.summary()["reset_journal_id"] == first["reset_journal_id"]
    cold = observation(tmp_path, "observed_cold_boot", "boot_1", 1)
    cold["host_session_id"] = "new_host_clock_origin"
    result = j.record(cold)
    assert result["host_observed_reset_count"] == 2
    assert result["host_observed_cold_boot_count"] == 1
    assert result["on_chip_retained_reset_count"] is None
    assert result["board_reset_count_verification"] == "PENDING" and not result["l3_signoff"]
    assert len(j.events()) == 6
    j.close()


@pytest.mark.parametrize("mutation", ["no_roster", "no_artifact", "bad_hash", "telemetry_source", "reset_request_source", "empty_file"])
def test_restart_requires_external_evidence_references(tmp_path, mutation):
    e = observation(tmp_path)
    if mutation == "no_roster": del e["roster_ref"]
    if mutation == "no_artifact": e["raw_artifacts"] = []
    if mutation == "bad_hash": e["raw_artifacts"][0]["sha256"] = "0" * 64
    if mutation == "telemetry_source": e["observation_source"] = "telemetry"
    if mutation == "reset_request_source": e["observation_source"] = "host_reset_command"
    if mutation == "empty_file": (tmp_path / e["raw_artifacts"][0]["path"]).write_bytes(b"")
    j = open_journal(tmp_path / "TEST_FIXTURE.sqlite")
    with pytest.raises(ValueError): j.record(e)
    assert j.summary()["host_observed_reset_count"] == 0
    j.close()


def test_reset_pin_observation_is_not_cold_boot(tmp_path):
    e = observation(tmp_path, "observed_cold_boot")
    e["observation_source"] = "reset_pin_trace"
    j = open_journal(tmp_path / "TEST_FIXTURE.sqlite")
    with pytest.raises(ValueError, match="physical restart"): j.record(e)
    j.close()


def test_conflicting_event_id_and_backwards_host_time_do_not_append(tmp_path):
    j = open_journal(tmp_path / "TEST_FIXTURE.sqlite")
    j.record(event())
    with pytest.raises(ValueError, match="event_id"): j.record(event(tick=101))
    with pytest.raises(ValueError, match="monotonic"): j.record(event(event_id="other", tick=99))
    assert len(j.events()) == 1
    j.close()


@pytest.mark.parametrize("args", [("other", "TEST_FIXTURE_board", "TEST_FIXTURE"),
                                 ("TEST_FIXTURE_campaign", "other", "TEST_FIXTURE"),
                                 ("TEST_FIXTURE_campaign", "TEST_FIXTURE_board", "BOARD_CAPTURE")])
def test_journal_rejects_cross_campaign_board_and_evidence_kind(tmp_path, args):
    path = tmp_path / "TEST_FIXTURE.sqlite"
    open_journal(path).close()
    with pytest.raises(ValueError, match="identity mismatch"):
        ResetJournal(path, *args)


def test_concurrent_retry_of_one_event_is_counted_once(tmp_path):
    path = tmp_path / "TEST_FIXTURE.sqlite"
    e = observation(tmp_path)
    open_journal(path).close()
    def write_once(_):
        j = open_journal(path)
        try: return j.record(e)["host_observed_reset_count"]
        finally: j.close()
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(write_once, range(4))) == [1, 1, 1, 1]
    j = open_journal(path)
    assert len(j.events()) == 1
    j.close()


def test_cli_persists_across_processes_and_missing_summary_fails(tmp_path):
    path = tmp_path / "TEST_FIXTURE.sqlite"
    base = [sys.executable, "-m", "verification.hil.reset_journal"]
    flags = [str(path), "--campaign-id", "TEST_FIXTURE_campaign", "--board-id", "TEST_FIXTURE_board",
             "--evidence-kind", "TEST_FIXTURE"]
    missing = subprocess.run(base + ["summary"] + flags, cwd=ROOT, capture_output=True, text=True)
    assert missing.returncode == 2 and not path.exists()
    ef = tmp_path / "TEST_FIXTURE_event.json"
    ef.write_text(json.dumps(observation(tmp_path)))
    added = subprocess.run(base + ["record"] + flags + ["--event-json", str(ef)], cwd=ROOT, capture_output=True, text=True)
    assert added.returncode == 0, added.stderr
    reopened = subprocess.run(base + ["summary"] + flags, cwd=ROOT, capture_output=True, text=True)
    assert reopened.returncode == 0, reopened.stderr
    assert json.loads(added.stdout) == json.loads(reopened.stdout)
    assert json.loads(reopened.stdout)["host_observed_reset_count"] == 1


def heartbeat(t, **extra):
    return dict(session_id="s", monotonic_ns=t, host_observed_reset_count=0,
                reset_journal_id="TEST_FIXTURE_persistent_id", reset_count_source="HOST_OBSERVED_JOURNAL",
                unexpected_drop=0, duplicate=0, reorder=0, error_count=0,
                monitor_unlock=0, logger_loss=0, nominal_rates_verified=True, **extra)


@pytest.mark.parametrize("mutation", ["legacy_counter", "on_chip_claim", "journal_switch", "observed_reset", "anomaly"])
def test_soak_requires_unchanged_host_journal_and_anomaly_free_interval(mutation):
    end = 28_800_000_000_000
    start, stop = heartbeat(0), heartbeat(end)
    if mutation == "legacy_counter":
        del stop["host_observed_reset_count"]
        stop["reset_count"] = 0
    if mutation == "on_chip_claim": stop["reset_count_source"] = "ON_CHIP_RETAINED"
    if mutation == "journal_switch": stop["reset_journal_id"] = "different"
    if mutation == "observed_reset": stop["host_observed_reset_count"] = 1
    if mutation == "anomaly": stop["reorder"] = 1
    with pytest.raises(ValueError): check_soak([start, stop], end)


def test_soak_result_does_not_close_board_reset_requirement():
    end = 28_800_000_000_000
    result = check_soak([heartbeat(0), heartbeat(end)], end)
    assert result["duration_met"] is True
    assert result["host_observed_reset_count"] == 0
    assert result["reset_journal_id"] == "TEST_FIXTURE_persistent_id"
    assert result["on_chip_retained_reset_count"] is None
    assert result["board_reset_count_verification"] == "PENDING" and not result["l3_signoff"]
