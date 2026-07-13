"""Generate synthetic raw 1-D biosignal datasets for EEG, ECG, and EMG.

The generated records are intentionally raw ADC-like int16 windows of 2048
samples.  The STFT conversion is left to ``software.preprocess.stft_transform``
so training always sees the same bit-exact front-end as the FPGA.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Callable

import numpy as np

N_SAMPLES = 2048
SPLIT_RATIOS = {"train": 0.70, "val": 0.15, "test": 0.15}

CLASS_NAMES = {
    "emg": [
        "Normal",
        "Myasthenia Gravis",
        "Muscular Dystrophy",
        "ALS",
        "Polymyositis",
        "Neuropathy",
    ],
    "ecg": [
        "Normal Sinus Rhythm",
        "Atrial Fibrillation",
        "Ventricular Premature Contraction",
        "Left Bundle Branch Block",
        "Myocardial Ischemia",
        "Atrial Flutter",
    ],
    "eeg": [
        "Normal Rest Awake",
        "Absence Seizure",
        "Tonic-Clonic Seizure",
        "Early Alzheimer's",
        "Major Depressive Disorder",
        "Insomnia",
    ],
}

FS = {"emg": 1000, "ecg": 500, "eeg": 256}


def _standardize(x: np.ndarray) -> np.ndarray:
    x = np.asarray(x, dtype=np.float64)
    x = x - np.mean(x)
    std = float(np.std(x))
    if std < 1e-12:
        return np.zeros_like(x)
    return x / std


def _pink_noise(n: int, rng: np.random.Generator) -> np.ndarray:
    spectrum = np.fft.rfft(rng.normal(0.0, 1.0, n))
    freqs = np.fft.rfftfreq(n)
    scale = np.ones_like(freqs)
    scale[1:] = 1.0 / np.sqrt(freqs[1:])
    scale[0] = 0.0
    return _standardize(np.fft.irfft(spectrum * scale, n))


def _band_limited_noise(
    n: int,
    fs: int,
    low_hz: float,
    high_hz: float,
    rng: np.random.Generator,
) -> np.ndarray:
    freqs = np.fft.rfftfreq(n, d=1.0 / fs)
    spectrum = rng.normal(0.0, 1.0, freqs.size) + 1j * rng.normal(0.0, 1.0, freqs.size)
    spectrum[(freqs < low_hz) | (freqs > high_hz)] = 0.0
    spectrum[0] = 0.0
    return _standardize(np.fft.irfft(spectrum, n))


def _sawtooth(freq_hz: float, t: np.ndarray, phase: float = 0.0) -> np.ndarray:
    wrapped = (freq_hz * t + phase / (2.0 * np.pi)) % 1.0
    return 2.0 * wrapped - 1.0


def _smooth_box(t: np.ndarray, start: float, end: float, edge: float = 0.008) -> np.ndarray:
    return 0.5 * (np.tanh((t - start) / edge) - np.tanh((t - end) / edge))


def _quantize_adc(
    signal: np.ndarray,
    gain: float,
    limit: int,
    rng: np.random.Generator,
    dither_std: float = 0.35,
) -> np.ndarray:
    x = np.asarray(signal, dtype=np.float64)
    x = x - np.median(x)
    x = gain * x
    x = limit * np.tanh(x / max(float(limit), 1.0))
    x = x + rng.normal(0.0, dither_std, x.size)
    return np.rint(np.clip(x, -32768, 32767)).astype(np.int16)


def _add_kernel(target: np.ndarray, center: int, kernel: np.ndarray, gain: float = 1.0) -> None:
    half = kernel.size // 2
    start = max(0, center - half)
    stop = min(target.size, center - half + kernel.size)
    k_start = start - (center - half)
    k_stop = k_start + (stop - start)
    if stop > start:
        target[start:stop] += gain * kernel[k_start:k_stop]


def _muap_kernel(
    fs: int,
    duration_ms: float,
    rng: np.random.Generator,
    amplitude: float = 1.0,
    multiphasic: bool = False,
) -> np.ndarray:
    n = max(3, int(round(duration_ms * fs / 1000.0)))
    if n % 2 == 0:
        n += 1
    u = np.linspace(-1.0, 1.0, n)
    if multiphasic:
        wave = np.zeros_like(u)
        lobes = rng.integers(5, 8)
        centers = np.linspace(-0.75, 0.75, lobes) + rng.normal(0.0, 0.05, lobes)
        for i, c in enumerate(centers):
            sign = -1.0 if i % 2 else 1.0
            width = rng.uniform(0.08, 0.22)
            wave += sign * rng.uniform(0.4, 1.1) * np.exp(-0.5 * ((u - c) / width) ** 2)
    else:
        width = rng.uniform(0.15, 0.26)
        wave = (
            -0.45 * np.exp(-0.5 * ((u + 0.42) / width) ** 2)
            + 1.00 * np.exp(-0.5 * (u / width) ** 2)
            - 0.55 * np.exp(-0.5 * ((u - 0.36) / width) ** 2)
        )
        wave += 0.18 * (1.0 - u**2) * np.exp(-2.8 * u**2)
    wave = wave - np.mean(wave)
    peak = np.max(np.abs(wave))
    if peak > 0:
        wave = wave / peak
    return amplitude * wave


def _add_muap_train(
    target: np.ndarray,
    fs: int,
    rate_hz: float,
    kernel: np.ndarray,
    rng: np.random.Generator,
    start_s: float = 0.0,
    end_s: float | None = None,
    amp_jitter: float = 0.25,
) -> None:
    if end_s is None:
        end_s = target.size / fs
    if rate_hz <= 0:
        return
    t = start_s + rng.uniform(0.0, 1.0 / rate_hz)
    while t < end_s:
        idx = int(round(t * fs))
        gain = max(0.05, rng.normal(1.0, amp_jitter))
        _add_kernel(target, idx, kernel, gain)
        isi = rng.gamma(shape=3.0, scale=1.0 / (3.0 * rate_hz))
        t += max(0.002, float(isi))


def _base_emg(rng: np.random.Generator, units: int, rate_low: float, rate_high: float) -> np.ndarray:
    fs = FS["emg"]
    y = np.zeros(N_SAMPLES, dtype=np.float64)
    for _ in range(units):
        kernel = _muap_kernel(
            fs,
            duration_ms=rng.uniform(7.0, 12.0),
            rng=rng,
            amplitude=rng.uniform(0.6, 1.1),
        )
        _add_muap_train(y, fs, rng.uniform(rate_low, rate_high), kernel, rng)
    return y


def generate_emg(class_id: int, rng: np.random.Generator) -> np.ndarray:
    fs = FS["emg"]
    t = np.arange(N_SAMPLES) / fs

    if class_id == 0:
        y = _base_emg(rng, units=rng.integers(6, 10), rate_low=15.0, rate_high=25.0)
        y += 0.12 * rng.normal(0.0, 1.0, N_SAMPLES)
    elif class_id == 1:
        y = _base_emg(rng, units=rng.integers(6, 10), rate_low=15.0, rate_high=24.0)
        alpha = rng.uniform(0.7, 1.3)
        y *= np.exp(-alpha * t)
        y += 0.10 * rng.normal(0.0, 1.0, N_SAMPLES)
    elif class_id == 2:
        y = np.zeros(N_SAMPLES, dtype=np.float64)
        for _ in range(rng.integers(8, 13)):
            kernel = _muap_kernel(
                fs,
                duration_ms=rng.uniform(2.0, 4.0),
                rng=rng,
                amplitude=rng.uniform(0.30, 0.60),
            )
            _add_muap_train(y, fs, rng.uniform(65.0, 95.0), kernel, rng, amp_jitter=0.35)
        y += rng.uniform(0.20, 0.35) * _band_limited_noise(N_SAMPLES, fs, 150.0, 300.0, rng)
        y += 0.08 * rng.normal(0.0, 1.0, N_SAMPLES)
    elif class_id == 3:
        y = np.zeros(N_SAMPLES, dtype=np.float64)
        for _ in range(rng.integers(3, 5)):
            kernel = _muap_kernel(
                fs,
                duration_ms=rng.uniform(13.0, 22.0),
                rng=rng,
                amplitude=rng.uniform(3.2, 4.6),
            )
            _add_muap_train(y, fs, rng.uniform(7.0, 12.0), kernel, rng, amp_jitter=0.18)
        y += rng.uniform(0.12, 0.22) * _band_limited_noise(N_SAMPLES, fs, 20.0, 100.0, rng)
        y += 0.08 * rng.normal(0.0, 1.0, N_SAMPLES)
    elif class_id == 4:
        y = np.zeros(N_SAMPLES, dtype=np.float64)
        for _ in range(rng.integers(5, 9)):
            kernel = _muap_kernel(
                fs,
                duration_ms=rng.uniform(8.0, 16.0),
                rng=rng,
                amplitude=rng.uniform(0.7, 1.2),
                multiphasic=True,
            )
            _add_muap_train(y, fs, rng.uniform(18.0, 34.0), kernel, rng, amp_jitter=0.45)
        for _ in range(rng.integers(8, 15)):
            center = rng.integers(0, N_SAMPLES)
            dur = rng.integers(18, 55)
            burst = _band_limited_noise(dur, fs, 120.0, 320.0, rng)
            start = max(0, center - dur // 2)
            stop = min(N_SAMPLES, start + dur)
            y[start:stop] += rng.uniform(0.35, 0.75) * burst[: stop - start]
        y += 0.12 * rng.normal(0.0, 1.0, N_SAMPLES)
    elif class_id == 5:
        y = np.zeros(N_SAMPLES, dtype=np.float64)
        windows = []
        cursor = rng.uniform(0.05, 0.25)
        for _ in range(rng.integers(2, 4)):
            width = rng.uniform(0.22, 0.48)
            windows.append((cursor, min(cursor + width, N_SAMPLES / fs)))
            cursor += width + rng.uniform(0.35, 0.75)
        for _ in range(rng.integers(2, 4)):
            kernel = _muap_kernel(
                fs,
                duration_ms=rng.uniform(10.0, 18.0),
                rng=rng,
                amplitude=rng.uniform(0.8, 1.4),
            )
            for start_s, end_s in windows:
                _add_muap_train(y, fs, rng.uniform(13.0, 24.0), kernel, rng, start_s, end_s)
        y += 0.06 * rng.normal(0.0, 1.0, N_SAMPLES)
    else:
        raise ValueError(f"unknown EMG class {class_id}")

    return _quantize_adc(y, gain=105.0, limit=1700, rng=rng)


def _gaussian(t: np.ndarray, center: float, amp: float, sigma: float) -> np.ndarray:
    return amp * np.exp(-0.5 * ((t - center) / sigma) ** 2)


def _add_ecg_beat(
    y: np.ndarray,
    t: np.ndarray,
    r_time: float,
    kind: str = "normal",
    st_shift: float = 0.0,
    t_invert: bool = False,
) -> None:
    if kind == "vpc":
        y += _gaussian(t, r_time - 0.030, 0.32, 0.030)
        y += _gaussian(t, r_time, -1.70, 0.055)
        y += _gaussian(t, r_time + 0.065, 0.42, 0.050)
        return
    if kind == "lbbb":
        y += _gaussian(t, r_time - 0.200, 0.10, 0.035)
        y += _gaussian(t, r_time - 0.035, -0.10, 0.018)
        y += _gaussian(t, r_time - 0.005, 0.66, 0.032)
        y += _gaussian(t, r_time + 0.025, 0.72, 0.034)
        y += _gaussian(t, r_time + 0.075, -0.42, 0.035)
        y += _gaussian(t, r_time + 0.300, 0.24, 0.090)
        return

    y += _gaussian(t, r_time - 0.200, 0.12, 0.035)
    y += _gaussian(t, r_time - 0.040, -0.15, 0.011)
    y += _gaussian(t, r_time, 1.00, 0.013)
    y += _gaussian(t, r_time + 0.042, -0.28, 0.016)
    t_amp = -0.34 if t_invert else 0.34
    y += _gaussian(t, r_time + 0.290, t_amp, 0.082)
    if st_shift:
        y += st_shift * _smooth_box(t, r_time + 0.065, r_time + 0.210, edge=0.010)


def _normal_rr_times(
    duration_s: float,
    bpm: float,
    rng: np.random.Generator,
    jitter_std: float = 0.012,
) -> list[float]:
    rr = 60.0 / bpm
    start = 0.45 + rng.uniform(-0.03, 0.05)
    times = []
    cur = start
    while cur < duration_s - 0.35:
        times.append(cur)
        cur += rr + rng.normal(0.0, jitter_std)
    return times


def generate_ecg(class_id: int, rng: np.random.Generator) -> np.ndarray:
    fs = FS["ecg"]
    duration = N_SAMPLES / fs
    t = np.arange(N_SAMPLES) / fs
    y = np.zeros(N_SAMPLES, dtype=np.float64)

    if class_id == 0:
        for r_time in _normal_rr_times(duration, 70.0 + rng.normal(0.0, 2.0), rng):
            _add_ecg_beat(y, t, r_time)
    elif class_id == 1:
        y += rng.uniform(0.045, 0.075) * np.sin(
            2.0 * np.pi * rng.uniform(6.0, 10.0) * t + rng.uniform(0.0, 2.0 * np.pi)
        )
        cur = 0.30 + rng.uniform(0.0, 0.20)
        while cur < duration - 0.25:
            cur += float(np.clip(rng.exponential(0.72), 0.34, 1.35))
            if cur < duration - 0.25:
                _add_ecg_beat(y, t, cur)
    elif class_id == 2:
        r_times = _normal_rr_times(duration, 72.0 + rng.normal(0.0, 3.0), rng)
        vpc_every = int(rng.integers(3, 5))
        skip_next_normal = False
        for i, r_time in enumerate(r_times):
            if skip_next_normal:
                skip_next_normal = False
                continue
            if i > 0 and i % vpc_every == 0:
                vpc_time = r_time - rng.uniform(0.20, 0.30)
                _add_ecg_beat(y, t, vpc_time, kind="vpc")
                skip_next_normal = True
            else:
                _add_ecg_beat(y, t, r_time)
    elif class_id == 3:
        for r_time in _normal_rr_times(duration, 66.0 + rng.normal(0.0, 2.0), rng):
            _add_ecg_beat(y, t, r_time, kind="lbbb")
    elif class_id == 4:
        st_shift = rng.choice([-1.0, 1.0]) * rng.uniform(0.14, 0.26)
        for r_time in _normal_rr_times(duration, 70.0 + rng.normal(0.0, 3.0), rng):
            _add_ecg_beat(y, t, r_time, st_shift=st_shift, t_invert=True)
    elif class_id == 5:
        y += rng.uniform(0.10, 0.16) * _sawtooth(5.0, t, phase=rng.uniform(0.0, 2.0 * np.pi))
        r_time = 0.48 + rng.uniform(-0.03, 0.03)
        while r_time < duration - 0.30:
            _add_ecg_beat(y, t, r_time)
            r_time += 0.600 + rng.normal(0.0, 0.006)
    else:
        raise ValueError(f"unknown ECG class {class_id}")

    y += 0.035 * np.sin(2.0 * np.pi * rng.uniform(0.18, 0.33) * t + rng.uniform(0.0, 2.0 * np.pi))
    y += 0.010 * rng.normal(0.0, 1.0, N_SAMPLES)
    return _quantize_adc(y, gain=380.0, limit=1900, rng=rng, dither_std=0.25)


def _eeg_background(
    t: np.ndarray,
    rng: np.random.Generator,
    alpha_hz: float = 10.0,
    alpha_uv: float = 40.0,
    theta_uv: float = 8.0,
    delta_uv: float = 6.0,
    beta_uv: float = 5.0,
    gamma_uv: float = 2.5,
) -> np.ndarray:
    y = np.zeros_like(t)
    bands = [
        (rng.uniform(1.0, 3.8), delta_uv),
        (rng.uniform(4.2, 7.4), theta_uv),
        (rng.normal(alpha_hz, 0.25), alpha_uv),
        (rng.uniform(14.0, 24.0), beta_uv),
        (rng.uniform(30.0, 42.0), gamma_uv),
    ]
    for freq, amp in bands:
        y += rng.uniform(0.75, 1.20) * amp * np.sin(2.0 * np.pi * freq * t + rng.uniform(0.0, 2.0 * np.pi))
    y *= 1.0 + 0.10 * np.sin(2.0 * np.pi * rng.uniform(0.08, 0.24) * t + rng.uniform(0.0, 2.0 * np.pi))
    y += 5.0 * _pink_noise(t.size, rng)
    return y


def _absence_spike_wave(t: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    period = 1.0 / 3.0
    wrapped = ((t + rng.uniform(0.0, period)) % period) - period / 2.0
    slow = rng.uniform(80.0, 115.0) * np.sin(2.0 * np.pi * 3.0 * t + rng.uniform(0.0, 2.0 * np.pi))
    spike = -rng.uniform(120.0, 190.0) * np.exp(-0.5 * (wrapped / rng.uniform(0.010, 0.018)) ** 2)
    after = rng.uniform(35.0, 55.0) * np.exp(-0.5 * ((wrapped - 0.045) / 0.030) ** 2)
    return slow + spike + after


def _tonic_clonic(t: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    y = np.zeros_like(t)
    tonic = t < 2.4
    clonic = (t >= 2.4) & (t < 6.0)
    post = t >= 6.0

    ramp = np.interp(t[tonic], [0.0, 2.4], [0.45, 1.0])
    y[tonic] = ramp * (
        65.0 * np.sin(2.0 * np.pi * rng.uniform(18.0, 26.0) * t[tonic])
        + 38.0 * np.sin(2.0 * np.pi * rng.uniform(32.0, 45.0) * t[tonic] + 0.7)
    )

    tc = t[clonic] - 2.4
    inst_freq = np.interp(tc, [0.0, 3.6], [5.5, 1.6])
    phase = 2.0 * np.pi * np.cumsum(inst_freq) / FS["eeg"]
    slow = 105.0 * np.sin(phase)
    spikes = np.zeros_like(tc)
    spike_times = np.cumsum(1.0 / np.linspace(5.5, 1.7, 16))
    if tc.size:
        spike_times = spike_times[spike_times < tc[-1]]
    else:
        spike_times = np.array([], dtype=np.float64)
    for s in spike_times:
        spikes += -150.0 * np.exp(-0.5 * ((tc - s) / 0.018) ** 2)
    y[clonic] = slow + spikes + 10.0 * rng.normal(0.0, 1.0, tc.size)

    y[post] = (
        75.0 * np.sin(2.0 * np.pi * rng.uniform(0.8, 1.6) * t[post] + rng.uniform(0.0, 2.0 * np.pi))
        + 8.0 * _pink_noise(np.count_nonzero(post), rng)
    )
    return y


def _mdd_pair(t: np.ndarray, rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
    alpha_phase = rng.uniform(0.0, 2.0 * np.pi)
    alpha_freq = rng.uniform(9.2, 10.8)
    shared = (
        7.0 * np.sin(2.0 * np.pi * rng.uniform(4.0, 7.0) * t + rng.uniform(0.0, 2.0 * np.pi))
        + 4.0 * np.sin(2.0 * np.pi * rng.uniform(15.0, 23.0) * t + rng.uniform(0.0, 2.0 * np.pi))
        + 4.5 * _pink_noise(t.size, rng)
    )
    f4_alpha = rng.uniform(26.0, 38.0) * np.sin(2.0 * np.pi * alpha_freq * t + alpha_phase)
    f3_alpha = 1.8 * f4_alpha
    f3 = shared + f3_alpha + 3.0 * rng.normal(0.0, 1.0, t.size)
    f4 = shared + f4_alpha + 3.0 * rng.normal(0.0, 1.0, t.size)
    return f3, f4


def generate_eeg(class_id: int, rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
    fs = FS["eeg"]
    t = np.arange(N_SAMPLES) / fs

    if class_id == 0:
        f3 = _eeg_background(t, rng, alpha_hz=10.0, alpha_uv=40.0)
        f4 = _eeg_background(t, rng, alpha_hz=10.0, alpha_uv=38.0)
    elif class_id == 1:
        bg = 0.25 * _eeg_background(t, rng, alpha_hz=10.0, alpha_uv=25.0)
        ictal = _absence_spike_wave(t, rng)
        mask = _smooth_box(t, rng.uniform(0.35, 0.70), rng.uniform(7.25, 7.80), edge=0.05)
        f3 = (1.0 - mask) * bg + mask * ictal + 7.0 * rng.normal(0.0, 1.0, t.size)
        f4 = (1.0 - mask) * bg + mask * (0.95 * ictal) + 7.0 * rng.normal(0.0, 1.0, t.size)
    elif class_id == 2:
        f3 = _tonic_clonic(t, rng)
        f4 = 0.95 * f3 + 8.0 * rng.normal(0.0, 1.0, t.size)
    elif class_id == 3:
        f3 = _eeg_background(t, rng, alpha_hz=8.0, alpha_uv=14.0, theta_uv=26.0, delta_uv=25.0, beta_uv=2.5)
        f4 = _eeg_background(t, rng, alpha_hz=8.1, alpha_uv=13.0, theta_uv=25.0, delta_uv=24.0, beta_uv=2.5)
    elif class_id == 4:
        f3, f4 = _mdd_pair(t, rng)
    elif class_id == 5:
        base3 = _eeg_background(t, rng, alpha_hz=10.0, alpha_uv=32.0, beta_uv=15.0, gamma_uv=10.0)
        base4 = _eeg_background(t, rng, alpha_hz=10.0, alpha_uv=31.0, beta_uv=15.0, gamma_uv=10.0)
        hyper = 2.0 * (9.0 * _band_limited_noise(t.size, fs, 18.0, 48.0, rng))
        f3 = base3 + hyper
        f4 = base4 + 0.95 * hyper + 3.0 * rng.normal(0.0, 1.0, t.size)
    else:
        raise ValueError(f"unknown EEG class {class_id}")

    q_f3 = _quantize_adc(f3, gain=2.25, limit=1800, rng=rng, dither_std=0.20)
    q_f4 = _quantize_adc(f4, gain=2.25, limit=1800, rng=rng, dither_std=0.20)
    pair = np.stack([q_f3, q_f4], axis=0)
    return q_f3, pair


GENERATORS: dict[str, Callable[[int, np.random.Generator], np.ndarray | tuple[np.ndarray, np.ndarray]]] = {
    "emg": generate_emg,
    "ecg": generate_ecg,
    "eeg": generate_eeg,
}


def _split_indices(n: int, rng: np.random.Generator) -> dict[str, np.ndarray]:
    order = rng.permutation(n)
    n_train = int(n * SPLIT_RATIOS["train"])
    n_val = int(n * SPLIT_RATIOS["val"])
    return {
        "train": order[:n_train],
        "val": order[n_train : n_train + n_val],
        "test": order[n_train + n_val :],
    }


def _save_split(
    output_dir: Path,
    modality: str,
    split: str,
    x_items: list[np.ndarray],
    y_items: list[int],
    rng: np.random.Generator,
    aux_items: list[np.ndarray] | None = None,
) -> dict[str, object]:
    if x_items:
        x = np.stack(x_items).astype(np.int16)
    else:
        x = np.empty((0, N_SAMPLES), dtype=np.int16)
    y = np.asarray(y_items, dtype=np.uint8)
    order = rng.permutation(y.size)
    x = x[order]
    y = y[order]
    x_path = output_dir / f"{modality}_{split}_x.npy"
    y_path = output_dir / f"{modality}_{split}_y.npy"
    np.save(x_path, x)
    np.save(y_path, y)

    info: dict[str, object] = {
        "x": x_path.name,
        "y": y_path.name,
        "x_shape": list(x.shape),
        "y_shape": list(y.shape),
    }
    if aux_items is not None:
        if aux_items:
            aux = np.stack(aux_items).astype(np.int16)[order]
        else:
            aux = np.empty((0, 2, N_SAMPLES), dtype=np.int16)
        aux_path = output_dir / f"{modality}_{split}_x_f3f4.npy"
        np.save(aux_path, aux)
        info["aux_f3f4"] = aux_path.name
        info["aux_f3f4_shape"] = list(aux.shape)
    return info


def generate_modality(
    modality: str,
    samples_per_class: int,
    output_dir: Path,
    rng: np.random.Generator,
) -> dict[str, object]:
    split_x: dict[str, list[np.ndarray]] = {name: [] for name in SPLIT_RATIOS}
    split_y: dict[str, list[int]] = {name: [] for name in SPLIT_RATIOS}
    split_aux: dict[str, list[np.ndarray]] | None = {name: [] for name in SPLIT_RATIOS} if modality == "eeg" else None

    generator = GENERATORS[modality]
    for class_id, class_name in enumerate(CLASS_NAMES[modality]):
        print(f"[{modality.upper()}] class {class_id}: {class_name}")
        class_x: list[np.ndarray] = []
        class_aux: list[np.ndarray] = []
        for _ in range(samples_per_class):
            generated = generator(class_id, rng)
            if modality == "eeg":
                x, pair = generated  # type: ignore[misc]
                class_x.append(x)
                class_aux.append(pair)
            else:
                class_x.append(generated)  # type: ignore[arg-type]

        for split, indices in _split_indices(samples_per_class, rng).items():
            for idx in indices:
                split_x[split].append(class_x[int(idx)])
                split_y[split].append(class_id)
                if split_aux is not None:
                    split_aux[split].append(class_aux[int(idx)])

    split_info = {}
    for split in SPLIT_RATIOS:
        split_info[split] = _save_split(
            output_dir,
            modality,
            split,
            split_x[split],
            split_y[split],
            rng,
            split_aux[split] if split_aux is not None else None,
        )

    return {
        "fs_hz": FS[modality],
        "n_samples": N_SAMPLES,
        "samples_per_class": samples_per_class,
        "classes": CLASS_NAMES[modality],
        "splits": split_info,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "dataset",
        help="Directory for generated .npy files.",
    )
    parser.add_argument(
        "--samples-per-class",
        type=int,
        default=1000,
        help="Number of windows to generate for each class and modality.",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=20260609,
        help="Random seed for reproducible synthetic data.",
    )
    parser.add_argument(
        "--modalities",
        nargs="+",
        choices=sorted(GENERATORS),
        default=["eeg", "ecg", "emg"],
        help="Modalities to generate.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.samples_per_class < 1:
        raise ValueError("--samples-per-class must be positive")

    args.output_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(args.seed)

    metadata: dict[str, object] = {
        "seed": args.seed,
        "split_ratios": SPLIT_RATIOS,
        "modalities": {},
        "notes": [
            "Primary *_x.npy arrays are raw int16 windows shaped (N, 2048).",
            "EEG also saves *_x_f3f4.npy shaped (N, 2, 2048) for the F3/F4 MDD asymmetry simulation.",
            "Spectrograms are intentionally not precomputed; use preprocess/stft_transform.py in the loader.",
        ],
    }

    for modality in args.modalities:
        metadata["modalities"][modality] = generate_modality(
            modality,
            args.samples_per_class,
            args.output_dir,
            rng,
        )

    metadata_path = args.output_dir / "dataset_metadata.json"
    metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    print(f"Wrote metadata: {metadata_path}")


if __name__ == "__main__":
    main()
