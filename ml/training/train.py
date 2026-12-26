"""Train TinyCNN models with Conv+BN float pretraining, BN folding, and QAT.

Supports both real patient-disjoint PhysioNet splits (``--dataset real``) and
synthetic benchmark splits (``--dataset synthetic``) with class-weighted loss,
training-time spectrogram augmentation, and active-class metrics.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import math
import os
import random
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import torch
from torch import nn
from torch.utils.data import DataLoader, Dataset

ROOT = Path(__file__).resolve().parents[2]
SOFTWARE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOFTWARE))

from common.dataset_utils import (  # noqa: E402
    MODALITIES,
    NUM_CLASSES,
    file_sha256,
    infer_active_classes,
    resolve_data_dir,
    verify_patient_disjoint,
)
from common.model import TinyCNN  # noqa: E402
from preprocess import stft_transform  # noqa: E402


class SpectrogramDataset(Dataset):
    """RAM-backed dataset returning bit-exact 32x32 uint8 spectrograms as float32 tensors."""

    def __init__(
        self,
        spec_path: Path,
        y_path: Path,
        input_divisor: float = 1.0,
        *,
        augment: bool = False,
    ) -> None:
        specs_u8 = np.load(spec_path)
        labels_np = np.load(y_path)
        self.input_divisor = float(input_divisor)
        self.augment = bool(augment)
        if len(specs_u8) != len(labels_np):
            raise ValueError(f"spec/label length mismatch: {len(specs_u8)} != {len(labels_np)}")
        if self.input_divisor <= 0:
            raise ValueError("input_divisor must be positive")
        self.x = torch.from_numpy(np.asarray(specs_u8, dtype=np.float32) / self.input_divisor).unsqueeze(1)
        self.y = torch.from_numpy(np.asarray(labels_np, dtype=np.int64))

    def __len__(self) -> int:
        return int(self.y.shape[0])

    def __getitem__(self, idx: int) -> tuple[torch.Tensor, torch.Tensor]:
        return self.x[idx], self.y[idx]


def augment_spectrogram_batch(
    xb: torch.Tensor,
    *,
    input_divisor: float = 1.0,
    time_shift_max: int = 2,
    gain_low: float = 0.85,
    gain_high: float = 1.15,
    noise_std_u8: float = 0.6,
    time_mask_prob: float = 0.12,
) -> torch.Tensor:
    """Vectorized realistic spectrogram augmentation (time shift, gain jitter, mild noise, light time mask)."""
    max_val = 127.0 / float(input_divisor)
    out = xb.clone()
    n = out.shape[0]
    if time_shift_max > 0:
        # Group-wise roll by random integer shifts in [-time_shift_max, +time_shift_max]
        shifts = torch.randint(-time_shift_max, time_shift_max + 1, (n,), device=out.device)
        for s in range(-time_shift_max, time_shift_max + 1):
            if s == 0:
                continue
            mask = shifts == s
            if torch.any(mask):
                out[mask] = torch.roll(out[mask], shifts=s, dims=2)
    if gain_low < gain_high:
        gain = torch.empty((n, 1, 1, 1), device=out.device, dtype=out.dtype).uniform_(gain_low, gain_high)
        out = out * gain
    if noise_std_u8 > 0.0:
        # Proportional mild noise + small floor so weak AC bins (e.g. ECG bins 1..6) are preserved
        floor_std = float(noise_std_u8) / float(input_divisor)
        out = out + torch.randn_like(out) * (0.04 * out + floor_std)
    if time_mask_prob > 0.0:
        apply_mask = torch.rand((n,), device=out.device) < time_mask_prob
        if torch.any(apply_mask):
            idxs = torch.nonzero(apply_mask, as_tuple=False).squeeze(1)
            starts = torch.randint(0, max(1, out.shape[2] - 1), (idxs.shape[0],), device=out.device)
            for b_i, st in zip(idxs.tolist(), starts.tolist()):
                out[b_i, :, st : st + 1, :] = 0.0
    return out.clamp_(0.0, max_val)


@dataclass
class EpochMetrics:
    loss: float
    accuracy: float
    balanced_accuracy: float
    macro_f1: float
    min_recall: float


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


def _stft_chunk(args: tuple[np.ndarray, list[int], list[int]]) -> np.ndarray:
    chunk, hamming, twiddle = args
    out = np.empty((len(chunk), stft_transform.HOPS, stft_transform.BINS), dtype=np.uint8)
    for i in range(len(chunk)):
        out[i] = stft_transform.spectrogram(chunk[i], hamming, twiddle)
    return out


def ensure_spectrogram_cache(
    data_dir: Path,
    modality: str,
    split: str,
    *,
    refresh: bool = False,
) -> Path:
    spec_path = cache_path(data_dir, modality, split)
    meta_path = spec_path.with_suffix(".meta.json")
    x_path = data_dir / f"{modality}_{split}_x.npy"
    if not x_path.exists():
        raise FileNotFoundError(x_path)

    expected_fingerprint = stft_transform.cache_fingerprint()
    source_sha = file_sha256(x_path)
    if spec_path.exists() and meta_path.exists() and not refresh:
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            meta = {}
        if (
            meta.get("stft_fingerprint") == expected_fingerprint
            and meta.get("source_sha256") == source_sha
        ):
            return spec_path

    raw = np.load(x_path)
    hamming, twiddle = stft_transform.load_roms()
    n = len(raw)
    workers = min(max(1, (os.cpu_count() or 1) - 1), 8)
    print(f"[{modality}:{split}] caching {n} bit-exact spectrograms ({workers} workers) -> {spec_path}")

    if workers > 1 and n >= 128:
        chunk_size = max(32, (n + workers * 4 - 1) // (workers * 4))
        chunks = [
            (raw[start : start + chunk_size], hamming, twiddle)
            for start in range(0, n, chunk_size)
        ]
        with ProcessPoolExecutor(max_workers=workers) as ex:
            parts = list(ex.map(_stft_chunk, chunks))
        specs = np.concatenate(parts, axis=0)
    else:
        specs = _stft_chunk((raw, hamming, twiddle))

    np.save(spec_path, specs)
    meta_path.write_text(
        json.dumps(
            {
                "stft_version": stft_transform.IMPLEMENTATION_VERSION,
                "stft_fingerprint": expected_fingerprint,
                "source": x_path.name,
                "source_sha256": source_sha,
                "shape": list(specs.shape),
                "dtype": str(specs.dtype),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return spec_path


def compute_class_weights(y_train: np.ndarray, active_classes: int) -> torch.Tensor:
    """Inverse-frequency class weights normalized to mean 1.0 over active classes."""
    counts = np.bincount(np.asarray(y_train, dtype=np.int64), minlength=active_classes)[:active_classes]
    weights = np.zeros(active_classes, dtype=np.float32)
    nonzero = counts > 0
    if np.any(nonzero):
        inv = np.zeros(active_classes, dtype=np.float64)
        inv[nonzero] = float(counts.sum()) / (float(np.count_nonzero(nonzero)) * counts[nonzero].astype(np.float64))
        inv[nonzero] /= float(inv[nonzero].mean())
        weights = inv.astype(np.float32)
    else:
        weights[:] = 1.0
    return torch.from_numpy(weights)


def make_loaders(
    data_dir: Path,
    modality: str,
    batch_size: int,
    num_workers: int,
    refresh_cache: bool,
    input_divisor: float,
    *,
    augment: bool = False,
) -> tuple[DataLoader, DataLoader, DataLoader, np.ndarray]:
    train_spec = ensure_spectrogram_cache(data_dir, modality, "train", refresh=refresh_cache)
    val_spec = ensure_spectrogram_cache(data_dir, modality, "val", refresh=refresh_cache)
    test_spec = ensure_spectrogram_cache(data_dir, modality, "test", refresh=refresh_cache)
    train_y_path = data_dir / f"{modality}_train_y.npy"
    train_ds = SpectrogramDataset(
        train_spec,
        train_y_path,
        input_divisor=input_divisor,
        augment=augment,
    )
    val_ds = SpectrogramDataset(val_spec, data_dir / f"{modality}_val_y.npy", input_divisor=input_divisor)
    test_ds = SpectrogramDataset(test_spec, data_dir / f"{modality}_test_y.npy", input_divisor=input_divisor)
    train_loader = DataLoader(train_ds, batch_size=batch_size, shuffle=True, num_workers=num_workers)
    val_loader = DataLoader(val_ds, batch_size=batch_size, shuffle=False, num_workers=num_workers)
    test_loader = DataLoader(test_ds, batch_size=batch_size, shuffle=False, num_workers=num_workers)
    return train_loader, val_loader, test_loader, np.load(train_y_path)


def _metrics_from_cm(cm: np.ndarray, avg_loss: float, active_classes: int) -> EpochMetrics:
    f1s = []
    recalls = []
    for idx in range(active_classes):
        tp = float(cm[idx, idx])
        fp = float(cm[:, idx].sum() - tp)
        fn = float(cm[idx, :].sum() - tp)
        prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        rec = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        f1 = (2.0 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
        f1s.append(f1)
        recalls.append(rec)
    acc = float(np.trace(cm) / max(int(cm.sum()), 1))
    return EpochMetrics(
        loss=avg_loss,
        accuracy=acc,
        balanced_accuracy=float(np.mean(recalls)) if recalls else 0.0,
        macro_f1=float(np.mean(f1s)) if f1s else 0.0,
        min_recall=float(np.min(recalls)) if recalls else 0.0,
    )


def _suppress_reserved_fc_rows(model: TinyCNN, active_classes: int) -> None:
    """Keep unused reserved output rows (e.g. ECG slot 5) at zero weight so INT8 FC scale is clean."""
    if active_classes >= NUM_CLASSES:
        return
    with torch.no_grad():
        model.fc.linear.weight[active_classes:].zero_()
        if model.fc.linear.bias is not None:
            model.fc.linear.bias[active_classes:].fill_(-8.0)


def run_epoch(
    model: TinyCNN,
    loader: DataLoader,
    criterion: nn.Module,
    device: torch.device,
    active_classes: int,
    optimizer: torch.optim.Optimizer | None = None,
    *,
    augment: bool = False,
    input_divisor: float = 1.0,
) -> EpochMetrics:
    is_train = optimizer is not None
    model.train(is_train)

    total_loss = 0.0
    total = 0
    cm = np.zeros((NUM_CLASSES, NUM_CLASSES), dtype=np.int64)
    context = torch.enable_grad() if is_train else torch.no_grad()
    with context:
        for xb, yb in loader:
            xb = xb.to(device)
            yb = yb.to(device)
            if is_train and augment:
                xb = augment_spectrogram_batch(xb, input_divisor=input_divisor)
            if optimizer is not None:
                optimizer.zero_grad(set_to_none=True)
            logits = model(xb)
            active_logits = logits[:, :active_classes]
            loss = criterion(active_logits, yb)
            if optimizer is not None:
                loss.backward()
                optimizer.step()
                _suppress_reserved_fc_rows(model, active_classes)

            batch = int(yb.numel())
            total_loss += float(loss.item()) * batch
            total += batch
            preds = active_logits.argmax(dim=1).detach().cpu().numpy()
            truth = yb.detach().cpu().numpy()
            for t_i, p_i in zip(truth, preds):
                cm[int(t_i), int(p_i)] += 1

    return _metrics_from_cm(cm, total_loss / max(total, 1), active_classes)


def save_checkpoint(
    path: Path,
    model: TinyCNN,
    modality: str,
    stage: str,
    epoch: int,
    val_metrics: EpochMetrics,
    train_metrics: EpochMetrics,
    args: argparse.Namespace,
    *,
    use_bn: bool,
    active_classes: int,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    torch.save(
        {
            "model_version": "tinycnn_v2",
            "model_state": model.state_dict(),
            "modality": modality,
            "stage": stage,
            "epoch": epoch,
            "num_classes": NUM_CLASSES,
            "active_classes": int(active_classes),
            "dataset": args.dataset,
            "use_bn": bool(use_bn),
            "val_accuracy": val_metrics.accuracy,
            "val_balanced_accuracy": val_metrics.balanced_accuracy,
            "val_macro_f1": val_metrics.macro_f1,
            "val_min_recall": val_metrics.min_recall,
            "val_loss": val_metrics.loss,
            "train_accuracy": train_metrics.accuracy,
            "train_loss": train_metrics.loss,
            "args": {k: str(v) if isinstance(v, Path) else v for k, v in vars(args).items()},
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
    weight_decay: float,
    label_smoothing: float,
    checkpoint_path: Path,
    args: argparse.Namespace,
    *,
    use_bn: bool,
    active_classes: int,
    class_weights: torch.Tensor | None = None,
    freeze_observers_after: int | None = None,
    warmup_epochs: int = 0,
) -> dict[str, float | int]:
    criterion = nn.CrossEntropyLoss(
        weight=class_weights.to(device) if class_weights is not None else None,
        label_smoothing=label_smoothing,
    )
    optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=weight_decay)

    def lr_lambda(ep: int) -> float:
        if warmup_epochs > 0 and ep < warmup_epochs:
            return float(ep + 1) / float(warmup_epochs)
        progress = float(ep - warmup_epochs) / float(max(epochs - warmup_epochs, 1))
        return 0.05 + 0.95 * 0.5 * (1.0 + math.cos(math.pi * min(max(progress, 0.0), 1.0)))

    scheduler = torch.optim.lr_scheduler.LambdaLR(optimizer, lr_lambda=lr_lambda)
    best_score = (-math.inf, -math.inf, -math.inf)
    best_epoch = 0
    best_metrics = EpochMetrics(loss=math.inf, accuracy=0.0, balanced_accuracy=0.0, macro_f1=0.0, min_recall=0.0)

    _suppress_reserved_fc_rows(model, active_classes)
    for epoch in range(1, epochs + 1):
        if freeze_observers_after is not None and epoch == freeze_observers_after + 1:
            model.freeze_observers()
            print(f"[{modality}:{stage}] observers frozen at epoch {epoch}")

        train_metrics = run_epoch(
            model,
            train_loader,
            criterion,
            device,
            active_classes,
            optimizer,
            augment=bool(args.augment),
            input_divisor=float(args.input_divisor),
        )
        val_metrics = run_epoch(model, val_loader, criterion, device, active_classes)
        scheduler.step()

        score = (
            round(val_metrics.macro_f1, 6),
            round(val_metrics.balanced_accuracy, 6),
            round(val_metrics.accuracy, 6),
        )
        if score > best_score:
            best_score = score
            best_epoch = epoch
            best_metrics = val_metrics
            save_checkpoint(
                checkpoint_path,
                model,
                modality,
                stage,
                epoch,
                val_metrics,
                train_metrics,
                args,
                use_bn=use_bn,
                active_classes=active_classes,
            )

        if epoch == 1 or epoch % 20 == 0 or epoch == epochs or epoch == best_epoch:
            print(
                f"[{modality}:{stage}] epoch {epoch:03d}/{epochs:03d} "
                f"train_loss={train_metrics.loss:.4f} train_acc={train_metrics.accuracy:.4f} "
                f"val_loss={val_metrics.loss:.4f} val_acc={val_metrics.accuracy:.4f} "
                f"val_bal={val_metrics.balanced_accuracy:.4f} val_f1={val_metrics.macro_f1:.4f} "
                f"val_min_rec={val_metrics.min_recall:.4f}"
            )

    return {
        "best_epoch": best_epoch,
        "best_val_accuracy": best_metrics.accuracy,
        "best_val_balanced_accuracy": best_metrics.balanced_accuracy,
        "best_val_macro_f1": best_metrics.macro_f1,
        "best_val_min_recall": best_metrics.min_recall,
    }


def train_modality(args: argparse.Namespace, modality: str, device: torch.device) -> dict[str, object]:
    data_dir = resolve_data_dir(args.data_dir, args.dataset)
    if args.dataset == "real":
        subj_counts = verify_patient_disjoint(data_dir, modality)
        print(f"[{modality}] patient-disjoint verified: {subj_counts}")
    active_classes = infer_active_classes(data_dir, modality)

    train_loader, val_loader, test_loader, y_train = make_loaders(
        data_dir,
        modality,
        args.batch_size,
        args.num_workers,
        args.refresh_cache,
        args.input_divisor,
        augment=args.augment,
    )
    class_weights = compute_class_weights(y_train, active_classes) if args.class_weighted else None

    float_ckpt = args.checkpoint_dir / f"{modality}_best_float.pt"
    qat_ckpt = args.checkpoint_dir / f"{modality}_best_qat.pt"

    print(
        f"\n=== Training {modality.upper()} float Conv+BN TinyCNN "
        f"(dataset={args.dataset}, active_classes={active_classes}, augment={args.augment}) ==="
    )
    model = TinyCNN(
        num_classes=NUM_CLASSES,
        qat=False,
        use_bn=True,
        dropout=args.dropout,
    ).to(device)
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
        args.weight_decay,
        args.label_smoothing,
        float_ckpt,
        args,
        use_bn=True,
        active_classes=active_classes,
        class_weights=class_weights,
        warmup_epochs=min(5, max(args.pretrain_epochs // 10, 1)),
    )

    float_state = torch.load(float_ckpt, map_location=device, weights_only=False)
    eval_model = TinyCNN(num_classes=NUM_CLASSES, qat=False, use_bn=True, dropout=0.0).to(device)
    eval_model.load_state_dict(float_state["model_state"])
    eval_model.eval()
    eval_crit = nn.CrossEntropyLoss()
    float_test = run_epoch(eval_model, test_loader, eval_crit, device, active_classes)
    float_result["test_accuracy"] = float_test.accuracy
    float_result["test_balanced_accuracy"] = float_test.balanced_accuracy
    float_result["test_macro_f1"] = float_test.macro_f1
    float_result["test_min_recall"] = float_test.min_recall
    print(
        f"[{modality}:float] TEST acc={float_test.accuracy:.4f} bal={float_test.balanced_accuracy:.4f} "
        f"f1={float_test.macro_f1:.4f} min_rec={float_test.min_recall:.4f}"
    )

    sample_x, _ = next(iter(val_loader))
    sample_x = sample_x.to(device)
    with torch.no_grad():
        pre_fold = eval_model(sample_x)
    eval_model.fold_bn()
    _suppress_reserved_fc_rows(eval_model, active_classes)
    with torch.no_grad():
        post_fold = eval_model(sample_x)
    fold_err = float((pre_fold[:, :active_classes] - post_fold[:, :active_classes]).abs().max().item())
    print(f"[{modality}:bn_fold] max_abs_diff={fold_err:.2e}")
    if fold_err > 1e-3:
        raise RuntimeError(f"BN folding discrepancy too large: {fold_err}")

    print(f"\n=== Fine-tuning {modality.upper()} QAT TinyCNN (BN-folded, {device}) ===")
    qat_model = TinyCNN(num_classes=NUM_CLASSES, qat=True, use_bn=False, dropout=args.dropout * 0.5).to(device)
    qat_model.load_state_dict(eval_model.state_dict())
    qat_model.enable_fake_quant()
    qat_result = train_stage(
        qat_model,
        modality,
        "qat",
        train_loader,
        val_loader,
        device,
        args.qat_epochs,
        args.qat_lr,
        args.weight_decay * 0.5,
        0.0,
        qat_ckpt,
        args,
        use_bn=False,
        active_classes=active_classes,
        class_weights=class_weights,
        freeze_observers_after=args.freeze_observers_after,
    )

    qat_state = torch.load(qat_ckpt, map_location=device, weights_only=False)
    qat_eval = TinyCNN(num_classes=NUM_CLASSES, qat=True, use_bn=False, dropout=0.0).to(device)
    qat_eval.load_state_dict(qat_state["model_state"])
    qat_eval.enable_fake_quant()
    qat_eval.freeze_observers()
    qat_test = run_epoch(qat_eval, test_loader, eval_crit, device, active_classes)
    qat_result["test_accuracy"] = qat_test.accuracy
    qat_result["test_balanced_accuracy"] = qat_test.balanced_accuracy
    qat_result["test_macro_f1"] = qat_test.macro_f1
    qat_result["test_min_recall"] = qat_test.min_recall
    print(
        f"[{modality}:qat] TEST acc={qat_test.accuracy:.4f} bal={qat_test.balanced_accuracy:.4f} "
        f"f1={qat_test.macro_f1:.4f} min_rec={qat_test.min_recall:.4f}"
    )

    return {
        "model_version": "tinycnn_v2",
        "dataset": args.dataset,
        "active_classes": active_classes,
        "seed": args.seed,
        "float_checkpoint": str(float_ckpt.relative_to(ROOT) if float_ckpt.is_relative_to(ROOT) else float_ckpt),
        "qat_checkpoint": str(qat_ckpt.relative_to(ROOT) if qat_ckpt.is_relative_to(ROOT) else qat_ckpt),
        "bn_fold_max_abs_diff": fold_err,
        "float": float_result,
        "qat": qat_result,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=["real", "synthetic"], default="real")
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--checkpoint-dir", type=Path, default=SOFTWARE / "checkpoints")
    parser.add_argument("--modalities", nargs="+", choices=["all", *MODALITIES], default=["all"])
    parser.add_argument("--pretrain-epochs", type=int, default=140)
    parser.add_argument("--qat-epochs", type=int, default=40)
    parser.add_argument("--pretrain-lr", type=float, default=4e-3)
    parser.add_argument("--qat-lr", type=float, default=5e-4)
    parser.add_argument("--weight-decay", type=float, default=1e-4)
    parser.add_argument("--label-smoothing", type=float, default=0.02)
    parser.add_argument("--dropout", type=float, default=0.05)
    parser.add_argument("--freeze-observers-after", type=int, default=8)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--num-workers", type=int, default=0)
    parser.add_argument("--no-augment", dest="augment", action="store_false")
    parser.add_argument("--no-class-weighted", dest="class_weighted", action="store_false")
    parser.set_defaults(augment=True, class_weighted=True)
    parser.add_argument(
        "--input-divisor",
        type=float,
        default=127.0,
        help="Divide uint8 spectrogram bytes by this value before training (127.0 = [0,1]; export converts back to exact RTL uint8).",
    )
    parser.add_argument("--seed", type=int, default=20260609)
    parser.add_argument("--device", choices=["cpu", "cuda", "mps", "auto"], default="auto")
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
    print(f"Using device: {device} (dataset={args.dataset}, seed={args.seed})")

    results: dict[str, object] = {}
    for modality in resolve_modalities(args.modalities):
        set_seed(args.seed)
        results[modality] = train_modality(args, modality, device)

    args.checkpoint_dir.mkdir(parents=True, exist_ok=True)
    result_path = args.checkpoint_dir / "training_summary.json"
    result_path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(f"\nWrote {result_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
