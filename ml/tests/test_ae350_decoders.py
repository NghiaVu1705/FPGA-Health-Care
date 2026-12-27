"""Unit tests for AE350 co-processors (Pan-Tompkins, Causal RMS Norm, ECG MLP, EEG GRU/BiGRU, EMG Ridge)
and 4-ch HardwareBioTFMinGRU bit-exact parity."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

SOFTWARE = Path(__file__).resolve().parents[1]
if str(SOFTWARE) not in sys.path:
    sys.path.insert(0, str(SOFTWARE))

torch = pytest.importorskip("torch")

from common.ae350_decoders import (  # noqa: E402
    causal_night_rms_normalize,
    ecg_fusion_mlp_numpy,
    eeg_seq_gru_numpy,
    fit_emg_online_user,
    pan_tompkins_features,
    predict_emg_online_user,
    quantize_matrix_int8_per_row,
    train_ecg_ae350_fusion,
    train_eeg_ae350_decoders,
)
from common.cnn_reference import cnn_forward  # noqa: E402
from common.weight_image import (  # noqa: E402
    CnnParams,
    FIXED_LAYERS,
    LAYER_NAMES,
    MODE_IN_CH_4CH,
    STEM_4CH_SHAPE,
    decode_weight_image,
    encode_weight_image,
)
from training.hardware_finetune import HardwareBioTFMinGRU  # noqa: E402


def test_hardware_4ch_bit_exact_random_tile() -> None:
    """HardwareBioTFMinGRU in 4-ch mode_in_ch=2 + ch_pool_2d=True must match cnn_forward bit-for-bit."""
    rng = np.random.default_rng(20261226)
    kw_w = {f"{n}_w": rng.integers(-64, 65, size=sh, dtype=np.int8) for n, sh, _ in FIXED_LAYERS}
    kw_w["fc2_w"] = rng.integers(-64, 65, size=(6, 48), dtype=np.int8)
    kw_b = {f"{n}_b": rng.integers(-100000, 100000, size=(bl,), dtype=np.int32) for n, _, bl in FIXED_LAYERS}
    kw_b["fc2_b"] = rng.integers(-100000, 100000, size=(6,), dtype=np.int32)
    kw_s = {f"shift_{n}": int(rng.integers(5, 14)) for n in LAYER_NAMES}
    kw_s["shift_stem_k3"] = kw_s["shift_stem_k7"]
    params = CnnParams(
        **kw_w,
        **kw_b,
        **kw_s,
        mode_in_ch=MODE_IN_CH_4CH,
        ch_pool_2d=True,
        stem_g0_w=rng.integers(-64, 65, size=STEM_4CH_SHAPE, dtype=np.int8),
        stem_g1_w=rng.integers(-64, 65, size=STEM_4CH_SHAPE, dtype=np.int8),
    )
    rt = decode_weight_image(encode_weight_image(params), 6)
    hw = HardwareBioTFMinGRU(rt).eval()
    raw = rng.integers(-2048, 2048, size=(4, 2048), dtype=np.int16)
    spec = rng.integers(0, 128, size=(4, 32, 32), dtype=np.uint8)
    with torch.no_grad():
        lg_t, fc1_t = hw(
            torch.from_numpy(raw.astype(np.float32)).unsqueeze(1),
            torch.from_numpy(spec.astype(np.float32)).unsqueeze(1),
            return_fc1=True,
        )
    for i in range(4):
        ref = cnn_forward(spec[i], rt, raw_samples=raw[i])
        np.testing.assert_array_equal(fc1_t[i].numpy().astype(np.uint8), ref["fc1"])
        np.testing.assert_array_equal(lg_t[i].numpy().astype(np.int8), ref["logits"])
    # Round-trip through to_params() must preserve identical binary tile
    assert encode_weight_image(hw.to_params()) == encode_weight_image(rt)


def test_pan_tompkins_synthetic_heart_rate_and_flatline() -> None:
    """Verify Pan-Tompkins HR estimation on 60 bpm & 120 bpm synthetic pulses and flatline SQI."""
    fs = 250.0
    t = np.arange(2048) / fs
    for target_bpm in (60.0, 120.0):
        period = 60.0 / target_bpm
        sig = np.zeros(2048, dtype=np.float64)
        for p_t in np.arange(0.3, 8.0, period):
            sig += 800.0 * np.exp(-0.5 * ((t - p_t) / 0.015) ** 2)
        f = pan_tompkins_features(np.rint(sig).astype(np.int16), fs=fs)
        assert abs(float(f[0]) - target_bpm) < 4.0, f"expected ~{target_bpm} bpm, got {f[0]}"
        assert float(f[6]) < 0.05  # regular sinus -> very low rmssd_ratio
        assert float(f[11]) > 5.0  # strong peak SNR

    flat = np.zeros(2048, dtype=np.int16)
    f_flat = pan_tompkins_features(flat, fs=fs)
    assert float(f_flat[10]) == 0.0


def test_causal_night_rms_normalize_is_strictly_causal() -> None:
    """Perturbing future epochs t > k MUST NOT alter normalized output at epochs 0..k."""
    rng = np.random.default_rng(42)
    x = rng.integers(-600, 600, size=(30, 2048), dtype=np.int16)
    x_mod = x.copy()
    x_mod[15:] = np.clip(x_mod[15:] * 3, -2048, 2047).astype(np.int16)
    nl = np.array([30], dtype=np.int32)
    y1 = causal_night_rms_normalize(x, nl)
    y2 = causal_night_rms_normalize(x_mod, nl)
    np.testing.assert_array_equal(y1[:15], y2[:15])


def test_ecg_fusion_eeg_gru_and_emg_ridge_pipeline() -> None:
    """Smoke-test training + NumPy C-mirror inference + INT8 weight quantization for all 3 AE350 decoders."""
    rng = np.random.default_rng(7)
    # 1. ECG fusion MLP
    lg = rng.normal(0, 20, size=(200, 5)).astype(np.float32)
    rr = rng.normal(0, 1, size=(200, 12)).astype(np.float32)
    y = rng.integers(0, 5, size=(200,), dtype=np.int64)
    ecg_cfg = train_ecg_ae350_fusion(lg[:150], rr[:150], y[:150], lg[150:], rr[150:], y[150:], n_cls=5)
    out_batch = ecg_fusion_mlp_numpy(lg[150:155], rr[150:155], ecg_cfg)
    out_single = ecg_fusion_mlp_numpy(lg[150], rr[150], ecg_cfg)
    np.testing.assert_allclose(out_batch[0], out_single, atol=1e-5)

    # 2. EEG Causal GRU & Fixed-Lag BiGRU + INT8 quant
    seqs = [
        (rng.normal(0, 20, size=(32, 5)).astype(np.float32), rng.uniform(0, 127, size=(32, 48)).astype(np.float32), rng.integers(0, 5, size=(32,)))
        for _ in range(4)
    ]
    eeg_cfg = train_eeg_ae350_decoders(seqs[:3], seqs[3:], epochs=12, seed=7)
    o_c = eeg_seq_gru_numpy(seqs[3][0], seqs[3][1], eeg_cfg, bidirectional=False)
    o_b = eeg_seq_gru_numpy(seqs[3][0], seqs[3][1], eeg_cfg, bidirectional=True)
    assert o_c.shape == (32, 5) and o_b.shape == (32, 5)
    assert np.all(np.isfinite(o_c)) and np.all(np.isfinite(o_b))
    q_info = quantize_matrix_int8_per_row(np.asarray(eeg_cfg["causal_gru"]["proj_w"], dtype=np.float32))
    assert q_info["shape"] == [48, 53]

    # 3. EMG online dual-ridge & proto
    cal_lg = rng.normal(0, 15, size=(12, 6)).astype(np.float32)
    cal_h = rng.uniform(0, 127, size=(12, 48)).astype(np.float32)
    cal_y = np.tile(np.arange(6), 2)
    st = fit_emg_online_user(cal_lg, cal_h, cal_y, 6)
    p_sc, r_sc = predict_emg_online_user(cal_lg[:4], cal_h[:4], st)
    assert p_sc.shape == (4, 6) and r_sc.shape == (4, 6)
    assert np.all(np.isfinite(p_sc)) and np.all(np.isfinite(r_sc))
