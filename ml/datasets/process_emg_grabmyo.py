#!/usr/bin/env python3
"""Preprocess PhysioNet GRABMyo v1.1.0 FULL (43 subjects x 3 sessions x 7 trials x 6 gestures)
into 4-channel block-packed 4x512 @ 500 Hz (1.024 s) frames [F1-F9, F3-F11, F5-F13, F7-F15]
+ 14-pair offline KD teacher."""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import http.client
import re
import threading
import time
from pathlib import Path

import numpy as np
from scipy.signal import butter, filtfilt, iirnotch, resample_poly, sosfiltfilt

ML_DIR = Path(__file__).resolve().parents[1]
S3_HOST = "physionet-open.s3.amazonaws.com"
GESTURES = [
    (17, 0, "Rest"),
    (11, 1, "WristExt"),
    (12, 2, "WristFlex"),
    (13, 3, "Supination"),
    (15, 4, "HandOpen"),
    (16, 5, "HandClose"),
]
CLASSES = [g[2] for g in GESTURES]
BIPOLAR_PAIRS = [
    ("F1", "F9"), ("F2", "F10"), ("F3", "F11"), ("F4", "F12"),
    ("F5", "F13"), ("F6", "F14"), ("F7", "F15"), ("F8", "F16"),
    ("W1", "W7"), ("W2", "W8"), ("W3", "W9"), ("W4", "W10"),
    ("W5", "W11"), ("W6", "W12"),
]
# 4 orthogonal forearm channels spanning flexor + extensor compartments
FOUR_CH_INDICES = [0, 2, 4, 6]  # F1-F9, F3-F11, F5-F13, F7-F15
DEFAULT_GAIN_COUNTS_PER_MV = 2000.0
ADC_MIN, ADC_MAX = -2048, 2047
SEED = 20261226
_tls = threading.local()


def _fetch_bytes(key: str, retries: int = 5) -> bytes:
    path = "/" + key.lstrip("/")
    for att in range(retries):
        try:
            conn = getattr(_tls, "conn", None)
            if conn is None:
                conn = http.client.HTTPSConnection(S3_HOST, timeout=45)
                _tls.conn = conn
            conn.request("GET", path, headers={"Connection": "keep-alive"})
            resp = conn.getresponse()
            data = resp.read()
            if resp.status == 200:
                return data
            if resp.status == 404:
                raise FileNotFoundError(key)
            raise RuntimeError(f"HTTP {resp.status} for {key}")
        except FileNotFoundError:
            raise
        except Exception:
            conn = getattr(_tls, "conn", None)
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            _tls.conn = None
            if att == retries - 1:
                raise
            time.sleep(0.8 * (att + 1))


def parse_hea(text: str):
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    h = lines[0].split()
    n_sig, fs, n_samp = int(h[1]), float(h[2]), int(h[3])
    gains, baselines, ch_map = [], [], {}
    for i, ln in enumerate(lines[1 : 1 + n_sig]):
        parts = ln.split()
        m = re.match(r"^([+-]?[\d.eE+-]+)(?:\(([+-]?\d+)\))?(?:/.*)?$", parts[2])
        gain = float(m.group(1))
        baseline = int(m.group(2)) if m.group(2) is not None else (int(parts[4]) if len(parts) > 4 else 0)
        gains.append(gain)
        baselines.append(baseline)
        ch_map[parts[-1]] = i
    return n_sig, fs, n_samp, np.array(gains, dtype=np.float64), np.array(baselines, dtype=np.float64), ch_map


def process_one_participant_session(args_tuple):
    sess, pid, cache_dir, sos_bp, b_n, a_n = args_tuple
    cache_path = cache_dir / f"s{sess}_p{pid:02d}.npz"
    if cache_path.exists():
        return sess, pid, "cached"

    t_list, y_list, tr_list = [], [], []
    for g_num, cls_idx, _ in GESTURES:
        for trial in range(1, 8):
            base_key = (
                f"grabmyo/1.1.0/Session{sess}/session{sess}_participant{pid}/"
                f"session{sess}_participant{pid}_gesture{g_num}_trial{trial}"
            )
            hea_bytes = _fetch_bytes(base_key + ".hea")
            dat_bytes = _fetch_bytes(base_key + ".dat")
            n_sig, _, n_samp, gains, baselines, ch_map = parse_hea(hea_bytes.decode("utf-8", errors="ignore"))
            raw = np.frombuffer(dat_bytes, dtype="<i2")[: n_sig * n_samp].reshape(n_samp, n_sig).T.astype(np.float64)
            bip = np.empty((len(BIPOLAR_PAIRS), n_samp), dtype=np.float64)
            for pi, (a, b) in enumerate(BIPOLAR_PAIRS):
                ia, ib = ch_map[a], ch_map[b]
                bip[pi] = (raw[ia] - baselines[ia]) / gains[ia] - (raw[ib] - baselines[ib]) / gains[ib]
            bip = filtfilt(b_n, a_n, sosfiltfilt(sos_bp, bip, axis=-1), axis=-1)
            bip1k = resample_poly(bip, up=125, down=256, axis=-1)
            start = (bip1k.shape[-1] - 4096) // 2
            for w_off in (0, 2048):
                w = bip1k[:, start + w_off : start + w_off + 2048]
                w = w - np.mean(w, axis=-1, keepdims=True)
                t_list.append(w.astype(np.float16))
                y_list.append(cls_idx)
                tr_list.append(trial)

    np.savez(
        cache_path,
        teacher=np.stack(t_list, axis=0),
        y=np.array(y_list, dtype=np.int8),
        trial=np.array(tr_list, dtype=np.int8),
    )
    return sess, pid, "ok"


def assemble_splits(cache_dir: Path, out_dir: Path, gain: float = DEFAULT_GAIN_COUNTS_PER_MV) -> None:
    """Pack centered 1.024 s (512 samples @ 500 Hz) of 4 forearm channels into 2048 int16 + 14-ch teacher."""
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(SEED)
    perm = rng.permutation(np.arange(1, 44, dtype=np.int32))
    split_pids = {
        "train": sorted(int(x) for x in perm[:30]),
        "val": sorted(int(x) for x in perm[30:36]),
        "test": sorted(int(x) for x in perm[36:]),
    }

    for sp, sp_pids in split_pids.items():
        ts, ys, ps, ss, trs = [], [], [], [], []
        for pid in sp_pids:
            for sess in (1, 2, 3):
                d = np.load(cache_dir / f"s{sess}_p{pid:02d}.npz")
                y_arr = d["y"].astype(np.int64)
                ts.append(d["teacher"])
                ys.append(y_arr)
                ps.append(np.full(len(y_arr), pid, dtype=np.int32))
                ss.append(np.full(len(y_arr), sess, dtype=np.int8))
                trs.append(d["trial"].astype(np.int8))
        t_out = np.concatenate(ts, axis=0)  # (N, 14, 2048) @ 1000 Hz
        # Centered 1.024 s (samples 512..1536 @ 1000 Hz -> ::2 -> 512 samples @ 500 Hz) x 4 channels -> (N, 2048)
        ch4 = t_out[:, FOUR_CH_INDICES, 512:1536:2].astype(np.float64)
        ch4 = ch4 - np.mean(ch4, axis=-1, keepdims=True)
        x_out = np.clip(np.rint(ch4 * gain), ADC_MIN, ADC_MAX).astype(np.int16).reshape(len(t_out), 2048)

        # Teacher matched to centered 1.024 s @ 500 Hz (14, 512) -> compact & aligned!
        t_500 = t_out[:, :, 512:1536:2].astype(np.float16)

        np.save(out_dir / f"emg_{sp}_x.npy", x_out)
        np.save(out_dir / f"emg_{sp}_teacher.npy", t_500)
        np.save(out_dir / f"emg_{sp}_y.npy", np.concatenate(ys, axis=0))
        np.save(out_dir / f"emg_{sp}_pid.npy", np.concatenate(ps, axis=0))
        np.save(out_dir / f"emg_{sp}_session.npy", np.concatenate(ss, axis=0))
        np.save(out_dir / f"emg_{sp}_trial.npy", np.concatenate(trs, axis=0))
        print(f"[EMG 4-ch:{sp}] {x_out.shape} (subjects={len(sp_pids)})", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", type=Path, default=ML_DIR / "data" / "real")
    ap.add_argument("--raw-dir", type=Path, default=None)
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--gain", type=float, default=DEFAULT_GAIN_COUNTS_PER_MV)
    ap.add_argument("--assemble-only", action="store_true")
    args = ap.parse_args()

    out_dir = args.out_dir.resolve()
    raw_dir = (args.raw_dir if args.raw_dir is not None else (out_dir / "raw")).resolve()
    cache_dir = raw_dir / "grabmyo_parsed"
    cache_dir.mkdir(parents=True, exist_ok=True)

    if not args.assemble_only:
        sos_bp = butter(4, [20.0, 450.0], btype="bandpass", fs=2048.0, output="sos")
        b_n, a_n = iirnotch(60.0, Q=30.0, fs=2048.0)
        jobs = [(s, p, cache_dir, sos_bp, b_n, a_n) for s in (1, 2, 3) for p in range(1, 44)]
        with cf.ThreadPoolExecutor(max_workers=args.workers) as ex:
            for fut in cf.as_completed([ex.submit(process_one_participant_session, j) for j in jobs]):
                fut.result()

    assemble_splits(cache_dir, out_dir, args.gain)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
