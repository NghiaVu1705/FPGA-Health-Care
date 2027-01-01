#!/usr/bin/env python3
"""Render Caravan die top view and provisional QFN-64 bonding SVGs.

Reads repo-relative JSON metadata only (zero hardcoded user paths).
Produces illustration-only SVGs strictly separate from production GDS.
"""
from __future__ import annotations

import argparse
import html
import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


DOMAIN_COLORS: Dict[str, str] = {
    "ANALOG_BARE_NOESD": "#d946ef",  # magenta - bare analog NO ESD
    "POWER_ANALOG": "#ef4444",       # red - analog supply
    "GND_ANALOG": "#991b1b",         # dark red - analog ground
    "POWER_DIGITAL": "#2563eb",      # blue - digital supply
    "GND_DIGITAL": "#1e3a8a",        # dark blue - digital ground
    "POWER_IO": "#f59e0b",           # amber - IO supply
    "GND_IO": "#92400e",             # dark amber - IO ground
    "DIGITAL_GPIO": "#10b981",       # emerald - digital GPIO
    "HOUSEKEEPING": "#06b6d4",       # cyan - housekeeping / SoC
    "NC": "#94a3b8",                 # slate - no connect
    "EP": "#475569",                 # slate dark - exposed thermal pad
}


def _esc(text: Any) -> str:
    return html.escape(str(text), quote=True)


def _pad_domain(name: str) -> str:
    if name.startswith("mprj_io["):
        idx = int(name[8:-1])
        return "ANALOG_BARE_NOESD" if 14 <= idx <= 24 else "DIGITAL_GPIO"
    if name.startswith("vdda"):
        return "POWER_ANALOG"
    if name.startswith("vssa"):
        return "GND_ANALOG"
    if name.startswith("vccd"):
        return "POWER_DIGITAL"
    if name.startswith("vssd"):
        return "GND_DIGITAL"
    if name.startswith("vddio"):
        return "POWER_IO"
    if name.startswith("vssio"):
        return "GND_IO"
    return "HOUSEKEEPING"


class SvgBuilder:
    def __init__(self, width: int, height: int, bg: str = "#f8fafc") -> None:
        self.width = width
        self.height = height
        self.parts: List[str] = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" font-family="Helvetica, Arial, sans-serif">',
            "<defs>",
            '  <pattern id="hatchReserved" width="8" height="8" patternTransform="rotate(45)" patternUnits="userSpaceOnUse">',
            '    <line x1="0" y1="0" x2="0" y2="8" stroke="#d97706" stroke-width="2" stroke-opacity="0.55"/>',
            "  </pattern>",
            '  <pattern id="hatchMoat" width="6" height="6" patternTransform="rotate(-45)" patternUnits="userSpaceOnUse">',
            '    <line x1="0" y1="0" x2="0" y2="6" stroke="#64748b" stroke-width="1.2" stroke-opacity="0.35"/>',
            "  </pattern>",
            '  <marker id="arrowDark" markerWidth="8" markerHeight="6" refX="7" refY="3" orient="auto">',
            '    <polygon points="0 0, 8 3, 0 6" fill="#0f172a"/>',
            "  </marker>",
            "</defs>",
            f'<rect x="0" y="0" width="{width}" height="{height}" fill="{bg}"/>',
        ]

    def rect(self, x: float, y: float, w: float, h: float, fill: str = "none",
             stroke: str = "none", sw: float = 1.0, rx: float = 0.0,
             dash: Optional[str] = None, opacity: float = 1.0) -> None:
        attrs = [
            f'x="{x:.2f}"', f'y="{y:.2f}"', f'width="{w:.2f}"', f'height="{h:.2f}"',
            f'fill="{fill}"', f'stroke="{stroke}"', f'stroke-width="{sw:.2f}"',
        ]
        if rx > 0:
            attrs.append(f'rx="{rx:.2f}"')
        if dash:
            attrs.append(f'stroke-dasharray="{dash}"')
        if opacity < 1.0:
            attrs.append(f'fill-opacity="{opacity:.2f}"')
        self.parts.append(f'<rect {" ".join(attrs)}/>')

    def line(self, x1: float, y1: float, x2: float, y2: float, stroke: str = "#000",
             sw: float = 1.0, dash: Optional[str] = None, opacity: float = 1.0,
             marker_end: Optional[str] = None) -> None:
        attrs = [
            f'x1="{x1:.2f}"', f'y1="{y1:.2f}"', f'x2="{x2:.2f}"', f'y2="{y2:.2f}"',
            f'stroke="{stroke}"', f'stroke-width="{sw:.2f}"',
        ]
        if dash:
            attrs.append(f'stroke-dasharray="{dash}"')
        if opacity < 1.0:
            attrs.append(f'stroke-opacity="{opacity:.2f}"')
        if marker_end:
            attrs.append(f'marker-end="url(#{marker_end})"')
        self.parts.append(f'<line {" ".join(attrs)}/>')

    def circle(self, cx: float, cy: float, r: float, fill: str = "#000",
               stroke: str = "none", sw: float = 1.0) -> None:
        self.parts.append(
            f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="{r:.2f}" fill="{fill}" stroke="{stroke}" stroke-width="{sw:.2f}"/>'
        )

    def polygon(self, pts: List[Tuple[float, float]], fill: str = "none",
                stroke: str = "none", sw: float = 1.0) -> None:
        ps = " ".join(f"{x:.2f},{y:.2f}" for x, y in pts)
        self.parts.append(f'<polygon points="{ps}" fill="{fill}" stroke="{stroke}" stroke-width="{sw:.2f}"/>')

    def text(self, x: float, y: float, s: str, size: float = 12, fill: str = "#0f172a",
             weight: str = "normal", anchor: str = "start", rotate: Optional[float] = None,
             baseline: str = "auto") -> None:
        attrs = [
            f'x="{x:.2f}"', f'y="{y:.2f}"', f'font-size="{size:.1f}"',
            f'fill="{fill}"', f'font-weight="{weight}"', f'text-anchor="{anchor}"',
        ]
        if baseline != "auto":
            attrs.append(f'dominant-baseline="{baseline}"')
        if rotate is not None:
            attrs.append(f'transform="rotate({rotate:.1f} {x:.2f} {y:.2f})"')
        self.parts.append(f'<text {" ".join(attrs)}>{_esc(s)}</text>')

    def finish(self) -> str:
        self.parts.append("</svg>")
        return "\n".join(self.parts) + "\n"


def render_die_top_view(boundary: Dict[str, Any], manifest: Optional[Dict[str, Any]], out_path: Path) -> None:
    W, H = 1600, 1600
    svg = SvgBuilder(W, H, bg="#f8fafc")

    # Header banner
    svg.rect(0, 0, W, 74, fill="#0f172a")
    svg.text(28, 32, "Caravan SKY130A Full-Die Top View — Harness vs User Analog Project Wrapper (Wave 3 RC2)", size=21.5, fill="#ffffff", weight="bold")
    svg.text(28, 58, "Full Die: 3588 × 5188 µm (18.61 mm²)  |  Wrapper: 2920 × 3520 µm (10.28 mm²)  |  63 Bond Pads  |  ILLUSTRATION ONLY — SEPARATE FROM PRODUCTION GDS", size=12.5, fill="#cbd5e1")

    # Die transform: place Caravan die cleanly on left-center (y-up -> SVG y-down)
    die_w = boundary["geometry_um"]["full_caravan_die"]["width"]
    die_h = boundary["geometry_um"]["full_caravan_die"]["height"]
    scale = 0.250  # 3588*0.250=897, 5188*0.250=1297
    ox, oy = 118.0, 134.0  # top-left corner of full die

    def tx(x_um: float) -> float:
        return ox + x_um * scale

    def ty(y_um: float) -> float:
        return oy + (die_h - y_um) * scale

    def draw_um_rect(bbox: List[float], **kw: Any) -> Tuple[float, float, float, float]:
        x0, y0, x1, y1 = bbox
        rx, ry = tx(x0), ty(y1)
        rw, rh = (x1 - x0) * scale, (y1 - y0) * scale
        svg.rect(rx, ry, rw, rh, **kw)
        return rx, ry, rw, rh

    # Outer foundry seal ring halo
    svg.rect(ox - 10, oy - 10, die_w * scale + 20, die_h * scale + 20, fill="#e2e8f0", stroke="#334155", sw=2.0, dash="6,3")
    svg.text(ox + die_w * scale / 2, oy - 18, "FOUNDRY SEAL RING (OUTSIDE PADFRAME — NOT IN USER GDS)  |  NORTH: 11 BARE ANALOG PADS mprj_io[14..24] (NO ON-CHIP ESD)", size=10.5, fill="#334155", weight="bold", anchor="middle")

    # Full Caravan die background (padframe domain)
    svg.rect(ox, oy, die_w * scale, die_h * scale, fill="#dbeafe", stroke="#1e3a8a", sw=2.2)

    # Outer padframe ring boundary (areaid_seal_outer)
    draw_um_rect(boundary["geometry_um"]["areaid_seal_outer"], fill="#eff6ff", stroke="#1d4ed8", sw=1.2)

    # Management SoC band background (harness)
    draw_um_rect([250, 250, 3338, 1180], fill="#cffafe", stroke="#0e7490", sw=1.2, dash="5,3")
    svg.text(tx(1794), ty(1055), "CARAVAN MANAGEMENT SoC (HARNESS OWNED — RISC-V, HKSPI, FLASH, PLL)", size=10.5, fill="#155e75", weight="bold", anchor="middle")

    for blk in boundary["geometry_um"]["management_soc_blocks_in_die"]:
        rx, ry, rw, rh = draw_um_rect(blk["bbox_um"], fill="#67e8f9", stroke="#0e7490", sw=0.9, opacity=0.75)
        if rw > 42 and rh > 16:
            svg.text(rx + rw / 2, ry + rh / 2 + 3, blk["name"], size=8.0, fill="#083344", anchor="middle", weight="bold")

    # User Analog Project Wrapper PR boundary
    wp_x0, wp_y0, wp_x1, wp_y1 = boundary["geometry_um"]["wrapper_pr_boundary_in_die"]
    draw_um_rect([wp_x0, wp_y0, wp_x1, wp_y1], fill="#ffffff", stroke="#0f172a", sw=2.4)
    svg.text(tx((wp_x0 + wp_x1) / 2), ty(wp_y1) + 12, "user_analog_project_wrapper  (USER GDS: 2920 × 3520 µm)", size=10.5, fill="#0f172a", weight="bold", anchor="middle")

    # Helper to shift wrapper-local coords into die coords
    def wbbox(b: List[float]) -> List[float]:
        return [wp_x0 + b[0], wp_y0 + b[1], wp_x0 + b[2], wp_y0 + b[3]]

    # Draw Isolation Moat & Domains from manifest if available
    if manifest:
        moat = manifest["domains"].get("ISOLATION_MOAT", {})
        if "bbox_um" in moat:
            rx, ry, rw, rh = draw_um_rect(wbbox(moat["bbox_um"]), fill="url(#hatchMoat)", stroke="#475569", sw=1.0, dash="4,2")
            svg.text(rx + rw / 2, ry + rh / 2 + 3.5, "ISOLATION MOAT (119 µm) — 41 SHIELDED ANALOG/ADC CONTROL SIGNALS", size=8.5, fill="#334155", anchor="middle", weight="bold")

        # AI_BIOTFM_KEEP_OUT (RESERVED — NOT INTEGRATED)
        ai = manifest["domains"].get("AI_BIOTFM_KEEP_OUT", {})
        if "bbox_um" in ai:
            rx, ry, rw, rh = draw_um_rect(wbbox(ai["bbox_um"]), fill="url(#hatchReserved)", stroke="#b45309", sw=2.0, dash="6,3")
            svg.rect(rx + 12, ry + rh / 2 - 34, rw - 24, 68, fill="#fffbeb", stroke="#d97706", sw=1.0, opacity=0.93, rx=4)
            svg.text(rx + rw / 2, ry + rh / 2 - 14, "AI_BIOTFM_KEEP_OUT", size=10.5, fill="#92400e", anchor="middle", weight="bold")
            svg.text(rx + rw / 2, ry + rh / 2 + 2, "RESERVED — NOT INTEGRATED", size=8.8, fill="#b45309", anchor="middle", weight="bold")
            ai_area = ai.get("area_mm2", 0.0)
            ai_pads = ai.get("landing_pad_count", 0)
            svg.text(rx + rw / 2, ry + rh / 2 + 16, f"{ai_area:.3f} mm² | {ai_pads} pads | vccd2/vssd2", size=7.8, fill="#78350f", anchor="middle")
            svg.text(rx + rw / 2, ry + rh / 2 + 28, "(0 fake transistors)", size=7.4, fill="#78350f", anchor="middle")

        # Placed Macros
        short_names = {
            "sky130_analog_subsystem_top": "Analog Subsystem (100% Transistor-Level)\n1960×610 µm | DNW + Guard Ring | vdda1/vssa1",
            "sky130_sram_1rw1r_64x256_8": "OpenRAM 2 KiB\n(64×256_8)",
            "wishbone_apb_bridge": "wb_apb\nbridge",
            "watchdog_timer": "wdt\ntimer",
            "i2c_master": "i2c\nmaster",
            "spi_master": "spi\nmaster",
            "spi_tft_ctrl": "spi_tft_ctrl",
            "uart_waveform_streamer": "uart_waveform\n_streamer",
            "asic_boot_diag_ctrl": "asic_boot\n_diag_ctrl",
            "analog_ctrl_if": "analog\n_ctrl_if",
            "sensor_acq_ctrl": "sensor_acq_ctrl\n(1034×1556 µm)",
            "asic_top_glue": "asic_top_glue\n(590×989 µm)",
            "asic_la_tie_bank": "asic_la_tie_bank (96× conb_1 LO)",
        }
        for m in manifest.get("placed_macros", []):
            layer = m["layer"]
            if layer == "L1_ANALOG_SUBSYSTEM":
                fill, stroke = "#f5d0fe", "#a21caf"
            elif layer == "L3_OPENRAM":
                fill, stroke = "#fed7aa", "#c2410c"
            elif layer == "L2_LA_TIE_BANK":
                fill, stroke = "#bfdbfe", "#1d4ed8"
            else:
                fill, stroke = "#a7f3d0", "#047857"
            rx, ry, rw, rh = draw_um_rect(wbbox(m["placed_bbox_um"]), fill=fill, stroke=stroke, sw=1.4, rx=2)
            label = short_names.get(m["name"], m["name"])
            if layer == "L2_LA_TIE_BANK":
                svg.text(rx + rw / 2, ry - 4, label, size=7.2, fill="#1e40af", anchor="middle", weight="bold")
                continue
            lines = label.split("\n")
            fsize = 9.5 if layer == "L1_ANALOG_SUBSYSTEM" else (8.0 if rw > 60 else 6.8)
            y_start = ry + rh / 2 - (len(lines) - 1) * (fsize + 2) / 2 + 3
            for i, ln in enumerate(lines):
                svg.text(rx + rw / 2, y_start + i * (fsize + 2), ln, size=fsize, fill="#0f172a", anchor="middle", weight="bold" if i == 0 else "normal")

    # Draw all 63 real Caravan bond pads around the die perimeter
    for pad in boundary["bond_pads"]["pads"]:
        px, py = tx(pad["x_um"]), ty(pad["y_um"])
        dom = _pad_domain(pad["die_pad_name"])
        col = DOMAIN_COLORS[dom]
        pw, ph = pad["opening_um"][0] * scale, pad["opening_um"][1] * scale
        svg.rect(px - pw / 2, py - ph / 2, pw, ph, fill=col, stroke="#0f172a", sw=0.8)

    # Outer side labels summarizing wrapper / pad groups (clear of die!)
    svg.text(ox - 16, oy + die_h * scale * 0.14, "WEST (21)", size=10.0, fill="#0f172a", weight="bold", anchor="end")
    svg.text(ox - 16, oy + die_h * scale * 0.16, "mprj_io[24]", size=8.6, fill="#a21caf", anchor="end")
    svg.text(ox - 16, oy + die_h * scale * 0.18, "vccd2/vddio/vssa2", size=8.2, fill="#475569", anchor="end")
    svg.text(ox - 16, oy + die_h * scale * 0.34, "mprj_io[25..31]", size=8.6, fill="#047857", anchor="end")
    svg.text(ox - 16, oy + die_h * scale * 0.36, "↔ io[14..20]", size=8.6, fill="#047857", anchor="end")
    svg.text(ox - 16, oy + die_h * scale * 0.52, "vdda2 / vssd2", size=8.6, fill="#b45309", anchor="end")
    svg.text(ox - 16, oy + die_h * scale * 0.68, "mprj_io[32..37]", size=8.6, fill="#047857", anchor="end")
    svg.text(ox - 16, oy + die_h * scale * 0.70, "↔ io[21..26]", size=8.6, fill="#047857", anchor="end")
    svg.text(ox - 16, oy + die_h * scale * 0.89, "vddio / vccd", size=8.6, fill="#1e3a8a", anchor="end")

    ex = ox + die_w * scale + 14
    svg.text(ex, oy + die_h * scale * 0.12, "EAST (20)", size=9.6, fill="#0f172a", weight="bold")
    svg.text(ex, oy + die_h * scale * 0.14, "mprj_io[14]", size=8.3, fill="#a21caf")
    svg.text(ex, oy + die_h * scale * 0.16, "vccd1 / io13", size=8.2, fill="#1d4ed8")
    svg.text(ex, oy + die_h * scale * 0.28, "vdda1 /", size=8.3, fill="#b91c1c")
    svg.text(ex, oy + die_h * scale * 0.296, "io[12..7]", size=8.3, fill="#047857")
    svg.text(ex, oy + die_h * scale * 0.313, "(SPI/DRDY)", size=8.0, fill="#047857")
    svg.text(ex, oy + die_h * scale * 0.52, "vdda1_2 /", size=8.0, fill="#475569")
    svg.text(ex, oy + die_h * scale * 0.536, "vssd1 /", size=8.0, fill="#475569")
    svg.text(ex, oy + die_h * scale * 0.552, "vssa1_2", size=8.0, fill="#475569")
    svg.text(ex, oy + die_h * scale * 0.72, "mprj_io[6..0]", size=8.3, fill="#047857")
    svg.text(ex, oy + die_h * scale * 0.74, "(Flash/Boot)", size=8.0, fill="#047857")

    svg.text(ox + die_w * scale / 2, oy + die_h * scale + 32, "SOUTH (11 pads): vssa | resetb | clock | vssd | flash_csb/clk/io0/io1 | gpio | vssio | vdda", size=10.5, fill="#0f172a", weight="bold", anchor="middle")
    svg.text(ox + die_w * scale / 2, oy + die_h * scale + 49, "(Wrapper South edge inside die: wb_*, wbs_*, la_data_in/out[31:0], la_data_out[127:32]→asic_la_tie_bank, user_irq[2:0])", size=9.5, fill="#475569", anchor="middle")

    # Right info panel (legend, ownership split, signoff notes)
    px0, py0, pw0 = 1138, 108, 438
    svg.rect(px0, py0, pw0, 1390, fill="#ffffff", stroke="#cbd5e1", sw=1.4, rx=8)

    cy = py0 + 28
    svg.text(px0 + 20, cy, "COLOR LEGEND", size=13, fill="#0f172a", weight="bold")
    cy += 18
    legend_items = [
        ("#f5d0fe", "#a21caf", "Analog Subsystem (RC2: CDM ESD + FILLOBS*, vdda1/vssa1)"),
        ("#a7f3d0", "#047857", "Digital Hard Macros (10/10 verified, vccd1/vssd1)"),
        ("#bfdbfe", "#1d4ed8", "asic_la_tie_bank (96× conb_1 LO, 0 vssd1 metal short)"),
        ("#fed7aa", "#c2410c", "OpenRAM 2 KiB (Gate 1 BLOCKED → CF_SRAM_1024x32)"),
        ("#fffbeb", "#b45309", "AI_BIOTFM_KEEP_OUT — RESERVED (NOT INTEGRATED)"),
        ("#cffafe", "#0e7490", "Caravan Mgmt SoC / HKSPI / RAM128 (Harness)"),
        ("#dbeafe", "#1e3a8a", "Caravan Padframe chip_io_alt (63 pads, Harness)"),
    ]
    for fill, st, lbl in legend_items:
        svg.rect(px0 + 20, cy, 18, 14, fill=fill, stroke=st, sw=1.2, rx=2)
        svg.text(px0 + 46, cy + 11, lbl, size=9.3, fill="#1e293b")
        cy += 22

    cy += 10
    svg.text(px0 + 20, cy, "BOND PAD TYPES (63 FROM caravan.def)", size=11.5, fill="#0f172a", weight="bold")
    cy += 18
    pad_legend = [
        ("ANALOG_BARE_NOESD", "11× Bare Analog (mprj_io[14..24]) NO_ESD"),
        ("DIGITAL_GPIO", "27× User Digital GPIO (w/ ESD)"),
        ("HOUSEKEEPING", "7× Mgmt/Boot (resetb, clk, flash, gpio)"),
        ("POWER_ANALOG", "4× Analog Supply (vdda, vdda1, vdda2)"),
        ("GND_ANALOG", "4× Analog Ground (vssa, vssa1, vssa2)"),
        ("POWER_DIGITAL", "3× Digital Supply (vccd, vccd1, vccd2)"),
        ("GND_DIGITAL", "3× Digital Ground (vssd, vssd1, vssd2)"),
        ("POWER_IO", "2× IO Supply (vddio, vddio_2)"),
        ("GND_IO", "2× IO Ground (vssio, vssio_2)"),
    ]
    for dom, lbl in pad_legend:
        svg.rect(px0 + 20, cy + 1, 14, 12, fill=DOMAIN_COLORS[dom], stroke="#0f172a", sw=0.7)
        svg.text(px0 + 42, cy + 11, lbl, size=9.4, fill="#334155")
        cy += 20

    cy += 16
    svg.text(px0 + 20, cy, "OWNERSHIP & SAFETY BOUNDARY", size=11.5, fill="#0f172a", weight="bold")
    cy += 20
    sections = [
        ("Foundry / Caravan Harness:", "#1e3a8a", [
            "• Outer seal ring around 3588×5188 µm die.",
            "• Padframe (chip_io_alt), 63 bond pads.",
            "• Mgmt SoC, HKSPI, 3×RAM128, PLL, POR.",
            "• On-chip ESD on digital GPIOs & rails.",
        ]),
        ("User Wrapper (user_analog_project_wrapper.gds):", "#047857", [
            "• Exact 2920×3520 µm prBoundary (no seal ring).",
            "• Analog + 119 µm moat + CDM ESD + FILLOBS*.",
            "• 10/10 L2 + LA tie bank + 1,244 nets (RC2 8/8).",
            "• AI_BIOTFM_KEEP_OUT reserved (0 fake FETs).",
        ]),
        ("External PCB / OSAT Responsibility:", "#b91c1c", [
            "• External PCB TVS REQUIRED on io_analog[10:0].",
            "• Package TENTATIVE / BLOCKED (NOT ORDERED).",
            "• 0 Caravan PCB yet; bench/phantom only.",
        ]),
    ]
    for title, tcol, bullets in sections:
        svg.text(px0 + 20, cy, title, size=10.2, fill=tcol, weight="bold")
        cy += 17
        for b in bullets:
            svg.text(px0 + 26, cy, b, size=9.3, fill="#334155")
            cy += 15.5
        cy += 9

    cy += 6
    svg.rect(px0 + 18, cy, pw0 - 36, 114, fill="#fff1f2", stroke="#e11d48", sw=1.4, rx=5)
    svg.text(px0 + 30, cy + 20, "CRITICAL WARNING — BARE ANALOG PADS", size=10.0, fill="#9f1239", weight="bold")
    svg.text(px0 + 30, cy + 37, "mprj_io[14..24] ↔ io_analog[0..10] are bare pads", size=9.1, fill="#881337")
    svg.text(px0 + 30, cy + 51, "with NO harness ESD (io_clamp[2:0] unused).", size=9.1, fill="#881337")
    svg.text(px0 + 30, cy + 66, "Wave 3 RC2 adds on-chip dual-rail CDM diodes", size=9.1, fill="#881337")
    svg.text(px0 + 30, cy + 80, "(1.91 pA, 93 fF) + 3×200Ω poly-R inside AFE.", size=9.1, fill="#881337")
    svg.text(px0 + 30, cy + 96, "→ External PCB TVS MANDATORY (IEC 61000-4-2).", size=9.1, fill="#881337", weight="bold")

    cy += 130
    svg.text(px0 + 20, cy, "SOURCES (Apache-2.0, pinned commits):", size=9.5, fill="#475569", weight="bold")
    cy += 15
    svg.text(px0 + 20, cy, "• chipfoundry/caravel_user_project_analog @ 79fba45", size=8.6, fill="#64748b")
    cy += 14
    svg.text(px0 + 20, cy, "• chipfoundry/cf-precheck @ 053b6d2 (2026.11.05)", size=8.6, fill="#64748b")
    cy += 14
    svg.text(px0 + 20, cy, "• efabless/caravel @ 27cbe49 & caravel_board @ 2812cfd", size=8.6, fill="#64748b")
    cy += 14
    svg.text(px0 + 20, cy, "• caravan_harness_boundary.json (run72 + wave3_rc2)", size=8.6, fill="#64748b")

    # Bottom disclaimer bar
    svg.rect(0, H - 30, W, 30, fill="#fef3c7", stroke="#d97706", sw=1.0)
    svg.text(W / 2, H - 11, "ILLUSTRATION ONLY — SEPARATE FROM PRODUCTION GDS  |  DO NOT MERGE INTO user_analog_project_wrapper.gds", size=11, fill="#92400e", weight="bold", anchor="middle")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(svg.finish())


def render_package_bonding_view(boundary: Dict[str, Any], pkg_spec: Dict[str, Any], out_path: Path) -> None:
    W, H = 1600, 1600
    svg = SvgBuilder(W, H, bg="#f8fafc")

    # Top title + PROVISIONAL banner
    svg.rect(0, 0, W, 74, fill="#0f172a")
    svg.text(28, 32, "Provisional QFN-64 (9×9 mm, 0.5 mm Pitch, EP) Package & Die-to-Pin Bonding Diagram", size=21, fill="#ffffff", weight="bold")
    svg.text(28, 58, "Caravan Die (3.588 × 5.188 mm) inside QFN-64-1EP  |  63 Bond Wires + Pin 19 N/C + Pin 65 EP  |  Top View, CCW from Pin 1", size=12.5, fill="#cbd5e1")
    svg.rect(0, 74, W, 32, fill="#fef2f2", stroke="#dc2626", sw=1.2)
    svg.text(W / 2, 94, "TENTATIVE / BLOCKED PACKAGE DIAGRAM — PENDING SHUTTLE ORDER & OSAT DRAWING  |  NO_PACKAGE_LOCKED_NO_SERVICE_ORDERED", size=11.5, fill="#991b1b", weight="bold", anchor="middle")

    # Package body center (shifted left so legend sits cleanly on right; extra vertical space fits rotated labels cleanly)
    cx, cy = 595.0, 690.0
    body = 630.0  # 9.0 mm -> 630 px (70 px/mm)
    px_per_mm = body / 9.0
    bx0, by0 = cx - body / 2, cy - body / 2

    # Package body outline with Pin 1 chamfer (top-left)
    ch = 28.0
    svg.polygon([
        (bx0 + ch, by0), (bx0 + body, by0), (bx0 + body, by0 + body),
        (bx0, by0 + body), (bx0, by0 + ch)
    ], fill="#e2e8f0", stroke="#1e293b", sw=2.6)

    # Pin 1 orientation dot
    svg.circle(bx0 + 36, by0 + 36, 9, fill="#0f172a")
    svg.text(bx0 + 50, by0 + 40, "PIN 1", size=10.5, fill="#0f172a", weight="bold")

    # Die cavity / Exposed thermal pad (EP Pin 65) — representative centered pad
    ep_w, ep_h = 385.0, 445.0
    svg.rect(cx - ep_w / 2, cy - ep_h / 2, ep_w, ep_h, fill="#cbd5e1", stroke="#475569", sw=1.8, dash="6,3", rx=6)
    svg.text(cx, cy + ep_h / 2 - 12, "PIN 65: EXPOSED PAD (EP) — BOARD GND (PROVISIONAL)", size=9.0, fill="#334155", anchor="middle", weight="bold")

    # Die inside EP: 3.588 x 5.188 mm scaled to cavity
    die_w_mm, die_h_mm = 3.588, 5.188
    die_s = 68.0  # px/mm -> 244 x 353 px
    dw, dh = die_w_mm * die_s, die_h_mm * die_s
    dx0, dy0 = cx - dw / 2, cy - dh / 2
    svg.rect(dx0, dy0, dw, dh, fill="#1e293b", stroke="#0f172a", sw=2.0)
    # Show wrapper inside die
    wp = boundary["geometry_um"]["wrapper_pr_boundary_in_die"]
    svg.rect(
        dx0 + (wp[0] / 1000.0) * die_s,
        dy0 + (die_h_mm - wp[3] / 1000.0) * die_s,
        ((wp[2] - wp[0]) / 1000.0) * die_s,
        ((wp[3] - wp[1]) / 1000.0) * die_s,
        fill="#334155", stroke="#94a3b8", sw=1.0,
    )
    svg.text(cx, cy - 30, "CARAVAN DIE", size=12, fill="#ffffff", anchor="middle", weight="bold")
    svg.text(cx, cy - 13, "3.588 × 5.188 mm", size=9.5, fill="#cbd5e1", anchor="middle")
    svg.text(cx, cy + 5, "user_analog_", size=8.5, fill="#a7f3d0", anchor="middle")
    svg.text(cx, cy + 16, "project_wrapper", size=8.5, fill="#a7f3d0", anchor="middle")
    svg.text(cx, cy + 28, "2.92 × 3.52 mm", size=8.0, fill="#94a3b8", anchor="middle")
    svg.text(dx0 + dw / 2, dy0 + dh - 26, "Mgmt SoC", size=8.5, fill="#67e8f9", anchor="middle", weight="bold")

    # Compute exact positions of all 64 perimeter leads (16 per side, pitch=0.5 mm -> 36.1 px)
    lead_pitch = 0.5 * px_per_mm
    lead_len = 28.0
    lead_w = 14.0
    span_half = 7.5 * lead_pitch

    def lead_center(pin_num: int) -> Tuple[float, float, str]:
        if 1 <= pin_num <= 16:      # WEST top -> bottom (CCW)
            i = pin_num - 1
            return bx0 + lead_len / 2, cy - span_half + i * lead_pitch, "WEST"
        if 17 <= pin_num <= 32:     # SOUTH left -> right (CCW)
            i = pin_num - 17
            return cx - span_half + i * lead_pitch, by0 + body - lead_len / 2, "SOUTH"
        if 33 <= pin_num <= 48:     # EAST bottom -> top (CCW)
            i = pin_num - 33
            return bx0 + body - lead_len / 2, cy + span_half - i * lead_pitch, "EAST"
        i = pin_num - 49            # NORTH right -> left (CCW)
        return cx + span_half - i * lead_pitch, by0 + lead_len / 2, "NORTH"

    # Build die pad coordinate lookup
    die_pad_xy = {
        p["die_pad_name"]: (
            dx0 + (p["x_um"] / 1000.0) * die_s,
            dy0 + (die_h_mm - p["y_um"] / 1000.0) * die_s,
        )
        for p in boundary["bond_pads"]["pads"]
    }

    # Draw bond wires first (behind leads/pads)
    for rec in pkg_spec["pins"]:
        pnum = rec["package_pin_num"]
        if pnum == 65 or pnum == 19:
            continue
        dpname = rec["die_pad_name"]
        if dpname not in die_pad_xy:
            continue
        lx, ly, pside = lead_center(pnum)
        dpx, dpy = die_pad_xy[dpname]
        # Connect to inner edge of lead
        if pside == "WEST":
            lx_in, ly_in = bx0 + lead_len, ly
        elif pside == "EAST":
            lx_in, ly_in = bx0 + body - lead_len, ly
        elif pside == "SOUTH":
            lx_in, ly_in = lx, by0 + body - lead_len
        else:
            lx_in, ly_in = lx, by0 + lead_len
        col = DOMAIN_COLORS[rec["domain"]]
        svg.line(dpx, dpy, lx_in, ly_in, stroke=col, sw=1.35, opacity=0.88)

    # Draw die bond pad dots
    for p in boundary["bond_pads"]["pads"]:
        dpx, dpy = die_pad_xy[p["die_pad_name"]]
        svg.circle(dpx, dpy, 2.3, fill=DOMAIN_COLORS[_pad_domain(p["die_pad_name"])], stroke="#ffffff", sw=0.4)

    # Draw all 64 leads & crisp non-overlapping labels
    for rec in pkg_spec["pins"]:
        pnum = rec["package_pin_num"]
        if pnum == 65:
            continue
        lx, ly, pside = lead_center(pnum)
        col = DOMAIN_COLORS[rec["domain"]]
        # Short concise label showing pin # + Caravan/user function (no mid-word clipping)
        sig = rec["caravan_signal"]
        usig = rec["user_signal_name"]
        short_alias = {
            "wdt_or_diag_irq_o": "wdt_diag_irq",
            "hk_jtag_or_diag0": "hk_jtag_hiz",
            "hk_flash_sdo": "hk_sdo(HiZ)",
            "hk_flash_sdi": "hk_sdi(HiZ)",
            "hk_flash_csb": "hk_csb(HiZ)",
            "hk_flash_sck": "hk_sck(HiZ)",
            "hk_uart_rx": "hk_uart_rx",
            "hk_uart_tx": "hk_uart_tx",
            "sensor_connected_i": "sens_conn",
            "ext_wdt_kick_i": "ext_wdt_kick",
            "uart_wave_tx_o": "uart_wave_tx",
            "drdy_i": "adc_drdy_i",
        }
        if sig.startswith("mprj_io["):
            m_idx = int(sig.split("[")[1].split("]")[0])
            short_u = short_alias.get(usig, usig[:14])
            if 14 <= m_idx <= 24:
                lbl = f"{pnum}: A{m_idx-14} ({usig})"
            else:
                lbl = f"{pnum}: m{m_idx} ({short_u})"
        else:
            lbl = f"{pnum}: {sig}"

        if pside == "WEST":
            svg.rect(bx0 - 6, ly - lead_w / 2, lead_len + 6, lead_w, fill=col, stroke="#0f172a", sw=0.7)
            svg.text(bx0 - 12, ly + 3.5, lbl, size=9.0, fill="#0f172a", anchor="end", weight="bold" if rec["domain"] == "ANALOG_BARE_NOESD" else "normal")
        elif pside == "EAST":
            svg.rect(bx0 + body - lead_len, ly - lead_w / 2, lead_len + 6, lead_w, fill=col, stroke="#0f172a", sw=0.7)
            svg.text(bx0 + body + 12, ly + 3.5, lbl, size=9.0, fill="#0f172a", anchor="start", weight="bold" if rec["domain"] == "ANALOG_BARE_NOESD" else "normal")
        elif pside == "SOUTH":
            svg.rect(lx - lead_w / 2, by0 + body - lead_len, lead_w, lead_len + 6, fill=col, stroke="#0f172a", sw=0.7)
            svg.text(lx + 3.0, by0 + body + 12, lbl, size=9.0, fill="#0f172a", anchor="start", rotate=90)
        else:  # NORTH
            svg.rect(lx - lead_w / 2, by0 - 6, lead_w, lead_len + 6, fill=col, stroke="#0f172a", sw=0.7)
            svg.text(lx + 3.0, by0 - 12, lbl, size=9.0, fill="#a21caf" if rec["domain"] == "ANALOG_BARE_NOESD" else "#0f172a", anchor="start", rotate=-90, weight="bold" if rec["domain"] == "ANALOG_BARE_NOESD" else "normal")

    # CCW direction arrow hint
    svg.line(bx0 + 36, by0 + 62, bx0 + 36, by0 + 115, stroke="#0f172a", sw=1.8, marker_end="arrowDark")
    svg.text(bx0 + 46, by0 + 96, "CCW", size=10, fill="#0f172a", weight="bold")

    # Side headers
    svg.text(bx0 - 205, cy, "WEST (Pins 1..16)", size=11, fill="#334155", weight="bold", anchor="middle", rotate=-90)
    svg.text(bx0 + body + 210, cy, "EAST (Pins 33..48)", size=11, fill="#334155", weight="bold", anchor="middle", rotate=90)
    svg.text(cx, by0 - 225, "NORTH (Pins 49..64) — 11× BARE ANALOG PADS (A0..A10 = mprj_io[14..24])", size=11, fill="#a21caf", weight="bold", anchor="middle")
    svg.text(cx, by0 + body + 215, "SOUTH (Pins 17..32) — Mgmt SoC / Boot Flash / Power", size=11, fill="#155e75", weight="bold", anchor="middle")

    # Right panel: legend & package metadata
    px0, py0, pw0 = 1165, 130, 410
    svg.rect(px0, py0, pw0, 1080, fill="#ffffff", stroke="#cbd5e1", sw=1.4, rx=8)

    # Bottom concise reference strip across the empty space below the package
    by_tbl = 1245
    svg.rect(28, by_tbl, W - 56, 290, fill="#ffffff", stroke="#cbd5e1", sw=1.4, rx=8)
    svg.text(50, by_tbl + 28, "DIGITAL GPIO MAPPING SUMMARY (27× mprj_io ↔ wrapper io[26:0], ALL WITH ON-CHIP sky130_fd_io ESD)", size=12, fill="#047857", weight="bold")
    col_x = [50, 560, 1070]
    dig_rows = [r for r in pkg_spec["pins"] if r["domain"] == "DIGITAL_GPIO"]
    for idx, rec in enumerate(dig_rows):
        c = idx // 9
        rr = idx % 9
        x = col_x[c]
        y = by_tbl + 54 + rr * 22
        svg.text(x, y, f"Pin {rec['package_pin_num']:2d} | {rec['die_pad_name']:11s} | {rec['wrapper_pin']:16s} | {rec['user_signal_name']}", size=10.0, fill="#1e293b")
    svg.text(50, by_tbl + 268, "RECONCILED (Wave 3): 1:1 parity across user_analog_project_wrapper.v, asic_top_glue.v, user_defines.v, caravel_caravan_pinout.csv & package_pinout.csv (mprj_io[0..6] boot-safe Hi-Z; 0 Caravan PCB yet).", size=9.6, fill="#047857", weight="bold")
    ly = py0 + 28
    svg.text(px0 + 20, ly, "PACKAGE SUMMARY (TENTATIVE / BLOCKED)", size=12.2, fill="#0f172a", weight="bold")
    ly += 22
    summary = [
        "Package Type:  QFN-64-1EP (9.0 × 9.0 mm)",
        "Lead Pitch:    0.5 mm (16 pins × 4 sides)",
        "Exposed Pad:   Pin 65 (tie to board GND)",
        "Bond Count:    63 die-pad → lead wires",
        "No Connect:    Pin 19 (N/C)",
        "Bare Analog:   Pins 50,51,53-55,57-62 (A0..A10)",
        "ESD (RC2):     0 harness ESD; on-chip CDM + ext TVS",
        "Lock Status:   TENTATIVE / BLOCKED (NOT ORDERED)",
    ]
    for ln in summary:
        svg.text(px0 + 20, ly, ln, size=10.3, fill="#334155")
        ly += 19

    ly += 16
    svg.text(px0 + 20, ly, "SIGNAL / POWER DOMAIN COLORS", size=12, fill="#0f172a", weight="bold")
    ly += 20
    dom_desc = [
        ("ANALOG_BARE_NOESD", "Bare Analog NO_ESD (11) — ext TVS req."),
        ("POWER_ANALOG", "Analog Supply: vdda, vdda1, vdda2 (4)"),
        ("GND_ANALOG", "Analog Ground: vssa, vssa1, vssa2 (4)"),
        ("POWER_DIGITAL", "Digital Supply: vccd, vccd1, vccd2 (3)"),
        ("GND_DIGITAL", "Digital Ground: vssd, vssd1, vssd2 (3)"),
        ("POWER_IO", "IO Padframe Supply: vddio (2)"),
        ("GND_IO", "IO Padframe Ground: vssio (2)"),
        ("DIGITAL_GPIO", "Digital GPIO w/ ESD (27)"),
        ("HOUSEKEEPING", "Mgmt SoC / Flash / Reset / Clk (7)"),
        ("NC", "No Connect — Pin 19 (1)"),
        ("EP", "Exposed Thermal Pad — Pin 65 (1)"),
    ]
    for dom, desc in dom_desc:
        svg.rect(px0 + 20, ly, 16, 12, fill=DOMAIN_COLORS[dom], stroke="#0f172a", sw=0.7)
        svg.text(px0 + 44, ly + 10, desc, size=10.0, fill="#1e293b")
        ly += 21

    ly += 20
    svg.text(px0 + 20, ly, "BARE ANALOG PAD MAPPING (io_analog)", size=11.5, fill="#a21caf", weight="bold")
    ly += 18
    for rec in pkg_spec["pins"]:
        if rec["domain"] == "ANALOG_BARE_NOESD":
            idx = int(rec["wrapper_pin"].split("[")[1].split("]")[0])
            clamp = " [clamp]" if idx in (4, 5, 6) else ""
            svg.text(px0 + 22, ly, f"Pin {rec['package_pin_num']:2d} → {rec['die_pad_name']:11s} → A{idx:2d}: {rec['user_signal_name']}{clamp}", size=9.6, fill="#4a044e")
            ly += 16

    ly += 18
    svg.rect(px0 + 18, ly, pw0 - 36, 122, fill="#fffbeb", stroke="#d97706", sw=1.4, rx=5)
    svg.text(px0 + 30, ly + 22, "MANDATORY PRE-ORDER CHECKLIST", size=10.6, fill="#92400e", weight="bold")
    svg.text(px0 + 30, ly + 42, "1. Confirm QFN-64 vs bare-die & OSAT bonding", size=9.5, fill="#78350f")
    svg.text(px0 + 30, ly + 56, "   drawing with ChipFoundry before shuttle commit.", size=9.5, fill="#78350f")
    svg.text(px0 + 30, ly + 73, "2. Unblock Gate 1: shuttle slot + CF_SRAM_1024x32", size=9.5, fill="#78350f")
    svg.text(px0 + 30, ly + 87, "   license (OpenRAM banned by cf-precheck).", size=9.5, fill="#78350f")
    svg.text(px0 + 30, ly + 104, "3. Build Caravan bring-up PCB w/ ext TVS A0..A10.", size=9.5, fill="#78350f")

    ly += 140
    svg.text(px0 + 20, ly, "NOTE: Wire routing angles are schematic top-view", size=9.2, fill="#64748b")
    ly += 14
    svg.text(px0 + 20, ly, "representations. Existing hardware/pcb/ is FPGA Bo1+Bo2", size=9.2, fill="#64748b")
    ly += 14
    svg.text(px0 + 20, ly, "only (0 Caravan PCB yet). Sources: caravel_board/caravan.", size=9.2, fill="#64748b")

    # Bottom disclaimer bar
    svg.rect(0, H - 30, W, 30, fill="#fef3c7", stroke="#d97706", sw=1.0)
    svg.text(W / 2, H - 11, "TENTATIVE / BLOCKED PENDING SHUTTLE ORDER & OSAT LOCK  |  NO_PACKAGE_LOCKED_NO_SERVICE_ORDERED  |  ILLUSTRATION ONLY — SEPARATE FROM PRODUCTION GDS", size=10.6, fill="#92400e", weight="bold", anchor="middle")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(svg.finish())


def main() -> int:
    ap = argparse.ArgumentParser(description="Render Caravan die & QFN-64 packaging SVGs.")
    ap.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[2])
    ap.add_argument("--manifest", type=Path, default=None, help="Optional wrapper manifest JSON override (defaults to wave3_rc2_candidate_gds_sync in caravan_harness_boundary.json, falling back to wave3_rc1/baseline).")
    ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--png-dir", type=Path, default=None, help="Optional scratch directory for PNG previews (never inside repo layout dirs).")
    args = ap.parse_args()

    repo = args.repo_root
    pkg_dir = repo / "asic/packaging"
    out_dir = args.out_dir or (pkg_dir / "diagrams")

    boundary = json.loads((pkg_dir / "caravan_harness_boundary.json").read_text())
    pkg_spec = json.loads((pkg_dir / "package_bonding_spec.json").read_text())
    if args.manifest is not None:
        manifest = json.loads(args.manifest.read_text())
    elif "wave3_rc2_candidate_gds_sync" in boundary:
        manifest = boundary["wave3_rc2_candidate_gds_sync"]
    elif "wave3_rc1_candidate_gds_sync" in boundary:
        manifest = boundary["wave3_rc1_candidate_gds_sync"]
    else:
        manifest_path = repo / "asic/layout/tapeout/user_analog_project_wrapper_manifest.json"
        manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else None

    die_svg = out_dir / "caravan_die_top_view.svg"
    pkg_svg = out_dir / "caravan_package_bonding_view.svg"
    render_die_top_view(boundary, manifest, die_svg)
    render_package_bonding_view(boundary, pkg_spec, pkg_svg)
    print(f"Wrote {die_svg} ({die_svg.stat().st_size} bytes)")
    print(f"Wrote {pkg_svg} ({pkg_svg.stat().st_size} bytes)")

    if args.png_dir:
        args.png_dir.mkdir(parents=True, exist_ok=True)
        for s in (die_svg, pkg_svg):
            subprocess.run(
                ["qlmanage", "-t", "-s", "1600", "-o", str(args.png_dir), str(s)],
                check=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            png = args.png_dir / f"{s.name}.png"
            print(f"Preview PNG: {png} ({png.stat().st_size if png.exists() else 0} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
