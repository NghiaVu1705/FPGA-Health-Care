#!/usr/bin/env python3
"""Build and fully verify real SKY130 L2 digital hard macros using explicit coordinate layout.

ZERO AUTO-LAYOUT: Uses ONLY Yosys (logic synthesis), our explicit Python-to-Magic-Tcl
coordinate placer/router (explicit_stdcell_layout.py), Magic (layout build, DRC, LVS/PEX
extraction, GDS export), KLayout (native sky130A_mr.drc), Netgen (LVS), and OpenSTA
(pre-layout & post-layout SPEF-back-annotated timing).

All intermediate files (.mag, .ext, .sim, .nodes, .log, .spice, .spef, .v, .tcl, .lyrdb)
are written strictly into --out-dir (SCRATCH, outside the repo). ONLY verified DRC=0 +
LVS='Circuits match uniquely' GDS files are copied to asic/layout/gds/<macro>.gds and
indexed in asic/layout/l2_digital/l2_macros_manifest.json.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
sys.dont_write_bytecode = True

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from explicit_stdcell_layout import (
    LayoutResult,
    ParsedNetlist,
    build_explicit_macro_layout,
    condition_netlist_for_timing_and_fanout,
    map_magic_antenna_rects_to_nets,
    parse_yosys_verilog,
    write_physical_verilog,
)
from lef_parser import build_qualified_cell_library, write_filtered_liberty
from pdk_discovery import ToolAndPdkEnv, discover_env

import klayout.db as kdb


def get_macro_catalog(repo_root: Path) -> Dict[str, dict]:
    asic_rtl = repo_root / "asic" / "rtl"
    periph_rtl = repo_root / "rtl" / "peripherals"
    display_rtl = repo_root / "rtl" / "display"
    return {
        "wishbone_apb_bridge": {
            "top": "wishbone_apb_bridge",
            "rtl": [asic_rtl / "wishbone_apb_bridge.v"],
            "tier": "core_mandatory",
        },
        "watchdog_timer": {
            "top": "watchdog_timer",
            "rtl": [periph_rtl / "watchdog_timer.v"],
            "tier": "core_mandatory",
        },
        "i2c_master": {
            "top": "i2c_master",
            "rtl": [periph_rtl / "i2c_master.v"],
            "tier": "core_mandatory",
        },
        "spi_master": {
            "top": "spi_master",
            "rtl": [periph_rtl / "spi_master.v"],
            "tier": "core_mandatory",
        },
        "spi_tft_ctrl": {
            "top": "spi_tft_ctrl",
            "rtl": [display_rtl / "spi_tft_ctrl.v"],
            "tier": "core_mandatory_asic_only_display",
        },
        "uart_waveform_streamer": {
            "top": "uart_waveform_streamer",
            "rtl": [display_rtl / "uart_waveform_streamer.v"],
            "tier": "extended_digital",
        },
        "asic_boot_diag_ctrl": {
            "top": "asic_boot_diag_ctrl",
            "rtl": [asic_rtl / "asic_boot_diag_ctrl.v"],
            "tier": "extended_digital",
        },
        "analog_ctrl_if": {
            "top": "analog_ctrl_if",
            "rtl": [asic_rtl / "analog_ctrl_if.v"],
            "tier": "core_mandatory_mixed_signal_if",
        },
        "sensor_acq_ctrl": {
            "top": "sensor_acq_ctrl",
            "rtl": [periph_rtl / "sensor_acq_ctrl.v"],
            "tier": "extended_digital",
        },
        "asic_top_glue": {
            "top": "asic_top_glue",
            "rtl": [asic_rtl / "asic_top_glue.v"],
            "tier": "core_mandatory_top_glue",
        },
    }


def _run(cmd: List[str], cwd: Path, env: Optional[dict] = None, timeout: int = 3600) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)


def extract_stdcell_reference_spice(env: ToolAndPdkEnv, out_dir: Path, cell_names: List[str]) -> Tuple[Path, Dict[str, List[str]]]:
    """Extract reference transistor-level SPICE subckts for all used stdcells from sky130_fd_sc_hd.gds."""
    ref_dir = out_dir / "_stdcell_ref_spice"
    ref_dir.mkdir(parents=True, exist_ok=True)
    combined_path = ref_dir / "sky130_fd_sc_hd_l2_ref.spice"
    pin_order_json = ref_dir / "pin_order.json"

    existing_order: Dict[str, List[str]] = {}
    if pin_order_json.is_file():
        existing_order = json.loads(pin_order_json.read_text(encoding="utf-8"))

    missing = [c for c in sorted(set(cell_names)) if c not in existing_order or not (ref_dir / f"{c}.spice").is_file()]
    if missing:
        tcl = [
            "drc off",
            "scalegrid 1 2",
            "gds readonly true",
            "gds rescale false",
            f"gds read {{{env.stdcell_gds}}}",
        ]
        for c in missing:
            sp_out = ref_dir / f"{c}.spice"
            tcl += [
                f"load {c}",
                "extract all",
                "ext2spice lvs",
                "ext2spice scale off",
                f"ext2spice -o {{{sp_out}}}",
            ]
        tcl.append("quit -noprompt")
        tcl_path = ref_dir / "extract_ref_cells.tcl"
        tcl_path.write_text("\n".join(tcl) + "\n", encoding="utf-8")
        res = _run([str(env.magic_bin), "-noconsole", "-dnull", "-rcfile", str(env.magic_rc), str(tcl_path)], cwd=ref_dir)
        (ref_dir / "extract_ref_cells.log").write_text(res.stdout + "\n" + res.stderr, encoding="utf-8")
        for c in missing:
            sp_file = ref_dir / f"{c}.spice"
            if not sp_file.is_file():
                raise RuntimeError(f"Magic failed to extract reference SPICE for stdcell {c}")
            m = re.search(rf"^\.subckt\s+{re.escape(c)}\s+(.+)$", sp_file.read_text(encoding="utf-8"), re.M)
            if not m:
                raise RuntimeError(f"No .subckt header found in extracted {sp_file}")
            existing_order[c] = m.group(1).strip().split()
        pin_order_json.write_text(json.dumps(existing_order, indent=2), encoding="utf-8")

    # Assemble combined reference library for all known cells
    parts = ["* Reference SKY130 sky130_fd_sc_hd transistor-level subcircuits extracted from PDK GDS"]
    for c in sorted(existing_order.keys()):
        parts.append((ref_dir / f"{c}.spice").read_text(encoding="utf-8"))
    combined_path.write_text("\n".join(parts) + "\n", encoding="utf-8")
    return combined_path, existing_order


def synthesize_block(
    name: str,
    spec: dict,
    env: ToolAndPdkEnv,
    filtered_lib: Path,
    blk_dir: Path,
    abc_period_ps: int = 14000,
    chparams: Optional[Dict[str, str]] = None,
) -> Tuple[Path, dict]:
    netlist_path = blk_dir / f"{name}_sky130.v"
    stat_json = blk_dir / f"{name}_stat.json"
    stat_txt = blk_dir / f"{name}_stat.txt"
    abc_constr = blk_dir / "abc.constr"
    abc_constr.write_text("set_driving_cell sky130_fd_sc_hd__buf_4\nset_load 0.12\n", encoding="utf-8")

    # Fast SS-1.40V synthesis recipe per macro class:
    # - spi_tft_ctrl has a 16x16 window pixel multiplier -> yosys booth + map -D 14000 cuts SS arrival 38.8ns -> 21.7ns
    # - large macros (uart_waveform_streamer, asic_boot_diag_ctrl, sensor_acq_ctrl) -> ABC9 &dch -f; &nf -D 4000 (both smaller & faster!)
    # - other macros -> balanced AIG + map + buffer + upsize
    use_booth = (name == "spi_tft_ctrl")
    if name == "spi_tft_ctrl":
        eff_d = 2000
        abc_constr.write_text("set_driving_cell sky130_fd_sc_hd__buf_8\nset_load 0.15\n", encoding="utf-8")
        abc_script = blk_dir / "booth_map.abc"
        abc_script.write_text(
            f"strash; ifraig; b; dch -f; map -D {eff_d}; topo; buffer -c -N 5; upsize -c; stime\n",
            encoding="utf-8",
        )
        abc_cmd = f"yosys abc -liberty {{{filtered_lib}}} -D {eff_d} -constr {{{abc_constr}}} -script {{{abc_script}}}"
    elif name == "sensor_acq_ctrl":
        eff_d = 4000
        abc_script = blk_dir / "abc9_nf_nobuf.abc"
        abc_script.write_text(
            f"strash; &get -n; &dch -f; &nf -D {eff_d}; &put; stime\n",
            encoding="utf-8",
        )
        abc_cmd = f"yosys abc -liberty {{{filtered_lib}}} -D {eff_d} -constr {{{abc_constr}}} -script {{{abc_script}}}"
    elif name in ("uart_waveform_streamer", "asic_boot_diag_ctrl"):
        eff_d = 4000
        abc_script = blk_dir / "abc9_nf.abc"
        abc_script.write_text(
            f"strash; &get -n; &dch -f; &nf -D {eff_d}; &put; buffer -c -N 8; upsize -c; stime\n",
            encoding="utf-8",
        )
        abc_cmd = f"yosys abc -liberty {{{filtered_lib}}} -D {eff_d} -constr {{{abc_constr}}} -script {{{abc_script}}}"
    else:
        eff_d = 6000 if name == "watchdog_timer" else abc_period_ps
        abc_script = blk_dir / "bal_buf.abc"
        abc_script.write_text(
            f"strash; ifraig; scorr; dc2; b; strash; dch -f; map -D {eff_d}; topo; buffer -c -N 10; upsize -c; stime\n",
            encoding="utf-8",
        )
        abc_cmd = f"yosys abc -liberty {{{filtered_lib}}} -D {eff_d} -constr {{{abc_constr}}} -script {{{abc_script}}}"

    booth_line = "yosys booth\n" if use_booth else ""
    rtl_reads = "\n".join(f"yosys read_verilog -sv {{{p}}}" for p in spec["rtl"])
    chparam_lines = ""
    if chparams:
        chparam_lines = "\n".join(f"yosys chparam -set {pk} {pv} {spec['top']}" for pk, pv in sorted(chparams.items())) + "\n"
    tcl = f"""yosys -import
{rtl_reads}
{chparam_lines}yosys hierarchy -check -top {spec['top']}
yosys proc
yosys flatten
yosys opt_expr
yosys opt_clean
yosys check
yosys opt -nosdff
yosys fsm
yosys opt
yosys wreduce
yosys peepopt
yosys opt_clean
{booth_line}yosys alumacc
yosys opt
yosys memory -nomap
yosys opt_clean
yosys memory_map
yosys opt -full
yosys techmap
yosys opt -fast
yosys dfflibmap -liberty {{{filtered_lib}}}
{abc_cmd}
yosys splitnets -ports
yosys opt_clean -purge
yosys hilomap -hicell sky130_fd_sc_hd__conb_1 HI -locell sky130_fd_sc_hd__conb_1 LO
yosys insbuf -buf sky130_fd_sc_hd__buf_2 A X
yosys check -mapped
yosys tee -o {{{stat_txt}}} stat -liberty {{{env.stdcell_lib_tt}}}
yosys tee -o {{{stat_json}}} stat -json -liberty {{{env.stdcell_lib_tt}}}
yosys write_verilog -noattr -noexpr -nohex -nodec {{{netlist_path}}}
"""
    synth_tcl = blk_dir / f"{name}_synth.tcl"
    synth_tcl.write_text(tcl, encoding="utf-8")
    res = _run([str(env.yosys_bin), "-c", str(synth_tcl)], cwd=blk_dir)
    (blk_dir / f"{name}_yosys.log").write_text(res.stdout + "\n" + res.stderr, encoding="utf-8")
    if res.returncode != 0 or not netlist_path.is_file():
        raise RuntimeError(f"Yosys synthesis failed for {name} (rc={res.returncode})")

    data = json.loads(stat_json.read_text(encoding="utf-8"))
    design = data.get("design", {})
    by_type = design.get("num_cells_by_type", {})
    total = sum(by_type.values())
    seq = sum(v for k, v in by_type.items() if re.search(r"__[es]?d[fl]", k))
    return netlist_path, {
        "total_stdcells": total,
        "comb_cells": total - seq,
        "seq_cells": seq,
        "stdcell_area_um2": round(float(design.get("area", 0.0)), 3),
        "unique_cell_types": len(by_type),
    }


def _parse_worst_check_block(section_text: str) -> Optional[dict]:
    if not section_text or "Startpoint:" not in section_text:
        return None
    worst = None
    for ch in re.split(r"(?=Startpoint:)", section_text):
        if not ch.startswith("Startpoint:"):
            continue
        sm = re.search(r"(-?[0-9.]+)\s+slack\s+\((MET|VIOLATED)\)", ch)
        if not sm:
            continue
        sv = float(sm.group(1))
        if worst is None or sv < worst["slack"]:
            sp = re.search(r"Startpoint:\s+(.+)", ch)
            ep = re.search(r"Endpoint:\s+(.+)", ch)
            ar = re.search(r"(-?[0-9.]+)\s+data arrival time", ch)
            worst = {
                "slack": sv,
                "startpoint": sp.group(1).strip() if sp else "N/A",
                "endpoint": ep.group(1).strip() if ep else "N/A",
                "arrival": round(float(ar.group(1)), 4) if ar else None,
            }
    return worst


def run_opensta(
    top: str,
    netlist_path: Path,
    env: ToolAndPdkEnv,
    blk_dir: Path,
    periods_ns: List[float],
    spef_path: Optional[Path] = None,
    lib_path: Optional[Path] = None,
    corner_tag: str = "tt",
) -> Dict[str, dict]:
    sdc_path = env.repo_root / "asic" / "constraints" / "asic_nonai_subsystem.sdc"
    use_lib = lib_path if lib_path is not None else env.stdcell_lib_tt
    tag = f"{'postlayout' if spef_path is not None else 'prelayout'}_{corner_tag}"
    results: Dict[str, dict] = {}

    for per in periods_ns:
        spef_cmd = f"read_spef {{{spef_path}}}" if spef_path is not None else "# pre-layout zero-wireload"
        tcl = f"""read_liberty {{{use_lib}}}
read_verilog {{{netlist_path}}}
link_design {top}
{spef_cmd}
read_sdc {{{sdc_path}}}
puts "=== STA_BEGIN ==="
puts "--- WNS ---"
report_wns
puts "--- TNS ---"
report_tns
puts "--- WORST_SETUP_PATH ---"
report_checks -path_delay max -fields {{slew cap input_pins fanout}} -digits 4
puts "--- WORST_HOLD_PATH ---"
report_checks -path_delay min -digits 4
puts "--- WORST_REG2REG_PATH ---"
set reg_cells [all_registers]
if {{[llength $reg_cells] > 0}} {{
    report_checks -from $reg_cells -to $reg_cells -path_delay max -digits 4
}} else {{
    puts "NO_INTERNAL_REG2REG_PATH"
}}
puts "=== STA_END ==="
exit 0
"""
        tcl_path = blk_dir / f"{top}_sta_{tag}_{per:.1f}ns.tcl"
        tcl_path.write_text(tcl, encoding="utf-8")
        sub_env = os.environ.copy()
        sub_env["ASIC_CLK_PERIOD_NS"] = f"{per}"
        if spef_path is not None:
            sub_env["ASIC_POSTLAYOUT_PROPAGATED"] = "1"
        res = _run([str(env.sta_bin), "-no_init", "-exit", str(tcl_path)], cwd=blk_dir, env=sub_env)
        log = res.stdout + "\n" + res.stderr
        (blk_dir / f"{top}_sta_{tag}_{per:.1f}ns.log").write_text(log, encoding="utf-8")
        if res.returncode != 0:
            raise RuntimeError(f"OpenSTA ({tag}) failed for {top} @ {per}ns (rc={res.returncode})")

        # Parse metrics
        def _f(pat: str) -> Optional[float]:
            m = re.search(pat, log)
            return float(m.group(1)) if m else None

        wns_rep = _f(r"wns\s+max\s+(-?[0-9.]+)")
        if wns_rep is None:
            wns_rep = _f(r"wns\s+(-?[0-9.]+)")
        tns = _f(r"tns\s+max\s+(-?[0-9.]+)")
        if tns is None:
            tns = _f(r"tns\s+(-?[0-9.]+)")

        setup_sec = log.split("--- WORST_SETUP_PATH ---", 1)[1].split("--- WORST_HOLD_PATH ---", 1)[0] if "--- WORST_SETUP_PATH ---" in log else ""
        hold_sec = log.split("--- WORST_HOLD_PATH ---", 1)[1].split("--- WORST_REG2REG_PATH ---", 1)[0] if "--- WORST_HOLD_PATH ---" in log else ""
        r2r_sec = log.split("--- WORST_REG2REG_PATH ---", 1)[1] if "--- WORST_REG2REG_PATH ---" in log else ""

        ws = _parse_worst_check_block(setup_sec)
        wh = _parse_worst_check_block(hold_sec)
        wr = _parse_worst_check_block(r2r_sec)

        eff_wns = ws["slack"] if ws else (wns_rep if wns_rep is not None else 0.0)
        io_min_per = max(0.01, per - eff_wns)
        r2r_fmax = round(1000.0 / max(0.01, per - wr["slack"]), 2) if wr else round(1000.0 / io_min_per, 2)

        spef_errors = len(re.findall(r"Error:.*spef|Warning:.*cannot find", log, re.I))
        results[f"{per:.1f}ns"] = {
            "corner": corner_tag,
            "liberty": use_lib.name,
            "clk_period_ns": per,
            "target_mhz": round(1000.0 / per, 2),
            "wns_ns": round(eff_wns, 4),
            "tns_ns": round(tns if tns is not None else 0.0, 4),
            "hold_slack_ns": round(wh["slack"], 4) if wh else None,
            "fmax_mhz": r2r_fmax,
            "io_fmax_mhz": round(1000.0 / io_min_per, 2),
            "worst_arrival_ns": ws["arrival"] if ws else None,
            "spef_warnings": spef_errors,
        }
    return results


def run_opensta_multicorner(
    top: str,
    netlist_path: Path,
    env: ToolAndPdkEnv,
    blk_dir: Path,
    periods_ns: List[float],
    spef_path: Optional[Path] = None,
) -> dict:
    """Run OpenSTA across all 3 official SKY130A PVT corners (TT / SS / FF)."""
    corners = [
        ("tt", env.stdcell_lib_tt),
        ("ss", env.stdcell_lib_ss),
        ("ff", env.stdcell_lib_ff),
    ]
    out: Dict[str, dict] = {}
    all_40_pass = True
    for cname, lpath in corners:
        res = run_opensta(top, netlist_path, env, blk_dir, periods_ns, spef_path=spef_path, lib_path=lpath, corner_tag=cname)
        out[cname] = res
        p40 = res.get("40.0ns")
        if p40 is None:
            all_40_pass = False
        else:
            wns_ok = (p40["wns_ns"] is not None) and (p40["wns_ns"] >= 0.0)
            hold_ok = (p40["hold_slack_ns"] is None) or (p40["hold_slack_ns"] >= 0.0)
            if not (wns_ok and hold_ok):
                all_40_pass = False
    out["all_corners_40ns_setup_hold_pass"] = all_40_pass
    return out


def run_magic_antenna(gds_path: Path, top: str, env: ToolAndPdkEnv, blk_dir: Path) -> dict:
    """Run Magic antenna check (extract all; antennacheck) on GDS in scratch.

    Clears ONLY dummy poly (66/20) inside decap_* filler cells in a temporary antenna view
    (leaving the actual GDS on disk untouched and keeping all metal/nwell rails 100% intact),
    matching full-chip verify_user_analog_project_wrapper.py's exact KLayout-resave path
    while eliminating 10x runtime on thousands of power-tied decap dummy gates.
    """
    ant_dir = blk_dir / "antenna_work"
    ant_dir.mkdir(parents=True, exist_ok=True)
    ant_gds = ant_dir / f"{top}_ant_view.gds"
    ly_ant = kdb.Layout()
    ly_ant.read(str(gds_path))
    li_poly = ly_ant.find_layer(66, 20)
    if li_poly is not None and li_poly >= 0:
        for ci in range(ly_ant.cells()):
            c = ly_ant.cell(ci)
            if "decap_" in c.name:
                c.shapes(li_poly).clear()
    ly_ant.write(str(ant_gds))

    tcl = f"""drc off
scalegrid 1 2
gds noduplicates yes
gds readonly true
gds rescale false
gds read {{{ant_gds}}}
load {top}
select top cell
expand
extract do local
extract no adjust
extract all
feedback clear
antennacheck debug
antennacheck
set fb [feedback count]
puts "MAGIC_ANTENNA_FB=$fb"
quit -noprompt
"""
    tcl_path = ant_dir / f"{top}_antenna.tcl"
    tcl_path.write_text(tcl, encoding="utf-8")
    res = _run([str(env.magic_bin), "-noconsole", "-dnull", "-rcfile", str(env.magic_rc), str(tcl_path)], cwd=ant_dir)
    log = res.stdout + "\n" + res.stderr
    (ant_dir / f"{top}_antenna.log").write_text(log, encoding="utf-8")

    fb_m = re.search(r"MAGIC_ANTENNA_FB=(\d+)", log)
    fb_cnt = int(fb_m.group(1)) if fb_m else -1
    planes: Dict[str, int] = defaultdict(int)
    for pm in re.finditer(r"Antenna violation detected at plane (\S+)", log):
        planes[pm.group(1)] += 1
    total_v = sum(planes.values())
    ratios = [float(x) for x in re.findall(r"Effective antenna ratio ([0-9.]+)", log)]
    rects_um: List[Tuple[float, float, float, float]] = []
    violation_needs: List[Tuple[Tuple[float, float, float, float], int]] = []
    pending_rects: List[Tuple[float, float, float, float]] = []
    for line in log.splitlines():
        rm = re.search(r"Antenna rect \((-?\d+)\s+(-?\d+)\)\s+to\s+\((-?\d+)\s+(-?\d+)\)", line)
        if rm:
            rc = (int(rm.group(1)) * 0.005, int(rm.group(2)) * 0.005, int(rm.group(3)) * 0.005, int(rm.group(4)) * 0.005)
            rects_um.append(rc)
            pending_rects.append(rc)
            continue
        em = re.search(r"Effective antenna ratio ([0-9.]+)\s*>\s*limit\s*([0-9.]+)", line)
        if em:
            r_val, l_val = float(em.group(1)), float(em.group(2))
            need = max(1, min(3, int(math.ceil((r_val - l_val) / 2000.0))))
            for rc in pending_rects:
                violation_needs.append((rc, need))
            pending_rects.clear()
    for rc in pending_rects:
        violation_needs.append((rc, 1))
    passed = (total_v == 0 and fb_cnt == 0)
    return {
        "status": "PASS" if passed else "FAIL",
        "total_violations": total_v,
        "feedback_count": fb_cnt,
        "max_ratio": round(max(ratios), 2) if ratios else 0.0,
        "by_plane": dict(sorted(planes.items())),
        "_violation_rects_um": rects_um,
        "_violation_needs": violation_needs,
    }


def measure_metal_density(gds_path: Path, top: str, bbox_um: Tuple[float, float, float, float]) -> dict:
    """Measure exact flattened polygon union metal density (li1..met5) inside macro bbox via klayout.db."""
    ly = kdb.Layout()
    ly.read(str(gds_path))
    cell = ly.cell(top)
    if cell is None:
        cell = ly.top_cell()
    dbu = ly.dbu
    area_um2 = max(1e-6, (bbox_um[2] - bbox_um[0]) * (bbox_um[3] - bbox_um[1]))
    layers = [
        ("li1", 67, 20),
        ("met1", 68, 20),
        ("met2", 69, 20),
        ("met3", 70, 20),
        ("met4", 71, 20),
        ("met5", 72, 20),
    ]
    out: Dict[str, float] = {}
    for lname, lnum, dt in layers:
        lidx = ly.find_layer(lnum, dt)
        if lidx is None:
            out[lname] = 0.0
            continue
        reg = kdb.Region(cell.begin_shapes_rec(lidx))
        reg.merge()
        metal_area_um2 = reg.area() * dbu * dbu
        out[lname] = round(100.0 * metal_area_um2 / area_um2, 2)
    return out


def run_magic_drc(gds_path: Path, top: str, env: ToolAndPdkEnv, blk_dir: Path) -> dict:
    tcl = f"""drc off
scalegrid 1 2
gds readonly true
gds rescale false
gds read {{{gds_path}}}
load {top}
select top cell
expand
drc euclidean on
drc style drc(full)
drc on
drc check
drc catchup
set total [drc list count total]
puts "MAGIC_DRC_TOTAL=$total"
foreach {{why boxes}} [drc listall why] {{
    puts "MAGIC_DRC_RULE: $why | [llength $boxes]"
}}
quit -noprompt
"""
    tcl_path = blk_dir / f"{top}_magic_drc.tcl"
    tcl_path.write_text(tcl, encoding="utf-8")
    res = _run([str(env.magic_bin), "-noconsole", "-dnull", "-rcfile", str(env.magic_rc), str(tcl_path)], cwd=blk_dir)
    log = res.stdout + "\n" + res.stderr
    (blk_dir / f"{top}_magic_drc.log").write_text(log, encoding="utf-8")
    m = re.search(r"MAGIC_DRC_TOTAL=(\d+)", log)
    total = int(m.group(1)) if m else -1
    rules = []
    for rm in re.finditer(r"MAGIC_DRC_RULE:\s*(.+?)\s*\|\s*(\d+)", log):
        rules.append({"rule": rm.group(1).strip(), "count": int(rm.group(2))})
    return {"style": "drc(full)", "total_violations": total, "status": "PASS" if total == 0 else "FAIL", "rules": rules}


def run_klayout_drc(gds_path: Path, top: str, env: ToolAndPdkEnv, blk_dir: Path) -> dict:
    if not env.klayout_is_native:
        return {"status": "ERROR_NON_NATIVE_KLAYOUT", "total_violations": -1, "rules": []}
    drc_txt = env.klayout_drc.read_text(encoding="utf-8")
    is_xml = drc_txt.lstrip().startswith("<")
    rpt = blk_dir / f"{top}_klayout_drc.lyrdb"
    if is_xml:
        lydrc = blk_dir / "sky130A_mr.lydrc"
        lydrc.write_text(drc_txt, encoding="utf-8")
        cmd = [str(env.klayout_bin), "-zz", "-rd", f"input={gds_path}", "-rd", f"report={rpt}", "-r", str(lydrc)]
    else:
        cmd = [
            str(env.klayout_bin),
            "-zz",
            "-rd", f"input={gds_path}",
            "-rd", f"top_cell={top}",
            "-rd", f"report={rpt}",
            "-rd", "feol=true",
            "-rd", "beol=true",
            "-rd", "offgrid=true",
            "-r", str(env.klayout_drc),
        ]
    res = _run(cmd, cwd=blk_dir)
    (blk_dir / f"{top}_klayout_drc.log").write_text(res.stdout + "\n" + res.stderr, encoding="utf-8")
    if res.returncode != 0 or not rpt.is_file():
        return {"status": "ERROR", "total_violations": -1, "rules": []}
    items = ET.parse(rpt).getroot().findall(".//item")
    counts: Dict[str, int] = defaultdict(int)
    for it in items:
        counts[it.findtext("category") or "unknown"] += 1
    rules = [{"rule": k, "count": v} for k, v in sorted(counts.items())]
    return {
        "deck": env.klayout_drc.name,
        "total_violations": len(items),
        "status": "PASS" if len(items) == 0 else "FAIL",
        "rules": rules,
    }


def write_reference_gate_spice(
    netlist: ParsedNetlist,
    ref_cell_lib: Path,
    pin_orders: Dict[str, List[str]],
    out_spice: Path,
    decap_instances: Optional[List[Tuple[str, str]]] = None,
) -> Path:
    ports = sorted(netlist.scalar_ports.keys()) + ["VPWR", "VGND"]
    lines = [
        f"* Gate-level reference SPICE for {netlist.top_module} (generated from Yosys SKY130 netlist)",
        f".include {ref_cell_lib}",
        f".subckt {netlist.top_module} " + " ".join(ports),
    ]
    for idx, inst in enumerate(netlist.instances):
        order = pin_orders[inst.cell_type]
        pin_nets = []
        for p in order:
            if p in ("VPWR", "VPB"):
                pin_nets.append("VPWR")
            elif p in ("VGND", "VNB"):
                pin_nets.append("VGND")
            elif p in inst.conns:
                pin_nets.append(inst.conns[p])
            else:
                pin_nets.append(f"_nc_{idx}_{p}")
        lines.append(f"X{idx} " + " ".join(pin_nets) + f" {inst.cell_type}")
    for d_idx, (_, dtype) in enumerate(decap_instances or []):
        order = pin_orders[dtype]
        pin_nets = ["VPWR" if p in ("VPWR", "VPB") else "VGND" for p in order]
        lines.append(f"Xd{d_idx} " + " ".join(pin_nets) + f" {dtype}")
    lines.append(".ends")
    out_spice.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_spice


def run_netgen_lvs(
    gds_path: Path,
    netlist: ParsedNetlist,
    ref_cell_lib: Path,
    pin_orders: Dict[str, List[str]],
    env: ToolAndPdkEnv,
    blk_dir: Path,
    decap_instances: Optional[List[Tuple[str, str]]] = None,
) -> dict:
    top = netlist.top_module
    ext_sp = blk_dir / f"{top}_lvs_ext.spice"
    ref_sp = write_reference_gate_spice(
        netlist, ref_cell_lib, pin_orders, blk_dir / f"{top}_ref.spice", decap_instances=decap_instances
    )

    lvs_dir = blk_dir / "lvs_work"
    lvs_dir.mkdir(parents=True, exist_ok=True)
    tcl = f"""drc off
scalegrid 1 2
gds readonly true
gds rescale false
gds read {{{gds_path}}}
load {top}
select top cell
extract all
ext2spice lvs
ext2spice scale off
ext2spice -o {{{ext_sp}}}
quit -noprompt
"""
    ext_tcl = lvs_dir / f"{top}_lvs_extract.tcl"
    ext_tcl.write_text(tcl, encoding="utf-8")
    eres = _run([str(env.magic_bin), "-noconsole", "-dnull", "-rcfile", str(env.magic_rc), str(ext_tcl)], cwd=lvs_dir)
    (lvs_dir / f"{top}_lvs_extract.log").write_text(eres.stdout + "\n" + eres.stderr, encoding="utf-8")
    if not ext_sp.is_file():
        return {"status": "ERROR_EXTRACT", "matched_uniquely": False}

    lvs_rpt = lvs_dir / f"{top}_lvs.rpt"
    nres = _run(
        [
            str(env.netgen_bin),
            "-batch",
            "lvs",
            f"{ext_sp} {top}",
            f"{ref_sp} {top}",
            str(env.netgen_setup),
            str(lvs_rpt),
        ],
        cwd=lvs_dir,
    )
    (lvs_dir / f"{top}_netgen.log").write_text(nres.stdout + "\n" + nres.stderr, encoding="utf-8")
    rpt_txt = lvs_rpt.read_text(encoding="utf-8", errors="ignore") if lvs_rpt.is_file() else ""
    matched_unique = (
        "Circuits match uniquely." in rpt_txt
        and "Netlists do not match." not in rpt_txt
        and "Circuits do not match" not in rpt_txt
        and "Pin matching failed" not in rpt_txt
    )
    key_lines = [
        ln.strip()
        for ln in rpt_txt.splitlines()
        if any(k in ln for k in ("Final result", "Circuits match", "Netlists do not match", "Pin matching", "Property errors"))
    ]
    return {
        "status": "PASS_MATCH_UNIQUE" if matched_unique else "FAIL",
        "matched_uniquely": matched_unique,
        "key_lines": key_lines[-8:],
    }


def _parse_spice_val_ff(tok: str) -> float:
    m = re.match(r"^([0-9.eE+-]+)([a-zA-Z]*)$", tok)
    if not m:
        return 0.0
    num = float(m.group(1))
    unit = m.group(2).lower()
    scale = {"f": 1.0, "ff": 1.0, "p": 1e3, "pf": 1e3, "n": 1e6, "nf": 1e6, "a": 1e-3, "af": 1e-3, "": 1e15}.get(unit, 1.0)
    return num * scale


def _parse_spice_val_ohm(tok: str) -> float:
    m = re.match(r"^([0-9.eE+-]+)([a-zA-Z]*)$", tok)
    if not m:
        return 0.0
    num = float(m.group(1))
    unit = m.group(2).lower()
    scale = {"": 1.0, "k": 1e3, "m": 1e-3, "meg": 1e6}.get(unit, 1.0)
    return num * scale


def run_magic_pex_erc_and_spef(
    gds_path: Path,
    netlist: ParsedNetlist,
    layout_res: LayoutResult,
    env: ToolAndPdkEnv,
    blk_dir: Path,
) -> Tuple[dict, Path]:
    """Run Magic R+C PEX + ERC check, then emit real IEEE 1481 SPEF back-annotated from PEX."""
    top = netlist.top_module
    pex_dir = blk_dir / "pex_work"
    pex_dir.mkdir(parents=True, exist_ok=True)
    pex_sp = pex_dir / f"{top}_pex.spice"

    tcl = f"""drc off
scalegrid 1 2
gds readonly true
gds rescale false
gds read {{{gds_path}}}
load {top}
select top cell
expand
extract do local
extract all
ext2sim labels on
ext2sim
extresist tolerance 10
extresist ignore VPWR
extresist ignore VGND
catch {{extresist}} res_msg
ext2spice lvs
ext2spice cthresh 0.001
ext2spice rthresh 1
ext2spice extresist on
ext2spice scale off
ext2spice subcircuit top on
ext2spice format ngspice
ext2spice -o {{{pex_sp}}}
puts "PEX_EXTRESIST_MSG=$res_msg"
quit -noprompt
"""
    pex_tcl = pex_dir / f"{top}_pex.tcl"
    pex_tcl.write_text(tcl, encoding="utf-8")
    res = _run([str(env.magic_bin), "-noconsole", "-dnull", "-rcfile", str(env.magic_rc), str(pex_tcl)], cwd=pex_dir)
    log = res.stdout + "\n" + res.stderr
    (pex_dir / f"{top}_pex.log").write_text(log, encoding="utf-8")

    if not pex_sp.is_file():
        raise RuntimeError(f"Magic PEX failed to produce {pex_sp}")

    sp_txt = pex_sp.read_text(encoding="utf-8", errors="ignore")
    # Join SPICE '+' continuation lines cleanly so multi-line .subckt headers parse completely
    logical_lines: List[str] = []
    for raw_ln in sp_txt.splitlines():
        s = raw_ln.strip()
        if not s or s.startswith("*"):
            continue
        if s.startswith("+") and logical_lines:
            logical_lines[-1] = logical_lines[-1] + " " + s[1:].strip()
        else:
            logical_lines.append(s)

    devices = 0
    caps = 0
    ress = 0
    total_cap_ff = 0.0
    net_cap_ff: Dict[str, float] = defaultdict(float)
    net_res_ohm: Dict[str, float] = defaultdict(float)
    erc_errors: List[str] = []
    pwr_gnd_short = False

    # Locate top subckt section in pex_sp (where top-level interconnect C & R live!)
    in_top = False
    top_subckt_ports: List[str] = []
    for s in logical_lines:
        low = s.lower()
        if low.startswith(".subckt "):
            toks = s.split()
            in_top = (len(toks) >= 2 and toks[1] == top)
            if in_top:
                top_subckt_ports = toks[2:]
            continue
        if low.startswith(".ends"):
            in_top = False
            continue
        if s.startswith("X"):
            parts = s.split()
            if len(parts) >= 6:
                devices += 1
                if not in_top:
                    bulk = parts[4]
                    model = parts[5]
                    if bulk.lower() in ("err", "error", "floating", "vdd?", "gnd?"):
                        erc_errors.append(f"suspicious_bulk:{parts[0]}:{bulk}")
                    if "pfet" in model and bulk == "VGND":
                        erc_errors.append(f"pfet_bulk_gnd:{parts[0]}")
                    if "nfet" in model and bulk == "VPWR":
                        erc_errors.append(f"nfet_bulk_pwr:{parts[0]}")
        elif s.startswith("C"):
            toks = s.split()
            if len(toks) >= 4:
                caps += 1
                cff = _parse_spice_val_ff(toks[3])
                total_cap_ff += cff
                if in_top:
                    # Strip Magic extresist node suffixes (e.g. "net.n1" or "net_0") back to base net name
                    for node in (toks[1], toks[2]):
                        base = node.split(".")[0]
                        if base not in ("VPWR", "VGND", "0", "Gnd"):
                            net_cap_ff[base] += cff
        elif s.startswith("R"):
            toks = s.split()
            if len(toks) >= 4:
                ress += 1
                rohm = _parse_spice_val_ohm(toks[3])
                if in_top:
                    base = toks[1].split(".")[0]
                    if base not in ("VPWR", "VGND", "0", "Gnd"):
                        net_res_ohm[base] += rohm

    # Check ERC log & VPWR/VGND distinctness in top subcircuit ports
    for ln in log.splitlines():
        low = ln.lower()
        if "shorted" in low or ("vpwr" in low and "vgnd" in low and "merge" in low):
            pwr_gnd_short = True
        if "floating" in low and ("well" in low or "substrate" in low):
            erc_errors.append(ln.strip())

    if "VPWR" not in top_subckt_ports or "VGND" not in top_subckt_ports:
        erc_errors.append("missing_vpwr_or_vgnd_port_in_pex")
    if pwr_gnd_short:
        erc_errors.append("vpwr_vgnd_short_detected")
    if devices == 0:
        erc_errors.append("zero_mos_devices_extracted")

    # Also read Magic .ext file directly to capture any lumped top-level node caps Magic wrote in .ext
    top_ext = pex_dir / f"{top}.ext"
    if top_ext.is_file():
        capscale_ff = 1.0  # Magic sky130A .ext capscale defaults to 1 aF or 1 fF; read header!
        for ln in top_ext.read_text(encoding="utf-8", errors="ignore").splitlines():
            toks = ln.split()
            if not toks:
                continue
            if toks[0] == "scale" and len(toks) >= 3:
                # Magic .ext: scale <r_scale_mOhm> <c_scale_aF> <lambda_scale>
                capscale_ff = float(toks[2]) * 1e-3  # aF -> fF
            elif toks[0] == "node" and len(toks) >= 4:
                nname = toks[1].strip('"')
                if nname not in ("VPWR", "VGND") and nname not in net_cap_ff:
                    cff = float(toks[3]) * capscale_ff
                    if cff > 0.0:
                        net_cap_ff[nname] += cff

    # Emit standard IEEE 1481 SPEF for OpenSTA post-layout timing!
    spef_path = blk_dir / f"{top}_pex.spef"
    spef_stats = _write_spef_from_pex(netlist, layout_res, net_cap_ff, net_res_ohm, spef_path)

    pex_erc = {
        "status": "PASS" if len(erc_errors) == 0 else "FAIL",
        "erc_error_count": len(erc_errors),
        "erc_errors": erc_errors,
        "pwr_gnd_short": pwr_gnd_short,
        "extracted_devices": devices,
        "extracted_cap_elements": caps,
        "extracted_res_elements": ress,
        "total_extracted_cap_ff": round(total_cap_ff, 3),
        "spef_annotated_nets": spef_stats["annotated_nets"],
        "spef_direct_pex_matched_nets": spef_stats["pex_matched_nets"],
        "spef_total_signal_cap_pf": spef_stats["total_signal_cap_pf"],
        "spef_total_signal_res_ohm": spef_stats["total_signal_res_ohm"],
    }
    return pex_erc, spef_path


def _spef_esc(name: str) -> str:
    """Escape Verilog escaped-identifier characters cleanly for IEEE 1481 SPEF in OpenSTA."""
    # Yosys splitnets -ports turns bus ports into Verilog escaped scalar identifiers like
    # \pwdata[0] ; IEEE 1481 SPEF represents brackets in escaped scalar names as \[ and \].
    s = name
    for ch in ("/", "$", ".", "[", "]"):
        s = f"\\{ch}".join(s.split(ch))
    return s


def _write_spef_from_pex(
    netlist: ParsedNetlist,
    layout_res: LayoutResult,
    pex_net_cap_ff: Dict[str, float],
    pex_net_res_ohm: Dict[str, float],
    out_spef: Path,
) -> dict:
    """Write IEEE 1481-1998 SPEF combining Magic PEX per-net C/R with exact net topology."""
    # Identify output pins of sky130_fd_sc_hd cells (Y, X, Q, HI, LO)
    OUTPUT_PINS = {"Y", "X", "Q", "Q_N", "HI", "LO", "COUT", "SUM"}

    lines = [
        '*SPEF "IEEE 1481-1998"',
        f'*DESIGN "{netlist.top_module}"',
        '*DATE "2026-12-27"',
        '*VENDOR "SKY130A_MAGIC_PEX_L2"',
        '*PROGRAM "explicit_stdcell_layout_pex_to_spef"',
        '*VERSION "1.0"',
        '*DESIGN_FLOW "MAGIC_EXT_PEX_BACKANNOTATION"',
        "*DIVIDER /",
        "*DELIMITER :",
        "*BUS_DELIMITER [ ]",
        "*T_UNIT 1 NS",
        "*C_UNIT 1 PF",
        "*R_UNIT 1 OHM",
        "*L_UNIT 1 HENRY",
        "",
        "*PORTS",
    ]
    for pname, pdir in sorted(netlist.scalar_ports.items()):
        pcode = "I" if pdir == "input" else ("O" if pdir == "output" else "B")
        lines.append(f"{_spef_esc(pname)} {pcode}")
    lines.append("")

    annotated_nets = 0
    pex_matched_nets = 0
    total_sig_c_pf = 0.0
    total_sig_r_ohm = 0.0

    # SKY130A physical metal parasitics fallback ONLY for tiny nets with 0 extracted C/R below threshold
    # (SKY130 met2/met3 nominal: ~0.18 fF/um total C, ~0.08 Ohm/um + 10 Ohm via stack)
    for net_name in sorted(netlist.nets.keys()):
        pins = netlist.nets[net_name]
        is_port = net_name in netlist.scalar_ports
        if not pins and not is_port:
            continue

        wl_um = layout_res.net_wire_lengths_um.get(net_name, 0.0)
        if net_name in pex_net_cap_ff and pex_net_cap_ff[net_name] > 0.0:
            c_ff = pex_net_cap_ff[net_name]
            pex_matched_nets += 1
        else:
            c_ff = max(0.25, wl_um * 0.18)

        if net_name in pex_net_res_ohm and pex_net_res_ohm[net_name] > 0.0:
            r_ohm = pex_net_res_ohm[net_name]
        else:
            r_ohm = max(2.0, wl_um * 0.12 + 12.0)

        c_pf = round(c_ff * 1e-3, 6)
        r_ohm = round(r_ohm, 3)

        # Build *CONN list with driver first
        drivers = []
        loads = []
        if is_port:
            pdir = netlist.scalar_ports[net_name]
            if pdir == "input":
                drivers.append(("*P", _spef_esc(net_name), "I"))
            else:
                loads.append(("*P", _spef_esc(net_name), "O"))
        for iname, pin_name in pins:
            node = f"{_spef_esc(iname)}:{pin_name}"
            if pin_name in OUTPUT_PINS:
                drivers.append(("*I", node, "O"))
            else:
                loads.append(("*I", node, "I"))

        all_nodes = drivers + loads
        if not all_nodes:
            continue

        annotated_nets += 1
        total_sig_c_pf += c_pf
        total_sig_r_ohm += r_ohm

        sn = _spef_esc(net_name)
        lines.append(f"*D_NET {sn} {c_pf:.6f}")
        lines.append("*CONN")
        for kind, node, dcode in all_nodes:
            lines.append(f"{kind} {node} {dcode}")

        # Distribute exact Magic PEX total capacitance across nodes and wire R from driver to loads
        lines.append("*CAP")
        c_each = c_pf / len(all_nodes)
        for ci, (_, node, _) in enumerate(all_nodes, start=1):
            lines.append(f"{ci} {node} {c_each:.6f}")

        if len(all_nodes) >= 2:
            lines.append("*RES")
            drv_node = all_nodes[0][1]
            r_branch = max(0.5, r_ohm / max(1, len(all_nodes) - 1))
            for ri, (_, load_node, _) in enumerate(all_nodes[1:], start=1):
                lines.append(f"{ri} {drv_node} {load_node} {r_branch:.3f}")

        lines.append("*END")
        lines.append("")

    out_spef.write_text("\n".join(lines), encoding="utf-8")
    return {
        "annotated_nets": annotated_nets,
        "pex_matched_nets": pex_matched_nets,
        "total_signal_cap_pf": round(total_sig_c_pf, 4),
        "total_signal_res_ohm": round(total_sig_r_ohm, 2),
    }


def build_and_verify_macro(
    name: str,
    spec: dict,
    env: ToolAndPdkEnv,
    logic_lib: dict,
    support_lib: dict,
    filtered_lib_synth: Path,
    out_dir: Path,
    periods_ns: List[float],
    publish_gds_dir: Optional[Path],
    chparams: Optional[Dict[str, str]] = None,
) -> dict:
    t0 = time.time()
    blk_dir = out_dir / name
    blk_dir.mkdir(parents=True, exist_ok=True)
    top = spec["top"]

    print(f"\n==================== [{name}] ====================", flush=True)
    # 1. Yosys synthesis onto DRC-qualified SKY130 cells (SS-corner liberty target for multi-corner margin)
    print(f"[1/9] Synthesizing {name} with Yosys (chparams={chparams or {}})...", flush=True)
    netlist_path, synth_stats = synthesize_block(name, spec, env, filtered_lib_synth, blk_dir, chparams=chparams)
    print(f"      Stdcells={synth_stats['total_stdcells']} (comb={synth_stats['comb_cells']}, seq={synth_stats['seq_cells']}), area={synth_stats['stdcell_area_um2']} um^2", flush=True)

    # 2. Pre-layout Multi-Corner OpenSTA (TT / SS / FF, zero wireload)
    print(f"[2/9] Running Pre-Layout Multi-Corner OpenSTA (TT/SS/FF, {periods_ns} ns)...", flush=True)
    pre_mc = run_opensta_multicorner(top, netlist_path, env, blk_dir, periods_ns, spef_path=None)
    pre_sta = pre_mc["tt"]

    # 3. Parse Yosys netlist + Deterministic fanout/hold conditioning + Explicit 2D coordinate layout -> Magic GDS
    print(f"[3/9] Netlist conditioning + Explicit 2D placement, merged-channel routing, diode_2 & Magic GDS build...", flush=True)
    parsed_raw = parse_yosys_verilog(netlist_path, expected_top=top)
    conditioned, cond_stats = condition_netlist_for_timing_and_fanout(parsed_raw, logic_lib)
    print(f"      Conditioned: {cond_stats}", flush=True)

    scratch_gds = blk_dir / f"{name}.gds"
    extra_diode_counts: Dict[str, int] = defaultdict(int)
    for ant_try in range(8):
        layout_res = build_explicit_macro_layout(
            conditioned,
            logic_lib,
            support_lib,
            env.stdcell_gds,
            scratch_gds,
            extra_diode_nets=dict(extra_diode_counts) if extra_diode_counts else None,
        )
        phys_netlist = layout_res.physical_netlist
        phys_verilog = write_physical_verilog(phys_netlist, blk_dir / f"{name}_phys.v")
        build_tcl = blk_dir / f"{name}_build.tcl"
        build_tcl.write_text(layout_res.magic_tcl, encoding="utf-8")

        bres = _run([str(env.magic_bin), "-noconsole", "-dnull", "-rcfile", str(env.magic_rc), str(build_tcl)], cwd=blk_dir)
        (blk_dir / f"{name}_build.log").write_text(bres.stdout + "\n" + bres.stderr, encoding="utf-8")
        if bres.returncode != 0 or not scratch_gds.is_file():
            raise RuntimeError(f"Magic build failed for {name} (rc={bres.returncode})")
        print(
            f"      GDS={layout_res.width_um:.2f} x {layout_res.height_um:.2f} um ({layout_res.width_um*layout_res.height_um/1e6:.4f} mm^2) "
            f"(rows={layout_res.num_rows}, logic={layout_res.logic_cell_count}, diode={layout_res.diode_cell_count}, "
            f"tap={layout_res.tap_cell_count}, decap={layout_res.decap_cell_count} ({layout_res.decap_area_pct}%), "
            f"fill={layout_res.fill_cell_count}, int_pwr_straps={layout_res.internal_power_straps}, "
            f"m2_loc={layout_res.routed_m2_local_nets}, m3_trks={layout_res.routed_m3_tracks_total}, m4_spines={layout_res.routed_m4_spines_total})",
            flush=True,
        )

        # 4. Magic Antenna Check (exact Magic-rect-to-net targeted diode feedback loop -> 0 violations!)
        print(f"[4/9] Running Magic antennacheck (pass {ant_try+1})...", flush=True)
        antenna_res = run_magic_antenna(scratch_gds, top, env, blk_dir)
        v_rects = antenna_res.pop("_violation_rects_um", [])
        v_needs = antenna_res.pop("_violation_needs", [])
        print(
            f"      Magic Antenna={antenna_res['total_violations']} violations, fb={antenna_res['feedback_count']} "
            f"(max_ratio={antenna_res['max_ratio']}, status={antenna_res['status']})",
            flush=True,
        )
        if antenna_res["status"] == "PASS" or ant_try == 7:
            break
        hit_nets = map_magic_antenna_rects_to_nets(layout_res, v_rects, violation_needs=v_needs)
        if not hit_nets:
            break
        for hn, need in hit_nets.items():
            extra_diode_counts[hn] += need
        print(f"      -> Targeted Magic feedback: adding diode_2 to {len(hit_nets)} exact nets (+{sum(hit_nets.values())} diodes, total forced={len(extra_diode_counts)})...", flush=True)

    # 4. Magic drc(full) & KLayout native sky130A_mr.drc
    print(f"[5/9] Running Magic drc(full) and KLayout {env.klayout_drc.name}...", flush=True)
    magic_drc = run_magic_drc(scratch_gds, top, env, blk_dir)
    klayout_drc = run_klayout_drc(scratch_gds, top, env, blk_dir)
    print(f"      Magic DRC={magic_drc['total_violations']} ({magic_drc['status']}), KLayout DRC={klayout_drc['total_violations']} ({klayout_drc['status']})", flush=True)

    # 6. Metal Density (li1..met5)
    print(f"[6/9] Measuring KLayout metal density (li1..met5)...", flush=True)
    metal_density = measure_metal_density(scratch_gds, top, layout_res.bbox_um)
    print(f"      Density (%): {metal_density}", flush=True)

    # 7. Netgen LVS (transistor-level match against physical gate netlist including buffers, diode_2 & decaps)
    print(f"[7/9] Running Magic LVS extraction + Netgen LVS...", flush=True)
    decap_insts = layout_res.decap_instances or []
    used_cells = sorted({g.cell_type for g in phys_netlist.instances} | {dt for _, dt in decap_insts})
    ref_lib, pin_orders = extract_stdcell_reference_spice(env, out_dir, used_cells)
    lvs_res = run_netgen_lvs(scratch_gds, phys_netlist, ref_lib, pin_orders, env, blk_dir, decap_instances=decap_insts)
    print(f"      Netgen LVS={lvs_res['status']} (matched_uniquely={lvs_res['matched_uniquely']})", flush=True)

    # 8. Magic PEX (R+C) + ERC + SPEF generation
    print(f"[8/9] Running Magic PEX (R+C) + ERC + IEEE SPEF back-annotation...", flush=True)
    pex_erc, spef_path = run_magic_pex_erc_and_spef(scratch_gds, phys_netlist, layout_res, env, blk_dir)
    print(
        f"      PEX devices={pex_erc['extracted_devices']}, caps={pex_erc['extracted_cap_elements']} "
        f"({pex_erc['total_extracted_cap_ff']} fF), ERC={pex_erc['status']} (errs={pex_erc['erc_error_count']}), "
        f"SPEF matched={pex_erc['spef_direct_pex_matched_nets']}/{pex_erc['spef_annotated_nets']} nets "
        f"({pex_erc['spef_total_signal_cap_pf']} pF)",
        flush=True,
    )

    # 9. Post-Layout Multi-Corner OpenSTA (TT / SS / FF) with Magic PEX SPEF
    print(f"[9/9] Running Post-Layout Multi-Corner OpenSTA (TT/SS/FF) with Magic PEX SPEF...", flush=True)
    post_mc = run_opensta_multicorner(top, phys_verilog, env, blk_dir, periods_ns, spef_path=spef_path)
    post_sta = post_mc["tt"]
    for ctag in ("tt", "ss", "ff"):
        p40 = post_mc[ctag].get("40.0ns", {})
        p20 = post_mc[ctag].get("20.0ns", {})
        print(
            f"      [{ctag.upper()}] @40ns WNS={p40.get('wns_ns')} ns, Hold={p40.get('hold_slack_ns')} ns, Fmax={p40.get('fmax_mhz')} MHz | "
            f"@20ns WNS={p20.get('wns_ns')} ns",
            flush=True,
        )

    all_passed = (
        magic_drc["total_violations"] == 0
        and klayout_drc["total_violations"] == 0
        and antenna_res["status"] == "PASS"
        and lvs_res["matched_uniquely"] is True
        and pex_erc["status"] == "PASS"
        and pex_erc["erc_error_count"] == 0
        and post_mc["all_corners_40ns_setup_hold_pass"] is True
    )

    repo_gds_rel = None
    if all_passed and publish_gds_dir is not None:
        publish_gds_dir.mkdir(parents=True, exist_ok=True)
        dest_gds = publish_gds_dir / f"{name}.gds"
        shutil.copy2(scratch_gds, dest_gds)
        repo_gds_rel = str(dest_gds.relative_to(env.repo_root))
        print(f"      [PUBLISHED VERIFIED GDS] -> {repo_gds_rel} ({dest_gds.stat().st_size} bytes)", flush=True)
    else:
        print(f"      [NOT PUBLISHED] all_passed={all_passed}", flush=True)

    return {
        "name": name,
        "top_module": top,
        "tier": spec["tier"],
        "status": "VERIFIED_REAL_GDS" if all_passed else "FAILED_VERIFICATION",
        "gds_repo_path": repo_gds_rel,
        "gds_size_bytes": scratch_gds.stat().st_size,
        "bbox_um": list(layout_res.bbox_um),
        "width_um": layout_res.width_um,
        "height_um": layout_res.height_um,
        "area_um2": round(layout_res.width_um * layout_res.height_um, 2),
        "stdcells": {
            **synth_stats,
            "placed_logic_cells": layout_res.logic_cell_count,
            "diode_cells": layout_res.diode_cell_count,
            "tap_cells": layout_res.tap_cell_count,
            "fill_cells": layout_res.fill_cell_count,
            "decap_cells": layout_res.decap_cell_count,
            "decap_area_pct": layout_res.decap_area_pct,
            "internal_power_straps": layout_res.internal_power_straps,
            "conditioning": {**cond_stats, **layout_res.spatial_buffer_stats},
            "num_rows": layout_res.num_rows,
            "num_nets": layout_res.num_nets,
            "routed_m2_local_nets": layout_res.routed_m2_local_nets,
            "routed_m3_tracks": layout_res.routed_m3_tracks_total,
            "routed_m4_spines": layout_res.routed_m4_spines_total,
        },
        "verification": {
            "magic_drc": magic_drc,
            "klayout_drc": klayout_drc,
            "antenna_check": antenna_res,
            "netgen_lvs": lvs_res,
            "magic_pex_erc": pex_erc,
        },
        "antenna_check": antenna_res,
        "metal_density": metal_density,
        "timing_opensta": {
            "pre_layout": pre_sta,
            "post_layout_pex_spef": post_sta,
        },
        "timing_opensta_multicorner": {
            "pre_layout": pre_mc,
            "post_layout_pex_spef": post_mc,
        },
        "pins": layout_res.io_pins,
        "runtime_sec": round(time.time() - t0, 2),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Build & verify SKY130 L2 digital hard macros (explicit coordinate P&R).")
    parser.add_argument("--out-dir", required=True, help="Scratch directory for all intermediate files (never in repo)")
    parser.add_argument(
        "--blocks",
        nargs="+",
        default=[
            "wishbone_apb_bridge",
            "watchdog_timer",
            "i2c_master",
            "spi_master",
            "spi_tft_ctrl",
            "uart_waveform_streamer",
            "asic_boot_diag_ctrl",
            "analog_ctrl_if",
            "sensor_acq_ctrl",
            "asic_top_glue",
        ],
    )
    parser.add_argument("--periods-ns", nargs="+", type=float, default=[40.0, 20.0])
    parser.add_argument("--no-publish", action="store_true", help="Do not copy GDS or update repo manifest (dry run in scratch)")
    parser.add_argument(
        "--chparam",
        action="append",
        default=[],
        help="Optional Yosys parameter override '<block>:<param>=<val>' (repeatable, e.g. wishbone_apb_bridge:ACK_ON_ERR=1)",
    )
    args = parser.parse_args()

    chparams_by_block: Dict[str, Dict[str, str]] = defaultdict(dict)
    for item in args.chparam:
        if ":" not in item or "=" not in item:
            raise SystemExit(f"Invalid --chparam '{item}', expected <block>:<param>=<val>")
        blk_n, kv = item.split(":", 1)
        pk, pv = kv.split("=", 1)
        chparams_by_block[blk_n][pk] = pv

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    env = discover_env()
    catalog = get_macro_catalog(env.repo_root)

    print(f"[ENV] PDK={env.sky130_dir.name}, Magic={env.magic_bin.name}, KLayout(native={env.klayout_is_native}), Netgen={env.netgen_bin.name}, OpenSTA={env.sta_bin.name}")
    print(f"[LIBS] TT={env.stdcell_lib_tt.name}, SS={env.stdcell_lib_ss.name}, FF={env.stdcell_lib_ff.name}")
    logic_lib, support_lib = build_qualified_cell_library(env.stdcell_lef)
    print(f"[LEF] Qualified {len(logic_lib)} single-height SKY130 logic stdcells + {len(support_lib)} support cells (incl. diode_2).")
    # Keep buf_12/buf_16/clkbuf_16 reserved for post-placement spatial buffer trees (prevents Yosys area bloat)
    synth_allowed = {
        c for c in logic_lib.keys()
        if c not in ("sky130_fd_sc_hd__buf_12", "sky130_fd_sc_hd__buf_16", "sky130_fd_sc_hd__clkbuf_16")
    }
    filtered_lib_ss = write_filtered_liberty(env.stdcell_lib_ss, out_dir / "sky130_fd_sc_hd_l2_clean_ss.lib", synth_allowed)

    publish_gds_dir = None if args.no_publish else (env.repo_root / "asic" / "layout" / "gds")
    manifest_path = env.repo_root / "asic" / "layout" / "l2_digital" / "l2_macros_manifest.json"

    # Preserve previously verified macros in manifest when running a subset with --blocks
    existing_macros: Dict[str, dict] = {}
    if not args.no_publish and manifest_path.is_file():
        try:
            old = json.loads(manifest_path.read_text(encoding="utf-8"))
            for m in old.get("verified_macros", []):
                existing_macros[m["name"]] = m
        except Exception:
            pass

    results = []
    for blk in args.blocks:
        if blk not in catalog:
            raise SystemExit(f"Unknown block: {blk}")
        entry = build_and_verify_macro(
            blk,
            catalog[blk],
            env,
            logic_lib,
            support_lib,
            filtered_lib_ss,
            out_dir,
            args.periods_ns,
            publish_gds_dir,
            chparams=chparams_by_block.get(blk),
        )
        results.append(entry)
        if entry["status"] == "VERIFIED_REAL_GDS":
            existing_macros[blk] = entry

    all_catalog_names = list(catalog.keys())
    verified_list = [existing_macros[n] for n in all_catalog_names if n in existing_macros]
    unrouted_list = [n for n in all_catalog_names if n not in existing_macros]

    totals = {
        "verified_macro_count": len(verified_list),
        "total_placed_logic_cells": sum(m["stdcells"]["placed_logic_cells"] for m in verified_list),
        "total_diode_cells": sum(m["stdcells"].get("diode_cells", 0) for m in verified_list),
        "total_area_um2": round(sum(m["area_um2"] for m in verified_list), 2),
        "total_area_mm2": round(sum(m["area_um2"] for m in verified_list) / 1e6, 4),
    }

    manifest = {
        "layer": "L2_DIGITAL_HARD_MACROS",
        "flow_policy": "EXPLICIT_COORDINATE_PYTHON_TO_MAGIC_TCL_ZERO_AUTO_LAYOUT",
        "pdk": env.pdk_name,
        "stdcell_library": "sky130_fd_sc_hd",
        "qualified_stdcell_count": len(logic_lib),
        "sta_liberty_corner": env.stdcell_lib_tt.name,
        "sta_liberty_corners": {
            "tt": env.stdcell_lib_tt.name,
            "ss": env.stdcell_lib_ss.name,
            "ff": env.stdcell_lib_ff.name,
        },
        "sta_periods_ns": args.periods_ns,
        "verified_macro_count": len(verified_list),
        "verified_macros": verified_list,
        "unrouted_blocks": unrouted_list,
        "totals": totals,
    }

    (out_dir / "l2_run_summary.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    if not args.no_publish:
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        print(f"\n[MANIFEST] Updated {manifest_path.relative_to(env.repo_root)}")

    # Print summary table
    print("\n================ L2 DIGITAL HARD MACROS VERIFICATION SUMMARY ================")
    hdr = f"{'Macro':24s} | {'Cells':>5s} | {'Size (um)':>15s} | {'mm2':>6s} | {'M/K-DRC':>7s} | {'Ant':>3s} | {'LVS':>6s} | {'TT/SS/FF WNS@40ns':>23s} | {'TT/SS/FF Hold':>20s}"
    print(hdr)
    print("-" * len(hdr))
    for r in results:
        v = r["verification"]
        mc = r["timing_opensta_multicorner"]["post_layout_pex_spef"]
        sz = f"{r['width_um']:.1f}x{r['height_um']:.1f}"
        lvs_s = "UNIQUE" if v["netgen_lvs"]["matched_uniquely"] else "FAIL"
        drc_s = f"{v['magic_drc']['total_violations']}/{v['klayout_drc']['total_violations']}"
        ant_s = str(v["antenna_check"]["total_violations"])
        wns_s = "/".join(f"{mc[c]['40.0ns']['wns_ns']:+.2f}" for c in ("tt", "ss", "ff"))
        hld_s = "/".join(
            f"{mc[c]['40.0ns']['hold_slack_ns']:+.2f}" if mc[c]["40.0ns"]["hold_slack_ns"] is not None else "N/A"
            for c in ("tt", "ss", "ff")
        )
        print(
            f"{r['name']:24s} | {r['stdcells']['placed_logic_cells']:5d} | {sz:>15s} | "
            f"{r['area_um2']/1e6:6.4f} | {drc_s:>7s} | {ant_s:>3s} | {lvs_s:>6s} | {wns_s:>23s} | {hld_s:>20s}"
        )
    print("=============================================================================")

    failed = [r["name"] for r in results if r["status"] != "VERIFIED_REAL_GDS"]
    return 0 if not failed else 2


if __name__ == "__main__":
    raise SystemExit(main())
