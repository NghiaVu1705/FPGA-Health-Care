#!/usr/bin/env python3
"""Pack biomedical AI weights (BioTF-MinGRU, BMEDWGT1 v5) into an 80 KB ROM image.

Binary container layout (BMEDWGT1 container version 5):
  - 64-byte image header (magic="BMEDWGT1", version=5, entry_count=6, ...)
  - 6 * 64-byte entry table:
      eeg_cnn    @ DDR 0x0000_0000 (26,624 B, flash_offset=512)
      ecg_cnn    @ DDR 0x0001_0000 (26,624 B, flash_offset=27,136)
      emg_cnn    @ DDR 0x0002_0000 (26,624 B, flash_offset=53,760)
      hamming    @ DDR 0x0003_0000 (64 B,     flash_offset=80,384)
      twiddle    @ DDR 0x0003_1000 (128 B,    flash_offset=80,640, LE32)
      image_meta @ DDR 0x0003_2000 (1..256 B, flash_offset=80,896)
  - 256-byte aligned payload blobs
  - Zero-padded to 81,920 bytes (80 KB = 40 pROM BSRAMs, -16 vs v4 112 KB) for on-chip boot ROM mirrors.
"""

from __future__ import annotations

import argparse
import binascii
import hashlib
import json
import re
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

SOFTWARE = Path(__file__).resolve().parents[1]
if str(SOFTWARE) not in sys.path:
    sys.path.insert(0, str(SOFTWARE))


MAGIC = b"BMEDWGT1"
VERSION = 5
PAYLOAD_REPRESENTATION_VERSION = 5
ENTRY_SIZE = 64
IMAGE_HEADER_SIZE = 64
PAYLOAD_ALIGN = 256
BOOT_ROM_DEPTH = 81920
CNN_TILE_BYTES = 26624

KIND_ID = {
    "cnn": 1,
    "stft": 2,
    "descriptor": 4,
}


@dataclass
class Entry:
    name: str
    kind: str
    ddr_addr: int
    payload: bytes
    flash_offset: int = 0

    @property
    def crc32(self) -> int:
        return binascii.crc32(self.payload) & 0xFFFFFFFF


def align_up(value: int, align: int) -> int:
    return (value + align - 1) // align * align


def read_hex_bytes(path: Path, word_bits: int = 8, expected_words: int | None = None) -> bytes:
    """Width-aware strict serialization, least-significant BYTE first per word."""
    if word_bits not in (8, 16, 32):
        raise ValueError("word_bits must be 8, 16, or 32")
    values = []
    for number, raw in enumerate(path.read_text(encoding="ascii").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        if not re.fullmatch(r"[0-9a-fA-F]+", line):
            raise ValueError(f"{path}:{number}: malformed hex word")
        value = int(line, 16)
        if value >= (1 << word_bits):
            raise ValueError(f"{path}:{number}: exceeds {word_bits}-bit width")
        values.append(value)
    if not values or (expected_words is not None and len(values) != expected_words):
        raise ValueError(f"{path}: expected {expected_words} words, got {len(values)}")
    return b"".join(value.to_bytes(word_bits // 8, "little") for value in values)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _resolve_split_dir(project_root: Path, dataset_source: str) -> Path | None:
    candidates: list[Path] = []
    if dataset_source == "real_physionet":
        candidates.append(project_root / "ml/data/real")
    elif dataset_source == "synthetic":
        candidates.append(project_root / "ml/data/synthetic")
    candidates.append(project_root / "ml/data")
    for cand in candidates:
        if cand.is_dir():
            return cand
    return None


def provenance(project_root: Path) -> dict:
    metadata_path = project_root / "ml/data/dataset_metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    dataset_source = str(metadata.get("dataset_source", "synthetic"))
    patient_disjoint_verified = bool(metadata.get("patient_disjoint_verified", False))
    split_dir = _resolve_split_dir(project_root, dataset_source)

    sources = [
        "ml/preprocess/stft_transform.py",
        "ml/common/cnn_reference.py",
        "rtl/roms/hamming_coeff_rom.hex",
        "rtl/roms/fft_twiddle_rom.hex",
        "ml/data/dataset_metadata.json",
    ]
    if dataset_source == "real_physionet":
        dataset_status = (
            "real open-access PhysioNet patient-disjoint clinical datasets "
            "(ecg-arrhythmia v1.0.0 + PTB-XL v1.0.3 + NSTDB + Zero-Shot CinC 2017 ECG @ 250 Hz, "
            "Unified HMC Sleep Staging v1.1 151-pt + Sleep-EDF Expanded 78-subj EEG @ 64 Hz, "
            "GRABMyo v1.1.0 4-ch @ 500 Hz + External EMG-EPN-612 EMG); "
            "research/prototype benchmark, not a cleared clinical medical device"
        )
    else:
        dataset_status = (
            "synthetic research benchmark (ECG VPC >=1 beat/window fix applied); "
            "see linked source metadata"
        )

    result = {
        "representation_version": PAYLOAD_REPRESENTATION_VERSION,
        "container_version": VERSION,
        "model_architecture": "BioTF-MinGRU",
        "cnn_tile_bytes": CNN_TILE_BYTES,
        "preprocessing_version": "stft64-aclog",
        "arithmetic": (
            "Dual-branch Tap-1 raw INT16 1-ch/4-ch TCN + Q0.7 shift-convex Bi-MinGRU + "
            "Tap-2 AC-Sqrt/Log2-Gain 2D CNN (freq/channel-preserving pool); "
            "exact signed INT32 MAC + INT32 bias; 20 dynamic 5-bit shifts (0..23); "
            "4 B tile_mode_flags (0x67BC) + 16 B hardware OOD envelope (0x67F0)"
        ),
        "dataset_source": dataset_source,
        "patient_disjoint_verified": patient_disjoint_verified,
        "dataset_status": dataset_status,
        "source_sha256": {rel: sha256((project_root / rel).read_bytes()) for rel in sources},
        "auxiliary_stft_ddr_is_runtime_source": False,
        "models": {},
    }
    for modality in ("eeg", "ecg", "emg"):
        mod_meta = metadata["modalities"][modality]
        labels = mod_meta["classes"]
        if len(labels) != 6:
            raise ValueError(f"{modality}: exactly six ordered class labels required")
        tile_bytes = read_hex_bytes(
            project_root / f"rtl/roms/{modality}/cnn_weights.hex", 8, CNN_TILE_BYTES
        )
        raw_split_sha = dict(mod_meta.get("raw_split_sha256", {}))
        if split_dir is not None and raw_split_sha:
            for split_key, expected_digest in raw_split_sha.items():
                npy_path = split_dir / f"{modality}_{split_key}.npy"
                if npy_path.exists():
                    actual_digest = _file_sha256(npy_path)
                    if actual_digest != expected_digest:
                        raise ValueError(
                            f"{npy_path}: raw split SHA-256 mismatch "
                            f"(actual={actual_digest} != metadata={expected_digest})"
                        )

        info = {
            "modality": modality,
            "class_count": 6,
            "active_classes": int(mod_meta.get("active_classes", 6)),
            "ordered_classes": labels,
            "dataset_source": dataset_source,
            "patient_disjoint_verified": bool(
                mod_meta.get("patient_disjoint_verified", patient_disjoint_verified)
            ),
            "raw_split_sha256": raw_split_sha,
            "tile_bytes": CNN_TILE_BYTES,
            "tile_crc32": f"0x{binascii.crc32(tile_bytes) & 0xFFFFFFFF:08x}",
            "tile_sha256": sha256(tile_bytes),
            "quantization_sha256": sha256(
                (project_root / f"ml/weights/{modality}_quantization.json").read_bytes()
            ),
            "preprocessing_sha256": result["source_sha256"][sources[0]],
            "cnn_arithmetic_sha256": result["source_sha256"][sources[1]],
            "hamming_sha256": result["source_sha256"][sources[2]],
            "twiddle_sha256": result["source_sha256"][sources[3]],
            "dataset_metadata_sha256": result["source_sha256"][sources[4]],
        }
        info["model_id"] = sha256(json.dumps(info, sort_keys=True).encode())
        result["models"][modality] = info
    return result


def default_entries(project_root: Path) -> list[Entry]:
    items = [
        ("eeg_cnn", "cnn", 0x0000_0000, "rtl/roms/eeg/cnn_weights.hex"),
        ("ecg_cnn", "cnn", 0x0001_0000, "rtl/roms/ecg/cnn_weights.hex"),
        ("emg_cnn", "cnn", 0x0002_0000, "rtl/roms/emg/cnn_weights.hex"),
        ("hamming", "stft", 0x0003_0000, "rtl/roms/hamming_coeff_rom.hex"),
        ("twiddle", "stft", 0x0003_1000, "rtl/roms/fft_twiddle_rom.hex"),
    ]
    entries = [
        Entry(
            name=name,
            kind=kind,
            ddr_addr=ddr,
            payload=read_hex_bytes(
                project_root / rel,
                32 if name == "twiddle" else 8,
                32 if name == "twiddle" else (CNN_TILE_BYTES if kind == "cnn" else 64),
            ),
        )
        for name, kind, ddr, rel in items
    ]
    entries.append(
        Entry(
            name="image_meta",
            kind="descriptor",
            ddr_addr=0x0003_2000,
            payload=b"biomed-weight-payload-biotfm\n",
        )
    )
    from common.weight_image import decode_weight_image

    for entry in entries:
        if entry.kind == "cnn":
            decode_weight_image(entry.payload, 6)
    return entries


def parse_extra_entry(spec: str, project_root: Path) -> Entry:
    try:
        name, kind, ddr_text, path_text = spec.split(":", 3)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "entry must be name:kind:ddr_hex:path, for example squeeze0:cnn:0x20000:weights.bin"
        ) from exc

    kind = kind.lower()
    if kind not in KIND_ID:
        raise argparse.ArgumentTypeError(f"unknown kind {kind!r}; expected one of {sorted(KIND_ID)}")

    path = Path(path_text)
    if not path.is_absolute():
        path = project_root / path

    if path.suffix.lower() in {".hex", ".mem"}:
        payload = read_hex_bytes(path)
    else:
        payload = path.read_bytes()

    return Entry(name=name, kind=kind, ddr_addr=int(ddr_text, 0), payload=payload)


def build_image(entries: list[Entry]) -> tuple[bytes, dict]:
    if not 1 <= len(entries) <= 16:
        raise ValueError("entry count must be 1..16")
    allowlist = {
        "eeg_cnn": ("cnn", 0x0000_0000, CNN_TILE_BYTES),
        "ecg_cnn": ("cnn", 0x0001_0000, CNN_TILE_BYTES),
        "emg_cnn": ("cnn", 0x0002_0000, CNN_TILE_BYTES),
        "hamming": ("stft", 0x0003_0000, 64),
        "twiddle": ("stft", 0x0003_1000, 128),
        "image_meta": ("descriptor", 0x0003_2000, None),
    }
    if not {"eeg_cnn", "ecg_cnn", "emg_cnn"} <= {entry.name for entry in entries}:
        raise ValueError("system image requires EEG/ECG/EMG CNN entries")

    from common.weight_image import decode_weight_image

    names = set()
    for i, entry in enumerate(entries):
        if entry.name in names:
            raise ValueError(f"duplicate entry {entry.name}")
        names.add(entry.name)
        expected = allowlist.get(entry.name)
        if (
            expected is None
            or (entry.kind, entry.ddr_addr) != expected[:2]
            or (expected[2] is not None and len(entry.payload) != expected[2])
            or (entry.name == "image_meta" and not 1 <= len(entry.payload) <= 256)
        ):
            raise ValueError(f"entry {entry.name} violates the system destination/size allowlist")
        if entry.kind == "cnn":
            decode_weight_image(entry.payload, 6)
        if (
            entry.kind not in KIND_ID
            or not entry.payload
            or entry.ddr_addr < 0
            or entry.ddr_addr % 32
            or entry.ddr_addr + len(entry.payload) > (1 << 29)
        ):
            raise ValueError(f"invalid kind/payload/destination for {entry.name}")
        for other in entries[:i]:
            if (
                entry.ddr_addr < other.ddr_addr + len(other.payload)
                and other.ddr_addr < entry.ddr_addr + len(entry.payload)
            ):
                raise ValueError("overlapping DDR destinations")

    table_len = len(entries) * ENTRY_SIZE
    payload_start = align_up(IMAGE_HEADER_SIZE + table_len, PAYLOAD_ALIGN)

    cursor = payload_start
    payload = bytearray()
    for entry in entries:
        cursor = align_up(cursor, PAYLOAD_ALIGN)
        if len(payload) < cursor - payload_start:
            payload.extend(b"\x00" * (cursor - payload_start - len(payload)))
        entry.flash_offset = cursor
        payload.extend(entry.payload)
        cursor += len(entry.payload)

    image_len = payload_start + len(payload)
    if image_len > BOOT_ROM_DEPTH:
        raise ValueError(f"image size {image_len} exceeds boot ROM depth {BOOT_ROM_DEPTH}")
    payload_crc = binascii.crc32(payload) & 0xFFFFFFFF

    header = struct.pack(
        "<8sHHIII40s",
        MAGIC,
        VERSION,
        len(entries),
        IMAGE_HEADER_SIZE + table_len,
        image_len,
        payload_crc,
        b"\x00" * 40,
    )

    table = bytearray()
    manifest_entries = []
    for entry in entries:
        name = entry.name.encode("ascii")
        if len(name) > 15:
            raise ValueError(f"entry name {entry.name!r} is too long; max 15 ASCII bytes")
        table.extend(
            struct.pack(
                "<16sHHIIII28s",
                name,
                KIND_ID[entry.kind],
                0,
                entry.flash_offset,
                entry.ddr_addr,
                len(entry.payload),
                entry.crc32,
                b"\x00" * 28,
            )
        )
        manifest_entries.append(
            {
                "name": entry.name,
                "kind": entry.kind,
                "flash_offset": entry.flash_offset,
                "ddr_addr": entry.ddr_addr,
                "size": len(entry.payload),
                "crc32": f"0x{entry.crc32:08x}",
                "sha256": sha256(entry.payload),
                "word_bits": 32 if entry.name == "twiddle" else 8,
                "byte_order": "little",
            }
        )

    pre_payload_pad = b"\x00" * (payload_start - len(header) - len(table))
    image = header + bytes(table) + pre_payload_pad + bytes(payload)
    manifest = {
        "magic": MAGIC.decode("ascii"),
        "version": VERSION,
        "payload_representation_version": PAYLOAD_REPRESENTATION_VERSION,
        "image_sha256": sha256(image),
        "entry_count": len(entries),
        "header_and_table_bytes": IMAGE_HEADER_SIZE + table_len,
        "payload_start": payload_start,
        "image_len": len(image),
        "payload_crc32": f"0x{payload_crc:08x}",
        "payload_align": PAYLOAD_ALIGN,
        "boot_rom_depth": BOOT_ROM_DEPTH,
        "entries": manifest_entries,
    }
    return image, manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--out", type=Path, default=Path("ml/weights/biomed_weights.bin"))
    parser.add_argument("--manifest", type=Path, default=Path("ml/weights/biomed_weights_manifest.json"))
    parser.add_argument(
        "--entry",
        action="append",
        default=[],
        help="extra payload as name:kind:ddr_hex:path; kind is cnn, stft, or descriptor",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail-closed ROM prebuild: validate source widths/depths and boot ROM mirror without writes",
    )
    args = parser.parse_args()

    project_root = args.project_root.resolve()
    entries = default_entries(project_root)
    entries.extend(parse_extra_entry(spec, project_root) for spec in args.entry)

    image, manifest = build_image(entries)
    manifest["provenance"] = provenance(project_root)

    out = args.out if args.out.is_absolute() else project_root / args.out
    manifest_path = args.manifest if args.manifest.is_absolute() else project_root / args.manifest
    hex_mirrors = [
        project_root / "rtl" / "roms" / "biomed_weights.hex",
    ]
    rom_image = image + bytes(BOOT_ROM_DEPTH - len(image))
    hex_text = "\n".join(f"{byte:02x}" for byte in rom_image) + "\n"
    manifest["rom_sha256"] = sha256(rom_image)

    if args.check:
        for mirror in hex_mirrors:
            if read_hex_bytes(mirror, 8, BOOT_ROM_DEPTH) != rom_image:
                raise ValueError(f"stale or mismatched ROM copy: {mirror}")
        print(
            json.dumps(
                {
                    "status": "PASS",
                    "version": VERSION,
                    "image_len": len(image),
                    "rom_depth": BOOT_ROM_DEPTH,
                    "rom_sha256": manifest["rom_sha256"],
                    "provenance": manifest["provenance"],
                },
                indent=2,
            )
        )
        return 0

    out.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(image)
    for mirror in hex_mirrors:
        mirror.parent.mkdir(parents=True, exist_ok=True)
        mirror.write_text(hex_text, encoding="ascii")
    manifest["hex_mirrors"] = [str(path.relative_to(project_root)) for path in hex_mirrors]
    manifest["boot_rom_depth"] = BOOT_ROM_DEPTH
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    print(f"Wrote {out} ({len(image)} bytes)")
    print(f"Wrote {manifest_path}")
    for mirror in hex_mirrors:
        print(f"Wrote {mirror}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
