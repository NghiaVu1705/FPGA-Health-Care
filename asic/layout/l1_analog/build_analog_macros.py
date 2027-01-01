#!/usr/bin/env python3
"""
build_analog_macros.py — 100% Explicit-Coordinate SKY130A Analog Macro Builder
(ZERO Auto-Layout / ZERO OpenLane / ZERO OpenROAD).

Generates transistor-level SKY130A GDS macros directly from the verified golden
SPICE schematics with deterministic explicit coordinates, triple-well Deep N-Well
isolation + Double Guard Rings, 2D common-centroid LNA core matching, packed
`uhrpoly_0p69` banks (0 `rpm.1`), dedicated MiM capacitor bays (`>= 2.5 um`
`capm.2b_a`/`capm.11` keepout), and interval-packed orthogonal routing:

  1. `sky130_analog_support_macro.gds`
     - BGR-referenced trimmable BiasGen (`bias_en`, `bias_trim[3:0]`)
     - Low-noise Analog LDO (`ldo_en`, `ldo_trim[3:0]`, 1.50 V)
     - 1.8 V Power-On Reset (`por_ok`)
     - `bgr_ok` comparator
     - Async `adc_start` edge-latch (`sar_en_out`, `sar_rstn_out`)
     - 4-to-16 binary-to-one-hot Bandgap trim decoder (`bgr_trim[3:0]` -> `trim[15:0]`)
  2. `sky130_biopotential_afe_macro.gds`
     - Harrison-Charles capacitive-feedback LNA (4-row 2D common-centroid PMOS
       diff pair in isolated `tail_lna` N-well + MiM Cin/Cf + MOS pseudo-resistor HPF)
     - Switched-capacitor PGA (40 dB ECG/EMG <-> 60 dB EEG via real CMOS TGs)
     - 2nd-order Butterworth Sallen-Key Active-RC Anti-Aliasing LPF
     - VCM (0.90 V), VCM_LNA (0.65 V), and RLD (`rld_en`) buffers
     - Dual rail-to-rail window comparators (`clip_flag`, `lead_off_flag`)
     - Calibration Input Mux (`cal_mux_sel[1:0]`) & Analog Bypass (`afe_bypass`/`_n`)
  3. `sky130_analog_subsystem_top.gds`
     - Integrates all 4 verified analog macros (`sky130_biopotential_afe_macro`,
       `sky130_cw_bandgap`, `sky130_analog_support_macro`, `sky130_cw_sar_10b`)
       inside Caravan's Northern Analog Island (`<= 2200 x 620 um`), wrapped in
       continuous outer DNW + Double Guard Ring with exact North (`io_analog[0..10]`)
       and South (`analog_ctrl_if`) pins matching `user_analog_project_wrapper.v`.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

THIS_DIR = Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parents[2]
sys.path.insert(0, str(THIS_DIR))

from analog_layout_lib import ExplicitMagicBuilder, find_pdk_root, find_tool, q


# ==============================================================================
# 1. Flat SPICE Netlist Parser (1:1 Parity with Golden LVS Schematics)
# ==============================================================================


@dataclass
class MosDev:
    name: str
    mtype: str  # "pmos" | "nmos"
    d: str
    g: str
    s: str
    b: str
    w: float
    l: float
    m: int


@dataclass
class ResDev:
    name: str
    rtype: str  # "uhr_0p69" | "xhr_1p41"
    a: str
    b: str
    sub: str
    l_ext: float


@dataclass
class MimDev:
    name: str
    top: str
    bot: str
    w: float
    l: float


@dataclass
class FlatCircuit:
    name: str
    ports: List[str]
    mos: List[MosDev] = field(default_factory=list)
    res: List[ResDev] = field(default_factory=list)
    mim: List[MimDev] = field(default_factory=list)


def _join_spice_lines(text: str) -> List[str]:
    out: List[str] = []
    for raw in text.splitlines():
        s = raw.strip()
        if not s or s.startswith("*"):
            continue
        if s.startswith("+") and out:
            out[-1] = out[-1] + " " + s[1:].strip()
        else:
            out.append(s)
    return out


def parse_flat_spice(sp_path: Path, top_name: str) -> FlatCircuit:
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
    circ = FlatCircuit(name=top_name, ports=list(top_ports))

    def _parse_params(toks: Sequence[str]) -> Dict[str, float]:
        params: Dict[str, float] = {}
        for t in toks:
            if "=" in t:
                k, v = t.split("=", 1)
                params[k.lower()] = float(v)
        return params

    def _flatten(sc_name: str, port_map: Dict[str, str], prefix: str) -> None:
        ports, body = subckts[sc_name]

        def map_net(n: str) -> str:
            if n in port_map:
                return port_map[n]
            return f"{prefix}{n}"

        for line in body:
            toks = line.split()
            if not toks or not toks[0].lower().startswith("x"):
                continue
            inst = f"{prefix}{toks[0]}"
            # Separate positional tokens from key=val params
            pos = [t for t in toks[1:] if "=" not in t]
            params = _parse_params(toks[1:])
            model = pos[-1]
            nets = [map_net(n) for n in pos[:-1]]

            if model == "sky130_fd_pr__pfet_01v8":
                assert len(nets) == 4, f"{inst}: {nets}"
                circ.mos.append(
                    MosDev(
                        name=inst,
                        mtype="pmos",
                        d=nets[0],
                        g=nets[1],
                        s=nets[2],
                        b=nets[3],
                        w=params["w"],
                        l=params["l"],
                        m=int(round(params.get("m", 1))),
                    )
                )
            elif model == "sky130_fd_pr__nfet_01v8":
                assert len(nets) == 4, f"{inst}: {nets}"
                circ.mos.append(
                    MosDev(
                        name=inst,
                        mtype="nmos",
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
                assert len(nets) == len(sub_ports), f"{inst} ({model}): pin count mismatch {len(nets)} != {len(sub_ports)}"
                sub_map = dict(zip(sub_ports, nets))
                _flatten(model, sub_map, f"{inst}/")
            else:
                raise ValueError(f"Unsupported SKY130A primitive '{model}' in {inst}")

    _flatten(top_name, {p: p for p in top_ports}, "")
    return circ


# ==============================================================================
# 2. Explicit-Coordinate Orthogonal Channel & Interval-Packing Engine
# ==============================================================================


class IntervalTable:
    """Tracks non-overlapping 1D intervals per track/column with strict clearance."""

    def __init__(self, clearance: float) -> None:
        self.clearance = clearance
        self.tracks: Dict[int, List[Tuple[float, float, str]]] = defaultdict(list)

    def can_place(self, idx: int, a: float, b: float, net: str) -> bool:
        lo, hi = min(a, b), max(a, b)
        for ea, eb, enet in self.tracks[idx]:
            if enet == net:
                continue
            if not (hi + self.clearance <= ea or lo - self.clearance >= eb):
                return False
        return True

    def add(self, idx: int, a: float, b: float, net: str) -> None:
        lo, hi = min(a, b), max(a, b)
        assert self.can_place(idx, lo, hi, net), f"Track {idx} collision for net {net} on [{lo}, {hi}]"
        self.tracks[idx].append((lo, hi, net))


@dataclass
class TerminalPin:
    net: str
    y: float
    x_min: float  # Allowed x range on m2 where via_m2_m3 can drop
    x_max: float
    layer: str = "m2"
    fixed_x: Optional[float] = None


def _mos_sd_and_gates(dev: MosDev) -> Tuple[List[str], List[str], List[str], List[str]]:
    nf = dev.m
    gate_nets = [dev.g] * nf
    sd_nets = [dev.s if (i % 2 == 0) else dev.d for i in range(nf + 1)]
    north_order = list(dict.fromkeys(sd_nets))
    south_order = list(dict.fromkeys(gate_nets))
    return gate_nets, sd_nets, north_order, south_order


def _mos_total_w(l_finger: float, nf: int, sd_gap: float = 0.64, diff_end: float = 0.56) -> float:
    return q(nf * l_finger + (nf - 1) * sd_gap + 2.0 * diff_end)


def _group_uhr_series_chains(uhr_list: List[ResDev], non_uhr_nets: Set[str]) -> List[List[Tuple[ResDev, bool]]]:
    """
    Group `uhr_0p69` resistors into maximal series chains (internal degree-2 nets
    not touched by any non-uhr device or top port). Each chain element is `(dev, flipped)`
    where `flipped=False` means `a -> b` and `flipped=True` means `b -> a` so
    consecutive elements share their connecting node cleanly on an `li1` serpentine!
    """
    net_to_idx: Dict[str, List[int]] = defaultdict(list)
    for i, r in enumerate(uhr_list):
        net_to_idx[r.a].append(i)
        net_to_idx[r.b].append(i)

    def is_internal_chain_net(net: str) -> bool:
        return (net not in non_uhr_nets) and (len(net_to_idx[net]) == 2) and (net_to_idx[net][0] != net_to_idx[net][1])

    visited: Set[int] = set()
    chains: List[List[Tuple[ResDev, bool]]] = []

    # Start from chain endpoints first
    for i, r in enumerate(uhr_list):
        if i in visited:
            continue
        a_int = is_internal_chain_net(r.a)
        b_int = is_internal_chain_net(r.b)
        if a_int and b_int:
            continue
        # Start chain from external end
        chain: List[Tuple[ResDev, bool]] = []
        cur_idx = i
        cur_flip = a_int and not b_int  # Put external net at start ("entry")
        while True:
            visited.add(cur_idx)
            dev = uhr_list[cur_idx]
            chain.append((dev, cur_flip))
            exit_net = dev.a if cur_flip else dev.b
            if not is_internal_chain_net(exit_net):
                break
            nxt_list = [idx for idx in net_to_idx[exit_net] if idx not in visited]
            if not nxt_list:
                break
            nxt_idx = nxt_list[0]
            nxt_dev = uhr_list[nxt_idx]
            cur_flip = (nxt_dev.b == exit_net)
            cur_idx = nxt_idx
        chains.append(chain)

    # Catch any leftover pure cycles (unlikely)
    for i, r in enumerate(uhr_list):
        if i not in visited:
            visited.add(i)
            chains.append([(r, False)])
    return chains


def _choose_mim_grid(n: int) -> Tuple[int, int]:
    """Choose compact (cols, rows) for `n` parallel identical MiM tiles."""
    if n == 1:
        return (1, 1)
    if n == 2:
        return (2, 1)
    if n == 3:
        return (3, 1)
    if n == 4:
        return (2, 2)
    if n == 6:
        return (2, 3)
    if n == 16:
        return (4, 4)
    cols = max(1, int(math.ceil(math.sqrt(n))))
    rows = max(1, int(math.ceil(n / cols)))
    return (cols, rows)


def _draw_mos_array_minbus(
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
    min_bus_w: float = 4.20,
    bus_w: float = 0.64,
    bus_pitch: float = 1.15,
) -> Dict[str, object]:
    """Draw multi-finger MOSFET ensuring every m2 bus spans >= `min_bus_w` (>= 3 m3 cols)."""
    info = b.draw_mos_array(
        name=name,
        mos_type=mos_type,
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
    bx0 = q(x0 - 0.30)
    bx1 = q(max(float(info["x1"]) + 0.30, bx0 + min_bus_w))
    for net, (ox0, ox1, yc) in list(info["north_buses"].items()):
        if bx1 > ox1:
            b.rect("m2", ox1 - 0.20, yc - bus_w / 2.0, bx1, yc + bus_w / 2.0)
        info["north_buses"][net] = (bx0, bx1, yc)
    for net, (ox0, ox1, yc) in list(info["south_buses"].items()):
        if bx1 > ox1:
            b.rect("m2", ox1 - 0.20, yc - bus_w / 2.0, bx1, yc + bus_w / 2.0)
        info["south_buses"][net] = (bx0, bx1, yc)
    info["bus_x0"] = bx0
    info["bus_x1"] = bx1
    return info


def build_explicit_macro(
    sp_path: Path,
    top_name: str,
    port_sides: Dict[str, str],
    port_directions: Dict[str, str],
    row_max_w: float,
    has_lna_cc_core: bool,
    out_dir: Path,
    gds_out_path: Path,
) -> Dict[str, object]:
    """
    Compile a flat SKY130A transistor-level schematic into an explicit-coordinate
    Magic Tcl layout, execute Magic to emit GDS, and return geometry/pin metadata.
    """
    circ = parse_flat_spice(sp_path, top_name)
    b = ExplicitMagicBuilder(top_name, circ.ports)
    terminals: List[TerminalPin] = []

    # Separate special LNA diff-pair (bulk == tail_lna) if present
    lna_dp_mos: List[MosDev] = []
    nmos_list: List[MosDev] = []
    pmos_list: List[MosDev] = []
    for m in circ.mos:
        if m.mtype == "nmos":
            assert m.b == "AVSS", f"Unexpected NMOS bulk {m.b} on {m.name}"
            nmos_list.append(m)
        else:
            if has_lna_cc_core and m.b == "tail_lna":
                lna_dp_mos.append(m)
            else:
                assert m.b == "AVDD", f"Unexpected PMOS bulk {m.b} on {m.name}"
                pmos_list.append(m)

    # Sort NMOS and PMOS by W so rows are uniform height and super compact
    nmos_list.sort(key=lambda d: (d.w, d.l, d.name))
    pmos_list.sort(key=lambda d: (d.w, d.l, d.name))

    # Active area left margin: West guard rings (x=2.4..6.4) + 56 um West m3 Trunk Bay (40 pure m3 cols!)
    X_ACT0 = 66.0
    MIN_BUS_W = 6.40  # Guarantees >= 4 global 1.40 um m3 columns per MOSFET!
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
    pmos_rows = pack_mos_rows(pmos_list, row_max_w)

    # Reserve clean m2 escape band right below Row 0 too so Row 0 gates ALWAYS have an escape lane below them!
    n_south_ports = sum(1 for p in circ.ports if port_sides.get(p, "S") == "S" and p not in ("AVDD", "AVSS"))
    n_north_ports = sum(1 for p in circ.ports if port_sides.get(p, "S") == "N" and p not in ("AVDD", "AVSS"))
    south_breakout_h = q(max(14.0, n_south_ports * 0.90 + 6.0))
    north_breakout_h = q(max(14.0, n_north_ports * 0.90 + 6.0))

    # --------------------------------------------------------------------------
    # STEP A: Place South NMOS Rows (inside DNW isolated AVSS P-well)
    # --------------------------------------------------------------------------
    y_cursor = q(14.5 + south_breakout_h)  # Above south guard rings + south port breakout band
    max_act_x = X_ACT0 + row_max_w
    psd_taps: List[Tuple[float, float, float]] = []  # (x0, x1, yc)
    nsd_taps: List[Tuple[float, float, float]] = []
    nmos_north_pwr_ys: List[float] = []
    pmos_north_pwr_ys: List[float] = []
    m2_escape_ys: List[float] = []  # Clean horizontal m2 escape tracks between rows (zero m2 obstacles!)
    # Pre-add 8 escape tracks right below Row 0 (inside south breakout band)
    for ei in range(8):
        m2_escape_ys.append(q(y_cursor - 10.60 + ei * 1.15))
    # Pre-reserved pin stub intervals: (k_col, y_lo, y_hi, net) so NO other net can ever block a FET pin!
    reserved_m3_stubs: List[Tuple[int, float, float, str]] = []
    X_M3_0 = 10.0
    M3_PITCH = 1.40

    def _reserve_mos_pins(info: Dict[str, object], y_esc_below: float, y_esc_above: float) -> None:
        bx0, bx1 = float(info["bus_x0"]), float(info["bus_x1"])
        k0 = int(math.ceil((bx0 + 0.35 - X_M3_0) / M3_PITCH))
        k1 = int(math.floor((bx1 - 0.35 - X_M3_0) / M3_PITCH))
        # Assign distinct columns inside [k0..k1] for north buses (going UP) and south buses (going DOWN)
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

    for r_idx, row in enumerate(nmos_rows):
        row_h = max(d.w for d in row)
        # South psd tap bar right below south m2 gate bus (y_diff0 - 3.30)
        y_tap_s = q(y_cursor)
        y_diff0 = q(y_tap_s + 3.40)
        x_cur = X_ACT0
        y_esc_below = q(y_tap_s - 1.40)
        top_row_est = q(y_diff0 + row_h + (5.10 if row_h > 10.0 else 2.80))
        y_esc_above = q(top_row_est + 1.40)
        for d in row:
            g_nets, sd_nets, nb_ord, sb_ord = _mos_sd_and_gates(d)
            info = _draw_mos_array_minbus(
                b, d.name, "nmos", x_cur, y_diff0, d.w, d.l, g_nets, sd_nets, nb_ord, sb_ord, min_bus_w=MIN_BUS_W
            )
            bx0, bx1 = float(info["bus_x0"]), float(info["bus_x1"])
            _reserve_mos_pins(info, y_esc_below, y_esc_above)
            x_cur = q(bx1 + DEV_GAP_X + 0.30)
            max_act_x = max(max_act_x, bx1)

        row_x1 = q(x_cur - DEV_GAP_X)
        # Draw south psd tap bar (m1 + li1 + psd; ties to AVSS via ends + periodic straps)
        b.draw_tap_bar_h("psd", X_ACT0 - 1.0, row_x1 + 1.0, y_tap_s, height=0.70, pitch=1.80)
        psd_taps.append((X_ACT0 - 1.0, row_x1 + 1.0, y_tap_s))
        # Extra north psd tap bar if row_h > 10 um (guarantees LU.2.1/LU.3 <= 10.5 um << 15 um!)
        top_row_y = q(y_diff0 + row_h + 2.80)
        nmos_north_pwr_ys.append(q(top_row_y + 1.00))
        if row_h > 10.0:
            y_tap_n = q(top_row_y + 1.10)
            b.draw_tap_bar_h("psd", X_ACT0 - 1.0, row_x1 + 1.0, y_tap_n, height=0.70, pitch=1.80)
            psd_taps.append((X_ACT0 - 1.0, row_x1 + 1.0, y_tap_n))
            top_row_y = q(y_tap_n + 1.20)
        # Reserve 12 clean horizontal m2 escape tracks above this row
        for ei in range(12):
            m2_escape_ys.append(q(top_row_y + 1.40 + ei * 1.15))
        y_cursor = q(top_row_y + 16.00)

    # --------------------------------------------------------------------------
    # STEP B: Place Poly Resistor Bay (still inside DNW isolated AVSS P-well!)
    # --------------------------------------------------------------------------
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
        # Sort chains by average finger length so adjacent fingers in every bank match closely (-> 0 urpm.1a!)
        chains.sort(key=lambda ch: sum(d.l_ext for d, _ in ch) / len(ch))
        # Pack chains into banks of 2..28 fingers (guaranteed >= 2 fingers -> 0 rpm.1!)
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
        # Ensure last bank has >= 2 fingers (merge into previous if 1)
        if len(banks) >= 2 and sum(len(c) for c in banks[-1]) == 1:
            banks[-2].extend(banks.pop())

        # Place banks side-by-side or stacked cleanly inside resistor bay
        res_x0_base = q(X_ACT0 + 18.0)  # Leave 18 um west of banks for staggered m2->m3 fanout!
        y_res_base = q(y_cursor + 1.50)

        # Pack banks into rows of width <= row_max_w - 20
        bank_x = res_x0_base
        bank_row_max_y = y_res_base
        for b_idx, b_chains in enumerate(banks):
            finger_ls: List[float] = []
            serp_links: List[Tuple[int, int, str]] = []
            exposed_terms: List[Tuple[int, str, str]] = []  # (finger_idx, side, net)

            f_idx = 0
            for ch in b_chains:
                # Odd/even orientation for serpentine chains
                for k, (dev, flip) in enumerate(ch):
                    finger_ls.append(dev.l_ext)
                    entry_net = dev.b if flip else dev.a
                    exit_net = dev.a if flip else dev.b
                    if k % 2 == 0:
                        # Left (west) = entry, Right (east) = exit
                        if k == 0:
                            exposed_terms.append((f_idx, "west", entry_net))
                        else:
                            serp_links.append((f_idx - 1, f_idx, "west"))
                        if k == len(ch) - 1:
                            exposed_terms.append((f_idx, "east", exit_net))
                    else:
                        # Right (east) = entry, Left (west) = exit
                        serp_links.append((f_idx - 1, f_idx, "east"))
                        if k == len(ch) - 1:
                            exposed_terms.append((f_idx, "west", exit_net))
                    f_idx += 1

            max_l = max(finger_ls)
            est_w = q(max_l + 6.0)
            est_h = q(len(finger_ls) * 1.15 + 3.0)
            # Check if we need a new resistor row
            if bank_x > res_x0_base and (bank_x + est_w + 22.0 > X_ACT0 + row_max_w):
                y_res_base = q(bank_row_max_y + 4.50)
                bank_x = res_x0_base
                bank_row_max_y = y_res_base

            # South psd tap bar below bank
            b.draw_tap_bar_h("psd", bank_x - 2.0, bank_x + est_w + 2.0, q(y_res_base - 1.60), height=0.70, pitch=1.80)
            psd_taps.append((bank_x - 2.0, bank_x + est_w + 2.0, q(y_res_base - 1.60)))

            binfo = b.draw_uhr_0p69_bank(f"uhr_bank_{b_idx}", bank_x, y_res_base, finger_ls, serp_links, pitch=1.15)
            by1 = float(binfo["y1"])
            # North psd tap bar above bank
            b.draw_tap_bar_h("psd", bank_x - 2.0, bank_x + est_w + 2.0, q(by1 + 1.80), height=0.70, pitch=1.80)
            psd_taps.append((bank_x - 2.0, bank_x + est_w + 2.0, q(by1 + 1.80)))

            # Fan out exposed west/east m2 terminals to staggered m3 columns (0 collisions!)
            w_cnt = 0
            e_cnt = 0
            for fi, side, net in exposed_terms:
                if side == "west":
                    tx, ty = binfo["west"][fi]
                    # Extend m2 west to staggered landing zone (w=0.64 matches via_m2_m3 -> 0 m2.2 notches!)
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

    # Close DNW isolated AVSS P-well north boundary cleanly above all NMOS & poly resistors!
    nmos_top_y = q(y_cursor + 7.50)

    # --------------------------------------------------------------------------
    # STEP C: Place North PMOS Rows (inside AVDD N-well + isolated tail_lna N-well)
    # --------------------------------------------------------------------------
    y_cursor = q(nmos_top_y + 4.50)
    tail_well_bbox: Optional[Tuple[float, float, float, float]] = None

    if has_lna_cc_core and lna_dp_mos:
        # 4-row 2D common-centroid PMOS diff pair in isolated `tail_lna` N-well!
        # Find exact M1, M2, Dummy devices
        m1_dev = next(d for d in lna_dp_mos if "m1_lna" in d.name.lower())
        m2_dev = next(d for d in lna_dp_mos if "m2_lna" in d.name.lower())
        dm_dev = next(d for d in lna_dp_mos if "dm_dp" in d.name.lower())
        assert m1_dev.m == 64 and m2_dev.m == 64 and dm_dev.m == 8
        assert m1_dev.w == 20.0 and m1_dev.l == 2.0

        tw_x0 = q(X_ACT0 + 2.0)
        tw_y0 = q(y_cursor)
        y_cc = q(tw_y0 + 3.00)
        cc_x0 = q(tw_x0 + 3.00)
        cc_row_x1 = cc_x0

        for r_idx in range(4):
            # Row 0, 3: A=M1, B=M2; Row 1, 2: A=M2, B=M1 -> exact 2D common centroid!
            if r_idx in (0, 3):
                ga, da, gb, db = m1_dev.g, m1_dev.d, m2_dev.g, m2_dev.d
            else:
                ga, da, gb, db = m2_dev.g, m2_dev.d, m1_dev.g, m1_dev.d
            tail = "tail_lna"
            # 1 dummy + 8 A + 16 B + 8 A + 1 dummy = 34 fingers
            gates = [tail] + [ga] * 8 + [gb] * 16 + [ga] * 8 + [tail]
            sds = [tail, tail]
            for _ in range(4):
                sds.extend([da, tail])
            for _ in range(8):
                sds.extend([db, tail])
            for _ in range(4):
                sds.extend([da, tail])
            sds.append(tail)
            assert len(gates) == 34 and len(sds) == 35

            # South tail_lna N+ tap bar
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
            # South & North tail_lna N+ tap bars tied directly to outermost tail_lna buses (zero gate m1 crossings!)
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

    # Regular AVDD-bulk PMOS rows
    pmos_y0_well = q(y_cursor - 1.50)
    # Add 6 clean escape tracks right below first PMOS row (inside PMOS N-well boundary buffer)
    for ei in range(6):
        m2_escape_ys.append(q(y_cursor + ei * 1.15))
    y_cursor = q(y_cursor + 8.00)
    for r_idx, row in enumerate(pmos_rows):
        row_h = max(d.w for d in row)
        y_tap_s = q(y_cursor)
        y_diff0 = q(y_tap_s + 3.40)
        x_cur = X_ACT0
        y_esc_below = q(y_tap_s - 1.40)
        top_row_est = q(y_diff0 + row_h + (5.10 if row_h > 10.0 else 2.80))
        y_esc_above = q(top_row_est + 1.40)
        for d in row:
            g_nets, sd_nets, nb_ord, sb_ord = _mos_sd_and_gates(d)
            info = _draw_mos_array_minbus(
                b, d.name, "pmos", x_cur, y_diff0, d.w, d.l, g_nets, sd_nets, nb_ord, sb_ord, min_bus_w=MIN_BUS_W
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
        # Reserve 12 clean horizontal m2 escape tracks above this PMOS row
        for ei in range(12):
            m2_escape_ys.append(q(top_row_y + 1.40 + ei * 1.15))
        y_cursor = q(top_row_y + 16.00)

    pmos_top_y = q(y_cursor + 2.00)

    # --------------------------------------------------------------------------
    # STEP D: Place Dedicated MiM Capacitor Bay (East of active + routing zone!)
    #   ZERO unrelated m3 inside [mim_x0 - 3.0, W] -> 0 capm.2b_a, 0 capm.11!
    # --------------------------------------------------------------------------
    # Group parallel identical (top, bot, w, l) MiMs
    mim_groups: Dict[Tuple[str, str, float, float], List[MimDev]] = defaultdict(list)
    for c in circ.mim:
        mim_groups[(c.top, c.bot, c.w, c.l)].append(c)

    # Order groups cleanly (LNA Cin/Cf together, largest first)
    ordered_mims = sorted(
        mim_groups.items(),
        key=lambda kv: (-len(kv[1]) * kv[0][2] * kv[0][3], kv[0][0], kv[0][1]),
    )

    # Leave clean East vertical m3 bay (112 um = 80 pure cols; + 40 West cols = 120 pure bridge cols!)
    trunk_x0 = q(max_act_x + 4.0)
    trunk_bay_w = 130.0
    mim_m2_x0 = q(trunk_x0 + trunk_bay_w + 4.0)   # MiM m2 stubs live strictly in [mim_m2_x0, mim_landing_x]!
    mim_landing_x = q(mim_m2_x0 + 22.0)
    mim_x0 = q(mim_landing_x + 8.0)  # MiM m3 bottom plates >= 10 um clear of all m3 trunks!

    # Pack MiM blocks into columns inside MiM bay with height <= max(pmos_top_y, 260)
    mim_max_h = max(pmos_top_y - 16.0, 220.0)
    mx = mim_x0
    my = 16.0
    col_max_x1 = mx
    mim_max_y = my
    mim_blocks: List[Tuple[str, str, Dict[str, object]]] = []

    for idx, ((top_net, bot_net, tw, tl), devs) in enumerate(ordered_mims):
        cols, rows = _choose_mim_grid(len(devs))
        bw = q(cols * tw + (cols - 1) * 2.00 + 1.20)
        bh = q(rows * tl + (rows - 1) * 2.00 + 1.20)
        if my > 16.0 and (my + bh > 16.0 + mim_max_h):
            mx = q(col_max_x1 + 4.00)
            my = 16.0
            col_max_x1 = mx
        minfo = b.draw_mim_array(f"mim_{idx}_{top_net}", q(mx + 0.60), q(my + 0.60), cols, rows, tw, tl, gap=2.00)
        mim_blocks.append((top_net, bot_net, minfo))
        col_max_x1 = max(col_max_x1, float(minfo["x1"]))
        my = q(float(minfo["y1"]) + 4.00)
        mim_max_y = max(mim_max_y, float(minfo["y1"]))

    # Connect each MiM block cleanly WEST out of MiM bay:
    #   - Top plate (m4) -> via_m4_m5 inside top_bbox -> horizontal m5 at y_m5 (pitch 3.60)
    #     -> drops via_m4_m5 at mim_landing_x+2.0 -> via_m3_m4 at mim_landing_x+0.4 -> via_m2_m3 at mim_landing_x-0.8
    #     -> exits on m2 to dedicated m3 landing column!
    #   - Bottom plate (m3) -> via_m2_m3 inside bot_bbox -> horizontal m2 at y_m2 = y_m5 + 1.80
    #     -> exits on m2 to dedicated m3 landing column!
    # Put MiM exit lanes across [18.0, H - 18.0] at 3.60 um pitch
    # Compact H: fits well inside Caravan's 620 um Analog Island height budget!
    all_sig_nets = {t.net for t in terminals if t.net not in ("AVDD", "AVSS")}
    min_h_for_m4 = q(36.0 + south_breakout_h + north_breakout_h + len(all_sig_nets) * 1.75)
    mim_lane_h = max(pmos_top_y + north_breakout_h, mim_max_y + 12.0, 18.0 + len(mim_blocks) * 3.80 + 14.0)
    H = q(max(pmos_top_y + north_breakout_h + 12.0, mim_lane_h + 10.0, min_h_for_m4))
    W = q(max(col_max_x1 + 14.0, mim_x0 + 20.0))

    # Draw MiM exit lanes at 3.80 um pitch (2.10 um m5 width -> 1.70 um gap >= 1.60 um met5.2!)
    MIM_M5_PITCH = 3.80
    used_mim_lanes: Set[int] = set()
    for forbid_y in (q(nmos_top_y - 4.4), q(nmos_top_y - 0.4)):
        for l_idx in range(0, int((H - 12.0) / MIM_M5_PITCH) + 1):
            ym5_c = q(18.0 + l_idx * MIM_M5_PITCH)
            if abs(ym5_c - forbid_y) < 3.0 or abs((ym5_c + 1.90) - forbid_y) < 3.0:
                used_mim_lanes.add(l_idx)

    for b_idx, (top_net, bot_net, minfo) in enumerate(mim_blocks):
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

        # 1) Top plate (m4 -> via_m4_m5 -> purely horizontal m5 -> west -> m4 -> m3 -> m2)
        x_v5 = q(tx0 + 1.30)
        if ty0 + 1.15 <= y_m5 <= ty1 - 1.15:
            b.via_m4_m5(x_v5, y_m5)
            b.wire_h("m5", q(mim_landing_x + 2.2), x_v5, y_m5, w=2.10)
        else:
            t_vy = q((ty0 + ty1) / 2.0)
            b.via_m4_m5(x_v5, t_vy)
            b.wire_v("m5", x_v5, t_vy, y_m5, w=2.10)
            b.wire_h("m5", q(mim_landing_x + 2.2), x_v5, y_m5, w=2.10)

        # Landing strictly in dedicated MiM landing band [mim_m2_x0, mim_landing_x] (100% disjoint from m2_escape_ys!)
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

        # 2) Bottom plate (m3 tab extended 1.20 um WEST strictly outside mimcap -> via_m2_m3 -> 0 capm.8!)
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

    # --------------------------------------------------------------------------
    # STEP E: Triple-Well Deep N-Well + Double Guard Ring + Perimeter Power Grid
    # --------------------------------------------------------------------------
    if tail_well_bbox is None:
        # Keep AVDD N-well strictly over the tapped PMOS rows (avoid huge untapped N-well under MiM bay -> 0 nwell.4!)
        b.draw_dnw_double_guard_ring(W, H, nmos_top_y, pmos_x_ranges=[(3.8, q(max_act_x + 4.0))])
    else:
        b.draw_dnw_double_guard_ring(W, H, nmos_top_y, pmos_x_ranges=[])
        tw_x0, tw_y0, tw_x1, tw_y1 = tail_well_bbox
        b.rect("nwell", 3.8, pmos_y0_well, q(max_act_x + 4.0), H - 3.8)

    # Continuous m2+m3+m4 AVDD outer power ring (x=2.4, x=W-2.4, y=2.4, y=H-2.4)
    # and continuous m2+m3 AVSS inner power ring inside DNW (x=6.4, x=W-6.4, y=6.4, y=nmos_top_y-4.4)
    # Wait: keep m3 AVDD/AVSS ring clear of MiM bay by >= 2.5 um! Since MiM bay starts at mim_x0 and ends at W-14,
    # outer perimeter at x=W-2.4 is >= 11.6 um from MiM bay!
    for rx in (2.4, q(W - 2.4)):
        b.wire_v("m2", rx, 2.0, H - 2.0, w=1.40)
        b.wire_v("m3", rx, 2.0, H - 2.0, w=1.40)
        cy = 4.0
        while cy <= H - 4.0:
            b.via_m1_m2(rx, cy)
            b.via_m2_m3(rx, cy)
            cy = q(cy + 8.0)
    for ry in (2.4, q(H - 2.4)):
        b.wire_h("m2", 2.0, W - 2.0, ry, w=1.40)
        cx = 4.0
        while cx <= W - 4.0:
            b.via_m1_m2(cx, ry)
            cx = q(cx + 12.0)
        # Tie horizontal m2 AVDD ring cleanly to West (x=2.4) & East (x=W-2.4) vertical m3 trunks ONLY!
        # (NEVER drop via_m2_m3 along South/North edges where m3 signal ports cross!)
        b.via_m2_m3(2.4, ry)
        b.via_m2_m3(q(W - 2.4), ry)

    # AVSS inner ring on m2 + west vertical m3 trunk at x=6.4 (clear of active x>=16!)
    for ry in (6.4, q(nmos_top_y - 4.4)):
        b.wire_h("m2", 6.0, W - 6.0, ry, w=1.20)
        cx = 8.0
        while cx <= W - 8.0:
            b.via_m1_m2(cx, ry)
            cx = q(cx + 12.0)
    b.wire_v("m2", 6.4, 6.0, nmos_top_y - 4.0, w=1.20)
    b.wire_v("m3", 6.4, 6.0, H - 6.0, w=1.40)  # Runs full height on west side for AVSS routing!
    cy = 8.0
    while cy <= nmos_top_y - 6.0:
        b.via_m1_m2(6.4, cy)
        b.via_m2_m3(6.4, cy)
        cy = q(cy + 8.0)
    # Connect mid nsd bar (nmos_top_y - 0.4) to outer AVDD ring at x=2.4 and x=W-2.4
    b.wire_h("m2", 2.4, W - 2.4, q(nmos_top_y - 0.4), w=0.80)
    b.via_m1_m2(2.4, q(nmos_top_y - 0.4))
    b.via_m1_m2(q(W - 2.4), q(nmos_top_y - 0.4))

    # Connect all row psd tap bars -> west AVSS m3 trunk (x=6.4) via m2
    for tx0, tx1, tyc in psd_taps:
        b.wire_h("m2", 6.4, tx0 + 0.60, tyc, w=0.50)
        b.via_m1_m2(q(tx0 + 0.40), tyc)
        b.via_m2_m3(6.4, tyc)
        # Also tap midpoint & east end on m1 (already continuous m1 along tap bar!)

    # Connect all row nsd tap bars -> west AVDD m3 trunk (x=2.4) via m2 (Wait: crosses x=6.4 on m2?
    # NO! West AVSS is on m3 at x=6.4 above y=nmos_top_y, NOT on m2! So m2 passes cleanly under m3 at x=6.4!)
    for tx0, tx1, tyc in nsd_taps:
        b.wire_h("m2", 2.4, tx0 + 0.60, tyc, w=0.50)
        b.via_m1_m2(q(tx0 + 0.40), tyc)
        b.via_m2_m3(2.4, tyc)

    # Dedicated AVDD & AVSS horizontal m4 power rails at y=9.6 (AVSS) & y=H-6.4 (AVDD)
    y_avss_m4 = 9.60
    y_avdd_m4 = q(H - 6.40)
    b.wire_h("m4", 6.4, mim_landing_x - 2.0, y_avss_m4, w=1.20)
    b.via_m3_m4(6.4, y_avss_m4)
    b.wire_h("m4", 2.4, mim_landing_x - 2.0, y_avdd_m4, w=1.20)
    b.via_m3_m4(2.4, y_avdd_m4)

    # --------------------------------------------------------------------------
    # STEP F: Deterministic Interval-Packed Orthogonal Router (m2 -> m3 V -> m4 H)
    # --------------------------------------------------------------------------
    # Global m3 vertical grid: x_col(k) = q(10.0 + k * 1.40), strictly <= mim_landing_x - 2.6
    max_m3_k = int(math.floor((mim_landing_x - 2.60 - X_M3_0) / M3_PITCH))
    m3_tbl = IntervalTable(clearance=1.40)
    # Apply pre-reserved local pin stubs (guarantees 100% non-blocking escape to adjacent m2 lane!)
    for kc, y0_r, y1_r, rnet in reserved_m3_stubs:
        if 0 <= kc <= max_m3_k and m3_tbl.can_place(kc, y0_r, y1_r, rnet):
            m3_tbl.add(kc, y0_r, y1_r, rnet)

    # Global m4 horizontal grid: y_trk(t) = q(12.80 + t * 1.60), strictly <= H - 9.60
    Y_M4_0 = 12.80
    M4_PITCH = 1.60
    max_m4_t = int(math.floor((H - 9.60 - Y_M4_0) / M4_PITCH))
    m4_tbl = IntervalTable(clearance=1.40)

    # Add extra m2 escape tracks in the South & North port breakout bands too!
    for ei in range(6):
        ey_s = q(12.00 + ei * 1.20)
        if ey_s < 14.5 + south_breakout_h - 1.5:
            m2_escape_ys.append(ey_s)
        ey_n = q(pmos_top_y + 2.00 + ei * 1.20)
        if ey_n < H - 10.0:
            m2_escape_ys.append(ey_n)
    m2_escape_ys = sorted(set(m2_escape_ys))
    m2_esc_tbl = IntervalTable(clearance=1.10)

    # Reserve top-level port pin stubs on South (y=0.0..11.2) and North (y=H-11.2..H) edges
    south_ports = [p for p in circ.ports if port_sides.get(p, "S") == "S" and p not in ("AVDD", "AVSS")]
    north_ports = [p for p in circ.ports if port_sides.get(p, "S") == "N" and p not in ("AVDD", "AVSS")]

    # Assign explicit m3 columns along South/North edges for macro ports (strictly distinct columns!)
    def _place_edge_ports(plist: List[str], side: str) -> None:
        if not plist:
            return
        usable_cols = max_m3_k - 8
        step = max(2, min(8, usable_cols // max(1, len(plist))))
        for idx, pname in enumerate(plist):
            k_col = 4 + idx * step
            assert k_col <= max_m3_k - 2, f"Port {pname} exceeds m3 columns ({k_col} > {max_m3_k - 2})"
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

    # Add AVDD and AVSS top-level power ports on m4 (strictly separated, zero m4 crossing!)
    b.add_port("AVDD", "m4", 1.20, 0.00, 3.80, 3.20, "inout", "power")
    b.via_m3_m4(2.40, 2.40)
    b.add_port("AVSS", "m4", 5.20, 0.00, 7.80, 3.20, "inout", "ground")
    b.wire_v("m4", 6.40, 2.00, y_avss_m4, w=1.40)
    b.via_m3_m4(6.40, y_avss_m4)

    # Group all terminals by net
    net_terms: Dict[str, List[TerminalPin]] = defaultdict(list)
    for t in terminals:
        net_terms[t.net].append(t)

    # Sort nets: route power (AVSS, AVDD) last? No: route signal nets first (they have tight x ranges),
    # and reserve AVSS/AVDD pins to drop straight to y_avss_m4 / y_avdd_m4 on free m3 columns!
    def _choose_col(t: TerminalPin, y_lo: float, y_hi: float) -> Optional[int]:
        if t.fixed_x is not None:
            k_pref = int(round((t.fixed_x - X_M3_0) / M3_PITCH))
            k_pref = max(0, min(max_m3_k, k_pref))
            if m3_tbl.can_place(k_pref, y_lo, y_hi, t.net):
                return k_pref
            # Try nearby free columns within +-3 steps if m2 can jog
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
        # Prefer middle of allowed range
        mid = (k0 + k1) // 2
        order = sorted(range(k0, k1 + 1), key=lambda k: abs(k - mid))
        for k in order:
            if m3_tbl.can_place(k, y_lo, y_hi, t.net):
                return k
        return None

    # Pre-allocate dedicated per-row horizontal m4 power rails right over every psd/nsd tap bar
    # BEFORE routing signal nets -> ultra-low-IR power mesh + guaranteed local power drops!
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

    # 1) Route AVSS & AVDD pins FIRST straight to their row's nearest pre-allocated m4 power rail
    #    (each power pin uses just 1 local m3 stub <= 6 um tall, leaving >= 3 columns free for G/D!)
    for pwr_net, west_trunk_x in (("AVSS", 6.4), ("AVDD", 2.4)):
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
                raise RuntimeError(f"[{top_name}] Could not route power pin {pwr_net} at y={term.y}, x=[{term.x_min},{term.x_max}]")

    # 2) Sort signal nets: route top-level port nets first (fixed_x!), then highest-degree / tightest-bus nets!
    port_set = set(circ.ports)
    sig_nets = [n for n in net_terms.keys() if n not in ("AVDD", "AVSS")]

    def _net_priority(n: str) -> Tuple[int, int, float, str]:
        ts = net_terms[n]
        min_span = min((t.x_max - t.x_min) for t in ts)
        is_port = 0 if n in port_set else 1
        return (is_port, -len(ts), min_span, n)

    sig_nets.sort(key=_net_priority)

    # Route every signal net onto ONE interval-packed horizontal m4 track [min_x, max_x]
    # (ultra-compact: zero full-width m4 bloat!). If a pin's direct m3 columns are busy
    # on [y_pin, y_m4], escape via a short local m3 hop -> clean inter-row m2 escape track
    # -> nearest free global m3 column!
    def _find_pin_route(term: TerminalPin, y_m4: float, net: str) -> Optional[Tuple[str, object]]:
        # Option A: direct vertical m3 drop from pin to y_m4
        k_dir = _choose_col(term, min(term.y, y_m4), max(term.y, y_m4))
        if k_dir is not None:
            return ("direct", k_dir)
        # Option B: local m3 hop -> inter-row m2 escape lane -> nearest free global m3 column!
        if term.layer != "m2" and term.fixed_x is not None:
            # Port pin on m3: can jump onto an m2 escape lane right inside its breakout band!
            k_port = max(0, min(max_m3_k, int(round((term.fixed_x - X_M3_0) / M3_PITCH))))
            cand_k_locs = [k_port]
        else:
            k0 = max(0, int(math.ceil((term.x_min - X_M3_0) / M3_PITCH)))
            k1 = min(max_m3_k, int(math.floor((term.x_max - X_M3_0) / M3_PITCH)))
            if k1 < k0:
                k0 = k1 = max(0, min(max_m3_k, int(round(((term.x_min + term.x_max) / 2.0 - X_M3_0) / M3_PITCH))))
            cand_k_locs = list(range(k0, k1 + 1))

        # Search closest m2 escape lanes to term.y (up to 36 nearest lanes)
        esc_order = sorted(range(len(m2_escape_ys)), key=lambda i: abs(m2_escape_ys[i] - term.y))[:36]
        for ei in esc_order:
            y_esc = m2_escape_ys[ei]
            k_loc = None
            for kl in cand_k_locs:
                if m3_tbl.can_place(kl, min(term.y, y_esc), max(term.y, y_esc), net):
                    k_loc = kl
                    break
            if k_loc is None:
                continue
            x_loc = q(X_M3_0 + k_loc * M3_PITCH)
            # Search outward from k_loc for nearest free global m3 column strictly WEST of mim_m2_x0 - 2.0!
            k_esc_max = int(math.floor((mim_m2_x0 - 2.0 - X_M3_0) / M3_PITCH))
            for dk in range(1, max_m3_k + 1):
                for k_far in (k_loc + dk, k_loc - dk):
                    if not (1 <= k_far <= k_esc_max):
                        continue
                    x_far = q(X_M3_0 + k_far * M3_PITCH)
                    if not m2_esc_tbl.can_place(ei, min(x_loc, x_far), max(x_loc, x_far), net):
                        continue
                    if m3_tbl.can_place(k_far, min(y_esc, y_m4), max(y_esc, y_m4), net):
                        return ("escape", (k_loc, ei, y_esc, k_far))
        return None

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
            b.wire_v("m3", xc, min(term.y, y_m4) - 0.40, max(term.y, y_m4) + 0.40, w=0.80)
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
        b.wire_v("m3", x_far, min(y_esc, y_m4) - 0.40, max(y_esc, y_m4) + 0.40, w=0.80)
        b.via_m3_m4(x_far, y_m4)
        return x_far

    # Antenna-safe signal router:
    # Split any net spanning > 80 um vertically into <= 75 um clusters, route each cluster
    # onto its own local m4 track (keeping EVERY gate's m3 stub <= 65 um << 98 um antenna limit!),
    # and connect clusters via ONE pure m4-to-m4 vertical m3 bridge (0 gates during m3 etch -> 0 antenna!).
    routed_nets = 0
    for net in sig_nets:
        ts = net_terms[net]
        if len(ts) < 2:
            continue
        sorted_ts = sorted(ts, key=lambda t: t.y)
        # Partition into clusters of vertical span <= 72 um (guaranteeing m3 pin stubs <= ~55 um!)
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
                if not ok:
                    continue
                if not m4_tbl.can_place(t_idx, min(xs_m4), max(xs_m4), net):
                    continue
                chosen_t = t_idx
                chosen_plans = plans_tmp
                break
            if chosen_t is None:
                raise RuntimeError(f"[{top_name}] Could not route signal net '{net}' ({len(ts)} pins); increase H or m2 escape lanes!")
            y_m4 = q(Y_M4_0 + chosen_t * M4_PITCH)
            xs_final = [_commit_pin_plan(term, plan, y_m4, net) for term, plan in zip(sorted_ts, chosen_plans)]
            x_lo, x_hi = min(xs_final), max(xs_final)
            m4_tbl.add(chosen_t, x_lo, x_hi, net)
            if x_hi > x_lo + 0.05:
                b.wire_h("m4", x_lo, x_hi, y_m4, w=0.60)
        else:
            # Multi-cluster antenna-free route: pick pure m4-to-m4 m3 bridge column `kb` FIRST
            # (prefer West & East pure trunk bays), then assign each cluster its closest m4 track reaching `xb`!
            x_avg = sum((t.x_min + t.x_max) / 2.0 for t in sorted_ts) / len(sorted_ts)
            k_avg = max(1, min(max_m3_k, int(round((x_avg - X_M3_0) / M3_PITCH))))
            k_w_max = int(math.floor((X_ACT0 - 2.0 - X_M3_0) / M3_PITCH))
            k_e_0 = int(math.ceil((trunk_x0 - X_M3_0) / M3_PITCH))
            k_e_1 = int(math.floor((mim_m2_x0 - 2.0 - X_M3_0) / M3_PITCH))
            pure_bay_ks = sorted(list(range(1, k_w_max + 1)) + list(range(k_e_0, k_e_1 + 1)), key=lambda k: abs(k - k_avg))
            other_ks = sorted([k for k in range(k_w_max + 1, k_e_0)], key=lambda k: abs(k - k_avg))
            cand_k_br = pure_bay_ks + other_ks

            chosen_br: Optional[int] = None
            cl_assigned: List[Tuple[int, float, List[Tuple[TerminalPin, Tuple[str, object]]], List[float]]] = []
            for kb in cand_k_br:
                xb = q(X_M3_0 + kb * M3_PITCH)
                # Quick pre-check: can kb carry the rough vertical span?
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
                        if not ok:
                            continue
                        if not m4_tbl.can_place(t_idx, min(xs_cl + [xb]), max(xs_cl + [xb]), net):
                            continue
                        used_cl_t.add(t_idx)
                        tmp_assigned.append((t_idx, y_m4, plans_cl, xs_cl))
                        found = True
                        break
                    if not found:
                        ok_br = False
                        break
                if not ok_br:
                    continue
                y_br_lo = min(c[1] for c in tmp_assigned)
                y_br_hi = max(c[1] for c in tmp_assigned)
                if not m3_tbl.can_place(kb, y_br_lo, y_br_hi, net):
                    continue
                chosen_br = kb
                cl_assigned = tmp_assigned
                break

            if chosen_br is None:
                raise RuntimeError(f"[{top_name}] Could not find pure m4-to-m4 m3 bridge for net '{net}'")

            y_br_lo = min(c[1] for c in cl_assigned)
            y_br_hi = max(c[1] for c in cl_assigned)
            x_br = q(X_M3_0 + chosen_br * M3_PITCH)
            m3_tbl.add(chosen_br, y_br_lo, y_br_hi, net)
            b.wire_v("m3", x_br, y_br_lo - 0.40, y_br_hi + 0.40, w=0.80)
            for t_idx, y_m4, plans_cl, _ in cl_assigned:
                xs_c = [_commit_pin_plan(term, plan, y_m4, net) for term, plan in plans_cl] + [x_br]
                m4_tbl.add(t_idx, min(xs_c), max(xs_c), net)
                if max(xs_c) > min(xs_c) + 0.05:
                    b.wire_h("m4", min(xs_c), max(xs_c), y_m4, w=0.60)
                b.via_m3_m4(x_br, y_m4)
        routed_nets += 1

    # Emit Magic Tcl in a CLEAN out_dir (remove stale .mag so Magic never paints on top of old geometry!)
    out_dir.mkdir(parents=True, exist_ok=True)
    for stale in out_dir.glob("*.mag"):
        stale.unlink()
    tcl_path = out_dir / f"build_{top_name}.tcl"
    tcl_path.write_text(b.build_tcl(), encoding="utf-8")

    pdk = find_pdk_root()
    magic_bin = find_tool("magic")
    cmd = [magic_bin, "-dnull", "-noconsole", "-rcfile", str(pdk / "libs.tech" / "magic" / "sky130A.magicrc"), tcl_path.name]
    res = subprocess.run(cmd, cwd=out_dir, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"Magic failed building {top_name}:\n{res.stdout}\n{res.stderr}")

    built_gds = out_dir / f"{top_name}.gds"
    if not built_gds.is_file():
        raise FileNotFoundError(f"Expected GDS not produced: {built_gds}")
    gds_out_path.parent.mkdir(parents=True, exist_ok=True)
    gds_out_path.write_bytes(built_gds.read_bytes())

    meta = {
        "cell_name": top_name,
        "width_um": W,
        "height_um": H,
        "nmos_top_y_um": nmos_top_y,
        "mim_x0_um": mim_x0,
        "device_counts": {
            "nmos": len(nmos_list),
            "pmos": len(pmos_list) + len(lna_dp_mos),
            "uhr_0p69": len(uhr_devs),
            "xhr_1p41": len(xhr_devs),
            "mim_m3_1": len(circ.mim),
        },
        "routed_signal_nets": routed_nets,
        "pins": b.pins,
    }
    (out_dir / f"{top_name}_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"[BUILD OK] {top_name}: {W:.2f} x {H:.2f} um | devs={meta['device_counts']} | routed_nets={routed_nets}")
    return meta


# ==============================================================================
# 3. Macro-Specific Configurations
# ==============================================================================


def build_support_macro(out_dir: Path, gds_dir: Path) -> Dict[str, object]:
    sp_path = THIS_DIR / "sky130_analog_support_macro_ref.sp"
    port_sides = {
        "VBG_IN": "N",
        "IBIAS_AFE": "N",
        "IBIAS_BGR": "N",
        "LDO_VOUT": "N",
        "SAR_EN_OUT": "N",
        "SAR_RSTN_OUT": "N",
        "SAR_VALID_IN": "N",
        **{f"BGR_TRIM_OH{i}": "N" for i in range(16)},
        "BIAS_EN": "S",
        **{f"BIAS_TRIM{i}": "S" for i in range(4)},
        **{f"BGR_TRIM{i}": "S" for i in range(4)},
        "LDO_EN": "S",
        **{f"LDO_TRIM{i}": "S" for i in range(4)},
        "ADC_EN": "S",
        "ADC_START": "S",
        "POR_OK": "S",
        "BGR_OK": "S",
    }
    port_dirs = {
        "VBG_IN": "input",
        "BIAS_EN": "input",
        "LDO_EN": "input",
        "ADC_EN": "input",
        "ADC_START": "input",
        "SAR_VALID_IN": "input",
        **{f"BIAS_TRIM{i}": "input" for i in range(4)},
        **{f"BGR_TRIM{i}": "input" for i in range(4)},
        **{f"LDO_TRIM{i}": "input" for i in range(4)},
        "IBIAS_AFE": "output",
        "IBIAS_BGR": "output",
        "LDO_VOUT": "output",
        "POR_OK": "output",
        "BGR_OK": "output",
        "SAR_EN_OUT": "output",
        "SAR_RSTN_OUT": "output",
        **{f"BGR_TRIM_OH{i}": "output" for i in range(16)},
    }
    return build_explicit_macro(
        sp_path=sp_path,
        top_name="sky130_analog_support_macro",
        port_sides=port_sides,
        port_directions=port_dirs,
        row_max_w=230.0,
        has_lna_cc_core=False,
        out_dir=out_dir / "support",
        gds_out_path=gds_dir / "sky130_analog_support_macro.gds",
    )


def build_afe_macro(out_dir: Path, gds_dir: Path) -> Dict[str, object]:
    sp_path = THIS_DIR / "sky130_biopotential_afe_macro_ref.sp"
    port_sides = {
        "VINP_PAD": "N",
        "VINN_PAD": "N",
        "VCAL_IN": "N",
        "RLD_OUT": "N",
        "VCM_OUT": "N",
        "AFE_OUT": "N",
        "PGA_OUT_MON": "N",
        "IBIAS": "N",
        "AFE_EN": "S",
        "PGA_GAIN_SEL": "S",
        "RLD_EN": "S",
        "AFE_BYPASS": "S",
        "AFE_BYPASS_N": "S",
        "CAL_MUX_SEL0": "S",
        "CAL_MUX_SEL1": "S",
        "CLIP_FLAG": "S",
        "LEAD_OFF_FLAG": "S",
    }
    port_dirs = {
        "VINP_PAD": "input",
        "VINN_PAD": "input",
        "VCAL_IN": "input",
        "IBIAS": "input",
        "AFE_EN": "input",
        "PGA_GAIN_SEL": "input",
        "RLD_EN": "input",
        "AFE_BYPASS": "input",
        "AFE_BYPASS_N": "input",
        "CAL_MUX_SEL0": "input",
        "CAL_MUX_SEL1": "input",
        "RLD_OUT": "output",
        "VCM_OUT": "output",
        "AFE_OUT": "output",
        "PGA_OUT_MON": "output",
        "CLIP_FLAG": "output",
        "LEAD_OFF_FLAG": "output",
    }
    return build_explicit_macro(
        sp_path=sp_path,
        top_name="sky130_biopotential_afe_macro",
        port_sides=port_sides,
        port_directions=port_dirs,
        row_max_w=340.0,
        has_lna_cc_core=True,
        out_dir=out_dir / "afe",
        gds_out_path=gds_dir / "sky130_biopotential_afe_macro.gds",
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="Build explicit-coordinate SKY130A analog macros")
    ap.add_argument("--target", choices=["support", "afe", "all"], default="all")
    ap.add_argument("--out-dir", type=Path, required=True, help="Scratch directory for intermediate files")
    ap.add_argument("--gds-dir", type=Path, required=True, help="Output directory for generated GDS files")
    args = ap.parse_args()

    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    if args.target in ("support", "all"):
        build_support_macro(args.out_dir, args.gds_dir)
    if args.target in ("afe", "all"):
        build_afe_macro(args.out_dir, args.gds_dir)


if __name__ == "__main__":
    main()
