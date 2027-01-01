#!/usr/bin/env python3
"""
build_analog_subsystem_top.py — Explicit-Coordinate SKY130A Analog Subsystem
Top-Level Assembler (`sky130_analog_subsystem_top.gds`, ZERO Auto-Layout).

Integrates all 4 verified 100% transistor-level SKY130A analog macros inside
Caravan's Northern Analog Island footprint (1960 x 610 um <= 2200 x 620 um):
  1. `sky130_biopotential_afe_macro` (738.20 x 569.26 um) @ (24.00, 20.00)
  2. `sky130_analog_support_macro`   (537.20 x 418.94 um) @ (796.00, 20.00)
  3. `bandgap` (`sky130_cw_bandgap`, 210.24 x 74.125 um)  @ (960.00, 488.00)
  4. `sar_10b` (`sky130_cw_sar_10b`, 527.82 x 162.83 um)  @ (1408.00, 220.00)

Surrounded by a continuous outer Double Guard Ring (`vdda1` N-well/N+ ring +
inner `vssa1` P+ tap ring; AFE and Support macros additionally contain full
internal Deep N-Well isolation pockets), with 100% explicit corridor routing
(zero metal crossing over any sub-macro), exact North (`io_analog[0..10]`) and
South (`analog_ctrl_if`) pins matching `asic/rtl/user_analog_project_wrapper.v`,
and matching top-level golden LVS schematic `sky130_analog_subsystem_top_ref.sp`.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Tuple

import pya

THIS_DIR = Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parents[2]
sys.path.insert(0, str(THIS_DIR))

from analog_layout_lib import ExplicitMagicBuilder, find_pdk_root, find_tool, q

# Exact sub-macro placements inside 1960.00 x 610.00 um Caravan Analog Island
W_TOP = 1960.00
H_TOP = 610.00
AFE_OX, AFE_OY = 24.00, 20.00
SUP_OX, SUP_OY = 796.00, 20.00
BGR_OX, BGR_OY = 960.00, 488.00
SAR_OX, SAR_OY = 1408.00, 220.00


def _read_gds_pins(gds_path: Path, cell_name: str, ox: float, oy: float) -> Dict[str, Tuple[float, float, int]]:
    """Extract exact pin `(x_abs, y_abs, gds_layer)` from a sub-macro GDS."""
    ly = pya.Layout()
    ly.read(str(gds_path))
    cell = ly.cell(cell_name)
    out: Dict[str, Tuple[float, float, int]] = {}
    for li in ly.layer_indices():
        info = ly.get_info(li)
        if info.layer not in (68, 69, 70, 71, 72):
            continue
        for sh in cell.shapes(li).each():
            if sh.is_text():
                name = sh.text.string
                px = round(ox + sh.text.x / 1000.0, 3)
                py = round(oy + sh.text.y / 1000.0, 3)
                # Prefer highest routing layer if duplicated
                if name not in out or info.layer > out[name][2]:
                    out[name] = (px, py, info.layer)
    return out


def _snap_grid(v: float) -> float:
    return round(v, 2)


def emit_top_ref_spice(out_path: Path) -> None:
    """Emit golden top-level LVS reference SPICE for `sky130_analog_subsystem_top`."""
    afe_ref = (THIS_DIR / "sky130_biopotential_afe_macro_ref.sp").resolve()
    sup_ref = (THIS_DIR / "sky130_analog_support_macro_ref.sp").resolve()
    bgr_ref = (REPO_ROOT / "asic/third_party/sky130_cw_bandgap/netlist/schematic/bandgap.sch.spice").resolve()
    sar_ref = (REPO_ROOT / "asic/third_party/sky130_cw_sar_10b/netlist/layout/sar_10b.lay.spice").resolve()

    # Use repo-relative paths inside the .sp file (zero hardcoded home paths)
    rel_afe = os.path.relpath(afe_ref, out_path.parent)
    rel_sup = os.path.relpath(sup_ref, out_path.parent)
    rel_bgr = os.path.relpath(bgr_ref, out_path.parent)
    rel_sar = os.path.relpath(sar_ref, out_path.parent)

    ports = [
        "vdda1", "vssa1",
        "afe_in_p", "afe_in_n", "vbg_ref_out", "afe_rld_out", "afe_vcm_buf",
        "afe_cal_in", "afe_pga_out_mon", "afe_lpf_out_mon", "afe_ibias_ext",
        "afe_bypass_p", "ldo_vout_mon",
        "afe_en", "pga_gain_sel", "rld_en", "afe_bypass", "afe_bypass_n",
        "cal_mux_sel[0]", "cal_mux_sel[1]",
        "ldo_en", "bias_en",
        "bias_trim[0]", "bias_trim[1]", "bias_trim[2]", "bias_trim[3]",
        "bgr_trim[0]", "bgr_trim[1]", "bgr_trim[2]", "bgr_trim[3]",
        "ldo_trim[0]", "ldo_trim[1]", "ldo_trim[2]", "ldo_trim[3]",
        "adc_en", "adc_start", "adc_clk",
        "adc_eoc",
        "adc_data[0]", "adc_data[1]", "adc_data[2]", "adc_data[3]",
        "adc_data[4]", "adc_data[5]", "adc_data[6]", "adc_data[7]",
        "adc_data[8]", "adc_data[9]", "adc_data[10]", "adc_data[11]",
        "clip_flag", "lead_off_flag", "por_ok", "bgr_ok",
    ]
    sp = f"""* ==============================================================================
* File: asic/layout/l1_analog/sky130_analog_subsystem_top_ref.sp
* Golden Top-Level LVS Reference for `sky130_analog_subsystem_top`
*   Matches exact 54-pin contract of `asic/rtl/user_analog_project_wrapper.v`.
*   100% Transistor-Level SKY130A Integration (ZERO behavioral blocks):
*     - u_afe: sky130_biopotential_afe_macro (Harrison-Charles LNA + PGA + LPF + RLD/VCM + Clip/LeadOff)
*     - u_sup: sky130_analog_support_macro   (BiasGen + Analog LDO + POR + BGR_OK + SAR latch + 4-to-16 trim dec)
*     - u_bgr: bandgap                       (sky130_cw_bandgap 1.205V, 50.7 ppm/C)
*     - u_sar: sar_10b                       (sky130_cw_sar_10b 1.8V 10-bit SAR ADC, MSB-aligned to adc_data[11:2])
* ==============================================================================

.include "{rel_afe}"
.include "{rel_sup}"
.include "{rel_bgr}"
.include "{rel_sar}"

.subckt sky130_analog_subsystem_top {" ".join(ports)}

* 1. Biopotential AFE Macro
Xu_afe vdda1 vssa1 afe_in_p afe_in_n afe_cal_in afe_rld_out afe_vcm_buf afe_lpf_out_mon
+ afe_pga_out_mon afe_ibias_ext afe_en pga_gain_sel rld_en afe_bypass afe_bypass_n
+ cal_mux_sel[0] cal_mux_sel[1] clip_flag lead_off_flag sky130_biopotential_afe_macro

* 2. Analog Support Macro (BiasGen + LDO + POR + BGR_OK + Async ADC_START Latch + 4-to-16 BGR Trim Decoder)
Xu_sup vdda1 vssa1 vbg_ref_out bias_en bias_trim[0] bias_trim[1] bias_trim[2] bias_trim[3]
+ bgr_trim[0] bgr_trim[1] bgr_trim[2] bgr_trim[3] ldo_en ldo_trim[0] ldo_trim[1] ldo_trim[2] ldo_trim[3]
+ adc_en adc_start adc_eoc afe_ibias_ext ibias_bgr ldo_vout_mon por_ok bgr_ok sar_en_int sar_rstn_int
+ bgr_oh0 bgr_oh1 bgr_oh2 bgr_oh3 bgr_oh4 bgr_oh5 bgr_oh6 bgr_oh7
+ bgr_oh8 bgr_oh9 bgr_oh10 bgr_oh11 bgr_oh12 bgr_oh13 bgr_oh14 bgr_oh15 sky130_analog_support_macro

* 3. SKY130A Bandgap Reference (`sky130_cw_bandgap`)
Xu_bgr vdda1 vbg_ref_out vssa1 ibias_bgr
+ bgr_oh15 bgr_oh14 bgr_oh13 bgr_oh12 bgr_oh11 bgr_oh10 bgr_oh9 bgr_oh8
+ bgr_oh7 bgr_oh6 bgr_oh5 bgr_oh4 bgr_oh3 bgr_oh2 bgr_oh1 bgr_oh0 bandgap

* 4. SKY130A 1.8V 10-bit SAR ADC (`sky130_cw_sar_10b`, MSB-aligned to adc_data[11:2])
Xu_sar afe_lpf_out_mon afe_vcm_buf adc_data[10] adc_data[11] adc_data[9] adc_data[8]
+ adc_data[7] adc_data[6] sar_rstn_int adc_data[5] adc_data[4] adc_data[3] adc_data[2]
+ adc_eoc vssa1 sar_en_int adc_clk vdda1 vssa1 vdda1 vssa1 sar_10b

* 5. Clean poly tie-lo for LSBs adc_data[1:0] & isolated analog bypass probe tap (~200 Ohm xhr_1p41)
Xtie_d0  adc_data[0] vssa1 vssa1 sky130_fd_pr__res_high_po_1p41 l=1.0
Xtie_d1  adc_data[1] vssa1 vssa1 sky130_fd_pr__res_high_po_1p41 l=1.0
Xtap_byp afe_bypass_p afe_lpf_out_mon vssa1 sky130_fd_pr__res_high_po_1p41 l=1.0

.ends sky130_analog_subsystem_top
"""
    out_path.write_text(sp, encoding="utf-8")
    print(f"[REF OK] Wrote {out_path}")


def build_subsystem_top(out_dir: Path, gds_dir: Path) -> Dict[str, object]:
    out_dir.mkdir(parents=True, exist_ok=True)
    for stale in out_dir.glob("*.mag"):
        stale.unlink()

    afe_gds = gds_dir / "sky130_biopotential_afe_macro.gds"
    sup_gds = gds_dir / "sky130_analog_support_macro.gds"
    bgr_gds = REPO_ROOT / "asic/third_party/sky130_cw_bandgap/gds/bandgap.gds"
    sar_gds = REPO_ROOT / "asic/third_party/sky130_cw_sar_10b/gds/sar_10b.gds"

    afe_pins = _read_gds_pins(afe_gds, "sky130_biopotential_afe_macro", AFE_OX, AFE_OY)
    sup_pins = _read_gds_pins(sup_gds, "sky130_analog_support_macro", SUP_OX, SUP_OY)
    bgr_pins = _read_gds_pins(bgr_gds, "bandgap", BGR_OX, BGR_OY)
    sar_pins = _read_gds_pins(sar_gds, "sar_10b", SAR_OX, SAR_OY)

    b = ExplicitMagicBuilder("sky130_analog_subsystem_top_route", [])

    # --------------------------------------------------------------------------
    # 1. Outer Continuous Double Guard Ring (vdda1 N-well/N+ outer + vssa1 P+ inner)
    # --------------------------------------------------------------------------
    b.comment("Outer Continuous Double Guard Ring (vdda1 outer N-well/N+ + vssa1 inner P+)")
    # Outer N-well frame (perimeter width = 2.80 um)
    b.rect("nwell", 1.0, 1.0, W_TOP - 1.0, 3.8)
    b.rect("nwell", 1.0, H_TOP - 3.8, W_TOP - 1.0, H_TOP - 1.0)
    b.rect("nwell", 1.0, 1.0, 3.8, H_TOP - 1.0)
    b.rect("nwell", W_TOP - 3.8, 1.0, W_TOP - 1.0, H_TOP - 1.0)
    # Continuous outer vdda1 N+ tap ring
    b.draw_tap_bar_h("nsd", 2.0, W_TOP - 2.0, 2.4, height=0.80, pitch=2.4)
    b.draw_tap_bar_h("nsd", 2.0, W_TOP - 2.0, H_TOP - 2.4, height=0.80, pitch=2.4)
    b.draw_tap_bar_v("nsd", 2.4, 2.0, H_TOP - 2.0, width=0.80, pitch=2.4)
    b.draw_tap_bar_v("nsd", W_TOP - 2.4, 2.0, H_TOP - 2.0, width=0.80, pitch=2.4)
    # Continuous inner vssa1 P+ tap guard ring
    b.draw_tap_bar_h("psd", 6.0, W_TOP - 6.0, 6.4, height=0.80, pitch=2.4)
    b.draw_tap_bar_h("psd", 6.0, W_TOP - 6.0, H_TOP - 6.4, height=0.80, pitch=2.4)
    b.draw_tap_bar_v("psd", 6.4, 6.0, H_TOP - 6.0, width=0.80, pitch=2.4)
    b.draw_tap_bar_v("psd", W_TOP - 6.4, 6.0, H_TOP - 6.0, width=0.80, pitch=2.4)

    # Outer vdda1 ring on m2 (all 4 sides) + West/East m3/m4 trunks (NO via_m2_m3 along South/North port crossing edges!)
    for ry in (2.4, H_TOP - 2.4):
        b.wire_h("m2", 2.0, W_TOP - 2.0, ry, w=1.40)
        cx = 4.0
        while cx <= W_TOP - 4.0:
            b.via_m1_m2(cx, ry)
            cx = q(cx + 20.0)
        b.via_m2_m3(2.4, ry)
        b.via_m2_m3(W_TOP - 2.4, ry)
    for rx in (2.4, W_TOP - 2.4):
        b.wire_v("m2", rx, 2.0, H_TOP - 2.0, w=1.40)
        b.wire_v("m3", rx, 2.0, H_TOP - 2.0, w=1.40)
        cy = 4.0
        while cy <= H_TOP - 4.0:
            b.via_m1_m2(rx, cy)
            b.via_m2_m3(rx, cy)
            cy = q(cy + 20.0)

    # Inner vssa1 ring on m2 (all 4 sides) + West/East m3 trunks
    for ry in (6.4, H_TOP - 6.4):
        b.wire_h("m2", 6.0, W_TOP - 6.0, ry, w=1.40)
        cx = 8.0
        while cx <= W_TOP - 8.0:
            b.via_m1_m2(cx, ry)
            cx = q(cx + 20.0)
        b.via_m2_m3(6.4, ry)
        b.via_m2_m3(W_TOP - 6.4, ry)
    for rx in (6.4, W_TOP - 6.4):
        b.wire_v("m2", rx, 6.0, H_TOP - 6.0, w=1.40)
        b.wire_v("m3", rx, 6.0, H_TOP - 6.0, w=1.40)
        cy = 8.0
        while cy <= H_TOP - 8.0:
            b.via_m1_m2(rx, cy)
            b.via_m2_m3(rx, cy)
            cy = q(cy + 20.0)

    # Wide horizontal m4 power highways in South corridor (y=11.0 vdda1, y=14.6 vssa1) & North corridor (y=595.4 vssa1, y=599.0 vdda1)
    Y_VDD_S, Y_VSS_S = 11.00, 14.60
    Y_VSS_N, Y_VDD_N = 595.40, 599.00
    for ry, wx, ex in ((Y_VDD_S, 2.4, W_TOP - 2.4), (Y_VDD_N, 2.4, W_TOP - 2.4)):
        b.wire_h("m4", wx, ex, ry, w=2.20)
        b.via_m3_m4(wx, ry, cols=1, rows=2)
        b.via_m3_m4(ex, ry, cols=1, rows=2)
    for ry, wx, ex in ((Y_VSS_S, 6.4, W_TOP - 6.4), (Y_VSS_N, 6.4, W_TOP - 6.4)):
        b.wire_h("m4", wx, ex, ry, w=2.20)
        b.via_m3_m4(wx, ry, cols=2, rows=2)
        b.via_m3_m4(ex, ry, cols=2, rows=2)

    # Top-level Power Ports (`vdda1`, `vssa1`) on South edge (m4, wide low-IR pads!)
    # vdda1: m4 straight north from y=0 to Y_VDD_S (stops south of Y_VSS_S -> zero crossing)
    b.add_port("vdda1", "m4", 1.20, 0.00, 4.40, 4.00, "inout", "power")
    b.wire_v("m4", 2.40, 2.00, Y_VDD_S, w=2.20)
    b.via_m3_m4(2.40, 2.40)
    # vssa1: m4 pad at y=0..4 -> via3 -> m3 straight north UNDER Y_VDD_S -> connects to Y_VSS_S via existing (6.4, Y_VSS_S) array!
    b.add_port("vssa1", "m4", 5.20, 0.00, 8.40, 4.00, "inout", "ground")
    b.via_m3_m4(6.40, 3.00, cols=2, rows=1)
    b.wire_v("m3", 6.40, 2.40, Y_VSS_S + 0.80, w=1.40)

    # --------------------------------------------------------------------------
    # 2. Power Connections to All 4 Sub-Macros (100% ZERO m4 rail crossings!)
    # --------------------------------------------------------------------------
    # u_afe & u_sup AVSS (m4 @ y=20) -> straight south on m4 to Y_VSS_S (strictly north of Y_VDD_S!)
    # u_afe & u_sup AVDD (m4 @ y=20) -> short m4 to y=18.2 -> via3 -> m3 UNDER Y_VSS_S -> via3 into Y_VDD_S!
    for pins_dict in (afe_pins, sup_pins):
        px_vss, py_vss, _ = pins_dict["AVSS"]
        px_vss = q(px_vss)
        b.wire_v("m4", px_vss, Y_VSS_S, q(py_vss + 1.50), w=2.00)

        px_vdd, py_vdd, _ = pins_dict["AVDD"]
        px_vdd = q(px_vdd)
        b.wire_v("m4", px_vdd, 17.80, q(py_vdd + 1.50), w=2.00)
        b.via_m3_m4(px_vdd, 18.20, cols=2, rows=1)
        b.wire_v("m3", px_vdd, Y_VDD_S - 0.60, 18.60, w=1.60)
        b.via_m3_m4(px_vdd, Y_VDD_S, cols=2, rows=1)

    # u_bgr vdd/vss on m4 at East edge (x=1169.0, y=559.3 / 490.2):
    # Route east on m4 to x=1190/1196 -> via3 -> vertical m3 (passes cleanly UNDER all horizontal m4 tracks!) -> North rails!
    bx_vdd, by_vdd, _ = bgr_pins["vdd"]
    bx_vss, by_vss, _ = bgr_pins["vss"]
    b.wire_h("m4", q(bx_vdd - 0.50), 1190.6, q(by_vdd), w=1.40)
    b.via_m3_m4(1190.0, q(by_vdd), cols=2, rows=1)
    b.wire_v("m3", 1190.0, q(by_vdd - 0.50), Y_VDD_N + 0.60, w=1.40)
    b.via_m3_m4(1190.0, Y_VDD_N, cols=2, rows=1)

    b.wire_h("m4", q(bx_vss - 0.50), 1196.6, q(by_vss), w=1.40)
    b.via_m3_m4(1196.0, q(by_vss), cols=2, rows=1)
    b.wire_v("m3", 1196.0, q(by_vss - 0.50), Y_VSS_N + 0.60, w=1.40)
    b.via_m3_m4(1196.0, Y_VSS_N, cols=2, rows=1)

    # u_sar avdd/avss/dvdd/dvss on m5 (100% ZERO m5 crossings + explicit +-1.05 um corner overlaps -> 0 m5.1!):
    #   West pads: dvss outer (y=223.04, 379.80), dvdd inner (y=244.88, 357.96)
    #   East pads: avss outer (y=223.04, 379.47), avdd inner (y=244.88, 357.63)
    #   Keep INNER (dvdd/avdd) m5 strictly inside [234..368] on closer column -> via4 -> m4 passes UNDER outer m5!
    b.comment("SAR ADC Power Connections (dvdd/avdd -> vdda1, dvss/avss -> vssa1, zero m5 crossings)")
    # dvdd (west INNER, y=244.88 & y=357.96) -> west on m5 to x=1400.0 -> down on m5 to y=234.0 -> via4 -> m4 under dvss to y=18.2 -> m3 under Y_VSS_S -> Y_VDD_S!
    b.wire_h("m5", 1398.95, 1410.0, 244.88, w=2.10)
    b.wire_h("m5", 1398.95, 1410.0, 357.96, w=2.10)
    b.wire_v("m5", 1400.0, 232.95, 359.01, w=2.10)
    b.via_m4_m5(1400.0, 234.0)
    b.wire_v("m4", 1400.0, 17.80, 234.0, w=1.60)
    b.via_m3_m4(1400.0, 18.20, cols=2, rows=1)
    b.wire_v("m3", 1400.0, Y_VDD_S - 0.60, 18.60, w=1.60)
    b.via_m3_m4(1400.0, Y_VDD_S, cols=2, rows=1)

    # dvss (west OUTER, y=223.04 & y=379.80) -> west on m5 to x=1394.0 -> down on m5 to y=198.0 -> via4 -> m4 straight to Y_VSS_S!
    b.wire_h("m5", 1392.95, 1410.0, 223.04, w=2.10)
    b.wire_h("m5", 1392.95, 1410.0, 379.80, w=2.10)
    b.wire_v("m5", 1394.0, 196.95, 380.85, w=2.10)
    b.via_m4_m5(1394.0, 198.0)
    b.wire_v("m4", 1394.0, Y_VSS_S, 198.0, w=1.60)

    # avdd (east INNER, y=244.88 & y=357.63) -> east on m5 to x=1942.0 -> up on m5 to y=368.0 -> via4 -> m4 under avss to y=591.8 -> m3 under Y_VSS_N -> Y_VDD_N!
    b.wire_h("m5", 1934.0, 1943.05, 244.88, w=2.10)
    b.wire_h("m5", 1934.0, 1943.05, 357.63, w=2.10)
    b.wire_v("m5", 1942.0, 243.83, 369.05, w=2.10)
    b.via_m4_m5(1942.0, 368.0)
    b.wire_v("m4", 1942.0, 368.0, 592.20, w=1.60)
    b.via_m3_m4(1942.0, 591.80, cols=2, rows=1)
    b.wire_v("m3", 1942.0, 591.40, Y_VDD_N + 0.60, w=1.60)
    b.via_m3_m4(1942.0, Y_VDD_N, cols=2, rows=1)

    # avss (east OUTER, y=223.04 & y=379.47) -> east on m5 to x=1948.0 -> up on m5 to y=418.0 -> via4 -> m4 straight to Y_VSS_N!
    b.wire_h("m5", 1934.0, 1949.05, 223.04, w=2.10)
    b.wire_h("m5", 1934.0, 1949.05, 379.47, w=2.10)
    b.wire_v("m5", 1948.0, 221.99, 419.05, w=2.10)
    b.via_m4_m5(1948.0, 418.0)
    b.wire_v("m4", 1948.0, 418.0, Y_VSS_N, w=1.60)

    # --------------------------------------------------------------------------
    # 3. Direct South-Edge Pass-Through Ports for u_afe & u_sup (100% straight m3!)
    # --------------------------------------------------------------------------
    b.comment("South-Edge Digital Control & Flag Ports (u_afe & u_sup straight m3 drops)")
    afe_south_map = [
        ("AFE_EN", "afe_en", "input"),
        ("PGA_GAIN_SEL", "pga_gain_sel", "input"),
        ("RLD_EN", "rld_en", "input"),
        ("AFE_BYPASS", "afe_bypass", "input"),
        ("AFE_BYPASS_N", "afe_bypass_n", "input"),
        ("CAL_MUX_SEL0", "cal_mux_sel[0]", "input"),
        ("CAL_MUX_SEL1", "cal_mux_sel[1]", "input"),
        ("CLIP_FLAG", "clip_flag", "output"),
        ("LEAD_OFF_FLAG", "lead_off_flag", "output"),
    ]
    for sub_p, top_p, pdir in afe_south_map:
        px, py, _ = afe_pins[sub_p]
        px = q(px)
        b.add_port(top_p, "m3", px - 0.40, 0.00, px + 0.40, 1.40, pdir, "signal")
        b.wire_v("m3", px, 0.60, q(py + 0.60), w=0.80)

    sup_south_map = [
        ("BIAS_EN", "bias_en", "input"),
        ("BIAS_TRIM0", "bias_trim[0]", "input"),
        ("BIAS_TRIM1", "bias_trim[1]", "input"),
        ("BIAS_TRIM2", "bias_trim[2]", "input"),
        ("BIAS_TRIM3", "bias_trim[3]", "input"),
        ("BGR_TRIM0", "bgr_trim[0]", "input"),
        ("BGR_TRIM1", "bgr_trim[1]", "input"),
        ("BGR_TRIM2", "bgr_trim[2]", "input"),
        ("BGR_TRIM3", "bgr_trim[3]", "input"),
        ("LDO_EN", "ldo_en", "input"),
        ("LDO_TRIM0", "ldo_trim[0]", "input"),
        ("LDO_TRIM1", "ldo_trim[1]", "input"),
        ("LDO_TRIM2", "ldo_trim[2]", "input"),
        ("LDO_TRIM3", "ldo_trim[3]", "input"),
        ("ADC_EN", "adc_en", "input"),
        ("ADC_START", "adc_start", "input"),
        ("POR_OK", "por_ok", "output"),
        ("BGR_OK", "bgr_ok", "output"),
    ]
    for sub_p, top_p, pdir in sup_south_map:
        px, py, _ = sup_pins[sub_p]
        px = q(px)
        b.add_port(top_p, "m3", px - 0.40, 0.00, px + 0.40, 1.40, pdir, "signal")
        b.wire_v("m3", px, 0.60, q(py + 0.60), w=0.80)

    # --------------------------------------------------------------------------
    # 4. Direct North-Edge Analog Ports for u_afe (`io_analog[0..10]`)
    # --------------------------------------------------------------------------
    b.comment("North-Edge Analog Ports (u_afe straight m3 rises to y=H_TOP)")
    afe_north_direct = [
        ("VINP_PAD", "afe_in_p", "input"),
        ("VINN_PAD", "afe_in_n", "input"),
        ("VCAL_IN", "afe_cal_in", "input"),
        ("RLD_OUT", "afe_rld_out", "output"),
        ("VCM_OUT", "afe_vcm_buf", "output"),
        ("AFE_OUT", "afe_lpf_out_mon", "output"),
        ("PGA_OUT_MON", "afe_pga_out_mon", "output"),
        ("IBIAS", "afe_ibias_ext", "inout"),
    ]
    for sub_p, top_p, pdir in afe_north_direct:
        px, py, _ = afe_pins[sub_p]
        px = q(px)
        b.add_port(top_p, "m3", px - 0.40, H_TOP - 1.40, px + 0.40, H_TOP, pdir, "signal")
        b.wire_v("m3", px, q(py - 0.60), H_TOP - 0.60, w=0.80)

    # --------------------------------------------------------------------------
    # 5. Inter-Macro Explicit Corridor Routing (100% outside all 4 sub-macros!)
    # --------------------------------------------------------------------------
    b.comment("5A. u_sup <-> u_bgr: 16x BGR_TRIM_OH[0..15], VBG_IN/vbg_ref_out, IBIAS_BGR")

    # (a) 16x BGR_TRIM_OH[0..15] -> u_bgr.trim[0..15]
    # u_sup North pins are on m3 at y=438.94; u_bgr.trim[0..15] are on m3 at y=562.0 (0.80 um pitch!).
    # Route cleanly: u_sup pin (m3) -> y_trk in [444..476] (pitch 1.80) -> m4 east to x_col in [1210..1240] (pitch 1.80)
    # -> m3 north to y_top in [566..592] (pitch 1.60) -> m4 west to u_bgr.trim[i].x -> m3 south to u_bgr.trim[i] (w=0.34)!
    for i in range(16):
        sx, sy, _ = sup_pins[f"BGR_TRIM_OH{i}"]
        bx, by, _ = bgr_pins[f"trim[{i}]"]
        sx, sy = q(sx), q(sy)
        # Keep exact 0.005 um alignment on bgr trim[i] x? Snap to 0.01 (diff <= 0.005, well inside 0.30 um width!)
        bx_q = q(bx)
        y_bot_m4 = q(443.00 + i * 1.80)        # 443.0 .. 470.0 (strictly inside [440, 487] corridor!)
        x_east_m3 = q(1210.00 + i * 1.80)      # 1210.0 .. 1237.0 (strictly east of u_bgr x1=1170!)
        y_top_m4 = q(565.00 + i * 1.60)        # 565.0 .. 589.0 (strictly inside [563, 593] above u_bgr!)

        # u_sup pin -> y_bot_m4
        b.wire_v("m3", sx, q(sy - 0.50), q(y_bot_m4 + 0.40), w=0.80)
        b.via_m3_m4(sx, y_bot_m4)
        # m4 horizontal to x_east_m3
        b.wire_h("m4", min(sx, x_east_m3), max(sx, x_east_m3), y_bot_m4, w=0.60)
        b.via_m3_m4(x_east_m3, y_bot_m4)
        # m3 vertical up to y_top_m4
        b.wire_v("m3", x_east_m3, q(y_bot_m4 - 0.40), q(y_top_m4 + 0.40), w=0.80)
        b.via_m3_m4(x_east_m3, y_top_m4)
        # m4 horizontal west to bx_q -> compact 0.40x0.40 via3 (0.43 um gap >= 0.30 m3.2 at 0.80 pitch!)
        b.wire_h("m4", min(bx_q, x_east_m3), max(bx_q, x_east_m3), y_top_m4, w=0.60)
        b.via_m3_m4_compact(bx_q, y_top_m4)
        # Narrow 0.34 um m3 finger straight south into u_bgr.trim[i] (gap at 0.80 pitch = 0.46 >= 0.30 m3.2!)
        b.wire_v("m3", bx_q, q(by - 0.35), q(y_top_m4 + 0.15), w=0.34)

    # (b) u_bgr.bias (m4 @ (960.11, 510.835)) <-> u_sup.IBIAS_BGR (m3 @ North edge of u_sup)
    sx_ib, sy_ib, _ = sup_pins["IBIAS_BGR"]
    bx_ib, by_ib, _ = bgr_pins["bias"]
    sx_ib, sy_ib, bx_ib, by_ib = q(sx_ib), q(sy_ib), q(bx_ib), q(by_ib)
    y_ib_m4 = 474.00
    x_ib_m3 = 948.00  # West of u_bgr (960.0)
    b.wire_v("m3", sx_ib, q(sy_ib - 0.50), q(y_ib_m4 + 0.40), w=0.80)
    b.via_m3_m4(sx_ib, y_ib_m4)
    b.wire_h("m4", min(sx_ib, x_ib_m3), max(sx_ib, x_ib_m3), y_ib_m4, w=0.80)
    b.via_m3_m4(x_ib_m3, y_ib_m4)
    b.wire_v("m3", x_ib_m3, q(y_ib_m4 - 0.40), q(by_ib + 0.40), w=0.80)
    b.via_m3_m4(x_ib_m3, by_ib)
    b.wire_h("m4", x_ib_m3, q(bx_ib + 0.60), by_ib, w=0.80)

    # (c) u_bgr.vbg (m2 @ (1149.99, 562.025)) <-> u_sup.VBG_IN (m3) & North port `vbg_ref_out`!
    sx_bg, sy_bg, _ = sup_pins["VBG_IN"]
    bx_bg, by_bg, _ = bgr_pins["vbg"]
    sx_bg, sy_bg, bx_bg, by_bg = q(sx_bg), q(sy_bg), q(bx_bg), q(by_bg)
    # Grab u_bgr.vbg on m2 at (1149.99, 562.025) -> short m2 north to y=563.4 -> via_m2_m3 -> straight north to North port `vbg_ref_out`!
    b.wire_v("m2", bx_bg, q(by_bg - 0.30), 563.80, w=0.64)
    b.via_m2_m3(bx_bg, 563.40)
    b.add_port("vbg_ref_out", "m3", bx_bg - 0.40, H_TOP - 1.40, bx_bg + 0.40, H_TOP, "output", "signal")
    b.wire_v("m3", bx_bg, 563.00, H_TOP - 0.60, w=0.80)
    # Branch vbg_ref_out at y=591.40 (above trim[15] y=589.0!) -> east to x=1244.0 -> south on m3 to y=476.40 -> west on m4 to u_sup.VBG_IN!
    b.via_m3_m4(bx_bg, 591.40)
    b.wire_h("m4", bx_bg, 1244.0, 591.40, w=0.80)
    b.via_m3_m4(1244.0, 591.40)
    b.wire_v("m3", 1244.0, 476.00, 591.80, w=0.80)
    b.via_m3_m4(1244.0, 476.40)
    b.wire_h("m4", min(sx_bg, 1244.0), max(sx_bg, 1244.0), 476.40, w=0.80)
    b.via_m3_m4(sx_bg, 476.40)
    b.wire_v("m3", sx_bg, q(sy_bg - 0.50), 476.80, w=0.80)

    # (d) u_sup.LDO_VOUT (m3 @ North edge of u_sup) -> North port `ldo_vout_mon`!
    sx_ldo, sy_ldo, _ = sup_pins["LDO_VOUT"]
    sx_ldo, sy_ldo = q(sx_ldo), q(sy_ldo)
    x_ldo_m3 = 1250.00  # Clean vertical m3 column east of BGR & trim trunks!
    y_ldo_m4 = 478.80
    b.wire_v("m3", sx_ldo, q(sy_ldo - 0.50), q(y_ldo_m4 + 0.40), w=0.80)
    b.via_m3_m4(sx_ldo, y_ldo_m4)
    b.wire_h("m4", min(sx_ldo, x_ldo_m3), max(sx_ldo, x_ldo_m3), y_ldo_m4, w=1.20)
    b.via_m3_m4(x_ldo_m3, y_ldo_m4)
    b.wire_v("m3", x_ldo_m3, q(y_ldo_m4 - 0.40), H_TOP - 0.60, w=1.20)
    b.add_port("ldo_vout_mon", "m3", x_ldo_m3 - 0.60, H_TOP - 1.40, x_ldo_m3 + 0.60, H_TOP, "output", "signal")

    # (e) u_sup.IBIAS_AFE (m3 @ North edge of u_sup) <-> u_afe.IBIAS (already brought to North edge!)
    sx_ia, sy_ia, _ = sup_pins["IBIAS_AFE"]
    ax_ia, ay_ia, _ = afe_pins["IBIAS"]
    sx_ia, sy_ia, ax_ia, ay_ia = q(sx_ia), q(sy_ia), q(ax_ia), q(ay_ia)
    y_ia_bot = 481.20
    x_ia_mid = 780.00  # Clean corridor between u_afe (762.2) and u_sup (796.0)!
    y_ia_top = 591.40  # West of bx_bg (1150) so zero collision with vbg_ref_out at 591.40!
    b.wire_v("m3", sx_ia, q(sy_ia - 0.50), q(y_ia_bot + 0.40), w=0.80)
    b.via_m3_m4(sx_ia, y_ia_bot)
    b.wire_h("m4", x_ia_mid, sx_ia, y_ia_bot, w=0.80)
    b.via_m3_m4(x_ia_mid, y_ia_bot)
    b.wire_v("m3", x_ia_mid, q(y_ia_bot - 0.40), q(y_ia_top + 0.40), w=0.80)
    b.via_m3_m4(x_ia_mid, y_ia_top)
    b.wire_h("m4", ax_ia, x_ia_mid, y_ia_top, w=0.80)
    b.via_m3_m4(ax_ia, y_ia_top)

    # --------------------------------------------------------------------------
    # 6. u_afe -> u_sar Analog Signal Routing (`AFE_OUT -> sar.vinp`, `VCM_OUT -> sar.vinn`, `afe_bypass_p`)
    # --------------------------------------------------------------------------
    b.comment("6. Analog Signal Path: AFE_OUT -> sar.vinp & afe_bypass_p, VCM_OUT -> sar.vinn")
    ax_out, _, _ = afe_pins["AFE_OUT"]
    ax_vcm, _, _ = afe_pins["VCM_OUT"]
    ax_out, ax_vcm = q(ax_out), q(ax_vcm)
    vx_p, vy_p, _ = sar_pins["vinp"]
    vx_n, vy_n, _ = sar_pins["vinn"]
    vx_p, vy_p, vx_n, vy_n = q(vx_p), q(vy_p), q(vx_n), q(vy_n)

    # AFE_OUT -> horizontal m4 at y=593.20 (from ax_out all the way east to x=1938.5 -> south on m3 to sar.vinp!)
    y_afe_m4 = 593.20
    x_vinp_m3 = 1938.20  # Inside SAR East corridor [1935.82, 1942.0]!
    b.via_m3_m4(ax_out, y_afe_m4)
    b.wire_h("m4", ax_out, x_vinp_m3, y_afe_m4, w=0.80)
    b.via_m3_m4(x_vinp_m3, y_afe_m4)
    b.wire_v("m3", x_vinp_m3, q(vy_p - 0.40), q(y_afe_m4 + 0.40), w=0.80)
    b.wire_h("m3", q(vx_p - 0.50), q(x_vinp_m3 + 0.40), vy_p, w=0.80)

    # VCM_OUT -> horizontal m4 at y=601.40? NO, y=601.40 is north of Y_VDD_N (599.0)! Put it at y=590.00?
    # Check: vbg_ref_out is at 591.40 [1150..1244], trim[15] is at 589.0 [1133..1237], Y_VSS_N is at 595.40!
    # So y=593.20 is 100% open across [24..1950]! What about a second track for VCM_OUT?
    # Put VCM_OUT at y=601.40 (between Y_VDD_N=599.0 [top=600.1] and inner vssa1 ring=603.6 [m2 only]!) -> 100% CLEAR on m4!
    y_vcm_m4 = 601.40
    x_vinn_m3 = 1939.80  # Parallel to x_vinp_m3 (1938.20 + 1.60 -> 0.80 gap >> 0.30 m3.2!)
    b.via_m3_m4(ax_vcm, y_vcm_m4)
    b.wire_h("m4", ax_vcm, x_vinn_m3, y_vcm_m4, w=0.80)
    b.via_m3_m4(x_vinn_m3, y_vcm_m4)
    b.wire_v("m3", x_vinn_m3, q(vy_n - 0.40), q(y_vcm_m4 + 0.40), w=0.80)
    b.wire_h("m3", q(vx_n - 0.50), q(x_vinn_m3 + 0.40), vy_n, w=0.80)

    # --------------------------------------------------------------------------
    # 7. SAR ADC West-Edge Digital Fanout (`rstn`, `clk`, `en`, `cal`, `valid`, `result0..9`)
    #    15 pins at y=296.82..306.62 (0.70 um pitch on m3!):
    #    Stagger each horizontal 0.32 um m3 finger west by 1.60 um -> via_m3_m4 -> vertical m4!
    # --------------------------------------------------------------------------
    b.comment("7. SAR ADC West-Edge Digital Fanout + Support Handshake + South Ports")
    sar_west_order = [
        "rstn", "clk", "en", "cal", "valid",
        "result0", "result1", "result2", "result3", "result4",
        "result5", "result6", "result7", "result8", "result9",
    ]
    sar_fan_x: Dict[str, Tuple[float, float]] = {}
    for idx, spn in enumerate(sar_west_order):
        px, py, _ = sar_pins[spn]
        py_q = q(py)
        xf = q(1388.00 - idx * 2.00)  # 1388.0 down to 1360.0 (2.00 um pitch, strictly in [1334..1394] corridor!)
        if spn == "clk":
            # Shorten sar.clk m3 stub to 3.5 um at x=1405.00 (empty corridor between dvdd=1400 and u_sar=1408!) -> 0 m3 antenna & 0 crossings!
            xf_c = 1405.00
            b.wire_h("m3", q(xf_c - 0.15), q(px + 0.45), py_q, w=0.30)
            b.via_m3_m4_compact(xf_c, py_q)
            sar_fan_x[spn] = (xf_c, py_q)
            continue
        if spn == "en":
            # Shorten sar.en m3 stub to 4.5 um at x=1404.00 (goes NORTH, zero crossing with sar.clk going SOUTH at 1404.80;
            # 1404.00 - 1.05 = 1402.95 leaves 1.90 um >= 1.60 m5.2 gap to dvdd m5 at 1401.05!) -> 0 m3/m4 antenna!
            xf_e = 1404.00
            b.wire_h("m3", q(xf_e - 0.15), q(px + 0.45), py_q, w=0.30)
            b.via_m3_m4_compact(xf_e, py_q)
            sar_fan_x[spn] = (xf_e, py_q)
            continue
        # 0.30 um wide m3 finger -> compact 0.40x0.40 via3 (gap at 0.70 pitch = 0.35 >= 0.30 m3.2!)
        b.wire_h("m3", q(xf - 0.15), q(px + 0.45), py_q, w=0.30)
        b.via_m3_m4_compact(xf, py_q)
        sar_fan_x[spn] = (xf, py_q)

    # (a) sar.cal -> tie cleanly to vssa1 (drop vertical m4 straight to Y_VSS_S!)
    xf_cal, yf_cal = sar_fan_x["cal"]
    b.wire_v("m4", xf_cal, Y_VSS_S, yf_cal, w=0.80)

    # (b) sar.en (xf=1403.6, EAST) -> HIGHER y_bus=485.60; sar.rstn (xf=1388.0, WEST) -> LOWER y_bus=483.60 (ZERO m4 crossing!)
    for sar_p, sup_p, y_bus_free in (("rstn", "SAR_RSTN_OUT", 483.60), ("en", "SAR_EN_OUT", 485.60)):
        xf, yf = sar_fan_x[sar_p]
        sx, sy, _ = sup_pins[sup_p]
        sx, sy = q(sx), q(sy)
        if sar_p == "en":
            # sar.en rises at x=1404.00 (gap to dvdd m5 = 1.90 >= 1.60 m5.2; gap to u_sar = 2.95 um!)
            # Place m5 antenna-break bridge right at y=312..318 (14 um from sar.en gate -> ratio ~110 << 400!),
            # then rise on m4 cleanly under dvdd/dvss top m5 straps to y_bus_free=485.60 + second m5 bridge near u_sup!
            b.wire_v("m4", xf, yf, 312.00, w=0.80)
            b.via_m4_m5(xf, 312.00)
            b.wire_v("m5", xf, 310.95, 319.05, w=2.10)
            b.via_m4_m5(xf, 318.00)
            b.wire_v("m4", xf, 318.00, y_bus_free, w=0.80)
            b.wire_h("m4", 881.00, xf, y_bus_free, w=0.80)
            b.via_m4_m5(881.00, y_bus_free)
            b.wire_h("m5", 873.95, 882.05, y_bus_free, w=2.10)
            b.via_m4_m5(875.00, y_bus_free)
            b.wire_h("m4", sx, 875.00, y_bus_free, w=0.80)
        else:
            b.wire_v("m4", xf, yf, y_bus_free, w=0.80)
            b.wire_h("m4", sx, xf, y_bus_free, w=0.80)
        b.via_m3_m4(sx, y_bus_free)
        b.wire_v("m3", sx, q(sy - 0.50), q(y_bus_free + 0.40), w=0.80)

    # (c) sar.valid -> BOTH South port `adc_eoc` AND u_sup.SAR_VALID_IN!
    xf_val, yf_val = sar_fan_x["valid"]
    sx_val, sy_val, _ = sup_pins["SAR_VALID_IN"]
    sx_val, sy_val = q(sx_val), q(sy_val)
    y_val_bus = 441.20
    b.wire_v("m4", xf_val, 30.00, y_val_bus, w=0.80)
    b.wire_h("m4", sx_val, xf_val, y_val_bus, w=0.80)
    b.via_m3_m4(sx_val, y_val_bus)
    b.wire_v("m3", sx_val, q(sy_val - 0.50), q(y_val_bus + 0.40), w=0.80)
    # Also drop to South port `adc_eoc` on m3 (from y=30 down across South power rails Y_VDD_S/Y_VSS_S on m3!)
    b.via_m3_m4(xf_val, 30.00)
    b.wire_v("m3", xf_val, 0.60, 30.40, w=0.80)
    b.add_port("adc_eoc", "m3", xf_val - 0.40, 0.00, xf_val + 0.40, 1.40, "output", "signal")

    # (d) sar.clk -> South port `adc_clk` with m5 antenna-break bridge at y=180 -> 0 m4 antenna!
    xf_clk, yf_clk = sar_fan_x["clk"]
    b.wire_v("m4", xf_clk, 184.00, yf_clk, w=0.80)
    b.via_m4_m5(xf_clk, 184.00)
    b.wire_v("m5", xf_clk, 176.95, 185.05, w=2.10)
    b.via_m4_m5(xf_clk, 178.00)
    b.wire_v("m4", xf_clk, 30.00, 178.00, w=0.80)
    b.via_m3_m4(xf_clk, 30.00)
    b.wire_v("m3", xf_clk, 0.60, 30.40, w=0.80)
    b.add_port("adc_clk", "m3", xf_clk - 0.40, 0.00, xf_clk + 0.40, 1.40, "input", "signal")

    # (e) sar.result0..9 -> South ports `adc_data[2]`..`adc_data[11]` (MSB-aligned!)
    for i in range(10):
        xf, yf = sar_fan_x[f"result{i}"]
        b.wire_v("m4", xf, 30.00, yf, w=0.80)
        b.via_m3_m4(xf, 30.00)
        b.wire_v("m3", xf, 0.60, 30.40, w=0.80)
        b.add_port(f"adc_data[{i + 2}]", "m3", xf - 0.40, 0.00, xf + 0.40, 1.40, "output", "signal")

    # --------------------------------------------------------------------------
    # 8. Three Tiny `xhr_1p41` (l=1.0 um, ~200 Ohm) Poly Ties/Probe in Open Corridors
    #    - Xtie_d0:  adc_data[0] -> vssa1 (inside SAR South open bay @ x=1440, y=50)
    #    - Xtie_d1:  adc_data[1] -> vssa1 (inside SAR South open bay @ x=1440, y=56)
    #    - Xtap_byp: afe_bypass_p -> afe_lpf_out_mon (inside SAR North open bay @ x=1440, y=560)
    # --------------------------------------------------------------------------
    b.comment("8. Poly Tie-Lo for adc_data[1:0] and Bypass Monitor Tap for afe_bypass_p")
    # Place psd AVSS substrate taps near all 3 xhr_1p41 resistors!
    b.draw_tap_bar_h("psd", 1435.0, 1455.0, 46.0, height=0.80, pitch=2.0)
    b.via_m1_m2(1436.0, 46.0)
    b.via_m2_m3(1436.0, 46.0)
    b.wire_v("m3", 1436.0, Y_VSS_S - 0.40, 46.40, w=0.80)
    b.via_m3_m4(1436.0, Y_VSS_S)

    for idx_d, yr in ((0, 50.0), (1, 56.0)):
        rinfo = b.draw_xhr_1p41(1440.0, yr, 1.00)
        wx, wy = rinfo["west"]
        ex, ey = rinfo["east"]
        # West -> South port adc_data[idx_d]
        px_port = q(1418.0 + idx_d * 6.0)
        b.via_m2_m3(wx, wy)
        b.via_m3_m4(wx, wy)
        b.wire_h("m4", px_port, wx, wy, w=0.80)
        b.via_m3_m4(px_port, wy)
        b.wire_v("m3", px_port, 0.60, q(wy + 0.40), w=0.80)
        b.add_port(f"adc_data[{idx_d}]", "m3", px_port - 0.40, 0.00, px_port + 0.40, 1.40, "output", "signal")
        # East -> vssa1 (Y_VSS_S)
        xe_vss = q(ex + 2.0 + idx_d * 2.0)
        b.wire_h("m2", ex, xe_vss, ey, w=0.64)
        b.via_m2_m3(xe_vss, ey)
        b.wire_v("m3", xe_vss, Y_VSS_S - 0.40, q(ey + 0.40), w=0.80)
        b.via_m3_m4(xe_vss, Y_VSS_S)

    # Xtap_byp in SAR North open bay (y=560) -> west connects to afe_bypass_p North port, east connects to y_afe_m4 (AFE_OUT)!
    b.draw_tap_bar_h("psd", 1435.0, 1455.0, 556.0, height=0.80, pitch=2.0)
    b.via_m1_m2(1436.0, 556.0)
    b.via_m2_m3(1436.0, 556.0)
    b.wire_v("m3", 1436.0, 555.60, Y_VSS_N + 0.40, w=0.80)
    b.via_m3_m4(1436.0, Y_VSS_N)

    r_byp = b.draw_xhr_1p41(1440.0, 560.0, 1.00)
    wx, wy = r_byp["west"]
    ex, ey = r_byp["east"]
    # West -> North port `afe_bypass_p` (straight north on m3 to y=H_TOP!)
    b.via_m2_m3(wx, wy)
    b.wire_v("m3", wx, q(wy - 0.40), H_TOP - 0.60, w=0.80)
    b.add_port("afe_bypass_p", "m3", wx - 0.40, H_TOP - 1.40, wx + 0.40, H_TOP, "output", "signal")
    # East -> y_afe_m4 (593.20, AFE_OUT!)
    b.via_m2_m3(ex, ey)
    b.wire_v("m3", ex, q(ey - 0.40), q(y_afe_m4 + 0.40), w=0.80)
    b.via_m3_m4(ex, y_afe_m4)

    # --------------------------------------------------------------------------
    # 9. Emit Routing Shell via Magic, Then Assemble Bit-Exact Hierarchical Top GDS in KLayout!
    # --------------------------------------------------------------------------
    tcl_path = out_dir / "build_top_route.tcl"
    tcl_path.write_text(b.build_tcl(), encoding="utf-8")
    pdk = find_pdk_root()
    magic_bin = find_tool("magic")
    res = subprocess.run(
        [magic_bin, "-dnull", "-noconsole", "-rcfile", str(pdk / "libs.tech/magic/sky130A.magicrc"), tcl_path.name],
        cwd=out_dir,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Magic failed building top routing shell:\n{res.stdout}\n{res.stderr}")

    route_gds = out_dir / "sky130_analog_subsystem_top_route.gds"
    assert route_gds.is_file(), f"Missing {route_gds}"

    # Assemble clean hierarchical `sky130_analog_subsystem_top.gds` in KLayout (preserves 0.005 um grid of BGR & SAR!)
    ly_top = pya.Layout()
    ly_top.dbu = 0.001
    top_cell = ly_top.create_cell("sky130_analog_subsystem_top")

    def _import_and_place(src_gds: Path, cell_name: str, ox: float, oy: float) -> None:
        ly_sub = pya.Layout()
        ly_sub.read(str(src_gds))
        src_c = ly_sub.cell(cell_name)
        dst_c = ly_top.create_cell(cell_name)
        dst_c.copy_tree(src_c)
        top_cell.insert(pya.DCellInstArray(dst_c.cell_index(), pya.DTrans(pya.DVector(ox, oy))))

    _import_and_place(afe_gds, "sky130_biopotential_afe_macro", AFE_OX, AFE_OY)
    _import_and_place(sup_gds, "sky130_analog_support_macro", SUP_OX, SUP_OY)
    _import_and_place(bgr_gds, "bandgap", BGR_OX, BGR_OY)
    _import_and_place(sar_gds, "sar_10b", SAR_OX, SAR_OY)

    # Copy top-level routing shapes + ports directly into top_cell (and add PR boundary 235/4!)
    ly_rt = pya.Layout()
    ly_rt.read(str(route_gds))
    rt_cell = ly_rt.cell("sky130_analog_subsystem_top_route")
    for li in ly_rt.layer_indices():
        info = ly_rt.get_info(li)
        dst_li = ly_top.layer(info.layer, info.datatype)
        top_cell.shapes(dst_li).insert(rt_cell.shapes(li))

    # Add explicit PR boundary (235/4) = (0, 0, W_TOP, H_TOP)
    li_pr = ly_top.layer(235, 4)
    top_cell.shapes(li_pr).insert(pya.DBox(0.0, 0.0, W_TOP, H_TOP))

    # Ensure every top-level pin has matching drawing + pin + text label (open_mpw_precheck clean!)
    layer_map = {"m3": (70, 20, 16, 5), "m4": (71, 20, 16, 5)}
    for pinfo in b.pins:
        l_num, d_draw, d_pin, d_lbl = layer_map[pinfo["layer"]]
        x0, y0, x1, y1 = pinfo["bbox_um"]
        cx, cy = pinfo["center_um"]
        top_cell.shapes(ly_top.layer(l_num, d_draw)).insert(pya.DBox(x0, y0, x1, y1))
        top_cell.shapes(ly_top.layer(l_num, d_pin)).insert(pya.DBox(x0, y0, x1, y1))
        top_cell.shapes(ly_top.layer(l_num, d_lbl)).insert(pya.DText(pinfo["name"], pya.DTrans(cx, cy)))

    top_gds_path = gds_dir / "sky130_analog_subsystem_top.gds"
    top_gds_path.parent.mkdir(parents=True, exist_ok=True)
    ly_top.write(str(top_gds_path))

    # Emit matching golden LVS schematic
    ref_sp_path = THIS_DIR / "sky130_analog_subsystem_top_ref.sp"
    emit_top_ref_spice(ref_sp_path)

    meta = {
        "cell_name": "sky130_analog_subsystem_top",
        "width_um": W_TOP,
        "height_um": H_TOP,
        "caravan_analog_island_budget_um": [2200.0, 620.0],
        "fits_caravan_budget": (W_TOP <= 2200.0 and H_TOP <= 620.0),
        "sub_macros": {
            "u_afe": {"cell": "sky130_biopotential_afe_macro", "origin_um": [AFE_OX, AFE_OY]},
            "u_sup": {"cell": "sky130_analog_support_macro", "origin_um": [SUP_OX, SUP_OY]},
            "u_bgr": {"cell": "bandgap", "origin_um": [BGR_OX, BGR_OY]},
            "u_sar": {"cell": "sar_10b", "origin_um": [SAR_OX, SAR_OY]},
        },
        "pin_count": len(b.pins),
        "pins": b.pins,
    }
    (out_dir / "sky130_analog_subsystem_top_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"[TOP BUILD OK] sky130_analog_subsystem_top: {W_TOP:.2f} x {H_TOP:.2f} um | {len(b.pins)} pins -> {top_gds_path}")
    return meta


def main() -> None:
    ap = argparse.ArgumentParser(description="Build explicit-coordinate sky130_analog_subsystem_top.gds")
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--gds-dir", type=Path, required=True)
    args = ap.parse_args()
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    build_subsystem_top(args.out_dir, args.gds_dir)


if __name__ == "__main__":
    main()
