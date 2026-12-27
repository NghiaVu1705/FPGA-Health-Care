"""Bit-exact BioTF-MinGRU (1-ch & 4-ch + ch_pool_2d) & STFT contract verification."""

from __future__ import annotations

from pathlib import Path
import sys

import numpy as np

SOFTWARE = Path(__file__).resolve().parents[1]
if str(SOFTWARE) not in sys.path:
    sys.path.insert(0, str(SOFTWARE))

from common.cnn_reference import (  # noqa: E402
    argmax_sequential,
    cnn_forward,
    cnn_forward_batch,
    to_int16,
    to_int32,
)
from common.weight_image import (  # noqa: E402
    CnnParams,
    FIXED_LAYERS,
    LAYER_NAMES,
    MODE_IN_CH_4CH,
    OodEnvelope,
    STEM_4CH_SHAPE,
    decode_weight_image,
    encode_weight_image,
)
from datasets.generate_data import generate_ecg  # noqa: E402
from preprocess import stft_transform  # noqa: E402


def _relu_u8(acc: int, shift: int) -> int:
    v = to_int32(acc) >> shift
    return 0 if v < 0 else (127 if v > 127 else v)


def _clip_i8(acc: int, shift: int) -> int:
    v = to_int32(acc) >> shift
    return -127 if v < -127 else (127 if v > 127 else v)


def _gate_u8(acc: int, shift: int) -> int:
    v = (to_int32(acc) >> shift) + 64
    return 0 if v < 0 else (128 if v > 128 else v)


def _scalar_biotfm_forward(
    spec: np.ndarray,
    params: CnnParams,
    raw_samples: np.ndarray,
) -> dict[str, np.ndarray | int]:
    """Independent pure-Python scalar loop implementation of the LOCKED BioTF-MinGRU v5 contract."""
    raw = [to_int16(int(v)) for v in raw_samples]

    # 1. 1D Stem -> (16, 512)
    fm_a = [[0] * 512 for _ in range(16)]
    if params.mode_in_ch == MODE_IN_CH_4CH:
        assert params.stem_g0_w is not None and params.stem_g1_w is not None
        g0_b = list(params.stem_k3_b) + list(params.stem_k7_b)
        g1_b = list(params.stem_k15_b)
        for grp, w_arr, b_arr, sh, dil in (
            (0, params.stem_g0_w, g0_b, params.shift_stem_k7, 1),
            (8, params.stem_g1_w, g1_b, params.shift_stem_k15, 2),
        ):
            for oc in range(8):
                b_val = int(b_arr[oc])
                for p in range(512):
                    acc = b_val
                    for sp_k in range(12):
                        kx = sp_k >> 2
                        ic = sp_k & 3
                        in_t = p + kx * dil - dil
                        xv = raw[ic * 512 + in_t] if 0 <= in_t < 512 else 0
                        acc = to_int32(acc + xv * int(w_arr[oc, kx, ic]))
                    fm_a[grp + oc][p] = _relu_u8(acc, sh)
    else:
        stem_defs = [
            (0, 4, 3, 1, params.stem_k3_w, params.stem_k3_b, params.shift_stem_k3),
            (4, 4, 7, 3, params.stem_k7_w, params.stem_k7_b, params.shift_stem_k7),
            (8, 8, 15, 7, params.stem_k15_w, params.stem_k15_b, params.shift_stem_k15),
        ]
        for ch_off, c_out, k_sz, pad, w_arr, b_arr, sh in stem_defs:
            for oc in range(c_out):
                b_val = int(b_arr[oc])
                for p in range(512):
                    best = 0
                    for d in range(2):
                        t_s = 2 * p + d
                        acc = b_val
                        for kx in range(k_sz):
                            in_x = 2 * t_s + kx - pad
                            xv = raw[in_x] if 0 <= in_x < 2048 else 0
                            acc = to_int32(acc + xv * int(w_arr[oc, kx]))
                        y = _relu_u8(acc, sh)
                        if y > best:
                            best = y
                    fm_a[ch_off + oc][p] = best

    def _dw1d(inp, c_cnt, length, k_sz, dil, w_arr, b_arr, sh):
        pad = (k_sz // 2) * dil
        out = [[0] * length for _ in range(c_cnt)]
        for c in range(c_cnt):
            bv = int(b_arr[c])
            for t in range(length):
                acc = bv
                for kx in range(k_sz):
                    ix = t + kx * dil - pad
                    xv = inp[c][ix] if 0 <= ix < length else 0
                    acc = to_int32(acc + xv * int(w_arr[c, kx]))
                out[c][t] = _relu_u8(acc, sh)
        return out

    # 2. Stage 1 (d=1): 512 -> 256
    dw1 = _dw1d(fm_a, 16, 512, 7, 1, params.dw1_w, params.dw1_b, params.shift_dw1)
    fm_s1 = [[0] * 256 for _ in range(32)]
    for oc in range(32):
        bv = int(params.pw1_b[oc])
        for p in range(256):
            best = 0
            for d in range(2):
                t = 2 * p + d
                acc = bv
                for ic in range(16):
                    acc = to_int32(acc + dw1[ic][t] * int(params.pw1_w[oc, ic]))
                y = _relu_u8(acc, params.shift_pw1)
                if y > best:
                    best = y
            fm_s1[oc][p] = best

    # 3. Stage 2 Residual (d=2): 256 -> 128
    dw2 = _dw1d(fm_s1, 32, 256, 7, 2, params.dw2_w, params.dw2_b, params.shift_dw2)
    fm_s2 = [[0] * 128 for _ in range(32)]
    for oc in range(32):
        bv = int(params.pw2_b[oc])
        for p in range(128):
            best = 0
            for d in range(2):
                t = 2 * p + d
                acc = bv
                for ic in range(32):
                    acc = to_int32(acc + dw2[ic][t] * int(params.pw2_w[oc, ic]))
                delta = _clip_i8(acc, params.shift_pw2)
                res = fm_s1[oc][t] + delta
                res = 0 if res < 0 else (127 if res > 127 else res)
                if res > best:
                    best = res
            fm_s2[oc][p] = best

    # 4. Stage 3 (d=4): 128 -> 64
    dw3 = _dw1d(fm_s2, 32, 128, 7, 4, params.dw3_w, params.dw3_b, params.shift_dw3)
    fm_s3 = [[0] * 64 for _ in range(48)]
    for oc in range(48):
        bv = int(params.pw3_b[oc])
        for p in range(64):
            best = 0
            for d in range(2):
                t = 2 * p + d
                acc = bv
                for ic in range(32):
                    acc = to_int32(acc + dw3[ic][t] * int(params.pw3_w[oc, ic]))
                y = _relu_u8(acc, params.shift_pw3)
                if y > best:
                    best = y
            fm_s3[oc][p] = best

    # 5. Stage 4 Residual (d=8): 64 -> 64 + tcn_max
    dw4 = _dw1d(fm_s3, 48, 64, 5, 8, params.dw4_w, params.dw4_b, params.shift_dw4)
    fm_s4 = [[0] * 64 for _ in range(48)]
    tcn_max = [0] * 48
    for oc in range(48):
        bv = int(params.pw4_b[oc])
        mx = 0
        for t in range(64):
            acc = bv
            for ic in range(48):
                acc = to_int32(acc + dw4[ic][t] * int(params.pw4_w[oc, ic]))
            delta = _clip_i8(acc, params.shift_pw4)
            res = fm_s3[oc][t] + delta
            res = 0 if res < 0 else (127 if res > 127 else res)
            fm_s4[oc][t] = res
            if res > mx:
                mx = res
        tcn_max[oc] = mx

    # 6. Q0.7 Bi-MinGRU
    gru_max = [0] * 48
    gru_avg = [0] * 48
    for h in range(24):
        state_f = 0
        mx_f = 0
        sum_f = 0
        bz = int(params.zf_b[h])
        bh = int(params.hf_b[h])
        for t in range(64):
            acc_z = bz
            acc_h = bh
            for c in range(48):
                xv = fm_s4[c][t]
                acc_z = to_int32(acc_z + xv * int(params.zf_w[h, c]))
                acc_h = to_int32(acc_h + xv * int(params.hf_w[h, c]))
            zf = _gate_u8(acc_z, params.shift_zf)
            hf = _clip_i8(acc_h, params.shift_hf)
            state_f = ((128 - zf) * state_f + zf * hf + 64) >> 7
            uf = state_f if state_f > 0 else 0
            if uf > mx_f:
                mx_f = uf
            sum_f += uf
        gru_max[h] = mx_f
        gru_avg[h] = sum_f >> 6

        state_b = 0
        mx_b = 0
        sum_b = 0
        bzb = int(params.zb_b[h])
        bhb = int(params.hb_b[h])
        for t in range(63, -1, -1):
            acc_z = bzb
            acc_h = bhb
            for c in range(48):
                xv = fm_s4[c][t]
                acc_z = to_int32(acc_z + xv * int(params.zb_w[h, c]))
                acc_h = to_int32(acc_h + xv * int(params.hb_w[h, c]))
            zb = _gate_u8(acc_z, params.shift_zb)
            hb = _clip_i8(acc_h, params.shift_hb)
            state_b = ((128 - zb) * state_b + zb * hb + 64) >> 7
            ub = state_b if state_b > 0 else 0
            if ub > mx_b:
                mx_b = ub
            sum_b += ub
        gru_max[24 + h] = mx_b
        gru_avg[24 + h] = sum_b >> 6

    # 7. 2D Spectral Branch
    c1 = np.zeros((32, 32, 8), dtype=np.uint8)
    for oc in range(8):
        b = int(params.c2d1_b[oc])
        for t in range(32):
            for f in range(32):
                acc = b
                for ky in range(3):
                    for kx in range(3):
                        tt, ff = t + ky - 1, f + kx - 1
                        xv = int(spec[tt, ff]) if (0 <= tt < 32 and 0 <= ff < 32) else 0
                        acc = to_int32(acc + xv * int(params.c2d1_w[oc, ky, kx]))
                c1[t, f, oc] = _relu_u8(acc, params.shift_c2d1)

    mp1 = np.zeros((16, 16, 8), dtype=np.uint8)
    for t in range(16):
        for f in range(16):
            for c in range(8):
                mp1[t, f, c] = max(
                    int(c1[2 * t, 2 * f, c]),
                    int(c1[2 * t, 2 * f + 1, c]),
                    int(c1[2 * t + 1, 2 * f, c]),
                    int(c1[2 * t + 1, 2 * f + 1, c]),
                )

    dw2_2d = np.zeros((16, 16, 8), dtype=np.uint8)
    for c in range(8):
        b = int(params.dw2d2_b[c])
        for t in range(16):
            for f in range(16):
                acc = b
                for ky in range(3):
                    for kx in range(3):
                        tt, ff = t + ky - 1, f + kx - 1
                        xv = int(mp1[tt, ff, c]) if (0 <= tt < 16 and 0 <= ff < 16) else 0
                        acc = to_int32(acc + xv * int(params.dw2d2_w[c, ky, kx]))
                dw2_2d[t, f, c] = _relu_u8(acc, params.shift_dw2d2)

    pw2_2d = np.zeros((16, 16, 16), dtype=np.uint8)
    for oc in range(16):
        b = int(params.pw2d2_b[oc])
        for t in range(16):
            for f in range(16):
                acc = b
                for ic in range(8):
                    acc = to_int32(acc + int(dw2_2d[t, f, ic]) * int(params.pw2d2_w[oc, ic]))
                pw2_2d[t, f, oc] = _relu_u8(acc, params.shift_pw2d2)

    mp2 = np.zeros((8, 8, 16), dtype=np.uint8)
    for t in range(8):
        for f in range(8):
            for c in range(16):
                mp2[t, f, c] = max(
                    int(pw2_2d[2 * t, 2 * f, c]),
                    int(pw2_2d[2 * t, 2 * f + 1, c]),
                    int(pw2_2d[2 * t + 1, 2 * f, c]),
                    int(pw2_2d[2 * t + 1, 2 * f + 1, c]),
                )

    spec_feat = [0] * 128
    for b_idx in range(4):
        for c in range(16):
            mx = 0
            total = 0
            if params.ch_pool_2d:
                for dt in range(2):
                    for f in range(8):
                        v = int(mp2[2 * b_idx + dt, f, c])
                        if v > mx:
                            mx = v
                        total += v
            else:
                for t in range(8):
                    for df in range(2):
                        v = int(mp2[t, 2 * b_idx + df, c])
                        if v > mx:
                            mx = v
                        total += v
            spec_feat[b_idx * 16 + c] = mx
            spec_feat[64 + b_idx * 16 + c] = total >> 4

    # 8. Fusion Head (272 -> 48 -> N)
    feat = np.array(gru_max + gru_avg + tcn_max + spec_feat, dtype=np.uint8)
    fc1_out = np.zeros(48, dtype=np.uint8)
    for j in range(48):
        acc = int(params.fc1_b[j])
        for k in range(272):
            acc = to_int32(acc + int(feat[k]) * int(params.fc1_w[j, k]))
        fc1_out[j] = _relu_u8(acc, params.shift_fc1)

    n_classes = params.n_classes
    logits = np.zeros(n_classes, dtype=np.int8)
    for i in range(n_classes):
        acc = int(params.fc2_b[i])
        for j in range(48):
            acc = to_int32(acc + int(fc1_out[j]) * int(params.fc2_w[i, j]))
        logits[i] = _clip_i8(acc, params.shift_fc2)

    act_vals = sorted((int(v) for v in logits[: params.active_classes]), reverse=True)
    margin = (act_vals[0] - act_vals[1]) & 0xFF
    return {
        "pool": feat,
        "fc1": fc1_out,
        "logits": logits,
        "class": argmax_sequential(logits),
        "top1_top2_margin": margin,
    }


def test_vectorized_and_batch_reference_match_scalar_loop_bit_exact() -> None:
    rng = np.random.default_rng(20261226)
    for trial in range(4):
        is_4ch = trial >= 2
        kw_w = {f"{n}_w": rng.integers(-96, 97, size=sh, dtype=np.int8) for n, sh, _ in FIXED_LAYERS}
        kw_w["fc2_w"] = rng.integers(-96, 97, size=(6, 48), dtype=np.int8)
        kw_b = {f"{n}_b": rng.integers(-200000, 200000, size=(bl,), dtype=np.int32) for n, _, bl in FIXED_LAYERS}
        kw_b["fc2_b"] = rng.integers(-200000, 200000, size=(6,), dtype=np.int32)
        kw_s = {f"shift_{n}": int(rng.integers(2, 18)) for n in LAYER_NAMES}
        if is_4ch:
            kw_s["shift_stem_k3"] = kw_s["shift_stem_k7"]
        ood = OodEnvelope(
            enabled=(trial % 2 == 0),
            margin_min=5,
            margin_max=110,
            ac_q4_min=8,
            ac_q4_max=600,
            mav_min=4,
            mav_max=1500,
            max_rail_cnt=96,
            active_classes=5 if trial % 2 == 0 else 6,
        )
        params = CnnParams(
            **kw_w,
            **kw_b,
            **kw_s,
            ood_envelope=ood,
            mode_in_ch=MODE_IN_CH_4CH if is_4ch else 0,
            ch_pool_2d=is_4ch,
            stem_g0_w=rng.integers(-96, 97, size=STEM_4CH_SHAPE, dtype=np.int8) if is_4ch else None,
            stem_g1_w=rng.integers(-96, 97, size=STEM_4CH_SHAPE, dtype=np.int8) if is_4ch else None,
        )
        params_rt = decode_weight_image(encode_weight_image(params), 6)

        raw = rng.integers(-2048, 2048, size=(2048,), dtype=np.int16)
        spec = rng.integers(0, 128, size=(32, 32), dtype=np.uint8)

        fast = cnn_forward(spec, params_rt, raw_samples=raw)
        slow = _scalar_biotfm_forward(spec, params_rt, raw)
        np.testing.assert_array_equal(fast["pool"], slow["pool"])
        np.testing.assert_array_equal(fast["fc1"], slow["fc1"])
        np.testing.assert_array_equal(fast["logits"], slow["logits"])
        assert fast["class"] == slow["class"]
        assert fast["top1_top2_margin"] == slow["top1_top2_margin"]

        batch = cnn_forward_batch(spec[None, :, :], params_rt, raw_samples=raw[None, :])
        np.testing.assert_array_equal(batch["fc1"][0], slow["fc1"])
        np.testing.assert_array_equal(batch["logits"][0], slow["logits"])
        assert int(batch["class"][0]) == slow["class"]
        assert int(batch["top1_top2_margin"][0]) == slow["top1_top2_margin"]


def test_stft64_aclog_batch_matches_scalar_and_dc_suppression() -> None:
    ham, tw = stft_transform.load_roms()
    rng = np.random.default_rng(77)
    x = rng.integers(-2048, 2048, size=(8, 2048), dtype=np.int16)
    batch = stft_transform.spectrogram_batch(x, ham, tw)
    scalars = [stft_transform.spectrogram(row, ham, tw) for row in x]
    np.testing.assert_array_equal(batch, np.stack([np.asarray(s) for s in scalars], axis=0))

    sp0 = scalars[0]
    assert sp0.raw_samples is not None and np.array_equal(sp0.raw_samples, x[0])
    assert sp0.signal_stats is not None
    assert 0 <= sp0.signal_stats["adc_rail_count"] <= 2048

    dc_rail = np.full((2048,), 2047, dtype=np.int16)
    sp_dc = stft_transform.spectrogram(dc_rail, ham, tw)
    assert sp_dc.signal_stats["adc_rail_count"] == 2048
    assert sp_dc.signal_stats["raw_mav_counts"] == (2047 * 2048) >> 11


def test_argmax_tie_prefers_lowest_index() -> None:
    assert argmax_sequential(np.array([10, 10, 10, 5, 10, -1], dtype=np.int8)) == 0
    assert argmax_sequential(np.array([-5, 127, 127, 127, 0, -127], dtype=np.int8)) == 1
    assert argmax_sequential(np.array([-127, -127, -127, -127, -127, -126], dtype=np.int8)) == 5


def test_ecg_vpc_generator_and_dataset_invariant() -> None:
    rng = np.random.default_rng(12345)
    for _ in range(200):
        y = generate_ecg(2, rng)
        assert y.shape == (2048,) and y.dtype == np.int16
        assert int(np.min(y)) < -250

    data_dir = SOFTWARE / "data" / "synthetic"
    if (data_dir / "ecg_train_x.npy").exists():
        assert not list(data_dir.glob("*f3f4*"))
        for split in ("train", "val", "test"):
            x = np.load(data_dir / f"ecg_{split}_x.npy", mmap_mode="r")
            y = np.load(data_dir / f"ecg_{split}_y.npy", mmap_mode="r")
            vpc = x[y == 2]
            assert len(vpc) > 0
            assert int(vpc.min(axis=1).max()) < -250
