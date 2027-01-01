#!/usr/bin/env python3
"""Isolated cocotb test runner for ASIC digital subsystem blocks (Icarus + Verilator).

Writes all build artifacts, simulation logs, and XML results into --out-dir
(never inside the repository).
"""
import argparse
import os
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
sys.dont_write_bytecode = True

from cocotb_tools.runner import get_runner

REPO_ROOT = Path(__file__).resolve().parents[2]
ASIC_RTL = REPO_ROOT / "asic" / "rtl"
ASIC_VERIF = REPO_ROOT / "asic" / "verification"
PERIPH_RTL = REPO_ROOT / "rtl" / "peripherals"
DISPLAY_RTL = REPO_ROOT / "rtl" / "display"


def build_block_specs():
    return {
        "wishbone_apb_bridge": {
            "hdl_toplevel": "wishbone_apb_bridge",
            "test_module": "test_wishbone_apb_bridge",
            "sources": [ASIC_RTL / "wishbone_apb_bridge.v"],
            "parameters": {},
        },
        "wishbone_apb_bridge_caravan": {
            "hdl_toplevel": "wishbone_apb_bridge",
            "test_module": "test_wishbone_apb_bridge",
            "sources": [ASIC_RTL / "wishbone_apb_bridge.v"],
            "parameters": {"ACK_ON_ERR": 1},
        },
        "sram_wrapper_sky130_behav": {
            "hdl_toplevel": "sram_wrapper_sky130",
            "test_module": "test_sram_wrapper_sky130",
            "sources": [ASIC_RTL / "sram_wrapper_sky130.v"],
            "parameters": {"ADDR_WIDTH": 9, "DATA_WIDTH": 32, "NUM_PORTS": 2, "BACKEND": 0},
        },
        "sram_wrapper_sky130_banked": {
            "hdl_toplevel": "sram_wrapper_sky130",
            "test_module": "test_sram_wrapper_sky130",
            "sources": [ASIC_RTL / "sram_wrapper_sky130.v"],
            "parameters": {"ADDR_WIDTH": 10, "DATA_WIDTH": 32, "NUM_PORTS": 2, "BACKEND": 1},
        },
        "sram_wrapper_sky130_cf_sram": {
            "hdl_toplevel": "sram_wrapper_sky130",
            "test_module": "test_sram_wrapper_sky130",
            "sources": [ASIC_RTL / "sram_wrapper_sky130.v"],
            "parameters": {"ADDR_WIDTH": 10, "DATA_WIDTH": 32, "NUM_PORTS": 1, "BACKEND": 2},
        },
        "asic_boot_diag_ctrl": {
            "hdl_toplevel": "asic_boot_diag_ctrl",
            "test_module": "test_asic_boot_diag_ctrl",
            "sources": [ASIC_RTL / "asic_boot_diag_ctrl.v"],
            "parameters": {},
        },
        "analog_ctrl_if": {
            "hdl_toplevel": "analog_ctrl_if",
            "test_module": "test_analog_ctrl_if",
            "sources": [ASIC_RTL / "analog_ctrl_if.v"],
            "parameters": {},
        },
        "user_analog_project_wrapper": {
            "hdl_toplevel": "user_analog_project_wrapper",
            "test_module": "test_user_analog_project_wrapper",
            "sources": [
                ASIC_RTL / "wishbone_apb_bridge.v",
                ASIC_RTL / "asic_boot_diag_ctrl.v",
                ASIC_RTL / "analog_ctrl_if.v",
                ASIC_RTL / "asic_top_glue.v",
                ASIC_RTL / "asic_la_tie_bank.v",
                PERIPH_RTL / "watchdog_timer.v",
                PERIPH_RTL / "spi_master.v",
                PERIPH_RTL / "i2c_master.v",
                PERIPH_RTL / "sensor_acq_ctrl.v",
                DISPLAY_RTL / "spi_tft_ctrl.v",
                DISPLAY_RTL / "uart_waveform_streamer.v",
                ASIC_VERIF / "wrapper_sim_stubs.v",
                ASIC_RTL / "user_analog_project_wrapper.v",
            ],
            "parameters": {},
        },
        "caravan_boot_dv": {
            "hdl_toplevel": "user_analog_project_wrapper",
            "test_module": "test_caravan_boot_dv",
            "sources": [
                ASIC_RTL / "wishbone_apb_bridge.v",
                ASIC_RTL / "asic_boot_diag_ctrl.v",
                ASIC_RTL / "analog_ctrl_if.v",
                ASIC_RTL / "asic_top_glue.v",
                ASIC_RTL / "asic_la_tie_bank.v",
                PERIPH_RTL / "watchdog_timer.v",
                PERIPH_RTL / "spi_master.v",
                PERIPH_RTL / "i2c_master.v",
                PERIPH_RTL / "sensor_acq_ctrl.v",
                DISPLAY_RTL / "spi_tft_ctrl.v",
                DISPLAY_RTL / "uart_waveform_streamer.v",
                ASIC_VERIF / "wrapper_sim_stubs.v",
                ASIC_RTL / "user_analog_project_wrapper.v",
            ],
            "parameters": {},
        },
        "caravan_boot_dv_cf_sram": {
            "hdl_toplevel": "user_analog_project_wrapper",
            "test_module": "test_caravan_boot_dv",
            "sources": [
                ASIC_RTL / "wishbone_apb_bridge.v",
                ASIC_RTL / "asic_boot_diag_ctrl.v",
                ASIC_RTL / "analog_ctrl_if.v",
                ASIC_RTL / "asic_top_glue.v",
                ASIC_RTL / "asic_la_tie_bank.v",
                PERIPH_RTL / "watchdog_timer.v",
                PERIPH_RTL / "spi_master.v",
                PERIPH_RTL / "i2c_master.v",
                PERIPH_RTL / "sensor_acq_ctrl.v",
                DISPLAY_RTL / "spi_tft_ctrl.v",
                DISPLAY_RTL / "uart_waveform_streamer.v",
                ASIC_VERIF / "wrapper_sim_stubs.v",
                ASIC_RTL / "user_analog_project_wrapper.v",
            ],
            "parameters": {},
            "defines": {"USE_CF_SRAM_1024X32": 1},
        },
        "asic_nonai_subsystem_top": {
            "hdl_toplevel": "asic_nonai_subsystem_top",
            "test_module": "test_asic_nonai_subsystem_top",
            "sources": [
                ASIC_RTL / "wishbone_apb_bridge.v",
                ASIC_RTL / "sram_wrapper_sky130.v",
                ASIC_RTL / "asic_boot_diag_ctrl.v",
                ASIC_RTL / "analog_ctrl_if.v",
                PERIPH_RTL / "watchdog_timer.v",
                PERIPH_RTL / "spi_master.v",
                PERIPH_RTL / "i2c_master.v",
                PERIPH_RTL / "sensor_acq_ctrl.v",
                DISPLAY_RTL / "spi_tft_ctrl.v",
                DISPLAY_RTL / "uart_waveform_streamer.v",
                ASIC_RTL / "asic_nonai_subsystem_top.v",
            ],
            "parameters": {
                "TFT_RESET_ASSERT_CYCLES": 4,
                "TFT_RESET_RELEASE_CYCLES": 4,
                "TFT_SLPOUT_WAIT_CYCLES": 8,
            },
        },
        "asic_system_e2e": {
            "hdl_toplevel": "asic_nonai_subsystem_top",
            "test_module": "test_asic_system_e2e",
            "sources": [
                ASIC_RTL / "wishbone_apb_bridge.v",
                ASIC_RTL / "sram_wrapper_sky130.v",
                ASIC_RTL / "asic_boot_diag_ctrl.v",
                ASIC_RTL / "analog_ctrl_if.v",
                PERIPH_RTL / "watchdog_timer.v",
                PERIPH_RTL / "spi_master.v",
                PERIPH_RTL / "i2c_master.v",
                PERIPH_RTL / "sensor_acq_ctrl.v",
                DISPLAY_RTL / "spi_tft_ctrl.v",
                DISPLAY_RTL / "uart_waveform_streamer.v",
                ASIC_RTL / "asic_nonai_subsystem_top.v",
            ],
            "parameters": {
                "TFT_RESET_ASSERT_CYCLES": 4,
                "TFT_RESET_RELEASE_CYCLES": 4,
                "TFT_SLPOUT_WAIT_CYCLES": 8,
            },
        },
    }


def parse_results_xml(xml_path: Path):
    tree = ET.parse(xml_path)
    root = tree.getroot()
    total = 0
    failed = 0
    for tc in root.iter("testcase"):
        total += 1
        if tc.find("failure") is not None or tc.find("error") is not None:
            failed += 1
    return total, failed


def run_one(name: str, spec: dict, sim: str, out_dir: Path):
    missing = [str(p) for p in spec["sources"] if not p.exists()]
    if missing:
        raise FileNotFoundError(f"Missing sources for {name}: {missing}")

    build_dir = out_dir / "sim_build" / f"{name}_{sim}"
    build_dir.mkdir(parents=True, exist_ok=True)
    results_xml = build_dir / "results.xml"

    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = f"{ASIC_VERIF}:{REPO_ROOT}:{env.get('PYTHONPATH', '')}"
    if Path("/opt/homebrew/include/lz4.h").exists():
        env["CPATH"] = f"/opt/homebrew/include:{env.get('CPATH', '')}"
        env["LIBRARY_PATH"] = f"/opt/homebrew/lib:{env.get('LIBRARY_PATH', '')}"

    # Export into current process too so cocotb_tools.runner inherits it
    os.environ["PYTHONPATH"] = env["PYTHONPATH"]
    if "CPATH" in env:
        os.environ["CPATH"] = env["CPATH"]
        os.environ["LIBRARY_PATH"] = env["LIBRARY_PATH"]

    build_args = ["-Wall", "-Wno-fatal"] if sim == "verilator" else ["-g2005-sv"]

    runner = get_runner(sim)
    runner.build(
        sources=[str(p) for p in spec["sources"]],
        hdl_toplevel=spec["hdl_toplevel"],
        build_dir=str(build_dir),
        build_args=build_args,
        parameters=spec["parameters"],
        defines=spec.get("defines", {}),
        always=True,
    )
    runner.test(
        hdl_toplevel=spec["hdl_toplevel"],
        test_module=spec["test_module"],
        test_dir=str(build_dir),
        results_xml=str(results_xml),
        extra_env={
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": env["PYTHONPATH"],
            "ASIC_E2E_OUT_DIR": str(out_dir / f"{name}_{sim}_e2e_cli"),
        },
    )
    total, failed = parse_results_xml(results_xml)
    return total, failed


def main():
    parser = argparse.ArgumentParser(description="Run ASIC cocotb verification suites.")
    parser.add_argument("--out-dir", required=True, help="Scratch directory outside repo")
    parser.add_argument("--sim", choices=["icarus", "verilator", "both"], default="both")
    parser.add_argument(
        "--blocks",
        nargs="+",
        default=[
            "wishbone_apb_bridge",
            "wishbone_apb_bridge_caravan",
            "sram_wrapper_sky130_behav",
            "sram_wrapper_sky130_banked",
            "sram_wrapper_sky130_cf_sram",
            "asic_boot_diag_ctrl",
            "analog_ctrl_if",
            "asic_nonai_subsystem_top",
            "asic_system_e2e",
            "user_analog_project_wrapper",
            "caravan_boot_dv",
            "caravan_boot_dv_cf_sram",
        ],
    )
    args = parser.parse_args()

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    specs = build_block_specs()
    sims = ["icarus", "verilator"] if args.sim == "both" else [args.sim]

    summary = []
    any_fail = False
    for blk in args.blocks:
        if blk not in specs:
            print(f"ERROR: Unknown block '{blk}'", file=sys.stderr)
            sys.exit(2)
        for sim in sims:
            print(f"\n=== Running {blk} on {sim} ===")
            total, failed = run_one(blk, specs[blk], sim, out_dir)
            status = "PASS" if failed == 0 and total > 0 else "FAIL"
            if status != "PASS":
                any_fail = True
            summary.append((blk, sim, total - failed, total, status))

    print("\n================ ASIC VERIFICATION SUMMARY ================")
    for blk, sim, passed, total, status in summary:
        print(f"  {blk:30s} | {sim:9s} | {passed:2d}/{total:2d} | {status}")
    print("===========================================================")
    sys.exit(1 if any_fail else 0)


if __name__ == "__main__":
    main()
