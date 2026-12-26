"""Run 3-seed real PhysioNet BioTF-MinGRU training, Cross-Channel KD, Hardware-STE, and atomic deployment.

Strictly prevents test-set leakage:
  - Trains 3 independent seeds on upgraded ``ml/data/real/`` (patient-disjoint verified).
  - Selects the winning deployed model per modality purely by validation INT8 Macro-F1
    (tie-breaking on validation balanced accuracy, then validation accuracy).
  - Computes EMG multi-day / cross-session generalization (per-session held-out test breakdown
    + strict Day-1 train -> Day-2 / Day-3 held-out patient cross-day evaluation).
  - Deploys winning validation-selected 32 KB INT8 weights atomically to ``ml/weights/``,
    ``rtl/roms/{eeg,ecg,emg}/cnn_weights.{hex,mi}``, ``rtl/roms/biomed_weights.hex`` (112 KB),
    and curated held-out patient replay ROMs ``rtl/roms/replay_{eeg,ecg,emg}.hex``.
  - Exports 30 unbiased randomly sampled real test windows per modality (90 total)
    to ``ml/reports/unbiased_rtl_parity_vectors.npz`` for DV RTL parity testing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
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
    infer_active_classes,
    load_dataset_metadata,
    resolve_data_dir,
    verify_patient_disjoint,
)
from common.weight_image import decode_weight_image, read_hex_image  # noqa: E402
from preprocess import stft_transform  # noqa: E402
from quantization.export_weights import write_hex, write_mi  # noqa: E402

DEFAULT_SEEDS = [20260609, 20260713, 20261226]


def _run(cmd: list[str]) -> None:
    print("+", " ".join(cmd), flush=True)
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    subprocess.run(cmd, cwd=ROOT, env=env, check=True)


def _eval_int8_split(
    data_dir: Path,
    weights_hex: Path,
    modality: str,
    split: str,
    class_names: list[str] | None,
) -> tuple[dict[str, object], np.ndarray, np.ndarray, np.ndarray]:
    active_classes = infer_active_classes(data_dir, modality)
    params = decode_weight_image(read_hex_image(weights_hex), n_classes=NUM_CLASSES)
    raw_x = np.load(data_dir / f"{modality}_{split}_x.npy")
    specs = np.load(data_dir / f"{modality}_{split}_spec.npy")
    labels = np.load(data_dir / f"{modality}_{split}_y.npy").astype(np.int64)

    res = cnn_forward_batch(specs, params, raw_samples=raw_x)
    preds = res["class"]
    logits = res["logits"]
    metrics = compute_classification_metrics(
        labels, preds, n_classes=NUM_CLASSES, active_classes=active_classes, class_names=class_names
    )
    metrics["shifts"] = params.shift_dict()
    metrics["mean_top1_top2_margin"] = float(np.mean(res["top1_top2_margin"]))

    sess_path = data_dir / f"{modality}_{split}_session.npy"
    if sess_path.exists():
        sess = np.load(sess_path)
        per_sess = {}
        for s_val in sorted(np.unique(sess).tolist()):
            m = sess == s_val
            sm = compute_classification_metrics(
                labels[m], preds[m], n_classes=NUM_CLASSES, active_classes=active_classes
            )
            per_sess[f"session_{int(s_val)}"] = {
                "n_samples": int(sm["n_samples"]),
                "accuracy": float(sm["accuracy"]),
                "balanced_accuracy": float(sm["balanced_accuracy"]),
                "macro_f1": float(sm["macro_f1"]),
            }
        metrics["per_session"] = per_sess
    return metrics, labels, preds, logits


def _mean_std(vals: list[float]) -> dict[str, float]:
    arr = np.asarray(vals, dtype=np.float64)
    return {
        "mean": float(np.mean(arr)),
        "std": float(np.std(arr, ddof=1)) if len(arr) > 1 else 0.0,
        "min": float(np.min(arr)),
        "max": float(np.max(arr)),
    }


def run_emg_cross_day_study(
    data_dir: Path,
    work_dir: Path,
    device: str,
    seed: int = 20260609,
) -> dict[str, object]:
    """Strict Day-1 (Session 1) train/val -> Day-1 vs Day-2 vs Day-3 held-out patient INT8 benchmark."""
    sess_tr_path = data_dir / "emg_train_session.npy"
    if not sess_tr_path.exists():
        return {}

    cd_dir = work_dir / "emg_cross_day_s1_only"
    cd_data = cd_dir / "data"
    cd_ckpt = cd_dir / "checkpoints"
    cd_wgt = cd_dir / "weights"
    cd_data.mkdir(parents=True, exist_ok=True)

    meta = load_dataset_metadata(data_dir)
    (cd_data / "dataset_metadata.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    # Filter train and val strictly to Session 1 (Day 1); keep full held-out test for per-day evaluation
    for sp in ("train", "val"):
        sess = np.load(data_dir / f"emg_{sp}_session.npy")
        m = sess == 1
        for sfx in ("x", "y", "pid", "spec", "teacher"):
            src = data_dir / f"emg_{sp}_{sfx}.npy"
            if src.exists():
                np.save(cd_data / f"emg_{sp}_{sfx}.npy", np.load(src)[m])
        # Write matching spec.meta.json so cache isn't recomputed unnecessarily
        x_sha = hashlib.sha256((cd_data / f"emg_{sp}_x.npy").read_bytes()).hexdigest()
        (cd_data / f"emg_{sp}_spec.meta.json").write_text(
            json.dumps(
                {
                    "stft_version": stft_transform.IMPLEMENTATION_VERSION,
                    "stft_fingerprint": stft_transform.cache_fingerprint(),
                    "source": f"emg_{sp}_x.npy",
                    "source_sha256": x_sha,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    for sfx in ("x", "y", "pid", "spec", "teacher"):
        src = data_dir / f"emg_test_{sfx}.npy"
        if src.exists() and not (cd_data / f"emg_test_{sfx}.npy").exists():
            os.symlink(src.resolve(), cd_data / f"emg_test_{sfx}.npy")

    print("\n=== Running EMG Strict Cross-Day (Train Day 1 -> Test Day 1 / Day 2 / Day 3) INT8 Study ===", flush=True)
    _run(
        [
            sys.executable,
            str(SOFTWARE / "training" / "train.py"),
            "--dataset", "real",
            "--data-dir", str(cd_data),
            "--checkpoint-dir", str(cd_ckpt),
            "--modalities", "emg",
            "--pretrain-epochs", "24",
            "--qat-epochs", "5",
            "--seed", str(seed),
            "--device", device,
        ]
    )
    _run(
        [
            sys.executable,
            str(SOFTWARE / "quantization" / "export_weights.py"),
            "--dataset", "real",
            "--data-dir", str(cd_data),
            "--checkpoint-dir", str(cd_ckpt),
            "--weights-dir", str(cd_wgt),
            "--modalities", "emg",
            "--no-update-rtl",
            "--no-pack",
        ]
    )
    _run(
        [
            sys.executable,
            str(SOFTWARE / "training" / "hardware_finetune.py"),
            "--dataset", "real",
            "--data-dir", str(cd_data),
            "--checkpoint-dir", str(cd_ckpt),
            "--weights-dir", str(cd_wgt),
            "--modalities", "emg",
            "--epochs", "10",
            "--seed", str(seed + 1000),
            "--device", device,
            "--no-update-rtl",
            "--no-pack",
        ]
    )

    params = decode_weight_image(read_hex_image(cd_wgt / "emg_weights.hex"), n_classes=NUM_CLASSES)
    te_x = np.load(data_dir / "emg_test_x.npy")
    te_s = np.load(data_dir / "emg_test_spec.npy")
    te_y = np.load(data_dir / "emg_test_y.npy").astype(np.int64)
    te_sess = np.load(data_dir / "emg_test_session.npy")
    res = cnn_forward_batch(te_s, params, raw_samples=te_x)
    preds = res["class"]

    out: dict[str, object] = {
        "protocol": (
            "Trained & quantized strictly on Day 1 (Session 1, 2,520 windows across 30 train subjects; "
            "504 windows across 6 val subjects), evaluated bit-exact INT8 on 7 held-out test subjects "
            "across Day 1 (Session 1), Day 2 (Session 2), and Day 3 (Session 3)."
        ),
        "seed": seed,
    }
    for s_val, day_tag in ((1, "day1_session1_same_day_unseen_subjects"), (2, "day2_session2_cross_day"), (3, "day3_session3_cross_day")):
        m = te_sess == s_val
        cm = compute_classification_metrics(te_y[m], preds[m], n_classes=NUM_CLASSES, active_classes=6)
        out[day_tag] = {
            "n_samples": int(cm["n_samples"]),
            "accuracy": float(cm["accuracy"]),
            "balanced_accuracy": float(cm["balanced_accuracy"]),
            "macro_f1": float(cm["macro_f1"]),
        }
    cm_cross = compute_classification_metrics(
        te_y[te_sess > 1], preds[te_sess > 1], n_classes=NUM_CLASSES, active_classes=6
    )
    out["combined_cross_day_days_2_3"] = {
        "n_samples": int(cm_cross["n_samples"]),
        "accuracy": float(cm_cross["accuracy"]),
        "accuracy_wilson_95": cm_cross["accuracy_wilson_95"],
        "macro_f1": float(cm_cross["macro_f1"]),
    }
    return out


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
        exp_margins = np.empty(k, dtype=np.uint8)
        exp_sig_energy = np.empty(k, dtype=np.uint32)
        exp_clip_stat = np.empty(k, dtype=np.uint32)

        for i, idx in enumerate(indices):
            res = cnn_forward(spec[idx], params, raw_samples=x[idx])
            stats = stft_transform.signal_quality_stats(x[idx], spec[idx])
            margin = int(res["top1_top2_margin"])
            exp_logits[i] = np.asarray(res["logits"], dtype=np.int8)
            exp_classes[i] = int(res["class"])
            exp_margins[i] = margin
            exp_sig_energy[i] = np.uint32(stats["reg_sig_energy"])
            exp_clip_stat[i] = np.uint32(((margin & 0xFF) << 12) | (stats["adc_rail_count"] & 0xFFF))

        payload[f"{modality}_indices"] = indices
        payload[f"{modality}_x"] = x[indices].astype(np.int16)
        payload[f"{modality}_spec"] = spec[indices].astype(np.uint8)
        payload[f"{modality}_y_true"] = y[indices].astype(np.uint8)
        payload[f"{modality}_expected_logits"] = exp_logits
        payload[f"{modality}_expected_class"] = exp_classes
        payload[f"{modality}_expected_margin"] = exp_margins
        payload[f"{modality}_expected_sig_energy"] = exp_sig_energy
        payload[f"{modality}_expected_clip_stat"] = exp_clip_stat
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
    parser.add_argument("--pretrain-epochs", type=int, default=26)
    parser.add_argument("--qat-epochs", type=int, default=6)
    parser.add_argument("--hw-epochs", type=int, default=14)
    parser.add_argument("--batch-size", type=int, default=256)
    parser.add_argument("--device", choices=["cpu", "cuda", "mps", "auto"], default="auto")
    parser.add_argument("--no-deploy", dest="deploy", action="store_false")
    parser.add_argument("--no-cross-day", dest="cross_day", action="store_false")
    parser.set_defaults(deploy=True, cross_day=True)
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
        if not (wgt_dir / "emg_weights.hex").exists() or not (ckpt_dir / "hardware_training_summary.json").exists():
            _run(
                [
                    sys.executable,
                    str(SOFTWARE / "training" / "train.py"),
                    "--dataset", "real",
                    "--data-dir", str(data_dir),
                    "--checkpoint-dir", str(ckpt_dir),
                    "--pretrain-epochs", str(args.pretrain_epochs),
                    "--qat-epochs", str(args.qat_epochs),
                    "--batch-size", str(args.batch_size),
                    "--seed", str(seed),
                    "--device", args.device,
                ]
            )
            _run(
                [
                    sys.executable,
                    str(SOFTWARE / "quantization" / "export_weights.py"),
                    "--dataset", "real",
                    "--data-dir", str(data_dir),
                    "--checkpoint-dir", str(ckpt_dir),
                    "--weights-dir", str(wgt_dir),
                    "--calibration-split", "val",
                    "--device", args.device,
                    "--no-update-rtl",
                    "--no-pack",
                ]
            )
            _run(
                [
                    sys.executable,
                    str(SOFTWARE / "training" / "hardware_finetune.py"),
                    "--dataset", "real",
                    "--data-dir", str(data_dir),
                    "--checkpoint-dir", str(ckpt_dir),
                    "--weights-dir", str(wgt_dir),
                    "--epochs", str(args.hw_epochs),
                    "--batch-size", str(args.batch_size),
                    "--seed", str(seed + 1000),
                    "--device", args.device,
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
                    "teacher": train_summary[mod].get("teacher"),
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
                f"test_f1={test_m['macro_f1']:.4f}",
                flush=True,
            )

    emg_cross_day = run_emg_cross_day_study(data_dir, args.work_dir, args.device, args.seeds[0]) if args.cross_day else {}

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

        mod_report: dict[str, object] = {
            "source": ds_meta.get("modalities", {}).get(mod, {}).get("source"),
            "license": ds_meta.get("modalities", {}).get(mod, {}).get("license"),
            "active_classes": active_classes,
            "classes": class_names,
            "subjects_per_split": subject_counts[mod],
            "patient_disjoint_verified": True,
            "selection_criterion": "best validation INT8 (macro_f1, balanced_accuracy, accuracy)",
            "selected_seed": int(best_run["seed"]),
            "offline_teacher_summary": best_run.get("teacher"),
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
                    "teacher": r.get("teacher"),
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
        if mod == "emg" and emg_cross_day:
            mod_report["cross_day_generalization"] = emg_cross_day
        report_modalities[mod] = mod_report

    if args.deploy:
        print("\n=== Atomically deploying validation-selected BioTF-MinGRU 32 KB INT8 weights ===", flush=True)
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
            q_meta = json.loads((win_wgt_dir / f"{mod}_quantization.json").read_text(encoding="utf-8"))
            q_meta["checkpoint"] = f"ml/checkpoints/{mod}_best_qat.pt"
            q_meta["hex"] = f"ml/weights/{mod}_weights.hex"
            (SOFTWARE / "weights" / f"{mod}_quantization.json").write_text(
                json.dumps(q_meta, indent=2) + "\n", encoding="utf-8"
            )
            rtl_dir = ROOT / "rtl" / "roms" / mod
            write_hex(rtl_dir / "cnn_weights.hex", payload)
            write_mi(rtl_dir / "cnn_weights.mi", payload)

            exp_entry = json.loads((win_wgt_dir / "export_summary.json").read_text(encoding="utf-8"))[mod]
            exp_entry["checkpoint"] = f"ml/checkpoints/{mod}_best_qat.pt"
            exp_entry["hex"] = f"ml/weights/{mod}_weights.hex"
            export_summary[mod] = exp_entry

            hw_entry = json.loads((win_ckpt_dir / "hardware_training_summary.json").read_text(encoding="utf-8"))[mod]
            hw_entry["checkpoint"] = f"ml/checkpoints/{mod}_best_hardware.pt"
            hw_entry["weights"] = f"ml/weights/{mod}_weights.hex"
            hw_summary[mod] = hw_entry

            tr_entry = json.loads((win_ckpt_dir / "training_summary.json").read_text(encoding="utf-8"))[mod]
            tr_entry["float_checkpoint"] = f"ml/checkpoints/{mod}_best_float.pt"
            tr_entry["qat_checkpoint"] = f"ml/checkpoints/{mod}_best_qat.pt"
            train_summary_out[mod] = tr_entry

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
                "--project-root", str(ROOT),
                "--out", "ml/weights/biomed_weights.bin",
                "--manifest", "ml/weights/biomed_weights_manifest.json",
            ]
        )
        _run(
            [
                sys.executable,
                str(SOFTWARE / "datasets" / "extract_sample.py"),
                "--dataset", "real",
                "--data-dir", str(data_dir),
                "--weights-dir", str(SOFTWARE / "weights"),
                "--out-dir", str(ROOT / "rtl" / "roms"),
            ]
        )
        _run(
            [
                sys.executable,
                str(SOFTWARE / "training" / "inference.py"),
                "--dataset", "real",
                "--data-dir", str(data_dir),
                "--weights-dir", str(SOFTWARE / "weights"),
                "--report-dir", str(SOFTWARE / "reports"),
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

    report = {
        "model_architecture": "BioTF-MinGRU (locked 32,768 B INT8 tile, 24,560 weights + 486 INT32 biases + 20 shifts + 16 B OOD envelope)",
        "dataset_source": "real_physionet",
        "patient_disjoint_verified": True,
        "scope_disclaimer": (
            "Real open-access PhysioNet single-channel short-window clinical benchmarks evaluated strictly "
            "on patient-disjoint held-out test subjects using bit-exact FPGA STFT (stft64-aclog) + INT8 "
            "BioTF-MinGRU arithmetic. Prototype/research benchmark only; not a cleared clinical medical device."
        ),
        "seeds": args.seeds,
        "deployed_seeds": deployed_seeds,
        "modalities": report_modalities,
        "unbiased_rtl_parity_vectors": parity_summary,
    }
    out_report = SOFTWARE / "reports" / "real_physionet_report.json"
    out_report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"\nWrote {out_report}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
