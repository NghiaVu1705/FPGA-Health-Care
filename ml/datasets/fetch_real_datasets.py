"""Download and preprocess real open-access PhysioNet datasets (ECG, EEG, EMG).

Fetches directly from ``physionet-open.s3.amazonaws.com`` with zero authentication
and zero extra Python dependencies beyond stdlib + numpy + scipy.  Produces
strictly patient-disjoint ``train``/``val``/``test`` splits formatted as raw
2048-sample ``int16`` windows (``*_x.npy``) within the FPGA 12-bit signed ADC
envelope ``[-2048, 2047]``, class labels (``*_y.npy``), patient/subject IDs
(``*_pid.npy``), and bit-exact 32x32 ``uint8`` STFT spectrograms (``*_spec.npy``)
produced by ``ml/preprocess/stft_transform.py``.

Datasets:
    - ECG: PhysioNet ``ptb-xl`` v1.0.3 (CC BY 4.0, 500 Hz native, Lead II,
           official patient-disjoint ``strat_fold`` 1-8 / 9 / 10, 5 clinical
           superclasses NORM/MI/STTC/CD/HYP + slot 5 RESERVED)
    - EEG: PhysioNet ``eegmmidb`` v1.0.0 (ODC-By v1.0, 160 Hz -> 256 Hz via
           ``resample_poly(8, 5)``, channel Cz, 30 clean subjects 20/5/5,
           6 physiological tasks: R01..R06)
    - EMG: PhysioNet ``grabmyo`` v1.1.0 (CC BY 4.0, 2048 Hz -> 1000 Hz via
           ``resample_poly(125, 256)``, bipolar forearm F1-F9 in physical mV,
           43 participants 30/6/7, 6 forearm/hand gestures: g11..g16, trials 1..2)
"""

from __future__ import annotations

import argparse
import ast
import csv
import hashlib
import json
import os
import random
import sys
import time
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from pathlib import Path

import numpy as np
from scipy.signal import butter, iirnotch, resample_poly, sosfiltfilt, tf2sos

# ── Constants ─────────────────────────────────────────────────────────────────
SEED = 20261226
N_SAMPLES = 2048
S3_BASE = "https://physionet-open.s3.amazonaws.com"
ADC_12BIT_MIN = -2048
ADC_12BIT_MAX = 2047
ADC_TARGET_P995 = 1750.0

ML_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = ML_DIR.parent

ECG_ACTIVE_CLASSES = ["NORM", "MI", "STTC", "CD", "HYP"]
ECG_CLASSES = ["NORM", "MI", "STTC", "CD", "HYP", "RESERVED"]
EEG_CLASSES = [
    "EyesOpen",
    "EyesClosed",
    "FistExec",
    "FistImag",
    "FeetExec",
    "FeetImag",
]
EEG_RUNS = ["R01", "R02", "R03", "R04", "R05", "R06"]
EEG_EXCLUDED = {"S038", "S088", "S089", "S092", "S100", "S104"}

EMG_CLASSES = [
    "WristExt",
    "WristFlex",
    "Supination",
    "Pronation",
    "HandOpen",
    "HandClose",
]
EMG_GESTURES = [11, 12, 13, 14, 15, 16]

FS_TARGET = {"ecg": 500, "eeg": 256, "emg": 1000}


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _find_stft_module(repo_root: Path | None):
    candidates = []
    if repo_root is not None:
        candidates.append(repo_root)
    candidates.append(REPO_ROOT)
    for root in candidates:
        stft_path = root / "ml" / "preprocess" / "stft_transform.py"
        if stft_path.exists():
            ml_path = str(root / "ml")
            if ml_path not in sys.path:
                sys.path.insert(0, ml_path)
            from preprocess import stft_transform

            return stft_transform
    raise FileNotFoundError("Could not locate ml/preprocess/stft_transform.py in repo root.")


# ── Download helpers ──────────────────────────────────────────────────────────
def _download_one(url: str, dest: Path, retries: int = 4, timeout: int = 45) -> tuple[Path, int, bool]:
    """Download ``url`` to ``dest`` atomically, skipping non-empty cached files."""
    if dest.exists() and dest.stat().st_size > 0:
        return dest, dest.stat().st_size, False
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "HealthCare-System-DatasetFetcher/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()
            if not data:
                raise RuntimeError(f"Empty response for {url}")
            tmp.write_bytes(data)
            tmp.replace(dest)
            return dest, len(data), True
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            time.sleep(0.5 * (2**attempt))
    raise RuntimeError(f"Failed downloading {url} after {retries} attempts: {last_err}")


def _download_batch(jobs: list[tuple[str, Path]], max_workers: int, label: str) -> int:
    t0 = time.monotonic()
    total_bytes = 0
    fetched = 0
    cached = 0
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = {pool.submit(_download_one, url, dest): (url, dest) for url, dest in jobs}
        done = 0
        n = len(jobs)
        for fut in as_completed(futs):
            _, nbytes, was_fetched = fut.result()
            total_bytes += nbytes
            if was_fetched:
                fetched += 1
            else:
                cached += 1
            done += 1
            if done % 250 == 0 or done == n:
                elapsed = time.monotonic() - t0
                print(
                    f"[{label}] {done}/{n} files ({fetched} fetched, {cached} cached) "
                    f"{total_bytes / 1e6:.1f} MB in {elapsed:.1f}s",
                    flush=True,
                )
    return total_bytes


# ── Signal conditioning helpers ───────────────────────────────────────────────
def _bandpass_sos(low_hz: float, high_hz: float, fs: float, order: int = 3):
    nyq = 0.5 * fs
    return butter(order, [low_hz / nyq, high_hz / nyq], btype="bandpass", output="sos")


def _notch_sos(freq_hz: float, fs: float, q: float = 30.0):
    b, a = iirnotch(freq_hz, q, fs=fs)
    return tf2sos(b, a)


def _condition_and_quantize_window(w: np.ndarray) -> np.ndarray:
    """Zero-mean + robust p99.5 scaling into signed 12-bit SPI ADC range [-2048, 2047]."""
    w = np.asarray(w, dtype=np.float64)
    w = w - np.mean(w)
    peak = float(np.percentile(np.abs(w), 99.5))
    if peak < 1e-12 or not np.isfinite(peak):
        return np.zeros(N_SAMPLES, dtype=np.int16)
    scaled = w * (ADC_TARGET_P995 / peak)
    return np.rint(np.clip(scaled, float(ADC_12BIT_MIN), float(ADC_12BIT_MAX))).astype(np.int16)


def _extract_windows_non_overlap(sig: np.ndarray, margin: int = 0) -> list[np.ndarray]:
    usable = sig[margin : len(sig) - margin] if margin > 0 and len(sig) - 2 * margin >= N_SAMPLES else sig
    n_win = len(usable) // N_SAMPLES
    return [usable[i * N_SAMPLES : (i + 1) * N_SAMPLES] for i in range(n_win)]


def _extract_windows_centered(sig: np.ndarray, max_windows: int, stride: int | None = None) -> list[np.ndarray]:
    if len(sig) < N_SAMPLES:
        return []
    if stride is None:
        if max_windows == 1:
            start = (len(sig) - N_SAMPLES) // 2
            return [sig[start : start + N_SAMPLES]]
        starts = np.linspace(0, len(sig) - N_SAMPLES, max_windows, dtype=int)
        return [sig[s : s + N_SAMPLES] for s in starts]
    out = []
    for s in range(0, len(sig) - N_SAMPLES + 1, stride):
        out.append(sig[s : s + N_SAMPLES])
        if len(out) >= max_windows:
            break
    return out


# ── Pure-numpy EDF parser ─────────────────────────────────────────────────────
def _read_edf_channel(path: Path, target_label: str) -> tuple[np.ndarray, float, str]:
    """Read a single EEG channel from a standard EDF file in physical units (uV)."""
    raw = path.read_bytes()
    hdr = raw[:256]
    n_header_bytes = int(hdr[184:192].decode("ascii").strip())
    n_records = int(hdr[236:244].decode("ascii").strip())
    rec_duration = float(hdr[244:252].decode("ascii").strip())
    n_signals = int(hdr[252:256].decode("ascii").strip())

    def _fields(offset: int, width: int) -> list[str]:
        return [
            raw[offset + i * width : offset + (i + 1) * width].decode("ascii", errors="ignore").strip()
            for i in range(n_signals)
        ]

    off = 256
    labels = _fields(off, 16); off += 16 * n_signals
    off += 80 * n_signals  # transducer
    off += 8 * n_signals   # physical dimension
    phys_min = [float(x) for x in _fields(off, 8)]; off += 8 * n_signals
    phys_max = [float(x) for x in _fields(off, 8)]; off += 8 * n_signals
    dig_min = [float(x) for x in _fields(off, 8)]; off += 8 * n_signals
    dig_max = [float(x) for x in _fields(off, 8)]; off += 8 * n_signals
    off += 80 * n_signals  # prefiltering
    n_samp_per_rec = [int(x) for x in _fields(off, 8)]

    norm_target = target_label.strip(".").lower()
    ch_idx = None
    ch_name = ""
    for i, lbl in enumerate(labels):
        if lbl.strip(".").lower() == norm_target:
            ch_idx = i
            ch_name = lbl
            break
    if ch_idx is None:
        raise ValueError(f"Channel {target_label!r} not found in {path.name}; available={labels[:15]}")

    rec_samples_total = sum(n_samp_per_rec)
    ch_offset = sum(n_samp_per_rec[:ch_idx])
    ch_len = n_samp_per_rec[ch_idx]

    body = np.frombuffer(raw, dtype="<i2", offset=n_header_bytes)
    expected = n_records * rec_samples_total
    if body.size < expected:
        raise ValueError(f"{path.name}: truncated EDF body {body.size} < {expected}")
    mat = body[:expected].reshape(n_records, rec_samples_total)
    dig = mat[:, ch_offset : ch_offset + ch_len].reshape(-1).astype(np.float64)

    gain = (phys_max[ch_idx] - phys_min[ch_idx]) / (dig_max[ch_idx] - dig_min[ch_idx])
    phys = (dig - dig_min[ch_idx]) * gain + phys_min[ch_idx]
    fs = ch_len / rec_duration
    return phys, fs, ch_name


# ── Parallel STFT worker ──────────────────────────────────────────────────────
_WORKER_STFT = None
_WORKER_HAM = None
_WORKER_TW = None


def _init_stft_worker(repo_root_str: str):
    global _WORKER_STFT, _WORKER_HAM, _WORKER_TW
    _WORKER_STFT = _find_stft_module(Path(repo_root_str))
    _WORKER_HAM, _WORKER_TW = _WORKER_STFT.load_roms()


def _stft_chunk(rows: np.ndarray) -> np.ndarray:
    out = np.empty((rows.shape[0], 32, 32), dtype=np.uint8)
    for i in range(rows.shape[0]):
        out[i] = _WORKER_STFT.spectrogram(rows[i], _WORKER_HAM, _WORKER_TW)
    return out


def _compute_spectrograms_parallel(x: np.ndarray, repo_root: Path, workers: int) -> np.ndarray:
    if x.shape[0] == 0:
        return np.empty((0, 32, 32), dtype=np.uint8)
    n_workers = max(1, min(workers, os.cpu_count() or 4))
    chunks = [c for c in np.array_split(x, n_workers * 4) if c.shape[0] > 0]
    with ProcessPoolExecutor(
        max_workers=n_workers,
        initializer=_init_stft_worker,
        initargs=(str(repo_root),),
    ) as pool:
        parts = list(pool.map(_stft_chunk, chunks))
    return np.concatenate(parts, axis=0)


# ── Split leakage assertion ───────────────────────────────────────────────────
def assert_patient_disjoint(modality: str, pids: dict[str, np.ndarray]) -> None:
    """Assert zero subject/patient overlap across train, val, and test splits."""
    sets = {sp: set(arr.tolist()) for sp, arr in pids.items()}
    for a, b in (("train", "val"), ("train", "test"), ("val", "test")):
        overlap = sets[a] & sets[b]
        if overlap:
            raise AssertionError(f"{modality}: patient leakage between {a} and {b}: {sorted(overlap)[:10]}")


# ── 1. ECG: PTB-XL v1.0.3 ─────────────────────────────────────────────────────
def build_ecg_ptbxl(raw_dir: Path, workers: int, seed: int) -> dict:
    ecg_raw = raw_dir / "ptbxl"
    db_csv = ecg_raw / "ptbxl_database.csv"
    scp_csv = ecg_raw / "scp_statements.csv"
    _download_batch(
        [
            (f"{S3_BASE}/ptb-xl/1.0.3/ptbxl_database.csv", db_csv),
            (f"{S3_BASE}/ptb-xl/1.0.3/scp_statements.csv", scp_csv),
        ],
        max_workers=2,
        label="ecg-meta",
    )

    diag_to_super: dict[str, str] = {}
    with scp_csv.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        first_col = reader.fieldnames[0] if reader.fieldnames else ""
        for row in reader:
            code = row[first_col]
            if row.get("diagnostic") in ("1", "1.0"):
                diag_to_super[code] = row["diagnostic_class"]

    candidates: dict[tuple[str, str], list[dict]] = defaultdict(list)
    with db_csv.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            scp = ast.literal_eval(row["scp_codes"])
            supers = {diag_to_super[k] for k, conf in scp.items() if k in diag_to_super and float(conf) >= 50.0}
            if len(supers) != 1:
                continue
            cls = next(iter(supers))
            if cls not in ECG_ACTIVE_CLASSES:
                continue
            fold = int(row["strat_fold"])
            split = "train" if 1 <= fold <= 8 else ("val" if fold == 9 else "test")
            candidates[(split, cls)].append(
                {
                    "ecg_id": int(row["ecg_id"]),
                    "patient_id": int(float(row["patient_id"])),
                    "strat_fold": fold,
                    "filename_hr": row["filename_hr"],
                    "cls": cls,
                    "split": split,
                }
            )

    # Patient-diversity balanced selection (official strat_fold guarantees patient-disjoint splits)
    caps = {"train": 400, "val": 100, "test": 100}
    rng = random.Random(seed)
    selected: list[dict] = []
    for split in ("train", "val", "test"):
        cap = caps[split]
        for cls in ECG_ACTIVE_CLASSES:
            rows = list(candidates[(split, cls)])
            rng.shuffle(rows)
            seen_pat: set[int] = set()
            first_pass = []
            second_pass = []
            for r in rows:
                if r["patient_id"] not in seen_pat:
                    seen_pat.add(r["patient_id"])
                    first_pass.append(r)
                else:
                    second_pass.append(r)
            picked = (first_pass + second_pass)[:cap]
            selected.extend(picked)

    jobs: list[tuple[str, Path]] = []
    for r in selected:
        rel = r["filename_hr"]
        for ext in (".dat", ".hea"):
            jobs.append((f"{S3_BASE}/ptb-xl/1.0.3/{rel}{ext}", ecg_raw / f"{rel}{ext}"))
    dl_bytes = _download_batch(jobs, max_workers=workers, label="ecg-ptbxl")

    sos_bp = _bandpass_sos(0.5, 45.0, 500.0, order=3)
    sos_notch = _notch_sos(50.0, 500.0, q=30.0)
    cls_to_idx = {c: i for i, c in enumerate(ECG_ACTIVE_CLASSES)}

    data: dict[str, dict[str, list]] = {
        sp: {"x": [], "y": [], "pid": []} for sp in ("train", "val", "test")
    }
    for r in selected:
        rel = r["filename_hr"]
        dat_path = ecg_raw / f"{rel}.dat"
        hea_path = ecg_raw / f"{rel}.hea"
        hea_lines = hea_path.read_text(encoding="utf-8", errors="replace").splitlines()
        parts = hea_lines[0].split()
        n_leads, fs, n_samp = int(parts[1]), float(parts[2]), int(parts[3])
        if n_leads != 12 or int(fs) != 500 or n_samp != 5000:
            raise ValueError(f"Unexpected PTB-XL header in {hea_path}: {hea_lines[0]}")
        lead_idx = 1
        for i, ln in enumerate(hea_lines[1 : 1 + n_leads]):
            if ln.split()[-1].upper() == "II":
                lead_idx = i
                break
        sig = np.fromfile(dat_path, dtype="<i2").reshape(n_samp, n_leads)[:, lead_idx].astype(np.float64)
        sig = sig - np.mean(sig)
        sig = sosfiltfilt(sos_notch, sosfiltfilt(sos_bp, sig))
        wins = _extract_windows_non_overlap(sig, margin=452)
        sp = r["split"]
        y = cls_to_idx[r["cls"]]
        pid = f"ptbxl_{r['patient_id']}"
        for w in wins:
            data[sp]["x"].append(_condition_and_quantize_window(w))
            data[sp]["y"].append(y)
            data[sp]["pid"].append(pid)

    return {
        "source": "PhysioNet ptb-xl v1.0.3 (records500, single-superclass conf>=50, Lead II)",
        "license": "CC BY 4.0",
        "doi": "10.13026/kfzx-aw45",
        "fs_native_hz": 500,
        "fs_hz": 500,
        "resampling": "none (native 500 Hz)",
        "channel": "Lead II",
        "preprocessing": (
            "0.5-45 Hz Butterworth BP (ord 3) + 50 Hz notch (Q=30), "
            "2 centered non-overlapping windows [452:2500]/[2500:4548], "
            "zero-mean + p99.5->1750 clipped to signed 12-bit SPI [-2048, 2047]"
        ),
        "active_classes": len(ECG_ACTIVE_CLASSES),
        "classes": ECG_CLASSES,
        "download_bytes": dl_bytes,
        "records_total": len(selected),
        "records_per_split": {sp: sum(1 for r in selected if r["split"] == sp) for sp in ("train", "val", "test")},
        "data": data,
    }


# ── 2. EEG: EEGMMIDB v1.0.0 ───────────────────────────────────────────────────
def build_eeg_eegmmidb(raw_dir: Path, workers: int, seed: int) -> dict:
    eeg_raw = raw_dir / "eegmmidb"
    all_clean = [f"S{i:03d}" for i in range(1, 110) if f"S{i:03d}" not in EEG_EXCLUDED]
    chosen = all_clean[:30]

    rng = random.Random(seed)
    shuffled = list(chosen)
    rng.shuffle(shuffled)
    split_subjects = {
        "train": sorted(shuffled[:20]),
        "val": sorted(shuffled[20:25]),
        "test": sorted(shuffled[25:30]),
    }

    jobs: list[tuple[str, Path]] = []
    for sp, subs in split_subjects.items():
        for sid in subs:
            for run in EEG_RUNS:
                rel = f"{sid}/{sid}{run}.edf"
                jobs.append((f"{S3_BASE}/eegmmidb/1.0.0/{rel}", eeg_raw / rel))
    dl_bytes = _download_batch(jobs, max_workers=workers, label="eeg-eegmmidb")

    sos_bp = _bandpass_sos(1.0, 45.0, 160.0, order=4)
    data: dict[str, dict[str, list]] = {
        sp: {"x": [], "y": [], "pid": []} for sp in ("train", "val", "test")
    }
    rec_counts = Counter()
    for sp, subs in split_subjects.items():
        for sid in subs:
            for cls_idx, run in enumerate(EEG_RUNS):
                edf_path = eeg_raw / sid / f"{sid}{run}.edf"
                sig, fs_in, _ = _read_edf_channel(edf_path, "Cz")
                if int(round(fs_in)) != 160:
                    raise ValueError(f"{edf_path.name}: expected 160 Hz, got {fs_in}")
                sig = sig - np.mean(sig)
                sig = sosfiltfilt(sos_bp, sig)
                sig_256 = resample_poly(sig, up=8, down=5)
                if sp == "train":
                    if run in ("R01", "R02"):
                        wins = _extract_windows_centered(sig_256, max_windows=14, stride=N_SAMPLES // 2)
                    else:
                        wins = _extract_windows_centered(sig_256, max_windows=14, stride=N_SAMPLES)
                else:
                    wins = _extract_windows_centered(sig_256, max_windows=7, stride=N_SAMPLES)
                pid = f"eegmmidb_{sid}"
                rec_counts[sp] += 1
                for w in wins:
                    data[sp]["x"].append(_condition_and_quantize_window(w))
                    data[sp]["y"].append(cls_idx)
                    data[sp]["pid"].append(pid)

    return {
        "source": "PhysioNet eegmmidb v1.0.0 (30 clean subjects, runs R01..R06, channel Cz)",
        "license": "ODC-By v1.0",
        "doi": "10.13026/C28G6P",
        "fs_native_hz": 160,
        "fs_hz": 256,
        "resampling": "scipy.signal.resample_poly(up=8, down=5) (160->256 Hz exact)",
        "channel": "Cz..",
        "excluded_subjects": sorted(EEG_EXCLUDED),
        "preprocessing": (
            "1-45 Hz Butterworth BP (ord 4) @ 160 Hz -> resample_poly(8,5) -> 256 Hz; "
            "zero-mean + p99.5->1750 clipped to signed 12-bit SPI [-2048, 2047]; "
            "train 14 win/run (50% overlap R01/R02), val/test 7 non-overlap win/run"
        ),
        "active_classes": len(EEG_CLASSES),
        "classes": EEG_CLASSES,
        "download_bytes": dl_bytes,
        "records_total": int(sum(rec_counts.values())),
        "records_per_split": dict(rec_counts),
        "data": data,
    }


# ── 3. EMG: GRABMyo v1.1.0 ────────────────────────────────────────────────────
def _parse_grabmyo_hea(hea_path: Path) -> tuple[int, float, int, dict[str, tuple[int, float, float]]]:
    lines = hea_path.read_text(encoding="utf-8", errors="replace").splitlines()
    hdr = lines[0].split()
    n_ch, fs, n_samp = int(hdr[1]), float(hdr[2]), int(hdr[3])
    ch_map: dict[str, tuple[int, float, float]] = {}
    for i, ln in enumerate(lines[1 : 1 + n_ch]):
        toks = ln.split()
        name = toks[-1]
        gain_tok = toks[2].split("/")[0]
        if "(" in gain_tok:
            gain = float(gain_tok.split("(")[0])
            baseline = float(gain_tok.split("(")[1].rstrip(")"))
        else:
            gain = float(gain_tok)
            baseline = float(toks[4])
        ch_map[name] = (i, gain, baseline)
    return n_ch, fs, n_samp, ch_map


def build_emg_grabmyo(raw_dir: Path, workers: int, seed: int, trials: list[int]) -> dict:
    emg_raw = raw_dir / "grabmyo"
    participants = [f"participant{i}" for i in range(1, 44)]
    rng = random.Random(seed)
    shuffled = list(participants)
    rng.shuffle(shuffled)
    split_parts = {
        "train": sorted(shuffled[:30], key=lambda s: int(s.replace("participant", ""))),
        "val": sorted(shuffled[30:36], key=lambda s: int(s.replace("participant", ""))),
        "test": sorted(shuffled[36:43], key=lambda s: int(s.replace("participant", ""))),
    }

    jobs: list[tuple[str, Path]] = []
    for sp, parts in split_parts.items():
        for pid in parts:
            for g in EMG_GESTURES:
                for tr in trials:
                    stem = f"Session1/session1_{pid}/session1_{pid}_gesture{g}_trial{tr}"
                    for ext in (".dat", ".hea"):
                        jobs.append((f"{S3_BASE}/grabmyo/1.1.0/{stem}{ext}", emg_raw / f"{stem}{ext}"))
    dl_bytes = _download_batch(jobs, max_workers=workers, label="emg-grabmyo")

    sos_bp = _bandpass_sos(20.0, 450.0, 2048.0, order=4)
    sos_notch = _notch_sos(60.0, 2048.0, q=30.0)
    data: dict[str, dict[str, list]] = {
        sp: {"x": [], "y": [], "pid": []} for sp in ("train", "val", "test")
    }
    rec_counts = Counter()
    for sp, parts in split_parts.items():
        for pid in parts:
            for cls_idx, g in enumerate(EMG_GESTURES):
                for tr in trials:
                    stem = f"Session1/session1_{pid}/session1_{pid}_gesture{g}_trial{tr}"
                    dat_path = emg_raw / f"{stem}.dat"
                    hea_path = emg_raw / f"{stem}.hea"
                    n_ch, fs_in, n_samp, ch_map = _parse_grabmyo_hea(hea_path)
                    if int(round(fs_in)) != 2048:
                        raise ValueError(f"{hea_path.name}: expected 2048 Hz, got {fs_in}")
                    mat = np.fromfile(dat_path, dtype="<i2").reshape(n_samp, n_ch)
                    i1, g1, b1 = ch_map["F1"]
                    i2, g2, b2 = ch_map["F9"]
                    v1 = (mat[:, i1].astype(np.float64) - b1) / g1
                    v2 = (mat[:, i2].astype(np.float64) - b2) / g2
                    sig = v1 - v2
                    sig = sig - np.mean(sig)
                    sig = sosfiltfilt(sos_notch, sosfiltfilt(sos_bp, sig))
                    sig_1000 = resample_poly(sig, up=125, down=256)
                    wins = _extract_windows_non_overlap(sig_1000, margin=452)
                    rec_counts[sp] += 1
                    pid_tag = f"grabmyo_{pid}"
                    for w in wins:
                        data[sp]["x"].append(_condition_and_quantize_window(w))
                        data[sp]["y"].append(cls_idx)
                        data[sp]["pid"].append(pid_tag)

    return {
        "source": f"PhysioNet grabmyo v1.1.0 (Session1, 43 participants, gestures 11..16, trials {trials}, bipolar F1-F9)",
        "license": "CC BY 4.0",
        "doi": "10.13026/89dm-f662",
        "fs_native_hz": 2048,
        "fs_hz": 1000,
        "resampling": "scipy.signal.resample_poly(up=125, down=256) (2048->1000 Hz exact)",
        "channel": "F1 - F9 (bipolar longitudinal forearm, converted to physical mV prior to subtraction)",
        "preprocessing": (
            "20-450 Hz Butterworth BP (ord 4) + 60 Hz notch (Q=30) @ 2048 Hz -> "
            "resample_poly(125,256) -> 1000 Hz; 2 centered non-overlapping windows; "
            "zero-mean + p99.5->1750 clipped to signed 12-bit [-2048, 2047]"
        ),
        "active_classes": len(EMG_CLASSES),
        "classes": EMG_CLASSES,
        "download_bytes": dl_bytes,
        "records_total": int(sum(rec_counts.values())),
        "records_per_split": dict(rec_counts),
        "data": data,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch & preprocess real PhysioNet ECG/EEG/EMG datasets.")
    parser.add_argument("--out-dir", type=Path, default=ML_DIR / "data" / "real")
    parser.add_argument(
        "--raw-dir",
        type=Path,
        default=None,
        help="Optional separate cache directory for downloaded PhysioNet raw files (defaults to <out-dir>/raw).",
    )
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--modalities", nargs="+", choices=["ecg", "eeg", "emg"], default=["ecg", "eeg", "emg"])
    parser.add_argument("--emg-trials", nargs="+", type=int, default=[1, 2])
    parser.add_argument("--dl-workers", type=int, default=24)
    parser.add_argument("--stft-workers", type=int, default=max(1, (os.cpu_count() or 4) - 1))
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args()

    out_dir: Path = args.out_dir.resolve()
    raw_dir: Path = (args.raw_dir if args.raw_dir is not None else (out_dir / "raw")).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_dir.mkdir(parents=True, exist_ok=True)

    stft_mod = _find_stft_module(args.repo_root)
    fp = stft_mod.cache_fingerprint()

    meta_path = out_dir / "dataset_metadata.json"
    if meta_path.exists():
        metadata = json.loads(meta_path.read_text(encoding="utf-8"))
    else:
        metadata = {
            "seed": args.seed,
            "dataset_source": "real_physionet",
            "real_data": True,
            "patient_disjoint_verified": True,
            "adc_range_int16": [ADC_12BIT_MIN, ADC_12BIT_MAX],
            "stft_implementation_version": stft_mod.IMPLEMENTATION_VERSION,
            "stft_fingerprint": fp,
            "modalities": {},
        }

    t_all = time.monotonic()
    for mod in args.modalities:
        print(f"\n==================== {mod.upper()} ====================", flush=True)
        t0 = time.monotonic()
        if mod == "ecg":
            res = build_ecg_ptbxl(raw_dir, args.dl_workers, args.seed)
        elif mod == "eeg":
            res = build_eeg_eegmmidb(raw_dir, args.dl_workers, args.seed)
        else:
            res = build_emg_grabmyo(raw_dir, args.dl_workers, args.seed, args.emg_trials)

        raw_splits = res.pop("data")
        pid_arrays: dict[str, np.ndarray] = {}
        split_meta: dict[str, dict] = {}
        raw_split_sha256: dict[str, str] = {}
        for sp in ("train", "val", "test"):
            x = np.stack(raw_splits[sp]["x"], axis=0).astype(np.int16)
            y = np.asarray(raw_splits[sp]["y"], dtype=np.int64)
            pid = np.asarray(raw_splits[sp]["pid"], dtype="U32")
            assert x.shape == (y.shape[0], N_SAMPLES), f"{mod}/{sp}: bad x shape {x.shape}"
            assert np.isfinite(x).all(), f"{mod}/{sp}: non-finite values"
            assert int(x.min()) >= ADC_12BIT_MIN and int(x.max()) <= ADC_12BIT_MAX, (
                f"{mod}/{sp}: range [{int(x.min())}, {int(x.max())}] exceeds 12-bit SPI envelope"
            )
            # Deterministic shuffle inside split (independent of PYTHONHASHSEED)
            perm_seed = int(hashlib.sha256(f"{args.seed}:{mod}:{sp}".encode("ascii")).hexdigest()[:8], 16)
            rng_np = np.random.default_rng(perm_seed)
            perm = rng_np.permutation(x.shape[0])
            x, y, pid = x[perm], y[perm], pid[perm]

            t_s = time.monotonic()
            spec = _compute_spectrograms_parallel(x, args.repo_root, args.stft_workers)
            assert spec.shape == (x.shape[0], 32, 32) and spec.dtype == np.uint8
            assert int(spec.min()) >= 0 and int(spec.max()) <= 127
            print(
                f"[{mod}/{sp}] STFT {spec.shape} bin0={spec[:, :, 0].mean():.1f} "
                f"ac={spec[:, :, 1:].mean():.1f} nonzero={(spec.max(axis=(1, 2)) > 0).mean():.3f} "
                f"in {time.monotonic() - t_s:.1f}s",
                flush=True,
            )

            x_path = out_dir / f"{mod}_{sp}_x.npy"
            y_path = out_dir / f"{mod}_{sp}_y.npy"
            pid_path = out_dir / f"{mod}_{sp}_pid.npy"
            spec_path = out_dir / f"{mod}_{sp}_spec.npy"
            np.save(x_path, x)
            np.save(y_path, y)
            np.save(pid_path, pid)
            np.save(spec_path, spec)

            x_sha = _file_sha256(x_path)
            y_sha = _file_sha256(y_path)
            pid_sha = _file_sha256(pid_path)
            raw_split_sha256[f"{sp}_x"] = x_sha
            raw_split_sha256[f"{sp}_y"] = y_sha
            raw_split_sha256[f"{sp}_pid"] = pid_sha

            (out_dir / f"{mod}_{sp}_spec.meta.json").write_text(
                json.dumps(
                    {
                        "stft_version": stft_mod.IMPLEMENTATION_VERSION,
                        "stft_fingerprint": fp,
                        "source": x_path.name,
                        "source_sha256": x_sha,
                        "shape": list(spec.shape),
                        "dtype": str(spec.dtype),
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            pid_arrays[sp] = pid
            cls_counts = {res["classes"][k]: int(v) for k, v in sorted(Counter(y.tolist()).items())}
            split_meta[sp] = {
                "x": x_path.name,
                "y": y_path.name,
                "pid": pid_path.name,
                "spec": spec_path.name,
                "x_shape": list(x.shape),
                "y_shape": list(y.shape),
                "spec_shape": list(spec.shape),
                "n_subjects": len(set(pid.tolist())),
                "class_counts": cls_counts,
            }

        assert_patient_disjoint(mod, pid_arrays)
        print(f"[{mod}] ZERO PATIENT LEAKAGE VERIFIED!", flush=True)

        res["n_samples"] = N_SAMPLES
        res["patient_disjoint_verified"] = True
        res["raw_split_sha256"] = raw_split_sha256
        res["splits"] = split_meta
        res["elapsed_s"] = round(time.monotonic() - t0, 1)
        metadata["modalities"][mod] = res
        meta_path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")

    print(f"\nALL DONE in {time.monotonic() - t_all:.1f}s -> {meta_path}", flush=True)


if __name__ == "__main__":
    main()
