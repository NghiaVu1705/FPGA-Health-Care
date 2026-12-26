"""Shared dataset resolution, patient-disjoint checks, and statistical metrics (no PyTorch dependency)."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import numpy as np

ML_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = ML_DIR.parent
MODALITIES = ("eeg", "ecg", "emg")
NUM_CLASSES = 6
Z_95 = 1.959963984540054


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_data_dir(data_dir: Path | None, dataset: str = "real") -> Path:
    """Resolve dataset directory from explicit ``--data-dir`` or ``--dataset real|synthetic``."""
    if data_dir is not None:
        return Path(data_dir)
    if dataset not in ("real", "synthetic"):
        raise ValueError(f"unsupported dataset {dataset!r}; expected 'real' or 'synthetic'")
    candidate = ML_DIR / "data" / dataset
    if candidate.exists():
        return candidate
    fallback = ML_DIR / "data"
    return fallback


def load_dataset_metadata(data_dir: Path) -> dict:
    meta_path = data_dir / "dataset_metadata.json"
    if not meta_path.exists():
        return {}
    return json.loads(meta_path.read_text(encoding="utf-8"))


def infer_active_classes(data_dir: Path, modality: str) -> int:
    """Return active class count (e.g. 5 for PTB-XL ECG with slot 5 RESERVED, 6 otherwise)."""
    meta = load_dataset_metadata(data_dir)
    mod_meta = meta.get("modalities", {}).get(modality, {})
    if "active_classes" in mod_meta:
        return int(mod_meta["active_classes"])
    classes = mod_meta.get("classes", [])
    if classes:
        active = sum(1 for c in classes if str(c).upper() != "RESERVED")
        if 1 <= active <= NUM_CLASSES:
            return int(active)
    y_path = data_dir / f"{modality}_train_y.npy"
    if y_path.exists():
        y = np.load(y_path, mmap_mode="r")
        if len(y) > 0:
            return int(np.max(y)) + 1
    return NUM_CLASSES


def verify_patient_disjoint(data_dir: Path, modality: str) -> dict[str, int]:
    """Assert zero subject overlap across train/val/test ``*_pid.npy`` arrays."""
    sets: dict[str, set[str]] = {}
    counts: dict[str, int] = {}
    for sp in ("train", "val", "test"):
        pid_path = data_dir / f"{modality}_{sp}_pid.npy"
        if not pid_path.exists():
            raise FileNotFoundError(f"missing patient ID array: {pid_path}")
        arr = np.load(pid_path)
        s = set(arr.tolist())
        sets[sp] = s
        counts[sp] = len(s)
    for a, b in (("train", "val"), ("train", "test"), ("val", "test")):
        overlap = sets[a] & sets[b]
        if overlap:
            raise AssertionError(
                f"{modality}: patient leakage between {a} and {b}: {sorted(overlap)[:10]}"
            )
    return counts


def compute_raw_split_hashes(data_dir: Path, modality: str, *, include_pid: bool = True) -> dict[str, str]:
    """Return SHA-256 hex digests for raw split ``.npy`` files."""
    hashes: dict[str, str] = {}
    suffixes = ("x", "y", "pid") if include_pid else ("x", "y")
    for sp in ("train", "val", "test"):
        for sfx in suffixes:
            path = data_dir / f"{modality}_{sp}_{sfx}.npy"
            if path.exists():
                hashes[f"{sp}_{sfx}"] = file_sha256(path)
    return hashes


def wilson_interval(successes: int, total: int, z: float = Z_95) -> dict[str, float]:
    """Exact 95% Wilson score confidence interval for a binomial proportion."""
    if total <= 0:
        return {"low": 0.0, "high": 0.0, "center": 0.0, "half_width": 0.0}
    p = float(successes) / float(total)
    z2 = z * z
    denom = 1.0 + z2 / float(total)
    center = (p + z2 / (2.0 * float(total))) / denom
    half = (z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * float(total))) / float(total))) / denom
    return {
        "low": max(0.0, center - half),
        "high": min(1.0, center + half),
        "center": center,
        "half_width": half,
    }


def compute_classification_metrics(
    y_true: np.ndarray,
    y_pred: np.ndarray,
    *,
    n_classes: int = NUM_CLASSES,
    active_classes: int | None = None,
    class_names: list[str] | None = None,
) -> dict[str, object]:
    """Compute confusion matrix, accuracy, balanced accuracy, macro-F1, min-recall, and 95% Wilson CIs."""
    y_true_i = np.asarray(y_true, dtype=np.int64).reshape(-1)
    y_pred_i = np.asarray(y_pred, dtype=np.int64).reshape(-1)
    cm = np.zeros((n_classes, n_classes), dtype=np.int64)
    for truth, pred in zip(y_true_i, y_pred_i):
        cm[int(truth), int(pred)] += 1

    if active_classes is None:
        active_indices = [idx for idx in range(n_classes) if int(cm[idx, :].sum()) > 0]
        if not active_indices:
            active_indices = list(range(n_classes))
    else:
        active_indices = list(range(int(active_classes)))

    per_class = []
    active_f1s = []
    active_recalls = []
    for idx in range(n_classes):
        support = int(cm[idx, :].sum())
        tp = int(cm[idx, idx])
        fp = int(cm[:, idx].sum() - tp)
        fn = support - tp
        precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        recall = tp / support if support > 0 else 0.0
        f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
        is_active = idx in active_indices
        if is_active:
            active_f1s.append(f1)
            active_recalls.append(recall)
        item: dict[str, object] = {
            "class": idx,
            "active": is_active,
            "precision": precision,
            "sensitivity": recall,
            "recall": recall,
            "f1": f1,
            "support": support,
            "recall_wilson_95": wilson_interval(tp, support) if support > 0 else None,
        }
        if class_names and idx < len(class_names):
            item["name"] = class_names[idx]
        per_class.append(item)

    total = int(cm.sum())
    correct = int(np.trace(cm))
    accuracy = float(correct / max(total, 1))
    macro_f1 = float(np.mean(active_f1s)) if active_f1s else 0.0
    balanced_accuracy = float(np.mean(active_recalls)) if active_recalls else 0.0
    min_recall = float(np.min(active_recalls)) if active_recalls else 0.0
    reserved_preds = int(sum(int(cm[:, idx].sum()) for idx in range(n_classes) if idx not in active_indices))

    return {
        "n_samples": total,
        "correct": correct,
        "active_classes": len(active_indices),
        "accuracy": accuracy,
        "accuracy_wilson_95": wilson_interval(correct, total),
        "balanced_accuracy": balanced_accuracy,
        "macro_f1": macro_f1,
        "min_recall": min_recall,
        "reserved_class_predictions": reserved_preds,
        "per_class": per_class,
        "confusion_matrix": cm.tolist(),
    }
