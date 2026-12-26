"""Software/TEST_FIXTURE checks only; no board capture or arithmetic change."""
import copy
import hashlib
import json
from pathlib import Path
import pytest
from verification.hil.oracle import build
from verification.hil.compare import compare
from verification.hil.wire import CHANNELS, encode_sample
from verification.hil.telemetry import decode_packet, load_schema
ROOT = Path(__file__).resolve().parents[3]


def crc_bitwise(data):
    crc = 0xffffffff
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0xedb88320 if crc & 1 else 0)
    return crc ^ 0xffffffff


def inputs(tmp_path):
    samples = [((i * 197) % 4096) - 2048 for i in range(2048)]
    stimulus = {"schema": "healthcare.stimulus.v1", "evidence_kind": "PREPARED_STIMULUS",
        "frames": [{"modality": m, "epoch": 7, "frame_id": 11,
            "samples": samples, "wire_hex": [encode_sample(m, x).hex() for x in samples]} for m in CHANNELS]}
    path = tmp_path / "stimulus.json"
    path.write_text(json.dumps(stimulus))
    weights = {m: ROOT / ("ml/weights/" + m.lower() + "_weights.hex") for m in CHANNELS}
    return path, weights, ROOT / "rtl/roms/hamming_coeff_rom.hex", ROOT / "rtl/roms/fft_twiddle_rom.hex", "a" * 64


@pytest.fixture
def actual(tmp_path):
    args = inputs(tmp_path)
    return args, build(*args)


def test_crc_known_answer():
    assert crc_bitwise(b"123456789") == 0xcbf43926


def test_actual_tile_crc_all_modalities(actual):
    args, oracle = actual
    manifest = json.loads((ROOT / "ml/weights/biomed_weights_manifest.json").read_text())
    assert manifest["magic"] == "BMEDWGT1"
    assert manifest["version"] == 4
    assert manifest["entry_count"] == 6
    assert manifest["boot_rom_depth"] == 114688
    assert all(entry["kind"] != "scale" for entry in manifest["entries"])
    manifest_crcs = {entry["name"]: int(entry["crc32"], 16) for entry in manifest["entries"]}
    for f in oracle["frames"]:
        raw = bytes.fromhex(args[1][f["modality"]].read_text())
        assert len(raw) == 32768
        assert f["model_id"] == crc_bitwise(raw)
        assert f["model_id"] == manifest_crcs[f["modality"].lower() + "_cnn"]
        assert f["model_id"] != CHANNELS.index(f["modality"])
        assert f["weights_sha256"] == hashlib.sha256(raw).hexdigest()


def test_comparator_exact_crc_and_ordinal_mutations(actual):
    _, oracle = actual
    capture = copy.deepcopy(oracle)
    capture.update(schema="healthcare.capture.v1", evidence_kind="TEST_FIXTURE",
        provenance={"run_id": "CRC_TEST_FIXTURE", "capture_method": "synthetic pytest"})
    result = compare(oracle, capture, allow_fixture=True)
    assert result["status"] == "FIXTURE_MATCH" and not result["l3_signoff"]
    for index, frame in enumerate(oracle["frames"]):
        for tag in (frame["model_id"] ^ 1, CHANNELS.index(frame["modality"])):
            mutated = copy.deepcopy(capture)
            mutated["frames"][index]["model_id"] = tag
            bad = compare(oracle, mutated, allow_fixture=True)
            assert bad["status"] == "MISMATCH"
            assert any(e["field"] == "model_id" for e in bad["errors"])


def test_full_tile_includes_padding_and_rejects_nonzero_padding(actual, tmp_path):
    args, oracle = actual
    for frame in oracle["frames"]:
        raw = bytes.fromhex(args[1][frame["modality"]].read_text())
        assert frame["model_id"] == crc_bitwise(raw)
        assert frame["model_id"] != crc_bitwise(raw[:32767])
    weights = dict(args[1])
    data = bytearray.fromhex(weights["EEG"].read_text())
    data[32751] ^= 1
    assert crc_bitwise(data) != oracle["frames"][0]["model_id"]
    weights["EEG"] = tmp_path / "nonzero_padding.hex"
    weights["EEG"].write_text(data.hex(" "))
    with pytest.raises(ValueError, match="unused tile padding bytes must be zero"):
        build(args[0], weights, *args[2:])


def test_text_formatting_does_not_change_decoded_tag(actual, tmp_path):
    args, oracle = actual
    weights = {}
    for m, path in args[1].items():
        weights[m] = tmp_path / (m + ".hex")
        weights[m].write_text("\n ".join(path.read_text().upper().split()) + "\n")
    assert build(args[0], weights, *args[2:])["frames"] == oracle["frames"]


@pytest.mark.parametrize("mutation", ["short", "long", "nonhex"])
def test_malformed_tiles_fail_closed(tmp_path, mutation):
    args = inputs(tmp_path)
    tokens = args[1]["EEG"].read_text().split()
    if mutation == "short": tokens.pop()
    elif mutation == "long": tokens.append("00")
    else: tokens[0] = "GG"
    path = tmp_path / "bad.hex"
    path.write_text(" ".join(tokens))
    args[1]["EEG"] = path
    with pytest.raises(ValueError): build(*args)


def test_telemetry_uint32_little_endian_matches_crc(actual):
    _, oracle = actual
    schema = load_schema(ROOT / "verification/hil/telemetry_schema.json")
    for frame in oracle["frames"]:
        payload = bytearray(128)
        payload[92:96] = frame["model_id"].to_bytes(4, "little")
        packet = bytearray.fromhex("c33c0180") + payload
        checksum = 0
        for byte in packet: checksum ^= byte
        packet.append(checksum)
        assert decode_packet(packet, schema)["fields"]["last_result_model_id"] == frame["model_id"]


def test_pro_profile_is_declaration_not_hardware_evidence():
    profile = json.loads((ROOT / "verification/hil/board_profile_template.json").read_text())
    assert profile["status"] == "BLOCKED"
    assert profile["build_device_declared"] == "GW5AST-LV138FPG676AC1/I0"
    assert profile["build_ddr_native_address_unit_bytes_declared"] == 4
    actual_fields = "board_id chip_marking chip_photo core_revision dock_revision schematic_sha256 verified_device cst_sha256 sdc_sha256 ddr_part ddr_dq_width ddr_native_address_unit_bytes ddr_user_clock_hz ddr_reset_contract io_voltages wiring_photo programmer_id bitstream_sha256 verified_by verified_at_utc".split()
    assert all(profile[k] is None for k in actual_fields)
    assert profile["instrument_inventory"] == []
    schema = json.loads((ROOT / "verification/hil/capture.schema.json").read_text())
    assert "CRC-32/ISO-HDLC" in schema["properties"]["frames"]["items"]["properties"]["model_id"]["description"]
