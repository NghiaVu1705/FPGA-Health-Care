#!/usr/bin/env python3
"""Process Unified Multi-Hospital ECG (ecg-arrhythmia v1.0.0 + PTB-XL v1.0.3 @ 250 Hz, 5-class rhythm),
MIT-BIH NSTDB @ 250 Hz, and 100% Zero-Shot External AliveCor CinC 2017 (REFERENCE-v3.csv, 1-win & 2-win + OOD)."""

from __future__ import annotations

import argparse
import ast
import csv
import io
import json
import re
import sys
import time
import urllib.request
import zipfile
from collections import Counter
from pathlib import Path

import numpy as np
from scipy.io import loadmat
from scipy.signal import butter, filtfilt, iirnotch, resample_poly, sosfiltfilt

ML_DIR = Path(__file__).resolve().parents[1]
if str(ML_DIR) not in sys.path:
    sys.path.insert(0, str(ML_DIR))

from common.ae350_decoders import pan_tompkins_features  # noqa: E402
from preprocess import stft_transform  # noqa: E402

S3_BASE = "https://physionet-open.s3.amazonaws.com"
CLASSES = ["SR", "AFIB_AFL", "SBRAD", "STACH_SVT", "ECTOPIC_ARR"]
CLS_TO_IDX = {c: i for i, c in enumerate(CLASSES)}
ECG_GAIN_COUNTS_PER_MV = 500.0
ADC_MIN, ADC_MAX = -2048, 2047
BLACKLIST_ARR = {"JS01052"}

# Exact SNOMED-CT mapping for ecg-arrhythmia v1.0.0 (forensically verified)
AFIB_CODES = {"164889003", "164890007"}
TACH_CODES = {"427084000", "426761007", "713422000", "233896004", "233897008"}
BRAD_CODES = {"426177001"}
ECTOPIC_CODES = {
    "17338001", "427172004",  # VPB / PVC
    "284470004", "63593006",  # APB / PAC / SVPB
    "10370003",               # PACE
    "11157007", "251173003", "251180001",
    "75532003", "426995002", "251164006",
    "195042002", "54016002", "28189009", "27885002", "233917008",
    "195101003",
}
SR_CODES = {"426783006", "427393009"}


def assign_ptbxl_rhythm(scp_dict: dict[str, float]) -> int | None:
    codes = {k for k, v in scp_dict.items() if float(v) >= 0.0}
    if "AFIB" in codes or "AFLT" in codes:
        return 1
    if "SVTAC" in codes or "PSVT" in codes or "STACH" in codes:
        return 3
    if "SBRAD" in codes:
        return 2
    if codes & {"PVC", "PAC", "BIGU", "TRIGU", "SVARR", "PACE"}:
        return 4
    if "SR" in codes or "SARRH" in codes:
        return 0
    return None


def assign_snomed_rhythm(dx_set: set[str]) -> int | None:
    if dx_set & AFIB_CODES:
        return 1
    if dx_set & TACH_CODES:
        return 3
    if dx_set & BRAD_CODES:
        return 2
    if dx_set & ECTOPIC_CODES:
        return 4
    if dx_set & SR_CODES:
        return 0
    return None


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


def process_unified_ecg(
    ptbxl_zip: Path,
    arr_zip: Path,
    out_dir: Path,
    *,
    build_l1_specs: bool = True,
) -> dict:
    """Assemble unified multi-hospital 250 Hz (8.192 s) ECG splits (PTB-XL + ecg-arrhythmia) + 12-lead KD teacher."""
    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    sos_bp, b_n, a_n = make_ecg_filters(500.0)
    # 250 Hz 2048-sample centered window from 2500-sample (10 s) 250 Hz recording: [226:2274]
    sl250 = slice(226, 2274)

    # ── 1. PTB-XL v1.0.3 (Germany, official patient-disjoint strat_fold 1-8/9/10) ──
    ptb_splits: dict[str, dict[str, np.ndarray]] = {}
    with zipfile.ZipFile(ptbxl_zip, "r") as zf:
        names_set = set(zf.namelist())
        prefix = "ptb-xl-a-large-publicly-available-electrocardiography-dataset-1.0.3/"
        if prefix + "ptbxl_database.csv" not in names_set:
            cand = [n for n in names_set if n.endswith("ptbxl_database.csv")]
            prefix = cand[0][: -len("ptbxl_database.csv")]

        recs_by_sp: dict[str, list] = {"train": [], "val": [], "test": []}
        with zf.open(prefix + "ptbxl_database.csv") as f:
            for row in csv.DictReader(io.TextIOWrapper(f, encoding="utf-8")):
                scp = ast.literal_eval(row["scp_codes"])
                cls = assign_ptbxl_rhythm(scp)
                if cls is None:
                    continue
                fold = int(row["strat_fold"])
                sp = "train" if 1 <= fold <= 8 else ("val" if fold == 9 else "test")
                recs_by_sp[sp].append((int(row["ecg_id"]), int(float(row["patient_id"])), row["filename_hr"], cls))

        for sp in ("train", "val", "test"):
            recs = recs_by_sp[sp]
            n = len(recs)
            x2 = np.empty((n, 2048), dtype=np.int16)
            x1 = np.empty((n, 2048), dtype=np.int16)
            t12 = np.empty((n, 12, 512), dtype=np.float16)
            rr2 = np.empty((n, 12), dtype=np.float32)
            rr1 = np.empty((n, 12), dtype=np.float32)
            y = np.empty((n,), dtype=np.int64)
            pid = np.empty((n,), dtype=np.int32)
            for i, (_, p_id, fn_hr, cls) in enumerate(recs):
                hea_txt = zf.read(prefix + fn_hr + ".hea").decode("utf-8", errors="ignore")
                dat_bytes = zf.read(prefix + fn_hr + ".dat")
                n_sig, _, n_samp, _, gains, baselines, ch_names = parse_wfdb_hea(hea_txt)
                mv12 = decode_wfdb_dat16(dat_bytes, n_sig, n_samp, gains, baselines)
                mv12_f = filter_ecg(mv12, sos_bp, b_n, a_n, axis=-1)
                mv12_250 = mv12_f[:, ::2][:, sl250]  # (12, 2048) @ 250 Hz
                l1_idx = ch_names.index("I") if "I" in ch_names else 0
                l2_idx = ch_names.index("II") if "II" in ch_names else 1
                w2, _ = to_fixed_int16(mv12_250[l2_idx], ECG_GAIN_COUNTS_PER_MV)
                w1, _ = to_fixed_int16(mv12_250[l1_idx], ECG_GAIN_COUNTS_PER_MV)
                x2[i] = w2
                x1[i] = w1
                rr2[i] = pan_tompkins_features(w2, 250.0)
                rr1[i] = pan_tompkins_features(w1, 250.0)
                t_win = mv12_250 - np.mean(mv12_250, axis=-1, keepdims=True)
                t12[i] = np.clip(t_win[:, ::4], -20.0, 20.0).astype(np.float16)  # (12, 512) @ 62.5 Hz
                y[i] = cls
                pid[i] = p_id
            ptb_splits[sp] = {"x2": x2, "x1": x1, "t12": t12, "rr2": rr2, "rr1": rr1, "y": y, "pid": pid}
            print(f"[PTB-XL:{sp}] processed {n} records ({time.time() - t0:.1f}s)", flush=True)

    # ── 2. ecg-arrhythmia v1.0.0 (China: Chapman-Shaoxing + Ningbo, 80/10/10 stratified) ──
    arr_splits: dict[str, dict[str, np.ndarray]] = {}
    with zipfile.ZipFile(arr_zip, "r") as zf:
        hea_names = sorted(n for n in zf.namelist() if n.endswith(".hea"))
        entries = []
        for hn in hea_names:
            rid = Path(hn).stem
            if rid in BLACKLIST_ARR:
                continue
            txt = zf.read(hn).decode("utf-8", errors="ignore")
            dx_set = set()
            for ln in txt.splitlines():
                if ln.startswith("#Dx:"):
                    for tok in ln[4:].strip().split(","):
                        tok = tok.strip()
                        if tok:
                            dx_set.add(tok)
            cls = assign_snomed_rhythm(dx_set)
            if cls is None:
                continue
            entries.append((rid, hn, hn[:-4] + ".mat", cls))

        rng = np.random.default_rng(20261226)
        split_idx: dict[str, list[int]] = {"train": [], "val": [], "test": []}
        for c in range(5):
            c_idx = [i for i, e in enumerate(entries) if e[3] == c]
            perm = rng.permutation(c_idx)
            n_val = int(round(0.10 * len(perm)))
            n_te = int(round(0.10 * len(perm)))
            split_idx["val"].extend(perm[:n_val].tolist())
            split_idx["test"].extend(perm[n_val : n_val + n_te].tolist())
            split_idx["train"].extend(perm[n_val + n_te :].tolist())

        for sp in ("train", "val", "test"):
            idxs = sorted(split_idx[sp])
            x2_l, x1_l, t12_l, rr2_l, rr1_l, y_l, pid_l = [], [], [], [], [], [], []
            for gi in idxs:
                rid, hn, mn, cls = entries[gi]
                try:
                    hea_txt = zf.read(hn).decode("utf-8", errors="ignore")
                    _, fs, _, _, gains, baselines, ch_names = parse_wfdb_hea(hea_txt)
                    val = loadmat(io.BytesIO(zf.read(mn)))["val"].astype(np.float64)
                    if val.shape[0] != 12 or val.shape[1] < 4548 or abs(fs - 500.0) > 1.0:
                        continue
                    mv12 = (val - baselines[:, None]) / gains[:, None]
                    if not np.all(np.isfinite(mv12)):
                        continue
                    mv12_f = filter_ecg(mv12, sos_bp, b_n, a_n, axis=-1)
                    mv12_250 = mv12_f[:, ::2][:, sl250]
                    l1_idx = ch_names.index("I") if "I" in ch_names else 0
                    l2_idx = ch_names.index("II") if "II" in ch_names else 1
                    w2, _ = to_fixed_int16(mv12_250[l2_idx], ECG_GAIN_COUNTS_PER_MV)
                    w1, _ = to_fixed_int16(mv12_250[l1_idx], ECG_GAIN_COUNTS_PER_MV)
                    if np.std(w2.astype(np.float64)) < 1e-3 or np.std(w1.astype(np.float64)) < 1e-3:
                        continue
                    x2_l.append(w2)
                    x1_l.append(w1)
                    rr2_l.append(pan_tompkins_features(w2, 250.0))
                    rr1_l.append(pan_tompkins_features(w1, 250.0))
                    t_win = mv12_250 - np.mean(mv12_250, axis=-1, keepdims=True)
                    t12_l.append(np.clip(t_win[:, ::4], -20.0, 20.0).astype(np.float16))
                    y_l.append(cls)
                    pid_l.append(1_000_000 + gi)
                except Exception:
                    continue
            arr_splits[sp] = {
                "x2": np.stack(x2_l, axis=0),
                "x1": np.stack(x1_l, axis=0),
                "t12": np.stack(t12_l, axis=0),
                "rr2": np.stack(rr2_l, axis=0),
                "rr1": np.stack(rr1_l, axis=0),
                "y": np.array(y_l, dtype=np.int64),
                "pid": np.array(pid_l, dtype=np.int32),
            }
            print(f"[ecg-arrhythmia:{sp}] processed {len(y_l)} records ({time.time() - t0:.1f}s)", flush=True)

    # ── 3. Concatenate Unified Multi-Hospital Splits (cohort 0=PTB-XL, 1=ecg-arrhythmia) ──
    ham, tw = stft_transform.load_roms()
    summary: dict[str, object] = {}
    for sp in ("train", "val", "test"):
        p, a = ptb_splits[sp], arr_splits[sp]
        x2 = np.concatenate([p["x2"], a["x2"]], axis=0)
        x1 = np.concatenate([p["x1"], a["x1"]], axis=0)
        t12 = np.concatenate([p["t12"], a["t12"]], axis=0)
        rr2 = np.concatenate([p["rr2"], a["rr2"]], axis=0)
        rr1 = np.concatenate([p["rr1"], a["rr1"]], axis=0)
        y = np.concatenate([p["y"], a["y"]], axis=0)
        pid = np.concatenate([p["pid"], a["pid"]], axis=0)
        coh = np.concatenate([np.zeros(len(p["y"]), dtype=np.int8), np.ones(len(a["y"]), dtype=np.int8)], axis=0)

        np.save(out_dir / f"ecg_{sp}_x.npy", x2)
        np.save(out_dir / f"ecg_{sp}_x_l1.npy", x1)
        np.save(out_dir / f"ecg_{sp}_teacher.npy", t12)
        np.save(out_dir / f"ecg_{sp}_rr.npy", rr2)
        np.save(out_dir / f"ecg_{sp}_rr_l1.npy", rr1)
        np.save(out_dir / f"ecg_{sp}_y.npy", y)
        np.save(out_dir / f"ecg_{sp}_pid.npy", pid)
        np.save(out_dir / f"ecg_{sp}_cohort.npy", coh)
        if build_l1_specs and sp == "train":
            sp1 = stft_transform.spectrogram_batch(x1, ham, tw)
            np.save(out_dir / f"ecg_{sp}_spec_l1.npy", sp1)

        summary[sp] = {
            "total": int(len(y)),
            "ptbxl": int(len(p["y"])),
            "ecg_arrhythmia": int(len(a["y"])),
            "class_counts": {CLASSES[k]: int(np.sum(y == k)) for k in range(5)},
        }

    summary["elapsed_s"] = round(time.time() - t0, 1)
    print(f"[ECG Unified] Done in {summary['elapsed_s']}s: {json.dumps(summary)}", flush=True)
    return summary


def process_nstdb_250hz(raw_dir: Path, out_dir: Path) -> dict:
    """Resample MIT-BIH NSTDB (bw, ma, em) to exact 250 Hz matching ECG."""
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
        # 360 Hz -> 250 Hz exact: up=25, down=36
        mv250 = resample_poly(mv, up=25, down=36, axis=-1).astype(np.float32)
        np.save(out_dir / f"nstdb_noise_{ch}.npy", mv250)
        out_meta[ch] = {"shape": list(mv250.shape), "fs_native": fs, "fs_hz": 250, "units": "mV"}
    return out_meta


def process_cinc17_250hz(cinc_zip: Path, ref_v3_csv: Path, out_dir: Path, eval_cache_dir: Path) -> dict:
    """Process all 8,528 AliveCor CinC 2017 recordings @ 250 Hz (1-win + 2-win + '~' OOD)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    eval_cache_dir.mkdir(parents=True, exist_ok=True)
    sos_bp = butter(3, [0.5, 45.0], btype="bandpass", fs=250.0, output="sos")
    labels = {}
    for ln in ref_v3_csv.read_text(encoding="utf-8").splitlines():
        p = ln.strip().split(",")
        if len(p) == 2:
            labels[p[0].strip()] = p[1].strip()
    rids = sorted(labels.keys())
    lbl_map = {"N": 0, "A": 1, "O": 2, "~": 3}

    n = len(rids)
    w1 = np.zeros((n, 2048), dtype=np.int16)
    w2 = np.zeros((n, 2048), dtype=np.int16)
    w_center = np.zeros((n, 2048), dtype=np.int16)
    rr_center = np.zeros((n, 12), dtype=np.float32)
    rr_2win = np.zeros((n, 12), dtype=np.float32)
    y_cinc = np.array([lbl_map[labels[r]] for r in rids], dtype=np.int8)

    with zipfile.ZipFile(cinc_zip, "r") as zf:
        ref_name = [nm for nm in zf.namelist() if nm.endswith("REFERENCE.csv")][0]
        pfx = ref_name[: -len("REFERENCE.csv")]
        for i, rid in enumerate(rids):
            hea_txt = zf.read(f"{pfx}{rid}.hea").decode("utf-8", errors="ignore")
            _, _, _, _, gains, baselines, _ = parse_wfdb_hea(hea_txt)
            val = loadmat(io.BytesIO(zf.read(f"{pfx}{rid}.mat")))["val"].squeeze().astype(np.float64)
            # 300 Hz -> 250 Hz exact: up=5, down=6
            mv250 = sosfiltfilt(sos_bp, resample_poly((val - baselines[0]) / gains[0], up=5, down=6))
            L = len(mv250)
            if L >= 2048:
                c0 = (L - 2048) // 2
                seg_c = mv250[c0 : c0 + 2048]
            else:
                seg_c = np.pad(mv250, (0, 2048 - L))
            if L >= 4096:
                s0 = (L - 4096) // 2
                seg1, seg2 = mv250[s0 : s0 + 2048], mv250[s0 + 2048 : s0 + 4096]
            elif L >= 2048:
                seg1, seg2 = mv250[:2048], mv250[-2048:]
            else:
                seg1 = seg_c
                seg2 = seg_c
            w_center[i], _ = to_fixed_int16(seg_c, ECG_GAIN_COUNTS_PER_MV)
            w1[i], _ = to_fixed_int16(seg1, ECG_GAIN_COUNTS_PER_MV)
            w2[i], _ = to_fixed_int16(seg2, ECG_GAIN_COUNTS_PER_MV)
            rr_center[i] = pan_tompkins_features(w_center[i], 250.0)
            rr_2win[i] = 0.5 * (pan_tompkins_features(w1[i], 250.0) + pan_tompkins_features(w2[i], 250.0))

    ham, tw = stft_transform.load_roms()
    s_center = stft_transform.spectrogram_batch(w_center, ham, tw)
    s1 = stft_transform.spectrogram_batch(w1, ham, tw)
    s2 = stft_transform.spectrogram_batch(w2, ham, tw)

    noisy_mask = y_cinc == 3
    np.save(out_dir / "cinc17_real_noisy_ood.npy", w_center[noisy_mask])
    np.save(out_dir / "cinc17_real_noisy_ids.npy", np.array([rids[i] for i in np.flatnonzero(noisy_mask)]))
    np.savez_compressed(
        eval_cache_dir / "cinc17_eval_250hz.npz",
        rids=np.array(rids),
        y=y_cinc,
        w_center=w_center,
        s_center=s_center,
        rr_center=rr_center,
        w1=w1,
        w2=w2,
        s1=s1,
        s2=s2,
        rr_2win=rr_2win,
    )
    return {"total": n, "counts": dict(Counter(labels.values())), "n_noisy": int(np.sum(noisy_mask))}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", type=Path, default=ML_DIR / "data" / "real")
    ap.add_argument("--ptbxl-zip", type=Path, required=True)
    ap.add_argument("--arr-zip", type=Path, required=True)
    ap.add_argument("--cinc-zip", type=Path, required=True)
    ap.add_argument("--cinc-ref-v3", type=Path, required=True)
    ap.add_argument("--nstdb-raw-dir", type=Path, required=True)
    ap.add_argument("--eval-cache-dir", type=Path, required=True)
    args = ap.parse_args()

    process_nstdb_250hz(args.nstdb_raw_dir.resolve(), args.out_dir.resolve())
    process_cinc17_250hz(args.cinc_zip.resolve(), args.cinc_ref_v3.resolve(), args.out_dir.resolve(), args.eval_cache_dir.resolve())
    process_unified_ecg(args.ptbxl_zip.resolve(), args.arr_zip.resolve(), args.out_dir.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
