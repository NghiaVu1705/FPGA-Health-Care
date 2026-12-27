"""Build software golden results from encoded wire samples and explicit ROM files.

Only this adapter needs NumPy, through the existing project oracles.
"""
import argparse
import json
import sys
import zlib
from pathlib import Path

from .compare import digest, frames_checked, sha256
from .wire import CHANNELS, decode_sample


def build(stimulus_path, weights, hamming, twiddle, snapshot_sha256):
    digest(snapshot_sha256, "source_snapshot_sha256")
    stimulus_hash_before = sha256(stimulus_path)
    ml_dir = Path(__file__).resolve().parents[2] / "ml"
    hil_dir = Path(__file__).resolve().parent
    sys.path.insert(0, str(ml_dir))
    from preprocess.stft_transform import spectrogram, load_roms
    from common.cnn_reference import cnn_forward
    from common.weight_image import IMAGE_BYTES, decode_weight_image
    paths = {str(p): sha256(p) for p in [hamming, twiddle] + list(weights.values()) + [
        ml_dir / "preprocess/stft_transform.py", ml_dir / "common/cnn_reference.py",
        ml_dir / "common/weight_image.py", Path(__file__), hil_dir / "wire.py"]}
    stimulus = json.loads(Path(stimulus_path).read_text())
    if stimulus["schema"] != "healthcare.stimulus.v1" or stimulus["evidence_kind"] != "PREPARED_STIMULUS":
        raise ValueError("encoded stimulus required")
    ham, tw = load_roms(hamming, twiddle)
    params, hashes, model_ids = {}, {}, {}
    for m, path in weights.items():
        tokens = Path(path).read_text().split()
        if len(tokens) != IMAGE_BYTES or any(len(t) != 2 for t in tokens):
            raise ValueError(f"weight file must contain exactly {IMAGE_BYTES} hex byte tokens")
        mem = bytes(int(t, 16) for t in tokens)
        params[m] = decode_weight_image(list(mem), n_classes=6)
        import hashlib
        hashes[m] = hashlib.sha256(mem).hexdigest()
        # Hardware tags the complete accepted 26,624-byte BioTF-MinGRU v5 tile, including padding & OOD envelope.
        # CRC-32/ISO-HDLC: reflected 0xEDB88320, init/final XOR 0xffffffff.
        model_ids[m] = zlib.crc32(mem) & 0xffffffff
    frames = []
    for f in stimulus["frames"]:
        m = f["modality"]
        samples = [decode_sample(m, bytes.fromhex(h)) for h in f["wire_hex"]]
        if samples != f["samples"] or len(samples) != 2048:
            raise ValueError("wire/samples mismatch or incomplete frame")
        spec = spectrogram(samples, ham, tw)
        result = cnn_forward(spec, params[m])
        frames.append({"modality": m, "epoch": f["epoch"], "frame_id": f["frame_id"],
                       "model_id": model_ids[m], "weights_sha256": hashes[m],
                       "samples": samples, "spectrogram": [int(x) for x in spec.reshape(-1)],
                       "class": int(result["class"])})
    if any(sha256(p) != h for p, h in paths.items()) or sha256(stimulus_path) != stimulus_hash_before:
        raise ValueError("oracle source/ROM changed while running")
    out = {"schema": "healthcare.oracle.v1", "evidence_kind": "SOFTWARE_ORACLE",
           "stimulus_sha256": stimulus_hash_before, "source_snapshot_sha256": snapshot_sha256,
           "oracle_files_sha256": paths, "frames": frames}
    frames_checked(out)
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("stimulus", type=Path)
    for m in CHANNELS:
        p.add_argument("--" + m.lower() + "-weights", type=Path, required=True)
    p.add_argument("--hamming", type=Path, required=True)
    p.add_argument("--twiddle", type=Path, required=True)
    p.add_argument("--source-snapshot-sha256", required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    try:
        weights = {m: getattr(args, m.lower() + "_weights") for m in CHANNELS}
        result = build(args.stimulus, weights, args.hamming, args.twiddle, args.source_snapshot_sha256)
        with args.out.open("x", encoding="utf-8") as f:
            json.dump(result, f, indent=2)
            f.write("\n")
    except (ValueError, KeyError, TypeError, OSError, ImportError) as e:
        p.exit(2, "oracle error: {}\n".format(e))


if __name__ == "__main__":
    main()
