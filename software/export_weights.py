"""Export QAT TinyCNN checkpoints to hardware weight images."""

from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import torch
from torch.utils.data import DataLoader

ROOT = Path(__file__).resolve().parents[1]
SOFTWARE = Path(__file__).resolve().parent
sys.path.insert(0, str(SOFTWARE))

from common.model import TinyCNN  # noqa: E402
from common.weight_image import CnnParams, encode_weight_image  # noqa: E402
from train import NUM_CLASSES, MODALITIES, SpectrogramDataset, ensure_spectrogram_cache  # noqa: E402

FIXED_SHIFTS = (7, 7, 7, 6)
INT32_MIN = -(2**31)
INT32_MAX = 2**31 - 1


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
    q = np.clip(q, INT32_MIN, INT32_MAX)
    return q.astype(np.int32)


def observer_scale(fake_quant: torch.nn.Module) -> float:
    """Return the learned symmetric-QAT step size as a positive scalar."""
    value = float(fake_quant.scale.detach().cpu().reshape(-1)[0].item())
    return max(value, 1e-12)


def hardware_weight_scale(
    weights: np.ndarray,
    input_scale: float,
    target_output_scale: float,
    shift: int,
) -> float:
    """Choose a weight step compatible with a shift-only RTL requantizer.

    The accelerator cannot apply an arbitrary per-layer multiplier: its real
    output step is ``input_step * weight_step * 2**shift``.  Match the QAT
    observer's activation step where possible, while never choosing a weight
    step below the no-clipping max-absolute bound.
    """
    required = target_output_scale / max(input_scale * (2**shift), 1e-30)
    return max(maxabs_scale(weights), required)


def write_hex(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(f"{byte:02x}" for byte in payload) + "\n", encoding="ascii")


def write_mi(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = [
        "#File_format=Hex",
        "#Address_depth=512",
        "#Data_width=8",
        "#Data_format=hex",
        "#version=1.0",
        "#Data",
    ]
    body = [f"{byte:02x}" for byte in payload]
    path.write_text("\n".join(header + body) + "\n", encoding="ascii")


def load_model(checkpoint_path: Path, device: torch.device) -> tuple[TinyCNN, dict]:
    ckpt = torch.load(checkpoint_path, map_location=device, weights_only=False)
    model = TinyCNN(num_classes=int(ckpt.get("num_classes", NUM_CLASSES)), qat=True).to(device)
    model.load_state_dict(ckpt["model_state"])
    model.disable_fake_quant()
    model.eval()
    return model, ckpt


def collect_logits(
    model: TinyCNN,
    data_dir: Path,
    modality: str,
    split: str,
    device: torch.device,
    batch_size: int,
    max_samples: int | None,
    input_divisor: float,
) -> np.ndarray:
    spec_path = ensure_spectrogram_cache(data_dir, modality, split)
    dataset = SpectrogramDataset(
        spec_path,
        data_dir / f"{modality}_{split}_y.npy",
        input_divisor=input_divisor,
    )
    loader = DataLoader(dataset, batch_size=batch_size, shuffle=False)
    logits = []
    seen = 0
    with torch.no_grad():
        for xb, _ in loader:
            if max_samples is not None and seen >= max_samples:
                break
            if max_samples is not None and seen + xb.shape[0] > max_samples:
                xb = xb[: max_samples - seen]
            xb = xb.to(device)
            logits.append(model(xb).cpu().numpy())
            seen += int(xb.shape[0])
    return np.concatenate(logits, axis=0) if logits else np.zeros((0, NUM_CLASSES), dtype=np.float32)


def tensor_to_numpy(tensor: torch.Tensor) -> np.ndarray:
    return tensor.detach().cpu().numpy().astype(np.float64)


def export_checkpoint(
    checkpoint_path: Path,
    modality: str,
    args: argparse.Namespace,
    device: torch.device,
) -> dict[str, object]:
    model, ckpt = load_model(checkpoint_path, device)
    ckpt_args = ckpt.get("args", {})
    input_divisor = float(ckpt_args.get("input_divisor", 1.0))
    input_scale = 1.0 / input_divisor

    dw1_w_f = tensor_to_numpy(model.dw1.conv.weight).reshape(1, 3, 3)
    pw1_w_f = tensor_to_numpy(model.pw1.conv.weight).reshape(8, 1)
    dw2_w_f = tensor_to_numpy(model.dw2.conv.weight).reshape(8, 3, 3)
    pw2_w_f = tensor_to_numpy(model.pw2.conv.weight).reshape(16, 8)
    fc_w_f = tensor_to_numpy(model.fc.linear.weight).reshape(NUM_CLASSES, 16)

    dw1_b_f = tensor_to_numpy(model.dw1.conv.bias).reshape(1)
    pw1_b_f = tensor_to_numpy(model.pw1.conv.bias).reshape(8)
    dw2_b_f = tensor_to_numpy(model.dw2.conv.bias).reshape(8)
    pw2_b_f = tensor_to_numpy(model.pw2.conv.bias).reshape(16)
    fc_b_f = tensor_to_numpy(model.fc.linear.bias).reshape(NUM_CLASSES)

    qat_target_scales = {
        "dw1": observer_scale(model.relu1_fake_quant),
        "pw1": observer_scale(model.relu2_fake_quant),
        "dw2": observer_scale(model.relu3_fake_quant),
        "pw2": observer_scale(model.relu4_fake_quant),
        "logits": observer_scale(model.fc.activation_fake_quant),
    }

    s_w_dw1 = hardware_weight_scale(
        dw1_w_f, input_scale, qat_target_scales["dw1"], FIXED_SHIFTS[0]
    )
    s_y_dw1 = input_scale * s_w_dw1 * (2 ** FIXED_SHIFTS[0])
    s_w_pw1 = hardware_weight_scale(
        pw1_w_f, s_y_dw1, qat_target_scales["pw1"], FIXED_SHIFTS[1]
    )
    s_y_pw1 = s_y_dw1 * s_w_pw1 * (2 ** FIXED_SHIFTS[1])
    s_w_dw2 = hardware_weight_scale(
        dw2_w_f, s_y_pw1, qat_target_scales["dw2"], FIXED_SHIFTS[2]
    )
    s_y_dw2 = s_y_pw1 * s_w_dw2 * (2 ** FIXED_SHIFTS[2])
    s_w_pw2 = hardware_weight_scale(
        pw2_w_f, s_y_dw2, qat_target_scales["pw2"], FIXED_SHIFTS[3]
    )
    s_y_pw2 = s_y_dw2 * s_w_pw2 * (2 ** FIXED_SHIFTS[3])
    s_gap = s_y_pw2
    s_w_fc = maxabs_scale(fc_w_f)

    logits = collect_logits(
        model,
        args.data_dir,
        modality,
        args.calibration_split,
        device,
        args.batch_size,
        args.max_calibration_samples,
        input_divisor,
    )
    desired_s_logits = qat_target_scales["logits"]
    fc_base = max(s_gap * s_w_fc, 1e-30)
    shift_fc = int(round(math.log2(desired_s_logits / fc_base)))
    shift_fc = int(np.clip(shift_fc, 0, 31))
    s_logits = fc_base * (2 ** shift_fc)

    params = CnnParams(
        dw1_w=quantize_weights(dw1_w_f, s_w_dw1),
        pw1_w=quantize_weights(pw1_w_f, s_w_pw1),
        dw2_w=quantize_weights(dw2_w_f, s_w_dw2),
        pw2_w=quantize_weights(pw2_w_f, s_w_pw2),
        fc_w=quantize_weights(fc_w_f, s_w_fc),
        dw1_b=quantize_bias(dw1_b_f, input_scale, s_w_dw1),
        pw1_b=quantize_bias(pw1_b_f, s_y_dw1, s_w_pw1),
        dw2_b=quantize_bias(dw2_b_f, s_y_pw1, s_w_dw2),
        pw2_b=quantize_bias(pw2_b_f, s_y_dw2, s_w_pw2),
        fc_b=quantize_bias(fc_b_f, s_gap, s_w_fc),
        shift_dw1=FIXED_SHIFTS[0],
        shift_pw1=FIXED_SHIFTS[1],
        shift_dw2=FIXED_SHIFTS[2],
        shift_pw2=FIXED_SHIFTS[3],
        shift_fc=shift_fc,
    )

    payload = encode_weight_image(params)
    out_hex = args.weights_dir / f"{modality}_weights.hex"
    write_hex(out_hex, payload)

    if args.update_rtl:
        rtl_dir = ROOT / "rtl" / "gowin_bsram" / modality
        write_hex(rtl_dir / "cnn_weights.hex", payload)
        write_mi(rtl_dir / "cnn_weights.mi", payload)

    metadata = {
        "stage": "hardware_finetune_initializer",
        "modality": modality,
        "checkpoint": str(checkpoint_path.relative_to(ROOT) if checkpoint_path.is_relative_to(ROOT) else checkpoint_path),
        "num_classes": NUM_CLASSES,
        "input_divisor": input_divisor,
        "input_scale": input_scale,
        "weight_scales": {
            "dw1": s_w_dw1,
            "pw1": s_w_pw1,
            "dw2": s_w_dw2,
            "pw2": s_w_pw2,
            "fc": s_w_fc,
        },
        "activation_scales": {
            "dw1": s_y_dw1,
            "pw1": s_y_pw1,
            "dw2": s_y_dw2,
            "pw2_gap": s_gap,
            "logits": s_logits,
            "logits_desired": desired_s_logits,
        },
        "qat_target_activation_scales": qat_target_scales,
        "shifts": {
            "dw1": FIXED_SHIFTS[0],
            "pw1": FIXED_SHIFTS[1],
            "dw2": FIXED_SHIFTS[2],
            "pw2": FIXED_SHIFTS[3],
            "fc": shift_fc,
        },
        "hex": str(out_hex.relative_to(ROOT) if out_hex.is_relative_to(ROOT) else out_hex),
    }
    meta_path = args.weights_dir / f"{modality}_quantization.json"
    meta_path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    return metadata


def run_pack_weight_image() -> None:
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "software" / "pack_weight_image.py"),
            "--project-root",
            str(ROOT),
            "--out",
            "artifacts/weights/biomed_weights.bin",
            "--manifest",
            "artifacts/weights/biomed_weights_manifest.json",
        ],
        cwd=ROOT,
        check=True,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=SOFTWARE / "dataset")
    parser.add_argument("--checkpoint-dir", type=Path, default=SOFTWARE / "checkpoints")
    parser.add_argument("--weights-dir", type=Path, default=SOFTWARE / "weights")
    parser.add_argument("--modalities", nargs="+", choices=["all", *MODALITIES], default=["all"])
    parser.add_argument("--calibration-split", choices=["train", "val", "test"], default="val")
    parser.add_argument("--batch-size", type=int, default=256)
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
        print(f"Exporting {modality.upper()} from {ckpt}")
        summary[modality] = export_checkpoint(ckpt, modality, args, device)

    summary_path = args.weights_dir / "export_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {summary_path}")

    if args.pack:
        if not args.update_rtl:
            raise ValueError("--no-update-rtl cannot be combined with packing via the existing pack tool")
        run_pack_weight_image()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
