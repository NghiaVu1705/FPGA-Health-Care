#!/usr/bin/env python3
"""Pack biomedical AI weights into one flash-loadable binary image.

The image format is intentionally simple so RTL, firmware, or a host utility can
parse it without a filesystem:

  64-byte image header
  N * 64-byte entry table
  256-byte aligned payload blobs

Each entry records flash offset, target DDR3 address, byte size, and CRC32.
"""

from __future__ import annotations

import argparse
import binascii
import json
import struct
from dataclasses import dataclass
from pathlib import Path


MAGIC = b"BMEDWGT1"
VERSION = 1
ENTRY_SIZE = 64
IMAGE_HEADER_SIZE = 64
PAYLOAD_ALIGN = 256
BOOT_ROM_DEPTH = 4096

KIND_ID = {
    "cnn": 1,
    "stft": 2,
    "scale": 3,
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


def read_hex_bytes(path: Path) -> bytes:
    values = []
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        values.append(int(line, 16) & 0xFF)
    return bytes(values)


def default_entries(project_root: Path) -> list[Entry]:
    items = [
        ("eeg_cnn", "cnn", 0x0000_0000, "rtl/gowin_bsram/eeg/cnn_weights.hex"),
        ("ecg_cnn", "cnn", 0x0000_1000, "rtl/gowin_bsram/ecg/cnn_weights.hex"),
        ("emg_cnn", "cnn", 0x0000_2000, "rtl/gowin_bsram/emg/cnn_weights.hex"),
        ("eeg_scale", "scale", 0x0000_3000, "rtl/gowin_bsram/eeg/scale_rom.hex"),
        ("ecg_scale", "scale", 0x0000_3100, "rtl/gowin_bsram/ecg/scale_rom.hex"),
        ("emg_scale", "scale", 0x0000_3200, "rtl/gowin_bsram/emg/scale_rom.hex"),
        ("hamming", "stft", 0x0001_0000, "rtl/gowin_bsram/hamming_coeff_rom.hex"),
        ("twiddle", "stft", 0x0001_1000, "rtl/gowin_bsram/fft_twiddle_rom.hex"),
    ]
    entries = [
        Entry(name=name, kind=kind, ddr_addr=ddr, payload=read_hex_bytes(project_root / rel))
        for name, kind, ddr, rel in items
    ]
    entries.append(
        Entry(
            name="image_meta",
            kind="descriptor",
            ddr_addr=0x0001_2000,
            payload=b"biomed-weight-image-v1\n",
        )
    )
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
            }
        )

    pre_payload_pad = b"\x00" * (payload_start - len(header) - len(table))
    image = header + bytes(table) + pre_payload_pad + bytes(payload)
    manifest = {
        "magic": MAGIC.decode("ascii"),
        "version": VERSION,
        "entry_count": len(entries),
        "header_and_table_bytes": IMAGE_HEADER_SIZE + table_len,
        "payload_start": payload_start,
        "image_len": len(image),
        "payload_crc32": f"0x{payload_crc:08x}",
        "payload_align": PAYLOAD_ALIGN,
        "entries": manifest_entries,
    }
    return image, manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--out", type=Path, default=Path("artifacts/weights/biomed_weights.bin"))
    parser.add_argument("--manifest", type=Path, default=Path("artifacts/weights/biomed_weights_manifest.json"))
    parser.add_argument(
        "--entry",
        action="append",
        default=[],
        help="extra payload as name:kind:ddr_hex:path; kind is cnn, stft, scale, or descriptor",
    )
    args = parser.parse_args()

    project_root = args.project_root.resolve()
    entries = default_entries(project_root)
    entries.extend(parse_extra_entry(spec, project_root) for spec in args.entry)

    image, manifest = build_image(entries)

    out = args.out if args.out.is_absolute() else project_root / args.out
    manifest_path = args.manifest if args.manifest.is_absolute() else project_root / args.manifest
    hex_mirrors = [
        project_root / "rtl" / "top" / "biomed_weights.hex",
        project_root / "verification" / "biomed_weights.hex",
    ]
    out.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(image)
    if len(image) > BOOT_ROM_DEPTH:
        raise ValueError(f"image size {len(image)} exceeds boot ROM depth {BOOT_ROM_DEPTH}")
    rom_image = image + bytes(BOOT_ROM_DEPTH - len(image))
    hex_text = "\n".join(f"{byte:02x}" for byte in rom_image) + "\n"
    for mirror in hex_mirrors:
        mirror.parent.mkdir(parents=True, exist_ok=True)
        mirror.write_text(hex_text, encoding="ascii")
    manifest["hex_mirrors"] = [str(path.relative_to(project_root)) for path in hex_mirrors]
    manifest["boot_rom_depth"] = BOOT_ROM_DEPTH
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")

    print(f"Wrote {out} ({len(image)} bytes)")
    print(f"Wrote {manifest_path}")
    for mirror in hex_mirrors:
        print(f"Wrote {mirror}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
