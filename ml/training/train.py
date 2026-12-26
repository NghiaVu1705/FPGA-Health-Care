"""Train BioTF-MinGRU models with Cross-Channel KD, NSTDB real noise, EMA, and BN folding.

Supports both upgraded real patient-disjoint PhysioNet clinical cohorts (``--dataset real``)
and synthetic benchmark splits (``--dataset synthetic``):
  - Multi-Channel Teacher -> 1-Channel FPGA Student Knowledge Distillation
    (12-lead -> Lead-II ECG, 4-ch -> C4-M1 EEG, 14-pair -> F7-F15 EMG)
  - Real MIT-BIH NSTDB physiological noise augmentation (bw/ma/em) on ECG
  - Fast GPU-resident slice-shift, gain jitter, and SpecAugment
  - Exponential Moving Average (EMA) weights + exact analytical BN folding check
"""

from __future__ import annotations

import argparse
import copy
from dataclasses import dataclass
import json
import math
import random
import sys
from pathlib import Path

import numpy as np
import torch
from torch import nn
import torch.nn.functional as F

ROOT = Path(__file__).resolve().parents[2]
SOFTWARE = Path(__file__).resolve().parents[1]
if str(SOFTWARE) not in sys.path:
    sys.path.insert(0, str(SOFTWARE))

from common.dataset_utils import (  # noqa: E402
    MODALITIES,
    NUM_CLASSES,
    compute_classification_metrics,
    file_sha256,
    infer_active_classes,
    resolve_data_dir,
    verify_patient_disjoint,
)
from common.model import BioTFMinGRU, MultiChannelTeacherNet  # noqa: E402
from preprocess import stft_transform  # noqa: E402

# Modality-specific Cross-Channel KD hyperparameters (validated on upgraded cohorts)
KD_CONFIG: dict[str, dict[str, float]] = {
    "ecg": {"alpha": 0.50, "temperature": 3.0, "beta_feat": 0.10},
    "eeg": {"alpha": 0.35, "temperature": 3.0, "beta_feat": 0.08},
    "emg": {"alpha": 0.18, "temperature": 5.0, "beta_feat": 0.12},
}


@dataclass
class EpochMetrics:
    loss: float
    accuracy: float
    balanced_accuracy: float
    macro_f1: float
    min_recall: float


def set_seed(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)


def pick_device(name: str) -> torch.device:
    if name == "auto":
        if torch.cuda.is_available():
            return torch.device("cuda")
        if getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
            return torch.device("mps")
        return torch.device("cpu")
    return torch.device(name)


def resolve_modalities(value: list[str]) -> list[str]:
    if "all" in value:
        return list(MODALITIES)
    return value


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

    expected_fingerprint = stft_transform.cache_fingerprint()
    source_sha = file_sha256(x_path)
    if spec_path.exists() and meta_path.exists() and not refresh:
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            meta = {}
        if meta.get("stft_fingerprint") == expected_fingerprint and meta.get("source_sha256") == source_sha:
            return spec_path

    raw = np.load(x_path)
    hamming, twiddle = stft_transform.load_roms()
    print(f"[{modality}:{split}] caching {len(raw)} bit-exact stft64-aclog spectrograms -> {spec_path}", flush=True)
    specs = stft_transform.spectrogram_batch(raw, hamming, twiddle)
    np.save(spec_path, specs)
    meta_path.write_text(
        json.dumps(
            {
                "stft_version": stft_transform.IMPLEMENTATION_VERSION,
                "stft_fingerprint": expected_fingerprint,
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


def compute_class_weights(y_train: np.ndarray, active_classes: int, power: float = 0.50) -> torch.Tensor:
    """Tempered inverse-frequency class weights normalized to mean 1.0 over active classes."""
    counts = np.bincount(np.asarray(y_train, dtype=np.int64), minlength=active_classes)[:active_classes]
    weights = np.ones(active_classes, dtype=np.float64)
    nz = counts > 0
    if np.any(nz):
        inv = np.power(float(counts.max()) / counts[nz].astype(np.float64), power)
        weights[nz] = inv / float(np.mean(inv))
    return torch.from_numpy(weights.astype(np.float32))


def _load_nstdb_pool(data_dir: Path, device: torch.device, raw_divisor: float) -> torch.Tensor | None:
    """Load real MIT-BIH NSTDB (bw, ma, em) 2048-sample segments scaled to Lead-II ADC units."""
    segs = []
    gain_counts_per_mv = 500.0
    for ch in ("bw", "ma", "em"):
        p = data_dir / f"nstdb_noise_{ch}.npy"
        if not p.exists():
            return None
        arr = np.load(p)  # (2, ~902k) in mV @ 500 Hz
        for c_i in range(arr.shape[0]):
            sig = arr[c_i]
            n_win = len(sig) // 2048
            wins = sig[: n_win * 2048].reshape(n_win, 2048).astype(np.float32)
            wins = wins - wins.mean(axis=1, keepdims=True)
            # Normalize unit-RMS per segment so exact target SNR can be mixed on GPU
            rms = np.sqrt(np.mean(wins * wins, axis=1, keepdims=True)) + 1e-6
            segs.append((wins / rms) * (gain_counts_per_mv / float(raw_divisor)))
    if not segs:
        return None
    pool = np.concatenate(segs, axis=0)  # (~2640, 2048)
    return torch.from_numpy(pool[:, None, :]).to(device)


def augment_dual_batch(
    x1d: torch.Tensor,
    x2d: torch.Tensor,
    *,
    nstdb_pool: torch.Tensor | None = None,
) -> tuple[torch.Tensor, torch.Tensor]:
    """Fast zero-sync GPU slice-shift + gain jitter + SpecAugment + real NSTDB noise."""
    n = x1d.shape[0]
    out1 = x1d.clone()
    out2 = x2d.clone()

    # Synchronized 1D/2D integer-hop shift (1 hop = 64 raw samples) + sub-hop 1D jitter
    hop_shift = random.randint(-2, 2)
    sub_shift = random.randint(-24, 24)
    s1 = hop_shift * 64 + sub_shift
    if s1 > 0:
        out1 = torch.cat([out1[:, :, -s1:], out1[:, :, :-s1]], dim=2)
    elif s1 < 0:
        s1a = -s1
        out1 = torch.cat([out1[:, :, s1a:], out1[:, :, :s1a]], dim=2)

    if hop_shift > 0:
        out2 = torch.cat([out2[:, :, -hop_shift:, :], out2[:, :, :-hop_shift, :]], dim=2)
    elif hop_shift < 0:
        sha = -hop_shift
        out2 = torch.cat([out2[:, :, sha:, :], out2[:, :, :sha, :]], dim=2)

    # Physical amplitude gain jitter
    g = torch.empty((n, 1, 1), device=out1.device, dtype=out1.dtype).uniform_(0.85, 1.18)
    out1 = out1 * g

    # Real MIT-BIH NSTDB physiological artifact injection on ECG (35% of batch, SNR 8..22 dB)
    if nstdb_pool is not None and random.random() < 0.50:
        noise_idx = torch.randint(0, nstdb_pool.shape[0], (n,), device=out1.device)
        noise_seg = nstdb_pool[noise_idx]
        # NSTDB pool has RMS = (500 / 2048); rescale to target SNR relative to each window's RMS
        sig_rms = torch.sqrt(torch.mean(out1 * out1, dim=2, keepdim=True) + 1e-8)
        noise_unit = noise_seg / (torch.sqrt(torch.mean(noise_seg * noise_seg, dim=2, keepdim=True)) + 1e-8)
        snr_db = torch.empty((n, 1, 1), device=out1.device, dtype=out1.dtype).uniform_(8.0, 22.0)
        noise_amp = sig_rms * torch.pow(10.0, -snr_db / 20.0)
        mask = (torch.rand((n, 1, 1), device=out1.device) < 0.65).to(out1.dtype)
        out1 = out1 + mask * noise_amp * noise_unit
    else:
        out1 = out1 + torch.randn_like(out1) * 0.008

    out1 = out1.clamp_(-1.0, 1.0)

    # Mild spectral noise + light time/freq SpecAugment on 2D branch
    out2 = (out2 + torch.randn_like(out2) * (0.03 * out2 + 0.005)).clamp_(0.0, 1.0)
    if random.random() < 0.25:
        t0 = random.randint(0, 29)
        out2[:, :, t0 : t0 + 2, :] = 0.0
    if random.random() < 0.20:
        f0 = random.randint(1, 29)
        out2[:, :, :, f0 : f0 + 2] = 0.0
    return out1, out2


def _suppress_reserved_fc_rows(model: BioTFMinGRU, active_classes: int) -> None:
    if active_classes >= NUM_CLASSES:
        return
    with torch.no_grad():
        model.fc2.weight[active_classes:].zero_()
        if model.fc2.bias is not None:
            model.fc2.bias[active_classes:].fill_(-8.0)


@torch.no_grad()
def _update_ema(ema_model: nn.Module, live_model: nn.Module, decay: float = 0.992) -> None:
    for p_ema, p_live in zip(ema_model.parameters(), live_model.parameters()):
        p_ema.data.mul_(decay).add_(p_live.data, alpha=1.0 - decay)
    for b_ema, b_live in zip(ema_model.buffers(), live_model.buffers()):
        if b_ema.dtype.is_floating_point:
            b_ema.data.mul_(decay).add_(b_live.data, alpha=1.0 - decay)
        else:
            b_ema.data.copy_(b_live.data)


@torch.no_grad()
def evaluate_dual(
    model: BioTFMinGRU,
    x1d: torch.Tensor,
    x2d: torch.Tensor,
    y_np: np.ndarray,
    active_classes: int,
    criterion: nn.Module,
    batch_size: int = 256,
) -> EpochMetrics:
    model.eval()
    total_loss = 0.0
    preds_list = []
    for st in range(0, len(y_np), batch_size):
        b1 = x1d[st : st + batch_size]
        b2 = x2d[st : st + batch_size]
        by = torch.from_numpy(y_np[st : st + batch_size]).to(b1.device)
        lg = model(b1, b2)[:, :active_classes]
        total_loss += float(criterion(lg, by).item()) * len(by)
        preds_list.append(lg.argmax(dim=1).detach().cpu().numpy())
    preds = np.concatenate(preds_list, axis=0)
    m = compute_classification_metrics(y_np, preds, n_classes=NUM_CLASSES, active_classes=active_classes)
    return EpochMetrics(
        loss=total_loss / max(len(y_np), 1),
        accuracy=float(m["accuracy"]),
        balanced_accuracy=float(m["balanced_accuracy"]),
        macro_f1=float(m["macro_f1"]),
        min_recall=float(m["min_recall"]),
    )


def train_offline_teacher(
    data_dir: Path,
    modality: str,
    active_classes: int,
    class_weights: torch.Tensor | None,
    device: torch.device,
    epochs: int,
    batch_size: int,
    checkpoint_dir: Path,
) -> tuple[torch.Tensor, torch.Tensor, dict[str, float]] | None:
    """Train offline Multi-Channel KD Teacher if *_teacher.npy exists; return train (logits, hidden, info)."""
    t_tr_path = data_dir / f"{modality}_train_teacher.npy"
    t_va_path = data_dir / f"{modality}_val_teacher.npy"
    t_te_path = data_dir / f"{modality}_test_teacher.npy"
    if not (t_tr_path.exists() and t_va_path.exists() and t_te_path.exists()):
        return None

    t_tr_raw = np.load(t_tr_path)
    t_va_raw = np.load(t_va_path)
    t_te_raw = np.load(t_te_path)
    y_tr = np.load(data_dir / f"{modality}_train_y.npy").astype(np.int64)
    y_va = np.load(data_dir / f"{modality}_val_y.npy").astype(np.int64)
    y_te = np.load(data_dir / f"{modality}_test_y.npy").astype(np.int64)

    t_scale = float(np.percentile(np.abs(t_tr_raw[: min(1024, len(t_tr_raw))].astype(np.float32)), 99.0)) + 1e-6
    c_in = int(t_tr_raw.shape[1])

    t_tr = torch.from_numpy(t_tr_raw.astype(np.float32) / t_scale).to(device)
    t_va = torch.from_numpy(t_va_raw.astype(np.float32) / t_scale).to(device)
    y_tr_t = torch.from_numpy(y_tr).to(device)
    del t_tr_raw, t_va_raw

    teacher = MultiChannelTeacherNet(c_in, active_classes, hidden_dim=48).to(device)
    cw_dev = class_weights.to(device) if class_weights is not None else None
    opt = torch.optim.AdamW(teacher.parameters(), lr=1e-3, weight_decay=3e-4)
    bs = max(batch_size, 256)
    steps_per_ep = max(1, (len(y_tr) + bs - 1) // bs)
    sched = torch.optim.lr_scheduler.OneCycleLR(
        opt, max_lr=3.8e-3, epochs=max(epochs, 1), steps_per_epoch=steps_per_ep
    )

    best_score = (-1.0, -1.0)
    best_state = copy.deepcopy(teacher.state_dict())
    print(f"[{modality}:teacher] training {c_in}-channel offline KD teacher ({epochs} epochs)...", flush=True)
    for ep in range(1, epochs + 1):
        teacher.train()
        perm = torch.randperm(len(y_tr), device=device)
        for st in range(0, len(y_tr), bs):
            idx = perm[st : st + bs]
            bx = t_tr[idx]
            if random.random() < 0.7:
                s = random.randint(-16, 16)
                if s > 0:
                    bx = torch.cat([bx[:, :, -s:], bx[:, :, :-s]], dim=2)
                elif s < 0:
                    sa = -s
                    bx = torch.cat([bx[:, :, sa:], bx[:, :, :sa]], dim=2)
                bx = bx * torch.empty((bx.shape[0], 1, 1), device=device).uniform_(0.88, 1.12)
            opt.zero_grad(set_to_none=True)
            loss = F.cross_entropy(teacher(bx), y_tr_t[idx], weight=cw_dev, label_smoothing=0.03)
            loss.backward()
            opt.step()
            sched.step()

        if ep >= max(1, epochs // 3) or ep == epochs:
            teacher.eval()
            with torch.no_grad():
                vp = np.concatenate(
                    [teacher(t_va[i : i + 256]).argmax(1).cpu().numpy() for i in range(0, len(y_va), 256)]
                )
            vm = compute_classification_metrics(y_va, vp, n_classes=active_classes, active_classes=active_classes)
            sc = (round(float(vm["macro_f1"]), 6), round(float(vm["accuracy"]), 6))
            if sc > best_score:
                best_score = sc
                best_state = {k: v.detach().cpu().clone() for k, v in teacher.state_dict().items()}

    teacher.load_state_dict(best_state)
    teacher.eval()
    del t_va

    t_te = torch.from_numpy(t_te_raw.astype(np.float32) / t_scale).to(device)
    del t_te_raw
    with torch.no_grad():
        tp = np.concatenate([teacher(t_te[i : i + 256]).argmax(1).cpu().numpy() for i in range(0, len(y_te), 256)])
        lg_chunks, h_chunks = [], []
        for i in range(0, len(y_tr), 256):
            lg_i, h_i = teacher(t_tr[i : i + 256], return_hidden=True)
            lg_chunks.append(lg_i.detach())
            h_chunks.append(F.normalize(h_i.detach(), dim=1))
        tr_t_logits = torch.cat(lg_chunks, dim=0)
        tr_t_hidden = torch.cat(h_chunks, dim=0)
    del t_tr, t_te

    tm = compute_classification_metrics(y_te, tp, n_classes=active_classes, active_classes=active_classes)
    info = {
        "teacher_channels": c_in,
        "val_macro_f1": best_score[0],
        "test_accuracy": float(tm["accuracy"]),
        "test_macro_f1": float(tm["macro_f1"]),
    }
    print(
        f"[{modality}:teacher] {c_in}-ch teacher val_f1={best_score[0]:.4f} "
        f"test_acc={tm['accuracy']:.4f} test_f1={tm['macro_f1']:.4f}",
        flush=True,
    )
    checkpoint_dir.mkdir(parents=True, exist_ok=True)
    torch.save({"model_state": best_state, "info": info, "scale": t_scale}, checkpoint_dir / f"{modality}_teacher.pt")
    return tr_t_logits, tr_t_hidden, info


def save_checkpoint(
    path: Path,
    model: BioTFMinGRU,
    modality: str,
    stage: str,
    epoch: int,
    val_metrics: EpochMetrics,
    train_loss: float,
    train_acc: float,
    args: argparse.Namespace,
    *,
    use_bn: bool,
    active_classes: int,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    torch.save(
        {
            "model_architecture": "BioTF-MinGRU",
            "model_state": model.state_dict(),
            "modality": modality,
            "stage": stage,
            "epoch": epoch,
            "num_classes": NUM_CLASSES,
            "active_classes": int(active_classes),
            "dataset": args.dataset,
            "use_bn": bool(use_bn),
            "val_accuracy": val_metrics.accuracy,
            "val_balanced_accuracy": val_metrics.balanced_accuracy,
            "val_macro_f1": val_metrics.macro_f1,
            "val_min_recall": val_metrics.min_recall,
            "val_loss": val_metrics.loss,
            "train_accuracy": train_acc,
            "train_loss": train_loss,
            "args": {k: str(v) if isinstance(v, Path) else v for k, v in vars(args).items()},
        },
        path,
    )


def train_modality(args: argparse.Namespace, modality: str, device: torch.device) -> dict[str, object]:
    data_dir = resolve_data_dir(args.data_dir, args.dataset)
    if args.dataset == "real":
        subj_counts = verify_patient_disjoint(data_dir, modality)
        print(f"[{modality}] patient-disjoint verified: {subj_counts}", flush=True)
    active_classes = infer_active_classes(data_dir, modality)

    tr_spec_path = ensure_spectrogram_cache(data_dir, modality, "train", refresh=args.refresh_cache)
    va_spec_path = ensure_spectrogram_cache(data_dir, modality, "val", refresh=args.refresh_cache)
    te_spec_path = ensure_spectrogram_cache(data_dir, modality, "test", refresh=args.refresh_cache)

    y_tr_np = np.load(data_dir / f"{modality}_train_y.npy").astype(np.int64)
    y_va_np = np.load(data_dir / f"{modality}_val_y.npy").astype(np.int64)
    y_te_np = np.load(data_dir / f"{modality}_test_y.npy").astype(np.int64)

    class_weights = compute_class_weights(y_tr_np, active_classes) if args.class_weighted else None

    # Step 1: Offline Multi-Channel Teacher (when teacher arrays are present and KD enabled)
    kd_bundle = None
    teacher_info: dict[str, object] | None = None
    if args.use_kd and args.dataset == "real":
        t_epochs = max(12, min(args.pretrain_epochs // 2, 18))
        kd_bundle = train_offline_teacher(
            data_dir,
            modality,
            active_classes,
            class_weights,
            device,
            t_epochs,
            args.batch_size,
            args.checkpoint_dir,
        )
        if kd_bundle is not None:
            teacher_info = kd_bundle[2]

    # Load 1-channel raw waveform + 2D AC-Log STFT onto GPU
    raw_div = float(args.raw_divisor)
    spec_div = float(args.input_divisor)

    tr_x1 = torch.from_numpy((np.load(data_dir / f"{modality}_train_x.npy").astype(np.float32) / raw_div)[:, None, :]).to(device)
    tr_x2 = torch.from_numpy((np.load(tr_spec_path).astype(np.float32) / spec_div)[:, None, :, :]).to(device)
    tr_y = torch.from_numpy(y_tr_np).to(device)

    va_x1 = torch.from_numpy((np.load(data_dir / f"{modality}_val_x.npy").astype(np.float32) / raw_div)[:, None, :]).to(device)
    va_x2 = torch.from_numpy((np.load(va_spec_path).astype(np.float32) / spec_div)[:, None, :, :]).to(device)

    te_x1 = torch.from_numpy((np.load(data_dir / f"{modality}_test_x.npy").astype(np.float32) / raw_div)[:, None, :]).to(device)
    te_x2 = torch.from_numpy((np.load(te_spec_path).astype(np.float32) / spec_div)[:, None, :, :]).to(device)

    nstdb_pool = _load_nstdb_pool(data_dir, device, raw_div) if (modality == "ecg" and args.augment) else None

    float_ckpt = args.checkpoint_dir / f"{modality}_best_float.pt"
    qat_ckpt = args.checkpoint_dir / f"{modality}_best_qat.pt"

    kd_cfg = KD_CONFIG.get(modality, {"alpha": 0.30, "temperature": 3.0, "beta_feat": 0.08})
    print(
        f"\n=== Training {modality.upper()} BioTF-MinGRU "
        f"(active_classes={active_classes}, kd={kd_bundle is not None}, nstdb={nstdb_pool is not None}) ===",
        flush=True,
    )

    model = BioTFMinGRU(num_classes=NUM_CLASSES, use_bn=True, dropout=args.dropout).to(device)
    _suppress_reserved_fc_rows(model, active_classes)
    ema_model = copy.deepcopy(model).eval()

    cw_dev = class_weights.to(device) if class_weights is not None else None
    criterion = nn.CrossEntropyLoss(weight=cw_dev, label_smoothing=args.label_smoothing)
    eval_crit = nn.CrossEntropyLoss()

    bs = max(int(args.batch_size), 128) if len(y_tr_np) >= 512 else max(16, int(args.batch_size))
    steps_per_ep = max(1, (len(y_tr_np) + bs - 1) // bs)
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.pretrain_lr * 0.25, weight_decay=args.weight_decay)
    scheduler = torch.optim.lr_scheduler.OneCycleLR(
        optimizer,
        max_lr=args.pretrain_lr,
        epochs=max(args.pretrain_epochs, 1),
        steps_per_epoch=steps_per_ep,
        pct_start=0.15,
    )

    best_score = (-math.inf, -math.inf, -math.inf)
    best_epoch = 0
    best_val = EpochMetrics(loss=math.inf, accuracy=0.0, balanced_accuracy=0.0, macro_f1=0.0, min_recall=0.0)

    n_train = len(y_tr_np)
    for epoch in range(1, args.pretrain_epochs + 1):
        model.train()
        perm = torch.randperm(n_train, device=device)
        tot_loss = 0.0
        tot_corr = 0
        for st in range(0, n_train, bs):
            idx = perm[st : st + bs]
            b1, b2, by = tr_x1[idx], tr_x2[idx], tr_y[idx]
            if args.augment:
                b1, b2 = augment_dual_batch(b1, b2, nstdb_pool=nstdb_pool)

            optimizer.zero_grad(set_to_none=True)
            logits, h_stu = model(b1, b2, return_hidden=True)
            act_lg = logits[:, :active_classes]
            ce_loss = criterion(act_lg, by)

            if kd_bundle is not None:
                t_lg = kd_bundle[0][idx]
                t_h = kd_bundle[1][idx]
                temp = kd_cfg["temperature"]
                alpha = kd_cfg["alpha"]
                beta_f = kd_cfg["beta_feat"]
                kd_kl = F.kl_div(
                    F.log_softmax(act_lg / temp, dim=1),
                    F.softmax(t_lg / temp, dim=1),
                    reduction="batchmean",
                ) * (temp * temp)
                h_norm = F.normalize(h_stu, dim=1)
                feat_cos = 1.0 - (h_norm * t_h).sum(dim=1).mean()
                loss = (1.0 - alpha) * ce_loss + alpha * kd_kl + beta_f * feat_cos
            else:
                loss = ce_loss

            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=4.0)
            optimizer.step()
            scheduler.step()
            _suppress_reserved_fc_rows(model, active_classes)
            _update_ema(ema_model, model, decay=0.992)

            tot_loss += float(loss.item()) * len(by)
            tot_corr += int((act_lg.argmax(dim=1) == by).sum().item())

        # Evaluate both live and EMA after warmup; save whichever achieves higher validation Macro-F1
        val_live = evaluate_dual(model, va_x1, va_x2, y_va_np, active_classes, eval_crit)
        cand_model = model
        val_m = val_live
        if epoch >= max(3, args.pretrain_epochs // 3):
            val_ema = evaluate_dual(ema_model, va_x1, va_x2, y_va_np, active_classes, eval_crit)
            if (val_ema.macro_f1, val_ema.balanced_accuracy, val_ema.accuracy) > (
                val_live.macro_f1,
                val_live.balanced_accuracy,
                val_live.accuracy,
            ):
                cand_model = ema_model
                val_m = val_ema

        score = (round(val_m.macro_f1, 6), round(val_m.balanced_accuracy, 6), round(val_m.accuracy, 6))
        if score > best_score:
            best_score = score
            best_epoch = epoch
            best_val = val_m
            save_checkpoint(
                float_ckpt,
                cand_model,
                modality,
                "float",
                epoch,
                val_m,
                tot_loss / max(n_train, 1),
                tot_corr / max(n_train, 1),
                args,
                use_bn=True,
                active_classes=active_classes,
            )

        if epoch == 1 or epoch % 5 == 0 or epoch == args.pretrain_epochs or epoch == best_epoch:
            print(
                f"[{modality}:float] ep {epoch:02d}/{args.pretrain_epochs:02d} "
                f"tr_acc={tot_corr / max(n_train, 1):.4f} "
                f"val_acc={val_m.accuracy:.4f} val_bal={val_m.balanced_accuracy:.4f} "
                f"val_f1={val_m.macro_f1:.4f} val_min_rec={val_m.min_recall:.4f}",
                flush=True,
            )

    float_state = torch.load(float_ckpt, map_location=device, weights_only=False)
    eval_model = BioTFMinGRU(num_classes=NUM_CLASSES, use_bn=True, dropout=0.0).to(device)
    eval_model.load_state_dict(float_state["model_state"])
    eval_model.eval()
    float_test = evaluate_dual(eval_model, te_x1, te_x2, y_te_np, active_classes, eval_crit)
    print(
        f"[{modality}:float] TEST acc={float_test.accuracy:.4f} bal={float_test.balanced_accuracy:.4f} "
        f"f1={float_test.macro_f1:.4f} min_rec={float_test.min_recall:.4f}",
        flush=True,
    )

    # Analytical BN folding verification
    with torch.no_grad():
        pre_fold = eval_model(va_x1[:32], va_x2[:32])
    eval_model.fold_bn()
    _suppress_reserved_fc_rows(eval_model, active_classes)
    with torch.no_grad():
        post_fold = eval_model(va_x1[:32], va_x2[:32])
    fold_err = float((pre_fold[:, :active_classes] - post_fold[:, :active_classes]).abs().max().item())
    print(f"[{modality}:bn_fold] max_abs_diff={fold_err:.2e}", flush=True)
    if fold_err > 1e-3:
        raise RuntimeError(f"BN folding discrepancy too large: {fold_err}")

    # Stage 2: BN-folded QAT / low-LR stabilization before export + Hardware-STE
    qat_model = BioTFMinGRU(num_classes=NUM_CLASSES, use_bn=False, dropout=args.dropout * 0.5).to(device)
    qat_model.load_state_dict(eval_model.state_dict())
    qat_best_val = evaluate_dual(qat_model, va_x1, va_x2, y_va_np, active_classes, eval_crit)
    qat_best_score = (
        round(qat_best_val.macro_f1, 6),
        round(qat_best_val.balanced_accuracy, 6),
        round(qat_best_val.accuracy, 6),
    )
    qat_best_ep = 0
    save_checkpoint(
        qat_ckpt,
        qat_model,
        modality,
        "qat",
        0,
        qat_best_val,
        qat_best_val.loss,
        qat_best_val.accuracy,
        args,
        use_bn=False,
        active_classes=active_classes,
    )

    if args.qat_epochs > 0:
        opt_q = torch.optim.AdamW(qat_model.parameters(), lr=args.qat_lr, weight_decay=args.weight_decay * 0.5)
        sch_q = torch.optim.lr_scheduler.CosineAnnealingLR(opt_q, T_max=args.qat_epochs)
        crit_q = nn.CrossEntropyLoss(weight=cw_dev)
        for ep in range(1, args.qat_epochs + 1):
            qat_model.train()
            perm = torch.randperm(n_train, device=device)
            tot_q_loss = 0.0
            tot_q_corr = 0
            for st in range(0, n_train, bs):
                idx = perm[st : st + bs]
                b1, b2, by = tr_x1[idx], tr_x2[idx], tr_y[idx]
                if args.augment:
                    b1, b2 = augment_dual_batch(b1, b2, nstdb_pool=nstdb_pool)
                opt_q.zero_grad(set_to_none=True)
                lg = qat_model(b1, b2)[:, :active_classes]
                loss = crit_q(lg, by)
                loss.backward()
                torch.nn.utils.clip_grad_norm_(qat_model.parameters(), max_norm=3.0)
                opt_q.step()
                _suppress_reserved_fc_rows(qat_model, active_classes)
                tot_q_loss += float(loss.item()) * len(by)
                tot_q_corr += int((lg.argmax(dim=1) == by).sum().item())
            sch_q.step()
            vm_q = evaluate_dual(qat_model, va_x1, va_x2, y_va_np, active_classes, eval_crit)
            sc_q = (round(vm_q.macro_f1, 6), round(vm_q.balanced_accuracy, 6), round(vm_q.accuracy, 6))
            if sc_q > qat_best_score:
                qat_best_score = sc_q
                qat_best_val = vm_q
                qat_best_ep = ep
                save_checkpoint(
                    qat_ckpt,
                    qat_model,
                    modality,
                    "qat",
                    ep,
                    vm_q,
                    tot_q_loss / max(n_train, 1),
                    tot_q_corr / max(n_train, 1),
                    args,
                    use_bn=False,
                    active_classes=active_classes,
                )

    qat_state = torch.load(qat_ckpt, map_location=device, weights_only=False)
    qat_eval = BioTFMinGRU(num_classes=NUM_CLASSES, use_bn=False, dropout=0.0).to(device)
    qat_eval.load_state_dict(qat_state["model_state"])
    qat_test = evaluate_dual(qat_eval, te_x1, te_x2, y_te_np, active_classes, eval_crit)
    print(
        f"[{modality}:qat] TEST acc={qat_test.accuracy:.4f} bal={qat_test.balanced_accuracy:.4f} "
        f"f1={qat_test.macro_f1:.4f} min_rec={qat_test.min_recall:.4f}",
        flush=True,
    )

    return {
        "model_architecture": "BioTF-MinGRU",
        "dataset": args.dataset,
        "active_classes": active_classes,
        "seed": args.seed,
        "teacher": teacher_info,
        "float_checkpoint": str(float_ckpt.relative_to(ROOT) if float_ckpt.is_relative_to(ROOT) else float_ckpt),
        "qat_checkpoint": str(qat_ckpt.relative_to(ROOT) if qat_ckpt.is_relative_to(ROOT) else qat_ckpt),
        "bn_fold_max_abs_diff": fold_err,
        "float": {
            "best_epoch": best_epoch,
            "best_val_accuracy": best_val.accuracy,
            "best_val_balanced_accuracy": best_val.balanced_accuracy,
            "best_val_macro_f1": best_val.macro_f1,
            "best_val_min_recall": best_val.min_recall,
            "test_accuracy": float_test.accuracy,
            "test_balanced_accuracy": float_test.balanced_accuracy,
            "test_macro_f1": float_test.macro_f1,
            "test_min_recall": float_test.min_recall,
        },
        "qat": {
            "best_epoch": qat_best_ep,
            "best_val_accuracy": qat_best_val.accuracy,
            "best_val_balanced_accuracy": qat_best_val.balanced_accuracy,
            "best_val_macro_f1": qat_best_val.macro_f1,
            "best_val_min_recall": qat_best_val.min_recall,
            "test_accuracy": qat_test.accuracy,
            "test_balanced_accuracy": qat_test.balanced_accuracy,
            "test_macro_f1": qat_test.macro_f1,
            "test_min_recall": qat_test.min_recall,
        },
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=["real", "synthetic"], default="real")
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--checkpoint-dir", type=Path, default=SOFTWARE / "checkpoints")
    parser.add_argument("--modalities", nargs="+", choices=["all", *MODALITIES], default=["all"])
    parser.add_argument("--pretrain-epochs", type=int, default=26)
    parser.add_argument("--qat-epochs", type=int, default=6)
    parser.add_argument("--pretrain-lr", type=float, default=4.2e-3)
    parser.add_argument("--qat-lr", type=float, default=3.5e-4)
    parser.add_argument("--weight-decay", type=float, default=2.5e-4)
    parser.add_argument("--label-smoothing", type=float, default=0.03)
    parser.add_argument("--dropout", type=float, default=0.15)
    parser.add_argument("--batch-size", type=int, default=256)
    parser.add_argument("--num-workers", type=int, default=0)
    parser.add_argument("--no-augment", dest="augment", action="store_false")
    parser.add_argument("--no-class-weighted", dest="class_weighted", action="store_false")
    parser.add_argument("--no-kd", dest="use_kd", action="store_false")
    parser.set_defaults(augment=True, class_weighted=True, use_kd=True)
    parser.add_argument("--raw-divisor", type=float, default=2048.0)
    parser.add_argument("--input-divisor", type=float, default=127.0)
    parser.add_argument("--seed", type=int, default=20260609)
    parser.add_argument("--device", choices=["cpu", "cuda", "mps", "auto"], default="auto")
    parser.add_argument("--refresh-cache", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    set_seed(args.seed)
    device = pick_device(args.device)
    print(f"Using device: {device} (dataset={args.dataset}, seed={args.seed})", flush=True)

    results: dict[str, object] = {}
    for modality in resolve_modalities(args.modalities):
        set_seed(args.seed)
        results[modality] = train_modality(args, modality, device)

    args.checkpoint_dir.mkdir(parents=True, exist_ok=True)
    result_path = args.checkpoint_dir / "training_summary.json"
    result_path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(f"\nWrote {result_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
