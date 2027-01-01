#!/usr/bin/env python3
"""
build_analog_candidate.py — Explicit-Coordinate SKY130A Wave 3 Candidate Analog
Macro & Subsystem Top Builder (ZERO Auto-Layout).

Builds Wave 3 closure candidates directly from the verified transistor-level
candidate SPICE schematics without touching baseline `run72` GDS or manifests:
  1. `sky130_analog_support_macro.gds` (candidate):
     - Supports `sky130_fd_pr__pfet_01v8_lvt` (`pfetlvt` channel layer) in
       isolated LVTN rows (zero LVTN spacing DRC).
     - Adds targeted `FILLOBS*` (`22/24, 33/24, 62/24, 105/52, 107/24, 112/4, 117/4`)
       strictly over the MiM capacitor bay.
  2. `sky130_biopotential_afe_macro.gds` (candidate):
     - Preserves 4-row 2D common-centroid PMOS LNA diff pair in isolated
       `tail_lna` N-well + DNW double guard ring + Vth-tracked replica pseudo-R.
     - Adds targeted `FILLOBS*` strictly over MiM capacitor bays and the LNA
       2D common-centroid diff-pair well.
  3. `sky130_analog_subsystem_top.gds` (candidate, 1960 x 610 um, exact 54 pins):
     - Integrates candidate AFE + candidate Support + `bandgap` + `sar_10b`.
     - Integrates 11 real SKY130A dual-rail on-chip ESD clamp cells (`esd_clamp_cell`:
       60 um^2 `diode_pw2nd_05v5` to `vssa1` + 60 um^2 `diode_pd2nw_05v5` to
       `vdda1`) on all 11 North `io_analog[0..10]` pins, plus 3 series current-
       limiting `res_high_po_1p41` (~200 Ohm) resistors on `afe_in_p`,
       `afe_in_n`, and `afe_cal_in`.
     - Emits 1:1 matching LVS reference `sky130_analog_subsystem_candidate_ref.sp`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

import klayout.db as pya

THIS_DIR = Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parents[2]
sys.path.insert(0, str(THIS_DIR))

from analog_layout_lib import ExplicitMagicBuilder, find_pdk_root, find_tool, q
from build_analog_macros import (
    IntervalTable,
    MimDev,
    MosDev,
    ResDev,
    TerminalPin,
    _choose_mim_grid,
    _group_uhr_series_chains,
    _join_spice_lines,
    _mos_sd_and_gates,
    _mos_total_w,
)

# Targeted FILLOBS* GDS (layer, datatype) pairs per SKY130A / ChipFoundry rules:
#   - Over MiM capacitor bays (zero active/poly): block FEOL + BEOL fill
#     (22/24 FILLOBSFOM, 33/24 FILLOBSPOLY, 62/24..117/4 FILLOBSM1..M5).
#   - Over precision active regions (LNA common-centroid diff-pair): block ONLY
#     BEOL metal fill (62/24..117/4 FILLOBSM1..M5). Note: sky130A.tech maps
#     FILLOBSPOLY (33/24) onto `obsactive` (`or obspoly`), which erases DIFF
#     outside POLY on Magic GDS-read — therefore 22/24 and 33/24 must NEVER be
#     placed over active diffusions!
FILLOBS_GDS_LAYERS_MIM: Tuple[Tuple[int, int], ...] = (
    (22, 24),
    (33, 24),
    (62, 24),
    (105, 52),
    (107, 24),
    (112, 4),
    (117, 4),
)
FILLOBS_GDS_LAYERS_METAL: Tuple[Tuple[int, int], ...] = (
    (62, 24),
    (105, 52),
    (107, 24),
    (112, 4),
    (117, 4),
)
FILLOBS_GDS_LAYERS = FILLOBS_GDS_LAYERS_MIM

W_TOP = 1960.00
H_TOP = 610.00
AFE_OX, AFE_OY = 24.00, 20.00
SUP_OX, SUP_OY = 796.00, 20.00
BGR_OX, BGR_OY = 960.00, 488.00
SAR_OX, SAR_OY = 1408.00, 220.00


@dataclass
class CandidateFlatCircuit:
    name: str
    ports: List[str]
    mos: List[MosDev] = field(default_factory=list)
    res: List[ResDev] = field(default_factory=list)
    mim: List[MimDev] = field(default_factory=list)


def parse_candidate_flat_spice(sp_path: Path, top_name: str) -> CandidateFlatCircuit:
    """Flatten candidate SPICE supporting pfet_01v8, pfet_01v8_lvt, nfet_01v8, poly R, MiM."""
    lines = _join_spice_lines(sp_path.read_text(encoding="utf-8"))
    subckts: Dict[str, Tuple[List[str], List[str]]] = {}
    cur_name: Optional[str] = None
    cur_ports: List[str] = []
    cur_body: List[str] = []
    for line in lines:
        low = line.lower()
        if low.startswith(".subckt "):
            toks = line.split()
            cur_name = toks[1]
            cur_ports = toks[2:]
            cur_body = []
        elif low.startswith(".ends"):
            if cur_name is not None:
                subckts[cur_name] = (cur_ports, cur_body)
                cur_name = None
        elif cur_name is not None:
            cur_body.append(line)

    if top_name not in subckts:
        raise KeyError(f"Top subckt '{top_name}' not found in {sp_path}")

    top_ports, _ = subckts[top_name]
    circ = CandidateFlatCircuit(name=top_name, ports=list(top_ports))

    def _parse_params(toks: Sequence[str]) -> Dict[str, float]:
        params: Dict[str, float] = {}
        for t in toks:
            if "=" in t:
                k, v = t.split("=", 1)
                params[k.lower()] = float(v)
        return params

    def _flatten(sc_name: str, port_map: Dict[str, str], prefix: str) -> None:
        _, body = subckts[sc_name]

        def map_net(n: str) -> str:
            return port_map[n] if n in port_map else f"{prefix}{n}"

        for line in body:
            toks = line.split()
            if not toks or not toks[0].lower().startswith("x"):
                continue
            inst = f"{prefix}{toks[0]}"
            pos = [t for t in toks[1:] if "=" not in t]
            params = _parse_params(toks[1:])
            model = pos[-1]
            nets = [map_net(n) for n in pos[:-1]]

            if model in ("sky130_fd_pr__pfet_01v8", "sky130_fd_pr__pfet_01v8_lvt", "sky130_fd_pr__nfet_01v8"):
                assert len(nets) == 4, f"{inst}: {nets}"
                mtype = "nmos" if "nfet" in model else ("pmos_lvt" if "lvt" in model else "pmos")
                circ.mos.append(
                    MosDev(
                        name=inst,
                        mtype=mtype,
                        d=nets[0],
                        g=nets[1],
                        s=nets[2],
                        b=nets[3],
                        w=params["w"],
                        l=params["l"],
                        m=int(round(params.get("m", 1))),
                    )
                )
            elif model == "sky130_fd_pr__res_xhigh_po_0p69":
                assert len(nets) == 3, f"{inst}: {nets}"
                circ.res.append(ResDev(name=inst, rtype="uhr_0p69", a=nets[0], b=nets[1], sub=nets[2], l_ext=params["l"]))
            elif model == "sky130_fd_pr__res_high_po_1p41":
                assert len(nets) == 3, f"{inst}: {nets}"
                circ.res.append(ResDev(name=inst, rtype="xhr_1p41", a=nets[0], b=nets[1], sub=nets[2], l_ext=params["l"]))
            elif model == "sky130_fd_pr__cap_mim_m3_1":
                assert len(nets) == 2, f"{inst}: {nets}"
                circ.mim.append(MimDev(name=inst, top=nets[0], bot=nets[1], w=params["w"], l=params["l"]))
            elif model in subckts:
                sub_ports, _ = subckts[model]
                assert len(nets) == len(sub_ports), f"{inst} ({model}): pin count mismatch"
                _flatten(model, dict(zip(sub_ports, nets)), f"{inst}/")
            else:
                raise ValueError(f"Unsupported SKY130A primitive '{model}' in {inst}")

    _flatten(top_name, {p: p for p in top_ports}, "")
    return circ


def _draw_mos_array_cand(
    b: ExplicitMagicBuilder,
    name: str,
    mos_type: str,
    x0: float,
    y_diff0: float,
    w_finger: float,
    l_finger: float,
    gate_nets: Sequence[str],
    sd_nets: Sequence[str],
    north_bus_order: Sequence[str],
    south_bus_order: Sequence[str],
    min_bus_w: float = 6.40,
    bus_w: float = 0.64,
    bus_pitch: float = 1.15,
) -> Dict[str, object]:
    """Draw multi-finger MOSFET (including pfet_01v8_lvt via `pfetlvt` channel paint)."""
    base_type = "pmos" if mos_type.startswith("pmos") else "nmos"
    info = b.draw_mos_array(
        name=name,
        mos_type=base_type,
        x0=x0,
        y_diff0=y_diff0,
        w_finger=w_finger,
        l_finger=l_finger,
        gate_nets=gate_nets,
        sd_nets=sd_nets,
        north_bus_order=north_bus_order,
        south_bus_order=south_bus_order,
        bus_w=bus_w,
        bus_pitch=bus_pitch,
    )
    if mos_type == "pmos_lvt":
        sd_gap = 0.64
        diff_end = 0.56
        pitch = q(l_finger + sd_gap)
        y_diff1 = q(y_diff0 + w_finger)
        for i in range(len(gate_nets)):
            gx0 = q(x0 + diff_end + i * pitch)
            gx1 = q(gx0 + l_finger)
            b.rect("pfetlvt", gx0, y_diff0, gx1, y_diff1)

    bx0 = q(x0 - 0.30)
    bx1 = q(max(float(info["x1"]) + 0.30, bx0 + min_bus_w))
    for net, (_, ox1, yc) in list(info["north_buses"].items()):
        if bx1 > ox1:
            b.rect("m2", ox1 - 0.20, yc - bus_w / 2.0, bx1, yc + bus_w / 2.0)
        info["north_buses"][net] = (bx0, bx1, yc)
    for net, (_, ox1, yc) in list(info["south_buses"].items()):
        if bx1 > ox1:
            b.rect("m2", ox1 - 0.20, yc - bus_w / 2.0, bx1, yc + bus_w / 2.0)
        info["south_buses"][net] = (bx0, bx1, yc)
    info["bus_x0"] = bx0
    info["bus_x1"] = bx1
    return info


def _inject_targeted_fillobs(
    gds_path: Path,
    cell_name: str,
    mim_fillobs_boxes_um: Sequence[Tuple[float, float, float, float]],
    metal_only_fillobs_boxes_um: Sequence[Tuple[float, float, float, float]] = (),
) -> None:
    """Inject targeted SKY130A FILLOBS* layers ONLY over specified MiM / matched boxes."""
    if not mim_fillobs_boxes_um and not metal_only_fillobs_boxes_um:
        return
    ly = pya.Layout()
    ly.read(str(gds_path))
    cell = ly.cell(cell_name)
    assert cell is not None, f"Cell {cell_name} not found in {gds_path}"
    for lnum, dtype in FILLOBS_GDS_LAYERS_MIM:
        li = ly.layer(lnum, dtype)
        for x0, y0, x1, y1 in mim_fillobs_boxes_um:
            cell.shapes(li).insert(pya.DBox(q(x0), q(y0), q(x1), q(y1)))
    for lnum, dtype in FILLOBS_GDS_LAYERS_METAL:
        li = ly.layer(lnum, dtype)
        for x0, y0, x1, y1 in metal_only_fillobs_boxes_um:
            cell.shapes(li).insert(pya.DBox(q(x0), q(y0), q(x1), q(y1)))
    ly.write(str(gds_path))


def build_candidate_macro(
    sp_path: Path,
    top_name: str,
    port_sides: Dict[str, str],
    port_directions: Dict[str, str],
    row_max_w: float,
    has_lna_cc_core: bool,
    out_dir: Path,
    gds_out_path: Path,
    port_col_step: int = 8,
    trunk_bay_w: float = 130.0,
    x_act0: float = 66.0,
    pdk_root: Optional[Path] = None,
) -> Dict[str, object]:
    """Explicit-coordinate candidate macro compiler with LVT PMOS + targeted FILLOBS*."""
    circ = parse_candidate_flat_spice(sp_path, top_name)
    b = ExplicitMagicBuilder(top_name, circ.ports)
    terminals: List[TerminalPin] = []

    lna_dp_mos: List[MosDev] = []
    nmos_list: List[MosDev] = []
    pmos_std_list: List[MosDev] = []
    pmos_lvt_list: List[MosDev] = []
    for m in circ.mos:
        if m.mtype == "nmos":
            assert m.b == "AVSS", f"Unexpected NMOS bulk {m.b} on {m.name}"
            nmos_list.append(m)
        elif m.mtype == "pmos_lvt":
            assert m.b == "AVDD", f"Unexpected PMOS LVT bulk {m.b} on {m.name}"
            pmos_lvt_list.append(m)
        else:
            if has_lna_cc_core and m.b == "tail_lna":
                lna_dp_mos.append(m)
            else:
                assert m.b == "AVDD", f"Unexpected PMOS bulk {m.b} on {m.name}"
                pmos_std_list.append(m)

    nmos_list.sort(key=lambda d: (d.w, d.l, d.name))
    pmos_std_list.sort(key=lambda d: (d.w, d.l, d.name))
    pmos_lvt_list.sort(key=lambda d: (d.w, d.l, d.name))

    X_ACT0 = x_act0
    MIN_BUS_W = 6.40
    DEV_GAP_X = 1.40

    def pack_mos_rows(devs: List[MosDev], max_w: float) -> List[List[MosDev]]:
        rows: List[List[MosDev]] = []
        cur: List[MosDev] = []
        cur_w = 0.0
        for d in devs:
            dw = max(_mos_total_w(d.l, d.m) + 0.60, MIN_BUS_W)
            if cur and cur_w + DEV_GAP_X + dw > max_w:
                rows.append(cur)
                cur = [d]
                cur_w = dw
            else:
                cur.append(d)
                cur_w = dw if not cur[:-1] else cur_w + DEV_GAP_X + dw
        if cur:
            rows.append(cur)
        return rows

    nmos_rows = pack_mos_rows(nmos_list, row_max_w)
    # Keep LVT PMOS in dedicated row(s) well clear of std PMOS -> guaranteed 0 LVTN DRC!
    pmos_rows = pack_mos_rows(pmos_std_list, row_max_w) + pack_mos_rows(pmos_lvt_list, row_max_w)

    n_south_ports = sum(1 for p in circ.ports if port_sides.get(p, "S") == "S" and p not in ("AVDD", "AVSS"))
    n_north_ports = sum(1 for p in circ.ports if port_sides.get(p, "S") == "N" and p not in ("AVDD", "AVSS"))
    south_breakout_h = q(min(18.0, max(12.0, n_south_ports * 0.70 + 4.0)))
    north_breakout_h = q(min(16.0, max(10.0, n_north_ports * 0.60 + 4.0)))

    y_cursor = q(14.5 + south_breakout_h)
    max_act_x = X_ACT0 + row_max_w
    psd_taps: List[Tuple[float, float, float]] = []
    nsd_taps: List[Tuple[float, float, float]] = []
    nmos_north_pwr_ys: List[float] = []
    pmos_north_pwr_ys: List[float] = []
    m2_escape_ys: List[float] = []
    for ei in range(8):
        m2_escape_ys.append(q(y_cursor - 10.60 + ei * 1.15))

    reserved_m3_stubs: List[Tuple[int, float, float, str]] = []
    X_M3_0 = 10.0
    M3_PITCH = 1.40

    def _reserve_mos_pins(info: Dict[str, object], y_esc_below: float, y_esc_above: float) -> None:
        bx0, bx1 = float(info["bus_x0"]), float(info["bus_x1"])
        k0 = int(math.ceil((bx0 + 0.35 - X_M3_0) / M3_PITCH))
        k1 = int(math.floor((bx1 - 0.35 - X_M3_0) / M3_PITCH))
        nb_items = list(info["north_buses"].items())
        sb_items = list(info["south_buses"].items())
        for idx, (net, (_, _, yc)) in enumerate(nb_items):
            kc = min(k0 + idx, k1)
            if net not in ("AVDD", "AVSS"):
                reserved_m3_stubs.append((kc, yc, y_esc_above, net))
            terminals.append(TerminalPin(net=net, y=yc, x_min=bx0 + 0.35, x_max=bx1 - 0.35))
        for idx, (net, (_, _, yc)) in enumerate(sb_items):
            kc = max(k0, k1 - idx)
            if net not in ("AVDD", "AVSS"):
                reserved_m3_stubs.append((kc, y_esc_below, yc, net))
            terminals.append(TerminalPin(net=net, y=yc, x_min=bx0 + 0.35, x_max=bx1 - 0.35))

    # STEP A: South NMOS rows (inside DNW isolated AVSS P-well)
    for row in nmos_rows:
        row_h = max(d.w for d in row)
        y_tap_s = q(y_cursor)
        y_diff0 = q(y_tap_s + 3.40)
        x_cur = X_ACT0
        y_esc_below = q(y_tap_s - 1.40)
        top_row_est = q(y_diff0 + row_h + (5.10 if row_h > 10.0 else 2.80))
        y_esc_above = q(top_row_est + 1.40)
        for d in row:
            g_nets, sd_nets, nb_ord, sb_ord = _mos_sd_and_gates(d)
            info = _draw_mos_array_cand(
                b, d.name, d.mtype, x_cur, y_diff0, d.w, d.l, g_nets, sd_nets, nb_ord, sb_ord, min_bus_w=MIN_BUS_W
            )
            bx0, bx1 = float(info["bus_x0"]), float(info["bus_x1"])
            _reserve_mos_pins(info, y_esc_below, y_esc_above)
            x_cur = q(bx1 + DEV_GAP_X + 0.30)
            max_act_x = max(max_act_x, bx1)

        row_x1 = q(x_cur - DEV_GAP_X)
        b.draw_tap_bar_h("psd", X_ACT0 - 1.0, row_x1 + 1.0, y_tap_s, height=0.70, pitch=1.80)
        psd_taps.append((X_ACT0 - 1.0, row_x1 + 1.0, y_tap_s))
        top_row_y = q(y_diff0 + row_h + 2.80)
        nmos_north_pwr_ys.append(q(top_row_y + 1.00))
        if row_h > 10.0:
            y_tap_n = q(top_row_y + 1.10)
            b.draw_tap_bar_h("psd", X_ACT0 - 1.0, row_x1 + 1.0, y_tap_n, height=0.70, pitch=1.80)
            psd_taps.append((X_ACT0 - 1.0, row_x1 + 1.0, y_tap_n))
            top_row_y = q(y_tap_n + 1.20)
        for ei in range(12):
            m2_escape_ys.append(q(top_row_y + 1.40 + ei * 1.15))
        y_cursor = q(top_row_y + 16.00)

    # STEP B: Poly Resistor Bay (still inside DNW isolated AVSS P-well)
    non_uhr_nets: Set[str] = set(circ.ports) | {"AVDD", "AVSS"}
    for m in circ.mos:
        non_uhr_nets.update([m.d, m.g, m.s, m.b])
    for r in circ.res:
        if r.rtype != "uhr_0p69":
            non_uhr_nets.update([r.a, r.b, r.sub])
    for c in circ.mim:
        non_uhr_nets.update([c.top, c.bot])

    uhr_devs = [r for r in circ.res if r.rtype == "uhr_0p69"]
    xhr_devs = [r for r in circ.res if r.rtype == "xhr_1p41"]

    if uhr_devs:
        chains = _group_uhr_series_chains(uhr_devs, non_uhr_nets)
        chains.sort(key=lambda ch: sum(d.l_ext for d, _ in ch) / len(ch))
        banks: List[List[List[Tuple[ResDev, bool]]]] = []
        cur_bank: List[List[Tuple[ResDev, bool]]] = []
        cur_f = 0
        for ch in chains:
            if cur_bank and cur_f + len(ch) > 28:
                banks.append(cur_bank)
                cur_bank = [ch]
                cur_f = len(ch)
            else:
                cur_bank.append(ch)
                cur_f += len(ch)
        if cur_bank:
            banks.append(cur_bank)
        if len(banks) >= 2 and sum(len(c) for c in banks[-1]) == 1:
            banks[-2].extend(banks.pop())

        res_x0_base = q(X_ACT0 + 18.0)
        y_res_base = q(y_cursor + 1.50)
        bank_x = res_x0_base
        bank_row_max_y = y_res_base
        for b_idx, b_chains in enumerate(banks):
            finger_ls: List[float] = []
            serp_links: List[Tuple[int, int, str]] = []
            exposed_terms: List[Tuple[int, str, str]] = []
            f_idx = 0
            for ch in b_chains:
                for k, (dev, flip) in enumerate(ch):
                    finger_ls.append(dev.l_ext)
                    entry_net = dev.b if flip else dev.a
                    exit_net = dev.a if flip else dev.b
                    if k % 2 == 0:
                        if k == 0:
                            exposed_terms.append((f_idx, "west", entry_net))
                        else:
                            serp_links.append((f_idx - 1, f_idx, "west"))
                        if k == len(ch) - 1:
                            exposed_terms.append((f_idx, "east", exit_net))
                    else:
                        serp_links.append((f_idx - 1, f_idx, "east"))
                        if k == len(ch) - 1:
                            exposed_terms.append((f_idx, "west", exit_net))
                    f_idx += 1

            max_l = max(finger_ls)
            est_w = q(max_l + 6.0)
            if bank_x > res_x0_base and (bank_x + est_w + 22.0 > X_ACT0 + row_max_w):
                y_res_base = q(bank_row_max_y + 4.50)
                bank_x = res_x0_base
                bank_row_max_y = y_res_base

            b.draw_tap_bar_h("psd", bank_x - 2.0, bank_x + est_w + 2.0, q(y_res_base - 1.60), height=0.70, pitch=1.80)
            psd_taps.append((bank_x - 2.0, bank_x + est_w + 2.0, q(y_res_base - 1.60)))
            binfo = b.draw_uhr_0p69_bank(f"uhr_bank_{b_idx}", bank_x, y_res_base, finger_ls, serp_links, pitch=1.15)
            by1 = float(binfo["y1"])
            b.draw_tap_bar_h("psd", bank_x - 2.0, bank_x + est_w + 2.0, q(by1 + 1.80), height=0.70, pitch=1.80)
            psd_taps.append((bank_x - 2.0, bank_x + est_w + 2.0, q(by1 + 1.80)))

            w_cnt = 0
            e_cnt = 0
            for fi, side, net in exposed_terms:
                if side == "west":
                    tx, ty = binfo["west"][fi]
                    fan_x0 = q(tx - 1.40 - (w_cnt % 10) * 1.40)
                    b.wire_h("m2", fan_x0 - 0.35, tx + 0.20, ty, w=0.64)
                    terminals.append(TerminalPin(net=net, y=ty, x_min=fan_x0 - 0.30, x_max=tx, fixed_x=fan_x0))
                    w_cnt += 1
                else:
                    tx, ty = binfo["east"][fi]
                    fan_x1 = q(float(binfo["x1"]) + 1.40 + (e_cnt % 10) * 1.40)
                    b.wire_h("m2", tx - 0.20, fan_x1 + 0.35, ty, w=0.64)
                    terminals.append(TerminalPin(net=net, y=ty, x_min=tx, x_max=fan_x1 + 0.30, fixed_x=fan_x1))
                    e_cnt += 1
                    max_act_x = max(max_act_x, fan_x1 + 1.50)

            bank_row_max_y = max(bank_row_max_y, q(by1 + 3.20))
            bank_x = q(float(binfo["x1"]) + 18.0 + min(e_cnt, 10) * 1.40)
            max_act_x = max(max_act_x, bank_x)

        y_cursor = q(bank_row_max_y + 3.00)

    if xhr_devs:
        x_xhr = q(X_ACT0 + 4.0)
        y_xhr = q(y_cursor)
        for r in xhr_devs:
            rinfo = b.draw_xhr_1p41(x_xhr, y_xhr, r.l_ext)
            wx, wy = rinfo["west"]
            ex, ey = rinfo["east"]
            terminals.append(TerminalPin(net=r.a, y=wy, x_min=wx - 0.30, x_max=wx + 0.30, fixed_x=wx))
            terminals.append(TerminalPin(net=r.b, y=ey, x_min=ex - 0.30, x_max=ex + 0.30, fixed_x=ex))
            max_act_x = max(max_act_x, float(rinfo["x1"]) + 2.0)
            y_xhr = q(y_xhr + 3.00)
        b.draw_tap_bar_h("psd", X_ACT0, max_act_x, q(y_xhr + 0.80), height=0.70, pitch=1.80)
        psd_taps.append((X_ACT0, max_act_x, q(y_xhr + 0.80)))
        y_cursor = q(y_xhr + 2.80)

    nmos_top_y = q(y_cursor + 7.50)

    # STEP C: North PMOS rows + 2D common-centroid LNA diff-pair (if AFE)
    y_cursor = q(nmos_top_y + 4.50)
    tail_well_bbox: Optional[Tuple[float, float, float, float]] = None

    if has_lna_cc_core and lna_dp_mos:
        m1_dev = next(d for d in lna_dp_mos if "m1_lna" in d.name.lower())
        m2_dev = next(d for d in lna_dp_mos if "m2_lna" in d.name.lower())
        dm_dev = next(d for d in lna_dp_mos if "dm_dp" in d.name.lower())
        assert m1_dev.m == 64 and m2_dev.m == 64 and dm_dev.m == 8

        tw_x0 = q(X_ACT0 + 2.0)
        tw_y0 = q(y_cursor)
        y_cc = q(tw_y0 + 3.00)
        cc_x0 = q(tw_x0 + 3.00)
        cc_row_x1 = cc_x0

        for r_idx in range(4):
            if r_idx in (0, 3):
                ga, da, gb, db = m1_dev.g, m1_dev.d, m2_dev.g, m2_dev.d
            else:
                ga, da, gb, db = m2_dev.g, m2_dev.d, m1_dev.g, m1_dev.d
            tail = "tail_lna"
            gates = [tail] + [ga] * 8 + [gb] * 16 + [ga] * 8 + [tail]
            sds = [tail, tail]
            for _ in range(4):
                sds.extend([da, tail])
            for _ in range(8):
                sds.extend([db, tail])
            for _ in range(4):
                sds.extend([da, tail])
            sds.append(tail)

            y_ts = q(y_cc)
            y_d0 = q(y_ts + 4.40)
            info = b.draw_mos_array(
                name=f"lna_cc_row{r_idx}",
                mos_type="pmos",
                x0=cc_x0,
                y_diff0=y_d0,
                w_finger=20.0,
                l_finger=2.0,
                gate_nets=gates,
                sd_nets=sds,
                north_bus_order=[m1_dev.d, m2_dev.d, tail],
                south_bus_order=[m1_dev.g, m2_dev.g, tail],
                bus_w=0.64,
                bus_pitch=1.15,
            )
            cc_row_x1 = max(cc_row_x1, float(info["x1"]))
            bx0, bx1 = q(cc_x0 - 0.30), q(float(info["x1"]) + 0.30)
            for net, (_, _, yc) in info["north_buses"].items():
                terminals.append(TerminalPin(net=net, y=yc, x_min=bx0 + 0.40, x_max=bx1 - 0.40))
            for net, (_, _, yc) in info["south_buses"].items():
                terminals.append(TerminalPin(net=net, y=yc, x_min=bx0 + 0.40, x_max=bx1 - 0.40))
            b.draw_tap_bar_h("nsd", bx0 - 0.60, bx1 + 0.60, y_ts, height=0.70, pitch=1.80)
            y_tn = q(float(info["top_y"]) + 1.20)
            b.draw_tap_bar_h("nsd", bx0 - 0.60, bx1 + 0.60, y_tn, height=0.70, pitch=1.80)
            tail_s_y = info["south_buses"][tail][2]
            tail_n_y = info["north_buses"][tail][2]
            for tx in (q(bx0 - 0.10), q(bx1 + 0.10)):
                b.wire_h("m2", min(tx - 0.30, bx0), max(tx + 0.30, bx1), tail_s_y, w=0.64)
                b.wire_h("m2", min(tx - 0.30, bx0), max(tx + 0.30, bx1), tail_n_y, w=0.64)
                b.rect("m1", tx - 0.22, min(y_ts, tail_s_y) - 0.25, tx + 0.22, max(y_ts, tail_s_y) + 0.25)
                b.via_m1_m2(tx, tail_s_y)
                b.rect("m1", tx - 0.22, min(y_tn, tail_n_y) - 0.25, tx + 0.22, max(y_tn, tail_n_y) + 0.25)
                b.via_m1_m2(tx, tail_n_y)
            y_cc = q(y_tn + 2.40)

        tail_well_bbox = (tw_x0, tw_y0, q(cc_row_x1 + 3.00), q(y_cc + 0.50))
        b.rect("nwell", *tail_well_bbox)
        max_act_x = max(max_act_x, tail_well_bbox[2] + 2.0)
        y_cursor = q(tail_well_bbox[3] + 3.50)

    pmos_y0_well = q(y_cursor - 1.50)
    for ei in range(6):
        m2_escape_ys.append(q(y_cursor + ei * 1.15))
    y_cursor = q(y_cursor + 8.00)
    for row in pmos_rows:
        row_h = max(d.w for d in row)
        y_tap_s = q(y_cursor)
        y_diff0 = q(y_tap_s + 3.40)
        x_cur = X_ACT0
        y_esc_below = q(y_tap_s - 1.40)
        top_row_est = q(y_diff0 + row_h + (5.10 if row_h > 10.0 else 2.80))
        y_esc_above = q(top_row_est + 1.40)
        for d in row:
            g_nets, sd_nets, nb_ord, sb_ord = _mos_sd_and_gates(d)
            info = _draw_mos_array_cand(
                b, d.name, d.mtype, x_cur, y_diff0, d.w, d.l, g_nets, sd_nets, nb_ord, sb_ord, min_bus_w=MIN_BUS_W
            )
            bx0, bx1 = float(info["bus_x0"]), float(info["bus_x1"])
            _reserve_mos_pins(info, y_esc_below, y_esc_above)
            x_cur = q(bx1 + DEV_GAP_X + 0.30)
            max_act_x = max(max_act_x, bx1)

        row_x1 = q(x_cur - DEV_GAP_X)
        b.draw_tap_bar_h("nsd", X_ACT0 - 1.0, row_x1 + 1.0, y_tap_s, height=0.70, pitch=1.80)
        nsd_taps.append((X_ACT0 - 1.0, row_x1 + 1.0, y_tap_s))
        top_row_y = q(y_diff0 + row_h + 2.80)
        pmos_north_pwr_ys.append(q(top_row_y + 1.00))
        if row_h > 10.0:
            y_tap_n = q(top_row_y + 1.10)
            b.draw_tap_bar_h("nsd", X_ACT0 - 1.0, row_x1 + 1.0, y_tap_n, height=0.70, pitch=1.80)
            nsd_taps.append((X_ACT0 - 1.0, row_x1 + 1.0, y_tap_n))
            top_row_y = q(y_tap_n + 1.20)
        for ei in range(12):
            m2_escape_ys.append(q(top_row_y + 1.40 + ei * 1.15))
        y_cursor = q(top_row_y + 16.00)

    pmos_top_y = q(y_cursor + 2.00)

    # STEP D: Dedicated MiM Capacitor Bay (East of active + routing zone)
    mim_groups: Dict[Tuple[str, str, float, float], List[MimDev]] = defaultdict(list)
    for c in circ.mim:
        mim_groups[(c.top, c.bot, c.w, c.l)].append(c)
    ordered_mims = sorted(
        mim_groups.items(),
        key=lambda kv: (-len(kv[1]) * kv[0][2] * kv[0][3], kv[0][0], kv[0][1]),
    )

    trunk_x0 = q(max_act_x + 4.0)
    mim_m2_x0 = q(trunk_x0 + trunk_bay_w + 4.0)
    mim_landing_x = q(mim_m2_x0 + 14.0)
    mim_x0 = q(mim_landing_x + 6.0)

    mim_max_h = max(pmos_top_y - 16.0, 220.0)
    mx = mim_x0
    my = 16.0
    col_max_x1 = mx
    mim_max_y = my
    mim_blocks: List[Tuple[str, str, Dict[str, object]]] = []
    mim_fillobs_boxes: List[Tuple[float, float, float, float]] = []
    active_fillobs_boxes: List[Tuple[float, float, float, float]] = []
    if tail_well_bbox is not None:
        active_fillobs_boxes.append(tail_well_bbox)

    for idx, ((top_net, bot_net, tw, tl), devs) in enumerate(ordered_mims):
        cols, rows = _choose_mim_grid(len(devs))
        bh = q(rows * tl + (rows - 1) * 2.00 + 1.20)
        if my > 16.0 and (my + bh > 16.0 + mim_max_h):
            mx = q(col_max_x1 + 4.00)
            my = 16.0
            col_max_x1 = mx
        minfo = b.draw_mim_array(f"mim_{idx}_{top_net}", q(mx + 0.60), q(my + 0.60), cols, rows, tw, tl, gap=2.00)
        mim_blocks.append((top_net, bot_net, minfo))
        bx0, by0, bx1, by1 = minfo["bot_bbox"]
        fbox = (q(bx0 - 1.0), q(by0 - 1.0), q(bx1 + 1.0), q(by1 + 1.0))
        # Keep 22/24 & 33/24 strictly clear of the horizontal DNW guard ring [nmos_top_y-6.0 .. nmos_top_y+2.0]
        # so Magic's obsactive rule never clips psd/nsd tap contacts; use BEOL metal-only FILLOBS there!
        if fbox[3] < nmos_top_y - 6.0 or fbox[1] > nmos_top_y + 2.0:
            mim_fillobs_boxes.append(fbox)
        else:
            active_fillobs_boxes.append(fbox)
        col_max_x1 = max(col_max_x1, float(minfo["x1"]))
        my = q(float(minfo["y1"]) + 4.00)
        mim_max_y = max(mim_max_y, float(minfo["y1"]))

    all_sig_nets = {t.net for t in terminals if t.net not in ("AVDD", "AVSS")}
    min_h_for_m4 = q(32.0 + south_breakout_h + north_breakout_h + len(all_sig_nets) * 1.60)
    mim_lane_h = max(pmos_top_y + north_breakout_h, mim_max_y + 12.0, 18.0 + len(mim_blocks) * 3.80 + 14.0)
    # Reserve extra m4 height slack on dense Support macro (H ~ 428 um <= 430 um budget!)
    H = q(max(pmos_top_y + north_breakout_h + (16.0 if not has_lna_cc_core else 8.0), mim_lane_h + 8.0, min_h_for_m4))
    print(f"[H_DEBUG {top_name}] nmos_top={nmos_top_y} pmos_top={pmos_top_y} mim_max_y={mim_max_y} min_m4={min_h_for_m4} n_nets={len(all_sig_nets)} -> H={H}")
    W = q(max(col_max_x1 + 10.0, mim_x0 + 20.0))

    MIM_M5_PITCH = 3.80
    used_mim_lanes: Set[int] = set()
    for forbid_y in (q(nmos_top_y - 4.4), q(nmos_top_y - 0.4)):
        for l_idx in range(0, int((H - 12.0) / MIM_M5_PITCH) + 1):
            ym5_c = q(18.0 + l_idx * MIM_M5_PITCH)
            if abs(ym5_c - forbid_y) < 3.0 or abs((ym5_c + 1.90) - forbid_y) < 3.0:
                used_mim_lanes.add(l_idx)

    for top_net, bot_net, minfo in mim_blocks:
        bx0, by0, bx1, by1 = minfo["bot_bbox"]
        tx0, ty0, tx1, ty1 = minfo["top_bbox"]
        in_lanes = [
            l_idx
            for l_idx in range(0, int((H - 16.0) / MIM_M5_PITCH) + 1)
            if (ty0 + 1.25 <= q(18.0 + l_idx * MIM_M5_PITCH) <= ty1 - 1.25) and (l_idx not in used_mim_lanes)
        ]
        if in_lanes:
            lane = in_lanes[len(in_lanes) // 2]
        else:
            pref_lane = max(0, int(round((float(minfo["cy"]) - 18.0) / MIM_M5_PITCH)))
            lane = next(
                l_idx
                for l_idx in sorted(range(0, int((H - 16.0) / MIM_M5_PITCH) + 1), key=lambda k: abs(k - pref_lane))
                if l_idx not in used_mim_lanes
            )
        used_mim_lanes.add(lane)
        y_m5 = q(18.0 + lane * MIM_M5_PITCH)
        y_m2 = q(y_m5 + 1.90)

        x_v5 = q(tx0 + 1.30)
        if ty0 + 1.15 <= y_m5 <= ty1 - 1.15:
            b.via_m4_m5(x_v5, y_m5)
            b.wire_h("m5", q(mim_landing_x + 2.2), x_v5, y_m5, w=2.10)
        else:
            t_vy = q((ty0 + ty1) / 2.0)
            b.via_m4_m5(x_v5, t_vy)
            # Extend both L-corner arms by +-1.05 um so corner is flush >=2.10 um (0 met5.1 / MR_met5.WID.1!)
            b.wire_v("m5", x_v5, q(min(t_vy, y_m5) - 1.05), q(max(t_vy, y_m5) + 1.05), w=2.10)
            b.wire_h("m5", q(mim_landing_x + 2.2), q(x_v5 + 1.05), y_m5, w=2.10)

        lx_m5 = q(mim_landing_x + 2.2)
        lx_m4 = q(mim_landing_x + 0.2)
        lx_m3 = q(mim_landing_x - 1.4)
        b.via_m4_m5(lx_m5, y_m5)
        b.wire_h("m4", lx_m4, lx_m5, y_m5, w=0.80)
        b.via_m3_m4(lx_m4, y_m5)
        b.wire_h("m3", lx_m3, lx_m4, y_m5, w=0.80)
        b.via_m2_m3(lx_m3, y_m5)
        b.wire_h("m2", q(mim_m2_x0 + 0.4), lx_m3, y_m5, w=0.64)
        terminals.append(TerminalPin(net=top_net, y=y_m5, x_min=q(mim_m2_x0 + 0.8), x_max=q(mim_landing_x - 2.8)))

        x_v2 = q(bx0 - 0.60)
        if by0 + 0.70 <= y_m2 <= by1 - 0.70:
            b.rect("m3", x_v2 - 0.35, y_m2 - 0.40, bx0 + 0.40, y_m2 + 0.40)
            b.via_m2_m3(x_v2, y_m2)
            b.wire_h("m2", q(mim_m2_x0 + 0.4), x_v2, y_m2, w=0.64)
        else:
            b_vy = q((by0 + by1) / 2.0)
            b.rect("m3", x_v2 - 0.35, b_vy - 0.40, bx0 + 0.40, b_vy + 0.40)
            b.via_m2_m3(x_v2, b_vy)
            b.wire_v("m2", x_v2, b_vy, y_m2, w=0.64)
            b.wire_h("m2", q(mim_m2_x0 + 0.4), x_v2, y_m2, w=0.64)
        terminals.append(TerminalPin(net=bot_net, y=y_m2, x_min=q(mim_m2_x0 + 0.8), x_max=q(mim_landing_x - 2.8)))

    # STEP E: Triple-Well Deep N-Well + Double Guard Ring + Perimeter Power Grid
    if tail_well_bbox is None:
        b.draw_dnw_double_guard_ring(W, H, nmos_top_y, pmos_x_ranges=[(3.8, q(max_act_x + 4.0))])
    else:
        b.draw_dnw_double_guard_ring(W, H, nmos_top_y, pmos_x_ranges=[])
        b.rect("nwell", 3.8, pmos_y0_well, q(max_act_x + 4.0), H - 3.8)

    for rx in (2.4, q(W - 2.4)):
        b.wire_v("m2", rx, 2.0, H - 2.0, w=1.40)
        b.wire_v("m3", rx, 2.0, H - 2.0, w=1.40)
        cy = 4.0
        while cy <= H - 4.0:
            b.via_m1_m2(rx, cy)
            # Avoid via2.2 spacing collisions with corner rails and nsd_taps on West AVDD rail!
            clear_corner = abs(cy - 2.4) >= 1.20 and abs(cy - (H - 2.4)) >= 1.20
            clear_taps = (rx != 2.4) or all(abs(cy - tyc) >= 1.20 for _, _, tyc in nsd_taps)
            if clear_corner and clear_taps:
                b.via_m2_m3(rx, cy)
            cy = q(cy + 8.0)
    for ry in (2.4, q(H - 2.4)):
        b.wire_h("m2", 2.0, W - 2.0, ry, w=1.40)
        cx = 4.0
        while cx <= W - 4.0:
            b.via_m1_m2(cx, ry)
            cx = q(cx + 12.0)
        b.via_m2_m3(2.4, ry)
        b.via_m2_m3(q(W - 2.4), ry)

    for ry in (6.4, q(nmos_top_y - 4.4)):
        b.wire_h("m2", 6.0, W - 6.0, ry, w=1.20)
        cx = 8.0
        while cx <= W - 8.0:
            b.via_m1_m2(cx, ry)
            cx = q(cx + 12.0)
    b.wire_v("m2", 6.4, 6.0, nmos_top_y - 4.0, w=1.20)
    b.wire_v("m3", 6.4, 6.0, H - 6.0, w=1.40)
    cy = 8.0
    while cy <= nmos_top_y - 6.0:
        b.via_m1_m2(6.4, cy)
        if all(abs(cy - tyc) >= 1.20 for _, _, tyc in psd_taps):
            b.via_m2_m3(6.4, cy)
        cy = q(cy + 8.0)
    b.wire_h("m2", 2.4, W - 2.4, q(nmos_top_y - 0.4), w=0.80)
    b.via_m1_m2(2.4, q(nmos_top_y - 0.4))
    b.via_m1_m2(q(W - 2.4), q(nmos_top_y - 0.4))

    for tx0, _, tyc in psd_taps:
        b.wire_h("m2", 6.4, tx0 + 0.60, tyc, w=0.50)
        b.via_m1_m2(q(tx0 + 0.40), tyc)
        b.via_m2_m3(6.4, tyc)

    for tx0, _, tyc in nsd_taps:
        b.wire_h("m2", 2.4, tx0 + 0.60, tyc, w=0.50)
        b.via_m1_m2(q(tx0 + 0.40), tyc)
        b.via_m2_m3(2.4, tyc)

    y_avss_m4 = 9.60
    y_avdd_m4 = q(H - 6.40)
    b.wire_h("m4", 6.4, mim_landing_x - 2.0, y_avss_m4, w=1.20)
    b.via_m3_m4(6.4, y_avss_m4)
    b.wire_h("m4", 2.4, mim_landing_x - 2.0, y_avdd_m4, w=1.20)
    b.via_m3_m4(2.4, y_avdd_m4)

    # STEP F: Deterministic Interval-Packed Orthogonal Router
    max_m3_k = int(math.floor((mim_landing_x - 2.60 - X_M3_0) / M3_PITCH))
    m3_tbl = IntervalTable(clearance=1.40)
    for kc, y0_r, y1_r, rnet in reserved_m3_stubs:
        if 0 <= kc <= max_m3_k and m3_tbl.can_place(kc, y0_r, y1_r, rnet):
            m3_tbl.add(kc, y0_r, y1_r, rnet)

    Y_M4_0 = 12.80
    M4_PITCH = 1.60
    max_m4_t = int(math.floor((H - 9.60 - Y_M4_0) / M4_PITCH))
    m4_tbl = IntervalTable(clearance=1.40)

    for ei in range(6):
        ey_s = q(12.00 + ei * 1.20)
        if ey_s < 14.5 + south_breakout_h - 1.5:
            m2_escape_ys.append(ey_s)
        ey_n = q(pmos_top_y + 2.00 + ei * 1.20)
        if ey_n < H - 10.0:
            m2_escape_ys.append(ey_n)
    m2_escape_ys = sorted(set(m2_escape_ys))
    m2_esc_tbl = IntervalTable(clearance=1.10)

    south_ports = [p for p in circ.ports if port_sides.get(p, "S") == "S" and p not in ("AVDD", "AVSS")]
    north_ports = [p for p in circ.ports if port_sides.get(p, "S") == "N" and p not in ("AVDD", "AVSS")]

    def _place_edge_ports(plist: List[str], side: str) -> None:
        if not plist:
            return
        usable_cols = max_m3_k - 8
        step = max(2, min(port_col_step, usable_cols // max(1, len(plist))))
        for idx, pname in enumerate(plist):
            k_col = 4 + idx * step
            assert k_col <= max_m3_k - 2, f"Port {pname} exceeds m3 columns"
            xc = q(X_M3_0 + k_col * M3_PITCH)
            pdir = port_directions.get(pname, "inout")
            if side == "S":
                b.add_port(pname, "m3", xc - 0.40, 0.00, xc + 0.40, 1.40, pdir, "signal")
                m3_tbl.add(k_col, 0.00, 12.80, pname)
                terminals.append(TerminalPin(net=pname, y=1.00, x_min=xc, x_max=xc, layer="m3", fixed_x=xc))
            else:
                b.add_port(pname, "m3", xc - 0.40, H - 1.40, xc + 0.40, H, pdir, "signal")
                m3_tbl.add(k_col, q(H - 12.80), H, pname)
                terminals.append(TerminalPin(net=pname, y=q(H - 1.00), x_min=xc, x_max=xc, layer="m3", fixed_x=xc))

    _place_edge_ports(south_ports, "S")
    _place_edge_ports(north_ports, "N")

    b.add_port("AVDD", "m4", 1.20, 0.00, 3.80, 3.20, "inout", "power")
    b.via_m3_m4(2.40, 2.40)
    b.add_port("AVSS", "m4", 5.20, 0.00, 7.80, 3.20, "inout", "ground")
    b.wire_v("m4", 6.40, 2.00, y_avss_m4, w=1.40)
    b.via_m3_m4(6.40, y_avss_m4)

    net_terms: Dict[str, List[TerminalPin]] = defaultdict(list)
    for t in terminals:
        net_terms[t.net].append(t)

    def _choose_col(t: TerminalPin, y_lo: float, y_hi: float) -> Optional[int]:
        if t.fixed_x is not None:
            k_pref = max(0, min(max_m3_k, int(round((t.fixed_x - X_M3_0) / M3_PITCH))))
            if m3_tbl.can_place(k_pref, y_lo, y_hi, t.net):
                return k_pref
            if t.layer == "m2":
                for dk in range(1, 12):
                    for cand in (k_pref + dk, k_pref - dk):
                        if 0 <= cand <= max_m3_k and m3_tbl.can_place(cand, y_lo, y_hi, t.net):
                            return cand
            return None
        k0 = max(0, int(math.ceil((t.x_min - X_M3_0) / M3_PITCH)))
        k1 = min(max_m3_k, int(math.floor((t.x_max - X_M3_0) / M3_PITCH)))
        if k1 < k0:
            k0 = k1 = max(0, min(max_m3_k, int(round(((t.x_min + t.x_max) / 2.0 - X_M3_0) / M3_PITCH))))
        mid = (k0 + k1) // 2
        for k in sorted(range(k0, k1 + 1), key=lambda c: abs(c - mid)):
            if m3_tbl.can_place(k, y_lo, y_hi, t.net):
                return k
        return None

    pre_power_rails: Dict[str, List[Tuple[int, float]]] = {
        "AVSS": [(-1, y_avss_m4)],
        "AVDD": [(-1, y_avdd_m4)],
    }
    for pwr_net, y_cands, west_x in (
        ("AVSS", [t[2] for t in psd_taps] + nmos_north_pwr_ys, 6.4),
        ("AVDD", [t[2] for t in nsd_taps] + pmos_north_pwr_ys, 2.4),
    ):
        seen_t: Set[int] = set()
        for tyc in y_cands:
            t_idx = max(0, min(max_m4_t, int(round((tyc - Y_M4_0) / M4_PITCH))))
            if t_idx in seen_t:
                continue
            ry = q(Y_M4_0 + t_idx * M4_PITCH)
            if m4_tbl.can_place(t_idx, west_x, mim_landing_x - 2.0, pwr_net):
                m4_tbl.add(t_idx, west_x, mim_landing_x - 2.0, pwr_net)
                b.wire_h("m4", west_x, mim_landing_x - 2.0, ry, w=0.80)
                b.via_m3_m4(west_x, ry)
                pre_power_rails[pwr_net].append((t_idx, ry))
                seen_t.add(t_idx)

    for pwr_net in ("AVSS", "AVDD"):
        aux_tracks = pre_power_rails[pwr_net]
        for term in net_terms.get(pwr_net, []):
            placed = False
            for _, ry in sorted(aux_tracks, key=lambda it: abs(it[1] - term.y)):
                k = _choose_col(term, min(term.y, ry), max(term.y, ry))
                if k is not None:
                    xc = q(X_M3_0 + k * M3_PITCH)
                    m3_tbl.add(k, min(term.y, ry), max(term.y, ry), pwr_net)
                    if term.layer == "m2":
                        if term.fixed_x is not None:
                            b.wire_h("m2", min(xc, term.fixed_x) - 0.32, max(xc, term.fixed_x) + 0.32, term.y, w=0.64)
                        b.via_m2_m3(xc, term.y)
                    b.wire_v("m3", xc, min(term.y, ry) - 0.40, max(term.y, ry) + 0.40, w=0.80)
                    b.via_m3_m4(xc, ry)
                    placed = True
                    break
            if not placed:
                raise RuntimeError(f"[{top_name}] Could not route power pin {pwr_net} at y={term.y}")

    net_min_gate_area: Dict[str, float] = {}
    net_has_diff: Dict[str, bool] = defaultdict(bool)
    for m_dev in circ.mos:
        ga = m_dev.w * m_dev.l * m_dev.m
        if m_dev.g not in net_min_gate_area or ga < net_min_gate_area[m_dev.g]:
            net_min_gate_area[m_dev.g] = ga
        net_has_diff[m_dev.d] = True
        net_has_diff[m_dev.s] = True

    port_set = set(circ.ports)
    sig_nets = [n for n in net_terms.keys() if n not in ("AVDD", "AVSS")]
    sig_nets.sort(
        key=lambda n: (
            0 if n in port_set else (1 if (not has_lna_cc_core and 0.0 < net_min_gate_area.get(n, 0.0) <= 0.6 and len(net_terms[n]) <= 4) else 2),
            -len(net_terms[n]),
            min((t.x_max - t.x_min) for t in net_terms[n]),
            n,
        )
    )

    def _find_pin_route(term: TerminalPin, y_m4: float, net: str) -> Optional[Tuple[str, object]]:
        k_dir = _choose_col(term, min(term.y, y_m4), max(term.y, y_m4))
        if k_dir is not None:
            return ("direct", k_dir)
        if term.layer != "m2" and term.fixed_x is not None:
            cand_k_locs = [max(0, min(max_m3_k, int(round((term.fixed_x - X_M3_0) / M3_PITCH))))]
        else:
            k0 = max(0, int(math.ceil((term.x_min - X_M3_0) / M3_PITCH)))
            k1 = min(max_m3_k, int(math.floor((term.x_max - X_M3_0) / M3_PITCH)))
            if k1 < k0:
                k0 = k1 = max(0, min(max_m3_k, int(round(((term.x_min + term.x_max) / 2.0 - X_M3_0) / M3_PITCH))))
            cand_k_locs = list(range(k0, k1 + 1))

        esc_order = sorted(range(len(m2_escape_ys)), key=lambda i: abs(m2_escape_ys[i] - term.y))[:36]
        k_esc_max = int(math.floor((mim_m2_x0 - 2.0 - X_M3_0) / M3_PITCH))
        for ei in esc_order:
            y_esc = m2_escape_ys[ei]
            k_loc = next((kl for kl in cand_k_locs if m3_tbl.can_place(kl, min(term.y, y_esc), max(term.y, y_esc), net)), None)
            if k_loc is None:
                continue
            x_loc = q(X_M3_0 + k_loc * M3_PITCH)
            for dk in range(1, max_m3_k + 1):
                dirs = (k_loc - dk, k_loc + dk) if 0.0 < net_min_gate_area.get(net, 0.0) <= 0.8 else (k_loc + dk, k_loc - dk)
                for k_far in dirs:
                    if not (1 <= k_far <= k_esc_max):
                        continue
                    x_far = q(X_M3_0 + k_far * M3_PITCH)
                    if not m2_esc_tbl.can_place(ei, min(x_loc, x_far), max(x_loc, x_far), net):
                        continue
                    if m3_tbl.can_place(k_far, min(y_esc, y_m4), max(y_esc, y_m4), net):
                        return ("escape", (k_loc, ei, y_esc, k_far))
        return None

    pending_m3_segs: List[Tuple[float, float, float, str, Tuple[float, ...]]] = []

    def _emit_m3_seg_post(x_col: float, y0: float, y1: float, net: str, avoid_ys: Sequence[float] = ()) -> None:
        """Post-routing m3 drawer: inserts 1.6 um vertical m4 antenna jumper(s) ONLY on
        small-gate nets whose unbroken m3 exceeds 150*min_A_gate (0 routing congestion!)."""
        ylo, yhi = min(y0, y1), max(y0, y1)
        g_min = net_min_gate_area.get(net, 0.0)
        max_len = 95.0 * g_min if g_min > 0.0 else 1e9
        if has_lna_cc_core or g_min <= 0.0 or (yhi - ylo) <= max_len:
            b.wire_v("m3", x_col, ylo - 0.40, yhi + 0.40, w=0.80)
            return
        n_breaks = max(1, int((yhi - ylo) // max(28.0, max_len * 0.75)))
        targets = [q(ylo + min(18.0, (yhi - ylo) * 0.25))] if n_breaks == 1 else [
            q(ylo + (yhi - ylo) * bi / (n_breaks + 1)) for bi in range(1, n_breaks + 1)
        ]
        breaks: List[Tuple[float, float]] = []
        for y_target in targets:
            t_pref = max(1, min(max_m4_t - 2, int(round((y_target - Y_M4_0) / M4_PITCH))))
            chosen_t: Optional[int] = None
            for dt in [0] + [s * d for d in range(1, 120) for s in (1, -1)]:
                tc = t_pref + dt
                if not (1 <= tc <= max_m4_t - 2):
                    continue
                ya = q(Y_M4_0 + tc * M4_PITCH)
                yb = q(Y_M4_0 + (tc + 1) * M4_PITCH)
                if not (ylo + 2.5 <= ya and yb <= yhi - 2.5):
                    continue
                if any(abs(ya - ay) < 2.5 or abs(yb - ay) < 2.5 for ay in avoid_ys):
                    continue
                if any(abs(ya - by0) < 5.0 for by0, _ in breaks):
                    continue
                if m4_tbl.can_place(tc, x_col - 0.05, x_col + 0.05, net) and m4_tbl.can_place(tc + 1, x_col - 0.05, x_col + 0.05, net):
                    chosen_t = tc
                    m4_tbl.add(tc, x_col - 0.05, x_col + 0.05, net)
                    m4_tbl.add(tc + 1, x_col - 0.05, x_col + 0.05, net)
                    break
            if chosen_t is not None:
                breaks.append((q(Y_M4_0 + chosen_t * M4_PITCH), q(Y_M4_0 + (chosen_t + 1) * M4_PITCH)))
        if not breaks:
            b.wire_v("m3", x_col, ylo - 0.40, yhi + 0.40, w=0.80)
            return
        breaks.sort()
        cur_y = ylo
        for ya, yb in breaks:
            b.wire_v("m3", x_col, cur_y - 0.40, ya + 0.40, w=0.80)
            b.via_m3_m4(x_col, ya)
            b.wire_v("m4", x_col, ya - 0.40, yb + 0.40, w=0.80)
            b.via_m3_m4(x_col, yb)
            cur_y = yb
        b.wire_v("m3", x_col, cur_y - 0.40, yhi + 0.40, w=0.80)

    def _draw_m3_seg_ant_safe(x_col: float, y0: float, y1: float, net: str, avoid_ys: Sequence[float] = ()) -> None:
        pending_m3_segs.append((x_col, y0, y1, net, tuple(avoid_ys)))

    def _commit_pin_plan(term: TerminalPin, plan: Tuple[str, object], y_m4: float, net: str) -> float:
        mode, data = plan
        if mode == "direct":
            k_col = data
            xc = q(X_M3_0 + k_col * M3_PITCH)
            m3_tbl.add(k_col, min(term.y, y_m4), max(term.y, y_m4), net)
            if term.layer == "m2":
                if term.fixed_x is not None:
                    b.wire_h("m2", min(xc, term.fixed_x) - 0.32, max(xc, term.fixed_x) + 0.32, term.y, w=0.64)
                b.via_m2_m3(xc, term.y)
            _draw_m3_seg_ant_safe(xc, term.y, y_m4, net, avoid_ys=(term.y, y_m4))
            b.via_m3_m4(xc, y_m4)
            return xc
        k_loc, ei, y_esc, k_far = data
        x_loc = q(X_M3_0 + k_loc * M3_PITCH)
        x_far = q(X_M3_0 + k_far * M3_PITCH)
        m3_tbl.add(k_loc, min(term.y, y_esc), max(term.y, y_esc), net)
        if term.layer == "m2":
            if term.fixed_x is not None:
                b.wire_h("m2", min(x_loc, term.fixed_x) - 0.32, max(x_loc, term.fixed_x) + 0.32, term.y, w=0.64)
            b.via_m2_m3(x_loc, term.y)
        b.wire_v("m3", x_loc, min(term.y, y_esc) - 0.40, max(term.y, y_esc) + 0.40, w=0.80)
        b.via_m2_m3(x_loc, y_esc)
        m2_esc_tbl.add(ei, min(x_loc, x_far), max(x_loc, x_far), net)
        b.wire_h("m2", x_loc, x_far, y_esc, w=0.64)
        b.via_m2_m3(x_far, y_esc)
        m3_tbl.add(k_far, min(y_esc, y_m4), max(y_esc, y_m4), net)
        _draw_m3_seg_ant_safe(x_far, y_esc, y_m4, net, avoid_ys=(y_esc, y_m4))
        b.via_m3_m4(x_far, y_m4)
        return x_far

    m5_ant_jumpers: List[Tuple[float, float, float, float]] = []

    def _draw_m4_seg_ant_safe(x_lo: float, x_hi: float, y_m4: float, pin_xs: Sequence[float], net: str) -> None:
        """Draw horizontal m4 wire; ONLY on diffusion-free nets (ports / RC nodes without
        drain/source diode protection!), isolate gate pins with an m5 jumper placed right
        next to the pin so the gate sees <15 um of m4 during etching (ratio <60 << 400)."""
        if x_hi <= x_lo + 0.05:
            return
        g_area = net_min_gate_area.get(net, 0.0)
        # Driver drain/source diffusions already discharge m4 plasma -> NEVER cut driver-protected nets!
        if has_lna_cc_core or net_has_diff.get(net, False) or g_area <= 0.0 or (x_hi - x_lo) <= 120.0 * g_area:
            b.wire_h("m4", x_lo, x_hi, y_m4, w=0.60)
            return

        # Place an m5 jumper ~5 um away from each long gap (> 60*g_area) between consecutive pins!
        uniq_xs = sorted(set(round(px, 2) for px in pin_xs))
        max_j_x = q(mim_landing_x - 4.5)
        breaks: List[float] = []
        for a, c in zip(uniq_xs[:-1], uniq_xs[1:]):
            if (c - a) <= 50.0 * g_area:
                continue
            # Put jumper right near the gate side (within 4..10 um of `a` and/or `c` if inside active region!)
            cand_targets = [q(a + 4.5)]
            if (c - a) > 120.0 * g_area and c <= max_j_x:
                cand_targets.append(q(c - 4.5))
            for x_target in cand_targets:
                chosen_xj: Optional[float] = None
                for dx in [0.0] + [s * d for d in range(1, 20) for s in (1.0, -1.0)]:
                    xc = q(x_target + dx)
                    if not (a + 3.0 <= xc <= min(c - 3.0, max_j_x)):
                        continue
                    if any(abs(xc - px) < 2.80 for px in uniq_xs):
                        continue
                    if any(abs(xc - bx) < 7.0 for bx in breaks):
                        continue
                    bx0, by0, bx1, by1 = q(xc - 2.40), q(y_m4 - 1.05), q(xc + 2.40), q(y_m4 + 1.05)
                    ok_m5 = all(
                        bx1 + 1.80 <= ox0 or bx0 - 1.80 >= ox1 or by1 + 1.80 <= oy0 or by0 - 1.80 >= oy1
                        for ox0, oy0, ox1, oy1 in m5_ant_jumpers
                    )
                    if ok_m5:
                        chosen_xj = xc
                        m5_ant_jumpers.append((bx0, by0, bx1, by1))
                        break
                if chosen_xj is not None:
                    breaks.append(chosen_xj)

        if not breaks:
            b.wire_h("m4", x_lo, x_hi, y_m4, w=0.60)
            return

        breaks.sort()
        cur_x = x_lo
        for xj in breaks:
            xl_v = q(xj - 1.35)
            xr_v = q(xj + 1.35)
            b.wire_h("m4", cur_x, xl_v, y_m4, w=0.60)
            for vx in (xl_v, xr_v):
                b.rect("m4", vx - 0.62, y_m4 - 0.62, vx + 0.62, y_m4 + 0.62)
                b.rect("via4", vx - 0.60, y_m4 - 0.60, vx + 0.60, y_m4 + 0.60)
            b.wire_h("m5", q(xl_v - 1.05), q(xr_v + 1.05), y_m4, w=2.10)
            cur_x = xr_v
        b.wire_h("m4", cur_x, x_hi, y_m4, w=0.60)

    def _draw_m3_bridge_ant_safe(x_br: float, y_lo: float, y_hi: float, net: str, avoid_ys: Sequence[float]) -> None:
        _draw_m3_seg_ant_safe(x_br, y_lo, y_hi, net, avoid_ys=avoid_ys)

    routed_nets = 0
    for net in sig_nets:
        ts = net_terms[net]
        if len(ts) < 2:
            continue
        sorted_ts = sorted(ts, key=lambda t: t.y)
        clusters: List[List[TerminalPin]] = []
        for term in sorted_ts:
            if clusters and (term.y - clusters[-1][0].y) <= 72.0:
                clusters[-1].append(term)
            else:
                clusters.append([term])

        if len(clusters) == 1:
            ys = [t.y for t in sorted_ts]
            y_med = ys[len(ys) // 2]
            t_pref = max(0, min(max_m4_t, int(round((y_med - Y_M4_0) / M4_PITCH))))
            chosen_t: Optional[int] = None
            chosen_plans: List[Tuple[str, object]] = []
            for t_idx in sorted(range(0, max_m4_t + 1), key=lambda t: abs(t - t_pref)):
                y_m4 = q(Y_M4_0 + t_idx * M4_PITCH)
                plans_tmp: List[Tuple[str, object]] = []
                xs_m4: List[float] = []
                ok = True
                for term in sorted_ts:
                    plan = _find_pin_route(term, y_m4, net)
                    if plan is None:
                        ok = False
                        break
                    plans_tmp.append(plan)
                    k_m4 = plan[1] if plan[0] == "direct" else plan[1][3]
                    xs_m4.append(q(X_M3_0 + k_m4 * M3_PITCH))
                if ok and m4_tbl.can_place(t_idx, min(xs_m4), max(xs_m4), net):
                    chosen_t = t_idx
                    chosen_plans = plans_tmp
                    break
            if chosen_t is None:
                raise RuntimeError(f"[{top_name}] Could not route signal net '{net}'")
            y_m4 = q(Y_M4_0 + chosen_t * M4_PITCH)
            xs_final = [_commit_pin_plan(term, plan, y_m4, net) for term, plan in zip(sorted_ts, chosen_plans)]
            x_lo, x_hi = min(xs_final), max(xs_final)
            m4_tbl.add(chosen_t, x_lo, x_hi, net)
            _draw_m4_seg_ant_safe(x_lo, x_hi, y_m4, xs_final, net)
        else:
            x_avg = sum((t.x_min + t.x_max) / 2.0 for t in sorted_ts) / len(sorted_ts)
            k_avg = max(1, min(max_m3_k, int(round((x_avg - X_M3_0) / M3_PITCH))))
            k_w_max = int(math.floor((X_ACT0 - 2.0 - X_M3_0) / M3_PITCH))
            k_e_0 = int(math.ceil((trunk_x0 - X_M3_0) / M3_PITCH))
            k_e_1 = int(math.floor((mim_m2_x0 - 2.0 - X_M3_0) / M3_PITCH))
            pure_bay_ks = sorted(list(range(1, k_w_max + 1)) + list(range(k_e_0, k_e_1 + 1)), key=lambda k: abs(k - k_avg))
            other_ks = sorted([k for k in range(k_w_max + 1, k_e_0)], key=lambda k: abs(k - k_avg))
            chosen_br: Optional[int] = None
            cl_assigned: List[Tuple[int, float, List[Tuple[TerminalPin, Tuple[str, object]]], List[float]]] = []
            for kb in pure_bay_ks + other_ks:
                xb = q(X_M3_0 + kb * M3_PITCH)
                if not m3_tbl.can_place(kb, sorted_ts[0].y, sorted_ts[-1].y, net):
                    continue
                tmp_assigned: List[Tuple[int, float, List[Tuple[TerminalPin, Tuple[str, object]]], List[float]]] = []
                used_cl_t: Set[int] = set()
                ok_br = True
                for cl in clusters:
                    y_mid = (cl[0].y + cl[-1].y) / 2.0
                    t_pref = max(0, min(max_m4_t, int(round((y_mid - Y_M4_0) / M4_PITCH))))
                    found = False
                    for t_idx in sorted(range(0, max_m4_t + 1), key=lambda t: abs(t - t_pref)):
                        if t_idx in used_cl_t:
                            continue
                        y_m4 = q(Y_M4_0 + t_idx * M4_PITCH)
                        plans_cl: List[Tuple[TerminalPin, Tuple[str, object]]] = []
                        xs_cl: List[float] = []
                        ok = True
                        for term in cl:
                            plan = _find_pin_route(term, y_m4, net)
                            if plan is None:
                                ok = False
                                break
                            k_m4 = plan[1] if plan[0] == "direct" else plan[1][3]
                            if k_m4 == kb:
                                ok = False
                                break
                            plans_cl.append((term, plan))
                            xs_cl.append(q(X_M3_0 + k_m4 * M3_PITCH))
                        if ok and m4_tbl.can_place(t_idx, min(xs_cl + [xb]), max(xs_cl + [xb]), net):
                            used_cl_t.add(t_idx)
                            tmp_assigned.append((t_idx, y_m4, plans_cl, xs_cl))
                            found = True
                            break
                    if not found:
                        ok_br = False
                        break
                if ok_br:
                    y_br_lo = min(c[1] for c in tmp_assigned)
                    y_br_hi = max(c[1] for c in tmp_assigned)
                    if m3_tbl.can_place(kb, y_br_lo, y_br_hi, net):
                        chosen_br = kb
                        cl_assigned = tmp_assigned
                        break
            if chosen_br is None:
                raise RuntimeError(f"[{top_name}] Could not find m4-to-m4 m3 bridge for net '{net}'")
            y_br_lo = min(c[1] for c in cl_assigned)
            y_br_hi = max(c[1] for c in cl_assigned)
            x_br = q(X_M3_0 + chosen_br * M3_PITCH)
            m3_tbl.add(chosen_br, y_br_lo, y_br_hi, net)
            cl_ys = [c[1] for c in cl_assigned]
            for t_idx, y_m4, plans_cl, _ in cl_assigned:
                xs_c = [_commit_pin_plan(term, plan, y_m4, net) for term, plan in plans_cl] + [x_br]
                m4_tbl.add(t_idx, min(xs_c), max(xs_c), net)
                _draw_m4_seg_ant_safe(min(xs_c), max(xs_c), y_m4, xs_c, net)
                b.via_m3_m4(x_br, y_m4)
            _draw_m3_bridge_ant_safe(x_br, y_br_lo, y_br_hi, net, cl_ys)
        routed_nets += 1

    # Emit all deferred m3 vertical segments post-routing with antenna breaks where needed
    for x_col, y0_s, y1_s, s_net, av_ys in pending_m3_segs:
        _emit_m3_seg_post(x_col, y0_s, y1_s, s_net, av_ys)

    out_dir.mkdir(parents=True, exist_ok=True)
    for stale in out_dir.glob("*.mag"):
        stale.unlink()
    tcl_path = out_dir / f"build_{top_name}.tcl"
    tcl_path.write_text(b.build_tcl(), encoding="utf-8")

    pdk = pdk_root or find_pdk_root()
    magic_bin = find_tool("magic")
    res = subprocess.run(
        [magic_bin, "-dnull", "-noconsole", "-rcfile", str(pdk / "libs.tech" / "magic" / "sky130A.magicrc"), tcl_path.name],
        cwd=out_dir,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Magic failed building {top_name}:\n{res.stdout}\n{res.stderr}")

    built_gds = out_dir / f"{top_name}.gds"
    assert built_gds.is_file(), f"Expected GDS not produced: {built_gds}"
    gds_out_path.parent.mkdir(parents=True, exist_ok=True)
    gds_out_path.write_bytes(built_gds.read_bytes())

    # Inject targeted FILLOBS*: FEOL+BEOL over MiM bays, BEOL-only over matched LNA diff-pair!
    _inject_targeted_fillobs(gds_out_path, top_name, mim_fillobs_boxes, active_fillobs_boxes)

    sha256 = hashlib.sha256(gds_out_path.read_bytes()).hexdigest()
    meta = {
        "cell_name": top_name,
        "width_um": W,
        "height_um": H,
        "nmos_top_y_um": nmos_top_y,
        "mim_x0_um": mim_x0,
        "mim_fillobs_boxes_um": [list(bx) for bx in mim_fillobs_boxes],
        "active_metal_fillobs_boxes_um": [list(bx) for bx in active_fillobs_boxes],
        "fillobs_gds_layers_mim": [list(pair) for pair in FILLOBS_GDS_LAYERS_MIM],
        "fillobs_gds_layers_metal": [list(pair) for pair in FILLOBS_GDS_LAYERS_METAL],
        "device_counts": {
            "nmos": len(nmos_list),
            "pmos": len(pmos_std_list) + len(lna_dp_mos),
            "pmos_lvt": len(pmos_lvt_list),
            "uhr_0p69": len(uhr_devs),
            "xhr_1p41": len(xhr_devs),
            "mim_m3_1": len(circ.mim),
        },
        "routed_signal_nets": routed_nets,
        "m5_antenna_jumpers": len(m5_ant_jumpers),
        "sha256": sha256,
        "pins": b.pins,
    }
    (out_dir / f"{top_name}_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"[CAND BUILD OK] {top_name}: {W:.2f} x {H:.2f} um | devs={meta['device_counts']} | mim_fillobs={len(mim_fillobs_boxes)} act_fillobs={len(active_fillobs_boxes)} | m5_jmp={len(m5_ant_jumpers)} | sha256={sha256[:12]}")
    return meta


def build_candidate_support(out_dir: Path, gds_dir: Path, pdk_root: Optional[Path] = None) -> Dict[str, object]:
    sp_path = THIS_DIR / "sky130_analog_support_candidate_ref.sp"
    port_sides = {
        "VBG_IN": "N", "IBIAS_AFE": "N", "IBIAS_BGR": "N", "LDO_VOUT": "N",
        "SAR_EN_OUT": "N", "SAR_RSTN_OUT": "N", "SAR_VALID_IN": "N",
        **{f"BGR_TRIM_OH{i}": "N" for i in range(16)},
        "BIAS_EN": "S",
        **{f"BIAS_TRIM{i}": "S" for i in range(4)},
        **{f"BGR_TRIM{i}": "S" for i in range(4)},
        "LDO_EN": "S",
        **{f"LDO_TRIM{i}": "S" for i in range(4)},
        "ADC_EN": "S", "ADC_START": "S", "POR_OK": "S", "BGR_OK": "S",
    }
    port_dirs = {
        "VBG_IN": "input", "BIAS_EN": "input", "LDO_EN": "input", "ADC_EN": "input",
        "ADC_START": "input", "SAR_VALID_IN": "input",
        **{f"BIAS_TRIM{i}": "input" for i in range(4)},
        **{f"BGR_TRIM{i}": "input" for i in range(4)},
        **{f"LDO_TRIM{i}": "input" for i in range(4)},
        "IBIAS_AFE": "output", "IBIAS_BGR": "output", "LDO_VOUT": "output",
        "POR_OK": "output", "BGR_OK": "output", "SAR_EN_OUT": "output", "SAR_RSTN_OUT": "output",
        **{f"BGR_TRIM_OH{i}": "output" for i in range(16)},
    }
    return build_candidate_macro(
        sp_path=sp_path,
        top_name="sky130_analog_support_macro",
        port_sides=port_sides,
        port_directions=port_dirs,
        row_max_w=288.0,
        has_lna_cc_core=False,
        out_dir=out_dir / "support",
        gds_out_path=gds_dir / "sky130_analog_support_macro.gds",
        port_col_step=8,
        trunk_bay_w=110.0,
        x_act0=64.0,
        pdk_root=pdk_root,
    )


def build_candidate_afe(out_dir: Path, gds_dir: Path, pdk_root: Optional[Path] = None) -> Dict[str, object]:
    sp_path = THIS_DIR / "sky130_biopotential_afe_candidate_ref.sp"
    port_sides = {
        "VINP_PAD": "N", "VINN_PAD": "N", "VCAL_IN": "N", "RLD_OUT": "N",
        "VCM_OUT": "N", "AFE_OUT": "N", "PGA_OUT_MON": "N", "IBIAS": "N",
        "AFE_EN": "S", "PGA_GAIN_SEL": "S", "RLD_EN": "S", "AFE_BYPASS": "S",
        "AFE_BYPASS_N": "S", "CAL_MUX_SEL0": "S", "CAL_MUX_SEL1": "S",
        "CLIP_FLAG": "S", "LEAD_OFF_FLAG": "S",
    }
    port_dirs = {
        "VINP_PAD": "input", "VINN_PAD": "input", "VCAL_IN": "input", "IBIAS": "input",
        "AFE_EN": "input", "PGA_GAIN_SEL": "input", "RLD_EN": "input",
        "AFE_BYPASS": "input", "AFE_BYPASS_N": "input",
        "CAL_MUX_SEL0": "input", "CAL_MUX_SEL1": "input",
        "RLD_OUT": "output", "VCM_OUT": "output", "AFE_OUT": "output",
        "PGA_OUT_MON": "output", "CLIP_FLAG": "output", "LEAD_OFF_FLAG": "output",
    }
    return build_candidate_macro(
        sp_path=sp_path,
        top_name="sky130_biopotential_afe_macro",
        port_sides=port_sides,
        port_directions=port_dirs,
        row_max_w=362.0,
        has_lna_cc_core=True,
        out_dir=out_dir / "afe",
        gds_out_path=gds_dir / "sky130_biopotential_afe_macro.gds",
        port_col_step=8,
        trunk_bay_w=112.0,
        pdk_root=pdk_root,
    )


def _draw_esd_clamp_inline(
    b: ExplicitMagicBuilder,
    tag: str,
    x0: float,
    y0: float,
) -> Dict[str, Tuple[float, float]]:
    """
    Draw one proven SKY130A dual-rail ESD clamp cell inline at `(x0, y0)` (14 x 23 um):
      - `sky130_fd_pr__diode_pw2nd_05v5` (10 x 6 um = 60 um^2, perim 32 um): AVSS -> PAD
      - `sky130_fd_pr__diode_pd2nw_05v5` (10 x 6 um = 60 um^2, perim 32 um): PAD -> AVDD
    Returns exact `(x, y)` connection points for `pad` (m2), `vss` (m1/m2), and `vdd` (m1/m2).
    """
    b.comment(f"ESD Dual-Rail Clamp {tag} @ ({x0:.2f}, {y0:.2f})")
    # Lower diode (pwell/vssa1 -> ndiode/PAD) + adjacent vssa1 psd tap bar
    b.draw_tap_bar_h("psd", q(x0 + 1.0), q(x0 + 13.0), q(y0 + 1.4), height=0.80, pitch=1.60)
    b.rect("ndiode", q(x0 + 2.0), q(y0 + 3.0), q(x0 + 12.0), q(y0 + 9.0))
    b.rect("li1", q(x0 + 2.15), q(y0 + 3.15), q(x0 + 11.85), q(y0 + 8.85))
    b.rect("m1", q(x0 + 2.15), q(y0 + 3.15), q(x0 + 11.85), q(y0 + 8.85))
    cx = q(x0 + 2.60)
    while cx <= x0 + 11.40 + 1e-6:
        cy = q(y0 + 3.60)
        while cy <= y0 + 8.40 + 1e-6:
            b.rect("ndic", cx - 0.09, cy - 0.09, cx + 0.08, cy + 0.08)
            b.rect("mcon", cx - 0.09, cy - 0.09, cx + 0.08, cy + 0.08)
            cy = q(cy + 0.80)
        cx = q(cx + 0.80)

    # Upper diode (pdiode/PAD -> nwell/vdda1) + adjacent vdda1 nsd tap bar
    b.rect("nwell", q(x0 + 1.0), q(y0 + 11.5), q(x0 + 13.0), q(y0 + 22.5))
    b.rect("pdiode", q(x0 + 2.0), q(y0 + 12.5), q(x0 + 12.0), q(y0 + 18.5))
    b.rect("li1", q(x0 + 2.15), q(y0 + 12.65), q(x0 + 11.85), q(y0 + 18.35))
    b.rect("m1", q(x0 + 2.15), q(y0 + 12.65), q(x0 + 11.85), q(y0 + 18.35))
    cx = q(x0 + 2.60)
    while cx <= x0 + 11.40 + 1e-6:
        cy = q(y0 + 13.10)
        while cy <= y0 + 17.90 + 1e-6:
            b.rect("pdic", cx - 0.09, cy - 0.09, cx + 0.08, cy + 0.08)
            b.rect("mcon", cx - 0.09, cy - 0.09, cx + 0.08, cy + 0.08)
            cy = q(cy + 0.80)
        cx = q(cx + 0.80)
    b.draw_tap_bar_h("nsd", q(x0 + 1.5), q(x0 + 12.5), q(y0 + 20.5), height=0.80, pitch=1.60)

    # PAD spine on m1 + m2 bridging ndiode cathode & pdiode anode
    px = q(x0 + 7.0)
    py = q(y0 + 10.7)
    b.wire_v("m1", px, q(y0 + 3.5), q(y0 + 18.0), w=2.00)
    b.via_m1_m2(px, q(y0 + 6.0), cols=2, rows=2)
    b.via_m1_m2(px, q(y0 + 15.5), cols=2, rows=2)
    b.wire_v("m2", px, q(y0 + 5.5), q(y0 + 16.0), w=1.40)

    # Power tap via pads on west side of tap bars
    vss_pt = (q(x0 + 2.2), q(y0 + 1.4))
    vdd_pt = (q(x0 + 2.2), q(y0 + 20.5))
    b.via_m1_m2(*vss_pt, cols=2, rows=1)
    b.via_m1_m2(*vdd_pt, cols=2, rows=1)
    return {"pad": (px, py), "vss": vss_pt, "vdd": vdd_pt}


def _read_gds_pins(gds_path: Path, cell_name: str, ox: float, oy: float) -> Dict[str, Tuple[float, float, int]]:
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
                if name not in out or info.layer > out[name][2]:
                    out[name] = (px, py, info.layer)
    return out


def emit_candidate_top_ref_spice(out_path: Path) -> None:
    """Emit golden top-level LVS reference SPICE for candidate `sky130_analog_subsystem_top`
    including all 11 dual-rail SKY130A ESD clamps (22 diodes) and 3 series poly resistors."""
    afe_ref = (THIS_DIR / "sky130_biopotential_afe_candidate_ref.sp").resolve()
    sup_ref = (THIS_DIR / "sky130_analog_support_candidate_ref.sp").resolve()
    bgr_ref = (REPO_ROOT / "asic/third_party/sky130_cw_bandgap/netlist/schematic/bandgap.sch.spice").resolve()
    sar_ref = (REPO_ROOT / "asic/third_party/sky130_cw_sar_10b/netlist/layout/sar_10b.lay.spice").resolve()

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
    esd_pads = [
        "afe_in_p", "afe_in_n", "vbg_ref_out", "afe_rld_out", "afe_vcm_buf",
        "afe_cal_in", "afe_pga_out_mon", "afe_lpf_out_mon", "afe_ibias_ext",
        "afe_bypass_p", "ldo_vout_mon",
    ]
    esd_lines = [
        "* 6. On-Chip Dual-Rail SKY130A ESD Clamps on ALL 11 North io_analog[0..10] Pins",
        "*    Physical geometry: 10 x 6 um (60 um^2, perim 32 um) per diode.",
        "*    Note: area=6e+13, perim=3.2e+07 match Magic `ext2spice lvs` sky130A.tech",
        "*    (`a=area*1E12 p=perim*1E6`) convention; SPICE sims normalize by 1e-12/1e-6.",
    ]
    for idx, pname in enumerate(esd_pads):
        esd_lines.append(f"Xesd_dn_{idx} vssa1 {pname} sky130_fd_pr__diode_pw2nd_05v5 area=6e+13 perim=3.2e+07")
        esd_lines.append(f"Xesd_up_{idx} {pname} vdda1 sky130_fd_pr__diode_pd2nw_05v5 area=6e+13 perim=3.2e+07")

    sp = f"""* ==============================================================================
* File: asic/layout/l1_analog/sky130_analog_subsystem_candidate_ref.sp
* Wave 3 Closure Candidate Top-Level LVS Reference for `sky130_analog_subsystem_top`
*   Matches exact 54-pin contract of `asic/rtl/user_analog_project_wrapper.v`.
*   100% Transistor-Level SKY130A Integration (ZERO behavioral blocks):
*     - u_afe: sky130_biopotential_afe_macro (Wave 3 candidate, Vth-tracked pseudo-R)
*     - u_sup: sky130_analog_support_macro   (Wave 3 candidate, 5 P0s + SAR B2B fixed)
*     - u_bgr: bandgap                       (sky130_cw_bandgap 1.205V)
*     - u_sar: sar_10b                       (sky130_cw_sar_10b 1.8V 10-bit SAR ADC)
*     - ESD:   11x dual-rail SKY130A clamps (22x 60 um^2 diodes) + 3x ~200 Ohm poly-R
* ==============================================================================

.include "{rel_afe}"
.include "{rel_sup}"
.include "{rel_bgr}"
.include "{rel_sar}"

.subckt sky130_analog_subsystem_top {" ".join(ports)}

* 1. Biopotential AFE Macro (sensitive input gates isolated behind ~200 Ohm ESD poly-R)
Xu_afe vdda1 vssa1 afe_in_p_int afe_in_n_int afe_cal_in_int afe_rld_out afe_vcm_buf afe_lpf_out_mon
+ afe_pga_out_mon afe_ibias_ext afe_en pga_gain_sel rld_en afe_bypass afe_bypass_n
+ cal_mux_sel[0] cal_mux_sel[1] clip_flag lead_off_flag sky130_biopotential_afe_macro

* 2. Analog Support Macro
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

* 5. Poly Tie-Lo for LSBs adc_data[1:0], Bypass Probe Tap, & 3x ESD Series Poly Resistors (~200 Ohm)
Xtie_d0     adc_data[0]  vssa1           vssa1 sky130_fd_pr__res_high_po_1p41 l=1.0
Xtie_d1     adc_data[1]  vssa1           vssa1 sky130_fd_pr__res_high_po_1p41 l=1.0
Xtap_byp    afe_bypass_p afe_lpf_out_mon vssa1 sky130_fd_pr__res_high_po_1p41 l=1.0
Xesd_r_inp  afe_in_p     afe_in_p_int    vssa1 sky130_fd_pr__res_high_po_1p41 l=1.0
Xesd_r_inn  afe_in_n     afe_in_n_int    vssa1 sky130_fd_pr__res_high_po_1p41 l=1.0
Xesd_r_cal  afe_cal_in   afe_cal_in_int  vssa1 sky130_fd_pr__res_high_po_1p41 l=1.0

{chr(10).join(esd_lines)}

.ends sky130_analog_subsystem_top
"""
    out_path.write_text(sp, encoding="utf-8")
    print(f"[CAND REF OK] Wrote {out_path}")


def build_candidate_top(out_dir: Path, gds_dir: Path, pdk_root: Optional[Path] = None) -> Dict[str, object]:
    """Assemble candidate `sky130_analog_subsystem_top.gds` with 11 ESD clamps + 3 series poly-R."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for stale in out_dir.glob("*.mag"):
        stale.unlink()

    afe_gds = gds_dir / "sky130_biopotential_afe_macro.gds"
    sup_gds = gds_dir / "sky130_analog_support_macro.gds"
    bgr_gds = REPO_ROOT / "asic/third_party/sky130_cw_bandgap/gds/bandgap.gds"
    sar_gds = REPO_ROOT / "asic/third_party/sky130_cw_sar_10b/gds/sar_10b.gds"

    # Verify sub-macro bounding boxes fit strictly inside reserved corridors
    for path, cname, ox, oy, max_x, max_y in (
        (afe_gds, "sky130_biopotential_afe_macro", AFE_OX, AFE_OY, 776.0, 590.5),
        (sup_gds, "sky130_analog_support_macro", SUP_OX, SUP_OY, 1358.5, 452.0),
    ):
        ly_c = pya.Layout()
        ly_c.read(str(path))
        bb = ly_c.cell(cname).dbbox()
        print(f"[CHECK BBOX] {cname}: {bb.width():.2f} x {bb.height():.2f} um -> placed [{ox:.1f}..{ox+bb.right:.1f}, {oy:.1f}..{oy+bb.top:.1f}]")
        assert ox + bb.right <= max_x, f"{cname} exceeds X budget: {ox+bb.right:.2f} > {max_x}"
        assert oy + bb.top <= max_y, f"{cname} exceeds Y budget: {oy+bb.top:.2f} > {max_y}"

    afe_pins = _read_gds_pins(afe_gds, "sky130_biopotential_afe_macro", AFE_OX, AFE_OY)
    sup_pins = _read_gds_pins(sup_gds, "sky130_analog_support_macro", SUP_OX, SUP_OY)
    bgr_pins = _read_gds_pins(bgr_gds, "bandgap", BGR_OX, BGR_OY)
    sar_pins = _read_gds_pins(sar_gds, "sar_10b", SAR_OX, SAR_OY)

    b = ExplicitMagicBuilder("sky130_analog_subsystem_top_route", [])

    # 1. Outer Continuous Double Guard Ring (identical to baseline)
    b.comment("Outer Continuous Double Guard Ring (vdda1 outer N-well/N+ + vssa1 inner P+)")
    b.rect("nwell", 1.0, 1.0, W_TOP - 1.0, 3.8)
    b.rect("nwell", 1.0, H_TOP - 3.8, W_TOP - 1.0, H_TOP - 1.0)
    b.rect("nwell", 1.0, 1.0, 3.8, H_TOP - 1.0)
    b.rect("nwell", W_TOP - 3.8, 1.0, W_TOP - 1.0, H_TOP - 1.0)
    b.draw_tap_bar_h("nsd", 2.0, W_TOP - 2.0, 2.4, height=0.80, pitch=2.4)
    b.draw_tap_bar_h("nsd", 2.0, W_TOP - 2.0, H_TOP - 2.4, height=0.80, pitch=2.4)
    b.draw_tap_bar_v("nsd", 2.4, 2.0, H_TOP - 2.0, width=0.80, pitch=2.4)
    b.draw_tap_bar_v("nsd", W_TOP - 2.4, 2.0, H_TOP - 2.0, width=0.80, pitch=2.4)
    b.draw_tap_bar_h("psd", 6.0, W_TOP - 6.0, 6.4, height=0.80, pitch=2.4)
    b.draw_tap_bar_h("psd", 6.0, W_TOP - 6.0, H_TOP - 6.4, height=0.80, pitch=2.4)
    b.draw_tap_bar_v("psd", 6.4, 6.0, H_TOP - 6.0, width=0.80, pitch=2.4)
    b.draw_tap_bar_v("psd", W_TOP - 6.4, 6.0, H_TOP - 6.0, width=0.80, pitch=2.4)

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

    b.add_port("vdda1", "m4", 1.20, 0.00, 4.40, 4.00, "inout", "power")
    b.wire_v("m4", 2.40, 2.00, Y_VDD_S, w=2.20)
    b.via_m3_m4(2.40, 2.40)
    b.add_port("vssa1", "m4", 5.20, 0.00, 8.40, 4.00, "inout", "ground")
    b.via_m3_m4(6.40, 3.00, cols=2, rows=1)
    b.wire_v("m3", 6.40, 2.40, Y_VSS_S + 0.80, w=1.40)

    # 2. Power Connections to All 4 Sub-Macros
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

    # SAR ADC power connections
    b.wire_h("m5", 1398.95, 1410.0, 244.88, w=2.10)
    b.wire_h("m5", 1398.95, 1410.0, 357.96, w=2.10)
    b.wire_v("m5", 1400.0, 232.95, 359.01, w=2.10)
    b.via_m4_m5(1400.0, 234.0)
    b.wire_v("m4", 1400.0, 17.80, 234.0, w=1.60)
    b.via_m3_m4(1400.0, 18.20, cols=2, rows=1)
    b.wire_v("m3", 1400.0, Y_VDD_S - 0.60, 18.60, w=1.60)
    b.via_m3_m4(1400.0, Y_VDD_S, cols=2, rows=1)

    b.wire_h("m5", 1392.95, 1410.0, 223.04, w=2.10)
    b.wire_h("m5", 1392.95, 1410.0, 379.80, w=2.10)
    b.wire_v("m5", 1394.0, 196.95, 380.85, w=2.10)
    b.via_m4_m5(1394.0, 198.0)
    b.wire_v("m4", 1394.0, Y_VSS_S, 198.0, w=1.60)

    b.wire_h("m5", 1934.0, 1943.05, 244.88, w=2.10)
    b.wire_h("m5", 1934.0, 1943.05, 357.63, w=2.10)
    b.wire_v("m5", 1942.0, 243.83, 369.05, w=2.10)
    b.via_m4_m5(1942.0, 368.0)
    b.wire_v("m4", 1942.0, 368.0, 592.20, w=1.60)
    b.via_m3_m4(1942.0, 591.80, cols=2, rows=1)
    b.wire_v("m3", 1942.0, 591.40, Y_VDD_N + 0.60, w=1.60)
    b.via_m3_m4(1942.0, Y_VDD_N, cols=2, rows=1)

    b.wire_h("m5", 1934.0, 1949.05, 223.04, w=2.10)
    b.wire_h("m5", 1934.0, 1949.05, 379.47, w=2.10)
    b.wire_v("m5", 1948.0, 221.99, 419.05, w=2.10)
    b.via_m4_m5(1948.0, 418.0)
    b.wire_v("m4", 1948.0, 418.0, Y_VSS_N, w=1.60)

    # 3. Direct South-Edge Pass-Through Ports for u_afe & u_sup
    afe_south_map = [
        ("AFE_EN", "afe_en", "input"), ("PGA_GAIN_SEL", "pga_gain_sel", "input"),
        ("RLD_EN", "rld_en", "input"), ("AFE_BYPASS", "afe_bypass", "input"),
        ("AFE_BYPASS_N", "afe_bypass_n", "input"), ("CAL_MUX_SEL0", "cal_mux_sel[0]", "input"),
        ("CAL_MUX_SEL1", "cal_mux_sel[1]", "input"), ("CLIP_FLAG", "clip_flag", "output"),
        ("LEAD_OFF_FLAG", "lead_off_flag", "output"),
    ]
    for sub_p, top_p, pdir in afe_south_map:
        px, py, _ = afe_pins[sub_p]
        px = q(px)
        b.add_port(top_p, "m3", px - 0.40, 0.00, px + 0.40, 1.40, pdir, "signal")
        b.wire_v("m3", px, 0.60, q(py + 0.60), w=0.80)

    sup_south_map = [
        ("BIAS_EN", "bias_en", "input"),
        ("BIAS_TRIM0", "bias_trim[0]", "input"), ("BIAS_TRIM1", "bias_trim[1]", "input"),
        ("BIAS_TRIM2", "bias_trim[2]", "input"), ("BIAS_TRIM3", "bias_trim[3]", "input"),
        ("BGR_TRIM0", "bgr_trim[0]", "input"), ("BGR_TRIM1", "bgr_trim[1]", "input"),
        ("BGR_TRIM2", "bgr_trim[2]", "input"), ("BGR_TRIM3", "bgr_trim[3]", "input"),
        ("LDO_EN", "ldo_en", "input"),
        ("LDO_TRIM0", "ldo_trim[0]", "input"), ("LDO_TRIM1", "ldo_trim[1]", "input"),
        ("LDO_TRIM2", "ldo_trim[2]", "input"), ("LDO_TRIM3", "ldo_trim[3]", "input"),
        ("ADC_EN", "adc_en", "input"), ("ADC_START", "adc_start", "input"),
        ("POR_OK", "por_ok", "output"), ("BGR_OK", "bgr_ok", "output"),
    ]
    for sub_p, top_p, pdir in sup_south_map:
        px, py, _ = sup_pins[sub_p]
        px = q(px)
        b.add_port(top_p, "m3", px - 0.40, 0.00, px + 0.40, 1.40, pdir, "signal")
        b.wire_v("m3", px, 0.60, q(py + 0.60), w=0.80)

    # 4. North-Edge Analog Ports for u_afe (exact same pin X coordinates!)
    #    - 5 non-input ports route straight up on m3 to y=H_TOP (ESD taps off their m3 column!)
    #    - 3 sensitive input ports (afe_in_p, afe_in_n, afe_cal_in) route through dedicated
    #      ~200 Ohm series poly-R (`xhr_1p41 l=1.0`) in open Bay 1 (x=804..936, y=500..570)
    #      between the ESD-protected pad port and u_afe pin!
    afe_north_direct = [
        ("RLD_OUT", "afe_rld_out", "output"),
        ("VCM_OUT", "afe_vcm_buf", "output"),
        ("AFE_OUT", "afe_lpf_out_mon", "output"),
        ("PGA_OUT_MON", "afe_pga_out_mon", "output"),
        ("IBIAS", "afe_ibias_ext", "inout"),
    ]
    north_port_x: Dict[str, float] = {}
    for sub_p, top_p, pdir in afe_north_direct:
        px, py, _ = afe_pins[sub_p]
        px = q(px)
        north_port_x[top_p] = px
        b.add_port(top_p, "m3", px - 0.40, H_TOP - 1.40, px + 0.40, H_TOP, pdir, "signal")
        b.wire_v("m3", px, q(py - 0.60), H_TOP - 0.60, w=0.80)

    # 3 sensitive inputs: top port stub at y=602.6..610.0 (exact same X!), u_afe pin stub ends at y=589.x!
    # They connect cleanly via dedicated m4 tracks to their series poly-R + ESD clamp in open Bay 1!
    afe_series_inputs = [
        ("VINP_PAD", "afe_in_p", "input", 603.20, 588.20),
        ("VINN_PAD", "afe_in_n", "input", 605.00, 586.40),
        ("VCAL_IN", "afe_cal_in", "input", 606.80, 584.60),
    ]
    # Note: u_afe top edge must be <= 583.0 um so y=584.6/586.4/588.2 are strictly north of u_afe!
    # If u_afe top > 583.0, use y_int tracks above 603 or check exact u_afe top dynamically below!
    afe_top_abs = max(py for _, (_, py, _) in afe_pins.items())
    # Use clean m4 corridor strictly NORTH of Y_VDD_N (y=601.4 is VCM_OUT; y=603.0..608.6 has 3 tracks!)
    # Wait: put pad-side tracks on m4 at y=603.4, 605.2, 607.0 (going east to Bay 1 ESD cells),
    # and internal-AFE-side tracks on m5 at y=596.0, 600.0, 604.0 (zero crossing with m4 power/signal!)!
    for sub_p, top_p, pdir, _, _ in afe_series_inputs:
        px, _, _ = afe_pins[sub_p]
        px = q(px)
        north_port_x[top_p] = px
        b.add_port(top_p, "m3", px - 0.40, H_TOP - 1.40, px + 0.40, H_TOP, pdir, "signal")

    # 5. Inter-Macro Explicit Corridor Routing (identical proven coordinates!)
    #    Note: support candidate height may be slightly taller than 419 um -> dynamically derive y_sup_top!
    sup_top_abs = max(py for _, (_, py, _) in sup_pins.items())
    assert sup_top_abs <= 452.0, f"Support macro too tall ({sup_top_abs:.2f} > 452.0)!"

    # Compact 1.40 um pitch m4 tracks in [453.2 .. 486.4] (gap=0.80 >> 0.30 m4.2)
    y_val_bus = 452.60
    for i in range(16):
        sx, sy, _ = sup_pins[f"BGR_TRIM_OH{i}"]
        bx, by, _ = bgr_pins[f"trim[{i}]"]
        sx, sy, bx_q = q(sx), q(sy), q(bx)
        y_bot_m4 = q(454.20 + i * 1.40)        # 454.20 .. 475.20
        x_east_m3 = q(1210.00 + i * 1.80)
        y_top_m4 = q(565.00 + i * 1.60)
        b.wire_v("m3", sx, q(sy - 0.50), q(y_bot_m4 + 0.40), w=0.80)
        b.via_m3_m4(sx, y_bot_m4)
        b.wire_h("m4", min(sx, x_east_m3), max(sx, x_east_m3), y_bot_m4, w=0.60)
        b.via_m3_m4(x_east_m3, y_bot_m4)
        b.wire_v("m3", x_east_m3, q(y_bot_m4 - 0.40), q(y_top_m4 + 0.40), w=0.80)
        b.via_m3_m4(x_east_m3, y_top_m4)
        b.wire_h("m4", min(bx_q, x_east_m3), max(bx_q, x_east_m3), y_top_m4, w=0.60)
        b.via_m3_m4_compact(bx_q, y_top_m4)
        b.wire_v("m3", bx_q, q(by - 0.35), q(y_top_m4 + 0.15), w=0.34)

    sx_ib, sy_ib, _ = sup_pins["IBIAS_BGR"]
    bx_ib, by_ib, _ = bgr_pins["bias"]
    sx_ib, sy_ib, bx_ib, by_ib = q(sx_ib), q(sy_ib), q(bx_ib), q(by_ib)
    b.wire_v("m3", sx_ib, q(sy_ib - 0.50), 477.40, w=0.80)
    b.via_m3_m4(sx_ib, 477.00)
    b.wire_h("m4", min(sx_ib, 948.00), max(sx_ib, 948.00), 477.00, w=0.80)
    b.via_m3_m4(948.00, 477.00)
    b.wire_v("m3", 948.00, 476.60, q(by_ib + 0.40), w=0.80)
    b.via_m3_m4(948.00, by_ib)
    b.wire_h("m4", 948.00, q(bx_ib + 0.60), by_ib, w=0.80)

    sx_bg, sy_bg, _ = sup_pins["VBG_IN"]
    bx_bg, by_bg, _ = bgr_pins["vbg"]
    sx_bg, sy_bg, bx_bg, by_bg = q(sx_bg), q(sy_bg), q(bx_bg), q(by_bg)
    north_port_x["vbg_ref_out"] = bx_bg
    b.wire_v("m2", bx_bg, q(by_bg - 0.30), 563.80, w=0.64)
    b.via_m2_m3(bx_bg, 563.40)
    b.add_port("vbg_ref_out", "m3", bx_bg - 0.40, H_TOP - 1.40, bx_bg + 0.40, H_TOP, "output", "signal")
    b.wire_v("m3", bx_bg, 563.00, H_TOP - 0.60, w=0.80)
    b.via_m3_m4(bx_bg, 591.40)
    b.wire_h("m4", bx_bg, 1244.0, 591.40, w=0.80)
    b.via_m3_m4(1244.0, 591.40)
    b.wire_v("m3", 1244.0, 478.40, 591.80, w=0.80)
    b.via_m3_m4(1244.0, 478.80)
    b.wire_h("m4", min(sx_bg, 1244.0), max(sx_bg, 1244.0), 478.80, w=0.80)
    b.via_m3_m4(sx_bg, 478.80)
    b.wire_v("m3", sx_bg, q(sy_bg - 0.50), 479.20, w=0.80)

    sx_ldo, sy_ldo, _ = sup_pins["LDO_VOUT"]
    sx_ldo, sy_ldo = q(sx_ldo), q(sy_ldo)
    x_ldo_m3 = 1250.00
    north_port_x["ldo_vout_mon"] = x_ldo_m3
    b.wire_v("m3", sx_ldo, q(sy_ldo - 0.50), 481.20, w=0.80)
    b.via_m3_m4(sx_ldo, 480.80)
    b.wire_h("m4", min(sx_ldo, x_ldo_m3), max(sx_ldo, x_ldo_m3), 480.80, w=1.20)
    b.via_m3_m4(x_ldo_m3, 480.80)
    b.wire_v("m3", x_ldo_m3, 480.40, H_TOP - 0.60, w=1.20)
    b.add_port("ldo_vout_mon", "m3", x_ldo_m3 - 0.60, H_TOP - 1.40, x_ldo_m3 + 0.60, H_TOP, "output", "signal")

    sx_ia, sy_ia, _ = sup_pins["IBIAS_AFE"]
    ax_ia, _, _ = afe_pins["IBIAS"]
    sx_ia, sy_ia, ax_ia = q(sx_ia), q(sy_ia), q(ax_ia)
    b.wire_v("m3", sx_ia, q(sy_ia - 0.50), 483.20, w=0.80)
    b.via_m3_m4(sx_ia, 482.80)
    b.wire_h("m4", 780.00, sx_ia, 482.80, w=0.80)
    b.via_m3_m4(780.00, 482.80)
    b.wire_v("m3", 780.00, 482.40, 591.80, w=0.80)
    b.via_m3_m4(780.00, 591.40)
    b.wire_h("m4", ax_ia, 780.00, 591.40, w=0.80)
    b.via_m3_m4(ax_ia, 591.40)

    # 6. AFE -> SAR analog path
    ax_out, _, _ = afe_pins["AFE_OUT"]
    ax_vcm, _, _ = afe_pins["VCM_OUT"]
    ax_out, ax_vcm = q(ax_out), q(ax_vcm)
    vx_p, vy_p, _ = sar_pins["vinp"]
    vx_n, vy_n, _ = sar_pins["vinn"]
    vx_p, vy_p, vx_n, vy_n = q(vx_p), q(vy_p), q(vx_n), q(vy_n)

    y_afe_m4 = 593.20
    x_vinp_m3 = 1938.20
    b.via_m3_m4(ax_out, y_afe_m4)
    b.wire_h("m4", ax_out, x_vinp_m3, y_afe_m4, w=0.80)
    b.via_m3_m4(x_vinp_m3, y_afe_m4)
    b.wire_v("m3", x_vinp_m3, q(vy_p - 0.40), q(y_afe_m4 + 0.40), w=0.80)
    b.wire_h("m3", q(vx_p - 0.50), q(x_vinp_m3 + 0.40), vy_p, w=0.80)

    y_vcm_m4 = 601.40
    x_vinn_m3 = 1939.80
    b.via_m3_m4(ax_vcm, y_vcm_m4)
    b.wire_h("m4", ax_vcm, x_vinn_m3, y_vcm_m4, w=0.80)
    b.via_m3_m4(x_vinn_m3, y_vcm_m4)
    b.wire_v("m3", x_vinn_m3, q(vy_n - 0.40), q(y_vcm_m4 + 0.40), w=0.80)
    b.wire_h("m3", q(vx_n - 0.50), q(x_vinn_m3 + 0.40), vy_n, w=0.80)

    # 7. SAR West-Edge Digital Fanout + Support Handshake + South Ports
    sar_west_order = [
        "rstn", "clk", "en", "cal", "valid",
        "result0", "result1", "result2", "result3", "result4",
        "result5", "result6", "result7", "result8", "result9",
    ]
    sar_fan_x: Dict[str, Tuple[float, float]] = {}
    for idx, spn in enumerate(sar_west_order):
        px, py, _ = sar_pins[spn]
        py_q = q(py)
        if spn == "clk":
            xf_c = 1405.00
            b.wire_h("m3", q(xf_c - 0.15), q(px + 0.45), py_q, w=0.30)
            b.via_m3_m4_compact(xf_c, py_q)
            sar_fan_x[spn] = (xf_c, py_q)
            continue
        if spn == "en":
            xf_e = 1404.00
            b.wire_h("m3", q(xf_e - 0.15), q(px + 0.45), py_q, w=0.30)
            b.via_m3_m4_compact(xf_e, py_q)
            sar_fan_x[spn] = (xf_e, py_q)
            continue
        xf = q(1388.00 - idx * 2.00)
        b.wire_h("m3", q(xf - 0.15), q(px + 0.45), py_q, w=0.30)
        b.via_m3_m4_compact(xf, py_q)
        sar_fan_x[spn] = (xf, py_q)

    xf_cal, yf_cal = sar_fan_x["cal"]
    b.wire_v("m4", xf_cal, Y_VSS_S, yf_cal, w=0.80)

    for sar_p, sup_p, y_bus_free in (("rstn", "SAR_RSTN_OUT", 484.60), ("en", "SAR_EN_OUT", 486.40)):
        xf, yf = sar_fan_x[sar_p]
        sx, sy, _ = sup_pins[sup_p]
        sx, sy = q(sx), q(sy)
        if sar_p == "en":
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

    xf_val, yf_val = sar_fan_x["valid"]
    sx_val, sy_val, _ = sup_pins["SAR_VALID_IN"]
    sx_val, sy_val = q(sx_val), q(sy_val)
    b.wire_v("m4", xf_val, 30.00, y_val_bus, w=0.80)
    b.wire_h("m4", sx_val, xf_val, y_val_bus, w=0.80)
    b.via_m3_m4(sx_val, y_val_bus)
    b.wire_v("m3", sx_val, q(sy_val - 0.50), q(y_val_bus + 0.40), w=0.80)
    b.via_m3_m4(xf_val, 30.00)
    b.wire_v("m3", xf_val, 0.60, 30.40, w=0.80)
    b.add_port("adc_eoc", "m3", xf_val - 0.40, 0.00, xf_val + 0.40, 1.40, "output", "signal")

    xf_clk, yf_clk = sar_fan_x["clk"]
    b.wire_v("m4", xf_clk, 184.00, yf_clk, w=0.80)
    b.via_m4_m5(xf_clk, 184.00)
    b.wire_v("m5", xf_clk, 176.95, 185.05, w=2.10)
    b.via_m4_m5(xf_clk, 178.00)
    b.wire_v("m4", xf_clk, 30.00, 178.00, w=0.80)
    b.via_m3_m4(xf_clk, 30.00)
    b.wire_v("m3", xf_clk, 0.60, 30.40, w=0.80)
    b.add_port("adc_clk", "m3", xf_clk - 0.40, 0.00, xf_clk + 0.40, 1.40, "input", "signal")

    for i in range(10):
        xf, yf = sar_fan_x[f"result{i}"]
        b.wire_v("m4", xf, 30.00, yf, w=0.80)
        b.via_m3_m4(xf, 30.00)
        b.wire_v("m3", xf, 0.60, 30.40, w=0.80)
        b.add_port(f"adc_data[{i + 2}]", "m3", xf - 0.40, 0.00, xf + 0.40, 1.40, "output", "signal")

    # 8. Poly Tie-Lo for adc_data[1:0] & Bypass Monitor Tap
    b.draw_tap_bar_h("psd", 1435.0, 1455.0, 46.0, height=0.80, pitch=2.0)
    b.via_m1_m2(1436.0, 46.0)
    b.via_m2_m3(1436.0, 46.0)
    b.wire_v("m3", 1436.0, Y_VSS_S - 0.40, 46.40, w=0.80)
    b.via_m3_m4(1436.0, Y_VSS_S)
    for idx_d, yr in ((0, 50.0), (1, 56.0)):
        rinfo = b.draw_xhr_1p41(1440.0, yr, 1.00)
        wx, wy = rinfo["west"]
        ex, ey = rinfo["east"]
        px_port = q(1418.0 + idx_d * 6.0)
        b.via_m2_m3(wx, wy)
        b.via_m3_m4(wx, wy)
        b.wire_h("m4", px_port, wx, wy, w=0.80)
        b.via_m3_m4(px_port, wy)
        b.wire_v("m3", px_port, 0.60, q(wy + 0.40), w=0.80)
        b.add_port(f"adc_data[{idx_d}]", "m3", px_port - 0.40, 0.00, px_port + 0.40, 1.40, "output", "signal")
        xe_vss = q(ex + 2.0 + idx_d * 2.0)
        b.wire_h("m2", ex, xe_vss, ey, w=0.64)
        b.via_m2_m3(xe_vss, ey)
        b.wire_v("m3", xe_vss, Y_VSS_S - 0.40, q(ey + 0.40), w=0.80)
        b.via_m3_m4(xe_vss, Y_VSS_S)

    b.draw_tap_bar_h("psd", 1435.0, 1455.0, 556.0, height=0.80, pitch=2.0)
    b.via_m1_m2(1436.0, 556.0)
    b.via_m2_m3(1436.0, 556.0)
    b.wire_v("m3", 1436.0, 555.60, Y_VSS_N + 0.40, w=0.80)
    b.via_m3_m4(1436.0, Y_VSS_N)
    r_byp = b.draw_xhr_1p41(1440.0, 560.0, 1.00)
    wx, wy = r_byp["west"]
    ex, ey = r_byp["east"]
    north_port_x["afe_bypass_p"] = q(wx)
    b.via_m2_m3(wx, wy)
    b.wire_v("m3", wx, q(wy - 0.40), H_TOP - 0.60, w=0.80)
    b.add_port("afe_bypass_p", "m3", wx - 0.40, H_TOP - 1.40, wx + 0.40, H_TOP, "output", "signal")
    b.via_m2_m3(ex, ey)
    b.wire_v("m3", ex, q(ey - 0.40), q(y_afe_m4 + 0.40), w=0.80)
    b.via_m3_m4(ex, y_afe_m4)

    # --------------------------------------------------------------------------
    # 9. ON-CHIP DUAL-RAIL SKY130A ESD BANK (ALL 11 io_analog[0..10] PINS + 3x SERIES POLY-R!)
    #    Placed cleanly in TWO completely open North bays with ZERO sub-macro overlap:
    #      - Bay 1 (West of u_bgr, x=804..938, y=496..556):
    #          3 ESD clamps + 3x 200 Ohm series poly-R for sensitive inputs (`afe_in_p`, `afe_in_n`, `afe_cal_in`)
    #          + 2 ESD clamps (`afe_rld_out`, `afe_pga_out_mon`) = 5 ESD cells!
    #      - Bay 2 (North of u_sar, x=1470..1830, y=496..556):
    #          6 ESD clamps (`afe_vcm_buf`, `afe_lpf_out_mon`, `afe_ibias_ext`,
    #                        `vbg_ref_out`, `ldo_vout_mon`, `afe_bypass_p`) = 6 ESD cells!
    #    Dedicated low-Z ESD power rails tie directly to Y_VDD_N (599.0) & Y_VSS_N (595.4)!
    # --------------------------------------------------------------------------
    b.comment("9. On-Chip SKY130A Dual-Rail ESD Clamp Bank (11 Pads + 3x 200-Ohm Series Poly-R)")
    # Bay 1 power straps: m2 horizontal bus at y=497.4 (vssa1) & y=516.5 (vdda1) -> m3 north to Y_VSS_N / Y_VDD_N!
    BAY1_Y = 496.00
    BAY2_Y = 496.00
    b.wire_h("m2", 802.0, 938.0, q(BAY1_Y + 1.4), w=1.40)
    b.wire_h("m2", 802.0, 938.0, q(BAY1_Y + 20.5), w=1.40)
    for px_pwr, py_pwr, y_rail in ((802.0, q(BAY1_Y + 1.4), Y_VSS_N), (938.0, q(BAY1_Y + 1.4), Y_VSS_N)):
        b.via_m2_m3(px_pwr, py_pwr)
        b.wire_v("m3", px_pwr, q(py_pwr - 0.5), q(y_rail + 0.6), w=1.40)
        b.via_m3_m4(px_pwr, y_rail, cols=2, rows=1)
    for px_pwr, py_pwr, y_rail in ((800.0, q(BAY1_Y + 20.5), Y_VDD_N), (940.0, q(BAY1_Y + 20.5), Y_VDD_N)):
        b.wire_h("m2", min(px_pwr, 802.0) if px_pwr < 802 else 938.0, max(px_pwr, 938.0) if px_pwr > 938 else 802.0, py_pwr, w=1.40)
        b.via_m2_m3(px_pwr, py_pwr)
        b.wire_v("m3", px_pwr, q(py_pwr - 0.5), q(y_rail + 0.6), w=1.40)
        b.via_m3_m4(px_pwr, y_rail, cols=2, rows=1)

    # Bay 2 power straps (x=1470..1760)
    b.wire_h("m2", 1470.0, 1760.0, q(BAY2_Y + 1.4), w=1.40)
    b.wire_h("m2", 1470.0, 1760.0, q(BAY2_Y + 20.5), w=1.40)
    for px_pwr in (1470.0, 1760.0):
        b.via_m2_m3(px_pwr, q(BAY2_Y + 1.4))
        b.wire_v("m3", px_pwr, q(BAY2_Y + 0.9), q(Y_VSS_N + 0.6), w=1.40)
        b.via_m3_m4(px_pwr, Y_VSS_N, cols=2, rows=1)
    for px_pwr in (1467.0, 1763.0):
        b.wire_h("m2", min(px_pwr, 1470.0) if px_pwr < 1470 else 1760.0, max(px_pwr, 1760.0) if px_pwr > 1760 else 1470.0, q(BAY2_Y + 20.5), w=1.40)
        b.via_m2_m3(px_pwr, q(BAY2_Y + 20.5))
        b.wire_v("m3", px_pwr, q(BAY2_Y + 20.0), q(Y_VDD_N + 0.6), w=1.40)
        b.via_m3_m4(px_pwr, Y_VDD_N, cols=2, rows=1)

    # Bay 1: 3 sensitive input ESD cells + 3x ~200 Ohm series poly-R + 2 direct AFE output ESD cells.
    #   ZERO-crossing pure-m4 / isolated-m5 track plan (verified against u_afe top=584.16 & Y_VDD_N=599.0):
    #     - Pad-side tracks (afe_in_p, afe_in_n, afe_cal_in, afe_rld_out): pure m4 strictly north of
    #       VCM_OUT (601.40) at y = 603.20, 604.80, 606.40, 608.00 (w=0.60, gap >= 0.80 um >> 0.30 m4.2).
    #     - Internal-AFE tracks (afe_in_p_int, afe_in_n_int, afe_cal_in_int): pure m4 strictly between
    #       u_afe top (584.16) and IBIAS_AFE (591.40) at y = 585.60, 587.20, 588.80 (x <= 875, >85 um west of u_bgr).
    #     - afe_pga_out_mon: isolated m5 @ y=591.00 from (106.8, 591.00) [11.2 um west of IBIAS_AFE] to
    #       Bay 1 ESD cell #5 (909.0, 591.00) [129 um east of IBIAS_AFE, 241 um west of vbg_ref_out].
    bay1_series = [
        ("afe_in_p", "VINP_PAD", 806.0, 603.20, 585.60, 526.0),
        ("afe_in_n", "VINN_PAD", 830.0, 604.80, 587.20, 534.0),
        ("afe_cal_in", "VCAL_IN", 854.0, 606.40, 588.80, 542.0),
    ]
    # Add psd substrate tap bar for the 3 Bay 1 series poly-R resistors
    b.draw_tap_bar_h("psd", 806.0, 880.0, 522.0, height=0.80, pitch=2.0)
    b.wire_h("m2", 802.0, 808.0, 522.0, w=0.80)
    b.via_m1_m2(807.0, 522.0)
    b.via_m2_m3(802.0, 522.0)

    for top_p, sub_p, ex0, y_pad_m4, y_int_m4, y_res in bay1_series:
        esd_pts = _draw_esd_clamp_inline(b, top_p, ex0, BAY1_Y)
        epx, epy = esd_pts["pad"]
        ax, ay, _ = afe_pins[sub_p]
        ax, ay = q(ax), q(ay)
        # Offset series poly-R +4.5 um from ex0 so rex = ex0+10.44 is 2.54 um east of epx=ex0+7.0 (0 m3.2!)
        rinfo = b.draw_xhr_1p41(q(ex0 + 4.5), y_res, 1.00)
        rwx, rwy = rinfo["west"]
        rex, rey = rinfo["east"]

        # 1) PAD side: top port (ax, 610) -> y_pad_m4 -> pure m4 east to epx -> m3 south to ESD PAD & R_WEST
        b.wire_v("m3", ax, q(y_pad_m4 - 0.40), H_TOP - 0.60, w=0.80)
        b.via_m3_m4(ax, y_pad_m4)
        b.wire_h("m4", ax, epx, y_pad_m4, w=0.60)
        b.via_m3_m4(epx, y_pad_m4)
        b.wire_v("m3", epx, q(epy - 0.40), q(y_pad_m4 + 0.40), w=1.00)
        b.via_m2_m3(epx, epy)
        b.wire_h("m2", min(rwx, epx) - 0.32, max(rwx, epx) + 0.32, rwy, w=0.64)
        b.via_m2_m3(epx, rwy)

        # 2) Internal AFE side: R_EAST (rex, rey) -> m3 north to y_int_m4 -> pure m4 west to ax -> u_afe pin
        b.via_m2_m3(rex, rey)
        b.wire_v("m3", rex, q(rey - 0.40), q(y_int_m4 + 0.40), w=0.80)
        b.via_m3_m4(rex, y_int_m4)
        b.wire_h("m4", ax, rex, y_int_m4, w=0.60)
        b.via_m3_m4(ax, y_int_m4)
        b.wire_v("m3", ax, q(ay - 0.60), q(y_int_m4 + 0.40), w=0.80)

    # Bay 1 ESD #4 (`afe_rld_out`): pure m4 @ y=608.00 strictly north of bay1_series pad tracks!
    esd_rld = _draw_esd_clamp_inline(b, "afe_rld_out", 878.0, BAY1_Y)
    epx, epy = esd_rld["pad"]
    px_rld = north_port_x["afe_rld_out"]
    y_rld_m4 = 608.00
    b.via_m3_m4(px_rld, y_rld_m4)
    b.wire_h("m4", px_rld, epx, y_rld_m4, w=0.60)
    b.via_m3_m4(epx, y_rld_m4)
    b.wire_v("m3", epx, q(epy - 0.40), q(y_rld_m4 + 0.40), w=1.00)
    b.via_m2_m3(epx, epy)

    # Bay 1 ESD #5 (`afe_pga_out_mon`): isolated m5 @ y=591.00 (both endpoints 100% clear on m4!)
    esd_pga = _draw_esd_clamp_inline(b, "afe_pga_out_mon", 902.0, BAY1_Y)
    epx, epy = esd_pga["pad"]
    px_pga = north_port_x["afe_pga_out_mon"]
    y_pga_m5 = 591.00
    b.via_m3_m4(px_pga, y_pga_m5)
    b.via_m4_m5(px_pga, y_pga_m5)
    b.wire_h("m5", q(px_pga - 1.05), q(epx + 1.05), y_pga_m5, w=2.10)
    b.via_m4_m5(epx, y_pga_m5)
    b.via_m3_m4(epx, y_pga_m5)
    b.wire_v("m3", epx, q(epy - 0.40), q(y_pga_m5 + 0.40), w=1.00)
    b.via_m2_m3(epx, epy)

    # Bay 2: 6 ESD cells (`afe_vcm_buf`, `afe_lpf_out_mon`, `afe_ibias_ext`, `vbg_ref_out`, `ldo_vout_mon`, `afe_bypass_p`)
    bay2_specs = [
        ("afe_lpf_out_mon", 1480.0, "m4_tap", None, y_afe_m4),
        ("afe_vcm_buf",     1510.0, "m4_tap", None, y_vcm_m4),
        ("vbg_ref_out",     1540.0, "m4_ext", 1244.0, 591.40),
        ("ldo_vout_mon",    1570.0, "m4_ext", x_ldo_m3, 589.40),
        ("afe_bypass_p",    1600.0, "m4_ext", north_port_x["afe_bypass_p"], 587.40),
        ("afe_ibias_ext",   1630.0, "m5_ext", 780.00, 580.00),
    ]
    for top_p, ex0, mode, src_x, y_bus in bay2_specs:
        esd_pts = _draw_esd_clamp_inline(b, top_p, ex0, BAY2_Y)
        epx, epy = esd_pts["pad"]
        if mode == "m4_tap":
            b.via_m3_m4(epx, y_bus)
            b.wire_v("m3", epx, q(epy - 0.40), q(y_bus + 0.40), w=1.00)
            b.via_m2_m3(epx, epy)
        elif mode == "m4_ext":
            b.via_m3_m4(src_x, y_bus)
            b.wire_h("m4", src_x, epx, y_bus, w=0.80)
            b.via_m3_m4(epx, y_bus)
            b.wire_v("m3", epx, q(epy - 0.40), q(y_bus + 0.40), w=1.00)
            b.via_m2_m3(epx, epy)
        elif mode == "m5_ext":
            b.via_m3_m4(src_x, y_bus)
            b.via_m4_m5(src_x, y_bus)
            b.wire_h("m5", q(src_x - 1.05), q(epx + 1.05), y_bus, w=2.10)
            b.via_m4_m5(epx, y_bus)
            b.via_m3_m4(epx, y_bus)
            b.wire_v("m3", epx, q(epy - 0.40), q(y_bus + 0.40), w=1.00)
            b.via_m2_m3(epx, epy)

    # 10. Emit Routing Shell via Magic, Then Assemble Bit-Exact Hierarchical Candidate Top GDS
    tcl_path = out_dir / "build_top_route.tcl"
    tcl_path.write_text(b.build_tcl(), encoding="utf-8")
    pdk = pdk_root or find_pdk_root()
    magic_bin = find_tool("magic")
    res = subprocess.run(
        [magic_bin, "-dnull", "-noconsole", "-rcfile", str(pdk / "libs.tech/magic/sky130A.magicrc"), tcl_path.name],
        cwd=out_dir,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Magic failed building candidate top routing shell:\n{res.stdout}\n{res.stderr}")

    route_gds = out_dir / "sky130_analog_subsystem_top_route.gds"
    assert route_gds.is_file(), f"Missing {route_gds}"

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

    ly_rt = pya.Layout()
    ly_rt.read(str(route_gds))
    rt_cell = ly_rt.cell("sky130_analog_subsystem_top_route")
    for li in ly_rt.layer_indices():
        info = ly_rt.get_info(li)
        dst_li = ly_top.layer(info.layer, info.datatype)
        top_cell.shapes(dst_li).insert(rt_cell.shapes(li))

    li_pr = ly_top.layer(235, 4)
    top_cell.shapes(li_pr).insert(pya.DBox(0.0, 0.0, W_TOP, H_TOP))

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

    ref_sp_path = THIS_DIR / "sky130_analog_subsystem_candidate_ref.sp"
    emit_candidate_top_ref_spice(ref_sp_path)

    top_sha = hashlib.sha256(top_gds_path.read_bytes()).hexdigest()
    meta = {
        "cell_name": "sky130_analog_subsystem_top",
        "candidate": "wave3_rc1",
        "width_um": W_TOP,
        "height_um": H_TOP,
        "caravan_analog_island_budget_um": [2200.0, 620.0],
        "fits_caravan_budget": (W_TOP <= 2200.0 and H_TOP <= 620.0),
        "esd_protection": {
            "protected_pins": 11,
            "diodes_total": 22,
            "diode_models": ["sky130_fd_pr__diode_pw2nd_05v5", "sky130_fd_pr__diode_pd2nw_05v5"],
            "diode_area_um2": 60.0,
            "diode_perim_um": 32.0,
            "series_input_poly_resistors": ["afe_in_p", "afe_in_n", "afe_cal_in"],
            "series_r_ohm_nom": 200.0,
        },
        "fillobs_gds_layers": [list(pair) for pair in FILLOBS_GDS_LAYERS],
        "sub_macros": {
            "u_afe": {"cell": "sky130_biopotential_afe_macro", "origin_um": [AFE_OX, AFE_OY]},
            "u_sup": {"cell": "sky130_analog_support_macro", "origin_um": [SUP_OX, SUP_OY]},
            "u_bgr": {"cell": "bandgap", "origin_um": [BGR_OX, BGR_OY]},
            "u_sar": {"cell": "sar_10b", "origin_um": [SAR_OX, SAR_OY]},
        },
        "pin_count": len(b.pins),
        "sha256": top_sha,
        "pins": b.pins,
    }
    (out_dir / "sky130_analog_subsystem_top_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"[CAND TOP OK] sky130_analog_subsystem_top: {W_TOP:.2f} x {H_TOP:.2f} um | {len(b.pins)} pins | 11 ESD | sha256={top_sha[:12]}")
    return meta


def main() -> None:
    ap = argparse.ArgumentParser(description="Build Wave 3 candidate SKY130A analog macros & subsystem top")
    ap.add_argument("--target", choices=["support", "afe", "top", "all"], default="all")
    ap.add_argument("--out-dir", type=Path, required=True, help="Staging scratch directory for intermediates")
    ap.add_argument("--gds-dir", type=Path, required=True, help="Staging output directory for candidate GDS files")
    ap.add_argument("--pdk-root", type=Path, default=None, help="Optional SKY130A PDK root for Magic")
    args = ap.parse_args()

    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    if args.target in ("support", "all"):
        build_candidate_support(args.out_dir, args.gds_dir, args.pdk_root)
    if args.target in ("afe", "all"):
        build_candidate_afe(args.out_dir, args.gds_dir, args.pdk_root)
    if args.target in ("top", "all"):
        build_candidate_top(args.out_dir / "top", args.gds_dir, args.pdk_root)


if __name__ == "__main__":
    main()
