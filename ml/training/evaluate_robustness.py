"""Robustness, fault-injection, and OOD logit-margin abstention evaluation (no PyTorch required).

Evaluates deployed bit-exact INT8 TinyCNN models across raw-waveform perturbations
applied BEFORE the bit-exact hardware STFT (``ml/preprocess/stft_transform.py``):
  - Clean baseline on held-out patient-disjoint test set
  - AWGN SNR sweep (20 dB, 10 dB, 5 dB, 0 dB)
  - Baseline wander (0.3 Hz sinusoidal drift)
  - 12-bit ADC hard clipping ([-2048, 2047] at 2x and 3x overdrive)
  - Gain mismatch (0.5x, 0.75x, 1.5x, 2.0x)
  - Sensor fault patterns (flatline zero-fill, constant +1000 / -1000 / +2047 DC)
  - OOD / unknown-input rejection via INT8 (top1 - top2) logit-margin threshold
    calibrated strictly on validation data (AUROC & false-accept rate against
    pure Gaussian noise and cross-modality real signals).
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import os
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
)
from common.weight_image import CnnParams, decode_weight_image, read_hex_image  # noqa: E402
from preprocess import stft_transform  # noqa: E402

ADC_MIN = -2048
ADC_MAX = 2047
FS_MAP = {"eeg": 256.0, "ecg": 500.0, "emg": 1000.0}


def _clip_adc(x: np.ndarray) -> np.ndarray:
    return np.rint(np.clip(x, float(ADC_MIN), float(ADC_MAX))).astype(np.int16)


def _add_awgn_snr(raw: np.ndarray, snr_db: float, rng: np.random.Generator) -> np.ndarray:
    x = raw.astype(np.float64)
    sig_pow = np.mean(x * x, axis=1, keepdims=True)
    noise_std = np.sqrt(np.maximum(sig_pow, 1.0) / (10.0 ** (snr_db / 10.0)))
    noisy = x + rng.normal(0.0, 1.0, size=x.shape) * noise_std
    return _clip_adc(noisy)


def _add_baseline_wander(raw: np.ndarray, fs_hz: float, amp_ratio: float, rng: np.random.Generator) -> np.ndarray:
    x = raw.astype(np.float64)
    t = np.arange(x.shape[1], dtype=np.float64) / fs_hz
    phases = rng.uniform(0.0, 2.0 * np.pi, size=(x.shape[0], 1))
    sig_std = np.maximum(np.std(x, axis=1, keepdims=True), 50.0)
    drift = (amp_ratio * sig_std) * np.sin(2.0 * np.pi * 0.3 * t[None, :] + phases)
    return _clip_adc(x + drift)


def _apply_gain(raw: np.ndarray, gain: float) -> np.ndarray:
    return _clip_adc(raw.astype(np.float64) * gain)


def _stft_and_infer_chunk(args: tuple[np.ndarray, bytes, list[int], list[int]]) -> tuple[np.ndarray, np.ndarray]:
    chunk, tile_bytes, hamming, twiddle = args
    params = decode_weight_image(tile_bytes, n_classes=NUM_CLASSES)
    n = len(chunk)
    preds = np.empty(n, dtype=np.uint8)
    logits = np.empty((n, NUM_CLASSES), dtype=np.int8)
    for i in range(n):
        spec = stft_transform.spectrogram(chunk[i], hamming, twiddle)
        res = cnn_forward(spec, params)
        preds[i] = int(res["class"])
        logits[i] = np.asarray(res["logits"], dtype=np.int8)
    return preds, logits


def infer_raw_waveforms(
    raw: np.ndarray,
    tile_bytes: bytes,
    hamming: list[int],
    twiddle: list[int],
    workers: int,
) -> tuple[np.ndarray, np.ndarray]:
    n = len(raw)
    if n == 0:
        return np.empty(0, dtype=np.uint8), np.empty((0, NUM_CLASSES), dtype=np.int8)
    if workers > 1 and n >= 64:
        chunks = [c for c in np.array_split(raw, min(workers * 2, max(1, n // 16))) if len(c) > 0]
        jobs = [(c, tile_bytes, hamming, twiddle) for c in chunks]
        with ProcessPoolExecutor(max_workers=workers) as pool:
            parts = list(pool.map(_stft_and_infer_chunk, jobs))
        return np.concatenate([p[0] for p in parts]), np.concatenate([p[1] for p in parts])
    return _stft_and_infer_chunk((raw, tile_bytes, hamming, twiddle))


def infer_specs(specs: np.ndarray, params: CnnParams) -> tuple[np.ndarray, np.ndarray]:
    n = len(specs)
    preds = np.empty(n, dtype=np.uint8)
    logits = np.empty((n, NUM_CLASSES), dtype=np.int8)
    for i in range(n):
        res = cnn_forward(specs[i], params)
        preds[i] = int(res["class"])
        logits[i] = np.asarray(res["logits"], dtype=np.int8)
    return preds, logits


def top1_top2_margin(logits: np.ndarray, active_classes: int) -> np.ndarray:
    """Compute INT8 top1 - top2 margin across active classes."""
    act = logits[:, :active_classes].astype(np.int32)
    sorted_vals = np.sort(act, axis=1)
    return (sorted_vals[:, -1] - sorted_vals[:, -2]).astype(np.float64)


def compute_auroc(id_scores: np.ndarray, ood_scores: np.ndarray) -> float:
    """Exact AUROC (probability that an ID score exceeds an OOD score, 0.5 on ties)."""
    id_s = np.asarray(id_scores, dtype=np.float64).reshape(-1)
    ood_s = np.asarray(ood_scores, dtype=np.float64).reshape(-1)
    if id_s.size == 0 or ood_s.size == 0:
        return 0.5
    diff = id_s[:, None] - ood_s[None, :]
    greater = float(np.sum(diff > 0.0))
    ties = float(np.sum(diff == 0.0))
    return (greater + 0.5 * ties) / float(id_s.size * ood_s.size)


def calibrate_margin_threshold(
    val_id_margins: np.ndarray,
    val_ood_margins: np.ndarray,
) -> tuple[float, float]:
    """Return (youden_threshold, target90_id_threshold) calibrated strictly on val."""
    candidates = np.unique(np.concatenate([val_id_margins, val_ood_margins]))
    best_j = -2.0
    best_thr = float(np.percentile(val_id_margins, 10.0))
    for thr in candidates:
        tpr = float(np.mean(val_id_margins >= thr))
        fpr = float(np.mean(val_ood_margins >= thr))
        j = tpr - fpr
        if j > best_j:
            best_j = j
            best_thr = float(thr)
    thr_90 = float(np.percentile(val_id_margins, 10.0))
    return best_thr, thr_90


def evaluate_modality(
    modality: str,
    data_dir: Path,
    weights_dir: Path,
    hamming: list[int],
    twiddle: list[int],
    workers: int,
    seed: int,
) -> dict[str, object]:
    rng = np.random.default_rng(seed)
    active_classes = infer_active_classes(data_dir, modality)
    ds_meta = load_dataset_metadata(data_dir)
    class_names = ds_meta.get("modalities", {}).get(modality, {}).get("classes")
    fs_hz = float(ds_meta.get("modalities", {}).get(modality, {}).get("fs_hz", FS_MAP[modality]))

    tile_bytes = bytes(read_hex_image(weights_dir / f"{modality}_weights.hex"))
    params = decode_weight_image(tile_bytes, n_classes=NUM_CLASSES)

    val_specs = np.load(data_dir / f"{modality}_val_spec.npy")
    val_y = np.load(data_dir / f"{modality}_val_y.npy").astype(np.int64)
    test_x = np.load(data_dir / f"{modality}_test_x.npy")
    test_y = np.load(data_dir / f"{modality}_test_y.npy").astype(np.int64)
    test_specs = np.load(data_dir / f"{modality}_test_spec.npy")

    # 1. Clean baseline
    clean_preds, clean_logits = infer_specs(test_specs, params)
    clean_m = compute_classification_metrics(
        test_y, clean_preds, n_classes=NUM_CLASSES, active_classes=active_classes, class_names=class_names
    )
    clean_margins = top1_top2_margin(clean_logits, active_classes)

    print(
        f"[{modality.upper()}] clean acc={clean_m['accuracy']:.4f} f1={clean_m['macro_f1']:.4f} "
        f"mean_margin={float(clean_margins.mean()):.2f}",
        flush=True,
    )

    def _run_perturbation(name: str, perturbed_x: np.ndarray) -> dict[str, object]:
        p_preds, p_logits = infer_raw_waveforms(perturbed_x, tile_bytes, hamming, twiddle, workers)
        m = compute_classification_metrics(
            test_y, p_preds, n_classes=NUM_CLASSES, active_classes=active_classes
        )
        margins = top1_top2_margin(p_logits, active_classes)
        print(
            f"  [{modality.upper()}:{name}] acc={m['accuracy']:.4f} "
            f"(delta={m['accuracy'] - clean_m['accuracy']:+.4f}) "
            f"f1={m['macro_f1']:.4f} mean_margin={float(margins.mean()):.2f}",
            flush=True,
        )
        return {
            "accuracy": float(m["accuracy"]),
            "accuracy_delta": float(m["accuracy"] - clean_m["accuracy"]),
            "balanced_accuracy": float(m["balanced_accuracy"]),
            "macro_f1": float(m["macro_f1"]),
            "min_recall": float(m["min_recall"]),
            "mean_margin": float(margins.mean()),
            "median_margin": float(np.median(margins)),
        }

    # 2. AWGN SNR sweep
    snr_results = {}
    for snr_db in (20, 10, 5, 0):
        snr_results[f"{snr_db}dB"] = _run_perturbation(
            f"snr_{snr_db}dB", _add_awgn_snr(test_x, float(snr_db), rng)
        )

    # 3. Baseline wander (0.3 Hz sinusoidal drift)
    wander_results = {
        "0.3Hz_amp_0.5std": _run_perturbation(
            "wander_0.5std", _add_baseline_wander(test_x, fs_hz, 0.5, rng)
        ),
        "0.3Hz_amp_1.0std": _run_perturbation(
            "wander_1.0std", _add_baseline_wander(test_x, fs_hz, 1.0, rng)
        ),
    }

    # 4. 12-bit ADC hard clipping ([-2048, 2047] at 2x and 3x overdrive)
    clip_results = {
        "2x_overdrive": _run_perturbation("clip_2x", _apply_gain(test_x, 2.0)),
        "3x_overdrive": _run_perturbation("clip_3x", _apply_gain(test_x, 3.0)),
    }

    # 5. Gain mismatch (0.5x, 0.75x, 1.5x, 2.0x)
    gain_results = {}
    for g in (0.5, 0.75, 1.5, 2.0):
        gain_results[f"{g}x"] = _run_perturbation(f"gain_{g}x", _apply_gain(test_x, g))

    # 6. Fault tests (flatline zero-fill & constant DC rails)
    fault_waveforms = {
        "flatline_zero": np.zeros((1, 2048), dtype=np.int16),
        "dc_pos_1000": np.full((1, 2048), 1000, dtype=np.int16),
        "dc_neg_1000": np.full((1, 2048), -1000, dtype=np.int16),
        "dc_rail_2047": np.full((1, 2048), 2047, dtype=np.int16),
    }
    fault_results = {}
    for fname, fwav in fault_waveforms.items():
        fp, fl = infer_raw_waveforms(fwav, tile_bytes, hamming, twiddle, workers=1)
        fmargin = float(top1_top2_margin(fl, active_classes)[0])
        spec = stft_transform.spectrogram(fwav[0], hamming, twiddle)
        fault_results[fname] = {
            "predicted_class": int(fp[0]),
            "predicted_label": class_names[int(fp[0])] if class_names else str(int(fp[0])),
            "logits": [int(v) for v in fl[0]],
            "top1_top2_margin": fmargin,
            "spec_max": int(spec.max()),
            "spec_ac_mean": float(spec[:, 1:].mean()),
        }

    # 7. OOD / unknown-input rejection via INT8 top1-top2 logit margin
    #    Calibrate thresholds strictly on validation set (never on test!).
    _, val_logits = infer_specs(val_specs, params)
    val_margins = top1_top2_margin(val_logits, active_classes)
    val_noise_x = _clip_adc(rng.normal(0.0, 500.0, size=(200, 2048)))
    _, val_noise_logits = infer_raw_waveforms(val_noise_x, tile_bytes, hamming, twiddle, workers)
    val_noise_margins = top1_top2_margin(val_noise_logits, active_classes)
    youden_thr, thr_90 = calibrate_margin_threshold(val_margins, val_noise_margins)

    # Evaluate OOD on test: Gaussian noise + cross-modality real signals
    test_noise_x = _clip_adc(rng.normal(0.0, 500.0, size=(200, 2048)))
    _, test_noise_logits = infer_raw_waveforms(test_noise_x, tile_bytes, hamming, twiddle, workers)
    test_noise_margins = top1_top2_margin(test_noise_logits, active_classes)

    cross_specs_list = []
    cross_sources = {}
    for other_mod in MODALITIES:
        if other_mod == modality:
            continue
        other_sp = np.load(data_dir / f"{other_mod}_test_spec.npy")
        take = min(len(other_sp), 200)
        cross_specs_list.append(other_sp[:take])
        cross_sources[other_mod] = int(take)
    cross_specs = np.concatenate(cross_specs_list, axis=0)
    _, cross_logits = infer_specs(cross_specs, params)
    cross_margins = top1_top2_margin(cross_logits, active_classes)

    def _ood_summary(thr: float) -> dict[str, object]:
        id_accept_mask = clean_margins >= thr
        id_accept_rate = float(np.mean(id_accept_mask))
        selective_acc = (
            float(np.mean(clean_preds[id_accept_mask] == test_y[id_accept_mask]))
            if np.any(id_accept_mask)
            else 0.0
        )
        return {
            "margin_threshold": thr,
            "id_accept_rate": id_accept_rate,
            "id_selective_accuracy": selective_acc,
            "gaussian_noise_far": float(np.mean(test_noise_margins >= thr)),
            "cross_modality_far": float(np.mean(cross_margins >= thr)),
            "flatline_rejected": bool(fault_results["flatline_zero"]["top1_top2_margin"] < thr),
        }

    # Two-sided INT8 margin + spectrogram AC-energy gate calibrated strictly on validation set
    # Addresses ReLU OOD overconfidence (broadband noise/cross-modality) AND bias-driven flatline/DC faults.
    val_ac = val_specs[:, :, 1:].mean(axis=(1, 2)).astype(np.float64)
    test_ac = test_specs[:, :, 1:].mean(axis=(1, 2)).astype(np.float64)
    cross_ac = cross_specs[:, :, 1:].mean(axis=(1, 2)).astype(np.float64)
    test_noise_specs = np.stack(
        [stft_transform.spectrogram(row, hamming, twiddle) for row in test_noise_x], axis=0
    )
    noise_ac = test_noise_specs[:, :, 1:].mean(axis=(1, 2)).astype(np.float64)

    m_lo, m_hi = float(np.percentile(val_margins, 2.5)), float(np.percentile(val_margins, 97.5))
    ac_lo, ac_hi = float(np.percentile(val_ac, 2.0)), float(np.percentile(val_ac, 98.0))

    def _in_envelope(margins: np.ndarray, ac_vals: np.ndarray) -> np.ndarray:
        return (margins >= m_lo) & (margins <= m_hi) & (ac_vals >= ac_lo) & (ac_vals <= ac_hi)

    # Distance-from-val-median score for two-sided AUROC (higher = more ID-like)
    m_med = float(np.median(val_margins))
    m_iqr = max(float(np.percentile(val_margins, 75.0) - np.percentile(val_margins, 25.0)), 1.0)
    ac_med = float(np.median(val_ac))
    ac_iqr = max(float(np.percentile(val_ac, 75.0) - np.percentile(val_ac, 25.0)), 0.5)

    def _two_sided_score(margins: np.ndarray, ac_vals: np.ndarray) -> np.ndarray:
        return -(np.abs(margins - m_med) / m_iqr + np.abs(ac_vals - ac_med) / ac_iqr)

    id_ts = _two_sided_score(clean_margins, test_ac)
    noise_ts = _two_sided_score(test_noise_margins, noise_ac)
    cross_ts = _two_sided_score(cross_margins, cross_ac)
    id_env_mask = _in_envelope(clean_margins, test_ac)

    two_sided_guard = {
        "margin_band_val_p2_5_p97_5": [m_lo, m_hi],
        "ac_energy_band_val_p2_p98": [ac_lo, ac_hi],
        "auroc_vs_gaussian_noise": compute_auroc(id_ts, noise_ts),
        "auroc_vs_cross_modality": compute_auroc(id_ts, cross_ts),
        "auroc_vs_combined_ood": compute_auroc(id_ts, np.concatenate([noise_ts, cross_ts])),
        "id_accept_rate": float(np.mean(id_env_mask)),
        "id_selective_accuracy": (
            float(np.mean(clean_preds[id_env_mask] == test_y[id_env_mask]))
            if np.any(id_env_mask)
            else 0.0
        ),
        "gaussian_noise_far": float(np.mean(_in_envelope(test_noise_margins, noise_ac))),
        "cross_modality_far": float(np.mean(_in_envelope(cross_margins, cross_ac))),
        "all_flatline_and_dc_faults_rejected": bool(
            all(
                not bool(
                    _in_envelope(
                        np.array([fault_results[k]["top1_top2_margin"]]),
                        np.array([fault_results[k]["spec_ac_mean"]]),
                    )[0]
                )
                for k in fault_results
            )
        ),
    }

    ood_results = {
        "score_definition": "INT8 top1 - top2 logit margin over active classes",
        "id_test_margin_mean": float(clean_margins.mean()),
        "id_test_margin_median": float(np.median(clean_margins)),
        "gaussian_noise_margin_mean": float(test_noise_margins.mean()),
        "cross_modality_margin_mean": float(cross_margins.mean()),
        "cross_modality_sources": cross_sources,
        "auroc_vs_gaussian_noise": compute_auroc(clean_margins, test_noise_margins),
        "auroc_vs_cross_modality": compute_auroc(clean_margins, cross_margins),
        "auroc_vs_combined_ood": compute_auroc(
            clean_margins, np.concatenate([test_noise_margins, cross_margins])
        ),
        "operating_point_val_youden": _ood_summary(youden_thr),
        "operating_point_val_90pct_id": _ood_summary(thr_90),
        "two_sided_margin_and_ac_energy_guard": two_sided_guard,
    }

    print(
        f"  [{modality.upper()}:OOD] raw_margin AUROC(noise)={ood_results['auroc_vs_gaussian_noise']:.4f} "
        f"AUROC(cross)={ood_results['auroc_vs_cross_modality']:.4f} | "
        f"two_sided+AC AUROC(noise)={two_sided_guard['auroc_vs_gaussian_noise']:.4f} "
        f"AUROC(cross)={two_sided_guard['auroc_vs_cross_modality']:.4f} "
        f"FAR(noise)={two_sided_guard['gaussian_noise_far']:.3f} "
        f"FAR(cross)={two_sided_guard['cross_modality_far']:.3f} "
        f"faults_rejected={two_sided_guard['all_flatline_and_dc_faults_rejected']}",
        flush=True,
    )

    return {
        "active_classes": active_classes,
        "n_test_samples": int(len(test_y)),
        "clean_baseline": {
            "accuracy": float(clean_m["accuracy"]),
            "accuracy_wilson_95": clean_m["accuracy_wilson_95"],
            "balanced_accuracy": float(clean_m["balanced_accuracy"]),
            "macro_f1": float(clean_m["macro_f1"]),
            "min_recall": float(clean_m["min_recall"]),
            "mean_margin": float(clean_margins.mean()),
        },
        "snr_awgn_sweep": snr_results,
        "baseline_wander": wander_results,
        "adc_12bit_clipping": clip_results,
        "gain_mismatch": gain_results,
        "fault_tests": fault_results,
        "ood_abstention": ood_results,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=["real", "synthetic"], default="real")
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--weights-dir", type=Path, default=SOFTWARE / "weights")
    parser.add_argument("--out", type=Path, default=SOFTWARE / "reports" / "robustness_report.json")
    parser.add_argument("--modalities", nargs="+", choices=["all", *MODALITIES], default=["all"])
    parser.add_argument("--workers", type=int, default=max(1, min((os.cpu_count() or 4) - 1, 8)))
    parser.add_argument("--seed", type=int, default=20261226)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    data_dir = resolve_data_dir(args.data_dir, args.dataset)
    hamming, twiddle = stft_transform.load_roms()
    modalities = list(MODALITIES) if "all" in args.modalities else args.modalities

    report: dict[str, object] = {
        "dataset": args.dataset,
        "data_dir": str(data_dir.relative_to(ROOT) if data_dir.is_relative_to(ROOT) else data_dir),
        "seed": args.seed,
        "stft_version": stft_transform.IMPLEMENTATION_VERSION,
        "adc_clip_envelope": [ADC_MIN, ADC_MAX],
        "modalities": {},
    }
    for idx, modality in enumerate(modalities):
        report["modalities"][modality] = evaluate_modality(
            modality,
            data_dir,
            args.weights_dir,
            hamming,
            twiddle,
            args.workers,
            args.seed + idx * 101,
        )

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"\nWrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
