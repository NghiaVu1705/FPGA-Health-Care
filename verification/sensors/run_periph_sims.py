#!/usr/bin/env python3
"""Isolated dual-simulator cocotb runner for peripheral master & acquisition RTL.

Runs all 4 peripheral testbenches on BOTH Icarus Verilog and Verilator with
all build artifacts, logs, and JUnit XML files strictly placed under
--scratch-dir (never inside the repository).
"""

import argparse
import os
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from cocotb_tools.runner import get_runner

REPO_ROOT = Path(__file__).resolve().parents[2]
RTL_DIR = REPO_ROOT / "rtl" / "peripherals"
TESTS_DIR = Path(__file__).resolve().parent

SUITES = [
    ("watchdog_timer", RTL_DIR / "watchdog_timer.v", "test_watchdog_timer"),
    ("spi_master", RTL_DIR / "spi_master.v", "test_spi_master"),
    ("i2c_master", RTL_DIR / "i2c_master.v", "test_i2c_master"),
    ("sensor_acq_ctrl", RTL_DIR / "sensor_acq_ctrl.v", "test_sensor_acq_ctrl"),
]


def parse_results_xml(xml_path: Path):
    tree = ET.parse(xml_path)
    root = tree.getroot()
    total = 0
    failures = 0
    for tc in root.iter("testcase"):
        total += 1
        if tc.find("failure") is not None or tc.find("error") is not None:
            failures += 1
    return total, failures


def run_one(sim: str, top: str, rtl_path: Path, test_module: str, scratch: Path):
    build_dir = scratch / f"sim_build_{sim}_{top}"
    test_dir = scratch / f"sim_run_{sim}_{top}"
    build_dir.mkdir(parents=True, exist_ok=True)
    test_dir.mkdir(parents=True, exist_ok=True)
    results_xml = test_dir / f"results_{sim}_{top}.xml"

    runner = get_runner(sim)
    build_args = ["-g2005", "-Wall"] if sim == "icarus" else ["-Wall", "--timing"]
    runner.build(
        sources=[rtl_path],
        hdl_toplevel=top,
        build_dir=build_dir,
        build_args=build_args,
        always=True,
    )

    env = {
        "PYTHONPATH": str(TESTS_DIR),
        "PYTHONDONTWRITEBYTECODE": "1",
        "FUNCTIONAL_COVERAGE_FILE": str(scratch / "cov.jsonl"),
    }
    runner.test(
        hdl_toplevel=top,
        test_module=test_module,
        build_dir=build_dir,
        test_dir=test_dir,
        results_xml=str(results_xml),
        extra_env=env,
    )

    total, failures = parse_results_xml(results_xml)
    return total, failures


def main():
    parser = argparse.ArgumentParser(description="Run peripheral cocotb tests on Icarus and Verilator.")
    parser.add_argument(
        "--scratch-dir",
        type=Path,
        default=Path(os.environ.get("RTL_PERIPH_SCRATCH", tempfile.gettempdir())) / "rtl_periph_sims",
        help="Directory outside repo for all build/log/XML outputs.",
    )
    parser.add_argument(
        "--sims",
        nargs="+",
        default=["icarus", "verilator"],
        choices=["icarus", "verilator"],
        help="Simulators to run.",
    )
    parser.add_argument(
        "--modules",
        nargs="+",
        default=[s[0] for s in SUITES],
        choices=[s[0] for s in SUITES],
        help="Modules to test.",
    )
    args = parser.parse_args()

    scratch = args.scratch_dir.resolve()
    if REPO_ROOT in scratch.parents or scratch == REPO_ROOT:
        print(f"ERROR: --scratch-dir must be outside repo ({REPO_ROOT}), got {scratch}", file=sys.stderr)
        return 2
    scratch.mkdir(parents=True, exist_ok=True)

    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    os.environ["FUNCTIONAL_COVERAGE_FILE"] = str(scratch / "cov.jsonl")

    summary = []
    any_fail = False
    for sim in args.sims:
        for top, rtl_path, test_mod in SUITES:
            if top not in args.modules:
                continue
            print(f"\n=== [{sim}] {top} ({test_mod}) ===", flush=True)
            total, failures = run_one(sim, top, rtl_path, test_mod, scratch)
            passed = total - failures
            status = "PASS" if (total > 0 and failures == 0) else "FAIL"
            if status != "PASS":
                any_fail = True
            summary.append((sim, top, passed, total, status))
            print(f"--- [{sim}] {top}: {passed}/{total} {status} ---", flush=True)

    print("\n================ PERIPHERAL SIM SUMMARY ================")
    for sim, top, passed, total, status in summary:
        print(f"  {sim:10s} | {top:16s} | {passed:2d}/{total:2d} | {status}")
    print("========================================================")
    return 1 if any_fail else 0


if __name__ == "__main__":
    sys.exit(main())
