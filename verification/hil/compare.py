"""Strict offline samples/STFT/class comparator; a match is not L3 sign-off."""
import argparse
import csv
import hashlib
import json
from pathlib import Path

from .wire import CHANNELS, integer


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def digest(value, name):
    if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError("{} must be lowercase SHA256 hex".format(name))


def frames_checked(data):
    frames = data["frames"]
    if not isinstance(frames, list) or not frames:
        raise ValueError("empty frame roster")
    seen, order = set(), {c: [] for c in CHANNELS}
    for f in frames:
        m = f["modality"]
        if m not in CHANNELS:
            raise ValueError("invalid modality")
        for field in ("epoch", "frame_id", "model_id"):
            integer(f[field], 0, 2**32-1, field)
        digest(f["weights_sha256"], "weights_sha256")
        key = (m, f["epoch"], f["frame_id"])
        if key in seen:
            raise ValueError("duplicate frame: {}".format(key))
        seen.add(key)
        order[m].append(key[1:])
        for field, count, lo, hi in (("samples", 2048, -32768, 32767), ("spectrogram", 1024, 0, 127)):
            values = f[field]
            if not isinstance(values, list) or len(values) != count:
                raise ValueError("{} needs exactly {} values".format(field, count))
            for value in values:
                integer(value, lo, hi, field)
        if m != "EMG" and any(not -2048 <= n <= 2047 for n in f["samples"]):
            raise ValueError("SPI samples outside ADC12 range")
        integer(f["class"], 0, 5, "class")
    for keys in order.values():
        if keys != sorted(keys):
            raise ValueError("frame/epoch reorder within modality")
    return {(f["modality"], f["epoch"], f["frame_id"]): f for f in frames}


def verify_raw_artifacts(data, root):
    refs = data["provenance"]["raw_artifacts"]
    if not isinstance(refs, list) or not refs:
        raise ValueError("raw capture artifacts are required")
    root = Path(root).resolve()
    for ref in refs:
        digest(ref["sha256"], "raw artifact hash")
        path = (root / ref["path"]).resolve()
        if not path.is_relative_to(root):
            raise ValueError("raw artifact must stay inside capture directory")
        if not path.is_file() or not path.stat().st_size or sha256(path) != ref["sha256"]:
            raise ValueError("missing, empty or hash-mismatched raw artifact: {}".format(path))


def compare(expected, captured, allow_fixture=False, allow_simulation=False):
    if expected["schema"] != "healthcare.oracle.v1" or expected["evidence_kind"] != "SOFTWARE_ORACLE":
        raise ValueError("expected input must be a software oracle")
    if captured["schema"] != "healthcare.capture.v1":
        raise ValueError("unknown capture schema")
    kind = captured["evidence_kind"]
    if kind not in ("BOARD_CAPTURE", "TEST_FIXTURE", "SIMULATION_CAPTURE") or (kind == "TEST_FIXTURE" and not allow_fixture):
        raise ValueError("real board capture required; fixture explicitly opt-in")
    if kind == "SIMULATION_CAPTURE" and not allow_simulation:
        raise ValueError("simulation capture requires explicit opt-in")
    for field in ("stimulus_sha256", "source_snapshot_sha256"):
        digest(expected[field], field)
        if captured[field] != expected[field]:
            raise ValueError("provenance mismatch: {}".format(field))
    provenance = captured["provenance"]
    if not provenance.get("run_id") or not provenance.get("capture_method"):
        raise ValueError("capture run/method required")
    if kind == "BOARD_CAPTURE":
        from datetime import datetime
        for field in ("board_id", "operator", "captured_at_utc"):
            if not provenance.get(field):
                raise ValueError("missing {}".format(field))
        date = provenance["captured_at_utc"]
        if not isinstance(date, str) or not date.endswith("Z"):
            raise ValueError("captured_at_utc requires RFC3339 UTC ending Z")
        datetime.fromisoformat(date[:-1] + "+00:00")
        digest(provenance["bitstream_sha256"], "bitstream_sha256")
        digest(provenance["board_profile_sha256"], "board_profile_sha256")
        if provenance.get("board_profile_status") != "VERIFIED":
            raise ValueError("board profile not verified")
    exp, got = frames_checked(expected), frames_checked(captured)
    if set(exp) != set(got):
        raise ValueError("frame roster mismatch: missing={}, extra={}".format(sorted(set(exp)-set(got)), sorted(set(got)-set(exp))))
    errors = []
    for key, e in exp.items():
        g = got[key]
        for field in ("model_id", "weights_sha256", "class"):
            if e[field] != g[field]:
                errors.append({"frame": key, "field": field, "expected": e[field], "actual": g[field]})
        for field in ("samples", "spectrogram"):
            mismatches = [i for i, (a, b) in enumerate(zip(e[field], g[field])) if a != b]
            if mismatches:
                i = mismatches[0]
                errors.append({"frame": key, "field": field, "count": len(mismatches), "first_index": i,
                               "expected": e[field][i], "actual": g[field][i]})
    success = {"TEST_FIXTURE": "FIXTURE_MATCH", "SIMULATION_CAPTURE": "SIMULATION_MATCH", "BOARD_CAPTURE": "BOARD_DATA_MATCH"}
    return {"schema": "healthcare.comparison.v1", "scope": "offline samples/STFT/class/tag only",
            "status": "MISMATCH" if errors else success[kind],
            "l3_signoff": False, "frames_compared": len(exp), "errors": errors}


def capture_csv(path, metadata):
    """Import a normalized GAO export. Metadata contains provenance, no frames."""
    frames, groups = [], {}
    with Path(path).open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        header = ["modality", "epoch", "frame_id", "model_id", "weights_sha256", "stage", "index", "value"]
        if reader.fieldnames != header:
            raise ValueError("invalid capture CSV header")
        for row in reader:
            key = (row["modality"], int(row["epoch"]), int(row["frame_id"]))
            if key not in groups:
                groups[key] = dict(zip(("modality", "epoch", "frame_id"), key),
                                   model_id=int(row["model_id"]), weights_sha256=row["weights_sha256"],
                                   samples=[], spectrogram=[])
                frames.append(groups[key])
            frame = groups[key]
            if frame["model_id"] != int(row["model_id"]) or frame["weights_sha256"] != row["weights_sha256"]:
                raise ValueError("model changed within frame")
            stage, idx, value = row["stage"], int(row["index"]), int(row["value"])
            if stage == "class":
                if idx != 0 or "class" in frame:
                    raise ValueError("duplicate/invalid class row")
                frame["class"] = value
            elif stage in ("samples", "spectrogram"):
                if idx != len(frame[stage]):
                    raise ValueError("missing, duplicate or reordered CSV index")
                frame[stage].append(value)
            else:
                raise ValueError("unknown capture stage")
    result = dict(metadata, frames=frames)
    frames_checked(result)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("oracle", type=Path)
    p.add_argument("capture", type=Path)
    p.add_argument("--capture-meta", type=Path, help="required for CSV capture")
    p.add_argument("--allow-fixture", action="store_true")
    p.add_argument("--allow-simulation", action="store_true")
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    try:
        expected = json.loads(args.oracle.read_text())
        if args.capture.suffix.lower() == ".csv":
            if not args.capture_meta:
                raise ValueError("CSV capture requires --capture-meta")
            captured = capture_csv(args.capture, json.loads(args.capture_meta.read_text()))
        else:
            captured = json.loads(args.capture.read_text())
        verify_raw_artifacts(captured, args.capture.parent)
        result = compare(expected, captured, args.allow_fixture, args.allow_simulation)
        result.update(oracle_file_sha256=sha256(args.oracle), capture_file_sha256=sha256(args.capture))
        code = 1 if result["errors"] else 0
    except (ValueError, KeyError, TypeError, OSError) as e:
        result, code = {"status": "INVALID_INPUT", "l3_signoff": False, "error": str(e)}, 2
    try:
        with args.out.open("x", encoding="utf-8") as f:
            json.dump(result, f, indent=2)
            f.write("\n")
    except OSError as e:
        p.exit(2, "cannot create report: {}\n".format(e))
    print(json.dumps(result))
    raise SystemExit(code)


if __name__ == "__main__":
    main()
