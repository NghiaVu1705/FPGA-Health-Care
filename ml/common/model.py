"""BioTF-MinGRU Dual-Branch Time-Frequency + Q0.7 Bi-MinGRU model and Multi-Channel KD Teacher.

Matches the LOCKED 26,624-byte BioTF-MinGRU FPGA hardware contract (BMEDWGT1 v5):
  - Branch 1 (Tap-1 2048-sample Raw INT16 Waveform):
      * 1-ch mode (in_channels=1): Multi-Scale Stem (k=3->4, k=7->4, k=15->8, stride=2) + MaxPool1d(2) -> (16, 512)
      * 4-ch mode (in_channels=4): 4x512 block-packed -> G0(4->8, k=3, d=1, s=1) + G1(4->8, k=3, d=2, s=1) -> (16, 512)
      Stage 1 (d=1): DW(16, k=7) -> PW(16->32) + MaxPool1d(2)             -> (32, 256)
      Stage 2 Residual (d=2): DW(32, k=7, d=2) -> PW(32->32) + Residual -> Pool(2) -> (32, 128)
      Stage 3 (d=4): DW(32, k=7, d=4) -> PW(32->48) + MaxPool1d(2)        -> (48, 64)
      Stage 4 Residual (d=8): DW(48, k=5, d=8) -> PW(48->48) + Residual            -> (48, 64)
        -> tcn_max (48)
        -> Q0.7 Hard-Sigmoid / Hard-Tanh Bi-MinGRU (H=24 fwd + 24 bwd, T=64)
           -> ReLU -> gru_max (48) + gru_avg (48)
  - Branch 2 (Tap-2 32x32 AC-Sqrt + Col-0 Hop Log2-Gain Spectrogram):
      Conv2d(1->8, 3x3) + MaxPool2d(2x2) -> DW2d(8, 3x3) -> PW2d(8->16) + MaxPool2d(2x2)
      -> ch_pool_2d=False: 4-Band Dual Time-Only Frequency-Preserving Pool (max + avg) -> spec_feat (128)
      -> ch_pool_2d=True:  4-Ch Block-Preserving Freq+Subtime Pool (max + avg)         -> spec_feat (128)
  - Fusion Head:
      Concat(gru_max[48], gru_avg[48], tcn_max[48], spec_feat[128]) = 272
      -> Linear(272 -> 48, ReLU) -> Linear(48 -> num_classes)
"""

from __future__ import annotations

try:
    import torch
    from torch import nn
    import torch.nn.functional as F
except ImportError as exc:  # pragma: no cover - exercised only without torch
    raise ImportError(
        "PyTorch is required for ml.common.model. "
        "Use /Users/m1/.venvs/eits-ml/bin/python or install PyTorch."
    ) from exc


class FoldableConv1d(nn.Module):
    """Conv1d + optional BatchNorm1d with exact BN folding into conv weight/bias."""

    def __init__(
        self,
        in_channels: int,
        out_channels: int,
        kernel_size: int,
        *,
        stride: int = 1,
        padding: int = 0,
        dilation: int = 1,
        groups: int = 1,
        use_bn: bool = True,
    ) -> None:
        super().__init__()
        self.use_bn = bool(use_bn)
        self.conv = nn.Conv1d(
            in_channels,
            out_channels,
            kernel_size,
            stride=stride,
            padding=padding,
            dilation=dilation,
            groups=groups,
            bias=not self.use_bn,
        )
        self.bn: nn.Module = nn.BatchNorm1d(out_channels) if self.use_bn else nn.Identity()

    def fold_bn(self) -> None:
        if not isinstance(self.bn, nn.BatchNorm1d):
            self.use_bn = False
            return
        with torch.no_grad():
            w = self.conv.weight.detach()
            b = (
                self.conv.bias.detach()
                if self.conv.bias is not None
                else torch.zeros(w.shape[0], dtype=w.dtype, device=w.device)
            )
            mean = self.bn.running_mean.detach()
            var = self.bn.running_var.detach()
            gamma = self.bn.weight.detach()
            beta = self.bn.bias.detach()
            scale = gamma / torch.sqrt(var + float(self.bn.eps))

            w_folded = w * scale.reshape(-1, 1, 1)
            b_folded = (b - mean) * scale + beta
            self.conv.weight.copy_(w_folded)
            if self.conv.bias is None:
                self.conv.bias = nn.Parameter(b_folded.clone())
            else:
                self.conv.bias.copy_(b_folded)
        self.bn = nn.Identity()
        self.use_bn = False

    def folded_weight_bias(self) -> tuple[torch.Tensor, torch.Tensor]:
        w = self.conv.weight.detach()
        b = (
            self.conv.bias.detach()
            if self.conv.bias is not None
            else torch.zeros(w.shape[0], dtype=w.dtype, device=w.device)
        )
        if not isinstance(self.bn, nn.BatchNorm1d):
            return w.clone(), b.clone()
        mean = self.bn.running_mean.detach()
        var = self.bn.running_var.detach()
        gamma = self.bn.weight.detach()
        beta = self.bn.bias.detach()
        scale = gamma / torch.sqrt(var + float(self.bn.eps))
        return w * scale.reshape(-1, 1, 1), (b - mean) * scale + beta

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.bn(self.conv(x))


class FoldableConv2d(nn.Module):
    """Conv2d + optional BatchNorm2d with exact BN folding into conv weight/bias."""

    def __init__(
        self,
        in_channels: int,
        out_channels: int,
        kernel_size: int,
        *,
        padding: int = 0,
        groups: int = 1,
        use_bn: bool = True,
    ) -> None:
        super().__init__()
        self.use_bn = bool(use_bn)
        self.conv = nn.Conv2d(
            in_channels,
            out_channels,
            kernel_size,
            padding=padding,
            groups=groups,
            bias=not self.use_bn,
        )
        self.bn: nn.Module = nn.BatchNorm2d(out_channels) if self.use_bn else nn.Identity()

    def fold_bn(self) -> None:
        if not isinstance(self.bn, nn.BatchNorm2d):
            self.use_bn = False
            return
        with torch.no_grad():
            w = self.conv.weight.detach()
            b = (
                self.conv.bias.detach()
                if self.conv.bias is not None
                else torch.zeros(w.shape[0], dtype=w.dtype, device=w.device)
            )
            mean = self.bn.running_mean.detach()
            var = self.bn.running_var.detach()
            gamma = self.bn.weight.detach()
            beta = self.bn.bias.detach()
            scale = gamma / torch.sqrt(var + float(self.bn.eps))

            w_folded = w * scale.reshape(-1, 1, 1, 1)
            b_folded = (b - mean) * scale + beta
            self.conv.weight.copy_(w_folded)
            if self.conv.bias is None:
                self.conv.bias = nn.Parameter(b_folded.clone())
            else:
                self.conv.bias.copy_(b_folded)
        self.bn = nn.Identity()
        self.use_bn = False

    def folded_weight_bias(self) -> tuple[torch.Tensor, torch.Tensor]:
        w = self.conv.weight.detach()
        b = (
            self.conv.bias.detach()
            if self.conv.bias is not None
            else torch.zeros(w.shape[0], dtype=w.dtype, device=w.device)
        )
        if not isinstance(self.bn, nn.BatchNorm2d):
            return w.clone(), b.clone()
        mean = self.bn.running_mean.detach()
        var = self.bn.running_var.detach()
        gamma = self.bn.weight.detach()
        beta = self.bn.bias.detach()
        scale = gamma / torch.sqrt(var + float(self.bn.eps))
        return w * scale.reshape(-1, 1, 1, 1), (b - mean) * scale + beta

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.bn(self.conv(x))


def dual_freq_pool(x: torch.Tensor, *, ch_pool_2d: bool = False) -> torch.Tensor:
    """Dual 2D Pool ((N, 16, 8, 8) -> (N, 128)): frequency-preserving or 4-ch block-preserving."""
    n, c, t, f = x.shape
    if (c, t, f) != (16, 8, 8):
        raise ValueError(f"expected (N, 16, 8, 8) feature map, got {tuple(x.shape)}")
    if ch_pool_2d:
        blocks = x.reshape(n, c, 4, 2, 8)
        max_bc = blocks.amax(dim=(3, 4)).permute(0, 2, 1).reshape(n, 64)
        avg_bc = blocks.mean(dim=(3, 4)).permute(0, 2, 1).reshape(n, 64)
    else:
        bands = x.reshape(n, c, t, 4, 2)
        max_bc = bands.amax(dim=(2, 4)).permute(0, 2, 1).reshape(n, 64)
        avg_bc = bands.mean(dim=(2, 4)).permute(0, 2, 1).reshape(n, 64)
    return torch.cat([max_bc, avg_bc], dim=1)


def _mingru_scan_float(z: torch.Tensor, h_tilde: torch.Tensor, *, reverse: bool = False) -> torch.Tensor:
    """Linear gated MinGRU recurrence over T=64 tokens: h_t = (1 - z_t)*h_{t-1} + z_t*h~_t."""
    steps = z.shape[2]
    state = torch.zeros((z.shape[0], z.shape[1]), dtype=z.dtype, device=z.device)
    outs = [state] * steps
    indices = range(steps - 1, -1, -1) if reverse else range(steps)
    for t in indices:
        zt = z[:, :, t]
        ht = h_tilde[:, :, t]
        state = (1.0 - zt) * state + zt * ht
        outs[t] = state
    return torch.stack(outs, dim=2)


class BioTFMinGRU(nn.Module):
    """Dual-Branch Time-Frequency + Q0.7 Bi-MinGRU PyTorch model (1-ch or 4-ch stem)."""

    def __init__(
        self,
        num_classes: int = 6,
        *,
        in_channels: int = 1,
        ch_pool_2d: bool = False,
        use_bn: bool = True,
        dropout: float = 0.15,
        qat: bool = False,
    ) -> None:
        super().__init__()
        if in_channels not in (1, 4):
            raise ValueError(f"in_channels must be 1 or 4, got {in_channels}")
        self.num_classes = int(num_classes)
        self.in_channels = int(in_channels)
        self.ch_pool_2d = bool(ch_pool_2d)
        self.use_bn = bool(use_bn)
        self.qat = bool(qat)

        if self.in_channels == 1:
            # 1D Multi-Scale Stem (2048 -> 1024 -> MaxPool(2) -> 512)
            self.stem_k3 = FoldableConv1d(1, 4, 3, stride=2, padding=1, use_bn=use_bn)
            self.stem_k7 = FoldableConv1d(1, 4, 7, stride=2, padding=3, use_bn=use_bn)
            self.stem_k15 = FoldableConv1d(1, 8, 15, stride=2, padding=7, use_bn=use_bn)
        else:
            # 4-ch Block-Packed Multi-Channel Stem (4x512 -> 16x512 directly, no MaxPool1d)
            self.stem_g0 = FoldableConv1d(4, 8, 3, stride=1, padding=1, dilation=1, use_bn=use_bn)
            self.stem_g1 = FoldableConv1d(4, 8, 3, stride=1, padding=2, dilation=2, use_bn=use_bn)

        # 1D Stage 1 (d=1, 512 -> MaxPool(2) -> 256)
        self.dw1 = FoldableConv1d(16, 16, 7, padding=3, dilation=1, groups=16, use_bn=use_bn)
        self.pw1 = FoldableConv1d(16, 32, 1, use_bn=use_bn)

        # 1D Stage 2 Residual (d=2, 256 -> MaxPool(2) -> 128)
        self.dw2 = FoldableConv1d(32, 32, 7, padding=6, dilation=2, groups=32, use_bn=use_bn)
        self.pw2 = FoldableConv1d(32, 32, 1, use_bn=use_bn)

        # 1D Stage 3 (d=4, 128 -> MaxPool(2) -> 64)
        self.dw3 = FoldableConv1d(32, 32, 7, padding=12, dilation=4, groups=32, use_bn=use_bn)
        self.pw3 = FoldableConv1d(32, 48, 1, use_bn=use_bn)

        # 1D Stage 4 Residual (d=8, 64 -> 64)
        self.dw4 = FoldableConv1d(48, 48, 5, padding=16, dilation=8, groups=48, use_bn=use_bn)
        self.pw4 = FoldableConv1d(48, 48, 1, use_bn=use_bn)

        # Q0.7 Piecewise-Linear Bi-MinGRU projections (48 -> 24 fwd + 24 bwd over T=64)
        self.zf = FoldableConv1d(48, 24, 1, use_bn=use_bn)
        self.hf = FoldableConv1d(48, 24, 1, use_bn=use_bn)
        self.zb = FoldableConv1d(48, 24, 1, use_bn=use_bn)
        self.hb = FoldableConv1d(48, 24, 1, use_bn=use_bn)

        # 2D AC-Log Spectral Branch (32x32 -> 16x16 -> 8x8 -> 128)
        self.c2d1 = FoldableConv2d(1, 8, 3, padding=1, use_bn=use_bn)
        self.dw2d2 = FoldableConv2d(8, 8, 3, padding=1, groups=8, use_bn=use_bn)
        self.pw2d2 = FoldableConv2d(8, 16, 1, use_bn=use_bn)

        # Time-Frequency Bottleneck Fusion Head (272 -> 48 -> num_classes)
        self.drop = nn.Dropout(p=float(dropout)) if dropout > 0.0 else nn.Identity()
        self.fc1 = nn.Linear(272, 48, bias=True)
        self.fc2 = nn.Linear(48, self.num_classes, bias=True)

    def fold_bn(self) -> None:
        """Fold all BatchNorm1d/2d layers into their preceding Conv1d/2d layers."""
        for mod in self.modules():
            if isinstance(mod, (FoldableConv1d, FoldableConv2d)):
                mod.fold_bn()
        self.use_bn = False

    def forward_features(self, x1d: torch.Tensor, x2d: torch.Tensor) -> torch.Tensor:
        if self.in_channels == 4:
            if x1d.ndim == 3 and x1d.shape[1] == 1 and x1d.shape[2] == 2048:
                x1d = x1d.reshape(x1d.shape[0], 4, 512)
            x = torch.cat([F.relu(self.stem_g0(x1d)), F.relu(self.stem_g1(x1d))], dim=1)  # (N, 16, 512)
        else:
            s3 = F.max_pool1d(F.relu(self.stem_k3(x1d)), 2)
            s7 = F.max_pool1d(F.relu(self.stem_k7(x1d)), 2)
            s15 = F.max_pool1d(F.relu(self.stem_k15(x1d)), 2)
            x = torch.cat([s3, s7, s15], dim=1)  # (N, 16, 512)

        # Stage 1
        x = F.max_pool1d(F.relu(self.pw1(F.relu(self.dw1(x)))), 2)  # (N, 32, 256)

        # Stage 2 Residual
        x = F.max_pool1d(F.relu(x + self.pw2(F.relu(self.dw2(x)))), 2)  # (N, 32, 128)

        # Stage 3
        x = F.max_pool1d(F.relu(self.pw3(F.relu(self.dw3(x)))), 2)  # (N, 48, 64)

        # Stage 4 Residual
        x = F.relu(x + self.pw4(F.relu(self.dw4(x))))  # (N, 48, 64)
        tcn_max = x.amax(dim=2)  # (N, 48)

        # Bi-MinGRU with hardware-matched piecewise-linear hard-sigmoid & hard-tanh
        zf_g = torch.clamp(self.zf(x) * 0.25 + 0.5, 0.0, 1.0)
        hf_c = torch.clamp(self.hf(x), -1.0, 1.0)
        zb_g = torch.clamp(self.zb(x) * 0.25 + 0.5, 0.0, 1.0)
        hb_c = torch.clamp(self.hb(x), -1.0, 1.0)

        uf = F.relu(_mingru_scan_float(zf_g, hf_c, reverse=False))
        ub = F.relu(_mingru_scan_float(zb_g, hb_c, reverse=True))
        u_bi = torch.cat([uf, ub], dim=1)  # (N, 48, 64)
        gru_max = u_bi.amax(dim=2)         # (N, 48)
        gru_avg = u_bi.mean(dim=2)         # (N, 48)

        # 2D Spectral Branch
        z = F.max_pool2d(F.relu(self.c2d1(x2d)), 2)
        z = F.relu(self.dw2d2(z))
        z = F.max_pool2d(F.relu(self.pw2d2(z)), 2)
        spec_feat = dual_freq_pool(z, ch_pool_2d=self.ch_pool_2d)  # (N, 128)

        return torch.cat([gru_max, gru_avg, tcn_max, spec_feat], dim=1)  # (N, 272)

    def forward(
        self,
        x1d: torch.Tensor,
        x2d: torch.Tensor | None = None,
        *,
        return_hidden: bool = False,
    ) -> torch.Tensor | tuple[torch.Tensor, torch.Tensor]:
        if x2d is None:
            if x1d.ndim == 4 and x1d.shape[-2:] == (32, 32):
                x2d = x1d
                x1d = torch.zeros((x2d.shape[0], self.in_channels, 2048 // self.in_channels), dtype=x2d.dtype, device=x2d.device)
            else:
                raise ValueError("BioTFMinGRU.forward requires (x1d, x2d)")
        feat = self.forward_features(x1d, x2d)
        feat_d = self.drop(feat)
        h = F.relu(self.fc1(feat_d))
        logits = self.fc2(self.drop(h))
        if return_hidden:
            return logits, h
        return logits


class MultiChannelTeacherNet(nn.Module):
    """Offline Multi-Channel Dilated ResTCN Teacher (12-ch ECG, 4-ch EEG, 14-ch EMG).

    Used strictly during training for Cross-Channel Knowledge Distillation into the
    FPGA student; zero hardware cost at inference time.
    """

    def __init__(self, in_channels: int, num_classes: int, hidden_dim: int = 48) -> None:
        super().__init__()
        stride0 = 2 if in_channels == 12 else 4
        self.stem = nn.Sequential(
            nn.Conv1d(in_channels, 64, 7, stride=stride0, padding=3, bias=False),
            nn.BatchNorm1d(64),
            nn.GELU(),
        )
        self.b1 = nn.Sequential(
            nn.Conv1d(64, 96, 7, stride=2, padding=3, bias=False),
            nn.BatchNorm1d(96),
            nn.GELU(),
        )
        self.b2 = nn.Sequential(
            nn.Conv1d(96, 96, 7, stride=1, padding=6, dilation=2, bias=False),
            nn.BatchNorm1d(96),
            nn.GELU(),
        )
        self.pool2 = nn.MaxPool1d(2)
        self.b3 = nn.Sequential(
            nn.Conv1d(96, 128, 5, stride=1, padding=8, dilation=4, bias=False),
            nn.BatchNorm1d(128),
            nn.GELU(),
        )
        self.b4 = nn.Sequential(
            nn.Conv1d(128, 128, 5, stride=1, padding=16, dilation=8, bias=False),
            nn.BatchNorm1d(128),
            nn.GELU(),
        )
        self.drop = nn.Dropout(0.20)
        self.proj = nn.Linear(256, hidden_dim)
        self.fc = nn.Linear(hidden_dim, num_classes)

    def forward(
        self,
        x: torch.Tensor,
        *,
        return_hidden: bool = False,
    ) -> torch.Tensor | tuple[torch.Tensor, torch.Tensor]:
        x = self.stem(x)
        x = self.b1(x)
        x = self.pool2(x + self.b2(x))
        x = self.b3(x)
        x = x + self.b4(x)
        feat = torch.cat([x.amax(dim=2), x.mean(dim=2)], dim=1)
        h = F.relu(self.proj(self.drop(feat)))
        logits = self.fc(self.drop(h))
        if return_hidden:
            return logits, h
        return logits


# Backward-compatible alias for external imports
TinyCNN = BioTFMinGRU
