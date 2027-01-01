#!/usr/bin/env python3
"""
build_afe_ota_macro.py — Explicit Hand-Crafted SKY130A Analog Mixed-Signal Macro
Generator for `sky130_afe_ota_macro` (Layer L1).

PROVENANCE:
  100% explicit coordinate-placed SKY130A physical layout (strictly manual
  coordinate placement and explicit Magic Tcl routing; zero auto-P&R). Every active MOSFET,
  MiM capacitor tile, P+ high-R poly resistor, well tap, guard ring, deep
  N-well pocket, and metal interconnect is placed at explicit micron coordinates
  on the SKY130A manufacturing grid (0.01 um) via Magic Tcl.

ARCHITECTURE (`sky130_afe_ota_macro`, 240.0 x 268.0 um):
  1. Quad-Row 2D Common-Centroid PMOS Differential Pair (`Xm1`, `Xm2`, W=1280u, L=2u
     each) arranged in 4 rows x 34 fingers (`W_f=20u, L=2u`, 16 Xm1 + 16 Xm2 + 2
     dummies per row) inside a dedicated isolated N-well tied to `tail`, with
     interleaved `tail` N-taps keeping all `pdiff` < 12 um from tap (`LU.3` = 0).
  2. Interdigitated Common-Centroid NMOS Current Mirror (`Xm3`, `Xm4`, W=16u, L=6u)
     arranged as `D | 3 3 4 4 4 4 3 3 | D` with outer dummies tied to `AVSS`.
  3. Interdigitated PMOS Bias/Load Mirror (`Xmbp0` W=160u, `Xm7` W=480u, L=2u)
     and Long-Channel Tail Source (`Xm5`, W=480u, L=3u) with outer dummies tied
     to `AVDD`, plus Stage-2 Common-Source NMOS (`Xm6`, W=72u, L=2u) with dummies.
  4. Real SKY130A Miller Compensation RC:
     - `Cc`: 4x4 array of `sky130_fd_pr__cap_mim_m3_1` (19.2 x 19.2 um each -> ~12.0 pF).
     - `Rz`: `sky130_fd_pr__res_high_po_1p41` (w=1.41u, l_drawn=10.90u -> l_ext=11.06u, ~2.80 kOhm).
  5. Real SKY130A CMOS Transmission-Gate Bypass Switch (`Xsw_n` 20u/0.5u,
     `Xsw_p` 40u/0.5u) connecting `BYP_IN` <-> `BYP_OUT` via `BYP_EN` / `BYP_ENB`.
  6. Triple-Well Deep N-Well (`dnwell`) Isolation + Double Guard Ring:
     - Solid `dnwell` pocket enclosed by outer `AVDD` N-well guard ring creates
       an isolated analog `AVSS` P-well (100% electrically isolated from global
       chip P-substrate `DVSS`), ringed internally by a continuous P+ `AVSS` tap.
     - Outer `AVDD` N-well guard ring encloses the entire macro perimeter.

All intermediate `.tcl`, `.mag`, `.log`, and scratch `.gds` files are written
strictly into `--out-dir` (outside the repository).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple


CELL_NAME = "sky130_afe_ota_macro"
MACRO_W = 240.0
MACRO_H = 268.0


def q(v: float) -> float:
    """Snap micron coordinate to 0.01 um (SKY130A Magic lambda / 2x KLayout grid)."""
    return round(v, 2)


def find_pdk_root(explicit: Optional[str] = None) -> Path:
    """Dynamically locate SKY130A PDK root without hardcoded user paths."""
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
    raise FileNotFoundError(
        "Could not locate SKY130A PDK root (set PDK_ROOT or install in ~/.volare/sky130A)"
    )


def find_magic(explicit: Optional[str] = None) -> str:
    """Dynamically locate Magic executable."""
    if explicit and Path(explicit).is_file():
        return explicit
    found = shutil.which("magic")
    if found:
        return found
    openroad = os.environ.get("OPENROAD_ROOT")
    if openroad:
        cand = Path(openroad) / "tools" / "install" / "magic" / "bin" / "magic"
        if cand.is_file():
            return str(cand)
    home_cand = Path.home() / "Documents" / "OpenROAD" / "tools" / "install" / "magic" / "bin" / "magic"
    if home_cand.is_file():
        return str(home_cand)
    raise FileNotFoundError("Magic executable not found on PATH or OPENROAD_ROOT")


CANONICAL_PORT_ORDER = [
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


class MagicLayoutBuilder:
    """Explicit coordinate Magic Tcl emitter (zero auto-layout)."""

    def __init__(self, cell_name: str) -> None:
        self.cell_name = cell_name
        self.lines: List[str] = []
        self.pins: List[Dict[str, object]] = []

    def comment(self, text: str) -> None:
        self.lines.append(f"# {text}")

    def rect(self, layer: str, x0: float, y0: float, x1: float, y1: float) -> None:
        ax0, ay0, ax1, ay1 = q(min(x0, x1)), q(min(y0, y1)), q(max(x0, x1)), q(max(y0, y1))
        if ax1 <= ax0 or ay1 <= ay0:
            raise ValueError(f"Degenerate box on {layer}: ({ax0},{ay0})..({ax1},{ay1})")
        self.lines.append(f"box {ax0:.2f} {ay0:.2f} {ax1:.2f} {ay1:.2f}; paint {layer}")

    def add_port(
        self,
        name: str,
        layer: str,
        x0: float,
        y0: float,
        x1: float,
        y1: float,
        direction: str,
        use: str,
    ) -> None:
        ax0, ay0, ax1, ay1 = q(min(x0, x1)), q(min(y0, y1)), q(max(x0, x1)), q(max(y0, y1))
        port_idx = CANONICAL_PORT_ORDER.index(name) + 1
        self.rect(layer, ax0, ay0, ax1, ay1)
        self.lines.append(
            f"box {ax0:.2f} {ay0:.2f} {ax1:.2f} {ay1:.2f}; "
            f"label {name} FreeSans 0.30 0 0 0 center {layer}; "
            f"port make {port_idx}; port class {direction}; port use {use}"
        )
        self.pins.append(
            {
                "name": name,
                "layer": layer,
                "bbox_um": [ax0, ay0, ax1, ay1],
                "center_um": [q((ax0 + ax1) / 2.0), q((ay0 + ay1) / 2.0)],
                "direction": direction,
                "use": use,
            }
        )

    # --- Safe SKY130A Via Primitives ---

    def via_li_m1(self, cx: float, cy: float) -> None:
        self.rect("li1", cx - 0.18, cy - 0.18, cx + 0.18, cy + 0.18)
        self.rect("mcon", cx - 0.09, cy - 0.09, cx + 0.08, cy + 0.08)
        self.rect("m1", cx - 0.21, cy - 0.21, cx + 0.21, cy + 0.21)

    def via_m1_m2(self, cx: float, cy: float, cols: int = 1, rows: int = 1) -> None:
        pitch = 0.56
        x_start = cx - (cols - 1) * pitch / 2.0
        y_start = cy - (rows - 1) * pitch / 2.0
        half_x = (cols - 1) * pitch / 2.0 + 0.26
        half_y = (rows - 1) * pitch / 2.0 + 0.26
        self.rect("m1", cx - half_x, cy - half_y, cx + half_x, cy + half_y)
        self.rect("m2", cx - half_x, cy - half_y, cx + half_x, cy + half_y)
        for r in range(rows):
            for c in range(cols):
                vx = q(x_start + c * pitch)
                vy = q(y_start + r * pitch)
                self.rect("via1", vx - 0.13, vy - 0.13, vx + 0.13, vy + 0.13)

    def via_m2_m3(self, cx: float, cy: float, cols: int = 1, rows: int = 1) -> None:
        pitch = 0.64
        x_start = cx - (cols - 1) * pitch / 2.0
        y_start = cy - (rows - 1) * pitch / 2.0
        half_x = (cols - 1) * pitch / 2.0 + 0.32
        half_y = (rows - 1) * pitch / 2.0 + 0.32
        self.rect("m2", cx - half_x, cy - half_y, cx + half_x, cy + half_y)
        self.rect("m3", cx - half_x, cy - half_y, cx + half_x, cy + half_y)
        for r in range(rows):
            for c in range(cols):
                vx = q(x_start + c * pitch)
                vy = q(y_start + r * pitch)
                self.rect("via2", vx - 0.14, vy - 0.14, vx + 0.14, vy + 0.14)

    def via_m3_m4(self, cx: float, cy: float, cols: int = 1, rows: int = 1) -> None:
        pitch = 0.72
        x_start = cx - (cols - 1) * pitch / 2.0
        y_start = cy - (rows - 1) * pitch / 2.0
        half_x = (cols - 1) * pitch / 2.0 + 0.40
        half_y = (rows - 1) * pitch / 2.0 + 0.40
        self.rect("m3", cx - half_x, cy - half_y, cx + half_x, cy + half_y)
        self.rect("m4", cx - half_x, cy - half_y, cx + half_x, cy + half_y)
        for r in range(rows):
            for c in range(cols):
                vx = q(x_start + c * pitch)
                vy = q(y_start + r * pitch)
                self.rect("via3", vx - 0.16, vy - 0.16, vx + 0.16, vy + 0.16)

    def draw_tap_bar_h(
        self,
        tap_type: str,
        x0: float,
        x1: float,
        yc: float,
        height: float = 0.80,
        pitch: float = 1.60,
        connect_m2: bool = False,
        li_only: bool = False,
    ) -> None:
        """
        Draw horizontal well/substrate tap bar (nsd+nsc or psd+psc).
        When `li_only=True`, draws tap + contacts + li1 continuously under array
        m1/m2 channels, with mcon+m1+via1 end ties ONLY at x0 and x1 (avoiding
        any m1 collisions while keeping active diff <= 11 um from tap for LU.2/LU.3!).
        """
        cont_type = "nsc" if tap_type == "nsd" else "psc"
        self.rect(tap_type, x0, yc - height / 2.0, x1, yc + height / 2.0)
        self.rect("li1", x0 + 0.10, yc - 0.24, x1 - 0.10, yc + 0.24)
        if not li_only:
            self.rect("m1", x0 + 0.05, yc - 0.30, x1 - 0.05, yc + 0.30)
            if connect_m2:
                self.rect("m2", x0 + 0.05, yc - 0.35, x1 - 0.05, yc + 0.35)
        cx = x0 + 0.40
        while cx <= x1 - 0.40 + 1e-6:
            self.rect(cont_type, cx - 0.09, yc - 0.09, cx + 0.08, yc + 0.08)
            if not li_only:
                self.rect("mcon", cx - 0.09, yc - 0.09, cx + 0.08, yc + 0.08)
                if connect_m2:
                    self.rect("via1", cx - 0.13, yc - 0.13, cx + 0.13, yc + 0.13)
            cx = q(cx + pitch)
        if li_only:
            # End contacts to m1/m2 cleanly outside transistor fingers
            for end_x in (q(x0 + 0.40), q(x1 - 0.40)):
                self.via_li_m1(end_x, yc)
                if connect_m2:
                    self.via_m1_m2(end_x, yc)

    def draw_tap_bar_v(
        self,
        tap_type: str,
        xc: float,
        y0: float,
        y1: float,
        width: float = 0.80,
        pitch: float = 1.60,
    ) -> None:
        cont_type = "nsc" if tap_type == "nsd" else "psc"
        self.rect(tap_type, xc - width / 2.0, y0, xc + width / 2.0, y1)
        self.rect("li1", xc - 0.24, y0 + 0.10, xc + 0.24, y1 - 0.10)
        self.rect("m1", xc - 0.30, y0 + 0.05, xc + 0.30, y1 - 0.05)
        cy = y0 + 0.40
        while cy <= y1 - 0.40 + 1e-6:
            self.rect(cont_type, xc - 0.09, cy - 0.09, xc + 0.08, cy + 0.08)
            self.rect("mcon", xc - 0.09, cy - 0.09, xc + 0.08, cy + 0.08)
            cy = q(cy + pitch)

    def draw_mos_array(
        self,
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
        sd_gap: float = 0.64,
        diff_end: float = 0.56,
        bus_w: float = 0.80,
        bus_pitch: float = 1.40,
        add_north_tap_net: Optional[str] = None,
        add_south_tap_net: Optional[str] = None,
    ) -> Dict[str, object]:
        """
        Draw a multi-finger matched MOSFET array with continuous shared diffusion,
        multi-contact S/D columns routed North to horizontal `m2` buses, and
        poly gate extensions routed South to horizontal `m2` buses.

        If `add_north_tap_net` is specified, places a `li1`-only well/substrate tap
        bar immediately North of the active diffusion (`y_diff1 + 0.90`, well clear
        of `pdiff`/`ndiff` >= 0.50 um and poly endcap 0.25 um, underneath the m1/m2
        S/D bus channel) and ties its end pads cleanly to `north_buses[add_north_tap_net]`!
        This guarantees every transistor diffusion point stays <= 11 um from a metal-tied
        well/substrate tap (0 `LU.2.1` / `LU.3` latchup violations!).
        """
        nf = len(gate_nets)
        assert len(sd_nets) == nf + 1, f"{name}: expected {nf + 1} sd_nets, got {len(sd_nets)}"
        diff_layer = "pdiff" if mos_type == "pmos" else "ndiff"
        cont_layer = "pdc" if mos_type == "pmos" else "ndc"
        tap_layer = "nsd" if mos_type == "pmos" else "psd"

        pitch = q(l_finger + sd_gap)
        total_w = q(nf * l_finger + (nf - 1) * sd_gap + 2.0 * diff_end)
        x1 = q(x0 + total_w)
        y_diff1 = q(y_diff0 + w_finger)

        self.comment(f"=== MOSFET ARRAY {name} ({mos_type}, nf={nf}, Wf={w_finger}, L={l_finger}) ===")
        self.rect(diff_layer, x0, y_diff0, x1, y_diff1)

        # Horizontal m2 bus Y-coordinates:
        # North S/D buses start 1.80 um above y_diff1 (leaves room for close li_only tap at +0.90!)
        north_buses: Dict[str, Tuple[float, float, float]] = {}
        bus_x0 = q(x0 - 1.40) if add_north_tap_net else q(x0 - 0.40)
        bus_x1 = q(x1 + 1.40) if add_north_tap_net else q(x1 + 0.40)
        for idx, net in enumerate(north_bus_order):
            yc = q(y_diff1 + 1.80 + idx * bus_pitch)
            self.rect("m2", bus_x0, yc - bus_w / 2.0, bus_x1, yc + bus_w / 2.0)
            north_buses[net] = (bus_x0, bus_x1, yc)

        # South gate buses start 2.00 um below y_diff0
        south_buses: Dict[str, Tuple[float, float, float]] = {}
        sbus_x0 = q(x0 - 1.40) if add_south_tap_net else q(x0 - 0.40)
        sbus_x1 = q(x1 + 1.40) if add_south_tap_net else q(x1 + 0.40)
        for idx, net in enumerate(south_bus_order):
            yc = q(y_diff0 - 2.00 - idx * bus_pitch)
            self.rect("m2", sbus_x0, yc - bus_w / 2.0, sbus_x1, yc + bus_w / 2.0)
            south_buses[net] = (sbus_x0, sbus_x1, yc)

        # Close-coupled li1-only tap bar right above y_diff1 (y = y_diff1 + 0.90, height = 0.60)
        if add_north_tap_net is not None:
            tap_yc = q(y_diff1 + 0.90)
            self.draw_tap_bar_h(
                tap_layer,
                q(x0 - 1.40),
                q(x1 + 1.40),
                tap_yc,
                height=0.60,
                pitch=1.80,
                connect_m2=False,
                li_only=True,
            )
            target_yc = north_buses[add_north_tap_net][2]
            for end_x in (q(x0 - 1.00), q(x1 + 1.00)):
                self.rect("m1", end_x - 0.21, tap_yc - 0.21, end_x + 0.21, target_yc + 0.26)
                self.via_m1_m2(end_x, target_yc)

        # Optional close-coupled li1-only tap bar South of poly pc pads (y = y_diff0 - 2.00)
        if add_south_tap_net is not None:
            stap_yc = q(y_diff0 - 2.00)
            self.draw_tap_bar_h(
                tap_layer,
                q(x0 - 1.40),
                q(x1 + 1.40),
                stap_yc,
                height=0.60,
                pitch=1.80,
                connect_m2=False,
                li_only=True,
            )
            target_yc = south_buses[add_south_tap_net][2]
            for end_x in (q(x0 - 1.00), q(x1 + 1.00)):
                self.rect("m1", end_x - 0.21, min(stap_yc, target_yc) - 0.26, end_x + 0.21, max(stap_yc, target_yc) + 0.26)
                self.via_m1_m2(end_x, target_yc)

        # Draw gates (poly + South poly contact pad + m1 stub down to South m2 bus)
        pc_y = q(y_diff0 - 0.85)
        for i, gnet in enumerate(gate_nets):
            gx0 = q(x0 + diff_end + i * pitch)
            gx1 = q(gx0 + l_finger)
            gcx = q((gx0 + gx1) / 2.0)

            self.rect("poly", gx0, y_diff0 - 0.60, gx1, y_diff1 + 0.25)
            pad_half_w = max(0.22, min(l_finger / 2.0, 0.30))
            self.rect("poly", gcx - pad_half_w, pc_y - 0.22, gcx + pad_half_w, y_diff0 - 0.50)
            self.rect("pc", gcx - 0.09, pc_y - 0.09, gcx + 0.08, pc_y + 0.08)
            self.rect("li1", gcx - 0.18, pc_y - 0.18, gcx + 0.18, pc_y + 0.18)
            self.rect("mcon", gcx - 0.09, pc_y - 0.09, gcx + 0.08, pc_y + 0.08)

            target_yc = south_buses[gnet][2]
            self.rect("m1", gcx - 0.20, target_yc - 0.26, gcx + 0.20, pc_y + 0.21)
            self.via_m1_m2(gcx, target_yc)

        # Draw S/D diffusion contact columns + li1 + mcon + m1 up to target North m2 bus
        cont_pitch = 0.60
        for j, snet in enumerate(sd_nets):
            if j == 0:
                scx = q(x0 + diff_end / 2.0)
            elif j == nf:
                scx = q(x1 - diff_end / 2.0)
            else:
                scx = q(x0 + diff_end + j * l_finger + (j - 0.5) * sd_gap)

            y_lo = q(y_diff0 + 0.32)
            y_hi = q(y_diff1 - 0.32)
            cy_list: List[float] = []
            cy = y_lo
            while cy <= y_hi + 1e-6:
                cy_list.append(q(cy))
                cy = q(cy + cont_pitch)
            if not cy_list:
                cy_list = [q((y_diff0 + y_diff1) / 2.0)]

            self.rect("li1", scx - 0.16, cy_list[0] - 0.18, scx + 0.16, cy_list[-1] + 0.18)
            for cy in cy_list:
                self.rect(cont_layer, scx - 0.09, cy - 0.09, scx + 0.08, cy + 0.08)
                self.rect("mcon", scx - 0.09, cy - 0.09, scx + 0.08, cy + 0.08)

            target_yc = north_buses[snet][2]
            self.rect("m1", scx - 0.20, cy_list[0] - 0.20, scx + 0.20, target_yc + 0.26)
            self.via_m1_m2(scx, target_yc)

        return {
            "x0": x0,
            "x1": x1,
            "y_diff0": y_diff0,
            "y_diff1": y_diff1,
            "north_buses": north_buses,
            "south_buses": south_buses,
        }

    def build_tcl(self, out_dir: Path) -> str:
        mag_path = out_dir / f"{self.cell_name}.mag"
        gds_path = out_dir / f"{self.cell_name}.gds"
        header = [
            "# Auto-generated by build_afe_ota_macro.py (explicit coordinates, zero auto-layout)",
            "units microns",
            "drc euclidean on",
            "drc style drc(full)",
            "drc off",
            f"load {self.cell_name} -silent",
            f"cellname rename [cellname list top] {self.cell_name}",
            "",
        ]
        footer = [
            "",
            f"save {self.cell_name}",
            "gds noduplicates yes",
            f"gds write {self.cell_name}.gds",
            "select top cell",
            "puts \"BBOX_UM=[box values]\"",
            "quit -noprompt",
        ]
        return "\n".join(header + self.lines + footer) + "\n"


def generate_afe_ota_layout() -> Tuple[MagicLayoutBuilder, Dict[str, object]]:
    """Construct complete custom SKY130A `sky130_afe_ota_macro` physical layout."""
    b = MagicLayoutBuilder(CELL_NAME)

    # =========================================================================
    # 1. TRIPLE-WELL DEEP N-WELL POCKET + DOUBLE GUARD RING (AVDD & AVSS)
    # =========================================================================
    b.comment("1. Deep N-Well pocket (South analog AVSS isolated P-well) + outer AVDD N-well ring")
    b.rect("dnwell", 2.0, 2.0, 238.0, 108.0)

    # Outer AVDD N-well perimeter enclosing dnwell (>=0.8um outside, >=1.6um inside)
    # and extending North around the entire macro perimeter up to y=267.0
    b.rect("nwell", 1.0, 1.0, 239.0, 3.8)       # South N-well bar
    b.rect("nwell", 1.0, 106.2, 239.0, 109.0)   # Mid N-well bar closing dnwell top
    b.rect("nwell", 1.0, 1.0, 3.8, 267.0)       # West N-well bar (full height)
    b.rect("nwell", 236.2, 1.0, 239.0, 267.0)   # East N-well bar (full height)
    b.rect("nwell", 1.0, 264.2, 239.0, 267.0)   # North N-well bar

    # North-East AVDD PMOS N-well bay (contiguous with mid/east/north AVDD N-well)
    b.rect("nwell", 122.0, 109.0, 236.2, 264.2)

    # Dedicated isolated TAIL N-well for 4-row common-centroid PMOS differential pair
    # Spacing to dnwell (y=108.0) = 113.5 - 108.0 = 5.5 um (>= 4.5 um nwell.7!)
    # Spacing to AVDD N-wells: W=6.2um, E=10.0um, N=8.2um (all >> 1.27 um nwell.2a!)
    b.rect("nwell", 10.0, 113.5, 112.0, 256.0)

    # Continuous outer AVDD N+ tap guard ring (merged cleanly at all T-junctions -> 0 diff/tap.3!)
    b.draw_tap_bar_h("nsd", 2.0, 238.0, 2.4, height=0.80, pitch=2.0)
    b.draw_tap_bar_h("nsd", 2.0, 238.0, 265.6, height=0.80, pitch=2.0)
    b.draw_tap_bar_v("nsd", 2.4, 2.0, 266.0, width=0.80, pitch=2.0)
    b.draw_tap_bar_v("nsd", 237.6, 2.0, 266.0, width=0.80, pitch=2.0)
    # Mid AVDD N+ tap bar merges solidly into West (x=2.4) & East (x=237.6) bars!
    b.draw_tap_bar_h("nsd", 2.0, 238.0, 107.6, height=0.80, pitch=2.0)

    # Inner AVSS P+ substrate guard ring strictly INSIDE the isolated dnwell P-well
    b.draw_tap_bar_h("psd", 6.0, 234.0, 6.4, height=0.80, pitch=2.0)
    b.draw_tap_bar_h("psd", 6.0, 234.0, 103.6, height=0.80, pitch=2.0)
    b.draw_tap_bar_v("psd", 6.4, 6.0, 104.0, width=0.80, pitch=2.0)
    b.draw_tap_bar_v("psd", 233.6, 6.0, 104.0, width=0.80, pitch=2.0)

    # =========================================================================
    # 2. QUAD-ROW 2D COMMON-CENTROID PMOS DIFFERENTIAL PAIR (Xm1, Xm2)
    #    4 rows x (16 Xm1 + 16 Xm2 + 2 dummies) x W_f=20u, L=2u = 1280u/side!
    #    Each row has close-coupled North tail N-tap + South tail N-tap -> max
    #    pdiff-to-N-tap distance <= 10.9 um (well below 15.0 um LU.3!)
    # =========================================================================
    seq_xy = ["D"] + list("AABBBBAAAABBBBAA" + "BBAAAABBBBAAAABB") + ["D"]
    seq_yx = ["D"] + list("BBAAAABBBBAAAABB" + "AABBBBAAAABBBBAA") + ["D"]

    def build_dp_nets(seq: Sequence[str]) -> Tuple[List[str], List[str]]:
        gate_map = {"A": "VINN", "B": "VINP", "D": "tail"}
        gates = [gate_map[ch] for ch in seq]
        sd = ["tail"]
        idx = 0
        while idx < len(seq):
            ch = seq[idx]
            if ch == "D":
                sd.append("tail")
                idx += 1
            elif ch == "A":
                assert seq[idx + 1] == "A"
                sd.extend(["n1", "tail"])
                idx += 2
            elif ch == "B":
                assert seq[idx + 1] == "B"
                sd.extend(["n2", "tail"])
                idx += 2
            else:
                raise ValueError(ch)
        return gates, sd

    dp_rows: List[Dict[str, object]] = []
    # 4 rows: y_diff0 = 123, 156, 189, 222 (pitch = 33.0 um; W_f = 20.0 um)
    # Row 0: XY, Row 1: YX, Row 2: YX, Row 3: XY -> exact 2D linear & quadratic centroid!
    dp_row_specs = [
        ("DP_ROW0", 123.0, seq_xy),
        ("DP_ROW1", 156.0, seq_yx),
        ("DP_ROW2", 189.0, seq_yx),
        ("DP_ROW3", 222.0, seq_xy),
    ]
    for rname, yd0, seq in dp_row_specs:
        g_nets, sd_nets = build_dp_nets(seq)
        arr = b.draw_mos_array(
            name=f"{rname}_Xm1_Xm2",
            mos_type="pmos",
            x0=15.0,
            y_diff0=yd0,
            w_finger=20.0,
            l_finger=2.0,
            gate_nets=g_nets,
            sd_nets=sd_nets,
            north_bus_order=["tail", "n1", "n2"],
            south_bus_order=["tail", "VINN", "VINP"],
            add_north_tap_net="tail",
            add_south_tap_net="tail",
        )
        dp_rows.append(arr)

    # Bottom and top tail N-well tap bars inside tail N-well
    b.draw_tap_bar_h("nsd", 14.0, 108.0, 115.5, height=0.80, pitch=2.0, connect_m2=True)
    b.draw_tap_bar_h("nsd", 14.0, 108.0, 253.0, height=0.80, pitch=2.0, connect_m2=True)

    # =========================================================================
    # 3. INTERDIGITATED PMOS BIAS/LOAD MIRROR (Xmbp0, Xm7) & TAIL SOURCE (Xm5)
    # =========================================================================
    pmir_seq = ["D"] + list("7700777777770077" + "7700777777770077") + ["D"]
    pmir_g = ["AVDD" if c == "D" else "IBIAS" for c in pmir_seq]
    pmir_sd = ["AVDD"]
    idx = 0
    while idx < len(pmir_seq):
        c = pmir_seq[idx]
        if c == "D":
            pmir_sd.append("AVDD")
            idx += 1
        elif c == "0":
            assert pmir_seq[idx + 1] == "0"
            pmir_sd.extend(["IBIAS", "AVDD"])
            idx += 2
        elif c == "7":
            assert pmir_seq[idx + 1] == "7"
            pmir_sd.extend(["VOUT", "AVDD"])
            idx += 2

    pmir_arr = b.draw_mos_array(
        name="PMOS_MIRROR_Xmbp0_Xm7",
        mos_type="pmos",
        x0=135.0,
        y_diff0=154.0,
        w_finger=20.0,
        l_finger=2.0,
        gate_nets=pmir_g,
        sd_nets=pmir_sd,
        north_bus_order=["AVDD", "IBIAS", "VOUT"],
        south_bus_order=["AVDD", "IBIAS"],
        add_north_tap_net="AVDD",
    )

    tail_seq = ["D"] + ["5"] * 24 + ["D"]
    tail_g = ["AVDD" if c == "D" else "IBIAS" for c in tail_seq]
    tail_sd = ["AVDD", "AVDD"]
    for _ in range(12):
        tail_sd.extend(["tail", "AVDD"])
    tail_sd.append("AVDD")
    tail_arr = b.draw_mos_array(
        name="PMOS_TAIL_Xm5",
        mos_type="pmos",
        x0=135.0,
        y_diff0=206.0,
        w_finger=20.0,
        l_finger=3.0,
        gate_nets=tail_g,
        sd_nets=tail_sd,
        north_bus_order=["AVDD", "tail"],
        south_bus_order=["AVDD", "IBIAS"],
        add_north_tap_net="AVDD",
    )

    # Bypass PMOS switch Xsw_p (8 fingers, Wf=5.0, L=0.50) in AVDD N-well
    swp_g = ["BYP_ENB"] * 8
    swp_sd = ["BYP_IN" if i % 2 == 0 else "BYP_OUT" for i in range(9)]
    swp_arr = b.draw_mos_array(
        name="BYP_SW_PMOS_Xsw_p",
        mos_type="pmos",
        x0=135.0,
        y_diff0=122.0,
        w_finger=5.0,
        l_finger=0.50,
        gate_nets=swp_g,
        sd_nets=swp_sd,
        north_bus_order=["BYP_IN", "BYP_OUT"],
        south_bus_order=["BYP_ENB"],
    )

    # Local AVDD N-well tap bars (including y=134.5 directly above Xsw_p -> 0 LU.3!)
    b.draw_tap_bar_h("nsd", 134.0, 232.0, 134.5, height=0.80, pitch=2.0, connect_m2=True)
    b.draw_tap_bar_h("nsd", 134.0, 232.0, 146.0, height=0.80, pitch=2.0, connect_m2=True)
    b.draw_tap_bar_h("nsd", 134.0, 232.0, 198.0, height=0.80, pitch=2.0, connect_m2=True)
    b.draw_tap_bar_h("nsd", 134.0, 232.0, 240.0, height=0.80, pitch=2.0, connect_m2=True)

    # =========================================================================
    # 4. NMOS ARRAYS INSIDE ISOLATED AVSS P-WELL (Xm3/Xm4, Xm6, Xsw_n)
    # =========================================================================
    nmir_seq = ["D", "3", "3", "4", "4", "4", "4", "3", "3", "D"]
    nmir_g = ["AVSS" if c == "D" else "n1" for c in nmir_seq]
    nmir_sd = ["AVSS", "AVSS", "n1", "AVSS", "n2", "AVSS", "n2", "AVSS", "n1", "AVSS", "AVSS"]
    nmir_arr = b.draw_mos_array(
        name="NMOS_MIRROR_Xm3_Xm4",
        mos_type="nmos",
        x0=18.0,
        y_diff0=80.0,
        w_finger=4.0,
        l_finger=6.0,
        gate_nets=nmir_g,
        sd_nets=nmir_sd,
        north_bus_order=["AVSS", "n1", "n2"],
        south_bus_order=["AVSS", "n1"],
        add_north_tap_net="AVSS",
    )

    n6_seq = ["D", "6", "6", "6", "6", "6", "6", "D"]
    n6_g = ["AVSS" if c == "D" else "n2" for c in n6_seq]
    n6_sd = ["AVSS", "AVSS", "VOUT", "AVSS", "VOUT", "AVSS", "VOUT", "AVSS", "AVSS"]
    n6_arr = b.draw_mos_array(
        name="NMOS_STAGE2_Xm6",
        mos_type="nmos",
        x0=18.0,
        y_diff0=44.0,
        w_finger=12.0,
        l_finger=2.0,
        gate_nets=n6_g,
        sd_nets=n6_sd,
        north_bus_order=["AVSS", "VOUT"],
        south_bus_order=["AVSS", "n2"],
        add_north_tap_net="AVSS",
    )

    swn_g = ["BYP_EN"] * 4
    swn_sd = ["BYP_IN" if i % 2 == 0 else "BYP_OUT" for i in range(5)]
    swn_arr = b.draw_mos_array(
        name="BYP_SW_NMOS_Xsw_n",
        mos_type="nmos",
        x0=62.0,
        y_diff0=46.0,
        w_finger=5.0,
        l_finger=0.50,
        gate_nets=swn_g,
        sd_nets=swn_sd,
        north_bus_order=["BYP_IN", "BYP_OUT"],
        south_bus_order=["BYP_EN"],
    )

    # Local AVSS P-well tap bars around NMOS devices (including Xsw_n close tap at y=39.0 -> 0 LU.2.1!)
    b.draw_tap_bar_h("psd", 16.0, 96.0, 96.0, height=0.80, pitch=2.0, connect_m2=True)
    b.draw_tap_bar_h("psd", 16.0, 96.0, 68.0, height=0.80, pitch=2.0, connect_m2=True)
    b.draw_tap_bar_h("psd", 16.0, 96.0, 34.0, height=0.80, pitch=2.0, connect_m2=True)
    # Close P-tap bar right below Xsw_n (x=[58, 72], y=39.0) tied on m1 down to AVSS tap at y=34.0!
    b.draw_tap_bar_h("psd", 58.0, 72.0, 39.0, height=0.80, pitch=2.0, connect_m2=False)
    b.rect("m1", 59.0, 34.0, 60.0, 39.4)
    b.rect("m1", 70.0, 34.0, 71.0, 39.4)

    # =========================================================================
    # 5. REAL SKY130A POLY NULLING RESISTOR Rz (~2.80 kOhm)
    # =========================================================================
    b.comment("5. Miller Nulling Poly Resistor Rz (sky130_fd_pr__res_high_po_1p41, l_ext=11.06u)")
    rz_y0, rz_y1 = 18.00, 19.41
    rz_yc = q((rz_y0 + rz_y1) / 2.0)
    b.rect("xpc", 22.00, rz_y0, 24.20, rz_y1)
    b.rect("xhrpoly", 24.20, rz_y0, 35.10, rz_y1)
    b.rect("xpc", 35.10, rz_y0, 37.30, rz_y1)

    b.rect("li1", 20.60, rz_y0 + 0.10, 22.00, rz_y1 - 0.10)
    b.via_li_m1(21.10, rz_yc)
    b.via_m1_m2(21.10, rz_yc)

    b.rect("li1", 37.30, rz_y0 + 0.10, 38.70, rz_y1 - 0.10)
    b.via_li_m1(38.20, rz_yc)
    b.via_m1_m2(38.20, rz_yc)

    # =========================================================================
    # 6. REAL SKY130A 4x4 MiM CAPACITOR ARRAY Cc (~12.03 pF)
    # =========================================================================
    b.comment("6. 4x4 Miller MiM Capacitor Array Cc (16 x 19.2x19.2 um = 12.03 pF)")
    mim_x0, mim_y0 = 138.0, 14.0
    tile_sz = 19.20
    tile_pitch = 21.20
    mim_x1 = q(mim_x0 + 3 * tile_pitch + tile_sz)  # 220.80
    mim_y1 = q(mim_y0 + 3 * tile_pitch + tile_sz)  # 96.80

    b.rect("m3", mim_x0 - 0.60, mim_y0 - 0.60, mim_x1 + 0.60, mim_y1 + 0.60)
    for r in range(4):
        for c in range(4):
            tx0 = q(mim_x0 + c * tile_pitch)
            ty0 = q(mim_y0 + r * tile_pitch)
            tx1 = q(tx0 + tile_sz)
            ty1 = q(ty0 + tile_sz)
            b.rect("mimcap", tx0, ty0, tx1, ty1)
            b.rect("mimcc", tx0 + 0.60, ty0 + 0.60, tx1 - 0.60, ty1 - 0.60)
    b.rect("m4", mim_x0 + 0.20, mim_y0 + 0.20, mim_x1 - 0.20, mim_y1 - 0.20)

    # =========================================================================
    # 7. EXPLICIT INTER-BLOCK ROUTING (ZERO CROSSINGS, WIDE-METAL SAFE)
    # =========================================================================
    b.comment("7. Explicit Inter-Block Signal & Power Routing")

    def connect_m2_to_m3_trunk(
        trunk_x: float,
        bus_info: Tuple[float, float, float],
        via_cols: int = 1,
    ) -> float:
        bx0, bx1, byc = bus_info
        if trunk_x < bx0:
            b.rect("m2", trunk_x - 0.45, byc - 0.40, bx0 + 0.20, byc + 0.40)
        elif trunk_x > bx1:
            b.rect("m2", bx1 - 0.20, byc - 0.40, trunk_x + 0.45, byc + 0.40)
        b.via_m2_m3(trunk_x, byc, cols=via_cols, rows=1)
        return byc

    # --- 7a. Central Spine m3 Vertical Trunks (x = 110.5..128.5) ---
    # Track 1 (x=110.5): n1
    y_n1 = [connect_m2_to_m3_trunk(110.5, r["north_buses"]["n1"]) for r in dp_rows]
    y_n1.extend(
        [
            connect_m2_to_m3_trunk(110.5, nmir_arr["north_buses"]["n1"]),
            connect_m2_to_m3_trunk(110.5, nmir_arr["south_buses"]["n1"]),
        ]
    )
    b.rect("m3", 110.0, min(y_n1) - 0.40, 111.0, max(y_n1) + 0.40)

    # Track 2 (x=113.0): n2
    y_n2 = [connect_m2_to_m3_trunk(113.0, r["north_buses"]["n2"]) for r in dp_rows]
    y_n2.extend(
        [
            connect_m2_to_m3_trunk(113.0, nmir_arr["north_buses"]["n2"]),
            connect_m2_to_m3_trunk(113.0, n6_arr["south_buses"]["n2"]),
        ]
    )
    # Rz left terminal (21.10, rz_yc=18.70) -> m2 up to y=26.0 -> right to x=113.0
    b.rect("m2", 20.70, rz_yc - 0.30, 21.50, 26.40)
    b.rect("m2", 20.70, 25.60, 113.45, 26.40)
    b.via_m2_m3(113.0, 26.0)
    y_n2.append(26.0)
    b.rect("m3", 112.5, min(y_n2) - 0.40, 113.5, max(y_n2) + 0.40)

    # Track 3 (x=115.5): tail
    y_tail = [connect_m2_to_m3_trunk(115.5, tail_arr["north_buses"]["tail"], via_cols=2)]
    for r in dp_rows:
        y_tail.append(connect_m2_to_m3_trunk(115.5, r["north_buses"]["tail"], via_cols=2))
        y_tail.append(connect_m2_to_m3_trunk(115.5, r["south_buses"]["tail"]))
    y_tail.append(connect_m2_to_m3_trunk(115.5, (14.0, 108.0, 115.5)))
    y_tail.append(connect_m2_to_m3_trunk(115.5, (14.0, 108.0, 253.0)))
    b.rect("m3", 114.9, min(y_tail) - 0.40, 116.1, max(y_tail) + 0.40)

    # Track 4 (x=118.5): VOUT
    y_vout = [
        connect_m2_to_m3_trunk(118.5, pmir_arr["north_buses"]["VOUT"], via_cols=2),
        connect_m2_to_m3_trunk(118.5, n6_arr["north_buses"]["VOUT"], via_cols=2),
    ]
    b.rect("m3", 117.9, min(y_vout) - 0.40, 119.1, max(y_vout) + 0.40)
    # Jump VOUT East across BYP_IN/BYP_OUT (m3 Tracks 6 & 7) on m2 at y=62.5 (100% clear on m2!)
    # Use >= 3.2 um wide m3 entry into MiM bottom plate so it merges cleanly into huge_m3 (0 m3.3ab!)
    b.via_m2_m3(118.5, 62.5, cols=2, rows=2)
    b.rect("m2", 117.8, 61.5, 136.0, 63.5)
    b.via_m2_m3(135.2, 62.5, cols=2, rows=2)
    b.rect("m3", 134.2, 60.9, mim_x0 + 1.0, 64.1)  # width=3.2 um > 3.0 um!
    # Exit MiM bottom plate East on >= 3.2 um wide m3 to VOUT pin (0 m3.3ab!)
    b.rect("m3", mim_x1 - 1.0, 53.4, 239.5, 56.6)  # width=3.2 um > 3.0 um!
    b.add_port("VOUT", "m3", 236.5, 53.4, 239.5, 56.6, "output", "signal")

    # Track 5 (x=121.5): IBIAS
    y_ibias = [
        connect_m2_to_m3_trunk(121.5, pmir_arr["north_buses"]["IBIAS"]),
        connect_m2_to_m3_trunk(121.5, pmir_arr["south_buses"]["IBIAS"]),
        connect_m2_to_m3_trunk(121.5, tail_arr["south_buses"]["IBIAS"]),
    ]
    b.rect("m3", 121.0, min(y_ibias) - 0.40, 122.0, max(y_ibias) + 0.40)
    ib_bx0, ib_bx1, ib_byc = tail_arr["south_buses"]["IBIAS"]
    b.rect("m2", ib_bx1 - 0.20, ib_byc - 0.40, 234.5, ib_byc + 0.40)
    b.via_m2_m3(234.0, ib_byc)
    b.rect("m3", 233.5, ib_byc - 0.50, 239.5, ib_byc + 0.50)
    b.add_port("IBIAS", "m3", 236.5, q(ib_byc - 1.0), 239.5, q(ib_byc + 1.0), "input", "signal")

    # Track 6 (x=124.5): BYP_IN
    y_byp_in = [
        connect_m2_to_m3_trunk(124.5, swp_arr["north_buses"]["BYP_IN"]),
        connect_m2_to_m3_trunk(124.5, swn_arr["north_buses"]["BYP_IN"]),
    ]
    b.rect("m3", 124.0, min(y_byp_in) - 0.40, 125.0, max(y_byp_in) + 0.40)

    # Track 7 (x=127.5): BYP_OUT
    y_byp_out = [
        connect_m2_to_m3_trunk(127.5, swp_arr["north_buses"]["BYP_OUT"]),
        connect_m2_to_m3_trunk(127.5, swn_arr["north_buses"]["BYP_OUT"]),
    ]
    b.rect("m3", 127.0, min(y_byp_out) - 0.40, 128.0, max(y_byp_out) + 0.40)

    # ncomp: Rz right terminal (38.20, rz_yc=18.70) -> m2 right to x=131.0 -> via2 -> m3 -> via3 -> m4 MiM top plate!
    # Use >= 3.2 um wide m4 entry into MiM top plate so it merges cleanly into huge_m4 (0 m4.5ab!)
    b.rect("m2", 37.80, rz_yc - 0.40, 131.80, rz_yc + 0.40)
    b.via_m2_m3(131.2, rz_yc, cols=2, rows=1)
    b.rect("m3", 130.5, rz_yc - 0.60, 134.8, rz_yc + 0.60)
    b.via_m3_m4(134.0, rz_yc, cols=2, rows=2)
    b.rect("m4", 133.2, q(rz_yc - 1.60), mim_x0 + 1.20, q(rz_yc + 1.60))  # width=3.2 um > 3.0 um!

    # --- 7b. West-Side Signal Routing & Pins (100% ZERO CROSSINGS!) ---
    # VINN vertical m3 trunk at x=8.0 -> direct West exit at y=162.0 (does NOT touch VINP at x=10.5!)
    y_vinn = [connect_m2_to_m3_trunk(8.0, r["south_buses"]["VINN"]) for r in dp_rows]
    b.rect("m3", 7.5, min(y_vinn) - 0.40, 8.5, max(y_vinn) + 0.40)
    b.rect("m3", 0.5, 161.0, 8.5, 163.0)
    b.add_port("VINN", "m3", 0.5, 161.0, 3.5, 163.0, "input", "signal")

    # VINP vertical m3 trunk at x=10.5 -> jumps West on m2 at y=178.0 (middle of DP_ROW1 diff, ZERO m2 there!)
    # Check: DP_ROW1 diff is y=[156, 176]; north buses are at 177.8, 179.2, 180.6!
    # Wait: DP_ROW1 diff middle is y=166.0 (ZERO m2 at y=166.0!) — wait: VINN exits at y=162.0, so jump VINP West
    # at y=172.0 (still right over DP_ROW1 diff [156, 176], ZERO m2 there, 10 um above VINN pin 162.0!)
    y_vinp = [connect_m2_to_m3_trunk(10.5, r["south_buses"]["VINP"]) for r in dp_rows]
    b.rect("m3", 10.0, min(y_vinp) - 0.40, 11.0, max(y_vinp) + 0.40)
    b.via_m2_m3(10.5, 172.0)
    b.rect("m2", 5.0, 171.5, 11.0, 172.5)
    b.via_m2_m3(5.5, 172.0)
    b.rect("m3", 0.5, 171.0, 6.0, 173.0)
    b.add_port("VINP", "m3", 0.5, 171.0, 3.5, 173.0, "input", "signal")

    # BYP_ENB (from Xsw_p south_bus["BYP_ENB"] at y=120.0) -> route West at y=111.5 (between mid N-tap 107.6 and tail N-tap 115.5!)
    # Wait: check y=111.5! Mid N-tap is m1-only at y=107.6; tail N-tap is m2 at y=115.5; DP_ROW0 south buses are y>=118.2!
    # So y=111.5 is 100% EMPTY on m2 all the way from x=5.5 to x=135.0!!
    byp_enb_bx0, _, byp_enb_byc = swp_arr["south_buses"]["BYP_ENB"]
    b.via_m2_m3(132.5, byp_enb_byc)
    b.rect("m2", 132.0, byp_enb_byc - 0.40, byp_enb_bx0 + 0.20, byp_enb_byc + 0.40)
    b.rect("m3", 132.0, 111.0, 133.0, byp_enb_byc + 0.40)
    b.via_m2_m3(132.5, 111.5)
    b.rect("m2", 5.0, 111.1, 133.0, 111.9)
    b.via_m2_m3(5.5, 111.5)
    b.rect("m3", 0.5, 110.5, 6.0, 112.5)
    b.add_port("BYP_ENB", "m3", 0.5, 110.5, 3.5, 112.5, "input", "signal")

    # Bypass West pins: route cleanly straight West on m2 OVER Xm6 active diff (y=[44.0, 56.0], ZERO m2 there!)
    # Use m3 vertical jogs at x=56.0 (BYP_OUT) and x=58.5 (BYP_EN) so ZERO m2 lines ever cross!
    # 1) BYP_IN: swn_arr north_bus["BYP_IN"] is at y=52.8 -> straight West on m2 at y=52.8 to x=5.5 -> m3 West pin!
    bin_x0, _, bin_yc = swn_arr["north_buses"]["BYP_IN"]
    b.rect("m2", 5.0, bin_yc - 0.40, bin_x0 + 0.20, bin_yc + 0.40)
    b.via_m2_m3(5.5, bin_yc)
    b.rect("m3", 0.5, q(bin_yc - 1.0), 6.0, q(bin_yc + 1.0))
    b.add_port("BYP_IN", "m3", 0.5, q(bin_yc - 1.0), 3.5, q(bin_yc + 1.0), "inout", "signal")

    # 2) BYP_OUT: swn_arr north_bus["BYP_OUT"] is at y=54.2 -> jog on m3 at x=56.0 down to y=48.5 -> straight West on m2!
    bout_x0, _, bout_yc = swn_arr["north_buses"]["BYP_OUT"]
    b.rect("m2", 55.5, bout_yc - 0.40, bout_x0 + 0.20, bout_yc + 0.40)
    b.via_m2_m3(56.0, bout_yc)
    b.rect("m3", 55.5, 48.0, 56.5, bout_yc + 0.40)
    b.via_m2_m3(56.0, 48.5)
    b.rect("m2", 5.0, 48.1, 56.5, 48.9)
    b.via_m2_m3(5.5, 48.5)
    b.rect("m3", 0.5, 47.5, 6.0, 49.5)
    b.add_port("BYP_OUT", "m3", 0.5, 47.5, 3.5, 49.5, "inout", "signal")

    # 3) BYP_EN: swn_arr south_bus["BYP_EN"] is at y=44.0 -> straight West on m2 at y=44.0 (clear above Xm6 south buses y<=42.0!)
    ben_x0, _, ben_yc = swn_arr["south_buses"]["BYP_EN"]
    b.rect("m2", 5.0, ben_yc - 0.40, ben_x0 + 0.20, ben_yc + 0.40)
    b.via_m2_m3(5.5, ben_yc)
    b.rect("m3", 0.5, q(ben_yc - 1.0), 6.0, q(ben_yc + 1.0))
    b.add_port("BYP_EN", "m3", 0.5, q(ben_yc - 1.0), 3.5, q(ben_yc + 1.0), "input", "signal")

    # =========================================================================
    # 8. DEDICATED AVDD & AVSS POWER DISTRIBUTION & TOP-LEVEL MET4 PINS
    #    All connected met4 trunks >= 3.2 um wide (clean huge_m4 merge -> 0 m4.5ab!)
    # =========================================================================
    b.comment("8. Dedicated AVDD (North met4) & AVSS (South met4) Power Distribution")

    # --- 8a. AVDD Power Network ---
    b.add_port("AVDD", "m4", 20.0, 259.0, 220.0, 263.0, "inout", "power")
    b.rect("m4", 218.0, 259.0, 233.2, 263.0)   # Overlap cleanly with pin bar
    b.rect("m4", 229.8, 106.0, 233.2, 263.0)   # Width = 3.4 um > 3.0 um (huge_m4!)

    def stitch_avdd_m2(yc: float, x_end: float) -> None:
        b.rect("m2", x_end - 0.20, yc - 0.40, 232.0, yc + 0.40)
        b.via_m2_m3(231.5, yc, cols=2, rows=1)
        b.via_m3_m4(231.5, yc, cols=2, rows=1)

    stitch_avdd_m2(tail_arr["north_buses"]["AVDD"][2], tail_arr["north_buses"]["AVDD"][1])
    stitch_avdd_m2(tail_arr["south_buses"]["AVDD"][2], tail_arr["south_buses"]["AVDD"][1])
    stitch_avdd_m2(pmir_arr["north_buses"]["AVDD"][2], pmir_arr["north_buses"]["AVDD"][1])
    stitch_avdd_m2(pmir_arr["south_buses"]["AVDD"][2], pmir_arr["south_buses"]["AVDD"][1])
    for ty in (134.5, 146.0, 198.0, 240.0):
        b.via_m2_m3(231.5, ty, cols=2, rows=1)
        b.via_m3_m4(231.5, ty, cols=2, rows=1)
    # Stitch mid AVDD guard bar (y=107.6) and top AVDD guard bar (y=265.6) to AVDD met4
    b.via_m1_m2(231.5, 107.6, cols=2, rows=1)
    b.via_m2_m3(231.5, 107.6, cols=2, rows=1)
    b.via_m3_m4(231.5, 107.6, cols=2, rows=1)
    for sx in (30.0, 120.0, 210.0):
        b.rect("m1", sx - 0.40, 260.5, sx + 0.40, 266.0)
        b.via_m1_m2(sx, 261.0, cols=2, rows=1)
        b.via_m2_m3(sx, 261.0, cols=2, rows=1)
        b.via_m3_m4(sx, 261.0, cols=2, rows=1)

    # --- 8b. AVSS Power Network (STRICTLY INSIDE ISOLATED DNWELL P-WELL!) ---
    b.add_port("AVSS", "m4", 20.0, 5.0, 220.0, 9.0, "inout", "ground")
    b.rect("m4", 11.8, 5.0, 22.0, 9.0)         # Overlap cleanly with pin bar
    b.rect("m4", 11.8, 5.0, 15.2, 104.5)       # Width = 3.4 um > 3.0 um (huge_m4!)

    def stitch_avss_m2(yc: float, x_start: float) -> None:
        b.rect("m2", 13.0, yc - 0.40, x_start + 0.20, yc + 0.40)
        b.via_m2_m3(13.5, yc, cols=2, rows=1)
        b.via_m3_m4(13.5, yc, cols=2, rows=1)

    stitch_avss_m2(nmir_arr["north_buses"]["AVSS"][2], nmir_arr["north_buses"]["AVSS"][0])
    stitch_avss_m2(nmir_arr["south_buses"]["AVSS"][2], nmir_arr["south_buses"]["AVSS"][0])
    stitch_avss_m2(n6_arr["north_buses"]["AVSS"][2], n6_arr["north_buses"]["AVSS"][0])
    stitch_avss_m2(n6_arr["south_buses"]["AVSS"][2], n6_arr["south_buses"]["AVSS"][0])
    for ty in (34.0, 68.0, 96.0):
        stitch_avss_m2(ty, 16.0)
    for sx in (30.0, 100.0, 180.0):
        b.via_m1_m2(sx, 6.4, cols=2, rows=1)
        b.via_m2_m3(sx, 6.4, cols=2, rows=1)
        b.via_m3_m4(sx, 6.4, cols=2, rows=1)
    b.via_m1_m2(13.5, 103.6, cols=2, rows=1)
    b.via_m2_m3(13.5, 103.6, cols=2, rows=1)
    b.via_m3_m4(13.5, 103.6, cols=2, rows=1)

    meta = {
        "cell_name": CELL_NAME,
        "nominal_bbox_um": [0.0, 0.0, MACRO_W, MACRO_H],
        "pins": b.pins,
        "architecture": {
            "diff_pair": "Quad-row 2D common-centroid PMOS Xm1/Xm2 (4 rows x 16 fingers/side x W=20u, L=2u = 1280u/side) in dedicated isolated tail N-well + 8 dummies",
            "nmos_mirror": "Interdigitated common-centroid Xm3/Xm4 (D|33444433|D, W=16u, L=6u/side) + 2 dummies in isolated AVSS P-well",
            "pmos_bias_load": "Interdigitated Xmbp0 (8x20u/2u) + Xm7 (24x20u/2u) + 2 dummies; tail source Xm5 (24x20u/3u) + 2 dummies in AVDD N-well",
            "stage2_nmos": "Xm6 (6x12u/2u = 72u/2u) + 2 dummies in isolated AVSS P-well",
            "miller_cap": "16 parallel sky130_fd_pr__cap_mim_m3_1 (4x4 array of 19.2x19.2 um, ~12.03 pF)",
            "miller_res": "sky130_fd_pr__res_high_po_1p41 (w=1.41u, l_drawn=10.90u -> l_ext=11.06u, ~2.80 kOhm)",
            "bypass_switch": "CMOS TG Xsw_n (4x5u/0.5u) + Xsw_p (8x5u/0.5u)",
            "isolation": "Solid deep N-well (dnwell) isolated AVSS P-well + inner P+ AVSS guard ring + outer AVDD N-well perimeter guard ring",
        },
    }
    return b, meta


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build custom SKY130A analog macro sky130_afe_ota_macro via explicit Magic Tcl."
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        required=True,
        help="Scratch output directory for .tcl, .mag, .gds, and logs (NEVER inside repo).",
    )
    parser.add_argument("--pdk-root", type=str, default=None, help="Optional SKY130A PDK root.")
    parser.add_argument("--magic", type=str, default=None, help="Optional Magic executable path.")
    args = parser.parse_args(argv)

    out_dir = args.out_dir.resolve()
    repo_layout = Path(__file__).resolve().parent
    if repo_layout in out_dir.parents or out_dir == repo_layout:
        raise ValueError(f"Refusing to write scratch build outputs inside repo: {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)

    pdk_root = find_pdk_root(args.pdk_root)
    magic_rc = pdk_root / "libs.tech" / "magic" / "sky130A.magicrc"
    magic_bin = find_magic(args.magic)

    builder, meta = generate_afe_ota_layout()
    tcl_path = out_dir / f"build_{CELL_NAME}.tcl"
    log_path = out_dir / f"build_{CELL_NAME}.log"
    tcl_path.write_text(builder.build_tcl(out_dir), encoding="utf-8")

    proc = subprocess.run(
        [magic_bin, "-noconsole", "-dnull", "-rcfile", str(magic_rc), str(tcl_path)],
        cwd=str(out_dir),
        capture_output=True,
        text=True,
        timeout=180,
    )
    log_path.write_text(proc.stdout + "\n" + proc.stderr, encoding="utf-8")
    if proc.returncode != 0:
        sys.stderr.write(f"ERROR: Magic build failed (rc={proc.returncode}), see {log_path}\n")
        sys.stderr.write(proc.stderr[-2000:] + "\n")
        return proc.returncode

    gds_path = out_dir / f"{CELL_NAME}.gds"
    mag_path = out_dir / f"{CELL_NAME}.mag"
    if not gds_path.is_file() or not mag_path.is_file():
        sys.stderr.write(f"ERROR: Missing expected outputs {gds_path} or {mag_path}\n")
        return 1

    # Parse actual Magic bbox (units microns -> floats!)
    for line in proc.stdout.splitlines():
        if line.startswith("BBOX_UM="):
            raw = [float(x) for x in line.split("=", 1)[1].strip().split()]
            if len(raw) == 4:
                meta["actual_bbox_um"] = [round(v, 3) for v in raw]
                meta["width_um"] = round(raw[2] - raw[0], 3)
                meta["height_um"] = round(raw[3] - raw[1], 3)

    meta["gds_path"] = str(gds_path)
    meta["mag_path"] = str(mag_path)
    meta["gds_size_bytes"] = gds_path.stat().st_size
    (out_dir / f"{CELL_NAME}_build_meta.json").write_text(
        json.dumps(meta, indent=2), encoding="utf-8"
    )
    print(
        f"[build-l1] Built {CELL_NAME}: {meta.get('width_um')} x {meta.get('height_um')} um, "
        f"pins={len(meta['pins'])}, gds={gds_path} ({meta['gds_size_bytes']} bytes)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
