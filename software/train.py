"""Train TinyCNN models with float pretraining followed by QAT fine-tuning."""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import torch
from torch import nn
from torch.utils.data import DataLoader, Dataset

ROOT = Path(__file__).resolve().parents[1]
SOFTWARE = Path(__file__).resolve().parent
sys.path.insert(0, str(SOFTWARE))

from common.model import TinyCNN  # noqa: E402
from preprocess import stft_transform  # noqa: E402

MODALITIES = ("eeg", "ecg", "emg")
NUM_CLASSES = 6


class SpectrogramDataset(Dataset):
    def __init__(self, spec_path: Path, y_path: Path, input_divisor: float = 1.0) -> None:
        self.specs = np.load(spec_path, mmap_mode="r")
        self.labels = np.load(y_path, mmap_mode="r")
        self.input_divisor = float(input_divisor)
        if len(self.specs) != len(self.labels):
            raise ValueError(f"spec/label length mismatch: {len(self.specs)} != {len(self.labels)}")
        if self.input_divisor <= 0:
            raise ValueError("input_divisor must be positive")

    def __len__(self) -> int:
        return int(len(self.labels))

    def __getitem__(self, idx: int) -> tuple[torch.Tensor, torch.Tensor]:
        x = self.specs[idx].astype(np.float32) / self.input_divisor
        return torch.from_numpy(x).unsqueeze(0), torch.tensor(int(self.labels[idx]), dtype=torch.long)


@dataclass
class EpochMetrics:
    loss: float
    accuracy: float


def set_seed(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)


def resolve_modalities(value: list[str]) -> list[str]:
    if "all" in value:
        return list(MODALITIES)
    return value


def cache_path(data_dir: Path, modality: str, split: str) -> Path:
    return data_dir / f"{modality}_{split}_spec.npy"


def ensure_spectrogram_cache(
    data_dir: Path,
    modality: str,
    split: str,
    *,
    refresh: bool = False,
) -> Path:
    spec_path = cache_path(data_dir, modality, split)
    meta_path = spec_path.with_suffix(".meta.json")
    expected_fingerprint = stft_transform.cache_fingerprint()
    if spec_path.exists() and meta_path.exists() and not refresh:
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            meta = {}
        if meta.get("stft_fingerprint") == expected_fingerprint:
            return spec_path

    x_path = data_dir / f"{modality}_{split}_x.npy"
    if not x_path.exists():
        raise FileNotFoundError(x_path)
    raw = np.load(x_path, mmap_mode="r")
    hamming, twiddle = stft_transform.load_roms()

    specs = np.empty((len(raw), stft_transform.HOPS, stft_transform.BINS), dtype=np.uint8)
    print(f"[{modality}:{split}] caching {len(raw)} bit-exact spectrograms -> {spec_path}")
    for idx in range(len(raw)):
        specs[idx] = stft_transform.spectrogram(raw[idx], hamming, twiddle)
        if (idx + 1) % 500 == 0 or idx + 1 == len(raw):
            print(f"  cached {idx + 1}/{len(raw)}")

    np.save(spec_path, specs)
    meta_path.write_text(
        json.dumps(
            {
                "stft_version": stft_transform.IMPLEMENTATION_VERSION,
                "stft_fingerprint": expected_fingerprint,
                "source": x_path.name,
                "shape": list(specs.shape),
                "dtype": str(specs.dtype),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return spec_path


def make_loaders(
    data_dir: Path,
    modality: str,
    batch_size: int,
    num_workers: int,
    refresh_cache: bool,
    input_divisor: float,
) -> tuple[DataLoader, DataLoader]:
    train_spec = ensure_spectrogram_cache(data_dir, modality, "train", refresh=refresh_cache)
    val_spec = ensure_spectrogram_cache(data_dir, modality, "val", refresh=refresh_cache)
    train_ds = SpectrogramDataset(train_spec, data_dir / f"{modality}_train_y.npy", input_divisor=input_divisor)
    val_ds = SpectrogramDataset(val_spec, data_dir / f"{modality}_val_y.npy", input_divisor=input_divisor)
    train_loader = DataLoader(train_ds, batch_size=batch_size, shuffle=True, num_workers=num_workers)
    val_loader = DataLoader(val_ds, batch_size=batch_size, shuffle=False, num_workers=num_workers)
    return train_loader, val_loader


def run_epoch(
    model: nn.Module,
    loader: DataLoader,
    criterion: nn.Module,
    device: torch.device,
    optimizer: torch.optim.Optimizer | None = None,
) -> EpochMetrics:
    is_train = optimizer is not None
    model.train(is_train)

    total_loss = 0.0
    total_correct = 0
    total = 0
    context = torch.enable_grad() if is_train else torch.no_grad()
    with context:
        for xb, yb in loader:
            xb = xb.to(device)
            yb = yb.to(device)
            if optimizer is not None:
                optimizer.zero_grad(set_to_none=True)
            logits = model(xb)
            loss = criterion(logits, yb)
            if optimizer is not None:
                loss.backward()
                optimizer.step()

            batch = int(yb.numel())
            total_loss += float(loss.item()) * batch
            total_correct += int((logits.argmax(dim=1) == yb).sum().item())
            total += batch

    return EpochMetrics(loss=total_loss / max(total, 1), accuracy=total_correct / max(total, 1))


def save_checkpoint(
    path: Path,
    model: TinyCNN,
    modality: str,
    stage: str,
    epoch: int,
    val_metrics: EpochMetrics,
    train_metrics: EpochMetrics,
    args: argparse.Namespace,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    torch.save(
        {
            "model_state": model.state_dict(),
            "modality": modality,
            "stage": stage,
            "epoch": epoch,
            "num_classes": NUM_CLASSES,
            "val_accuracy": val_metrics.accuracy,
            "val_loss": val_metrics.loss,
            "train_accuracy": train_metrics.accuracy,
            "train_loss": train_metrics.loss,
            "args": vars(args),
        },
        path,
    )


def train_stage(
    model: TinyCNN,
    modality: str,
    stage: str,
    train_loader: DataLoader,
    val_loader: DataLoader,
    device: torch.device,
    epochs: int,
    lr: float,
    checkpoint_path: Path,
    args: argparse.Namespace,
    freeze_observers_after: int | None = None,
) -> dict[str, float | int]:
    criterion = nn.CrossEntropyLoss()
    optimizer = torch.optim.Adam(model.parameters(), lr=lr)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=max(epochs, 1))
    best_acc = -math.inf
    best_epoch = 0

    for epoch in range(1, epochs + 1):
        if freeze_observers_after is not None and epoch == freeze_observers_after + 1:
            model.freeze_observers()
            print(f"[{modality}:{stage}] observers frozen at epoch {epoch}")

        train_metrics = run_epoch(model, train_loader, criterion, device, optimizer)
        val_metrics = run_epoch(model, val_loader, criterion, device)
        scheduler.step()

        if val_metrics.accuracy > best_acc:
            best_acc = val_metrics.accuracy
            best_epoch = epoch
            save_checkpoint(checkpoint_path, model, modality, stage, epoch, val_metrics, train_metrics, args)

        print(
            f"[{modality}:{stage}] epoch {epoch:03d}/{epochs:03d} "
            f"train_loss={train_metrics.loss:.4f} train_acc={train_metrics.accuracy:.4f} "
            f"val_loss={val_metrics.loss:.4f} val_acc={val_metrics.accuracy:.4f}"
        )

    return {"best_epoch": best_epoch, "best_val_accuracy": best_acc}


def train_modality(args: argparse.Namespace, modality: str, device: torch.device) -> dict[str, object]:
    train_loader, val_loader = make_loaders(
        args.data_dir,
        modality,
        args.batch_size,
        args.num_workers,
        args.refresh_cache,
        args.input_divisor,
    )

    float_ckpt = args.checkpoint_dir / f"{modality}_best_float.pt"
    qat_ckpt = args.checkpoint_dir / f"{modality}_best_qat.pt"

    print(f"\n=== Training {modality.upper()} float model ===")
    model = TinyCNN(num_classes=NUM_CLASSES, qat=False).to(device)
    model.disable_fake_quant()
    float_result = train_stage(
        model,
        modality,
        "float",
        train_loader,
        val_loader,
        device,
        args.pretrain_epochs,
        args.pretrain_lr,
        float_ckpt,
        args,
    )

    print(f"\n=== Fine-tuning {modality.upper()} QAT model ===")
    # PyTorch does not currently implement tensor-qparam fake quantization on
    # MPS. Keep accelerated float pretraining, then move the tiny QAT model to
    # CPU instead of crashing halfway through an otherwise valid run.
    qat_device = torch.device("cpu") if device.type == "mps" else device
    if qat_device != device:
        print(f"[{modality}:qat] MPS fake-quant unsupported; using CPU for QAT")
    qat_model = TinyCNN(num_classes=NUM_CLASSES, qat=True).to(qat_device)
    float_state = torch.load(float_ckpt, map_location=qat_device, weights_only=False)
    qat_model.load_state_dict(float_state["model_state"])
    qat_model.enable_fake_quant()
    qat_result = train_stage(
        qat_model,
        modality,
        "qat",
        train_loader,
        val_loader,
        qat_device,
        args.qat_epochs,
        args.qat_lr,
        qat_ckpt,
        args,
        freeze_observers_after=args.freeze_observers_after,
    )

    return {
        "float_checkpoint": str(float_ckpt.relative_to(ROOT) if float_ckpt.is_relative_to(ROOT) else float_ckpt),
        "qat_checkpoint": str(qat_ckpt.relative_to(ROOT) if qat_ckpt.is_relative_to(ROOT) else qat_ckpt),
        "float": float_result,
        "qat": qat_result,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=SOFTWARE / "dataset")
    parser.add_argument("--checkpoint-dir", type=Path, default=SOFTWARE / "checkpoints")
    parser.add_argument("--modalities", nargs="+", choices=["all", *MODALITIES], default=["all"])
    parser.add_argument("--pretrain-epochs", type=int, default=30)
    parser.add_argument("--qat-epochs", type=int, default=15)
    parser.add_argument("--pretrain-lr", type=float, default=1e-3)
    parser.add_argument("--qat-lr", type=float, default=1e-4)
    parser.add_argument("--freeze-observers-after", type=int, default=3)
    parser.add_argument("--batch-size", type=int, default=128)
    parser.add_argument("--num-workers", type=int, default=0)
    parser.add_argument(
        "--input-divisor",
        type=float,
        default=1.0,
        help="Divide uint8 spectrogram bytes by this value before training. "
             "Use 1.0 to train in the same numeric byte domain consumed by the RTL.",
    )
    parser.add_argument("--seed", type=int, default=20260609)
    parser.add_argument("--device", choices=["cpu", "cuda", "mps", "auto"], default="cpu")
    parser.add_argument("--refresh-cache", action="store_true")
    return parser.parse_args()


def pick_device(name: str) -> torch.device:
    if name == "auto":
        if torch.cuda.is_available():
            return torch.device("cuda")
        if getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
            return torch.device("mps")
        return torch.device("cpu")
    return torch.device(name)


def main() -> int:
    args = parse_args()
    set_seed(args.seed)
    device = pick_device(args.device)
    print(f"Using device: {device}")

    results: dict[str, object] = {}
    for modality in resolve_modalities(args.modalities):
        results[modality] = train_modality(args, modality, device)

    args.checkpoint_dir.mkdir(parents=True, exist_ok=True)
    result_path = args.checkpoint_dir / "training_summary.json"
    result_path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(f"\nWrote {result_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
