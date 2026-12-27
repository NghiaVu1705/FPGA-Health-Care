"""Independent serialized bytes and provenance; no arithmetic-oracle edits."""
import hashlib
import json
import struct
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "ml"))
from quantization.pack_weight_image import build_image, default_entries, provenance


def digest(data):
    return hashlib.sha256(data).hexdigest()


def test_all_local_coefficients_match_auxiliary_container():
    image, _ = build_image(default_entries(ROOT))
    # Decode the actual v1 header/table with struct, independently of packer
    # manifest offsets or decoder helpers.
    count = struct.unpack_from("<H", image, 10)[0]
    entries = {}
    for index in range(count):
        name, kind, reserved, offset, dest, size, crc = struct.unpack_from("<16sHHIIII", image, 64 + 64 * index)
        entries[name.rstrip(b"\0").decode()] = (offset, size, crc)
    for name, rel, width, count in (
            ("hamming", "hamming_coeff_rom.hex", 8, 64),
            ("twiddle", "fft_twiddle_rom.hex", 32, 32)):
        words = [int(token, 16) for token in (ROOT / "rtl/roms" / rel).read_text().split()]
        assert len(words) == count and all(0 <= word < 2**width for word in words)
        expected = b"".join(word.to_bytes(width // 8, "little") for word in words)
        offset, size, crc = entries[name]
        assert size == len(expected) and image[offset:offset + size] == expected
        assert zlib.crc32(expected) == crc
        decoded = [int.from_bytes(image[offset + i:offset + i + width // 8], "little") for i in range(0, size, width // 8)]
        assert decoded == words


def test_model_ids_bind_actual_layout_labels_and_preprocessing():
    info = provenance(ROOT)
    metadata = json.loads((ROOT / "ml/data/dataset_metadata.json").read_text())
    for rel, expected in info["source_sha256"].items():
        assert expected == digest((ROOT / rel).read_bytes())
    for modality in ("eeg", "ecg", "emg"):
        model = dict(info["models"][modality])
        model_id = model.pop("model_id")
        assert model_id == digest(json.dumps(model, sort_keys=True).encode())
        assert model["ordered_classes"] == metadata["modalities"][modality]["classes"]
        assert model["class_count"] == len(model["ordered_classes"]) == 6
        tile = bytes(int(token, 16) for token in (ROOT / f"rtl/roms/{modality}/cnn_weights.hex").read_text().split())
        assert len(tile) == 26624 and digest(tile) == model["tile_sha256"]
        assert tile[26560:26608] == bytes(48)
        assert len(struct.unpack("<486i", tile[24592:26536])) == 486
        assert all(0 <= s <= 23 for s in tile[26536:26556])
        expected_flags = 0x36 if modality == "emg" else 0x28
        assert struct.unpack_from("<I", tile, 26556)[0] == expected_flags
        assert struct.unpack_from("<H", tile, 26608)[0] == 0x4F44
        assert model["preprocessing_sha256"] == digest((ROOT / "ml/preprocess/stft_transform.py").read_bytes())
        assert model["cnn_arithmetic_sha256"] == digest((ROOT / "ml/common/cnn_reference.py").read_bytes())
    assert info["auxiliary_stft_ddr_is_runtime_source"] is False
