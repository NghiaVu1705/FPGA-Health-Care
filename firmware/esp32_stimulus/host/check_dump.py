#!/usr/bin/env python3
"""Check every host-compiled C++ ROM entry against original FPGA words."""
import sys
from pathlib import Path
import struct
ROOT = Path(__file__).resolve().parents[3]
expected = b""
for name in ("eeg", "ecg", "emg"):
    words = [int(t,16) for t in (ROOT/f"rtl/roms/replay_{name}.hex").read_text().split()]
    expected += struct.pack("<6144H", *words)
actual = Path(sys.argv[1]).read_bytes()
assert actual == expected, "C++ embedded arrays differ from FPGA source"
print(f"PASS all {len(expected)//2} embedded samples byte-for-byte against FPGA source")
