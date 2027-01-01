#!/usr/bin/env python3
"""Pre-layout Yosys SKY130 synthesis + OpenSTA timing driver.

STRICTLY NO AUTO-LAYOUT: runs ONLY Yosys standard-cell synthesis and OpenSTA
pre-layout (zero-wireload) timing analysis. All outputs, netlists, JSON stats,
and STA logs are written exclusively into --out-dir (outside the repository).
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parents[2]
ASIC_RTL = REPO_ROOT / "asic" / "rtl"
PERIPH_RTL = REPO_ROOT / "rtl" / "peripherals"
DISPLAY_RTL = REPO_ROOT / "rtl" / "display"
ASIC_SCRIPTS = REPO_ROOT / "asic" / "scripts"
ASIC_SDC = REPO_ROOT / "asic" / "constraints" / "asic_nonai_subsystem.sdc"


def discover_yosys() -> str:
    env_bin = os.environ.get("YOSYS_BIN")
    if env_bin and Path(env_bin).is_file():
        return env_bin
    which_bin = shutil.which("yosys")
    if which_bin:
        return which_bin
    for cand in (Path("/opt/homebrew/bin/yosys"), Path("/usr/local/bin/yosys")):
        if cand.is_file():
            return str(cand)
    return "yosys"


def discover_sta() -> str:
    candidates = []
    env_bin = os.environ.get("OPENSTA_BIN")
    if env_bin:
        candidates.append(Path(env_bin))
    which_bin = shutil.which("sta")
    if which_bin:
        candidates.append(Path(which_bin))
    or_root = os.environ.get("OPENROAD_ROOT")
    if or_root:
        candidates.append(Path(or_root) / "ORFS_Source" / "tools" / "install" / "OpenROAD" / "bin" / "sta")
        candidates.append(Path(or_root) / "tools" / "install" / "OpenROAD" / "bin" / "sta")
    home = Path.home()
    candidates.append(home / "Documents" / "OpenROAD" / "ORFS_Source" / "tools" / "install" / "OpenROAD" / "bin" / "sta")
    candidates.append(home / "Documents" / "OpenROAD" / "tools" / "install" / "OpenROAD" / "bin" / "sta")
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return "sta"


def discover_sky130_liberty() -> str:
    lib_rel_pdk = Path("sky130A") / "libs.ref" / "sky130_fd_sc_hd" / "lib" / "sky130_fd_sc_hd__tt_025C_1v80.lib"
    lib_rel_orfs = Path("ORFS_Source") / "flow" / "platforms" / "sky130hd" / "lib" / "sky130_fd_sc_hd__tt_025C_1v80.lib"
    candidates = []
    env_lib = os.environ.get("SKY130_LIB")
    if env_lib:
        candidates.append(Path(env_lib))
    pdk_root = os.environ.get("PDK_ROOT")
    if pdk_root:
        candidates.append(Path(pdk_root) / lib_rel_pdk)
    or_root = os.environ.get("OPENROAD_ROOT")
    if or_root:
        candidates.append(Path(or_root) / lib_rel_orfs)
    home = Path.home()
    candidates.append(home / ".volare" / lib_rel_pdk)
    candidates.append(home / "Documents" / "OpenROAD" / lib_rel_orfs)
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    raise FileNotFoundError(
        "Could not locate SKY130 Liberty file (sky130_fd_sc_hd__tt_025C_1v80.lib). "
        "Set SKY130_LIB, PDK_ROOT, or OPENROAD_ROOT."
    )


def get_block_catalog():
    return {
        "wishbone_apb_bridge": {
            "top": "wishbone_apb_bridge",
            "rtl": [ASIC_RTL / "wishbone_apb_bridge.v"],
            "defines": [],
            "params": {},
        },
        "sram_wrapper_sky130_2kb_macro": {
            "top": "sram_wrapper_sky130",
            "rtl": [ASIC_RTL / "sram_wrapper_sky130.v"],
            "defines": ["USE_SKY130_OPENRAM_MACRO", "SKY130_SRAM_BLACKBOX_STUB"],
            "params": {"ADDR_WIDTH": 9, "DATA_WIDTH": 32, "NUM_PORTS": 2, "BACKEND": 1},
            "has_blackbox": True,
        },
        "sram_wrapper_sky130_32kb_macro": {
            "top": "sram_wrapper_sky130",
            "rtl": [ASIC_RTL / "sram_wrapper_sky130.v"],
            "defines": ["USE_SKY130_OPENRAM_MACRO", "SKY130_SRAM_BLACKBOX_STUB"],
            "params": {"ADDR_WIDTH": 13, "DATA_WIDTH": 32, "NUM_PORTS": 2, "BACKEND": 1},
            "has_blackbox": True,
        },
        "sram_wrapper_sky130_256b_ff": {
            "top": "sram_wrapper_sky130",
            "rtl": [ASIC_RTL / "sram_wrapper_sky130.v"],
            "defines": [],
            "params": {"ADDR_WIDTH": 6, "DATA_WIDTH": 32, "NUM_PORTS": 2, "BACKEND": 0},
        },
        "asic_boot_diag_ctrl": {
            "top": "asic_boot_diag_ctrl",
            "rtl": [ASIC_RTL / "asic_boot_diag_ctrl.v"],
            "defines": [],
            "params": {},
        },
        "analog_ctrl_if": {
            "top": "analog_ctrl_if",
            "rtl": [ASIC_RTL / "analog_ctrl_if.v"],
            "defines": [],
            "params": {},
        },
        "asic_top_glue": {
            "top": "asic_top_glue",
            "rtl": [ASIC_RTL / "asic_top_glue.v"],
            "defines": [],
            "params": {},
        },
        "watchdog_timer": {
            "top": "watchdog_timer",
            "rtl": [PERIPH_RTL / "watchdog_timer.v"],
            "defines": [],
            "params": {},
        },
        "spi_master": {
            "top": "spi_master",
            "rtl": [PERIPH_RTL / "spi_master.v"],
            "defines": [],
            "params": {},
        },
        "i2c_master": {
            "top": "i2c_master",
            "rtl": [PERIPH_RTL / "i2c_master.v"],
            "defines": [],
            "params": {},
        },
        "sensor_acq_ctrl": {
            "top": "sensor_acq_ctrl",
            "rtl": [PERIPH_RTL / "sensor_acq_ctrl.v"],
            "defines": [],
            "params": {},
        },
        "spi_tft_ctrl": {
            "top": "spi_tft_ctrl",
            "rtl": [DISPLAY_RTL / "spi_tft_ctrl.v"],
            "defines": [],
            "params": {},
        },
        "uart_waveform_streamer": {
            "top": "uart_waveform_streamer",
            "rtl": [DISPLAY_RTL / "uart_waveform_streamer.v"],
            "defines": [],
            "params": {},
        },
        "asic_nonai_subsystem_top": {
            "top": "asic_nonai_subsystem_top",
            "rtl": [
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
            "defines": ["USE_SKY130_OPENRAM_MACRO", "SKY130_SRAM_BLACKBOX_STUB"],
            "params": {"SRAM_BACKEND": 1},
            "has_blackbox": True,
        },
    }


def parse_yosys_stats(stat_json_path: Path):
    data = json.loads(stat_json_path.read_text())
    design = data.get("design", {})
    cells_by_type = design.get("num_cells_by_type", {})

    total_stdcells = 0
    seq_cells = 0
    comb_cells = 0
    macro_cells = 0

    for ctype, count in cells_by_type.items():
        if ctype.startswith("sky130_sram_"):
            macro_cells += count
        elif ctype.startswith("sky130_fd_sc_hd__"):
            total_stdcells += count
            if re.search(r"__[es]?d[fl]", ctype):
                seq_cells += count
            else:
                comb_cells += count
        else:
            macro_cells += count

    return {
        "total_stdcells": total_stdcells,
        "comb_cells": comb_cells,
        "seq_cells": seq_cells,
        "macro_cells": macro_cells,
        "stdcell_area_um2": round(float(design.get("area", 0.0)), 3),
        "cells_by_type_count": len(cells_by_type),
    }


def _parse_worst_check_block(section_text: str):
    """Parse OpenSTA report_checks output that may contain multiple path groups,
    returning the single path block with the minimum (worst) slack."""
    if not section_text or "Startpoint:" not in section_text:
        return None
    chunks = re.split(r"(?=Startpoint:)", section_text)
    worst = None
    for ch in chunks:
        if not ch.startswith("Startpoint:"):
            continue
        slack_m = re.search(r"(-?[0-9.]+)\s+slack\s+\((MET|VIOLATED)\)", ch)
        if not slack_m:
            continue
        slack_val = float(slack_m.group(1))
        if worst is None or slack_val < worst["slack"]:
            sp_m = re.search(r"Startpoint:\s+(.+)", ch)
            ep_m = re.search(r"Endpoint:\s+(.+)", ch)
            grp_m = re.search(r"Path Group:\s+(.+)", ch)
            arr_m = re.search(r"(-?[0-9.]+)\s+data arrival time", ch)
            worst = {
                "slack": slack_val,
                "startpoint": sp_m.group(1).strip() if sp_m else "N/A",
                "endpoint": ep_m.group(1).strip() if ep_m else "N/A",
                "group": grp_m.group(1).strip() if grp_m else "N/A",
                "arrival": round(float(arr_m.group(1)), 4) if arr_m else None,
            }
    return worst


def parse_sta_log(log_text: str, clk_period_ns: float):
    def find_float(pattern, text):
        m = re.search(pattern, text)
        return float(m.group(1)) if m else None

    wns_rep = find_float(r"wns\s+max\s+(-?[0-9.]+)", log_text)
    if wns_rep is None:
        wns_rep = find_float(r"wns\s+(-?[0-9.]+)", log_text)
    tns = find_float(r"tns\s+max\s+(-?[0-9.]+)", log_text)
    if tns is None:
        tns = find_float(r"tns\s+(-?[0-9.]+)", log_text)

    setup_sec = ""
    if "--- WORST_SETUP_PATH ---" in log_text and "--- WORST_HOLD_PATH ---" in log_text:
        setup_sec = log_text.split("--- WORST_SETUP_PATH ---", 1)[1].split("--- WORST_HOLD_PATH ---", 1)[0]
    worst_setup = _parse_worst_check_block(setup_sec)

    r2r_sec = ""
    if "--- WORST_REG2REG_PATH ---" in log_text:
        r2r_sec = log_text.split("--- WORST_REG2REG_PATH ---", 1)[1]
    worst_r2r = _parse_worst_check_block(r2r_sec)

    hold_sec = ""
    if "--- WORST_HOLD_PATH ---" in log_text and "--- WORST_REG2REG_PATH ---" in log_text:
        hold_sec = log_text.split("--- WORST_HOLD_PATH ---", 1)[1].split("--- WORST_REG2REG_PATH ---", 1)[0]
    worst_hold = _parse_worst_check_block(hold_sec)

    eff_wns = worst_setup["slack"] if worst_setup is not None else (wns_rep if wns_rep is not None else 0.0)
    io_min_period_ns = max(0.01, clk_period_ns - eff_wns) if eff_wns is not None else None
    io_fmax_mhz = (1000.0 / io_min_period_ns) if io_min_period_ns is not None else None

    r2r_min_period_ns = None
    r2r_fmax_mhz = None
    if worst_r2r is not None:
        r2r_min_period_ns = max(0.01, clk_period_ns - worst_r2r["slack"])
        r2r_fmax_mhz = round(1000.0 / r2r_min_period_ns, 2)

    return {
        "clk_period_ns": clk_period_ns,
        "target_mhz": round(1000.0 / clk_period_ns, 2),
        "wns_ns": round(eff_wns, 4) if eff_wns is not None else None,
        "tns_ns": round(tns, 4) if tns is not None else 0.0,
        "hold_slack_ns": round(worst_hold["slack"], 4) if worst_hold is not None else None,
        "min_period_ns": round(r2r_min_period_ns, 4) if r2r_min_period_ns is not None else (
            round(io_min_period_ns, 4) if io_min_period_ns is not None else None
        ),
        "fmax_mhz": r2r_fmax_mhz if r2r_fmax_mhz is not None else (
            round(io_fmax_mhz, 2) if io_fmax_mhz is not None else None
        ),
        "io_constrained_fmax_mhz": round(io_fmax_mhz, 2) if io_fmax_mhz is not None else None,
        "reg2reg_fmax_mhz": r2r_fmax_mhz,
        "reg2reg_arrival_ns": worst_r2r["arrival"] if worst_r2r is not None else None,
        "reg2reg_startpoint": worst_r2r["startpoint"] if worst_r2r is not None else "N/A",
        "reg2reg_endpoint": worst_r2r["endpoint"] if worst_r2r is not None else "N/A",
        "worst_startpoint": worst_setup["startpoint"] if worst_setup is not None else "N/A",
        "worst_endpoint": worst_setup["endpoint"] if worst_setup is not None else "N/A",
        "worst_arrival_ns": worst_setup["arrival"] if worst_setup is not None else None,
    }


def write_blackbox_sta_stub(out_dir: Path) -> Path:
    stub = out_dir / "sky130_sram_blackbox_sta.v"
    stub.write_text(
        "module sky130_sram_2kbyte_1rw1r_32x512_8 (\n"
        "  input clk0, input csb0, input web0, input [3:0] wmask0,\n"
        "  input [8:0] addr0, input [31:0] din0, output [31:0] dout0,\n"
        "  input clk1, input csb1, input [8:0] addr1, output [31:0] dout1\n"
        ");\n"
        "endmodule\n"
    )
    return stub


def run_block(name: str, spec: dict, out_dir: Path, periods_ns: list, yosys_bin: str, sta_bin: str, liberty: str):
    missing = [str(p) for p in spec["rtl"] if not p.exists()]
    if missing:
        raise FileNotFoundError(f"Missing RTL files for {name}: {missing}")

    blk_dir = out_dir / name
    blk_dir.mkdir(parents=True, exist_ok=True)

    primary_period = periods_ns[0]
    netlist_path = blk_dir / f"{name}_sky130.v"
    stat_json_path = blk_dir / f"{name}_stat.json"
    stat_txt_path = blk_dir / f"{name}_stat.txt"
    yosys_log = blk_dir / f"{name}_yosys.log"

    abc_constr = out_dir / "abc_sky130.constr"
    abc_constr.write_text(
        "set_driving_cell sky130_fd_sc_hd__buf_2\n"
        "set_load 0.05\n"
    )

    env = os.environ.copy()
    env.update(
        {
            "SYNTH_TOP": spec["top"],
            "SYNTH_RTL_FILES": " ".join(str(p) for p in spec["rtl"]),
            "SYNTH_LIBERTY": liberty,
            "SYNTH_OUT_NETLIST": str(netlist_path),
            "SYNTH_OUT_STAT_JSON": str(stat_json_path),
            "SYNTH_OUT_STAT_TXT": str(stat_txt_path),
            "SYNTH_ABC_PERIOD_PS": str(int(round(primary_period * 1000.0))),
            "SYNTH_ABC_CONSTR": str(abc_constr),
            "SYNTH_DEFINES": " ".join(spec.get("defines", [])),
            "SYNTH_PARAMS": " ".join(f"{k}={v}" for k, v in spec.get("params", {}).items()),
        }
    )

    print(f"[YOSYS] Synthesizing {name} (top={spec['top']}, target={primary_period} ns)...")
    res = subprocess.run(
        [yosys_bin, "-c", str(ASIC_SCRIPTS / "synth_sky130.tcl")],
        env=env,
        capture_output=True,
        text=True,
    )
    yosys_log.write_text(res.stdout + "\n" + res.stderr)
    if res.returncode != 0:
        raise RuntimeError(f"Yosys failed for {name} (rc={res.returncode}). See {yosys_log}")

    stats = parse_yosys_stats(stat_json_path)

    extra_v = ""
    if spec.get("has_blackbox"):
        extra_v = str(write_blackbox_sta_stub(out_dir))

    sta_results = {}
    for per in periods_ns:
        sta_log = blk_dir / f"{name}_sta_{per:.1f}ns.log"
        sta_env = os.environ.copy()
        sta_env.update(
            {
                "STA_TOP": spec["top"],
                "STA_NETLIST": str(netlist_path),
                "STA_LIBERTY": liberty,
                "STA_SDC": str(ASIC_SDC),
                "STA_EXTRA_VERILOG": extra_v,
                "ASIC_CLK_PERIOD_NS": f"{per}",
            }
        )
        print(f"[STA]   Analyzing {name} @ {per} ns ({1000.0/per:.1f} MHz)...")
        sres = subprocess.run(
            [sta_bin, "-no_init", "-exit", str(ASIC_SCRIPTS / "sta_prelayout.tcl")],
            env=sta_env,
            capture_output=True,
            text=True,
        )
        full_log = sres.stdout + "\n" + sres.stderr
        sta_log.write_text(full_log)
        if sres.returncode != 0:
            raise RuntimeError(f"OpenSTA failed for {name} @ {per}ns (rc={sres.returncode}). See {sta_log}")
        sta_results[f"{per:.1f}ns"] = parse_sta_log(full_log, per)

    return {"block": name, "top": spec["top"], "yosys": stats, "sta": sta_results}


def main():
    parser = argparse.ArgumentParser(description="SKY130 pre-layout Yosys + OpenSTA driver.")
    parser.add_argument("--out-dir", required=True, help="Output directory in SCRATCH (never in repo)")
    parser.add_argument(
        "--blocks",
        nargs="+",
        default=[
            "wishbone_apb_bridge",
            "sram_wrapper_sky130_2kb_macro",
            "sram_wrapper_sky130_32kb_macro",
            "sram_wrapper_sky130_256b_ff",
            "asic_boot_diag_ctrl",
            "analog_ctrl_if",
            "asic_top_glue",
            "watchdog_timer",
            "spi_master",
            "i2c_master",
            "sensor_acq_ctrl",
            "spi_tft_ctrl",
            "uart_waveform_streamer",
            "asic_nonai_subsystem_top",
        ],
    )
    parser.add_argument("--periods-ns", nargs="+", type=float, default=[40.0, 20.0])
    parser.add_argument("--yosys", default=None, help="Path to yosys (auto-discovered if omitted)")
    parser.add_argument("--sta", default=None, help="Path to OpenSTA binary (auto-discovered if omitted)")
    parser.add_argument("--liberty", default=None, help="Path to SKY130 Liberty .lib (auto-discovered if omitted)")
    args = parser.parse_args()

    yosys_bin = args.yosys or discover_yosys()
    sta_bin = args.sta or discover_sta()
    liberty_path = args.liberty or discover_sky130_liberty()

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    catalog = get_block_catalog()

    report = {
        "scope": "PRE_LAYOUT_ZERO_WIRELOAD_ONLY",
        "liberty": liberty_path,
        "periods_ns": args.periods_ns,
        "blocks": [],
    }

    for blk in args.blocks:
        if blk not in catalog:
            raise SystemExit(f"Unknown block: {blk}")
        entry = run_block(blk, catalog[blk], out_dir, args.periods_ns, yosys_bin, sta_bin, liberty_path)
        report["blocks"].append(entry)

    summary_json = out_dir / "synth_sta_summary.json"
    summary_json.write_text(json.dumps(report, indent=2))

    print("\n================ SKY130 PRE-LAYOUT YOSYS + OPENSTA SUMMARY ================")
    hdr = f"{'Block':32s} | {'Cells':>6s} | {'Comb':>5s} | {'Seq':>4s} | {'Area(um2)':>10s} | {'WNS@40ns':>9s} | {'Hold@40ns':>9s} | {'WNS@20ns':>9s} | {'Fmax(MHz)':>9s}"
    print(hdr)
    print("-" * len(hdr))
    any_timing_viol = False
    for item in report["blocks"]:
        y = item["yosys"]
        s40 = item["sta"].get("40.0ns", {})
        s20 = item["sta"].get("20.0ns", {})
        w40 = f"{s40.get('wns_ns', 0.0):+.3f}" if s40 else "N/A"
        h40_val = s40.get("hold_slack_ns") if s40 else None
        h40 = f"{h40_val:+.3f}" if h40_val is not None else "N/A"
        w20 = f"{s20.get('wns_ns', 0.0):+.3f}" if s20 else "N/A"
        fm = s40.get("fmax_mhz") or s20.get("fmax_mhz") or 0.0
        for per_k, st_res in item["sta"].items():
            if st_res.get("wns_ns") is not None and st_res["wns_ns"] < 0.0:
                any_timing_viol = True
            if st_res.get("hold_slack_ns") is not None and st_res["hold_slack_ns"] < 0.0:
                any_timing_viol = True
        print(
            f"{item['block']:32s} | {y['total_stdcells']:6d} | {y['comb_cells']:5d} | "
            f"{y['seq_cells']:4d} | {y['stdcell_area_um2']:10.2f} | {w40:>9s} | {h40:>9s} | {w20:>9s} | {fm:9.2f}"
        )
    print("===========================================================================")
    print(f"JSON summary written to: {summary_json}")
    if any_timing_viol:
        print("ERROR: Timing violation (setup/recovery or hold/removal < 0) detected!", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
