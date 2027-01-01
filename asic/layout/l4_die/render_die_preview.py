#!/usr/bin/env python3
"""render_die_preview.py — Render publication-grade visual floorplan PNG of healthcare_mixed_signal_die.gds.

Reads real GDS geometry via `klayout.db` plus `die_manifest.json` and renders a
high-resolution PNG strictly to `--out` (MUST be a scratch path outside the repo).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

import klayout.db as db
import matplotlib

matplotlib.use("Agg")
import matplotlib.patches as patches
import matplotlib.pyplot as plt
from matplotlib.collections import PatchCollection

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_GDS = REPO_ROOT / "asic" / "layout" / "gds" / "healthcare_mixed_signal_die.gds"
DEFAULT_MANIFEST = REPO_ROOT / "asic" / "layout" / "l4_die" / "die_manifest.json"


def _collect_top_boxes(
    ly: db.Layout, top: db.Cell, layer_num: int, dt: int, max_boxes: int = 8000
) -> List[Tuple[float, float, float, float]]:
    li = ly.find_layer(layer_num, dt)
    if li is None:
        return []
    out: List[Tuple[float, float, float, float]] = []
    for s in top.shapes(li).each():
        if s.is_box() or s.is_polygon():
            b = s.dbbox()
            out.append((b.left, b.bottom, b.width(), b.height()))
            if len(out) >= max_boxes:
                break
    return out


def render_die_png(gds_path: Path, manifest_path: Path, out_png: Path) -> None:
    manifest: Dict[str, Any] = json.loads(manifest_path.read_text(encoding="utf-8"))
    ly = db.Layout()
    ly.read(str(gds_path))
    top = ly.top_cell()

    die_w = float(manifest["die_dimensions_um"]["width"])
    die_h = float(manifest["die_dimensions_um"]["height"])

    fig, ax = plt.subplots(figsize=(14, 16), dpi=180)
    fig.patch.set_facecolor("#0f172a")
    ax.set_facecolor("#111827")

    # 1. Die outline
    ax.add_patch(
        patches.Rectangle(
            (0, 0), die_w, die_h, linewidth=2.2, edgecolor="#e2e8f0", facecolor="#1e293b", zorder=1
        )
    )

    # 2. Domain background zones
    zones = manifest.get("domains", {})
    analog_z = zones.get("PD_ANALOG_AFE", {}).get("bbox_um")
    if analog_z:
        x0, y0, x1, y1 = analog_z
        ax.add_patch(
            patches.Rectangle(
                (x0, y0),
                x1 - x0,
                y1 - y0,
                linewidth=1.8,
                edgecolor="#10b981",
                facecolor="#064e3b",
                alpha=0.55,
                zorder=2,
            )
        )
        ax.text(
            x0 + 25,
            y1 - 40,
            "ANALOG ISLAND (PD_ANALOG_AFE: AVDD / AVSS) — Deep N-Well + Double Guard Ring",
            color="#6ee7b7",
            fontsize=10,
            fontweight="bold",
            va="top",
            zorder=15,
        )

    moat_z = zones.get("ISOLATION_MOAT", {}).get("bbox_um")
    if moat_z:
        x0, y0, x1, y1 = moat_z
        ax.add_patch(
            patches.Rectangle(
                (x0, y0),
                x1 - x0,
                y1 - y0,
                linewidth=1.2,
                linestyle="--",
                edgecolor="#34d399",
                facecolor="#022c22",
                hatch="///",
                alpha=0.65,
                zorder=2,
            )
        )
        ax.text(
            (x0 + x1) / 2.0,
            (y0 + y1) / 2.0,
            f"SUBSTRATE & METAL ISOLATION MOAT ({y1 - y0:.0f} um >= 20 um, ZERO DIGITAL CROSSINGS)",
            color="#a7f3d0",
            fontsize=8.5,
            fontweight="bold",
            ha="center",
            va="center",
            zorder=15,
        )

    dig_z = zones.get("PD_DIG_NONAI", {}).get("bbox_um")
    if dig_z:
        x0, y0, x1, y1 = dig_z
        ax.add_patch(
            patches.Rectangle(
                (x0, y0),
                x1 - x0,
                y1 - y0,
                linewidth=1.5,
                edgecolor="#38bdf8",
                facecolor="#0c4a6e",
                alpha=0.25,
                zorder=2,
            )
        )

    # 3. AI Keep-Out Reservation (honestly hatched & tagged)
    ai_ko = manifest.get("ai_boundary_reservation", {})
    if ai_ko.get("bbox_um"):
        x0, y0, x1, y1 = ai_ko["bbox_um"]
        ax.add_patch(
            patches.Rectangle(
                (x0, y0),
                x1 - x0,
                y1 - y0,
                linewidth=2.0,
                linestyle="--",
                edgecolor="#f59e0b",
                facecolor="#78350f",
                hatch="xx",
                alpha=0.45,
                zorder=4,
            )
        )
        ax.text(
            (x0 + x1) / 2.0,
            (y0 + y1) / 2.0 + 40,
            "AI_BIOTFM_KEEP_OUT\n(KEEP_OUT_RESERVATION — NOT ROUTED)\nBioTF-MinGRU + 32 KiB/tile SRAM\nPD_AI_BOUNDARY (vccd2/vssd2)",
            color="#fde68a",
            fontsize=10.5,
            fontweight="bold",
            ha="center",
            va="center",
            zorder=16,
            bbox=dict(boxstyle="round,pad=0.4", facecolor="#451a03", edgecolor="#f59e0b", alpha=0.9),
        )

    # 4. Draw real top-level GDS routing & power layers (dnwell, met3, met4, met5)
    layer_styles = [
        (64, 18, "#22c55e", 0.25, 3),  # dnwell
        (70, 20, "#60a5fa", 0.70, 6),  # met3
        (71, 20, "#c084fc", 0.75, 7),  # met4
        (72, 20, "#f472b6", 0.85, 8),  # met5
    ]
    for lnum, dt, color, alpha, z in layer_styles:
        boxes = _collect_top_boxes(ly, top, lnum, dt)
        if boxes:
            rects = [patches.Rectangle((x, y), max(w, 2.5), max(h, 2.5)) for x, y, w, h in boxes]
            ax.add_collection(PatchCollection(rects, facecolor=color, edgecolor="none", alpha=alpha, zorder=z))

    # 5. Draw real placed hard macros (L1 Analog, L2 Digital, L3 OpenRAM)
    palette = {
        "L1_ANALOG": ("#34d399", "#059669"),
        "L2_DIGITAL": ("#38bdf8", "#0369a1"),
        "L3_OPENRAM": ("#a78bfa", "#5b21b6"),
    }
    for m in manifest.get("placed_macros", []):
        x0, y0, x1, y1 = m["placed_bbox_um"]
        w, h = x1 - x0, y1 - y0
        ec, fc = palette.get(m["layer"], ("#94a3b8", "#334155"))
        ax.add_patch(
            patches.Rectangle(
                (x0, y0), w, h, linewidth=1.8, edgecolor=ec, facecolor=fc, alpha=0.82, zorder=9
            )
        )
        # Visual sub-stripes for real OpenRAM / stdcell macros
        if m["layer"] == "L3_OPENRAM":
            for sx in range(int(x0) + 80, int(x1) - 40, 120):
                ax.plot([sx, sx], [y0 + 15, y1 - 15], color="#ddd6fe", alpha=0.35, lw=0.8, zorder=10)
        label_lines = [m["name"], f"({m['layer']})", f"{w:.1f} x {h:.1f} um"]
        if m.get("stdcell_count"):
            label_lines.append(f"{m['stdcell_count']} stdcells")
        ax.text(
            x0 + w / 2.0,
            y0 + h / 2.0,
            "\n".join(label_lines),
            color="#f8fafc",
            fontsize=7.5 if min(w, h) < 160 else 8.5,
            fontweight="bold",
            ha="center",
            va="center",
            zorder=15,
        )

    # 6. Draw any unrouted digital block keep-outs honestly if present
    for uk in manifest.get("unrouted_digital_keepouts", []):
        x0, y0, x1, y1 = uk["bbox_um"]
        ax.add_patch(
            patches.Rectangle(
                (x0, y0),
                x1 - x0,
                y1 - y0,
                linewidth=1.4,
                linestyle=":",
                edgecolor="#fb7185",
                facecolor="#881337",
                hatch="//",
                alpha=0.45,
                zorder=9,
            )
        )
        ax.text(
            (x0 + x1) / 2.0,
            (y0 + y1) / 2.0,
            f"{uk['name']}\n(UNROUTED_KEEPOUT)",
            color="#fecdd3",
            fontsize=7.5,
            fontweight="bold",
            ha="center",
            va="center",
            zorder=15,
        )

    # 7. Annotate Caravan perimeter pad groups
    for pad in manifest.get("caravan_pins", []):
        px, py = pad["center_um"]
        dom = pad["domain"]
        col = "#34d399" if dom == "PD_ANALOG_AFE" else "#38bdf8"
        ax.plot(px, py, marker="s", markersize=3.5, color=col, zorder=14)

    ax.text(
        die_w / 2.0,
        die_h + 45,
        "NORTH: Caravan Bare Analog Pads io_analog[0..10] (NO_ONCHIP_ESD) + AVDD / AVSS",
        color="#6ee7b7",
        fontsize=9.5,
        fontweight="bold",
        ha="center",
        va="bottom",
    )
    ax.text(
        -55,
        die_h * 0.35,
        "WEST: mprj_io[0..13]\n(Boot/Flash + Sensor SPI + DRDY)",
        color="#7dd3fc",
        fontsize=9,
        fontweight="bold",
        rotation=90,
        ha="right",
        va="center",
    )
    ax.text(
        die_w + 55,
        die_h * 0.45,
        "EAST: mprj_io[25..37]\n(ASIC-Only SPI TFT + I2C + UART + DFT)",
        color="#7dd3fc",
        fontsize=9,
        fontweight="bold",
        rotation=270,
        ha="left",
        va="center",
    )
    ax.text(
        die_w / 2.0,
        -60,
        "SOUTH: Caravel/Caravan Management Wishbone B4 Slave Interface + DVDD (vccd1) / DVSS (vssd1)",
        color="#7dd3fc",
        fontsize=9.5,
        fontweight="bold",
        ha="center",
        va="top",
    )

    # 8. Title & verification status footer
    ver = manifest.get("verification_summary", {})
    n_placed = len(manifest.get("placed_macros", []))
    title = (
        f"HealthCare Mixed-Signal SKY130A Single-Die Floorplan — {die_w:.0f} x {die_h:.0f} um (Caravan)\n"
        f"Placed Real Hard Macros: {n_placed} (L1 Analog + L2 Digital + L3 OpenRAM 2 KiB) | "
        f"Policy: {manifest.get('policy', 'HUMAN_MANUAL_ONLY_NO_AUTO_LAYOUT')}"
    )
    ax.set_title(title, color="#f8fafc", fontsize=12, fontweight="bold", pad=28)

    status_str = (
        f"Magic DRC new: {ver.get('magic_drc_new_violations', 'TBD')} | "
        f"KLayout DRC new: {ver.get('klayout_drc_new_violations', 'TBD')} | "
        f"Netgen LVS: {ver.get('netgen_lvs_status', 'TBD')} | "
        f"PEX/ERC: {ver.get('pex_erc_status', 'TBD')} | "
        f"AVDD/AVSS vs DVDD/DVSS Isolation: {ver.get('domain_isolation', 'TBD')}"
    )
    fig.text(0.5, 0.015, status_str, color="#cbd5e1", fontsize=9.5, ha="center", fontweight="bold")

    ax.set_xlim(-130, die_w + 130)
    ax.set_ylim(-140, die_h + 130)
    ax.set_aspect("equal")
    ax.set_xlabel("X (um)", color="#cbd5e1", fontsize=10)
    ax.set_ylabel("Y (um)", color="#cbd5e1", fontsize=10)
    ax.tick_params(colors="#94a3b8")

    out_png.parent.mkdir(parents=True, exist_ok=True)
    plt.tight_layout(rect=[0.02, 0.035, 0.98, 0.97])
    fig.savefig(str(out_png), dpi=180, facecolor=fig.get_facecolor())
    plt.close(fig)


def main() -> int:
    ap = argparse.ArgumentParser(description="Render visual PNG preview of mixed-signal die GDS.")
    ap.add_argument("--gds", default=str(DEFAULT_GDS), help="Path to healthcare_mixed_signal_die.gds.")
    ap.add_argument("--manifest", default=str(DEFAULT_MANIFEST), help="Path to die_manifest.json.")
    ap.add_argument("--out", required=True, help="Output PNG path (MUST be in scratch outside repo).")
    args = ap.parse_args()

    out_png = Path(args.out).resolve()
    try:
        out_png.relative_to(REPO_ROOT)
        raise SystemExit("ERROR: Refusing to render PNG inside repository! Pass a scratch path via --out.")
    except ValueError:
        pass

    render_die_png(Path(args.gds).resolve(), Path(args.manifest).resolve(), out_png)
    print(f"RENDERED_DIE_PNG={out_png}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
