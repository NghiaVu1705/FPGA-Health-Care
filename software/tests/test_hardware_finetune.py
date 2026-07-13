from pathlib import Path

import numpy as np
import torch

from common.cnn_reference import cnn_forward
from hardware_finetune import HardwareTinyCNN, load_params


SOFTWARE = Path(__file__).resolve().parents[1]


def test_hardware_training_forward_is_bit_exact() -> None:
    """The differentiable training wrapper must emit exact RTL-domain logits."""
    sample = np.load(SOFTWARE / "dataset" / "eeg_val_spec.npy", mmap_mode="r")[0]
    params = load_params(SOFTWARE / "weights" / "eeg_weights.hex")
    model = HardwareTinyCNN(params).eval()
    features = torch.from_numpy(np.asarray(sample, dtype=np.float32).copy())[None, None]

    with torch.no_grad():
        training_logits = model(features).numpy().astype(np.int8)[0]
    reference_logits = np.asarray(cnn_forward(sample, params)["logits"], dtype=np.int8)

    np.testing.assert_array_equal(training_logits, reference_logits)
