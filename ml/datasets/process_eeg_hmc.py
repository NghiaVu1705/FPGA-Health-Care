#!/usr/bin/env python3
"""Download & preprocess PhysioNet HMC Sleep Staging v1.1 (CC BY 4.0, 256 Hz native, 4-ch KD teacher)."""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import http.client
import time
from pathlib import Path

import numpy as np
from scipy.signal import butter, filtfilt, iirnotch, sosfiltfilt

ML_DIR = Path(__file__).resolve().parents[1]
S3_HOST = "physionet-open.s3.amazonaws.com"
EEG_CH_NAMES = ["EEG F4-M1", "EEG C4-M1", "EEG O2-M1", "EEG C3-M2"]
STAGE_MAP = {
    "Sleep stage W": 0,
    "Sleep stage N1": 1,
    "Sleep stage N2": 2,
    "Sleep stage N3": 3,
    "Sleep stage R": 4,
}
CLASSES = ["W", "N1", "N2", "N3", "REM"]
EEG_GAIN_COUNTS_PER_UV = 10.0
ADC_MIN, ADC_MAX = -2048, 2047
WIN_SAMPLES = 2048
SEED = 20261226


def parse_edf_eeg(edf_bytes: bytes, target_channels=EEG_CH_NAMES):
    n_bytes_hdr = int(edf_bytes[184:192].decode("ascii").strip())
    n_records = int(edf_bytes[236:244].decode("ascii").strip())
    dur_rec = float(edf_bytes[244:252].decode("ascii").strip())
    ns = int(edf_bytes[252:256].decode("ascii").strip())

    off = 256
    labels = [edf_bytes[off + 16 * i : off + 16 * (i + 1)].decode("latin1").strip() for i in range(ns)]
    off += 16 * ns + 80 * ns
    units = [edf_bytes[off + 8 * i : off + 8 * (i + 1)].decode("latin1").strip() for i in range(ns)]
    off += 8 * ns
    pmin = np.array([float(edf_bytes[off + 8 * i : off + 8 * (i + 1)].decode("ascii").strip()) for i in range(ns)])
    off += 8 * ns
    pmax = np.array([float(edf_bytes[off + 8 * i : off + 8 * (i + 1)].decode("ascii").strip()) for i in range(ns)])
    off += 8 * ns
    dmin = np.array([float(edf_bytes[off + 8 * i : off + 8 * (i + 1)].decode("ascii").strip()) for i in range(ns)])
    off += 8 * ns
    dmax = np.array([float(edf_bytes[off + 8 * i : off + 8 * (i + 1)].decode("ascii").strip()) for i in range(ns)])
    off += 8 * ns + 80 * ns
    samps = np.array([int(edf_bytes[off + 8 * i : off + 8 * (i + 1)].decode("ascii").strip()) for i in range(ns)])

    ch_indices = []
    for t in target_channels:
        if t in labels:
            ch_indices.append(labels.index(t))
        elif t.replace("-M", "-A") in labels:
            ch_indices.append(labels.index(t.replace("-M", "-A")))
        else:
            raise ValueError(f"Channel {t} not found in {labels}")

    fs_list = [samps[i] / dur_rec for i in ch_indices]
    assert all(abs(f - 256.0) < 1e-3 for f in fs_list), f"Unexpected fs: {fs_list}"

    rec_samps_total = int(samps.sum())
    data = np.frombuffer(edf_bytes, dtype="<i2", offset=n_bytes_hdr)
    expected = n_records * rec_samps_total
    if data.size < expected:
        n_records = data.size // rec_samps_total
        expected = n_records * rec_samps_total
    data = data[:expected].reshape(n_records, rec_samps_total)

    starts = np.zeros(ns, dtype=np.int64)
    starts[1:] = np.cumsum(samps[:-1])
    out = np.empty((len(ch_indices), n_records * samps[ch_indices[0]]), dtype=np.float64)
    for k, ci in enumerate(ch_indices):
        raw_ch = data[:, starts[ci] : starts[ci] + samps[ci]].reshape(-1).astype(np.float64)
        scale = (pmax[ci] - pmin[ci]) / (dmax[ci] - dmin[ci])
        uv = (raw_ch - dmin[ci]) * scale + pmin[ci]
        if units[ci].lower() == "mv":
            uv *= 1000.0
        elif units[ci].lower() == "v":
            uv *= 1e6
        out[k] = uv
    return out, 256.0


def parse_scoring_txt(txt: str):
    epochs = []
    for line in txt.splitlines():
        line = line.strip()
        if not line or line.startswith("Date"):
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 5 and parts[4] in STAGE_MAP and float(parts[3]) >= 29.0:
            epochs.append((float(parts[2]), float(parts[3]), STAGE_MAP[parts[4]]))
    return epochs


def fetch_url(path: str, retries: int = 4) -> bytes:
    for att in range(retries):
        conn = None
        try:
            conn = http.client.HTTPSConnection(S3_HOST, timeout=45)
            conn.request("GET", "/" + path.lstrip("/"))
            resp = conn.getresponse()
            if resp.status == 200:
                return resp.read()
            if resp.status == 404:
                raise FileNotFoundError(path)
            raise RuntimeError(f"HTTP {resp.status} for {path}")
        except FileNotFoundError:
            raise
        except Exception:
            if att == retries - 1:
                raise
            time.sleep(1.0 * (att + 1))
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass


def process_one_patient(pid_num: int, cache_dir: Path, sos_bp, b_n, a_n):
    pid_str = f"SN{pid_num:03d}"
    cache_path = cache_dir / f"{pid_str}.npz"
    if cache_path.exists():
        return pid_str, "cached"

    base_key = f"hmc-sleep-staging/1.1/recordings/{pid_str}"
    try:
        txt_bytes = fetch_url(f"{base_key}_sleepscoring.txt")
    except FileNotFoundError:
        return pid_str, "missing"
    epochs = parse_scoring_txt(txt_bytes.decode("utf-8", errors="ignore"))
    if len(epochs) < 50:
        return pid_str, "skip_few_epochs"

    edf_bytes = fetch_url(f"{base_key}.edf")
    uv4, _ = parse_edf_eeg(edf_bytes)
    del edf_bytes
    uv4_f = filtfilt(b_n, a_n, sosfiltfilt(sos_bp, uv4, axis=-1), axis=-1)
    del uv4

    n_tot = uv4_f.shape[1]
    t_list, y_list = [], []
    offset_samp = int(11.0 * 256)
    for onset, _, lbl in epochs:
        s0 = int(round(onset * 256)) + offset_samp
        s1 = s0 + WIN_SAMPLES
        if 0 <= s0 and s1 <= n_tot:
            seg = uv4_f[:, s0:s1]
            if np.all(np.isfinite(seg)):
                seg = seg - np.mean(seg, axis=-1, keepdims=True)
                if np.std(seg[1]) >= 0.5:
                    t_list.append(seg)
                    y_list.append(lbl)
    if not t_list:
        return pid_str, "skip_empty"
    np.savez(
        cache_path,
        teacher=np.clip(np.stack(t_list, axis=0), -500.0, 500.0).astype(np.float16),
        y=np.array(y_list, dtype=np.int8),
    )
    return pid_str, "ok"


def assemble_splits(cache_dir: Path, out_dir: Path, target_patients: int, max_train: int, max_eval: int) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    npz_files = sorted(cache_dir.glob("SN*.npz"))
    if target_patients and len(npz_files) > target_patients:
        npz_files = npz_files[:target_patients]
    n_pats = len(npz_files)
    assert n_pats >= 30, f"Too few HMC patients parsed: {n_pats}"

    rng = np.random.default_rng(SEED)
    perm = rng.permutation(n_pats)
    n_val = max(10, int(round(0.15 * n_pats)))
    n_test = max(10, int(round(0.15 * n_pats)))
    n_train = n_pats - n_val - n_test

    split_files = {
        "train": sorted(npz_files[i] for i in perm[:n_train]),
        "val": sorted(npz_files[i] for i in perm[n_train : n_train + n_val]),
        "test": sorted(npz_files[i] for i in perm[n_train + n_val :]),
    }

    for sp, files in split_files.items():
        cap = max_train if sp == "train" else max_eval
        xs, ts, ys, ps = [], [], [], []
        for fp in files:
            pid = int(fp.stem[2:])
            d = np.load(fp)
            t_all = d["teacher"]
            y_all = d["y"].astype(np.int64)
            if cap > 0 and len(y_all) > cap:
                idx = np.linspace(0, len(y_all) - 1, cap, dtype=np.int64)
                t_sel, y_sel = t_all[idx], y_all[idx]
            else:
                t_sel, y_sel = t_all, y_all
            scaled = np.rint(t_sel[:, 1, :].astype(np.float64) * EEG_GAIN_COUNTS_PER_UV)
            xs.append(np.clip(scaled, ADC_MIN, ADC_MAX).astype(np.int16))
            ts.append(t_sel)
            ys.append(y_sel)
            ps.append(np.full(len(y_sel), pid, dtype=np.int32))

        np.save(out_dir / f"eeg_{sp}_x.npy", np.concatenate(xs, axis=0))
        np.save(out_dir / f"eeg_{sp}_teacher.npy", np.concatenate(ts, axis=0))
        np.save(out_dir / f"eeg_{sp}_y.npy", np.concatenate(ys, axis=0))
        np.save(out_dir / f"eeg_{sp}_pid.npy", np.concatenate(ps, axis=0))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", type=Path, default=ML_DIR / "data" / "real")
    ap.add_argument("--raw-dir", type=Path, default=None)
    ap.add_argument("--max-patients", type=int, default=90)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--max-win-train", type=int, default=250)
    ap.add_argument("--max-win-eval", type=int, default=200)
    ap.add_argument("--assemble-only", action="store_true")
    args = ap.parse_args()

    out_dir = args.out_dir.resolve()
    raw_dir = (args.raw_dir if args.raw_dir is not None else (out_dir / "raw")).resolve()
    cache_dir = raw_dir / "hmc_parsed"
    cache_dir.mkdir(parents=True, exist_ok=True)

    if not args.assemble_only:
        sos_bp = butter(4, [0.5, 40.0], btype="bandpass", fs=256.0, output="sos")
        b_n, a_n = iirnotch(50.0, Q=30.0, fs=256.0)
        cand_ids = list(range(1, 155))
        with cf.ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = [ex.submit(process_one_patient, pid, cache_dir, sos_bp, b_n, a_n) for pid in cand_ids]
            for fut in cf.as_completed(futs):
                fut.result()

    assemble_splits(cache_dir, out_dir, args.max_patients, args.max_win_train, args.max_win_eval)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
