"""Fine-tune exported TinyCNN parameters against the exact RTL arithmetic.

The generic fake-quantized PyTorch model cannot represent the accelerator's
shift-only requantizers.  This stage starts from an exported 512-byte image and
uses straight-through estimators (STE) for integer rounding, fixed right shifts,
and clipping.  Its forward pass therefore has the same numerical domain as the
RTL while gradients remain usable for training.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F
from torch import nn
from torch.utils.data import DataLoader

ROOT = Path(__file__).resolve().parents[1]
SOFTWARE = Path(__file__).resolve().parent
sys.path.insert(0, str(SOFTWARE))

from common.weight_image import CnnParams, decode_weight_image, encode_weight_image  # noqa: E402
from export_weights import write_hex, write_mi  # noqa: E402
from train import MODALITIES, NUM_CLASSES, SpectrogramDataset, ensure_spectrogram_cache, pick_device, set_seed  # noqa: E402


def ste_integer(value: torch.Tensor, low: int, high: int) -> torch.Tensor:
    quantized = torch.clamp(torch.round(value), low, high)
    return value + (quantized - value).detach()


def ste_shift_clip(value: torch.Tensor, shift: int) -> torch.Tensor:
    quantized = torch.clamp(torch.floor(value / float(2**shift)), -127, 127)
    return value + (quantized - value).detach()


class HardwareTinyCNN(nn.Module):
    """Differentiable training wrapper whose forward values match the RTL."""

    def __init__(self, params: CnnParams) -> None:
        super().__init__()
        self.dw1_w = nn.Parameter(torch.tensor(params.dw1_w, dtype=torch.float32).unsqueeze(1))
        self.pw1_w = nn.Parameter(torch.tensor(params.pw1_w, dtype=torch.float32).reshape(8, 1, 1, 1))
        self.dw2_w = nn.Parameter(torch.tensor(params.dw2_w, dtype=torch.float32).unsqueeze(1))
        self.pw2_w = nn.Parameter(torch.tensor(params.pw2_w, dtype=torch.float32).reshape(16, 8, 1, 1))
        self.fc_w = nn.Parameter(torch.tensor(params.fc_w, dtype=torch.float32))
        self.dw1_b = nn.Parameter(torch.tensor(params.dw1_b, dtype=torch.float32))
        self.pw1_b = nn.Parameter(torch.tensor(params.pw1_b, dtype=torch.float32))
        self.dw2_b = nn.Parameter(torch.tensor(params.dw2_b, dtype=torch.float32))
        self.pw2_b = nn.Parameter(torch.tensor(params.pw2_b, dtype=torch.float32))
        self.fc_b = nn.Parameter(torch.tensor(params.fc_b, dtype=torch.float32))
        self.shift_fc = int(params.shift_fc)

    @staticmethod
    def _weight(value: torch.Tensor) -> torch.Tensor:
        return ste_integer(value, -127, 127)

    @staticmethod
    def _bias(value: torch.Tensor) -> torch.Tensor:
        return ste_integer(value, -(2**31), 2**31 - 1)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = F.conv2d(x, self._weight(self.dw1_w), self._bias(self.dw1_b), padding=1)
        x = torch.relu(ste_shift_clip(x, 7))
        x = F.conv2d(x, self._weight(self.pw1_w), self._bias(self.pw1_b))
        x = F.max_pool2d(torch.relu(ste_shift_clip(x, 7)), 2)
        x = F.conv2d(
            x,
            self._weight(self.dw2_w),
            self._bias(self.dw2_b),
            padding=1,
            groups=8,
        )
        x = torch.relu(ste_shift_clip(x, 7))
        x = F.conv2d(x, self._weight(self.pw2_w), self._bias(self.pw2_b))
        x = F.max_pool2d(torch.relu(ste_shift_clip(x, 6)), 2)
        x = F.adaptive_max_pool2d(x, 1).flatten(1)
        x = F.linear(x, self._weight(self.fc_w), self._bias(self.fc_b))
        return ste_shift_clip(x, self.shift_fc)

    def clamp_parameters(self) -> None:
        with torch.no_grad():
            for parameter in (self.dw1_w, self.pw1_w, self.dw2_w, self.pw2_w, self.fc_w):
                parameter.clamp_(-127, 127)
            for parameter in (self.dw1_b, self.pw1_b, self.dw2_b, self.pw2_b, self.fc_b):
                parameter.clamp_(-(2**31), 2**31 - 1)

    def to_params(self) -> CnnParams:
        def weight(value: torch.Tensor) -> np.ndarray:
            return np.clip(np.rint(value.detach().cpu().numpy()), -127, 127).astype(np.int8)

        def bias(value: torch.Tensor) -> np.ndarray:
            return np.clip(np.rint(value.detach().cpu().numpy()), -(2**31), 2**31 - 1).astype(np.int32)

        return CnnParams(
            dw1_w=weight(self.dw1_w)[:, 0],
            pw1_w=weight(self.pw1_w).reshape(8, 1),
            dw2_w=weight(self.dw2_w)[:, 0],
            pw2_w=weight(self.pw2_w).reshape(16, 8),
            fc_w=weight(self.fc_w),
            dw1_b=bias(self.dw1_b),
            pw1_b=bias(self.pw1_b),
            dw2_b=bias(self.dw2_b),
            pw2_b=bias(self.pw2_b),
            fc_b=bias(self.fc_b),
            shift_dw1=7,
            shift_pw1=7,
            shift_dw2=7,
            shift_pw2=6,
            shift_fc=self.shift_fc,
        )


def load_params(path: Path) -> CnnParams:
    values = [int(line.strip(), 16) for line in path.read_text(encoding="ascii").splitlines() if line.strip()]
    return decode_weight_image(values, n_classes=NUM_CLASSES)


def accuracy(model: nn.Module, loader: DataLoader, device: torch.device) -> float:
    model.eval()
    correct = 0
    total = 0
    with torch.no_grad():
        for features, labels in loader:
            features = features.to(device)
            labels = labels.to(device)
            correct += int((model(features).argmax(dim=1) == labels).sum().item())
            total += int(labels.numel())
    return correct / max(total, 1)


def fine_tune(args: argparse.Namespace, modality: str, device: torch.device) -> dict[str, object]:
    weights_path = args.weights_dir / f"{modality}_weights.hex"
    model = HardwareTinyCNN(load_params(weights_path)).to(device)
    train_spec = ensure_spectrogram_cache(args.data_dir, modality, "train")
    val_spec = ensure_spectrogram_cache(args.data_dir, modality, "val")
    train_ds = SpectrogramDataset(train_spec, args.data_dir / f"{modality}_train_y.npy")
    val_ds = SpectrogramDataset(val_spec, args.data_dir / f"{modality}_val_y.npy")
    train_loader = DataLoader(train_ds, batch_size=args.batch_size, shuffle=True)
    val_loader = DataLoader(val_ds, batch_size=args.batch_size, shuffle=False)

    weight_parameters = [model.dw1_w, model.pw1_w, model.dw2_w, model.pw2_w, model.fc_w]
    bias_parameters = [model.dw1_b, model.pw1_b, model.dw2_b, model.pw2_b, model.fc_b]
    optimizer = torch.optim.Adam(
        [
            {"params": weight_parameters, "lr": args.weight_lr},
            {"params": bias_parameters, "lr": args.bias_lr},
        ]
    )
    criterion = nn.CrossEntropyLoss()
    best_accuracy = accuracy(model, val_loader, device)
    best_epoch = 0
    best_state = {key: value.detach().cpu().clone() for key, value in model.state_dict().items()}
    print(f"[{modality}:hardware] initial val_acc={best_accuracy:.4f}")

    for epoch in range(1, args.epochs + 1):
        model.train()
        total_correct = 0
        total = 0
        for features, labels in train_loader:
            features = features.to(device)
            labels = labels.to(device)
            optimizer.zero_grad(set_to_none=True)
            logits = model(features)
            loss = criterion(logits, labels)
            loss.backward()
            optimizer.step()
            model.clamp_parameters()
            total_correct += int((logits.argmax(dim=1) == labels).sum().item())
            total += int(labels.numel())

        val_accuracy = accuracy(model, val_loader, device)
        if val_accuracy > best_accuracy:
            best_accuracy = val_accuracy
            best_epoch = epoch
            best_state = {key: value.detach().cpu().clone() for key, value in model.state_dict().items()}
        print(
            f"[{modality}:hardware] epoch {epoch:03d}/{args.epochs:03d} "
            f"train_acc={total_correct / max(total, 1):.4f} val_acc={val_accuracy:.4f}"
        )

    model.load_state_dict(best_state)
    params = model.to_params()
    payload = encode_weight_image(params)
    write_hex(weights_path, payload)
    rtl_dir = ROOT / "rtl" / "gowin_bsram" / modality
    write_hex(rtl_dir / "cnn_weights.hex", payload)
    write_mi(rtl_dir / "cnn_weights.mi", payload)
    checkpoint_path = args.checkpoint_dir / f"{modality}_best_hardware.pt"
    torch.save(
        {
            "model_state": best_state,
            "modality": modality,
            "best_epoch": best_epoch,
            "best_val_accuracy": best_accuracy,
            "shift_fc": model.shift_fc,
        },
        checkpoint_path,
    )
    return {
        "best_epoch": best_epoch,
        "best_val_accuracy": best_accuracy,
        "checkpoint": str(checkpoint_path.relative_to(ROOT) if checkpoint_path.is_relative_to(ROOT) else checkpoint_path),
        "weights": str(weights_path.relative_to(ROOT) if weights_path.is_relative_to(ROOT) else weights_path),
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=SOFTWARE / "dataset")
    parser.add_argument("--weights-dir", type=Path, default=SOFTWARE / "weights")
    parser.add_argument("--checkpoint-dir", type=Path, default=SOFTWARE / "checkpoints")
    parser.add_argument("--modalities", nargs="+", choices=["all", *MODALITIES], default=["all"])
    parser.add_argument("--epochs", type=int, default=20)
    parser.add_argument("--batch-size", type=int, default=128)
    parser.add_argument("--weight-lr", type=float, default=0.03)
    parser.add_argument("--bias-lr", type=float, default=0.3)
    parser.add_argument("--seed", type=int, default=20260713)
    parser.add_argument("--device", choices=["cpu", "cuda", "mps", "auto"], default="auto")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    set_seed(args.seed)
    args.checkpoint_dir.mkdir(parents=True, exist_ok=True)
    device = pick_device(args.device)
    modalities = list(MODALITIES) if "all" in args.modalities else args.modalities
    results = {modality: fine_tune(args, modality, device) for modality in modalities}
    summary_path = args.checkpoint_dir / "hardware_training_summary.json"
    summary_path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    subprocess.run(
        [
            sys.executable,
            str(SOFTWARE / "pack_weight_image.py"),
            "--project-root",
            str(ROOT),
            "--out",
            "artifacts/weights/biomed_weights.bin",
            "--manifest",
            "artifacts/weights/biomed_weights_manifest.json",
        ],
        cwd=ROOT,
        check=True,
    )
    print(f"Wrote {summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
