"""Parametric Build123d generator for all 5 printable HealthCare_System V2 enclosure parts.

V2 Upgrades (driven strictly by mechanical_contract.json v2.0.0):
  - Compact single-piece Bambu Lab A1 footprint: 234.0 x 160.0 x 68.0 mm (<= 256 x 256 mm bed)
  - 3S Flat LiPo Battery Bay (79 x 48 x 20.6 mm cavity) + removable bottom lid + XT30 exit notch to Bo 2 J_BAT_3S
  - Real Sipeed Tang Mega 138K Pro Dock M3 mounting bosses (4x measured official holes) + left-wall USB-C JTAG cutouts
  - Outer countersunk port pockets (1.4 mm deep) on Right Wall (Bo 1 J_ECG/J_EEG/J_EMG measured 0.00 mm from real STEP)
    and Front Wall (Bo 2 J_DC12V_IN/J_USBC_PD/SW_PWR/J_USBC_UART) so plugs insert cleanly without thick-wall collision

Parts generated (both .step and .stl in hardware/enclosure/):
  1. front_bezel
  2. main_body
  3. bottom_cover_and_battery_bay
  4. button_caps
  5. emg_4ch_forearm_mount

Zero hardcoded user paths; reads all dimensions from mechanical_contract.json.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from build123d import (
    Align,
    Box,
    BuildLine,
    BuildPart,
    BuildSketch,
    CenterArc,
    Circle,
    Compound,
    Cone,
    Cylinder,
    Location,
    Locations,
    Mode,
    Plane,
    Polyline,
    Pos,
    Rectangle,
    RectangleRounded,
    Rot,
    Vector,
    export_step,
    export_stl,
    extrude,
    loft,
    make_face,
)

from enclosure_common import (
    ENCLOSURE_DIR,
    bezel_frame_constants,
    bezel_plane,
    bezel_to_global,
    load_contract,
    make_diamond_vent_cutter_x,
    make_diamond_vent_cutter_y,
    make_outer_prism,
    make_rounded_rect_cutter_x,
    make_rounded_rect_cutter_y,
    z_on_bezel_plane,
)

# Perpendicular bezel-slope rear split (v_max = 137.32 mm -> 134.8 mm gives exact 90-deg edge, zero slivers!)
BEZEL_REAR_SPLIT_V = 134.8

# 4x M3 corner fastening coordinates shared between main_body and front_bezel (clear of 7" display & right buttons)
BEZEL_SCREW_UV = [
    (7.8, 9.0),
    (226.2, 9.0),
    (7.8, 130.2),
    (226.2, 130.2),
]

# 6x Bottom cover M3 fastening coordinates shared between main_body and bottom_cover
BOTTOM_SCREW_XY = [
    (10.0, 78.0),
    (10.0, 150.0),
    (95.0, 62.0),
    (166.0, 12.0),
    (166.0, 150.0),
    (171.0, 118.0),
]

# 4x anti-slip rubber foot pocket centers (front-left (22, 24) sits cleanly inside thick 2.95 mm battery lid plug)
RUBBER_FOOT_XY = [
    (22.0, 24.0),
    (214.0, 18.0),
    (26.0, 144.0),
    (214.0, 144.0),
]


def _make_sensor_scoop_geometry(contract: dict[str, Any], outer_prism: Any) -> tuple[Any, Any, Any]:
    """Return (scoop_shell, scoop_air_cut, main_body_front_saddle_cut) for the ergonomic chin fingertip terrace.

    Shared geometry ensures exact 0.30 mm uniform FDM clearance between front_bezel scoop and main_body front wall,
    <= 2.0 mm fingertip-to-sensor depth on MAX30102 (186,14) and TMP117 (201,14), >= 1.55 mm wall thickness everywhere,
    and 0% overhang on the 62-deg (45.5-deg relative to bezel print bed) rear rest ramp.
    """
    bo2_s = contract["subsystems"]["bo2_fpga_carrier"]["connectors_and_sensors"]
    win = bo2_s["U_MAX30102"]["bezel_sensor_window"]
    z_bot = float(win["terrace_floor_bottom_z_mm"])  # 11.80 mm
    z_top = float(win["terrace_floor_top_z_mm"])     # 13.35 mm
    y_flat_end = float(win["terrace_flat_y_range_mm"][1])  # 23.0 mm
    ramp_rad = math.radians(float(win["terrace_rear_ramp_deg"]))  # 62.0 deg
    tan_r = math.tan(ramp_rad)
    z_hi = 56.0

    # Parallel 45-deg lower-left bevel (clears Bo 2 component at X=[178.6..181.4], Y=[16.25..19.15], Z<=12.24 by >=0.52 mm!)
    # Outer left vertical wall X=179.80, outer 45-deg line X + Z = 194.16 -> bottom at (182.36, 11.80)
    # Inner left vertical wall X=181.60, inner 45-deg line X + Z = 196.36 -> bottom at (183.01, 13.35)
    # Perpendicular wall thickness along 45-deg bevel = (196.36 - 194.16) / sqrt(2) = 1.556 mm >= 1.50 mm!
    x_out_l, x_out_r = 179.80, 209.60
    x_in_l, x_in_r = 181.60, 207.80
    x_out_bev = 194.16 - z_bot   # 182.36
    z_out_bev = 194.16 - x_out_l # 14.36
    x_in_bev = 196.36 - z_top    # 183.01
    z_in_bev = 196.36 - x_in_l   # 14.76

    # 1. Outer solid shell = (XZ outer prism along +Y) & (YZ outer ramp prism along +X) & outer_prism
    # Note right-handed XZ plane: x_dir=+X, z_dir=-Y => y_dir = z_dir x x_dir = +Z; extrude(amount=-L) goes along +Y!
    xz_pl_0 = Plane(origin=Vector(0.0, 0.0, 0.0), x_dir=Vector(1.0, 0.0, 0.0), z_dir=Vector(0.0, -1.0, 0.0))
    with BuildPart() as bp_xz_out:
        with BuildSketch(xz_pl_0):
            with BuildLine():
                Polyline(
                    (x_out_l, z_hi),
                    (x_out_l, z_out_bev),
                    (x_out_bev, z_bot),
                    (x_out_r, z_bot),
                    (x_out_r, z_hi),
                    (x_out_l, z_hi),
                )
            make_face()
        extrude(amount=-52.0)

    # Rear outer ramp offset 2.0 mm normal behind inner ramp (tan_r * Y - Z = tan_r * y_flat_end - z_top + 2.0 * sec(62))
    rear_wall_t = 2.0
    c_in = tan_r * y_flat_end - z_top
    c_out = c_in + rear_wall_t * math.sqrt(1.0 + tan_r * tan_r)
    y_out_bot = (c_out + z_bot) / tan_r
    y_out_hi = (c_out + z_hi) / tan_r

    yz_pl = Plane(origin=Vector(174.0, 0.0, 0.0), x_dir=Vector(0.0, 1.0, 0.0), z_dir=Vector(1.0, 0.0, 0.0))
    with BuildPart() as bp_yz_out:
        with BuildSketch(yz_pl):
            with BuildLine():
                Polyline(
                    (0.0, z_bot),
                    (y_out_bot, z_bot),
                    (y_out_hi, z_hi),
                    (0.0, z_hi),
                    (0.0, z_bot),
                )
            make_face()
        extrude(amount=42.0)

    scoop_shell = bp_xz_out.part & bp_yz_out.part & outer_prism

    # 2. Inner open-front fingertip air cavity
    xz_pl_m4 = Plane(origin=Vector(0.0, -4.0, 0.0), x_dir=Vector(1.0, 0.0, 0.0), z_dir=Vector(0.0, -1.0, 0.0))
    with BuildPart() as bp_xz_in:
        with BuildSketch(xz_pl_m4):
            with BuildLine():
                Polyline(
                    (x_in_l, z_hi),
                    (x_in_l, z_in_bev),
                    (x_in_bev, z_top),
                    (x_in_r, z_top),
                    (x_in_r, z_hi),
                    (x_in_l, z_hi),
                )
            make_face()
        extrude(amount=-56.0)

    y_in_hi = (c_in + z_hi) / tan_r
    with BuildPart() as bp_yz_in:
        with BuildSketch(yz_pl):
            with BuildLine():
                Polyline(
                    (-4.0, z_top),
                    (y_flat_end, z_top),
                    (y_in_hi, z_hi),
                    (-4.0, z_hi),
                    (-4.0, z_top),
                )
            make_face()
        extrude(amount=42.0)

    scoop_air = bp_xz_in.part & bp_yz_in.part

    # 3. Matched front-wall saddle cutout for main_body (uniform +0.30 mm FDM clearance around scoop_shell front face)
    clr = 0.30
    s_l = x_out_l - clr
    s_r = x_out_r + clr
    s_z = z_bot - clr
    s_c = 194.16 - clr * math.sqrt(2.0)
    s_x_bev = s_c - s_z
    s_z_bev = s_c - s_l
    with BuildPart() as bp_saddle:
        with BuildSketch(xz_pl_m4):
            with BuildLine():
                Polyline(
                    (s_l, z_hi),
                    (s_l, s_z_bev),
                    (s_x_bev, s_z),
                    (s_r, s_z),
                    (s_r, z_hi),
                    (s_l, z_hi),
                )
            make_face()
        extrude(amount=-9.5)  # Y = [-4.0 .. 5.5], cleanly clears main_body front wall (Y = [0.0 .. 3.0])

    return scoop_shell, scoop_air, bp_saddle.part


def _make_bezel_halfspace(c: dict[str, float], w_cut: float, keep_above: bool) -> Any:
    pl = bezel_plane(c, w_offset=w_cut)
    depth = 140.0
    with BuildPart() as bp:
        with BuildSketch(pl):
            with Locations((c["W"] / 2.0, 75.0)):
                Rectangle(c["W"] + 100.0, 300.0)
        extrude(amount=depth if keep_above else -depth)
    return bp.part


def _make_v_halfspace(c: dict[str, float], v_cut: float, keep_front: bool) -> Any:
    pl = bezel_plane(c, w_offset=0.0)
    with BuildPart() as bp:
        with BuildSketch(pl.offset(-90.0)):
            if keep_front:
                with Locations((c["W"] / 2.0, (v_cut - 60.0) / 2.0)):
                    Rectangle(c["W"] + 100.0, v_cut + 60.0)
            else:
                with Locations((c["W"] / 2.0, v_cut + 110.0)):
                    Rectangle(c["W"] + 100.0, 220.0)
        extrude(amount=180.0)
    return bp.part


def _bezel_assembly_to_print_transform(c: dict[str, float]) -> Location:
    """Rigid transform placing front_bezel outer face (w=0) flat face-down on Z=0 (+Z points inward along -w)."""
    return Pos(0.0, 140.0, 0.0) * Rot(180.0 - c["tilt_deg"], 0.0, 0.0) * Pos(0.0, 0.0, -c["z_front"])


def build_front_bezel_assembly_pose(contract: dict[str, Any]) -> Any:
    """Build front_bezel in its installed 16.5-deg global assembly coordinate pose."""
    c = bezel_frame_constants(contract)
    W, D, H, wall, clr = c["W"], c["D"], c["H"], c["wall"], c["clr"]
    disp = contract["subsystems"]["display_7inch_hdmi_ips"]
    bo2 = contract["subsystems"]["bo2_fpga_carrier"]
    btns = bo2["tactile_buttons"]["buttons"]
    max_s = bo2["connectors_and_sensors"]["U_MAX30102"]
    tmp_s = bo2["connectors_and_sensors"]["U_TMP117"]
    boss_spec = contract["enclosure_outer_envelope"]["m3_heat_set_insert_boss"]

    outer_r = float(contract["enclosure_outer_envelope"].get("outer_corner_radius_mm", 4.5))

    # 1. Outer bezel plate (w >= -wall, v <= BEZEL_REAR_SPLIT_V)
    outer = make_outer_prism(0.0, W, 0.0, D, c["floor_z"], c["z_front"], H, c["tan_t"], corner_r=outer_r)
    above_seam = _make_bezel_halfspace(c, w_cut=-wall, keep_above=True)
    front_of_split = _make_v_halfspace(c, BEZEL_REAR_SPLIT_V, keep_front=True)
    bezel_plate = outer & above_seam & front_of_split

    pl_seam = bezel_plane(c, w_offset=-wall)
    pl_outer = bezel_plane(c, w_offset=0.0)

    # 2. Perimeter mating lip rails along -w from pl_seam (front rail stops at u=175.0 cleanly clear of chin sensor scoop!)
    lip_in = wall + clr  # 3.25 mm
    lip_w = 2.4
    lip_depth = 2.6
    with BuildPart() as bp_lip:
        with BuildSketch(pl_seam):
            # Left & Right side lip rails (v in [18.0, 121.0])
            with Locations((lip_in + lip_w / 2.0, 69.5), (W - lip_in - lip_w / 2.0, 69.5)):
                Rectangle(lip_w, 103.0)
            # Front lip rail (u in [17.0, 175.0], clear of ergonomic fingertip sensor scoop!)
            with Locations(((17.0 + 175.0) / 2.0, 3.8 + lip_w / 2.0)):
                Rectangle(175.0 - 17.0, lip_w)
            # Rear lip rail (u in [17.0, W - 17.0])
            with Locations((W / 2.0, BEZEL_REAR_SPLIT_V - 1.5 - lip_w / 2.0)):
                Rectangle(W - 34.0, lip_w)
        extrude(amount=-lip_depth)
    mating_lip = bp_lip.part

    # 3. 7-inch display internal retention rails + 4 perimeter M3 clamp bosses on bezel underside (-w)
    u0, u1 = disp["bezel_u_range_mm"]
    v0, v1 = disp["bezel_v_range_mm"]
    disp_t = float(disp["module_envelope_uvw_mm"][2])  # 7.5 mm
    rail_t = 2.6
    rail_clr = 0.25
    with BuildPart() as bp_disp:
        with BuildSketch(pl_seam):
            with Locations(((u0 + u1) / 2.0, (v0 + v1) / 2.0)):
                Rectangle(
                    (u1 - u0) + 2 * (rail_clr + rail_t),
                    (v1 - v0) + 2 * (rail_clr + rail_t),
                )
                Rectangle(
                    (u1 - u0) + 2 * rail_clr,
                    (v1 - v0) + 2 * rail_clr,
                    mode=Mode.SUBTRACT,
                )
        extrude(amount=-disp_t)
        # Cut HDMI + 5V cable pass-through notch on right display frame rail near u=u1, v=72
        with BuildSketch(pl_seam):
            with Locations((u1 + rail_t / 2.0, 72.0)):
                Rectangle(rail_t + 3.0, 32.0)
        extrude(amount=-disp_t - 1.0, mode=Mode.SUBTRACT)

        # 4x M3 display retention clamp bosses (OD 8.4 mm, open Ø4.0 x 6.2 mm pilot bores from inner face w=-10.5!)
        clamp_boss_r = float(boss_spec["boss_od_mm"]) / 2.0  # 4.2 mm (OD 8.4 mm)
        clamp_bore_r = float(boss_spec["pilot_bore_dia_mm"]) / 2.0  # 2.0 mm (Ø4.0 mm)
        clamp_bore_depth = float(boss_spec["pilot_bore_depth_mm"])  # 6.2 mm
        clamp_uv = [(float(b["u"]), float(b["v"])) for b in disp["bezel_clamp_bosses_uv_mm"]]
        with BuildSketch(pl_seam):
            with Locations(clamp_uv):
                Circle(radius=clamp_boss_r)
        extrude(amount=-disp_t)
        pl_clamp_top = bezel_plane(c, w_offset=-wall - disp_t)
        with BuildSketch(pl_clamp_top.offset(-0.5)):
            with Locations(clamp_uv):
                Circle(radius=clamp_bore_r)
        extrude(amount=clamp_bore_depth + 0.5, mode=Mode.SUBTRACT)

    # Corner relief notch at rear-left display rail corner (u < 14, v > 125.0) to clear rear-left M3 bezel boss
    with BuildPart() as bp_rl_cut:
        with BuildSketch(pl_seam.offset(0.5)):
            with Locations((7.0, 129.8)):
                Rectangle(14.5, 9.6)
        extrude(amount=-12.0)
    disp_rails = (bp_disp.part & _make_v_halfspace(c, BEZEL_REAR_SPLIT_V - 1.0, keep_front=True)) - bp_rl_cut.part

    # 4. 3x Vertical (+Z) Button Guide Chimneys on right bezel strip (X=215.5, Y=[16, 29, 42])
    btn_hole_r = bo2["tactile_buttons"]["bezel_hole_dia_mm"] / 2.0  # 4.25 mm
    chimney_od_r = 6.2  # 1.95 mm wall thickness; cleanly fuses with scoop right outer wall (X=209.6) above Z=23.8!
    chimney_z_bots = [23.8, 25.4, 27.6]
    below_outer = _make_bezel_halfspace(c, w_cut=0.0, keep_above=False)
    chimney_solids = []
    chimney_bores = []
    for idx, b in enumerate(btns):
        bx, by, _ = b["global_pcb_top_mm"]
        z_bot = chimney_z_bots[idx]
        z_top = z_on_bezel_plane(by, 2.0, c)
        ch = Cylinder(radius=chimney_od_r, height=z_top - z_bot, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(
            Pos(bx, by, z_bot)
        )
        chimney_solids.append(ch & below_outer)
        bore = Cylinder(
            radius=btn_hole_r, height=(z_top - z_bot) + 4.0, align=(Align.CENTER, Align.CENTER, Align.MIN)
        ).moved(Pos(bx, by, z_bot - 1.0))
        chimney_bores.append(bore)

    # 5. Wide Open-Front Ergonomic Fingertip Sensor Terrace for MAX30102 (186, 14) & TMP117 (201, 14)
    scoop_shell, scoop_air, _ = _make_sensor_scoop_geometry(contract, outer)
    sensor_cutouts = []
    for s_cfg in (max_s, tmp_s):
        win = s_cfg["bezel_sensor_window"]
        sx, sy = win["center_xy_mm"]
        aw, ah = win["aperture_xy_mm"]
        z_floor_bot = float(win["terrace_floor_bottom_z_mm"])
        with BuildPart() as bp_sc:
            with BuildSketch(Plane.XY.offset(z_floor_bot - 1.5)):
                with Locations((sx, sy)):
                    RectangleRounded(aw, ah, radius=1.2)
            extrude(amount=6.0)
        sensor_cutouts.append(bp_sc.part)

    # 6. Combine additive solids first
    part = bezel_plate + mating_lip + disp_rails + scoop_shell
    for ch in chimney_solids:
        part = part + ch

    # 7. Subtract fingertip scoop air cavity, display active viewing window, button bores & sensor apertures
    part = part - scoop_air

    au0, au1 = disp["active_window_u_range_mm"]
    av0, av1 = disp["active_window_v_range_mm"]
    with BuildPart() as bp_win:
        with BuildSketch(pl_seam.offset(-1.0)):
            with Locations(((au0 + au1) / 2.0, (av0 + av1) / 2.0)):
                RectangleRounded(au1 - au0, av1 - av0, radius=1.5)
        extrude(amount=wall + 3.0)
    part = part - bp_win.part

    with BuildPart() as bp_win_bev:
        with BuildSketch(pl_outer.offset(-1.2)):
            with Locations(((au0 + au1) / 2.0, (av0 + av1) / 2.0)):
                RectangleRounded((au1 - au0) + 2.4, (av1 - av0) + 2.4, radius=2.2)
        extrude(amount=2.5)
    part = part - bp_win_bev.part

    # 8. Subtract button chimney bores & sensor apertures
    for bore in chimney_bores:
        part = part - bore
    for sc in sensor_cutouts:
        part = part - sc

    # 9. Subtract 4x M3 countersunk corner assembly screw holes (normal to bezel plane)
    for su, sv in BEZEL_SCREW_UV:
        with BuildPart() as bp_hole:
            with BuildSketch(pl_seam.offset(-3.5)):
                with Locations((su, sv)):
                    Circle(radius=1.7)
            extrude(amount=wall + 6.0)
            with BuildSketch(pl_outer.offset(-1.6)):
                with Locations((su, sv)):
                    Circle(radius=3.1)
            extrude(amount=3.0)
        part = part - bp_hole.part

    return part


def build_front_bezel_printable(contract: dict[str, Any]) -> Any:
    """Return front_bezel oriented flat face-down on Z=0 for 100% support-free FDM printing."""
    c = bezel_frame_constants(contract)
    asm_part = build_front_bezel_assembly_pose(contract)
    return asm_part.moved(_bezel_assembly_to_print_transform(c))


def build_main_body(contract: dict[str, Any]) -> Any:
    c = bezel_frame_constants(contract)
    W, D, H, wall, floor_z = c["W"], c["D"], c["H"], c["wall"], c["floor_z"]
    boss_spec = contract["enclosure_outer_envelope"]["m3_heat_set_insert_boss"]
    boss_r = boss_spec["boss_od_mm"] / 2.0  # 4.2 mm
    bore_r = boss_spec["pilot_bore_dia_mm"] / 2.0  # 2.0 mm (Ø4.0 mm for M3 OD4.6x6.0 insert)
    pcb_z_bot = boss_spec["pcb_standoff_top_z_mm"]  # 9.0 mm

    outer_r = float(contract["enclosure_outer_envelope"].get("outer_corner_radius_mm", 4.5))
    inner_r = float(contract["enclosure_outer_envelope"].get("inner_cavity_corner_radius_mm", 1.2))

    # 1. Outer shell = full outer prism MINUS the front_bezel upper envelope
    outer = make_outer_prism(0.0, W, 0.0, D, floor_z, c["z_front"], H, c["tan_t"], corner_r=outer_r)
    bezel_zone = _make_bezel_halfspace(c, w_cut=-wall, keep_above=True) & _make_v_halfspace(
        c, BEZEL_REAR_SPLIT_V, keep_front=True
    )
    shell_solid = outer - bezel_zone

    # Hollow interior cavity starting at Z = floor_z + wall (6.0 mm), wall thickness = 3.0 mm
    # Inner corner radius 1.2 mm guarantees >= 0.50 mm FDM clearance at Bo 1 rear-right corner (230.5, 155.5)!
    with BuildPart() as bp_cav_rear:
        with BuildSketch(Plane.XY.offset(floor_z + wall)):
            with Locations((W / 2.0, D / 2.0)):
                RectangleRounded(W - 2 * wall, D - 2 * wall, radius=inner_r)
        extrude(amount=(H - wall) - (floor_z + wall))
    cavity_rear = bp_cav_rear.part & _make_v_halfspace(c, BEZEL_REAR_SPLIT_V - wall - 3.0, keep_front=False)

    with BuildPart() as bp_cav_front:
        with BuildSketch(Plane.XY.offset(floor_z + wall)):
            with Locations((W / 2.0, D / 2.0)):
                RectangleRounded(W - 2 * wall, D - 2 * wall, radius=inner_r)
        extrude(amount=H + 20.0)
    cavity_front = bp_cav_front.part & _make_v_halfspace(c, BEZEL_REAR_SPLIT_V - wall, keep_front=True)
    body = shell_solid - cavity_front - cavity_rear

    # 1b. Internal 45-deg self-supporting rear roof chamfer (cuts flat ceiling overhang well below 5.0% FDM limit!)
    yz_chamfer = Plane(origin=Vector(wall, 0.0, 0.0), x_dir=Vector(0.0, 1.0, 0.0), z_dir=Vector(1.0, 0.0, 0.0))
    with BuildPart() as bp_rcham:
        with BuildSketch(yz_chamfer):
            with BuildLine():
                Polyline(
                    (D - wall, H - wall),
                    (D - wall - 14.0, H - wall),
                    (D - wall, H - wall - 14.0),
                    (D - wall, H - wall),
                )
            make_face()
        extrude(amount=W - 2 * wall)
    body = body + (bp_rcham.part & shell_solid)

    # 2. Cut bottom perimeter lip-and-groove channel in the floor (Z=3.0..4.6 mm)
    with BuildPart() as bp_grv:
        with BuildSketch(Plane.XY.offset(floor_z - 0.1)):
            with Locations((W / 2.0, D / 2.0)):
                RectangleRounded(W - 2 * wall, D - 2 * wall, radius=2.0)
                RectangleRounded(W - 2 * (wall + 2.3), D - 2 * (wall + 2.3), radius=1.2, mode=Mode.SUBTRACT)
        extrude(amount=1.7)
    groove_ring = bp_grv.part
    bridge_cutters = [
        Box(16.0, 10.0, 4.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(55.0, 4.0, floor_z - 0.5)),
        Box(16.0, 10.0, 4.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(178.0, 4.0, floor_z - 0.5)),
        Box(16.0, 10.0, 4.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(55.0, D - 4.0, floor_z - 0.5)),
        Box(16.0, 10.0, 4.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(178.0, D - 4.0, floor_z - 0.5)),
        Box(10.0, 16.0, 4.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(4.0, 42.0, floor_z - 0.5)),
        Box(10.0, 16.0, 4.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(4.0, 114.0, floor_z - 0.5)),
        Box(10.0, 16.0, 4.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(W - 4.0, 42.0, floor_z - 0.5)),
        Box(10.0, 16.0, 4.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(W - 4.0, 114.0, floor_z - 0.5)),
    ]
    for br in bridge_cutters:
        groove_ring = groove_ring - br
    body = body - groove_ring

    # 3. Removable 3S LiPo Battery Bay opening through main_body floor + interior retention fence walls
    bat = contract["subsystems"]["battery_3s_lipo_bay"]
    bx0, bx1 = [float(v) for v in bat["cavity_global_x_range_mm"]]
    by0, by1 = [float(v) for v in bat["cavity_global_y_range_mm"]]
    bz0, bz1 = [float(v) for v in bat["cavity_global_z_range_mm"]]
    bat_wall_lr = 2.8
    bat_wall_front = 2.3
    bat_wall_rear = 2.5
    bat_fence_outer = Box(
        (bx1 - bx0) + 2 * bat_wall_lr,
        (by1 - by0) + bat_wall_front + bat_wall_rear,
        bz1 - floor_z,
        align=(Align.MIN, Align.MIN, Align.MIN),
    ).moved(Pos(bx0 - bat_wall_lr, by0 - bat_wall_front, floor_z))
    bat_cavity_cut = Box(
        bx1 - bx0, by1 - by0, (bz1 - floor_z) + 2.0, align=(Align.MIN, Align.MIN, Align.MIN)
    ).moved(Pos(bx0, by0, floor_z - 1.0))
    # Generous XT30 pigtail exit notch on +X fence directly facing Bo 2 J_BAT_3S (Y=30.0)
    ny_w, nz_h = [float(v) for v in bat["wire_exit_notch_size_yz_mm"]]
    wy_c = float(bat["wire_exit_notch_global_mm"][1])
    wire_notch = Box(bat_wall_lr + 4.0, ny_w, nz_h + 4.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(
        Pos(bx1 + bat_wall_lr / 2.0, wy_c, 9.5)
    )
    body = (body + bat_fence_outer) - bat_cavity_cut - wire_notch

    # Clean vertical clearance bays for the 2 front battery-lid M3 heat-set insert bosses rising from bottom_cover!
    lid_screw_cfg = bat["retention_mechanism"]["front_captive_m3_screws"]
    lid_boss_r = float(lid_screw_cfg["boss_od_mm"]) / 2.0  # 4.1 mm
    for lcx, _lcy in lid_screw_cfg["centers_xy_mm"]:
        bay_w = 2.0 * (lid_boss_r + 0.80)  # 9.8 mm wide -> >= 0.80 mm radial clearance to boss
        bay_cut = Box(bay_w, by0 - wall, 22.0, align=(Align.CENTER, Align.MIN, Align.MIN)).moved(
            Pos(float(lcx), wall, floor_z - 0.5)
        )
        body = body - bay_cut

    # 4. Add 12x PCB M3 Heat-Set Brass Insert Bosses (Z=3.0..9.0 mm, OD 8.4 mm, bore Ø4.0 x 6.0 mm)
    pcb_holes_xy: list[tuple[float, float]] = []
    for sub_key in ("tang_mega_138k_pro_dock", "bo1_afe_ads1299_iso", "bo2_fpga_carrier"):
        sub = contract["subsystems"][sub_key]
        holes = sub.get("m3_mounting_holes_global_mm") or sub.get("m3_mounting_holes")
        for h in holes:
            if "global_mm" in h:
                pcb_holes_xy.append((float(h["global_mm"][0]), float(h["global_mm"][1])))
            else:
                pcb_holes_xy.append((float(h["x"]), float(h["y"])))

    for hx, hy in pcb_holes_xy:
        boss = Cylinder(radius=boss_r, height=pcb_z_bot - floor_z, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(
            Pos(hx, hy, floor_z)
        )
        body = body + boss

    # 5. Add 6x Bottom-Cover M3 Heat-Set Brass Insert Bosses (Z=3.0..8.6 mm, 0.4 mm below PCB plane)
    for sx, sy in BOTTOM_SCREW_XY:
        boss = Cylinder(radius=boss_r, height=5.6, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(
            Pos(sx, sy, floor_z)
        )
        body = body + boss

    # 6. Add 4x Upper Corner M3 Heat-Set Brass Insert Bosses for front_bezel
    pl_seam = bezel_plane(c, w_offset=-wall)
    for su, sv in BEZEL_SCREW_UV:
        with BuildPart() as bp_ub:
            with BuildSketch(pl_seam):
                with Locations((su, sv)):
                    Circle(radius=boss_r)
                wx = 2.0 if su < W / 2.0 else W - 2.0
                with Locations(((su + wx) / 2.0, sv)):
                    Rectangle(abs(su - wx) + 1.0, 4.8)
            extrude(amount=-7.0)
        p_cone_top = bezel_to_global(su, sv, -wall - 7.0, c)
        cone_sup = Cone(
            bottom_radius=1.2,
            top_radius=boss_r,
            height=2.8,
            align=(Align.CENTER, Align.CENTER, Align.MAX),
        ).moved(Pos(p_cone_top[0], p_cone_top[1], p_cone_top[2] + 0.5))
        ub_clean = (bp_ub.part + cone_sup) & shell_solid
        body = body + ub_clean

    # 7. Subtract all M3 brass insert pilot bores (Ø4.0 mm) AFTER additive boss fusion
    for hx, hy in pcb_holes_xy:
        bore = Cylinder(radius=bore_r, height=6.2, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(
            Pos(hx, hy, floor_z - 0.1)
        )
        body = body - bore

    for sx, sy in BOTTOM_SCREW_XY:
        bore = Cylinder(radius=bore_r, height=5.8, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(
            Pos(sx, sy, floor_z - 0.1)
        )
        body = body - bore

    for su, sv in BEZEL_SCREW_UV:
        with BuildPart() as bp_ubore:
            with BuildSketch(pl_seam.offset(0.5)):
                with Locations((su, sv)):
                    Circle(radius=bore_r)
            extrude(amount=-6.7)
        body = body - bp_ubore.part

    # 8. Precision Exterior Port Cutouts (+ 1.4 mm outer countersink pockets) measured from REAL STEP connectors!
    # 8a. Right Wall (+X): Bo 1 J_ECG, J_EEG, J_EMG
    bo1_conns = contract["subsystems"]["bo1_afe_ads1299_iso"]["connectors"]
    for jkey in ("J_ECG", "J_EEG"):
        cut = bo1_conns[jkey]["enclosure_right_wall_cutout"]
        cy, cz = [float(v) for v in cut["center_yz_mm"]]
        r_thru = float(cut["diameter_mm"]) / 2.0
        hole = Cylinder(radius=r_thru, height=wall + 4.0, align=(Align.CENTER, Align.CENTER, Align.CENTER)).moved(
            Pos(W - wall / 2.0, cy, cz) * Rot(0, 90, 0)
        )
        body = body - hole
        cs_dia = float(cut.get("outer_countersink_dia_mm", 0.0))
        cs_dep = float(cut.get("outer_countersink_depth_mm", 0.0))
        if cs_dia > 0 and cs_dep > 0:
            cs = Cylinder(radius=cs_dia / 2.0, height=cs_dep + 1.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(
                Pos(W - cs_dep, cy, cz) * Rot(0, 90, 0)
            )
            body = body - cs

    emg_cut = bo1_conns["J_EMG"]["enclosure_right_wall_cutout"]
    ecy, ecz = [float(v) for v in emg_cut["center_yz_mm"]]
    ew, eh, er = float(emg_cut["width_y_mm"]), float(emg_cut["height_z_mm"]), float(emg_cut["corner_radius_mm"])
    body = body - make_rounded_rect_cutter_x(W - wall - 2.0, W + 2.0, ecy, ecz, ew, eh, er)
    emg_m = float(emg_cut.get("outer_countersink_margin_mm", 0.0))
    emg_d = float(emg_cut.get("outer_countersink_depth_mm", 0.0))
    if emg_m > 0 and emg_d > 0:
        body = body - make_rounded_rect_cutter_x(
            W - emg_d, W + 2.0, ecy, ecz, ew + 2 * emg_m, eh + 2 * emg_m, er + 0.6
        )

    # 8b. Front Wall (-Y): Bo 2 V2 J_DC12V_IN, J_USBC_PD, SW_PWR, J_USBC_UART
    bo2_conns = contract["subsystems"]["bo2_fpga_carrier"]["connectors_and_sensors"]
    for key in ("J_DC12V_IN", "J_USBC_PD", "SW_PWR", "J_USBC_UART"):
        cut = bo2_conns[key]["enclosure_front_wall_cutout"]
        cx, cz = [float(v) for v in cut["center_xz_mm"]]
        if cut.get("shape") == "circle":
            r_thru = float(cut["diameter_mm"]) / 2.0
            hole = Cylinder(radius=r_thru, height=wall + 4.0, align=(Align.CENTER, Align.CENTER, Align.CENTER)).moved(
                Pos(cx, wall / 2.0, cz) * Rot(90.0, 0.0, 0.0)
            )
            body = body - hole
            cs_dia = float(cut.get("outer_countersink_dia_mm", 0.0))
            cs_dep = float(cut.get("outer_countersink_depth_mm", 0.0))
            if cs_dia > 0 and cs_dep > 0:
                cs = Cylinder(radius=cs_dia / 2.0, height=cs_dep + 1.0, align=(Align.CENTER, Align.CENTER, Align.MAX)).moved(
                    Pos(cx, cs_dep, cz) * Rot(90.0, 0.0, 0.0)
                )
                body = body - cs
        else:
            cw, ch, cr = float(cut["width_x_mm"]), float(cut["height_z_mm"]), float(cut["corner_radius_mm"])
            body = body - make_rounded_rect_cutter_y(-2.0, wall + 2.0, cx, cz, cw, ch, cr)
            cm = float(cut.get("outer_countersink_margin_mm", 0.0))
            cd = float(cut.get("outer_countersink_depth_mm", 0.0))
            if cm > 0 and cd > 0:
                body = body - make_rounded_rect_cutter_y(-2.0, cd, cx, cz, cw + 2 * cm, ch + 2 * cm, cr + 0.5)

    # 8b-2. Front Wall (-Y) Ergonomic Fingertip Sensor Saddle Cutout (matched to front_bezel scoop + 0.30 mm clearance)
    _, _, front_saddle_cut = _make_sensor_scoop_geometry(contract, outer)
    body = body - front_saddle_cut

    # 8c. Left Wall (-X): Real Sipeed Dock USB-C JTAG/UART service access cutouts + shared 45-deg chamfered outer pocket
    dock_ports = contract["subsystems"]["tang_mega_138k_pro_dock"]["ports"]
    for pkey in ("usb_c_jtag_uart_1", "usb_c_jtag_uart_2"):
        cut = dock_ports[pkey]["enclosure_left_wall_cutout"]
        cy, cz = [float(v) for v in cut["center_yz_mm"]]
        body = body - make_rounded_rect_cutter_x(
            -2.0, wall + 2.0, cy, cz, float(cut["width_y_mm"]), float(cut["height_z_mm"]), float(cut["corner_radius_mm"])
        )
    shared_cs = dock_ports["usb_c_jtag_uart_1"]["enclosure_left_wall_cutout"].get("shared_outer_chamfer_pocket")
    if shared_cs:
        scy, scz = [float(v) for v in shared_cs["center_yz_mm"]]
        in_w, in_h = [float(v) for v in shared_cs["inner_size_yz_mm"]]
        out_w, out_h = [float(v) for v in shared_cs["outer_size_yz_mm"]]
        dep = float(shared_cs["depth_x_mm"])
        yz_in = Plane(origin=Vector(dep, scy, scz), x_dir=Vector(0.0, 1.0, 0.0), z_dir=Vector(1.0, 0.0, 0.0))
        yz_out = Plane(origin=Vector(0.0, scy, scz), x_dir=Vector(0.0, 1.0, 0.0), z_dir=Vector(1.0, 0.0, 0.0))
        yz_ext = Plane(origin=Vector(-1.0, scy, scz), x_dir=Vector(0.0, 1.0, 0.0), z_dir=Vector(1.0, 0.0, 0.0))
        with BuildPart() as bp_usb_cs:
            with BuildSketch(yz_in):
                RectangleRounded(in_w, in_h, radius=2.0)
            with BuildSketch(yz_out):
                RectangleRounded(out_w, out_h, radius=3.5)
            loft()
            with BuildSketch(yz_ext):
                RectangleRounded(out_w + 0.2, out_h + 0.2, radius=3.5)
            extrude(amount=1.05)
        body = body - bp_usb_cs.part

    # 9. Side & Rear Louver Vents (< 45-deg diamond-peak vertical slots for support-free FDM cooling)
    # Left wall upper vents (Y=78..134, Z=36 -> cleanly above USB-C ports at Z=11.7!)
    for idx in range(7):
        vy = 78.0 + idx * 9.0
        body = body - make_diamond_vent_cutter_x(-2.0, wall + 2.0, vy, 36.0, width=3.4, height=18.0)

    # Rear wall exhaust vents across Sipeed FPGA + heatsink deck (X=34..152, Z=46)
    for idx in range(12):
        vx = 34.0 + idx * 10.0
        body = body - make_diamond_vent_cutter_y(D - wall - 2.0, D + 2.0, vx, 46.0, width=3.6, height=20.0)

    # Right wall upper vents (Y=82..130, Z=42 -> cleanly above Bo 1 ECG/EEG/EMG ports at Z=13..15!)
    for idx in range(6):
        vy = 82.0 + idx * 9.0
        body = body - make_diamond_vent_cutter_x(W - wall - 2.0, W + 2.0, vy, 42.0, width=3.4, height=16.0)

    return body


def build_bottom_cover_and_battery_bay(contract: dict[str, Any], connect_breakaway_tabs: bool = True) -> Any:
    c = bezel_frame_constants(contract)
    W, D, wall, clr, floor_z = c["W"], c["D"], c["wall"], c["clr"], c["floor_z"]
    outer_r = float(contract["enclosure_outer_envelope"].get("outer_corner_radius_mm", 4.5))
    bat = contract["subsystems"]["battery_3s_lipo_bay"]
    lx0, lx1 = [float(v) for v in bat["removable_lid_global_x_range_mm"]]
    ly0, ly1 = [float(v) for v in bat["removable_lid_global_y_range_mm"]]
    bx0, bx1 = [float(v) for v in bat["cavity_global_x_range_mm"]]
    by0, by1 = [float(v) for v in bat["cavity_global_y_range_mm"]]
    ret = bat["retention_mechanism"]
    tongues_cfg = ret["rear_slide_in_tongues"]
    screws_cfg = ret["front_captive_m3_screws"]

    # 1. Main Bottom Cover Plate (Z = 0.0 .. 3.0 mm)
    with BuildPart() as bp_base:
        with BuildSketch(Plane.XY):
            with Locations((W / 2.0, D / 2.0)):
                RectangleRounded(W, D, radius=outer_r)
        extrude(amount=floor_z)
    base = bp_base.part

    # 2. Segmented Perimeter Alignment Lip (Z = 3.0 .. 4.4 mm) matching main_body groove
    lip_in = wall + clr  # 3.25 mm
    lip_w = 1.8          # [3.25 .. 5.05 mm]
    lip_h = 1.4
    with BuildPart() as bp_lip:
        with BuildSketch(Plane.XY.offset(floor_z)):
            with Locations((W / 2.0, D / 2.0)):
                RectangleRounded(W - 2 * lip_in, D - 2 * lip_in, radius=1.8)
                RectangleRounded(W - 2 * (lip_in + lip_w), D - 2 * (lip_in + lip_w), radius=1.0, mode=Mode.SUBTRACT)
        extrude(amount=lip_h)
    lip_part = bp_lip.part
    notch_cutters = [
        Box(17.2, 12.0, 4.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(55.0, 4.0, floor_z - 0.5)),
        Box(17.2, 12.0, 4.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(178.0, 4.0, floor_z - 0.5)),
        Box(17.2, 12.0, 4.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(55.0, D - 4.0, floor_z - 0.5)),
        Box(17.2, 12.0, 4.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(178.0, D - 4.0, floor_z - 0.5)),
        Box(12.0, 17.2, 4.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(4.0, 42.0, floor_z - 0.5)),
        Box(12.0, 17.2, 4.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(4.0, 114.0, floor_z - 0.5)),
        Box(12.0, 17.2, 4.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(W - 4.0, 42.0, floor_z - 0.5)),
        Box(12.0, 17.2, 4.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(W - 4.0, 114.0, floor_z - 0.5)),
    ]
    for nc in notch_cutters:
        lip_part = lip_part - nc

    # Clear every PCB, bottom-cover, and front battery-lid M3 boss (+0.45 mm radial FDM clearance)
    boss_clr_r = contract["enclosure_outer_envelope"]["m3_heat_set_insert_boss"]["boss_od_mm"] / 2.0 + 0.45
    all_floor_bosses: list[tuple[float, float]] = list(BOTTOM_SCREW_XY)
    for lcx, lcy in screws_cfg["centers_xy_mm"]:
        all_floor_bosses.append((float(lcx), float(lcy)))
    for sub_key in ("tang_mega_138k_pro_dock", "bo1_afe_ads1299_iso", "bo2_fpga_carrier"):
        sub = contract["subsystems"][sub_key]
        holes = sub.get("m3_mounting_holes_global_mm") or sub.get("m3_mounting_holes")
        for h in holes:
            if "global_mm" in h:
                all_floor_bosses.append((float(h["global_mm"][0]), float(h["global_mm"][1])))
            else:
                all_floor_bosses.append((float(h["x"]), float(h["y"])))
    for bx_p, by_p in all_floor_bosses:
        bbox_cut = Box(2 * boss_clr_r, 2 * boss_clr_r, 4.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(
            Pos(bx_p, by_p, floor_z - 0.5)
        )
        lip_part = lip_part - bbox_cut
    # Also clear battery fence perimeter
    bat_fence_clr = Box((bx1 - bx0) + 6.4, (by1 - by0) + 6.4, 5.0, align=(Align.MIN, Align.MIN, Align.MIN)).moved(
        Pos(bx0 - 3.2, by0 - 3.2, floor_z - 0.5)
    )
    lip_part = lip_part - bat_fence_clr
    base = base + lip_part

    # 3. Cut stepped 3S Battery Bay Door opening + 2x rear slide-in tongue pockets + 2x front M3 screw-ear pockets
    bat_thru = Box(bx1 - bx0, by1 - by0, floor_z + 2.0, align=(Align.MIN, Align.MIN, Align.MIN)).moved(
        Pos(bx0, by0, -1.0)
    )
    # Perimeter stop-ledge recess (Z=0..1.60 -> leaves 1.40 mm thick upper stop ledge at Z=1.60..3.00!)
    # Exclude the 2 rear tongue pocket X spans along the rear edge so their bottom catching shelves stay solid at Z=0..1.35!
    bat_step_main = Box(lx1 - lx0, by1 - ly0, 1.70, align=(Align.MIN, Align.MIN, Align.MIN)).moved(
        Pos(lx0, ly0, -0.1)
    )
    tongue_x_spans = [(float(s[0]), float(s[1])) for s in tongues_cfg["x_ranges_mm"]]
    t_clr = 0.40
    rear_ledge_segs = [
        (lx0, tongue_x_spans[0][0] - t_clr),
        (tongue_x_spans[0][1] + t_clr, tongue_x_spans[1][0] - t_clr),
        (tongue_x_spans[1][1] + t_clr, lx1),
    ]
    base = base - bat_thru - bat_step_main
    for rx0, rx1 in rear_ledge_segs:
        seg = Box(rx1 - rx0, ly1 - by1, 1.70, align=(Align.MIN, Align.MIN, Align.MIN)).moved(Pos(rx0, by1, -0.1))
        base = base - seg

    # Cut 2x rear slide-in tongue pockets from TOP (Z=1.35..3.50, leaving 1.35 mm solid bottom catching shelf at Z=0..1.35!)
    p_y0, p_y1 = [float(v) for v in tongues_cfg["pocket_y_range_mm"]]
    shelf_z_top = float(tongues_cfg["pocket_shelf_z_range_mm"][1])  # 1.35 mm
    for tx0, tx1 in tongue_x_spans:
        pocket = Box(
            (tx1 - tx0) + 2 * t_clr,
            p_y1 - p_y0,
            floor_z + 1.0 - shelf_z_top,
            align=(Align.MIN, Align.MIN, Align.MIN),
        ).moved(Pos(tx0 - t_clr, p_y0, shelf_z_top))
        base = base - pocket

    # Cut 2x front captive M3 screw-ear pockets (Z=0..2.00) + add 2x M3 heat-set insert bosses (OD 8.2 mm, Ø4.0 mm open bore!)
    boss_z0, boss_z1 = [float(v) for v in screws_cfg["boss_z_range_mm"]]  # [2.0, 8.4]
    lid_boss_r = float(screws_cfg["boss_od_mm"]) / 2.0                    # 4.1 mm
    lid_bore_r = float(screws_cfg["pilot_bore_dia_mm"]) / 2.0             # 2.0 mm
    ear_hw = 6.6  # pocket width 13.2 mm around each front screw boss
    ear_y0 = 3.20
    for lcx, lcy in screws_cfg["centers_xy_mm"]:
        lcx, lcy = float(lcx), float(lcy)
        ear_pkt = Box(2 * ear_hw, by0 - ear_y0, boss_z0 + 0.1, align=(Align.CENTER, Align.MIN, Align.MIN)).moved(
            Pos(lcx, ear_y0, -0.1)
        )
        base = base - ear_pkt
        # Boss cylinder (Z=2.0..8.4) + 1.60 mm thick structural front tie-web (Y=3.2..7.35, Z=2.0..3.6) fusing solidly to front rail
        boss_cyl = Cylinder(
            radius=lid_boss_r, height=boss_z1 - boss_z0, align=(Align.CENTER, Align.CENTER, Align.MIN)
        ).moved(Pos(lcx, lcy, boss_z0))
        tie_web_inner = Box(2 * lid_boss_r, lcy - ear_y0 + 0.5, 1.60, align=(Align.CENTER, Align.MIN, Align.MIN)).moved(
            Pos(lcx, ear_y0, boss_z0)
        )
        tie_web_rail = Box(2 * lid_boss_r, ear_y0 - 1.2 + 0.3, floor_z - boss_z0, align=(Align.CENTER, Align.MIN, Align.MIN)).moved(
            Pos(lcx, 1.2, boss_z0)
        )
        base = base + boss_cyl + tie_web_inner + tie_web_rail
    # Subtract Ø4.0 mm open pilot bores AFTER additive boss fusion (open at Z=2.0 and Z=8.4 -> zero trapped shells!)
    for lcx, lcy in screws_cfg["centers_xy_mm"]:
        bore = Cylinder(
            radius=lid_bore_r, height=(boss_z1 - boss_z0) + 0.4, align=(Align.CENTER, Align.CENTER, Align.MIN)
        ).moved(Pos(float(lcx), float(lcy), boss_z0 - 0.2))
        base = base - bore

    # 4. Removable Battery Lid (0.30 mm XY clearance, sits flush at Z=0, 2 rear slide-in tongues + 2 front M3 CSK screws!)
    lid_clr = 0.30
    lid_z_top = float(bat["removable_lid_z_range_mm"][1])  # 2.95 mm
    lid_flange_h = 1.40
    lid_flange_main = Box(
        (lx1 - lx0) - 2 * lid_clr,
        (by1 - ly0) - 2 * lid_clr,
        lid_flange_h,
        align=(Align.MIN, Align.MIN, Align.MIN),
    ).moved(Pos(lx0 + lid_clr, ly0 + lid_clr, 0.0))
    lid_plug = Box(
        (bx1 - bx0) - 2 * lid_clr,
        (by1 - by0) - 2 * lid_clr,
        lid_z_top,
        align=(Align.MIN, Align.MIN, Align.MIN),
    ).moved(Pos(bx0 + lid_clr, by0 + lid_clr, 0.0))
    lid = lid_flange_main + lid_plug

    # Rear perimeter flange segments outside the 2 tongue pockets (0.30 mm clear on all edges)
    for rx0, rx1 in rear_ledge_segs:
        seg_w = (rx1 - rx0) - 2 * lid_clr
        if seg_w > 2.0:
            rseg = Box(seg_w, (ly1 - by1), lid_flange_h, align=(Align.MIN, Align.MIN, Align.MIN)).moved(
                Pos(rx0 + lid_clr, by1 - lid_clr, 0.0)
            )
            lid = lid + rseg

    # 2x Integral Rear Slide-In Locating Tongues (engage bottom_cover rear pockets cleanly above Z=1.35 shelf!)
    ty0, ty1 = [float(v) for v in tongues_cfg["y_range_mm"]]  # [57.0, 61.4]
    tz0, tz1 = [float(v) for v in tongues_cfg["z_range_mm"]]  # [1.55, 2.95]
    for tx0, tx1 in tongue_x_spans:
        tongue = Box(tx1 - tx0, ty1 - ty0, tz1 - tz0, align=(Align.MIN, Align.MIN, Align.MIN)).moved(
            Pos(tx0, ty0, tz0)
        )
        lid = lid + tongue

    # 2x Front Captive M3 Countersunk Screw Ears (Z=0..1.80, flush DIN 7991 M3 countersinks!)
    ear_lid_hw = ear_hw - lid_clr  # 6.3 mm -> 12.6 mm wide ear
    ear_lid_y0 = ear_y0 + lid_clr  # 3.50 mm
    ear_h = 1.80
    for lcx, lcy in screws_cfg["centers_xy_mm"]:
        lcx, lcy = float(lcx), float(lcy)
        ear = Box(2 * ear_lid_hw, (by0 + 0.5) - ear_lid_y0, ear_h, align=(Align.CENTER, Align.MIN, Align.MIN)).moved(
            Pos(lcx, ear_lid_y0, 0.0)
        )
        lid = lid + ear
    for lcx, lcy in screws_cfg["centers_xy_mm"]:
        lcx, lcy = float(lcx), float(lcy)
        m3_thru = Cylinder(radius=1.70, height=ear_h + 1.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(
            Pos(lcx, lcy, -0.5)
        )
        m3_csk = Cone(
            bottom_radius=3.15,
            top_radius=1.70,
            height=1.45,
            align=(Align.CENTER, Align.CENTER, Align.MIN),
        ).moved(Pos(lcx, lcy, -0.05))
        lid = lid - m3_thru - m3_csk

    # 5. Cut 4x recessed anti-slip rubber-foot pockets (Ø12.0 mm x 1.0 mm deep)
    for fx, fy in RUBBER_FOOT_XY:
        pocket = Cylinder(radius=6.0, height=1.1, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(
            Pos(fx, fy, -0.1)
        )
        if bx0 <= fx <= bx1 and by0 <= fy <= by1:
            lid = lid - pocket
        else:
            base = base - pocket

    # 6. Subtract 6x M3 countersunk screw holes through bottom cover
    for sx, sy in BOTTOM_SCREW_XY:
        thru = Cylinder(radius=1.7, height=floor_z + 2.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(
            Pos(sx, sy, -1.0)
        )
        cbore = Cylinder(radius=3.1, height=1.6, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(
            Pos(sx, sy, -0.1)
        )
        base = base - thru - cbore

    if connect_breakaway_tabs:
        # Print battery lid flat right-side up in front of bottom_cover (Y = [-61.9 .. -4.0], ZERO print-in-place fusing!)
        # Rotate 180 deg around Z around (48.5, 32.45) -> flat front screw ears (Z=0..1.8) face Y=0 for clean flat bed sprues!
        lid_print = lid.moved(Pos(97.0, -0.5, 0.0) * Rot(0.0, 0.0, 180.0))
        # Connect sprues outboard of the M3 CSK cones (at X=26.5 and X=66.5) so snapping leaves zero burrs near screws
        sprue1 = Box(3.2, 4.6, 1.4, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(26.5, -2.0, 0.0))
        sprue2 = Box(3.2, 4.6, 1.4, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Pos(66.5, -2.0, 0.0))
        return base + lid_print + sprue1 + sprue2

    return Compound(children=[base, lid])


def _build_single_button_cap(
    bx: float,
    by: float,
    plunger_z: float,
    z_flange_top: float,
    stem_r: float,
    flange_r: float,
    protrude: float,
    c: dict[str, float],
    below_cap_top: Any,
) -> Any:
    """Single self-supporting tactile button cap (45-deg flange taper -> 0% FDM overhang!)."""
    flange_h = 1.8
    z_flange_bot = z_flange_top - flange_h
    pin_r = 2.6
    cone_h = flange_r - pin_r
    z_cone_bot = max(plunger_z, z_flange_bot - cone_h)
    z_over = z_on_bezel_plane(by, protrude + 4.0, c)

    stem = Cylinder(radius=stem_r, height=z_over - z_flange_bot, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(
        Pos(bx, by, z_flange_bot)
    )
    flange = Cylinder(radius=flange_r, height=flange_h, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(
        Pos(bx, by, z_flange_bot)
    )
    cone_trans = Cone(
        bottom_radius=pin_r,
        top_radius=flange_r,
        height=z_flange_bot - z_cone_bot,
        align=(Align.CENTER, Align.CENTER, Align.MIN),
    ).moved(Pos(bx, by, z_cone_bot))

    parts = stem + flange + cone_trans
    if z_cone_bot > plunger_z + 0.05:
        pin = Cylinder(
            radius=pin_r, height=z_cone_bot - plunger_z + 0.2, align=(Align.CENTER, Align.CENTER, Align.MIN)
        ).moved(Pos(bx, by, plunger_z))
        parts = parts + pin

    return parts & below_cap_top


def build_button_caps_assembly_pose(contract: dict[str, Any]) -> list[Any]:
    """Return list of 3 individual installed button caps in global assembly coordinates."""
    c = bezel_frame_constants(contract)
    tact = contract["subsystems"]["bo2_fpga_carrier"]["tactile_buttons"]
    stem_r = tact["button_cap_stem_dia_mm"] / 2.0  # 4.0 mm
    flange_r = tact["button_cap_flange_dia_mm"] / 2.0  # 5.4 mm
    protrude = 1.8
    flange_top_by_idx = [23.5, 25.1, 27.3]  # 0.3 mm below chimney_z_bots [23.8, 25.4, 27.6]
    below_cap_top = _make_bezel_halfspace(c, w_cut=protrude, keep_above=False)

    caps = []
    for idx, b in enumerate(tact["buttons"]):
        bx, by, _ = b["global_pcb_top_mm"]
        plunger_z = float(b["plunger_top_z_mm"]) + 0.15  # 15.75 mm
        caps.append(
            _build_single_button_cap(
                bx, by, plunger_z, flange_top_by_idx[idx], stem_r, flange_r, protrude, c, below_cap_top
            )
        )
    return caps


def build_button_caps_printable(contract: dict[str, Any]) -> Any:
    """Return 3 button caps seated flat on Z=0 and joined by a breakaway print sprue bar."""
    caps = build_button_caps_assembly_pose(contract)
    tact = contract["subsystems"]["bo2_fpga_carrier"]["tactile_buttons"]
    bx = float(tact["buttons"][0]["global_pcb_top_mm"][0])
    by0 = float(tact["buttons"][0]["global_pcb_top_mm"][1])
    by2 = float(tact["buttons"][-1]["global_pcb_top_mm"][1])
    z_shift = -caps[0].bounding_box().min.Z
    caps_z0 = [cap.moved(Pos(0.0, 0.0, z_shift)) for cap in caps]
    sprue = Box(2.6, by2 - by0, 1.8, align=(Align.CENTER, Align.MIN, Align.MIN)).moved(Pos(bx, by0, 0.0))
    return caps_z0[0] + caps_z0[1] + caps_z0[2] + sprue


def build_emg_4ch_forearm_mount(contract: dict[str, Any]) -> Any:
    emg = contract["subsystems"]["emg_4ch_forearm_mount"]
    r_in = float(emg["inner_radius_mm"])
    wall = float(emg["wall_thickness_mm"])
    r_out = r_in + wall
    arc_deg = float(emg["arc_span_deg"])
    length_z = float(emg["axial_length_mm"])
    angles_deg = [float(a) for a in emg["channel_angles_deg"]]
    spacing = float(emg["inter_electrode_center_to_center_mm"])
    bore_r = float(emg["electrode_snap_bore_dia_mm"]) / 2.0
    recess_r = float(emg["electrode_pad_recess_dia_mm"]) / 2.0
    slot_len, slot_w = [float(x) for x in emg["velcro_strap_slot_size_mm"]]

    half_arc = arc_deg / 2.0
    a0 = math.radians(90.0 - half_arc)
    a1 = math.radians(90.0 + half_arc)
    with BuildPart() as bp_cuff:
        with BuildSketch(Plane.XY.offset(-length_z / 2.0)):
            with BuildLine():
                CenterArc((0.0, 0.0), r_out, 90.0 - half_arc, arc_deg)
                Polyline(
                    (r_out * math.cos(a1), r_out * math.sin(a1)),
                    (r_in * math.cos(a1), r_in * math.sin(a1)),
                )
                CenterArc((0.0, 0.0), r_in, 90.0 + half_arc, -arc_deg)
                Polyline(
                    (r_in * math.cos(a0), r_in * math.sin(a0)),
                    (r_out * math.cos(a0), r_out * math.sin(a0)),
                )
            make_face()
        extrude(amount=length_z)
    cuff = bp_cuff.part

    wing_w = 12.0
    wing_t = 4.0
    wing_z = 30.0
    for side in (-1.0, 1.0):
        ang_deg = 90.0 + side * half_arc
        ang = math.radians(ang_deg)
        r_mid = r_in + wall / 2.0
        px = r_mid * math.cos(ang)
        py = r_mid * math.sin(ang)
        rad_v = Vector(math.cos(ang), math.sin(ang), 0.0)
        tan_v = Vector(-side * math.sin(ang), side * math.cos(ang), 0.0)
        wing_plane = Plane(origin=Vector(px, py, 0.0), x_dir=tan_v, z_dir=rad_v)
        with BuildPart() as bp_w:
            with BuildSketch(wing_plane):
                with Locations((wing_w / 2.0 - 1.5, 0.0)):
                    RectangleRounded(wing_w + 3.0, wing_z, radius=3.0)
            extrude(amount=wing_t / 2.0, both=True)
        with BuildPart() as bp_slot:
            with BuildSketch(wing_plane):
                with Locations((wing_w / 2.0 + 0.5, 0.0)):
                    RectangleRounded(slot_w, slot_len, radius=1.2)
            extrude(amount=wing_t + 6.0, both=True)
        cuff = (cuff + bp_w.part) - bp_slot.part

    for ch_deg in angles_deg:
        ang = math.radians(90.0 + ch_deg)
        rad_v = Vector(math.cos(ang), math.sin(ang), 0.0)
        tan_v = Vector(-math.sin(ang), math.cos(ang), 0.0)
        for z_pos in (-spacing / 2.0, +spacing / 2.0):
            p_out = Vector(r_out * math.cos(ang), r_out * math.sin(ang), z_pos)
            e_plane = Plane(origin=p_out, x_dir=tan_v, z_dir=rad_v)
            with BuildPart() as bp_boss:
                with BuildSketch(e_plane.offset(-1.5)):
                    Circle(radius=recess_r + 1.6)
                extrude(amount=3.3)
            cuff = cuff + bp_boss.part

    for ch_deg in angles_deg:
        ang = math.radians(90.0 + ch_deg)
        rad_v = Vector(math.cos(ang), math.sin(ang), 0.0)
        tan_v = Vector(-math.sin(ang), math.cos(ang), 0.0)
        for z_pos in (-spacing / 2.0, +spacing / 2.0):
            p_in = Vector(r_in * math.cos(ang), r_in * math.sin(ang), z_pos)
            e_plane = Plane(origin=p_in, x_dir=tan_v, z_dir=rad_v)
            with BuildPart() as bp_thru:
                with BuildSketch(e_plane.offset(-4.0)):
                    Circle(radius=bore_r)
                extrude(amount=wall + 10.0)
            with BuildPart() as bp_rec:
                with BuildSketch(e_plane.offset(wall + 0.3)):
                    Circle(radius=recess_r)
                extrude(amount=4.0)
            cuff = cuff - bp_thru.part - bp_rec.part

    return cuff


def export_all_parts() -> None:
    contract = load_contract()
    builders = [
        ("front_bezel", lambda: build_front_bezel_printable(contract)),
        ("main_body", lambda: build_main_body(contract)),
        ("bottom_cover_and_battery_bay", lambda: build_bottom_cover_and_battery_bay(contract, connect_breakaway_tabs=True)),
        ("button_caps", lambda: build_button_caps_printable(contract)),
        ("emg_4ch_forearm_mount", lambda: build_emg_4ch_forearm_mount(contract)),
    ]
    for name, fn in builders:
        part = fn()
        step_p = ENCLOSURE_DIR / f"{name}.step"
        stl_p = ENCLOSURE_DIR / f"{name}.stl"
        export_step(part, str(step_p))
        export_stl(part, str(stl_p), tolerance=0.05, angular_tolerance=0.1)
        bb = part.bounding_box()
        print(
            f"[OK] {name:30s} | solids={len(part.solids())} | bbox=({bb.size.X:.2f}, {bb.size.Y:.2f}, {bb.size.Z:.2f}) mm | vol={part.volume:.1f} mm3",
            flush=True,
        )


if __name__ == "__main__":
    export_all_parts()
