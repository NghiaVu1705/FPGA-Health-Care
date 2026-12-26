"""Frequency-aware TinyCNN-v2 PyTorch model with BN folding and MPS-native QAT."""

from __future__ import annotations

try:
    import torch
    from torch import nn
    import torch.nn.functional as F
except ImportError as exc:  # pragma: no cover - exercised only without torch
    raise ImportError(
        "PyTorch is required for software.common.model. "
        "Use /Users/m1/.venvs/eits-ml/bin/python or install PyTorch."
    ) from exc


class _SteClampRoundFn(torch.autograd.Function):
    """Round-to-nearest-even with clamped straight-through gradient."""

    @staticmethod
    def forward(ctx, value: torch.Tensor, qmin: float, qmax: float) -> torch.Tensor:
        mask = (value >= qmin) & (value <= qmax)
        ctx.save_for_backward(mask)
        return torch.clamp(torch.round(value), qmin, qmax)

    @staticmethod
    def backward(ctx, grad_output: torch.Tensor):
        (mask,) = ctx.saved_tensors
        return grad_output * mask.to(grad_output.dtype), None, None


class SymmetricFakeQuant(nn.Module):
    """Per-tensor symmetric fake quantizer that runs natively on MPS and CPU."""

    def __init__(
        self,
        quant_min: int = -127,
        quant_max: int = 127,
        momentum: float = 0.1,
    ) -> None:
        super().__init__()
        self.quant_min = int(quant_min)
        self.quant_max = int(quant_max)
        self.momentum = float(momentum)
        self.register_buffer("scale", torch.tensor(1.0, dtype=torch.float32))
        self.register_buffer("initialized", torch.tensor(False, dtype=torch.bool))
        self.fake_quant_enabled = False
        self.observer_enabled = False

    def enable_fake_quant(self) -> None:
        self.fake_quant_enabled = True

    def disable_fake_quant(self) -> None:
        self.fake_quant_enabled = False

    def enable_observer(self) -> None:
        self.observer_enabled = True

    def disable_observer(self) -> None:
        self.observer_enabled = False

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        if self.observer_enabled and self.training:
            with torch.no_grad():
                amax = x.detach().abs().amax().clamp(min=1e-6)
                qbound = float(max(abs(self.quant_min), abs(self.quant_max)))
                cur_scale = amax / qbound
                if not bool(self.initialized.item()):
                    self.scale.copy_(cur_scale)
                    self.initialized.fill_(True)
                else:
                    self.scale.mul_(1.0 - self.momentum).add_(cur_scale * self.momentum)
        if not self.fake_quant_enabled:
            return x
        scale = self.scale.clamp(min=1e-8)
        q = _SteClampRoundFn.apply(x / scale, float(self.quant_min), float(self.quant_max))
        return q * scale


class QuantizedConv2d(nn.Module):
    """Conv2d + optional BatchNorm2d (foldable) + weight fake quantizer."""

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
        self.weight_fake_quant = SymmetricFakeQuant(-127, 127)

    def fold_bn(self) -> None:
        """Fold BatchNorm2d parameters exactly into conv.weight and conv.bias."""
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
            eps = float(self.bn.eps)

            scale = gamma / torch.sqrt(var + eps)
            w_folded = w * scale.reshape(-1, 1, 1, 1)
            b_folded = (b - mean) * scale + beta

            self.conv.weight.copy_(w_folded)
            if self.conv.bias is None:
                self.conv.bias = nn.Parameter(b_folded.clone())
            else:
                self.conv.bias.copy_(b_folded)

        self.bn = nn.Identity()
        self.use_bn = False

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        weight = self.weight_fake_quant(self.conv.weight)
        x = F.conv2d(
            x,
            weight,
            self.conv.bias,
            self.conv.stride,
            self.conv.padding,
            self.conv.dilation,
            self.conv.groups,
        )
        return self.bn(x)


class QuantizedLinear(nn.Module):
    """Linear layer with weight and output logit fake quantizers."""

    def __init__(self, in_features: int, out_features: int, bias: bool = True) -> None:
        super().__init__()
        self.linear = nn.Linear(in_features, out_features, bias=bias)
        self.weight_fake_quant = SymmetricFakeQuant(-127, 127)
        self.activation_fake_quant = SymmetricFakeQuant(-127, 127)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        weight = self.weight_fake_quant(self.linear.weight)
        x = F.linear(x, weight, self.linear.bias)
        return self.activation_fake_quant(x)


def dual_freq_pool(x: torch.Tensor) -> torch.Tensor:
    """Dual Time-Only Frequency-Preserving Pool (8x8x16 -> 128).

    Input ``x`` has shape ``(N, 16, 8, 8) = (N, C, T, F)``.
    Partitions ``F=8`` into 4 bands ``b=0..3`` (``f in {2*b, 2*b+1}``) and pools
    across all ``T=8`` time hops and both frequency bins (16 pixels):
      - ``feat[0..63]``   at ``b*16 + c``      = max
      - ``feat[64..127]`` at ``64 + b*16 + c`` = mean (``sum / 16``)
    """
    n, c, t, f = x.shape
    if (c, t, f) != (16, 8, 8):
        raise ValueError(f"expected (N, 16, 8, 8) feature map, got {tuple(x.shape)}")
    bands = x.reshape(n, c, t, 4, 2)
    max_bc = bands.amax(dim=(2, 4)).permute(0, 2, 1).reshape(n, 64)
    avg_bc = bands.mean(dim=(2, 4)).permute(0, 2, 1).reshape(n, 64)
    return torch.cat([max_bc, avg_bc], dim=1)


class TinyCNN(nn.Module):
    """Frequency-aware TinyCNN-v2 matching the LOCKED hardware topology.

    Topology (32x32 uint8 input -> ``num_classes`` logits):
        Conv1 (3x3, 1->8, pad=1, ReLU) -> MaxPool(2x2)          -> 16x16x8
        DW2   (3x3, 8->8, groups=8, pad=1, ReLU)                -> 16x16x8
        PW2   (1x1, 8->16, ReLU) -> MaxPool(2x2)                -> 8x8x16
        Dual Time-Only Freq-Preserving Pool (4 bands x 16 x 2)  -> 128
        FC    (128 -> num_classes)
    """

    def __init__(
        self,
        num_classes: int = 6,
        qat: bool = True,
        use_bn: bool = True,
        dropout: float = 0.0,
    ) -> None:
        super().__init__()
        self.num_classes = int(num_classes)
        self.conv1 = QuantizedConv2d(1, 8, 3, padding=1, groups=1, use_bn=use_bn)
        self.dw2 = QuantizedConv2d(8, 8, 3, padding=1, groups=8, use_bn=use_bn)
        self.pw2 = QuantizedConv2d(8, 16, 1, padding=0, groups=1, use_bn=use_bn)
        self.relu = nn.ReLU(inplace=False)
        self.relu1_fake_quant = SymmetricFakeQuant(0, 127)
        self.relu2_fake_quant = SymmetricFakeQuant(0, 127)
        self.relu3_fake_quant = SymmetricFakeQuant(0, 127)
        self.pool = nn.MaxPool2d(kernel_size=2, stride=2)
        self.dropout = nn.Dropout(p=float(dropout)) if dropout > 0.0 else nn.Identity()
        self.fc = QuantizedLinear(128, self.num_classes)

        if qat:
            self.enable_fake_quant()
        else:
            self.disable_fake_quant()

    def fold_bn(self) -> None:
        """Fold all BatchNorm2d layers into their preceding Conv2d layers."""
        self.conv1.fold_bn()
        self.dw2.fold_bn()
        self.pw2.fold_bn()

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = self.conv1(x)
        x = self.relu1_fake_quant(self.relu(x))
        x = self.pool(x)

        x = self.dw2(x)
        x = self.relu2_fake_quant(self.relu(x))

        x = self.pw2(x)
        x = self.relu3_fake_quant(self.relu(x))
        x = self.pool(x)

        x = dual_freq_pool(x)
        x = self.dropout(x)
        return self.fc(x)

    def enable_fake_quant(self) -> None:
        for module in self.modules():
            if isinstance(module, SymmetricFakeQuant):
                module.enable_fake_quant()
                module.enable_observer()

    def disable_fake_quant(self) -> None:
        for module in self.modules():
            if isinstance(module, SymmetricFakeQuant):
                module.disable_fake_quant()
                module.disable_observer()

    def freeze_observers(self) -> None:
        for module in self.modules():
            if isinstance(module, SymmetricFakeQuant):
                module.disable_observer()
