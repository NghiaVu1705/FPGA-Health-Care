"""AE350 RV32IMAC Co-Processing Decoders (Python reference + trainer + JSON exporter).

Implements the exact C-portable post-processors running on the hardened 800 MHz
RISC-V AE350 CPU alongside the 50 MHz BioTF-MinGRU FPGA accelerator:
  1. ECG: Pan-Tompkins R-peak + 12-feature RR/HRV/SQI extractor + residual MLP
          (17->24->5, 528 MACs) + 2-window (16.38 s) context fusion + val AFib bias.
  2. EEG: Causal Running-RMS Gain Normalization (40-epoch causal median) +
          Causal 0-lag GRU (H=48, 17,045 params) & Fixed-Lag L=4 BiGRU (31,397 params)
          + 5x5 Causal HMM fallback over (fc1[48] + logits[5]).
  3. EMG: Online per-user calibration over fc1[48] + logits[6]:
          0-label running centering, 1-trial cosine-prototype, 1/2/5-trial dual-ridge.
"""

from __future__ import annotations

import copy
import json
import random
from pathlib import Path

import numpy as np

from common.dataset_utils import compute_classification_metrics

# ── 1. ECG C-Portable Pan-Tompkins + 12-Feature RR / HRV / SQI Extractor ─────
ECG_PT_CONFIG = {
    "win_hp": 37,
    "win_mwi": 30,
    "refrac": 55,
    "thr_p95": 0.28,
    "thr_med": 0.50,
    "refine_mwi_half": 15,
    "refine_r_half": 12,
}


def pan_tompkins_features(sig_i16: np.ndarray, fs: float = 250.0) -> np.ndarray:
    """C-portable Pan-Tompkins R-peak + 12-feature RR/HRV/SQI extractor on 2048-sample 250 Hz ECG.

    Returns float32[12]:
      0: hr_bpm (clipped [25, 240])
      1: rr_mean_ms
      2: rr_std_ms
      3: rmssd_ms
      4: pnn50
      5: cv_rr (rr_std / rr_mean)
      6: rmssd_ratio (rmssd / rr_mean)
      7: rr_iqr_ratio ((p75 - p25) / med_rr)
      8: rr_min_ms
      9: rr_max_ms
      10: n_beats
      11: sqi_peak_snr (p95(mwi) / (med(mwi) + 1e-3), clipped <= 500)
    """
    x = np.asarray(sig_i16, dtype=np.float64).reshape(-1)
    n = len(x)
    win_hp = max(5, int(round(0.15 * fs)))
    pad_l = win_hp // 2
    pad_r = win_hp - 1 - pad_l
    xp = np.pad(x, (pad_l, pad_r), mode="edge")
    cs = np.cumsum(np.insert(xp, 0, 0.0))
    hp = x - (cs[win_hp:] - cs[:-win_hp]) / win_hp

    d = np.zeros(n, dtype=np.float64)
    d[2:-2] = (2.0 * hp[4:] + hp[3:-1] - hp[1:-3] - 2.0 * hp[:-4]) * 0.125
    sq = d * d

    win_mwi = max(5, int(round(0.12 * fs)))
    pl2 = win_mwi // 2
    pr2 = win_mwi - 1 - pl2
    sqp = np.pad(sq, (pl2, pr2), mode="edge")
    cs2 = np.cumsum(np.insert(sqp, 0, 0.0))
    mwi = (cs2[win_mwi:] - cs2[:-win_mwi]) / win_mwi

    refrac = int(round(0.22 * fs))
    ref_mwi = int(0.06 * fs)
    ref_r = int(0.05 * fs)
    p95 = float(np.percentile(mwi, 95))
    med = float(np.median(mwi))
    thr = max(1e-3, 0.28 * p95 + 0.50 * med)

    peaks: list[int] = []
    i = 2
    while i < n - 2:
        if mwi[i] > thr and mwi[i] >= mwi[i - 1] and mwi[i] >= mwi[i + 1]:
            w0 = max(0, i - ref_mwi)
            w1 = min(n, i + ref_mwi + 1)
            local_mwi = w0 + int(np.argmax(mwi[w0:w1]))
            r0 = max(0, local_mwi - ref_r)
            r1 = min(n, local_mwi + ref_r + 1)
            r_idx = r0 + int(np.argmax(np.abs(hp[r0:r1])))
            if not peaks or (r_idx - peaks[-1]) >= refrac:
                peaks.append(r_idx)
                i = local_mwi + refrac
                continue
        i += 1

    # Search-back pass for missed beats (> 1.66 * median RR)
    if len(peaks) >= 3:
        rr_tmp = np.diff(peaks)
        med_rr_s = float(np.median(rr_tmp))
        new_peaks = [peaks[0]]
        for k in range(1, len(peaks)):
            gap = peaks[k] - new_peaks[-1]
            if gap > 1.66 * med_rr_s and gap > 2 * refrac:
                s0 = new_peaks[-1] + refrac
                s1 = peaks[k] - refrac
                if s1 > s0:
                    sub = mwi[s0:s1]
                    idx_max = int(np.argmax(sub))
                    if sub[idx_max] > 0.5 * thr:
                        r_cand = s0 + idx_max
                        r0 = max(0, r_cand - ref_r)
                        r1 = min(n, r_cand + ref_r + 1)
                        new_peaks.append(r0 + int(np.argmax(np.abs(hp[r0:r1]))))
            new_peaks.append(peaks[k])
        peaks = sorted(set(new_peaks))

    sqi = min(p95 / (med + 1e-3), 500.0)
    n_beats = len(peaks)
    if n_beats < 3:
        return np.array(
            [70.0, 857.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 857.0, 857.0, float(n_beats), sqi],
            dtype=np.float32,
        )

    rr_ms = np.diff(peaks).astype(np.float64) * (1000.0 / fs)
    rr_mean = float(np.mean(rr_ms))
    rr_med = float(np.median(rr_ms))
    rr_std = float(np.std(rr_ms))
    drr = np.abs(np.diff(rr_ms)) if len(rr_ms) >= 2 else np.array([0.0])
    rmssd = float(np.sqrt(np.mean(drr * drr)))
    pnn50 = float(np.mean(drr > 50.0))
    cv_rr = rr_std / max(rr_mean, 1.0)
    rmssd_ratio = rmssd / max(rr_mean, 1.0)
    q25, q75 = np.percentile(rr_ms, [25, 75])
    iqr_ratio = float((q75 - q25) / max(rr_med, 1.0))
    hr_bpm = float(np.clip(60000.0 / max(rr_med, 200.0), 25.0, 240.0))

    return np.array(
        [
            hr_bpm,
            rr_mean,
            rr_std,
            rmssd,
            pnn50,
            cv_rr,
            rmssd_ratio,
            iqr_ratio,
            float(np.min(rr_ms)),
            float(np.max(rr_ms)),
            float(n_beats),
            sqi,
        ],
        dtype=np.float32,
    )


def pan_tompkins_batch(raw_batch: np.ndarray, fs: float = 250.0) -> np.ndarray:
    out = np.empty((len(raw_batch), 12), dtype=np.float32)
    for i in range(len(raw_batch)):
        out[i] = pan_tompkins_features(raw_batch[i], fs=fs)
    return out


# ── 2. EEG Causal Night Running-RMS Gain Normalization ───────────────────────
def causal_night_rms_normalize(
    x_arr: np.ndarray,
    night_lens: np.ndarray,
    *,
    window_epochs: int = 40,
    target_rms: float = 180.0,
    min_ref_rms: float = 20.0,
    scale_min: float = 0.35,
    scale_max: float = 2.50,
) -> np.ndarray:
    """Purely causal per-night running-median RMS gain normalization (exact match to AE350 C)."""
    out = np.empty_like(x_arr)
    cur = 0
    for L in night_lens:
        L = int(L)
        seg = x_arr[cur : cur + L].astype(np.float64)
        ep_rms = np.sqrt(np.mean(seg * seg, axis=1))
        for t in range(L):
            w0 = max(0, t - (window_epochs - 1))
            ref_rms = float(np.median(ep_rms[w0 : t + 1]))
            scale = float(np.clip(target_rms / max(ref_rms, min_ref_rms), scale_min, scale_max))
            out[cur + t] = np.clip(np.rint(seg[t] * scale), -2048, 2047).astype(np.int16)
        cur += L
    return out


# ── 3. Pure-NumPy Inference Mirrors (exact match to C firmware & unit vectors) ─
def ecg_fusion_mlp_numpy(
    logits_5: np.ndarray,
    rr_12: np.ndarray,
    cfg: dict,
    *,
    apply_afib_bias: bool = True,
) -> np.ndarray:
    """Exact NumPy forward pass of AE350 ECG Rhythm Fusion MLP."""
    lg = np.asarray(logits_5, dtype=np.float32)
    rr = np.asarray(rr_12, dtype=np.float32)
    single = lg.ndim == 1
    if single:
        lg = lg[None, :]
        rr = rr[None, :]
    mu = np.asarray(cfg["rr_norm"]["mean"], dtype=np.float32)[None, :]
    sd = np.asarray(cfg["rr_norm"]["std"], dtype=np.float32)[None, :]
    clip_v = float(cfg["rr_norm"]["clip"])
    rr_n = np.clip((rr - mu) / sd, -clip_v, clip_v)
    lg_n = lg / float(cfg["logit_std"])
    x = np.concatenate([lg_n, rr_n], axis=1)
    mlp = cfg["fusion_mlp"]
    w1 = np.asarray(mlp["w1"], dtype=np.float32)
    b1 = np.asarray(mlp["b1"], dtype=np.float32)
    w2 = np.asarray(mlp["w2"], dtype=np.float32)
    b2 = np.asarray(mlp["b2"], dtype=np.float32)
    h = np.maximum(0.0, x @ w1.T + b1[None, :])
    out = lg_n + (h @ w2.T + b2[None, :])
    if apply_afib_bias:
        out = out.copy()
        out[:, 1] += float(cfg.get("afib_bias", 0.0))
    return out[0] if single else out


def _sigmoid(x: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(x, -30.0, 30.0)))


def _gru_scan_numpy(
    x_seq: np.ndarray,
    w_ih: np.ndarray,
    b_ih: np.ndarray,
    w_hh: np.ndarray,
    b_hh: np.ndarray,
    *,
    reverse: bool = False,
) -> np.ndarray:
    """Exact PyTorch nn.GRU single-layer forward scan in pure NumPy (gate order r, z, n)."""
    T, H = x_seq.shape[0], w_hh.shape[1]
    h = np.zeros(H, dtype=np.float32)
    outs = np.empty((T, H), dtype=np.float32)
    indices = range(T - 1, -1, -1) if reverse else range(T)
    for t in indices:
        gi = w_ih @ x_seq[t] + b_ih
        gh = w_hh @ h + b_hh
        r = _sigmoid(gi[:H] + gh[:H])
        z = _sigmoid(gi[H : 2 * H] + gh[H : 2 * H])
        n = np.tanh(gi[2 * H :] + r * gh[2 * H :])
        h = (1.0 - z) * n + z * h
        outs[t] = h
    return outs


def eeg_seq_gru_numpy(
    logits_seq: np.ndarray,
    fc1_seq: np.ndarray,
    eeg_cfg: dict,
    *,
    bidirectional: bool = False,
) -> np.ndarray:
    """Exact NumPy forward pass of AE350 EEG Causal GRU or Fixed-Lag BiGRU."""
    lg = np.asarray(logits_seq, dtype=np.float32)
    h_in = np.asarray(fc1_seq, dtype=np.float32)
    in_norm = eeg_cfg["input_norm"]
    lg_n = lg / float(in_norm["logit_std"])
    h_mu = np.asarray(in_norm["fc1_mean"], dtype=np.float32)[None, :]
    h_sd = np.asarray(in_norm["fc1_std"], dtype=np.float32)[None, :]
    h_n = np.clip((h_in - h_mu) / h_sd, -float(in_norm["fc1_clip"]), float(in_norm["fc1_clip"]))
    x = np.concatenate([lg_n, h_n], axis=1)

    gcfg = eeg_cfg["bigru_lag4"] if bidirectional else eeg_cfg["causal_gru"]
    pw = np.asarray(gcfg["proj_w"], dtype=np.float32)
    pb = np.asarray(gcfg["proj_b"], dtype=np.float32)
    ln_w = np.asarray(gcfg["ln_w"], dtype=np.float32)
    ln_b = np.asarray(gcfg["ln_b"], dtype=np.float32)
    eps = float(gcfg.get("ln_eps", 1e-5))

    p = x @ pw.T + pb[None, :]
    mean = p.mean(axis=1, keepdims=True)
    var = np.mean((p - mean) ** 2, axis=1, keepdims=True)
    p = np.maximum(0.0, ((p - mean) / np.sqrt(var + eps)) * ln_w[None, :] + ln_b[None, :])

    hw = np.asarray(gcfg["head_w"], dtype=np.float32)
    hb = np.asarray(gcfg["head_b"], dtype=np.float32)

    if not bidirectional:
        o = _gru_scan_numpy(
            p,
            np.asarray(gcfg["gru_weight_ih"], dtype=np.float32),
            np.asarray(gcfg["gru_bias_ih"], dtype=np.float32),
            np.asarray(gcfg["gru_weight_hh"], dtype=np.float32),
            np.asarray(gcfg["gru_bias_hh"], dtype=np.float32),
            reverse=False,
        )
        return lg_n + o @ hw.T + hb[None, :]

    # Streaming fixed-lag L=4 BiGRU over sliding 24-epoch window ending at t+L
    lag = int(gcfg["fixed_lag"])
    win = int(gcfg["window_epochs"])
    fw_ih = np.asarray(gcfg["fwd_weight_ih"], dtype=np.float32)
    fb_ih = np.asarray(gcfg["fwd_bias_ih"], dtype=np.float32)
    fw_hh = np.asarray(gcfg["fwd_weight_hh"], dtype=np.float32)
    fb_hh = np.asarray(gcfg["fwd_bias_hh"], dtype=np.float32)
    bw_ih = np.asarray(gcfg["bwd_weight_ih"], dtype=np.float32)
    bb_ih = np.asarray(gcfg["bwd_bias_ih"], dtype=np.float32)
    bw_hh = np.asarray(gcfg["bwd_weight_hh"], dtype=np.float32)
    bb_hh = np.asarray(gcfg["bwd_bias_hh"], dtype=np.float32)

    T = len(lg)
    out = np.empty((T, 5), dtype=np.float32)
    for t in range(T):
        end = min(T, t + lag + 1)
        start = max(0, end - win)
        seg = p[start:end]
        of = _gru_scan_numpy(seg, fw_ih, fb_ih, fw_hh, fb_hh, reverse=False)
        ob = _gru_scan_numpy(seg, bw_ih, bb_ih, bw_hh, bb_hh, reverse=True)
        pos = t - start
        feat = np.concatenate([of[pos], ob[pos]], axis=0)
        out[t] = lg_n[t] + hw @ feat + hb
    return out


def quantize_matrix_int8_per_row(mat: np.ndarray) -> dict[str, list]:
    """Row-wise symmetric INT8 quantization for compact AE350 C .rodata tables."""
    arr = np.asarray(mat, dtype=np.float32)
    max_abs = np.max(np.abs(arr), axis=1, keepdims=True)
    scales = np.where(max_abs > 1e-12, max_abs / 127.0, 1.0 / 127.0).astype(np.float32)
    q = np.clip(np.rint(arr / scales), -127, 127).astype(np.int8)
    return {
        "shape": list(arr.shape),
        "scales": [round(float(s), 8) for s in scales.reshape(-1)],
        "q_int8": q.tolist(),
    }


# ── 4. EMG AE350 Online Fast User Adaptation (Pure NumPy / Exact C Match) ────
def fit_emg_online_user(
    lg_cal: np.ndarray,
    h_cal: np.ndarray,
    y_cal: np.ndarray,
    n_cls: int = 6,
    *,
    cos_weight: float = 2.5,
    logit_scale: float = 0.3,
    lam: float = 0.5,
) -> dict[str, np.ndarray | float]:
    """Fit per-user 1/2/k-trial cosine prototype + dual-ridge Cholesky head on AE350."""
    lg_cal = np.asarray(lg_cal, dtype=np.float64)
    h_cal = np.asarray(h_cal, dtype=np.float64)
    y_cal = np.asarray(y_cal, dtype=np.int64)

    lg_mu = np.mean(lg_cal, axis=0)
    lg_sd = float(np.std(lg_cal)) + 1e-6
    mu_all = np.mean(h_cal, axis=0)

    protos = np.zeros((n_cls, h_cal.shape[1]), dtype=np.float64)
    for c in range(n_cls):
        mc = y_cal == c
        if np.any(mc):
            v = np.mean(h_cal[mc], axis=0) - mu_all
            protos[c] = v / (np.linalg.norm(v) + 1e-6)

    h_cal_n = h_cal / (np.linalg.norm(h_cal, axis=1, keepdims=True) + 1e-6)
    z_cal = np.concatenate([h_cal_n, (lg_cal / lg_sd) * logit_scale], axis=1)  # (N_cal, 54)
    Y_oh = np.eye(n_cls, dtype=np.float64)[y_cal]
    K = z_cal @ z_cal.T + lam * np.eye(len(y_cal), dtype=np.float64)
    alpha = np.linalg.solve(K, Y_oh)
    W_ridge = z_cal.T @ alpha  # (54, n_cls) — collapsed primal weight matrix for O(54*6) infer!
    return {
        "lg_mu": lg_mu,
        "lg_sd": lg_sd,
        "mu_all": mu_all,
        "protos": protos,
        "W_ridge": W_ridge,
        "cos_weight": cos_weight,
        "logit_scale": logit_scale,
    }


def predict_emg_online_user(
    lg_ev: np.ndarray,
    h_ev: np.ndarray,
    user_state: dict[str, np.ndarray | float],
    *,
    base_logit_weight: float = 0.4,
    ridge_weight: float = 3.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Return (proto_scores, dual_ridge_scores) matching AE350 C equations."""
    lg_ev = np.asarray(lg_ev, dtype=np.float64)
    h_ev = np.asarray(h_ev, dtype=np.float64)
    lg_mu = np.asarray(user_state["lg_mu"], dtype=np.float64)
    lg_sd = float(user_state["lg_sd"])
    mu_all = np.asarray(user_state["mu_all"], dtype=np.float64)
    protos = np.asarray(user_state["protos"], dtype=np.float64)
    W_ridge = np.asarray(user_state["W_ridge"], dtype=np.float64)

    lg_z = (lg_ev - lg_mu[None, :]) / lg_sd
    h_c = h_ev - mu_all[None, :]
    h_cn = h_c / (np.linalg.norm(h_c, axis=1, keepdims=True) + 1e-6)
    proto_scores = lg_z + float(user_state["cos_weight"]) * (h_cn @ protos.T)

    h_n = h_ev / (np.linalg.norm(h_ev, axis=1, keepdims=True) + 1e-6)
    z_ev = np.concatenate([h_n, (lg_ev / lg_sd) * float(user_state["logit_scale"])], axis=1)
    ridge_scores = base_logit_weight * lg_z + ridge_weight * (z_ev @ W_ridge)
    return proto_scores.astype(np.float32), ridge_scores.astype(np.float32)


def eval_emg_adaptation_suite(
    logits: np.ndarray,
    fc1: np.ndarray,
    y: np.ndarray,
    pid: np.ndarray,
    sess: np.ndarray,
    trial: np.ndarray,
    n_cls: int = 6,
    *,
    cal_trials: tuple[int, ...] = (1,),
    cross_day_cal_only_s1: bool = False,
) -> dict[str, float]:
    """Evaluate 0-cal, 0-label centering, proto-cos, and dual-ridge strictly without leakage."""
    y_eval_all: list[np.ndarray] = []
    pred_zero, pred_unsup, pred_proto, pred_ridge = [], [], [], []

    for p in np.unique(pid):
        if cross_day_cal_only_s1:
            cal_m = (pid == p) & (sess == 1) & np.isin(trial, cal_trials)
            ev_m = (pid == p) & np.isin(sess, [2, 3])
            groups = [(cal_m, ev_m)]
        else:
            groups = []
            for s in np.unique(sess[pid == p]):
                cal_m = (pid == p) & (sess == s) & np.isin(trial, cal_trials)
                ev_m = (pid == p) & (sess == s) & (~np.isin(trial, cal_trials))
                groups.append((cal_m, ev_m))

        for cal_m, ev_m in groups:
            if not np.any(cal_m) or not np.any(ev_m):
                continue
            lg_cal, h_cal, y_cal = logits[cal_m].astype(np.float64), fc1[cal_m].astype(np.float64), y[cal_m]
            lg_ev, h_ev, y_ev = logits[ev_m].astype(np.float64), fc1[ev_m].astype(np.float64), y[ev_m]

            y_eval_all.append(y_ev)
            pred_zero.append(np.argmax(lg_ev, axis=1))
            pred_unsup.append(np.argmax(lg_ev - np.mean(lg_ev, axis=0, keepdims=True), axis=1))

            state = fit_emg_online_user(lg_cal, h_cal, y_cal, n_cls=n_cls)
            p_sc, r_sc = predict_emg_online_user(lg_ev, h_ev, state)
            pred_proto.append(np.argmax(p_sc, axis=1))
            pred_ridge.append(np.argmax(r_sc, axis=1))

    y_cat = np.concatenate(y_eval_all)
    res: dict[str, float] = {}
    for name, plist in [
        ("zero_cal", pred_zero),
        ("unsup_center", pred_unsup),
        ("proto_cos", pred_proto),
        ("dual_ridge", pred_ridge),
    ]:
        m = compute_classification_metrics(y_cat, np.concatenate(plist), n_classes=n_cls, active_classes=n_cls)
        res[f"{name}_acc"] = round(float(m["accuracy"]), 4)
        res[f"{name}_f1"] = round(float(m["macro_f1"]), 4)
        res[f"{name}_min_rec"] = round(float(m["min_recall"]), 4)
    return res


# ── 5. PyTorch Trainers for ECG Fusion MLP & EEG Sequence GRU / BiGRU / HMM ──
def _compute_cw_torch(y: np.ndarray, n_cls: int, power: float):
    import torch

    counts = np.bincount(y.astype(np.int64), minlength=n_cls)[:n_cls]
    w = np.ones(n_cls, dtype=np.float64)
    nz = counts > 0
    inv = np.power(float(counts.max()) / counts[nz].astype(np.float64), power)
    w[nz] = inv / float(np.mean(inv))
    return torch.from_numpy(w.astype(np.float32))


def train_ecg_ae350_fusion(
    lg_tr: np.ndarray,
    rr_tr: np.ndarray,
    y_tr: np.ndarray,
    lg_va: np.ndarray,
    rr_va: np.ndarray,
    y_va: np.ndarray,
    *,
    n_cls: int = 5,
    target_afib_sens: float = 0.925,
    seed: int = 20260609,
) -> dict:
    """Train AE350 ECG Rhythm Fusion MLP (17->24->5) + val-calibrated AFib bias."""
    import torch
    import torch.nn as nn
    import torch.nn.functional as F

    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)

    rr_mu = rr_tr.mean(axis=0).astype(np.float32)
    rr_sd = (rr_tr.std(axis=0) + 1e-5).astype(np.float32)
    rr_tr_n = np.clip((rr_tr - rr_mu[None, :]) / rr_sd[None, :], -6.0, 6.0).astype(np.float32)
    rr_va_n = np.clip((rr_va - rr_mu[None, :]) / rr_sd[None, :], -6.0, 6.0).astype(np.float32)

    lg_sd = float(np.std(lg_tr)) + 1e-5
    lg_tr_n = (lg_tr / lg_sd).astype(np.float32)
    lg_va_n = (lg_va / lg_sd).astype(np.float32)

    net = nn.Sequential(nn.Linear(n_cls + 12, 24), nn.ReLU(), nn.Linear(24, n_cls))
    cw = _compute_cw_torch(y_tr, n_cls, power=0.35)
    opt = torch.optim.AdamW(net.parameters(), lr=3e-3, weight_decay=2e-2)

    t_lg, t_rr, t_y = torch.from_numpy(lg_tr_n), torch.from_numpy(rr_tr_n), torch.from_numpy(y_tr.astype(np.int64))
    v_lg, v_rr = torch.from_numpy(lg_va_n), torch.from_numpy(rr_va_n)

    best_f1 = -1.0
    best_st = copy.deepcopy(net.state_dict())
    for _ in range(45):
        net.train()
        perm = torch.randperm(len(y_tr))
        for i in range(0, len(y_tr), 256):
            idx = perm[i : i + 256]
            opt.zero_grad()
            lg_in = t_lg[idx] + torch.randn_like(t_lg[idx]) * 0.25
            out = lg_in + net(torch.cat([lg_in, t_rr[idx]], dim=1))
            loss = F.cross_entropy(out, t_y[idx], weight=cw)
            loss.backward()
            opt.step()
        net.eval()
        with torch.no_grad():
            vp = (v_lg + net(torch.cat([v_lg, v_rr], dim=1))).argmax(1).numpy()
        vf1 = float(compute_classification_metrics(y_va, vp, n_classes=n_cls, active_classes=n_cls)["macro_f1"])
        if vf1 > best_f1:
            best_f1 = vf1
            best_st = copy.deepcopy(net.state_dict())

    net.load_state_dict(best_st)
    net.eval()

    cfg = {
        "fs_hz": 250,
        "window_samples": 2048,
        "gain_counts_per_mv": 500.0,
        "n_classes": n_cls,
        "classes": ["SR", "AFIB_AFL", "SBRAD", "STACH_SVT", "ECTOPIC_ARR"][:n_cls],
        "pan_tompkins": dict(ECG_PT_CONFIG),
        "rr_norm": {
            "mean": [round(float(v), 6) for v in rr_mu],
            "std": [round(float(v), 6) for v in rr_sd],
            "clip": 6.0,
        },
        "logit_std": round(float(lg_sd), 6),
        "fusion_mlp": {
            "in_dim": n_cls + 12,
            "hidden_dim": 24,
            "out_dim": n_cls,
            "w1": [[round(float(v), 6) for v in row] for row in net[0].weight.detach().numpy()],
            "b1": [round(float(v), 6) for v in net[0].bias.detach().numpy()],
            "w2": [[round(float(v), 6) for v in row] for row in net[2].weight.detach().numpy()],
            "b2": [round(float(v), 6) for v in net[2].bias.detach().numpy()],
        },
        "afib_bias": 0.0,
        "context_windows": 2,
        "sqi_ood": {
            "sqi_min": round(float(np.percentile(rr_va[:, 11], 2.0)), 3),
            "min_beats": 3,
            "max_beats": 32,
        },
        "clinical_rules": {
            "afib_class": 1,
            "brady_crit_hr": 40.0,
            "tachy_crit_hr": 150.0,
            "pause_crit_ms": 2500.0,
        },
    }

    # Calibrate smallest additive AFib logit bias achieving >= target_afib_sens on val
    va_fused = ecg_fusion_mlp_numpy(lg_va, rr_va, cfg, apply_afib_bias=False)
    afib_bias = 0.0
    m_af = y_va == 1
    if np.any(m_af):
        for b in np.linspace(0.0, 3.0, 61):
            tmp = va_fused.copy()
            tmp[:, 1] += float(b)
            sens = float(np.mean(np.argmax(tmp, axis=1)[m_af] == 1))
            if sens >= target_afib_sens:
                afib_bias = round(float(b), 4)
                break
    cfg["afib_bias"] = afib_bias
    cfg["val_macro_f1"] = round(float(best_f1), 4)
    return cfg


def fit_eeg_hmm(tr_seqs: list[tuple[np.ndarray, np.ndarray, np.ndarray]], va_seqs: list[tuple[np.ndarray, np.ndarray, np.ndarray]]) -> dict:
    """Fit 5x5 HMM transition/initial probabilities on training nights and tune temp on val."""
    init_cnt = np.ones(5, dtype=np.float64)
    trans_cnt = np.ones((5, 5), dtype=np.float64)
    prior_cnt = np.ones(5, dtype=np.float64)
    for _, _, y in tr_seqs:
        if len(y) == 0:
            continue
        init_cnt[int(y[0])] += 1.0
        for t in range(len(y)):
            prior_cnt[int(y[t])] += 1.0
            if t > 0:
                trans_cnt[int(y[t - 1]), int(y[t])] += 1.0
    log_init = np.log(init_cnt / init_cnt.sum())
    log_trans = np.log(trans_cnt / trans_cnt.sum(axis=1, keepdims=True))
    log_prior = np.log(prior_cnt / prior_cnt.sum())

    best_f1 = -1.0
    best_cfg = (0.7, 0.5)
    for temp in (0.5, 0.7, 1.0, 1.5, 2.0):
        for pw in (0.0, 0.3, 0.5):
            preds, ys = [], []
            for lg, _, y in va_seqs:
                p = decode_eeg_hmm_causal(lg, log_init, log_trans, log_prior, temp=temp, prior_w=pw)
                preds.append(p)
                ys.append(y)
            f1 = float(compute_classification_metrics(np.concatenate(ys), np.concatenate(preds), n_classes=5, active_classes=5)["macro_f1"])
            if f1 > best_f1:
                best_f1 = f1
                best_cfg = (temp, pw)

    return {
        "log_init": [round(float(v), 6) for v in log_init],
        "log_trans": [[round(float(v), 6) for v in row] for row in log_trans],
        "log_prior": [round(float(v), 6) for v in log_prior],
        "temp": best_cfg[0],
        "prior_w": best_cfg[1],
        "val_macro_f1": round(float(best_f1), 4),
    }


def decode_eeg_hmm_causal(
    lg: np.ndarray,
    log_init: np.ndarray,
    log_trans: np.ndarray,
    log_prior: np.ndarray,
    *,
    temp: float = 0.7,
    prior_w: float = 0.5,
) -> np.ndarray:
    x = lg.astype(np.float64) / max(temp, 1e-3)
    x = x - np.max(x, axis=1, keepdims=True)
    log_post = x - np.log(np.sum(np.exp(x), axis=1, keepdims=True))
    log_em = log_post - prior_w * log_prior[None, :]
    T = len(lg)
    preds = np.empty(T, dtype=np.int64)
    alpha = log_init + log_em[0]
    alpha -= np.max(alpha)
    preds[0] = int(np.argmax(alpha))
    for t in range(1, T):
        m = alpha[:, None] + log_trans
        mx = np.max(m, axis=0)
        alpha = mx + np.log(np.sum(np.exp(m - mx[None, :]), axis=0)) + log_em[t]
        alpha -= np.max(alpha)
        preds[t] = int(np.argmax(alpha))
    return preds


def train_eeg_ae350_decoders(
    tr_seqs: list[tuple[np.ndarray, np.ndarray, np.ndarray]],
    va_seqs: list[tuple[np.ndarray, np.ndarray, np.ndarray]],
    *,
    epochs: int = 55,
    seed: int = 20260713,
) -> dict:
    """Train AE350 EEG Causal 0-Lag GRU (H=48) + Fixed-Lag L=4 BiGRU (H=48) + HMM fallback."""
    import torch
    import torch.nn as nn
    import torch.nn.functional as F

    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)

    all_lg = np.concatenate([s[0] for s in tr_seqs], axis=0).astype(np.float32)
    all_h = np.concatenate([s[1] for s in tr_seqs], axis=0).astype(np.float32)
    all_y = np.concatenate([s[2] for s in tr_seqs], axis=0).astype(np.int64)
    lg_sd = float(np.std(all_lg)) + 1e-5
    h_mu = all_h.mean(axis=0).astype(np.float32)
    h_sd = (all_h.std(axis=0) + 1e-5).astype(np.float32)

    def _pack(lg, h):
        ln = (lg.astype(np.float32) / lg_sd)
        hn = np.clip((h.astype(np.float32) - h_mu[None, :]) / h_sd[None, :], -5.0, 5.0)
        return np.concatenate([ln, hn], axis=1), ln

    in_dim = 5 + all_h.shape[1]  # 53
    tr_p = [(_pack(lg, h), y) for lg, h, y in tr_seqs]
    va_p = [(_pack(lg, h), y) for lg, h, y in va_seqs]
    cw = _compute_cw_torch(all_y, 5, power=0.15)

    class _SeqGRU(nn.Module):
        def __init__(self, bi: bool):
            super().__init__()
            self.proj = nn.Linear(in_dim, 48)
            self.ln = nn.LayerNorm(48)
            self.gru = nn.GRU(48, 48, num_layers=1, batch_first=True, bidirectional=bi)
            self.drop = nn.Dropout(0.20)
            self.head = nn.Linear(96 if bi else 48, 5)

        def forward(self, x, base_lg):
            h = F.relu(self.ln(self.proj(x)))
            out, _ = self.gru(h)
            return base_lg + self.head(self.drop(out))

    def _fit_one(bi: bool) -> dict:
        random.seed(seed + (17 if bi else 0))
        np.random.seed(seed + (17 if bi else 0))
        torch.manual_seed(seed + (17 if bi else 0))
        net = _SeqGRU(bi)
        eff_epochs = max(epochs, 85) if bi else max(epochs, 80)
        opt = torch.optim.AdamW(net.parameters(), lr=2.5e-3, weight_decay=1.2e-2)
        sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=eff_epochs)
        best_score = -1.0
        best_f1 = -1.0
        best_st = copy.deepcopy(net.state_dict())

        # For fixed-lag L=4 BiGRU (24-epoch sliding window at inference), train on 24-epoch windows
        # supervising the target slot t = end - 1 - 4 (= index 19 in 24-epoch window) AND nearby slots
        # so the backward pass matches exact 4-epoch lookahead instead of 384-epoch whole-night lookahead!
        for ep in range(eff_epochs):
            net.train()
            random.shuffle(tr_p)
            if bi:
                crops_x, crops_l, crops_y = [], [], []
                for (x_np, ln_np), y_np in tr_p:
                    T_n = len(y_np)
                    win = min(24, T_n)
                    for _ in range(10):
                        end = random.randint(win, T_n)
                        start = end - win
                        crops_x.append(x_np[start:end])
                        crops_l.append(ln_np[start:end])
                        crops_y.append(y_np[start:end])
                n_c = len(crops_x)
                order = list(range(n_c))
                random.shuffle(order)
                for st in range(0, n_c, 64):
                    b_ids = order[st : st + 64]
                    min_l = min(len(crops_y[k]) for k in b_ids)
                    bx = np.stack([crops_x[k][-min_l:] for k in b_ids], axis=0)
                    bl = np.stack([crops_l[k][-min_l:] for k in b_ids], axis=0)
                    by = np.stack([crops_y[k][-min_l:] for k in b_ids], axis=0)
                    xt = torch.from_numpy(bx) + torch.randn_like(torch.from_numpy(bx)) * 0.08
                    lt = torch.from_numpy(bl)
                    yt = torch.from_numpy(by)
                    opt.zero_grad()
                    out = net(xt, lt)
                    loss_all = F.cross_entropy(out[:, min_l // 2 :, :].reshape(-1, 5), yt[:, min_l // 2 :].reshape(-1), weight=cw)
                    pos_l4 = max(0, min_l - 5)
                    loss_l4 = F.cross_entropy(out[:, pos_l4, :], yt[:, pos_l4], weight=cw)
                    loss = 0.30 * loss_all + 0.70 * loss_l4
                    loss.backward()
                    torch.nn.utils.clip_grad_norm_(net.parameters(), 2.0)
                    opt.step()
            else:
                # 2 random 512-epoch crops per night per epoch -> ~20 gradient steps/epoch across both cohorts
                crops = tr_p + tr_p
                random.shuffle(crops)
                for st in range(0, len(crops), 16):
                    batch = crops[st : st + 16]
                    B = len(batch)
                    L_crop = min(512, min(len(it[1]) for it in batch))
                    bx = np.zeros((B, L_crop, in_dim), dtype=np.float32)
                    bl = np.zeros((B, L_crop, 5), dtype=np.float32)
                    by = np.zeros((B, L_crop), dtype=np.int64)
                    for j, ((x_np, ln_np), y_np) in enumerate(batch):
                        s0 = random.randint(0, len(y_np) - L_crop) if len(y_np) > L_crop else 0
                        bx[j] = x_np[s0 : s0 + L_crop]
                        bl[j] = ln_np[s0 : s0 + L_crop]
                        by[j] = y_np[s0 : s0 + L_crop]
                    xt = torch.from_numpy(bx) + torch.randn(B, L_crop, in_dim) * 0.08
                    lt = torch.from_numpy(bl)
                    yt = torch.from_numpy(by)
                    opt.zero_grad()
                    out = net(xt, lt)
                    loss = F.cross_entropy(out.reshape(-1, 5), yt.reshape(-1), weight=cw)
                    loss.backward()
                    torch.nn.utils.clip_grad_norm_(net.parameters(), 2.0)
                    opt.step()
            sched.step()

            if ep >= 12 and (ep % 6 == 0 or ep == eff_epochs - 1):
                net.eval()
                vp, vy = [], []
                with torch.no_grad():
                    for (x_np, ln_np), y_np in va_p:
                        if not bi:
                            o = net(torch.from_numpy(x_np[None, :, :]), torch.from_numpy(ln_np[None, :, :]))
                            vp.append(o[0].argmax(1).numpy())
                        else:
                            # Exact streaming fixed-lag L=4 validation (24-epoch sliding window!)
                            T_v = len(y_np)
                            pr_v = np.empty(T_v, dtype=np.int64)
                            by_len: dict[int, list] = {}
                            for t in range(T_v):
                                end = min(T_v, t + 5)
                                start = max(0, end - 24)
                                by_len.setdefault(end - start, []).append((t, x_np[start:end], ln_np[start:end], t - start))
                            for L_w, items in by_len.items():
                                bx_v = torch.from_numpy(np.stack([it[1] for it in items], 0))
                                bl_v = torch.from_numpy(np.stack([it[2] for it in items], 0))
                                bo_v = net(bx_v, bl_v).numpy()
                                for jj, (orig_i, _, _, pos) in enumerate(items):
                                    pr_v[orig_i] = int(np.argmax(bo_v[jj, pos]))
                            vp.append(pr_v)
                        vy.append(y_np)
                m_va = compute_classification_metrics(np.concatenate(vy), np.concatenate(vp), n_classes=5, active_classes=5)
                f1 = float(m_va["macro_f1"])
                acc = float(m_va["accuracy"])
                score = 0.65 * f1 + 0.35 * acc
                if score > best_score:
                    best_score = score
                    best_f1 = f1
                    best_st = copy.deepcopy(net.state_dict())

        net.load_state_dict(best_st)
        net.eval()

        def _rlist(t):
            arr = t.detach().cpu().numpy()
            if arr.ndim == 1:
                return [round(float(v), 6) for v in arr]
            return [[round(float(v), 6) for v in row] for row in arr]

        d: dict = {
            "in_dim": in_dim,
            "hidden_dim": 48,
            "out_dim": 5,
            "val_macro_f1": round(float(best_f1), 4),
            "n_params": int(sum(p.numel() for p in net.parameters())),
            "proj_w": _rlist(net.proj.weight),
            "proj_b": _rlist(net.proj.bias),
            "ln_w": _rlist(net.ln.weight),
            "ln_b": _rlist(net.ln.bias),
            "ln_eps": 1e-5,
            "head_w": _rlist(net.head.weight),
            "head_b": _rlist(net.head.bias),
        }
        if not bi:
            d.update(
                {
                    "gru_weight_ih": _rlist(net.gru.weight_ih_l0),
                    "gru_bias_ih": _rlist(net.gru.bias_ih_l0),
                    "gru_weight_hh": _rlist(net.gru.weight_hh_l0),
                    "gru_bias_hh": _rlist(net.gru.bias_hh_l0),
                    "int8_quant": {
                        "proj_w": quantize_matrix_int8_per_row(net.proj.weight.detach().numpy()),
                        "gru_weight_ih": quantize_matrix_int8_per_row(net.gru.weight_ih_l0.detach().numpy()),
                        "gru_weight_hh": quantize_matrix_int8_per_row(net.gru.weight_hh_l0.detach().numpy()),
                        "head_w": quantize_matrix_int8_per_row(net.head.weight.detach().numpy()),
                    },
                }
            )
        else:
            d.update(
                {
                    "fixed_lag": 4,
                    "window_epochs": 24,
                    "fwd_weight_ih": _rlist(net.gru.weight_ih_l0),
                    "fwd_bias_ih": _rlist(net.gru.bias_ih_l0),
                    "fwd_weight_hh": _rlist(net.gru.weight_hh_l0),
                    "fwd_bias_hh": _rlist(net.gru.bias_hh_l0),
                    "bwd_weight_ih": _rlist(net.gru.weight_ih_l0_reverse),
                    "bwd_bias_ih": _rlist(net.gru.bias_ih_l0_reverse),
                    "bwd_weight_hh": _rlist(net.gru.weight_hh_l0_reverse),
                    "bwd_bias_hh": _rlist(net.gru.bias_hh_l0_reverse),
                    "int8_quant": {
                        "proj_w": quantize_matrix_int8_per_row(net.proj.weight.detach().numpy()),
                        "fwd_weight_ih": quantize_matrix_int8_per_row(net.gru.weight_ih_l0.detach().numpy()),
                        "fwd_weight_hh": quantize_matrix_int8_per_row(net.gru.weight_hh_l0.detach().numpy()),
                        "bwd_weight_ih": quantize_matrix_int8_per_row(net.gru.weight_ih_l0_reverse.detach().numpy()),
                        "bwd_weight_hh": quantize_matrix_int8_per_row(net.gru.weight_hh_l0_reverse.detach().numpy()),
                        "head_w": quantize_matrix_int8_per_row(net.head.weight.detach().numpy()),
                    },
                }
            )
        return d

    hmm_cfg = fit_eeg_hmm(tr_seqs, va_seqs)
    causal_cfg = _fit_one(bi=False)
    bigru_cfg = _fit_one(bi=True)

    return {
        "fs_hz": 64,
        "window_samples": 2048,
        "gain_counts_per_uv": 10.0,
        "n_classes": 5,
        "classes": ["W", "N1", "N2", "N3", "REM"],
        "causal_rms_norm": {
            "window_epochs": 40,
            "target_rms": 180.0,
            "min_ref_rms": 20.0,
            "scale_min": 0.35,
            "scale_max": 2.50,
        },
        "input_norm": {
            "logit_std": round(float(lg_sd), 6),
            "fc1_mean": [round(float(v), 6) for v in h_mu],
            "fc1_std": [round(float(v), 6) for v in h_sd],
            "fc1_clip": 5.0,
        },
        "hmm_fallback": hmm_cfg,
        "causal_gru": causal_cfg,
        "bigru_lag4": bigru_cfg,
    }


def build_emg_ae350_config() -> dict:
    return {
        "fs_hz": 500,
        "n_channels": 4,
        "samples_per_ch": 512,
        "channels": ["F1-F9", "F3-F11", "F5-F13", "F7-F15"],
        "gain_counts_per_mv": 2000.0,
        "n_classes": 6,
        "classes": ["Rest", "WristExt", "WristFlex", "Supination", "HandOpen", "HandClose"],
        "unsup_center": {"ema_alpha": 0.02},
        "proto_cos": {"cos_weight": 2.5},
        "dual_ridge": {
            "logit_scale": 0.3,
            "lambda": 0.5,
            "base_logit_weight": 0.4,
            "ridge_weight": 3.0,
            "feat_dim": 54,
        },
    }


def export_ae350_decoders_json(
    out_path: Path,
    ecg_cfg: dict,
    eeg_cfg: dict,
    emg_cfg: dict,
    *,
    unit_test_vectors: dict | None = None,
) -> Path:
    payload = {
        "version": 1,
        "ecg": ecg_cfg,
        "eeg": eeg_cfg,
        "emg": emg_cfg,
        "unit_test_vectors": unit_test_vectors or {},
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return out_path
