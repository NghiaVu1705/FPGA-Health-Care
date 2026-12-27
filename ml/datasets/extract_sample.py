"""Extract held-out test samples for the on-FPGA multi-channel Signal Replay self-test.

For each modality this writes ``replay_{eeg,ecg,emg}.hex`` holding ``len(CASES)``
2048-point int16 windows concatenated in case order (one 4-char two's-complement
value per line) into the canonical ``rtl/roms/`` directory.

    CASE 1 Normal   : (EEG c0=W,  ECG c0=SR,       EMG c0=Rest)      -> hardware severity Normal (0)
    CASE 2 Abnormal : (EEG c2=N2, ECG c2=SBRAD,    EMG c1=WristExt)  -> hardware severity Abnormal (1)
    CASE 3 Critical : (EEG c3=N3, ECG c1=AFIB_AFL, EMG c5=HandClose) -> hardware severity Critical (2, ECG AFIB_AFL!)

Note: Replay selection intentionally picks deterministic model-correct held-out
test windows so on-FPGA self-test exercises all three severity tiers (0/1/2).
Curated replay demos MUST NOT be cited as unbiased model accuracy; this script
prints BOTH curated replay provenance and the unbiased full test-set metrics.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

SOFTWARE = Path(__file__).resolve().parents[1]
ROOT = SOFTWARE.parent
if str(SOFTWARE) not in sys.path:
    sys.path.insert(0, str(SOFTWARE))

from common.dataset_utils import load_dataset_metadata, resolve_data_dir  # noqa: E402

N_SAMPLES = 2048
NUM_CLASSES = 6
CHANNELS = ("eeg", "ecg", "emg")

# Locked clinical/task severity mapping:
#   EEG CRITICAL_CLASS = 0xFF (none), ECG CRITICAL_CLASS = 1 (AFIB_AFL), EMG CRITICAL_CLASS = 0xFF (none)
CASES = [
    ("Normal", 0, 0, 0),
    ("Abnormal", 2, 2, 1),
    ("Critical", 3, 1, 5),
]


def _load_cnn(weights_path: Path):
    """Return a callable (spec, raw)->(predicted_class, margin) using BioTF-MinGRU reference, or None."""
    try:
        from common.cnn_reference import cnn_forward
        from common.weight_image import decode_weight_image, read_hex_image
    except Exception as exc:  # pragma: no cover - optional dependency path
        print(f"  [warn] CNN reference unavailable ({exc}); using label-only selection")
        return None
    if not weights_path.exists():
        print(f"  [warn] {weights_path.name} missing; using label-only selection")
        return None
    params = decode_weight_image(read_hex_image(weights_path), n_classes=NUM_CLASSES)

    def predict(spec: np.ndarray, raw: np.ndarray) -> tuple[int, int]:
        res = cnn_forward(spec, params, raw_samples=raw)
        return int(res["class"]), int(res["top1_top2_margin"])

    return predict, params.ood_envelope


def _select_index(
    raw_x: np.ndarray,
    labels: np.ndarray,
    target: int,
    specs,
    predictor_info,
    exclude: set[int],
) -> tuple[int, str]:
    """Pick a held-out test index of class ``target`` (not in ``exclude``). Prefer model-correct & in-envelope."""
    candidates = [int(i) for i in np.flatnonzero(labels == target) if int(i) not in exclude]
    if not candidates:
        candidates = [int(i) for i in np.flatnonzero(labels == target)]
    if not candidates:
        raise ValueError(f"no test sample with label {target}")
    if predictor_info is not None and specs is not None:
        predict, ood_env = predictor_info
        best_correct: int | None = None
        for idx in candidates:
            pred_cls, margin = predict(specs[idx], raw_x[idx])
            if pred_cls == target:
                if best_correct is None:
                    best_correct = int(idx)
                if not ood_env.enabled or (ood_env.margin_min <= margin <= ood_env.margin_max):
                    return int(idx), "biotfm-correct"
        if best_correct is not None:
            return best_correct, "biotfm-correct"
        print(f"  [warn] no model-correct class-{target} window; using first labelled one")
    return int(candidates[0]), "label-only"


def _format_hex(windows: list[np.ndarray], modality: str) -> str:
    flat = np.concatenate([np.asarray(w, dtype=np.int16).reshape(-1) for w in windows])
    if flat.shape[0] != N_SAMPLES * len(windows):
        raise ValueError(f"expected {N_SAMPLES * len(windows)} samples, got {flat.shape[0]}")
    out_of_range = int(np.sum((flat < -2048) | (flat > 2047)))
    if out_of_range:
        raise ValueError(f"{modality}: {out_of_range} samples exceed 12-bit signed SPI range [-2048, 2047]")
    lines = [format(int(v) & 0xFFFF, "04x") for v in flat]
    return "\n".join(lines) + "\n"


def _print_unbiased_benchmark(dataset: str) -> None:
    report_name = "real_physionet_report.json" if dataset == "real" else "synthetic_benchmark_report.json"
    report_path = SOFTWARE / "reports" / report_name
    if not report_path.exists():
        return
    data = json.loads(report_path.read_text(encoding="utf-8"))
    print(f"\nUnbiased full held-out test-set INT8 metrics ({report_path.name}; NOT curated replay):")
    for mod in CHANNELS:
        entry = data.get("modalities", {}).get(mod)
        if not entry:
            continue
        if "deployed_model_test" in entry:
            tm = entry["deployed_model_test"]
            ms = entry["multi_seed_summary"]
            print(
                f"  {mod.upper()}: deployed_acc={tm['accuracy']:.4f} deployed_f1={tm['macro_f1']:.4f} "
                f"(3-seed mean+/-std acc={ms['int8_test_accuracy']['mean']:.4f}+/-{ms['int8_test_accuracy']['std']:.4f}, "
                f"n={tm['n_samples']} held-out real test windows)"
            )
        else:
            print(
                f"  {mod.upper()}: acc={entry['accuracy']:.4f} macro_f1={entry['macro_f1']:.4f} "
                f"min_recall={entry['min_recall']:.4f}"
            )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dataset", choices=["real", "synthetic"], default="real")
    ap.add_argument("--data-dir", type=Path, default=None)
    ap.add_argument("--weights-dir", type=Path, default=SOFTWARE / "weights")
    ap.add_argument("--out-dir", type=Path, default=ROOT / "rtl" / "roms")
    args = ap.parse_args()

    data_dir = resolve_data_dir(args.data_dir, args.dataset)
    ds_meta = load_dataset_metadata(data_dir)
    args.out_dir.mkdir(parents=True, exist_ok=True)

    print(f"Extracting {len(CASES)}-case CURATED replay windows from {data_dir} -> {args.out_dir}")
    print("  NOTE: Curated deterministic demo samples (see unbiased test-set metrics below).")
    print("  Replay cycles: live -> " + " -> ".join(c[0].upper() for c in CASES) + " -> live")

    for ci, modality in enumerate(CHANNELS):
        x = np.load(data_dir / f"{modality}_test_x.npy")
        labels = np.load(data_dir / f"{modality}_test_y.npy")
        pid_path = data_dir / f"{modality}_test_pid.npy"
        pids = np.load(pid_path) if pid_path.exists() else None
        spec_path = data_dir / f"{modality}_test_spec.npy"
        specs = np.load(spec_path, mmap_mode="r") if spec_path.exists() else None
        predictor_info = _load_cnn(args.weights_dir / f"{modality}_weights.hex")
        class_names = ds_meta.get("modalities", {}).get(modality, {}).get("classes", [])

        used: set[int] = set()
        windows: list[np.ndarray] = []
        notes: list[str] = []
        for case in CASES:
            target = case[1 + ci]
            idx, how = _select_index(x, labels, target, specs, predictor_info, used)
            used.add(idx)
            windows.append(x[idx])
            cname = class_names[target] if target < len(class_names) else f"c{target}"
            pid_note = f",pid={pids[idx]}" if pids is not None else ""
            notes.append(f"{case[0]}=c{target}/{cname}[idx={idx},{how}{pid_note}]")

        text = _format_hex(windows, modality)
        (args.out_dir / f"replay_{modality}.hex").write_text(text, encoding="ascii")
        print(f"  {modality.upper()}: " + " | ".join(notes) + f" -> replay_{modality}.hex ({len(windows)}x{N_SAMPLES})")

    _print_unbiased_benchmark(args.dataset)
    print("\nDone.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
