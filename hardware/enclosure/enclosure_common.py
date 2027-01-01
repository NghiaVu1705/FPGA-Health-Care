"""Shared parametric geometry utilities for HealthCare_System enclosure CAD.

Reads all locked dimensions and coordinates strictly from mechanical_contract.json
located alongside this script (zero hardcoded user paths).
"""

from __future__ import annotations

import json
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
    CenterArc,
    Cylinder,
    Location,
    Locations,
    Mode,
    Plane,
    Polyline,
    Pos,
    Rot,
    SlotOverall,
    Vector,
    extrude,
    fillet,
    make_face,
)

ENCLOSURE_DIR = Path(__file__).resolve().parent
CONTRACT_PATH = ENCLOSURE_DIR / "mechanical_contract.json"


def load_contract() -> dict[str, Any]:
    with CONTRACT_PATH.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def bezel_frame_constants(contract: dict[str, Any]) -> dict[str, float]:
    env = contract["enclosure_outer_envelope"]
    tilt_deg = float(env["front_bezel_tilt_deg"])
    rad = math.radians(tilt_deg)
    return {
        "W": float(env["width_x_mm"]),
        "D": float(env["depth_y_mm"]),
        "H": float(env["height_z_mm"]),
        "wall": float(env["wall_thickness_mm"]),
        "clr": float(env["fdm_clearance_mm"]),
        "z_front": float(env["front_vertical_wall_height_z_mm"]),
        "y_ridge": float(env["slope_end_y_mm"]),
        "l_slope": float(env["slope_length_v_mm"]),
        "tilt_deg": tilt_deg,
        "cos_t": math.cos(rad),
        "sin_t": math.sin(rad),
        "tan_t": math.tan(rad),
        "floor_z": float(env["internal_floor_z_mm"]),
    }


def bezel_to_global(u: float, v: float, w: float, c: dict[str, float]) -> tuple[float, float, float]:
    """Convert bezel local (u, v, w) to global (X, Y, Z)."""
    x = u
    y = v * c["cos_t"] - w * c["sin_t"]
    z = c["z_front"] + v * c["sin_t"] + w * c["cos_t"]
    return (x, y, z)


def z_on_bezel_plane(y: float, w: float, c: dict[str, float]) -> float:
    """Global Z at given global Y on the plane parallel to bezel at offset w."""
    v = (y + w * c["sin_t"]) / c["cos_t"]
    return c["z_front"] + v * c["sin_t"] + w * c["cos_t"]


def bezel_plane(c: dict[str, float], w_offset: float = 0.0) -> Plane:
    """Return Build123d Plane for the 18-deg sloped bezel face at normal offset w_offset.

    Plane X = +u (+X global), Plane Y = +v (up-slope), Plane Z = +w (outward normal).
    """
    ox, oy, oz = bezel_to_global(0.0, 0.0, w_offset, c)
    return Plane(
        origin=Vector(ox, oy, oz),
        x_dir=Vector(1.0, 0.0, 0.0),
        z_dir=Vector(0.0, -c["sin_t"], c["cos_t"]),
    )


def make_outer_prism(
    x0: float,
    x1: float,
    y0: float,
    y1: float,
    z_bot: float,
    z_front_at_y0: float,
    z_top: float,
    tan_t: float,
    corner_r: float = 0.0,
) -> Any:
    """Create a solid prism with a vertical front wall, 18-deg sloped top, and flat rear top.

    The slope passes through (y = 0, z = z_front_at_y0) with slope tan_t, clipped at z_top.
    """
    # Compute intersection of slope z = z_front_at_y0 + y * tan_t with z = z_top
    y_slope_end = (z_top - z_front_at_y0) / tan_t
    z_at_y0 = min(z_top, z_front_at_y0 + y0 * tan_t)
    z_at_y1 = min(z_top, z_front_at_y0 + y1 * tan_t)

    pts = [(y0, z_bot), (y1, z_bot), (y1, z_at_y1)]
    if y0 < y_slope_end < y1:
        pts.append((y_slope_end, z_top))
    pts.append((y0, z_at_y0))
    pts.append((y0, z_bot))

    # Build 2D profile in YZ plane (x_dir=+Y, y_dir=+Z, z_dir=+X) and extrude along +X
    yz_plane = Plane(
        origin=Vector(x0, 0.0, 0.0),
        x_dir=Vector(0.0, 1.0, 0.0),
        z_dir=Vector(1.0, 0.0, 0.0),
    )
    with BuildPart() as bp:
        with BuildSketch(yz_plane):
            with BuildLine():
                Polyline(*pts)
            make_face()
        extrude(amount=x1 - x0)
        if corner_r > 0.0:
            # Fillet the 4 vertical outer edges along Z
            v_edges = bp.edges().filter_by(Axis.Z)
            if v_edges:
                fillet(v_edges, radius=corner_r)
    return bp.part


def make_rounded_rect_cutter_x(
    x_min: float,
    x_max: float,
    cy: float,
    cz: float,
    wy: float,
    hz: float,
    r: float,
) -> Any:
    """Create a rounded-rectangle cutter extruded along +X (for right/left wall cutouts)."""
    yz_plane = Plane(
        origin=Vector(x_min, cy, cz),
        x_dir=Vector(0.0, 1.0, 0.0),
        z_dir=Vector(1.0, 0.0, 0.0),
    )
    r_clamped = min(r, 0.45 * min(wy, hz))
    with BuildPart() as bp:
        with BuildSketch(yz_plane):
            from build123d import RectangleRounded

            RectangleRounded(wy, hz, radius=r_clamped)
        extrude(amount=x_max - x_min)
    return bp.part


def make_rounded_rect_cutter_y(
    y_min: float,
    y_max: float,
    cx: float,
    cz: float,
    wx: float,
    hz: float,
    r: float,
) -> Any:
    """Create a rounded-rectangle cutter extruded along +Y (for front/rear wall cutouts)."""
    xz_plane = Plane(
        origin=Vector(cx, y_min, cz),
        x_dir=Vector(1.0, 0.0, 0.0),
        z_dir=Vector(0.0, 1.0, 0.0),
    )
    r_clamped = min(r, 0.45 * min(wx, hz))
    with BuildPart() as bp:
        with BuildSketch(xz_plane):
            from build123d import RectangleRounded

            RectangleRounded(wx, hz, radius=r_clamped)
        extrude(amount=y_max - y_min)
    return bp.part


def make_diamond_vent_cutter_x(
    x_min: float,
    x_max: float,
    cy: float,
    cz: float,
    width: float,
    height: float,
) -> Any:
    """Vertical ventilation slot with 45-deg diamond peaks (<45 deg overhang, FDM support-free)."""
    hw = width / 2.0
    hh = height / 2.0
    tip = min(hw, hh * 0.45)  # 45-deg roof & floor peaks
    pts = [
        (0.0, -hh),
        (hw, -hh + tip),
        (hw, hh - tip),
        (0.0, hh),
        (-hw, hh - tip),
        (-hw, -hh + tip),
        (0.0, -hh),
    ]
    yz_plane = Plane(
        origin=Vector(x_min, cy, cz),
        x_dir=Vector(0.0, 1.0, 0.0),
        z_dir=Vector(1.0, 0.0, 0.0),
    )
    with BuildPart() as bp:
        with BuildSketch(yz_plane):
            with BuildLine():
                Polyline(*pts)
            make_face()
        extrude(amount=x_max - x_min)
    return bp.part


def make_diamond_vent_cutter_y(
    y_min: float,
    y_max: float,
    cx: float,
    cz: float,
    width: float,
    height: float,
) -> Any:
    """Vertical ventilation slot along Y wall with 45-deg diamond peaks (<45 deg overhang)."""
    hw = width / 2.0
    hh = height / 2.0
    tip = min(hw, hh * 0.45)
    pts = [
        (0.0, -hh),
        (hw, -hh + tip),
        (hw, hh - tip),
        (0.0, hh),
        (-hw, hh - tip),
        (-hw, -hh + tip),
        (0.0, -hh),
    ]
    xz_plane = Plane(
        origin=Vector(cx, y_min, cz),
        x_dir=Vector(1.0, 0.0, 0.0),
        z_dir=Vector(0.0, 1.0, 0.0),
    )
    with BuildPart() as bp:
        with BuildSketch(xz_plane):
            with BuildLine():
                Polyline(*pts)
            make_face()
        extrude(amount=y_max - y_min)
    return bp.part
