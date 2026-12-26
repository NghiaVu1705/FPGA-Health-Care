"""Bit-exact software model of the hardware STFT + Tap-1/Tap-2 signal-quality front-end.

Mirrors ``rtl/dsp/stft_top.v`` and ``rtl/dsp/fft_radix2_64.v`` bit-for-bit:
every integer truncation, two's-complement wrap, arithmetic right shift, and
LUT lookup present in the RTL is reproduced here so training spectrograms and
signal-quality CSR values match the FPGA byte-for-byte at run time.

Pipeline (per 2048-sample frame):
  - Tap 1 (raw waveform): 2048 signed int16 samples preserved verbatim for the
    1D Multi-Scale TCN + Bi-MinGRU branch of BioTF-MinGRU.
  - Signal-Quality Hardware Accumulators:
      abs_s          = (s == -32768) ? 32767 : abs(s)
      raw_mav_counts = (sum_{n=0..2047} abs_s[n]) >> 11            (uint16)
      adc_rail_count = count_{n=0..2047} (s <= -2047 or s >= 2046) (0..2048)
  - Tap 2 (32 hops x 64 non-overlapping samples -> 32x32 uint8 spectrogram):
      Hamming window:  w[n] = (x[n] * ham[n]) >>> 8                (int16)
      FFT 64-pt DIT:   block-floating point, >>>1 per stage,
                       twiddle Q1.14, butterfly product >>>14 (bits[45:14])
      magnitude:       alpha-max-beta-min, mag[k] = max + (min >> 1) (k=0..31)
      AC peak & shift: max_ac = max_{k=1..31} mag[k] (excludes DC bin 0)
                       sh_ac  = norm_shift(max_ac) in 0..25
      AC bins 1..31:   spec[h, k] = SQRT_LUT[min(127, mag[k] >> sh_ac)]
      Col 0 log2-gain: msb_pos    = highest set bit pos+1 of max_ac[24:0] (0..25)
                       spec[h, 0] = min(127, msb_pos * 5)
      AC energy CSR:   spec_ac_mean_q4 = (sum_{h=0..31, k=1..31} spec[h, k]) >> 6
"""

from __future__ import annotations

import hashlib
import math
from pathlib import Path

import numpy as np

# ── Geometry & contract constants (locked with stft_top.v) ────────────────────
WINDOW = 64                # FFT / hop length
HOPS = 32                  # time rows
BINS = 32                  # frequency columns kept (0..31 of the 64-pt FFT)
N_SAMPLES = HOPS * WINDOW  # 2048
IMPLEMENTATION_VERSION = "stft64-aclog"

# Exact 128-entry integer square-root compression LUT: floor(sqrt(v * 127) + 0.5)
SQRT_LUT: tuple[int, ...] = tuple(
    int(math.floor(math.sqrt(v * 127.0) + 0.5)) for v in range(128)
)
_SQRT_LUT_NP = np.array(SQRT_LUT, dtype=np.uint8)

# Default ROM locations (the very same files the RTL/IP load).
_RTL_BSRAM = Path(__file__).resolve().parents[2] / "rtl" / "roms"
HAMMING_HEX = _RTL_BSRAM / "hamming_coeff_rom.hex"
TWIDDLE_HEX = _RTL_BSRAM / "fft_twiddle_rom.hex"


class SpectrogramArray(np.ndarray):
    """32x32 uint8 spectrogram carrying Tap-1 ``raw_samples`` and ``signal_stats``."""

    raw_samples: np.ndarray | None
    signal_stats: dict[str, int] | None

    def __new__(
        cls,
        spec_u8: np.ndarray,
        raw_samples: np.ndarray | None = None,
        signal_stats: dict[str, int] | None = None,
    ) -> "SpectrogramArray":
        obj = np.asarray(spec_u8, dtype=np.uint8).view(cls)
        obj.raw_samples = raw_samples
        obj.signal_stats = signal_stats
        return obj

    def __array_finalize__(self, obj) -> None:
        if obj is None:
            return
        self.raw_samples = getattr(obj, "raw_samples", None)
        self.signal_stats = getattr(obj, "signal_stats", None)


# ── Fixed-width integer helpers (two's-complement wrap, arithmetic shift) ─────
def to_int16(value: int) -> int:
    value &= 0xFFFF
    return value - 0x10000 if value & 0x8000 else value


def to_int32(value: int) -> int:
    value &= 0xFFFFFFFF
    return value - 0x100000000 if value & 0x80000000 else value


def _wrap_int16_np(arr: np.ndarray) -> np.ndarray:
    u = (arr.astype(np.int64) + 0x8000) & 0xFFFF
    return (u - 0x8000).astype(np.int16)


def _wrap_int32_np(arr: np.ndarray) -> np.ndarray:
    u = (arr.astype(np.int64) + 0x80000000) & 0xFFFFFFFF
    return (u - 0x80000000).astype(np.int64)


def norm_shift(value: int) -> int:
    """Smallest right shift in 0..25 that makes a full-width magnitude fit in 7 bits."""
    shift = 0
    while shift < 25 and value > (127 << shift):
        shift += 1
    return shift


def msb_pos_25(max_ac: int) -> int:
    """Position + 1 of highest set bit in ``max_ac[24:0]`` (saturated to 25 if >= 2^24)."""
    if max_ac <= 0:
        return 0
    if max_ac >= (1 << 24):
        return 25
    return int(max_ac).bit_length()


def _bit_rev6(x: int) -> int:
    """6-bit reversal: {x[0],x[1],x[2],x[3],x[4],x[5]} (matches fft_radix2_64.v)."""
    r = 0
    for i in range(6):
        r = (r << 1) | ((x >> i) & 1)
    return r


def _slice_45_14(v: int) -> int:
    """Extract bits [45:14] of a 64-bit two's-complement value as signed int32."""
    u = v & 0xFFFFFFFFFFFFFFFF
    return to_int32((u >> 14) & 0xFFFFFFFF)


_BITREV = [_bit_rev6(n) for n in range(WINDOW)]
_BITREV_NP = np.array(_BITREV, dtype=np.int64)


# ── ROM loading ───────────────────────────────────────────────────────────────
def _read_hex_words(path: Path) -> list[int]:
    return [int(line.strip(), 16) for line in path.read_text().splitlines() if line.strip()]


def load_roms(hamming_path: Path = HAMMING_HEX, twiddle_path: Path = TWIDDLE_HEX):
    """Return (hamming[64] uint8, twiddle[32] uint32) read from the RTL ROMs."""
    hamming = _read_hex_words(hamming_path)
    twiddle = _read_hex_words(twiddle_path)
    if len(hamming) != WINDOW:
        raise ValueError(f"hamming ROM has {len(hamming)} entries, expected {WINDOW}")
    if len(twiddle) != 32:
        raise ValueError(f"twiddle ROM has {len(twiddle)} entries, expected {32}")
    return hamming, twiddle


def cache_fingerprint(
    hamming_path: Path = HAMMING_HEX,
    twiddle_path: Path = TWIDDLE_HEX,
) -> str:
    """Stable identity for cached spectrograms and exported checkpoints."""
    digest = hashlib.sha256(IMPLEMENTATION_VERSION.encode("ascii"))
    digest.update(bytes(SQRT_LUT))
    digest.update(hamming_path.read_bytes())
    digest.update(twiddle_path.read_bytes())
    return digest.hexdigest()


# ── Stage 1: Hamming window ───────────────────────────────────────────────────
def hamming_window(hop: list[int], hamming: list[int]) -> list[int]:
    """Apply Q0.8 Hamming coefficients with a full-width product then ``>>>8``."""
    return [to_int16((int(hop[n]) * int(hamming[n])) >> 8) for n in range(WINDOW)]


# ── Stage 2: 64-point radix-2 DIT FFT (integer, block-floating point) ─────────
def fft64(windowed: list[int], twiddle: list[int]) -> tuple[list[int], list[int]]:
    """Return a radix-2 DIT 64-point FFT, bit-exact with fft_radix2_64.v."""
    re = [0] * WINDOW
    im = [0] * WINDOW
    for n in range(WINDOW):
        re[_BITREV[n]] = to_int32(windowed[n])

    for stage in range(6):
        stride = 1 << stage
        groups = 32 >> stage
        tw_step = 32 >> stage
        for g in range(groups):
            group_base = g << (stage + 1)
            for pair in range(stride):
                a_idx = group_base + pair
                b_idx = a_idx + stride
                tw_k = (pair * tw_step) & 0x1F

                w = twiddle[tw_k]
                w_re = to_int16(w & 0xFFFF)
                w_im = to_int16((w >> 16) & 0xFFFF)

                a_re, a_im = re[a_idx], im[a_idx]
                b_re, b_im = re[b_idx], im[b_idx]

                t_re = _slice_45_14(b_re * w_re - b_im * w_im)
                t_im = _slice_45_14(b_re * w_im + b_im * w_re)

                re[a_idx] = to_int32(to_int32(a_re + t_re) >> 1)
                im[a_idx] = to_int32(to_int32(a_im + t_im) >> 1)
                re[b_idx] = to_int32(to_int32(a_re - t_re) >> 1)
                im[b_idx] = to_int32(to_int32(a_im - t_im) >> 1)

    return re, im


# ── Stage 3: AC-Sqrt LUT + Col-0 Hop Log2-Gain (one hop row) ──────────────────
def magnitude_row(re: list[int], im: list[int]) -> list[int]:
    """Alpha-max-beta-min over bins 0..31, AC-only norm_shift, SQRT_LUT, and col-0 log2-gain."""
    magnitudes = [0] * BINS
    for k in range(BINS):
        a = abs(re[k])
        b = abs(im[k])
        mx, mn = (a, b) if a >= b else (b, a)
        magnitudes[k] = (mx + (mn >> 1)) & 0xFFFFFFFF

    max_ac = 0
    for k in range(1, BINS):
        if magnitudes[k] > max_ac:
            max_ac = magnitudes[k]

    sh_ac = norm_shift(max_ac)
    msb_pos = msb_pos_25(max_ac)
    col0 = msb_pos * 5
    row = [127 if col0 > 127 else col0] + [0] * (BINS - 1)
    for k in range(1, BINS):
        tmp = magnitudes[k] >> sh_ac
        v_k = 127 if tmp > 127 else tmp
        row[k] = SQRT_LUT[v_k]
    return row


def signal_quality_stats(samples, spec: np.ndarray | None = None) -> dict[str, int]:
    """Compute exact hardware frame signal-quality & clipping CSR statistics."""
    arr = _wrap_int16_np(np.asarray(samples).reshape(-1))
    if arr.shape[0] != N_SAMPLES:
        raise ValueError(f"expected {N_SAMPLES} samples, got {arr.shape[0]}")
    s32 = arr.astype(np.int32)
    abs_s = np.where(s32 == -32768, 32767, np.abs(s32)).astype(np.int64)
    raw_mav_counts = int(int(abs_s.sum()) >> 11) & 0xFFFF
    adc_rail_count = int(np.sum((s32 <= -2047) | (s32 >= 2046))) & 0xFFF
    if spec is not None:
        sp = np.asarray(spec, dtype=np.int64)
        spec_ac_mean_q4 = int(int(sp[:, 1:BINS].sum()) >> 6) & 0xFFFF
    else:
        spec_ac_mean_q4 = 0
    reg_sig_energy = ((raw_mav_counts & 0xFFFF) << 16) | (spec_ac_mean_q4 & 0xFFFF)
    return {
        "raw_mav_counts": raw_mav_counts,
        "adc_rail_count": adc_rail_count,
        "spec_ac_mean_q4": spec_ac_mean_q4,
        "reg_sig_energy": reg_sig_energy,
    }


def spectrogram_batch(samples_batch: np.ndarray, hamming=None, twiddle=None) -> np.ndarray:
    """Vectorized bit-exact integer STFT for ``(N, 2048)`` samples -> ``(N, 32, 32)`` uint8."""
    if hamming is None or twiddle is None:
        hamming, twiddle = load_roms()
    x = np.asarray(samples_batch)
    if x.ndim != 2 or x.shape[1] != N_SAMPLES:
        raise ValueError(f"expected (N, {N_SAMPLES}) array, got {x.shape}")
    n = x.shape[0]
    if n == 0:
        return np.empty((0, HOPS, BINS), dtype=np.uint8)

    samp_i16 = _wrap_int16_np(x)
    hops = samp_i16.astype(np.int64).reshape(n * HOPS, WINDOW)
    ham_arr = np.asarray(hamming, dtype=np.int64)[None, :]
    win = _wrap_int16_np((hops * ham_arr) >> 8).astype(np.int64)

    # Bit-reversal load into signed int32 accumulators (stored in int64)
    re = np.empty((n * HOPS, WINDOW), dtype=np.int64)
    re[:, _BITREV_NP] = win
    im = np.zeros((n * HOPS, WINDOW), dtype=np.int64)

    tw_re_all = np.array([to_int16(w & 0xFFFF) for w in twiddle], dtype=np.int64)
    tw_im_all = np.array([to_int16((w >> 16) & 0xFFFF) for w in twiddle], dtype=np.int64)

    for stage in range(6):
        stride = 1 << stage
        groups = 32 >> stage
        tw_step = 32 >> stage
        pairs = np.arange(stride, dtype=np.int64)
        tw_idx = (pairs * tw_step) & 0x1F
        w_re = tw_re_all[tw_idx][None, None, :]  # (1, 1, stride)
        w_im = tw_im_all[tw_idx][None, None, :]

        re_g = re.reshape(n * HOPS, groups, 2, stride)
        im_g = im.reshape(n * HOPS, groups, 2, stride)
        a_re = re_g[:, :, 0, :].copy()
        b_re = re_g[:, :, 1, :].copy()
        a_im = im_g[:, :, 0, :].copy()
        b_im = im_g[:, :, 1, :].copy()

        t_re = _wrap_int32_np((b_re * w_re - b_im * w_im) >> 14)
        t_im = _wrap_int32_np((b_re * w_im + b_im * w_re) >> 14)

        re_g[:, :, 0, :] = _wrap_int32_np(a_re + t_re) >> 1
        im_g[:, :, 0, :] = _wrap_int32_np(a_im + t_im) >> 1
        re_g[:, :, 1, :] = _wrap_int32_np(a_re - t_re) >> 1
        im_g[:, :, 1, :] = _wrap_int32_np(a_im - t_im) >> 1

    a = np.abs(re[:, :BINS])
    b = np.abs(im[:, :BINS])
    mx = np.maximum(a, b)
    mn = np.minimum(a, b)
    mag = (mx + (mn >> 1)) & 0xFFFFFFFF  # (N*32, 32)

    ac_mag = mag[:, 1:BINS]
    max_ac = ac_mag.max(axis=1)  # (N*32,)
    sh_ac = np.zeros_like(max_ac, dtype=np.int64)
    for s in range(25):
        sh_ac = np.where(max_ac > (127 << s), s + 1, sh_ac)

    v_ac = np.minimum(127, ac_mag >> sh_ac[:, None]).astype(np.int64)
    ac_spec = _SQRT_LUT_NP[v_ac]  # (N*32, 31)

    msb_pos = np.zeros_like(max_ac, dtype=np.int64)
    for bit in range(25):
        msb_pos = np.where(max_ac >= (1 << bit), bit + 1, msb_pos)
    col0 = np.minimum(127, msb_pos * 5).astype(np.uint8)

    out = np.empty((n * HOPS, BINS), dtype=np.uint8)
    out[:, 0] = col0
    out[:, 1:BINS] = ac_spec
    return out.reshape(n, HOPS, BINS)


# ── Top level ─────────────────────────────────────────────────────────────────
def spectrogram(samples, hamming=None, twiddle=None) -> SpectrogramArray:
    """2048 int16 samples -> 32x32 uint8 SpectrogramArray (bit-exact with RTL).

    Carries ``.raw_samples`` (2048 int16) and ``.signal_stats`` so dual-branch
    ``cnn_forward(spec, params)`` receives both Tap-1 raw waveform and Tap-2
    spectrogram transparently.
    """
    if hamming is None or twiddle is None:
        hamming, twiddle = load_roms()

    arr = np.asarray(samples).reshape(-1)
    if arr.shape[0] != N_SAMPLES:
        raise ValueError(f"expected {N_SAMPLES} samples, got {arr.shape[0]}")
    raw_i16 = _wrap_int16_np(arr)
    samp = raw_i16.tolist()

    spec = np.zeros((HOPS, BINS), dtype=np.uint8)
    for h in range(HOPS):
        hop = samp[h * WINDOW : (h + 1) * WINDOW]
        windowed = hamming_window(hop, hamming)
        re, im = fft64(windowed, twiddle)
        spec[h, :] = magnitude_row(re, im)
    stats = signal_quality_stats(raw_i16, spec)
    return SpectrogramArray(spec, raw_samples=raw_i16, signal_stats=stats)


def quantize_to_int16(signal, full_scale: float | None = None, gain: float = 1.0):
    """Convert a float 1-D signal to int16 the way an ADC front-end would."""
    x = np.asarray(signal, dtype=np.float64).reshape(-1)
    if full_scale is not None and full_scale > 0:
        x = x * (32767.0 / full_scale)
    else:
        x = x * gain
    x = np.rint(x)
    x = np.clip(x, -32768, 32767)
    return x.astype(np.int16)


if __name__ == "__main__":
    ham, tw = load_roms()
    n = np.arange(N_SAMPLES)
    sine = np.rint(1200.0 * np.sin(2.0 * np.pi * 8 * n / WINDOW)).astype(np.int16)
    spec = spectrogram(sine, ham, tw)
    print("spectrogram shape:", spec.shape, "dtype:", spec.dtype)
    print("row 0 :", list(int(v) for v in spec[0]))
    print("peak AC bin row 0:", 1 + int(np.argmax(spec[0, 1:])), "(expected 8)")
    print("signal_stats:", spec.signal_stats)
