"""Evaluate exported TinyCNN integer weights without requiring PyTorch."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
SOFTWARE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOFTWARE))

from common.cnn_reference import cnn_forward  # noqa: E402
from common.dataset_utils import (  # noqa: E402
    MODALITIES,
    NUM_CLASSES,
    compute_classification_metrics,
    file_sha256,
    infer_active_classes,
    load_dataset_metadata,
    resolve_data_dir,
)
from common.weight_image import decode_weight_image, read_hex_image  # noqa: E402
from preprocess import stft_transform  # noqa: E402


def ensure_spectrogram_cache_notorch(data_dir: Path, modality: str, split: str) -> Path:
    spec_path = data_dir / f"{modality}_{split}_spec.npy"
    meta_path = spec_path.with_suffix(".meta.json")
    x_path = data_dir / f"{modality}_{split}_x.npy"
    if not x_path.exists():
        raise FileNotFoundError(x_path)
    expected_fp = stft_transform.cache_fingerprint()
    source_sha = file_sha256(x_path)
    if spec_path.exists() and meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            meta = {}
        if meta.get("stft_fingerprint") == expected_fp and meta.get("source_sha256") == source_sha:
            return spec_path

    raw = np.load(x_path, mmap_mode="r")
    hamming, twiddle = stft_transform.load_roms()
    specs = np.empty((len(raw), stft_transform.HOPS, stft_transform.BINS), dtype=np.uint8)
    for idx in range(len(raw)):
        specs[idx] = stft_transform.spectrogram(raw[idx], hamming, twiddle)
    np.save(spec_path, specs)
    meta_path.write_text(
        json.dumps(
            {
                "stft_version": stft_transform.IMPLEMENTATION_VERSION,
                "stft_fingerprint": expected_fp,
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


def evaluate_modality(args: argparse.Namespace, modality: str) -> dict[str, object]:
    data_dir = resolve_data_dir(args.data_dir, args.dataset)
    active_classes = infer_active_classes(data_dir, modality)
    ds_meta = load_dataset_metadata(data_dir)
    class_names = ds_meta.get("modalities", {}).get(modality, {}).get("classes")

    weight_path = args.weights_dir / f"{modality}_weights.hex"
    if not weight_path.exists():
        raise FileNotFoundError(weight_path)
    params = decode_weight_image(read_hex_image(weight_path), n_classes=NUM_CLASSES)

    spec_path = ensure_spectrogram_cache_notorch(data_dir, modality, args.split)
    specs = np.load(spec_path, mmap_mode="r")
    labels = np.load(data_dir / f"{modality}_{args.split}_y.npy")
    if args.max_samples is not None:
        specs = specs[: args.max_samples]
        labels = labels[: args.max_samples]

    preds = np.empty(len(labels), dtype=np.uint8)
    logits = np.empty((len(labels), NUM_CLASSES), dtype=np.int8)
    print(f"[{modality.upper()}] TinyCNN bit-exact INT8 inference on {len(labels)} {args.dataset}/{args.split} samples")
    for idx in range(len(labels)):
        result = cnn_forward(specs[idx], params)
        preds[idx] = int(result["class"])
        logits[idx] = np.asarray(result["logits"], dtype=np.int8)
        if (idx + 1) % 300 == 0 or idx + 1 == len(labels):
            print(f"  inferred {idx + 1}/{len(labels)}")

    metrics = compute_classification_metrics(
        labels.astype(np.int64),
        preds.astype(np.int64),
        n_classes=NUM_CLASSES,
        active_classes=active_classes,
        class_names=class_names,
    )
    metrics["shifts"] = {
        "conv1": params.shift_c1,
        "dw2": params.shift_dw2,
        "pw2": params.shift_pw2,
        "fc": params.shift_fc,
    }
    pred_path = args.report_dir / f"{modality}_{args.split}_predictions.npz"
    np.savez_compressed(pred_path, y_true=labels, y_pred=preds, logits=logits)
    metrics["predictions"] = str(pred_path.relative_to(ROOT) if pred_path.is_relative_to(ROOT) else pred_path)
    return metrics


def print_metrics(modality: str, metrics: dict[str, object]) -> None:
    ci = metrics["accuracy_wilson_95"]
    print(f"\n=== {modality.upper()} INT8 Metrics ===")
    print(
        f"Accuracy: {metrics['accuracy']:.4f} (95% Wilson [{ci['low']:.4f}, {ci['high']:.4f}]) | "
        f"BalAcc: {metrics['balanced_accuracy']:.4f} | Macro F1: {metrics['macro_f1']:.4f} | "
        f"Min Recall: {metrics['min_recall']:.4f} | Shifts: {metrics['shifts']}"
    )
    print("Confusion matrix rows=true cols=pred:")
    for row in metrics["confusion_matrix"]:
        print("  " + " ".join(f"{int(v):4d}" for v in row))
    print("Per-class F1 / Recall:")
    for item in metrics["per_class"]:
        if not item["active"] and item["support"] == 0:
            continue
        label = item.get("name", f"class {item['class']}")
        print(
            f"  class {item['class']} ({label}): "
            f"f1={item['f1']:.4f} precision={item['precision']:.4f} "
            f"recall={item['recall']:.4f} support={item['support']}"
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=["real", "synthetic"], default="real")
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--weights-dir", type=Path, default=SOFTWARE / "weights")
    parser.add_argument("--report-dir", type=Path, default=SOFTWARE / "reports")
    parser.add_argument("--report-name", type=str, default="integer_inference_report.json")
    parser.add_argument("--modalities", nargs="+", choices=["all", *MODALITIES], default=["all"])
    parser.add_argument("--split", choices=["train", "val", "test"], default="test")
    parser.add_argument("--max-samples", type=int, default=None)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    args.report_dir.mkdir(parents=True, exist_ok=True)
    modalities = list(MODALITIES) if "all" in args.modalities else args.modalities

    report: dict[str, object] = {
        "model_version": "tinycnn_v2",
        "dataset": args.dataset,
        "split": args.split,
        "modalities": {},
    }
    for modality in modalities:
        metrics = evaluate_modality(args, modality)
        report["modalities"][modality] = metrics
        print_metrics(modality, metrics)

    report_path = args.report_dir / args.report_name
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"\nWrote {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
