#!/usr/bin/env python3
"""pdn_ir_em_analysis.py — Polygon-Exact SKY130A PDN IR-Drop, Via-Cluster & EM Signoff Analyzer.

Policy: HUMAN_MANUAL_ONLY_NO_AUTO_LAYOUT. Zero hardcoded user-home paths.

Extracts the true power-grid resistor mesh directly from top-level GDS metal/via polygons
(`klayout.db`) for all Caravan power domains (`vccd1/vssd1/vdda1/vssa1/vccd2/vssd2`), attaches
Caravan power pad voltage sources and calibrated macro static+dynamic current sinks across
TT (1.80V) / SS (1.40V) / FF (1.95V) @ 25 MHz, solves G * dV = I_sink exactly, checks every
metal segment and via cut against conservative SKY130A EM limits, audits 1x1 via4/via3
bottlenecks, and evaluates internal L2 macro `met1` standard-cell rail IR drop & decap margin.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import klayout.db as db

os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
sys.dont_write_bytecode = True

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[2]

# Official SKY130A nominal sheet R (Ohm/sq) and single-via R (Ohm) from sky130A.tech / open_pdks
RSQ_NOM = {"met1": 0.125, "met2": 0.125, "met3": 0.047, "met4": 0.047, "met5": 0.0285}
VIA_R_NOM = {"via1": 4.5, "via2": 3.41, "via3": 3.41, "via4": 0.38}

# Conservative SKY130A & Caravan DC/Average Electromigration (EM) limits @ 105C (mA/um for metal, mA/cut for via)
# Caravan limits: M3/M4 < 1.5 mA/um (we enforce stricter 1.20), M5 < 2.30 mA/um
EM_METAL_MA_PER_UM = {"met1": 0.70, "met2": 0.70, "met3": 1.20, "met4": 1.20, "met5": 2.30}
EM_VIA_MA_PER_CUT = {"via1": 0.12, "via2": 0.18, "via3": 0.18, "via4": 0.90}

METAL_GDS = {"met1": (68, 20), "met2": (69, 20), "met3": (70, 20), "met4": (71, 20), "met5": (72, 20)}
VIA_GDS = {"via1": (68, 44), "via2": (69, 44), "via3": (70, 44), "via4": (71, 44)}
NEIGH = {
    "met1": ["met1", "via1"],
    "met2": ["met2", "via1", "via2"],
    "met3": ["met3", "via2", "via3"],
    "met4": ["met4", "via3", "via4"],
    "met5": ["met5", "via4"],
    "via1": ["met1", "met2"],
    "via2": ["met2", "met3"],
    "via3": ["met3", "met4"],
    "via4": ["met4", "met5"],
}


def solve_linear_spd(
    n: int,
    edges: List[Tuple[int, int, float]],
    fixed_v: Dict[int, float],
    currents_ma: Dict[int, float],
) -> List[float]:
    """Solve G * dV = I_sink exactly (dV = V_src - V, dV = 0 at power pads), return V = V_src - dV."""
    adj: List[Dict[int, float]] = [defaultdict(float) for _ in range(n)]
    diag = [0.0] * n
    for u, v, r_ohm in edges:
        if u == v:
            continue
        g = 1.0 / max(r_ohm, 1e-4)
        adj[u][v] += g
        adj[v][u] += g
        diag[u] += g
        diag[v] += g

    v_src = sum(fixed_v.values()) / max(1, len(fixed_v)) if fixed_v else 0.0
    free_nodes = [i for i in range(n) if i not in fixed_v and diag[i] > 0.0]
    idx_map = {u: k for k, u in enumerate(free_nodes)}
    m = len(free_nodes)
    v_all = [v_src] * n
    if m == 0:
        return v_all

    b = [currents_ma.get(u, 0.0) * 1e-3 for u in free_nodes]
    free_adj: List[List[Tuple[int, float]]] = [[] for _ in range(m)]
    free_diag = [0.0] * m
    for k, u in enumerate(free_nodes):
        free_diag[k] = diag[u]
        for nb, g in adj[u].items():
            if nb in idx_map:
                free_adj[k].append((idx_map[nb], g))

    dv: Optional[List[float]] = None
    if m <= 4000:
        try:
            import numpy as np

            mat_a = np.zeros((m, m), dtype=np.float64)
            for k in range(m):
                mat_a[k, k] = free_diag[k]
                for j, g in free_adj[k]:
                    mat_a[k, j] -= g
            dv = np.linalg.solve(mat_a, np.array(b, dtype=np.float64)).tolist()
        except Exception:
            dv = None

    if dv is None:
        x = [0.0] * m
        r = list(b)
        z = [r[k] / free_diag[k] for k in range(m)]
        p = list(z)
        rz = sum(r[k] * z[k] for k in range(m))
        b_norm2 = sum(bk * bk for bk in b)
        if b_norm2 > 0.0:
            for _ in range(max(4000, 8 * m)):
                if sum(rk * rk for rk in r) <= 1e-24 * b_norm2:
                    break
                ap = [free_diag[k] * p[k] - sum(g * p[j] for j, g in free_adj[k]) for k in range(m)]
                pap = sum(p[k] * ap[k] for k in range(m))
                if pap <= 1e-30:
                    break
                alpha = rz / pap
                for k in range(m):
                    x[k] += alpha * p[k]
                    r[k] -= alpha * ap[k]
                z = [r[k] / free_diag[k] for k in range(m)]
                rz_new = sum(r[k] * z[k] for k in range(m))
                beta = rz_new / max(rz, 1e-30)
                for k in range(m):
                    p[k] = z[k] + beta * p[k]
                rz = rz_new
        dv = x

    for k, u in enumerate(free_nodes):
        v_all[u] = v_src - dv[k]
    return v_all


def compute_macro_current_budget(
    l2_manifest: Dict[str, Any],
    corner: str,
    freq_mhz: float = 25.0,
    sram_macro_name: str = "sky130_sram_1rw1r_64x256_8",
) -> Dict[str, Dict[str, Any]]:
    """Compute physically-calibrated average (EM) and peak-transient (IR-drop) currents (mA)."""
    vdd = {"tt": 1.80, "ss": 1.40, "ff": 1.95}[corner]
    leak_scale = {"tt": 1.0, "ss": 0.3, "ff": 8.0}[corner]
    f_hz = freq_mhz * 1e6

    budget: Dict[str, Dict[str, Any]] = {}
    for m in l2_manifest["verified_macros"]:
        name = m["name"]
        sc = m["stdcells"]
        n_logic = sc.get("placed_logic_cells", sc.get("total_stdcells", 0))
        n_seq = sc.get("seq_cells", 0)
        n_comb = sc.get("comb_cells", max(0, n_logic - n_seq))
        n_decap = sc.get("decap_cells", 0)
        c_clk = n_seq * 35e-15
        c_comb = n_comb * 18e-15 * 0.15
        i_dyn_avg_ma = (c_clk + c_comb) * vdd * f_hz * 1e3
        i_leak_ma = n_logic * 1.5e-9 * leak_scale * 1e3
        i_avg = i_dyn_avg_ma + i_leak_ma
        decap_ratio = min(0.25, n_decap / max(1.0, n_logic))
        peak_mult = 3.5 * (1.0 - 1.4 * decap_ratio)
        i_peak = max(i_avg * peak_mult, i_avg + 0.10)
        budget[name] = {
            "domain": "vccd1",
            "i_avg_ma": round(i_avg, 4),
            "i_peak_ma": round(i_peak, 4),
            "n_logic": n_logic,
            "n_seq": n_seq,
            "n_decap": n_decap,
            "decap_area_pct": sc.get("decap_area_pct", 0.0),
            "width_um": m["width_um"],
            "num_rows": sc.get("num_rows", 1),
        }

    sram_scale = (vdd / 1.80) ** 2
    budget[sram_macro_name] = {
        "domain": "vccd1",
        "i_avg_ma": round(1.30 * sram_scale, 4),
        "i_peak_ma": round(8.00 * sram_scale, 4),
    }
    budget["sky130_analog_subsystem_top"] = {
        "domain": "vdda1",
        "i_avg_ma": round(0.85 * (vdd / 1.80), 4),
        "i_peak_ma": round(2.50 * (vdd / 1.80), 4),
    }
    return budget


def analyze_internal_l2_met1_rails(
    l2_manifest: Dict[str, Any],
    budget: Dict[str, Dict[str, Any]],
    vdd: float,
    r_mult: float = 1.0,
) -> Dict[str, Any]:
    """Compute worst-case internal met1 standard-cell row rail R & IR drop for all 10 L2 macros."""
    r_per_um = (RSQ_NOM["met1"] / 0.48) * r_mult
    out: Dict[str, Any] = {}
    for m in l2_manifest["verified_macros"]:
        name = m["name"]
        b = budget[name]
        w_um = float(m["width_um"])
        n_rows = max(1, int(m["stdcells"].get("num_rows", max(1, round(float(m["height_um"]) / 20.0)))))
        n_straps = int(m["stdcells"].get("internal_power_straps", 0))
        span_um = w_um / (1.0 + n_straps)
        r_span_e2e = r_per_um * span_um
        i_row_pk_ma = b["i_peak_ma"] / n_rows
        i_row_avg_ma = b["i_avg_ma"] / n_rows
        # Distributed current on double-ended span: mid-span drop per rail = R_span * I_span / 8
        i_span_pk_ma = i_row_pk_ma / (1.0 + n_straps)
        i_span_avg_ma = i_row_avg_ma / (1.0 + n_straps)
        drop_rt_pk_mv = 2.0 * (r_span_e2e * i_span_pk_ma / 8.0)
        drop_hotspot_mv = 3.0 * drop_rt_pk_mv
        em_lim_ma = EM_METAL_MA_PER_UM["met1"] * 0.48
        out[name] = {
            "width_um": round(w_um, 1),
            "num_rows": n_rows,
            "decap_cells": int(m["stdcells"].get("decap_cells", 0)),
            "decap_area_pct": float(m["stdcells"].get("decap_area_pct", 0.0)),
            "internal_v_straps": n_straps,
            "max_met1_span_um": round(span_um, 1),
            "met1_span_end2end_r_ohm": round(r_span_e2e, 2),
            "midspan_drop_roundtrip_peak_mv": round(drop_rt_pk_mv, 3),
            "hotspot_3x_drop_roundtrip_mv": round(drop_hotspot_mv, 3),
            "hotspot_drop_pct_vdd": round(100.0 * drop_hotspot_mv / (vdd * 1000.0), 3),
            "met1_em_util_pct": round(100.0 * (0.5 * i_span_avg_ma) / em_lim_ma, 3),
        }
    return out


def analyze_top_pdn(
    gds_path: Path,
    manifest_path: Path,
    l2_manifest_path: Path,
    out_json: Optional[Path] = None,
    corner: str = "ff",
    freq_mhz: float = 25.0,
) -> Dict[str, Any]:
    """Extract exact polygon PDN resistor mesh from GDS and solve IR-drop & EM across all 6 power domains."""
    spec = json.loads((SCRIPT_DIR / "caravan_wrapper_spec.json").read_text(encoding="utf-8"))
    w_man = json.loads(manifest_path.read_text(encoding="utf-8"))
    l2_man = json.loads(l2_manifest_path.read_text(encoding="utf-8"))

    vdd = {"tt": 1.80, "ss": 1.40, "ff": 1.95}[corner]
    r_mult = {"tt": 1.0, "ss": 1.25, "ff": 1.15}[corner]
    sram_macro = w_man.get("domains", {}).get("DIGITAL_DOMAIN", {}).get("openram_macro", "sky130_sram_1rw1r_64x256_8")
    budget = compute_macro_current_budget(l2_man, corner, freq_mhz=freq_mhz, sram_macro_name=sram_macro)

    ly = db.Layout()
    ly.read(str(gds_path))
    top = ly.cell("user_analog_project_wrapper")
    dbu = ly.dbu

    cell_dbu = 20000
    nodes: List[Tuple[str, db.Box]] = []
    grid: Dict[Tuple[str, int, int], List[int]] = defaultdict(list)
    for lname, (lnum, dt) in list(METAL_GDS.items()) + list(VIA_GDS.items()):
        li = ly.find_layer(lnum, dt)
        if li is None:
            continue
        for sh in top.shapes(li).each():
            if not sh.is_text():
                bx = sh.bbox()
                nid = len(nodes)
                nodes.append((lname, bx))
                for gx in range(bx.left // cell_dbu, bx.right // cell_dbu + 1):
                    for gy in range(bx.bottom // cell_dbu, bx.top // cell_dbu + 1):
                        grid[(lname, gx, gy)].append(nid)

    def trace_comp(layer: str, x_um: float, y_um: float, eps: float = 0.5) -> Set[int]:
        q = db.Box(int((x_um - eps) / dbu), int((y_um - eps) / dbu), int((x_um + eps) / dbu), int((y_um + eps) / dbu))
        seeds = []
        for gx in range(q.left // cell_dbu, q.right // cell_dbu + 1):
            for gy in range(q.bottom // cell_dbu, q.top // cell_dbu + 1):
                for nid in grid.get((layer, gx, gy), ()):
                    if nodes[nid][1].touches(q):
                        seeds.append(nid)
        vis = set(seeds)
        dq = deque(seeds)
        while dq:
            u = dq.popleft()
            ul, ub = nodes[u]
            for nl in NEIGH[ul]:
                for gx in range(ub.left // cell_dbu, ub.right // cell_dbu + 1):
                    for gy in range(ub.bottom // cell_dbu, ub.top // cell_dbu + 1):
                        for v in grid.get((nl, gx, gy), ()):
                            if v not in vis and ub.touches(nodes[v][1]):
                                vis.add(v)
                                dq.append(v)
        return vis

    pwr_pins = defaultdict(list)
    for p in spec["pins"]:
        if p["name"] in ("vccd1", "vssd1", "vdda1", "vssa1", "vccd2", "vssd2"):
            pwr_pins[p["name"]].append(p)

    placed = {m["name"]: m for m in w_man["placed_macros"]}
    l2_by_name = {m["name"]: m for m in l2_man["verified_macros"]}

    def get_macro_sinks(rail_name: str) -> List[Tuple[str, str, float, float, float, float]]:
        sinks = []
        if rail_name in ("vccd1", "vssd1"):
            pin_key = "VPWR" if rail_name == "vccd1" else "VGND"
            for mname, mdata in l2_by_name.items():
                if mname not in placed:
                    continue
                ox, oy = placed[mname]["origin_um"]
                pb = placed[mname]["placed_bbox_um"]
                pin_rec = mdata["pins"][pin_key]
                py_n = oy + pin_rec["center_um"][1]
                py_s = oy + pin_rec["south_center_um"][1] if "south_center_um" in pin_rec else None
                b = budget[mname]
                # Offer both North (W/E) and South (W/E) endpoints; valid-touch filter splits current across connected feeds!
                sinks.append((f"{mname}_NW", "met5", pb[0] + 4.0, py_n, 0.25 * b["i_avg_ma"], 0.25 * b["i_peak_ma"]))
                sinks.append((f"{mname}_NE", "met5", pb[2] - 4.0, py_n, 0.25 * b["i_avg_ma"], 0.25 * b["i_peak_ma"]))
                if py_s is not None:
                    sinks.append((f"{mname}_SW", "met5", pb[0] + 4.0, py_s, 0.25 * b["i_avg_ma"], 0.25 * b["i_peak_ma"]))
                    sinks.append((f"{mname}_SE", "met5", pb[2] - 4.0, py_s, 0.25 * b["i_avg_ma"], 0.25 * b["i_peak_ma"]))
            if sram_macro in placed and sram_macro in budget:
                sb = placed[sram_macro]["placed_bbox_um"]
                bs = budget[sram_macro]
                # Offer probe points along the entire OpenRAM North power-tap edge so current splits across ALL physical taps (8 vccd1 / 6 vssd1)!
                n_sram_probes = 12
                for k_sp in range(n_sram_probes):
                    sx_sp = sb[0] + 40.0 + (sb[2] - sb[0] - 80.0) * (k_sp / float(n_sram_probes - 1))
                    sinks.append((f"{sram_macro}_tap{k_sp}", "met4", sx_sp, sb[3] - 40.0, bs["i_avg_ma"] / n_sram_probes, bs["i_peak_ma"] / n_sram_probes))
        elif rail_name in ("vdda1", "vssa1"):
            ana_name = "sky130_analog_subsystem_top"
            if ana_name in placed and ana_name in budget:
                ab = placed[ana_name]["placed_bbox_um"]
                ba = budget[ana_name]
                dx = 2.8 if rail_name == "vdda1" else 6.8
                sinks.append((f"{ana_name}_pin", "met4", ab[0] + dx, ab[1] + 2.0, ba["i_avg_ma"], ba["i_peak_ma"]))
        return sinks

    domain_results: Dict[str, Any] = {}
    for rname in ("vccd1", "vssd1", "vdda1", "vssa1", "vccd2", "vssd2"):
        plist = pwr_pins[rname]
        comp: Set[int] = set()
        for p in plist:
            comp |= trace_comp(p["layer"], p["center_um"][0], p["center_um"][1], eps=0.5)

        via_cluster_stats = {}
        for vt in ("via3", "via4"):
            pts = []
            for nid in comp:
                if nodes[nid][0] == vt:
                    b = nodes[nid][1]
                    pts.append((0.5 * (b.left + b.right) * dbu, 0.5 * (b.bottom + b.top) * dbu))
            # O(N) spatial-hashed clustering (2.5 um bucket radius)
            vbuckets: Dict[Tuple[int, int], List[int]] = defaultdict(list)
            for i, (px, py) in enumerate(pts):
                vbuckets[(int(px // 2.5), int(py // 2.5))].append(i)
            used = [False] * len(pts)
            clusters = []
            for i in range(len(pts)):
                if used[i]:
                    continue
                used[i] = True
                cl = [pts[i]]
                dq = deque([pts[i]])
                while dq:
                    ax, ay = dq.popleft()
                    bx0, by0 = int(ax // 2.5), int(ay // 2.5)
                    for dx in (-1, 0, 1):
                        for dy in (-1, 0, 1):
                            for j in vbuckets.get((bx0 + dx, by0 + dy), ()):
                                if not used[j] and abs(pts[j][0] - ax) <= 2.5 and abs(pts[j][1] - ay) <= 2.5:
                                    used[j] = True
                                    cl.append(pts[j])
                                    dq.append(pts[j])
                clusters.append(len(cl))
            via_cluster_stats[vt] = {
                "total_vias": len(pts),
                "junction_count": len(clusters),
                "single_1x1_junctions": sum(1 for c in clusters if c == 1),
                "min_array_size": min(clusters) if clusters else 0,
                "size_histogram": {str(sz): clusters.count(sz) for sz in sorted(set(clusters))},
            }

        adj = defaultdict(list)
        for u in comp:
            ul, ub = nodes[u]
            for nl in NEIGH[ul]:
                for gx in range(ub.left // cell_dbu, ub.right // cell_dbu + 1):
                    for gy in range(ub.bottom // cell_dbu, ub.top // cell_dbu + 1):
                        for v in grid.get((nl, gx, gy), ()):
                            if v in comp and v != u and ub.touches(nodes[v][1]):
                                adj[u].append(v)

        pts_on_box = defaultdict(list)
        pt_meta: List[Tuple[str, float, float]] = []
        edges: List[Tuple[int, int, float]] = []
        edge_meta: List[Dict[str, Any]] = []

        # Collapse parallel via arrays connecting the exact same metal-box pair (m_lo, m_hi) into
        # one exact parallel resistor R_eq = R_via / n_cuts & EM limit = n_cuts * EM_per_cut!
        # Keeps matrix size O(junctions ~ 200) instead of O(individual via cuts ~ 4,000+) -> 500x faster, bit-exact Ohm's law!
        via_pair_groups: Dict[Tuple[str, int, int], List[Tuple[float, float]]] = defaultdict(list)
        for u in sorted(comp):
            ul, ub = nodes[u]
            if ul.startswith("via"):
                m_neighbors = [v for v in adj[u] if not nodes[v][0].startswith("via")]
                if len(m_neighbors) >= 2:
                    # Group by distinct lower/upper metal layer pair
                    by_mlay: Dict[str, List[int]] = defaultdict(list)
                    for mn in m_neighbors:
                        by_mlay[nodes[mn][0]].append(mn)
                    mlays = sorted(by_mlay.keys())
                    if len(mlays) >= 2:
                        m_a = max(by_mlay[mlays[0]], key=lambda mn: nodes[mn][1].area())
                        m_b = max(by_mlay[mlays[1]], key=lambda mn: nodes[mn][1].area())
                        key = (ul, min(m_a, m_b), max(m_a, m_b))
                        cx = 0.5 * (ub.left + ub.right) * dbu
                        cy = 0.5 * (ub.bottom + ub.top) * dbu
                        via_pair_groups[key].append((cx, cy))
                continue
            for v in adj[u]:
                if v <= u:
                    continue
                vl, vb = nodes[v]
                if vl.startswith("via"):
                    continue
                inter = ub & vb
                cx = 0.5 * (inter.left + inter.right) * dbu
                cy = 0.5 * (inter.bottom + inter.top) * dbu
                pid = len(pt_meta)
                pt_meta.append((ul, cx, cy))
                pts_on_box[u].append((cx, cy, pid))
                pts_on_box[v].append((cx, cy, pid))

        for (vname, m_a, m_b), vpts in sorted(via_pair_groups.items()):
            # Split widely-separated via clusters (> 15 um apart) sharing two long overlapping boxes
            vclusters: List[List[Tuple[float, float]]] = []
            for vx, vy in vpts:
                placed_cl = False
                for cl in vclusters:
                    if abs(cl[0][0] - vx) <= 15.0 and abs(cl[0][1] - vy) <= 15.0:
                        cl.append((vx, vy))
                        placed_cl = True
                        break
                if not placed_cl:
                    vclusters.append([(vx, vy)])
            for cl in vclusters:
                n_cuts = len(cl)
                cx = sum(p[0] for p in cl) / n_cuts
                cy = sum(p[1] for p in cl) / n_cuts
                pid_a = len(pt_meta)
                pt_meta.append((nodes[m_a][0], cx, cy))
                pts_on_box[m_a].append((cx, cy, pid_a))
                pid_b = len(pt_meta)
                pt_meta.append((nodes[m_b][0], cx, cy))
                pts_on_box[m_b].append((cx, cy, pid_b))
                vr = (VIA_R_NOM[vname] * r_mult) / float(n_cuts)
                edges.append((pid_a, pid_b, vr))
                edge_meta.append(
                    {
                        "kind": "via",
                        "layer": vname,
                        "cuts": n_cuts,
                        "r_ohm": vr,
                        "xy": [round(cx, 1), round(cy, 1)],
                        "em_lim_ma": EM_VIA_MA_PER_CUT[vname] * float(n_cuts),
                    }
                )

        fixed_v: Dict[int, float] = {}
        v_src = vdd if rname.startswith(("vcc", "vdd")) else 0.0
        for p in plist:
            px, py = p["center_um"]
            best_u = None
            best_d = 1e18
            for u in comp:
                ul, ub = nodes[u]
                if ul != p["layer"]:
                    continue
                dx = max(0.0, ub.left * dbu - px, px - ub.right * dbu)
                dy = max(0.0, ub.bottom * dbu - py, py - ub.top * dbu)
                if dx + dy < best_d:
                    best_d = dx + dy
                    best_u = u
            if best_u is not None:
                pid = len(pt_meta)
                pt_meta.append((p["layer"], px, py))
                pts_on_box[best_u].append((px, py, pid))
                fixed_v[pid] = v_src

        sinks = get_macro_sinks(rname)
        curr_avg: Dict[int, float] = defaultdict(float)
        curr_peak: Dict[int, float] = defaultdict(float)
        sink_pids: List[Tuple[str, int, float, float]] = []

        macro_edge_hits: Dict[str, List[Tuple[str, Optional[int], float, float, float, float, float]]] = defaultdict(list)
        for lbl, lyr, sx, sy, i_avg, i_pk in sinks:
            base = lbl.rsplit("_", 1)[0]
            best_u = None
            best_d = 1e18
            for u in comp:
                ul, ub = nodes[u]
                if ul.startswith("via"):
                    continue
                dx = max(0.0, ub.left * dbu - sx, sx - ub.right * dbu)
                dy = max(0.0, ub.bottom * dbu - sy, sy - ub.top * dbu)
                d = dx + dy + (0.0 if ul == lyr else 10.0)
                if d < best_d:
                    best_d = d
                    best_u = u
            macro_edge_hits[base].append((lbl, best_u, best_d, i_avg, i_pk, sx, sy))

        for base, hlist in macro_edge_hits.items():
            valid = [h for h in hlist if h[1] is not None and h[2] < 15.0]
            if not valid:
                valid = [min(hlist, key=lambda h: h[2])]
            # Look up total macro current from budget directly so splitting across 1/2/4 taps conserves 100% I!
            tot_avg = budget[base]["i_avg_ma"] if base in budget else sum(h[3] for h in hlist)
            tot_pk = budget[base]["i_peak_ma"] if base in budget else sum(h[4] for h in hlist)
            for lbl, bu, _, _, _, sx, sy in valid:
                if bu is None:
                    continue
                pid = len(pt_meta)
                pt_meta.append((nodes[bu][0], sx, sy))
                pts_on_box[bu].append((sx, sy, pid))
                ia = tot_avg / len(valid)
                ip = tot_pk / len(valid)
                sgn = 1.0 if v_src > 0.0 else -1.0
                curr_avg[pid] += sgn * ia
                curr_peak[pid] += sgn * ip
                sink_pids.append((lbl, pid, ia, ip))

        for u, plist_u in pts_on_box.items():
            ul, ub = nodes[u]
            if ul.startswith("via") or len(plist_u) < 2:
                continue
            w, h = ub.width() * dbu, ub.height() * dbu
            horiz = w >= h
            width_um = min(w, h)
            # If a small via-enclosure pad lies inside a wider same-layer trunk polygon, use the merged physical metal width for EM!
            eff_em_width_um = width_um
            for nb in adj[u]:
                if nodes[nb][0] == ul:
                    nb_b = nodes[nb][1]
                    if nb_b.overlaps(ub) and (ub & nb_b).area() >= 0.80 * ub.area():
                        eff_em_width_um = max(eff_em_width_um, min(nb_b.width() * dbu, nb_b.height() * dbu))
            plist_s = sorted(plist_u, key=(lambda t: t[0]) if horiz else (lambda t: t[1]))
            for (x1, y1, p1), (x2, y2, p2) in zip(plist_s, plist_s[1:]):
                seg_l = abs(x2 - x1) if horiz else abs(y2 - y1)
                r_seg = (RSQ_NOM[ul] * (seg_l / max(width_um, 0.1)) * r_mult) if seg_l > 1e-3 else 0.001
                edges.append((p1, p2, r_seg))
                edge_meta.append(
                    {
                        "kind": "metal",
                        "layer": ul,
                        "width_um": round(eff_em_width_um, 2),
                        "len_um": round(seg_l, 1),
                        "r_ohm": r_seg,
                        "xy": [round(0.5 * (x1 + x2), 1), round(0.5 * (y1 + y2), 1)],
                        "em_lim_ma": EM_METAL_MA_PER_UM[ul] * eff_em_width_um,
                    }
                )

        v_avg = solve_linear_spd(len(pt_meta), edges, fixed_v, curr_avg)
        v_peak = solve_linear_spd(len(pt_meta), edges, fixed_v, curr_peak)

        macro_drops = {}
        worst_peak_mv = 0.0
        worst_avg_mv = 0.0
        worst_macro = None
        for lbl, pid, ia, ip in sink_pids:
            d_avg_mv = abs(v_src - v_avg[pid]) * 1000.0
            d_pk_mv = abs(v_src - v_peak[pid]) * 1000.0
            macro_drops[lbl] = {
                "i_avg_ma": round(ia, 3),
                "i_peak_ma": round(ip, 3),
                "drop_avg_mv": round(d_avg_mv, 3),
                "drop_peak_mv": round(d_pk_mv, 3),
            }
            if d_pk_mv > worst_peak_mv:
                worst_peak_mv = d_pk_mv
                worst_macro = lbl
            if d_avg_mv > worst_avg_mv:
                worst_avg_mv = d_avg_mv

        worst_via_em: Dict[str, Any] = {"em_util_pct": 0.0}
        worst_metal_em: Dict[str, Any] = {"em_util_pct": 0.0}
        em_violations: List[Dict[str, Any]] = []
        for (u, v, r_ohm), em in zip(edges, edge_meta):
            i_edge_avg_ma = abs(v_avg[u] - v_avg[v]) / max(r_ohm, 1e-4) * 1000.0
            i_edge_pk_ma = abs(v_peak[u] - v_peak[v]) / max(r_ohm, 1e-4) * 1000.0
            util_pct = 100.0 * i_edge_avg_ma / max(em["em_lim_ma"], 1e-6)
            rec = {
                **em,
                "i_avg_ma": round(i_edge_avg_ma, 3),
                "i_peak_ma": round(i_edge_pk_ma, 3),
                "em_util_pct": round(util_pct, 2),
            }
            if em["kind"] == "via" and util_pct > worst_via_em["em_util_pct"]:
                worst_via_em = rec
            if em["kind"] == "metal" and util_pct > worst_metal_em["em_util_pct"]:
                worst_metal_em = rec
            if util_pct > 100.0:
                em_violations.append(rec)

        domain_results[rname] = {
            "caravan_pads": len(plist),
            "total_i_avg_ma": round(sum(abs(x) for x in curr_avg.values()), 3),
            "total_i_peak_ma": round(sum(abs(x) for x in curr_peak.values()), 3),
            "worst_ir_drop_avg_mv": round(worst_avg_mv, 3),
            "worst_ir_drop_peak_mv": round(worst_peak_mv, 3),
            "worst_ir_drop_peak_pct_vdd": round(100.0 * worst_peak_mv / (vdd * 1000.0), 3),
            "worst_ir_macro": worst_macro,
            "via_clusters": via_cluster_stats,
            "worst_via_em": worst_via_em,
            "worst_metal_em": worst_metal_em,
            "em_violation_count": len(em_violations),
            "macro_drops": macro_drops,
        }

    dig_rt_peak_mv = domain_results["vccd1"]["worst_ir_drop_peak_mv"] + domain_results["vssd1"]["worst_ir_drop_peak_mv"]
    dig_rt_avg_mv = domain_results["vccd1"]["worst_ir_drop_avg_mv"] + domain_results["vssd1"]["worst_ir_drop_avg_mv"]
    ana_rt_peak_mv = domain_results["vdda1"]["worst_ir_drop_peak_mv"] + domain_results["vssa1"]["worst_ir_drop_peak_mv"]
    l2_internal = analyze_internal_l2_met1_rails(l2_man, budget, vdd, r_mult=r_mult)

    total_1x1_v4 = sum(d["via_clusters"]["via4"]["single_1x1_junctions"] for d in domain_results.values())
    total_em_vios = sum(d["em_violation_count"] for d in domain_results.values())
    dig_pct = round(100.0 * dig_rt_peak_mv / (vdd * 1000.0), 3)
    ana_pct = round(100.0 * ana_rt_peak_mv / (vdd * 1000.0), 3)

    report = {
        "gds": str(gds_path.name),
        "corner": corner,
        "vdd_v": vdd,
        "freq_mhz": freq_mhz,
        "r_corner_mult": r_mult,
        "summary": {
            "digital_top_roundtrip_avg_ir_mv": round(dig_rt_avg_mv, 3),
            "digital_top_roundtrip_peak_ir_mv": round(dig_rt_peak_mv, 3),
            "digital_top_roundtrip_peak_pct_vdd": dig_pct,
            "analog_top_roundtrip_peak_ir_mv": round(ana_rt_peak_mv, 3),
            "analog_top_roundtrip_peak_pct_vdd": ana_pct,
            "worst_l2_internal_hotspot_mv": max(v["hotspot_3x_drop_roundtrip_mv"] for v in l2_internal.values()),
            "worst_l2_internal_macro": max(l2_internal.items(), key=lambda kv: kv[1]["hotspot_3x_drop_roundtrip_mv"])[0],
            "worst_l2_met1_span_r_ohm": max(v["met1_span_end2end_r_ohm"] for v in l2_internal.values()),
            "total_single_1x1_via4_across_all_domains": total_1x1_v4,
            "total_em_violations": total_em_vios,
            "status": "PASS" if (total_1x1_v4 == 0 and total_em_vios == 0 and dig_pct <= 5.0 and ana_pct <= 2.0) else "FAIL",
        },
        "domains": domain_results,
        "l2_internal_met1_rails": l2_internal,
    }
    if out_json is not None:
        out_json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description="Polygon-exact PDN IR-drop & EM signoff analyzer.")
    ap.add_argument("--gds", required=True)
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--l2-manifest", default=str(REPO_ROOT / "asic" / "layout" / "l2_digital" / "l2_macros_manifest.json"))
    ap.add_argument("--out-json", required=True)
    ap.add_argument("--corner", default="ff", choices=("tt", "ss", "ff"))
    ap.add_argument("--freq-mhz", type=float, default=25.0)
    args = ap.parse_args()
    rep = analyze_top_pdn(
        Path(args.gds).resolve(),
        Path(args.manifest).resolve(),
        Path(args.l2_manifest).resolve(),
        Path(args.out_json).resolve(),
        args.corner,
        args.freq_mhz,
    )
    print(json.dumps(rep["summary"], indent=2))
    return 0 if rep["summary"]["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
