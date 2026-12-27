"""Train BioTF-MinGRU models with Cross-Channel KD, NSTDB real noise, EMA, and BN folding.

Supports both real patient-disjoint clinical cohorts (``--dataset real``) and synthetic splits:
  - ECG (250 Hz, 8.192 s, 5-class rhythm): Unified ecg-arrhythmia + PTB-XL, 50/50 cohort balancing,
    Lead II + Lead I paired training, 25% polarity flip, real MIT-BIH NSTDB @ 250 Hz, 12-lead KD.
  - EEG (64 Hz, 32.0 s full AASM epoch): Unified HMC-151 + Sleep-EDF-78 with Causal Running-RMS Norm,
    60/40 cohort balancing, 4-ch/2-ch multi-channel KD.
  - EMG (500 Hz, 4x512 block-packed): GRABMyo 4-ch [F1-F9, F3-F11, F5-F13, F7-F15] with
    4-ch multi-channel stem (mode_in_ch=2) + channel-preserving 2D pool (ch_pool_2d=True) + 14-ch KD.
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
    load_dataset_metadata,
    resolve_data_dir,
    verify_patient_disjoint,
)
from common.model import BioTFMinGRU, MultiChannelTeacherNet  # noqa: E402
from preprocess import stft_transform  # noqa: E402

# Modality-specific Cross-Channel KD hyperparameters
KD_CONFIG: dict[str, dict[str, float]] = {
    "ecg": {"alpha": 0.40, "temperature": 3.0, "beta_feat": 0.08},
    "eeg": {"alpha": 0.35, "temperature": 3.0, "beta_feat": 0.08},
    "emg": {"alpha": 0.25, "temperature": 4.0, "beta_feat": 0.12},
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


def infer_modality_hw_mode(data_dir: Path, modality: str, dataset: str) -> tuple[int, bool]:
    """Return (in_channels, ch_pool_2d) for the modality from dataset metadata (defaults to 4-ch for real EMG)."""
    meta = load_dataset_metadata(data_dir)
    mod_meta = meta.get("modalities", {}).get(modality, {})
    if "in_channels" in mod_meta or "ch_pool_2d" in mod_meta:
        return int(mod_meta.get("in_channels", 1)), bool(mod_meta.get("ch_pool_2d", False))
    if dataset == "real" and modality == "emg":
        return 4, True
    return 1, False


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


def compute_class_weights(y_train: np.ndarray, active_classes: int, power: float = 0.45) -> torch.Tensor:
    counts = np.bincount(np.asarray(y_train, dtype=np.int64), minlength=active_classes)[:active_classes]
    weights = np.ones(active_classes, dtype=np.float64)
    nz = counts > 0
    if np.any(nz):
        inv = np.power(float(counts.max()) / counts[nz].astype(np.float64), power)
        weights[nz] = inv / float(np.mean(inv))
    return torch.from_numpy(weights.astype(np.float32))


def _load_nstdb_pool(data_dir: Path, device: torch.device) -> torch.Tensor | None:
    """Load unit-RMS real MIT-BIH NSTDB (bw, ma, em) 2048-sample segments @ 250 Hz (matching ECG)."""
    segs = []
    for ch in ("bw", "ma", "em"):
        p = data_dir / f"nstdb_noise_{ch}.npy"
        if not p.exists():
            return None
        arr = np.load(p)
        for c_i in range(arr.shape[0]):
            sig = arr[c_i]
            n_win = len(sig) // 2048
            wins = sig[: n_win * 2048].reshape(n_win, 2048).astype(np.float32)
            wins = wins - wins.mean(axis=1, keepdims=True)
            rms = np.sqrt(np.mean(wins * wins, axis=1, keepdims=True)) + 1e-6
            segs.append(wins / rms)
    if not segs:
        return None
    return torch.from_numpy(np.concatenate(segs, axis=0)[:, None, :]).to(device)


def augment_dual_batch(
    x1d: torch.Tensor,
    x2d: torch.Tensor,
    *,
    is_4ch: bool = False,
    flip_prob: float = 0.0,
    nstdb_pool: torch.Tensor | None = None,
) -> tuple[torch.Tensor, torch.Tensor]:
    """Fast GPU augmentation preserving 1D/2D alignment and 4-ch block boundaries."""
    n = x1d.shape[0]
    out1 = x1d.clone()
    out2 = x2d.clone()

    if is_4ch:
        # Per-channel within-block temporal shift (zero bleed across the 4 EMG channels!)
        hop_shift = random.randint(-1, 1)
        sub_shift = random.randint(-12, 12)
        x4 = out1.reshape(n, 4, 512)
        s1 = hop_shift * 64 + sub_shift
        if s1 != 0:
            x4 = torch.roll(x4, shifts=s1, dims=2)
        # Preserve flexor/extensor relative channel ratios: shared scalar gain + tiny +-5% impedance jitter!
        g_shared = torch.empty((n, 1, 1), device=out1.device, dtype=out1.dtype).uniform_(0.75, 1.30)
        g_ch = torch.empty((n, 4, 1), device=out1.device, dtype=out1.dtype).uniform_(0.95, 1.05)
        x4 = x4 * g_shared * g_ch + torch.randn_like(x4) * 0.008
        out1 = x4.clamp_(-1.0, 1.0).reshape(n, 1, 2048)

        if hop_shift != 0:
            x2b = out2.reshape(n, 1, 4, 8, 32)
            x2b = torch.roll(x2b, shifts=hop_shift, dims=3)
            out2 = x2b.reshape(n, 1, 32, 32)
        out2 = (out2 + torch.randn_like(out2) * (0.03 * out2 + 0.005)).clamp_(0.0, 1.0)
        return out1, out2

    hop_shift = random.randint(-3, 3)
    sub_shift = random.randint(-20, 20)
    s1 = hop_shift * 64 + sub_shift
    if s1 != 0:
        out1 = torch.roll(out1, shifts=s1, dims=2)
    if hop_shift != 0:
        out2 = torch.roll(out2, shifts=hop_shift, dims=2)

    g = torch.empty((n, 1, 1), device=out1.device, dtype=out1.dtype).uniform_(0.70, 1.38)
    if flip_prob > 0.0:
        fl = torch.where(torch.rand((n, 1, 1), device=out1.device) < flip_prob, -1.0, 1.0)
        g = g * fl
    out1 = out1 * g

    if nstdb_pool is not None and random.random() < 0.45:
        noise_idx = torch.randint(0, nstdb_pool.shape[0], (n,), device=out1.device)
        noise_unit = nstdb_pool[noise_idx]
        sig_rms = torch.sqrt(torch.mean(out1 * out1, dim=2, keepdim=True) + 1e-8)
        snr_db = torch.empty((n, 1, 1), device=out1.device, dtype=out1.dtype).uniform_(10.0, 24.0)
        mask = (torch.rand((n, 1, 1), device=out1.device) < 0.60).to(out1.dtype)
        out1 = out1 + mask * sig_rms * torch.pow(10.0, -snr_db / 20.0) * noise_unit
    else:
        out1 = out1 + torch.randn_like(out1) * 0.008

    out1 = out1.clamp_(-1.0, 1.0)
    out2 = (out2 + torch.randn_like(out2) * (0.03 * out2 + 0.005)).clamp_(0.0, 1.0)
    if random.random() < 0.20:
        t0 = random.randint(0, 29)
        out2[:, :, t0 : t0 + 2, :] = 0.0
    if random.random() < 0.15:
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
def _update_ema(ema_model: nn.Module, live_model: nn.Module, decay: float = 0.994) -> None:
    for p_ema, p_live in zip(ema_model.parameters(), live_model.parameters()):
        p_ema.data.mul_(decay).add_(p_live.data, alpha=1.0 - decay)
    for b_ema, b_live in zip(ema_model.buffers(), live_model.buffers()):
        if b_ema.dtype.is_floating_point:
            b_ema.data.mul_(decay).add_(b_live.data, alpha=1.0 - decay)
        else:
            b_ema.data.copy_(b_live.data)


@torch.no_grad()
def evaluate_dual_cpu_backed(
    model: BioTFMinGRU,
    x_np: np.ndarray,
    sp_np: np.ndarray,
    y_np: np.ndarray,
    active_classes: int,
    criterion: nn.Module,
    device: torch.device,
    raw_div: float,
    spec_div: float,
    batch_size: int = 512,
) -> EpochMetrics:
    model.eval()
    total_loss = 0.0
    preds_list = []
    for st in range(0, len(y_np), batch_size):
        b1 = torch.from_numpy((x_np[st : st + batch_size].astype(np.float32) / raw_div)[:, None, :]).to(device)
        b2 = torch.from_numpy((sp_np[st : st + batch_size].astype(np.float32) / spec_div)[:, None, :, :]).to(device)
        by = torch.from_numpy(y_np[st : st + batch_size]).to(device)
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
    *,
    tr_coh: np.ndarray | None = None,
    seed: int = 20260609,
) -> tuple[np.ndarray, np.ndarray, dict[str, float]] | None:
    """Train offline Multi-Channel KD Teacher; return CPU numpy (tr_logits, tr_hidden, info)."""
    t_tr_path = data_dir / f"{modality}_train_teacher.npy"
    t_va_path = data_dir / f"{modality}_val_teacher.npy"
    t_te_path = data_dir / f"{modality}_test_teacher.npy"
    if not (t_tr_path.exists() and t_va_path.exists() and t_te_path.exists()):
        return None

    t_tr_raw = np.load(t_tr_path, mmap_mode="r")
    t_va_raw = np.load(t_va_path, mmap_mode="r")
    t_te_raw = np.load(t_te_path, mmap_mode="r")
    y_tr = np.load(data_dir / f"{modality}_train_y.npy").astype(np.int64)
    y_va = np.load(data_dir / f"{modality}_val_y.npy").astype(np.int64)
    y_te = np.load(data_dir / f"{modality}_test_y.npy").astype(np.int64)

    probe_n = min(2048, len(y_tr))
    rng_s = np.random.default_rng(seed)
    p_idx = np.sort(rng_s.choice(len(y_tr), size=probe_n, replace=False))
    t_scale = float(np.percentile(np.abs(np.asarray(t_tr_raw[p_idx], dtype=np.float32)), 99.0)) + 1e-6
    c_in = int(t_tr_raw.shape[1])

    teacher = MultiChannelTeacherNet(c_in, active_classes, hidden_dim=48).to(device)
    cw_dev = class_weights.to(device) if class_weights is not None else None
    opt = torch.optim.AdamW(teacher.parameters(), lr=1e-3, weight_decay=3e-4)
    bs = 128 if len(y_tr) <= 15000 else max(batch_size, 256)
    max_per_ep = 65536
    n_ep_len = min(len(y_tr), max_per_ep)
    steps_per_ep = max(1, (n_ep_len + bs - 1) // bs)
    sched = torch.optim.lr_scheduler.OneCycleLR(
        opt, max_lr=3.8e-3, epochs=max(epochs, 1), steps_per_epoch=steps_per_ep
    )

    # Cap per-epoch val sweep on huge datasets to 12k samples
    if len(y_va) > 12000:
        v_sub = np.sort(rng_s.choice(len(y_va), size=12000, replace=False))
    else:
        v_sub = np.arange(len(y_va))

    best_score = (-1.0, -1.0)
    best_state = copy.deepcopy(teacher.state_dict())
    print(f"[{modality}:teacher] training {c_in}-ch offline KD teacher (N={len(y_tr)}, {epochs} epochs)...", flush=True)
    for ep in range(1, epochs + 1):
        teacher.train()
        if tr_coh is not None:
            idx0 = np.flatnonzero(tr_coh == 0)
            idx1 = np.flatnonzero(tr_coh == 1)
            n0 = int(n_ep_len * (0.60 if modality == "eeg" else 0.50))
            n1 = n_ep_len - n0
            perm = np.concatenate([
                rng_s.choice(idx0, size=n0, replace=(n0 > len(idx0))),
                rng_s.choice(idx1, size=n1, replace=(n1 > len(idx1))),
            ])
            rng_s.shuffle(perm)
        elif len(y_tr) > max_per_ep:
            perm = rng_s.choice(len(y_tr), size=max_per_ep, replace=False)
        else:
            perm = rng_s.permutation(len(y_tr))

        for st in range(0, len(perm), bs):
            idx = perm[st : st + bs]
            bx = torch.from_numpy(np.asarray(t_tr_raw[idx], dtype=np.float32) / t_scale).to(device)
            by = torch.from_numpy(y_tr[idx]).to(device)
            if random.random() < 0.7:
                s = random.randint(-16, 16)
                if s != 0:
                    bx = torch.roll(bx, shifts=s, dims=2)
                bx = bx * torch.empty((bx.shape[0], 1, 1), device=device).uniform_(0.85, 1.15)
            opt.zero_grad(set_to_none=True)
            loss = F.cross_entropy(teacher(bx), by, weight=cw_dev, label_smoothing=0.02)
            loss.backward()
            opt.step()
            sched.step()

        if ep >= max(1, epochs // 3) or ep == epochs:
            teacher.eval()
            vp = []
            with torch.no_grad():
                for i in range(0, len(v_sub), 512):
                    vi = v_sub[i : i + 512]
                    vx = torch.from_numpy(np.asarray(t_va_raw[vi], dtype=np.float32) / t_scale).to(device)
                    vp.append(teacher(vx).argmax(1).cpu().numpy())
            vm = compute_classification_metrics(y_va[v_sub], np.concatenate(vp), n_classes=active_classes, active_classes=active_classes)
            sc = (round(float(vm["macro_f1"]), 6), round(float(vm["accuracy"]), 6))
            if sc > best_score:
                best_score = sc
                best_state = {k: v.detach().cpu().clone() for k, v in teacher.state_dict().items()}

    teacher.load_state_dict(best_state)
    teacher.eval()

    tp_list = []
    with torch.no_grad():
        for i in range(0, len(y_te), 512):
            tx = torch.from_numpy(np.asarray(t_te_raw[i : i + 512], dtype=np.float32) / t_scale).to(device)
            tp_list.append(teacher(tx).argmax(1).cpu().numpy())
        lg_chunks, h_chunks = [], []
        for i in range(0, len(y_tr), 512):
            tx = torch.from_numpy(np.asarray(t_tr_raw[i : i + 512], dtype=np.float32) / t_scale).to(device)
            lg_i, h_i = teacher(tx, return_hidden=True)
            lg_chunks.append(lg_i.detach().cpu().numpy().astype(np.float32))
            h_chunks.append(F.normalize(h_i.detach(), dim=1).cpu().numpy().astype(np.float32))
        tr_t_logits = np.concatenate(lg_chunks, axis=0)
        tr_t_hidden = np.concatenate(h_chunks, axis=0)

    tm = compute_classification_metrics(y_te, np.concatenate(tp_list), n_classes=active_classes, active_classes=active_classes)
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
            "in_channels": model.in_channels,
            "ch_pool_2d": model.ch_pool_2d,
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
    in_channels, ch_pool_2d = infer_modality_hw_mode(data_dir, modality, args.dataset)
    is_4ch = in_channels == 4

    tr_spec_path = ensure_spectrogram_cache(data_dir, modality, "train", refresh=args.refresh_cache)
    va_spec_path = ensure_spectrogram_cache(data_dir, modality, "val", refresh=args.refresh_cache)
    te_spec_path = ensure_spectrogram_cache(data_dir, modality, "test", refresh=args.refresh_cache)

    tr_x_np = np.load(data_dir / f"{modality}_train_x.npy")
    tr_sp_np = np.load(tr_spec_path)
    y_tr_np = np.load(data_dir / f"{modality}_train_y.npy").astype(np.int64)

    va_x_np = np.load(data_dir / f"{modality}_val_x.npy")
    va_sp_np = np.load(va_spec_path)
    y_va_np = np.load(data_dir / f"{modality}_val_y.npy").astype(np.int64)

    te_x_np = np.load(data_dir / f"{modality}_test_x.npy")
    te_sp_np = np.load(te_spec_path)
    y_te_np = np.load(data_dir / f"{modality}_test_y.npy").astype(np.int64)

    # Optional paired Lead I for ECG cross-device invariance
    l1_x_path = data_dir / f"{modality}_train_x_l1.npy"
    l1_s_path = data_dir / f"{modality}_train_spec_l1.npy"
    tr_x_l1 = np.load(l1_x_path) if (modality == "ecg" and l1_x_path.exists() and l1_s_path.exists()) else None
    tr_sp_l1 = np.load(l1_s_path) if tr_x_l1 is not None else None

    coh_path = data_dir / f"{modality}_train_cohort.npy"
    tr_coh = np.load(coh_path) if coh_path.exists() else None

    cw_pow = 0.35 if modality == "eeg" else 0.45
    class_weights = compute_class_weights(y_tr_np, active_classes, power=cw_pow) if args.class_weighted else None

    # Step 1: Offline Multi-Channel Teacher
    kd_bundle = None
    teacher_info: dict[str, object] | None = None
    if args.use_kd and args.dataset == "real":
        t_epochs = 22 if modality == "emg" else max(10, min(args.pretrain_epochs // 2, 16))
        kd_bundle = train_offline_teacher(
            data_dir,
            modality,
            active_classes,
            class_weights,
            device,
            t_epochs,
            args.batch_size,
            args.checkpoint_dir,
            tr_coh=tr_coh,
            seed=args.seed,
        )
        if kd_bundle is not None:
            teacher_info = kd_bundle[2]

    raw_div = float(args.raw_divisor)
    spec_div = float(args.input_divisor)
    nstdb_pool = _load_nstdb_pool(data_dir, device) if (modality == "ecg" and args.augment) else None

    float_ckpt = args.checkpoint_dir / f"{modality}_best_float.pt"
    qat_ckpt = args.checkpoint_dir / f"{modality}_best_qat.pt"

    kd_cfg = KD_CONFIG.get(modality, {"alpha": 0.30, "temperature": 3.0, "beta_feat": 0.08})
    print(
        f"\n=== Training {modality.upper()} BioTF-MinGRU "
        f"(in_ch={in_channels}, ch_pool_2d={ch_pool_2d}, active_classes={active_classes}, "
        f"kd={kd_bundle is not None}, lead1={tr_x_l1 is not None}, nstdb={nstdb_pool is not None}, coh={tr_coh is not None}) ===",
        flush=True,
    )

    model = BioTFMinGRU(
        num_classes=NUM_CLASSES,
        in_channels=in_channels,
        ch_pool_2d=ch_pool_2d,
        use_bn=True,
        dropout=args.dropout,
    ).to(device)
    _suppress_reserved_fc_rows(model, active_classes)
    ema_model = copy.deepcopy(model).eval()

    cw_dev = class_weights.to(device) if class_weights is not None else None
    criterion = nn.CrossEntropyLoss(weight=cw_dev, label_smoothing=args.label_smoothing)
    eval_crit = nn.CrossEntropyLoss()

    eff_pretrain_epochs = max(args.pretrain_epochs, 28) if (modality == "emg" and len(y_tr_np) <= 25000) else args.pretrain_epochs
    bs = 128 if (modality == "emg" and len(y_tr_np) <= 25000) else (max(int(args.batch_size), 256) if len(y_tr_np) >= 512 else max(16, int(args.batch_size)))
    max_per_ep = 65536
    n_train = len(y_tr_np)
    n_ep_len = min(n_train, max_per_ep)
    steps_per_ep = max(1, (n_ep_len + bs - 1) // bs)
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.pretrain_lr * 0.25, weight_decay=args.weight_decay)
    scheduler = torch.optim.lr_scheduler.OneCycleLR(
        optimizer,
        max_lr=args.pretrain_lr,
        epochs=max(eff_pretrain_epochs, 1),
        steps_per_epoch=steps_per_ep,
        pct_start=0.15,
    )

    # Cap per-epoch val sweep on huge EEG val set (37k) to 12k stratified for speed; full val/test evaluated at end
    rng = np.random.default_rng(args.seed)
    if len(y_va_np) > 12000:
        v_sub = np.sort(rng.choice(len(y_va_np), size=12000, replace=False))
        va_x_ev, va_sp_ev, y_va_ev = va_x_np[v_sub], va_sp_np[v_sub], y_va_np[v_sub]
    else:
        va_x_ev, va_sp_ev, y_va_ev = va_x_np, va_sp_np, y_va_np

    best_score = (-math.inf, -math.inf, -math.inf)
    best_epoch = 0
    best_val = EpochMetrics(loss=math.inf, accuracy=0.0, balanced_accuracy=0.0, macro_f1=0.0, min_recall=0.0)
    flip_prob = 0.25 if (modality == "ecg" and args.augment) else 0.0

    for epoch in range(1, eff_pretrain_epochs + 1):
        model.train()
        if tr_coh is not None:
            idx0 = np.flatnonzero(tr_coh == 0)
            idx1 = np.flatnonzero(tr_coh == 1)
            n0 = int(n_ep_len * (0.60 if modality == "eeg" else 0.50))
            n1 = n_ep_len - n0
            perm = np.concatenate([
                rng.choice(idx0, size=n0, replace=(n0 > len(idx0))),
                rng.choice(idx1, size=n1, replace=(n1 > len(idx1))),
            ])
            rng.shuffle(perm)
        elif n_train > max_per_ep:
            perm = rng.choice(n_train, size=max_per_ep, replace=False)
        else:
            perm = rng.permutation(n_train)

        tot_loss = 0.0
        tot_corr = 0
        tot_seen = 0
        for st in range(0, len(perm), bs):
            idx = perm[st : st + bs]
            if tr_x_l1 is not None and random.random() < 0.50:
                b1 = torch.from_numpy((tr_x_l1[idx].astype(np.float32) / raw_div)[:, None, :]).to(device)
                b2 = torch.from_numpy((tr_sp_l1[idx].astype(np.float32) / spec_div)[:, None, :, :]).to(device)
            else:
                b1 = torch.from_numpy((tr_x_np[idx].astype(np.float32) / raw_div)[:, None, :]).to(device)
                b2 = torch.from_numpy((tr_sp_np[idx].astype(np.float32) / spec_div)[:, None, :, :]).to(device)
            by = torch.from_numpy(y_tr_np[idx]).to(device)

            if args.augment:
                b1, b2 = augment_dual_batch(
                    b1, b2, is_4ch=is_4ch, flip_prob=flip_prob, nstdb_pool=nstdb_pool
                )

            optimizer.zero_grad(set_to_none=True)
            logits, h_stu = model(b1, b2, return_hidden=True)
            act_lg = logits[:, :active_classes]
            ce_loss = criterion(act_lg, by)

            if kd_bundle is not None:
                t_lg = torch.from_numpy(kd_bundle[0][idx]).to(device)
                t_h = torch.from_numpy(kd_bundle[1][idx]).to(device)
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
            _update_ema(ema_model, model, decay=0.994)

            tot_loss += float(loss.item()) * len(by)
            tot_corr += int((act_lg.argmax(dim=1) == by).sum().item())
            tot_seen += len(by)

        val_live = evaluate_dual_cpu_backed(
            model, va_x_ev, va_sp_ev, y_va_ev, active_classes, eval_crit, device, raw_div, spec_div
        )
        cand_model = model
        val_m = val_live
        if epoch >= max(3, args.pretrain_epochs // 3):
            val_ema = evaluate_dual_cpu_backed(
                ema_model, va_x_ev, va_sp_ev, y_va_ev, active_classes, eval_crit, device, raw_div, spec_div
            )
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
                tot_loss / max(tot_seen, 1),
                tot_corr / max(tot_seen, 1),
                args,
                use_bn=True,
                active_classes=active_classes,
            )

        if epoch == 1 or epoch % 5 == 0 or epoch == eff_pretrain_epochs or epoch == best_epoch:
            print(
                f"[{modality}:float] ep {epoch:02d}/{eff_pretrain_epochs:02d} "
                f"tr_acc={tot_corr / max(tot_seen, 1):.4f} "
                f"val_acc={val_m.accuracy:.4f} val_bal={val_m.balanced_accuracy:.4f} "
                f"val_f1={val_m.macro_f1:.4f} val_min_rec={val_m.min_recall:.4f}",
                flush=True,
            )

    float_state = torch.load(float_ckpt, map_location=device, weights_only=False)
    eval_model = BioTFMinGRU(
        num_classes=NUM_CLASSES,
        in_channels=in_channels,
        ch_pool_2d=ch_pool_2d,
        use_bn=True,
        dropout=0.0,
    ).to(device)
    eval_model.load_state_dict(float_state["model_state"])
    eval_model.eval()
    float_test = evaluate_dual_cpu_backed(
        eval_model, te_x_np, te_sp_np, y_te_np, active_classes, eval_crit, device, raw_div, spec_div
    )
    print(
        f"[{modality}:float] TEST acc={float_test.accuracy:.4f} bal={float_test.balanced_accuracy:.4f} "
        f"f1={float_test.macro_f1:.4f} min_rec={float_test.min_recall:.4f}",
        flush=True,
    )

    # Analytical BN folding verification
    p1 = torch.from_numpy((va_x_ev[:32].astype(np.float32) / raw_div)[:, None, :]).to(device)
    p2 = torch.from_numpy((va_sp_ev[:32].astype(np.float32) / spec_div)[:, None, :, :]).to(device)
    with torch.no_grad():
        pre_fold = eval_model(p1, p2)
    eval_model.fold_bn()
    _suppress_reserved_fc_rows(eval_model, active_classes)
    with torch.no_grad():
        post_fold = eval_model(p1, p2)
    fold_err = float((pre_fold[:, :active_classes] - post_fold[:, :active_classes]).abs().max().item())
    print(f"[{modality}:bn_fold] max_abs_diff={fold_err:.2e}", flush=True)
    if fold_err > 1e-3:
        raise RuntimeError(f"BN folding discrepancy too large: {fold_err}")

    # Stage 2: BN-folded QAT / low-LR stabilization before export + Hardware-STE
    qat_model = BioTFMinGRU(
        num_classes=NUM_CLASSES,
        in_channels=in_channels,
        ch_pool_2d=ch_pool_2d,
        use_bn=False,
        dropout=args.dropout * 0.5,
    ).to(device)
    qat_model.load_state_dict(eval_model.state_dict())
    qat_best_val = evaluate_dual_cpu_backed(
        qat_model, va_x_ev, va_sp_ev, y_va_ev, active_classes, eval_crit, device, raw_div, spec_div
    )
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
            if tr_coh is not None:
                idx0 = np.flatnonzero(tr_coh == 0)
                idx1 = np.flatnonzero(tr_coh == 1)
                n0 = int(n_ep_len * (0.60 if modality == "eeg" else 0.50))
                n1 = n_ep_len - n0
                perm = np.concatenate([
                    rng.choice(idx0, size=n0, replace=(n0 > len(idx0))),
                    rng.choice(idx1, size=n1, replace=(n1 > len(idx1))),
                ])
                rng.shuffle(perm)
            elif n_train > max_per_ep:
                perm = rng.choice(n_train, size=max_per_ep, replace=False)
            else:
                perm = rng.permutation(n_train)

            tot_q_loss = 0.0
            tot_q_corr = 0
            tot_q_seen = 0
            for st in range(0, len(perm), bs):
                idx = perm[st : st + bs]
                if tr_x_l1 is not None and random.random() < 0.50:
                    b1 = torch.from_numpy((tr_x_l1[idx].astype(np.float32) / raw_div)[:, None, :]).to(device)
                    b2 = torch.from_numpy((tr_sp_l1[idx].astype(np.float32) / spec_div)[:, None, :, :]).to(device)
                else:
                    b1 = torch.from_numpy((tr_x_np[idx].astype(np.float32) / raw_div)[:, None, :]).to(device)
                    b2 = torch.from_numpy((tr_sp_np[idx].astype(np.float32) / spec_div)[:, None, :, :]).to(device)
                by = torch.from_numpy(y_tr_np[idx]).to(device)
                if args.augment:
                    b1, b2 = augment_dual_batch(
                        b1, b2, is_4ch=is_4ch, flip_prob=flip_prob, nstdb_pool=nstdb_pool
                    )
                opt_q.zero_grad(set_to_none=True)
                lg = qat_model(b1, b2)[:, :active_classes]
                loss = crit_q(lg, by)
                loss.backward()
                torch.nn.utils.clip_grad_norm_(qat_model.parameters(), max_norm=3.0)
                opt_q.step()
                _suppress_reserved_fc_rows(qat_model, active_classes)
                tot_q_loss += float(loss.item()) * len(by)
                tot_q_corr += int((lg.argmax(dim=1) == by).sum().item())
                tot_q_seen += len(by)
            sch_q.step()
            vm_q = evaluate_dual_cpu_backed(
                qat_model, va_x_ev, va_sp_ev, y_va_ev, active_classes, eval_crit, device, raw_div, spec_div
            )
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
                    tot_q_loss / max(tot_q_seen, 1),
                    tot_q_corr / max(tot_q_seen, 1),
                    args,
                    use_bn=False,
                    active_classes=active_classes,
                )

    qat_state = torch.load(qat_ckpt, map_location=device, weights_only=False)
    qat_eval = BioTFMinGRU(
        num_classes=NUM_CLASSES,
        in_channels=in_channels,
        ch_pool_2d=ch_pool_2d,
        use_bn=False,
        dropout=0.0,
    ).to(device)
    qat_eval.load_state_dict(qat_state["model_state"])
    qat_test = evaluate_dual_cpu_backed(
        qat_eval, te_x_np, te_sp_np, y_te_np, active_classes, eval_crit, device, raw_div, spec_div
    )
    print(
        f"[{modality}:qat] TEST acc={qat_test.accuracy:.4f} bal={qat_test.balanced_accuracy:.4f} "
        f"f1={qat_test.macro_f1:.4f} min_rec={qat_test.min_recall:.4f}",
        flush=True,
    )

    return {
        "model_architecture": "BioTF-MinGRU",
        "dataset": args.dataset,
        "in_channels": in_channels,
        "ch_pool_2d": ch_pool_2d,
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
    parser.add_argument("--pretrain-epochs", type=int, default=24)
    parser.add_argument("--qat-epochs", type=int, default=5)
    parser.add_argument("--pretrain-lr", type=float, default=4.2e-3)
    parser.add_argument("--qat-lr", type=float, default=3.5e-4)
    parser.add_argument("--weight-decay", type=float, default=2.5e-4)
    parser.add_argument("--label-smoothing", type=float, default=0.02)
    parser.add_argument("--dropout", type=float, default=0.15)
    parser.add_argument("--batch-size", type=int, default=384)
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
