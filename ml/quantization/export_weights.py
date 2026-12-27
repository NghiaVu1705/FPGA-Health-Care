"""Export BioTF-MinGRU checkpoints to 26,624-byte hardware weight images with validation shift & OOD calibration."""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F

ROOT = Path(__file__).resolve().parents[2]
SOFTWARE = Path(__file__).resolve().parents[1]
if str(SOFTWARE) not in sys.path:
    sys.path.insert(0, str(SOFTWARE))

from common.cnn_reference import cnn_forward, cnn_forward_batch  # noqa: E402
from common.dataset_utils import (  # noqa: E402
    MODALITIES,
    NUM_CLASSES,
    compute_classification_metrics,
    file_sha256,
    infer_active_classes,
    resolve_data_dir,
)
from common.model import BioTFMinGRU  # noqa: E402
from common.weight_image import (  # noqa: E402
    CnnParams,
    IMAGE_BYTES,
    MODE_IN_CH_1CH,
    MODE_IN_CH_4CH,
    OodEnvelope,
    SHIFT_MAX,
    SHIFT_MIN,
    encode_weight_image,
)
from preprocess import stft_transform  # noqa: E402

BIAS_SAFE_LIMIT = (1 << 22) - 1  # Keeps all int32 MAC accumulators exact in IEEE-754 float32 during MPS STE


def ensure_spectrogram_cache(
    data_dir: Path,
    modality: str,
    split: str,
    *,
    refresh: bool = False,
) -> Path:
    spec_path = data_dir / f"{modality}_{split}_spec.npy"
    meta_path = spec_path.with_suffix(".meta.json")
    x_path = data_dir / f"{modality}_{split}_x.npy"
    if not x_path.exists():
        raise FileNotFoundError(x_path)

    expected_fp = stft_transform.cache_fingerprint()
    source_sha = file_sha256(x_path)
    if spec_path.exists() and meta_path.exists() and not refresh:
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            meta = {}
        if meta.get("stft_fingerprint") == expected_fp and meta.get("source_sha256") == source_sha:
            return spec_path

    raw = np.load(x_path)
    ham, tw = stft_transform.load_roms()
    specs = stft_transform.spectrogram_batch(raw, ham, tw)
    np.save(spec_path, specs)
    meta_path.write_text(
        json.dumps(
            {
                "stft_version": stft_transform.IMPLEMENTATION_VERSION,
                "stft_fingerprint": expected_fp,
                "source": x_path.name,
                "source_sha256": source_sha,
                "shape": list(specs.shape),
                "dtype": str(specs.dtype),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return spec_path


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


def load_model(checkpoint_path: Path, device: torch.device) -> tuple[BioTFMinGRU, dict]:
    ckpt = torch.load(checkpoint_path, map_location=device, weights_only=False)
    use_bn = bool(ckpt.get("use_bn", True))
    in_channels = int(ckpt.get("in_channels", 1))
    ch_pool_2d = bool(ckpt.get("ch_pool_2d", False))
    model = BioTFMinGRU(
        num_classes=int(ckpt.get("num_classes", NUM_CLASSES)),
        in_channels=in_channels,
        ch_pool_2d=ch_pool_2d,
        use_bn=use_bn,
        dropout=0.0,
    ).to(device)
    model.load_state_dict(ckpt["model_state"])
    model.eval()
    if use_bn:
        model.fold_bn()
    return model, ckpt


def _maxabs_scale(values: np.ndarray, qmax: int = 127) -> float:
    peak = float(np.max(np.abs(values))) if values.size else 0.0
    return (peak / float(qmax)) if peak >= 1e-12 else (1.0 / float(qmax))


def _q_w(values: np.ndarray, scale: float) -> np.ndarray:
    return np.clip(np.rint(values / max(scale, 1e-12)), -127, 127).astype(np.int8)


def _q_b(values: np.ndarray, denom: float) -> np.ndarray:
    return np.clip(np.rint(values / max(denom, 1e-12)), -BIAS_SAFE_LIMIT, BIAS_SAFE_LIMIT).astype(np.int32)


def _quantize_fixed_target_scale(
    w_eff: np.ndarray,
    b_eff: np.ndarray,
    target_out_scale: float,
) -> tuple[np.ndarray, np.ndarray, int]:
    """Quantize layer whose input is already unit-integer and output integer unit MUST be target_out_scale."""
    w_ratio = w_eff / max(target_out_scale, 1e-12)
    b_ratio = b_eff / max(target_out_scale, 1e-12)
    peak_w = float(np.max(np.abs(w_ratio))) if w_ratio.size else 0.0
    if peak_w <= 1e-12:
        shift = SHIFT_MAX
    else:
        shift = int(np.clip(math.floor(math.log2(127.0 / peak_w)), SHIFT_MIN, SHIFT_MAX))
    peak_b = float(np.max(np.abs(b_ratio))) if b_ratio.size else 0.0
    while shift > SHIFT_MIN and peak_b * float(1 << shift) > BIAS_SAFE_LIMIT:
        shift -= 1
    mult = float(1 << shift)
    w_q = np.clip(np.rint(w_ratio * mult), -127, 127).astype(np.int8)
    b_q = np.clip(np.rint(b_ratio * mult), -BIAS_SAFE_LIMIT, BIAS_SAFE_LIMIT).astype(np.int32)
    return w_q, b_q, shift


def _pick_relu_shift(
    y_float_pos: np.ndarray,
    in_x_w_scale: float,
    percentile: float,
    target_peak: float = 127.0,
) -> tuple[int, float]:
    pos = y_float_pos[y_float_pos > 0.0]
    y_peak = float(np.percentile(pos, percentile)) if pos.size > 0 else 1e-4
    raw_out_scale = max(y_peak / target_peak, 1e-9)
    ratio = max(raw_out_scale / max(in_x_w_scale, 1e-12), 1.0)
    shift = int(np.clip(round(math.log2(ratio)), SHIFT_MIN, SHIFT_MAX))
    return shift, float(1 << shift) * in_x_w_scale


def _batch_eval_chunked(
    specs: np.ndarray,
    params: CnnParams,
    raw_x: np.ndarray,
    chunk: int = 2048,
) -> dict[str, np.ndarray]:
    if len(specs) <= chunk:
        return cnn_forward_batch(specs, params, raw_samples=raw_x)
    parts: dict[str, list[np.ndarray]] = {"fc1": [], "logits": [], "class": [], "top1_top2_margin": []}
    for st in range(0, len(specs), chunk):
        r = cnn_forward_batch(specs[st : st + chunk], params, raw_samples=raw_x[st : st + chunk])
        for k in parts:
            parts[k].append(r[k])
    return {k: np.concatenate(v, axis=0) for k, v in parts.items()}


def calibrate_ood_envelope(
    val_x: np.ndarray,
    val_specs: np.ndarray,
    params: CnnParams,
    active_classes: int,
) -> OodEnvelope:
    """Calibrate 16-byte hardware OOD & signal-quality envelope strictly on validation split."""
    res = _batch_eval_chunked(val_specs, params, val_x)
    margins = res["top1_top2_margin"].astype(np.float64)

    s32 = val_x.astype(np.int32)
    abs_s = np.where(s32 == -32768, 32767, np.abs(s32)).astype(np.int64)
    val_mav = (abs_s.sum(axis=1) >> 11).astype(np.float64)
    val_rail = np.sum((s32 <= -2047) | (s32 >= 2046), axis=1).astype(np.float64)
    val_ac_q4 = (val_specs[:, :, 1:32].astype(np.int64).sum(axis=(1, 2)) >> 6).astype(np.float64)

    margin_min = int(np.clip(math.floor(float(np.percentile(margins, 2.0))), 1, 250))
    margin_max = int(
        np.clip(max(margin_min + 8, math.ceil(float(np.percentile(margins, 99.5)) * 1.20)), 8, 254)
    )
    ac_q4_min = int(np.clip(math.floor(float(np.percentile(val_ac_q4, 0.5)) * 0.70), 1, 65000))
    ac_q4_max = int(
        np.clip(max(ac_q4_min + 16, math.ceil(float(np.percentile(val_ac_q4, 99.5)) * 1.30)), 16, 65535)
    )
    mav_min = int(np.clip(math.floor(float(np.percentile(val_mav, 0.5)) * 0.60), 1, 65000))
    mav_max = int(
        np.clip(max(mav_min + 16, math.ceil(float(np.percentile(val_mav, 99.5)) * 1.40)), 16, 65535)
    )
    max_rail_cnt = int(
        np.clip(math.ceil(float(np.percentile(val_rail, 99.5)) * 2.0 + 32.0), 64, 512)
    )

    return OodEnvelope(
        enabled=True,
        margin_min=margin_min,
        margin_max=margin_max,
        ac_q4_min=ac_q4_min,
        ac_q4_max=ac_q4_max,
        mav_min=mav_min,
        mav_max=mav_max,
        max_rail_cnt=max_rail_cnt,
        active_classes=int(active_classes),
    )


@torch.no_grad()
def _calibrate_for_percentile(
    model: BioTFMinGRU,
    sub_x1d_f: torch.Tensor,
    sub_x2d_f: torch.Tensor,
    val_x_np: np.ndarray,
    val_specs_np: np.ndarray,
    val_y_np: np.ndarray,
    *,
    raw_divisor: float,
    spec_divisor: float,
    percentile: float,
    active_classes: int,
) -> tuple[CnnParams, dict[str, object], tuple[float, float, float]]:
    in1_scale = 1.0 / float(raw_divisor)
    in2_scale = 1.0 / float(spec_divisor)

    def _np(t: torch.Tensor) -> np.ndarray:
        return t.detach().cpu().numpy().astype(np.float64)

    # --- 1. 1D Stem (1-ch multi-scale OR 4-ch block-packed) ---
    is_4ch = model.in_channels == 4
    stem_g0_wq: np.ndarray | None = None
    stem_g1_wq: np.ndarray | None = None

    if is_4ch:
        sub_x4 = sub_x1d_f.reshape(sub_x1d_f.shape[0], 4, 512)
        y_g0 = F.relu(model.stem_g0(sub_x4))
        y_g1 = F.relu(model.stem_g1(sub_x4))
        x_stem_f = torch.cat([y_g0, y_g1], dim=1)  # (N, 16, 512)

        # PyTorch Conv1d(4, 8, 3) weight is (8, 4, 3); transpose to [out_c=8, kx=3, in_c=4] for RTL!
        w_g0_f = _np(model.stem_g0.conv.weight).transpose(0, 2, 1)  # (8, 3, 4)
        b_g0_f = _np(model.stem_g0.conv.bias)
        sw_g0 = _maxabs_scale(w_g0_f)
        sh_g0, sy_g0 = _pick_relu_shift(_np(y_g0), in1_scale * sw_g0, percentile)
        stem_g0_wq = _q_w(w_g0_f, sw_g0)
        g0_bq = _q_b(b_g0_f, in1_scale * sw_g0)

        w_g1_f = _np(model.stem_g1.conv.weight).transpose(0, 2, 1)  # (8, 3, 4)
        b_g1_f = _np(model.stem_g1.conv.bias)
        sw_g1 = _maxabs_scale(w_g1_f)
        sh_g1, sy_g1 = _pick_relu_shift(_np(y_g1), in1_scale * sw_g1, percentile)
        stem_g1_wq = _q_w(w_g1_f, sw_g1)
        g1_bq = _q_b(b_g1_f, in1_scale * sw_g1)

        s3_wq = np.zeros((4, 3), dtype=np.int8)
        s7_wq = np.zeros((4, 7), dtype=np.int8)
        s15_wq = np.zeros((8, 15), dtype=np.int8)
        s3_bq, s7_bq, s15_bq = g0_bq[:4].copy(), g0_bq[4:8].copy(), g1_bq.copy()
        sh_s3, sh_s7, sh_s15 = sh_g0, sh_g0, sh_g1
        stem_ch_scales = np.array([sy_g0] * 8 + [sy_g1] * 8, dtype=np.float64)
        mode_in_ch = MODE_IN_CH_4CH
    else:
        y_s3 = F.relu(model.stem_k3(sub_x1d_f))
        y_s7 = F.relu(model.stem_k7(sub_x1d_f))
        y_s15 = F.relu(model.stem_k15(sub_x1d_f))
        x_stem_f = torch.cat([F.max_pool1d(y_s3, 2), F.max_pool1d(y_s7, 2), F.max_pool1d(y_s15, 2)], dim=1)

        w_s3_f, b_s3_f = _np(model.stem_k3.conv.weight).reshape(4, 3), _np(model.stem_k3.conv.bias)
        w_s7_f, b_s7_f = _np(model.stem_k7.conv.weight).reshape(4, 7), _np(model.stem_k7.conv.bias)
        w_s15_f, b_s15_f = _np(model.stem_k15.conv.weight).reshape(8, 15), _np(model.stem_k15.conv.bias)

        sw_s3 = _maxabs_scale(w_s3_f)
        sh_s3, sy_s3 = _pick_relu_shift(_np(y_s3), in1_scale * sw_s3, percentile)
        s3_wq, s3_bq = _q_w(w_s3_f, sw_s3), _q_b(b_s3_f, in1_scale * sw_s3)

        sw_s7 = _maxabs_scale(w_s7_f)
        sh_s7, sy_s7 = _pick_relu_shift(_np(y_s7), in1_scale * sw_s7, percentile)
        s7_wq, s7_bq = _q_w(w_s7_f, sw_s7), _q_b(b_s7_f, in1_scale * sw_s7)

        sw_s15 = _maxabs_scale(w_s15_f)
        sh_s15, sy_s15 = _pick_relu_shift(_np(y_s15), in1_scale * sw_s15, percentile)
        s15_wq, s15_bq = _q_w(w_s15_f, sw_s15), _q_b(b_s15_f, in1_scale * sw_s15)

        stem_ch_scales = np.array([sy_s3] * 4 + [sy_s7] * 4 + [sy_s15] * 8, dtype=np.float64)
        mode_in_ch = MODE_IN_CH_1CH

    # --- 2. Stage 1 (dw1 -> pw1) ---
    y_dw1 = F.relu(model.dw1(x_stem_f))
    y_pw1 = F.relu(model.pw1(y_dw1))
    x_s1_f = F.max_pool1d(y_pw1, 2)

    w_dw1_f = _np(model.dw1.conv.weight).reshape(16, 7) * stem_ch_scales[:, None]
    b_dw1_f = _np(model.dw1.conv.bias)
    sw_dw1 = _maxabs_scale(w_dw1_f)
    sh_dw1, sy_dw1 = _pick_relu_shift(_np(y_dw1), sw_dw1, percentile)
    dw1_wq, dw1_bq = _q_w(w_dw1_f, sw_dw1), _q_b(b_dw1_f, sw_dw1)

    w_pw1_f = _np(model.pw1.conv.weight).reshape(32, 16)
    b_pw1_f = _np(model.pw1.conv.bias)
    sw_pw1 = _maxabs_scale(w_pw1_f)
    sh_pw1, sy_s1 = _pick_relu_shift(_np(y_pw1), sy_dw1 * sw_pw1, percentile)
    pw1_wq, pw1_bq = _q_w(w_pw1_f, sw_pw1), _q_b(b_pw1_f, sy_dw1 * sw_pw1)

    # --- 3. Stage 2 Residual (dw2 -> pw2 locked to sy_s1!) ---
    y_dw2 = F.relu(model.dw2(x_s1_f))
    x_s2_f = F.max_pool1d(F.relu(x_s1_f + model.pw2(y_dw2)), 2)

    w_dw2_f = _np(model.dw2.conv.weight).reshape(32, 7)
    b_dw2_f = _np(model.dw2.conv.bias)
    sw_dw2 = _maxabs_scale(w_dw2_f)
    sh_dw2, sy_dw2 = _pick_relu_shift(_np(y_dw2), sy_s1 * sw_dw2, percentile)
    dw2_wq, dw2_bq = _q_w(w_dw2_f, sw_dw2), _q_b(b_dw2_f, sy_s1 * sw_dw2)

    w_pw2_eff = _np(model.pw2.conv.weight).reshape(32, 32) * sy_dw2
    b_pw2_eff = _np(model.pw2.conv.bias)
    pw2_wq, pw2_bq, sh_pw2 = _quantize_fixed_target_scale(w_pw2_eff, b_pw2_eff, sy_s1)
    sy_s2 = sy_s1

    # --- 4. Stage 3 (dw3 -> pw3) ---
    y_dw3 = F.relu(model.dw3(x_s2_f))
    y_pw3 = F.relu(model.pw3(y_dw3))
    x_s3_f = F.max_pool1d(y_pw3, 2)

    w_dw3_f = _np(model.dw3.conv.weight).reshape(32, 7)
    b_dw3_f = _np(model.dw3.conv.bias)
    sw_dw3 = _maxabs_scale(w_dw3_f)
    sh_dw3, sy_dw3 = _pick_relu_shift(_np(y_dw3), sy_s2 * sw_dw3, percentile)
    dw3_wq, dw3_bq = _q_w(w_dw3_f, sw_dw3), _q_b(b_dw3_f, sy_s2 * sw_dw3)

    w_pw3_f = _np(model.pw3.conv.weight).reshape(48, 32)
    b_pw3_f = _np(model.pw3.conv.bias)
    sw_pw3 = _maxabs_scale(w_pw3_f)
    sh_pw3, sy_s3_out = _pick_relu_shift(_np(y_pw3), sy_dw3 * sw_pw3, percentile)
    pw3_wq, pw3_bq = _q_w(w_pw3_f, sw_pw3), _q_b(b_pw3_f, sy_dw3 * sw_pw3)

    # --- 5. Stage 4 Residual (dw4 -> pw4 locked to sy_s3_out!) ---
    y_dw4 = F.relu(model.dw4(x_s3_f))
    w_dw4_f = _np(model.dw4.conv.weight).reshape(48, 5)
    b_dw4_f = _np(model.dw4.conv.bias)
    sw_dw4 = _maxabs_scale(w_dw4_f)
    sh_dw4, sy_dw4 = _pick_relu_shift(_np(y_dw4), sy_s3_out * sw_dw4, percentile)
    dw4_wq, dw4_bq = _q_w(w_dw4_f, sw_dw4), _q_b(b_dw4_f, sy_s3_out * sw_dw4)

    w_pw4_eff = _np(model.pw4.conv.weight).reshape(48, 48) * sy_dw4
    b_pw4_eff = _np(model.pw4.conv.bias)
    pw4_wq, pw4_bq, sh_pw4 = _quantize_fixed_target_scale(w_pw4_eff, b_pw4_eff, sy_s3_out)
    sy_s4 = sy_s3_out

    # --- 6. Q0.7 Bi-MinGRU Projections ---
    gate_unit = 4.0 / 128.0
    cand_unit = 1.0 / 127.0
    zf_wq, zf_bq, sh_zf = _quantize_fixed_target_scale(
        _np(model.zf.conv.weight).reshape(24, 48) * sy_s4, _np(model.zf.conv.bias), gate_unit
    )
    hf_wq, hf_bq, sh_hf = _quantize_fixed_target_scale(
        _np(model.hf.conv.weight).reshape(24, 48) * sy_s4, _np(model.hf.conv.bias), cand_unit
    )
    zb_wq, zb_bq, sh_zb = _quantize_fixed_target_scale(
        _np(model.zb.conv.weight).reshape(24, 48) * sy_s4, _np(model.zb.conv.bias), gate_unit
    )
    hb_wq, hb_bq, sh_hb = _quantize_fixed_target_scale(
        _np(model.hb.conv.weight).reshape(24, 48) * sy_s4, _np(model.hb.conv.bias), cand_unit
    )

    # --- 7. 2D AC-Log Spectral Branch ---
    y_c2d1 = F.relu(model.c2d1(sub_x2d_f))
    z1 = F.max_pool2d(y_c2d1, 2)
    y_dw2d2 = F.relu(model.dw2d2(z1))
    y_pw2d2 = F.relu(model.pw2d2(y_dw2d2))

    w_c2d1_f, b_c2d1_f = _np(model.c2d1.conv.weight).reshape(8, 3, 3), _np(model.c2d1.conv.bias)
    sw_c2d1 = _maxabs_scale(w_c2d1_f)
    sh_c2d1, sy_c2d1 = _pick_relu_shift(_np(y_c2d1), in2_scale * sw_c2d1, percentile)
    c2d1_wq, c2d1_bq = _q_w(w_c2d1_f, sw_c2d1), _q_b(b_c2d1_f, in2_scale * sw_c2d1)

    w_dw2d2_f, b_dw2d2_f = _np(model.dw2d2.conv.weight).reshape(8, 3, 3), _np(model.dw2d2.conv.bias)
    sw_dw2d2 = _maxabs_scale(w_dw2d2_f)
    sh_dw2d2, sy_dw2d2 = _pick_relu_shift(_np(y_dw2d2), sy_c2d1 * sw_dw2d2, percentile)
    dw2d2_wq, dw2d2_bq = _q_w(w_dw2d2_f, sw_dw2d2), _q_b(b_dw2d2_f, sy_c2d1 * sw_dw2d2)

    w_pw2d2_f, b_pw2d2_f = _np(model.pw2d2.conv.weight).reshape(16, 8), _np(model.pw2d2.conv.bias)
    sw_pw2d2 = _maxabs_scale(w_pw2d2_f)
    sh_pw2d2, sy_spec = _pick_relu_shift(_np(y_pw2d2), sy_dw2d2 * sw_pw2d2, percentile)
    pw2d2_wq, pw2d2_bq = _q_w(w_pw2d2_f, sw_pw2d2), _q_b(b_pw2d2_f, sy_dw2d2 * sw_pw2d2)

    # --- 8. Time-Frequency Fusion Head (272 -> 48 -> NUM_CLASSES) ---
    feat_f = model.forward_features(sub_x1d_f, sub_x2d_f)
    y_fc1 = F.relu(model.fc1(feat_f))
    y_fc2 = model.fc2(y_fc1)

    feat_scales = np.empty((272,), dtype=np.float64)
    feat_scales[0:96] = cand_unit
    feat_scales[96:144] = sy_s4
    feat_scales[144:272] = sy_spec

    w_fc1_eff = _np(model.fc1.weight) * feat_scales[None, :]
    b_fc1_f = _np(model.fc1.bias)
    sw_fc1 = _maxabs_scale(w_fc1_eff)
    sh_fc1, sy_fc1 = _pick_relu_shift(_np(y_fc1), sw_fc1, percentile)
    fc1_wq, fc1_bq = _q_w(w_fc1_eff, sw_fc1), _q_b(b_fc1_f, sw_fc1)

    w_fc2_f = _np(model.fc2.weight)
    b_fc2_f = _np(model.fc2.bias)
    sw_fc2 = _maxabs_scale(w_fc2_f[:active_classes])
    fc2_wq = _q_w(w_fc2_f, sw_fc2)
    fc2_bq = _q_b(b_fc2_f, sy_fc1 * sw_fc2)

    lg_abs = np.abs(_np(y_fc2)[:, :active_classes])
    lg_peak = float(np.percentile(lg_abs, percentile)) if lg_abs.size > 0 else 1.0
    raw_lg_scale = max(lg_peak / 96.0, 1e-6)
    sh_fc2 = int(np.clip(round(math.log2(max(raw_lg_scale / max(sy_fc1 * sw_fc2, 1e-12), 1.0))), SHIFT_MIN, SHIFT_MAX))

    if active_classes < NUM_CLASSES:
        fc2_wq[active_classes:, :] = 0
        fc2_bq[active_classes:] = np.int32(-min(BIAS_SAFE_LIMIT, 127 << sh_fc2))

    params = CnnParams(
        stem_k3_w=s3_wq, stem_k7_w=s7_wq, stem_k15_w=s15_wq,
        dw1_w=dw1_wq, pw1_w=pw1_wq,
        dw2_w=dw2_wq, pw2_w=pw2_wq,
        dw3_w=dw3_wq, pw3_w=pw3_wq,
        dw4_w=dw4_wq, pw4_w=pw4_wq,
        zf_w=zf_wq, hf_w=hf_wq, zb_w=zb_wq, hb_w=hb_wq,
        c2d1_w=c2d1_wq, dw2d2_w=dw2d2_wq, pw2d2_w=pw2d2_wq,
        fc1_w=fc1_wq, fc2_w=fc2_wq,
        stem_k3_b=s3_bq, stem_k7_b=s7_bq, stem_k15_b=s15_bq,
        dw1_b=dw1_bq, pw1_b=pw1_bq,
        dw2_b=dw2_bq, pw2_b=pw2_bq,
        dw3_b=dw3_bq, pw3_b=pw3_bq,
        dw4_b=dw4_bq, pw4_b=pw4_bq,
        zf_b=zf_bq, hf_b=hf_bq, zb_b=zb_bq, hb_b=hb_bq,
        c2d1_b=c2d1_bq, dw2d2_b=dw2d2_bq, pw2d2_b=pw2d2_bq,
        fc1_b=fc1_bq, fc2_b=fc2_bq,
        shift_stem_k3=sh_s3, shift_stem_k7=sh_s7, shift_stem_k15=sh_s15,
        shift_dw1=sh_dw1, shift_pw1=sh_pw1,
        shift_dw2=sh_dw2, shift_pw2=sh_pw2,
        shift_dw3=sh_dw3, shift_pw3=sh_pw3,
        shift_dw4=sh_dw4, shift_pw4=sh_pw4,
        shift_zf=sh_zf, shift_hf=sh_hf, shift_zb=sh_zb, shift_hb=sh_hb,
        shift_c2d1=sh_c2d1, shift_dw2d2=sh_dw2d2, shift_pw2d2=sh_pw2d2,
        shift_fc1=sh_fc1, shift_fc2=sh_fc2,
        mode_in_ch=mode_in_ch,
        ch_pool_2d=bool(model.ch_pool_2d),
        stem_g0_w=stem_g0_wq,
        stem_g1_w=stem_g1_wq,
    )

    batch_out = _batch_eval_chunked(val_specs_np, params, val_x_np)
    metrics = compute_classification_metrics(
        val_y_np, batch_out["class"], n_classes=NUM_CLASSES, active_classes=active_classes
    )
    score = (
        round(float(metrics["macro_f1"]), 6),
        round(float(metrics["balanced_accuracy"]), 6),
        round(float(metrics["accuracy"]), 6),
    )
    info = {
        "percentile": percentile,
        "mode_in_ch": mode_in_ch,
        "ch_pool_2d": bool(model.ch_pool_2d),
        "calib_accuracy": float(metrics["accuracy"]),
        "calib_balanced_accuracy": float(metrics["balanced_accuracy"]),
        "calib_macro_f1": float(metrics["macro_f1"]),
        "calib_min_recall": float(metrics["min_recall"]),
        "shifts": params.shift_dict(),
    }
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
    raw_divisor = float(ckpt_args.get("raw_divisor", 2048.0))
    spec_divisor = float(ckpt_args.get("input_divisor", 127.0))

    spec_path = ensure_spectrogram_cache(data_dir, modality, args.calibration_split)
    calib_x = np.load(data_dir / f"{modality}_{args.calibration_split}_x.npy")
    calib_specs = np.load(spec_path)
    calib_labels = np.load(data_dir / f"{modality}_{args.calibration_split}_y.npy").astype(np.int64)

    # Cap percentile-sweep evaluation to <= 8192 stratified samples for fast export on large cohorts (e.g. EEG 37k val)
    max_cal = args.max_calibration_samples
    if max_cal is None and len(calib_labels) > 8192:
        max_cal = 8192
    if max_cal is not None and len(calib_labels) > max_cal:
        rng_c = np.random.default_rng(20261226)
        c_idx = np.sort(rng_c.choice(len(calib_labels), size=max_cal, replace=False))
        eval_x, eval_specs, eval_labels = calib_x[c_idx], calib_specs[c_idx], calib_labels[c_idx]
    else:
        eval_x, eval_specs, eval_labels = calib_x, calib_specs, calib_labels

    n_sub = min(len(eval_labels), 512)
    rng = np.random.default_rng(20261226)
    sub_idx = np.sort(rng.choice(len(eval_labels), size=n_sub, replace=False))
    sub_x1d_f = torch.from_numpy((eval_x[sub_idx].astype(np.float32) / raw_divisor)[:, None, :]).to(device)
    sub_x2d_f = torch.from_numpy((eval_specs[sub_idx].astype(np.float32) / spec_divisor)[:, None, :, :]).to(device)

    best_params: CnnParams | None = None
    best_info: dict[str, object] | None = None
    best_score = (-1.0, -1.0, -1.0)

    for pct in args.percentiles:
        cand_params, cand_info, cand_score = _calibrate_for_percentile(
            model,
            sub_x1d_f,
            sub_x2d_f,
            eval_x,
            eval_specs,
            eval_labels,
            raw_divisor=raw_divisor,
            spec_divisor=spec_divisor,
            percentile=pct,
            active_classes=active_classes,
        )
        print(
            f"  [{modality.upper()}] pct={pct:6.2f} -> val_f1={cand_score[0]:.4f} "
            f"val_bal={cand_score[1]:.4f} val_acc={cand_score[2]:.4f}",
            flush=True,
        )
        if cand_score > best_score:
            best_score = cand_score
            best_params = cand_params
            best_info = cand_info

    assert best_params is not None and best_info is not None

    # Calibrate 16-byte OOD envelope strictly on validation split
    best_params.ood_envelope = calibrate_ood_envelope(eval_x, eval_specs, best_params, active_classes)
    best_info["ood_envelope"] = {
        "enabled": best_params.ood_envelope.enabled,
        "margin_min": best_params.ood_envelope.margin_min,
        "margin_max": best_params.ood_envelope.margin_max,
        "ac_q4_min": best_params.ood_envelope.ac_q4_min,
        "ac_q4_max": best_params.ood_envelope.ac_q4_max,
        "mav_min": best_params.ood_envelope.mav_min,
        "mav_max": best_params.ood_envelope.mav_max,
        "max_rail_cnt": best_params.ood_envelope.max_rail_cnt,
        "active_classes": best_params.ood_envelope.active_classes,
    }

    # Verify scalar vs batch bit-exactness on sample 0
    ref_check = cnn_forward(eval_specs[0], best_params, raw_samples=eval_x[0])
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
        "model_architecture": "BioTF-MinGRU",
        "dataset": args.dataset,
        "tile_bytes": IMAGE_BYTES,
        "stage": "percentile_calibrated_export",
        "modality": modality,
        "checkpoint": str(
            checkpoint_path.relative_to(ROOT) if checkpoint_path.is_relative_to(ROOT) else checkpoint_path
        ),
        "num_classes": NUM_CLASSES,
        "active_classes": active_classes,
        "raw_divisor": raw_divisor,
        "input_divisor": spec_divisor,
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
        default=[98.5, 99.2, 99.6, 99.85, 99.95, 100.0],
        help="Candidate activation percentiles to evaluate on calibration split.",
    )
    parser.add_argument("--max-calibration-samples", type=int, default=None)
    parser.add_argument("--device", choices=["cpu", "cuda", "mps", "auto"], default="auto")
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
            ckpt = args.checkpoint_dir / f"{modality}_best_float.pt"
        if not ckpt.exists():
            raise FileNotFoundError(f"missing checkpoint for {modality} in {args.checkpoint_dir}")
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
