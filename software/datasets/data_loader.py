"""PyTorch Dataset/DataLoader for raw biosignal windows.

Each item is loaded as raw int16 samples, converted through the bit-exact STFT
software model, then returned as a normalized float32 tensor shaped
``(1, 32, 32)``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import numpy as np

try:
    import torch
    from torch.utils.data import DataLoader, Dataset
except ImportError as exc:  # pragma: no cover - exercised only without torch
    raise ImportError(
        "PyTorch is required for software.datasets.data_loader. "
        "Install the software requirements inside software/.venv first."
    ) from exc

try:
    from preprocess import stft_transform
except ModuleNotFoundError:  # Allows importing from the repository root.
    from software.preprocess import stft_transform

ChannelMode = Literal["first", "mean", "diff"]


class BiosignalSpectrogramDataset(Dataset):
    """Dataset that converts raw 2048-sample windows to 32x32 spectrograms."""

    def __init__(
        self,
        x_path: str | Path,
        y_path: str | Path | None = None,
        *,
        channel_mode: ChannelMode = "first",
        normalize: bool = True,
        mmap: bool = True,
    ) -> None:
        self.x_path = Path(x_path)
        self.y_path = Path(y_path) if y_path is not None else None
        mmap_mode = "r" if mmap else None
        self.x = np.load(self.x_path, mmap_mode=mmap_mode)
        self.y = np.load(self.y_path, mmap_mode=mmap_mode) if self.y_path is not None else None
        if self.y is not None and len(self.x) != len(self.y):
            raise ValueError(f"x/y length mismatch: {len(self.x)} != {len(self.y)}")
        self.channel_mode = channel_mode
        self.normalize = normalize
        self.hamming, self.twiddle = stft_transform.load_roms()

    def __len__(self) -> int:
        return int(len(self.x))

    def _to_1d_window(self, sample: np.ndarray) -> np.ndarray:
        arr = np.asarray(sample)
        if arr.ndim == 1:
            if arr.shape[0] != stft_transform.N_SAMPLES:
                raise ValueError(f"expected 2048 samples, got {arr.shape[0]}")
            return arr.astype(np.int16, copy=False)

        if arr.ndim != 2:
            raise ValueError(f"expected 1-D or 2-D sample, got shape {arr.shape}")

        if arr.shape[-1] == stft_transform.N_SAMPLES:
            channels = arr
        elif arr.shape[0] == stft_transform.N_SAMPLES:
            channels = arr.T
        else:
            raise ValueError(f"cannot locate 2048-sample axis in shape {arr.shape}")

        if self.channel_mode == "first":
            window = channels[0]
        elif self.channel_mode == "mean":
            window = np.mean(channels.astype(np.float32), axis=0)
        elif self.channel_mode == "diff":
            if channels.shape[0] < 2:
                window = channels[0]
            else:
                window = channels[0].astype(np.int32) - channels[1].astype(np.int32)
        else:
            raise ValueError(f"unknown channel_mode {self.channel_mode!r}")

        return np.clip(np.rint(window), -32768, 32767).astype(np.int16)

    def __getitem__(self, index: int):
        raw = self._to_1d_window(self.x[index])
        spec = stft_transform.spectrogram(raw, self.hamming, self.twiddle)
        spec_f32 = spec.astype(np.float32)
        if self.normalize:
            spec_f32 = spec_f32 / 127.0
        x_tensor = torch.from_numpy(spec_f32).unsqueeze(0)

        if self.y is None:
            return x_tensor
        return x_tensor, torch.tensor(int(self.y[index]), dtype=torch.long)


def dataset_from_split(
    root: str | Path,
    modality: str,
    split: Literal["train", "val", "test"],
    *,
    channel_mode: ChannelMode = "first",
    use_eeg_f3f4: bool = False,
    normalize: bool = True,
    mmap: bool = True,
) -> BiosignalSpectrogramDataset:
    """Create a dataset from files named ``{modality}_{split}_x/y.npy``."""

    root = Path(root)
    suffix = "_x_f3f4.npy" if use_eeg_f3f4 and modality == "eeg" else "_x.npy"
    x_path = root / f"{modality}_{split}{suffix}"
    y_path = root / f"{modality}_{split}_y.npy"
    return BiosignalSpectrogramDataset(
        x_path,
        y_path,
        channel_mode=channel_mode,
        normalize=normalize,
        mmap=mmap,
    )


def create_data_loader(
    root: str | Path,
    modality: str,
    split: Literal["train", "val", "test"],
    *,
    batch_size: int = 32,
    shuffle: bool | None = None,
    num_workers: int = 0,
    pin_memory: bool = False,
    channel_mode: ChannelMode = "first",
    use_eeg_f3f4: bool = False,
    normalize: bool = True,
) -> DataLoader:
    """Create a PyTorch DataLoader with STFT conversion performed per item."""

    dataset = dataset_from_split(
        root,
        modality,
        split,
        channel_mode=channel_mode,
        use_eeg_f3f4=use_eeg_f3f4,
        normalize=normalize,
    )
    if shuffle is None:
        shuffle = split == "train"
    return DataLoader(
        dataset,
        batch_size=batch_size,
        shuffle=shuffle,
        num_workers=num_workers,
        pin_memory=pin_memory,
    )
