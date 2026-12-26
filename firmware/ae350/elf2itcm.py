#!/usr/bin/env python3
"""Convert a flat RV32 binary image into Gowin RiscV_AE350_SOC ITCM byte-lane files.

Gowin's gw_itcm.v reads four hex files (`itcm0`, `itcm1`, `itcm2`, `itcm3`) from
`ITCM_INIT_PATH` via `$readmemh`. Word `i` (little-endian RV32 instruction/data)
is assembled as `{itcm3[i], itcm2[i], itcm1[i], itcm0[i]}`, with 1 hex byte
(2 hex characters) per line.
"""

import argparse
import hashlib
import pathlib
import sys

MAX_ITCM_BYTES = 64 * 1024  # ITCM_SIZE = 14 => 16,384 x 32-bit words = 64 KB


def split_bin_to_itcm(bin_path: pathlib.Path, out_dir: pathlib.Path, max_bytes: int = MAX_ITCM_BYTES) -> dict:
    raw = bytearray(bin_path.read_bytes())
    if len(raw) == 0:
        raise ValueError(f"Empty binary image: {bin_path}")
    if len(raw) > max_bytes:
        raise ValueError(f"Binary size {len(raw)} bytes exceeds ITCM limit {max_bytes} bytes")

    # Pad to 4-byte word boundary
    while len(raw) % 4 != 0:
        raw.append(0)

    out_dir.mkdir(parents=True, exist_ok=True)
    word_count = len(raw) // 4

    for lane in range(4):
        lines = [f"{raw[i + lane]:02x}" for i in range(0, len(raw), 4)]
        (out_dir / f"itcm{lane}").write_text("\n".join(lines) + "\n", encoding="ascii")

    # Round-trip verification: reconstruct binary from written itcm0..3
    lanes = []
    for lane in range(4):
        vals = [
            int(line.strip(), 16)
            for line in (out_dir / f"itcm{lane}").read_text(encoding="ascii").splitlines()
            if line.strip()
        ]
        if len(vals) != word_count:
            raise ValueError(f"itcm{lane} word count mismatch: {len(vals)} != {word_count}")
        lanes.append(vals)

    reconstructed = bytearray()
    for i in range(word_count):
        reconstructed.extend((lanes[0][i], lanes[1][i], lanes[2][i], lanes[3][i]))

    if reconstructed != raw:
        raise ValueError("Round-trip verification failed: reconstructed bytes differ from input binary")

    sha = hashlib.sha256(raw).hexdigest()
    return {
        "bytes": len(raw),
        "words": word_count,
        "sha256": sha,
        "out_dir": str(out_dir.resolve()),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("input_bin", type=pathlib.Path)
    ap.add_argument("out_dir", type=pathlib.Path)
    ap.add_argument("--max-bytes", type=int, default=MAX_ITCM_BYTES)
    args = ap.parse_args()

    info = split_bin_to_itcm(args.input_bin, args.out_dir, args.max_bytes)
    print(
        f"elf2itcm: OK {info['bytes']} B ({info['words']} words) -> "
        f"{info['out_dir']}/itcm{{0..3}} [sha256={info['sha256'][:16]}...]"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
