"""Isolated verification runner + host decoder pytest suite for Display RTL.

Runs strictly into a caller-specified scratch directory (never writing build,
log, cache, or coverage files into the repository):
  1. Verilator `--lint-only -Wall` on all 4 Display Verilog files (0 warnings).
  2. `test_spi_tft_ctrl.py` on BOTH Icarus (`iverilog`) and Verilator.
  3. `test_uart_waveform_streamer.py` on BOTH Icarus (`iverilog`) and Verilator.
  4. Host Python decoder unit tests (`firmware/sensors/display_uart_decoder.py`).

Also directly runnable under `pytest -v -o cache_dir=<SCRATCH>/pytest_cache
verification/sensors/run_display_sims.py` to execute the host decoder unit tests.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from firmware.sensors.display_uart_decoder import (
    FRAME_LEN,
    SOF0,
    SOF1,
    UartWaveformDecoder,
    crc8_poly07,
    encode_frame,
)

# ---------------------------------------------------------------------------
# Host Python decoder unit tests (discovered by pytest)
# ---------------------------------------------------------------------------


def test_crc8_smbus_known_vectors():
    """Verify CRC-8/SMBUS polynomial 0x07 against standard test vectors."""
    assert crc8_poly07(b"") == 0x00
    assert crc8_poly07(b"\x01") == 0x07
    assert crc8_poly07(b"123456789") == 0xF4


def test_decoder_roundtrip_and_signed_samples():
    """Verify encode/decode parity for positive, negative, and extreme int16."""
    samples = [
        (0, 0, 0x0, 0x0000, 0),
        (1, 1, 0x1, 0x7FFF, 32767),
        (2, 2, 0x2, 0x8000, -32768),
        (3, 15, 0xF, 0xFFFF, -1),
        (4, 3, 0x5, 0x1234, 0x1234),
    ]
    wire = b"".join(encode_frame(seq, ch, fl, u16) for seq, ch, fl, u16, _ in samples)
    dec = UartWaveformDecoder()
    # Feed byte-by-byte to exercise streaming state machine
    out = []
    for b in wire:
        out.extend(dec.feed(bytes((b,))))
    assert len(out) == len(samples)
    assert dec.stats.frames_ok == len(samples)
    assert dec.stats.crc_errors == 0
    assert dec.stats.resync_bytes == 0
    assert dec.stats.seq_gaps == 0
    for (seq, ch, fl, u16, i16), frame in zip(samples, out):
        assert frame.seq == seq
        assert frame.channel == ch
        assert frame.status_flags == fl
        assert frame.sample_u16 == u16
        assert frame.sample_i16 == i16


def test_decoder_resync_on_garbage_and_false_sof():
    """Verify recovery from leading noise, false 0xAA 0x55, and 1-bit CRC error."""
    f0 = encode_frame(10, 1, 0x0, 100)
    f1_bad = bytearray(encode_frame(11, 1, 0x0, 200))
    f1_bad[4] ^= 0x01  # flip 1 bit in SAMPLE_LO -> CRC must reject
    f2 = encode_frame(12, 1, 0x3, 300)

    # Prefix with garbage + fake SOF0 + fake SOF0/SOF1 + real frames
    stream = bytes([0x00, 0xFF, SOF0, 0x12, SOF0, SOF1]) + f0 + bytes(f1_bad) + f2
    dec = UartWaveformDecoder()
    out = dec.feed(stream)

    assert [f.seq for f in out] == [10, 12]
    assert out[0].sample_i16 == 100
    assert out[1].sample_i16 == 300 and out[1].status_flags == 0x3
    assert dec.stats.crc_errors >= 2  # fake SOF + corrupted f1_bad
    assert dec.stats.seq_gaps == 1
    assert dec.stats.missing_frames == 1
    assert dec.stats.resync_bytes > 0


def test_decoder_seq_wrap_duplicates_and_waveform_extraction():
    """Verify 8-bit sequence wrap (254->255->0->1), duplicate detection, channel split."""
    wire = (
        encode_frame(254, 0, 0, 10)
        + encode_frame(255, 1, 0, -20)
        + encode_frame(0, 0, 0, 30)
        + encode_frame(0, 0, 0, 30)  # duplicate seq
        + encode_frame(1, 1, 0, -40)
        + encode_frame(4, 2, 0, 50)  # gap of 2 frames (seq 2, 3 lost)
    )
    dec = UartWaveformDecoder()
    frames = dec.feed(wire)
    assert len(frames) == 6
    assert dec.stats.duplicate_seqs == 1
    assert dec.stats.seq_gaps == 1
    assert dec.stats.missing_frames == 2

    wf = dec.extract_waveforms(frames, signed=True)
    assert wf[0] == [10, 30, 30]
    assert wf[1] == [-20, -40]
    assert wf[2] == [50]


# ---------------------------------------------------------------------------
# Isolated Verilator lint + cocotb simulation orchestration
# ---------------------------------------------------------------------------


def _run_cmd(cmd, env, cwd, log_path: Path):
    log_path.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    log_path.write_text(proc.stdout, encoding="utf-8")
    return proc.returncode, proc.stdout


def _parse_junit(xml_path: Path):
    tree = ET.parse(xml_path)
    root = tree.getroot()
    cases = list(root.iter("testcase"))
    failures = sum(1 for c in cases if c.find("failure") is not None or c.find("error") is not None)
    return len(cases), len(cases) - failures, failures


def run_lint(scratch: Path, env: dict) -> bool:
    rtl_display = REPO_ROOT / "rtl" / "display"
    unit_dir = REPO_ROOT / "verification" / "tests" / "unit"
    checks = [
        ("spi_tft_ctrl", [rtl_display / "spi_tft_ctrl.v"]),
        ("spi_tft_waveform", [rtl_display / "spi_tft_waveform.v"]),
        (
            "spi_tft_waveform_bfm",
            [
                unit_dir / "spi_tft_waveform_bfm.v",
                rtl_display / "spi_tft_ctrl.v",
                rtl_display / "spi_tft_waveform.v",
            ],
        ),
        ("uart_waveform_streamer", [rtl_display / "uart_waveform_streamer.v"]),
    ]
    all_ok = True
    for top, sources in checks:
        cmd = [
            "verilator",
            "--lint-only",
            "-Wall",
            "--top-module",
            top,
            *[str(s) for s in sources],
        ]
        rc, out = _run_cmd(cmd, env, scratch, scratch / "logs" / f"lint_{top}.log")
        status = "PASS" if rc == 0 else "FAIL"
        print(f"[LINT] {top:24s}: {status}")
        if rc != 0:
            print(out)
            all_ok = False
    return all_ok


def run_cocotb_target(
    scratch: Path,
    base_env: dict,
    name: str,
    sim: str,
    toplevel: str,
    module: str,
    sources: list[Path],
    params: dict[str, int] | None = None,
) -> tuple[bool, int, int]:
    from cocotb_tools.runner import get_runner

    build_dir = scratch / f"sim_build_{name}_{sim}"
    build_dir.mkdir(parents=True, exist_ok=True)
    log_path = scratch / "logs" / f"{name}_{sim}.log"
    results_xml = build_dir / "results.xml"

    env = dict(base_env)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["FUNCTIONAL_COVERAGE_FILE"] = str(scratch / "cov.jsonl")
    env["PYTHONPATH"] = f"{REPO_ROOT}:{REPO_ROOT / 'verification'}" + (
        f":{env['PYTHONPATH']}" if env.get("PYTHONPATH") else ""
    )
    if sim == "verilator" and Path("/opt/homebrew/include/lz4.h").exists():
        env["CPATH"] = "/opt/homebrew/include" + (f":{env['CPATH']}" if env.get("CPATH") else "")
        env["LIBRARY_PATH"] = "/opt/homebrew/lib" + (
            f":{env['LIBRARY_PATH']}" if env.get("LIBRARY_PATH") else ""
        )

    # Execute cocotb runner in a clean subprocess so env/CWD stay strictly inside scratch.
    runner_code = f"""
import os, sys
from pathlib import Path
from cocotb_tools.runner import get_runner

runner = get_runner({sim!r})
build_args = {(["-Wno-fatal"] if sim == "verilator" else ["-g2005-sv"])!r}
runner.build(
    sources={[str(s) for s in sources]!r},
    hdl_toplevel={toplevel!r},
    parameters={params or {}!r},
    build_dir={str(build_dir)!r},
    build_args=build_args,
    always=True,
)
runner.test(
    hdl_toplevel={toplevel!r},
    test_module={module!r},
    build_dir={str(build_dir)!r},
    test_dir={str(build_dir)!r},
    results_xml={str(results_xml)!r},
)
"""
    rc, out = _run_cmd(
        [sys.executable, "-c", runner_code],
        env=env,
        cwd=build_dir,
        log_path=log_path,
    )
    if results_xml.exists():
        total, passed, failed = _parse_junit(results_xml)
    else:
        total, passed, failed = 0, 0, 1
    ok = rc == 0 and failed == 0 and total > 0
    print(f"[SIM ] {name:24s} ({sim:9s}): {'PASS' if ok else 'FAIL'} ({passed}/{total})")
    if not ok:
        print(out[-3000:])
    return ok, passed, total


def main() -> int:
    parser = argparse.ArgumentParser(description="Isolated display RTL verification runner")
    parser.add_argument(
        "--scratch",
        type=Path,
        required=True,
        help="Scratch output directory outside the repository",
    )
    args = parser.parse_args()
    scratch = args.scratch.resolve()
    scratch.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["FUNCTIONAL_COVERAGE_FILE"] = str(scratch / "cov.jsonl")

    all_ok = run_lint(scratch, env)

    rtl_display = REPO_ROOT / "rtl" / "display"
    unit_dir = REPO_ROOT / "verification" / "tests" / "unit"

    targets = [
        (
            "spi_tft_ctrl",
            "spi_tft_waveform_bfm",
            "tests.unit.test_spi_tft_ctrl",
            [
                unit_dir / "spi_tft_waveform_bfm.v",
                rtl_display / "spi_tft_ctrl.v",
                rtl_display / "spi_tft_waveform.v",
            ],
            {
                "SPI_DIV": 2,
                "RESET_ASSERT_CYCLES": 3,
                "RESET_RELEASE_CYCLES": 3,
                "SLPOUT_WAIT_CYCLES": 8,
            },
        ),
        (
            "uart_waveform_streamer",
            "uart_waveform_streamer",
            "sensors.test_uart_waveform_streamer",
            [rtl_display / "uart_waveform_streamer.v"],
            {"DEFAULT_BAUD_DIV": 217},
        ),
    ]

    for name, top, mod, srcs, params in targets:
        for sim in ("icarus", "verilator"):
            ok, _, _ = run_cocotb_target(scratch, env, name, sim, top, mod, srcs, params)
            all_ok = all_ok and ok

    # Run host decoder pytest suite into scratch cache
    pytest_cmd = [
        "pytest",
        "-v",
        "-o",
        f"cache_dir={scratch / 'pytest_cache'}",
        str(Path(__file__).resolve()),
    ]
    rc, out = _run_cmd(pytest_cmd, env, scratch, scratch / "logs" / "pytest_decoder.log")
    print(f"[PYT ] {'display_uart_decoder':24s}: {'PASS' if rc == 0 else 'FAIL'}")
    if rc != 0:
        print(out)
        all_ok = False

    print(f"\nOVERALL: {'PASS' if all_ok else 'FAIL'} (artifacts in {scratch})")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
