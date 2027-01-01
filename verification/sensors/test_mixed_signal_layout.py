"""test_mixed_signal_layout.py — End-to-End Pytest Verification for SKY130A Mixed-Signal Layout (L1–L4).

Policy: HUMAN_MANUAL_ONLY_NO_AUTO_LAYOUT.
Zero hardcoded user-home paths (uses pytest `tmp_path` strictly).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import List

import klayout.db as db
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
LAYOUT_ROOT = REPO_ROOT / "asic" / "layout"
GDS_DIR = LAYOUT_ROOT / "gds"

FORBIDDEN_AUTO_LAYOUT_PATTERNS = [
    (r"\bopenlane\b", re.IGNORECASE),
    (r"\bopenroad\b", re.IGNORECASE),
    (r"\btritonroute\b", re.IGNORECASE),
    (r"\bfastroute\b", re.IGNORECASE),
    (r"\bRePlAce\b", 0),
    (r"\bglobal_placement\b", re.IGNORECASE),
    (r"\bdetailed_placement\b", re.IGNORECASE),
    (r"\bclock_tree_synthesis\b", re.IGNORECASE),
    (r"\bglobal_route\b", re.IGNORECASE),
    (r"\bdetailed_route\b", re.IGNORECASE),
    (r"\binitialize_floorplan\b", re.IGNORECASE),
    (r"\bplace_pins\b", re.IGNORECASE),
]

FORBIDDEN_REPO_EXTS = {
    ".mag",
    ".ext",
    ".sim",
    ".nodes",
    ".log",
    ".raw",
    ".png",
    ".md",
    ".lyrdb",
    ".lydrc",
    ".spef",
    ".pyc",
}


def _iter_layout_text_files() -> List[Path]:
    text_exts = {".py", ".sh", ".tcl", ".sp", ".spice", ".json", ".sdc", ".v", ".sv", ".csv"}
    files: List[Path] = []
    if LAYOUT_ROOT.is_dir():
        for p in sorted(LAYOUT_ROOT.rglob("*")):
            if p.is_file() and p.suffix.lower() in text_exts:
                files.append(p)
    return files


def _strip_comments_and_policy_lines(text: str) -> str:
    """Strip pure comment/docstring policy disclaimers & OPENROAD_ROOT binary-path discovery lines."""
    # Remove triple-quoted module/function docstrings cleanly
    no_doc = re.sub(r'"""[\s\S]*?"""', "", text)
    no_doc = re.sub(r"'''[\s\S]*?'''", "", no_doc)
    kept: List[str] = []
    for ln in no_doc.splitlines():
        s = ln.strip()
        low = s.lower()
        if s.startswith("#") or s.startswith("*") or s.startswith("//"):
            continue
        if any(
            ok in low
            for ok in (
                "no_auto_layout",
                "no auto-layout",
                "zero_auto_layout",
                "zero auto-layout",
                "zero auto-p&r",
                "openroad_root",
                "documents/openroad",
                '"openroad"',
                "'openroad'",
                "orfs_source",
                "flow_policy",
                "if openroad:",
                "path(openroad)",
                'openroad / "tools"',
                'openroad / "pdks"',
                'openroad / "open_pdks"',
                'openroad / "sky130',
            )
        ):
            if re.search(
                r"subprocess\..*openroad|\bopenroad\s+-|which\(['\"]openroad|\btritonroute\b|\bfastroute\b|\bopenlane\b",
                low,
            ):
                kept.append(ln)
            continue
        kept.append(ln)
    return "\n".join(kept)


def test_zero_auto_layout_commands_across_asic_layout() -> None:
    """Strictly verify zero auto-P&R tool invocations anywhere under asic/layout/**."""
    assert LAYOUT_ROOT.is_dir(), f"Missing {LAYOUT_ROOT}"
    violations: List[str] = []
    for path in _iter_layout_text_files():
        if path.suffix.lower() == ".json":
            continue
        body = _strip_comments_and_policy_lines(path.read_text(encoding="utf-8", errors="ignore"))
        for pat, flags in FORBIDDEN_AUTO_LAYOUT_PATTERNS:
            for m in re.finditer(pat, body, flags=flags):
                violations.append(f"{path.relative_to(REPO_ROOT)}: matched `{m.group(0)}`")
    assert not violations, "Auto-layout references found:\n" + "\n".join(violations)


def test_zero_hardcoded_user_home_paths() -> None:
    """Strictly verify zero hardcoded user-home paths across asic/layout/** and this test."""
    user_path_token = "/" + "Users" + "/"
    targets = _iter_layout_text_files() + [Path(__file__).resolve()]
    hits: List[str] = []
    for path in targets:
        txt = path.read_text(encoding="utf-8", errors="ignore")
        for lineno, ln in enumerate(txt.splitlines(), start=1):
            if user_path_token in ln:
                hits.append(f"{path.relative_to(REPO_ROOT)}:{lineno}: {ln.strip()}")
    assert not hits, "Hardcoded user paths found:\n" + "\n".join(hits)


def test_repo_hygiene_no_stray_artifacts() -> None:
    """Verify asic/layout/** contains zero stray EDA intermediate files or junk suffixes.

    Explicitly-archived historical baseline GDS files registered in
    `asic/layout/tapeout/tapeout_target_config.json` are verified by exact SHA-256
    so no unverified `*_final` file can ever bypass hygiene checks.
    """
    allowed_archived: dict[str, str] = {}
    cfg_path = LAYOUT_ROOT / "tapeout" / "tapeout_target_config.json"
    if cfg_path.is_file():
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        for entry in cfg.get("allowed_archived_baseline_files", []):
            allowed_archived[entry["repo_path"]] = entry["sha256"]

    bad: List[str] = []
    bad_suffix_re = re.compile(r"(_v[0-9]+|_final|_fixed|_backup|_old)\b", re.IGNORECASE)
    for p in sorted(LAYOUT_ROOT.rglob("*")):
        if p.name == "__pycache__":
            bad.append(f"pycache dir: {p.relative_to(REPO_ROOT)}")
            continue
        if not p.is_file():
            continue
        rel = str(p.relative_to(REPO_ROOT))
        if p.suffix.lower() in FORBIDDEN_REPO_EXTS:
            bad.append(f"forbidden ext: {rel}")
        if bad_suffix_re.search(p.stem):
            exp_sha = allowed_archived.get(rel)
            if exp_sha and hashlib.sha256(p.read_bytes()).hexdigest() == exp_sha:
                continue
            bad.append(f"forbidden suffix: {rel}")
    assert not bad, "Repo hygiene violations:\n" + "\n".join(bad)


def test_all_manifests_and_gds_hierarchy_integrity() -> None:
    """Validate L1, L2, L3, and L4 manifests plus real GDS hierarchy via klayout.db."""
    l1_m_path = LAYOUT_ROOT / "l1_analog" / "l1_analog_manifest.json"
    l2_m_path = LAYOUT_ROOT / "l2_digital" / "l2_macros_manifest.json"
    l3_m_path = LAYOUT_ROOT / "l3_openram" / "l3_openram_manifest.json"
    l4_m_path = LAYOUT_ROOT / "l4_die" / "die_manifest.json"
    top_gds = GDS_DIR / "healthcare_mixed_signal_die.gds"

    for req in (l1_m_path, l2_m_path, l3_m_path, l4_m_path, top_gds):
        assert req.is_file(), f"Missing required deliverable: {req.relative_to(REPO_ROOT)}"
        assert req.stat().st_size > 0, f"Empty deliverable: {req.relative_to(REPO_ROOT)}"

    l1_m = json.loads(l1_m_path.read_text(encoding="utf-8"))
    l2_m = json.loads(l2_m_path.read_text(encoding="utf-8"))
    l3_m = json.loads(l3_m_path.read_text(encoding="utf-8"))
    l4_m = json.loads(l4_m_path.read_text(encoding="utf-8"))

    # L3 OpenRAM manifest checks
    assert l3_m["macro_name"] == "sky130_sram_1rw1r_64x256_8"
    assert l3_m["capacity_bytes"] == 2048
    assert l3_m["pins"]["total_count"] == 223
    assert l3_m["verification"]["lvs"]["blackbox_lvs_ready"] is True

    # L4 Die manifest checks
    assert l4_m["top_cell"] == "healthcare_mixed_signal_die"
    assert l4_m["policy"] == "HUMAN_MANUAL_ONLY_NO_AUTO_LAYOUT"
    assert l4_m["domains"]["ISOLATION_MOAT"]["width_um"] >= 20.0
    assert l4_m["ai_boundary_reservation"]["status"] == "KEEP_OUT_RESERVATION"
    assert l4_m["caravan_pin_counts"]["digital_gpio_mprj_io"] == 27
    assert l4_m["caravan_pin_counts"]["analog_bare_io_analog"] == 11
    assert l4_m["display_boundary"]["spi_tft_ctrl_asic_only"] is True
    assert l4_m["verification_summary"]["overall_status"] == "PASS"
    assert l4_m["verification_summary"]["magic_drc_new_violations"] == 0
    assert l4_m["verification_summary"]["klayout_drc_new_violations"] == 0
    assert l4_m["verification_summary"]["netgen_lvs_status"] == "PASS_MATCH_UNIQUE"
    assert l4_m["verification_summary"]["domain_isolation"] == "100%_ISOLATED"

    # Inspect actual top-level GDS hierarchy via klayout.db
    ly = db.Layout()
    ly.read(str(top_gds))
    top = ly.top_cell()
    assert top.name == "healthcare_mixed_signal_die"
    cell_names = {c.name for c in ly.each_cell()}
    assert "sky130_afe_ota_macro" in cell_names, "L1 analog macro missing from top GDS!"
    assert "sky130_sram_1rw1r_64x256_8" in cell_names, "L3 OpenRAM macro missing from top GDS!"

    placed_l2 = [m for m in l4_m["placed_macros"] if m["layer"] == "L2_DIGITAL"]
    assert len(placed_l2) >= 5, f"Expected >= 5 real L2 digital hard macros, got {len(placed_l2)}"
    for m in placed_l2:
        cname = m.get("top_cell") or m["name"]
        assert cname in cell_names, f"L2 macro cell {cname} missing from top GDS!"

    # Confirm real SKY130 standard cells are physically present in the GDS hierarchy
    stdcells = [n for n in cell_names if n.startswith("sky130_fd_sc_hd__")]
    assert len(stdcells) >= 5, f"Expected real sky130_fd_sc_hd standard cells in top GDS, found {stdcells}"
    # Confirm real OpenRAM bitcells are physically present in the GDS hierarchy
    sram_cells = [n for n in cell_names if "openram" in n.lower()]
    assert len(sram_cells) >= 3, f"Expected real OpenRAM internal subcells in top GDS, found {sram_cells}"
    assert l1_m and l2_m


def test_l3_openram_dynamic_inspection_in_tmp_path(tmp_path: Path) -> None:
    """Re-run L3 OpenRAM dynamic inspection & 223-port consistency check strictly into tmp_path."""
    script = LAYOUT_ROOT / "l3_openram" / "verify_openram_l3.py"
    out_dir = tmp_path / "l3_openram"
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run(
        [sys.executable, str(script), "--out-dir", str(out_dir), "--skip-drc", "--skip-full-netgen"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"L3 verify failed:\n{proc.stdout}\n{proc.stderr}"
    rpt = json.loads((out_dir / "l3_openram_verify.json").read_text(encoding="utf-8"))
    assert rpt["pins"]["total_count"] == 223
    assert rpt["verification"]["lvs"]["blackbox_lvs_ready"] is True
    assert len(rpt["pins"]["safe_met3_power_taps"]["vdd"]) >= 4
    assert len(rpt["pins"]["safe_met3_power_taps"]["gnd"]) >= 4


def test_l4_die_rebuild_verify_drc_lvs_pex_isolation_and_render(tmp_path: Path) -> None:
    """Re-build L4 mixed-signal die from scratch in tmp_path and re-run real Magic DRC, KLayout DRC,
    Netgen LVS, Magic PEX+ERC domain isolation, and PNG rendering."""
    build_py = LAYOUT_ROOT / "l4_die" / "build_mixed_signal_die.py"
    verify_py = LAYOUT_ROOT / "l4_die" / "verify_mixed_signal_die.py"
    render_py = LAYOUT_ROOT / "l4_die" / "render_die_preview.py"

    build_dir = tmp_path / "l4_build"
    verify_dir = tmp_path / "l4_verify"
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")

    # 1. Rebuild single mixed-signal die into tmp_path (never touching repo)
    p_build = subprocess.run(
        [sys.executable, str(build_py), "--out-dir", str(build_dir)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_build.returncode == 0, f"L4 build failed:\n{p_build.stdout}\n{p_build.stderr}"
    built_gds = build_dir / "healthcare_mixed_signal_die.gds"
    golden_sp = build_dir / "healthcare_mixed_signal_die_golden.spice"
    built_manifest = build_dir / "die_manifest.json"
    assert built_gds.is_file() and built_gds.stat().st_size > 1_000_000
    assert golden_sp.is_file()
    assert built_manifest.is_file()

    # 2. Run real Magic drc(full) + native KLayout sky130A_mr.drc + Netgen LVS + Magic PEX/ERC isolation
    p_ver = subprocess.run(
        [
            sys.executable,
            str(verify_py),
            "--gds",
            str(built_gds),
            "--golden-spice",
            str(golden_sp),
            "--manifest",
            str(built_manifest),
            "--out-dir",
            str(verify_dir),
            "--update-manifest",
            "--skip-full-klayout-openram",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_ver.returncode == 0, f"L4 verify failed:\n{p_ver.stdout}\n{p_ver.stderr}"

    rep = json.loads((verify_dir / "l4_verification_report.json").read_text(encoding="utf-8"))
    assert rep["overall_status"] == "PASS"
    assert rep["magic_drc"]["new_violations"] == 0
    assert rep["klayout_drc"]["new_violations"] == 0
    assert rep["netgen_lvs"]["status"] == "PASS_MATCH_UNIQUE"
    assert rep["netgen_lvs"]["circuits_match_uniquely"] is True
    assert rep["magic_pex_erc"]["status"] == "PASS"
    assert rep["magic_pex_erc"]["erc_error_count"] == 0
    assert rep["magic_pex_erc"]["extracted_mos_transistors"] > 0
    assert rep["magic_pex_erc"]["avdd_avss_vs_dvdd_dvss_isolated"] is True

    # 3. Render visual die preview PNG into tmp_path
    out_png = tmp_path / "die_preview.png"
    p_ren = subprocess.run(
        [
            sys.executable,
            str(render_py),
            "--gds",
            str(built_gds),
            "--manifest",
            str(built_manifest),
            "--out",
            str(out_png),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_ren.returncode == 0, f"L4 render failed:\n{p_ren.stdout}\n{p_ren.stderr}"
    assert out_png.is_file() and out_png.stat().st_size > 20_000
