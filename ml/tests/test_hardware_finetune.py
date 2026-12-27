"""PyTorch HardwareBioTFMinGRU bit-exact parity (1-ch & 4-ch + fc1[48]), STE scaling, and BN folding tests."""

from __future__ import annotations

from pathlib import Path
import sys

import numpy as np
import pytest

SOFTWARE = Path(__file__).resolve().parents[1]
if str(SOFTWARE) not in sys.path:
    sys.path.insert(0, str(SOFTWARE))

torch = pytest.importorskip("torch")

from common.cnn_reference import cnn_forward  # noqa: E402
from common.model import BioTFMinGRU  # noqa: E402
from training.hardware_finetune import (  # noqa: E402
    HardwareBioTFMinGRU,
    load_params,
    ste_gate_q07,
    ste_shift_clip,
)


@pytest.mark.parametrize("modality", ["eeg", "ecg", "emg"])
def test_hardware_training_forward_is_bit_exact(modality: str) -> None:
    """HardwareBioTFMinGRU must emit 100% bit-exact RTL-domain logits and fc1[48] across 1-ch & 4-ch tiles."""
    real_dir = SOFTWARE / "data" / "real"
    x_path = real_dir / f"{modality}_val_x.npy"
    spec_path = real_dir / f"{modality}_val_spec.npy"
    if x_path.exists() and spec_path.exists():
        raw_x = np.load(x_path, mmap_mode="r")[:16]
        specs = np.load(spec_path, mmap_mode="r")[:16]
    else:
        rng = np.random.default_rng(20261226)
        raw_x = rng.integers(-2048, 2048, size=(16, 2048), dtype=np.int16)
        specs = rng.integers(0, 128, size=(16, 32, 32), dtype=np.uint8)

    params = load_params(SOFTWARE / "weights" / f"{modality}_weights.hex")
    model = HardwareBioTFMinGRU(params).eval()
    t_x1d = torch.from_numpy(np.asarray(raw_x, dtype=np.float32).copy()).unsqueeze(1)
    t_x2d = torch.from_numpy(np.asarray(specs, dtype=np.float32).copy()).unsqueeze(1)

    with torch.no_grad():
        tr_logits, tr_fc1 = model(t_x1d, t_x2d, return_fc1=True)
        training_logits = tr_logits.numpy().astype(np.int8)
        training_fc1 = tr_fc1.numpy().astype(np.uint8)

    for idx in range(len(specs)):
        ref = cnn_forward(specs[idx], params, raw_samples=raw_x[idx])
        np.testing.assert_array_equal(training_fc1[idx], np.asarray(ref["fc1"], dtype=np.uint8))
        np.testing.assert_array_equal(training_logits[idx], np.asarray(ref["logits"], dtype=np.int8))


def test_ste_shift_clip_and_gate_q07_gradient_scaling_and_mask() -> None:
    """Verify backward derivative is 1/(2**shift) inside clamp domain and 0 outside."""
    shift = 5
    scale = float(1 << shift)
    x = torch.tensor([-500.0, 350.0, -100.0, 5000.0], requires_grad=True)
    y = ste_shift_clip(x, shift, low=0, high=127)
    np.testing.assert_array_equal(y.detach().numpy(), np.array([0.0, 10.0, 0.0, 127.0], dtype=np.float32))
    y.sum().backward()
    expected_grad = np.array([0.0, 1.0 / scale, 0.0, 0.0], dtype=np.float32)
    np.testing.assert_allclose(x.grad.numpy(), expected_grad, rtol=1e-6, atol=1e-7)

    xg = torch.tensor([-3000.0, -320.0, 320.0, 3000.0], requires_grad=True)
    yg = ste_gate_q07(xg, shift)
    np.testing.assert_array_equal(yg.detach().numpy(), np.array([0.0, 54.0, 74.0, 128.0], dtype=np.float32))
    yg.sum().backward()
    np.testing.assert_allclose(
        xg.grad.numpy(), np.array([0.0, 1.0 / scale, 1.0 / scale, 0.0], dtype=np.float32), rtol=1e-6, atol=1e-7
    )


@pytest.mark.parametrize("in_channels,ch_pool_2d", [(1, False), (4, True)])
def test_bn_folding_is_exact_across_1d_and_2d_branches(in_channels: int, ch_pool_2d: bool) -> None:
    """Verify BioTFMinGRU Conv1d+BN1d and Conv2d+BN2d folding matches unfolded eval forward pass."""
    torch.manual_seed(42)
    model = BioTFMinGRU(num_classes=6, in_channels=in_channels, ch_pool_2d=ch_pool_2d, use_bn=True, dropout=0.0)
    model.train()
    for _ in range(3):
        model(torch.randn(6, 1, 2048), torch.rand(6, 1, 32, 32))
    model.eval()
    x1 = torch.randn(4, 1, 2048)
    x2 = torch.rand(4, 1, 32, 32)
    with torch.no_grad():
        before = model(x1, x2).clone()
    model.fold_bn()
    with torch.no_grad():
        after = model(x1, x2)
    np.testing.assert_allclose(before.numpy(), after.numpy(), rtol=1e-4, atol=1e-4)
