#!/usr/bin/env python3
"""Unified CLI entry point to fetch, preprocess, verify, and cache upgraded PhysioNet clinical datasets.

Datasets (all open-access PhysioNet commercial-friendly CC BY / ODC-By licenses, fixed physical ADC gain,
strictly patient-disjoint splits, zero per-window amplitude normalization):
  - ECG: PTB-XL v1.0.3 FULL (32,488 Lead-II windows + 12-lead offline KD teacher, 500 Hz native,
         1 mV = 500 counts) + MIT-BIH NSTDB v1.0.0 (bw/ma/em) + CinC 2017 v1.0.0 (284 real noisy OOD)
  - EEG: HMC Sleep Staging v1.1 (90 patients, 21,100 C4-M1 windows + 4-ch EEG offline KD teacher,
         256 Hz native, AASM 5-stage W/N1/N2/N3/REM, 100 uV = 1000 counts)
  - EMG: GRABMyo v1.1.0 FULL (43 subjects x 3 sessions x 7 trials x 6 gestures = 10,836 F7-F15 windows
         + 14-pair forearm+wrist offline KD teacher, 1000 Hz, Rest/WristExt/WristFlex/Supination/HandOpen/HandClose,
         1 mV = 3000 counts)
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ML_DIR = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve().parent


def _run(cmd: list[str]) -> None:
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", type=Path, default=ML_DIR / "data" / "real")
    ap.add_argument("--raw-dir", type=Path, default=None)
    ap.add_argument("--modalities", nargs="+", choices=["ecg", "eeg", "emg"], default=["ecg", "eeg", "emg"])
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--verify-only", action="store_true", help="Verify existing splits and rebuild STFT caches/metadata.")
    args = ap.parse_args()

    out_dir = args.out_dir.resolve()
    raw_dir = (args.raw_dir if args.raw_dir is not None else (out_dir / "raw")).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    if not args.verify_only:
        raw_dir.mkdir(parents=True, exist_ok=True)
        if "ecg" in args.modalities:
            _run([sys.executable, str(HERE / "process_ecg.py"), "--out-dir", str(out_dir), "--raw-dir", str(raw_dir)])
        if "eeg" in args.modalities:
            _run(
                [
                    sys.executable,
                    str(HERE / "process_eeg_hmc.py"),
                    "--out-dir",
                    str(out_dir),
                    "--raw-dir",
                    str(raw_dir),
                    "--workers",
                    str(min(args.workers, 8)),
                ]
            )
        if "emg" in args.modalities:
            _run(
                [
                    sys.executable,
                    str(HERE / "process_emg_grabmyo.py"),
                    "--out-dir",
                    str(out_dir),
                    "--raw-dir",
                    str(raw_dir),
                    "--workers",
                    str(args.workers),
                ]
            )

    _run([sys.executable, str(HERE / "verify_and_metadata.py"), "--data-dir", str(out_dir)])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
