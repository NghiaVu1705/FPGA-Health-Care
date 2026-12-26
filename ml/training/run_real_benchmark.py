"""Run 3-seed real PhysioNet TinyCNN training, quantization, hardware-STE, and deployment.

Strictly prevents test-set leakage:
  - Trains 3 independent seeds on ``ml/data/real/`` (patient-disjoint verified).
  - Selects the winning deployed model per modality purely by validation macro-F1
    (tie-breaking on validation balanced accuracy, then validation accuracy).
  - Reports 3-seed mean +/- std accuracy, balanced accuracy, macro-F1, per-class
    recall, and 95% Wilson confidence intervals on the held-out patient-disjoint
    test set in ``ml/reports/real_physionet_report.json``.
  - Deploys the winning validation-selected INT8 weights atomically to
    ``ml/weights/``, ``rtl/roms/{eeg,ecg,emg}/cnn_weights.{hex,mi}``, and
    ``rtl/roms/biomed_weights.hex``.
  - Exports 30 unbiased randomly sampled real test windows per modality (90 total)
    to ``ml/reports/unbiased_rtl_parity_vectors.npz`` for DV RTL parity testing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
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
    infer_active_classes,
    load_dataset_metadata,
    resolve_data_dir,
    verify_patient_disjoint,
)
from common.weight_image import decode_weight_image, read_hex_image  # noqa: E402
from quantization.export_weights import write_hex, write_mi  # noqa: E402

DEFAULT_SEEDS = [20260609, 20260713, 20261226]


def _run(cmd: list[str]) -> None:
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=ROOT, check=True)


def _eval_int8_split(
    data_dir: Path,
    weights_hex: Path,
    modality: str,
    split: str,
    class_names: list[str] | None,
) -> tuple[dict[str, object], np.ndarray, np.ndarray, np.ndarray]:
    active_classes = infer_active_classes(data_dir, modality)
    params = decode_weight_image(read_hex_image(weights_hex), n_classes=NUM_CLASSES)
    specs = np.load(data_dir / f"{modality}_{split}_spec.npy", mmap_mode="r")
    labels = np.load(data_dir / f"{modality}_{split}_y.npy").astype(np.int64)
    preds = np.empty(len(labels), dtype=np.uint8)
    logits = np.empty((len(labels), NUM_CLASSES), dtype=np.int8)
    for i in range(len(labels)):
        res = cnn_forward(specs[i], params)
        preds[i] = int(res["class"])
        logits[i] = np.asarray(res["logits"], dtype=np.int8)
    metrics = compute_classification_metrics(
        labels, preds, n_classes=NUM_CLASSES, active_classes=active_classes, class_names=class_names
    )
    metrics["shifts"] = {
        "conv1": params.shift_c1,
        "dw2": params.shift_dw2,
        "pw2": params.shift_pw2,
        "fc": params.shift_fc,
    }
    return metrics, labels, preds, logits


def _mean_std(vals: list[float]) -> dict[str, float]:
    arr = np.asarray(vals, dtype=np.float64)
    return {
        "mean": float(np.mean(arr)),
        "std": float(np.std(arr, ddof=1)) if len(arr) > 1 else 0.0,
        "min": float(np.min(arr)),
        "max": float(np.max(arr)),
    }


def export_unbiased_parity_vectors(
    data_dir: Path,
    weights_dir: Path,
    out_npz: Path,
    *,
    per_modality: int = 30,
    seed: int = 20261226,
) -> dict[str, object]:
    """Sample unbiased (non-curated, seed-fixed) held-out real test windows for DV RTL parity."""
    payload: dict[str, np.ndarray] = {}
    summary: dict[str, object] = {"seed": seed, "samples_per_modality": per_modality, "modalities": {}}
    for modality in MODALITIES:
        x = np.load(data_dir / f"{modality}_test_x.npy")
        y = np.load(data_dir / f"{modality}_test_y.npy").astype(np.uint8)
        spec = np.load(data_dir / f"{modality}_test_spec.npy")
        pid = np.load(data_dir / f"{modality}_test_pid.npy")
        params = decode_weight_image(read_hex_image(weights_dir / f"{modality}_weights.hex"), n_classes=NUM_CLASSES)

        sample_seed = int(hashlib.sha256(f"parity:{seed}:{modality}".encode("ascii")).hexdigest()[:8], 16)
        rng = np.random.default_rng(sample_seed)
        k = min(per_modality, len(y))
        indices = np.sort(rng.choice(len(y), size=k, replace=False)).astype(np.int32)

        exp_logits = np.empty((k, NUM_CLASSES), dtype=np.int8)
        exp_classes = np.empty(k, dtype=np.uint8)
        for i, idx in enumerate(indices):
            res = cnn_forward(spec[idx], params)
            exp_logits[i] = np.asarray(res["logits"], dtype=np.int8)
            exp_classes[i] = int(res["class"])

        payload[f"{modality}_indices"] = indices
        payload[f"{modality}_x"] = x[indices].astype(np.int16)
        payload[f"{modality}_spec"] = spec[indices].astype(np.uint8)
        payload[f"{modality}_y_true"] = y[indices].astype(np.uint8)
        payload[f"{modality}_expected_logits"] = exp_logits
        payload[f"{modality}_expected_class"] = exp_classes
        payload[f"{modality}_pid"] = pid[indices]

        acc = float(np.mean(exp_classes == y[indices]))
        summary["modalities"][modality] = {
            "count": int(k),
            "unique_subjects": int(len(set(pid[indices].tolist()))),
            "subset_accuracy": acc,
        }

    out_npz.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(out_npz, **payload)
    print(f"Wrote unbiased RTL parity vectors ({per_modality} x 3 = {per_modality * 3} windows): {out_npz}")
    return summary


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--work-dir", type=Path, required=True, help="Scratch dir for per-seed trials.")
    parser.add_argument("--seeds", type=int, nargs="+", default=DEFAULT_SEEDS)
    parser.add_argument("--pretrain-epochs", type=int, default=120)
    parser.add_argument("--qat-epochs", type=int, default=40)
    parser.add_argument("--hw-epochs", type=int, default=65)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--device", choices=["cpu", "cuda", "mps", "auto"], default="auto")
    parser.add_argument("--no-deploy", dest="deploy", action="store_false")
    parser.set_defaults(deploy=True)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    data_dir = resolve_data_dir(args.data_dir, "real")
    ds_meta = load_dataset_metadata(data_dir)
    subject_counts: dict[str, dict[str, int]] = {}
    for mod in MODALITIES:
        subject_counts[mod] = verify_patient_disjoint(data_dir, mod)
    print("Verified zero patient leakage across all modalities:", subject_counts, flush=True)

    args.work_dir.mkdir(parents=True, exist_ok=True)
    seed_runs: dict[str, list[dict[str, object]]] = {mod: [] for mod in MODALITIES}

    for seed in args.seeds:
        seed_dir = args.work_dir / f"seed_{seed}"
        ckpt_dir = seed_dir / "checkpoints"
        wgt_dir = seed_dir / "weights"
        ckpt_dir.mkdir(parents=True, exist_ok=True)
        wgt_dir.mkdir(parents=True, exist_ok=True)

        print(f"\n==================== SEED {seed} ====================", flush=True)
        _run(
            [
                sys.executable,
                str(SOFTWARE / "training" / "train.py"),
                "--dataset",
                "real",
                "--data-dir",
                str(data_dir),
                "--checkpoint-dir",
                str(ckpt_dir),
                "--pretrain-epochs",
                str(args.pretrain_epochs),
                "--qat-epochs",
                str(args.qat_epochs),
                "--batch-size",
                str(args.batch_size),
                "--seed",
                str(seed),
                "--device",
                args.device,
            ]
        )
        _run(
            [
                sys.executable,
                str(SOFTWARE / "quantization" / "export_weights.py"),
                "--dataset",
                "real",
                "--data-dir",
                str(data_dir),
                "--checkpoint-dir",
                str(ckpt_dir),
                "--weights-dir",
                str(wgt_dir),
                "--calibration-split",
                "val",
                "--no-update-rtl",
                "--no-pack",
            ]
        )
        _run(
            [
                sys.executable,
                str(SOFTWARE / "training" / "hardware_finetune.py"),
                "--dataset",
                "real",
                "--data-dir",
                str(data_dir),
                "--checkpoint-dir",
                str(ckpt_dir),
                "--weights-dir",
                str(wgt_dir),
                "--epochs",
                str(args.hw_epochs),
                "--batch-size",
                str(args.batch_size),
                "--seed",
                str(seed + 1000),
                "--device",
                args.device,
                "--no-update-rtl",
                "--no-pack",
            ]
        )

        train_summary = json.loads((ckpt_dir / "training_summary.json").read_text(encoding="utf-8"))
        for mod in MODALITIES:
            class_names = ds_meta.get("modalities", {}).get(mod, {}).get("classes")
            w_hex = wgt_dir / f"{mod}_weights.hex"
            val_m, _, _, _ = _eval_int8_split(data_dir, w_hex, mod, "val", class_names)
            test_m, _, _, _ = _eval_int8_split(data_dir, w_hex, mod, "test", class_names)
            seed_runs[mod].append(
                {
                    "seed": seed,
                    "ckpt_dir": str(ckpt_dir),
                    "weights_dir": str(wgt_dir),
                    "float_test_accuracy": train_summary[mod]["float"]["test_accuracy"],
                    "float_test_macro_f1": train_summary[mod]["float"]["test_macro_f1"],
                    "qat_test_accuracy": train_summary[mod]["qat"]["test_accuracy"],
                    "qat_test_macro_f1": train_summary[mod]["qat"]["test_macro_f1"],
                    "int8_val": {
                        "accuracy": val_m["accuracy"],
                        "balanced_accuracy": val_m["balanced_accuracy"],
                        "macro_f1": val_m["macro_f1"],
                        "min_recall": val_m["min_recall"],
                    },
                    "int8_test": test_m,
                }
            )
            print(
                f"[SEED {seed}][{mod.upper()}] INT8 val_f1={val_m['macro_f1']:.4f} "
                f"test_acc={test_m['accuracy']:.4f} test_bal={test_m['balanced_accuracy']:.4f} "
                f"test_f1={test_m['macro_f1']:.4f} shifts={test_m['shifts']}",
                flush=True,
            )

    # Aggregate 3-seed statistics and select winning seed per modality STRICTLY by validation score
    deployed_seeds: dict[str, int] = {}
    report_modalities: dict[str, object] = {}

    for mod in MODALITIES:
        runs = seed_runs[mod]
        best_run = max(
            runs,
            key=lambda r: (
                round(float(r["int8_val"]["macro_f1"]), 6),
                round(float(r["int8_val"]["balanced_accuracy"]), 6),
                round(float(r["int8_val"]["accuracy"]), 6),
            ),
        )
        deployed_seeds[mod] = int(best_run["seed"])

        active_classes = infer_active_classes(data_dir, mod)
        class_names = ds_meta.get("modalities", {}).get(mod, {}).get("classes", [])
        per_class_recall_summary = []
        for c_idx in range(active_classes):
            recalls = [float(r["int8_test"]["per_class"][c_idx]["recall"]) for r in runs]
            per_class_recall_summary.append(
                {
                    "class": c_idx,
                    "name": class_names[c_idx] if c_idx < len(class_names) else f"class_{c_idx}",
                    "recall": _mean_std(recalls),
                    "deployed_recall": float(best_run["int8_test"]["per_class"][c_idx]["recall"]),
                    "deployed_recall_wilson_95": best_run["int8_test"]["per_class"][c_idx]["recall_wilson_95"],
                    "support": int(best_run["int8_test"]["per_class"][c_idx]["support"]),
                }
            )

        report_modalities[mod] = {
            "source": ds_meta.get("modalities", {}).get(mod, {}).get("source"),
            "license": ds_meta.get("modalities", {}).get(mod, {}).get("license"),
            "active_classes": active_classes,
            "classes": class_names,
            "subjects_per_split": subject_counts[mod],
            "patient_disjoint_verified": True,
            "selection_criterion": "best validation INT8 (macro_f1, balanced_accuracy, accuracy)",
            "selected_seed": int(best_run["seed"]),
            "multi_seed_summary": {
                "n_seeds": len(runs),
                "seeds": [int(r["seed"]) for r in runs],
                "float_test_accuracy": _mean_std([float(r["float_test_accuracy"]) for r in runs]),
                "float_test_macro_f1": _mean_std([float(r["float_test_macro_f1"]) for r in runs]),
                "qat_test_accuracy": _mean_std([float(r["qat_test_accuracy"]) for r in runs]),
                "int8_test_accuracy": _mean_std([float(r["int8_test"]["accuracy"]) for r in runs]),
                "int8_test_balanced_accuracy": _mean_std([float(r["int8_test"]["balanced_accuracy"]) for r in runs]),
                "int8_test_macro_f1": _mean_std([float(r["int8_test"]["macro_f1"]) for r in runs]),
                "int8_test_min_recall": _mean_std([float(r["int8_test"]["min_recall"]) for r in runs]),
                "per_class_recall": per_class_recall_summary,
            },
            "deployed_model_val": best_run["int8_val"],
            "deployed_model_test": best_run["int8_test"],
            "per_seed_runs": [
                {
                    "seed": int(r["seed"]),
                    "float_test_accuracy": float(r["float_test_accuracy"]),
                    "float_test_macro_f1": float(r["float_test_macro_f1"]),
                    "qat_test_accuracy": float(r["qat_test_accuracy"]),
                    "int8_val": r["int8_val"],
                    "int8_test_accuracy": float(r["int8_test"]["accuracy"]),
                    "int8_test_accuracy_wilson_95": r["int8_test"]["accuracy_wilson_95"],
                    "int8_test_balanced_accuracy": float(r["int8_test"]["balanced_accuracy"]),
                    "int8_test_macro_f1": float(r["int8_test"]["macro_f1"]),
                    "int8_test_min_recall": float(r["int8_test"]["min_recall"]),
                    "shifts": r["int8_test"]["shifts"],
                }
                for r in runs
            ],
        }

    # Deploy winning validation-selected INT8 models atomically
    if args.deploy:
        print("\n=== Deploying validation-selected real PhysioNet INT8 weights ===", flush=True)
        # Update active ml/data/dataset_metadata.json to point to real PhysioNet metadata
        shutil.copyfile(data_dir / "dataset_metadata.json", SOFTWARE / "data" / "dataset_metadata.json")

        export_summary: dict[str, object] = {}
        hw_summary: dict[str, object] = {}
        train_summary_out: dict[str, object] = {}

        for mod in MODALITIES:
            win_seed = deployed_seeds[mod]
            win_ckpt_dir = args.work_dir / f"seed_{win_seed}" / "checkpoints"
            win_wgt_dir = args.work_dir / f"seed_{win_seed}" / "weights"

            for ck in (f"{mod}_best_float.pt", f"{mod}_best_qat.pt", f"{mod}_best_hardware.pt"):
                shutil.copyfile(win_ckpt_dir / ck, SOFTWARE / "checkpoints" / ck)

            payload = bytes(read_hex_image(win_wgt_dir / f"{mod}_weights.hex"))
            write_hex(SOFTWARE / "weights" / f"{mod}_weights.hex", payload)
            shutil.copyfile(
                win_wgt_dir / f"{mod}_quantization.json",
                SOFTWARE / "weights" / f"{mod}_quantization.json",
            )
            # Atomic write to rtl/roms/{mod}/
            rtl_dir = ROOT / "rtl" / "roms" / mod
            write_hex(rtl_dir / "cnn_weights.hex", payload)
            write_mi(rtl_dir / "cnn_weights.mi", payload)

            export_summary[mod] = json.loads((win_wgt_dir / "export_summary.json").read_text(encoding="utf-8"))[mod]
            hw_summary[mod] = json.loads((win_ckpt_dir / "hardware_training_summary.json").read_text(encoding="utf-8"))[mod]
            train_summary_out[mod] = json.loads((win_ckpt_dir / "training_summary.json").read_text(encoding="utf-8"))[mod]

        (SOFTWARE / "weights" / "export_summary.json").write_text(
            json.dumps(export_summary, indent=2) + "\n", encoding="utf-8"
        )
        (SOFTWARE / "checkpoints" / "hardware_training_summary.json").write_text(
            json.dumps(hw_summary, indent=2) + "\n", encoding="utf-8"
        )
        (SOFTWARE / "checkpoints" / "training_summary.json").write_text(
            json.dumps(train_summary_out, indent=2) + "\n", encoding="utf-8"
        )

        _run(
            [
                sys.executable,
                str(SOFTWARE / "quantization" / "pack_weight_image.py"),
                "--project-root",
                str(ROOT),
                "--out",
                "ml/weights/biomed_weights.bin",
                "--manifest",
                "ml/weights/biomed_weights_manifest.json",
            ]
        )

        # Refresh integer_inference_report.json & test predictions on real test set
        _run(
            [
                sys.executable,
                str(SOFTWARE / "training" / "inference.py"),
                "--dataset",
                "real",
                "--data-dir",
                str(data_dir),
                "--weights-dir",
                str(SOFTWARE / "weights"),
                "--report-dir",
                str(SOFTWARE / "reports"),
            ]
        )

        parity_summary = export_unbiased_parity_vectors(
            data_dir,
            SOFTWARE / "weights",
            SOFTWARE / "reports" / "unbiased_rtl_parity_vectors.npz",
            per_modality=30,
            seed=20261226,
        )
    else:
        parity_summary = {}

    synthetic_ref = {}
    syn_path = SOFTWARE / "reports" / "synthetic_benchmark_report.json"
    if syn_path.exists():
        syn_json = json.loads(syn_path.read_text(encoding="utf-8"))
        for mod in MODALITIES:
            if mod in syn_json.get("modalities", {}):
                synthetic_ref[mod] = {
                    "accuracy": syn_json["modalities"][mod]["accuracy"],
                    "macro_f1": syn_json["modalities"][mod]["macro_f1"],
                    "min_recall": syn_json["modalities"][mod]["min_recall"],
                }

    report = {
        "model_architecture": "TinyCNN-v2 (locked 2,048 B INT8 tile, 1,040 weights + 38 INT32 biases)",
        "dataset_source": "real_physionet",
        "patient_disjoint_verified": True,
        "scope_disclaimer": (
            "Real open-access PhysioNet single-channel short-window benchmarks evaluated strictly "
            "on patient-disjoint held-out test subjects using bit-exact FPGA STFT + INT8 TinyCNN "
            "arithmetic. Prototype/research benchmark only; not a cleared clinical diagnostic device."
        ),
        "seeds": args.seeds,
        "deployed_seeds": deployed_seeds,
        "modalities": report_modalities,
        "unbiased_rtl_parity_vectors": parity_summary,
        "synthetic_benchmark_comparison": synthetic_ref,
    }
    out_report = SOFTWARE / "reports" / "real_physionet_report.json"
    out_report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"\nWrote {out_report}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
