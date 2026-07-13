"""Bit-exact software model of the hardware STFT front-end.

This mirrors ``rtl/healthcare_core/stft/stft_top.v`` and
``rtl/healthcare_core/stft/fft_radix2_64.v`` *exactly* — every integer
truncation, arithmetic shift and saturation present in the RTL is reproduced
here so the spectrogram a model trains on is byte-identical to what the FPGA
produces at run time.

Pipeline (per 2048-sample window):
    2048 int16 samples -> 32 hops x 64 samples (non-overlapping)
    each hop:
        Hamming window:  w[n] = (x[n] * ham[n]) >>> 8         (25-bit product)
        FFT 64-pt DIT:   block-floating point, >>>1 per stage,
                         twiddle Q1.14, butterfly product >>>14 (bits[45:14])
        magnitude:       alpha-max-beta-min, mag = max + (min>>1)
        normalise:       sh = norm_shift(max_full_mag over 32 bins)
                         spec = min(127, full_mag >> sh)
    -> 32x32 uint8 spectrogram (row = time/hop, col = frequency/bin)

The implementation deliberately keeps full precision until each documented
fixed-point scaling point. Bit-exactness is verified against the RTL by
``verification/tests/subsystem/test_stft_parity.py``; numerical sanity against
SciPy is checked independently by ``test_stft_top.py``.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np

# ── Geometry (fixed by hardware) ──────────────────────────────────────────────
WINDOW = 64          # FFT / hop length
HOPS = 32            # time rows
BINS = 32            # frequency columns kept (0..31 of the 64-pt FFT)
N_SAMPLES = HOPS * WINDOW  # 2048
IMPLEMENTATION_VERSION = "stft64-corrected-v2"

# Default ROM locations (the very same files the RTL/IP load).
_RTL_BSRAM = Path(__file__).resolve().parents[2] / "rtl" / "gowin_bsram"
HAMMING_HEX = _RTL_BSRAM / "hamming_coeff_rom.hex"
TWIDDLE_HEX = _RTL_BSRAM / "fft_twiddle_rom.hex"


# ── Fixed-width integer helpers (two's-complement wrap, arithmetic shift) ─────
def to_int16(value: int) -> int:
    value &= 0xFFFF
    return value - 0x10000 if value & 0x8000 else value


def to_int32(value: int) -> int:
    value &= 0xFFFFFFFF
    return value - 0x100000000 if value & 0x80000000 else value


def norm_shift(value: int) -> int:
    """Smallest right shift that makes a full-width magnitude fit in 7 bits."""
    shift = 0
    while shift < 25 and value > (127 << shift):
        shift += 1
    return shift


def _bit_rev6(x: int) -> int:
    """6-bit reversal: {x[0],x[1],x[2],x[3],x[4],x[5]} (matches fft_radix2_64.v)."""
    r = 0
    for i in range(6):
        r = (r << 1) | ((x >> i) & 1)
    return r


def _slice_45_14(v: int) -> int:
    """Extract bits [45:14] of a 64-bit two's-complement value as signed int32.

    Matches ``t_re_full_w[45:14]`` in fft_radix2_64.v (butterfly product >>>14,
    then truncated/wrapped into the signed [31:0] temp register).
    """
    u = v & 0xFFFFFFFFFFFFFFFF
    return to_int32((u >> 14) & 0xFFFFFFFF)


# Precompute the bit-reversal permutation once.
_BITREV = [_bit_rev6(n) for n in range(WINDOW)]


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
        raise ValueError(f"twiddle ROM has {len(twiddle)} entries, expected 32")
    return hamming, twiddle


def cache_fingerprint(
    hamming_path: Path = HAMMING_HEX,
    twiddle_path: Path = TWIDDLE_HEX,
) -> str:
    """Stable identity for cached spectrograms and exported checkpoints."""
    digest = hashlib.sha256(IMPLEMENTATION_VERSION.encode("ascii"))
    digest.update(hamming_path.read_bytes())
    digest.update(twiddle_path.read_bytes())
    return digest.hexdigest()


# ── Stage 1: Hamming window ───────────────────────────────────────────────────
def hamming_window(hop: list[int], hamming: list[int]) -> list[int]:
    """Apply Q0.8 Hamming coefficients with a full-width product.

    The mathematical range after ``>>>8`` fits int16, so only the final result
    is converted to two's-complement int16; the product is never wrapped first.
    """
    return [to_int16((int(hop[n]) * int(hamming[n])) >> 8) for n in range(WINDOW)]


# ── Stage 2: 64-point radix-2 DIT FFT (integer, block-floating point) ─────────
def fft64(windowed: list[int], twiddle: list[int]) -> tuple[list[int], list[int]]:
    """Return a radix-2 DIT 64-point FFT, bit-exact with the corrected RTL."""
    re = [0] * WINDOW
    im = [0] * WINDOW
    for n in range(WINDOW):
        re[_BITREV[n]] = to_int32(windowed[n])   # int16->int32
        # im stays 0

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

                # complex multiply b * w, products are full-width then >>>14
                t_re = _slice_45_14(b_re * w_re - b_im * w_im)
                t_im = _slice_45_14(b_re * w_im + b_im * w_re)

                # butterfly: the sum wraps to int32 BEFORE the per-stage >>>1
                # (RTL adds two signed[31:0] regs, which wraps, then shifts).
                re[a_idx] = to_int32(to_int32(a_re + t_re) >> 1)
                im[a_idx] = to_int32(to_int32(a_im + t_im) >> 1)
                re[b_idx] = to_int32(to_int32(a_re - t_re) >> 1)
                im[b_idx] = to_int32(to_int32(a_im - t_im) >> 1)

    return re, im


# ── Stage 3: magnitude + normalise (one hop row) ─────────────────────────────
def magnitude_row(re: list[int], im: list[int]) -> list[int]:
    """Alpha-max-beta-min over bins 0..31, then full-width normalisation."""
    magnitudes = [0] * BINS
    max_mag = 0
    for k in range(BINS):
        a = abs(re[k])
        b = abs(im[k])
        mx, mn = (a, b) if a >= b else (b, a)
        m = (mx + (mn >> 1)) & 0xFFFFFFFF
        magnitudes[k] = m
        if m > max_mag:
            max_mag = m

    sh = norm_shift(max_mag)
    row = [0] * BINS
    for k in range(BINS):
        tmp = magnitudes[k] >> sh
        row[k] = 127 if tmp > 127 else tmp
    return row


# ── Top level ─────────────────────────────────────────────────────────────────
def spectrogram(samples, hamming=None, twiddle=None) -> np.ndarray:
    """2048 int16 samples -> 32x32 uint8 spectrogram (bit-exact with RTL).

    ``samples`` may be any integer-valued sequence; values are wrapped to int16
    exactly as the hardware ``sample_in`` port would.
    """
    if hamming is None or twiddle is None:
        hamming, twiddle = load_roms()

    arr = np.asarray(samples).reshape(-1)
    if arr.shape[0] != N_SAMPLES:
        raise ValueError(f"expected {N_SAMPLES} samples, got {arr.shape[0]}")
    samp = [to_int16(int(v)) for v in arr]

    spec = np.zeros((HOPS, BINS), dtype=np.uint8)
    for h in range(HOPS):
        hop = samp[h * WINDOW:(h + 1) * WINDOW]
        windowed = hamming_window(hop, hamming)
        re, im = fft64(windowed, twiddle)
        spec[h, :] = magnitude_row(re, im)
    return spec


def quantize_to_int16(signal, full_scale: float | None = None, gain: float = 1.0):
    """Convert a float 1-D signal to int16 the way an ADC front-end would.

    If ``full_scale`` is given, the signal is scaled so that ``full_scale`` maps
    to 32767 (peak-normalising per record is the caller's choice); otherwise the
    signal is multiplied by ``gain`` and rounded.  Values saturate at int16.
    """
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
    sine = np.rint(12000.0 * np.sin(2.0 * np.pi * 8 * n / WINDOW)).astype(np.int16)
    spec = spectrogram(sine, ham, tw)
    print("spectrogram shape:", spec.shape, "dtype:", spec.dtype)
    print("row 0 :", list(int(v) for v in spec[0]))
    print("peak bin row 0:", int(np.argmax(spec[0])), "(expected 8)")
    print("max value:", int(spec.max()), " mean:", round(float(spec.mean()), 2))
