"""Fine-tune exported TinyCNN parameters against exact RTL integer arithmetic.

Uses properly scaled straight-through estimators (STE) with clipping masks:
  - ``scaled = x / (2**s)``
  - ``q = clamp(floor(scaled), low, high)``
  - backward gradient = ``(1 / 2**s) * (low <= scaled <= high)``

Forward outputs are guaranteed bit-exact with ``ml/common/cnn_reference.py``
and ``rtl/ai/cnn_engine.v``.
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

ROOT = Path(__file__).resolve().parents[2]
SOFTWARE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOFTWARE))

from common.cnn_reference import cnn_forward  # noqa: E402
from common.dataset_utils import (  # noqa: E402
    MODALITIES,
    NUM_CLASSES,
    compute_classification_metrics,
    infer_active_classes,
    resolve_data_dir,
)
from common.weight_image import CnnParams, decode_weight_image, encode_weight_image, read_hex_image  # noqa: E402
from quantization.export_weights import BIAS_SAFE_LIMIT, write_hex, write_mi  # noqa: E402
from training.train import (  # noqa: E402
    SpectrogramDataset,
    augment_spectrogram_batch,
    compute_class_weights,
    ensure_spectrogram_cache,
    pick_device,
    set_seed,
)


class _SteIntegerFn(torch.autograd.Function):
    """Round-to-nearest-even and clamp with masked straight-through gradient."""

    @staticmethod
    def forward(ctx, value: torch.Tensor, low: float, high: float) -> torch.Tensor:
        mask = (value >= low) & (value <= high)
        ctx.save_for_backward(mask)
        return torch.clamp(torch.round(value), low, high)

    @staticmethod
    def backward(ctx, grad_output: torch.Tensor):
        (mask,) = ctx.saved_tensors
        return grad_output * mask.to(grad_output.dtype), None, None


class _SteShiftClipFn(torch.autograd.Function):
    """Exact arithmetic right-shift + clamp in forward, exact (1/2**s) masked STE in backward."""

    @staticmethod
    def forward(ctx, value: torch.Tensor, shift: int, low: float, high: float) -> torch.Tensor:
        scale = float(1 << shift)
        scaled = value / scale
        mask = (scaled >= low) & (scaled <= high)
        ctx.save_for_backward(mask)
        ctx.inv_scale = 1.0 / scale
        return torch.clamp(torch.floor(scaled), low, high)

    @staticmethod
    def backward(ctx, grad_output: torch.Tensor):
        (mask,) = ctx.saved_tensors
        return grad_output * mask.to(grad_output.dtype) * ctx.inv_scale, None, None, None


def ste_integer(value: torch.Tensor, low: int, high: int) -> torch.Tensor:
    return _SteIntegerFn.apply(value, float(low), float(high))


def ste_shift_clip(value: torch.Tensor, shift: int, low: int = -127, high: int = 127) -> torch.Tensor:
    return _SteShiftClipFn.apply(value, int(shift), float(low), float(high))


class HardwareTinyCNN(nn.Module):
    """Differentiable TinyCNN training wrapper whose forward pass is bit-exact with RTL."""

    def __init__(self, params: CnnParams) -> None:
        super().__init__()
        self.conv1_w = nn.Parameter(torch.tensor(params.conv1_w, dtype=torch.float32).unsqueeze(1))
        self.dw2_w = nn.Parameter(torch.tensor(params.dw2_w, dtype=torch.float32).unsqueeze(1))
        self.pw2_w = nn.Parameter(torch.tensor(params.pw2_w, dtype=torch.float32).reshape(16, 8, 1, 1))
        self.fc_w = nn.Parameter(torch.tensor(params.fc_w, dtype=torch.float32))
        self.conv1_b = nn.Parameter(torch.tensor(params.conv1_b, dtype=torch.float32))
        self.dw2_b = nn.Parameter(torch.tensor(params.dw2_b, dtype=torch.float32))
        self.pw2_b = nn.Parameter(torch.tensor(params.pw2_b, dtype=torch.float32))
        self.fc_b = nn.Parameter(torch.tensor(params.fc_b, dtype=torch.float32))
        self.shift_c1 = int(params.shift_c1)
        self.shift_dw2 = int(params.shift_dw2)
        self.shift_pw2 = int(params.shift_pw2)
        self.shift_fc = int(params.shift_fc)

    @staticmethod
    def _weight(value: torch.Tensor) -> torch.Tensor:
        return ste_integer(value, -127, 127)

    @staticmethod
    def _bias(value: torch.Tensor) -> torch.Tensor:
        return ste_integer(value, -BIAS_SAFE_LIMIT, BIAS_SAFE_LIMIT)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = F.conv2d(x, self._weight(self.conv1_w), self._bias(self.conv1_b), padding=1)
        x = ste_shift_clip(x, self.shift_c1, 0, 127)
        x = F.max_pool2d(x, kernel_size=2, stride=2)

        x = F.conv2d(x, self._weight(self.dw2_w), self._bias(self.dw2_b), padding=1, groups=8)
        x = ste_shift_clip(x, self.shift_dw2, 0, 127)
        x = F.conv2d(x, self._weight(self.pw2_w), self._bias(self.pw2_b))
        x = ste_shift_clip(x, self.shift_pw2, 0, 127)
        x = F.max_pool2d(x, kernel_size=2, stride=2)

        n = x.shape[0]
        bands = x.reshape(n, 16, 8, 4, 2)
        max_bc = bands.amax(dim=(2, 4)).permute(0, 2, 1).reshape(n, 64)
        sum_bc = bands.sum(dim=(2, 4)).permute(0, 2, 1).reshape(n, 64)
        avg_bc = ste_shift_clip(sum_bc, 4, 0, 127)
        feat = torch.cat([max_bc, avg_bc], dim=1)

        x = F.linear(feat, self._weight(self.fc_w), self._bias(self.fc_b))
        return ste_shift_clip(x, self.shift_fc, -127, 127)

    def clamp_parameters(self, active_classes: int = NUM_CLASSES) -> None:
        with torch.no_grad():
            for param in (self.conv1_w, self.dw2_w, self.pw2_w, self.fc_w):
                param.clamp_(-127.0, 127.0)
            for param in (self.conv1_b, self.dw2_b, self.pw2_b, self.fc_b):
                param.clamp_(float(-BIAS_SAFE_LIMIT), float(BIAS_SAFE_LIMIT))
            if active_classes < NUM_CLASSES:
                self.fc_w[active_classes:, :].zero_()
                neg_bias = -float(min(BIAS_SAFE_LIMIT, 127 << self.shift_fc))
                self.fc_b[active_classes:].fill_(neg_bias)

    def to_params(self) -> CnnParams:
        def weight(value: torch.Tensor) -> np.ndarray:
            return np.clip(np.rint(value.detach().cpu().numpy()), -127, 127).astype(np.int8)

        def bias(value: torch.Tensor) -> np.ndarray:
            return np.clip(np.rint(value.detach().cpu().numpy()), -BIAS_SAFE_LIMIT, BIAS_SAFE_LIMIT).astype(np.int32)

        return CnnParams(
            conv1_w=weight(self.conv1_w)[:, 0],
            dw2_w=weight(self.dw2_w)[:, 0],
            pw2_w=weight(self.pw2_w).reshape(16, 8),
            fc_w=weight(self.fc_w),
            conv1_b=bias(self.conv1_b),
            dw2_b=bias(self.dw2_b),
            pw2_b=bias(self.pw2_b),
            fc_b=bias(self.fc_b),
            shift_c1=self.shift_c1,
            shift_dw2=self.shift_dw2,
            shift_pw2=self.shift_pw2,
            shift_fc=self.shift_fc,
        )


def load_params(path: Path) -> CnnParams:
    return decode_weight_image(read_hex_image(path), n_classes=NUM_CLASSES)


def evaluate_model(
    model: nn.Module,
    loader: DataLoader,
    device: torch.device,
    active_classes: int = NUM_CLASSES,
) -> tuple[float, float, float, float]:
    """Return (accuracy, balanced_accuracy, macro_f1, min_recall) using RTL tie-breaking argmax."""
    model.eval()
    all_preds: list[np.ndarray] = []
    all_truth: list[np.ndarray] = []
    with torch.no_grad():
        for features, labels in loader:
            features = features.to(device)
            logits = model(features).detach().cpu().numpy()
            all_preds.append(logits.argmax(axis=1))
            all_truth.append(labels.numpy())
    preds = np.concatenate(all_preds, axis=0)
    truth = np.concatenate(all_truth, axis=0)
    metrics = compute_classification_metrics(
        truth,
        preds,
        n_classes=NUM_CLASSES,
        active_classes=active_classes,
    )
    return (
        float(metrics["accuracy"]),
        float(metrics["balanced_accuracy"]),
        float(metrics["macro_f1"]),
        float(metrics["min_recall"]),
    )


def verify_bit_exact(model: HardwareTinyCNN, params: CnnParams, specs: np.ndarray, count: int = 32) -> None:
    """Assert 100% bit-exact logits parity between HardwareTinyCNN and cnn_reference."""
    model_cpu = HardwareTinyCNN(params).eval()
    n = min(count, len(specs))
    batch = torch.from_numpy(np.asarray(specs[:n], dtype=np.float32).copy()).unsqueeze(1)
    with torch.no_grad():
        torch_logits = model_cpu(batch).numpy().astype(np.int8)
    for i in range(n):
        ref = cnn_forward(specs[i], params)
        if not np.array_equal(torch_logits[i], ref["logits"]):
            raise AssertionError(
                f"HardwareTinyCNN vs cnn_reference mismatch at sample {i}: "
                f"torch={torch_logits[i].tolist()} ref={ref['logits'].tolist()}"
            )


def fine_tune(args: argparse.Namespace, modality: str, device: torch.device) -> dict[str, object]:
    data_dir = resolve_data_dir(args.data_dir, args.dataset)
    active_classes = infer_active_classes(data_dir, modality)
    weights_path = args.weights_dir / f"{modality}_weights.hex"
    init_params = load_params(weights_path)
    model = HardwareTinyCNN(init_params).to(device)
    model.clamp_parameters(active_classes)

    train_spec = ensure_spectrogram_cache(data_dir, modality, "train")
    val_spec = ensure_spectrogram_cache(data_dir, modality, "val")
    train_y_path = data_dir / f"{modality}_train_y.npy"
    train_ds = SpectrogramDataset(train_spec, train_y_path)
    val_ds = SpectrogramDataset(val_spec, data_dir / f"{modality}_val_y.npy")
    train_loader = DataLoader(train_ds, batch_size=args.batch_size, shuffle=True)
    val_loader = DataLoader(val_ds, batch_size=args.batch_size, shuffle=False)

    # Estimate natural INT8 logit spread on val so CrossEntropyLoss temperature matches float scale
    model.eval()
    val_logit_samples = []
    with torch.no_grad():
        for vb, _ in val_loader:
            val_logit_samples.append(model(vb.to(device))[:, :active_classes].cpu())
    val_logit_std = float(torch.cat(val_logit_samples, dim=0).std().item())
    temperature = float(args.temperature) if args.temperature > 0.0 else max(3.0, val_logit_std / 2.0)

    param_groups = [
        {"params": [model.conv1_w, model.dw2_w, model.pw2_w, model.fc_w], "lr": args.weight_lr},
        {"params": [model.conv1_b], "lr": args.bias_lr * float(1 << max(model.shift_c1 - 3, 0))},
        {"params": [model.dw2_b], "lr": args.bias_lr * float(1 << max(model.shift_dw2 - 3, 0))},
        {"params": [model.pw2_b], "lr": args.bias_lr * float(1 << max(model.shift_pw2 - 3, 0))},
        {"params": [model.fc_b], "lr": args.bias_lr * float(1 << max(model.shift_fc - 3, 0))},
    ]
    optimizer = torch.optim.AdamW(param_groups, weight_decay=0.0)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=max(args.epochs, 1))
    class_weights = compute_class_weights(np.load(train_y_path), active_classes) if args.class_weighted else None
    criterion = nn.CrossEntropyLoss(weight=class_weights.to(device) if class_weights is not None else None)

    init_acc, init_bal, init_f1, init_min_rec = evaluate_model(model, val_loader, device, active_classes)
    best_score = (round(init_f1, 6), round(init_bal, 6), round(init_acc, 6))
    best_metrics = (init_acc, init_bal, init_f1, init_min_rec)
    best_epoch = 0
    best_state = {key: value.detach().cpu().clone() for key, value in model.state_dict().items()}
    print(
        f"[{modality}:hardware] initial val_acc={init_acc:.4f} val_bal={init_bal:.4f} "
        f"val_f1={init_f1:.4f} val_min_rec={init_min_rec:.4f} T={temperature:.2f} "
        f"shifts=({model.shift_c1},{model.shift_dw2},{model.shift_pw2},{model.shift_fc})"
    )

    for epoch in range(1, args.epochs + 1):
        model.train()
        total_correct = 0
        total = 0
        for features, labels in train_loader:
            features = features.to(device)
            if args.augment:
                features = augment_spectrogram_batch(
                    features,
                    input_divisor=1.0,
                    time_shift_max=2,
                    gain_low=0.90,
                    gain_high=1.10,
                    noise_std_u8=0.5,
                    time_mask_prob=0.08,
                ).round()
            labels = labels.to(device)
            optimizer.zero_grad(set_to_none=True)
            logits = model(features)
            loss = criterion(logits[:, :active_classes] / temperature, labels)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=5.0)
            optimizer.step()
            model.clamp_parameters(active_classes)
            total_correct += int((logits.argmax(dim=1) == labels).sum().item())
            total += int(labels.numel())
        scheduler.step()

        val_acc, val_bal, val_f1, val_min_rec = evaluate_model(model, val_loader, device, active_classes)
        score = (round(val_f1, 6), round(val_bal, 6), round(val_acc, 6))
        if score > best_score:
            best_score = score
            best_metrics = (val_acc, val_bal, val_f1, val_min_rec)
            best_epoch = epoch
            best_state = {key: value.detach().cpu().clone() for key, value in model.state_dict().items()}

        if epoch == 1 or epoch % 15 == 0 or epoch == args.epochs or epoch == best_epoch:
            print(
                f"[{modality}:hardware] epoch {epoch:03d}/{args.epochs:03d} "
                f"train_acc={total_correct / max(total, 1):.4f} "
                f"val_acc={val_acc:.4f} val_bal={val_bal:.4f} "
                f"val_f1={val_f1:.4f} val_min_rec={val_min_rec:.4f}"
            )

    model.load_state_dict(best_state)
    model.clamp_parameters(active_classes)
    params = model.to_params()

    val_specs_arr = np.load(val_spec, mmap_mode="r")
    verify_bit_exact(model, params, val_specs_arr, count=64)

    payload = encode_weight_image(params)
    write_hex(weights_path, payload)
    if args.update_rtl:
        rtl_dir = ROOT / "rtl" / "roms" / modality
        write_hex(rtl_dir / "cnn_weights.hex", payload)
        write_mi(rtl_dir / "cnn_weights.mi", payload)

    meta_path = args.weights_dir / f"{modality}_quantization.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    meta.update(
        {
            "model_version": "tinycnn_v2",
            "dataset": args.dataset,
            "active_classes": active_classes,
            "stage": "hardware_ste_finetuned",
            "shifts": {
                "conv1": params.shift_c1,
                "dw2": params.shift_dw2,
                "pw2": params.shift_pw2,
                "fc": params.shift_fc,
            },
            "hardware_finetune_val_accuracy": best_metrics[0],
            "hardware_finetune_val_balanced_accuracy": best_metrics[1],
            "hardware_finetune_val_macro_f1": best_metrics[2],
            "hardware_finetune_val_min_recall": best_metrics[3],
            "hardware_finetune_best_epoch": best_epoch,
        }
    )
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    checkpoint_path = args.checkpoint_dir / f"{modality}_best_hardware.pt"
    torch.save(
        {
            "model_version": "tinycnn_v2",
            "dataset": args.dataset,
            "active_classes": active_classes,
            "model_state": best_state,
            "modality": modality,
            "best_epoch": best_epoch,
            "best_val_accuracy": best_metrics[0],
            "best_val_balanced_accuracy": best_metrics[1],
            "best_val_macro_f1": best_metrics[2],
            "best_val_min_recall": best_metrics[3],
            "shifts": {
                "conv1": params.shift_c1,
                "dw2": params.shift_dw2,
                "pw2": params.shift_pw2,
                "fc": params.shift_fc,
            },
        },
        checkpoint_path,
    )
    return {
        "best_epoch": best_epoch,
        "initial_val_accuracy": init_acc,
        "initial_val_macro_f1": init_f1,
        "best_val_accuracy": best_metrics[0],
        "best_val_balanced_accuracy": best_metrics[1],
        "best_val_macro_f1": best_metrics[2],
        "best_val_min_recall": best_metrics[3],
        "shifts": {
            "conv1": params.shift_c1,
            "dw2": params.shift_dw2,
            "pw2": params.shift_pw2,
            "fc": params.shift_fc,
        },
        "checkpoint": str(checkpoint_path.relative_to(ROOT) if checkpoint_path.is_relative_to(ROOT) else checkpoint_path),
        "weights": str(weights_path.relative_to(ROOT) if weights_path.is_relative_to(ROOT) else weights_path),
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=["real", "synthetic"], default="real")
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--weights-dir", type=Path, default=SOFTWARE / "weights")
    parser.add_argument("--checkpoint-dir", type=Path, default=SOFTWARE / "checkpoints")
    parser.add_argument("--modalities", nargs="+", choices=["all", *MODALITIES], default=["all"])
    parser.add_argument("--epochs", type=int, default=65)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--weight-lr", type=float, default=0.05)
    parser.add_argument("--bias-lr", type=float, default=0.18)
    parser.add_argument(
        "--temperature",
        type=float,
        default=0.0,
        help="Logit temperature for CE loss during STE training (<=0 auto-calibrates from val logit std).",
    )
    parser.add_argument("--seed", type=int, default=20260713)
    parser.add_argument("--device", choices=["cpu", "cuda", "mps", "auto"], default="auto")
    parser.add_argument("--no-augment", dest="augment", action="store_false")
    parser.add_argument("--no-class-weighted", dest="class_weighted", action="store_false")
    parser.add_argument("--no-update-rtl", dest="update_rtl", action="store_false")
    parser.add_argument("--no-pack", dest="pack", action="store_false")
    parser.set_defaults(augment=True, class_weighted=True, update_rtl=True, pack=True)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    set_seed(args.seed)
    args.checkpoint_dir.mkdir(parents=True, exist_ok=True)
    device = pick_device(args.device)
    print(f"Hardware STE fine-tuning on device: {device} (dataset={args.dataset}, seed={args.seed})")
    modalities = list(MODALITIES) if "all" in args.modalities else args.modalities
    results = {}
    for modality in modalities:
        set_seed(args.seed)
        results[modality] = fine_tune(args, modality, device)

    summary_path = args.checkpoint_dir / "hardware_training_summary.json"
    summary_path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")

    if args.pack:
        if not args.update_rtl:
            raise ValueError("--no-update-rtl cannot be combined with packing via pack_weight_image.py")
        subprocess.run(
            [
                sys.executable,
                str(SOFTWARE / "quantization" / "pack_weight_image.py"),
                "--project-root",
                str(ROOT),
                "--out",
                "ml/weights/biomed_weights.bin",
                "--manifest",
                "ml/weights/biomed_weights_manifest.json",
            ],
            cwd=ROOT,
            check=True,
        )
    print(f"Wrote {summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
