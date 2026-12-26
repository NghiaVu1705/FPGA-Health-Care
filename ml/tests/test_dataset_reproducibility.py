"""Dataset reproducibility, zero-patient-leakage, and raw-split manifest provenance tests."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import sys

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
SOFTWARE = ROOT / "ml"
if str(SOFTWARE) not in sys.path:
    sys.path.insert(0, str(SOFTWARE))

from common.dataset_utils import (  # noqa: E402
    MODALITIES,
    compute_raw_split_hashes,
    file_sha256,
    verify_patient_disjoint,
)
from datasets.generate_data import generate_modality  # noqa: E402
from quantization.pack_weight_image import provenance  # noqa: E402


def _hash_dir_npy(directory: Path) -> dict[str, str]:
    return {
        p.name: file_sha256(p)
        for p in sorted(directory.glob("*.npy"))
    }


def test_synthetic_generator_is_seed_deterministic(tmp_path: Path) -> None:
    """Running the synthetic generator twice with the same seed yields identical SHA-256s."""
    run_a = tmp_path / "run_a"
    run_b = tmp_path / "run_b"
    run_a.mkdir()
    run_b.mkdir()

    for out_dir in (run_a, run_b):
        rng = np.random.default_rng(20260609)
        for mod in MODALITIES:
            generate_modality(mod, samples_per_class=8, output_dir=out_dir, rng=rng)

    hashes_a = _hash_dir_npy(run_a)
    hashes_b = _hash_dir_npy(run_b)
    assert len(hashes_a) == 18
    assert hashes_a == hashes_b


def test_real_physionet_metadata_and_zero_patient_leakage() -> None:
    """Verify real PhysioNet metadata schema, zero patient leakage, and raw split SHA-256 integrity."""
    real_dir = SOFTWARE / "data" / "real"
    meta_path = real_dir / "dataset_metadata.json"
    assert meta_path.exists(), f"missing real PhysioNet metadata: {meta_path}"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))

    assert meta["dataset_source"] == "real_physionet"
    assert meta["real_data"] is True
    assert meta["patient_disjoint_verified"] is True

    expected_classes = {
        "ecg": ["NORM", "MI", "STTC", "CD", "HYP", "RESERVED"],
        "eeg": ["EyesOpen", "EyesClosed", "FistExec", "FistImag", "FeetExec", "FeetImag"],
        "emg": ["WristExt", "WristFlex", "Supination", "Pronation", "HandOpen", "HandClose"],
    }
    required_hash_keys = {
        "train_x", "train_y", "train_pid",
        "val_x", "val_y", "val_pid",
        "test_x", "test_y", "test_pid",
    }

    for mod in MODALITIES:
        mod_meta = meta["modalities"][mod]
        assert mod_meta["classes"] == expected_classes[mod]
        assert mod_meta["patient_disjoint_verified"] is True
        raw_hashes = mod_meta["raw_split_sha256"]
        assert required_hash_keys <= set(raw_hashes.keys())
        for digest in raw_hashes.values():
            assert isinstance(digest, str) and len(digest) == 64

        # When local .npy splits are present, assert live zero patient leakage,
        # 12-bit SPI envelope compliance, and exact SHA-256 parity with metadata.
        if (real_dir / f"{mod}_train_pid.npy").exists():
            subj_counts = verify_patient_disjoint(real_dir, mod)
            assert all(c > 0 for c in subj_counts.values())
            live_hashes = compute_raw_split_hashes(real_dir, mod, include_pid=True)
            assert live_hashes == raw_hashes
            for sp in ("train", "val", "test"):
                x = np.load(real_dir / f"{mod}_{sp}_x.npy", mmap_mode="r")
                assert x.dtype == np.int16 and x.ndim == 2 and x.shape[1] == 2048
                assert int(x.min()) >= -2048 and int(x.max()) <= 2047


def test_manifest_raw_split_sha256_and_model_id_provenance() -> None:
    """Manifest must bind raw split SHA-256 digests and patient_disjoint_verified into model_id."""
    manifest = json.loads((SOFTWARE / "weights" / "biomed_weights_manifest.json").read_text(encoding="utf-8"))
    active_meta = json.loads((SOFTWARE / "data" / "dataset_metadata.json").read_text(encoding="utf-8"))
    prov = manifest["provenance"]

    assert prov["dataset_source"] == "real_physionet"
    assert prov["patient_disjoint_verified"] is True
    assert prov == provenance(ROOT)

    required_keys = {"train_x", "val_x", "test_x", "train_pid", "val_pid", "test_pid"}
    for mod in MODALITIES:
        m = dict(prov["models"][mod])
        model_id = m.pop("model_id")
        recomputed = hashlib.sha256(json.dumps(m, sort_keys=True).encode()).hexdigest()
        assert model_id == recomputed
        assert m["dataset_source"] == "real_physionet"
        assert m["patient_disjoint_verified"] is True
        assert required_keys <= set(m["raw_split_sha256"].keys())
        assert m["raw_split_sha256"] == active_meta["modalities"][mod]["raw_split_sha256"]


def test_provenance_rejects_tampered_raw_split_file(tmp_path: Path) -> None:
    """Live provenance check must fail closed if an on-disk .npy split disagrees with metadata SHA-256."""
    project = tmp_path / "project"
    paths = [
        "ml/preprocess/stft_transform.py",
        "ml/common/cnn_reference.py",
        "ml/data/dataset_metadata.json",
        "rtl/roms/hamming_coeff_rom.hex",
        "rtl/roms/fft_twiddle_rom.hex",
    ]
    for mod in MODALITIES:
        paths += [
            f"rtl/roms/{mod}/cnn_weights.hex",
            f"ml/weights/{mod}_quantization.json",
        ]
    for rel in paths:
        dst = project / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / rel, dst)

    # Place a tampered ecg_test_x.npy in ml/data/real/
    bad_npy = project / "ml/data/real/ecg_test_x.npy"
    bad_npy.parent.mkdir(parents=True, exist_ok=True)
    bad_npy.write_bytes(b"corrupted-split-bytes")

    with pytest.raises(ValueError, match="raw split SHA-256 mismatch"):
        provenance(project)
