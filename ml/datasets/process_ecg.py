#!/usr/bin/env python3
"""Process PhysioNet PTB-XL v1.0.3 (single-superclass + 12-lead KD teacher), MIT-BIH NSTDB, and CinC 2017 OOD."""

from __future__ import annotations

import argparse
import ast
import csv
import io
import json
import re
import time
import urllib.request
import zipfile
from collections import Counter
from pathlib import Path

import numpy as np
from scipy.io import loadmat
from scipy.signal import butter, filtfilt, iirnotch, resample_poly, sosfiltfilt

ML_DIR = Path(__file__).resolve().parents[1]
S3_BASE = "https://physionet-open.s3.amazonaws.com"
CLASSES = ["NORM", "MI", "STTC", "CD", "HYP"]
CLS_TO_IDX = {c: i for i, c in enumerate(CLASSES)}
ECG_GAIN_COUNTS_PER_MV = 500.0
ADC_MIN, ADC_MAX = -2048, 2047


def _download_if_missing(url: str, dest: Path, timeout: int = 120) -> Path:
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "HealthCare-System-DatasetFetcher/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp, tmp.open("wb") as out:
        while True:
            chunk = resp.read(1 << 20)
            if not chunk:
                break
            out.write(chunk)
    tmp.replace(dest)
    return dest


def make_ecg_filters(fs: float):
    sos_bp = butter(3, [0.5, 45.0], btype="bandpass", fs=fs, output="sos")
    b_n, a_n = iirnotch(50.0, Q=30.0, fs=fs)
    return sos_bp, b_n, a_n


def filter_ecg(sig: np.ndarray, sos_bp, b_n, a_n, axis: int = -1) -> np.ndarray:
    x = sosfiltfilt(sos_bp, sig.astype(np.float64, copy=False), axis=axis)
    return filtfilt(b_n, a_n, x, axis=axis)


def parse_wfdb_hea(text: str):
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    h = lines[0].split()
    n_sig, fs, n_samp = int(h[1]), float(h[2]), int(h[3])
    gains, baselines, names, fmts = [], [], [], []
    for ln in lines[1 : 1 + n_sig]:
        parts = ln.split()
        fmts.append(int(parts[1].split("+")[0].split("x")[0]))
        gstr = parts[2]
        m = re.match(r"^([+-]?[\d.eE+-]+)(?:\(([+-]?\d+)\))?(?:/.*)?$", gstr)
        if not m:
            raise ValueError(f"Cannot parse gain field: {gstr!r}")
        gain = float(m.group(1)) or 200.0
        baseline = int(m.group(2)) if m.group(2) is not None else (int(parts[4]) if len(parts) > 4 else 0)
        gains.append(gain)
        baselines.append(baseline)
        names.append(parts[-1] if len(parts) >= 9 else f"ch{len(names)}")
    return n_sig, fs, n_samp, fmts, np.array(gains, dtype=np.float64), np.array(baselines, dtype=np.float64), names


def decode_wfdb_dat16(raw_bytes: bytes, n_sig: int, n_samp: int, gains: np.ndarray, baselines: np.ndarray) -> np.ndarray:
    arr = np.frombuffer(raw_bytes, dtype="<i2")
    if arr.size < n_sig * n_samp:
        raise ValueError(f"Short .dat: got {arr.size}, expected {n_sig * n_samp}")
    arr = arr[: n_sig * n_samp].reshape(n_samp, n_sig).T.astype(np.float64)
    return (arr - baselines[:, None]) / gains[:, None]


def decode_wfdb_dat212(raw_bytes: bytes, n_sig: int, n_samp: int, gains: np.ndarray, baselines: np.ndarray) -> np.ndarray:
    b = np.frombuffer(raw_bytes, dtype=np.uint8)
    n_pairs = n_sig * n_samp // 2
    b = b[: n_pairs * 3].reshape(n_pairs, 3).astype(np.int32)
    s1 = b[:, 0] | ((b[:, 1] & 0x0F) << 8)
    s2 = b[:, 2] | ((b[:, 1] & 0xF0) << 4)
    s1 = np.where(s1 >= 2048, s1 - 4096, s1)
    s2 = np.where(s2 >= 2048, s2 - 4096, s2)
    vals = np.empty(n_pairs * 2, dtype=np.float64)
    vals[0::2] = s1
    vals[1::2] = s2
    arr = vals.reshape(n_samp, n_sig).T
    return (arr - baselines[:, None]) / gains[:, None]


def to_fixed_int16(x_mv: np.ndarray, gain_counts_per_mv: float) -> tuple[np.ndarray, int]:
    x = x_mv - np.mean(x_mv, axis=-1, keepdims=True)
    scaled = np.rint(x * gain_counts_per_mv)
    n_clip = int(np.sum((scaled < ADC_MIN) | (scaled > ADC_MAX)))
    return np.clip(scaled, ADC_MIN, ADC_MAX).astype(np.int16), n_clip


def process_ptbxl(raw_dir: Path, out_dir: Path) -> dict:
    t0 = time.time()
    zpath = _download_if_missing(
        f"{S3_BASE}/ptb-xl/1.0.3/ptb-xl-a-large-publicly-available-electrocardiography-dataset-1.0.3.zip",
        raw_dir / "ptbxl" / "ptb-xl-1.0.3.zip",
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zpath, "r") as zf:
        names_set = set(zf.namelist())
        prefix = "ptb-xl-a-large-publicly-available-electrocardiography-dataset-1.0.3/"
        if prefix + "ptbxl_database.csv" not in names_set:
            cand = [n for n in names_set if n.endswith("ptbxl_database.csv")]
            prefix = cand[0][: -len("ptbxl_database.csv")]

        scp_map = {}
        with zf.open(prefix + "scp_statements.csv") as f:
            for row in csv.DictReader(io.TextIOWrapper(f, encoding="utf-8")):
                if row.get("diagnostic") in ("1", "1.0"):
                    dc = row.get("diagnostic_class", "").strip()
                    if dc in CLS_TO_IDX:
                        scp_map[row[""]] = dc

        split_single: dict[str, list] = {"train": [], "val": [], "test": []}
        with zf.open(prefix + "ptbxl_database.csv") as f:
            for row in csv.DictReader(io.TextIOWrapper(f, encoding="utf-8")):
                scp = ast.literal_eval(row["scp_codes"])
                super_confs = {}
                for code, conf in scp.items():
                    if code in scp_map and float(conf) >= 0.0:
                        sc = scp_map[code]
                        super_confs[sc] = max(super_confs.get(sc, -1.0), float(conf))
                if len(super_confs) != 1:
                    continue
                fold = int(row["strat_fold"])
                sp = "train" if 1 <= fold <= 8 else ("val" if fold == 9 else "test")
                split_single[sp].append(
                    (int(row["ecg_id"]), int(float(row["patient_id"])), row["filename_hr"], next(iter(super_confs)))
                )

        sos_bp, b_n, a_n = make_ecg_filters(500.0)
        w1, w2 = slice(452, 2500), slice(2500, 4548)
        summary: dict[str, object] = {"single": {}}
        clip_total = samp_total = 0

        for sp in ("train", "val", "test"):
            recs = split_single[sp]
            n_s = len(recs) * 2
            x_s = np.empty((n_s, 2048), dtype=np.int16)
            t_s = np.empty((n_s, 12, 512), dtype=np.float16)
            y_s = np.empty((n_s,), dtype=np.int64)
            p_s = np.empty((n_s,), dtype=np.int32)
            eid_s = np.empty((n_s,), dtype=np.int32)
            si = 0
            for ecg_id, pid, fn_hr, cls_name in recs:
                hea_txt = zf.read(prefix + fn_hr + ".hea").decode("utf-8", errors="ignore")
                dat_bytes = zf.read(prefix + fn_hr + ".dat")
                n_sig, fs, n_samp, _, gains, baselines, ch_names = parse_wfdb_hea(hea_txt)
                mv12 = decode_wfdb_dat16(dat_bytes, n_sig, n_samp, gains, baselines)
                l2_idx = ch_names.index("II") if "II" in ch_names else 1
                mv12_f = filter_ecg(mv12, sos_bp, b_n, a_n, axis=-1)
                y_val = CLS_TO_IDX[cls_name]
                for sl in (w1, w2):
                    w_i16, nc = to_fixed_int16(mv12_f[l2_idx, sl], ECG_GAIN_COUNTS_PER_MV)
                    clip_total += nc
                    samp_total += w_i16.size
                    x_s[si] = w_i16
                    t_win = mv12_f[:, sl] - np.mean(mv12_f[:, sl], axis=-1, keepdims=True)
                    t_s[si] = np.clip(t_win[:, ::4], -20.0, 20.0).astype(np.float16)
                    y_s[si] = y_val
                    p_s[si] = pid
                    eid_s[si] = ecg_id
                    si += 1

            np.save(out_dir / f"ecg_{sp}_x.npy", x_s)
            np.save(out_dir / f"ecg_{sp}_teacher.npy", t_s)
            np.save(out_dir / f"ecg_{sp}_y.npy", y_s)
            np.save(out_dir / f"ecg_{sp}_pid.npy", p_s)
            np.save(out_dir / f"ecg_{sp}_ecg_id.npy", eid_s)
            summary["single"][sp] = {
                "n_records": len(recs),
                "n_windows": int(n_s),
                "n_subjects": int(len(np.unique(p_s))),
                "class_counts": {CLASSES[k]: int(np.sum(y_s == k)) for k in range(5)},
            }

    summary["clip_pct_lead_ii"] = round(100.0 * clip_total / max(1, samp_total), 4)
    summary["gain_counts_per_mv"] = ECG_GAIN_COUNTS_PER_MV
    summary["elapsed_s"] = round(time.time() - t0, 1)
    return summary


def process_nstdb(raw_dir: Path, out_dir: Path) -> dict:
    ndir = raw_dir / "nstdb"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_meta = {}
    for ch in ("bw", "ma", "em"):
        hea = _download_if_missing(f"{S3_BASE}/nstdb/1.0.0/{ch}.hea", ndir / f"{ch}.hea")
        dat = _download_if_missing(f"{S3_BASE}/nstdb/1.0.0/{ch}.dat", ndir / f"{ch}.dat")
        n_sig, fs, n_samp, fmts, gains, baselines, _ = parse_wfdb_hea(hea.read_text(encoding="utf-8", errors="ignore"))
        raw_bytes = dat.read_bytes()
        mv = (
            decode_wfdb_dat212(raw_bytes, n_sig, n_samp, gains, baselines)
            if fmts[0] == 212
            else decode_wfdb_dat16(raw_bytes, n_sig, n_samp, gains, baselines)
        )
        mv500 = resample_poly(mv, up=25, down=18, axis=-1).astype(np.float32)
        np.save(out_dir / f"nstdb_noise_{ch}.npy", mv500)
        out_meta[ch] = {"shape": list(mv500.shape), "fs_native": fs, "fs_hz": 500, "units": "mV"}
    return out_meta


def process_cinc17(raw_dir: Path, out_dir: Path) -> dict:
    zpath = _download_if_missing(
        f"{S3_BASE}/challenge-2017/1.0.0/training2017.zip",
        raw_dir / "cinc2017" / "training2017.zip",
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    sos_bp, b_n, a_n = make_ecg_filters(500.0)
    with zipfile.ZipFile(zpath, "r") as zf:
        ref_name = [n for n in zf.namelist() if n.endswith("REFERENCE.csv")][0]
        prefix = ref_name[: -len("REFERENCE.csv")]
        labels = {}
        with zf.open(ref_name) as f:
            for line in io.TextIOWrapper(f, encoding="utf-8"):
                parts = line.strip().split(",")
                if len(parts) == 2:
                    labels[parts[0].strip()] = parts[1].strip()
        noisy_ids = sorted(k for k, v in labels.items() if v == "~")
        ood_x = np.zeros((len(noisy_ids), 2048), dtype=np.int16)
        for i, rid in enumerate(noisy_ids):
            hea_txt = zf.read(f"{prefix}{rid}.hea").decode("utf-8", errors="ignore")
            _, _, _, _, gains, baselines, _ = parse_wfdb_hea(hea_txt)
            val = loadmat(io.BytesIO(zf.read(f"{prefix}{rid}.mat")))["val"].squeeze().astype(np.float64)
            mv500 = resample_poly((val - baselines[0]) / gains[0], up=5, down=3)
            mv500_f = filter_ecg(mv500, sos_bp, b_n, a_n)
            if mv500_f.size >= 2048:
                start = (mv500_f.size - 2048) // 2
                win = mv500_f[start : start + 2048]
            else:
                win = np.zeros(2048, dtype=np.float64)
                off = (2048 - mv500_f.size) // 2
                win[off : off + mv500_f.size] = mv500_f
            ood_x[i], _ = to_fixed_int16(win, ECG_GAIN_COUNTS_PER_MV)
        np.save(out_dir / "cinc17_real_noisy_ood.npy", ood_x)
        np.save(out_dir / "cinc17_real_noisy_ids.npy", np.array(noisy_ids))
        return {"n_noisy": len(noisy_ids), "all_class_counts": dict(Counter(labels.values()))}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", type=Path, default=ML_DIR / "data" / "real")
    ap.add_argument("--raw-dir", type=Path, default=None)
    ap.add_argument("--tasks", nargs="+", choices=["ptbxl", "nstdb", "cinc17"], default=["nstdb", "cinc17", "ptbxl"])
    args = ap.parse_args()
    out_dir = args.out_dir.resolve()
    raw_dir = (args.raw_dir if args.raw_dir is not None else (out_dir / "raw")).resolve()
    if "nstdb" in args.tasks:
        process_nstdb(raw_dir, out_dir)
    if "cinc17" in args.tasks:
        process_cinc17(raw_dir, out_dir)
    if "ptbxl" in args.tasks:
        process_ptbxl(raw_dir, out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
