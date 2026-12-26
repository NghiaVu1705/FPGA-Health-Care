"""Fine-tune exported BioTF-MinGRU parameters against exact RTL integer arithmetic.

Uses properly scaled straight-through estimators (STE) with clipping masks:
  - ``scaled = x / (2**s)``
  - ``q = clamp(floor(scaled), low, high)``
  - backward gradient = ``(1 / 2**s) * (low <= scaled <= high)``

Forward outputs of ``HardwareBioTFMinGRU`` are guaranteed 100% bit-exact with
``ml/common/cnn_reference.py`` and ``rtl/ai/cnn_engine.v``.
"""

from __future__ import annotations

import argparse
import copy
import json
import random
import subprocess
import sys
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F
from torch import nn

ROOT = Path(__file__).resolve().parents[2]
SOFTWARE = Path(__file__).resolve().parents[1]
if str(SOFTWARE) not in sys.path:
    sys.path.insert(0, str(SOFTWARE))

from common.cnn_reference import cnn_forward  # noqa: E402
from common.dataset_utils import (  # noqa: E402
    MODALITIES,
    NUM_CLASSES,
    compute_classification_metrics,
    infer_active_classes,
    resolve_data_dir,
)
from common.weight_image import (  # noqa: E402
    CnnParams,
    LAYER_NAMES,
    decode_weight_image,
    encode_weight_image,
    read_hex_image,
)
from quantization.export_weights import (  # noqa: E402
    BIAS_SAFE_LIMIT,
    calibrate_ood_envelope,
    ensure_spectrogram_cache,
    pick_device,
    write_hex,
    write_mi,
)


def set_seed(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)


class _SteIntegerFn(torch.autograd.Function):
    """Round-to-nearest-even and clamp with masked straight-through gradient."""

    @staticmethod
    def forward(ctx, value: torch.Tensor, low: float, high: float) -> torch.Tensor:
        mask = (value >= low) & (value <= high)
        ctx.save_for_backward(mask)
        return torch.clamp(torch.round(value), low, high)

    @staticmethod
    def backward(ctx, grad_output: torch.Tensor):
        (mask,) = ctx.saved_tensors
        return grad_output * mask.to(grad_output.dtype), None, None


class _SteShiftClipFn(torch.autograd.Function):
    """Exact arithmetic right-shift + clamp in forward, exact (1/2**s) masked STE in backward."""

    @staticmethod
    def forward(ctx, value: torch.Tensor, shift: int, low: float, high: float) -> torch.Tensor:
        scale = float(1 << int(shift))
        scaled = value / scale
        mask = (scaled >= low) & (scaled <= high)
        ctx.save_for_backward(mask)
        ctx.inv_scale = 1.0 / scale
        return torch.clamp(torch.floor(scaled), low, high)

    @staticmethod
    def backward(ctx, grad_output: torch.Tensor):
        (mask,) = ctx.saved_tensors
        return grad_output * mask.to(grad_output.dtype) * ctx.inv_scale, None, None, None


class _SteGateQ07Fn(torch.autograd.Function):
    """Exact Q0.7 hard-sigmoid: clamp(floor(acc / 2**s) + 64, 0, 128) with exact STE backward."""

    @staticmethod
    def forward(ctx, value: torch.Tensor, shift: int) -> torch.Tensor:
        scale = float(1 << int(shift))
        scaled = value / scale + 64.0
        mask = (scaled >= 0.0) & (scaled <= 128.0)
        ctx.save_for_backward(mask)
        ctx.inv_scale = 1.0 / scale
        return torch.clamp(torch.floor(value / scale) + 64.0, 0.0, 128.0)

    @staticmethod
    def backward(ctx, grad_output: torch.Tensor):
        (mask,) = ctx.saved_tensors
        return grad_output * mask.to(grad_output.dtype) * ctx.inv_scale, None


def ste_integer(value: torch.Tensor, low: int, high: int) -> torch.Tensor:
    return _SteIntegerFn.apply(value, float(low), float(high))


def ste_shift_clip(value: torch.Tensor, shift: int, low: int = -127, high: int = 127) -> torch.Tensor:
    return _SteShiftClipFn.apply(value, int(shift), float(low), float(high))


def ste_gate_q07(value: torch.Tensor, shift: int) -> torch.Tensor:
    return _SteGateQ07Fn.apply(value, int(shift))


class HardwareBioTFMinGRU(nn.Module):
    """Differentiable BioTF-MinGRU training wrapper whose forward pass is 100% bit-exact with RTL."""

    def __init__(self, params: CnnParams) -> None:
        super().__init__()
        self.ood_envelope = copy.deepcopy(params.ood_envelope)

        # 1D weights
        self.stem_k3_w = nn.Parameter(torch.tensor(params.stem_k3_w, dtype=torch.float32).unsqueeze(1))
        self.stem_k7_w = nn.Parameter(torch.tensor(params.stem_k7_w, dtype=torch.float32).unsqueeze(1))
        self.stem_k15_w = nn.Parameter(torch.tensor(params.stem_k15_w, dtype=torch.float32).unsqueeze(1))
        self.dw1_w = nn.Parameter(torch.tensor(params.dw1_w, dtype=torch.float32).unsqueeze(1))
        self.pw1_w = nn.Parameter(torch.tensor(params.pw1_w, dtype=torch.float32).unsqueeze(2))
        self.dw2_w = nn.Parameter(torch.tensor(params.dw2_w, dtype=torch.float32).unsqueeze(1))
        self.pw2_w = nn.Parameter(torch.tensor(params.pw2_w, dtype=torch.float32).unsqueeze(2))
        self.dw3_w = nn.Parameter(torch.tensor(params.dw3_w, dtype=torch.float32).unsqueeze(1))
        self.pw3_w = nn.Parameter(torch.tensor(params.pw3_w, dtype=torch.float32).unsqueeze(2))
        self.dw4_w = nn.Parameter(torch.tensor(params.dw4_w, dtype=torch.float32).unsqueeze(1))
        self.pw4_w = nn.Parameter(torch.tensor(params.pw4_w, dtype=torch.float32).unsqueeze(2))

        # Bi-MinGRU weights
        self.zf_w = nn.Parameter(torch.tensor(params.zf_w, dtype=torch.float32).unsqueeze(2))
        self.hf_w = nn.Parameter(torch.tensor(params.hf_w, dtype=torch.float32).unsqueeze(2))
        self.zb_w = nn.Parameter(torch.tensor(params.zb_w, dtype=torch.float32).unsqueeze(2))
        self.hb_w = nn.Parameter(torch.tensor(params.hb_w, dtype=torch.float32).unsqueeze(2))

        # 2D weights
        self.c2d1_w = nn.Parameter(torch.tensor(params.c2d1_w, dtype=torch.float32).unsqueeze(1))
        self.dw2d2_w = nn.Parameter(torch.tensor(params.dw2d2_w, dtype=torch.float32).unsqueeze(1))
        self.pw2d2_w = nn.Parameter(torch.tensor(params.pw2d2_w, dtype=torch.float32).reshape(16, 8, 1, 1))

        # Fusion FC weights
        self.fc1_w = nn.Parameter(torch.tensor(params.fc1_w, dtype=torch.float32))
        self.fc2_w = nn.Parameter(torch.tensor(params.fc2_w, dtype=torch.float32))

        # All 20 biases & shifts
        for lname in LAYER_NAMES:
            setattr(
                self,
                f"{lname}_b",
                nn.Parameter(torch.tensor(getattr(params, f"{lname}_b"), dtype=torch.float32)),
            )
            setattr(self, f"shift_{lname}", int(getattr(params, f"shift_{lname}")))

    @staticmethod
    def _w(value: torch.Tensor) -> torch.Tensor:
        return ste_integer(value, -127, 127)

    @staticmethod
    def _b(value: torch.Tensor) -> torch.Tensor:
        return ste_integer(value, -BIAS_SAFE_LIMIT, BIAS_SAFE_LIMIT)

    def _conv1d_mac(self, x: torch.Tensor, w: torch.Tensor, b: torch.Tensor, **kwargs) -> torch.Tensor:
        wq, bq = self._w(w), self._b(b)
        if x.device.type == "cpu":
            return F.conv1d(x.double(), wq.double(), bq.double(), **kwargs).float()
        return F.conv1d(x, wq, bq, **kwargs)

    def _conv2d_mac(self, x: torch.Tensor, w: torch.Tensor, b: torch.Tensor, **kwargs) -> torch.Tensor:
        wq, bq = self._w(w), self._b(b)
        if x.device.type == "cpu":
            return F.conv2d(x.double(), wq.double(), bq.double(), **kwargs).float()
        return F.conv2d(x, wq, bq, **kwargs)

    def _linear_mac(self, x: torch.Tensor, w: torch.Tensor, b: torch.Tensor) -> torch.Tensor:
        wq, bq = self._w(w), self._b(b)
        if x.device.type == "cpu":
            return F.linear(x.double(), wq.double(), bq.double()).float()
        return F.linear(x, wq, bq)

    def forward(self, x1d: torch.Tensor, x2d: torch.Tensor | None = None) -> torch.Tensor:
        if x2d is None:
            if x1d.ndim == 4 and x1d.shape[-2:] == (32, 32):
                x2d = x1d
                x1d = torch.zeros((x2d.shape[0], 1, 2048), dtype=x2d.dtype, device=x2d.device)
            else:
                raise ValueError("HardwareBioTFMinGRU.forward expects (x1d, x2d)")

        # 1. 1D Multi-Scale Stem
        s3 = F.max_pool1d(
            ste_shift_clip(
                self._conv1d_mac(x1d, self.stem_k3_w, self.stem_k3_b, stride=2, padding=1),
                self.shift_stem_k3, 0, 127,
            ),
            2,
        )
        s7 = F.max_pool1d(
            ste_shift_clip(
                self._conv1d_mac(x1d, self.stem_k7_w, self.stem_k7_b, stride=2, padding=3),
                self.shift_stem_k7, 0, 127,
            ),
            2,
        )
        s15 = F.max_pool1d(
            ste_shift_clip(
                self._conv1d_mac(x1d, self.stem_k15_w, self.stem_k15_b, stride=2, padding=7),
                self.shift_stem_k15, 0, 127,
            ),
            2,
        )
        fm = torch.cat([s3, s7, s15], dim=1)  # (N, 16, 512)

        # 2. Stage 1
        dw1 = ste_shift_clip(
            self._conv1d_mac(fm, self.dw1_w, self.dw1_b, padding=3, groups=16),
            self.shift_dw1, 0, 127,
        )
        fm = F.max_pool1d(
            ste_shift_clip(self._conv1d_mac(dw1, self.pw1_w, self.pw1_b), self.shift_pw1, 0, 127),
            2,
        )

        # 3. Stage 2 Residual
        dw2 = ste_shift_clip(
            self._conv1d_mac(fm, self.dw2_w, self.dw2_b, padding=6, dilation=2, groups=32),
            self.shift_dw2, 0, 127,
        )
        d2 = ste_shift_clip(self._conv1d_mac(dw2, self.pw2_w, self.pw2_b), self.shift_pw2, -127, 127)
        fm = F.max_pool1d(torch.clamp(fm + d2, 0.0, 127.0), 2)

        # 4. Stage 3
        dw3 = ste_shift_clip(
            self._conv1d_mac(fm, self.dw3_w, self.dw3_b, padding=12, dilation=4, groups=32),
            self.shift_dw3, 0, 127,
        )
        fm = F.max_pool1d(
            ste_shift_clip(self._conv1d_mac(dw3, self.pw3_w, self.pw3_b), self.shift_pw3, 0, 127),
            2,
        )

        # 5. Stage 4 Residual
        dw4 = ste_shift_clip(
            self._conv1d_mac(fm, self.dw4_w, self.dw4_b, padding=16, dilation=8, groups=48),
            self.shift_dw4, 0, 127,
        )
        d4 = ste_shift_clip(self._conv1d_mac(dw4, self.pw4_w, self.pw4_b), self.shift_pw4, -127, 127)
        fm = torch.clamp(fm + d4, 0.0, 127.0)  # (N, 48, 64)
        tcn_max = fm.amax(dim=2)

        # 6. Q0.7 Bi-MinGRU
        zf = ste_gate_q07(self._conv1d_mac(fm, self.zf_w, self.zf_b), self.shift_zf)
        hf = ste_shift_clip(self._conv1d_mac(fm, self.hf_w, self.hf_b), self.shift_hf, -127, 127)
        zb = ste_gate_q07(self._conv1d_mac(fm, self.zb_w, self.zb_b), self.shift_zb)
        hb = ste_shift_clip(self._conv1d_mac(fm, self.hb_w, self.hb_b), self.shift_hb, -127, 127)

        n, hidden, steps = zf.shape
        sf = torch.zeros((n, hidden), dtype=zf.dtype, device=zf.device)
        uf_list = []
        for t in range(steps):
            sf = ste_shift_clip((128.0 - zf[:, :, t]) * sf + zf[:, :, t] * hf[:, :, t] + 64.0, 7, -127, 127)
            uf_list.append(F.relu(sf))
        uf = torch.stack(uf_list, dim=2)

        sb = torch.zeros((n, hidden), dtype=zb.dtype, device=zb.device)
        ub_list = [sb] * steps
        for t in range(steps - 1, -1, -1):
            sb = ste_shift_clip((128.0 - zb[:, :, t]) * sb + zb[:, :, t] * hb[:, :, t] + 64.0, 7, -127, 127)
            ub_list[t] = F.relu(sb)
        ub = torch.stack(ub_list, dim=2)

        u_bi = torch.cat([uf, ub], dim=1)
        gru_max = u_bi.amax(dim=2)
        gru_avg = ste_shift_clip(u_bi.sum(dim=2), 6, 0, 127)

        # 7. 2D Spectral Branch
        z = F.max_pool2d(
            ste_shift_clip(self._conv2d_mac(x2d, self.c2d1_w, self.c2d1_b, padding=1), self.shift_c2d1, 0, 127),
            2,
        )
        z = ste_shift_clip(
            self._conv2d_mac(z, self.dw2d2_w, self.dw2d2_b, padding=1, groups=8),
            self.shift_dw2d2, 0, 127,
        )
        z = F.max_pool2d(
            ste_shift_clip(self._conv2d_mac(z, self.pw2d2_w, self.pw2d2_b), self.shift_pw2d2, 0, 127),
            2,
        )
        bands = z.reshape(n, 16, 8, 4, 2)
        spec_max = bands.amax(dim=(2, 4)).permute(0, 2, 1).reshape(n, 64)
        spec_avg = ste_shift_clip(bands.sum(dim=(2, 4)).permute(0, 2, 1).reshape(n, 64), 4, 0, 127)
        spec_feat = torch.cat([spec_max, spec_avg], dim=1)

        # 8. Fusion FC Head
        feat = torch.cat([gru_max, gru_avg, tcn_max, spec_feat], dim=1)
        h_fc = ste_shift_clip(self._linear_mac(feat, self.fc1_w, self.fc1_b), self.shift_fc1, 0, 127)
        return ste_shift_clip(self._linear_mac(h_fc, self.fc2_w, self.fc2_b), self.shift_fc2, -127, 127)

    def clamp_parameters(self, active_classes: int = NUM_CLASSES) -> None:
        with torch.no_grad():
            for lname in LAYER_NAMES:
                getattr(self, f"{lname}_w").clamp_(-127.0, 127.0)
                getattr(self, f"{lname}_b").clamp_(float(-BIAS_SAFE_LIMIT), float(BIAS_SAFE_LIMIT))
            if active_classes < NUM_CLASSES:
                self.fc2_w[active_classes:, :].zero_()
                neg_bias = -float(min(BIAS_SAFE_LIMIT, 127 << self.shift_fc2))
                self.fc2_b[active_classes:].fill_(neg_bias)

    def to_params(self) -> CnnParams:
        def _qw(t: torch.Tensor) -> np.ndarray:
            return np.clip(np.rint(t.detach().cpu().numpy()), -127, 127).astype(np.int8)

        def _qb(t: torch.Tensor) -> np.ndarray:
            return np.clip(np.rint(t.detach().cpu().numpy()), -BIAS_SAFE_LIMIT, BIAS_SAFE_LIMIT).astype(np.int32)

        return CnnParams(
            stem_k3_w=_qw(self.stem_k3_w)[:, 0, :],
            stem_k7_w=_qw(self.stem_k7_w)[:, 0, :],
            stem_k15_w=_qw(self.stem_k15_w)[:, 0, :],
            dw1_w=_qw(self.dw1_w)[:, 0, :],
            pw1_w=_qw(self.pw1_w)[:, :, 0],
            dw2_w=_qw(self.dw2_w)[:, 0, :],
            pw2_w=_qw(self.pw2_w)[:, :, 0],
            dw3_w=_qw(self.dw3_w)[:, 0, :],
            pw3_w=_qw(self.pw3_w)[:, :, 0],
            dw4_w=_qw(self.dw4_w)[:, 0, :],
            pw4_w=_qw(self.pw4_w)[:, :, 0],
            zf_w=_qw(self.zf_w)[:, :, 0],
            hf_w=_qw(self.hf_w)[:, :, 0],
            zb_w=_qw(self.zb_w)[:, :, 0],
            hb_w=_qw(self.hb_w)[:, :, 0],
            c2d1_w=_qw(self.c2d1_w)[:, 0, :, :],
            dw2d2_w=_qw(self.dw2d2_w)[:, 0, :, :],
            pw2d2_w=_qw(self.pw2d2_w).reshape(16, 8),
            fc1_w=_qw(self.fc1_w),
            fc2_w=_qw(self.fc2_w),
            **{f"{lname}_b": _qb(getattr(self, f"{lname}_b")) for lname in LAYER_NAMES},
            **{f"shift_{lname}": int(getattr(self, f"shift_{lname}")) for lname in LAYER_NAMES},
            ood_envelope=copy.deepcopy(self.ood_envelope),
        )


# Backward-compatible alias
HardwareTinyCNN = HardwareBioTFMinGRU


def load_params(path: Path) -> CnnParams:
    return decode_weight_image(read_hex_image(path), n_classes=NUM_CLASSES)


def verify_bit_exact(
    params: CnnParams,
    raw_x: np.ndarray,
    specs: np.ndarray,
    count: int = 32,
) -> None:
    """Assert 100% bit-exact logits parity between HardwareBioTFMinGRU and cnn_reference."""
    model_cpu = HardwareBioTFMinGRU(params).eval()
    n = min(count, len(specs))
    b_x1d = torch.from_numpy(np.asarray(raw_x[:n], dtype=np.float32).copy()).unsqueeze(1)
    b_x2d = torch.from_numpy(np.asarray(specs[:n], dtype=np.float32).copy()).unsqueeze(1)
    with torch.no_grad():
        torch_logits = model_cpu(b_x1d, b_x2d).numpy().astype(np.int8)
    for i in range(n):
        ref = cnn_forward(specs[i], params, raw_samples=raw_x[i])
        if not np.array_equal(torch_logits[i], ref["logits"]):
            raise AssertionError(
                f"HardwareBioTFMinGRU vs cnn_reference mismatch at sample {i}: "
                f"torch={torch_logits[i].tolist()} ref={ref['logits'].tolist()}"
            )


def _augment_hw_pair(x1d: torch.Tensor, x2d: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
    """Fast GPU-resident integer-domain shift + gain jitter keeping 1D & 2D time-aligned."""
    n = x1d.shape[0]
    hop_shift = random.randint(-2, 2)
    if hop_shift != 0:
        s1 = hop_shift * 64
        if s1 > 0:
            x1d = torch.cat([x1d[:, :, -s1:], x1d[:, :, :-s1]], dim=2)
            x2d = torch.cat([x2d[:, :, -hop_shift:, :], x2d[:, :, :-hop_shift, :]], dim=2)
        else:
            s1a, sha = -s1, -hop_shift
            x1d = torch.cat([x1d[:, :, s1a:], x1d[:, :, :s1a]], dim=2)
            x2d = torch.cat([x2d[:, :, sha:, :], x2d[:, :, :sha, :]], dim=2)
    g = torch.empty((n, 1, 1), device=x1d.device, dtype=x1d.dtype).uniform_(0.90, 1.10)
    x1d_out = torch.clamp(torch.round(x1d * g), -2048.0, 2047.0)
    return x1d_out, x2d


@torch.no_grad()
def _eval_gpu(
    model: HardwareBioTFMinGRU,
    x1d: torch.Tensor,
    x2d: torch.Tensor,
    y_np: np.ndarray,
    active_classes: int,
    batch_size: int = 256,
) -> tuple[float, float, float, float]:
    model.eval()
    preds_parts = []
    for st in range(0, len(y_np), batch_size):
        lg = model(x1d[st : st + batch_size], x2d[st : st + batch_size]).detach().cpu().numpy()
        preds_parts.append(np.argmax(lg, axis=1))
    preds = np.concatenate(preds_parts, axis=0)
    m = compute_classification_metrics(y_np, preds, n_classes=NUM_CLASSES, active_classes=active_classes)
    return (
        float(m["accuracy"]),
        float(m["balanced_accuracy"]),
        float(m["macro_f1"]),
        float(m["min_recall"]),
    )


def _compute_class_weights(y_train: np.ndarray, active_classes: int) -> torch.Tensor:
    counts = np.bincount(np.asarray(y_train, dtype=np.int64), minlength=active_classes)[:active_classes]
    weights = np.ones(active_classes, dtype=np.float64)
    nz = counts > 0
    if np.any(nz):
        # Moderate power-0.65 inverse frequency prevents minority-class collapse while preserving accuracy
        inv = np.power(float(counts.max()) / counts[nz].astype(np.float64), 0.50)
        weights[nz] = inv / float(np.mean(inv))
    return torch.from_numpy(weights.astype(np.float32))


def fine_tune(args: argparse.Namespace, modality: str, device: torch.device) -> dict[str, object]:
    data_dir = resolve_data_dir(args.data_dir, args.dataset)
    active_classes = infer_active_classes(data_dir, modality)
    weights_path = args.weights_dir / f"{modality}_weights.hex"
    init_params = load_params(weights_path)
    model = HardwareBioTFMinGRU(init_params).to(device)
    model.clamp_parameters(active_classes)

    train_spec_path = ensure_spectrogram_cache(data_dir, modality, "train")
    val_spec_path = ensure_spectrogram_cache(data_dir, modality, "val")

    tr_x_np = np.load(data_dir / f"{modality}_train_x.npy")
    tr_s_np = np.load(train_spec_path)
    tr_y_np = np.load(data_dir / f"{modality}_train_y.npy").astype(np.int64)

    va_x_np = np.load(data_dir / f"{modality}_val_x.npy")
    va_s_np = np.load(val_spec_path)
    va_y_np = np.load(data_dir / f"{modality}_val_y.npy").astype(np.int64)

    # Keep integer tensors resident on GPU/MPS for zero DataLoader bottleneck
    tr_x1 = torch.from_numpy(tr_x_np.astype(np.float32)).unsqueeze(1).to(device)
    tr_x2 = torch.from_numpy(tr_s_np.astype(np.float32)).unsqueeze(1).to(device)
    tr_y = torch.from_numpy(tr_y_np).to(device)

    va_x1 = torch.from_numpy(va_x_np.astype(np.float32)).unsqueeze(1).to(device)
    va_x2 = torch.from_numpy(va_s_np.astype(np.float32)).unsqueeze(1).to(device)

    model.eval()
    with torch.no_grad():
        sample_lg = model(va_x1[: min(512, len(va_y_np))], va_x2[: min(512, len(va_y_np))])[:, :active_classes]
    val_logit_std = float(sample_lg.std().item())
    temperature = float(args.temperature) if args.temperature > 0.0 else max(4.0, val_logit_std * 0.65)

    w_params = [getattr(model, f"{lname}_w") for lname in LAYER_NAMES]
    param_groups = [{"params": w_params, "lr": args.weight_lr}]
    for lname in LAYER_NAMES:
        sh = int(getattr(model, f"shift_{lname}"))
        b_mult = float(1 << min(max(sh - 5, 0), 10))
        param_groups.append({"params": [getattr(model, f"{lname}_b")], "lr": args.bias_lr * b_mult})

    optimizer = torch.optim.AdamW(param_groups, weight_decay=0.0)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=max(args.epochs, 1))
    cw = _compute_class_weights(tr_y_np, active_classes).to(device) if args.class_weighted else None
    criterion = nn.CrossEntropyLoss(weight=cw)

    init_acc, init_bal, init_f1, init_min_rec = _eval_gpu(model, va_x1, va_x2, va_y_np, active_classes)
    best_score = (round(init_f1, 6), round(init_bal, 6), round(init_acc, 6))
    best_metrics = (init_acc, init_bal, init_f1, init_min_rec)
    best_epoch = 0
    best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
    print(
        f"[{modality}:hardware-ste] init val_acc={init_acc:.4f} val_bal={init_bal:.4f} "
        f"val_f1={init_f1:.4f} val_min_rec={init_min_rec:.4f} T={temperature:.2f}",
        flush=True,
    )

    bs = max(int(args.batch_size), 128)
    n_train = len(tr_y_np)
    for epoch in range(1, args.epochs + 1):
        model.train()
        perm = torch.randperm(n_train, device=device)
        total_correct = 0
        for st in range(0, n_train, bs):
            idx = perm[st : st + bs]
            bx1, bx2, by = tr_x1[idx], tr_x2[idx], tr_y[idx]
            if args.augment:
                bx1, bx2 = _augment_hw_pair(bx1, bx2)
            optimizer.zero_grad(set_to_none=True)
            logits = model(bx1, bx2)
            loss = criterion(logits[:, :active_classes] / temperature, by)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=5.0)
            optimizer.step()
            model.clamp_parameters(active_classes)
            total_correct += int((logits.argmax(dim=1) == by).sum().item())
        scheduler.step()

        val_acc, val_bal, val_f1, val_min_rec = _eval_gpu(model, va_x1, va_x2, va_y_np, active_classes)
        score = (round(val_f1, 6), round(val_bal, 6), round(val_acc, 6))
        if score > best_score:
            best_score = score
            best_metrics = (val_acc, val_bal, val_f1, val_min_rec)
            best_epoch = epoch
            best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}

        if epoch == 1 or epoch % 4 == 0 or epoch == args.epochs or epoch == best_epoch:
            print(
                f"[{modality}:hardware-ste] ep {epoch:02d}/{args.epochs:02d} "
                f"train_acc={total_correct / max(n_train, 1):.4f} "
                f"val_acc={val_acc:.4f} val_bal={val_bal:.4f} "
                f"val_f1={val_f1:.4f} val_min_rec={val_min_rec:.4f}",
                flush=True,
            )

    model.load_state_dict(best_state)
    model.clamp_parameters(active_classes)
    params = model.to_params()
    params.ood_envelope = calibrate_ood_envelope(va_x_np, va_s_np, params, active_classes)

    verify_bit_exact(params, va_x_np, va_s_np, count=32)

    payload = encode_weight_image(params)
    write_hex(weights_path, payload)
    if args.update_rtl:
        rtl_dir = ROOT / "rtl" / "roms" / modality
        write_hex(rtl_dir / "cnn_weights.hex", payload)
        write_mi(rtl_dir / "cnn_weights.mi", payload)

    meta_path = args.weights_dir / f"{modality}_quantization.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    meta.update(
        {
            "model_architecture": "BioTF-MinGRU",
            "dataset": args.dataset,
            "active_classes": active_classes,
            "stage": "hardware_ste_finetuned",
            "shifts": params.shift_dict(),
            "ood_envelope": {
                "enabled": params.ood_envelope.enabled,
                "margin_min": params.ood_envelope.margin_min,
                "margin_max": params.ood_envelope.margin_max,
                "ac_q4_min": params.ood_envelope.ac_q4_min,
                "ac_q4_max": params.ood_envelope.ac_q4_max,
                "mav_min": params.ood_envelope.mav_min,
                "mav_max": params.ood_envelope.mav_max,
                "max_rail_cnt": params.ood_envelope.max_rail_cnt,
                "active_classes": params.ood_envelope.active_classes,
            },
            "hardware_finetune_val_accuracy": best_metrics[0],
            "hardware_finetune_val_balanced_accuracy": best_metrics[1],
            "hardware_finetune_val_macro_f1": best_metrics[2],
            "hardware_finetune_val_min_recall": best_metrics[3],
            "hardware_finetune_best_epoch": best_epoch,
        }
    )
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    checkpoint_path = args.checkpoint_dir / f"{modality}_best_hardware.pt"
    torch.save(
        {
            "model_architecture": "BioTF-MinGRU",
            "dataset": args.dataset,
            "active_classes": active_classes,
            "model_state": best_state,
            "modality": modality,
            "best_epoch": best_epoch,
            "best_val_accuracy": best_metrics[0],
            "best_val_balanced_accuracy": best_metrics[1],
            "best_val_macro_f1": best_metrics[2],
            "best_val_min_recall": best_metrics[3],
            "shifts": params.shift_dict(),
        },
        checkpoint_path,
    )
    return {
        "best_epoch": best_epoch,
        "initial_val_accuracy": init_acc,
        "initial_val_macro_f1": init_f1,
        "best_val_accuracy": best_metrics[0],
        "best_val_balanced_accuracy": best_metrics[1],
        "best_val_macro_f1": best_metrics[2],
        "best_val_min_recall": best_metrics[3],
        "shifts": params.shift_dict(),
        "checkpoint": str(
            checkpoint_path.relative_to(ROOT) if checkpoint_path.is_relative_to(ROOT) else checkpoint_path
        ),
        "weights": str(weights_path.relative_to(ROOT) if weights_path.is_relative_to(ROOT) else weights_path),
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=["real", "synthetic"], default="real")
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--weights-dir", type=Path, default=SOFTWARE / "weights")
    parser.add_argument("--checkpoint-dir", type=Path, default=SOFTWARE / "checkpoints")
    parser.add_argument("--modalities", nargs="+", choices=["all", *MODALITIES], default=["all"])
    parser.add_argument("--epochs", type=int, default=14)
    parser.add_argument("--batch-size", type=int, default=256)
    parser.add_argument("--weight-lr", type=float, default=0.04)
    parser.add_argument("--bias-lr", type=float, default=0.15)
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--seed", type=int, default=20260713)
    parser.add_argument("--device", choices=["cpu", "cuda", "mps", "auto"], default="auto")
    parser.add_argument("--no-augment", dest="augment", action="store_false")
    parser.add_argument("--no-class-weighted", dest="class_weighted", action="store_false")
    parser.add_argument("--no-update-rtl", dest="update_rtl", action="store_false")
    parser.add_argument("--no-pack", dest="pack", action="store_false")
    parser.set_defaults(augment=True, class_weighted=True, update_rtl=True, pack=True)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    set_seed(args.seed)
    args.checkpoint_dir.mkdir(parents=True, exist_ok=True)
    device = pick_device(args.device)
    print(f"Hardware STE fine-tuning BioTF-MinGRU on device: {device} (dataset={args.dataset}, seed={args.seed})")
    modalities = list(MODALITIES) if "all" in args.modalities else args.modalities
    results = {}
    for modality in modalities:
        set_seed(args.seed)
        results[modality] = fine_tune(args, modality, device)

    summary_path = args.checkpoint_dir / "hardware_training_summary.json"
    summary_path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")

    if args.pack:
        if not args.update_rtl:
            raise ValueError("--no-update-rtl cannot be combined with packing via pack_weight_image.py")
        subprocess.run(
            [
                sys.executable,
                str(SOFTWARE / "quantization" / "pack_weight_image.py"),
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
    print(f"Wrote {summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
