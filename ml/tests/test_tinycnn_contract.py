"""Bit-exact TinyCNN-v2 contract verification (scalar reference vs vectorized + dataset ECG VPC invariants)."""

from __future__ import annotations

from pathlib import Path
import sys

import numpy as np

SOFTWARE = Path(__file__).resolve().parents[1]
if str(SOFTWARE) not in sys.path:
    sys.path.insert(0, str(SOFTWARE))

from common.cnn_reference import argmax_sequential, cnn_forward, to_int32  # noqa: E402
from common.weight_image import CnnParams, decode_weight_image, encode_weight_image  # noqa: E402
from datasets.generate_data import generate_ecg  # noqa: E402


def _scalar_cnn_forward(spec: np.ndarray, params: CnnParams) -> dict[str, np.ndarray | int]:
    """Independent pure-Python scalar loop implementation of the LOCKED TinyCNN-v2 spec."""
    # Conv1: 3x3, 1->8, pad=1, ReLU, shift_c1
    c1 = np.zeros((32, 32, 8), dtype=np.uint8)
    for oc in range(8):
        b = int(params.conv1_b[oc])
        for t in range(32):
            for f in range(32):
                acc = b
                for ky in range(3):
                    for kx in range(3):
                        tt = t + ky - 1
                        ff = f + kx - 1
                        xval = int(spec[tt, ff]) if (0 <= tt < 32 and 0 <= ff < 32) else 0
                        acc = to_int32(acc + xval * int(params.conv1_w[oc, ky, kx]))
                sh = to_int32(acc >> params.shift_c1)
                c1[t, f, oc] = 0 if sh < 0 else (127 if sh > 127 else sh)

    # MaxPool1: 2x2 stride 2 -> 16x16x8
    mp1 = np.zeros((16, 16, 8), dtype=np.uint8)
    for t in range(16):
        for f in range(16):
            for c in range(8):
                mp1[t, f, c] = max(
                    int(c1[2 * t, 2 * f, c]),
                    int(c1[2 * t, 2 * f + 1, c]),
                    int(c1[2 * t + 1, 2 * f, c]),
                    int(c1[2 * t + 1, 2 * f + 1, c]),
                )

    # DW2: 3x3, 8->8, groups=8, pad=1, ReLU, shift_dw2
    dw2 = np.zeros((16, 16, 8), dtype=np.uint8)
    for c in range(8):
        b = int(params.dw2_b[c])
        for t in range(16):
            for f in range(16):
                acc = b
                for ky in range(3):
                    for kx in range(3):
                        tt = t + ky - 1
                        ff = f + kx - 1
                        xval = int(mp1[tt, ff, c]) if (0 <= tt < 16 and 0 <= ff < 16) else 0
                        acc = to_int32(acc + xval * int(params.dw2_w[c, ky, kx]))
                sh = to_int32(acc >> params.shift_dw2)
                dw2[t, f, c] = 0 if sh < 0 else (127 if sh > 127 else sh)

    # PW2: 1x1, 8->16, ReLU, shift_pw2
    pw2 = np.zeros((16, 16, 16), dtype=np.uint8)
    for oc in range(16):
        b = int(params.pw2_b[oc])
        for t in range(16):
            for f in range(16):
                acc = b
                for ic in range(8):
                    acc = to_int32(acc + int(dw2[t, f, ic]) * int(params.pw2_w[oc, ic]))
                sh = to_int32(acc >> params.shift_pw2)
                pw2[t, f, oc] = 0 if sh < 0 else (127 if sh > 127 else sh)

    # MaxPool2: 2x2 stride 2 -> 8x8x16
    mp2 = np.zeros((8, 8, 16), dtype=np.uint8)
    for t in range(8):
        for f in range(8):
            for c in range(16):
                mp2[t, f, c] = max(
                    int(pw2[2 * t, 2 * f, c]),
                    int(pw2[2 * t, 2 * f + 1, c]),
                    int(pw2[2 * t + 1, 2 * f, c]),
                    int(pw2[2 * t + 1, 2 * f + 1, c]),
                )

    # Dual Time-Only Frequency-Preserving Pool: 8x8x16 -> 128 uint8
    feat = np.zeros(128, dtype=np.uint8)
    for b_idx in range(4):
        for c in range(16):
            mx = 0
            total = 0
            for t in range(8):
                for df in range(2):
                    v = int(mp2[t, 2 * b_idx + df, c])
                    if v > mx:
                        mx = v
                    total += v
            feat[b_idx * 16 + c] = mx
            feat[64 + b_idx * 16 + c] = total >> 4

    # FC: 128->N, shift_fc, clamp [-127, 127]
    n_classes = params.n_classes
    logits = np.zeros(n_classes, dtype=np.int8)
    for oc in range(n_classes):
        acc = int(params.fc_b[oc])
        for k in range(128):
            acc = to_int32(acc + int(feat[k]) * int(params.fc_w[oc, k]))
        sh = to_int32(acc >> params.shift_fc)
        logits[oc] = -127 if sh < -127 else (127 if sh > 127 else sh)

    return {"pool": feat, "logits": logits, "class": argmax_sequential(logits)}


def test_vectorized_reference_matches_scalar_loop_bit_exact() -> None:
    rng = np.random.default_rng(20261226)
    for trial in range(5):
        params = CnnParams(
            conv1_w=rng.integers(-127, 128, size=(8, 3, 3), dtype=np.int8),
            dw2_w=rng.integers(-127, 128, size=(8, 3, 3), dtype=np.int8),
            pw2_w=rng.integers(-127, 128, size=(16, 8), dtype=np.int8),
            fc_w=rng.integers(-127, 128, size=(6, 128), dtype=np.int8),
            conv1_b=rng.integers(-20000, 20000, size=(8,), dtype=np.int32),
            dw2_b=rng.integers(-20000, 20000, size=(8,), dtype=np.int32),
            pw2_b=rng.integers(-20000, 20000, size=(16,), dtype=np.int32),
            fc_b=rng.integers(-50000, 50000, size=(6,), dtype=np.int32),
            shift_c1=int(rng.integers(0, 16)),
            shift_dw2=int(rng.integers(0, 16)),
            shift_pw2=int(rng.integers(0, 16)),
            shift_fc=int(rng.integers(0, 16)),
        )
        # Round-trip through locked 2048 B binary image
        params_rt = decode_weight_image(encode_weight_image(params), 6)
        spec = rng.integers(0, 128, size=(32, 32), dtype=np.uint8)
        fast = cnn_forward(spec, params_rt)
        slow = _scalar_cnn_forward(spec, params_rt)
        np.testing.assert_array_equal(fast["pool"], slow["pool"])
        np.testing.assert_array_equal(fast["logits"], slow["logits"])
        assert fast["class"] == slow["class"]


def test_argmax_tie_prefers_lowest_index() -> None:
    assert argmax_sequential(np.array([10, 10, 10, 5, 10, -1], dtype=np.int8)) == 0
    assert argmax_sequential(np.array([-5, 127, 127, 127, 0, -127], dtype=np.int8)) == 1
    assert argmax_sequential(np.array([-127, -127, -127, -127, -127, -126], dtype=np.int8)) == 5


def test_ecg_vpc_generator_and_dataset_invariant() -> None:
    rng = np.random.default_rng(12345)
    for _ in range(200):
        y = generate_ecg(2, rng)
        assert y.shape == (2048,) and y.dtype == np.int16
        assert int(np.min(y)) < -250

    data_dir = SOFTWARE / "data" / "synthetic"
    if not (data_dir / "ecg_train_x.npy").exists():
        data_dir = SOFTWARE / "data"
    assert not list(data_dir.glob("*f3f4*"))
    if (data_dir / "ecg_train_x.npy").exists():
        for split in ("train", "val", "test"):
            x = np.load(data_dir / f"ecg_{split}_x.npy", mmap_mode="r")
            y = np.load(data_dir / f"ecg_{split}_y.npy", mmap_mode="r")
            vpc = x[y == 2]
            assert len(vpc) > 0
            assert int(vpc.min(axis=1).max()) < -250
