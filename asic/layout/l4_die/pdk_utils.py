#!/usr/bin/env python3
"""pdk_utils.py — Dynamic SKY130A toolchain, PDK, and OpenRAM discovery for Layer L4.

Policy: HUMAN_MANUAL_ONLY_NO_AUTO_LAYOUT. Zero hardcoded user-home paths anywhere.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Dict, Optional

REPO_ROOT = Path(__file__).resolve().parents[3]
OPENRAM_MACRO_NAME = "sky130_sram_1rw1r_64x256_8"


def _is_klayout_python_wrapper(path: Path) -> bool:
    try:
        head = path.read_text(encoding="utf-8", errors="ignore")[:400]
        return "klayout.db Python API" in head or head.startswith("#!/usr/bin/env python")
    except OSError:
        return False


def discover_sky130_env() -> Dict[str, Optional[Path]]:
    """Dynamically discover PDK_ROOT, OPENROAD_ROOT, Magic, Netgen, native KLayout, and OpenRAM."""
    home = Path.home()
    openroad_root = Path(os.environ.get("OPENROAD_ROOT") or (home / "Documents" / "OpenROAD"))

    pdk_root: Optional[Path] = None
    for cand in [
        os.environ.get("PDK_ROOT", ""),
        str(home / ".volare"),
        str(openroad_root / "open_pdks"),
    ]:
        if cand and (Path(cand) / "sky130A" / "libs.tech").is_dir():
            pdk_root = Path(cand)
            break

    magic_bin: Optional[Path] = None
    for cand in [
        os.environ.get("MAGIC_BIN", ""),
        str(openroad_root / "tools" / "install" / "magic" / "bin" / "magic"),
        shutil.which("magic") or "",
        str(home / ".local" / "bin" / "magic"),
        "/opt/homebrew/bin/magic",
        "/usr/local/bin/magic",
    ]:
        if cand and Path(cand).is_file() and os.access(cand, os.X_OK):
            magic_bin = Path(cand)
            break

    netgen_bin: Optional[Path] = None
    for cand in [
        os.environ.get("NETGEN_BIN", ""),
        shutil.which("netgen") or "",
        str(home / ".local" / "bin" / "netgen"),
        str(openroad_root / "tools" / "install" / "netgen" / "bin" / "netgen"),
        "/opt/homebrew/bin/netgen",
        "/usr/local/bin/netgen",
    ]:
        if cand and Path(cand).is_file() and os.access(cand, os.X_OK):
            netgen_bin = Path(cand)
            break

    klayout_bin: Optional[Path] = None
    klayout_native = False
    for cand in [
        os.environ.get("KLAYOUT_BIN", ""),
        "/Applications/klayout.app/Contents/MacOS/klayout",
        shutil.which("klayout") or "",
        str(home / ".local" / "bin" / "klayout"),
        str(openroad_root / "Sky130_Workspace" / "bin" / "klayout"),
    ]:
        if cand and Path(cand).is_file() and os.access(cand, os.X_OK):
            p = Path(cand)
            if not _is_klayout_python_wrapper(p):
                klayout_bin = p
                klayout_native = True
                break
            if klayout_bin is None:
                klayout_bin = p

    openram_dir: Optional[Path] = None
    for cand in [
        os.environ.get("OPENRAM_SRAM_DIR", ""),
        str(openroad_root / "ORFS_Source" / "flow" / "platforms" / "sky130ram" / OPENRAM_MACRO_NAME),
        str(home / "Documents" / "OpenROAD" / "ORFS_Source" / "flow" / "platforms" / "sky130ram" / OPENRAM_MACRO_NAME),
        str(pdk_root / "sky130A" / "libs.ref" / "sky130_sram_macros" / OPENRAM_MACRO_NAME) if pdk_root else "",
    ]:
        if cand and (Path(cand) / f"{OPENRAM_MACRO_NAME}.gds").is_file():
            openram_dir = Path(cand)
            break

    magic_rc = (
        Path(os.environ["MAGIC_RC"])
        if os.environ.get("MAGIC_RC")
        else (pdk_root / "sky130A" / "libs.tech" / "magic" / "sky130A.magicrc" if pdk_root else None)
    )
    klayout_drc = (
        Path(os.environ["KLAYOUT_DRC"])
        if os.environ.get("KLAYOUT_DRC")
        else (pdk_root / "sky130A" / "libs.tech" / "klayout" / "drc" / "sky130A_mr.drc" if pdk_root else None)
    )
    netgen_setup = (
        Path(os.environ["NETGEN_SETUP"])
        if os.environ.get("NETGEN_SETUP")
        else (pdk_root / "sky130A" / "libs.tech" / "netgen" / "sky130A_setup.tcl" if pdk_root else None)
    )

    return {
        "openroad_root": openroad_root,
        "pdk_root": pdk_root,
        "magic_bin": magic_bin,
        "netgen_bin": netgen_bin,
        "klayout_bin": klayout_bin,
        "klayout_native": Path("native") if klayout_native else None,
        "magic_rc": magic_rc,
        "klayout_drc": klayout_drc,
        "netgen_setup": netgen_setup,
        "openram_dir": openram_dir,
        "openram_gds": (openram_dir / f"{OPENRAM_MACRO_NAME}.gds") if openram_dir else None,
        "openram_lef": (openram_dir / f"{OPENRAM_MACRO_NAME}.lef") if openram_dir else None,
        "openram_lvs_sp": (openram_dir / f"{OPENRAM_MACRO_NAME}.lvs.sp") if openram_dir else None,
    }


def repo_relative(path: Path) -> str:
    """Return a clean repo-relative string path (never an absolute user-home path)."""
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.name
