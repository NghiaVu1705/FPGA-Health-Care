#!/usr/bin/env python3
"""Assemble Unified Multi-Cohort EEG (HMC Sleep Staging v1.1 ALL 151 pts + Sleep-EDF Expanded ALL 78 subjs)
at 64 Hz (32.0 s full AASM epoch, df = 1.000 Hz STFT) with AE350 Causal Running-RMS Gain Normalization
and 4-channel offline KD teacher."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

ML_DIR = Path(__file__).resolve().parents[1]
if str(ML_DIR) not in sys.path:
    sys.path.insert(0, str(ML_DIR))

from common.ae350_decoders import causal_night_rms_normalize  # noqa: E402

CLASSES = ["W", "N1", "N2", "N3", "REM"]
EEG_GAIN_COUNTS_PER_UV = 10.0
ADC_MIN, ADC_MAX = -2048, 2047
WIN_SAMPLES = 2048  # 32.0 s @ 64 Hz
SEED = 20261226


def _extract_hmc_night_64hz(fp: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return (x_c4m1_i16 [L, 2048], t_4ch_f16 [L, 4, 2048], y [L]) for one HMC patient @ 64 Hz."""
    d = np.load(fp)
    sig4 = d["eeg64_4ch"].astype(np.float64)  # (4, N64) uV: [F4-M1, C4-M1, O2-M1, C3-M2]
    onsets = d["epoch_onset_s"].astype(np.float64)
    stages = d["epoch_stage"].astype(np.int64)
    n_tot = sig4.shape[1]

    x_list, t_list, y_list = [], [], []
    for onset, st in zip(onsets, stages):
        if not (0 <= st < 5):
            continue
        s0 = int(round((onset - 1.0) * 64.0))
        s1 = s0 + WIN_SAMPLES
        if s0 < 0:
            pad_l = -s0
            seg = np.pad(sig4[:, 0 : min(s1, n_tot)], ((0, 0), (pad_l, max(0, s1 - n_tot))), mode="edge")
        elif s1 > n_tot:
            seg = np.pad(sig4[:, s0:n_tot], ((0, 0), (0, s1 - n_tot)), mode="edge")
        else:
            seg = sig4[:, s0:s1]
        if seg.shape[1] != WIN_SAMPLES or not np.all(np.isfinite(seg)):
            continue
        seg = seg - np.mean(seg, axis=1, keepdims=True)
        if np.std(seg[1]) < 0.2:
            continue
        x_i16 = np.clip(np.rint(seg[1] * EEG_GAIN_COUNTS_PER_UV), ADC_MIN, ADC_MAX).astype(np.int16)
        x_list.append(x_i16)
        t_list.append(np.clip(seg, -500.0, 500.0).astype(np.float16))
        y_list.append(st)

    return np.stack(x_list, axis=0), np.stack(t_list, axis=0), np.array(y_list, dtype=np.int64)


def _extract_sedf_night_64hz(fp: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return (x_fpzcz_i16 [L, 2048], t_4ch_f16 [L, 4, 2048], y [L]) for one +-30 min W trimmed Sleep-EDF subject."""
    d = np.load(fp)
    sig2 = d["eeg64_2ch"].astype(np.float64)  # (2, N64) uV: [Fpz-Cz, Pz-Oz]
    onsets = d["epoch_onset_s"].astype(np.float64)
    stages = d["epoch_stage"].astype(np.int64)

    # Standard Sleep-EDF in-bed trim: keep +-30 min (60 epochs) of Wake around first/last sleep epoch
    sleep_idx = np.flatnonzero((stages >= 1) & (stages <= 4))
    if len(sleep_idx) > 0:
        i0 = max(0, int(sleep_idx[0]) - 60)
        i1 = min(len(stages), int(sleep_idx[-1]) + 61)
        onsets = onsets[i0:i1]
        stages = stages[i0:i1]

    n_tot = sig2.shape[1]
    x_list, t_list, y_list = [], [], []
    for onset, st in zip(onsets, stages):
        if not (0 <= st < 5):
            continue
        s0 = int(round((onset - 1.0) * 64.0))
        s1 = s0 + WIN_SAMPLES
        if s0 < 0:
            pad_l = -s0
            seg2 = np.pad(sig2[:, 0 : min(s1, n_tot)], ((0, 0), (pad_l, max(0, s1 - n_tot))), mode="edge")
        elif s1 > n_tot:
            seg2 = np.pad(sig2[:, s0:n_tot], ((0, 0), (0, s1 - n_tot)), mode="edge")
        else:
            seg2 = sig2[:, s0:s1]
        if seg2.shape[1] != WIN_SAMPLES or not np.all(np.isfinite(seg2)):
            continue
        seg2 = seg2 - np.mean(seg2, axis=1, keepdims=True)
        if np.std(seg2[0]) < 0.2:
            continue
        x_i16 = np.clip(np.rint(seg2[0] * EEG_GAIN_COUNTS_PER_UV), ADC_MIN, ADC_MAX).astype(np.int16)
        seg4 = np.stack([seg2[0], seg2[0], seg2[1], seg2[1]], axis=0)
        x_list.append(x_i16)
        t_list.append(np.clip(seg4, -500.0, 500.0).astype(np.float16))
        y_list.append(st)

    return np.stack(x_list, axis=0), np.stack(t_list, axis=0), np.array(y_list, dtype=np.int64)


def assemble_unified_eeg(hmc_dir: Path, sedf_dir: Path, out_dir: Path) -> dict:
    """Assemble strict patient-disjoint unified HMC-151 + Sleep-EDF-78 splits @ 64 Hz with CausalRMS."""
    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)

    hmc_files = sorted(hmc_dir.glob("SN*.npz"))
    sedf_files = sorted(sedf_dir.glob("SC*.npz"))
    assert len(hmc_files) == 151, f"Expected 151 HMC files, found {len(hmc_files)}"
    assert len(sedf_files) == 78, f"Expected 78 Sleep-EDF files, found {len(sedf_files)}"

    rng_h = np.random.default_rng(20261226)
    perm_h = rng_h.permutation(len(hmc_files))
    hmc_splits = {
        "train": sorted(hmc_files[i] for i in perm_h[:105]),
        "val": sorted(hmc_files[i] for i in perm_h[105:128]),
        "test": sorted(hmc_files[i] for i in perm_h[128:]),
    }

    rng_s = np.random.default_rng(20260713)
    perm_s = rng_s.permutation(len(sedf_files))
    sedf_splits = {
        "train": sorted(sedf_files[i] for i in perm_s[:54]),
        "val": sorted(sedf_files[i] for i in perm_s[54:66]),
        "test": sorted(sedf_files[i] for i in perm_s[66:]),
    }

    summary: dict[str, object] = {}
    for sp in ("train", "val", "test"):
        xs, ts, ys, ps, cohs, nlens = [], [], [], [], [], []
        h_ep = s_ep = 0

        for fp in hmc_splits[sp]:
            pid = int(fp.stem[2:])
            x_raw, t4, y = _extract_hmc_night_64hz(fp)
            x_norm = causal_night_rms_normalize(x_raw, np.array([len(y)], dtype=np.int32))
            rms_raw = np.sqrt(np.mean(x_raw.astype(np.float64) ** 2, axis=1)) + 1e-6
            rms_nrm = np.sqrt(np.mean(x_norm.astype(np.float64) ** 2, axis=1)) + 1e-6
            gain_ratio = np.clip(rms_nrm / rms_raw, 0.35, 2.50).astype(np.float32)
            t4_n = np.clip(t4.astype(np.float32) * gain_ratio[:, None, None], -500.0, 500.0).astype(np.float16)

            xs.append(x_norm)
            ts.append(t4_n)
            ys.append(y)
            ps.append(np.full(len(y), pid, dtype=np.int32))
            cohs.append(np.zeros(len(y), dtype=np.int8))
            nlens.append(len(y))
            h_ep += len(y)

        for fp in sedf_splits[sp]:
            subj_num = int(fp.stem[2:5])
            pid = 10000 + subj_num
            x_raw, t4, y = _extract_sedf_night_64hz(fp)
            x_norm = causal_night_rms_normalize(x_raw, np.array([len(y)], dtype=np.int32))
            rms_raw = np.sqrt(np.mean(x_raw.astype(np.float64) ** 2, axis=1)) + 1e-6
            rms_nrm = np.sqrt(np.mean(x_norm.astype(np.float64) ** 2, axis=1)) + 1e-6
            gain_ratio = np.clip(rms_nrm / rms_raw, 0.35, 2.50).astype(np.float32)
            t4_n = np.clip(t4.astype(np.float32) * gain_ratio[:, None, None], -500.0, 500.0).astype(np.float16)

            xs.append(x_norm)
            ts.append(t4_n)
            ys.append(y)
            ps.append(np.full(len(y), pid, dtype=np.int32))
            cohs.append(np.ones(len(y), dtype=np.int8))
            nlens.append(len(y))
            s_ep += len(y)

        x_out = np.concatenate(xs, axis=0)
        t_out = np.concatenate(ts, axis=0)
        y_out = np.concatenate(ys, axis=0)
        p_out = np.concatenate(ps, axis=0)
        c_out = np.concatenate(cohs, axis=0)
        nl_out = np.array(nlens, dtype=np.int32)

        np.save(out_dir / f"eeg_{sp}_x.npy", x_out)
        np.save(out_dir / f"eeg_{sp}_teacher.npy", t_out)
        np.save(out_dir / f"eeg_{sp}_y.npy", y_out)
        np.save(out_dir / f"eeg_{sp}_pid.npy", p_out)
        np.save(out_dir / f"eeg_{sp}_cohort.npy", c_out)
        np.save(out_dir / f"eeg_{sp}_night_lens.npy", nl_out)

        summary[sp] = {
            "total_epochs": int(len(y_out)),
            "hmc_epochs": int(h_ep),
            "sedf_epochs": int(s_ep),
            "hmc_nights": len(hmc_splits[sp]),
            "sedf_nights": len(sedf_splits[sp]),
            "class_counts": {CLASSES[k]: int(np.sum(y_out == k)) for k in range(5)},
        }
        print(f"[EEG Unified:{sp}] {len(y_out)} epochs (HMC={h_ep}, SEDF={s_ep}) in {time.time() - t0:.1f}s", flush=True)

    summary["elapsed_s"] = round(time.time() - t0, 1)
    print(f"[EEG Unified] Done in {summary['elapsed_s']}s: {json.dumps(summary)}", flush=True)
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", type=Path, default=ML_DIR / "data" / "real")
    ap.add_argument("--hmc-dir", type=Path, required=True)
    ap.add_argument("--sedf-dir", type=Path, required=True)
    args = ap.parse_args()
    assemble_unified_eeg(args.hmc_dir.resolve(), args.sedf_dir.resolve(), args.out_dir.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
