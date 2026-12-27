"""Evaluate exported BioTF-MinGRU integer weights without requiring PyTorch."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
SOFTWARE = Path(__file__).resolve().parents[1]
if str(SOFTWARE) not in sys.path:
    sys.path.insert(0, str(SOFTWARE))

from common.cnn_reference import cnn_forward, cnn_forward_batch  # noqa: E402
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

    raw = np.load(x_path)
    hamming, twiddle = stft_transform.load_roms()
    specs = np.empty((len(raw), 32, 32), dtype=np.uint8)
    for st in range(0, len(raw), 8192):
        specs[st : st + 8192] = stft_transform.spectrogram_batch(raw[st : st + 8192], hamming, twiddle)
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


def _chunked_forward(specs: np.ndarray, params, raw_x: np.ndarray, chunk: int = 2048) -> dict[str, np.ndarray]:
    if len(specs) <= chunk:
        return cnn_forward_batch(specs, params, raw_samples=raw_x)
    parts: dict[str, list[np.ndarray]] = {"fc1": [], "logits": [], "class": [], "top1_top2_margin": []}
    for st in range(0, len(specs), chunk):
        r = cnn_forward_batch(specs[st : st + chunk], params, raw_samples=raw_x[st : st + chunk])
        for k in parts:
            parts[k].append(r[k])
    return {k: np.concatenate(v, axis=0) for k, v in parts.items()}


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
    raw_x = np.load(data_dir / f"{modality}_{args.split}_x.npy")
    specs = np.load(spec_path)
    labels = np.load(data_dir / f"{modality}_{args.split}_y.npy").astype(np.int64)
    if args.max_samples is not None:
        raw_x = raw_x[: args.max_samples]
        specs = specs[: args.max_samples]
        labels = labels[: args.max_samples]

    print(
        f"[{modality.upper()}] BioTF-MinGRU bit-exact INT8 inference on "
        f"{len(labels)} {args.dataset}/{args.split} samples (mode_in_ch={params.mode_in_ch}, ch_pool_2d={params.ch_pool_2d})",
        flush=True,
    )
    batch_res = _chunked_forward(specs, params, raw_x)
    preds = batch_res["class"]
    logits = batch_res["logits"]
    fc1 = batch_res["fc1"]
    margins = batch_res["top1_top2_margin"]

    if len(labels) > 0:
        ref0 = cnn_forward(specs[0], params, raw_samples=raw_x[0])
        assert np.array_equal(logits[0], ref0["logits"])
        assert np.array_equal(fc1[0], ref0["fc1"])
        assert int(preds[0]) == int(ref0["class"])

    metrics = compute_classification_metrics(
        labels,
        preds.astype(np.int64),
        n_classes=NUM_CLASSES,
        active_classes=active_classes,
        class_names=class_names,
    )
    metrics["mode_in_ch"] = params.mode_in_ch
    metrics["ch_pool_2d"] = params.ch_pool_2d
    metrics["shifts"] = params.shift_dict()
    metrics["mean_top1_top2_margin"] = float(np.mean(margins))
    if params.ood_envelope.enabled:
        metrics["ood_envelope"] = {
            "margin_min": params.ood_envelope.margin_min,
            "margin_max": params.ood_envelope.margin_max,
            "ac_q4_min": params.ood_envelope.ac_q4_min,
            "ac_q4_max": params.ood_envelope.ac_q4_max,
            "mav_min": params.ood_envelope.mav_min,
            "mav_max": params.ood_envelope.mav_max,
            "max_rail_cnt": params.ood_envelope.max_rail_cnt,
            "active_classes": params.ood_envelope.active_classes,
        }

    sess_path = data_dir / f"{modality}_{args.split}_session.npy"
    if sess_path.exists():
        sess = np.load(sess_path)[: len(labels)]
        per_session = {}
        for s_val in sorted(np.unique(sess).tolist()):
            mask = sess == s_val
            sm = compute_classification_metrics(
                labels[mask], preds[mask], n_classes=NUM_CLASSES, active_classes=active_classes
            )
            per_session[f"session_{int(s_val)}"] = {
                "n_samples": int(sm["n_samples"]),
                "accuracy": float(sm["accuracy"]),
                "macro_f1": float(sm["macro_f1"]),
            }
        metrics["per_session"] = per_session

    pred_path = args.report_dir / f"{modality}_{args.split}_predictions.npz"
    np.savez_compressed(pred_path, y_true=labels, y_pred=preds, logits=logits, fc1=fc1, margins=margins)
    metrics["predictions"] = str(pred_path.relative_to(ROOT) if pred_path.is_relative_to(ROOT) else pred_path)
    return metrics


def print_metrics(modality: str, metrics: dict[str, object]) -> None:
    ci = metrics["accuracy_wilson_95"]
    print(f"\n=== {modality.upper()} BioTF-MinGRU INT8 Metrics ===")
    print(
        f"Accuracy: {metrics['accuracy']:.4f} (95% Wilson [{ci['low']:.4f}, {ci['high']:.4f}]) | "
        f"BalAcc: {metrics['balanced_accuracy']:.4f} | Macro F1: {metrics['macro_f1']:.4f} | "
        f"Min Recall: {metrics['min_recall']:.4f}"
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
        "model_architecture": "BioTF-MinGRU",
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
