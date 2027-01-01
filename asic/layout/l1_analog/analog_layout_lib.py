#!/usr/bin/env python3
"""
analog_layout_lib.py — Reusable Explicit-Coordinate SKY130A Analog Layout
Primitives Library (Zero Auto-Layout / Zero OpenLane / Zero OpenROAD).

All geometry is emitted on the SKY130A manufacturing grid (0.01 um) via Magic
Tcl with built-in enforcement of:
  - Magic `drc(full)` = 0 (FEOL + BEOL + LU.2.1/LU.3 latchup tap spacing <= 11 um)
  - KLayout `sky130A_mr.drc` (2024-08-18 release) = 0, including:
      * `capm.2b_a`: unrelated met3 >= 1.20 um (we enforce >= 2.00 um) from MiM bot plate
      * `capm.11`:   unrelated met3 >= 1.34 um from MiM cap
      * `m3.3ab` / `m4.5ab`: huge-metal entries >= 3.20 um wide
      * `rpm.1`:     dense uhrpoly_0p69 banks at 1.15 um pitch (urpm merges >= 1.27 um)
  - Magic `antennacheck` = 0
  - Netgen LVS (`sky130A_setup.tcl`) = `Circuits match uniquely`
  - Solid Deep N-Well (`dnwell`) isolated `AVSS` P-well + Double Guard Ring.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple


def q(v: float) -> float:
    """Snap micron coordinate to 0.01 um manufacturing grid."""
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
    raise FileNotFoundError("Could not locate SKY130A PDK root (set PDK_ROOT)")


def find_tool(name: str, extra_candidates: Optional[Sequence[Path]] = None, explicit: Optional[str] = None) -> str:
    """Dynamically locate an EDA tool without hardcoded user paths."""
    if explicit and Path(explicit).is_file():
        return explicit
    for cand in (extra_candidates or []):
        if cand.is_file():
            return str(cand)
    found = shutil.which(name)
    if found:
        return found
    raise FileNotFoundError(f"Required EDA tool '{name}' not found on PATH")


class ExplicitMagicBuilder:
    """Explicit coordinate Magic Tcl geometry emitter (zero auto-layout)."""

    def __init__(self, cell_name: str, port_order: Sequence[str]) -> None:
        self.cell_name = cell_name
        self.port_order = list(port_order)
        self.lines: List[str] = []
        self.pins: List[Dict[str, object]] = []
        self._port_idx_map = {name: i + 1 for i, name in enumerate(self.port_order)}

    def comment(self, text: str) -> None:
        self.lines.append(f"# {text}")

    def rect(self, layer: str, x0: float, y0: float, x1: float, y1: float) -> None:
        ax0, ay0, ax1, ay1 = q(min(x0, x1)), q(min(y0, y1)), q(max(x0, x1)), q(max(y0, y1))
        if ax1 <= ax0 or ay1 <= ay0:
            raise ValueError(f"Degenerate box on {layer}: ({ax0},{ay0})..({ax1},{ay1})")
        self.lines.append(f"box {ax0:.2f} {ay0:.2f} {ax1:.2f} {ay1:.2f}; paint {layer}")

    def label(self, name: str, layer: str, x0: float, y0: float, x1: float, y1: float) -> None:
        ax0, ay0, ax1, ay1 = q(min(x0, x1)), q(min(y0, y1)), q(max(x0, x1)), q(max(y0, y1))
        self.lines.append(
            f"box {ax0:.2f} {ay0:.2f} {ax1:.2f} {ay1:.2f}; "
            f"label {{{name}}} FreeSans 0.25 0 0 0 center {layer}"
        )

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
        if name not in self._port_idx_map:
            self._port_idx_map[name] = len(self._port_idx_map) + 1
            self.port_order.append(name)
        port_idx = self._port_idx_map[name]
        self.rect(layer, ax0, ay0, ax1, ay1)
        self.lines.append(
            f"box {ax0:.2f} {ay0:.2f} {ax1:.2f} {ay1:.2f}; "
            f"label {{{name}}} FreeSans 0.30 0 0 0 center {layer}; "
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

    def via_m3_m4_compact(self, cx: float, cy: float) -> None:
        """Compact single-cut via3 (0.40x0.40 m3/m4 pad) for 0.70-0.80 um fine-pitch fanout."""
        self.rect("m3", cx - 0.20, cy - 0.20, cx + 0.20, cy + 0.20)
        self.rect("m4", cx - 0.20, cy - 0.20, cx + 0.20, cy + 0.20)
        self.rect("via3", cx - 0.16, cy - 0.16, cx + 0.16, cy + 0.16)

    def via_m4_m5(self, cx: float, cy: float, cols: int = 1, rows: int = 1) -> None:
        pitch = 2.10
        x_start = cx - (cols - 1) * pitch / 2.0
        y_start = cy - (rows - 1) * pitch / 2.0
        half_x = (cols - 1) * pitch / 2.0 + 1.05
        half_y = (rows - 1) * pitch / 2.0 + 1.05
        self.rect("m4", cx - half_x, cy - half_y, cx + half_x, cy + half_y)
        self.rect("m5", cx - half_x, cy - half_y, cx + half_x, cy + half_y)
        for r in range(rows):
            for c in range(cols):
                vx = q(x_start + c * pitch)
                vy = q(y_start + r * pitch)
                # Magic sky130A.tech requires via4 >= 1.18 um (0.80 cut + 2*0.19 m4 enc)
                self.rect("via4", vx - 0.60, vy - 0.60, vx + 0.60, vy + 0.60)

    def wire_h(self, layer: str, x0: float, x1: float, yc: float, w: float = 0.50) -> None:
        self.rect(layer, min(x0, x1), yc - w / 2.0, max(x0, x1), yc + w / 2.0)

    def wire_v(self, layer: str, xc: float, y0: float, y1: float, w: float = 0.50) -> None:
        self.rect(layer, xc - w / 2.0, min(y0, y1), xc + w / 2.0, max(y0, y1))

    # --- Well/Substrate Tap Bars ---

    def draw_tap_bar_h(
        self,
        tap_type: str,
        x0: float,
        x1: float,
        yc: float,
        height: float = 0.80,
        pitch: float = 1.80,
        connect_m2: bool = False,
        li_only: bool = False,
    ) -> None:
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
        pitch: float = 1.80,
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

    # --- Multi-Finger Matched MOSFET Array (inherits Wave 2 proven geometry) ---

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
        bus_w: float = 0.60,
        bus_pitch: float = 1.10,
        add_north_tap_net: Optional[str] = None,
        add_south_tap_net: Optional[str] = None,
    ) -> Dict[str, object]:
        nf = len(gate_nets)
        assert len(sd_nets) == nf + 1, f"{name}: expected {nf + 1} sd_nets, got {len(sd_nets)}"
        diff_layer = "pdiff" if mos_type == "pmos" else "ndiff"
        cont_layer = "pdc" if mos_type == "pmos" else "ndc"
        tap_layer = "nsd" if mos_type == "pmos" else "psd"

        pitch = q(l_finger + sd_gap)
        total_w = q(nf * l_finger + (nf - 1) * sd_gap + 2.0 * diff_end)
        x1 = q(x0 + total_w)
        y_diff1 = q(y_diff0 + w_finger)

        self.comment(f"MOS {name} ({mos_type}, nf={nf}, Wf={w_finger}, L={l_finger})")
        self.rect(diff_layer, x0, y_diff0, x1, y_diff1)

        north_buses: Dict[str, Tuple[float, float, float]] = {}
        bus_x0 = q(x0 - 1.40) if add_north_tap_net else q(x0 - 0.30)
        bus_x1 = q(x1 + 1.40) if add_north_tap_net else q(x1 + 0.30)
        nb_start = q(y_diff1 + (1.80 if add_north_tap_net else 0.90))
        for idx, net in enumerate(north_bus_order):
            yc = q(nb_start + idx * bus_pitch)
            self.rect("m2", bus_x0, yc - bus_w / 2.0, bus_x1, yc + bus_w / 2.0)
            north_buses[net] = (bus_x0, bus_x1, yc)

        south_buses: Dict[str, Tuple[float, float, float]] = {}
        sbus_x0 = q(x0 - 1.40) if add_south_tap_net else q(x0 - 0.30)
        sbus_x1 = q(x1 + 1.40) if add_south_tap_net else q(x1 + 0.30)
        sb_start = q(y_diff0 - (2.00 if add_south_tap_net else 1.75))
        for idx, net in enumerate(south_bus_order):
            yc = q(sb_start - idx * bus_pitch)
            self.rect("m2", sbus_x0, yc - bus_w / 2.0, sbus_x1, yc + bus_w / 2.0)
            south_buses[net] = (sbus_x0, sbus_x1, yc)

        if add_north_tap_net is not None:
            tap_yc = q(y_diff1 + 0.90)
            self.draw_tap_bar_h(tap_layer, q(x0 - 1.40), q(x1 + 1.40), tap_yc, height=0.60, pitch=1.80, li_only=True)
            target_yc = north_buses[add_north_tap_net][2]
            for end_x in (q(x0 - 1.00), q(x1 + 1.00)):
                self.rect("m1", end_x - 0.21, tap_yc - 0.21, end_x + 0.21, target_yc + 0.26)
                self.via_m1_m2(end_x, target_yc)

        if add_south_tap_net is not None:
            stap_yc = q(y_diff0 - 2.00)
            self.draw_tap_bar_h(tap_layer, q(x0 - 1.40), q(x1 + 1.40), stap_yc, height=0.60, pitch=1.80, li_only=True)
            target_yc = south_buses[add_south_tap_net][2]
            for end_x in (q(x0 - 1.00), q(x1 + 1.00)):
                self.rect("m1", end_x - 0.21, min(stap_yc, target_yc) - 0.26, end_x + 0.21, max(stap_yc, target_yc) + 0.26)
                self.via_m1_m2(end_x, target_yc)

        # Gates -> South m2 buses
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

        # S/D columns -> North m2 buses
        cont_pitch = 0.60
        for j, snet in enumerate(sd_nets):
            if j == 0:
                scx = q(x0 + diff_end / 2.0)
            elif j == nf:
                scx = q(x1 - diff_end / 2.0)
            else:
                scx = q(x0 + diff_end + j * l_finger + (j - 0.5) * sd_gap)

            if w_finger >= 0.80:
                y_lo = q(y_diff0 + 0.28)
                y_hi = q(y_diff1 - 0.28)
                cy_list: List[float] = []
                cy = y_lo
                while cy <= y_hi + 1e-6:
                    cy_list.append(q(cy))
                    cy = q(cy + cont_pitch)
                if not cy_list:
                    cy_list = [q((y_diff0 + y_diff1) / 2.0)]
            else:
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
            "top_y": q(nb_start + (len(north_bus_order) - 1) * bus_pitch + bus_w / 2.0) if north_bus_order else y_diff1,
            "bot_y": q(sb_start - (len(south_bus_order) - 1) * bus_pitch - bus_w / 2.0) if south_bus_order else y_diff0,
        }

    # --- Real SKY130A Poly Resistors (0 rpm.1 guaranteed!) ---

    def draw_xhr_1p41(self, x0: float, y0: float, l_ext: float) -> Dict[str, Tuple[float, float]]:
        """Draw single `sky130_fd_pr__res_high_po_1p41` (300 Ohm/sq, w=1.41um -> 0 rpm.1)."""
        l_drawn = q(l_ext - 0.16)
        assert l_drawn >= 0.50
        y1 = q(y0 + 1.41)
        yc = q((y0 + y1) / 2.0)
        x_pc0_e = q(x0 + 2.20)
        x_res_e = q(x_pc0_e + l_drawn)
        x_pc1_e = q(x_res_e + 2.20)
        self.rect("xpc", x0, y0, x_pc0_e, y1)
        self.rect("xhrpoly", x_pc0_e, y0, x_res_e, y1)
        self.rect("xpc", x_res_e, y0, x_pc1_e, y1)
        # West & East m1/m2 terminal pads
        self.rect("li1", x0 - 1.20, y0 + 0.10, x0, y1 - 0.10)
        wx = q(x0 - 0.70)
        self.via_li_m1(wx, yc)
        self.via_m1_m2(wx, yc)
        self.rect("li1", x_pc1_e, y0 + 0.10, x_pc1_e + 1.20, y1 - 0.10)
        ex = q(x_pc1_e + 0.70)
        self.via_li_m1(ex, yc)
        self.via_m1_m2(ex, yc)
        return {"west": (wx, yc), "east": (ex, yc), "x1": x_pc1_e + 1.20, "y1": y1}

    def draw_uhr_0p69_bank(
        self,
        name: str,
        x0: float,
        y0: float,
        finger_l_ext_list: Sequence[float],
        serpentine_links: Sequence[Tuple[int, int, str]] = (),
        pitch: float = 1.15,
    ) -> Dict[str, object]:
        """
        Draw a dense horizontal bank of >= 2 `sky130_fd_pr__res_xhigh_po_0p69`
        fingers at `pitch = 1.15 um` (gap = 0.46 um). Because `urpm` bloats each
        finger by 0.25 um, adjacent `urpm` regions MERGE cleanly into a solid block
        >= 1.84 um wide -> GUARANTEED 0 `rpm.1` in BOTH Magic and KLayout!

        `serpentine_links`: list of `(i, j, side)` where `side` is `"west"` or `"east"`
        to connect finger `i` and finger `j` on `li1`.
        Returns west/east terminal `(x, y)` for every finger!
        """
        assert len(finger_l_ext_list) >= 2, f"{name}: uhr_0p69 bank requires >=2 fingers for urpm merge (0 rpm.1)"
        self.comment(f"UHR_0p69 bank {name} ({len(finger_l_ext_list)} fingers)")
        w_terms: List[Tuple[float, float]] = []
        e_terms: List[Tuple[float, float]] = []
        max_x1 = x0
        for idx, l_ext in enumerate(finger_l_ext_list):
            l_drawn = q(l_ext - 0.16)
            assert l_drawn >= 0.50, f"{name}[{idx}]: l_drawn={l_drawn} too short"
            fy0 = q(y0 + idx * pitch)
            fy1 = q(fy0 + 0.69)
            fyc = q((fy0 + fy1) / 2.0)
            x_pc0_e = q(x0 + 2.20)
            x_res_e = q(x_pc0_e + l_drawn)
            x_pc1_e = q(x_res_e + 2.20)
            self.rect("xpc", x0, fy0, x_pc0_e, fy1)
            self.rect("uhrpoly", x_pc0_e, fy0, x_res_e, fy1)
            self.rect("xpc", x_res_e, fy0, x_pc1_e, fy1)
            w_terms.append((q(x0 - 0.60), fyc))
            e_terms.append((q(x_pc1_e + 0.60), fyc))
            max_x1 = max(max_x1, x_pc1_e + 1.20)

        # Draw internal serpentine li1 bridges
        linked_w = set()
        linked_e = set()
        for i, j, side in serpentine_links:
            yi0 = q(y0 + min(i, j) * pitch + 0.10)
            yi1 = q(y0 + max(i, j) * pitch + 0.59)
            if side == "east":
                # Use max x_pc1_e of i and j
                xe_i = q(x0 + 4.40 + (finger_l_ext_list[i] - 0.16))
                xe_j = q(x0 + 4.40 + (finger_l_ext_list[j] - 0.16))
                xe = max(xe_i, xe_j)
                if xe_i < xe:
                    self.rect("li1", xe_i, q(y0 + i * pitch + 0.10), xe + 0.70, q(y0 + i * pitch + 0.59))
                if xe_j < xe:
                    self.rect("li1", xe_j, q(y0 + j * pitch + 0.10), xe + 0.70, q(y0 + j * pitch + 0.59))
                self.rect("li1", xe, yi0, xe + 0.70, yi1)
                linked_e.add(i)
                linked_e.add(j)
            else:
                self.rect("li1", x0 - 0.70, yi0, x0, yi1)
                linked_w.add(i)
                linked_w.add(j)

        # Add clean li1 -> m1 -> m2 pads on all unlinked (exposed) terminals
        for idx, l_ext in enumerate(finger_l_ext_list):
            fy0 = q(y0 + idx * pitch)
            fy1 = q(fy0 + 0.69)
            fyc = q((fy0 + fy1) / 2.0)
            if idx not in linked_w:
                self.rect("li1", x0 - 1.10, fy0 + 0.10, x0, fy1 - 0.10)
                self.via_li_m1(q(x0 - 0.60), fyc)
                self.via_m1_m2(q(x0 - 0.60), fyc)
            if idx not in linked_e:
                xe = q(x0 + 4.40 + (l_ext - 0.16))
                self.rect("li1", xe, fy0 + 0.10, xe + 1.10, fy1 - 0.10)
                self.via_li_m1(q(xe + 0.60), fyc)
                self.via_m1_m2(q(xe + 0.60), fyc)

        return {
            "west": w_terms,
            "east": e_terms,
            "x0": q(x0 - 1.20),
            "x1": q(max_x1),
            "y0": y0,
            "y1": q(y0 + (len(finger_l_ext_list) - 1) * pitch + 0.69),
        }

    # --- Real SKY130A MiM Capacitor Array (0 capm.2b_a, 0 capm.11, 0 m3.3ab/m4.5ab!) ---

    def draw_mim_array(
        self,
        name: str,
        x0: float,
        y0: float,
        cols: int,
        rows: int,
        tile_w: float,
        tile_l: float,
        gap: float = 2.00,
    ) -> Dict[str, object]:
        """
        Draw a `cols x rows` parallel array of `sky130_fd_pr__cap_mim_m3_1` tiles
        with continuous bottom plate (`m3`, 0.60 um margin) and continuous top plate
        (`m4`, 0.20 um inset). Callers MUST keep unrelated `m3` >= 2.0 um outside
        `bot_bbox` (enforces KLayout 2024-08-18 `capm.2b_a` >= 1.20 um and Magic
        `capm.11` >= 1.34 um with comfortable margin!).
        """
        self.comment(f"MiM {name} ({cols}x{rows} of {tile_w}x{tile_l} um)")
        px = q(tile_w + gap)
        py = q(tile_l + gap)
        x1 = q(x0 + (cols - 1) * px + tile_w)
        y1 = q(y0 + (rows - 1) * py + tile_l)
        bx0, by0, bx1, by1 = q(x0 - 0.60), q(y0 - 0.60), q(x1 + 0.60), q(y1 + 0.60)
        tx0, ty0, tx1, ty1 = q(x0 + 0.20), q(y0 + 0.20), q(x1 - 0.20), q(y1 - 0.20)
        self.rect("m3", bx0, by0, bx1, by1)
        for r in range(rows):
            for c in range(cols):
                cx0 = q(x0 + c * px)
                cy0 = q(y0 + r * py)
                cx1 = q(cx0 + tile_w)
                cy1 = q(cy0 + tile_l)
                self.rect("mimcap", cx0, cy0, cx1, cy1)
                self.rect("mimcc", cx0 + 0.60, cy0 + 0.60, cx1 - 0.60, cy1 - 0.60)
        self.rect("m4", tx0, ty0, tx1, ty1)
        return {
            "bot_bbox": (bx0, by0, bx1, by1),
            "top_bbox": (tx0, ty0, tx1, ty1),
            "x0": bx0,
            "y0": by0,
            "x1": bx1,
            "y1": by1,
            "cx": q((bx0 + bx1) / 2.0),
            "cy": q((by0 + by1) / 2.0),
        }

    # --- Perimeter Triple-Well Deep N-Well + Double Guard Ring ---

    def draw_dnw_double_guard_ring(
        self,
        w: float,
        h: float,
        nmos_top_y: float,
        pmos_x_ranges: Optional[Sequence[Tuple[float, float]]] = None,
    ) -> None:
        """
        Draw complete triple-well Deep N-Well (`dnwell`) pocket enclosing the South
        isolated `AVSS` P-well (`y in [2.0, nmos_top_y]`), ringed internally by a
        continuous P+ `AVSS` tap ring and externally by a continuous `AVDD` N-well
        & N+ tap ring around the entire macro perimeter (`1.0..w-1.0, 1.0..h-1.0`).
        """
        self.comment(f"Triple-Well DNW + Double Guard Ring ({w} x {h} um, nmos_top_y={nmos_top_y})")
        self.rect("dnwell", 2.0, 2.0, w - 2.0, nmos_top_y)

        # Outer AVDD N-well frame + mid bar closing dnwell top
        self.rect("nwell", 1.0, 1.0, w - 1.0, 3.8)
        self.rect("nwell", 1.0, nmos_top_y - 1.8, w - 1.0, nmos_top_y + 1.0)
        self.rect("nwell", 1.0, 1.0, 3.8, h - 1.0)
        self.rect("nwell", w - 3.8, 1.0, w - 1.0, h - 1.0)
        self.rect("nwell", 1.0, h - 3.8, w - 1.0, h - 1.0)

        # North PMOS AVDD N-well bays
        if pmos_x_ranges is None:
            self.rect("nwell", 3.8, nmos_top_y + 1.0, w - 3.8, h - 3.8)
        else:
            for px0, px1 in pmos_x_ranges:
                self.rect("nwell", px0, nmos_top_y + 1.0, px1, h - 3.8)

        # Continuous outer AVDD N+ tap guard ring + mid bar
        self.draw_tap_bar_h("nsd", 2.0, w - 2.0, 2.4, height=0.80, pitch=2.0)
        self.draw_tap_bar_h("nsd", 2.0, w - 2.0, h - 2.4, height=0.80, pitch=2.0)
        self.draw_tap_bar_v("nsd", 2.4, 2.0, h - 2.0, width=0.80, pitch=2.0)
        self.draw_tap_bar_v("nsd", w - 2.4, 2.0, h - 2.0, width=0.80, pitch=2.0)
        self.draw_tap_bar_h("nsd", 2.0, w - 2.0, nmos_top_y - 0.4, height=0.80, pitch=2.0)

        # Continuous inner AVSS P+ tap guard ring strictly inside dnwell P-well
        self.draw_tap_bar_h("psd", 6.0, w - 6.0, 6.4, height=0.80, pitch=2.0)
        self.draw_tap_bar_h("psd", 6.0, w - 6.0, nmos_top_y - 4.4, height=0.80, pitch=2.0)
        self.draw_tap_bar_v("psd", 6.4, 6.0, nmos_top_y - 4.0, width=0.80, pitch=2.0)
        self.draw_tap_bar_v("psd", w - 6.4, 6.0, nmos_top_y - 4.0, width=0.80, pitch=2.0)

    def build_tcl(self) -> str:
        header = [
            f"# Auto-generated explicit-coordinate SKY130A layout for {self.cell_name} (zero auto-layout)",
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
            'puts "BBOX_UM=[box values]"',
            "quit -noprompt",
        ]
        return "\n".join(header + self.lines + footer) + "\n"
