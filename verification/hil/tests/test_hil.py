"""Synthetic TEST_FIXTURE data only; these tests perform no board measurements."""
import copy
import csv
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from verification.hil.compare import capture_csv, compare, sha256, verify_raw_artifacts
from verification.hil.measurements import check_boot_roster, check_soak, latency_ticks, power_summary
from verification.hil.wire import CHANNELS, decode_sample, encode_csv, encode_sample, i2c_write

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("m,n,hex_expected", [
    ("EEG", -2048, "0000"), ("EEG", -1, "07ff"), ("EEG", 0, "0800"), ("EEG", 2047, "0fff"),
    ("ECG", -2048, "8000"), ("ECG", 2047, "8fff"),
    ("EMG", -32768, "aa800080"), ("EMG", -1, "aaffff00"),
    ("EMG", 0, "aa000000"), ("EMG", 32767, "aa7fff80")])
def test_wire_known_vectors(m, n, hex_expected):
    assert encode_sample(m, n).hex() == hex_expected
    assert decode_sample(m, bytes.fromhex(hex_expected)) == n


@pytest.mark.parametrize("m,n", [("EEG", -2049), ("ECG", 2048), ("EMG", -32769),
                                     ("EMG", 32768), ("EGG", 0), ("EEG", True)])
def test_wire_rejects_unrepresentable(m, n):
    with pytest.raises(ValueError):
        encode_sample(m, n)


@pytest.mark.parametrize("m,packet", [("EEG", "1000"), ("ECG", "ffff"), ("EEG", "000000"),
                                         ("EMG", "aa123400"), ("EMG", "00123426"), ("EMG", "aa12")])
def test_wire_rejects_corrupt(m, packet):
    with pytest.raises(ValueError):
        decode_sample(m, bytes.fromhex(packet))


def test_i2c_uses_7bit_address_and_valid_spo2():
    assert i2c_write(0, 98) == bytes.fromhex("900062")
    assert i2c_write(1, 72) == bytes.fromhex("900148")
    for reg, value in [(0, 101), (2, 0), (1, 256)]:
        with pytest.raises(ValueError):
            i2c_write(reg, value)


def write_stimulus(path, count=2048, modalities=CHANNELS):
    with path.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["modality", "epoch", "frame_id", "index", "sample"])
        for m in modalities:
            for i in range(count):
                writer.writerow([m, 0, 0, i, ((i*197) % 4096)-2048])


def test_stimulus_rejects_partial_frame_and_duplicate_index(tmp_path):
    path = tmp_path / "TEST_FIXTURE.csv"
    write_stimulus(path, 2047)
    with pytest.raises(ValueError, match="2048"):
        encode_csv(path)
    write_stimulus(path)
    text = path.read_text().replace("EEG,0,0,1,", "EEG,0,0,0,")
    path.write_text(text)
    with pytest.raises(ValueError, match="index"):
        encode_csv(path)


@pytest.fixture
def pair():
    expected = {"schema": "healthcare.oracle.v1", "evidence_kind": "SOFTWARE_ORACLE",
                "stimulus_sha256": "a"*64, "source_snapshot_sha256": "b"*64,
                "frames": [{"modality": "EEG", "epoch": 0, "frame_id": 0, "model_id": 0,
                            "weights_sha256": "c"*64, "samples": [0]*2048,
                            "spectrogram": [0]*1024, "class": 0}]}
    capture = copy.deepcopy(expected)
    capture.update(schema="healthcare.capture.v1", evidence_kind="TEST_FIXTURE",
                   provenance={"run_id": "TEST_FIXTURE", "capture_method": "synthetic pytest"})
    return expected, capture


def test_fixture_cannot_pass_as_board(pair):
    e, c = pair
    with pytest.raises(ValueError, match="fixture"):
        compare(e, c)
    result = compare(e, c, allow_fixture=True)
    assert result["status"] == "FIXTURE_MATCH" and result["l3_signoff"] is False
    c["evidence_kind"] = "BOARD_CAPTURE"  # Deliberately malformed negative fixture.
    with pytest.raises(ValueError, match="board_id"):
        compare(e, c)


def test_simulation_is_explicit_and_never_board_match(pair):
    e, c = pair
    c["evidence_kind"] = "SIMULATION_CAPTURE"
    with pytest.raises(ValueError, match="simulation"):
        compare(e, c)
    r = compare(e, c, allow_simulation=True)
    assert r["status"] == "SIMULATION_MATCH" and r["l3_signoff"] is False


@pytest.mark.parametrize("field,index", [("samples", 0), ("samples", 2047),
                                           ("spectrogram", 0), ("spectrogram", 1023), ("class", None),
                                           ("model_id", None), ("weights_sha256", None)])
def test_detects_exact_mutations(pair, field, index):
    e, c = pair
    if index is not None:
        c["frames"][0][field][index] = 1
    else:
        c["frames"][0][field] = "d"*64 if field == "weights_sha256" else 1
    r = compare(e, c, True)
    assert r["status"] == "MISMATCH"
    assert r["errors"][0]["field"] == field


@pytest.mark.parametrize("mutation", ["duplicate", "missing", "epoch", "short", "bool", "stale_source", "reorder"])
def test_capture_fails_closed(pair, mutation):
    e, c = pair
    if mutation == "duplicate":
        c["frames"].append(copy.deepcopy(c["frames"][0]))
    elif mutation == "missing":
        c["frames"] = []
    elif mutation == "epoch":
        c["frames"][0]["epoch"] = 1
    elif mutation == "short":
        c["frames"][0]["spectrogram"].pop()
    elif mutation == "bool":
        c["frames"][0]["class"] = True
    elif mutation == "stale_source":
        c["source_snapshot_sha256"] = "d"*64
    elif mutation == "reorder":
        extra = copy.deepcopy(c["frames"][0]); extra["frame_id"] = 1
        c["frames"].insert(0, extra)
    with pytest.raises(ValueError):
        compare(e, c, True)


def test_raw_capture_hash_and_path_guard(pair, tmp_path):
    _, c = pair
    raw = tmp_path / "TEST_FIXTURE.raw"
    raw.write_bytes(b"TEST_FIXTURE, not a board measurement")
    c["provenance"]["raw_artifacts"] = [{"path": raw.name, "sha256": sha256(raw)}]
    verify_raw_artifacts(c, tmp_path)
    raw.write_bytes(b"changed")
    with pytest.raises(ValueError, match="hash"):
        verify_raw_artifacts(c, tmp_path)
    c["provenance"]["raw_artifacts"][0]["path"] = "../escape"
    with pytest.raises(ValueError, match="inside"):
        verify_raw_artifacts(c, tmp_path)


def test_capture_csv_order_and_complete_roster(pair, tmp_path):
    e, c = pair
    path = tmp_path / "TEST_FIXTURE.csv"
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["modality", "epoch", "frame_id", "model_id", "weights_sha256", "stage", "index", "value"])
        for stage, values in [("samples", [0]*2048), ("spectrogram", [0]*1024), ("class", [0])]:
            for i, v in enumerate(values):
                w.writerow(["EEG", 0, 0, 0, "c"*64, stage, i, v])
    assert compare(e, capture_csv(path, c), True)["status"] == "FIXTURE_MATCH"
    path.write_text(path.read_text().replace(",spectrogram,1,0", ",spectrogram,0,0"))
    with pytest.raises(ValueError, match="index"):
        capture_csv(path, c)


def test_cli_mismatch_exit_and_no_clobber(pair, tmp_path):
    e, c = pair
    raw = tmp_path / "TEST_FIXTURE.raw"; raw.write_bytes(b"TEST_FIXTURE")
    c["provenance"]["raw_artifacts"] = [{"path": raw.name, "sha256": sha256(raw)}]
    c["frames"][0]["samples"][100] = 7
    ep, cp, report = [tmp_path / n for n in ("oracle.json", "TEST_FIXTURE.json", "report.json")]
    ep.write_text(json.dumps(e)); cp.write_text(json.dumps(c))
    cmd = [sys.executable, "-m", "verification.hil.compare", str(ep), str(cp), "--allow-fixture", "--out", str(report)]
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 1 and json.loads(report.read_text())["status"] == "MISMATCH"
    before = report.read_bytes()
    assert subprocess.run(cmd, cwd=ROOT, capture_output=True).returncode == 2
    assert report.read_bytes() == before


def test_cli_actual_wire_and_project_oracle(tmp_path):
    csv_path, wire, golden = [tmp_path / n for n in ("TEST_FIXTURE.csv", "wire.json", "oracle.json")]
    write_stimulus(csv_path)
    run = subprocess.run([sys.executable, "-m", "verification.hil.wire", str(csv_path), str(wire)], cwd=ROOT, capture_output=True)
    assert run.returncode == 0, run.stderr.decode()
    cmd = [sys.executable, "-m", "verification.hil.oracle", str(wire), "--out", str(golden),
           "--hamming", str(ROOT / "rtl/roms/hamming_coeff_rom.hex"),
           "--twiddle", str(ROOT / "rtl/roms/fft_twiddle_rom.hex"),
           "--source-snapshot-sha256", "f"*64]
    for m in CHANNELS:
        cmd.extend(["--" + m.lower() + "-weights", str(ROOT / ("ml/weights/" + m.lower() + "_weights.hex"))])
    run = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    oracle = json.loads(golden.read_text())
    assert len(oracle["frames"]) == 3
    assert all(len(f["spectrogram"]) == 1024 and 0 <= f["class"] < 6 for f in oracle["frames"])
    # Golden came from the existing STFT/CNN implementations, not case labels.
    stimulus = json.loads(wire.read_text())
    stimulus["samples"] = []  # unrelated top-level key cannot substitute wire samples
    stimulus["frames"][0]["samples"][0] += 1
    wire.write_text(json.dumps(stimulus))
    cmd[cmd.index(str(golden))] = str(tmp_path / "bad-oracle.json")
    run = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    assert run.returncode == 2 and "wire/samples mismatch" in run.stderr


def test_power_nonuniform_times_and_instrument_bound():
    # Analytic fixture: P = [2,4,4] W at t = [0,1,3] s => 3+8 = 11 J.
    rows = [{"t_ns": t*10**9, "voltage_v": 2., "current_a": i} for t, i in [(0, 1.), (1, 2.), (3, 2.)]]
    result = power_summary(rows, .01, .02, .001)
    assert result["energy_j"] == pytest.approx(11.)
    assert result["mean_power_w"] == pytest.approx(11/3)
    assert result["energy_instrument_bound_j"] > 0
    rows[1]["voltage_v"] = float("nan")
    with pytest.raises(ValueError):
        power_summary(rows, .01, .02)


def test_latency_uses_endpoints_not_doublecount():
    events = dict(zip(("first_sample", "last_sample", "frame_ready", "reserve", "model_ready",
                       "first_spec", "last_spec", "result", "decision", "display"),
                      (0, 1000, 1000, 1010, 1020, 1030, 1100, 1120, 1130, 2000)))
    result = latency_ticks(events, 50_000_000)
    assert result["last_sample_to_result"]["ticks"] == 120
    assert result["first_sample_to_display"]["ticks"] == 2000
    events["result"] = 100  # wrapped/reset tick is never silently repaired
    with pytest.raises(ValueError):
        latency_ticks(events, 50_000_000)


def heartbeat(t):
    return {"session_id": "TEST_FIXTURE", "monotonic_ns": t, "host_observed_reset_count": 0,
            "reset_journal_id": "TEST_FIXTURE", "reset_count_source": "HOST_OBSERVED_JOURNAL",
            "unexpected_drop": 0, "duplicate": 0, "reorder": 0, "error_count": 0,
            "monitor_unlock": 0, "logger_loss": 0, "nominal_rates_verified": True}


def test_soak_exact_elapsed_and_gap_boundary():
    end = 28800_000_000_000
    for offset, expected in [(-1, False), (0, True), (1, True)]:
        result = check_soak([heartbeat(0), heartbeat(end+offset)], end+1)
        assert result["duration_met"] is expected
        assert result["l3_signoff"] is False
    with pytest.raises(ValueError, match="gap"):
        check_soak([heartbeat(0), heartbeat(end)], end-1)
    with pytest.raises(ValueError):
        check_soak([heartbeat(0), heartbeat(end)], end, minimum_ns=1)
    bad = heartbeat(end); bad["host_observed_reset_count"] = 1
    with pytest.raises(ValueError, match="reset"):
        check_soak([heartbeat(0), bad], end)
    bad = heartbeat(end); bad["logger_loss"] = 1
    with pytest.raises(ValueError, match="logger_loss"):
        check_soak([heartbeat(0), bad], end)


@pytest.mark.parametrize("mutation", [None, "missing", "duplicate", "soft_reset", "failed", "short_off"])
def test_twenty_boot_roster(mutation):
    rows = [{"cold_boot_id": i, "power_off_monotonic_ns": (i*20)*10**9,
             "power_on_monotonic_ns": (i*20+10)*10**9, "rails_deenergized_confirmed": True,
             "status": "PASS", **{k: "TEST_FIXTURE_REFERENCE_ONLY" for k in
             ("power_trace", "programming_log", "calibration_log", "readback_log", "status_log")}}
            for i in range(1, 21)]
    if mutation == "missing": rows.pop()
    if mutation == "duplicate": rows[1]["cold_boot_id"] = 1
    if mutation == "soft_reset": rows[0]["rails_deenergized_confirmed"] = False
    if mutation == "failed": rows[0]["status"] = "FAIL"
    if mutation == "short_off": rows[0]["power_on_monotonic_ns"] -= 1
    if mutation:
        with pytest.raises(ValueError):
            check_boot_roster(rows, 10*10**9)
    else:
        assert check_boot_roster(rows, 10*10**9)["boots_checked"] == 20
