"""Extract real test samples for the on-FPGA multi-channel Signal Replay self-test.

For each modality this writes one hex file (``Final/test_{eeg,ecg,emg}.hex``) that
holds ``len(CASES)`` 2048-point int16 windows concatenated in case order (one
4-char two's-complement value per line). The RTL replay ROMs load them with
``$readmemh`` and pressing AB13 cycles through the cases:

    live (sensors) -> CASE 1 -> CASE 2 -> ... -> live

Each case is a clinical scenario whose per-channel window class is chosen so the
bit-exact CNN classifies it as intended, and whose severities combine (with the
simulated vitals in top_shared_ai.v) into a distinct decision:

    CASE 1 Normal    : EEG/ECG/EMG all class 0                 -> decision Normal
    CASE 2 Abnormal  : ECG AFib(1) + EMG Myasthenia(1)         -> decision Abnormal
    CASE 3 Critical  : EEG Seizure(2)+ECG Ischemia(4)+EMG ALS(3) -> decision Critical

Class indices follow ``software/datasets/generate_data.py::CLASS_NAMES``.

Sample selection: when the exported INT8 weights and the bit-exact CNN reference
are available, we pick a test window of the target class that the integer CNN
*actually classifies as that class* (preferring an unused index for variety), so
the self-test displays the intended diagnosis.  If that machinery is unavailable
we deterministically fall back to the first window whose label is the target class.

Run:  software/.venv/bin/python software/datasets/extract_sample.py
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

SOFTWARE = Path(__file__).resolve().parents[1]
ROOT = SOFTWARE.parent
if str(SOFTWARE) not in sys.path:
    sys.path.insert(0, str(SOFTWARE))

N_SAMPLES = 2048
NUM_CLASSES = 6
CHANNELS = ("eeg", "ecg", "emg")

# AB13 cycles live -> CASE 1 -> CASE 2 -> ... Keep this in sync with replay_case /
# the per-case vitals table in rtl/top/top_shared_ai.v.
# (name, eeg_class, ecg_class, emg_class)
CASES = [
    ("Normal",   0, 0, 0),
    ("Abnormal", 0, 1, 1),
    ("Critical", 2, 4, 3),
]
DIAGNOSIS = {
    ("eeg", 0): "Normal", ("eeg", 2): "Tonic-Clonic Seizure",
    ("ecg", 0): "Normal", ("ecg", 1): "Atrial Fibrillation", ("ecg", 4): "Myocardial Ischemia",
    ("emg", 0): "Normal", ("emg", 1): "Myasthenia Gravis", ("emg", 3): "ALS",
}


def _read_hex_image(path: Path) -> list[int]:
    values: list[int] = []
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        values.append(int(line, 16) & 0xFF)
    return values + [0] * (512 - len(values))


def _load_cnn(weights_path: Path):
    """Returns a callable spec->predicted_class, or None if unavailable."""
    try:
        from common.cnn_reference import cnn_forward
        from common.weight_image import decode_weight_image
    except Exception as exc:  # pragma: no cover - optional dependency path
        print(f"  [warn] CNN reference unavailable ({exc}); using label-only selection")
        return None
    if not weights_path.exists():
        print(f"  [warn] {weights_path.name} missing; using label-only selection")
        return None
    params = decode_weight_image(_read_hex_image(weights_path), n_classes=NUM_CLASSES)

    def predict(spec: np.ndarray) -> int:
        return int(cnn_forward(spec, params)["class"])

    return predict


def _select_index(labels: np.ndarray, target: int, specs, predict, exclude) -> tuple[int, str]:
    """Pick a test index of class `target` (not in `exclude`). Prefer CNN-correct."""
    candidates = [i for i in np.flatnonzero(labels == target) if int(i) not in exclude]
    if not candidates:
        candidates = list(np.flatnonzero(labels == target))  # fall back: allow reuse
    if not candidates:
        raise ValueError(f"no test sample with label {target}")
    if predict is not None and specs is not None:
        for idx in candidates:
            if predict(specs[idx]) == target:
                return int(idx), "cnn-correct"
        print(f"  [warn] no CNN-correct class-{target} window; using first labelled one")
    return int(candidates[0]), "label-only"


def _write_hex(path: Path, windows: list[np.ndarray]) -> None:
    flat = np.concatenate([np.asarray(w, dtype=np.int16).reshape(-1) for w in windows])
    if flat.shape[0] != N_SAMPLES * len(windows):
        raise ValueError(f"expected {N_SAMPLES * len(windows)} samples, got {flat.shape[0]}")
    lines = [format(int(v) & 0xFFFF, "04x") for v in flat]
    path.write_text("\n".join(lines) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", type=Path, default=SOFTWARE / "dataset")
    ap.add_argument("--weights-dir", type=Path, default=SOFTWARE / "weights")
    # Canonical location = next to top_shared_ai.v: GowinSynthesis resolves bare
    # $readmemh filenames relative to the .v source dir (like font8x16.hex in
    # rtl/display/), NOT Final/ or the synth working dir.
    ap.add_argument("--out-dir", type=Path, default=ROOT / "rtl" / "top")
    args = ap.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)
    print(f"Extracting {len(CASES)}-case replay windows -> {args.out_dir}")
    print(f"  AB13 cycles: live -> " + " -> ".join(c[0].upper() for c in CASES) + " -> live")

    for ci, modality in enumerate(CHANNELS):
        x = np.load(args.data_dir / f"{modality}_test_x.npy")
        labels = np.load(args.data_dir / f"{modality}_test_y.npy")
        spec_path = args.data_dir / f"{modality}_test_spec.npy"
        specs = np.load(spec_path, mmap_mode="r") if spec_path.exists() else None
        predict = _load_cnn(args.weights_dir / f"{modality}_weights.hex")

        used: set[int] = set()
        windows: list[np.ndarray] = []
        notes: list[str] = []
        for case in CASES:
            target = case[1 + ci]   # eeg/ecg/emg class for this case
            idx, how = _select_index(labels, target, specs, predict, used)
            used.add(idx)
            windows.append(x[idx])
            notes.append(f"{case[0]}=c{target}/{DIAGNOSIS.get((modality, target), '?')}[{idx},{how}]")

        out_path = args.out_dir / f"test_{modality}.hex"
        _write_hex(out_path, windows)
        print(f"  {modality.upper()}: " + " | ".join(notes) + f" -> {out_path.name} ({len(windows)}x{N_SAMPLES})")

    print("Done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
