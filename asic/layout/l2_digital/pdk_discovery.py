#!/usr/bin/env python3
"""Dynamic PDK and open-source EDA tool discovery for L2 SKY130 digital macros.

Strictly zero hardcoded user home paths and strictly zero auto-layout tools.
Allowed tools: Yosys, Magic, Netgen, KLayout, OpenSTA.
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

os.environ["PYTHONDONTWRITEBYTECODE"] = "1"


@dataclass(frozen=True)
class ToolAndPdkEnv:
    repo_root: Path
    pdk_root: Path
    pdk_name: str
    sky130_dir: Path
    magic_rc: Path
    magic_tech: Path
    netgen_setup: Path
    klayout_drc: Path
    stdcell_lef: Path
    stdcell_gds: Path
    stdcell_lib_tt: Path
    stdcell_lib_ss: Path
    stdcell_lib_ff: Path
    yosys_bin: Path
    magic_bin: Path
    netgen_bin: Path
    klayout_bin: Path
    klayout_is_native: bool
    sta_bin: Path


def _first_existing_dir(candidates: list[Optional[Path]]) -> Optional[Path]:
    for c in candidates:
        if c is not None and c.is_dir():
            return c.resolve()
    return None


def _first_existing_file(candidates: list[Optional[Path]]) -> Optional[Path]:
    for c in candidates:
        if c is not None and c.is_file():
            return c.resolve()
    return None


def _first_executable(env_key: str, cmd_name: str, extra_paths: list[Path]) -> Path:
    env_val = os.environ.get(env_key)
    if env_val:
        p = Path(env_val).expanduser()
        if p.is_file() and os.access(p, os.X_OK):
            return p.resolve()
    for p in extra_paths:
        if p.is_file() and os.access(p, os.X_OK):
            return p.resolve()
    found = shutil.which(cmd_name)
    if found:
        return Path(found).resolve()
    raise FileNotFoundError(f"Required executable '{cmd_name}' not found (checked ${env_key}, PATH, and standard dirs).")


def _is_native_klayout(klayout_bin: Path) -> bool:
    try:
        head = klayout_bin.read_bytes()[:256]
        if b"klayout.db Python API" in head or head.startswith(b"#!"):
            return False
        return True
    except OSError:
        return False


def discover_env() -> ToolAndPdkEnv:
    repo_root = Path(__file__).resolve().parents[3]
    home = Path.home()
    openroad_env = os.environ.get("OPENROAD_ROOT")
    openroad_root = Path(openroad_env).expanduser() if openroad_env else (home / "Documents" / "OpenROAD")

    pdk_name = os.environ.get("PDK", "sky130A")
    pdk_candidates: list[Optional[Path]] = []
    if os.environ.get("PDK_ROOT"):
        pdk_candidates.append(Path(os.environ["PDK_ROOT"]).expanduser())
    pdk_candidates.extend(
        [
            home / ".volare",
            home / ".ciel",
            Path("/usr/local/share/pdk"),
            Path("/opt/pdk"),
        ]
    )

    pdk_root = None
    for cand in pdk_candidates:
        if cand is not None and (cand / pdk_name / "libs.ref" / "sky130_fd_sc_hd").is_dir():
            pdk_root = cand.resolve()
            break
    if pdk_root is None:
        raise FileNotFoundError(
            f"Could not locate {pdk_name}/libs.ref/sky130_fd_sc_hd under $PDK_ROOT or $HOME/.volare."
        )

    sky130_dir = pdk_root / pdk_name
    magic_rc = _first_existing_file(
        [
            Path(os.environ["MAGIC_RC"]).expanduser() if os.environ.get("MAGIC_RC") else None,
            sky130_dir / "libs.tech" / "magic" / f"{pdk_name}.magicrc",
        ]
    )
    magic_tech = _first_existing_file(
        [
            Path(os.environ["MAGIC_TECH"]).expanduser() if os.environ.get("MAGIC_TECH") else None,
            sky130_dir / "libs.tech" / "magic" / f"{pdk_name}.tech",
        ]
    )
    netgen_setup = _first_existing_file(
        [
            Path(os.environ["NETGEN_SETUP"]).expanduser() if os.environ.get("NETGEN_SETUP") else None,
            sky130_dir / "libs.tech" / "netgen" / f"{pdk_name}_setup.tcl",
        ]
    )
    klayout_drc = _first_existing_file(
        [
            Path(os.environ["KLAYOUT_DRC"]).expanduser() if os.environ.get("KLAYOUT_DRC") else None,
            sky130_dir / "libs.tech" / "klayout" / "drc" / f"{pdk_name}_mr.drc",
            openroad_root / "open_pdks" / "sky130" / "klayout" / "sky130.lydrc",
        ]
    )
    stdcell_root = sky130_dir / "libs.ref" / "sky130_fd_sc_hd"
    stdcell_lef = _first_existing_file([stdcell_root / "lef" / "sky130_fd_sc_hd.lef"])
    stdcell_gds = _first_existing_file([stdcell_root / "gds" / "sky130_fd_sc_hd.gds"])
    stdcell_lib_tt = _first_existing_file(
        [
            Path(os.environ["SKY130_LIB"]).expanduser() if os.environ.get("SKY130_LIB") else None,
            stdcell_root / "lib" / "sky130_fd_sc_hd__tt_025C_1v80.lib",
            openroad_root / "ORFS_Source" / "flow" / "platforms" / "sky130hd" / "lib" / "sky130_fd_sc_hd__tt_025C_1v80.lib",
        ]
    )
    stdcell_lib_ss = _first_existing_file(
        [
            Path(os.environ["SKY130_LIB_SS"]).expanduser() if os.environ.get("SKY130_LIB_SS") else None,
            stdcell_root / "lib" / "sky130_fd_sc_hd__ss_n40C_1v40.lib",
            openroad_root / "ORFS_Source" / "flow" / "platforms" / "sky130hd" / "lib" / "sky130_fd_sc_hd__ss_n40C_1v40.lib",
        ]
    )
    stdcell_lib_ff = _first_existing_file(
        [
            Path(os.environ["SKY130_LIB_FF"]).expanduser() if os.environ.get("SKY130_LIB_FF") else None,
            stdcell_root / "lib" / "sky130_fd_sc_hd__ff_n40C_1v95.lib",
            openroad_root / "ORFS_Source" / "flow" / "platforms" / "sky130hd" / "lib" / "sky130_fd_sc_hd__ff_n40C_1v95.lib",
        ]
    )

    for label, val in [
        ("magic_rc", magic_rc),
        ("magic_tech", magic_tech),
        ("netgen_setup", netgen_setup),
        ("klayout_drc", klayout_drc),
        ("stdcell_lef", stdcell_lef),
        ("stdcell_gds", stdcell_gds),
        ("stdcell_lib_tt", stdcell_lib_tt),
        ("stdcell_lib_ss", stdcell_lib_ss),
        ("stdcell_lib_ff", stdcell_lib_ff),
    ]:
        if val is None:
            raise FileNotFoundError(f"Missing required SKY130 PDK asset: {label}")

    yosys_bin = _first_executable("YOSYS_BIN", "yosys", [Path("/opt/homebrew/bin/yosys"), Path("/usr/local/bin/yosys")])
    magic_bin = _first_executable(
        "MAGIC_BIN",
        "magic",
        [
            openroad_root / "tools" / "install" / "magic" / "bin" / "magic",
            Path("/opt/homebrew/bin/magic"),
            Path("/usr/local/bin/magic"),
        ],
    )
    netgen_bin = _first_executable(
        "NETGEN_BIN",
        "netgen",
        [
            home / ".local" / "bin" / "netgen",
            Path("/opt/homebrew/bin/netgen"),
            Path("/usr/local/bin/netgen"),
        ],
    )
    # Prefer native KLayout app binary so sky130A_mr.drc Ruby DRC executes natively
    klayout_candidates = [
        Path("/Applications/klayout.app/Contents/MacOS/klayout"),
        Path("/usr/bin/klayout"),
        Path("/usr/local/bin/klayout"),
    ]
    klayout_bin = _first_executable("KLAYOUT_BIN", "klayout", klayout_candidates)
    sta_bin = _first_executable(
        "OPENSTA_BIN",
        "sta",
        [
            openroad_root / "ORFS_Source" / "tools" / "install" / "OpenROAD" / "bin" / "sta",
            Path("/opt/homebrew/bin/sta"),
            Path("/usr/local/bin/sta"),
        ],
    )

    return ToolAndPdkEnv(
        repo_root=repo_root,
        pdk_root=pdk_root,
        pdk_name=pdk_name,
        sky130_dir=sky130_dir,
        magic_rc=magic_rc,
        magic_tech=magic_tech,
        netgen_setup=netgen_setup,
        klayout_drc=klayout_drc,
        stdcell_lef=stdcell_lef,
        stdcell_gds=stdcell_gds,
        stdcell_lib_tt=stdcell_lib_tt,
        stdcell_lib_ss=stdcell_lib_ss,
        stdcell_lib_ff=stdcell_lib_ff,
        yosys_bin=yosys_bin,
        magic_bin=magic_bin,
        netgen_bin=netgen_bin,
        klayout_bin=klayout_bin,
        klayout_is_native=_is_native_klayout(klayout_bin),
        sta_bin=sta_bin,
    )
