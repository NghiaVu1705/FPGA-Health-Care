#!/usr/bin/env python3
"""SKY130 sky130_fd_sc_hd LEF parser, DRC-clean pin-access solver, and Liberty filter.

Parses real standard-cell dimensions, pin rectangles (li1/met1), and OBS layers from
sky130_fd_sc_hd.lef, then solves strictly DRC-safe pin-landing coordinates (cx, cy, layer,
exit_dir) so every viali/m1/v1/m2 drop clears all cell-internal li1/met1 OBS and sibling
pins by strict SKY130A rules (li.3 >= 0.175um, met1.2 >= 0.16um, met2.2 >= 0.18um).
"""
from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

SITE_WIDTH_UM = 0.460
ROW_HEIGHT_UM = 2.720

# Curated single-height, single-rail (VPWR/VGND) SKY130 HD standard-cell subset.
# Excludes lpflow_* (dual-rail KAPWR), *_0 weak cells, dly*, multi-height, and scan cells.
CANDIDATE_SYNTH_CELLS: Tuple[str, ...] = (
    # Fast low-stack SKY130 HD cells (no 4-stack PMOS nor4_* or weak _1 comb gates that crumble at SS 1.40V -40C)
    "sky130_fd_sc_hd__inv_2",
    "sky130_fd_sc_hd__inv_4",
    "sky130_fd_sc_hd__inv_6",
    "sky130_fd_sc_hd__inv_8",
    "sky130_fd_sc_hd__buf_1",
    "sky130_fd_sc_hd__buf_2",
    "sky130_fd_sc_hd__buf_4",
    "sky130_fd_sc_hd__buf_6",
    "sky130_fd_sc_hd__buf_8",
    "sky130_fd_sc_hd__buf_12",
    "sky130_fd_sc_hd__buf_16",
    "sky130_fd_sc_hd__clkbuf_2",
    "sky130_fd_sc_hd__clkbuf_4",
    "sky130_fd_sc_hd__clkbuf_8",
    "sky130_fd_sc_hd__clkbuf_16",
    "sky130_fd_sc_hd__clkinv_2",
    "sky130_fd_sc_hd__clkinv_4",
    "sky130_fd_sc_hd__clkinv_8",
    "sky130_fd_sc_hd__nand2_2",
    "sky130_fd_sc_hd__nand2_4",
    "sky130_fd_sc_hd__nand2b_2",
    "sky130_fd_sc_hd__nand2b_4",
    "sky130_fd_sc_hd__nand3_2",
    "sky130_fd_sc_hd__nand3_4",
    "sky130_fd_sc_hd__nand3b_2",
    "sky130_fd_sc_hd__nand3b_4",
    "sky130_fd_sc_hd__nand4_2",
    "sky130_fd_sc_hd__nand4_4",
    "sky130_fd_sc_hd__nor2_2",
    "sky130_fd_sc_hd__nor2_4",
    "sky130_fd_sc_hd__nor2b_2",
    "sky130_fd_sc_hd__nor2b_4",
    "sky130_fd_sc_hd__nor3_4",
    "sky130_fd_sc_hd__nor3b_4",
    "sky130_fd_sc_hd__and2_2",
    "sky130_fd_sc_hd__and2_4",
    "sky130_fd_sc_hd__and2b_2",
    "sky130_fd_sc_hd__and3_2",
    "sky130_fd_sc_hd__and3_4",
    "sky130_fd_sc_hd__and4_2",
    "sky130_fd_sc_hd__and4_4",
    "sky130_fd_sc_hd__or2_2",
    "sky130_fd_sc_hd__or2_4",
    "sky130_fd_sc_hd__or2b_2",
    "sky130_fd_sc_hd__or3_2",
    "sky130_fd_sc_hd__or3_4",
    "sky130_fd_sc_hd__or4_2",
    "sky130_fd_sc_hd__or4_4",
    "sky130_fd_sc_hd__mux2_2",
    "sky130_fd_sc_hd__mux2_4",
    "sky130_fd_sc_hd__mux2i_2",
    "sky130_fd_sc_hd__mux4_2",
    "sky130_fd_sc_hd__mux4_4",
    "sky130_fd_sc_hd__ha_1",
    "sky130_fd_sc_hd__ha_2",
    "sky130_fd_sc_hd__fa_1",
    "sky130_fd_sc_hd__fa_2",
    "sky130_fd_sc_hd__a21oi_2",
    "sky130_fd_sc_hd__a21oi_4",
    "sky130_fd_sc_hd__a21o_2",
    "sky130_fd_sc_hd__a21o_4",
    "sky130_fd_sc_hd__o21ai_2",
    "sky130_fd_sc_hd__o21ai_4",
    "sky130_fd_sc_hd__o21a_2",
    "sky130_fd_sc_hd__o21a_4",
    "sky130_fd_sc_hd__a22oi_2",
    "sky130_fd_sc_hd__a22oi_4",
    "sky130_fd_sc_hd__a22o_2",
    "sky130_fd_sc_hd__a22o_4",
    "sky130_fd_sc_hd__o22ai_2",
    "sky130_fd_sc_hd__o22ai_4",
    "sky130_fd_sc_hd__o22a_2",
    "sky130_fd_sc_hd__o22a_4",
    "sky130_fd_sc_hd__maj3_2",
    "sky130_fd_sc_hd__conb_1",
    "sky130_fd_sc_hd__dfxtp_1",
    "sky130_fd_sc_hd__dfxtp_2",
    "sky130_fd_sc_hd__dfxtp_4",
    "sky130_fd_sc_hd__dfrtp_1",
    "sky130_fd_sc_hd__dfrtp_2",
    "sky130_fd_sc_hd__dfrtp_4",
    "sky130_fd_sc_hd__dfstp_1",
    "sky130_fd_sc_hd__dfstp_2",
    "sky130_fd_sc_hd__dfstp_4",
    "sky130_fd_sc_hd__edfxtp_1",
)

PHYSICAL_SUPPORT_CELLS: Tuple[str, ...] = (
    "sky130_fd_sc_hd__tapvpwrvgnd_1",
    "sky130_fd_sc_hd__fill_1",
    "sky130_fd_sc_hd__fill_2",
    "sky130_fd_sc_hd__fill_4",
    "sky130_fd_sc_hd__fill_8",
    "sky130_fd_sc_hd__decap_3",
    "sky130_fd_sc_hd__decap_4",
    "sky130_fd_sc_hd__decap_6",
    "sky130_fd_sc_hd__decap_8",
    "sky130_fd_sc_hd__decap_12",
    "sky130_fd_sc_hd__diode_2",
)


def q5(val: float) -> float:
    """Snap coordinate in microns to SKY130 5nm (0.005um) manufacturing grid."""
    return round(round(val / 0.005) * 0.005, 3)


def box_dist(a: Tuple[float, float, float, float], b: Tuple[float, float, float, float]) -> float:
    dx = max(0.0, max(a[0] - b[2], b[0] - a[2]))
    dy = max(0.0, max(a[1] - b[3], b[1] - a[3]))
    return math.hypot(dx, dy)


@dataclass(frozen=True)
class PinAccess:
    name: str
    cx: float
    cy: float
    layer: str      # "li1" or "met1"
    exit_dir: str   # "U" (upper channel) or "D" (lower channel)
    direction: str  # "INPUT", "OUTPUT", "INOUT"


@dataclass(frozen=True)
class CellSpec:
    name: str
    width: float
    height: float
    sites: int
    pins: Dict[str, PinAccess]
    edge_obs_left: bool = False
    edge_obs_right: bool = False
    npc_left_margin: float = 1.0
    npc_right_margin: float = 1.0


def parse_raw_lef(lef_path: Path) -> Dict[str, dict]:
    txt = lef_path.read_text(encoding="utf-8", errors="ignore")
    macros: Dict[str, dict] = {}
    for block in re.split(r"(?=^MACRO\s+)", txt, flags=re.M)[1:]:
        m_name = re.match(r"MACRO\s+(\S+)", block)
        if not m_name:
            continue
        name = m_name.group(1)
        sz = re.search(r"SIZE\s+([0-9.]+)\s+BY\s+([0-9.]+)", block)
        if not sz:
            continue
        w, h = float(sz.group(1)), float(sz.group(2))
        pins: Dict[str, dict] = {}
        for pm in re.finditer(r"PIN\s+(\S+)\s+(.*?)END\s+\1\b", block, re.S):
            pname, pbody = pm.group(1), pm.group(2)
            if pname in ("VPWR", "VGND", "VPB", "VNB"):
                continue
            dm = re.search(r"DIRECTION\s+(\S+)\s*;", pbody)
            direction = dm.group(1) if dm else "INOUT"
            rects: List[Tuple[str, Tuple[float, float, float, float]]] = []
            for lay, lbody in re.findall(r"LAYER\s+(\S+)\s*;(.*?)(?=LAYER|END)", pbody, re.S):
                for r in re.findall(r"RECT\s+([0-9.-]+)\s+([0-9.-]+)\s+([0-9.-]+)\s+([0-9.-]+)", lbody):
                    rects.append((lay, tuple(float(x) for x in r)))
            pins[pname] = {"direction": direction, "rects": rects}
        obs_m1: List[Tuple[float, float, float, float]] = [
            (0.0, -0.24, w, 0.24),
            (0.0, 2.48, w, 2.96),
        ]
        obs_li: List[Tuple[float, float, float, float]] = []
        obs_m = re.search(r"\bOBS\b(.*?)\bEND\b", block, re.S)
        if obs_m:
            for lay, lbody in re.findall(r"LAYER\s+(\S+)\s*;(.*?)(?=LAYER|$)", obs_m.group(1), re.S):
                for r in re.findall(r"RECT\s+([0-9.-]+)\s+([0-9.-]+)\s+([0-9.-]+)\s+([0-9.-]+)", lbody):
                    rr = tuple(float(x) for x in r)
                    if lay == "met1":
                        obs_m1.append(rr)
                    elif lay == "li1":
                        obs_li.append(rr)
        macros[name] = {
            "w": w,
            "h": h,
            "sites": int(round(w / SITE_WIDTH_UM)),
            "pins": pins,
            "obs_m1": obs_m1,
            "obs_li": obs_li,
        }
    return macros


def _solve_cell_pin_access(name: str, info: dict) -> Optional[Dict[str, PinAccess]]:
    w = info["w"]
    obs_m1 = info["obs_m1"]
    obs_li = info["obs_li"]
    pins = info["pins"]
    cands: Dict[str, List[Tuple[float, float, str]]] = {}

    for pname, pdata in pins.items():
        rects = pdata["rects"]
        other_li = list(obs_li)
        for op, opdata in pins.items():
            if op == pname:
                continue
            for ol, orr in opdata["rects"]:
                if ol == "li1":
                    other_li.append(orr)
        pts: List[Tuple[float, float, str]] = []
        has_m1 = any(l == "met1" for l, _ in rects)
        own_m1 = [r for l, r in rects if l == "met1"]

        for lay, (x0, y0, x1, y1) in rects:
            if has_m1 and lay != "met1":
                continue
            if lay == "li1":
                xmin, xmax = x0 + 0.085, x1 - 0.085
                ymin, ymax = max(0.56, y0 + 0.085), min(2.16, y1 - 0.085)
            elif lay == "met1":
                xmin, xmax = x0 + 0.08, x1 - 0.08
                ymin, ymax = max(0.56, y0 + 0.05), min(2.16, y1 - 0.05)
            else:
                continue
            if xmin > xmax + 1e-4 or ymin > ymax + 1e-4:
                continue
            nx = max(1, int(round((xmax - xmin) / 0.02)))
            ny = max(1, int(round((ymax - ymin) / 0.02)))
            xs = [q5((xmin + xmax) / 2.0)] if xmax - xmin < 0.01 else [q5(xmin + (xmax - xmin) * i / nx) for i in range(nx + 1)]
            ys = [q5((ymin + ymax) / 2.0)] if ymax - ymin < 0.01 else [q5(ymin + (ymax - ymin) * j / ny) for j in range(ny + 1)]
            for cx in xs:
                # Keep pad strictly inside cell bounds with >=0.08um side margin
                if cx - 0.13 < 0.08 - 1e-4 or cx + 0.13 > w - 0.08 + 1e-4:
                    continue
                for cy in ys:
                    if lay == "li1":
                        viali_box = (cx - 0.085, cy - 0.085, cx + 0.085, cy + 0.085)
                        if any(box_dist(viali_box, oli) < 0.175 - 1e-4 for oli in other_li):
                            continue
                    pad = (cx - 0.13, cy - 0.17, cx + 0.13, cy + 0.17)
                    ok = True
                    for o in obs_m1:
                        if lay == "met1" and any(box_dist(o, own) < 0.01 for own in own_m1):
                            continue
                        if box_dist(pad, o) < 0.16 - 1e-4:
                            ok = False
                            break
                    if not ok:
                        continue
                    pts.append((cx, cy, lay))

        seen = set()
        uniq = [p for p in pts if not (p in seen or seen.add(p))]
        if len(uniq) > 28:
            step = max(1, len(uniq) // 28)
            uniq = uniq[::step]
        if not uniq:
            return None
        cands[pname] = uniq

    pnames = sorted(cands.keys(), key=lambda p: len(cands[p]))
    assigned: Dict[str, Tuple[float, float, str, str]] = {}

    def conflicts(p1: Tuple[float, float, str, str], p2: Tuple[float, float, str, str]) -> bool:
        x1, y1, _, d1 = p1
        x2, y2, _, d2 = p2
        pad1 = (x1 - 0.13, y1 - 0.17, x1 + 0.13, y1 + 0.17)
        pad2 = (x2 - 0.13, y2 - 0.17, x2 + 0.13, y2 + 0.17)
        if box_dist(pad1, pad2) < 0.18 - 1e-4:
            return True
        w1 = (x1 - 0.10, y1, x1 + 0.10, 3.5) if d1 == "U" else (x1 - 0.10, -0.8, x1 + 0.10, y1)
        w2 = (x2 - 0.10, y2, x2 + 0.10, 3.5) if d2 == "U" else (x2 - 0.10, -0.8, x2 + 0.10, y2)
        if box_dist(w1, w2) < 0.18 - 1e-4:
            return True
        if box_dist(w1, pad2) < 0.18 - 1e-4 or box_dist(w2, pad1) < 0.18 - 1e-4:
            return True
        # Same-direction m2 exits require >= 0.44um X separation so via2 pads (0.28um) + space (>=0.16um) never clash
        if d1 == d2 and abs(x1 - x2) < 0.44 - 1e-4:
            return True
        return False

    def bt(idx: int) -> bool:
        if idx == len(pnames):
            return True
        pn = pnames[idx]
        for cx, cy, lay in cands[pn]:
            dirs = ("U", "D") if cy >= 1.36 else ("D", "U")
            for d in dirs:
                cand = (cx, cy, lay, d)
                if all(not conflicts(cand, assigned[other]) for other in assigned):
                    assigned[pn] = cand
                    if bt(idx + 1):
                        return True
                    del assigned[pn]
        return False

    if not bt(0):
        return None

    return {
        pn: PinAccess(
            name=pn,
            cx=cx,
            cy=cy,
            layer=lay,
            exit_dir=d,
            direction=pins[pn]["direction"],
        )
        for pn, (cx, cy, lay, d) in assigned.items()
    }


def _cell_edge_obs(info: dict) -> Tuple[bool, bool]:
    w = info["w"]
    left_obs = False
    right_obs = False
    for x0, y0, x1, y1 in info["obs_m1"]:
        # Skip VPWR/VGND power rails
        if y1 <= 0.25 or y0 >= 2.47:
            continue
        if x0 < 0.16:
            left_obs = True
        if x1 > w - 0.16:
            right_obs = True
    for pdata in info["pins"].values():
        for lay, (x0, y0, x1, y1) in pdata["rects"]:
            if lay == "met1":
                if x0 < 0.16:
                    left_obs = True
                if x1 > w - 0.16:
                    right_obs = True
    return left_obs, right_obs


def _extract_npc_margins_from_gds(lef_path: Path) -> Dict[str, Tuple[float, float]]:
    """Measure exact SKY130 npc (layer 95/20) left/right margins from sky130_fd_sc_hd.gds via klayout.db.

    Prevents any SKY130 npc.2 (<0.27um) spacing violation when abutting two standard cells without fill_1.
    """
    gds_path = lef_path.parent.parent / "gds" / "sky130_fd_sc_hd.gds"
    if not gds_path.is_file():
        return {}
    import klayout.db as kdb
    ly = kdb.Layout()
    ly.read(str(gds_path))
    npc_idx = ly.find_layer(95, 20)
    if npc_idx is None:
        return {}
    dbu = ly.dbu
    out: Dict[str, Tuple[float, float]] = {}
    for cell in ly.each_cell():
        reg = kdb.Region(cell.begin_shapes_rec(npc_idx))
        if reg.is_empty():
            continue
        bb = reg.bbox()
        out[cell.name] = (bb.left * dbu, bb.right * dbu)
    return out


def build_qualified_cell_library(lef_path: Path) -> Tuple[Dict[str, CellSpec], Dict[str, CellSpec]]:
    """Return (logic_cells, support_cells) parsed and pin-qualified from sky130_fd_sc_hd.lef."""
    raw = parse_raw_lef(lef_path)
    npc_bounds = _extract_npc_margins_from_gds(lef_path)
    logic_cells: Dict[str, CellSpec] = {}
    for name in CANDIDATE_SYNTH_CELLS:
        info = raw.get(name)
        if info is None or abs(info["h"] - ROW_HEIGHT_UM) > 1e-3:
            continue
        solved = _solve_cell_pin_access(name, info)
        if solved is not None:
            lo, ro = _cell_edge_obs(info)
            w = q5(info["w"])
            nb = npc_bounds.get(name)
            nl_m = max(0.0, nb[0]) if nb is not None else 1.0
            nr_m = max(0.0, w - nb[1]) if nb is not None else 1.0
            logic_cells[name] = CellSpec(
                name=name,
                width=w,
                height=q5(info["h"]),
                sites=info["sites"],
                pins=solved,
                edge_obs_left=lo,
                edge_obs_right=ro,
                npc_left_margin=nl_m,
                npc_right_margin=nr_m,
            )

    support_cells: Dict[str, CellSpec] = {}
    for name in PHYSICAL_SUPPORT_CELLS:
        info = raw.get(name)
        if info is not None:
            dpins: Dict[str, PinAccess] = {}
            if name == "sky130_fd_sc_hd__diode_2":
                dpins["DIODE"] = PinAccess(
                    name="DIODE",
                    cx=0.460,
                    cy=1.360,
                    layer="li1",
                    exit_dir="U",
                    direction="INPUT",
                )
            w = q5(info["w"])
            nb = npc_bounds.get(name)
            nl_m = max(0.0, nb[0]) if nb is not None else 1.0
            nr_m = max(0.0, w - nb[1]) if nb is not None else 1.0
            support_cells[name] = CellSpec(
                name=name,
                width=w,
                height=q5(info["h"]),
                sites=info["sites"],
                pins=dpins,
                edge_obs_left=False,
                edge_obs_right=False,
                npc_left_margin=nl_m,
                npc_right_margin=nr_m,
            )

    return logic_cells, support_cells


def write_filtered_liberty(src_lib: Path, dst_lib: Path, allowed_cells: set[str]) -> Path:
    """Write a filtered Liberty file in SCRATCH containing ONLY DRC-qualified cells for Yosys mapping.

    NOTE: OpenSTA timing analysis always reads the full unmodified official PDK Liberty!
    """
    lines = src_lib.read_text(encoding="utf-8", errors="ignore").splitlines(keepends=True)
    out: List[str] = []
    in_cell = False
    keep_cell = True
    brace_depth = 0
    cell_start_re = re.compile(r'^\s*cell\s*\(\s*"([^"]+)"\s*\)\s*\{')

    for ln in lines:
        if not in_cell:
            m = cell_start_re.match(ln)
            if m:
                cname = m.group(1)
                in_cell = True
                keep_cell = cname in allowed_cells
                brace_depth = ln.count("{") - ln.count("}")
                if keep_cell:
                    out.append(ln)
                if brace_depth <= 0:
                    in_cell = False
                continue
            out.append(ln)
        else:
            brace_depth += ln.count("{") - ln.count("}")
            if keep_cell:
                out.append(ln)
            if brace_depth <= 0:
                in_cell = False

    dst_lib.parent.mkdir(parents=True, exist_ok=True)
    dst_lib.write_text("".join(out), encoding="utf-8")
    return dst_lib
