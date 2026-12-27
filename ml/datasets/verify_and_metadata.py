#!/usr/bin/env python3
"""Verify zero patient leakage, 12-bit ADC compliance, SHA-256 hashes, and write dataset_metadata.json."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np

ML_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = ML_DIR.parent
if str(ML_DIR) not in sys.path:
    sys.path.insert(0, str(ML_DIR))

from preprocess import stft_transform  # noqa: E402

ADC_MIN, ADC_MAX = -2048, 2047


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_and_cache_modality(
    data_dir: Path,
    prefix: str,
    active_classes_names: list[str],
    all_classes: list[str],
    *,
    has_session: bool = False,
    build_specs: bool = True,
) -> tuple[dict, dict[str, str], dict[str, str], bool]:
    pids: dict[str, set] = {}
    splits_meta: dict[str, dict] = {}
    raw_sha: dict[str, str] = {}
    aux_sha: dict[str, str] = {}

    ham, tw = stft_transform.load_roms()
    stft_fp = stft_transform.cache_fingerprint()

    for sp in ("train", "val", "test"):
        fx = data_dir / f"{prefix}_{sp}_x.npy"
        fy = data_dir / f"{prefix}_{sp}_y.npy"
        fp = data_dir / f"{prefix}_{sp}_pid.npy"
        ft = data_dir / f"{prefix}_{sp}_teacher.npy"
        for req in (fx, fy, fp):
            if not req.exists():
                raise FileNotFoundError(f"Missing required split file: {req}")

        x = np.load(fx)
        y = np.load(fy)
        pid = np.load(fp)

        assert x.dtype == np.int16, f"{fx}: expected int16, got {x.dtype}"
        assert x.ndim == 2 and x.shape[1] == 2048, f"{fx}: bad shape {x.shape}"
        assert y.shape == (x.shape[0],), f"{fy}: bad shape {y.shape}"
        assert pid.shape == (x.shape[0],), f"{fp}: bad shape {pid.shape}"
        assert int(x.min()) >= ADC_MIN and int(x.max()) <= ADC_MAX, (
            f"{fx}: out of 12-bit ADC range [{x.min()}, {x.max()}]"
        )
        assert np.all(np.isfinite(x)), f"{fx}: non-finite values"
        stds = np.std(x.astype(np.float64), axis=1)
        n_dead = int(np.sum(stds < 1e-6))
        assert n_dead == 0, f"{fx}: found {n_dead} dead all-constant windows"

        u_pid = set(pid.tolist())
        pids[sp] = u_pid

        rms_cls = {}
        for k, cname in enumerate(active_classes_names):
            m = y == k
            if np.any(m):
                rms_cls[cname] = round(
                    float(np.mean(np.sqrt(np.mean(x[m].astype(np.float64) ** 2, axis=1)))), 2
                )
        rms_vals = list(rms_cls.values())
        dyn_ratio = round(max(rms_vals) / max(min(rms_vals), 1e-6), 3) if rms_vals else 0.0
        clip_pct = round(100.0 * float(np.sum((x == ADC_MIN) | (x == ADC_MAX))) / x.size, 4)

        x_sha = sha256_file(fx)
        y_sha = sha256_file(fy)
        pid_sha = sha256_file(fp)
        raw_sha[f"{sp}_x"] = x_sha
        raw_sha[f"{sp}_y"] = y_sha
        raw_sha[f"{sp}_pid"] = pid_sha

        sp_info: dict[str, object] = {
            "x": fx.name,
            "y": fy.name,
            "pid": fp.name,
            "x_shape": list(x.shape),
            "y_shape": list(y.shape),
            "n_subjects": len(u_pid),
            "class_counts": {cname: int(np.sum(y == k)) for k, cname in enumerate(active_classes_names)},
            "mean_rms_counts_by_class": rms_cls,
            "class_rms_dynamic_ratio": dyn_ratio,
            "clip_at_rail_pct": clip_pct,
        }

        if ft.exists():
            t = np.load(ft, mmap_mode="r")
            assert t.shape[0] == x.shape[0], f"{ft}: bad N {t.shape} vs {x.shape}"
            assert np.all(np.isfinite(np.asarray(t[: min(256, len(t))]))), f"{ft}: non-finite teacher"
            sp_info["teacher"] = ft.name
            sp_info["teacher_shape"] = list(t.shape)
            sp_info["teacher_dtype"] = str(t.dtype)
            aux_sha[f"{sp}_teacher"] = sha256_file(ft)

        for opt_sfx in ("cohort", "night_lens", "rr", "rr_l1", "x_l1"):
            op = data_dir / f"{prefix}_{sp}_{opt_sfx}.npy"
            if op.exists():
                sp_info[opt_sfx] = op.name
                aux_sha[f"{sp}_{opt_sfx}"] = sha256_file(op)

        if has_session:
            fs_path = data_dir / f"{prefix}_{sp}_session.npy"
            ftr_path = data_dir / f"{prefix}_{sp}_trial.npy"
            if fs_path.exists():
                sess = np.load(fs_path)
                assert sess.shape == (x.shape[0],)
                sp_info["session"] = fs_path.name
                sp_info["session_counts"] = {
                    str(s): int(np.sum(sess == s)) for s in sorted(np.unique(sess).tolist())
                }
                aux_sha[f"{sp}_session"] = sha256_file(fs_path)
            if ftr_path.exists():
                sp_info["trial"] = ftr_path.name
                aux_sha[f"{sp}_trial"] = sha256_file(ftr_path)

        if build_specs:
            t_s = time.monotonic()
            spec_path = data_dir / f"{prefix}_{sp}_spec.npy"
            # Compute specs in chunks to keep RAM modest on 164k-epoch EEG
            specs = np.empty((x.shape[0], 32, 32), dtype=np.uint8)
            for st in range(0, x.shape[0], 8192):
                specs[st : st + 8192] = stft_transform.spectrogram_batch(x[st : st + 8192], ham, tw)
            assert int(specs.min()) >= 0 and int(specs.max()) <= 127
            np.save(spec_path, specs)
            (data_dir / f"{prefix}_{sp}_spec.meta.json").write_text(
                json.dumps(
                    {
                        "stft_version": stft_transform.IMPLEMENTATION_VERSION,
                        "stft_fingerprint": stft_fp,
                        "source": fx.name,
                        "source_sha256": x_sha,
                        "shape": list(specs.shape),
                        "dtype": str(specs.dtype),
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            sp_info["spec"] = spec_path.name
            sp_info["spec_shape"] = list(specs.shape)
            print(
                f"[{prefix}:{sp}] verified {x.shape[0]} wins ({len(u_pid)} subjects) & cached "
                f"stft64-aclog (col0={specs[:, :, 0].mean():.1f}, ac={specs[:, :, 1:].mean():.1f}) "
                f"in {time.monotonic() - t_s:.2f}s",
                flush=True,
            )

        splits_meta[sp] = sp_info

    for a, b in (("train", "val"), ("train", "test"), ("val", "test")):
        ov = pids[a] & pids[b]
        assert not ov, f"{prefix}: patient leakage between {a} and {b}: {sorted(ov)[:10]}"

    return splits_meta, raw_sha, aux_sha, True


def generate_metadata(data_dir: Path, *, build_specs: bool = True) -> Path:
    stft_fp = stft_transform.cache_fingerprint()

    ecg_active = ["SR", "AFIB_AFL", "SBRAD", "STACH_SVT", "ECTOPIC_ARR"]
    ecg_all = ecg_active + ["RESERVED"]
    ecg_splits, ecg_sha, ecg_aux, ecg_ok = verify_and_cache_modality(
        data_dir, "ecg", ecg_active, ecg_all, build_specs=build_specs
    )
    for ch in ("bw", "ma", "em"):
        nf = data_dir / f"nstdb_noise_{ch}.npy"
        if nf.exists():
            arr = np.load(nf)
            assert np.all(np.isfinite(arr))
            ecg_aux[f"nstdb_noise_{ch}"] = sha256_file(nf)
    cf = data_dir / "cinc17_real_noisy_ood.npy"
    if cf.exists():
        carr = np.load(cf)
        assert carr.dtype == np.int16 and int(carr.min()) >= ADC_MIN and int(carr.max()) <= ADC_MAX
        ecg_aux["cinc17_real_noisy_ood"] = sha256_file(cf)

    eeg_active = ["W", "N1", "N2", "N3", "REM"]
    eeg_all = eeg_active + ["RESERVED"]
    eeg_splits, eeg_sha, eeg_aux, eeg_ok = verify_and_cache_modality(
        data_dir, "eeg", eeg_active, eeg_all, build_specs=build_specs
    )

    emg_classes = ["Rest", "WristExt", "WristFlex", "Supination", "HandOpen", "HandClose"]
    emg_splits, emg_sha, emg_aux, emg_ok = verify_and_cache_modality(
        data_dir, "emg", emg_classes, emg_classes, has_session=True, build_specs=build_specs
    )

    meta = {
        "seed": 20261226,
        "dataset_source": "real_physionet",
        "real_data": True,
        "fixed_physical_gain": True,
        "per_window_amplitude_normalization": False,
        "patient_disjoint_verified": bool(ecg_ok and eeg_ok and emg_ok),
        "adc_range_int16": [ADC_MIN, ADC_MAX],
        "all_open_commercial_ok_licenses": True,
        "stft_implementation_version": stft_transform.IMPLEMENTATION_VERSION,
        "stft_fingerprint": stft_fp,
        "modalities": {
            "ecg": {
                "source": (
                    "Unified Multi-Hospital PhysioNet ecg-arrhythmia v1.0.0 (China, 44,671 pts, JS01052 blacklisted) "
                    "+ PTB-XL v1.0.3 (Germany, 21,132 recs / 18,869 pts) + MIT-BIH NSTDB v1.0.0 "
                    "+ Zero-Shot AliveCor CinC 2017 v1.0.0 (USA, 8,528 recs, REFERENCE-v3.csv)"
                ),
                "license": "CC BY 4.0 (ecg-arrhythmia, PTB-XL), ODC-By 1.0 (NSTDB), CC BY 3.0 (CinC 2017)",
                "doi": "10.13026/wgex-er52 (ecg-arrhythmia), 10.13026/kfzx-aw45 (PTB-XL), 10.13026/C2HS3T (NSTDB), 10.13026/C26G6V (CinC 2017)",
                "fs_native_hz": 500,
                "fs_hz": 250,
                "in_channels": 1,
                "ch_pool_2d": False,
                "resampling": "2x decimation after 0.5-45 Hz BP + 50 Hz notch -> 250 Hz (8.192 s = 2048 samples)",
                "channel": "Lead II primary + paired Lead I train (int16) + 12-lead @ 62.5 Hz float16 offline KD teacher",
                "physical_gain": "1 mV = 500 counts ([-4.096, +4.094] mV -> [-2048, 2047] int16)",
                "gain_counts_per_mv": 500.0,
                "preprocessing": (
                    "0.5-45 Hz Butterworth BP (ord 3) + 50 Hz notch (Q=30) @ 500 Hz -> 250 Hz centered 8.192 s window, "
                    "DC mean subtracted, fixed gain 500 counts/mV + AE350 C Pan-Tompkins 12-feature RR/HRV/SQI fusion"
                ),
                "n_samples": 2048,
                "active_classes": 5,
                "classes": ecg_all,
                "patient_disjoint_verified": ecg_ok,
                "raw_split_sha256": ecg_sha,
                "aux_split_sha256": ecg_aux,
                "splits": ecg_splits,
            },
            "eeg": {
                "source": (
                    "Unified Multi-Cohort PhysioNet HMC Sleep Staging v1.1 (ALL 151 clinical pts, 137,243 epochs) "
                    "+ Sleep-EDF Expanded v1.0.0 sleep-cassette (ALL 78 healthy subjs, 99,957 in-bed epochs)"
                ),
                "license": "CC BY 4.0 (HMC), ODC-By 1.0 (Sleep-EDF Expanded)",
                "doi": "10.13026/t79q-fr32 (HMC), 10.13026/C2X676 (Sleep-EDF Expanded)",
                "fs_native_hz": 256,
                "fs_hz": 64,
                "in_channels": 1,
                "ch_pool_2d": False,
                "resampling": "64 Hz (32.0 s full AASM epoch [onset-1s:onset+31s], df=1.000 Hz exact STFT)",
                "channel": "C4-M1 (HMC) / Fpz-Cz (Sleep-EDF) primary + 4-ch/2-ch offline KD teacher",
                "physical_gain": "10 counts/uV + AE350 Causal Running-RMS Gain Norm (40-epoch causal median, target 180 counts)",
                "gain_counts_per_uv": 10.0,
                "preprocessing": (
                    "0.3-30 Hz bandpass @ 64 Hz; full 32.0 s window per 30 s AASM epoch; "
                    "causal running-median RMS gain norm + AE350 Causal GRU (0-lag) & Fixed-Lag L=4 BiGRU"
                ),
                "n_samples": 2048,
                "active_classes": 5,
                "classes": eeg_all,
                "patient_disjoint_verified": eeg_ok,
                "raw_split_sha256": eeg_sha,
                "aux_split_sha256": eeg_aux,
                "splits": eeg_splits,
            },
            "emg": {
                "source": (
                    "PhysioNet GRABMyo v1.1.0 FULL (43 subjs x 3 days x 7 trials x 6 gestures, 10,836 windows) "
                    "+ External Cross-Device EMG-EPN-612 (Zenodo 4421500, Myo 8-ch @ 200 Hz)"
                ),
                "license": "CC BY 4.0 (GRABMyo, EMG-EPN-612)",
                "doi": "10.13026/89dm-f662 (GRABMyo), 10.5281/zenodo.4421500 (EMG-EPN-612)",
                "fs_native_hz": 2048,
                "fs_hz": 500,
                "in_channels": 4,
                "ch_pool_2d": True,
                "resampling": "2048->1000->500 Hz centered 1.024 s (4x512 block-packed inside 2048 int16)",
                "channel": "4 forearm bipolar pairs [F1-F9, F3-F11, F5-F13, F7-F15] + 14-pair offline KD teacher",
                "physical_gain": "1 mV = 2000 counts ([-1.024, +1.0235] mV -> [-2048, 2047] int16)",
                "gain_counts_per_mv": 2000.0,
                "preprocessing": (
                    "Physical mV subtraction -> 20-450 Hz BP + 60 Hz notch -> 500 Hz centered 1.024 s per ch -> "
                    "4x512 block-packed int16 (zero stft_top change) + AE350 fc1[48] online adaptation"
                ),
                "n_samples": 2048,
                "active_classes": 6,
                "classes": emg_classes,
                "cross_day_session_array": "emg_{split}_session.npy (values 1, 2, 3)",
                "patient_disjoint_verified": emg_ok,
                "raw_split_sha256": emg_sha,
                "aux_split_sha256": emg_aux,
                "splits": emg_splits,
            },
        },
    }

    out_path = data_dir / "dataset_metadata.json"
    out_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print(f"VERIFIED ALL 3 MODALITIES — 0 PATIENT LEAKAGE! Wrote {out_path}", flush=True)
    return out_path


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", type=Path, default=ML_DIR / "data" / "real")
    ap.add_argument("--no-build-specs", dest="build_specs", action="store_false")
    ap.set_defaults(build_specs=True)
    args = ap.parse_args()
    generate_metadata(args.data_dir.resolve(), build_specs=args.build_specs)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
