"""Run 3-seed real clinical BioTF-MinGRU training, Cross-Channel KD, Hardware-STE, AE350 decoders, and atomic deployment.

Strictly prevents test-set leakage:
  - Trains 3 independent seeds on production ``ml/data/real/`` (patient-disjoint verified):
      * ECG: Unified ecg-arrhythmia (CN) + PTB-XL (DE) @ 250 Hz (8.192 s), 5-class rhythm + Zero-Shot CinC 2017 (USA)
      * EEG: Unified HMC-151 (clinical) + Sleep-EDF-78 (ambulatory) @ 64 Hz (32.0 s) + CausalRMS + AE350 GRU/BiGRU
      * EMG: GRABMyo 4-ch [F1-F9, F3-F11, F5-F13, F7-F15] (4x512 @ 500 Hz) + Strict D1->D2/3 + External EMG-EPN-612
  - Selects winning deployed model per modality purely by validation INT8 Macro-F1.
  - Trains AE350 C co-processors strictly on bit-exact INT8 train/val outputs and exports ``ae350_decoders.json``.
  - Deploys winning 26,624 B INT8 tiles atomically to ``ml/weights/``, ``rtl/roms/{eeg,ecg,emg}/cnn_weights.{hex,mi}``,
    ``rtl/roms/biomed_weights.hex`` (80 KB BMEDWGT1 v5), and curated ``rtl/roms/replay_{eeg,ecg,emg}.hex``.
  - Exports 90 unbiased real test windows (30/modality, including exact ``fc1[48]``) to
    ``ml/reports/unbiased_rtl_parity_vectors.npz`` for DV RTL parity testing.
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

from common.ae350_decoders import (  # noqa: E402
    build_emg_ae350_config,
    decode_eeg_hmm_causal,
    ecg_fusion_mlp_numpy,
    eeg_seq_gru_numpy,
    eval_emg_adaptation_suite,
    export_ae350_decoders_json,
    fit_emg_online_user,
    predict_emg_online_user,
    train_ecg_ae350_fusion,
    train_eeg_ae350_decoders,
)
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
from training.evaluate_robustness import compute_auroc  # noqa: E402

DEFAULT_SEEDS = [20260609, 20260713, 20261226]


def _run(cmd: list[str]) -> None:
    print("+", " ".join(cmd), flush=True)
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    subprocess.run(cmd, cwd=ROOT, env=env, check=True)


def _chunked_int8(specs: np.ndarray, params, raw_x: np.ndarray, chunk: int = 2048) -> dict[str, np.ndarray]:
    if len(specs) <= chunk:
        return cnn_forward_batch(specs, params, raw_samples=raw_x)
    parts: dict[str, list[np.ndarray]] = {"fc1": [], "logits": [], "class": [], "top1_top2_margin": []}
    for st in range(0, len(specs), chunk):
        r = cnn_forward_batch(specs[st : st + chunk], params, raw_samples=raw_x[st : st + chunk])
        for k in parts:
            parts[k].append(r[k])
    return {k: np.concatenate(v, axis=0) for k, v in parts.items()}


def _eval_int8_split(
    data_dir: Path,
    weights_hex: Path,
    modality: str,
    split: str,
    class_names: list[str] | None,
) -> tuple[dict[str, object], np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    active_classes = infer_active_classes(data_dir, modality)
    params = decode_weight_image(read_hex_image(weights_hex), n_classes=NUM_CLASSES)
    raw_x = np.load(data_dir / f"{modality}_{split}_x.npy")
    specs = np.load(data_dir / f"{modality}_{split}_spec.npy")
    labels = np.load(data_dir / f"{modality}_{split}_y.npy").astype(np.int64)

    res = _chunked_int8(specs, params, raw_x)
    preds = res["class"]
    logits = res["logits"]
    fc1 = res["fc1"]
    margins = res["top1_top2_margin"]
    metrics = compute_classification_metrics(
        labels, preds, n_classes=NUM_CLASSES, active_classes=active_classes, class_names=class_names
    )
    metrics["mode_in_ch"] = params.mode_in_ch
    metrics["ch_pool_2d"] = params.ch_pool_2d
    metrics["shifts"] = params.shift_dict()
    metrics["mean_top1_top2_margin"] = float(np.mean(margins))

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
    return metrics, labels, preds, logits, fc1, margins


def _mean_std(vals: list[float]) -> dict[str, float]:
    arr = np.asarray(vals, dtype=np.float64)
    return {
        "mean": float(np.mean(arr)),
        "std": float(np.std(arr, ddof=1)) if len(arr) > 1 else 0.0,
        "min": float(np.min(arr)),
        "max": float(np.max(arr)),
    }


def _eval_cinc17_dict(logits_5: np.ndarray, y_cinc: np.ndarray, afib_bias: float = 0.0) -> dict[str, float]:
    """Zero-shot AliveCor CinC 2017 (N=0, A=1, O=2, ~=3) evaluation: SR->N, AFIB->A, others->O."""
    clean = y_cinc < 3
    y_c = y_cinc[clean].astype(np.int64)
    lg = logits_5[clean].astype(np.float64).copy()
    lg[:, 1] += float(afib_bias)

    lg_s = lg - np.max(lg, axis=1, keepdims=True)
    probs = np.exp(lg_s) / np.sum(np.exp(lg_s), axis=1, keepdims=True)
    p_af = probs[:, 1]
    af_auroc = compute_auroc(p_af[y_c == 1], p_af[y_c != 1])

    pred_5 = np.argmax(lg, axis=1)
    pred_3 = np.where(pred_5 == 0, 0, np.where(pred_5 == 1, 1, 2))
    m3 = compute_classification_metrics(y_c, pred_3, n_classes=3, active_classes=3)
    cm = np.asarray(m3["confusion_matrix"], dtype=np.int64)
    af_sens = float(cm[1, 1] / max(1, cm[1].sum()))
    af_spec = float((cm[0, 0] + cm[0, 2] + cm[2, 0] + cm[2, 2]) / max(1, cm[0].sum() + cm[2].sum()))
    af_prec = float(cm[1, 1] / max(1, cm[:, 1].sum()))
    return {
        "n_clean": int(len(y_c)),
        "cinc17_3cls_acc": round(float(m3["accuracy"]), 4),
        "cinc17_official_f1_NAO": round(float(m3["macro_f1"]), 4),
        "cinc17_f1_N": round(float(m3["per_class"][0]["f1"]), 4),
        "cinc17_f1_A": round(float(m3["per_class"][1]["f1"]), 4),
        "cinc17_f1_O": round(float(m3["per_class"][2]["f1"]), 4),
        "cinc17_afib_auroc": round(float(af_auroc), 4),
        "cinc17_afib_sens": round(af_sens, 4),
        "cinc17_afib_spec": round(af_spec, 4),
        "cinc17_afib_prec": round(af_prec, 4),
    }


def evaluate_ecg_ae350_and_cinc17(
    data_dir: Path,
    weights_hex: Path,
    cinc_npz: Path | None,
    seed: int,
) -> tuple[dict, dict, list[dict]]:
    """Train ECG AE350 Pan-Tompkins RR Fusion MLP on bit-exact INT8 logits & evaluate all cohorts + CinC 2017."""
    params = decode_weight_image(read_hex_image(weights_hex), n_classes=NUM_CLASSES)

    def _infer_pair(sp: str, include_l1: bool):
        x2 = np.load(data_dir / f"ecg_{sp}_x.npy")
        s2 = np.load(data_dir / f"ecg_{sp}_spec.npy")
        r2 = np.load(data_dir / f"ecg_{sp}_rr.npy")
        y = np.load(data_dir / f"ecg_{sp}_y.npy").astype(np.int64)
        res2 = _chunked_int8(s2, params, x2)
        lg2 = res2["logits"][:, :5].astype(np.float32)
        mg2 = res2["top1_top2_margin"].astype(np.float64)
        if include_l1 and (data_dir / f"ecg_{sp}_x_l1.npy").exists():
            x1 = np.load(data_dir / f"ecg_{sp}_x_l1.npy")
            r1 = np.load(data_dir / f"ecg_{sp}_rr_l1.npy")
            sp1_path = data_dir / f"ecg_{sp}_spec_l1.npy"
            if sp1_path.exists():
                s1 = np.load(sp1_path)
            else:
                ham, tw = stft_transform.load_roms()
                s1 = stft_transform.spectrogram_batch(x1, ham, tw)
            res1 = _chunked_int8(s1, params, x1)
            lg1 = res1["logits"][:, :5].astype(np.float32)
            return (
                np.concatenate([lg2, lg1], axis=0),
                np.concatenate([r2, r1], axis=0),
                np.concatenate([y, y], axis=0),
                mg2,
            )
        return lg2, r2, y, mg2

    print("\n=== Training & Evaluating ECG AE350 Pan-Tompkins RR Fusion + Zero-Shot CinC 2017 ===", flush=True)
    lg_tr, rr_tr, y_tr, _ = _infer_pair("train", include_l1=True)
    lg_va, rr_va, y_va, _ = _infer_pair("val", include_l1=True)
    lg_te, rr_te, y_te, mg_te = _infer_pair("test", include_l1=False)
    coh_te = np.load(data_dir / "ecg_test_cohort.npy")

    ecg_cfg = train_ecg_ae350_fusion(lg_tr, rr_tr, y_tr, lg_va, rr_va, y_va, n_cls=5, target_afib_sens=0.925, seed=seed)
    te_fused = ecg_fusion_mlp_numpy(lg_te, rr_te, ecg_cfg, apply_afib_bias=False)
    te_cal = ecg_fusion_mlp_numpy(lg_te, rr_te, ecg_cfg, apply_afib_bias=True)

    def _m5(y_t, scores):
        m = compute_classification_metrics(y_t, np.argmax(scores, axis=1), n_classes=5, active_classes=5)
        return {
            "n_samples": int(m["n_samples"]),
            "accuracy": round(float(m["accuracy"]), 4),
            "balanced_accuracy": round(float(m["balanced_accuracy"]), 4),
            "macro_f1": round(float(m["macro_f1"]), 4),
            "afib_sensitivity": round(float(m["per_class"][1]["recall"]), 4),
            "per_class_recall": [round(float(c["recall"]), 4) for c in m["per_class"]],
        }

    eval_out: dict[str, object] = {
        "afib_bias_calibrated_on_val": ecg_cfg["afib_bias"],
        "combined_test_raw_int8": _m5(y_te, lg_te),
        "combined_test_ae350_fused": _m5(y_te, te_fused),
        "combined_test_ae350_calibrated": _m5(y_te, te_cal),
        "ptbxl_fold10_test_raw": _m5(y_te[coh_te == 0], lg_te[coh_te == 0]),
        "ptbxl_fold10_test_fused": _m5(y_te[coh_te == 0], te_cal[coh_te == 0]),
        "ecg_arrhythmia_test_raw": _m5(y_te[coh_te == 1], lg_te[coh_te == 1]),
        "ecg_arrhythmia_test_fused": _m5(y_te[coh_te == 1], te_cal[coh_te == 1]),
    }

    if cinc_npz is not None and cinc_npz.exists():
        cd = np.load(cinc_npz)
        y_cinc = cd["y"]
        rc_res = _chunked_int8(cd["s_center"], params, cd["w_center"])
        lg_c1 = rc_res["logits"][:, :5].astype(np.float32)
        mg_c1 = rc_res["top1_top2_margin"].astype(np.float64)
        rr_c1 = cd["rr_center"]
        c1_fused = ecg_fusion_mlp_numpy(lg_c1, rr_c1, ecg_cfg, apply_afib_bias=False)
        c1_cal = ecg_fusion_mlp_numpy(lg_c1, rr_c1, ecg_cfg, apply_afib_bias=True)

        r1 = _chunked_int8(cd["s1"], params, cd["w1"])
        r2 = _chunked_int8(cd["s2"], params, cd["w2"])
        lg_2win = 0.5 * (r1["logits"][:, :5].astype(np.float32) + r2["logits"][:, :5].astype(np.float32))
        rr_2win = cd["rr_2win"]
        c2_fused = ecg_fusion_mlp_numpy(lg_2win, rr_2win, ecg_cfg, apply_afib_bias=False)
        c2_cal = ecg_fusion_mlp_numpy(lg_2win, rr_2win, ecg_cfg, apply_afib_bias=True)

        # Real AliveCor '~' OOD AUROC (ID = clean CinC + hospital test vs OOD = '~')
        noisy_m = y_cinc == 3
        clean_m = ~noisy_m
        sqi_id_c = rr_c1[clean_m, 11].astype(np.float64)
        sqi_ood = rr_c1[noisy_m, 11].astype(np.float64)
        sc_id_cinc = np.log1p(sqi_id_c) + 0.03 * mg_c1[clean_m]
        sc_ood_cinc = np.log1p(sqi_ood) + 0.03 * mg_c1[noisy_m]
        sc_id_hosp = np.log1p(rr_te[:, 11].astype(np.float64)) + 0.03 * mg_te

        eval_out["cinc2017_zeroshot_external"] = {
            "1win_raw_int8": _eval_cinc17_dict(lg_c1, y_cinc, 0.0),
            "1win_ae350_fused": _eval_cinc17_dict(c1_fused, y_cinc, 0.0),
            "1win_ae350_cal": _eval_cinc17_dict(c1_cal, y_cinc, 0.0),
            "2win_16s_ae350_fused": _eval_cinc17_dict(c2_fused, y_cinc, 0.0),
            "2win_16s_ae350_cal": _eval_cinc17_dict(c2_cal, y_cinc, 0.0),
            "noisy_ood_n": int(np.sum(noisy_m)),
            "noisy_ood_auroc_vs_cinc_clean_sqi_margin": round(compute_auroc(sc_id_cinc, sc_ood_cinc), 4),
            "noisy_ood_auroc_vs_hosp_test_sqi_margin": round(compute_auroc(sc_id_hosp, sc_ood_cinc), 4),
        }
        print(
            f"[ECG CinC 2017 Zero-Shot 2-win] F1_NAO={eval_out['cinc2017_zeroshot_external']['2win_16s_ae350_fused']['cinc17_official_f1_NAO']:.4f} "
            f"AFib_AUROC={eval_out['cinc2017_zeroshot_external']['2win_16s_ae350_fused']['cinc17_afib_auroc']:.4f} "
            f"F1_A={eval_out['cinc2017_zeroshot_external']['2win_16s_ae350_fused']['cinc17_f1_A']:.4f} "
            f"OOD_AUROC={eval_out['cinc2017_zeroshot_external']['noisy_ood_auroc_vs_hosp_test_sqi_margin']:.4f}",
            flush=True,
        )

    # Exact unit-test vectors for AE350 C verification
    unit_vecs = []
    for idx in (0, 1, 2):
        out_f = ecg_fusion_mlp_numpy(lg_te[idx], rr_te[idx], ecg_cfg, apply_afib_bias=True)
        unit_vecs.append(
            {
                "logits_i8": [int(v) for v in lg_te[idx]],
                "rr_12": [round(float(v), 6) for v in rr_te[idx]],
                "expected_fused_logits": [round(float(v), 6) for v in out_f],
                "expected_class": int(np.argmax(out_f)),
            }
        )
    print(f"[ECG AE350 Combined Test] acc={eval_out['combined_test_ae350_calibrated']['accuracy']:.4f} "
          f"f1={eval_out['combined_test_ae350_calibrated']['macro_f1']:.4f} "
          f"afib_sens={eval_out['combined_test_ae350_calibrated']['afib_sensitivity']:.4f}", flush=True)
    return ecg_cfg, eval_out, unit_vecs


def _split_nights(lg: np.ndarray, fc1: np.ndarray, y: np.ndarray, nlens: np.ndarray):
    seqs = []
    cur = 0
    for L in nlens:
        L = int(L)
        seqs.append((lg[cur : cur + L], fc1[cur : cur + L], y[cur : cur + L]))
        cur += L
    return seqs


def evaluate_eeg_ae350_decoders(
    data_dir: Path,
    weights_hex: Path,
    seed: int,
) -> tuple[dict, dict, dict]:
    """Train AE350 EEG Causal 0-Lag GRU + Fixed-Lag L=4 BiGRU + HMM on bit-exact INT8 (fc1+logits) & evaluate HMC + Sleep-EDF."""
    params = decode_weight_image(read_hex_image(weights_hex), n_classes=NUM_CLASSES)

    def _run_split(sp: str):
        x = np.load(data_dir / f"eeg_{sp}_x.npy")
        s = np.load(data_dir / f"eeg_{sp}_spec.npy")
        y = np.load(data_dir / f"eeg_{sp}_y.npy").astype(np.int64)
        nl = np.load(data_dir / f"eeg_{sp}_night_lens.npy")
        coh = np.load(data_dir / f"eeg_{sp}_cohort.npy")
        res = _chunked_int8(s, params, x)
        return res["logits"][:, :5].astype(np.float32), res["fc1"].astype(np.float32), y, nl, coh

    print("\n=== Training & Evaluating EEG AE350 Causal GRU (0-Lag) & Fixed-Lag L=4 BiGRU ===", flush=True)
    lg_tr, h_tr, y_tr, nl_tr, _ = _run_split("train")
    lg_va, h_va, y_va, nl_va, _ = _run_split("val")
    lg_te, h_te, y_te, nl_te, coh_te = _run_split("test")

    tr_seqs = _split_nights(lg_tr, h_tr, y_tr, nl_tr)
    va_seqs = _split_nights(lg_va, h_va, y_va, nl_va)
    te_seqs = _split_nights(lg_te, h_te, y_te, nl_te)

    eeg_cfg = train_eeg_ae350_decoders(tr_seqs, va_seqs, epochs=55, seed=seed)

    # Decode all test nights with exact pure-NumPy C mirror!
    hmm = eeg_cfg["hmm_fallback"]
    log_init = np.asarray(hmm["log_init"], dtype=np.float64)
    log_trans = np.asarray(hmm["log_trans"], dtype=np.float64)
    log_prior = np.asarray(hmm["log_prior"], dtype=np.float64)

    pred_raw_l, pred_hmm_l, pred_gru_l, pred_bi_l = [], [], [], []
    for lg_n, h_n, _ in te_seqs:
        pred_raw_l.append(np.argmax(lg_n, axis=1))
        pred_hmm_l.append(decode_eeg_hmm_causal(lg_n, log_init, log_trans, log_prior, temp=hmm["temp"], prior_w=hmm["prior_w"]))
        pred_gru_l.append(np.argmax(eeg_seq_gru_numpy(lg_n, h_n, eeg_cfg, bidirectional=False), axis=1))
        pred_bi_l.append(np.argmax(eeg_seq_gru_numpy(lg_n, h_n, eeg_cfg, bidirectional=True), axis=1))

    pred_raw = np.concatenate(pred_raw_l)
    pred_hmm = np.concatenate(pred_hmm_l)
    pred_gru = np.concatenate(pred_gru_l)
    pred_bi = np.concatenate(pred_bi_l)

    def _pack_eval(mask: np.ndarray) -> dict[str, object]:
        out = {}
        for tag, pr in [
            ("raw_epoch", pred_raw[mask]),
            ("hmm_causal0", pred_hmm[mask]),
            ("causal_gru_0lag", pred_gru[mask]),
            ("bigru_lag4", pred_bi[mask]),
        ]:
            m = compute_classification_metrics(y_te[mask], pr, n_classes=5, active_classes=5)
            out[tag] = {
                "n_samples": int(m["n_samples"]),
                "accuracy": round(float(m["accuracy"]), 4),
                "balanced_accuracy": round(float(m["balanced_accuracy"]), 4),
                "macro_f1": round(float(m["macro_f1"]), 4),
                "per_class_recall": [round(float(c["recall"]), 4) for c in m["per_class"]],
            }
        return out

    eval_out = {
        "combined_test": _pack_eval(np.ones(len(y_te), dtype=bool)),
        "hmc151_clinical_test_23pts": _pack_eval(coh_te == 0),
        "sleep_edf78_test_12subjs": _pack_eval(coh_te == 1),
    }
    print(
        f"[EEG AE350 HMC-151 Test] raw={eval_out['hmc151_clinical_test_23pts']['raw_epoch']['accuracy']:.4f}/"
        f"{eval_out['hmc151_clinical_test_23pts']['raw_epoch']['macro_f1']:.4f} | "
        f"GRU0={eval_out['hmc151_clinical_test_23pts']['causal_gru_0lag']['accuracy']:.4f}/"
        f"{eval_out['hmc151_clinical_test_23pts']['causal_gru_0lag']['macro_f1']:.4f} | "
        f"BiGRU4={eval_out['hmc151_clinical_test_23pts']['bigru_lag4']['accuracy']:.4f}/"
        f"{eval_out['hmc151_clinical_test_23pts']['bigru_lag4']['macro_f1']:.4f}",
        flush=True,
    )
    print(
        f"[EEG AE350 Sleep-EDF-78 Test] raw={eval_out['sleep_edf78_test_12subjs']['raw_epoch']['accuracy']:.4f}/"
        f"{eval_out['sleep_edf78_test_12subjs']['raw_epoch']['macro_f1']:.4f} | "
        f"GRU0={eval_out['sleep_edf78_test_12subjs']['causal_gru_0lag']['accuracy']:.4f}/"
        f"{eval_out['sleep_edf78_test_12subjs']['causal_gru_0lag']['macro_f1']:.4f} | "
        f"BiGRU4={eval_out['sleep_edf78_test_12subjs']['bigru_lag4']['accuracy']:.4f}/"
        f"{eval_out['sleep_edf78_test_12subjs']['bigru_lag4']['macro_f1']:.4f}",
        flush=True,
    )

    # 8-epoch unit test vector for AE350 C verification
    lg_u, h_u = te_seqs[0][0][:8], te_seqs[0][1][:8]
    out_gru_u = eeg_seq_gru_numpy(lg_u, h_u, eeg_cfg, bidirectional=False)
    out_bi_u = eeg_seq_gru_numpy(lg_u, h_u, eeg_cfg, bidirectional=True)
    unit_vec = {
        "n_epochs": 8,
        "logits_i8": [[int(v) for v in row] for row in lg_u],
        "fc1_u8": [[int(v) for v in row] for row in h_u],
        "expected_causal_gru_logits": [[round(float(v), 5) for v in row] for row in out_gru_u],
        "expected_bigru_lag4_logits": [[round(float(v), 5) for v in row] for row in out_bi_u],
    }
    return eeg_cfg, eval_out, unit_vec


def run_emg_cross_day_study(
    data_dir: Path,
    work_dir: Path,
    device: str,
    seed: int = 20260609,
) -> dict[str, object]:
    """Strict Day-1 (Session 1) train/val -> Day-2/3 held-out patient bit-exact INT8 benchmark + adaptation."""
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

    for sp in ("train", "val"):
        sess = np.load(data_dir / f"emg_{sp}_session.npy")
        m = sess == 1
        for sfx in ("x", "y", "pid", "spec", "teacher"):
            src = data_dir / f"emg_{sp}_{sfx}.npy"
            if src.exists():
                np.save(cd_data / f"emg_{sp}_{sfx}.npy", np.load(src)[m])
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
        dst = cd_data / f"emg_test_{sfx}.npy"
        if src.exists() and not dst.exists():
            os.symlink(src.resolve(), dst)

    print("\n=== Running EMG Strict Cross-Day (Train Day 1 Only -> Test Unseen Day 2/3) Bit-Exact INT8 ===", flush=True)
    if not (cd_wgt / "emg_weights.hex").exists():
        _run(
            [
                sys.executable, str(SOFTWARE / "training" / "train.py"),
                "--dataset", "real", "--data-dir", str(cd_data), "--checkpoint-dir", str(cd_ckpt),
                "--modalities", "emg", "--pretrain-epochs", "24", "--qat-epochs", "5",
                "--seed", str(seed), "--device", device,
            ]
        )
        _run(
            [
                sys.executable, str(SOFTWARE / "quantization" / "export_weights.py"),
                "--dataset", "real", "--data-dir", str(cd_data), "--checkpoint-dir", str(cd_ckpt),
                "--weights-dir", str(cd_wgt), "--modalities", "emg", "--no-update-rtl", "--no-pack",
            ]
        )
        _run(
            [
                sys.executable, str(SOFTWARE / "training" / "hardware_finetune.py"),
                "--dataset", "real", "--data-dir", str(cd_data), "--checkpoint-dir", str(cd_ckpt),
                "--weights-dir", str(cd_wgt), "--modalities", "emg", "--epochs", "10",
                "--seed", str(seed + 1000), "--device", device, "--no-update-rtl", "--no-pack",
            ]
        )

    params = decode_weight_image(read_hex_image(cd_wgt / "emg_weights.hex"), n_classes=NUM_CLASSES)
    te_x = np.load(data_dir / "emg_test_x.npy")
    te_s = np.load(data_dir / "emg_test_spec.npy")
    te_y = np.load(data_dir / "emg_test_y.npy").astype(np.int64)
    te_pid = np.load(data_dir / "emg_test_pid.npy")
    te_sess = np.load(data_dir / "emg_test_session.npy")
    te_trial = np.load(data_dir / "emg_test_trial.npy")
    res = _chunked_int8(te_s, params, te_x)
    preds = res["class"]
    lg = res["logits"]
    fc1 = res["fc1"]

    d23 = te_sess > 1
    out: dict[str, object] = {
        "protocol": "Trained & bit-exact INT8 quantized strictly on Day 1 (Session 1); evaluated on unseen subjects Day 2 & Day 3.",
        "seed": seed,
        "day1_same_day_zero_cal": round(float(np.mean(preds[te_sess == 1] == te_y[te_sess == 1])), 4),
        "days_2_3_zero_cal": round(float(np.mean(preds[d23] == te_y[d23])), 4),
        "days_2_3_adapt_1trial": eval_emg_adaptation_suite(lg[d23], fc1[d23], te_y[d23], te_pid[d23], te_sess[d23], te_trial[d23], 6, cal_trials=(1,)),
        "days_2_3_adapt_2trial": eval_emg_adaptation_suite(lg[d23], fc1[d23], te_y[d23], te_pid[d23], te_sess[d23], te_trial[d23], 6, cal_trials=(1, 2)),
    }
    print(
        f"[EMG Strict D1->D2/3 Bit-Exact INT8] 0-cal={out['days_2_3_zero_cal']:.4f} | "
        f"0-lbl={out['days_2_3_adapt_1trial']['unsup_center_acc']:.4f} | "
        f"1-trial={out['days_2_3_adapt_1trial']['dual_ridge_acc']:.4f} | "
        f"2-trial={out['days_2_3_adapt_2trial']['dual_ridge_acc']:.4f}",
        flush=True,
    )
    return out


def run_emg_epn612_external(
    epn_cache_dir: Path | None,
    work_dir: Path,
    device: str,
    seed: int = 20260609,
) -> dict[str, object]:
    """External cross-device EMG-EPN-612 (Zenodo 4421500, 100 unseen Myo armband test subjects = 15,000 trials)."""
    if epn_cache_dir is None or not (epn_cache_dir / "epn_train_x4.npy").exists():
        return {}

    ed = work_dir / "emg_epn612_external"
    edata = ed / "data"
    eckpt = ed / "checkpoints"
    ewgt = ed / "weights"
    edata.mkdir(parents=True, exist_ok=True)

    meta = {
        "dataset_source": "real_physionet",
        "modalities": {
            "emg": {
                "active_classes": 6,
                "in_channels": 4,
                "ch_pool_2d": True,
                "classes": ["noGesture", "fist", "waveIn", "waveOut", "open", "pinch"],
            }
        },
    }
    (edata / "dataset_metadata.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    for sp, pid_off in (("train", 0), ("val", 1000), ("test", 2000)):
        dst_x = edata / f"emg_{sp}_x.npy"
        if not dst_x.exists():
            x4 = np.load(epn_cache_dir / f"epn_{sp}_x4.npy")
            np.save(dst_x, x4.reshape(len(x4), 2048).astype(np.int16))
        dst_pid = edata / f"emg_{sp}_pid.npy"
        if not dst_pid.exists():
            np.save(dst_pid, np.load(epn_cache_dir / f"epn_{sp}_pid.npy").astype(np.int32) + pid_off)
        for sfx, src_sfx in (("y", "y"), ("spec", "sp")):
            src = epn_cache_dir / f"epn_{sp}_{src_sfx}.npy"
            dst = edata / f"emg_{sp}_{sfx}.npy"
            if src.exists() and not dst.exists():
                os.symlink(src.resolve(), dst)
        if (edata / f"emg_{sp}_spec.npy").exists() and not (edata / f"emg_{sp}_spec.meta.json").exists():
            x_sha = hashlib.sha256(dst_x.read_bytes()).hexdigest()
            (edata / f"emg_{sp}_spec.meta.json").write_text(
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

    print("\n=== Running External Cross-Device EMG-EPN-612 (100 Unseen Myo Subjects, Bit-Exact INT8) ===", flush=True)
    if not (ewgt / "emg_weights.hex").exists():
        _run(
            [
                sys.executable, str(SOFTWARE / "training" / "train.py"),
                "--dataset", "real", "--data-dir", str(edata), "--checkpoint-dir", str(eckpt),
                "--modalities", "emg", "--pretrain-epochs", "24", "--qat-epochs", "5",
                "--no-kd", "--seed", str(seed), "--device", device,
            ]
        )
        _run(
            [
                sys.executable, str(SOFTWARE / "quantization" / "export_weights.py"),
                "--dataset", "real", "--data-dir", str(edata), "--checkpoint-dir", str(eckpt),
                "--weights-dir", str(ewgt), "--modalities", "emg", "--no-update-rtl", "--no-pack",
            ]
        )
        _run(
            [
                sys.executable, str(SOFTWARE / "training" / "hardware_finetune.py"),
                "--dataset", "real", "--data-dir", str(edata), "--checkpoint-dir", str(eckpt),
                "--weights-dir", str(ewgt), "--modalities", "emg", "--epochs", "10",
                "--seed", str(seed + 1000), "--device", device, "--no-update-rtl", "--no-pack",
            ]
        )

    params = decode_weight_image(read_hex_image(ewgt / "emg_weights.hex"), n_classes=NUM_CLASSES)
    te_x = np.load(edata / "emg_test_x.npy")
    te_s = np.load(edata / "emg_test_spec.npy")
    te_y = np.load(epn_cache_dir / "epn_test_y.npy").astype(np.int64)
    te_pid = np.load(epn_cache_dir / "epn_test_pid.npy")
    te_trial = np.load(epn_cache_dir / "epn_test_trial.npy")
    te_sess = np.ones_like(te_trial)

    res = _chunked_int8(te_s, params, te_x)
    m0 = compute_classification_metrics(te_y, res["class"], n_classes=6, active_classes=6)
    out = {
        "source": "EMG-EPN-612 (Zenodo 4421500, CC BY 4.0, consumer 8-ch Myo Armband @ 200 Hz, 4 alternating pods packed 4x512)",
        "n_test_subjects": int(len(np.unique(te_pid))),
        "n_test_trials": int(len(te_y)),
        "bit_exact_int8_zero_cal_acc": round(float(m0["accuracy"]), 4),
        "bit_exact_int8_zero_cal_f1": round(float(m0["macro_f1"]), 4),
        "adapt_1trial": eval_emg_adaptation_suite(res["logits"], res["fc1"], te_y, te_pid, te_sess, te_trial, 6, cal_trials=(1,)),
        "adapt_2trial": eval_emg_adaptation_suite(res["logits"], res["fc1"], te_y, te_pid, te_sess, te_trial, 6, cal_trials=(1, 2)),
        "adapt_5trial": eval_emg_adaptation_suite(res["logits"], res["fc1"], te_y, te_pid, te_sess, te_trial, 6, cal_trials=(1, 2, 3, 4, 5)),
    }
    print(
        f"[EMG-EPN-612 External Bit-Exact INT8] 0-cal={out['bit_exact_int8_zero_cal_acc']:.4f} | "
        f"0-lbl={out['adapt_2trial']['unsup_center_acc']:.4f} | "
        f"2-trial={out['adapt_2trial']['dual_ridge_acc']:.4f} | "
        f"5-trial={out['adapt_5trial']['dual_ridge_acc']:.4f}",
        flush=True,
    )
    return out


def export_unbiased_parity_vectors(
    data_dir: Path,
    weights_dir: Path,
    out_npz: Path,
    *,
    per_modality: int = 30,
    seed: int = 20261226,
) -> dict[str, object]:
    """Sample 90 unbiased real test windows (30/modality) including bit-exact fc1[48] & tile_mode_flags for DV."""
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

        exp_fc1 = np.empty((k, 48), dtype=np.uint8)
        exp_logits = np.empty((k, NUM_CLASSES), dtype=np.int8)
        exp_classes = np.empty(k, dtype=np.uint8)
        exp_margins = np.empty(k, dtype=np.uint8)
        exp_sig_energy = np.empty(k, dtype=np.uint32)
        exp_clip_stat = np.empty(k, dtype=np.uint32)

        for i, idx in enumerate(indices):
            res = cnn_forward(spec[idx], params, raw_samples=x[idx])
            stats = stft_transform.signal_quality_stats(x[idx], spec[idx])
            margin = int(res["top1_top2_margin"])
            exp_fc1[i] = np.asarray(res["fc1"], dtype=np.uint8)
            exp_logits[i] = np.asarray(res["logits"], dtype=np.int8)
            exp_classes[i] = int(res["class"])
            exp_margins[i] = margin
            exp_sig_energy[i] = np.uint32(stats["reg_sig_energy"])
            exp_clip_stat[i] = np.uint32(((margin & 0xFF) << 12) | (stats["adc_rail_count"] & 0xFFF))

        payload[f"{modality}_indices"] = indices
        payload[f"{modality}_x"] = x[indices].astype(np.int16)
        payload[f"{modality}_spec"] = spec[indices].astype(np.uint8)
        payload[f"{modality}_y_true"] = y[indices].astype(np.uint8)
        payload[f"{modality}_expected_fc1"] = exp_fc1
        payload[f"{modality}_expected_logits"] = exp_logits
        payload[f"{modality}_expected_class"] = exp_classes
        payload[f"{modality}_expected_margin"] = exp_margins
        payload[f"{modality}_expected_sig_energy"] = exp_sig_energy
        payload[f"{modality}_expected_clip_stat"] = exp_clip_stat
        payload[f"{modality}_tile_mode_flags"] = np.uint32(params.tile_mode_flags)
        payload[f"{modality}_pid"] = pid[indices]

        acc = float(np.mean(exp_classes == y[indices]))
        summary["modalities"][modality] = {
            "count": int(k),
            "unique_subjects": int(len(set(pid[indices].tolist()))),
            "mode_in_ch": params.mode_in_ch,
            "ch_pool_2d": params.ch_pool_2d,
            "tile_mode_flags": f"0x{params.tile_mode_flags:08x}",
            "subset_accuracy": acc,
        }

    out_npz.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(out_npz, **payload)
    print(f"Wrote unbiased RTL parity vectors ({per_modality} x 3 = {per_modality * 3} windows w/ fc1[48]): {out_npz}")
    return summary


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--work-dir", type=Path, required=True, help="Scratch dir for per-seed trials & ae350_decoders.json.")
    parser.add_argument("--cinc-npz", type=Path, default=None, help="Path to cinc17_eval_250hz.npz")
    parser.add_argument("--epn612-cache", type=Path, default=None, help="Path to epn612_cache dir")
    parser.add_argument("--seeds", type=int, nargs="+", default=DEFAULT_SEEDS)
    parser.add_argument("--pretrain-epochs", type=int, default=24)
    parser.add_argument("--qat-epochs", type=int, default=5)
    parser.add_argument("--hw-epochs", type=int, default=10)
    parser.add_argument("--batch-size", type=int, default=384)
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
        missing_mods = [
            m for m in MODALITIES
            if not (wgt_dir / f"{m}_weights.hex").exists() or not (ckpt_dir / f"{m}_best_hardware.pt").exists()
        ]
        if missing_mods:
            # Preserve existing per-modality summaries when selectively retraining a subset of modalities
            old_tr = json.loads((ckpt_dir / "training_summary.json").read_text(encoding="utf-8")) if (ckpt_dir / "training_summary.json").exists() else {}
            old_ex = json.loads((wgt_dir / "export_summary.json").read_text(encoding="utf-8")) if (wgt_dir / "export_summary.json").exists() else {}
            old_hw = json.loads((ckpt_dir / "hardware_training_summary.json").read_text(encoding="utf-8")) if (ckpt_dir / "hardware_training_summary.json").exists() else {}

            _run(
                [
                    sys.executable, str(SOFTWARE / "training" / "train.py"),
                    "--dataset", "real", "--data-dir", str(data_dir), "--checkpoint-dir", str(ckpt_dir),
                    "--modalities", *missing_mods,
                    "--pretrain-epochs", str(args.pretrain_epochs), "--qat-epochs", str(args.qat_epochs),
                    "--batch-size", str(args.batch_size), "--seed", str(seed), "--device", args.device,
                ]
            )
            _run(
                [
                    sys.executable, str(SOFTWARE / "quantization" / "export_weights.py"),
                    "--dataset", "real", "--data-dir", str(data_dir), "--checkpoint-dir", str(ckpt_dir),
                    "--weights-dir", str(wgt_dir), "--modalities", *missing_mods, "--calibration-split", "val",
                    "--device", args.device, "--no-update-rtl", "--no-pack",
                ]
            )
            _run(
                [
                    sys.executable, str(SOFTWARE / "training" / "hardware_finetune.py"),
                    "--dataset", "real", "--data-dir", str(data_dir), "--checkpoint-dir", str(ckpt_dir),
                    "--weights-dir", str(wgt_dir), "--modalities", *missing_mods, "--epochs", str(args.hw_epochs),
                    "--batch-size", str(args.batch_size), "--seed", str(seed + 1000),
                    "--device", args.device, "--no-update-rtl", "--no-pack",
                ]
            )
            if len(missing_mods) < len(MODALITIES):
                new_tr = json.loads((ckpt_dir / "training_summary.json").read_text(encoding="utf-8"))
                old_tr.update(new_tr)
                (ckpt_dir / "training_summary.json").write_text(json.dumps(old_tr, indent=2) + "\n", encoding="utf-8")
                new_ex = json.loads((wgt_dir / "export_summary.json").read_text(encoding="utf-8"))
                old_ex.update(new_ex)
                (wgt_dir / "export_summary.json").write_text(json.dumps(old_ex, indent=2) + "\n", encoding="utf-8")
                new_hw = json.loads((ckpt_dir / "hardware_training_summary.json").read_text(encoding="utf-8"))
                old_hw.update(new_hw)
                (ckpt_dir / "hardware_training_summary.json").write_text(json.dumps(old_hw, indent=2) + "\n", encoding="utf-8")

        train_summary = json.loads((ckpt_dir / "training_summary.json").read_text(encoding="utf-8"))
        for mod in MODALITIES:
            class_names = ds_meta.get("modalities", {}).get(mod, {}).get("classes")
            w_hex = wgt_dir / f"{mod}_weights.hex"
            val_m, _, _, _, _, _ = _eval_int8_split(data_dir, w_hex, mod, "val", class_names)
            test_m, _, _, _, _, _ = _eval_int8_split(data_dir, w_hex, mod, "test", class_names)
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

    deployed_seeds: dict[str, int] = {}
    for mod in MODALITIES:
        best_run = max(
            seed_runs[mod],
            key=lambda r: (
                round(float(r["int8_val"]["macro_f1"]), 6),
                round(float(r["int8_val"]["balanced_accuracy"]), 6),
                round(float(r["int8_val"]["accuracy"]), 6),
            ),
        )
        deployed_seeds[mod] = int(best_run["seed"])

    # Train AE350 co-processors on the validation-selected deployed INT8 tiles!
    ecg_win_hex = args.work_dir / f"seed_{deployed_seeds['ecg']}" / "weights" / "ecg_weights.hex"
    eeg_win_hex = args.work_dir / f"seed_{deployed_seeds['eeg']}" / "weights" / "eeg_weights.hex"
    emg_win_hex = args.work_dir / f"seed_{deployed_seeds['emg']}" / "weights" / "emg_weights.hex"

    cinc_npz = args.cinc_npz if args.cinc_npz is not None else (args.work_dir / "cinc17_eval_250hz.npz")
    ecg_cfg, ecg_ae350_eval, ecg_unit_vecs = evaluate_ecg_ae350_and_cinc17(data_dir, ecg_win_hex, cinc_npz, deployed_seeds["ecg"])
    eeg_cfg, eeg_ae350_eval, eeg_unit_vec = evaluate_eeg_ae350_decoders(data_dir, eeg_win_hex, deployed_seeds["eeg"])

    # EMG AE350 online adaptation + unit test vector
    emg_params = decode_weight_image(read_hex_image(emg_win_hex), n_classes=NUM_CLASSES)
    emg_te_x = np.load(data_dir / "emg_test_x.npy")
    emg_te_s = np.load(data_dir / "emg_test_spec.npy")
    emg_te_y = np.load(data_dir / "emg_test_y.npy").astype(np.int64)
    emg_te_pid = np.load(data_dir / "emg_test_pid.npy")
    emg_te_sess = np.load(data_dir / "emg_test_session.npy")
    emg_te_trial = np.load(data_dir / "emg_test_trial.npy")
    emg_res = _chunked_int8(emg_te_s, emg_params, emg_te_x)
    emg_adapt_eval = {
        "adapt_1trial_same_sess": eval_emg_adaptation_suite(emg_res["logits"], emg_res["fc1"], emg_te_y, emg_te_pid, emg_te_sess, emg_te_trial, 6, cal_trials=(1,)),
        "adapt_2trial_same_sess": eval_emg_adaptation_suite(emg_res["logits"], emg_res["fc1"], emg_te_y, emg_te_pid, emg_te_sess, emg_te_trial, 6, cal_trials=(1, 2)),
        "adapt_1trial_day1_to_day23": eval_emg_adaptation_suite(emg_res["logits"], emg_res["fc1"], emg_te_y, emg_te_pid, emg_te_sess, emg_te_trial, 6, cal_trials=(1,), cross_day_cal_only_s1=True),
    }
    print(
        f"[EMG AE350 GRABMyo Bit-Exact INT8] 0-cal={emg_adapt_eval['adapt_1trial_same_sess']['zero_cal_acc']:.4f} | "
        f"0-lbl={emg_adapt_eval['adapt_1trial_same_sess']['unsup_center_acc']:.4f} | "
        f"1-trial={emg_adapt_eval['adapt_1trial_same_sess']['dual_ridge_acc']:.4f} | "
        f"2-trial={emg_adapt_eval['adapt_2trial_same_sess']['dual_ridge_acc']:.4f}",
        flush=True,
    )
    p0 = int(np.unique(emg_te_pid)[0])
    cal_m = (emg_te_pid == p0) & (emg_te_sess == 1) & (emg_te_trial == 1)
    ev_m = (emg_te_pid == p0) & (emg_te_sess == 1) & (emg_te_trial == 2)
    cal_idx = np.flatnonzero(cal_m)[:12]
    ev_idx = np.flatnonzero(ev_m)[:6]
    u_st = fit_emg_online_user(emg_res["logits"][cal_idx], emg_res["fc1"][cal_idx], emg_te_y[cal_idx], 6)
    u_proto, u_ridge = predict_emg_online_user(emg_res["logits"][ev_idx], emg_res["fc1"][ev_idx], u_st)
    emg_unit_vec = {
        "cal_logits_i8": [[int(v) for v in r] for r in emg_res["logits"][cal_idx]],
        "cal_fc1_u8": [[int(v) for v in r] for r in emg_res["fc1"][cal_idx]],
        "cal_y": [int(v) for v in emg_te_y[cal_idx]],
        "eval_logits_i8": [[int(v) for v in r] for r in emg_res["logits"][ev_idx]],
        "eval_fc1_u8": [[int(v) for v in r] for r in emg_res["fc1"][ev_idx]],
        "expected_proto_scores": [[round(float(v), 5) for v in r] for r in u_proto],
        "expected_ridge_scores": [[round(float(v), 5) for v in r] for r in u_ridge],
    }

    decoders_path = export_ae350_decoders_json(
        args.work_dir / "ae350_decoders.json",
        ecg_cfg,
        eeg_cfg,
        build_emg_ae350_config(),
        unit_test_vectors={"ecg": ecg_unit_vecs, "eeg": eeg_unit_vec, "emg": emg_unit_vec},
    )
    print(f"Wrote AE350 co-processor parameters & unit vectors: {decoders_path}", flush=True)

    emg_cross_day = run_emg_cross_day_study(data_dir, args.work_dir, args.device, args.seeds[0]) if args.cross_day else {}
    emg_epn612 = run_emg_epn612_external(args.epn612_cache, args.work_dir, args.device, args.seeds[0])

    report_modalities: dict[str, object] = {}
    for mod in MODALITIES:
        runs = seed_runs[mod]
        best_run = next(r for r in runs if int(r["seed"]) == deployed_seeds[mod])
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
        if mod == "ecg":
            mod_report["ae350_rhythm_fusion_and_cinc2017"] = ecg_ae350_eval
        elif mod == "eeg":
            mod_report["ae350_sequence_decoders"] = eeg_ae350_eval
        elif mod == "emg":
            mod_report["ae350_online_adaptation"] = emg_adapt_eval
            if emg_cross_day:
                mod_report["cross_day_generalization"] = emg_cross_day
            if emg_epn612:
                mod_report["external_cross_device_epn612"] = emg_epn612
        report_modalities[mod] = mod_report

    if args.deploy:
        print("\n=== Atomically deploying validation-selected BioTF-MinGRU 26,624 B INT8 weights (BMEDWGT1 v5) ===", flush=True)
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
                sys.executable, str(SOFTWARE / "quantization" / "pack_weight_image.py"),
                "--project-root", str(ROOT),
                "--out", "ml/weights/biomed_weights.bin",
                "--manifest", "ml/weights/biomed_weights_manifest.json",
            ]
        )
        _run(
            [
                sys.executable, str(SOFTWARE / "quantization" / "pack_weight_image.py"),
                "--project-root", str(ROOT), "--check",
            ]
        )
        _run(
            [
                sys.executable, str(SOFTWARE / "datasets" / "extract_sample.py"),
                "--dataset", "real", "--data-dir", str(data_dir),
                "--weights-dir", str(SOFTWARE / "weights"), "--out-dir", str(ROOT / "rtl" / "roms"),
            ]
        )
        _run(
            [
                sys.executable, str(SOFTWARE / "training" / "inference.py"),
                "--dataset", "real", "--data-dir", str(data_dir),
                "--weights-dir", str(SOFTWARE / "weights"), "--report-dir", str(SOFTWARE / "reports"),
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
        "model_architecture": "BioTF-MinGRU (locked 26,624 B INT8 tile, BMEDWGT1 v5, 80 KB Boot ROM, 1-ch/4-ch stem + AE350 co-processors)",
        "dataset_source": "real_physionet",
        "patient_disjoint_verified": True,
        "scope_disclaimer": (
            "Real open-access PhysioNet & Zenodo patient-disjoint clinical/wearable benchmarks evaluated strictly "
            "on unseen subjects using bit-exact FPGA STFT (stft64-aclog) + INT8 BioTF-MinGRU arithmetic + "
            "C-portable AE350 post-processors. Research/prototype benchmark; not a cleared clinical medical device."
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
