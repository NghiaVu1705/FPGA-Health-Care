"""Independent layout, signed-LE32, BMEDWGT1 v3 ROM-copy and malformed input checks."""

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
sys.path.insert(0, str(ROOT / "ml"))

from common.weight_image import (  # noqa: E402
    CnnParams,
    IMAGE_BYTES,
    decode_weight_image,
    encode_weight_image,
    read_hex_image,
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
    return CnnParams(
        conv1_w=np.arange(-36, 36, dtype=np.int8).reshape(8, 3, 3),
        dw2_w=np.arange(-36, 36, dtype=np.int8).reshape(8, 3, 3),
        pw2_w=np.arange(-64, 64, dtype=np.int8).reshape(16, 8),
        fc_w=np.resize(np.arange(-127, 128, dtype=np.int8), (6, 128)),
        conv1_b=np.array([-2147483648, -100, -1, 0, 1, 100, 10000, 2147483647], dtype=np.int32),
        dw2_b=np.arange(-4, 4, dtype=np.int32),
        pw2_b=np.arange(-8, 8, dtype=np.int32),
        fc_b=np.array([-2147483648, -1, 0, 1, 127, 2147483647], dtype=np.int32),
        shift_c1=5,
        shift_dw2=7,
        shift_pw2=9,
        shift_fc=15,
    )


def test_independent_layout_and_signed_bias(params: CnnParams) -> None:
    image = encode_weight_image(params)
    assert len(image) == IMAGE_BYTES == 2048
    assert image[1196:] == bytes(852)

    for lo, hi, values in [
        (0, 72, params.conv1_w),
        (72, 144, params.dw2_w),
        (144, 272, params.pw2_w),
        (272, 1040, params.fc_w),
    ]:
        assert struct.unpack(f"{hi - lo}b", image[lo:hi]) == tuple(values.reshape(-1))

    biases = np.concatenate([params.conv1_b, params.dw2_b, params.pw2_b, params.fc_b])
    assert struct.unpack("<38i", image[1040:1192]) == tuple(biases)
    assert image[1192:1196] == bytes([5, 7, 9, 15])
    assert encode_weight_image(decode_weight_image(image, 6)) == image


@pytest.mark.parametrize(
    "field,value",
    [
        ("shift_c1", 16),
        ("shift_dw2", -1),
        ("shift_pw2", 3.5),
        ("shift_fc", True),
        ("conv1_b", np.array([1 << 31] + [0] * 7)),
        ("conv1_w", np.zeros((7, 3, 3), dtype=np.int8)),
        ("dw2_w", np.zeros((8, 3, 2), dtype=np.int8)),
        ("pw2_w", np.zeros((16, 7), dtype=np.int8)),
        ("fc_w", np.zeros((13, 128), dtype=np.int8)),
        ("fc_w", np.ones((6, 128)) * 0.5),
    ],
)
def test_encode_rejects_bad_values(params: CnnParams, field: str, value) -> None:
    setattr(params, field, value)
    with pytest.raises(ValueError):
        encode_weight_image(params)


@pytest.mark.parametrize("kind", ["short", "long", "high", "negative", "padding", "shift", "classes"])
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
        image[2047] = 1
    if kind == "shift":
        image[1192] = 16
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
    assert manifest["version"] == VERSION == 3
    assert manifest["payload_representation_version"] == PAYLOAD_REPRESENTATION_VERSION == 3
    assert manifest["entry_count"] == 6
    assert manifest["boot_rom_depth"] == BOOT_ROM_DEPTH == 8192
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
    assert info["model_architecture"] == "TinyCNN-v2"
    assert info["cnn_tile_bytes"] == 2048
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
        [Entry("x", "cnn", 0, b"a" * 8193)],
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
        payload[1192] = 16
        entries[0].payload = bytes(payload)
    if fault == "dst":
        entries[0].ddr_addr = 0x4000
    if fault == "unknown":
        entries[0].name = "wrong_cnn"
    if fault == "scale_entry":
        entries.append(Entry("eeg_scale", "scale", 0x3000, bytes(64)))
    with pytest.raises(ValueError):
        build_image(entries)
