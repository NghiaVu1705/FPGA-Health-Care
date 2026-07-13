"""Tiny CNN PyTorch model prepared for INT8-style QAT."""

from __future__ import annotations

try:
    import torch
    from torch import nn
    import torch.nn.functional as F
    from torch.ao.quantization import FakeQuantize, MovingAverageMinMaxObserver
except ImportError as exc:  # pragma: no cover - exercised only without torch
    raise ImportError(
        "PyTorch is required for software.common.model. "
        "Install the software requirements inside software/.venv first."
    ) from exc


def _fake_quant() -> FakeQuantize:
    return FakeQuantize(
        observer=MovingAverageMinMaxObserver,
        quant_min=-128,
        quant_max=127,
        dtype=torch.qint8,
        qscheme=torch.per_tensor_symmetric,
        reduce_range=False,
    )


class QuantizedConv2d(nn.Module):
    """Conv2d wrapper with explicit fake quantizers for weights and outputs."""

    def __init__(
        self,
        in_channels: int,
        out_channels: int,
        kernel_size: int,
        *,
        padding: int = 0,
        groups: int = 1,
        bias: bool = True,
    ) -> None:
        super().__init__()
        self.conv = nn.Conv2d(
            in_channels,
            out_channels,
            kernel_size,
            padding=padding,
            groups=groups,
            bias=bias,
        )
        self.weight_fake_quant = _fake_quant()
        self.activation_fake_quant = _fake_quant()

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
        return self.activation_fake_quant(x)


class QuantizedLinear(nn.Module):
    """Linear wrapper with explicit fake quantizers for weights and logits."""

    def __init__(self, in_features: int, out_features: int, bias: bool = True) -> None:
        super().__init__()
        self.linear = nn.Linear(in_features, out_features, bias=bias)
        self.weight_fake_quant = _fake_quant()
        self.activation_fake_quant = _fake_quant()

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        weight = self.weight_fake_quant(self.linear.weight)
        x = F.linear(x, weight, self.linear.bias)
        return self.activation_fake_quant(x)


class TinyCNN(nn.Module):
    """Depthwise-separable Tiny CNN matching the hardware topology.

    Topology:
        DW 3x3 1ch -> PW 1x1 8ch -> MaxPool
        DW 3x3 8ch -> PW 1x1 16ch -> MaxPool
        GlobalMaxPool -> FC 16 -> ``num_classes``
    """

    def __init__(self, num_classes: int = 6, qat: bool = True) -> None:
        super().__init__()
        self.num_classes = num_classes
        self.input_fake_quant = _fake_quant()
        self.dw1 = QuantizedConv2d(1, 1, 3, padding=1, groups=1)
        self.pw1 = QuantizedConv2d(1, 8, 1)
        self.dw2 = QuantizedConv2d(8, 8, 3, padding=1, groups=8)
        self.pw2 = QuantizedConv2d(8, 16, 1)
        self.relu = nn.ReLU(inplace=False)
        self.relu1_fake_quant = _fake_quant()
        self.relu2_fake_quant = _fake_quant()
        self.relu3_fake_quant = _fake_quant()
        self.relu4_fake_quant = _fake_quant()
        self.pool = nn.MaxPool2d(kernel_size=2, stride=2)
        self.global_pool = nn.AdaptiveMaxPool2d((1, 1))
        self.fc = QuantizedLinear(16, num_classes)

        if qat:
            self.enable_fake_quant()
        else:
            self.disable_fake_quant()

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = self.input_fake_quant(x)

        x = self.dw1(x)
        x = self.relu1_fake_quant(self.relu(x))

        x = self.pw1(x)
        x = self.relu2_fake_quant(self.relu(x))
        x = self.pool(x)

        x = self.dw2(x)
        x = self.relu3_fake_quant(self.relu(x))

        x = self.pw2(x)
        x = self.relu4_fake_quant(self.relu(x))
        x = self.pool(x)

        x = self.global_pool(x)
        x = torch.flatten(x, 1)
        return self.fc(x)

    def enable_fake_quant(self) -> None:
        for module in self.modules():
            if isinstance(module, FakeQuantize):
                module.enable_fake_quant()
                module.enable_observer()

    def disable_fake_quant(self) -> None:
        for module in self.modules():
            if isinstance(module, FakeQuantize):
                module.disable_fake_quant()
                module.disable_observer()

    def freeze_observers(self) -> None:
        for module in self.modules():
            if isinstance(module, FakeQuantize):
                module.disable_observer()
