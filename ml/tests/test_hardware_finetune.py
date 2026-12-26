"""PyTorch HardwareTinyCNN bit-exact parity, STE gradient scaling, and BN folding tests."""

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
from common.model import TinyCNN  # noqa: E402
from training.hardware_finetune import HardwareTinyCNN, load_params, ste_shift_clip  # noqa: E402


@pytest.mark.parametrize("modality", ["eeg", "ecg", "emg"])
def test_hardware_training_forward_is_bit_exact(modality: str) -> None:
    """The differentiable HardwareTinyCNN wrapper must emit bit-exact RTL-domain logits."""
    spec_candidates = [
        SOFTWARE / "data" / "real" / f"{modality}_val_spec.npy",
        SOFTWARE / "data" / "synthetic" / f"{modality}_val_spec.npy",
        SOFTWARE / "data" / f"{modality}_val_spec.npy",
    ]
    spec_path = next((p for p in spec_candidates if p.exists()), None)
    if spec_path is not None:
        specs = np.load(spec_path, mmap_mode="r")[:16]
    else:
        rng = np.random.default_rng(20261226)
        specs = rng.integers(0, 128, size=(16, 32, 32), dtype=np.uint8)
    params = load_params(SOFTWARE / "weights" / f"{modality}_weights.hex")
    model = HardwareTinyCNN(params).eval()
    features = torch.from_numpy(np.asarray(specs, dtype=np.float32).copy()).unsqueeze(1)

    with torch.no_grad():
        training_logits = model(features).numpy().astype(np.int8)

    for idx in range(len(specs)):
        ref_logits = np.asarray(cnn_forward(specs[idx], params)["logits"], dtype=np.int8)
        np.testing.assert_array_equal(training_logits[idx], ref_logits)


def test_ste_shift_clip_gradient_scaling_and_mask() -> None:
    """Verify backward derivative is 1/(2**shift) inside [low, high] and 0 outside."""
    shift = 5
    scale = float(1 << shift)
    # Values: below low (-500), inside (350), inside (-100), above high (5000)
    x = torch.tensor([-500.0, 350.0, -100.0, 5000.0], requires_grad=True)
    y = ste_shift_clip(x, shift, low=0, high=127)
    # Forward exact floor(x / 32) clamped to [0, 127]: [0, 10, 0, 127]
    np.testing.assert_array_equal(y.detach().numpy(), np.array([0.0, 10.0, 0.0, 127.0], dtype=np.float32))
    y.sum().backward()
    expected_grad = np.array([0.0, 1.0 / scale, 0.0, 0.0], dtype=np.float32)
    np.testing.assert_allclose(x.grad.numpy(), expected_grad, rtol=1e-6, atol=1e-7)


def test_bn_folding_is_exact() -> None:
    """Verify Conv+BN folding matches unfolded eval forward pass."""
    torch.manual_seed(42)
    model = TinyCNN(num_classes=6, qat=False, use_bn=True, dropout=0.0)
    # Run a few dummy training steps to populate non-trivial BN running stats
    model.train()
    for _ in range(3):
        model(torch.rand(8, 1, 32, 32) * 100.0)
    model.eval()
    x = torch.rand(4, 1, 32, 32) * 127.0
    with torch.no_grad():
        before = model(x).clone()
    model.fold_bn()
    with torch.no_grad():
        after = model(x)
    np.testing.assert_allclose(before.numpy(), after.numpy(), rtol=1e-4, atol=1e-4)
