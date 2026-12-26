"""Export TinyCNN QAT checkpoints to 2,048-byte hardware weight images with validation shift calibration."""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path

import numpy as np
import torch

ROOT = Path(__file__).resolve().parents[2]
SOFTWARE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOFTWARE))

from common.cnn_reference import argmax_sequential, cnn_forward  # noqa: E402
from common.dataset_utils import (  # noqa: E402
    MODALITIES,
    NUM_CLASSES,
    compute_classification_metrics,
    infer_active_classes,
    resolve_data_dir,
)
from common.model import TinyCNN  # noqa: E402
from common.weight_image import CnnParams, IMAGE_BYTES, SHIFT_MAX, SHIFT_MIN, encode_weight_image  # noqa: E402
from training.train import ensure_spectrogram_cache  # noqa: E402

INT32_MIN = -(2**31)
INT32_MAX = 2**31 - 1
BIAS_SAFE_LIMIT = (1 << 23) - 1  # Keeps int32 accumulators exact in float32 during hardware STE


def maxabs_scale(values: np.ndarray, qmax: int = 127) -> float:
    peak = float(np.max(np.abs(values))) if values.size else 0.0
    if peak < 1e-12:
        return 1.0 / qmax
    return peak / qmax


def quantize_weights(values: np.ndarray, scale: float) -> np.ndarray:
    q = np.rint(values / scale)
    q = np.clip(q, -127, 127)
    return q.astype(np.int8)


def quantize_bias(values: np.ndarray, input_scale: float, weight_scale: float) -> np.ndarray:
    denom = input_scale * weight_scale
    if denom <= 0:
        raise ValueError("bias quantization scale must be positive")
    q = np.rint(values / denom)
    q = np.clip(q, -BIAS_SAFE_LIMIT, BIAS_SAFE_LIMIT)
    return q.astype(np.int32)


def write_hex(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(f"{byte:02x}" for byte in payload) + "\n", encoding="ascii")


def write_mi(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = [
        "#File_format=Hex",
        f"#Address_depth={len(payload)}",
        "#Data_width=8",
        "#Data_format=hex",
        "#version=1.0",
        "#Data",
    ]
    body = [f"{byte:02x}" for byte in payload]
    path.write_text("\n".join(header + body) + "\n", encoding="ascii")


def load_model(checkpoint_path: Path, device: torch.device) -> tuple[TinyCNN, dict]:
    ckpt = torch.load(checkpoint_path, map_location=device, weights_only=False)
    use_bn = bool(ckpt.get("use_bn", False))
    model = TinyCNN(
        num_classes=int(ckpt.get("num_classes", NUM_CLASSES)),
        qat=True,
        use_bn=use_bn,
        dropout=0.0,
    ).to(device)
    model.load_state_dict(ckpt["model_state"])
    model.eval()
    if use_bn:
        model.fold_bn()
    model.disable_fake_quant()
    return model, ckpt


def tensor_to_numpy(tensor: torch.Tensor) -> np.ndarray:
    return tensor.detach().cpu().numpy().astype(np.float64)


def _calibrate_shift_from_accumulators(
    acc_values: np.ndarray,
    *,
    percentile: float,
    target_peak: float,
    positive_only: bool,
) -> int:
    if positive_only:
        vals = acc_values[acc_values > 0]
    else:
        vals = np.abs(acc_values)
    if vals.size == 0:
        return 0
    peak = float(np.percentile(vals, percentile))
    if peak <= target_peak:
        return 0
    shift = int(math.ceil(math.log2(peak / target_peak)))
    return int(np.clip(shift, SHIFT_MIN, SHIFT_MAX))


def _conv1_acc_batch(specs: np.ndarray, w: np.ndarray, b: np.ndarray) -> np.ndarray:
    n, h, w_len = specs.shape
    padded = np.pad(specs.astype(np.int64), ((0, 0), (1, 1), (1, 1)), mode="constant", constant_values=0)
    w64 = w.astype(np.int64)
    acc = np.broadcast_to(b.astype(np.int64)[None, None, None, :], (n, h, w_len, 8)).copy()
    for ky in range(3):
        for kx in range(3):
            acc += padded[:, ky : ky + h, kx : kx + w_len, None] * w64[:, ky, kx][None, None, None, :]
    return acc


def _dw2_acc_batch(mp1: np.ndarray, w: np.ndarray, b: np.ndarray) -> np.ndarray:
    n, h, w_len, c = mp1.shape
    padded = np.pad(mp1.astype(np.int64), ((0, 0), (1, 1), (1, 1), (0, 0)), mode="constant", constant_values=0)
    w64 = w.astype(np.int64)
    acc = np.broadcast_to(b.astype(np.int64)[None, None, None, :], (n, h, w_len, c)).copy()
    for ky in range(3):
        for kx in range(3):
            acc += padded[:, ky : ky + h, kx : kx + w_len, :] * w64[:, ky, kx][None, None, None, :]
    return acc


def _pw2_acc_batch(dw2: np.ndarray, w: np.ndarray, b: np.ndarray) -> np.ndarray:
    return dw2.astype(np.int64) @ w.astype(np.int64).T + b.astype(np.int64)[None, None, None, :]


def _dual_pool_batch(mp2: np.ndarray) -> np.ndarray:
    n = mp2.shape[0]
    bands = mp2.reshape(n, 8, 4, 2, 16)
    max_bc = bands.max(axis=(1, 3)).astype(np.uint8)
    sum_bc = bands.astype(np.int32).sum(axis=(1, 3))
    avg_bc = np.right_shift(sum_bc, np.int32(4)).astype(np.uint8)
    return np.concatenate([max_bc.reshape(n, 64), avg_bc.reshape(n, 64)], axis=1)


def _lock_reserved_fc(fc_w_q: np.ndarray, fc_b_q: np.ndarray, shift_fc: int, active_classes: int) -> None:
    """Guarantee reserved output rows (e.g. ECG slot 5) always emit logit -127 in hardware."""
    if active_classes >= NUM_CLASSES:
        return
    fc_w_q[active_classes:, :] = 0
    neg_bias = -min(BIAS_SAFE_LIMIT, 127 << int(shift_fc))
    fc_b_q[active_classes:] = np.int32(neg_bias)


def _quantize_with_shifts(
    conv1_w_f: np.ndarray,
    dw2_w_f: np.ndarray,
    pw2_w_f: np.ndarray,
    fc_w_f: np.ndarray,
    conv1_b_f: np.ndarray,
    dw2_b_f: np.ndarray,
    pw2_b_f: np.ndarray,
    fc_b_f: np.ndarray,
    calib_specs: np.ndarray,
    calib_labels: np.ndarray,
    input_scale: float,
    shifts: tuple[int, int, int, int],
    active_classes: int,
) -> tuple[CnnParams, dict[str, object], tuple[float, float, float]]:
    shift_c1, shift_dw2, shift_pw2, shift_fc = (int(np.clip(s, SHIFT_MIN, SHIFT_MAX)) for s in shifts)

    s_w1 = maxabs_scale(conv1_w_f, 127)
    conv1_w_q = quantize_weights(conv1_w_f, s_w1)
    conv1_b_q = quantize_bias(conv1_b_f, input_scale, s_w1)
    acc1 = _conv1_acc_batch(calib_specs, conv1_w_q, conv1_b_q)
    c1_out = np.clip(np.right_shift(acc1.astype(np.int32), np.int32(shift_c1)), 0, 127).astype(np.uint8)
    mp1_out = c1_out.reshape(-1, 16, 2, 16, 2, 8).max(axis=(2, 4))
    s_y1 = input_scale * s_w1 * float(1 << shift_c1)

    s_w2 = maxabs_scale(dw2_w_f, 127)
    dw2_w_q = quantize_weights(dw2_w_f, s_w2)
    dw2_b_q = quantize_bias(dw2_b_f, s_y1, s_w2)
    acc2 = _dw2_acc_batch(mp1_out, dw2_w_q, dw2_b_q)
    dw2_out = np.clip(np.right_shift(acc2.astype(np.int32), np.int32(shift_dw2)), 0, 127).astype(np.uint8)
    s_y2 = s_y1 * s_w2 * float(1 << shift_dw2)

    s_w3 = maxabs_scale(pw2_w_f, 127)
    pw2_w_q = quantize_weights(pw2_w_f, s_w3)
    pw2_b_q = quantize_bias(pw2_b_f, s_y2, s_w3)
    acc3 = _pw2_acc_batch(dw2_out, pw2_w_q, pw2_b_q)
    pw2_out = np.clip(np.right_shift(acc3.astype(np.int32), np.int32(shift_pw2)), 0, 127).astype(np.uint8)
    mp2_out = pw2_out.reshape(-1, 8, 2, 8, 2, 16).max(axis=(2, 4))
    pool_out = _dual_pool_batch(mp2_out)
    s_y3 = s_y2 * s_w3 * float(1 << shift_pw2)

    # Compute FC weight scale strictly from active class rows
    s_wfc = maxabs_scale(fc_w_f[:active_classes], 127)
    fc_w_q = quantize_weights(fc_w_f, s_wfc)
    fc_b_q = quantize_bias(fc_b_f, s_y3, s_wfc)
    _lock_reserved_fc(fc_w_q, fc_b_q, shift_fc, active_classes)
    acc_fc = fc_b_q.astype(np.int64)[None, :] + pool_out.astype(np.int64) @ fc_w_q.astype(np.int64).T
    logits = np.clip(np.right_shift(acc_fc.astype(np.int32), np.int32(shift_fc)), -127, 127).astype(np.int8)
    preds = np.array([argmax_sequential(row) for row in logits], dtype=np.int64)
    metrics = compute_classification_metrics(
        calib_labels.astype(np.int64),
        preds,
        n_classes=NUM_CLASSES,
        active_classes=active_classes,
    )
    score = (
        round(float(metrics["macro_f1"]), 6),
        round(float(metrics["balanced_accuracy"]), 6),
        round(float(metrics["accuracy"]), 6),
    )
    s_logits = s_y3 * s_wfc * float(1 << shift_fc)

    params = CnnParams(
        conv1_w=conv1_w_q,
        dw2_w=dw2_w_q,
        pw2_w=pw2_w_q,
        fc_w=fc_w_q,
        conv1_b=conv1_b_q,
        dw2_b=dw2_b_q,
        pw2_b=pw2_b_q,
        fc_b=fc_b_q,
        shift_c1=shift_c1,
        shift_dw2=shift_dw2,
        shift_pw2=shift_pw2,
        shift_fc=shift_fc,
    )
    info = {
        "calib_accuracy": float(metrics["accuracy"]),
        "calib_balanced_accuracy": float(metrics["balanced_accuracy"]),
        "calib_macro_f1": float(metrics["macro_f1"]),
        "weight_scales": {
            "conv1": s_w1,
            "dw2": s_w2,
            "pw2": s_w3,
            "fc": s_wfc,
        },
        "activation_scales": {
            "conv1": s_y1,
            "dw2": s_y2,
            "pw2_pool": s_y3,
            "logits": s_logits,
        },
        "shifts": {
            "conv1": shift_c1,
            "dw2": shift_dw2,
            "pw2": shift_pw2,
            "fc": shift_fc,
        },
    }
    return params, info, score


def _calibrate_params_for_percentile(
    conv1_w_f: np.ndarray,
    dw2_w_f: np.ndarray,
    pw2_w_f: np.ndarray,
    fc_w_f: np.ndarray,
    conv1_b_f: np.ndarray,
    dw2_b_f: np.ndarray,
    pw2_b_f: np.ndarray,
    fc_b_f: np.ndarray,
    calib_specs: np.ndarray,
    calib_labels: np.ndarray,
    input_scale: float,
    percentile: float,
    active_classes: int,
) -> tuple[CnnParams, dict[str, object], tuple[float, float, float]]:
    s_w1 = maxabs_scale(conv1_w_f, 127)
    conv1_w_q = quantize_weights(conv1_w_f, s_w1)
    conv1_b_q = quantize_bias(conv1_b_f, input_scale, s_w1)
    acc1 = _conv1_acc_batch(calib_specs, conv1_w_q, conv1_b_q)
    shift_c1 = _calibrate_shift_from_accumulators(acc1, percentile=percentile, target_peak=127.0, positive_only=True)
    c1_out = np.clip(np.right_shift(acc1.astype(np.int32), np.int32(shift_c1)), 0, 127).astype(np.uint8)
    mp1_out = c1_out.reshape(-1, 16, 2, 16, 2, 8).max(axis=(2, 4))
    s_y1 = input_scale * s_w1 * float(1 << shift_c1)

    s_w2 = maxabs_scale(dw2_w_f, 127)
    dw2_w_q = quantize_weights(dw2_w_f, s_w2)
    dw2_b_q = quantize_bias(dw2_b_f, s_y1, s_w2)
    acc2 = _dw2_acc_batch(mp1_out, dw2_w_q, dw2_b_q)
    shift_dw2 = _calibrate_shift_from_accumulators(acc2, percentile=percentile, target_peak=127.0, positive_only=True)
    dw2_out = np.clip(np.right_shift(acc2.astype(np.int32), np.int32(shift_dw2)), 0, 127).astype(np.uint8)
    s_y2 = s_y1 * s_w2 * float(1 << shift_dw2)

    s_w3 = maxabs_scale(pw2_w_f, 127)
    pw2_w_q = quantize_weights(pw2_w_f, s_w3)
    pw2_b_q = quantize_bias(pw2_b_f, s_y2, s_w3)
    acc3 = _pw2_acc_batch(dw2_out, pw2_w_q, pw2_b_q)
    shift_pw2 = _calibrate_shift_from_accumulators(acc3, percentile=percentile, target_peak=127.0, positive_only=True)
    pw2_out = np.clip(np.right_shift(acc3.astype(np.int32), np.int32(shift_pw2)), 0, 127).astype(np.uint8)
    mp2_out = pw2_out.reshape(-1, 8, 2, 8, 2, 16).max(axis=(2, 4))
    pool_out = _dual_pool_batch(mp2_out)
    s_y3 = s_y2 * s_w3 * float(1 << shift_pw2)

    s_wfc = maxabs_scale(fc_w_f[:active_classes], 127)
    fc_w_q = quantize_weights(fc_w_f, s_wfc)
    fc_b_q = quantize_bias(fc_b_f, s_y3, s_wfc)
    acc_fc = fc_b_q.astype(np.int64)[None, :] + pool_out.astype(np.int64) @ fc_w_q.astype(np.int64).T
    shift_fc = _calibrate_shift_from_accumulators(
        acc_fc[:, :active_classes], percentile=percentile, target_peak=110.0, positive_only=False
    )
    params, info, score = _quantize_with_shifts(
        conv1_w_f,
        dw2_w_f,
        pw2_w_f,
        fc_w_f,
        conv1_b_f,
        dw2_b_f,
        pw2_b_f,
        fc_b_f,
        calib_specs,
        calib_labels,
        input_scale,
        (shift_c1, shift_dw2, shift_pw2, shift_fc),
        active_classes,
    )
    info["percentile"] = percentile
    return params, info, score


def export_checkpoint(
    checkpoint_path: Path,
    modality: str,
    args: argparse.Namespace,
    device: torch.device,
) -> dict[str, object]:
    data_dir = resolve_data_dir(args.data_dir, args.dataset)
    active_classes = infer_active_classes(data_dir, modality)
    model, ckpt = load_model(checkpoint_path, device)
    ckpt_args = ckpt.get("args", {})
    input_divisor = float(ckpt_args.get("input_divisor", 1.0))
    input_scale = 1.0 / input_divisor

    conv1_w_f = tensor_to_numpy(model.conv1.conv.weight).reshape(8, 3, 3)
    dw2_w_f = tensor_to_numpy(model.dw2.conv.weight).reshape(8, 3, 3)
    pw2_w_f = tensor_to_numpy(model.pw2.conv.weight).reshape(16, 8)
    fc_w_f = tensor_to_numpy(model.fc.linear.weight).reshape(NUM_CLASSES, 128)

    conv1_b_f = tensor_to_numpy(model.conv1.conv.bias).reshape(8)
    dw2_b_f = tensor_to_numpy(model.dw2.conv.bias).reshape(8)
    pw2_b_f = tensor_to_numpy(model.pw2.conv.bias).reshape(16)
    fc_b_f = tensor_to_numpy(model.fc.linear.bias).reshape(NUM_CLASSES)

    spec_path = ensure_spectrogram_cache(data_dir, modality, args.calibration_split)
    calib_specs = np.load(spec_path)
    calib_labels = np.load(data_dir / f"{modality}_{args.calibration_split}_y.npy")
    if args.max_calibration_samples is not None:
        calib_specs = calib_specs[: args.max_calibration_samples]
        calib_labels = calib_labels[: args.max_calibration_samples]

    best_params: CnnParams | None = None
    best_info: dict[str, object] | None = None
    best_score = (-1.0, -1.0, -1.0)
    for pct in args.percentiles:
        cand_params, cand_info, cand_score = _calibrate_params_for_percentile(
            conv1_w_f,
            dw2_w_f,
            pw2_w_f,
            fc_w_f,
            conv1_b_f,
            dw2_b_f,
            pw2_b_f,
            fc_b_f,
            calib_specs,
            calib_labels,
            input_scale,
            pct,
            active_classes,
        )
        print(
            f"  [{modality.upper()}] percentile={pct:6.2f} -> "
            f"shifts=({cand_params.shift_c1},{cand_params.shift_dw2},{cand_params.shift_pw2},{cand_params.shift_fc}) "
            f"val_f1={cand_score[0]:.4f} val_bal={cand_score[1]:.4f} val_acc={cand_score[2]:.4f}"
        )
        if cand_score > best_score:
            best_score = cand_score
            best_params = cand_params
            best_info = cand_info

    assert best_params is not None and best_info is not None

    # Local +/-1 coordinate shift refinement strictly on calibration split (val)
    cur_shifts = [best_params.shift_c1, best_params.shift_dw2, best_params.shift_pw2, best_params.shift_fc]
    for _pass in range(2):
        improved = False
        for layer_idx in range(4):
            base_s = cur_shifts[layer_idx]
            for delta in (-1, 1):
                cand_s = base_s + delta
                if not (SHIFT_MIN <= cand_s <= SHIFT_MAX):
                    continue
                trial = list(cur_shifts)
                trial[layer_idx] = cand_s
                cand_params, cand_info, cand_score = _quantize_with_shifts(
                    conv1_w_f,
                    dw2_w_f,
                    pw2_w_f,
                    fc_w_f,
                    conv1_b_f,
                    dw2_b_f,
                    pw2_b_f,
                    fc_b_f,
                    calib_specs,
                    calib_labels,
                    input_scale,
                    (trial[0], trial[1], trial[2], trial[3]),
                    active_classes,
                )
                if cand_score > best_score:
                    best_score = cand_score
                    best_params = cand_params
                    cand_info["percentile"] = best_info.get("percentile", 99.5)
                    cand_info["shift_refined"] = True
                    best_info = cand_info
                    cur_shifts = trial
                    improved = True
                    print(
                        f"  [{modality.upper()}] shift refine -> "
                        f"shifts={tuple(cur_shifts)} val_f1={best_score[0]:.4f} "
                        f"val_bal={best_score[1]:.4f} val_acc={best_score[2]:.4f}"
                    )
        if not improved:
            break

    ref_check = cnn_forward(calib_specs[0], best_params)
    assert ref_check["logits"].shape == (NUM_CLASSES,)
    if active_classes < NUM_CLASSES:
        assert int(ref_check["logits"][active_classes]) == -127

    payload = encode_weight_image(best_params)
    assert len(payload) == IMAGE_BYTES
    out_hex = args.weights_dir / f"{modality}_weights.hex"
    write_hex(out_hex, payload)

    if args.update_rtl:
        rtl_dir = ROOT / "rtl" / "roms" / modality
        write_hex(rtl_dir / "cnn_weights.hex", payload)
        write_mi(rtl_dir / "cnn_weights.mi", payload)

    metadata = {
        "model_version": "tinycnn_v2",
        "dataset": args.dataset,
        "tile_bytes": IMAGE_BYTES,
        "stage": "percentile_calibrated_export",
        "modality": modality,
        "checkpoint": str(checkpoint_path.relative_to(ROOT) if checkpoint_path.is_relative_to(ROOT) else checkpoint_path),
        "num_classes": NUM_CLASSES,
        "active_classes": active_classes,
        "input_divisor": input_divisor,
        "input_scale": input_scale,
        **best_info,
        "hex": str(out_hex.relative_to(ROOT) if out_hex.is_relative_to(ROOT) else out_hex),
    }
    meta_path = args.weights_dir / f"{modality}_quantization.json"
    meta_path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    return metadata


def run_pack_weight_image() -> None:
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "ml" / "quantization" / "pack_weight_image.py"),
            "--project-root",
            str(ROOT),
            "--out",
            "ml/weights/biomed_weights.bin",
            "--manifest",
            "ml/weights/biomed_weights_manifest.json",
        ],
        cwd=ROOT,
        check=True,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=["real", "synthetic"], default="real")
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--checkpoint-dir", type=Path, default=SOFTWARE / "checkpoints")
    parser.add_argument("--weights-dir", type=Path, default=SOFTWARE / "weights")
    parser.add_argument("--modalities", nargs="+", choices=["all", *MODALITIES], default=["all"])
    parser.add_argument("--calibration-split", choices=["train", "val", "test"], default="val")
    parser.add_argument(
        "--percentiles",
        type=float,
        nargs="+",
        default=[95.0, 97.5, 98.5, 99.0, 99.5, 99.9, 99.99, 100.0],
        help="Candidate activation percentiles to evaluate on calibration split.",
    )
    parser.add_argument("--max-calibration-samples", type=int, default=None)
    parser.add_argument("--device", choices=["cpu", "cuda", "mps", "auto"], default="cpu")
    parser.add_argument("--no-update-rtl", dest="update_rtl", action="store_false")
    parser.add_argument("--no-pack", dest="pack", action="store_false")
    parser.set_defaults(update_rtl=True, pack=True)
    return parser.parse_args()


def pick_device(name: str) -> torch.device:
    if name == "auto":
        if torch.cuda.is_available():
            return torch.device("cuda")
        if getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
            return torch.device("mps")
        return torch.device("cpu")
    return torch.device(name)


def main() -> int:
    args = parse_args()
    args.weights_dir.mkdir(parents=True, exist_ok=True)
    device = pick_device(args.device)
    modalities = list(MODALITIES) if "all" in args.modalities else args.modalities

    summary = {}
    for modality in modalities:
        ckpt = args.checkpoint_dir / f"{modality}_best_qat.pt"
        if not ckpt.exists():
            raise FileNotFoundError(f"missing checkpoint: {ckpt}")
        print(f"Exporting {modality.upper()} from {ckpt} (dataset={args.dataset})")
        summary[modality] = export_checkpoint(ckpt, modality, args, device)

    summary_path = args.weights_dir / "export_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {summary_path}")

    if args.pack:
        if not args.update_rtl:
            raise ValueError("--no-update-rtl cannot be combined with packing via pack_weight_image.py")
        run_pack_weight_image()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
