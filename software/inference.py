"""Evaluate exported integer CNN weights and run RTL parity checks."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SOFTWARE = Path(__file__).resolve().parent
sys.path.insert(0, str(SOFTWARE))

from common.cnn_reference import cnn_forward  # noqa: E402
from common.weight_image import decode_weight_image  # noqa: E402
from train import MODALITIES, NUM_CLASSES, ensure_spectrogram_cache  # noqa: E402


def read_hex_image(path: Path) -> list[int]:
    values = []
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        values.append(int(line, 16) & 0xFF)
    return values + [0] * (512 - len(values))


def confusion_and_metrics(y_true: np.ndarray, y_pred: np.ndarray, n_classes: int) -> dict[str, object]:
    cm = np.zeros((n_classes, n_classes), dtype=np.int64)
    for truth, pred in zip(y_true, y_pred):
        cm[int(truth), int(pred)] += 1

    per_class = []
    for idx in range(n_classes):
        tp = int(cm[idx, idx])
        fp = int(cm[:, idx].sum() - tp)
        fn = int(cm[idx, :].sum() - tp)
        precision = tp / (tp + fp) if tp + fp else 0.0
        sensitivity = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * sensitivity / (precision + sensitivity) if precision + sensitivity else 0.0
        per_class.append(
            {
                "class": idx,
                "precision": precision,
                "sensitivity": sensitivity,
                "f1": f1,
                "support": int(cm[idx, :].sum()),
            }
        )

    accuracy = float(np.trace(cm) / max(cm.sum(), 1))
    macro_f1 = float(np.mean([item["f1"] for item in per_class]))
    return {
        "accuracy": accuracy,
        "macro_f1": macro_f1,
        "per_class": per_class,
        "confusion_matrix": cm.tolist(),
    }


def evaluate_modality(args: argparse.Namespace, modality: str) -> dict[str, object]:
    weight_path = args.weights_dir / f"{modality}_weights.hex"
    if not weight_path.exists():
        raise FileNotFoundError(weight_path)
    params = decode_weight_image(read_hex_image(weight_path), n_classes=NUM_CLASSES)

    spec_path = ensure_spectrogram_cache(args.data_dir, modality, "test")
    specs = np.load(spec_path, mmap_mode="r")
    labels = np.load(args.data_dir / f"{modality}_test_y.npy")
    if args.max_samples is not None:
        specs = specs[: args.max_samples]
        labels = labels[: args.max_samples]

    preds = np.empty(len(labels), dtype=np.uint8)
    logits = np.empty((len(labels), NUM_CLASSES), dtype=np.int16)
    print(f"[{modality.upper()}] integer reference inference on {len(labels)} test samples")
    for idx in range(len(labels)):
        result = cnn_forward(specs[idx], params)
        preds[idx] = int(result["class"])
        logits[idx] = np.asarray(result["logits"], dtype=np.int16)
        if (idx + 1) % 250 == 0 or idx + 1 == len(labels):
            print(f"  inferred {idx + 1}/{len(labels)}")

    metrics = confusion_and_metrics(labels.astype(np.int64), preds.astype(np.int64), NUM_CLASSES)
    pred_path = args.report_dir / f"{modality}_test_predictions.npz"
    np.savez_compressed(pred_path, y_true=labels, y_pred=preds, logits=logits)
    metrics["predictions"] = str(pred_path.relative_to(ROOT) if pred_path.is_relative_to(ROOT) else pred_path)
    return metrics


def run_parity(args: argparse.Namespace) -> dict[str, object]:
    cmd = [
        sys.executable,
        str(ROOT / "verification" / "scratch" / "cnn_parity_iverilog.py"),
        "--n-classes",
        str(NUM_CLASSES),
        "--weights-dir",
        str(args.weights_dir),
        "--frames",
        str(args.parity_frames),
    ]
    proc = subprocess.run(cmd, cwd=ROOT, text=True, capture_output=True)
    log_path = args.report_dir / "cnn_parity_iverilog.log"
    log_path.write_text(proc.stdout + proc.stderr, encoding="utf-8")
    print(proc.stdout)
    return {
        "returncode": proc.returncode,
        "log": str(log_path.relative_to(ROOT) if log_path.is_relative_to(ROOT) else log_path),
        "byte_exact": proc.returncode == 0 and "BYTE-EXACT" in proc.stdout,
    }


def print_metrics(modality: str, metrics: dict[str, object]) -> None:
    print(f"\n=== {modality.upper()} Test Metrics ===")
    print(f"Accuracy: {metrics['accuracy']:.4f}")
    print(f"Macro F1: {metrics['macro_f1']:.4f}")
    print("Confusion matrix rows=true cols=pred:")
    for row in metrics["confusion_matrix"]:
        print("  " + " ".join(f"{int(v):4d}" for v in row))
    print("Per-class F1 / Sensitivity:")
    for item in metrics["per_class"]:
        print(
            f"  class {item['class']}: "
            f"f1={item['f1']:.4f} sensitivity={item['sensitivity']:.4f} support={item['support']}"
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=SOFTWARE / "dataset")
    parser.add_argument("--weights-dir", type=Path, default=SOFTWARE / "weights")
    parser.add_argument("--report-dir", type=Path, default=SOFTWARE / "reports")
    parser.add_argument("--modalities", nargs="+", choices=["all", *MODALITIES], default=["all"])
    parser.add_argument("--max-samples", type=int, default=None)
    parser.add_argument("--skip-parity", action="store_true")
    parser.add_argument("--parity-frames", type=int, default=3)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    args.report_dir.mkdir(parents=True, exist_ok=True)
    modalities = list(MODALITIES) if "all" in args.modalities else args.modalities

    report: dict[str, object] = {"modalities": {}}
    for modality in modalities:
        metrics = evaluate_modality(args, modality)
        report["modalities"][modality] = metrics
        print_metrics(modality, metrics)

    if not args.skip_parity:
        report["parity"] = run_parity(args)

    report_path = args.report_dir / "integer_inference_report.json"
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {report_path}")

    if not args.skip_parity and not report["parity"]["byte_exact"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
