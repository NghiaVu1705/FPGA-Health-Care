#!/usr/bin/env python3
"""
verify_l1_analog.py — End-to-End 5-Gate Physical & Post-Layout Verification Suite
for `sky130_afe_ota_macro` (Layer L1 Custom Analog Macro).

All intermediate files (.mag, .ext, .sim, .nodes, .log, .raw, .spiceinit,
.lyrdb, scratch GDS/SPICE) are written strictly into `--out-dir` (NEVER inside
the repository!).

MANDATORY VERIFICATION GATES:
  1. Magic `drc(full)` on exported GDS (FEOL + BEOL): 0 violations.
  2. Native KLayout `sky130A_mr.drc` on exported GDS: 0 violations.
  3. Netgen LVS (`sky130A_setup.tcl`): GDS-extracted LVS SPICE vs
     `sky130_afe_ota_macro_ref.sp` -> `Circuits match uniquely`, 0 property/pin errors.
  4. Magic PEX + ERC: full R+C parasitic extraction (`cthresh 0.01`, `rthresh 10`,
     `extresist on`), 0 ERC errors, zero AVDD/AVSS/tail shorts, verified
     triple-well AVSS isolation from global substrate `SUB`.
  5. Pre-Layout vs Post-Layout `ngspice` Simulation using real SKY130A BSIM4 +
     MiM cap + P+ poly resistor models (dynamically resolved, zero hardcoded paths):
     - Open-loop DC Gain `Aol` (dB)
     - Unity-Gain Bandwidth `UGBW` (MHz)
     - Phase Margin `PM` (deg, >= 60 deg required)
     - `CMRR @ 50/60 Hz` (dB)
     - `PSRR @ 50/60 Hz` (dB)
     - Input-referred noise `0.5-150 Hz` (uVrms)
     - Power (uW @ 1.8 V)
     - Unity-gain 100 mV step 1% settling time (us)
     - Bypass CMOS TG on-resistance (`Ron`, Ohm) & off-isolation (dB)

With `--publish`, ONLY after ALL 5 gates PASS, copies the verified GDS to
`asic/layout/gds/sky130_afe_ota_macro.gds` and writes
`asic/layout/l1_analog/l1_analog_manifest.json`.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


SCRIPT_DIR = Path(__file__).resolve().parent
LAYOUT_DIR = SCRIPT_DIR.parent
CELL_NAME = "sky130_afe_ota_macro"
REF_SPICE = SCRIPT_DIR / "sky130_afe_ota_macro_ref.sp"
BUILD_SCRIPT = SCRIPT_DIR / "build_afe_ota_macro.py"
CANONICAL_PINS = [
    "AVDD",
    "AVSS",
    "VINP",
    "VINN",
    "VOUT",
    "IBIAS",
    "BYP_EN",
    "BYP_ENB",
    "BYP_IN",
    "BYP_OUT",
]


def find_pdk_root(explicit: Optional[str] = None) -> Path:
    candidates: List[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    for env_var in ("PDK_ROOT", "SKY130_PDK_ROOT"):
        val = os.environ.get(env_var)
        if val:
            p = Path(val)
            candidates.append(p / "sky130A" if (p / "sky130A").is_dir() else p)
    home = Path.home()
    candidates.extend(
        [
            home / ".volare" / "sky130A",
            home / ".volare" / "volare" / "sky130" / "versions",
        ]
    )
    openroad = os.environ.get("OPENROAD_ROOT")
    if openroad:
        candidates.append(Path(openroad) / "pdks" / "sky130A")
    for cand in candidates:
        if (cand / "libs.tech" / "magic" / "sky130A.magicrc").is_file():
            return cand.resolve()
        if cand.is_dir():
            for sub in sorted(cand.glob("*/sky130A"), reverse=True):
                if (sub / "libs.tech" / "magic" / "sky130A.magicrc").is_file():
                    return sub.resolve()
    raise FileNotFoundError("Could not locate SKY130A PDK root (set PDK_ROOT)")


def find_tool(name: str, extra_candidates: List[Path], explicit: Optional[str] = None) -> str:
    if explicit and Path(explicit).is_file():
        return explicit
    for cand in extra_candidates:
        if cand.is_file():
            return str(cand)
    found = shutil.which(name)
    if found:
        return found
    raise FileNotFoundError(f"Required EDA tool '{name}' not found")


def resolve_sky130_fd_pr_root(pdk_root: Path) -> Path:
    """
    Dynamically locate `sky130_fd_pr` SPICE model tree (for MiM cap & poly-res models)
    by inspecting `$PDK_ROOT/libs.tech/ngspice/sky130.lib.spice` `.include` entries
    and standard PDK locations — ZERO hardcoded user paths.
    """
    sky_lib = pdk_root / "libs.tech" / "ngspice" / "sky130.lib.spice"
    candidates: List[Path] = [
        pdk_root / "libs.ref" / "sky130_fd_pr" / "spice",
        pdk_root / "libs.tech" / "ngspice",
    ]
    if sky_lib.is_file():
        txt = sky_lib.read_text(encoding="utf-8", errors="ignore")
        for m in re.finditer(r'^\s*\.include\s+"([^"]+)"', txt, re.MULTILINE | re.IGNORECASE):
            inc_path = Path(m.group(1))
            for parent in inc_path.parents:
                if (parent / "cells" / "cap_mim_m3").is_dir() and (
                    parent / "cells" / "res_high_po"
                ).is_dir():
                    candidates.insert(0, parent)
                    break
    for cand in candidates:
        if (cand / "cells" / "cap_mim_m3" / "sky130_fd_pr__cap_mim_m3_1.model.spice").is_file():
            return cand.resolve()
    raise FileNotFoundError(
        f"Could not locate sky130_fd_pr passive models (cap_mim_m3 / res_high_po) from {sky_lib}"
    )


def stage_ngspice_models(pdk_root: Path, out_dir: Path) -> Path:
    """
    Stage ngspice-compatible SKY130A model wrapper into `<out_dir>/sky130_models/`
    using real Volare/SkyWater PDK files (BSIM4 MOSFETs + MiM cap + P+ poly res).
    """
    models_dir = out_dir / "sky130_models"
    models_dir.mkdir(parents=True, exist_ok=True)
    sky_lib = pdk_root / "libs.tech" / "ngspice" / "sky130.lib.spice"
    pr_root = resolve_sky130_fd_pr_root(pdk_root)

    # 1. Parameter definitions from sky130_fd_pr__model__linear.model.spice (strip raw .include)
    lin_src = pr_root / "models" / "sky130_fd_pr__model__linear.model.spice"
    lin_params = "\n".join(
        ln
        for ln in lin_src.read_text(encoding="utf-8").splitlines()
        if not ln.strip().lower().startswith(".include")
    )
    (models_dir / "linear_params.spice").write_text(lin_params + "\n", encoding="utf-8")

    # 2. sky130_fd_pr__cap_mim_m3_1 (strip HSPICE-only dev/gauss for ngspice, matching open_pdks)
    cap_src = pr_root / "cells" / "cap_mim_m3" / "sky130_fd_pr__cap_mim_m3_1.model.spice"
    cap_txt = re.sub(r"\s+dev/gauss='[^']*'", "", cap_src.read_text(encoding="utf-8"))
    (models_dir / "cap_mim_m3_1.spice").write_text(cap_txt, encoding="utf-8")

    # 3. sky130_fd_pr__res_high_po_1p41 (apply standard open_pdks ngspice subckt header fix)
    res_src = pr_root / "cells" / "res_high_po" / "sky130_fd_pr__res_high_po_1p41.model.spice"
    res_txt = res_src.read_text(encoding="utf-8")
    res_txt = res_txt.replace(
        ".subckt  sky130_fd_pr__res_high_po_1p41 r0 r1 b\n+ \n.param  w = 1.410 l = 5 mult = 1.0\n+ \n+ body_pelgrom",
        ".subckt  sky130_fd_pr__res_high_po_1p41 r0 r1 b w=1.410 l=5 mult=1.0\n.param body_pelgrom",
    )
    res_txt = res_txt.replace("c1 r0 b c = {", "c1 r0 b {").replace("c2 r1 b c = {", "c2 r1 b {")
    (models_dir / "res_high_po_1p41.spice").write_text(res_txt, encoding="utf-8")

    wrapper = models_dir / "sky130_analog_tt.spice"
    wrapper.write_text(
        "\n".join(
            [
                f'.lib "{sky_lib}" tt',
                f'.include "{pr_root / "models" / "r+c" / "res_typical__cap_typical.spice"}"',
                f'.include "{pr_root / "models" / "r+c" / "res_typical__cap_typical__lin.spice"}"',
                f'.include "{models_dir / "linear_params.spice"}"',
                f'.include "{pr_root / "models" / "corners" / "tt" / "nonfet.spice"}"',
                f'.include "{models_dir / "cap_mim_m3_1.spice"}"',
                f'.include "{models_dir / "res_high_po_1p41.spice"}"',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return wrapper


def run_magic_drc_on_gds(
    magic_bin: str, magic_rc: Path, gds_path: Path, out_dir: Path
) -> Dict[str, Any]:
    """Gate 1: Magic drc(full) on exported GDS (FEOL + BEOL)."""
    drc_dir = out_dir / "gate1_magic_drc"
    drc_dir.mkdir(parents=True, exist_ok=True)
    tcl_path = drc_dir / "magic_drc.tcl"
    rpt_path = drc_dir / "magic_drc.rpt"
    log_path = drc_dir / "magic_drc.log"
    tcl_path.write_text(
        f"""drc off
gds readonly false
gds rescale false
gds read {{{gds_path}}}
load {CELL_NAME}
select top cell
expand
drc euclidean on
drc style drc(full)
drc on
drc check
drc catchup
set total [drc list count total]
set reasons [drc listall why]
set fh [open {{{rpt_path}}} "w"]
puts $fh "MAGIC_DRC_TOTAL=$total"
foreach {{why boxes}} $reasons {{
    puts $fh "RULE: $why | COUNT=[llength $boxes]"
}}
close $fh
puts "MAGIC_DRC_TOTAL=$total"
quit -noprompt
""",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [magic_bin, "-noconsole", "-dnull", "-rcfile", str(magic_rc), str(tcl_path)],
        cwd=str(drc_dir),
        capture_output=True,
        text=True,
        timeout=180,
    )
    log_path.write_text(proc.stdout + "\n" + proc.stderr, encoding="utf-8")
    if proc.returncode != 0 or not rpt_path.is_file():
        raise RuntimeError(f"Magic DRC failed (rc={proc.returncode}), see {log_path}")

    total = -1
    rules: List[Dict[str, Any]] = []
    for line in rpt_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("MAGIC_DRC_TOTAL="):
            total = int(line.split("=", 1)[1].strip())
        elif line.startswith("RULE: "):
            parts = line[6:].rsplit(" | COUNT=", 1)
            rules.append({"rule": parts[0], "count": int(parts[1])})
    return {
        "tool": "magic",
        "style": "drc(full)",
        "feol_included": True,
        "beol_included": True,
        "input_gds": str(gds_path),
        "total_violations": total,
        "rules": rules,
        "status": "PASS" if total == 0 else "FAIL",
    }


def run_klayout_drc(
    klayout_bin: str, pdk_root: Path, gds_path: Path, out_dir: Path
) -> Dict[str, Any]:
    """Gate 2: Native KLayout sky130A_mr.drc on exported GDS."""
    kl_dir = out_dir / "gate2_klayout_drc"
    kl_dir.mkdir(parents=True, exist_ok=True)
    deck_src = pdk_root / "libs.tech" / "klayout" / "drc" / "sky130A_mr.drc"
    if not deck_src.is_file():
        raise FileNotFoundError(f"KLayout DRC deck not found: {deck_src}")
    deck_copy = kl_dir / "sky130A_mr.lydrc"
    shutil.copy2(deck_src, deck_copy)
    rpt_path = kl_dir / "klayout_drc.lyrdb"
    log_path = kl_dir / "klayout_drc.log"

    proc = subprocess.run(
        [
            klayout_bin,
            "-zz",
            "-rd",
            f"input={gds_path}",
            "-rd",
            f"report={rpt_path}",
            "-r",
            str(deck_copy),
        ],
        cwd=str(kl_dir),
        capture_output=True,
        text=True,
        timeout=180,
    )
    log_path.write_text(proc.stdout + "\n" + proc.stderr, encoding="utf-8")
    if proc.returncode != 0 or not rpt_path.is_file():
        raise RuntimeError(f"KLayout DRC failed (rc={proc.returncode}), see {log_path}")

    root = ET.parse(rpt_path).getroot()
    counts: Dict[str, int] = {}
    for item in root.findall(".//item"):
        cat = item.findtext("category") or "unknown"
        counts[cat] = counts.get(cat, 0) + 1
    total = sum(counts.values())
    return {
        "tool": "klayout_native",
        "deck": "sky130A_mr.drc",
        "input_gds": str(gds_path),
        "total_violations": total,
        "rules": [{"rule": k, "count": v} for k, v in sorted(counts.items())],
        "status": "PASS" if total == 0 else "FAIL",
    }


def run_netgen_lvs(
    magic_bin: str,
    magic_rc: Path,
    netgen_bin: str,
    pdk_root: Path,
    gds_path: Path,
    out_dir: Path,
) -> Dict[str, Any]:
    """Gate 3: GDS -> Magic `ext2spice lvs` -> Netgen LVS vs reference schematic."""
    lvs_dir = out_dir / "gate3_netgen_lvs"
    lvs_dir.mkdir(parents=True, exist_ok=True)
    ext_sp = lvs_dir / f"{CELL_NAME}_gds_lvs.sp"
    tcl_path = lvs_dir / "extract_lvs.tcl"
    ext_log = lvs_dir / "extract_lvs.log"
    lvs_rpt = lvs_dir / "netgen_lvs.rpt"
    lvs_log = lvs_dir / "netgen_lvs.log"
    lvs_setup = pdk_root / "libs.tech" / "netgen" / "sky130A_setup.tcl"

    # Extract directly from exported GDS (proves GDS itself is 100% LVS-clean!)
    tcl_path.write_text(
        f"""drc off
gds readonly false
gds rescale false
gds read {{{gds_path}}}
load {CELL_NAME}
select top cell
expand
extract do local
extract all
ext2spice lvs
ext2spice scale off
ext2spice subcircuit top on
ext2spice -o {{{ext_sp}}}
quit -noprompt
""",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [magic_bin, "-noconsole", "-dnull", "-rcfile", str(magic_rc), str(tcl_path)],
        cwd=str(lvs_dir),
        capture_output=True,
        text=True,
        timeout=180,
    )
    ext_log.write_text(proc.stdout + "\n" + proc.stderr, encoding="utf-8")
    if proc.returncode != 0 or not ext_sp.is_file():
        raise RuntimeError(f"Magic LVS extraction failed, see {ext_log}")

    ng_proc = subprocess.run(
        [
            netgen_bin,
            "-batch",
            "lvs",
            f"{ext_sp} {CELL_NAME}",
            f"{REF_SPICE} {CELL_NAME}",
            str(lvs_setup),
            str(lvs_rpt),
        ],
        cwd=str(lvs_dir),
        capture_output=True,
        text=True,
        timeout=120,
    )
    lvs_log.write_text(ng_proc.stdout + "\n" + ng_proc.stderr, encoding="utf-8")
    rpt_text = lvs_rpt.read_text(encoding="utf-8", errors="replace") if lvs_rpt.is_file() else ""
    matched = "Circuits match uniquely." in rpt_text
    pin_mismatch = "Mismatch" in rpt_text or "failed pin matching" in rpt_text
    prop_error = "Property errors were found" in rpt_text

    # Parse device summary lines
    dev_summary: Dict[str, str] = {}
    for line in rpt_text.splitlines():
        m = re.match(r"^(sky130_fd_pr__\S+\s+\([^)]+\))\s+\|", line)
        if m:
            dev_name = m.group(1).split()[0]
            dev_summary[dev_name] = m.group(1).split()[1]

    passed = matched and (not pin_mismatch) and (not prop_error)
    return {
        "tool": "netgen",
        "setup": "sky130A_setup.tcl",
        "source": "gds_extracted_vs_ref_spice",
        "circuits_match_uniquely": matched,
        "property_errors": prop_error,
        "pin_mismatch": pin_mismatch,
        "device_summary": dev_summary,
        "status": "PASS" if passed else "FAIL",
        "report_tail": rpt_text[-1200:],
    }


def run_magic_pex_erc(
    magic_bin: str, magic_rc: Path, mag_path: Path, out_dir: Path
) -> Tuple[Dict[str, Any], Path]:
    """Gate 4: Magic R+C PEX (`cthresh 0.01`, `rthresh 10`, `extresist`) + ERC checks."""
    pex_dir = out_dir / "gate4_magic_pex_erc"
    pex_dir.mkdir(parents=True, exist_ok=True)
    pex_sp = pex_dir / f"{CELL_NAME}_pex.spice"
    tcl_path = pex_dir / "run_pex.tcl"
    log_path = pex_dir / "run_pex.log"

    tcl_path.write_text(
        f"""drc off
load {{{mag_path}}}
select top cell
expand
extract do local
extract all
ext2sim labels on
ext2sim
extresist tolerance 10
catch {{extresist}} res_msg
puts "EXTRESIST_MSG=$res_msg"
ext2spice lvs
ext2spice cthresh 0.01
ext2spice rthresh 10
ext2spice extresist on
ext2spice scale off
ext2spice subcircuit top on
ext2spice format ngspice
ext2spice -o {{{pex_sp}}}
quit -noprompt
""",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [magic_bin, "-noconsole", "-dnull", "-rcfile", str(magic_rc), str(tcl_path)],
        cwd=str(pex_dir),
        capture_output=True,
        text=True,
        timeout=240,
    )
    log_text = proc.stdout + "\n" + proc.stderr
    log_path.write_text(log_text, encoding="utf-8")
    if proc.returncode != 0 or not pex_sp.is_file():
        raise RuntimeError(f"Magic PEX extraction failed, see {log_path}")

    # ERC Analysis on extracted `.ext` + `.spice` + Magic log
    ext_file = pex_dir / f"{CELL_NAME}.ext"
    ext_text = ext_file.read_text(encoding="utf-8", errors="replace") if ext_file.is_file() else ""
    pex_lines = pex_sp.read_text(encoding="utf-8", errors="replace").splitlines()

    erc_errors: List[str] = []
    # Check Magic short/port warnings
    for ln in log_text.splitlines():
        if "electrically shorted" in ln.lower() or "floating" in ln.lower():
            erc_errors.append(ln.strip())

    # Check explicit triple-well node separation in `.ext`
    # Format: node "<name>" <R> <C> <x> <y> <layer> <pw_area> <pw_perim> <dnw_area> <dnw_perim> <nw_area> <nw_perim> ...
    node_info: Dict[str, Dict[str, Any]] = {}
    substrate_name = None
    for ln in ext_text.splitlines():
        if ln.startswith('node "'):
            parts = ln.split()
            nname = parts[1].strip('"')
            node_info[nname] = {
                "layer": parts[6] if len(parts) > 6 else "",
                "pw_area": int(parts[7]) if len(parts) > 7 else 0,
                "dnw_area": int(parts[9]) if len(parts) > 9 else 0,
                "nw_area": int(parts[11]) if len(parts) > 11 else 0,
            }
        elif ln.startswith('substrate "'):
            substrate_name = ln.split()[1].strip('"')
        elif ln.startswith("merge "):
            if "AVDD" in ln and "AVSS" in ln:
                erc_errors.append(f"Short detected in .ext: {ln}")

    avss_iso = False
    if "AVDD" not in node_info:
        erc_errors.append("AVDD node missing in .ext")
    else:
        if node_info["AVDD"]["dnw_area"] <= 0 or node_info["AVDD"]["nw_area"] <= 0:
            erc_errors.append(f"AVDD missing expected dnwell/nwell area: {node_info['AVDD']}")
        if node_info["AVDD"]["pw_area"] > 0:
            erc_errors.append(f"AVDD shorted to pwell: {node_info['AVDD']}")

    if "AVSS" not in node_info:
        erc_errors.append("AVSS node missing in .ext (not isolated from substrate!)")
    else:
        if node_info["AVSS"]["pw_area"] <= 0:
            erc_errors.append(f"AVSS missing isolated pwell area: {node_info['AVSS']}")
        if node_info["AVSS"]["dnw_area"] > 0 or node_info["AVSS"]["nw_area"] > 0:
            erc_errors.append(f"AVSS shorted to nwell/dnwell: {node_info['AVSS']}")
        avss_iso = (
            node_info["AVSS"]["pw_area"] > 0
            and node_info["AVSS"]["dnw_area"] == 0
            and substrate_name != "AVSS"
        )
    if substrate_name == "AVSS":
        erc_errors.append("AVSS shorted to global chip substrate (dnwell isolation failed!)")

    # Count extracted real devices & parasitics
    n_x = sum(1 for ln in pex_lines if ln.startswith("X"))
    n_c = sum(1 for ln in pex_lines if ln.startswith("C"))
    n_r = sum(1 for ln in pex_lines if ln.startswith("R"))
    if n_x != 243:
        erc_errors.append(f"Expected 243 extracted SKY130 devices, got {n_x}")
    if n_c == 0 or n_r == 0:
        erc_errors.append(f"PEX failed to extract parasitics (C={n_c}, R={n_r})")

    result = {
        "tool": "magic_pex_erc",
        "cthresh_ff": 0.01,
        "rthresh_ohm": 10.0,
        "extracted_devices": n_x,
        "parasitic_capacitors": n_c,
        "parasitic_resistors": n_r,
        "avss_isolated_pwell": avss_iso,
        "global_substrate_node": substrate_name,
        "avdd_avss_short": any("AVDD" in e and "AVSS" in e for e in erc_errors),
        "erc_error_count": len(erc_errors),
        "erc_errors": erc_errors,
        "status": "PASS" if len(erc_errors) == 0 else "FAIL",
    }
    return result, pex_sp


def parse_subckt_pins(spice_path: Path, subckt_name: str) -> List[str]:
    """Read exact pin order of `.subckt <subckt_name> ...` handling `+` continuations."""
    lines = spice_path.read_text(encoding="utf-8", errors="replace").splitlines()
    for idx, line in enumerate(lines):
        if re.match(rf"^\s*\.subckt\s+{re.escape(subckt_name)}\b", line, re.IGNORECASE):
            combined = line.strip()
            j = idx + 1
            while j < len(lines) and lines[j].lstrip().startswith("+"):
                combined += " " + lines[j].lstrip()[1:].strip()
                j += 1
            tokens = combined.split()
            return tokens[2:]
    raise ValueError(f".subckt {subckt_name} not found in {spice_path}")


def bind_instance(inst_name: str, pin_order: List[str], net_map: Dict[str, str]) -> str:
    nets = [net_map[p.upper()] for p in pin_order]
    return f"{inst_name} " + " ".join(nets) + f" {CELL_NAME}"


def build_split_testbenches(
    models_wrapper: Path, dut_spice: Path, pin_order: List[str]
) -> Dict[str, str]:
    """
    Build 5 clean, single-instance ngspice-47 testbenches executed identically on
    BOTH Pre-Layout (`sky130_afe_ota_macro_ref.sp`) and Post-Layout PEX netlists:
      1. `ac_noise`: Open-loop AC (Aol, UGBW, PM) + DC Power + Noise (0.5-150 Hz)
      2. `cmrr`:     Common-mode gain @ 50/60 Hz (combined with Aol -> CMRR)
      3. `psrr`:     Power-supply gain @ 50/60 Hz (combined with Aol -> PSRR+)
      4. `tran`:     Unity-gain 100 mV step 1% settling time (Cload = 5 pF)
      5. `bypass`:   Bypass CMOS TG on-resistance (Ron @ 0.9 V) & off-isolation
    Single-instance partitioning keeps KLU matrix solves 6x smaller (~36x faster)
    on the full 17,000-element R+C PEX netlist without sacrificing a single parasitic.
    """
    common_hdr = f"""* SKY130A Analog Macro Verification Testbench
.include "{models_wrapper}"
.include "{dut_spice}"
.options rshunt=1e12 gmin=1e-12
.global SUB
Vsub SUB 0 DC 0
Vss  vss 0 DC 0
Vcm  vcm 0 DC 0.65
"""

    tb1_inst = bind_instance(
        "Xota1",
        pin_order,
        {
            "AVDD": "vdd1",
            "AVSS": "vss",
            "VINP": "inp1",
            "VINN": "inn1",
            "VOUT": "out1",
            "IBIAS": "ibias1",
            "BYP_EN": "vss",
            "BYP_ENB": "vdd1",
            "BYP_IN": "vcm",
            "BYP_OUT": "byp1_out",
        },
    )
    tb1 = common_hdr + f"""
Vdd1   vdd1   0 DC 1.8 AC 0
Ibias1 ibias1 vss DC 10u
Vdiff  vin_ac 0 DC 0 AC 1
Einp   inp1   vcm vin_ac 0  0.5
Einn   inn1a  vcm vin_ac 0 -0.5
Lfb1   out1   inn1d 1e9
Rfb1   inn1d  inn1  1k
Cac1   inn1a  inn1  1e3
{tb1_inst}
Cload1 out1   vss   5p
Rbyp1  byp1_out vss 10meg

.control
set filetype=ascii
op
let power_uw = -i(Vdd1) * 1.8 * 1e6
let vout_dc_v = v(out1)
print power_uw vout_dc_v

ac dec 25 0.1 100meg
let mag_db = db(v(out1))
let ph_deg = 180/pi * cph(v(out1))
meas ac aol_dc_db  find mag_db at=0.5
meas ac aol_50_db  find mag_db at=50
meas ac aol_60_db  find mag_db at=60
meas ac ugbw_hz    when mag_db=0 fall=1
meas ac ph_at_ugbw find ph_deg when mag_db=0 fall=1
let phase_margin_deg = 180 + ph_at_ugbw
print aol_dc_db aol_50_db aol_60_db ugbw_hz phase_margin_deg

noise v(out1) Vdiff dec 20 0.5 150
setplot noise2
let noise_0p5_150hz_uvrms = inoise_total * 1e6
print noise_0p5_150hz_uvrms
quit
.endc
.end
"""

    tb2_inst = bind_instance(
        "Xota2",
        pin_order,
        {
            "AVDD": "vdd2",
            "AVSS": "vss",
            "VINP": "cm_ac",
            "VINN": "inn2",
            "VOUT": "out2",
            "IBIAS": "ibias2",
            "BYP_EN": "vss",
            "BYP_ENB": "vdd2",
            "BYP_IN": "vcm",
            "BYP_OUT": "byp2_out",
        },
    )
    tb2 = common_hdr + f"""
Vdd2   vdd2   0 DC 1.8
Ibias2 ibias2 vss DC 10u
Vcm_ac cm_ac  0 DC 0.65 AC 1
Lfb2   out2   inn2d 1e9
Rfb2   inn2d  inn2  1k
Cac2   cm_ac  inn2  1e3
{tb2_inst}
Cload2 out2   vss   5p
Rbyp2  byp2_out vss 10meg

.control
set filetype=ascii
ac dec 20 1 1k
let acm_db = db(v(out2))
meas ac acm_50_db find acm_db at=50
meas ac acm_60_db find acm_db at=60
print acm_50_db acm_60_db
quit
.endc
.end
"""

    tb3_inst = bind_instance(
        "Xota3",
        pin_order,
        {
            "AVDD": "vdd3",
            "AVSS": "vss",
            "VINP": "vcm",
            "VINN": "inn3",
            "VOUT": "out3",
            "IBIAS": "ibias3",
            "BYP_EN": "vss",
            "BYP_ENB": "vdd3",
            "BYP_IN": "vcm",
            "BYP_OUT": "byp3_out",
        },
    )
    tb3 = common_hdr + f"""
Vdd3   vdd3   0 DC 1.8 AC 1
Ibias3 ibias3 vss DC 10u
Lfb3   out3   inn3d 1e9
Rfb3   inn3d  inn3  1k
Cac3   vcm    inn3  1e3
{tb3_inst}
Cload3 out3   vss   5p
Rbyp3  byp3_out vss 10meg

.control
set filetype=ascii
ac dec 20 1 1k
let apsr_db = db(v(out3))
meas ac apsr_50_db find apsr_db at=50
meas ac apsr_60_db find apsr_db at=60
print apsr_50_db apsr_60_db
quit
.endc
.end
"""

    tb4_inst = bind_instance(
        "Xota4",
        pin_order,
        {
            "AVDD": "vdd4",
            "AVSS": "vss",
            "VINP": "in4",
            "VINN": "out4",
            "VOUT": "out4",
            "IBIAS": "ibias4",
            "BYP_EN": "vss",
            "BYP_ENB": "vdd4",
            "BYP_IN": "vcm",
            "BYP_OUT": "byp4_out",
        },
    )
    tb4 = common_hdr + f"""
Vdd4   vdd4   0 DC 1.8
Ibias4 ibias4 vss DC 10u
Vstep  in4    0 PULSE(0.60 0.70 1.0u 5n 5n 10u 20u)
{tb4_inst}
Cload4 out4   vss   5p
Rbyp4  byp4_out vss 10meg

.control
set filetype=ascii
tran 20n 3.5u
meas tran vstep_final find v(out4) at=3.4u
meas tran t_cross_99  when v(out4)=0.699 rise=1 td=1.0u
meas tran vstep_peak  max  v(out4) from=1.0u to=3.4u
let t_settle_1pct_us = (t_cross_99 - 1.0e-6) * 1e6
let overshoot_pct    = (vstep_peak - vstep_final) / 0.10 * 100
print vstep_final t_settle_1pct_us overshoot_pct
quit
.endc
.end
"""

    tb5_on_inst = bind_instance(
        "Xsw_on",
        pin_order,
        {
            "AVDD": "vdd5",
            "AVSS": "vss",
            "VINP": "vcm",
            "VINN": "vcm",
            "VOUT": "ota5_on_nc",
            "IBIAS": "ibias5_on",
            "BYP_EN": "vdd5",
            "BYP_ENB": "vss",
            "BYP_IN": "byp_on_in",
            "BYP_OUT": "byp_on_out",
        },
    )
    tb5_on = common_hdr + f"""
Vdd5       vdd5       0 DC 1.8
Ibias5_on  ibias5_on  vss DC 10u
Vbyp_on    byp_on_in  0 DC 0.91
Vbyp_on_lo byp_on_out 0 DC 0.90
{tb5_on_inst}
Rnc5_on    ota5_on_nc vss 10meg

.control
set filetype=ascii
op
let byp_ron_ohm = 0.01 / abs(i(Vbyp_on))
print byp_ron_ohm
quit
.endc
.end
"""

    tb5_off_inst = bind_instance(
        "Xsw_off",
        pin_order,
        {
            "AVDD": "vdd5",
            "AVSS": "vss",
            "VINP": "vcm",
            "VINN": "vcm",
            "VOUT": "ota5_off_nc",
            "IBIAS": "ibias5_off",
            "BYP_EN": "vss",
            "BYP_ENB": "vdd5",
            "BYP_IN": "byp_off_in",
            "BYP_OUT": "byp_off_out",
        },
    )
    tb5_off = common_hdr + f"""
Vdd5       vdd5       0 DC 1.8
Ibias5_off ibias5_off vss DC 10u
Vbyp_off   byp_off_in 0 DC 0.90 AC 1
{tb5_off_inst}
Rload_off  byp_off_out vcm 10k
Rnc5_off   ota5_off_nc vss 10meg

.control
set filetype=ascii
ac dec 20 10 10k
let byp_off_db = db(v(byp_off_out))
meas ac byp_off_100hz_db find byp_off_db at=100
meas ac byp_off_1khz_db  find byp_off_db at=1000
let byp_off_iso_100hz_db = -byp_off_100hz_db
let byp_off_iso_1khz_db  = -byp_off_1khz_db
print byp_off_iso_100hz_db byp_off_iso_1khz_db
quit
.endc
.end
"""
    return {
        "ac_noise": tb1,
        "cmrr": tb2,
        "psrr": tb3,
        "tran": tb4,
        "byp_on": tb5_on,
        "byp_off": tb5_off,
    }


def parse_ngspice_scalars(log_text: str) -> Dict[str, float]:
    pat = re.compile(
        r"^\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\b"
    )
    out: Dict[str, float] = {}
    for line in log_text.splitlines():
        m = pat.match(line)
        if m:
            val = float(m.group(2))
            if math.isfinite(val):
                out[m.group(1).lower()] = val
    return out


def _run_one_tb(
    ngspice_bin: str, sim_dir: Path, run_label: str, tb_name: str, tb_text: str
) -> Dict[str, float]:
    sp_path = sim_dir / f"tb_{run_label}_{tb_name}.sp"
    log_path = sim_dir / f"tb_{run_label}_{tb_name}.log"
    sp_path.write_text(tb_text, encoding="utf-8")
    proc = subprocess.run(
        [ngspice_bin, "-b", str(sp_path), "-o", str(log_path)],
        cwd=str(sim_dir),
        capture_output=True,
        text=True,
        timeout=180,
    )
    log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
    if proc.returncode != 0 or "Simulation interrupted due to error" in log_text:
        raise RuntimeError(
            f"ngspice failed for {run_label}/{tb_name} (rc={proc.returncode}).\n"
            f"STDERR:\n{proc.stderr[-1000:]}\nLOG TAIL:\n{log_text[-1500:]}"
        )
    return parse_ngspice_scalars(log_text)


def run_ngspice_sim(
    ngspice_bin: str,
    models_wrapper: Path,
    dut_spice: Path,
    run_label: str,
    sim_dir: Path,
) -> Dict[str, float]:
    sim_dir.mkdir(parents=True, exist_ok=True)
    (sim_dir / ".spiceinit").write_text("set ngbehavior=hsa\nset ng_nomodcheck\n", encoding="utf-8")
    pin_order = parse_subckt_pins(dut_spice, CELL_NAME)
    tbs = build_split_testbenches(models_wrapper, dut_spice, pin_order)

    vals: Dict[str, float] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futs = {
            pool.submit(_run_one_tb, ngspice_bin, sim_dir, run_label, name, txt): name
            for name, txt in tbs.items()
        }
        for fut in concurrent.futures.as_completed(futs):
            vals.update(fut.result())

    vals["cmrr_50_db"] = vals["aol_50_db"] - vals["acm_50_db"]
    vals["cmrr_60_db"] = vals["aol_60_db"] - vals["acm_60_db"]
    vals["psrr_50_db"] = vals["aol_50_db"] - vals["apsr_50_db"]
    vals["psrr_60_db"] = vals["aol_60_db"] - vals["apsr_60_db"]

    required = [
        "aol_dc_db",
        "ugbw_hz",
        "phase_margin_deg",
        "cmrr_50_db",
        "cmrr_60_db",
        "psrr_50_db",
        "psrr_60_db",
        "noise_0p5_150hz_uvrms",
        "power_uw",
        "t_settle_1pct_us",
        "overshoot_pct",
        "byp_ron_ohm",
        "byp_off_iso_100hz_db",
        "byp_off_iso_1khz_db",
    ]
    missing = [k for k in required if k not in vals]
    if missing:
        raise RuntimeError(f"ngspice {run_label} missing metrics: {missing}")

    return {
        "aol_dc_db": round(vals["aol_dc_db"], 3),
        "ugbw_mhz": round(vals["ugbw_hz"] / 1e6, 4),
        "phase_margin_deg": round(vals["phase_margin_deg"], 2),
        "cmrr_50hz_db": round(vals["cmrr_50_db"], 2),
        "cmrr_60hz_db": round(vals["cmrr_60_db"], 2),
        "psrr_50hz_db": round(vals["psrr_50_db"], 2),
        "psrr_60hz_db": round(vals["psrr_60_db"], 2),
        "noise_0p5_150hz_uvrms": round(vals["noise_0p5_150hz_uvrms"], 3),
        "power_uw": round(vals["power_uw"], 2),
        "step_100mv_settle_1pct_us": round(vals["t_settle_1pct_us"], 3),
        "step_overshoot_pct": round(vals["overshoot_pct"], 2),
        "bypass_tg_ron_ohm": round(vals["byp_ron_ohm"], 2),
        "bypass_tg_off_iso_100hz_db": round(vals["byp_off_iso_100hz_db"], 2),
        "bypass_tg_off_iso_1khz_db": round(vals["byp_off_iso_1khz_db"], 2),
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run all 5 mandatory verification gates for sky130_afe_ota_macro."
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        required=True,
        help="Scratch directory for all build/DRC/LVS/PEX/ngspice outputs (NEVER inside repo).",
    )
    parser.add_argument("--pdk-root", type=str, default=None)
    parser.add_argument(
        "--publish",
        action="store_true",
        help="Copy verified GDS to asic/layout/gds/ and write l1_analog_manifest.json ONLY if all 5 gates PASS.",
    )
    args = parser.parse_args(argv)

    out_dir = args.out_dir.resolve()
    if LAYOUT_DIR in out_dir.parents or out_dir == LAYOUT_DIR:
        raise ValueError(f"Refusing to place scratch verification outputs inside repo: {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)

    pdk_root = find_pdk_root(args.pdk_root)
    magic_rc = pdk_root / "libs.tech" / "magic" / "sky130A.magicrc"
    home = Path.home()
    openroad = Path(os.environ.get("OPENROAD_ROOT", str(home / "Documents" / "OpenROAD")))

    magic_bin = find_tool("magic", [openroad / "tools" / "install" / "magic" / "bin" / "magic"])
    netgen_bin = find_tool("netgen", [home / ".local" / "bin" / "netgen"])
    klayout_bin = find_tool(
        "klayout", [Path("/Applications/klayout.app/Contents/MacOS/klayout")]
    )
    ngspice_bin = find_tool("ngspice", [Path("/opt/homebrew/bin/ngspice")])

    # Step 0: Build clean macro from explicit Python-to-Magic generator into out_dir
    build_dir = out_dir / "build"
    build_proc = subprocess.run(
        [sys.executable, str(BUILD_SCRIPT), "--out-dir", str(build_dir), "--pdk-root", str(pdk_root)],
        capture_output=True,
        text=True,
        timeout=180,
    )
    if build_proc.returncode != 0:
        sys.stderr.write(build_proc.stdout + "\n" + build_proc.stderr + "\n")
        return build_proc.returncode
    print(build_proc.stdout.strip())

    build_meta = json.loads((build_dir / f"{CELL_NAME}_build_meta.json").read_text(encoding="utf-8"))
    gds_path = Path(build_meta["gds_path"])
    mag_path = Path(build_meta["mag_path"])

    # Gate 1: Magic DRC (full) on GDS
    g1 = run_magic_drc_on_gds(magic_bin, magic_rc, gds_path, out_dir)
    print(f"[gate1-magic-drc] {g1['status']} (violations={g1['total_violations']})")

    # Gate 2: KLayout sky130A_mr.drc on GDS
    g2 = run_klayout_drc(klayout_bin, pdk_root, gds_path, out_dir)
    print(f"[gate2-klayout-drc] {g2['status']} (violations={g2['total_violations']})")

    # Gate 3: Netgen LVS (GDS-extracted vs golden reference schematic)
    g3 = run_netgen_lvs(magic_bin, magic_rc, netgen_bin, pdk_root, gds_path, out_dir)
    print(
        f"[gate3-netgen-lvs] {g3['status']} "
        f"(match={g3['circuits_match_uniquely']}, devices={g3['device_summary']})"
    )

    # Gate 4: Magic PEX + ERC
    g4, pex_sp = run_magic_pex_erc(magic_bin, magic_rc, mag_path, out_dir)
    print(
        f"[gate4-magic-pex-erc] {g4['status']} "
        f"(devices={g4['extracted_devices']}, C={g4['parasitic_capacitors']}, "
        f"R={g4['parasitic_resistors']}, ERC_err={g4['erc_error_count']}, "
        f"avss_iso_pwell={g4['avss_isolated_pwell']})"
    )

    # Gate 5: Pre-Layout vs Post-Layout ngspice-47
    models_wrapper = stage_ngspice_models(pdk_root, out_dir)
    sim_dir = out_dir / "gate5_ngspice"
    pre_metrics = run_ngspice_sim(ngspice_bin, models_wrapper, REF_SPICE, "pre_layout", sim_dir)
    post_metrics = run_ngspice_sim(ngspice_bin, models_wrapper, pex_sp, "post_layout_pex", sim_dir)

    sim_checks = {
        "post_aol_ge_70db": post_metrics["aol_dc_db"] >= 70.0,
        "post_pm_ge_60deg": post_metrics["phase_margin_deg"] >= 60.0,
        "post_cmrr50_ge_80db": post_metrics["cmrr_50hz_db"] >= 80.0,
        "post_psrr50_ge_70db": post_metrics["psrr_50hz_db"] >= 70.0,
        "post_noise_le_10uvrms": post_metrics["noise_0p5_150hz_uvrms"] <= 10.0,
        "post_byp_ron_le_1500ohm": post_metrics["bypass_tg_ron_ohm"] <= 1500.0,
        "post_byp_off_iso_ge_50db": post_metrics["bypass_tg_off_iso_100hz_db"] >= 50.0,
    }
    g5_pass = all(sim_checks.values())
    g5 = {
        "tool": "ngspice",
        "corner": "tt",
        "supply_v": 1.8,
        "cload_pf": 5.0,
        "pre_layout": pre_metrics,
        "post_layout_pex": post_metrics,
        "checks": sim_checks,
        "status": "PASS" if g5_pass else "FAIL",
    }
    print(
        f"[gate5-ngspice] {g5['status']} | "
        f"Pre: Aol={pre_metrics['aol_dc_db']}dB, UGBW={pre_metrics['ugbw_mhz']}MHz, "
        f"PM={pre_metrics['phase_margin_deg']}deg, Noise={pre_metrics['noise_0p5_150hz_uvrms']}uVrms | "
        f"Post-PEX: Aol={post_metrics['aol_dc_db']}dB, UGBW={post_metrics['ugbw_mhz']}MHz, "
        f"PM={post_metrics['phase_margin_deg']}deg, Noise={post_metrics['noise_0p5_150hz_uvrms']}uVrms, "
        f"TG_Ron={post_metrics['bypass_tg_ron_ohm']}Ohm"
    )

    all_pass = all(g["status"] == "PASS" for g in (g1, g2, g3, g4, g5))

    manifest = {
        "schema_version": "1.0",
        "cell_name": CELL_NAME,
        "provenance": "100% hand-crafted explicit coordinate SKY130A analog macro (zero auto-layout, real BSIM4/MiM/poly-R silicon geometry)",
        "simulation_disclaimer": (
            "Pre-silicon layout verification and SPICE simulation ONLY (not physical silicon measurement). "
            "NEVER connect uncertified circuits or electrodes to a human subject."
        ),
        "gds_repo_path": f"asic/layout/gds/{CELL_NAME}.gds",
        "ref_spice_repo_path": f"asic/layout/l1_analog/{CELL_NAME}_ref.sp",
        "build_script_repo_path": "asic/layout/l1_analog/build_afe_ota_macro.py",
        "verify_script_repo_path": "asic/layout/l1_analog/verify_l1_analog.py",
        "bbox_um": build_meta["actual_bbox_um"],
        "width_um": build_meta["width_um"],
        "height_um": build_meta["height_um"],
        "area_um2": round(build_meta["width_um"] * build_meta["height_um"], 2),
        "pins": build_meta["pins"],
        "architecture": build_meta["architecture"],
        "verification": {
            "all_gates_pass": all_pass,
            "gate1_magic_drc": {
                "style": g1["style"],
                "total_violations": g1["total_violations"],
                "status": g1["status"],
            },
            "gate2_klayout_drc": {
                "deck": g2["deck"],
                "total_violations": g2["total_violations"],
                "status": g2["status"],
            },
            "gate3_netgen_lvs": {
                "setup": g3["setup"],
                "circuits_match_uniquely": g3["circuits_match_uniquely"],
                "property_errors": g3["property_errors"],
                "pin_mismatch": g3["pin_mismatch"],
                "device_summary": g3["device_summary"],
                "status": g3["status"],
            },
            "gate4_magic_pex_erc": {
                "cthresh_ff": g4["cthresh_ff"],
                "rthresh_ohm": g4["rthresh_ohm"],
                "extracted_devices": g4["extracted_devices"],
                "parasitic_capacitors": g4["parasitic_capacitors"],
                "parasitic_resistors": g4["parasitic_resistors"],
                "avss_isolated_pwell": g4["avss_isolated_pwell"],
                "avdd_avss_short": g4["avdd_avss_short"],
                "erc_error_count": g4["erc_error_count"],
                "status": g4["status"],
            },
            "gate5_ngspice_pre_vs_post": g5,
        },
    }

    (out_dir / "l1_analog_verify_report.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )

    if args.publish:
        if not all_pass:
            sys.stderr.write("ERROR: Refusing to publish GDS/manifest because one or more gates FAILED.\n")
            return 2
        gds_dest_dir = LAYOUT_DIR / "gds"
        gds_dest_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(gds_path, gds_dest_dir / f"{CELL_NAME}.gds")
        manifest_dest = SCRIPT_DIR / "l1_analog_manifest.json"
        manifest_dest.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        print(f"[publish] Published verified GDS -> {gds_dest_dir / f'{CELL_NAME}.gds'}")
        print(f"[publish] Published manifest     -> {manifest_dest}")

    return 0 if all_pass else 2


if __name__ == "__main__":
    raise SystemExit(main())
