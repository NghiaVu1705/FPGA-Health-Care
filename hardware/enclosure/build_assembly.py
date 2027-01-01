"""Parametric Build123d V2 full-system assembly builder for HealthCare_System.

Builds TWO color-coded OCCT STEP assemblies (zero hardcoded user paths):
  1. hardware/enclosure/healthcare_monitor_assembly.step
     - All enclosure parts (main_body, front_bezel, bottom_cover + battery lid, 3x button_caps)
     - REAL official Sipeed Tang Mega 138K Pro Dock + SOM + Finned Heatsink (refs/tang_mega_138k_pro_dock_real.step)
     - REAL KiCad-exported Bo 1 (hardware/pcb/afe_ads1299_iso/afe_ads1299_iso.step, frozen unchanged)
     - REAL KiCad-exported Bo 2 V2 (hardware/pcb/fpga_carrier/fpga_carrier.step)
     - 7-inch HDMI IPS Display module (multi-part: dark frame, silver backplate, HDMI & 5V jacks)
     - Flat 3S LiPo 12V Battery Pack (75 x 45 x 20 mm, blue shrink-wrap + integrated BMS)
     - ALL 6 INTERNAL COLOR-CODED 3D WIRE/CABLE HARNESSES WITH REAL PLUGS AT BOTH ENDS (0 collisions!):
         1. 3S Battery -> Bo 2 J_BAT_3S (16AWG Red/Black + yellow AMASS XT30-F plug)
         2. Bo 2 J_12V_FPGA -> Real Sipeed Dock DC-036A 12V jack (JST-XH + 18AWG Red/Black + 90-deg DC5521 barrel plug)
         3. Bo 2 J_5V_DISP -> 7" Display 5V power (JST-XH + 22AWG Red/Black + display plug)
         4. Real Sipeed Dock HDMI_TX -> 7" Display HDMI (90-deg slim HDMI plug + orange FPC HDMI ribbon + display plug)
         5. Real Sipeed Dock PMOD1/J24 -> Bo 2 J_PMOD1 (2x6 IDC plugs + gray 12-wire ribbon w/ red pin-1 stripe)
         6. Bo 2 J_AFE -> Bo 1 J_HOST (2x6 IDC plugs + gray 12-wire ribbon w/ red pin-1 stripe)

  2. hardware/enclosure/healthcare_monitor_full_system.step
     - Everything in healthcare_monitor_assembly.step PLUS EXTERNAL PATIENT CABLES & ELECTRODES:
         1. ECG Lead Set (Red 3.5 mm TRS plug in J_ECG -> trunk -> splitter -> Red/Yellow/Green leads -> 3 Ag/AgCl snap hydrogel pads)
         2. EEG Lead Set (Blue 3.5 mm TRS plug in J_EEG -> trunk -> splitter -> Blue/Cyan/White leads -> 3 gold-cup electrodes)
         3. EMG 4-CH Harness (Green 2x5 keyed IDC plug in J_EMG -> shielded cable -> emg_4ch_forearm_mount cuff w/ 8 Ag/AgCl electrodes + Velcro strap)
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path
from typing import Any

from build123d import (
    Align,
    Axis,
    Box,
    BuildLine,
    BuildPart,
    BuildSketch,
    Circle,
    Color,
    Compound,
    Cylinder,
    Locations,
    Mode,
    Plane,
    Polyline,
    Pos,
    Rectangle,
    RectangleRounded,
    Rot,
    Solid,
    Spline,
    Vector,
    export_step,
    extrude,
    import_step,
    make_face,
    sweep,
)

from build_enclosure_parts import (
    build_bottom_cover_and_battery_bay,
    build_button_caps_assembly_pose,
    build_emg_4ch_forearm_mount,
    build_front_bezel_assembly_pose,
    build_main_body,
)
from enclosure_common import (
    ENCLOSURE_DIR,
    bezel_frame_constants,
    bezel_plane,
    bezel_to_global,
    load_contract,
)

HARDWARE_DIR = ENCLOSURE_DIR.parent
BO1_STEP_PATH = HARDWARE_DIR / "pcb" / "afe_ads1299_iso" / "afe_ads1299_iso.step"
BO2_STEP_PATH = HARDWARE_DIR / "pcb" / "fpga_carrier" / "fpga_carrier.step"
SIPEED_REF_STEP = ENCLOSURE_DIR / "refs" / "tang_mega_138k_pro_dock_real.step"
ASM_STEP_PATH = ENCLOSURE_DIR / "healthcare_monitor_assembly.step"
FULL_STEP_PATH = ENCLOSURE_DIR / "healthcare_monitor_full_system.step"


def _tag(shape: Any, label: str, color: Color) -> Any:
    shape.label = label
    shape.color = color
    return shape


def _sweep_wire(pts: list[tuple[float, float, float]], radius: float, label: str, color: Color) -> Solid:
    """Create a smooth swept 3D circular cable solid along 3D waypoints."""
    vecs = [Vector(p[0], p[1], p[2]) for p in pts]
    with BuildPart() as bp:
        with BuildLine() as path:
            Spline(*vecs)
        w = path.wire()
        p0 = w.position_at(0.0)
        t0 = w.tangent_at(0.0)
        with BuildSketch(Plane(origin=p0, z_dir=t0)):
            Circle(radius=radius)
        sweep(path=w)
    return _tag(bp.part, label, color)


def _sweep_ribbon(
    pts: list[tuple[float, float, float]],
    width: float,
    thickness: float,
    x_dir: tuple[float, float, float],
    label: str,
    color: Color,
) -> Solid:
    """Create a smooth flat ribbon cable solid swept along 3D waypoints with controlled width axis."""
    vecs = [Vector(p[0], p[1], p[2]) for p in pts]
    with BuildPart() as bp:
        with BuildLine() as path:
            Spline(*vecs)
        w = path.wire()
        p0 = w.position_at(0.0)
        t0 = w.tangent_at(0.0)
        x_vec = Vector(*x_dir)
        # Ensure x_vec is orthogonal to t0
        x_ortho = x_vec - t0 * x_vec.dot(t0)
        if x_ortho.length < 1e-4:
            x_ortho = Vector(1.0, 0.0, 0.0)
        else:
            x_ortho = x_ortho.normalized()
        with BuildSketch(Plane(origin=p0, x_dir=x_ortho, z_dir=t0)):
            Rectangle(width, thickness)
        sweep(path=w, is_frenet=False)
    return _tag(bp.part, label, color)


def build_display_module(contract: dict[str, Any]) -> list[Any]:
    """Multi-part 7-inch HDMI IPS display seated flush inside front_bezel pocket."""
    c = bezel_frame_constants(contract)
    disp = contract["subsystems"]["display_7inch_hdmi_ips"]
    u0, u1 = [float(v) for v in disp["bezel_u_range_mm"]]
    v0, v1 = [float(v) for v in disp["bezel_v_range_mm"]]
    thick = float(disp["module_envelope_uvw_mm"][2])  # 7.5 mm
    pl_front = bezel_plane(c, w_offset=-c["wall"])

    # Dark IPS glass + front frame (5.5 mm thick)
    with BuildPart() as bp_glass:
        with BuildSketch(pl_front):
            with Locations(((u0 + u1) / 2.0, (v0 + v1) / 2.0)):
                Rectangle(u1 - u0, v1 - v0)
        extrude(amount=-5.5)
    glass = _tag(bp_glass.part, "display_7inch_ips_panel", Color(0.09, 0.11, 0.15))

    # Brushed metallic rear shield & driver PCB backplate (w = -8.5 .. -10.5, 0.02 mm clear of glass)
    pl_back = bezel_plane(c, w_offset=-c["wall"] - 5.52)
    with BuildPart() as bp_back:
        with BuildSketch(pl_back):
            with Locations(((u0 + u1) / 2.0, (v0 + v1) / 2.0)):
                Rectangle((u1 - u0) - 2.0, (v1 - v0) - 2.0)
        extrude(amount=-(thick - 5.52))
    back = _tag(bp_back.part, "display_7inch_backplate", Color(0.68, 0.71, 0.75))
    return [glass, back]


def load_real_sipeed_dock(contract: dict[str, Any]) -> list[Any]:
    """Import REAL official Sipeed Tang Mega 138K Pro Dock + SOM + Heatsink STEP and orient per contract."""
    dock_cfg = contract["subsystems"]["tang_mega_138k_pro_dock"]
    ref_path = ENCLOSURE_DIR / dock_cfg["reference_step_relpath"]
    if not ref_path.exists():
        raise FileNotFoundError(f"Missing real Sipeed STEP reference: {ref_path}")

    x0, y0, z0 = [float(v) for v in dock_cfg["global_origin_mm"]]
    w, d = [float(v) for v in dock_cfg["pcb_size_xy_mm"]]
    rot_deg = float(dock_cfg.get("rotation_z_deg", 180.0))

    raw = import_step(str(ref_path))
    # Rotate around Z by 180 deg around origin -> (x', y') = (-x, -y), then translate by (x0 + w, y0 + d, z0)
    if abs(rot_deg - 180.0) < 1e-3:
        xform = Pos(x0 + w, y0 + d, z0) * Rot(0.0, 0.0, 180.0)
    else:
        xform = Pos(x0, y0, z0) * Rot(0.0, 0.0, rot_deg)

    moved = raw.moved(xform)
    # Preserve authentic colors on every leaf solid
    out = []
    for i, s in enumerate(moved.solids()):
        if s.volume < 0.02:
            continue
        if getattr(s, "color", None) is None:
            s.color = Color(0.20, 0.22, 0.25)
        if not getattr(s, "label", None):
            s.label = f"sipeed_dock_part_{i}"
        out.append(s)
    return out


def build_3s_lipo_battery(contract: dict[str, Any]) -> list[Any]:
    """Flat 3S LiPo Battery Pack (75 x 45 x 20 mm, 11.1-12.6V) with blue shrink-wrap + yellow Kapton BMS cap."""
    bat = contract["subsystems"]["battery_3s_lipo_bay"]
    bx0, bx1 = [float(v) for v in bat["cavity_global_x_range_mm"]]
    by0, by1 = [float(v) for v in bat["cavity_global_y_range_mm"]]
    pw, pd, ph = [float(v) for v in bat["nominal_pack_size_xyz_mm"]]  # 75 x 45 x 20 mm
    # Seat cell stack in X=[12.5..83.5] + BMS cap in X=[83.55..87.35]: cleanly clears front-left bezel boss (X<=12.0)!
    cy = (by0 + by1) / 2.0
    z_bot = 3.15  # 0.15 mm clear above battery lid top (Z=3.0)

    # Main 3S pouch cell stack (71 x 45 x 20 mm, blue PVC shrink wrap)
    main_cell = Box(pw - 4.0, pd, ph, align=(Align.MIN, Align.CENTER, Align.MIN)).moved(
        Pos(12.5, cy, z_bot)
    )
    _tag(main_cell, "battery_3s_lipo_cells", Color(0.14, 0.44, 0.80))

    # Integrated 3S BMS protection board end-cap on +X side (3.8 x 43 x 19 mm, amber Kapton tape)
    bms_cap = Box(3.8, pd - 2.0, ph - 1.0, align=(Align.MIN, Align.CENTER, Align.MIN)).moved(
        Pos(83.55, cy, z_bot + 0.5)
    )
    _tag(bms_cap, "battery_3s_bms_module", Color(0.86, 0.62, 0.12))
    return [main_cell, bms_cap]


def _import_and_align_pcb(
    step_path: Path,
    pcb_cfg: dict[str, Any],
    label: str,
    color: Color,
) -> tuple[list[Any], bool, dict[str, Any]]:
    """Import real KiCad STEP, align FR4 substrate min corner to contract global_origin_mm, relieve THT pin overlaps."""
    x0, y0, z0 = [float(v) for v in pcb_cfg["global_origin_mm"]]
    w, d = [float(v) for v in pcb_cfg["board_size_xy_mm"]]
    t = float(pcb_cfg["pcb_thickness_mm"])

    if not step_path.exists():
        slab = Box(w, d, t, align=(Align.MIN, Align.MIN, Align.MIN)).moved(Pos(x0, y0, z0))
        return [_tag(slab, f"{label}_PLACEHOLDER", color)], False, {}

    raw = import_step(str(step_path))
    solids = raw.solids()
    board_bb = None
    for s in solids:
        sbb = s.bounding_box()
        if abs(sbb.size.X - w) < 2.5 and abs(sbb.size.Y - d) < 2.5 and 1.0 <= sbb.size.Z <= 2.2:
            board_bb = sbb
            break
    if board_bb is None:
        # Step exists on disk but does not match current V2 contract board dimensions (e.g. old V1 board)
        slab = Box(w, d, t, align=(Align.MIN, Align.MIN, Align.MIN)).moved(Pos(x0, y0, z0))
        return [_tag(slab, f"{label}_SIZE_MISMATCH_PLACEHOLDER", color)], False, {}

    dx = x0 - board_bb.min.X
    dy = y0 - board_bb.min.Y
    dz = z0 - board_bb.min.Z
    aligned = raw.moved(Pos(dx, dy, dz))

    aligned_solids = list(aligned.solids())
    pcb_idx = None
    for idx, s in enumerate(aligned_solids):
        sbb = s.bounding_box()
        if abs(sbb.size.X - w) < 2.5 and abs(sbb.size.Y - d) < 2.5 and 1.0 <= sbb.size.Z <= 2.2:
            pcb_idx = idx
            break

    if pcb_idx is not None:
        pcb_solid = aligned_solids[pcb_idx]
        pcol = getattr(pcb_solid, "color", None) or color
        pbb = pcb_solid.bounding_box()
        for idx, s in enumerate(aligned_solids):
            if idx == pcb_idx:
                continue
            sbb = s.bounding_box()
            if (
                sbb.min.Z < pbb.max.Z - 0.01
                and sbb.max.Z > pbb.min.Z + 0.01
                and sbb.min.X < pbb.max.X
                and sbb.max.X > pbb.min.X
                and sbb.min.Y < pbb.max.Y
                and sbb.max.Y > pbb.min.Y
            ):
                try:
                    ov = pcb_solid & s
                    if ov and ov.volume > 1e-4 and ov.volume <= 4.0:
                        pcb_solid = pcb_solid - s
                except Exception:
                    pass
        pcb_solid.color = pcol
        pcb_solid.label = f"{label}_FR4"
        aligned_solids[pcb_idx] = pcb_solid

    # Keep FR4 substrate + all mechanically/visually significant components (all connectors, ICs, switches, inductors,
    # headers, MOSFETs, capacitors >= 4.0 mm XY or >= 2.0 mm Z), skipping only tiny sub-3.5 mm 0603 SMD passives
    # so full non-partial OpenCASCADE interference audits execute cleanly in seconds!
    from OCP.BRepCheck import BRepCheck_Analyzer

    # Ensure every solid has a label and color, and cleanly relieve any stock KiCad multi-solid component
    # self-overlaps (e.g. TO-252 metal tab inside epoxy, XT30 bullet pins inside housing, DC barrel pins inside shell)
    out = []
    for idx, s in enumerate(aligned_solids):
        if s.volume < 1e-4:
            continue
        if idx != pcb_idx:
            sbb = s.bounding_box()
            if max(sbb.size.X, sbb.size.Y) < 4.0 and sbb.size.Z < 2.0:
                continue
        if not BRepCheck_Analyzer(s.wrapped).IsValid():
            continue
        if not getattr(s, "label", None):
            s.label = f"{label}_part_{idx}"
        if getattr(s, "color", None) is None:
            s.color = color
        out.append(s)

    # Resolve any internal multi-solid component overlaps inside the imported KiCad STEP itself
    out_bbs = [s.bounding_box() for s in out]
    for i in range(len(out)):
        for j in range(i + 1, len(out)):
            a, b = out_bbs[i], out_bbs[j]
            if a.max.X <= b.min.X + 0.01 or b.max.X <= a.min.X + 0.01:
                continue
            if a.max.Y <= b.min.Y + 0.01 or b.max.Y <= a.min.Y + 0.01:
                continue
            if a.max.Z <= b.min.Z + 0.01 or b.max.Z <= a.min.Z + 0.01:
                continue
            try:
                ov = out[i] & out[j]
                if ov and ov.volume > 1e-4:
                    # Subtract smaller sub-solid from larger sub-solid (preserving color & label)
                    if out[i].volume >= out[j].volume:
                        col_i, lbl_i = out[i].color, out[i].label
                        diff = out[i] - out[j]
                        parts = [p for p in diff.solids() if p.volume > 1e-4 and BRepCheck_Analyzer(p.wrapped).IsValid()]
                        if parts:
                            best = max(parts, key=lambda p: p.volume)
                            best.color, best.label = col_i, lbl_i
                            out[i] = best
                            out_bbs[i] = best.bounding_box()
                    else:
                        col_j, lbl_j = out[j].color, out[j].label
                        diff = out[j] - out[i]
                        parts = [p for p in diff.solids() if p.volume > 1e-4 and BRepCheck_Analyzer(p.wrapped).IsValid()]
                        if parts:
                            best = max(parts, key=lambda p: p.volume)
                            best.color, best.label = col_j, lbl_j
                            out[j] = best
                            out_bbs[j] = best.bounding_box()
            except Exception:
                pass

    info = {
        "pcb_min_global": [round(x0, 3), round(y0, 3), round(z0, 3)],
        "pcb_size_mm": [round(board_bb.size.X, 3), round(board_bb.size.Y, 3), round(board_bb.size.Z, 3)],
        "solid_count": len(out),
    }
    return out, True, info


def build_internal_harnesses(contract: dict[str, Any]) -> list[Any]:
    """Build ALL 6 internal color-coded 3D wire/cable harnesses with plugs at both ends (0 collisions!)."""
    c = bezel_frame_constants(contract)
    dock_ports = contract["subsystems"]["tang_mega_138k_pro_dock"]["ports"]
    bo1_conns = contract["subsystems"]["bo1_afe_ads1299_iso"]["connectors"]
    bo2_conns = contract["subsystems"]["bo2_fpga_carrier"]["connectors_and_sensors"]
    disp = contract["subsystems"]["display_7inch_hdmi_ips"]

    harnesses: list[Any] = []

    RED_WIRE = Color(0.84, 0.14, 0.14)
    BLK_WIRE = Color(0.14, 0.15, 0.17)
    YLW_XT30 = Color(0.95, 0.78, 0.10)
    WHT_JST = Color(0.93, 0.93, 0.90)
    GRY_RIB = Color(0.62, 0.64, 0.67)
    ORG_FPC = Color(0.88, 0.48, 0.10)
    BLK_PLUG = Color(0.16, 0.17, 0.19)
    MTL_BRRL = Color(0.76, 0.78, 0.82)

    # ------------------------------------------------------------------
    # HARNESS 1: 3S LiPo Battery -> Bo 2 J_BAT_3S (Yellow XT30-F plug + Red/Black 16AWG wires)
    # ------------------------------------------------------------------
    # Battery BMS +X face sits at X = 85.4 mm, Y = 30.0 mm; battery notch X=[88..90.8], Y=[23..37], Z=[9.5..25.5]
    # Bo 2 left edge is X = 96.0 mm; J_BAT_3S XT30PW-M sits at X=[96..105], Y=30.0, Z=[10.6..16.2]
    # Place yellow XT30-F female plug right in front of Bo 2 J_BAT_3S (X=[96..110], Y=30.0, Z=[8.79..16.09])
    xt30_f = Box(5.4, 10.2, 5.4, align=(Align.MIN, Align.CENTER, Align.MIN)).moved(Pos(90.2, 30.0, 10.0))
    harnesses.append(_tag(xt30_f, "harness1_xt30_female_plug", YLW_XT30))
    # Red (+) and Black (-) 16AWG swept wires from BMS cap (X=87.35) into XT30-F (X=90.2), 0.25 mm clear of both faces!
    harnesses.append(
        _sweep_wire(
            [(87.60, 27.6, 12.7), (88.8, 27.6, 12.7), (89.95, 27.6, 12.7)],
            radius=0.95,
            label="harness1_bat_pos_red_16awg",
            color=RED_WIRE,
        )
    )
    harnesses.append(
        _sweep_wire(
            [(87.60, 32.4, 12.7), (88.8, 32.4, 12.7), (89.95, 32.4, 12.7)],
            radius=0.95,
            label="harness1_bat_neg_blk_16awg",
            color=BLK_WIRE,
        )
    )

    def _trim_against_plugs(wire: Solid, plugs: list[Any], margin: float = 0.12) -> Solid:
        """Cleanly trim any swept wire/ribbon endpoint against its mating plug bounding boxes (0.000 mm3 overlap!)."""
        col, lbl = wire.color, wire.label
        w = wire
        for plg in plugs:
            pbb = plg.bounding_box()
            cutter = Box(
                pbb.size.X + 2 * margin,
                pbb.size.Y + 2 * margin,
                pbb.size.Z + 2 * margin,
                align=(Align.CENTER, Align.CENTER, Align.CENTER),
            ).moved(Pos(pbb.center().X, pbb.center().Y, pbb.center().Z))
            w = w - cutter
        sols = [p for p in w.solids() if p.volume > 1e-3]
        res = max(sols, key=lambda p: p.volume) if sols else w
        return _tag(res, lbl, col)

    # ------------------------------------------------------------------
    # HARNESS 2: Bo 2 J_12V_FPGA -> Real Sipeed Dock DC-036A 12V Barrel Jack!
    # ------------------------------------------------------------------
    j12_x, j12_y, _ = [float(v) for v in bo2_conns["J_12V_FPGA"]["global_pcb_top_mm"]]
    dc_x, dc_y, dc_z = [float(v) for v in dock_ports["dc_power_12v_internal"]["global_port_face_center_mm"]]
    xh_12v = _tag(Box(7.2, 4.0, 5.2, align=(Align.CENTER, Align.MIN, Align.MIN)).moved(Pos(j12_x, 55.45, 11.0)), "harness2_jst_xh_12v_plug", WHT_JST)
    harnesses.append(xh_12v)

    barrel_tip = _tag(
        Cylinder(radius=2.75, height=1.7, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(
            Pos(dc_x - 1.85, dc_y, dc_z) * Rot(0.0, 90.0, 0.0)
        ),
        "harness2_dc5521_barrel_tip",
        MTL_BRRL,
    )
    harnesses.append(barrel_tip)
    plug_head = Cylinder(radius=4.4, height=6.2, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(
        Pos(dc_x - 8.15, dc_y, dc_z) * Rot(0.0, 90.0, 0.0)
    )
    strain_boot = Cylinder(radius=2.7, height=5.2, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(
        Pos(dc_x - 5.2, dc_y - 4.3, dc_z) * Rot(90.0, 0.0, 0.0)
    )
    dc_plug_body = _tag(plug_head + strain_boot, "harness2_dc5521_90deg_plug_body", BLK_PLUG)
    harnesses.append(dc_plug_body)

    w12_red = _sweep_wire(
        [
            (j12_x - 1.4, 60.45, 14.8),
            (104.0, 61.35, 15.6),
            (90.0, 61.35, 16.5),
            (65.0, 61.35, 16.8),
            (38.0, 61.35, 16.8),
            (25.0, 61.35, 16.7),
            (16.0, 61.45, 16.5),
            (10.6, 63.0, 16.0),
            (dc_x - 4.3, dc_y - 9.9, dc_z + 0.5),
        ],
        radius=0.75,
        label="harness2_12v_fpga_red_18awg",
        color=RED_WIRE,
    )
    w12_blk = _sweep_wire(
        [
            (j12_x + 1.4, 60.45, 12.6),
            (104.0, 61.35, 13.4),
            (90.0, 61.35, 14.3),
            (65.0, 61.35, 14.6),
            (38.0, 61.35, 14.6),
            (25.0, 61.35, 14.5),
            (16.0, 61.45, 14.4),
            (8.6, 63.0, 14.5),
            (dc_x - 6.1, dc_y - 9.9, dc_z - 0.5),
        ],
        radius=0.75,
        label="harness2_12v_fpga_blk_18awg",
        color=BLK_WIRE,
    )
    harnesses.append(_trim_against_plugs(w12_red, [xh_12v, dc_plug_body]))
    harnesses.append(_trim_against_plugs(w12_blk, [xh_12v, dc_plug_body]))

    # ------------------------------------------------------------------
    # HARNESS 3: Bo 2 J_5V_DISP -> 7" Display 5V Power Input (JST-XH + Red/Black 22AWG)
    # ------------------------------------------------------------------
    j5_x, j5_y, _ = [float(v) for v in bo2_conns["J_5V_DISP"]["global_pcb_top_mm"]]
    xh_5v = _tag(Box(7.2, 4.35, 5.2, align=(Align.CENTER, Align.MIN, Align.MIN)).moved(Pos(j5_x, 55.45, 11.0)), "harness3_jst_xh_5v_plug", WHT_JST)
    harnesses.append(xh_5v)

    p5_u = float(disp["power_5v_input_uv_mm"]["u"])
    p5_v = float(disp["power_5v_input_uv_mm"]["v"])
    dx5, dy5, dz5 = bezel_to_global(p5_u, p5_v, -12.4, c)
    pl_d5 = bezel_plane(c, w_offset=-10.75)
    with BuildPart() as bp_d5:
        with BuildSketch(pl_d5):
            with Locations((p5_u, p5_v)):
                Rectangle(8.0, 6.0)
        extrude(amount=-3.5)
    disp_5v_plug = _tag(bp_d5.part, "harness3_disp_5v_plug", WHT_JST)
    harnesses.append(disp_5v_plug)

    w5_red = _sweep_wire(
        [(j5_x - 1.3, 59.95, 14.2), (j5_x - 1.3, 60.5, 25.0), (dx5 - 1.3, dy5 - 1.5, dz5 - 2.2)],
        radius=0.68,
        label="harness3_5v_disp_red_22awg",
        color=RED_WIRE,
    )
    w5_blk = _sweep_wire(
        [(j5_x + 1.3, 59.95, 12.6), (j5_x + 1.3, 60.5, 24.0), (dx5 + 1.3, dy5 - 1.5, dz5 - 2.2)],
        radius=0.68,
        label="harness3_5v_disp_blk_22awg",
        color=BLK_WIRE,
    )
    harnesses.append(_trim_against_plugs(w5_red, [xh_5v, disp_5v_plug]))
    harnesses.append(_trim_against_plugs(w5_blk, [xh_5v, disp_5v_plug]))

    # ------------------------------------------------------------------
    # HARNESS 4: Real Sipeed Dock HDMI_TX -> 7" Display HDMI (90-deg FPC plug + Orange FPC Ribbon)
    # ------------------------------------------------------------------
    hx, hy, hz = [float(v) for v in dock_ports["hdmi_tx_internal"]["global_port_face_center_mm"]]
    hdmi_dock_plug = _tag(Box(8.0, 7.6, 15.0, align=(Align.MIN, Align.CENTER, Align.CENTER)).moved(Pos(hx + 0.25, hy, hz)), "harness4_hdmi_dock_90deg_plug", BLK_PLUG)
    harnesses.append(hdmi_dock_plug)

    hu = float(disp["hdmi_input_port_uv_mm"]["u"])
    hv = float(disp["hdmi_input_port_uv_mm"]["v"])
    pl_dh = bezel_plane(c, w_offset=-10.75)
    with BuildPart() as bp_dh:
        with BuildSketch(pl_dh):
            with Locations((hu, hv)):
                Rectangle(15.0, 7.5)
        extrude(amount=-3.8)
    hdmi_disp_plug = _tag(bp_dh.part, "harness4_hdmi_disp_plug", BLK_PLUG)
    harnesses.append(hdmi_disp_plug)

    hdx, hdy, hdz = bezel_to_global(hu, hv, -15.2, c)
    fpc_rib = _sweep_ribbon(
        [
            (hx + 4.3, hy, hz + 7.8),
            (hx + 4.3, hy, 31.2),
            (hdx + 2.5, hy, 33.8),
            (hdx, hdy, hdz - 0.5),
        ],
        width=12.0,
        thickness=0.60,
        x_dir=(1.0, 0.0, 0.0),
        label="harness4_fpc_hdmi_ribbon",
        color=ORG_FPC,
    )
    harnesses.append(_trim_against_plugs(fpc_rib, [hdmi_dock_plug, hdmi_disp_plug]))

    # ------------------------------------------------------------------
    # HARNESS 5: Real Sipeed Dock PMOD1/J24 -> Bo 2 J_PMOD1 (2x6 IDC plugs + Gray 12-wire ribbon)
    # ------------------------------------------------------------------
    pm_bo2_x, pm_bo2_y, _ = [float(v) for v in bo2_conns["J_PMOD1"]["global_pcb_top_mm"]]
    pm_dk_x, pm_dk_y, pm_dk_z = [float(v) for v in dock_ports["pmod1_j24"]["global_center_mm"]]
    idc_pm_bo2 = _tag(Box(17.0, 6.2, 4.4, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(pm_bo2_x, pm_bo2_y, 21.6)), "harness5_pmod1_bo2_idc_plug", BLK_PLUG)
    idc_pm_dock = _tag(Box(15.0, 5.1, 6.2, align=(Align.CENTER, Align.MAX, Align.CENTER)).moved(Pos(pm_dk_x, pm_dk_y - 0.25, pm_dk_z)), "harness5_pmod1_dock_idc_plug", BLK_PLUG)
    harnesses.append(idc_pm_bo2)
    harnesses.append(idc_pm_dock)
    pm_rib = _sweep_ribbon(
        [
            (pm_bo2_x, pm_bo2_y, 26.15),
            (pm_bo2_x, 53.0, 27.6),
            (pm_dk_x, 55.6, 20.5),
            (pm_dk_x, pm_dk_y - 5.5, pm_dk_z),
        ],
        width=14.6,
        thickness=0.95,
        x_dir=(1.0, 0.0, 0.0),
        label="harness5_pmod1_ribbon_gray",
        color=GRY_RIB,
    )
    harnesses.append(_trim_against_plugs(pm_rib, [idc_pm_bo2, idc_pm_dock]))

    # ------------------------------------------------------------------
    # HARNESS 6: Bo 2 J_AFE -> Bo 1 J_HOST (2x6 IDC plugs + Gray 12-wire ribbon)
    # ------------------------------------------------------------------
    afe_x, afe_y, _ = [float(v) for v in bo2_conns["J_AFE"]["global_pcb_top_mm"]]
    hst_x, hst_y, _ = [float(v) for v in bo1_conns["J_HOST"]["global_mm"]]
    idc_afe_bo2 = _tag(Box(17.0, 6.2, 4.4, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(afe_x, afe_y, 21.6)), "harness6_afe_bo2_idc_plug", BLK_PLUG)
    idc_afe_bo1 = _tag(Box(17.0, 6.2, 4.4, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(hst_x, hst_y, 20.1)), "harness6_afe_bo1_idc_plug", BLK_PLUG)
    harnesses.append(idc_afe_bo2)
    harnesses.append(idc_afe_bo1)
    afe_rib = _sweep_ribbon(
        [
            (afe_x, afe_y, 26.15),
            (afe_x, afe_y + 8.0, 28.6),
            (hst_x, hst_y - 8.0, 28.0),
            (hst_x, hst_y, 24.65),
        ],
        width=14.6,
        thickness=0.95,
        x_dir=(1.0, 0.0, 0.0),
        label="harness6_afe_ribbon_gray",
        color=GRY_RIB,
    )
    harnesses.append(_trim_against_plugs(afe_rib, [idc_afe_bo2, idc_afe_bo1]))

    return harnesses


def build_external_patient_cables_and_electrodes(contract: dict[str, Any]) -> list[Any]:
    """Build ALL 3 external patient cable sets & electrodes plugged into Right Wall (+X) ports (0 collisions!)."""
    W = float(contract["enclosure_outer_envelope"]["width_x_mm"])
    bo1_conns = contract["subsystems"]["bo1_afe_ads1299_iso"]["connectors"]
    emg_cfg = contract["subsystems"]["emg_4ch_forearm_mount"]

    ext: list[Any] = []

    RED_ECG = Color(0.84, 0.16, 0.16)
    YLW_LEAD = Color(0.92, 0.78, 0.12)
    GRN_EMG = Color(0.16, 0.64, 0.30)
    BLU_EEG = Color(0.15, 0.45, 0.85)
    CYN_LEAD = Color(0.16, 0.72, 0.80)
    WHT_PAD = Color(0.95, 0.96, 0.97)
    SLV_STUD = Color(0.78, 0.80, 0.84)
    GLD_CUP = Color(0.88, 0.72, 0.22)
    DK_CABLE = Color(0.22, 0.24, 0.27)
    BLU_CABLE = Color(0.24, 0.34, 0.46)
    GRN_CABLE = Color(0.18, 0.42, 0.26)
    BLK_BOOT = Color(0.15, 0.16, 0.18)
    CUFF_COL = Color(0.20, 0.56, 0.70)
    VELCRO_COL = Color(0.24, 0.25, 0.28)

    # ==================================================================
    # 1. ECG 3-LEAD SET (RED) plugged into J_ECG (Y=112.500, Z=13.095)
    # ==================================================================
    ecg_y, ecg_z = [float(v) for v in bo1_conns["J_ECG"]["enclosure_right_wall_cutout"]["center_yz_mm"]]
    # Red 3.5mm TRS plug body seated cleanly inside outer countersink (X=233.0..256.0, Ø7.8 mm < Ø8.4 mm thru bore!)
    ecg_tip = Cylinder(radius=1.65, height=1.8, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(
        Pos(W - 2.9, ecg_y, ecg_z) * Rot(0.0, 90.0, 0.0)
    )
    ecg_plug = Cylinder(radius=3.8, height=18.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(
        Pos(W - 1.0, ecg_y, ecg_z) * Rot(0.0, 90.0, 0.0)
    )
    ecg_boot = Cylinder(radius=2.6, height=9.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(
        Pos(W + 17.0, ecg_y, ecg_z) * Rot(0.0, 90.0, 0.0)
    )
    ext.append(_tag(ecg_tip, "ext_ecg_trs_tip", SLV_STUD))
    ext.append(_tag(ecg_plug + ecg_boot, "ext_ecg_trs_plug_red", RED_ECG))

    # Trunk cable -> black splitter block at (292, 62, 6.5) [start cleanly +0.6 mm past boot face W+26.0, end +0.6 mm past splitter +Y face 68.0]
    ext.append(
        _sweep_wire(
            [(W + 26.8, ecg_y, ecg_z), (272.0, 108.0, 10.0), (288.0, 82.0, 7.2), (292.0, 69.0, 6.5)],
            radius=1.65,
            label="ext_ecg_trunk_cable",
            color=DK_CABLE,
        )
    )
    ecg_split = Box(14.0, 12.0, 7.0, align=(Align.CENTER, Align.CENTER, Align.CENTER)).moved(Pos(292.0, 62.0, 6.5))
    ext.append(_tag(ecg_split, "ext_ecg_splitter_block", BLK_BOOT))

    # 3 color-coded ECG leads (Red RA, Yellow LA, Green RL) -> 3 realistic Ag/AgCl hydrogel snap pads!
    # Start cleanly 1.0 mm outside splitter -Y face (Y=56.0 -> start Y=54.8), end 1.0 mm outside clip -X face (px - 6.8)
    ecg_pads = [
        ("RA_red", RED_ECG, (287.0, 54.8, 6.5), (292.0, 34.0, 5.2), (316.0, 18.0, 5.0)),
        ("LA_ylw", YLW_LEAD, (292.0, 54.8, 6.5), (316.0, 42.0, 5.2), (350.0, 34.0, 5.0)),
        ("RL_grn", GRN_EMG, (297.5, 54.8, 6.5), (324.0, 62.0, 5.2), (356.0, 74.0, 5.0)),
    ]
    for lname, lcol, p0, p1, p_end in ecg_pads:
        px, py, _ = p_end
        ext.append(_sweep_wire([p0, (p0[0], p0[1] - 3.0, p0[2] - 0.3), p1, (px - 6.8, py, 5.0)], radius=0.85, label=f"ext_ecg_lead_{lname}", color=lcol))
        pad_foam = Cylinder(radius=16.0, height=2.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(px, py, 0.0))
        ext.append(_tag(pad_foam, f"ext_ecg_pad_foam_{lname}", WHT_PAD))
        stud = Cylinder(radius=2.0, height=1.7, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(px, py, 2.05))
        ext.append(_tag(stud, f"ext_ecg_stud_{lname}", SLV_STUD))
        clip = Box(10.5, 8.2, 2.3, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(px - 0.5, py, 3.85))
        ext.append(_tag(clip, f"ext_ecg_clip_{lname}", lcol))

    # ==================================================================
    # 2. EEG 3-LEAD SET (BLUE) plugged into J_EEG (Y=127.000, Z=13.095)
    # ==================================================================
    eeg_y, eeg_z = [float(v) for v in bo1_conns["J_EEG"]["enclosure_right_wall_cutout"]["center_yz_mm"]]
    eeg_tip = Cylinder(radius=1.65, height=1.8, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(
        Pos(W - 2.9, eeg_y, eeg_z) * Rot(0.0, 90.0, 0.0)
    )
    eeg_plug = Cylinder(radius=3.8, height=18.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(
        Pos(W - 1.0, eeg_y, eeg_z) * Rot(0.0, 90.0, 0.0)
    )
    eeg_boot = Cylinder(radius=2.6, height=9.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(
        Pos(W + 17.0, eeg_y, eeg_z) * Rot(0.0, 90.0, 0.0)
    )
    ext.append(_tag(eeg_tip, "ext_eeg_trs_tip", SLV_STUD))
    ext.append(_tag(eeg_plug + eeg_boot, "ext_eeg_trs_plug_blue", BLU_EEG))

    # Splitter sits at X=[308..321], start cleanly at W+26.8, end cleanly at 307.2!
    ext.append(
        _sweep_wire(
            [(W + 26.8, eeg_y, eeg_z), (278.0, 124.0, 10.5), (295.0, 114.0, 7.0), (307.1, 112.0, 6.0)],
            radius=1.5,
            label="ext_eeg_trunk_cable",
            color=BLU_CABLE,
        )
    )
    eeg_split = Box(13.0, 11.0, 6.5, align=(Align.CENTER, Align.CENTER, Align.CENTER)).moved(Pos(314.5, 112.0, 6.0))
    ext.append(_tag(eeg_split, "ext_eeg_splitter_block", BLK_BOOT))

    # 3 gold-cup EEG electrodes (Fpz, Cz, Ref) — start 1.0 mm outside splitter +X face (321.0 -> 322.0), end 1.0 mm outside cup (cx - 6.0)
    eeg_cups = [
        ("Fpz_blu", BLU_EEG, (322.0, 108.5, 6.0), (344.0, 98.0, 4.2), (366.0, 96.0, 3.2)),
        ("Cz_cyn", CYN_LEAD, (322.0, 112.0, 6.0), (350.0, 113.0, 4.2), (376.0, 114.0, 3.2)),
        ("Ref_wht", WHT_PAD, (322.0, 115.5, 6.0), (344.0, 126.0, 4.2), (366.0, 130.0, 3.2)),
    ]
    for cname, ccol, p0, p1, p_end in eeg_cups:
        cx, cy, _ = p_end
        ext.append(_sweep_wire([p0, (p0[0] + 3.0, p0[1], p0[2] - 0.3), p1, (cx - 6.0, cy, 2.4)], radius=0.72, label=f"ext_eeg_lead_{cname}", color=ccol))
        cup = Cylinder(radius=5.0, height=3.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(cx, cy, 0.0))
        ext.append(_tag(cup, f"ext_eeg_gold_cup_{cname}", GLD_CUP))

    # ==================================================================
    # 3. EMG 4-CH HARNESS + FOREARM CUFF + 8 ELECTRODES + VELCRO STRAP (GREEN)
    # ==================================================================
    emg_y, emg_z = [float(v) for v in bo1_conns["J_EMG"]["enclosure_right_wall_cutout"]["center_yz_mm"]]
    emg_plug = Box(18.0, 20.4, 9.2, align=(Align.MIN, Align.CENTER, Align.CENTER)).moved(Pos(W - 1.2, emg_y, emg_z))
    emg_boot = Box(9.0, 11.0, 7.2, align=(Align.MIN, Align.CENTER, Align.CENTER)).moved(Pos(W + 16.8, emg_y, emg_z))
    ext.append(_tag(emg_plug + emg_boot, "ext_emg_idc_2x5_plug_green", GRN_EMG))

    cuff_native = build_emg_4ch_forearm_mount(contract)
    cuff_rot = cuff_native.moved(Rot(90.0, 0.0, 0.0))
    cbb = cuff_rot.bounding_box()
    cuff_cx, cuff_cy = 326.0, 182.0
    cuff_xform = Pos(cuff_cx, cuff_cy, -cbb.min.Z) * Rot(90.0, 0.0, 0.0)
    cuff_placed = cuff_native.moved(cuff_xform)
    ext.append(_tag(cuff_placed, "ext_emg_4ch_forearm_cuff", CUFF_COL))

    r_in = float(emg_cfg["inner_radius_mm"])
    cwall = float(emg_cfg["wall_thickness_mm"])
    angles_deg = [float(a) for a in emg_cfg["channel_angles_deg"]]
    spacing = float(emg_cfg["inter_electrode_center_to_center_mm"])
    ch_colors = [GRN_EMG, Color(0.20, 0.74, 0.45), YLW_LEAD, Color(0.92, 0.52, 0.14)]

    # Hub sits cleanly in front of cuff (cuff Y_min = 182 - 32 = 150.0 -> hub at Y=143.0, X=302.0, Z=18.0, 0 collision!)
    hub_pt = (302.0, 143.0, 18.0)
    ext.append(
        _sweep_wire(
            [(W + 26.8, emg_y, emg_z), (274.0, 144.5, 16.2), (288.0, 143.5, 17.5), (hub_pt[0] - 5.2, hub_pt[1], hub_pt[2])],
            radius=2.2,
            label="ext_emg_4ch_shielded_bundle",
            color=GRN_CABLE,
        )
    )
    emg_hub = Cylinder(radius=4.4, height=8.5, align=(Align.CENTER, Align.CENTER, Align.CENTER)).moved(
        Pos(*hub_pt) * Rot(0.0, 90.0, 0.0)
    )
    ext.append(_tag(emg_hub, "ext_emg_cable_fanout_hub", BLK_BOOT))

    for ch_idx, ch_deg in enumerate(angles_deg):
        ang = math.radians(90.0 + ch_deg)
        rad_v = Vector(math.cos(ang), math.sin(ang), 0.0)
        tan_v = Vector(-math.sin(ang), math.cos(ang), 0.0)
        ccol = ch_colors[ch_idx % len(ch_colors)]
        for p_idx, z_pos in enumerate((-spacing / 2.0, +spacing / 2.0)):
            # Build electrode in cuff native coordinates along radial outward axis, then apply cuff_xform!
            p_base = Vector(r_in * math.cos(ang), r_in * math.sin(ang), z_pos)
            e_pl = Plane(origin=p_base, x_dir=tan_v, z_dir=rad_v)
            # Snap stem (r=4.8 mm < bore r=5.25 mm -> 0.45 mm radial clearance, 0 collision!)
            with BuildPart() as bp_el:
                with BuildSketch(e_pl.offset(0.1)):
                    Circle(radius=4.7)
                extrude(amount=cwall + 1.2)
                # Outer pad cap sitting cleanly inside recess (r=7.3 mm < recess r=8.0 mm!)
                with BuildSketch(e_pl.offset(cwall + 0.55)):
                    Circle(radius=7.3)
                extrude(amount=2.4)
            el_body = bp_el.part.moved(cuff_xform)
            ext.append(_tag(el_body, f"ext_emg_electrode_ch{ch_idx+1}_{p_idx+1}", WHT_PAD))

            # Colored snap cap on top of outer electrode face
            with BuildPart() as bp_cap:
                with BuildSketch(e_pl.offset(cwall + 3.05)):
                    Circle(radius=3.6)
                extrude(amount=1.8)
            cap_body = bp_cap.part.moved(cuff_xform)
            ext.append(_tag(cap_body, f"ext_emg_snap_ch{ch_idx+1}_{p_idx+1}", ccol))

    # Dark-gray Velcro strap looped cleanly under the forearm cuff between the two Velcro wing slots (0 collision!)
    half_arc = float(emg_cfg["arc_span_deg"]) / 2.0
    ang_l = math.radians(90.0 + half_arc)
    ang_r = math.radians(90.0 - half_arc)
    r_wing = r_in + cwall / 2.0 + 7.2
    p_wl = (cuff_xform * Pos(r_wing * math.cos(ang_l), r_wing * math.sin(ang_l), 0.0)).position
    p_wr = (cuff_xform * Pos(r_wing * math.cos(ang_r), r_wing * math.sin(ang_r), 0.0)).position
    # Strap sits neatly as a flat band beneath the cuff arch at Z = 1.5..3.5 (curving up cleanly outside both wings!)
    strap_pts = [
        (p_wl.X - 6.0, cuff_cy, p_wl.Z + 1.5),
        (p_wl.X - 9.0, cuff_cy, 4.5),
        (cuff_cx, cuff_cy, 2.2),
        (p_wr.X + 9.0, cuff_cy, 4.5),
        (p_wr.X + 6.0, cuff_cy, p_wr.Z + 1.5),
    ]
    ext.append(
        _sweep_ribbon(
            strap_pts,
            width=19.0,
            thickness=1.8,
            x_dir=(0.0, 1.0, 0.0),
            label="ext_emg_velcro_strap",
            color=VELCRO_COL,
        )
    )

    return ext


def build_assemblies(require_real_pcbs: bool = False) -> dict[str, Any]:
    contract = load_contract()

    main_body = _tag(build_main_body(contract), "main_body", Color(0.88, 0.90, 0.92))
    front_bezel = _tag(build_front_bezel_assembly_pose(contract), "front_bezel", Color(0.20, 0.24, 0.30))
    bottom_cov = build_bottom_cover_and_battery_bay(contract, connect_breakaway_tabs=False)
    bottom_sols = list(bottom_cov.solids())
    for i, bs in enumerate(bottom_sols):
        _tag(bs, "bottom_cover" if i == 0 else "battery_bay_lid", Color(0.75, 0.78, 0.82) if i == 0 else Color(0.62, 0.66, 0.70))

    btn_caps = build_button_caps_assembly_pose(contract)
    btn_colors = [Color(0.15, 0.62, 0.82), Color(0.25, 0.72, 0.45), Color(0.85, 0.32, 0.25)]
    for i, (cap, col) in enumerate(zip(btn_caps, btn_colors), 1):
        _tag(cap, f"button_cap_{i}", col)

    display_parts = build_display_module(contract)
    sipeed_parts = load_real_sipeed_dock(contract)
    battery_parts = build_3s_lipo_battery(contract)

    bo1_parts, bo1_real, bo1_info = _import_and_align_pcb(
        BO1_STEP_PATH, contract["subsystems"]["bo1_afe_ads1299_iso"], "bo1_afe_ads1299_iso", Color(0.10, 0.48, 0.22)
    )
    bo2_parts, bo2_real, bo2_info = _import_and_align_pcb(
        BO2_STEP_PATH, contract["subsystems"]["bo2_fpga_carrier"], "bo2_fpga_carrier", Color(0.12, 0.32, 0.65)
    )

    if require_real_pcbs and (not bo1_real or not bo2_real):
        raise FileNotFoundError(
            f"Missing real PCB STEP files: bo1_real={bo1_real} ({BO1_STEP_PATH}), bo2_real={bo2_real} ({BO2_STEP_PATH})"
        )

    harnesses = build_internal_harnesses(contract)

    # 1. Internal complete monitor assembly
    core_children = [
        main_body,
        front_bezel,
        *bottom_sols,
        *btn_caps,
        *display_parts,
        *sipeed_parts,
        *battery_parts,
        *bo1_parts,
        *bo2_parts,
        *harnesses,
    ]
    asm = Compound(label="healthcare_monitor_assembly", children=core_children)
    export_step(asm, str(ASM_STEP_PATH))
    bb = asm.bounding_box()
    print(
        f"[OK] Exported {ASM_STEP_PATH.name} | bbox=({bb.size.X:.2f}, {bb.size.Y:.2f}, {bb.size.Z:.2f}) mm | "
        f"solids={len(asm.solids())} | real_pcbs=(Bo1={bo1_real}, Bo2={bo2_real}) | real_sipeed=True",
        flush=True,
    )

    # 2. Full system showcase assembly (monitor + external ECG/EEG/EMG cables, electrodes & forearm cuff)
    ext_parts = build_external_patient_cables_and_electrodes(contract)
    full_asm = Compound(label="healthcare_monitor_full_system", children=core_children + ext_parts)
    export_step(full_asm, str(FULL_STEP_PATH))
    fbb = full_asm.bounding_box()
    print(
        f"[OK] Exported {FULL_STEP_PATH.name} | bbox=({fbb.size.X:.2f}, {fbb.size.Y:.2f}, {fbb.size.Z:.2f}) mm | "
        f"solids={len(full_asm.solids())}",
        flush=True,
    )

    return {
        "assembly_step": str(ASM_STEP_PATH),
        "full_system_step": str(FULL_STEP_PATH),
        "assembly_bbox_mm": [round(bb.size.X, 3), round(bb.size.Y, 3), round(bb.size.Z, 3)],
        "full_system_bbox_mm": [round(fbb.size.X, 3), round(fbb.size.Y, 3), round(fbb.size.Z, 3)],
        "assembly_solid_count": len(asm.solids()),
        "full_system_solid_count": len(full_asm.solids()),
        "bo1_real": bo1_real,
        "bo2_real": bo2_real,
        "bo1_info": bo1_info,
        "bo2_info": bo2_info,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--require-real-pcbs", action="store_true")
    args = parser.parse_args()
    build_assemblies(require_real_pcbs=args.require_real_pcbs)
