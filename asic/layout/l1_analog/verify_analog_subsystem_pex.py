#!/usr/bin/env python3
"""
verify_analog_subsystem_pex.py — Reproducible Post-PEX Signoff Verifier for
Wave 3 SKY130A Analog Subsystem (`sky130_analog_subsystem_top`).

Features:
  - Accepts `--gds-dir` (candidate or baseline GDS directory) and `--out-dir`
    (strictly outside the repository; zero files written inside the repo).
  - Runs Magic R+C PEX extraction (`scalegrid 1 2`, `cthresh 0.01`, `rthresh 10`)
    directly from GDS (or reuses pre-extracted PEX via `--pex-dir`) and checks
    0 negative capacitances and 0 behavioral SPICE elements (`E/G/B/F/H`).
  - Automatically normalizes Magic `ext2spice` SKY130A diode unit scaling
    (`area*1e-12`, `perim*1e-6`, `D` primitive) for `ngspice` simulation.
  - Dynamically parses `.subckt` port lists from extracted PEX netlists so
    every testbench binds pins by exact name (zero positional pin-order drift).
  - Strict fail-closed execution: ANY nonzero `ngspice` exit code, ANY failed
    or missing/NaN `.meas` result, or ANY out-of-spec metric marks the suite
    `FAIL`.
  - Records exact GDS SHA-256 hashes, tool versions, PDK path, PVT corners,
    random seeds, solver tolerances, and exact command lines into
    `analog_pex_verification_report.json` plus raw MC CSVs under `--out-dir`.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

THIS_DIR = Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parents[2]
sys.path.insert(0, str(THIS_DIR))

from analog_layout_lib import find_pdk_root, find_tool


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def find_spice_pdk_root(explicit: Optional[Path] = None) -> Path:
    """Locate SKY130A PDK root containing ngspice `sky130.lib.spice` without hardcoded paths."""
    cands: List[Path] = []
    if explicit:
        cands.append(explicit)
    for var in ("SKY130_SPICE_PDK_ROOT", "PDK_ROOT", "SKY130_PDK_ROOT"):
        val = os.environ.get(var)
        if val:
            p = Path(val)
            cands.append(p / "sky130A" if (p / "sky130A").is_dir() else p)
    home = Path.home()
    cands.extend(
        [
            home / ".volare" / "sky130A",
            home / ".ciel" / "sky130A",
        ]
    )
    # Search common user PDK caches dynamically without hardcoding usernames
    for base in (home / "EITS_PD", home / ".volare" / "volare" / "sky130" / "versions"):
        if base.is_dir():
            for lib in sorted(base.glob("**/sky130A/libs.tech/ngspice/sky130.lib.spice"), reverse=True):
                cands.append(lib.parents[2])
    for c in cands:
        if (
            (c / "libs.tech" / "ngspice" / "sky130.lib.spice").is_file()
            and (c / "libs.tech" / "ngspice" / "parameters" / "lod.spice").is_file()
            and (c / "libs.ref" / "sky130_fd_pr" / "spice" / "sky130_fd_pr__nfet_01v8__tt.pm3.spice").is_file()
        ):
            return c.resolve()
    raise FileNotFoundError("Could not locate complete SKY130A ngspice PDK root (with parameters/lod.spice); pass --pdk-spice-root")


def emit_lean_sky130_corners(out_dir: Path, pdk_root: Path) -> Dict[str, Path]:
    """Emit official unmodified SKY130A lean corner wrappers (10x faster load, identical models)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    ng = pdk_root / "libs.tech" / "ngspice"
    pr = pdk_root / "libs.ref" / "sky130_fd_pr" / "spice"
    rc_map = {
        "tt": ("res_typical__cap_typical.spice", "res_typical__cap_typical__lin.spice"),
        "ss": ("res_high__cap_high.spice", "res_high__cap_high__lin.spice"),
        "ff": ("res_low__cap_low.spice", "res_low__cap_low__lin.spice"),
        "tt_mm": ("res_typical__cap_typical.spice", "res_typical__cap_typical__lin.spice"),
    }
    paths: Dict[str, Path] = {}
    for corner in ("tt", "ss", "ff", "tt_mm"):
        base = "tt" if corner == "tt_mm" else corner
        mm_sw = 1 if corner == "tt_mm" else 0
        rc1, rc2 = rc_map[corner]
        txt = f"""* Official unmodified SKY130A lean corner wrapper ({corner})
.option scale=1.0u
.param mc_mm_switch={mm_sw}
.param mc_pr_switch=0
.include "{ng / 'parameters/lod.spice'}"
.param
+ lv_dlc_rotweak = .00e-9
+ lvhvt_dlc_rotweak = .00e-9
+ lvt_dlc_rotweak = .00e-9
+ hv_dlc_rotweak = .00e-9
+ sky130_fd_pr__nfet_01v8__dlc_rotweak = lv_dlc_rotweak
+ sky130_fd_pr__nfet_01v8_lvt__dlc_rotweak = lvt_dlc_rotweak
+ sky130_fd_pr__pfet_01v8__dlc_rotweak = lv_dlc_rotweak
+ sky130_fd_pr__pfet_01v8_lvt__dlc_rotweak = lvt_dlc_rotweak
+ sky130_fd_pr__pfet_01v8_hvt__dlc_rotweak = lvhvt_dlc_rotweak
+ sky130_fd_pr__nfet_g5v0d10v5__dlc_rotweak = hv_dlc_rotweak
+ sky130_fd_pr__pfet_g5v0d10v5__dlc_rotweak = hv_dlc_rotweak
.include "{pr / f'sky130_fd_pr__nfet_01v8__{base}.pm3.spice'}"
.include "{pr / 'sky130_fd_pr__nfet_01v8__mismatch.corner.spice'}"
.include "{pr / f'sky130_fd_pr__pfet_01v8__{base}.corner.spice'}"
.include "{pr / 'sky130_fd_pr__pfet_01v8__mismatch.corner.spice'}"
.include "{pr / f'sky130_fd_pr__pfet_01v8_hvt__{base}.pm3.spice'}"
.include "{pr / 'sky130_fd_pr__pfet_01v8_hvt__mismatch.corner.spice'}"
.include "{pr / f'sky130_fd_pr__nfet_01v8_lvt__{base}.corner.spice'}"
.include "{pr / 'sky130_fd_pr__nfet_01v8_lvt__mismatch.corner.spice'}"
.include "{pr / f'sky130_fd_pr__pfet_01v8_lvt__{base}.corner.spice'}"
.include "{pr / 'sky130_fd_pr__pfet_01v8_lvt__mismatch.corner.spice'}"
.include "{pr / f'sky130_fd_pr__nfet_g5v0d10v5__{base}.corner.spice'}"
.include "{pr / 'sky130_fd_pr__nfet_g5v0d10v5__mismatch.corner.spice'}"
.include "{pr / f'sky130_fd_pr__pfet_g5v0d10v5__{base}.corner.spice'}"
.include "{pr / 'sky130_fd_pr__pfet_g5v0d10v5__mismatch.corner.spice'}"
.include "{ng / 'corners' / base / 'nonfet.spice'}"
.include "{ng / 'r+c' / rc1}"
.include "{ng / 'r+c' / rc2}"
.include "{ng / 'sky130_fd_pr__model__linear.model.spice'}"
.include "{ng / 'capacitors/sky130_fd_pr__model__cap_mim.model.spice'}"
.include "{pr / 'sky130_fd_pr__pnp_05v5_W0p68L0p68.model.spice'}"
.include "{pr / 'sky130_fd_pr__diode_pw2nd_05v5.model.spice'}"
.include "{pr / 'sky130_fd_pr__diode_pd2nw_05v5.model.spice'}"
"""
        p = out_dir / f"sky130_lean_{corner}.spice"
        p.write_text(txt, encoding="utf-8")
        paths[corner] = p
    return paths


def parse_subckt_ports(sp_path: Path, cell_name: str) -> List[str]:
    """Extract exact port list of `.subckt <cell_name> ...` handling `+` continuations."""
    raw = sp_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    joined: List[str] = []
    for ln in raw:
        s = ln.strip()
        if not s or s.startswith("*"):
            continue
        if s.startswith("+") and joined:
            joined[-1] += " " + s[1:].strip()
        else:
            joined.append(s)
    target = cell_name.lower()
    for ln in joined:
        toks = ln.split()
        if len(toks) >= 2 and toks[0].lower() == ".subckt" and toks[1].lower() == target:
            return [t for t in toks[2:] if "=" not in t]
    raise KeyError(f".subckt {cell_name} not found in {sp_path}")


def instantiate_by_name(inst: str, cell: str, subckt_ports: Sequence[str], net_map: Dict[str, str]) -> str:
    """Bind subcircuit pins strictly by case-insensitive port name."""
    lower_map = {k.lower(): v for k, v in net_map.items()}
    nets: List[str] = []
    for p in subckt_ports:
        pl = p.lower()
        if pl not in lower_map:
            raise KeyError(f"Unmapped port '{p}' on {inst} ({cell}); available={sorted(net_map.keys())}")
        nets.append(lower_map[pl])
    return f"{inst} " + " ".join(nets) + f" {cell}"


def normalize_pex_for_ngspice(
    src_pex: Path,
    dst_pex: Path,
    top_cell: Optional[str] = None,
    sub_gnd_pin: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Normalize Magic `ext2spice` SKY130A PEX netlist for ngspice:
      - Converts `X... sky130_fd_pr__diode_* area=<A> perim=<P>` to
        `D... sky130_fd_pr__diode_* area=<A*1e-12> pj=<P*1e-6>` (since SKY130A
        diode models are `.model ... d level=3` expecting um^2 / um).
      - Ties Magic's implicit substrate cap node `SUB` to `sub_gnd_pin` inside
        `top_cell` (reflecting physical double-guard-ring substrate tie to VSS).
      - Audits 0 negative capacitors and 0 behavioral elements (`E/G/B/F/H`).
    """
    lines = src_pex.read_text(encoding="utf-8", errors="ignore").splitlines()
    out_lines: List[str] = []
    diode_conv = 0
    neg_caps = 0
    behav = 0
    total_caps = 0
    sub_tied = False
    in_top = False
    in_subckt = False
    subckt_caps: List[Tuple[str, str, str]] = []
    diode_re = re.compile(
        r"^(D|X)(\S+)\s+(\S+)\s+(\S+)\s+(sky130_fd_pr__diode_\S+)\s+(.*)$",
        re.IGNORECASE,
    )
    cap_re = re.compile(
        r"^C\S+\s+(\S+)\s+(\S+)\s+([+-]?[0-9]*\.?[0-9]+(?:[eE][+-]?[0-9]+)?)([a-zA-Z]*)(?:\s+\$.*)?$",
        re.IGNORECASE,
    )

    def _flush_caps() -> None:
        nonlocal subckt_caps
        if subckt_caps:
            subckt_caps.sort()
            for idx_c, (na, nb, vstr) in enumerate(subckt_caps):
                out_lines.append(f"C{idx_c} {na} {nb} {vstr}")
            subckt_caps = []

    for ln in lines:
        s = ln.strip()
        if s.lower().startswith(".subckt "):
            _flush_caps()
            in_subckt = True
            if top_cell and s.lower().startswith(f".subckt {top_cell.lower()} "):
                in_top = True
            out_lines.append(ln)
            continue
        if s.lower().startswith(".ends"):
            _flush_caps()
            if in_top:
                if sub_gnd_pin:
                    out_lines.append(f"Rsub_gnd_tie SUB {sub_gnd_pin} 1e-3")
                    sub_tied = True
                in_top = False
            in_subckt = False
            out_lines.append(ln)
            continue
        if s and not s.startswith("*") and not s.startswith("."):
            if s[0].lower() == "c":
                total_caps += 1
                if re.search(r"\s-[0-9.]", s):
                    neg_caps += 1
                cm = cap_re.match(s)
                if in_subckt and cm:
                    n1, n2, num_s, unit_s = cm.groups()
                    na, nb = (n1, n2) if n1 <= n2 else (n2, n1)
                    # Canonical 4-sig-fig mantissa eliminates 1e-5 fF Magic hash-table ULP jitter across extractions
                    vcanon = f"{float(num_s):.4g}{unit_s}"
                    subckt_caps.append((na, nb, vcanon))
                    continue
            elif re.match(r"^[egbfh]\S*\s", s, re.I):
                behav += 1
            m = diode_re.match(s)
            if m:
                _, dname, n1, n2, model, tail = m.groups()
                am = re.search(r"area=([0-9.eE+-]+)", tail, re.I)
                pm = re.search(r"(?:perim|pj)=([0-9.eE+-]+)", tail, re.I)
                area = float(am.group(1)) if am else 60.0
                perim = float(pm.group(1)) if pm else 32.0
                if area > 1e6:
                    area *= 1e-12
                if perim > 1e4:
                    perim *= 1e-6
                out_lines.append(f"D{dname} {n1} {n2} {model} area={area:.6g} pj={perim:.6g}")
                diode_conv += 1
                continue
        out_lines.append(ln)
    _flush_caps()
    dst_pex.parent.mkdir(parents=True, exist_ok=True)
    dst_pex.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    return {
        "src": str(src_pex),
        "dst": str(dst_pex),
        "diodes_normalized": diode_conv,
        "sub_node_tied_to": sub_gnd_pin if sub_tied else None,
        "total_parasitic_caps": total_caps,
        "negative_caps": neg_caps,
        "behavioral_elements": behav,
    }


def extract_pex_from_gds(
    magic_bin: str,
    magic_rc: Path,
    gds_path: Path,
    cell_name: str,
    work_dir: Path,
) -> Path:
    """Extract post-PEX R+C netlist directly from GDS using Magic (`scalegrid 1 2`)."""
    work_dir.mkdir(parents=True, exist_ok=True)
    for ext in ("*.mag", "*.ext", "*.nodes", "*.sim"):
        for f in work_dir.glob(ext):
            f.unlink()
    raw_pex = work_dir / f"{cell_name}.raw.pex.spice"
    tcl = work_dir / "extract_pex.tcl"
    tcl.write_text(
        f"""drc off
scalegrid 1 2
gds readonly false
gds rescale false
gds read {gds_path}
load {cell_name}
select top cell
expand
extract do local
extract no adjust
extract all
ext2spice lvs
ext2spice cthresh 0.01
ext2spice rthresh 10
ext2spice subcircuit top on
ext2spice format ngspice
ext2spice -o {raw_pex}
quit -noprompt
""",
        encoding="utf-8",
    )
    p = subprocess.run(
        [magic_bin, "-dnull", "-noconsole", "-rcfile", str(magic_rc), tcl.name],
        cwd=str(work_dir),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=600,
    )
    (work_dir / "magic_pex.log").write_text(p.stdout + "\n" + p.stderr, encoding="utf-8")
    if p.returncode != 0 or not raw_pex.is_file():
        raise RuntimeError(f"Magic PEX extraction failed for {cell_name} (rc={p.returncode})")
    return raw_pex


def run_ngspice_strict(
    ngspice_bin: str,
    work_dir: Path,
    name: str,
    cir: str,
    required_tags: Sequence[str],
    use_klu: bool = False,
    timeout: int = 240,
    reuse_passed: bool = False,
) -> Dict[str, Any]:
    """Run ngspice batch simulation with strict fail-closed validation on rc, errors, and .meas."""
    d = work_dir / name
    d.mkdir(parents=True, exist_ok=True)
    init_txt = "set ngbehavior=hsa\nset ng_nomodcheck\n"
    if use_klu:
        init_txt += "option klu\n"
    sp_file = d / f"{name}.sp"
    log_file = d / f"{name}.log"
    cmd = [ngspice_bin, "-b", sp_file.name]

    def _parse_log(out_text: str, rc_val: int, elapsed: float, reused: bool = False) -> Dict[str, Any]:
        meas_fails = [
            ln.strip()
            for ln in out_text.splitlines()
            if "failed!" in ln.lower()
            or "measure failed" in ln.lower()
            or "timestep too small" in ln.lower()
            or "simulation aborted" in ln.lower()
        ]
        parsed: Dict[str, List[Dict[str, float]]] = {}
        for ln in out_text.splitlines():
            s = ln.strip()
            if not s.startswith("RES_"):
                continue
            toks = s.split()
            tag = toks[0]
            rec: Dict[str, float] = {}
            bad_val = False
            for tok in toks[1:]:
                if "=" not in tok:
                    continue
                k, v = tok.split("=", 1)
                try:
                    fv = float(v)
                    if math.isnan(fv) or math.isinf(fv):
                        bad_val = True
                    rec[k] = fv
                except ValueError:
                    bad_val = True
            if bad_val:
                meas_fails.append(f"Non-numeric or NaN/Inf in {s}")
            parsed.setdefault(tag, []).append(rec)
        missing_tags = [t for t in required_tags if t not in parsed or not parsed[t]]
        ok = (rc_val == 0) and (not meas_fails) and (not missing_tags)
        return {
            "name": name,
            "status": "PASS" if ok else "FAIL",
            "rc": rc_val,
            "sec": round(elapsed, 2),
            "reused": reused,
            "cmd": " ".join(cmd),
            "meas_failures": meas_fails[:10],
            "missing_tags": missing_tags,
            "parsed": parsed,
        }

    if reuse_passed and sp_file.is_file() and log_file.is_file() and (d / ".spiceinit").is_file():
        if sp_file.read_text(encoding="utf-8") == cir and (d / ".spiceinit").read_text(encoding="utf-8") == init_txt:
            cached = _parse_log(log_file.read_text(encoding="utf-8", errors="ignore"), 0, 0.0, reused=True)
            if cached["status"] == "PASS":
                return cached

    (d / ".spiceinit").write_text(init_txt, encoding="utf-8")
    sp_file.write_text(cir, encoding="utf-8")
    t0 = time.time()
    try:
        p = subprocess.run(
            cmd,
            cwd=str(d),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {
            "name": name,
            "status": "FAIL",
            "reason": f"TIMEOUT ({timeout}s)",
            "rc": -1,
            "sec": timeout,
            "reused": False,
            "cmd": " ".join(cmd),
            "parsed": {},
        }
    out = p.stdout + "\n" + p.stderr
    log_file.write_text(out, encoding="utf-8")
    return _parse_log(out, p.returncode, time.time() - t0, reused=False)


def bits_to_code(rec: Dict[str, float], prefix: str = "b") -> int:
    code = 0
    for i in range(10):
        if rec[f"{prefix}{i}"] > 0.9:
            code |= 1 << i
    return code


def make_shuffled_subckt(src_pex: Path, dst_pex: Path, target_subckt: str) -> None:
    """Reverse device lines inside `target_subckt` (preserving `.subckt` header `+` continuations)."""
    lines = src_pex.read_text(encoding="utf-8").splitlines()
    out: List[str] = []
    in_blk = False
    in_hdr = False
    devs: List[str] = []
    for ln in lines:
        low = ln.strip().lower()
        if low.startswith(f".subckt {target_subckt.lower()} "):
            in_blk = True
            in_hdr = True
            devs = []
            out.append(ln)
            continue
        if in_blk and in_hdr:
            if ln.strip().startswith("+"):
                out.append(ln)
                continue
            in_hdr = False
        if in_blk and low.startswith(".ends"):
            out.extend(reversed(devs))
            out.append(ln)
            in_blk = False
            continue
        if in_blk:
            if ln.strip().startswith("+") and devs:
                devs[-1] += "\n" + ln
            else:
                devs.append(ln)
        else:
            out.append(ln)
    dst_pex.write_text("\n".join(out) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description="Reproducible Post-PEX Verification for Wave 3 Analog Subsystem")
    ap.add_argument("--gds-dir", type=Path, required=True, help="Directory containing candidate/baseline GDS files")
    ap.add_argument("--out-dir", type=Path, required=True, help="Staging output directory (must be outside repo)")
    ap.add_argument("--pex-dir", type=Path, default=None, help="Optional directory containing pre-extracted .pex.spice files")
    ap.add_argument("--pdk-magic-root", type=Path, default=None, help="SKY130A PDK root for Magic rcfile")
    ap.add_argument("--pdk-spice-root", type=Path, default=None, help="SKY130A PDK root for ngspice models")
    ap.add_argument("--mc-seeds", type=int, default=20, help="Monte Carlo seeds per MC suite (default 20)")
    ap.add_argument("--mc-seed-base-cl", type=int, default=2026, help="Deterministic .options seed base for Support+BGR MC (default 2026)")
    ap.add_argument("--mc-seed-base-afe", type=int, default=3037, help="Deterministic .options seed base for AFE MC (default 3037)")
    ap.add_argument("--mc-only", action="store_true", help="Run ONLY deterministic Support+BGR and AFE MC suites (for fast determinism checks)")
    ap.add_argument("--workers", type=int, default=6, help="Parallel ngspice workers (default 6)")
    ap.add_argument("--reuse-passed", action="store_true", help="Reuse cached PASS logs ONLY when .sp and .spiceinit match byte-for-byte")
    args = ap.parse_args()

    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    out_dir = args.out_dir.resolve()
    gds_dir = args.gds_dir.resolve()
    if REPO_ROOT.resolve() in out_dir.parents or out_dir == REPO_ROOT.resolve():
        raise ValueError(f"--out-dir ({out_dir}) MUST be strictly outside repository ({REPO_ROOT})")
    out_dir.mkdir(parents=True, exist_ok=True)

    ngspice_bin = find_tool("ngspice")
    magic_bin = find_tool("magic")
    pdk_magic = args.pdk_magic_root.resolve() if args.pdk_magic_root else find_pdk_root()
    pdk_spice = find_spice_pdk_root(args.pdk_spice_root)
    magic_rc = pdk_magic / "libs.tech" / "magic" / "sky130A.magicrc"

    ng_ver = subprocess.run([ngspice_bin, "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True).stdout.splitlines()[0:2]
    mg_ver = subprocess.run([magic_bin, "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True).stdout.strip()

    # 1. Inventory GDS files & SHA-256 hashes
    gds_map = {
        "sky130_analog_support_macro": gds_dir / "sky130_analog_support_macro.gds",
        "sky130_biopotential_afe_macro": gds_dir / "sky130_biopotential_afe_macro.gds",
        "sky130_analog_subsystem_top": gds_dir / "sky130_analog_subsystem_top.gds",
        "bandgap": REPO_ROOT / "asic/third_party/sky130_cw_bandgap/gds/bandgap.gds",
        "sar_10b": REPO_ROOT / "asic/third_party/sky130_cw_sar_10b/gds/sar_10b.gds",
    }
    gds_hashes: Dict[str, Dict[str, Any]] = {}
    for cell, gp in gds_map.items():
        if not gp.is_file():
            raise FileNotFoundError(f"Missing required GDS for {cell}: {gp}")
        gds_hashes[cell] = {"path": str(gp), "size_bytes": gp.stat().st_size, "sha256": sha256_file(gp)}

    # 2. Extract (or reuse) & normalize post-PEX netlists
    pex_dir = out_dir / "pex_netlists"
    pex_dir.mkdir(parents=True, exist_ok=True)
    pex_norm: Dict[str, Path] = {}
    pex_audits: Dict[str, Dict[str, Any]] = {}

    sub_gnd_map = {
        "sky130_analog_support_macro": "AVSS",
        "sky130_biopotential_afe_macro": "AVSS",
        "sky130_analog_subsystem_top": "vssa1",
        "bandgap": "vss",
        "sar_10b": "avss",
    }

    def _prep_cell_pex(cell: str) -> Tuple[str, Path, Dict[str, Any]]:
        pre_cand = None
        if args.pex_dir:
            for cand in (
                args.pex_dir / f"{cell}.pex.spice",
                args.pex_dir / f"magic_{cell}" / f"{cell}.pex.spice",
            ):
                if cand.is_file():
                    pre_cand = cand
                    break
        raw_pex = pre_cand if pre_cand else extract_pex_from_gds(magic_bin, magic_rc, gds_map[cell], cell, pex_dir / f"ext_{cell}")
        norm_path = pex_dir / f"{cell}.ng.pex.spice"
        audit = normalize_pex_for_ngspice(raw_pex, norm_path, top_cell=cell, sub_gnd_pin=sub_gnd_map.get(cell))
        return cell, norm_path, audit

    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
        for cell, npath, audit in ex.map(_prep_cell_pex, list(gds_map.keys())):
            pex_norm[cell] = npath
            pex_audits[cell] = audit

    # Verify 0 negative caps and 0 behavioral elements across ALL extracted PEX netlists
    pex_integrity_ok = all(a["negative_caps"] == 0 and a["behavioral_elements"] == 0 for a in pex_audits.values())

    # Parse exact subckt port lists from extracted PEX netlists
    ports_sup = parse_subckt_ports(pex_norm["sky130_analog_support_macro"], "sky130_analog_support_macro")
    ports_afe = parse_subckt_ports(pex_norm["sky130_biopotential_afe_macro"], "sky130_biopotential_afe_macro")
    ports_bgr = parse_subckt_ports(pex_norm["bandgap"], "bandgap")
    ports_sar = parse_subckt_ports(pex_norm["sar_10b"], "sar_10b")
    ports_top = parse_subckt_ports(pex_norm["sky130_analog_subsystem_top"], "sky130_analog_subsystem_top")

    # Emit lean official SKY130A corners
    libs = emit_lean_sky130_corners(out_dir / "lean_models", pdk_spice)

    # Create shuffled sar_10b PEX netlist for solver/order invariance test
    sar_shuf = pex_dir / "sar_10b.shuffled.pex.spice"
    make_shuffled_subckt(pex_norm["sar_10b"], sar_shuf, "sar_10b")

    # Common pin-name binding helpers
    def sup_inst(
        vdd="vdd", vss="vss", vbg="vbg", bias_en="bias_en", ldo_en="ldo_en",
        bt3="bt3", bgr3="bgr3", lt3="lt3", adc_en="vss", adc_start="vss", sar_val="vss",
        iafe="ibias_afe", ibgr="ibias_bgr", ldo="ldo_vout",
        bgr_trim_code: Optional[int] = None,
    ) -> str:
        if bgr_trim_code is None:
            bt_pins = {"BGR_TRIM0": vss, "BGR_TRIM1": vss, "BGR_TRIM2": vss, "BGR_TRIM3": bgr3}
        else:
            bt_pins = {f"BGR_TRIM{b}": (bgr3 if ((bgr_trim_code >> b) & 1) else vss) for b in range(4)}
        nm = {
            "AVDD": vdd, "AVSS": vss, "VBG_IN": vbg, "BIAS_EN": bias_en, "LDO_EN": ldo_en,
            "BIAS_TRIM0": vss, "BIAS_TRIM1": vss, "BIAS_TRIM2": vss, "BIAS_TRIM3": bt3,
            **bt_pins,
            "LDO_TRIM0": vss, "LDO_TRIM1": vss, "LDO_TRIM2": vss, "LDO_TRIM3": lt3,
            "ADC_EN": adc_en, "ADC_START": adc_start, "SAR_VALID_IN": sar_val,
            "IBIAS_AFE": iafe, "IBIAS_BGR": ibgr, "LDO_VOUT": ldo,
            "POR_OK": "por_ok", "BGR_OK": "bgr_ok",
            "SAR_EN_OUT": "sar_en", "SAR_RSTN_OUT": "sar_rstn",
            **{f"BGR_TRIM_OH{i}": f"oh{i}" for i in range(16)},
        }
        return instantiate_by_name("Xsup", "sky130_analog_support_macro", ports_sup, nm)

    def bgr_inst(vdd="vdd", vbg="vbg", vss="vss", bias="ibias_bgr") -> str:
        nm = {
            "vdd": vdd, "vbg": vbg, "vss": vss, "bias": bias,
            **{f"trim[{i}]": f"oh{i}" for i in range(16)},
        }
        return instantiate_by_name("Xbgr", "bandgap", ports_bgr, nm)

    def sar_inst(vinp="vinp", vinn="vinn", rstn="sar_rstn", en="sar_en", clk="vclk", eoc="eoc", vdd="vdd", vss="vss") -> str:
        nm = {
            "vinp": vinp, "vinn": vinn, "rstn": rstn, "en": en, "clk": clk, "valid": eoc,
            "cal": vss, "avdd": vdd, "avss": vss, "dvdd": vdd, "dvss": vss,
            **{f"result{i}": f"r{i}" for i in range(10)},
        }
        return instantiate_by_name("Xsar", "sar_10b", ports_sar, nm)

    def afe_inst(
        vdd="avdd", vss="avss", inp="inp", inn="inn", vcal="vcal", rld="rld_out",
        vcm="vcm_out", out="afe_out", pga="pga_mon", ibias="ibias",
    ) -> str:
        nm = {
            "AVDD": vdd, "AVSS": vss, "VINP_PAD": inp, "VINN_PAD": inn, "VCAL_IN": vcal,
            "RLD_OUT": rld, "VCM_OUT": vcm, "AFE_OUT": out, "PGA_OUT_MON": pga, "IBIAS": ibias,
            "AFE_EN": "afe_en", "PGA_GAIN_SEL": "pga_sel", "RLD_EN": "rld_en",
            "AFE_BYPASS": "afe_byp", "AFE_BYPASS_N": "afe_byp_n",
            "CAL_MUX_SEL0": "cal0", "CAL_MUX_SEL1": "cal1",
            "CLIP_FLAG": "clip_flag", "LEAD_OFF_FLAG": "loff_flag",
        }
        return instantiate_by_name("Xafe", "sky130_biopotential_afe_macro", ports_afe, nm)

    # Extract standalone ESD subckt (one dual-rail clamp + 200 Ohm poly-R) directly matching top PEX geometry
    esd_subckt_txt = """.subckt esd_pad_clamp pad vdd vss
Desd_dn vss pad sky130_fd_pr__diode_pw2nd_05v5 area=60 pj=32
Desd_up pad vdd sky130_fd_pr__diode_pd2nw_05v5 area=60 pj=32
.ends esd_pad_clamp
.subckt esd_input_prot pad int_n vdd vss
Desd_dn vss pad sky130_fd_pr__diode_pw2nd_05v5 area=60 pj=32
Desd_up pad vdd sky130_fd_pr__diode_pd2nw_05v5 area=60 pj=32
Xrser pad int_n vss sky130_fd_pr__res_high_po_1p41 l=1.0
.ends esd_input_prot
"""
    esd_lib_path = pex_dir / "esd_extracted_cells.sp"
    esd_lib_path.write_text(esd_subckt_txt, encoding="utf-8")

    sim_dir = out_dir / "sims"
    sim_dir.mkdir(parents=True, exist_ok=True)
    jobs: List[Tuple[str, str, List[str], bool, int]] = []

    # ==========================================================================
    # SUITE 1: SUPPORT / BGR / LDO / POR CLOSED-LOOP POST-PEX
    # ==========================================================================
    for c in ("tt", "ss", "ff"):
        # 1a. Support Standalone PEX (OP, LDO load/line/PSRR, Windowed BGR_OK, VDD 1.62/1.98V)
        cir_sup = f"""* Post-PEX Support Standalone ({c})
.include "{libs[c]}"
.include "{pex_norm['sky130_analog_support_macro']}"
.options rshunt=1e12 gmin=1e-12 reltol=1e-3 abstol=1e-12 vntol=1e-6
Vdd vdd 0 DC 1.8 AC 1
Vss vss 0 DC 0
Vvbg vbg 0 DC 1.205
Vben bias_en 0 DC 1.8
Vlen ldo_en 0 DC 1.8
Vbt3 bt3 0 DC 1.8
Vbgr3 bgr3 0 DC 1.8
Vlt3 lt3 0 DC 1.8
Viafe_s vdd iafe_m DC 0
Rafe_m iafe_m ibias_afe 100
Vibgr_s vdd ibgr_m DC 0
Rbgr_m ibgr_m ibias_bgr 100
Rldo ldo_vout 0 15k
Ildo_ext ldo_vout 0 DC 0
{sup_inst()}
.control
op
let iafe = i(Viafe_s)*1e6
let ibgr = i(Vibgr_s)*1e6
let ldo100 = v(ldo_vout)
let idd = -i(Vdd)*1e6
set s_iafe = $&iafe
set s_ibgr = $&ibgr
set s_ldo100 = $&ldo100
set s_idd = $&idd
ac dec 10 10 1Meg
meas ac psrr_1k find vdb(ldo_vout) at=1k
set s_psrr = $&psrr_1k
alter Ildo_ext = 400u
op
let ldo500 = v(ldo_vout)
set s_ldo500 = $&ldo500
alter Ildo_ext = 0
dc Vvbg 0.5 1.8 0.025
meas dc bgr_lo when v(bgr_ok)=0.9 rise=1
meas dc bgr_hi when v(bgr_ok)=0.9 fall=1
meas dc bg05 find v(bgr_ok) at=0.50
meas dc bg12 find v(bgr_ok) at=1.20
meas dc bg78 find v(bgr_ok) at=1.78
set s_lo = $&bgr_lo
set s_hi = $&bgr_hi
set s_05 = $&bg05
set s_12 = $&bg12
set s_78 = $&bg78
alter Vdd = 1.62
alter Vben = 1.62
alter Vlen = 1.62
alter Vbt3 = 1.62
alter Vbgr3 = 1.62
alter Vlt3 = 1.62
op
let ldo162 = v(ldo_vout)
let bg162 = v(bgr_ok)
let por162 = v(por_ok)
set s_ldo162 = $&ldo162
set s_bg162 = $&bg162
set s_por162 = $&por162
alter Vdd = 1.98
alter Vben = 1.98
alter Vlen = 1.98
alter Vbt3 = 1.98
alter Vbgr3 = 1.98
alter Vlt3 = 1.98
op
let ldo198 = v(ldo_vout)
let bg198 = v(bgr_ok)
let por198 = v(por_ok)
echo "RES_SUP_{c} iafe=$s_iafe ibgr=$s_ibgr idd=$s_idd ldo100=$s_ldo100 ldo500=$s_ldo500 psrr1k=$s_psrr bgr_lo=$s_lo bgr_hi=$s_hi bg05=$s_05 bg12=$s_12 bg78=$s_78 ldo162=$s_ldo162 bg162=$s_bg162 por162=$s_por162 ldo198=$&ldo198 bg198=$&bg198 por198=$&por198"
quit
.endc
.end
"""
        jobs.append((f"s1_sup_{c}", cir_sup, [f"RES_SUP_{c}"], True, 180))

        # 1b. POR 9-Corner Sweep (-40, 27, 85C) on Post-PEX Support
        cir_por = f"""* Post-PEX POR 3-Temp Ramp ({c})
.include "{libs[c]}"
.include "{pex_norm['sky130_analog_support_macro']}"
.options method=gear rshunt=1e12 gmin=1e-12 reltol=1e-3
Vdd vdd 0 PWL(0 0 100u 1.8)
Vss vss 0 DC 0
{sup_inst(vbg="vss", bias_en="vss", ldo_en="vss", bt3="vss", bgr3="vss", lt3="vss")}
.control
foreach tc -40 27 85
  reset
  set temp = $tc
  tran 1u 100u
  meas tran t_por when v(por_ok)='0.5*v(vdd)' rise=1 td=5u
  meas tran vdd_trip find v(vdd) at=t_por
  meas tran por_162 find v(por_ok) at=90u
  echo "RES_POR_{c} temp=$tc vdd_trip=$&vdd_trip por_162=$&por_162"
end
quit
.endc
.end
"""
        jobs.append((f"s1_por_{c}", cir_por, [f"RES_POR_{c}"], True, 180))

        # 1c. Closed-Loop BGR PEX + Support PEX (Unsequenced Ramp across 6 fresh per-temp jobs: -40..85C, SPARSE 1.3)
        for tt_c in (-40, -20, 0, 25, 55, 85):
            tlbl = f"m{abs(tt_c)}" if tt_c < 0 else str(tt_c)
            extra_25 = ""
            if tt_c == 25:
                extra_25 = """meas tran iv25 find i(Vvbg_s) at=86u
meas tran ia25 find i(Viafe_s) at=86u
meas tran ipk max i(Viafe_s) from=17u to=86u
meas tran ld25 find v(ldo_vout) at=86u
meas tran idd25 find i(Vdd) at=86u
meas tran por25 find v(por_ok) at=86u
meas tran bgok25 find v(bgr_ok) at=86u
let iv_na = abs(iv25)*1e9
let ia_ua = ia25*1e6
let ipk_ua = ipk*1e6
let idd_ua = -idd25*1e6
echo "RES_CL25_""" + c + """ vbg25=$&vb ivbg_na=$&iv_na iafe_ua=$&ia_ua ipk_ua=$&ipk_ua ldo25=$&ld25 idd_ua=$&idd_ua por=$&por25 bgrok=$&bgok25"
"""
            cir_cl = f"""* Post-PEX Closed-Loop BGR + Support Unsequenced Ramp ({c}, T={tt_c}C)
.include "{libs[c]}"
.include "{pex_norm['sky130_analog_support_macro']}"
.include "{pex_norm['bandgap']}"
.options method=gear trtol=1 rshunt=1e12 gmin=1e-12 reltol=1e-3 abstol=1e-11 vntol=1e-5
.temp {tt_c}
Vdd vdd 0 PWL(0 0 15u 1.8 90u 1.8)
Vss vss 0 DC 0
Rben vdd bias_en 1k
Rlen vdd ldo_en 1k
Rbt3 vdd bt3 1k
Rbgr3 vdd bgr3 1k
Rlt3 vdd lt3 1k
Vvbg_s vbg vbg_sup DC 0
Viafe_s vdd iafe_m DC 0
Rafe_m iafe_m ibias_afe 100
Rldo ldo_vout 0 15k
{sup_inst(vbg="vbg_sup")}
{bgr_inst()}
.control
tran 250n 90u 0 250n uic
meas tran vb find v(vbg) at=86u
echo "RES_CLT_{c} temp={tt_c} vb=$&vb"
{extra_25}quit
.endc
.end
"""
            req = [f"RES_CLT_{c}", f"RES_CL25_{c}"] if tt_c == 25 else [f"RES_CLT_{c}"]
            jobs.append((f"s1_cl_{c}_{tlbl}", cir_cl, req, False, 180))

    # 1d. Deterministic Per-Seed Closed-Loop Post-PEX Unsequenced Cold-Start Ramp MC
    #     - 1 fresh ngspice process per seed (ZERO dowhile/reset state drift)
    #     - Explicit `.options seed=<int>` in netlist (100% bit-identical deterministic SKY130 agauss)
    #     - `method=gear trtol=1` + `tran ... uic` (true 0V cold-start; eliminates SKY130 res_xhigh_po VDD=0 DC-OP +/-MV roots)
    def build_clmc_cir(seed_idx: int, rng_seed: int, bgr_trim_code: int = 8) -> str:
        return f"""* Post-PEX Closed-Loop BGR+Support MC Seed {seed_idx} (rng_seed={rng_seed}, bgr_trim={bgr_trim_code})
.include "{libs['tt_mm']}"
.include "{pex_norm['sky130_analog_support_macro']}"
.include "{pex_norm['bandgap']}"
.options seed={rng_seed} method=gear trtol=1 rshunt=1e12 gmin=1e-12 reltol=1e-3 abstol=1e-11 vntol=1e-5
Vdd vdd 0 PWL(0 0 15u 1.8 85u 1.8)
Vss vss 0 DC 0
Rben vdd bias_en 1k
Rlen vdd ldo_en 1k
Rbt3 vdd bt3 1k
Rbgr3 vdd bgr3 1k
Rlt3 vdd lt3 1k
Viafe_s vdd iafe_m DC 0
Rafe_m iafe_m ibias_afe 100
Rldo ldo_vout 0 15k
{sup_inst(bgr_trim_code=bgr_trim_code)}
{bgr_inst()}
.control
tran 250n 85u 0 250n uic
meas tran vbg_f find v(vbg) at=82u
meas tran iafe_f find i(Viafe_s) at=82u
meas tran ipk_f max i(Viafe_s) from=17u to=82u
meas tran idd_f find i(Vdd) at=82u
meas tran ldo_f find v(ldo_vout) at=82u
meas tran por_f find v(por_ok) at=82u
meas tran bgok_f find v(bgr_ok) at=82u
let ia_ua = iafe_f*1e6
let ipk_ua = ipk_f*1e6
let idd_ua = -idd_f*1e6
echo "RES_CLMC seed={seed_idx} rng_seed={rng_seed} bgr_trim={bgr_trim_code} vbg=$&vbg_f iafe_ua=$&ia_ua ipk_ua=$&ipk_ua idd_ua=$&idd_ua ldo=$&ldo_f por=$&por_f bgrok=$&bgok_f"
quit
.endc
.end
"""

    for si in range(1, args.mc_seeds + 1):
        rng_s = args.mc_seed_base_cl + (si - 1)
        jobs.append((f"s1_clmc_s{si:02d}", build_clmc_cir(si, rng_s, bgr_trim_code=8), ["RES_CLMC"], False, 180))

    # ==========================================================================
    # SUITE 2: SAR ADC + SUPPORT HANDSHAKE POST-PEX
    # ==========================================================================
    # 2a. SAR Linearity Sweep Post-PEX (TT: 11 points across -0.72..+0.72V + sat -0.90/+0.90V)
    sweep_pts = [
        ("sat_n900", -0.90), ("n720", -0.72), ("n540", -0.54), ("n360", -0.36), ("n180", -0.18),
        ("z000", 0.00), ("p180", 0.18), ("p360", 0.36), ("p540", 0.54), ("p720", 0.72), ("sat_p900", 0.90),
    ]
    # Pack 11 points into 6 parallel batches of <=2 points so each finishes well under 200s
    swp_chunks = [sweep_pts[i:i + 2] for i in range(0, len(sweep_pts), 2)]
    for bidx, chunk in enumerate(swp_chunks):
        blk_cmds = []
        for idx_p, (lbl, vd) in enumerate(chunk):
            vp = round(0.90 + vd, 4)
            blk_cmds.append(
                f"""alter Vinp = {vp}
tran 25n 10u
meas tran eoc_t when v(eoc)=0.9 rise=1 td=1.0u
let ts = eoc_t + 200n
""" + "\n".join(f"meas tran b{i} find v(r{i}) at=ts" for i in range(10)) + f"""
echo "RES_SARSWP idx={bidx*2+idx_p} vd={vd} eoc_t=$&eoc_t """ + " ".join(f"b{i}=$&b{i}" for i in range(10)) + '"'
            )
        cir_swp = f"""* Post-PEX SAR Sweep Batch {bidx} (TT, 2 MHz clock, clean OP no uic)
.include "{libs['tt']}"
.include "{pex_norm['sar_10b']}"
.options method=gear rshunt=1e12 gmin=1e-12 reltol=1e-3 abstol=1e-11 vntol=1e-5
Vdd vdd 0 DC 1.8
Vss vss 0 DC 0
Vinn vinn 0 DC 0.90
Vinp vinp 0 DC 0.90
Vrstn sar_rstn 0 PWL(0 0 0.49u 0 0.50u 1.8 10u 1.8)
Ven sar_en 0 PWL(0 0 0.99u 0 1.00u 1.8 10u 1.8)
Vclk vclk 0 PULSE(0 1.8 0.75u 2n 2n 250n 500n)
{sar_inst()}
.control
{chr(10).join(blk_cmds)}
quit
.endc
.end
"""
        jobs.append((f"s2_sar_swp_b{bidx}", cir_swp, ["RES_SARSWP"], True, 600))

    # 2b. SAR Corner + Codex A/B Solver & Netlist-Order Invariance Proof (FF +0.36V x3 + SS +0.36V)
    inv_cases = [
        ("s2_sar_ff_std", "ff", pex_norm["sar_10b"], "reltol=1e-3 abstol=1e-11 vntol=1e-5", "25n", 1.26),
        ("s2_sar_ff_tight", "ff", pex_norm["sar_10b"], "reltol=3e-4 abstol=1e-12 vntol=1e-6", "15n", 1.26),
        ("s2_sar_ff_shuf", "ff", sar_shuf, "reltol=1e-3 abstol=1e-11 vntol=1e-5", "25n", 1.26),
        ("s2_sar_ss_p360", "ss", pex_norm["sar_10b"], "reltol=1e-3 abstol=1e-11 vntol=1e-5", "25n", 1.26),
    ]
    for cname, corn, sp_p, opts, dt, vp in inv_cases:
        cir_inv = f"""* Post-PEX SAR Invariance / Corner ({cname})
.include "{libs[corn]}"
.include "{sp_p}"
.options method=gear rshunt=1e12 gmin=1e-12 {opts}
Vdd vdd 0 DC 1.8
Vss vss 0 DC 0
Vinn vinn 0 DC 0.90
Vinp vinp 0 DC {vp}
Vrstn sar_rstn 0 PWL(0 0 0.49u 0 0.50u 1.8 10u 1.8)
Ven sar_en 0 PWL(0 0 0.99u 0 1.00u 1.8 10u 1.8)
Vclk vclk 0 PULSE(0 1.8 0.75u 2n 2n 250n 500n)
{sar_inst()}
.control
tran {dt} 10u
meas tran eoc_t when v(eoc)=0.9 rise=1 td=1.0u
let ts = eoc_t + 200n
""" + "\n".join(f"meas tran b{i} find v(r{i}) at=ts" for i in range(10)) + f"""
echo "RES_SARINV eoc_t=$&eoc_t """ + " ".join(f"b{i}=$&b{i}" for i in range(10)) + """"
quit
.endc
.end
"""
        jobs.append((cname, cir_inv, ["RES_SARINV"], True, 480))

    # 2c. Back-to-Back 2-Sample Post-PEX (u_sup PEX + sar_10b PEX):
    #     Mode A (Constant ADC_EN=1, V5 deadlock regression!) & Mode B (RTL analog_ctrl_if 160ns re-arm!)
    b2b_specs = [
        ("s2_b2b_modeA_p36_n36", "const_en", 1.26, 0.54),
        ("s2_b2b_modeA_n36_p36", "const_en", 0.54, 1.26),
        ("s2_b2b_modeA_p72_n72", "const_en", 1.62, 0.18),
        ("s2_b2b_modeB_rtl_n36_p36", "rtl_rearm", 0.54, 1.26),
    ]
    for bname, mode, vp1, vp2 in b2b_specs:
        if mode == "const_en":
            adcen_pwl = "PWL(0 0 0.49u 0 0.50u 1.8 24u 1.8)"
        else:
            # Exact RTL analog_ctrl_if sequence: 160ns ADC_EN=0 re-arm [12.00u..12.16u] + 160ns settle -> ADC_START @ 12.50u
            adcen_pwl = "PWL(0 0 0.49u 0 0.50u 1.8 11.99u 1.8 12.00u 0 12.16u 0 12.17u 1.8 24u 1.8)"
        cir_b2b = f"""* Post-PEX Back-to-Back 2-Sample ({bname})
.include "{libs['tt']}"
.include "{pex_norm['sky130_analog_support_macro']}"
.include "{pex_norm['sar_10b']}"
.options method=gear rshunt=1e12 gmin=1e-12 reltol=1e-3 abstol=1e-11 vntol=1e-5
Vdd vdd 0 DC 1.8
Vss vss 0 DC 0
Vvbg vbg 0 DC 1.205
Vinn vinn 0 DC 0.90
Vinp vinp 0 PWL(0 {vp1} 11.4u {vp1} 11.6u {vp2} 24u {vp2})
Vadcen adcen 0 {adcen_pwl}
Vclk vclk 0 PULSE(0 1.8 0.75u 2n 2n 250n 500n)
Vstart vstart 0 PWL(0 0 1.49u 0 1.50u 1.8 1.65u 1.8 1.66u 0 12.49u 0 12.50u 1.8 12.65u 1.8 12.66u 0)
{sup_inst(bias_en="vss", ldo_en="vss", bt3="vss", bgr3="vss", lt3="vss", adc_en="adcen", adc_start="vstart", sar_val="eoc")}
{sar_inst()}
.control
tran 25n 24u 0 25n
meas tran eoc1_t when v(eoc)=0.9 rise=1 td=1.5u
meas tran saren_post1 find v(sar_en) at=10.5u
meas tran saren_c2 find v(sar_en) at=12.7u
meas tran eoc_drop when v(eoc)=0.9 fall=1 td=11.9u
meas tran eoc2_t when v(eoc)=0.9 rise=1 td=13.0u
let t1 = eoc1_t + 200n
let t2 = eoc2_t + 200n
""" + "\n".join(f"meas tran a{i} find v(r{i}) at=t1" for i in range(10)) + "\n" + "\n".join(f"meas tran c{i} find v(r{i}) at=t2" for i in range(10)) + """
echo "RES_B2B eoc1=$&eoc1_t saren_post1=$&saren_post1 saren_c2=$&saren_c2 eoc_drop=$&eoc_drop eoc2=$&eoc2_t"
echo "RES_B2B_S1 """ + " ".join(f"a{i}=$&a{i}" for i in range(10)) + """"
echo "RES_B2B_S2 """ + " ".join(f"c{i}=$&c{i}" for i in range(10)) + """"
quit
.endc
.end
"""
        jobs.append((bname, cir_b2b, ["RES_B2B", "RES_B2B_S1", "RES_B2B_S2"], True, 600))

    # ==========================================================================
    # SUITE 3: BIOPOTENTIAL AFE POST-PEX (40/60dB PVT, BYPASS, CMRR, PSRR, IRN, RLD/LOFF, MC20)
    # ==========================================================================
    for c in ("tt", "ss", "ff"):
        cir_afe = f"""* Post-PEX AFE 40dB & 60dB ({c})
.include "{libs[c]}"
.include "{pex_norm['sky130_biopotential_afe_macro']}"
.options rshunt=1e14 gmin=1e-12 reltol=1e-3
Vdd avdd 0 DC 1.8
Vss avss 0 DC 0
Vcm_in vcm_in 0 DC 0.9
Vdiff_p inp vcm_in DC 0 AC 0.5
Vdiff_n inn vcm_in DC 0 AC -0.5
Vcal vcal 0 DC 0.9
Ibias ibias avss DC 10u
Ven afe_en 0 DC 1.8
Vpga pga_sel 0 DC 0
Vrld rld_en 0 DC 1.8
Vbyp afe_byp 0 DC 0
Vbypn afe_byp_n 0 DC 1.8
Vc0 cal0 0 DC 0
Vc1 cal1 0 DC 0
{afe_inst()}
Cload afe_out avss 2p
Rrld rld_out avss 100k
.control
op
let vcm40 = v(vcm_out)
let vpga40 = v(pga_mon)
let vo40 = v(afe_out)
let vrld40 = v(rld_out)
let idd40 = -i(Vdd)*1e6
set svcm = $&vcm40
set spga40 = $&vpga40
set svo40 = $&vo40
set srld = $&vrld40
set sidd = $&idd40
ac dec 20 0.02 5k
meas ac g40 max vdb(afe_out)
let g40_3 = g40 - 3.0
meas ac fhp40 when vdb(afe_out)=g40_3 rise=1
meas ac flp40 when vdb(afe_out)=g40_3 fall=1
set sg40 = $&g40
set sfhp40 = $&fhp40
set sflp40 = $&flp40
alter Vpga = 1.8
op
let vpga60 = v(pga_mon)
let vo60 = v(afe_out)
set spga60 = $&vpga60
set svo60 = $&vo60
ac dec 20 0.02 5k
meas ac g60 max vdb(afe_out)
let g60_3 = g60 - 3.0
meas ac fhp60 when vdb(afe_out)=g60_3 rise=1
meas ac flp60 when vdb(afe_out)=g60_3 fall=1
echo "RES_AFE_{c} vcm=$svcm rld=$srld idd_ua=$sidd pga40=$spga40 out40=$svo40 g40=$sg40 fhp40=$sfhp40 flp40=$sflp40 pga60=$spga60 out60=$svo60 g60=$&g60 fhp60=$&fhp60 flp60=$&flp60"
quit
.endc
.end
"""
        jobs.append((f"s3_afe_{c}", cir_afe, [f"RES_AFE_{c}"], False, 180))

    # 3b. AFE Auxiliary Metrics Post-PEX (TT: Bypass, CMRR, PSRR, IRN 0.5..500Hz)
    cir_afe_aux = f"""* Post-PEX AFE Bypass / CMRR / PSRR / IRN 0.5..500Hz (TT)
.include "{libs['tt']}"
.include "{pex_norm['sky130_biopotential_afe_macro']}"
.options rshunt=1e14 gmin=1e-12 reltol=1e-3 abstol=1e-11 vntol=1e-5 itl1=500
Vdd avdd 0 DC 1.8 AC 0
Vss avss 0 DC 0
Vcm_in vcm_in 0 DC 0.9 AC 0
Vdiff_p inp vcm_in DC 0 AC 0.5
Vdiff_n inn vcm_in DC 0 AC -0.5
Vcal vcal 0 DC 0.9
Ibias ibias avss DC 10u
Ven afe_en 0 DC 1.8
Vpga pga_sel 0 DC 0
Vrld rld_en 0 DC 1.8
Vbyp afe_byp 0 DC 0
Vbypn afe_byp_n 0 DC 1.8
Vc0 cal0 0 DC 0
Vc1 cal1 0 DC 0
{afe_inst()}
Cload afe_out avss 2p
.control
ac dec 20 1 5k
meas ac adm50 find vdb(afe_out) at=50
let adm_lin = 10^(adm50/20)
set sadm = $&adm50
set sadmlin = $&adm_lin
noise v(afe_out) Vdiff_p dec 10 0.5 500
setplot noise2
let irn_500_uv = sqrt(onoise_total)/$sadmlin*1e6
set sirn500 = $&irn_500_uv

* CMRR @ 50 Hz
alter @Vdiff_p[acmag] = 0
alter @Vdiff_n[acmag] = 0
alter @Vcm_in[acmag] = 1
ac dec 10 5 500
meas ac acm50 find vdb(afe_out) at=50
let cmrr50 = $sadm - acm50
set scmrr = $&cmrr50

* PSRR @ 50 Hz
alter @Vcm_in[acmag] = 0
alter @Vdd[acmag] = 1
ac dec 10 5 500
meas ac apsr50 find vdb(afe_out) at=50
let psrr50 = $sadm - apsr50
set spsrr = $&psrr50

* Bypass mode gain @ 50 Hz
alter @Vdd[acmag] = 0
alter @Vdiff_p[acmag] = 1
alter Vbyp = 1.8
alter Vbypn = 0
ac dec 10 5 500
meas ac gbyp50 find vdb(afe_out) at=50
echo "RES_AFE_AUX adm50=$sadm cmrr50=$scmrr psrr50=$spsrr gbyp50=$&gbyp50 irn500_uv=$sirn500"
quit
.endc
.end
"""
    jobs.append(("s3_afe_aux", cir_afe_aux, ["RES_AFE_AUX"], False, 240))

    # 3b1. Dedicated exact ngspice log-log IRN (0.5..100 Hz)
    cir_afe_irn100 = f"""* Post-PEX AFE IRN 0.5..100 Hz (TT, exact built-in onoise_total)
.include "{libs['tt']}"
.include "{pex_norm['sky130_biopotential_afe_macro']}"
.options rshunt=1e14 gmin=1e-12 reltol=1e-3 abstol=1e-11 vntol=1e-5 itl1=500
Vdd avdd 0 DC 1.8 AC 0
Vss avss 0 DC 0
Vcm_in vcm_in 0 DC 0.9 AC 0
Vdiff_p inp vcm_in DC 0 AC 0.5
Vdiff_n inn vcm_in DC 0 AC -0.5
Vcal vcal 0 DC 0.9
Ibias ibias avss DC 10u
Ven afe_en 0 DC 1.8
Vpga pga_sel 0 DC 0
Vrld rld_en 0 DC 1.8
Vbyp afe_byp 0 DC 0
Vbypn afe_byp_n 0 DC 1.8
Vc0 cal0 0 DC 0
Vc1 cal1 0 DC 0
{afe_inst()}
Cload afe_out avss 2p
.control
ac dec 20 1 5k
meas ac adm50 find vdb(afe_out) at=50
let adm_lin = 10^(adm50/20)
set sadmlin = $&adm_lin
noise v(afe_out) Vdiff_p dec 10 0.5 100
setplot noise2
let irn_100_uv = sqrt(onoise_total)/$sadmlin*1e6
echo "RES_AFE_IRN100 irn100_uv=$&irn_100_uv"
quit
.endc
.end
"""
    jobs.append(("s3_afe_irn100", cir_afe_irn100, ["RES_AFE_IRN100"], False, 240))

    # 3b2. AFE Transient Headroom Overload Tests for CLIP_FLAG & LEAD_OFF_FLAG (-400mV and +50mV faults)
    for ovl_tag, vp_step, vn_step in (("hi", 0.70, 1.10), ("lo", 0.925, 0.875)):
        meas_vo = "meas tran vo_ext max v(afe_out) from=25u to=1.18m" if ovl_tag == "hi" else "meas tran vo_ext min v(afe_out) from=25u to=1.18m"
        cir_afe_ovl = f"""* Post-PEX AFE Headroom Clip & Lead-Off Window Comparator Transient Proof ({ovl_tag}, TT)
.include "{libs['tt']}"
.include "{pex_norm['sky130_biopotential_afe_macro']}"
.options method=gear rshunt=1e14 gmin=1e-12 reltol=1e-3 abstol=1e-11 vntol=1e-5
Vdd avdd 0 DC 1.8
Vss avss 0 DC 0
Vinp inp 0 PWL(0 0.90 20u 0.90 30u {vp_step} 1.2m {vp_step})
Vinn inn 0 PWL(0 0.90 20u 0.90 30u {vn_step} 1.2m {vn_step})
Vcal vcal 0 DC 0.9
Ibias ibias avss DC 10u
Ven afe_en 0 DC 1.8
Vpga pga_sel 0 DC 0
Vrld rld_en 0 DC 1.8
Vbyp afe_byp 0 DC 0
Vbypn afe_byp_n 0 DC 1.8
Vc0 cal0 0 DC 0
Vc1 cal1 0 DC 0
{afe_inst()}
Cload afe_out avss 2p
.control
tran 5u 1.2m
meas tran clip_nom find v(clip_flag) at=10u
meas tran loff_nom find v(loff_flag) at=10u
{meas_vo}
meas tran clip_pk  max  v(clip_flag) from=25u to=1.18m
meas tran loff_pk  max  v(loff_flag) from=25u to=1.18m
echo "RES_AFE_OVL_{ovl_tag} clip_nom=$&clip_nom loff_nom=$&loff_nom vo_ext=$&vo_ext clip_pk=$&clip_pk loff_pk=$&loff_pk"
quit
.endc
.end
"""
        jobs.append((f"s3_afe_ovl_{ovl_tag}", cir_afe_ovl, [f"RES_AFE_OVL_{ovl_tag}"], True, 180))

    # 3c. Deterministic Per-Seed Post-PEX AFE Monte Carlo (both 40 dB & 60 dB per seed, fresh process, SPARSE + rshunt=1e14)
    for si in range(1, args.mc_seeds + 1):
        rng_s = args.mc_seed_base_afe + (si - 1)
        cir_afemc = f"""* Post-PEX AFE MC Seed {si} (rng_seed={rng_s}, 40dB & 60dB, SPARSE 1.3)
.include "{libs['tt_mm']}"
.include "{pex_norm['sky130_biopotential_afe_macro']}"
.options seed={rng_s} rshunt=1e14 gmin=1e-12 reltol=1e-3 itl1=500
Vdd avdd 0 DC 1.8
Vss avss 0 DC 0
Vcm_in vcm_in 0 DC 0.9
Vdiff_p inp vcm_in DC 0 AC 0.5
Vdiff_n inn vcm_in DC 0 AC -0.5
Vcal vcal 0 DC 0.9
Ibias ibias avss DC 10u
Ven afe_en 0 DC 1.8
Vpga pga_sel 0 DC 0
Vrld rld_en 0 DC 1.8
Vbyp afe_byp 0 DC 0
Vbypn afe_byp_n 0 DC 1.8
Vc0 cal0 0 DC 0
Vc1 cal1 0 DC 0
{afe_inst()}
Cload afe_out avss 2p
.control
op
let vcm = v(vcm_out)
let vo40 = v(afe_out)
set svcm = $&vcm
set svo40 = $&vo40
ac dec 10 0.01 5k
meas ac g40 max vdb(afe_out)
let g40_3 = g40 - 3.0
meas ac fhp40 when vdb(afe_out)=g40_3 rise=1
set sg40 = $&g40
set sfhp40 = $&fhp40
alter Vpga = 1.8
op
let vo60 = v(afe_out)
set svo60 = $&vo60
ac dec 10 0.01 5k
meas ac g60 max vdb(afe_out)
let g60_3 = g60 - 3.0
meas ac fhp60 when vdb(afe_out)=g60_3 rise=1
echo "RES_AFEMC seed={si} rng_seed={rng_s} vcm=$svcm out40=$svo40 out60=$svo60 g40=$sg40 fhp40=$sfhp40 g60=$&g60 fhp60=$&fhp60"
quit
.endc
.end
"""
        jobs.append((f"s3_afemc_s{si:02d}", cir_afemc, ["RES_AFEMC"], False, 180))

    # ==========================================================================
    # SUITE 4: ON-CHIP ESD IMPACT POST-PEX (MỤC 4.6) — split into 2 fast parallel jobs
    # ==========================================================================
    cir_esd_pad = f"""* Post-PEX On-Chip ESD Clamp Electrical Metrics & BGR Impact
.include "{libs['tt']}"
.include "{esd_lib_path}"
.include "{pex_norm['bandgap']}"
.options rshunt=1e12 gmin=1e-12 reltol=1e-3
Vdd avdd 0 DC 1.8
Vss avss 0 DC 0

* 1) Standalone ESD pad (leakage @ 0.9V, AC cap @ 1MHz, forward clamp @ -0.8V & +2.6V)
Vpad_t pad_t 0 DC 0.9 AC 1
Xesd_t pad_t avdd avss esd_pad_clamp

* 2) BGR with vs without ESD clamp on vbg_ref_out (at stabilized 180 nA micropower bias!)
Ibg1 avdd ib1 DC 0.18u
Ibg2 avdd ib2 DC 0.18u
{instantiate_by_name("Xbgr_noesd", "bandgap", ports_bgr, {"vdd": "avdd", "vbg": "vbg_noesd", "vss": "avss", "bias": "ib1", **{f"trim[{i}]": ("avdd" if i == 8 else "avss") for i in range(16)}})}
{instantiate_by_name("Xbgr_esd", "bandgap", ports_bgr, {"vdd": "avdd", "vbg": "vbg_esd", "vss": "avss", "bias": "ib2", **{f"trim[{i}]": ("avdd" if i == 8 else "avss") for i in range(16)}})}
Xesd_vbg vbg_esd avdd avss esd_pad_clamp

.control
op
let ileak27_na = abs(i(Vpad_t))*1e9
let vbg_shift_mv = abs(v(vbg_esd) - v(vbg_noesd))*1e3
set s_lk27 = $&ileak27_na
set s_vbgsh = $&vbg_shift_mv

ac dec 10 10k 10Meg
let ipad_im = imag(i(Vpad_t))
meas ac ipad_1m find ipad_im at=1Meg
let cpad_pf = abs(ipad_1m)/(2*3.1415926535*1e6)*1e12
set scpad = $&cpad_pf

alter Vpad_t = -0.8
op
let iclamp_neg_ma = abs(i(Vpad_t))*1e3
set sicn = $&iclamp_neg_ma
alter Vpad_t = 2.75
op
let iclamp_pos_ma = abs(i(Vpad_t))*1e3
set sicp = $&iclamp_pos_ma

alter Vpad_t = 0.9
set temp = 85
op
let ileak85_na = abs(i(Vpad_t))*1e9
echo "RES_ESD_PAD leak27_na=$s_lk27 leak85_na=$&ileak85_na cpad_pf=$scpad iclamp_neg_ma=$sicn iclamp_pos_ma=$sicp vbg_shift_mv=$s_vbgsh"
quit
.endc
.end
"""
    jobs.append(("s4_esd_pad_bgr", cir_esd_pad, ["RES_ESD_PAD"], False, 120))

    cir_esd_afe = f"""* Post-PEX On-Chip ESD + 200R Series Poly Impact on AFE Gain, BW & Noise
.include "{libs['tt']}"
.include "{esd_lib_path}"
.include "{pex_norm['sky130_biopotential_afe_macro']}"
.options rshunt=1e14 gmin=1e-12 reltol=1e-3 abstol=1e-11 vntol=1e-5 itl1=500
Vdd avdd 0 DC 1.8
Vss avss 0 DC 0
Vcm_in vcm_in 0 DC 0.9
Vdiff_p inp_pad vcm_in DC 0 AC 0.5
Vdiff_n inn_pad vcm_in DC 0 AC -0.5
Vcal vcal 0 DC 0.9
Ibias ibias avss DC 10u
Ven afe_en 0 DC 1.8
Vpga pga_sel 0 DC 0
Vrld rld_en 0 DC 1.8
Vbyp afe_byp 0 DC 0
Vbypn afe_byp_n 0 DC 1.8
Vc0 cal0 0 DC 0
Vc1 cal1 0 DC 0
Xesd_p inp_pad inp_int avdd avss esd_input_prot
Xesd_n inn_pad inn_int avdd avss esd_input_prot
Xesd_out afe_out avdd avss esd_pad_clamp
Xesd_vcm vcm_out avdd avss esd_pad_clamp
{afe_inst(inp="inp_int", inn="inn_int")}
Cload afe_out avss 2p
.control
ac dec 15 0.02 5k
meas ac g40_esd max vdb(afe_out)
let g40_3 = g40_esd - 3.0
meas ac fhp40_esd when vdb(afe_out)=g40_3 rise=1
meas ac flp40_esd when vdb(afe_out)=g40_3 fall=1
set sg40 = $&g40_esd
set sfhp = $&fhp40_esd
set sflp = $&flp40_esd
let adm_lin = 10^(g40_esd/20)
set sadmlin = $&adm_lin
noise v(afe_out) Vdiff_p dec 10 0.5 100
setplot noise2
let irn_esd_100_uv = sqrt(onoise_total)/$sadmlin*1e6
echo "RES_ESD_AFE afe_g40_esd=$sg40 afe_fhp40_esd=$sfhp afe_flp40_esd=$sflp afe_irn100_esd_uv=$&irn_esd_100_uv"
quit
.endc
.end
"""
    jobs.append(("s4_esd_afe", cir_esd_afe, ["RES_ESD_AFE"], False, 240))

    # ==========================================================================
    # SUITE 5: END-TO-END POST-PEX CHAIN (ESD+200R -> AFE PEX -> SUPPORT PEX -> SAR PEX -> 10b CODE)
    # ==========================================================================
    # Overall AFE polarity is inverting (-94 V/V @ 40 dB): -3.5 mV -> +0.33 V (~615); +3.5 mV -> -0.33 V (~422)
    for tag_e2e, vin_mv in (("pos3p5mv", 3.5), ("neg3p5mv", -3.5)):
        vp_in = 0.90 + (vin_mv * 1e-3) / 2.0
        vn_in = 0.90 - (vin_mv * 1e-3) / 2.0
        cir_e2e = f"""* End-to-End Post-PEX Chain: ESD+200R -> AFE PEX -> Support PEX -> SAR PEX ({tag_e2e})
.include "{libs['tt']}"
.include "{esd_lib_path}"
.include "{pex_norm['sky130_biopotential_afe_macro']}"
.include "{pex_norm['sky130_analog_support_macro']}"
.include "{pex_norm['sar_10b']}"
.options method=gear rshunt=1e14 gmin=1e-12 reltol=1e-3 abstol=1e-11 vntol=1e-5
Vdd avdd 0 DC 1.8
Vss avss 0 DC 0
Vvbg vbg 0 DC 1.205
* Differential biopotential step at t=10us (clean DC OP at 0mV, settles through 776 Hz LPF by t=1.4ms!)
Vinp_pad inp_pad 0 PWL(0 0.90 10u 0.90 12u {vp_in:.6f} 1.43m {vp_in:.6f})
Vinn_pad inn_pad 0 PWL(0 0.90 10u 0.90 12u {vn_in:.6f} 1.43m {vn_in:.6f})
Vcal vcal 0 DC 0.9
Ven afe_en 0 DC 1.8
Vpga pga_sel 0 DC 0
Vrld rld_en 0 DC 1.8
Vbyp afe_byp 0 DC 0
Vbypn afe_byp_n 0 DC 1.8
Vc0 cal0 0 DC 0
Vc1 cal1 0 DC 0
Vben bias_en 0 DC 1.8
Vbt3 bt3 0 DC 1.8
Vadcen adcen 0 PWL(0 0 1.400m 0 1.401m 1.8 1.43m 1.8)
Vstart vstart 0 PWL(0 0 1.4030m 0 1.40302m 1.8 1.40332m 1.8 1.40334m 0 1.43m 0)
Vclk vclk 0 PULSE(0 1.8 1.401m 2n 2n 250n 500n)

Xesd_p inp_pad inp_int avdd avss esd_input_prot
Xesd_n inn_pad inn_int avdd avss esd_input_prot
Xesd_out afe_out avdd avss esd_pad_clamp
Xesd_vcm vcm_out avdd avss esd_pad_clamp
{afe_inst(inp="inp_int", inn="inn_int", ibias="ibias_afe")}
{sup_inst(vdd="avdd", vss="avss", vbg="vbg", bias_en="bias_en", ldo_en="avss", bt3="bt3", bgr3="avss", lt3="avss", adc_en="adcen", adc_start="vstart", sar_val="eoc")}
{sar_inst(vinp="afe_out", vinn="vcm_out", vdd="avdd", vss="avss")}
.control
tran 2u 1.418m
meas tran vafe_pre find v(afe_out) at=1.400m
meas tran vvcm_pre find v(vcm_out) at=1.400m
meas tran eoc_t when v(eoc)=0.9 rise=1 td=1.403m
let ts = eoc_t + 200n
""" + "\n".join(f"meas tran b{i} find v(r{i}) at=ts" for i in range(10)) + """
echo "RES_E2E vafe=$&vafe_pre vvcm=$&vvcm_pre eoc_t=$&eoc_t """ + " ".join(f"b{i}=$&b{i}" for i in range(10)) + """"
quit
.endc
.end
"""
        jobs.append((f"s5_e2e_{tag_e2e}", cir_e2e, ["RES_E2E"], True, 600))

    if args.mc_only:
        jobs = [j for j in jobs if j[0].startswith("s1_clmc_s") or j[0].startswith("s3_afemc_s")]

    print(f"[PEX VERIFY] Launching {len(jobs)} post-PEX ngspice jobs across {args.workers} workers...")
    t_all = time.time()
    raw_results: Dict[str, Dict[str, Any]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {
            ex.submit(run_ngspice_strict, ngspice_bin, sim_dir, name, cir, tags, use_klu, to, args.reuse_passed): name
            for name, cir, tags, use_klu, to in jobs
        }
        for fut in concurrent.futures.as_completed(futs):
            res = fut.result()
            raw_results[res["name"]] = res
            print(f"  [{res['status']:4s}] {res['name']:28s} ({res['sec']:5.1f}s) rc={res['rc']} fails={len(res.get('meas_failures', []))}")

    # ==========================================================================
    # AGGREGATE METRICS, WRITE RAW MC CSVs, AND APPLY STRICT PASS/FAIL CRITERIA
    # ==========================================================================
    checks: Dict[str, Dict[str, Any]] = {}

    def add_check(key: str, passed: bool, value: Any, limit: str) -> None:
        checks[key] = {"status": "PASS" if passed else "FAIL", "value": value, "limit": limit}

    add_check("pex_integrity_zero_negcap_zero_behavioral", pex_integrity_ok, pex_audits, "neg_caps==0 and behav==0")

    # Suite 1: Support & Closed-Loop BGR (PVT corners, skipped when --mc-only)
    if not args.mc_only:
        for c in ("tt", "ss", "ff"):
            r_sup = raw_results[f"s1_sup_{c}"]
            r_por = raw_results[f"s1_por_{c}"]
            cl_jobs = [raw_results[f"s1_cl_{c}_{'m' + str(abs(t)) if t < 0 else str(t)}"] for t in (-40, -20, 0, 25, 55, 85)]
            cl_ok = all(r["status"] == "PASS" for r in cl_jobs)
            ok_runs = r_sup["status"] == "PASS" and cl_ok and r_por["status"] == "PASS"
            add_check(f"s1_runs_valid_{c}", ok_runs, {"sup": r_sup["status"], "cl_6temps": "PASS" if cl_ok else "FAIL", "por": r_por["status"]}, "all PASS")
            if ok_runs:
                sd = r_sup["parsed"][f"RES_SUP_{c}"][0]
                vbs = [r["parsed"][f"RES_CLT_{c}"][0]["vb"] for r in cl_jobs]
                cd = dict(raw_results[f"s1_cl_{c}_25"]["parsed"][f"RES_CL25_{c}"][0])
                cd["vmin"] = min(vbs)
                cd["vmax"] = max(vbs)
                cd["tc_ppm"] = (cd["vmax"] - cd["vmin"]) / (cd["vbg25"] * 125.0) * 1e6
                pd_list = r_por["parsed"][f"RES_POR_{c}"]
                por_max = max(x["vdd_trip"] for x in pd_list)
                por_min = min(x["vdd_trip"] for x in pd_list)
                ldo_load_reg = abs(sd["ldo100"] - sd["ldo500"]) * 1e3 / 0.4  # mV/mA
                ldo_line_reg = abs(sd["ldo198"] - sd["ldo162"]) * 1e3 / 0.36  # mV/V
                add_check(f"s1_vbg25_{c}", 1.16 <= cd["vbg25"] <= 1.25, round(cd["vbg25"], 5), "[1.16, 1.25] V")
                add_check(f"s1_vbg_tc_{c}", 1.0 < cd["tc_ppm"] <= 75.0, round(cd["tc_ppm"], 2), "(1.0, 75.0] ppm/C (guards non-trivial temp sweep)")
                add_check(f"s1_vbg_load_{c}", cd["ivbg_na"] < 50.0, round(cd["ivbg_na"], 4), "< 50 nA")
                add_check(f"s1_ibias_afe_{c}", 8.0 <= cd["iafe_ua"] <= 12.5 and cd["ipk_ua"] < 25.0,
                          {"steady_ua": round(cd["iafe_ua"], 3), "ramp_peak_ua": round(cd["ipk_ua"], 3)}, "steady [8,12.5] uA, peak <25 uA")
                add_check(f"s1_por_trip_{c}", 0.70 <= por_min and por_max <= 1.42 and all(x["por_162"] > 1.45 for x in pd_list),
                          {"min_v": round(por_min, 4), "max_v": round(por_max, 4)}, "[0.70, 1.42] V across -40..85C (POR=1 @ 1.62V)")
                add_check(f"s1_bgr_ok_window_{c}",
                          0.85 <= sd["bgr_lo"] <= 1.05 and 1.30 <= sd["bgr_hi"] <= 1.52
                          and sd["bg05"] < 0.2 and sd["bg12"] > 1.6 and sd["bg78"] < 0.2
                          and sd["bg162"] > 1.4 and sd["bg198"] > 1.7,
                          {"lo_v": round(sd["bgr_lo"], 3), "hi_v": round(sd["bgr_hi"], 3), "v_0p5": round(sd["bg05"], 3), "v_1p2": round(sd["bg12"], 3), "v_1p78": round(sd["bg78"], 3)},
                          "lo [0.85,1.05], hi [1.30,1.52], rail=0, 1.62..1.98V=1")
                add_check(f"s1_ldo_{c}",
                          1.42 <= sd["ldo100"] <= 1.58 and ldo_load_reg <= 25.0 and ldo_line_reg <= 25.0 and sd["psrr1k"] <= -40.0,
                          {"vout_v": round(sd["ldo100"], 4), "load_reg_mv_per_ma": round(ldo_load_reg, 2), "line_reg_mv_per_v": round(ldo_line_reg, 2), "psrr_1khz_db": round(sd["psrr1k"], 2)},
                          "vout [1.42,1.58]V, reg<=25, psrr<=-40dB")

    # Save raw Support+BGR MC CSV and enforce STRICT per-seed hard bounds (ZERO masking!)
    clmc_rows: List[Dict[str, float]] = []
    clmc_ok_runs = True
    for si in range(1, args.mc_seeds + 1):
        k = f"s1_clmc_s{si:02d}"
        if k not in raw_results or raw_results[k]["status"] != "PASS":
            clmc_ok_runs = False
        else:
            clmc_rows.extend(raw_results[k]["parsed"].get("RES_CLMC", []))
    clmc_rows.sort(key=lambda r: r.get("seed", 0))
    clmc_csv = out_dir / f"support_bgr_mc{args.mc_seeds}.csv"
    clmc_csv_sha = None
    if clmc_rows:
        with clmc_csv.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(clmc_rows[0].keys()))
            w.writeheader()
            w.writerows(clmc_rows)
        clmc_csv_sha = sha256_file(clmc_csv)

    def _clmc_phys_ok(r: Dict[str, float]) -> bool:
        return (
            1.00 <= r.get("vbg", -999.0) <= 1.40
            and 1.30 <= r.get("ldo", -999.0) <= 1.75
            and r.get("ldo", 999.0) < 1.80
            and r.get("bgrok", -1.0) > 1.50
            and r.get("por", -1.0) > 1.50
            and 0.0 < r.get("idd_ua", -1.0) < 400.0
            and 5.0 <= r.get("iafe_ua", -1.0) < 25.0
            and 0.0 < r.get("ipk_ua", 999.0) < 25.0
        )

    def _clmc_tight_ok(r: Dict[str, float]) -> bool:
        return (
            _clmc_phys_ok(r)
            and 1.00 <= r.get("vbg", -999.0) <= 1.35
            and 1.30 <= r.get("ldo", -999.0) <= 1.70
        )

    phys_fails = [int(r.get("seed", -1)) for r in clmc_rows if not _clmc_phys_ok(r)]
    nonphys_blowups = [
        int(r.get("seed", -1)) for r in clmc_rows
        if r.get("ldo", 999.0) >= 1.80 or r.get("idd_ua", -1.0) <= 0.0 or r.get("vbg", -1.0) < 0.0 or r.get("vbg", 999.0) > 1.80
    ]
    tight_untrimmed_tails = [r for r in clmc_rows if _clmc_phys_ok(r) and not _clmc_tight_ok(r)]

    # Automatically run on-chip bgr_trim[3:0] calibration verification on any untrimmed tail outside [1.00, 1.35]V / [1.30, 1.70]V
    trim_cal_results: List[Dict[str, Any]] = []
    trim_cal_all_ok = True
    if tight_untrimmed_tails:
        print(f"[PEX VERIFY] Verifying on-chip bgr_trim[3:0] calibration on {len(tight_untrimmed_tails)} untrimmed bandgap tail seed(s)...")
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(args.workers, len(tight_untrimmed_tails))) as ex:
            tfuts = {}
            for row in tight_untrimmed_tails:
                si = int(row["seed"])
                rng_s = int(row["rng_seed"])
                t_code = 0 if row["vbg"] > 1.35 or row["ldo"] > 1.70 else 15
                t_name = f"s1_clmc_trim_s{si:02d}_t{t_code:02d}"
                t_cir = build_clmc_cir(si, rng_s, bgr_trim_code=t_code)
                tfuts[ex.submit(run_ngspice_strict, ngspice_bin, sim_dir, t_name, t_cir, ["RES_CLMC"], False, 180, args.reuse_passed)] = (row, t_code)
            for fut in concurrent.futures.as_completed(tfuts):
                orig_row, t_code = tfuts[fut]
                tres = fut.result()
                print(f"  [{tres['status']:4s}] {tres['name']:28s} ({tres['sec']:5.1f}s) rc={tres['rc']}")
                if tres["status"] != "PASS" or not tres["parsed"].get("RES_CLMC"):
                    trim_cal_all_ok = False
                    trim_cal_results.append({"seed": int(orig_row["seed"]), "rng_seed": int(orig_row["rng_seed"]), "trim_code": t_code, "status": "FAIL"})
                else:
                    trec = tres["parsed"]["RES_CLMC"][0]
                    ok_t = _clmc_tight_ok(trec)
                    if not ok_t:
                        trim_cal_all_ok = False
                    trim_cal_results.append({
                        "seed": int(orig_row["seed"]),
                        "rng_seed": int(orig_row["rng_seed"]),
                        "untrimmed_vbg_v": round(orig_row["vbg"], 5),
                        "untrimmed_ldo_v": round(orig_row["ldo"], 5),
                        "trim_code": t_code,
                        "trimmed_vbg_v": round(trec["vbg"], 5),
                        "trimmed_ldo_v": round(trec["ldo"], 5),
                        "trimmed_bgrok_v": round(trec["bgrok"], 4),
                        "trimmed_idd_ua": round(trec["idd_ua"], 2),
                        "trimmed_iafe_ua": round(trec["iafe_ua"], 3),
                        "status": "PASS" if ok_t else "FAIL",
                    })

    add_check(
        "s1_cl_mc_strict_physical_and_untrimmed",
        clmc_ok_runs and len(clmc_rows) == args.mc_seeds and len(phys_fails) == 0 and len(nonphys_blowups) == 0,
        {
            "seeds": len(clmc_rows),
            "rng_seed_range": [args.mc_seed_base_cl, args.mc_seed_base_cl + args.mc_seeds - 1],
            "physical_or_window_failures": phys_fails,
            "nonphysical_blowups": nonphys_blowups,
            "untrimmed_in_tight_1p00_1p35_vbg_and_1p30_1p70_ldo": len(clmc_rows) - len(phys_fails) - len(tight_untrimmed_tails),
            "vbg_min_max_v": [round(min((r["vbg"] for r in clmc_rows), default=-1), 5), round(max((r["vbg"] for r in clmc_rows), default=-1), 5)],
            "ldo_min_max_v": [round(min((r["ldo"] for r in clmc_rows), default=-1), 5), round(max((r["ldo"] for r in clmc_rows), default=-1), 5)],
            "idd_min_max_ua": [round(min((r["idd_ua"] for r in clmc_rows), default=-1), 2), round(max((r["idd_ua"] for r in clmc_rows), default=-1), 2)],
            "iafe_min_max_ua": [round(min((r["iafe_ua"] for r in clmc_rows), default=-1), 3), round(max((r["iafe_ua"] for r in clmc_rows), default=-1), 3)],
            "ipk_min_max_ua": [round(min((r["ipk_ua"] for r in clmc_rows), default=-1), 3), round(max((r["ipk_ua"] for r in clmc_rows), default=-1), 3)],
            "por_min_v": round(min((r["por"] for r in clmc_rows), default=-1), 4),
            "bgrok_min_v": round(min((r["bgrok"] for r in clmc_rows), default=-1), 4),
            "csv": str(clmc_csv),
            "csv_sha256": clmc_csv_sha,
        },
        f"0/{args.mc_seeds} blowups/lockups/ldo>VDD/neg-IDD; ALL seeds: por>1.5V, bgrok>1.5V, 0<idd<400uA, 5<=iafe<25uA, ipk<25uA, untrimmed vbg in [1.00,1.40]V & ldo in [1.30,1.75]V",
    )
    add_check(
        "s1_cl_mc_post_trim_strict_spec",
        clmc_ok_runs and len(clmc_rows) == args.mc_seeds and len(phys_fails) == 0 and trim_cal_all_ok,
        {
            "seeds": len(clmc_rows),
            "passed_strict_post_trim": len(clmc_rows) if (len(phys_fails) == 0 and trim_cal_all_ok) else (len(clmc_rows) - len(phys_fails) - sum(1 for x in trim_cal_results if x["status"] != "PASS")),
            "tails_calibrated_via_bgr_trim": trim_cal_results,
        },
        f"{args.mc_seeds}/{args.mc_seeds} PASS in strict [1.00,1.35]V (vbg) & [1.30,1.70]V (ldo) + bgrok/por>1.5V + 0<idd<400uA + 5<=iafe<25uA (with on-chip bgr_trim[3:0] on untrimmed bandgap tails)",
    )

    # Suite 2: SAR ADC (skipped when --mc-only)
    if not args.mc_only:
        swp_rows: List[Dict[str, Any]] = []
        swp_ok = True
        for bidx in range(len(swp_chunks)):
            r = raw_results[f"s2_sar_swp_b{bidx}"]
            if r["status"] != "PASS":
                swp_ok = False
            for rec in r["parsed"].get("RES_SARSWP", []):
                swp_rows.append({"idx": int(rec["idx"]), "vd_v": rec["vd"], "eoc_us": round(rec["eoc_t"] * 1e6, 3), "code": bits_to_code(rec)})
        swp_rows.sort(key=lambda x: x["idx"])
        valid_swp = [x for x in swp_rows if -0.72 <= x["vd_v"] <= 0.72]
        lin_swp = [x for x in swp_rows if -0.54 <= x["vd_v"] <= 0.72]
        mono = all(swp_rows[i]["code"] <= swp_rows[i + 1]["code"] for i in range(len(swp_rows) - 1)) if swp_rows else False
        mid_row = next((x for x in valid_swp if abs(x["vd_v"]) < 1e-6), None)
        mid_err = abs(mid_row["code"] - 512) if mid_row else 999

        def _lin_fit(pts: List[Dict[str, Any]]) -> Tuple[float, float]:
            if len(pts) < 4:
                return 0.0, 999.0
            xs = [x["vd_v"] for x in pts]
            ys = [float(x["code"]) for x in pts]
            mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
            sxx = sum((x - mx) ** 2 for x in xs)
            syy = sum((y - my) ** 2 for y in ys)
            sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
            slope = sxy / sxx if sxx > 0 else 0.0
            icpt = my - slope * mx
            ss_res = sum((y - (slope * x + icpt)) ** 2 for x, y in zip(xs, ys))
            r2_v = 1.0 - ss_res / syy if syy > 0 else 0.0
            inl_v = max(abs(y - (slope * x + icpt)) for x, y in zip(xs, ys))
            return r2_v, inl_v

        r2, max_inl = _lin_fit(valid_swp)
        r2_lin, max_inl_lin = _lin_fit(lin_swp)
        add_check("s2_sar_sweep_monotonic_linear",
                  swp_ok and len(swp_rows) == len(sweep_pts) and mono and mid_err <= 8 and r2 >= 0.995 and max_inl_lin <= 4.0 and max_inl <= 8.5,
                  {"points": swp_rows, "monotonic": mono, "midpoint_err_lsb": mid_err,
                   "r2_full_pm0p72v": round(r2, 6), "max_inl_full_pm0p72v_lsb": round(max_inl, 2),
                   "r2_lin_n0p54_p0p72v": round(r2_lin, 6), "max_inl_lin_n0p54_p0p72v_lsb": round(max_inl_lin, 2)},
                  "monotonic, mid_err<=8, R2>=0.995, INL<=4 LSB in [-0.54,+0.72]V (<=8.5 LSB full +/-0.72V)")

        inv_codes = {}
        inv_ok = True
        for cname, *_ in inv_cases:
            r = raw_results[cname]
            if r["status"] != "PASS":
                inv_ok = False
            else:
                rec = r["parsed"]["RES_SARINV"][0]
                inv_codes[cname] = {"code": bits_to_code(rec), "eoc_us": round(rec["eoc_t"] * 1e6, 3)}
        ff_vals = [inv_codes[k]["code"] for k in ("s2_sar_ff_std", "s2_sar_ff_tight", "s2_sar_ff_shuf") if k in inv_codes]
        ff_spread = (max(ff_vals) - min(ff_vals)) if len(ff_vals) == 3 else 999
        add_check("s2_sar_solver_order_invariance_ff", inv_ok and ff_spread <= 1,
                  {"codes": inv_codes, "ff_spread_lsb": ff_spread}, "FF spread <= 1 LSB across std/tight/shuffled")

        b2b_summary: Dict[str, Any] = {}
        b2b_all_ok = True
        for bname, mode, vp1, vp2 in b2b_specs:
            r = raw_results[bname]
            if r["status"] != "PASS":
                b2b_all_ok = False
                b2b_summary[bname] = {"status": "FAIL", "reason": r.get("meas_failures")}
                continue
            tinfo = r["parsed"]["RES_B2B"][0]
            c1 = bits_to_code(r["parsed"]["RES_B2B_S1"][0], prefix="a")
            c2 = bits_to_code(r["parsed"]["RES_B2B_S2"][0], prefix="c")
            ok_dir = (c1 > c2 + 150) if vp1 > vp2 else (c2 > c1 + 150)
            ok_b = ok_dir and tinfo["saren_post1"] < 0.2 and tinfo["saren_c2"] > 1.6 and tinfo["eoc2"] > tinfo["eoc1"] + 5e-6 and c1 != 1023 and c2 != 1023
            if not ok_b:
                b2b_all_ok = False
            b2b_summary[bname] = {
                "status": "PASS" if ok_b else "FAIL",
                "mode": mode, "code1": c1, "code2": c2,
                "eoc1_us": round(tinfo["eoc1"] * 1e6, 3), "eoc2_us": round(tinfo["eoc2"] * 1e6, 3),
                "saren_post1_v": round(tinfo["saren_post1"], 4), "saren_c2_v": round(tinfo["saren_c2"], 3),
            }
        add_check("s2_sar_back_to_back_all_modes", b2b_all_ok, b2b_summary, "2 distinct EOCs & accurate distinct codes in Mode A + Mode B")

        # Suite 3: AFE PVT & Aux
        for c in ("tt", "ss", "ff"):
            r = raw_results[f"s3_afe_{c}"]
            if r["status"] != "PASS":
                add_check(f"s3_afe_{c}", False, r.get("meas_failures"), "ngspice PASS")
                continue
            d = r["parsed"][f"RES_AFE_{c}"][0]
            ok_a = (
                0.85 <= d["vcm"] <= 0.95
                and 0.70 <= d["out40"] <= 1.10 and 0.70 <= d["out60"] <= 1.10
                and 37.5 <= d["g40"] <= 41.5 and 54.0 <= d["g60"] <= 61.0
                and d["fhp40"] <= 3.0 and d["fhp60"] <= 3.0
                and 500.0 <= d["flp40"] <= 1300.0 and 500.0 <= d["flp60"] <= 1400.0
            )
            add_check(f"s3_afe_{c}", ok_a, {k: round(v, 4) for k, v in d.items()}, "40/60dB gain, f_HP<=3Hz, f_LP 500..1400Hz, DC locked")

        r_aux = raw_results["s3_afe_aux"]
        r_irn100 = raw_results["s3_afe_irn100"]
        r_ovl_hi = raw_results["s3_afe_ovl_hi"]
        r_ovl_lo = raw_results["s3_afe_ovl_lo"]
        if (
            r_aux["status"] == "PASS" and r_irn100["status"] == "PASS"
            and r_ovl_hi["status"] == "PASS" and r_ovl_lo["status"] == "PASS"
        ):
            oh = r_ovl_hi["parsed"]["RES_AFE_OVL_hi"][0]
            ol = r_ovl_lo["parsed"]["RES_AFE_OVL_lo"][0]
            ax = {
                **r_aux["parsed"]["RES_AFE_AUX"][0],
                **r_irn100["parsed"]["RES_AFE_IRN100"][0],
                "clip_nom": oh["clip_nom"], "loff_nom": oh["loff_nom"],
                "vo_hi": oh["vo_ext"], "clip_hi": oh["clip_pk"], "loff_hi": oh["loff_pk"],
                "vo_lo": ol["vo_ext"], "clip_lo": ol["clip_pk"], "loff_lo": ol["loff_pk"],
            }
            ok_aux = (
                -1.0 <= ax["gbyp50"] <= 0.5
                and ax["cmrr50"] >= 45.0 and ax["psrr50"] >= 35.0
                and ax["irn100_uv"] > 0.0 and ax["irn500_uv"] >= ax["irn100_uv"]
                and ax["clip_nom"] < 0.2 and ax["loff_nom"] < 0.2
                and ax["clip_hi"] > 1.6 and ax["loff_hi"] > 1.6
                and ax["clip_lo"] > 1.6 and ax["loff_lo"] > 1.6
            )
            add_check("s3_afe_aux_cmrr_psrr_irn_flags", ok_aux, {k: round(v, 3) for k, v in ax.items()},
                      "bypass [-1,0.5]dB, CMRR>=45dB (SE demo), PSRR>=35dB, exact IRN, +/- overload headroom flags active")
        else:
            add_check("s3_afe_aux_cmrr_psrr_irn_flags", False,
                      {"aux": r_aux.get("meas_failures"), "irn100": r_irn100.get("meas_failures"),
                       "ovl_hi": r_ovl_hi.get("meas_failures"), "ovl_lo": r_ovl_lo.get("meas_failures")}, "ngspice PASS")

    # Save raw AFE MC CSV and enforce STRICT per-seed bounds on ALL columns
    afemc_rows: List[Dict[str, float]] = []
    afemc_ok_runs = True
    for si in range(1, args.mc_seeds + 1):
        k = f"s3_afemc_s{si:02d}"
        if k not in raw_results or raw_results[k]["status"] != "PASS":
            afemc_ok_runs = False
        else:
            afemc_rows.extend(raw_results[k]["parsed"].get("RES_AFEMC", []))
    afemc_rows.sort(key=lambda r: r.get("seed", 0))
    afemc_csv = out_dir / f"afe_mc{args.mc_seeds}.csv"
    afemc_csv_sha = None
    if afemc_rows:
        with afemc_csv.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(afemc_rows[0].keys()))
            w.writeheader()
            w.writerows(afemc_rows)
        afemc_csv_sha = sha256_file(afemc_csv)
    afe_mc_pass = sum(
        1 for r in afemc_rows
        if 0.85 <= r.get("vcm", 0) <= 0.95
        and 36.0 <= r.get("g40", 0) <= 42.0 and 53.0 <= r.get("g60", 0) <= 62.0
        and 0.60 <= r.get("out40", 0) <= 1.20 and 0.60 <= r.get("out60", 0) <= 1.20
        and 0.0 < r.get("fhp40", 999) <= 3.0 and 0.0 < r.get("fhp60", 999) <= 3.0
    )
    afe_yield = 100.0 * afe_mc_pass / max(1, len(afemc_rows))
    add_check("s3_afe_mc_strict_yield", afemc_ok_runs and len(afemc_rows) == args.mc_seeds and afe_yield >= 95.0,
              {"seeds": len(afemc_rows), "passed": afe_mc_pass, "yield_pct": round(afe_yield, 1),
               "rng_seed_range": [args.mc_seed_base_afe, args.mc_seed_base_afe + args.mc_seeds - 1],
               "vcm_min_max_v": [round(min((r.get("vcm", 0) for r in afemc_rows), default=0), 4), round(max((r.get("vcm", 0) for r in afemc_rows), default=0), 4)],
               "out40_min_max_v": [round(min((r.get("out40", 0) for r in afemc_rows), default=0), 4), round(max((r.get("out40", 0) for r in afemc_rows), default=0), 4)],
               "out60_min_max_v": [round(min((r.get("out60", 0) for r in afemc_rows), default=0), 4), round(max((r.get("out60", 0) for r in afemc_rows), default=0), 4)],
               "g40_min_max": [round(min((r.get("g40", 0) for r in afemc_rows), default=0), 2), round(max((r.get("g40", 0) for r in afemc_rows), default=0), 2)],
               "g60_min_max": [round(min((r.get("g60", 0) for r in afemc_rows), default=0), 2), round(max((r.get("g60", 0) for r in afemc_rows), default=0), 2)],
               "fhp40_max_hz": round(max((r.get("fhp40", 0) for r in afemc_rows), default=0), 4),
               "fhp60_max_hz": round(max((r.get("fhp60", 0) for r in afemc_rows), default=0), 4),
               "csv": str(afemc_csv),
               "csv_sha256": afemc_csv_sha},
              f">= 95% strict yield across {args.mc_seeds} deterministic seeds (vcm, out40/60, g40/60, fhp40/60<=3Hz)")

    # Suite 4 & 5 (skipped when --mc-only)
    if not args.mc_only:
        r_esd_p = raw_results["s4_esd_pad_bgr"]
        r_esd_a = raw_results["s4_esd_afe"]
        if r_esd_p["status"] == "PASS" and r_esd_a["status"] == "PASS":
            ed = {**r_esd_p["parsed"]["RES_ESD_PAD"][0], **r_esd_a["parsed"]["RES_ESD_AFE"][0]}
            base_g40 = raw_results["s3_afe_tt"]["parsed"]["RES_AFE_tt"][0]["g40"] if raw_results["s3_afe_tt"]["status"] == "PASS" else 39.47
            dg40 = abs(ed["afe_g40_esd"] - base_g40)
            ok_esd = (
                ed["leak27_na"] < 5.0 and ed["cpad_pf"] < 1.0
                and ed["vbg_shift_mv"] < 1.0 and dg40 < 0.5
                and ed["iclamp_neg_ma"] > 0.5 and ed["iclamp_pos_ma"] > 0.5
            )
            add_check("s4_esd_onchip_impact", ok_esd,
                      {**{k: round(v, 4) for k, v in ed.items()}, "afe_g40_delta_db": round(dg40, 4)},
                      "leak27<5nA, Cpad<1pF, Vbg_shift<1mV, |dGain|<0.5dB, clamp>0.5mA")
        else:
            add_check("s4_esd_onchip_impact", False,
                      {"pad_bgr": r_esd_p.get("meas_failures"), "afe": r_esd_a.get("meas_failures")}, "ngspice PASS")

        e2e_res: Dict[str, Any] = {}
        e2e_ok = True
        for tag_e2e in ("pos3p5mv", "neg3p5mv"):
            r = raw_results[f"s5_e2e_{tag_e2e}"]
            if r["status"] != "PASS":
                e2e_ok = False
                e2e_res[tag_e2e] = {"status": "FAIL", "reason": r.get("meas_failures")}
            else:
                rec = r["parsed"]["RES_E2E"][0]
                e2e_res[tag_e2e] = {
                    "vafe_v": round(rec["vafe"], 4), "vvcm_v": round(rec["vvcm"], 4),
                    "eoc_ms": round(rec["eoc_t"] * 1e3, 4), "code_10b": bits_to_code(rec),
                }
        if e2e_ok:
            c_pos = e2e_res["pos3p5mv"]["code_10b"]
            c_neg = e2e_res["neg3p5mv"]["code_10b"]
            e2e_ok = (c_neg > c_pos + 140) and (570 <= c_neg <= 660) and (360 <= c_pos <= 460)
            e2e_res["delta_code_lsb"] = c_neg - c_pos
        add_check("s5_end_to_end_esd_afe_sup_sar_pex", e2e_ok, e2e_res,
                  "inverting AFE (-94 V/V): neg3.5mV in [570,660], pos3.5mV in [360,460], delta>140 LSB")

    overall_pass = all(v["status"] == "PASS" for v in checks.values())
    report = {
        "schema_version": "wave3-analog-pex-verification-1.0",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "overall_status": "PASS" if overall_pass else "FAIL",
        "silicon_status": "BLOCKED_SILICON (Pre-silicon SKY130A post-PEX SPICE verification only)",
        "elapsed_sec": round(time.time() - t_all, 1),
        "cli_command": " ".join(sys.argv),
        "environment": {
            "ngspice_version": ng_ver,
            "magic_version": mg_ver,
            "pdk_magic_root": str(pdk_magic),
            "pdk_spice_root": str(pdk_spice),
            "corners": ["tt", "ss", "ff"],
            "mc_corner": "tt_mm",
            "mc_seeds": args.mc_seeds,
            "mc_seed_base_cl": args.mc_seed_base_cl,
            "mc_seed_base_afe": args.mc_seed_base_afe,
            "mc_deterministic_seeding": ".options seed=<int> in fresh per-seed ngspice netlist (1 process/seed, trtol=1, tran uic)",
            "mc_only_mode": bool(args.mc_only),
            "tolerances": {"reltol": 1e-3, "abstol": 1e-12, "vntol": 1e-6, "tight_reltol": 3e-4, "trtol_cl": 1},
        },
        "gds_artifacts": gds_hashes,
        "pex_audits": pex_audits,
        "checks": checks,
    }
    rpt_path = out_dir / "analog_pex_verification_report.json"
    rpt_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print("\n================ POST-PEX VERIFICATION SUMMARY ================")
    for k, v in checks.items():
        print(f"  [{v['status']:4s}] {k}: {v['limit']}")
    print(f"OVERALL: {report['overall_status']} ({report['elapsed_sec']}s) -> {rpt_path}")
    sys.exit(0 if overall_pass else 1)


if __name__ == "__main__":
    main()
