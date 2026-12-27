"""Robustness, real clinical artifact (MIT-BIH NSTDB + CinC 2017), and hardware OOD guard evaluation.

Evaluates deployed bit-exact INT8 BioTF-MinGRU models (no PyTorch required) across raw-waveform
perturbations applied BEFORE the bit-exact hardware STFT (``ml/preprocess/stft_transform.py``):
  - Clean baseline on held-out patient-disjoint test set
  - Real MIT-BIH NSTDB physiological noise sweep on ECG (bw, ma, em, combined at 24/18/12/6/0 dB)
  - Real PhysioNet CinC 2017 noisy ('~') clinical OOD ECG recordings (279 recordings, HW 4D + AE350 SQI)
  - AWGN SNR sweep (20 dB, 10 dB, 5 dB, 0 dB)
  - Baseline wander (0.3 Hz sinusoidal drift)
  - 12-bit ADC hard clipping ([-2048, 2047] at 2x and 3x overdrive)
  - Gain mismatch (0.5x, 0.75x, 1.5x, 2.0x)
  - Sensor fault patterns (flatline zero-fill, constant +1000 / -1000 / +2047 DC)
  - Hardware 4-Dimensional OOD & Signal-Quality Envelope Guard (0x67F0..0x67FF tile envelope
    + REG_ACCEL_SIG_ENERGY + REG_ACCEL_CLIP_STAT).
"""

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

from common.ae350_decoders import pan_tompkins_batch  # noqa: E402
from common.cnn_reference import cnn_forward_batch  # noqa: E402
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
FS_MAP = {"eeg": 64.0, "ecg": 250.0, "emg": 500.0}


def _clip_adc(x: np.ndarray) -> np.ndarray:
    return np.rint(np.clip(x, float(ADC_MIN), float(ADC_MAX))).astype(np.int16)


def _add_awgn_snr(raw: np.ndarray, snr_db: float, rng: np.random.Generator) -> np.ndarray:
    x = raw.astype(np.float64)
    sig_pow = np.mean(x * x, axis=1, keepdims=True)
    noise_std = np.sqrt(np.maximum(sig_pow, 1.0) / (10.0 ** (snr_db / 10.0)))
    return _clip_adc(x + rng.normal(0.0, 1.0, size=x.shape) * noise_std)


def _add_nstdb_snr(
    raw: np.ndarray,
    noise_mv: np.ndarray,
    snr_db: float,
    rng: np.random.Generator,
) -> np.ndarray:
    x = raw.astype(np.float64)
    n, win_len = x.shape
    total_len = noise_mv.shape[1]
    ch_choices = rng.integers(0, noise_mv.shape[0], size=n)
    starts = rng.integers(0, max(1, total_len - win_len), size=n)
    segs = np.empty((n, win_len), dtype=np.float64)
    for i in range(n):
        seg = noise_mv[int(ch_choices[i]), int(starts[i]) : int(starts[i]) + win_len].astype(np.float64)
        segs[i] = seg - np.mean(seg)
    sig_pow = np.maximum(np.mean(x * x, axis=1, keepdims=True), 1.0)
    noise_pow = np.maximum(np.mean(segs * segs, axis=1, keepdims=True), 1e-12)
    target_noise_pow = sig_pow / (10.0 ** (snr_db / 10.0))
    scaled_noise = segs * np.sqrt(target_noise_pow / noise_pow)
    return _clip_adc(x + scaled_noise)


def _add_baseline_wander(raw: np.ndarray, fs_hz: float, amp_ratio: float, rng: np.random.Generator) -> np.ndarray:
    x = raw.astype(np.float64)
    t = np.arange(x.shape[1], dtype=np.float64) / fs_hz
    phases = rng.uniform(0.0, 2.0 * np.pi, size=(x.shape[0], 1))
    sig_std = np.maximum(np.std(x, axis=1, keepdims=True), 50.0)
    drift = (amp_ratio * sig_std) * np.sin(2.0 * np.pi * 0.3 * t[None, :] + phases)
    return _clip_adc(x + drift)


def _apply_gain(raw: np.ndarray, gain: float) -> np.ndarray:
    return _clip_adc(raw.astype(np.float64) * gain)


def _hw_stats_batch(raw_x: np.ndarray, specs: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    s32 = raw_x.astype(np.int32)
    abs_s = np.where(s32 == -32768, 32767, np.abs(s32)).astype(np.int64)
    mav = (abs_s.sum(axis=1) >> 11).astype(np.int64)
    rail = np.sum((s32 <= -2047) | (s32 >= 2046), axis=1).astype(np.int64)
    ac_q4 = (specs[:, :, 1:32].astype(np.int64).sum(axis=(1, 2)) >> 6).astype(np.int64)
    return mav, rail, ac_q4


def _in_hw_ood_envelope(
    params: CnnParams,
    margins: np.ndarray,
    mav: np.ndarray,
    rail: np.ndarray,
    ac_q4: np.ndarray,
) -> np.ndarray:
    env = params.ood_envelope
    return (
        (margins >= env.margin_min)
        & (margins <= env.margin_max)
        & (ac_q4 >= env.ac_q4_min)
        & (ac_q4 <= env.ac_q4_max)
        & (mav >= env.mav_min)
        & (mav <= env.mav_max)
        & (rail <= env.max_rail_cnt)
    )


def _batch_forward_chunked(specs: np.ndarray, params: CnnParams, raw_x: np.ndarray, chunk: int = 2048) -> dict[str, np.ndarray]:
    if len(specs) <= chunk:
        return cnn_forward_batch(specs, params, raw_samples=raw_x)
    parts: dict[str, list[np.ndarray]] = {"logits": [], "class": [], "top1_top2_margin": []}
    for st in range(0, len(specs), chunk):
        r = cnn_forward_batch(specs[st : st + chunk], params, raw_samples=raw_x[st : st + chunk])
        for k in parts:
            parts[k].append(r[k])
    return {k: np.concatenate(v, axis=0) for k, v in parts.items()}


def compute_auroc(id_scores: np.ndarray, ood_scores: np.ndarray) -> float:
    id_s = np.asarray(id_scores, dtype=np.float64).reshape(-1)
    ood_s = np.asarray(ood_scores, dtype=np.float64).reshape(-1)
    if id_s.size == 0 or ood_s.size == 0:
        return 0.5
    # Exact Mann-Whitney U via sorting (O(N log N), handles 30k+ EEG epochs cleanly!)
    combined = np.concatenate([id_s, ood_s])
    order = np.argsort(combined, kind="mergesort")
    ranks = np.empty_like(order, dtype=np.float64)
    sorted_vals = combined[order]
    n_tot = len(combined)
    i = 0
    while i < n_tot:
        j = i + 1
        while j < n_tot and sorted_vals[j] == sorted_vals[i]:
            j += 1
        avg_rank = 0.5 * (i + j - 1) + 1.0
        ranks[order[i:j]] = avg_rank
        i = j
    n_id = id_s.size
    n_ood = ood_s.size
    u_stat = float(np.sum(ranks[:n_id])) - n_id * (n_id + 1) / 2.0
    return u_stat / float(n_id * n_ood)


def evaluate_modality(
    modality: str,
    data_dir: Path,
    weights_dir: Path,
    hamming: list[int],
    twiddle: list[int],
    seed: int,
    max_perturb_samples: int = 4096,
) -> dict[str, object]:
    rng = np.random.default_rng(seed)
    active_classes = infer_active_classes(data_dir, modality)
    ds_meta = load_dataset_metadata(data_dir)
    class_names = ds_meta.get("modalities", {}).get(modality, {}).get("classes")
    fs_hz = float(ds_meta.get("modalities", {}).get(modality, {}).get("fs_hz", FS_MAP[modality]))

    tile_bytes = bytes(read_hex_image(weights_dir / f"{modality}_weights.hex"))
    params = decode_weight_image(tile_bytes, n_classes=NUM_CLASSES)

    val_x_full = np.load(data_dir / f"{modality}_val_x.npy")
    val_specs_full = np.load(data_dir / f"{modality}_val_spec.npy")
    if len(val_x_full) > 8192:
        vi = np.sort(rng.choice(len(val_x_full), size=8192, replace=False))
        val_x, val_specs = val_x_full[vi], val_specs_full[vi]
    else:
        val_x, val_specs = val_x_full, val_specs_full

    test_x_full = np.load(data_dir / f"{modality}_test_x.npy")
    test_y_full = np.load(data_dir / f"{modality}_test_y.npy").astype(np.int64)
    test_specs_full = np.load(data_dir / f"{modality}_test_spec.npy")

    # 1. Clean baseline on FULL test set
    clean_res = _batch_forward_chunked(test_specs_full, params, test_x_full)
    clean_preds = clean_res["class"]
    clean_margins = clean_res["top1_top2_margin"].astype(np.float64)
    clean_m = compute_classification_metrics(
        test_y_full, clean_preds, n_classes=NUM_CLASSES, active_classes=active_classes, class_names=class_names
    )

    print(
        f"[{modality.upper()}] clean acc={clean_m['accuracy']:.4f} f1={clean_m['macro_f1']:.4f} "
        f"mean_margin={float(clean_margins.mean()):.2f} (n={len(test_y_full)})",
        flush=True,
    )

    # Stratified subsample for expensive perturbation sweeps on huge test sets (>4096, e.g. 37k EEG)
    if len(test_y_full) > max_perturb_samples:
        p_idx = np.sort(rng.choice(len(test_y_full), size=max_perturb_samples, replace=False))
        p_base_x, p_base_y = test_x_full[p_idx], test_y_full[p_idx]
        p_base_acc = float(np.mean(clean_preds[p_idx] == p_base_y))
    else:
        p_base_x, p_base_y = test_x_full, test_y_full
        p_base_acc = float(clean_m["accuracy"])

    def _run_perturbation(name: str, perturbed_x: np.ndarray) -> dict[str, object]:
        p_specs = stft_transform.spectrogram_batch(perturbed_x, hamming, twiddle)
        p_res = _batch_forward_chunked(p_specs, params, perturbed_x)
        m = compute_classification_metrics(
            p_base_y, p_res["class"], n_classes=NUM_CLASSES, active_classes=active_classes
        )
        margins = p_res["top1_top2_margin"].astype(np.float64)
        print(
            f"  [{modality.upper()}:{name}] acc={m['accuracy']:.4f} "
            f"(delta={m['accuracy'] - p_base_acc:+.4f}) "
            f"f1={m['macro_f1']:.4f} mean_margin={float(margins.mean()):.2f}",
            flush=True,
        )
        return {
            "accuracy": float(m["accuracy"]),
            "accuracy_delta": float(m["accuracy"] - p_base_acc),
            "balanced_accuracy": float(m["balanced_accuracy"]),
            "macro_f1": float(m["macro_f1"]),
            "min_recall": float(m["min_recall"]),
            "mean_margin": float(margins.mean()),
            "median_margin": float(np.median(margins)),
        }

    # 2. Real MIT-BIH NSTDB sweep on ECG
    nstdb_results: dict[str, object] = {}
    if modality == "ecg" and (data_dir / "nstdb_noise_bw.npy").exists():
        nstdb_arrays = {
            "bw_baseline_wander": np.load(data_dir / "nstdb_noise_bw.npy"),
            "ma_muscle_artifact": np.load(data_dir / "nstdb_noise_ma.npy"),
            "em_electrode_motion": np.load(data_dir / "nstdb_noise_em.npy"),
        }
        nstdb_arrays["combined_bw_ma_em"] = (
            nstdb_arrays["bw_baseline_wander"]
            + nstdb_arrays["ma_muscle_artifact"]
            + nstdb_arrays["em_electrode_motion"]
        )
        for ntag, narr in nstdb_arrays.items():
            nstdb_results[ntag] = {
                f"{snr}dB": _run_perturbation(f"nstdb_{ntag}_{snr}dB", _add_nstdb_snr(p_base_x, narr, float(snr), rng))
                for snr in (24, 18, 12, 6, 0)
            }

    # 3. AWGN SNR sweep
    snr_results = {
        f"{snr_db}dB": _run_perturbation(f"snr_{snr_db}dB", _add_awgn_snr(p_base_x, float(snr_db), rng))
        for snr_db in (20, 10, 5, 0)
    }

    # 4. Baseline wander
    wander_results = {
        "0.3Hz_amp_0.5std": _run_perturbation("wander_0.5std", _add_baseline_wander(p_base_x, fs_hz, 0.5, rng)),
        "0.3Hz_amp_1.0std": _run_perturbation("wander_1.0std", _add_baseline_wander(p_base_x, fs_hz, 1.0, rng)),
    }

    # 5. 12-bit ADC hard clipping
    clip_results = {
        "2x_overdrive": _run_perturbation("clip_2x", _apply_gain(p_base_x, 2.0)),
        "3x_overdrive": _run_perturbation("clip_3x", _apply_gain(p_base_x, 3.0)),
    }

    # 6. Gain mismatch
    gain_results = {f"{g}x": _run_perturbation(f"gain_{g}x", _apply_gain(p_base_x, g)) for g in (0.5, 0.75, 1.5, 2.0)}

    # 7. Sensor fault tests
    fault_waveforms = {
        "flatline_zero": np.zeros((1, 2048), dtype=np.int16),
        "dc_pos_1000": np.full((1, 2048), 1000, dtype=np.int16),
        "dc_neg_1000": np.full((1, 2048), -1000, dtype=np.int16),
        "dc_rail_2047": np.full((1, 2048), 2047, dtype=np.int16),
    }
    fault_results = {}
    for fname, fwav in fault_waveforms.items():
        fspec = stft_transform.spectrogram_batch(fwav, hamming, twiddle)
        fres = cnn_forward_batch(fspec, params, raw_samples=fwav)
        fmav, frail, fac = _hw_stats_batch(fwav, fspec)
        in_env = bool(_in_hw_ood_envelope(params, fres["top1_top2_margin"], fmav, frail, fac)[0])
        p_cls = int(fres["class"][0])
        fault_results[fname] = {
            "predicted_class": p_cls,
            "predicted_label": class_names[p_cls] if class_names else str(p_cls),
            "logits": [int(v) for v in fres["logits"][0]],
            "top1_top2_margin": int(fres["top1_top2_margin"][0]),
            "raw_mav_counts": int(fmav[0]),
            "adc_rail_count": int(frail[0]),
            "spec_ac_mean_q4": int(fac[0]),
            "rejected_by_hw_ood_guard": not in_env,
        }

    # 8. Hardware 4D OOD Envelope Guard + Multi-Cue Distance AUROC
    val_res = _batch_forward_chunked(val_specs, params, val_x)
    val_margins = val_res["top1_top2_margin"].astype(np.float64)
    val_mav, val_rail, val_ac = _hw_stats_batch(val_x, val_specs)

    test_mav, test_rail, test_ac = _hw_stats_batch(test_x_full, test_specs_full)

    noise_x = _clip_adc(rng.normal(0.0, 500.0, size=(300, 2048)))
    noise_specs = stft_transform.spectrogram_batch(noise_x, hamming, twiddle)
    noise_res = cnn_forward_batch(noise_specs, params, raw_samples=noise_x)
    noise_margins = noise_res["top1_top2_margin"].astype(np.float64)
    noise_mav, noise_rail, noise_ac = _hw_stats_batch(noise_x, noise_specs)

    cross_x_list, cross_sp_list = [], []
    cross_sources = {}
    for other_mod in MODALITIES:
        if other_mod == modality:
            continue
        ox = np.load(data_dir / f"{other_mod}_test_x.npy")
        osp = np.load(data_dir / f"{other_mod}_test_spec.npy")
        take = min(len(ox), 300)
        cross_x_list.append(ox[:take])
        cross_sp_list.append(osp[:take])
        cross_sources[other_mod] = int(take)
    cross_x = np.concatenate(cross_x_list, axis=0)
    cross_specs = np.concatenate(cross_sp_list, axis=0)
    cross_res = cnn_forward_batch(cross_specs, params, raw_samples=cross_x)
    cross_margins = cross_res["top1_top2_margin"].astype(np.float64)
    cross_mav, cross_rail, cross_ac = _hw_stats_batch(cross_x, cross_specs)

    m_med, m_iqr = float(np.median(val_margins)), max(float(np.percentile(val_margins, 75) - np.percentile(val_margins, 25)), 1.0)
    ac_med, ac_iqr = float(np.median(val_ac)), max(float(np.percentile(val_ac, 75) - np.percentile(val_ac, 25)), 4.0)
    mv_med, mv_iqr = float(np.median(val_mav)), max(float(np.percentile(val_mav, 75) - np.percentile(val_mav, 25)), 4.0)

    def _hw_score(mg: np.ndarray, mv: np.ndarray, ac: np.ndarray, rl: np.ndarray) -> np.ndarray:
        return -(
            np.abs(mg - m_med) / m_iqr
            + np.abs(ac - ac_med) / ac_iqr
            + 0.75 * np.abs(mv - mv_med) / mv_iqr
            + 0.05 * np.maximum(0.0, rl - params.ood_envelope.max_rail_cnt)
        )

    id_sc = _hw_score(clean_margins, test_mav, test_ac, test_rail)
    noise_sc = _hw_score(noise_margins, noise_mav, noise_ac, noise_rail)
    cross_sc = _hw_score(cross_margins, cross_mav, cross_ac, cross_rail)

    id_env = _in_hw_ood_envelope(params, clean_margins, test_mav, test_rail, test_ac)
    noise_env = _in_hw_ood_envelope(params, noise_margins, noise_mav, noise_rail, noise_ac)
    cross_env = _in_hw_ood_envelope(params, cross_margins, cross_mav, cross_rail, cross_ac)

    hw_ood_guard: dict[str, object] = {
        "tile_envelope_0x67F0": {
            "enabled": params.ood_envelope.enabled,
            "margin_min": params.ood_envelope.margin_min,
            "margin_max": params.ood_envelope.margin_max,
            "ac_q4_min": params.ood_envelope.ac_q4_min,
            "ac_q4_max": params.ood_envelope.ac_q4_max,
            "mav_min": params.ood_envelope.mav_min,
            "mav_max": params.ood_envelope.mav_max,
            "max_rail_cnt": params.ood_envelope.max_rail_cnt,
            "active_classes": params.ood_envelope.active_classes,
        },
        "auroc_vs_gaussian_noise": compute_auroc(id_sc, noise_sc),
        "auroc_vs_cross_modality": compute_auroc(id_sc, cross_sc),
        "auroc_vs_combined_ood": compute_auroc(id_sc, np.concatenate([noise_sc, cross_sc])),
        "id_accept_rate": float(np.mean(id_env)),
        "id_selective_accuracy": float(np.mean(clean_preds[id_env] == test_y_full[id_env])) if np.any(id_env) else 0.0,
        "gaussian_noise_far": float(np.mean(noise_env)),
        "cross_modality_far": float(np.mean(cross_env)),
        "all_flatline_and_dc_faults_rejected": bool(
            all(fault_results[k]["rejected_by_hw_ood_guard"] for k in fault_results)
        ),
    }

    # Real CinC 2017 noisy ('~') clinical OOD evaluation on ECG (HW 4D + AE350 SQI 5th axis!)
    cinc_path = data_dir / "cinc17_real_noisy_ood.npy"
    if modality == "ecg" and cinc_path.exists():
        cinc_x = np.load(cinc_path)
        cinc_specs = stft_transform.spectrogram_batch(cinc_x, hamming, twiddle)
        cinc_res = cnn_forward_batch(cinc_specs, params, raw_samples=cinc_x)
        cinc_margins = cinc_res["top1_top2_margin"].astype(np.float64)
        cinc_mav, cinc_rail, cinc_ac = _hw_stats_batch(cinc_x, cinc_specs)
        cinc_sc = _hw_score(cinc_margins, cinc_mav, cinc_ac, cinc_rail)
        cinc_env = _in_hw_ood_envelope(params, cinc_margins, cinc_mav, cinc_rail, cinc_ac)

        # Combine with AE350 Pan-Tompkins SQI (5th OOD axis!)
        id_rr = np.load(data_dir / "ecg_test_rr.npy") if (data_dir / "ecg_test_rr.npy").exists() else pan_tompkins_batch(test_x_full, 250.0)
        cinc_rr = pan_tompkins_batch(cinc_x, 250.0)
        id_sqi = id_rr[:, 11].astype(np.float64)
        cinc_sqi = cinc_rr[:, 11].astype(np.float64)
        id_combo = np.log1p(id_sqi) + 0.03 * clean_margins + 0.15 * id_sc
        cinc_combo = np.log1p(cinc_sqi) + 0.03 * cinc_margins + 0.15 * cinc_sc

        hw_ood_guard["real_cinc2017_noisy_ood"] = {
            "n_recordings": int(len(cinc_x)),
            "auroc_id_vs_cinc17_noisy_hw4d": compute_auroc(id_sc, cinc_sc),
            "auroc_id_vs_cinc17_noisy_sqi_only": compute_auroc(id_sqi, cinc_sqi),
            "auroc_id_vs_cinc17_noisy_hw_plus_sqi": compute_auroc(id_combo, cinc_combo),
            "abstention_rejection_rate": float(1.0 - np.mean(cinc_env)),
            "false_accept_rate": float(np.mean(cinc_env)),
            "mean_margin": float(cinc_margins.mean()),
            "mean_sqi_id": float(id_sqi.mean()),
            "mean_sqi_cinc_noisy": float(cinc_sqi.mean()),
        }

    ood_results = {
        "score_definition": "Hardware 4D OOD guard (INT8 margin + SPEC_AC_MEAN_Q4 + RAW_MAV_COUNTS + ADC_RAIL_COUNT) + AE350 SQI",
        "id_test_margin_mean": float(clean_margins.mean()),
        "gaussian_noise_margin_mean": float(noise_margins.mean()),
        "cross_modality_margin_mean": float(cross_margins.mean()),
        "cross_modality_sources": cross_sources,
        "raw_margin_only_auroc_vs_noise": compute_auroc(clean_margins, noise_margins),
        "raw_margin_only_auroc_vs_cross_modality": compute_auroc(clean_margins, cross_margins),
        "hardware_4d_envelope_guard": hw_ood_guard,
        "two_sided_margin_and_ac_energy_guard": hw_ood_guard,
    }

    print(
        f"  [{modality.upper()}:HW-OOD] AUROC(noise)={hw_ood_guard['auroc_vs_gaussian_noise']:.4f} "
        f"AUROC(cross)={hw_ood_guard['auroc_vs_cross_modality']:.4f} "
        f"ID_accept={hw_ood_guard['id_accept_rate']:.3f} sel_acc={hw_ood_guard['id_selective_accuracy']:.4f} "
        f"faults_rejected={hw_ood_guard['all_flatline_and_dc_faults_rejected']}",
        flush=True,
    )

    out_dict: dict[str, object] = {
        "active_classes": active_classes,
        "n_test_samples": int(len(test_y_full)),
        "n_perturbation_samples": int(len(p_base_y)),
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
    if nstdb_results:
        out_dict["real_mitbih_nstdb_sweep"] = nstdb_results
    return out_dict


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=["real", "synthetic"], default="real")
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--weights-dir", type=Path, default=SOFTWARE / "weights")
    parser.add_argument("--out", type=Path, default=SOFTWARE / "reports" / "robustness_report.json")
    parser.add_argument("--modalities", nargs="+", choices=["all", *MODALITIES], default=["all"])
    parser.add_argument("--seed", type=int, default=20261226)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    data_dir = resolve_data_dir(args.data_dir, args.dataset)
    hamming, twiddle = stft_transform.load_roms()
    modalities = list(MODALITIES) if "all" in args.modalities else args.modalities

    report: dict[str, object] = {
        "model_architecture": "BioTF-MinGRU",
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
            args.seed + idx * 101,
        )

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"\nWrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
