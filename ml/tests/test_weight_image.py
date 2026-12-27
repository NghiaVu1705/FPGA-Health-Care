"""Independent 26,624 B BioTF-MinGRU layout (1-ch & 4-ch), signed-LE32, tile_mode_flags, OOD, BMEDWGT1 v5 checks."""

from __future__ import annotations

import binascii
import copy
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "ml") not in sys.path:
    sys.path.insert(0, str(ROOT / "ml"))

from common.weight_image import (  # noqa: E402
    CnnParams,
    FIXED_LAYERS,
    IMAGE_BYTES,
    LAYER_NAMES,
    MODE_IN_CH_4CH,
    OOD_MAGIC,
    OOD_OFFSET,
    OodEnvelope,
    STEM_4CH_SHAPE,
    WEIGHT_OFFSETS,
    bias_offset,
    decode_weight_image,
    encode_weight_image,
    image_used_bytes,
    mode_flags_offset,
    read_hex_image,
    shift_offset,
)
from quantization.pack_weight_image import (  # noqa: E402
    BOOT_ROM_DEPTH,
    CNN_TILE_BYTES,
    Entry,
    PAYLOAD_REPRESENTATION_VERSION,
    VERSION,
    build_image,
    default_entries,
    provenance,
    read_hex_bytes,
)


@pytest.fixture
def params() -> CnnParams:
    rng = np.random.default_rng(20260609)
    kw_w = {f"{name}_w": rng.integers(-127, 128, size=shape, dtype=np.int8) for name, shape, _ in FIXED_LAYERS}
    kw_w["fc2_w"] = rng.integers(-127, 128, size=(6, 48), dtype=np.int8)
    kw_b = {f"{name}_b": np.arange(-blen // 2, blen - blen // 2, dtype=np.int32) for name, _, blen in FIXED_LAYERS}
    kw_b["stem_k3_b"] = np.array([-2147483648, -1, 0, 2147483647], dtype=np.int32)
    kw_b["fc2_b"] = np.array([-2147483648, -100, -1, 0, 127, 2147483647], dtype=np.int32)
    kw_s = {f"shift_{name}": i % 24 for i, name in enumerate(LAYER_NAMES)}
    return CnnParams(**kw_w, **kw_b, **kw_s)


def test_independent_layout_signed_bias_flags_and_ood_envelope(params: CnnParams) -> None:
    image = encode_weight_image(params)
    assert len(image) == IMAGE_BYTES == 26624
    assert bias_offset(6) == 24592
    assert shift_offset(6) == 26536
    assert mode_flags_offset(6) == 26556
    assert image_used_bytes(6) == 26560
    assert image[160:192] == bytes(32)
    assert image[26560:26608] == bytes(48)

    # Check exact byte offset ranges of all 20 weight tensors (uniform 192 B stem slot -> +32 from dw1 onward)
    expected_ranges = [
        ("stem_k3", 0, 12),
        ("stem_k7", 12, 40),
        ("stem_k15", 40, 160),
        ("dw1", 192, 304),
        ("pw1", 304, 816),
        ("dw2", 816, 1040),
        ("pw2", 1040, 2064),
        ("dw3", 2064, 2288),
        ("pw3", 2288, 3824),
        ("dw4", 3824, 4064),
        ("pw4", 4064, 6368),
        ("zf", 6368, 7520),
        ("hf", 7520, 8672),
        ("zb", 8672, 9824),
        ("hb", 9824, 10976),
        ("c2d1", 10976, 11048),
        ("dw2d2", 11048, 11120),
        ("pw2d2", 11120, 11248),
        ("fc1", 11248, 24304),
        ("fc2", 24304, 24592),
    ]
    for lname, lo, hi in expected_ranges:
        assert WEIGHT_OFFSETS[lname] == lo
        values = getattr(params, f"{lname}_w")
        assert struct.unpack(f"{hi - lo}b", image[lo:hi]) == tuple(values.reshape(-1))

    all_biases = np.concatenate([getattr(params, f"{lname}_b") for lname in LAYER_NAMES])
    assert len(all_biases) == 486
    assert struct.unpack("<486i", image[24592:26536]) == tuple(all_biases)
    assert image[26536:26556] == bytes(i % 24 for i in range(20))
    assert struct.unpack("<I", image[26556:26560])[0] == (6 << 3)
    assert encode_weight_image(decode_weight_image(image, 6)) == image

    # Verify enabled OOD calibration envelope at 26608..26623 (0x67F0..0x67FF)
    params.ood_envelope = OodEnvelope(
        enabled=True,
        margin_min=4,
        margin_max=115,
        ac_q4_min=12,
        ac_q4_max=512,
        mav_min=9,
        mav_max=1024,
        max_rail_cnt=128,
        active_classes=5,
    )
    img_ood = encode_weight_image(params)
    assert img_ood[26560:26608] == bytes(48)
    assert struct.unpack("<I", img_ood[26556:26560])[0] == (5 << 3)
    unpacked_ood = struct.unpack("<HBBHHHHHBB", img_ood[OOD_OFFSET : OOD_OFFSET + 16])
    assert unpacked_ood == (OOD_MAGIC, 4, 115, 12, 512, 9, 1024, 128, 5, 0)
    dec_ood = decode_weight_image(img_ood, 6)
    assert dec_ood.ood_envelope == params.ood_envelope
    assert dec_ood.active_classes == 5
    assert encode_weight_image(dec_ood) == img_ood


def test_4ch_mode_encode_decode_roundtrip(params: CnnParams) -> None:
    rng = np.random.default_rng(999)
    params.mode_in_ch = MODE_IN_CH_4CH
    params.ch_pool_2d = True
    params.shift_stem_k3 = params.shift_stem_k7 = 9
    params.stem_g0_w = rng.integers(-127, 128, size=STEM_4CH_SHAPE, dtype=np.int8)
    params.stem_g1_w = rng.integers(-127, 128, size=STEM_4CH_SHAPE, dtype=np.int8)
    img = encode_weight_image(params)
    assert len(img) == 26624
    assert struct.unpack("<96b", img[0:96]) == tuple(params.stem_g0_w.reshape(-1))
    assert struct.unpack("<96b", img[96:192]) == tuple(params.stem_g1_w.reshape(-1))
    assert struct.unpack("<I", img[26556:26560])[0] == (2 | (1 << 2) | (6 << 3))
    dec = decode_weight_image(img, 6)
    assert dec.mode_in_ch == 2 and dec.ch_pool_2d is True
    np.testing.assert_array_equal(dec.stem_g0_w, params.stem_g0_w)
    np.testing.assert_array_equal(dec.stem_g1_w, params.stem_g1_w)
    assert encode_weight_image(dec) == img


@pytest.mark.parametrize(
    "field,value",
    [
        ("shift_stem_k3", 24),
        ("shift_dw2", -1),
        ("shift_pw3", 3.5),
        ("shift_fc2", True),
        ("stem_k3_b", np.array([1 << 31, 0, 0, 0])),
        ("c2d1_w", np.zeros((7, 3, 3), dtype=np.int8)),
        ("dw2d2_w", np.zeros((8, 3, 2), dtype=np.int8)),
        ("pw2d2_w", np.zeros((16, 7), dtype=np.int8)),
        ("fc1_w", np.zeros((48, 128), dtype=np.int8)),
        ("fc2_w", np.zeros((13, 48), dtype=np.int8)),
        ("fc2_w", np.ones((6, 48)) * 0.5),
        ("mode_in_ch", 1),
    ],
)
def test_encode_rejects_bad_values(params: CnnParams, field: str, value) -> None:
    setattr(params, field, value)
    with pytest.raises(ValueError):
        encode_weight_image(params)


@pytest.mark.parametrize(
    "kind",
    ["short", "long", "high", "negative", "padding", "stem_pad", "bad_ood", "bad_flag_rsv", "bad_mode", "shift", "classes"],
)
def test_decode_rejects_incomplete_or_truncating(params: CnnParams, kind: str) -> None:
    image = list(encode_weight_image(params))
    classes = 6
    if kind == "short":
        image.pop()
    if kind == "long":
        image.append(0)
    if kind == "high":
        image[10] = 256
    if kind == "negative":
        image[3] = -1
    if kind == "padding":
        image[26580] = 1
    if kind == "stem_pad":
        image[170] = 1
    if kind == "bad_ood":
        image[26623] = 1
    if kind == "bad_flag_rsv":
        image[26557] = 1
    if kind == "bad_mode":
        image[26556] = (image[26556] & 0xFC) | 1
    if kind == "shift":
        image[26536] = 24
    if kind == "classes":
        classes = 13
    with pytest.raises(ValueError):
        decode_weight_image(image, classes)


@pytest.mark.parametrize(
    "content,bits,count",
    [
        ("", 8, 1),
        ("00\n", 8, 2),
        ("00\n01\n", 8, 1),
        ("100\n", 8, 1),
        ("100000000\n", 32, 1),
        ("-1\n", 8, 1),
        ("zz\n", 8, 1),
        ("0x01\n", 8, 1),
        ("01 //bad\n", 8, 1),
    ],
)
def test_strict_rom_reader(tmp_path: Path, content: str, bits: int, count: int) -> None:
    path = tmp_path / "bad.hex"
    path.write_text(content, encoding="ascii")
    with pytest.raises(ValueError):
        read_hex_bytes(path, bits, count)


def test_twiddle_width_crc_and_roundtrip() -> None:
    path = ROOT / "rtl/roms/fft_twiddle_rom.hex"
    words = [int(x, 16) for x in path.read_text(encoding="ascii").split()]
    packed = read_hex_bytes(path, 32, 32)
    assert len(packed) == 128 and struct.unpack("<32I", packed) == tuple(words)
    assert words[0] == 0x4000 and any(w & 0x80000000 for w in words)
    assert packed[:4] == b"\x00\x40\x00\x00"

    image, manifest = build_image(default_entries(ROOT))
    tw = next(x for x in manifest["entries"] if x["name"] == "twiddle")
    assert image[tw["flash_offset"] : tw["flash_offset"] + 128] == packed
    assert int(tw["crc32"], 16) == (binascii.crc32(packed) & 0xFFFFFFFF)
    assert tw["word_bits"] == 32
    assert manifest["version"] == VERSION == 5
    assert manifest["payload_representation_version"] == PAYLOAD_REPRESENTATION_VERSION == 5
    assert manifest["entry_count"] == 6
    assert manifest["boot_rom_depth"] == BOOT_ROM_DEPTH == 81920
    assert len(image) <= BOOT_ROM_DEPTH


def test_actual_rom_mirrors_and_provenance() -> None:
    image, _ = build_image(default_entries(ROOT))
    padded = image + bytes(BOOT_ROM_DEPTH - len(image))
    for rel in ("rtl/roms/biomed_weights.hex",):
        assert read_hex_bytes(ROOT / rel, 8, BOOT_ROM_DEPTH) == padded
    for modality in ("eeg", "ecg", "emg"):
        assert len(read_hex_image(ROOT / f"rtl/roms/{modality}/cnn_weights.hex")) == CNN_TILE_BYTES
        assert not (ROOT / f"rtl/roms/{modality}/scale_rom.hex").exists()
        assert not (ROOT / f"rtl/roms/{modality}/scale_rom.mi").exists()

    info = provenance(ROOT)
    assert info["model_architecture"] == "BioTF-MinGRU"
    assert info["cnn_tile_bytes"] == 26624
    for name, model in info["models"].items():
        assert model["modality"] == name and len(model["ordered_classes"]) == model["class_count"] == 6
        assert len(model["model_id"]) == 64
    assert not info["auxiliary_stft_ddr_is_runtime_source"]

    result = subprocess.run(
        [sys.executable, str(ROOT / "ml/quantization/pack_weight_image.py"), "--check"],
        cwd="/tmp",
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["status"] == "PASS"


@pytest.mark.parametrize(
    "entries",
    [
        [],
        [Entry("x", "cnn", 0, b"")],
        [Entry("x", "cnn", 1, b"a")],
        [Entry("x", "cnn", 1 << 29, b"a")],
        [Entry("x", "cnn", 0, b"a"), Entry("x", "cnn", 32, b"b")],
        [Entry("x", "cnn", 0, b"a" * 64), Entry("y", "cnn", 32, b"b")],
        [Entry("x", "cnn", 0, b"a" * (BOOT_ROM_DEPTH + 1))],
    ],
)
def test_container_rejects_invalid_entries(entries: list[Entry]) -> None:
    with pytest.raises(ValueError):
        build_image(entries)


def test_known_crc_answer() -> None:
    assert binascii.crc32(b"123456789") == 0xCBF43926
    assert binascii.crc32(b"") == 0


@pytest.mark.parametrize("fault", ["missing", "empty", "short", "long", "wide", "mismatch", "bad_twiddle"])
def test_prebuild_rejects_broken_mirrors_and_source(tmp_path: Path, fault: str) -> None:
    project = tmp_path / "project"
    paths = [
        "ml/preprocess/stft_transform.py",
        "ml/common/cnn_reference.py",
        "ml/data/dataset_metadata.json",
        "rtl/roms/hamming_coeff_rom.hex",
        "rtl/roms/fft_twiddle_rom.hex",
        "rtl/roms/biomed_weights.hex",
    ]
    for modality in ("eeg", "ecg", "emg"):
        paths += [
            f"rtl/roms/{modality}/cnn_weights.hex",
            f"ml/weights/{modality}_quantization.json",
        ]
    for rel in paths:
        dst = project / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / rel, dst)
    mirror = project / "rtl/roms/biomed_weights.hex"
    lines = mirror.read_text(encoding="ascii").splitlines()
    if fault == "missing":
        mirror.unlink()
    if fault == "empty":
        mirror.write_text("", encoding="ascii")
    if fault == "short":
        mirror.write_text("\n".join(lines[:-1]) + "\n", encoding="ascii")
    if fault == "long":
        mirror.write_text("\n".join(lines + ["00"]) + "\n", encoding="ascii")
    if fault == "wide":
        mirror.write_text("100\n" + "\n".join(lines[1:]) + "\n", encoding="ascii")
    if fault == "mismatch":
        mirror.write_text("00\n" + "\n".join(lines[1:]) + "\n", encoding="ascii")
    if fault == "bad_twiddle":
        (project / "rtl/roms/fft_twiddle_rom.hex").write_text("100000000\n" * 32, encoding="ascii")

    result = subprocess.run(
        [sys.executable, str(ROOT / "ml/quantization/pack_weight_image.py"), "--check", "--project-root", str(project)],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0, (fault, result.stdout)


@pytest.mark.parametrize(
    "fault",
    ["duplicate_modality", "missing_modality", "kind", "size", "cnn_shift", "dst", "unknown", "scale_entry"],
)
def test_system_image_allowlist_and_required_models(fault: str) -> None:
    entries = default_entries(ROOT)
    if fault == "duplicate_modality":
        entries.append(copy.copy(entries[0]))
    if fault == "missing_modality":
        entries.pop(0)
    if fault == "kind":
        entries[0].kind = "stft"
    if fault == "size":
        entries[0].payload = entries[0].payload[:-1]
    if fault == "cnn_shift":
        payload = bytearray(entries[0].payload)
        payload[26536] = 24
        entries[0].payload = bytes(payload)
    if fault == "dst":
        entries[0].ddr_addr = 0x4000
    if fault == "unknown":
        entries[0].name = "wrong_cnn"
    if fault == "scale_entry":
        entries.append(Entry("eeg_scale", "scale", 0x3000, bytes(64)))
    with pytest.raises(ValueError):
        build_image(entries)
