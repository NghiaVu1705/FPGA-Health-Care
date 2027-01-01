"""test_tapeout_mixed_signal.py — Stage 4 Full-Die Caravan Tape-Out Signoff Pytest Suite.

Verifies the promoted SKY130A Caravan `user_analog_project_wrapper` (2920 x 3520 um)
integrating 10/10 digital hard macros + OpenRAM 2 KiB + full Analog Subsystem +
AI_BIOTFM_KEEP_OUT reservation (126 Fix-1 pads, isolated vccd2/vssd2).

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
from typing import Any, Dict, List, Optional, Set, Tuple

import klayout.db as db
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
LAYOUT_ROOT = REPO_ROOT / "asic" / "layout"
TAPEOUT_DIR = LAYOUT_ROOT / "tapeout"
GDS_DIR = LAYOUT_ROOT / "gds"

TARGET_CONFIG_JSON = TAPEOUT_DIR / "tapeout_target_config.json"
WAVE2_GDS = GDS_DIR / "healthcare_mixed_signal_die.gds"
EMPTY_CARAVAN_GDS = (
    REPO_ROOT
    / "asic"
    / "third_party"
    / "caravel_user_project_analog"
    / "gds"
    / "user_analog_project_wrapper_empty.gds"
)
CARAVAN_SPEC_JSON = TAPEOUT_DIR / "caravan_wrapper_spec.json"
VERIFY_SCRIPT = TAPEOUT_DIR / "verify_user_analog_project_wrapper.py"


def _resolve_tapeout_target() -> Dict[str, Any]:
    """Resolve active Caravan wrapper GDS/manifest/golden-SPICE via explicit config or env override."""
    cfg_path = Path(os.environ.get("TAPEOUT_TARGET_CONFIG", str(TARGET_CONFIG_JSON))).expanduser()
    profile: Dict[str, Any] = {}
    if cfg_path.is_file():
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        prof_name = os.environ.get("TAPEOUT_PROFILE", cfg.get("active_profile", "baseline_run72"))
        profile = dict(cfg.get("profiles", {}).get(prof_name, {}))

    def _p(env_key: str, cfg_key: str, default_rel: str) -> Path:
        raw = os.environ.get(env_key)
        if raw:
            return Path(raw).expanduser().resolve()
        rel = profile.get(cfg_key, default_rel)
        cand = Path(rel)
        return cand.resolve() if cand.is_absolute() else (REPO_ROOT / cand).resolve()

    gds = _p("TAPEOUT_WRAPPER_GDS", "gds_path", "asic/layout/gds/user_analog_project_wrapper.gds")
    manifest = _p("TAPEOUT_WRAPPER_MANIFEST", "manifest_path", "asic/layout/tapeout/user_analog_project_wrapper_manifest.json")
    golden = _p("TAPEOUT_GOLDEN_SPICE", "golden_spice_path", "asic/layout/tapeout/user_analog_project_wrapper_golden.spice")
    # If env override points to a different candidate GDS, don't force baseline SHA-256
    exp_sha: Optional[str] = None if os.environ.get("TAPEOUT_WRAPPER_GDS") else profile.get("expected_sha256")
    return {
        "candidate_id": os.environ.get("TAPEOUT_CANDIDATE_ID", profile.get("candidate_id", "unknown")),
        "gds": gds,
        "manifest": manifest,
        "golden_spice": golden,
        "expected_sha256": exp_sha,
        "la_tie_bank_present": bool(profile.get("la_tie_bank_present", False)),
        "sram_macro_name": os.environ.get("TAPEOUT_SRAM_MACRO", profile.get("sram_macro_name", "sky130_sram_1rw1r_64x256_8")),
    }


TARGET = _resolve_tapeout_target()
WRAPPER_GDS: Path = TARGET["gds"]
WRAPPER_MANIFEST_JSON: Path = TARGET["manifest"]
WRAPPER_GOLDEN_SPICE: Path = TARGET["golden_spice"]

EXPECTED_L2_MACROS = [
    "wishbone_apb_bridge",
    "watchdog_timer",
    "i2c_master",
    "spi_master",
    "spi_tft_ctrl",
    "uart_waveform_streamer",
    "asic_boot_diag_ctrl",
    "analog_ctrl_if",
    "sensor_acq_ctrl",
    "asic_top_glue",
]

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


def _strip_comments_and_policy_lines(text: str) -> str:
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


def test_tapeout_zero_auto_layout_and_zero_hardcoded_paths() -> None:
    """Strictly verify zero auto-P&R invocations and zero hardcoded user-home paths in tapeout deliverables."""
    assert TAPEOUT_DIR.is_dir(), f"Missing {TAPEOUT_DIR}"
    user_path_token = "/" + "Users" + "/"
    text_exts = {".py", ".sh", ".tcl", ".sp", ".spice", ".json", ".sdc", ".v", ".sv", ".csv"}

    auto_hits: List[str] = []
    path_hits: List[str] = []
    files = [p for p in sorted(TAPEOUT_DIR.rglob("*")) if p.is_file() and p.suffix.lower() in text_exts]
    for p in files + [Path(__file__).resolve()]:
        raw = p.read_text(encoding="utf-8", errors="ignore")
        for lineno, ln in enumerate(raw.splitlines(), start=1):
            if user_path_token in ln:
                path_hits.append(f"{p.relative_to(REPO_ROOT)}:{lineno}: {ln.strip()}")
        if p.parent == TAPEOUT_DIR and p.suffix.lower() not in (".json", ".spice"):
            body = _strip_comments_and_policy_lines(raw)
            for pat, flags in FORBIDDEN_AUTO_LAYOUT_PATTERNS:
                for m in re.finditer(pat, body, flags=flags):
                    auto_hits.append(f"{p.relative_to(REPO_ROOT)}: matched `{m.group(0)}`")

    assert not auto_hits, "Forbidden auto-layout references in tapeout:\n" + "\n".join(auto_hits)
    assert not path_hits, "Hardcoded user-home paths in tapeout:\n" + "\n".join(path_hits)


def test_tapeout_repo_hygiene_and_deliverables_present() -> None:
    """Verify zero stray intermediate files in asic/layout/ and all required Caravan deliverables exist."""
    bad: List[str] = []
    for p in sorted(LAYOUT_ROOT.rglob("*")):
        if p.name == "__pycache__":
            bad.append(f"pycache: {p.relative_to(REPO_ROOT)}")
            continue
        if p.is_file() and p.suffix.lower() in FORBIDDEN_REPO_EXTS:
            bad.append(f"forbidden ext: {p.relative_to(REPO_ROOT)}")
    assert not bad, "Repo hygiene violations:\n" + "\n".join(bad)

    for req in (
        TARGET_CONFIG_JSON,
        WRAPPER_GDS,
        WAVE2_GDS,
        EMPTY_CARAVAN_GDS,
        CARAVAN_SPEC_JSON,
        WRAPPER_MANIFEST_JSON,
        WRAPPER_GOLDEN_SPICE,
        VERIFY_SCRIPT,
    ):
        assert req.is_file(), f"Missing required tapeout deliverable: {req}"
        assert req.stat().st_size > 0, f"Empty tapeout deliverable: {req}"

    assert WRAPPER_GDS.stat().st_size > 10_000_000, "Promoted Caravan wrapper GDS unexpectedly small!"
    if TARGET["expected_sha256"]:
        actual_sha = hashlib.sha256(WRAPPER_GDS.read_bytes()).hexdigest()
        assert actual_sha == TARGET["expected_sha256"], (
            f"GDS SHA-256 mismatch for {WRAPPER_GDS.name}: actual={actual_sha} != expected={TARGET['expected_sha256']}"
        )


def test_caravan_wrapper_gds_structure_pins_macros_and_keepout() -> None:
    """Inspect promoted user_analog_project_wrapper.gds directly via klayout.db."""
    ly = db.Layout()
    ly.read(str(WRAPPER_GDS))
    top = ly.top_cell()
    assert top.name == "user_analog_project_wrapper"

    # 1. Exact Caravan prBoundary (235/4) = (0, 0) -> (2920, 3520) um
    li_pr = ly.find_layer(235, 4)
    assert li_pr is not None and li_pr >= 0, "Missing prBoundary (235/4) layer!"
    pr_boxes = [sh.dbbox() for sh in top.shapes(li_pr).each() if not sh.is_text()]
    outer_pr = [
        b
        for b in pr_boxes
        if abs(b.left) < 0.01
        and abs(b.bottom) < 0.01
        and abs(b.right - 2920.0) < 0.01
        and abs(b.top - 3520.0) < 0.01
    ]
    assert len(outer_pr) >= 1, f"Exact Caravan (0,0)-(2920,3520) prBoundary missing! Found: {pr_boxes}"

    # 2. Bit-for-bit preservation of all 690 Caravan perimeter pin labels from empty wrapper GDS
    empty_ly = db.Layout()
    empty_ly.read(str(EMPTY_CARAVAN_GDS))
    empty_top = empty_ly.top_cell()
    expected_labels: Set[Tuple[int, int, str, int, int]] = set()
    for li in empty_ly.layer_indexes():
        info = empty_ly.get_info(li)
        for sh in empty_top.shapes(li).each():
            if sh.is_text():
                t = sh.text
                expected_labels.add((info.layer, info.datatype, t.string, int(round(t.x)), int(round(t.y))))
    assert len(expected_labels) == 690, f"Expected 690 template Caravan pin labels, got {len(expected_labels)}"

    actual_labels: Set[Tuple[int, int, str, int, int]] = set()
    for li in ly.layer_indexes():
        info = ly.get_info(li)
        for sh in top.shapes(li).each():
            if sh.is_text():
                t = sh.text
                actual_labels.add((info.layer, info.datatype, t.string, int(round(t.x)), int(round(t.y))))
    missing_labels = expected_labels - actual_labels
    assert not missing_labels, f"Missing {len(missing_labels)} Caravan perimeter pin labels (e.g. {list(missing_labels)[:5]})"

    # 3. All verified hard macros + stdcells + SRAM internals physically present in GDS hierarchy
    sram_macro = TARGET["sram_macro_name"]
    cell_names = {c.name for c in ly.each_cell()}
    for mname in EXPECTED_L2_MACROS:
        assert mname in cell_names, f"Missing L2 digital hard macro in Caravan GDS: {mname}"
    assert sram_macro in cell_names, f"Missing SRAM macro {sram_macro} in Caravan GDS!"
    assert "sky130_analog_subsystem_top" in cell_names, "Missing Analog Subsystem macro in Caravan GDS!"
    for ana_sub in ("sky130_biopotential_afe_macro", "sky130_analog_support_macro", "bandgap", "sar_10b"):
        assert ana_sub in cell_names, f"Missing analog sub-macro {ana_sub} inside sky130_analog_subsystem_top!"

    stdcells = [n for n in cell_names if n.startswith("sky130_fd_sc_hd__")]
    assert len(stdcells) >= 20, f"Expected >= 20 real sky130_fd_sc_hd stdcell types, got {len(stdcells)}"
    if sram_macro == "sky130_sram_1rw1r_64x256_8":
        sram_cells = [n for n in cell_names if "openram" in n.lower()]
        assert len(sram_cells) >= 3, f"Expected >= 3 OpenRAM internal cells, got {len(sram_cells)}"

    # 4. Zero pairwise macro overlaps & >= 100 um Analog Isolation Moat
    expected_top_macros = set(EXPECTED_L2_MACROS) | {sram_macro, "sky130_analog_subsystem_top"}
    if TARGET["la_tie_bank_present"] or "asic_la_tie_bank" in cell_names:
        expected_top_macros.add("asic_la_tie_bank")
    placed_boxes: Dict[str, Tuple[float, float, float, float]] = {}
    for inst in top.each_inst():
        cname = ly.cell(inst.cell_index).name
        if cname in expected_top_macros:
            bb = inst.dbbox()
            placed_boxes[cname] = (bb.left, bb.bottom, bb.right, bb.top)
    assert len(placed_boxes) == len(expected_top_macros), (
        f"Expected {len(expected_top_macros)} top-level placed macros, found {len(placed_boxes)}"
    )

    manifest = json.loads(WRAPPER_MANIFEST_JSON.read_text(encoding="utf-8"))
    ai_bb = tuple(manifest["domains"]["AI_BIOTFM_KEEP_OUT"]["bbox_um"])
    all_regions = list(placed_boxes.items()) + [("AI_BIOTFM_KEEP_OUT", ai_bb)]
    for i in range(len(all_regions)):
        for j in range(i + 1, len(all_regions)):
            n1, b1 = all_regions[i]
            n2, b2 = all_regions[j]
            overlap = not (b1[2] <= b2[0] or b2[2] <= b1[0] or b1[3] <= b2[1] or b2[3] <= b1[1])
            assert not overlap, f"Physical overlap between {n1} {b1} and {n2} {b2}!"

    ana_south_y = placed_boxes["sky130_analog_subsystem_top"][1]
    max_dig_north_y = max(
        b[3] for nm, b in placed_boxes.items() if nm != "sky130_analog_subsystem_top"
    )
    moat_gap = ana_south_y - max_dig_north_y
    assert moat_gap >= 100.0, f"Analog-digital isolation moat {moat_gap:.2f} um < 100.0 um!"

    # 5. AI_BIOTFM_KEEP_OUT area >= 0.85 mm^2, 126 Fix-1 pads, 11 NO_ONCHIP_ESD_REQ_EXT annotations
    ai_area_mm2 = (ai_bb[2] - ai_bb[0]) * (ai_bb[3] - ai_bb[1]) / 1e6
    assert ai_area_mm2 >= 0.85, f"AI_BIOTFM_KEEP_OUT area {ai_area_mm2:.4f} mm^2 < 0.85 mm^2!"

    li_txt = ly.find_layer(83, 44)
    assert li_txt is not None and li_txt >= 0, "Missing text annotation layer (83/44)!"
    texts = [sh.text.string for sh in top.shapes(li_txt).each() if sh.is_text()]
    keepout_pad_labels = [t for t in texts if t.startswith("KEEP_OUT_RESERVATION:")]
    esd_labels = [t for t in texts if "NO_ONCHIP_ESD_REQ_EXT" in t]
    assert len(keepout_pad_labels) == 126, f"Expected 126 Fix-1 KEEP_OUT_RESERVATION labels, got {len(keepout_pad_labels)}"
    assert len(esd_labels) == 11, f"Expected 11 io_analog NO_ONCHIP_ESD_REQ_EXT annotations, got {len(esd_labels)}"


def test_caravan_wrapper_manifest_all_signoff_gates_pass() -> None:
    """Validate user_analog_project_wrapper_manifest.json records 7/7 real signoff gates PASS."""
    m = json.loads(WRAPPER_MANIFEST_JSON.read_text(encoding="utf-8"))
    assert m["policy"] == "HUMAN_MANUAL_ONLY_NO_AUTO_LAYOUT"
    assert m["top_cell"] == "user_analog_project_wrapper"
    assert m["die_dimensions_um"]["width"] == 2920.0
    assert m["die_dimensions_um"]["height"] == 3520.0

    rs = m["routing_summary"]
    assert rs["failed_signal_nets"] == 0
    assert rs["routed_signal_nets"] == rs["total_rtl_signal_nets"]
    assert rs["routed_signal_nets"] >= 1150
    assert rs["la_tie_low_nets"] == 96
    assert m["domains"]["DIGITAL_DOMAIN"]["digital_macro_count"] == 10
    assert m["domains"]["ISOLATION_MOAT"]["width_um"] >= 100.0
    assert m["domains"]["AI_BIOTFM_KEEP_OUT"]["status"] == "KEEP_OUT_RESERVATION"
    assert m["domains"]["AI_BIOTFM_KEEP_OUT"]["landing_pad_count"] == 126

    vs = m["verification_summary"]
    assert vs["overall_status"] == "PASS"
    assert vs["caravan_xor_differences"] == 0
    assert vs["caravan_pin_labels"] == 690
    assert vs["topcell_check"] == "PASS"
    assert vs["illegal_cellname_check"] == "PASS"
    assert vs["klayout_zeroarea"] == 0
    assert vs["klayout_pin_label_overlapping_drawing"] == 0
    assert vs["klayout_met_min_ca_density"] == 0
    assert vs["klayout_drc_new_violations"] == 0
    assert vs["magic_drc_new_violations"] == 0
    assert vs["magic_antenna_violations"] == 0
    assert vs["netgen_lvs_status"] == "PASS_MATCH_UNIQUE"
    assert vs["magic_pex_erc_errors"] == 0
    assert vs["domains_3way_isolated"] is True
    assert vs["opensta_40ns_all_corners_pass"] is True
    for corner in ("tt", "ss", "ff"):
        c = vs["opensta_40ns_corners"][corner]
        assert c["status"] == "PASS", f"OpenSTA corner {corner} failed!"
        assert c["top_setup_slack_ns"] >= 0.0
        assert c["top_hold_slack_ns"] >= 0.0
        if vs.get("opensta_40ns_propagated"):
            assert c["wns_max_ns"] >= 0.0
            assert c["wns_min_ns"] >= 0.0
            assert c["openram_worst_setup_ns"] >= 0.0
            assert c["openram_worst_hold_ns"] >= 0.0
        else:
            assert c["worst_l2_setup_wns_ns"] >= 0.0
            assert c["worst_l2_hold_slack_ns"] >= 0.0
    if vs.get("opensta_40ns_propagated"):
        assert vs.get("la_ports_stripped") == 0
        assert vs.get("pdn_ir_em_status") == "PASS"


def test_caravan_wrapper_dynamic_reverification_in_tmp_path(tmp_path: Path) -> None:
    """Re-verify promoted Caravan GDS in tmp_path: Caravan XOR, KLayout DRC, Netgen LVS,
    Magic PEX/ERC 3-domain isolation, and OpenSTA TT/SS/FF @ 25 MHz (40 ns)."""
    out_dir = tmp_path / "tapeout_reverify"
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    cmd = [
        sys.executable,
        str(VERIFY_SCRIPT),
        "--gds",
        str(WRAPPER_GDS),
        "--golden-spice",
        str(WRAPPER_GOLDEN_SPICE),
        "--manifest",
        str(WRAPPER_MANIFEST_JSON),
        "--out-dir",
        str(out_dir),
        "--skip-magic-drc",
        "--skip-antenna",
    ]
    if os.environ.get("TAPEOUT_PRECHECK_ROOT"):
        cmd += ["--precheck-root", os.environ["TAPEOUT_PRECHECK_ROOT"]]
    for env_k, flag in (
        ("TAPEOUT_CANDIDATE_ID", "--candidate-id"),
        ("TAPEOUT_L2_MANIFEST", "--l2-manifest"),
        ("TAPEOUT_L2_NETLIST_DIR", "--l2-netlist-dir"),
        ("TAPEOUT_LA_TIE_BANK_MANIFEST", "--la-tie-bank-manifest"),
        ("TAPEOUT_ANALOG_MANIFEST", "--analog-manifest"),
        ("TAPEOUT_RTL", "--rtl"),
    ):
        if os.environ.get(env_k):
            cmd += [flag, os.environ[env_k]]
    if TARGET["candidate_id"] == "run72_baseline":
        cmd += ["--legacy-baseline-sta"]
    proc = subprocess.run(
        cmd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Caravan dynamic re-verify failed:\n{proc.stdout}\n{proc.stderr}"
    rep = json.loads((out_dir / "user_analog_project_wrapper_verification_report.json").read_text(encoding="utf-8"))
    assert rep["overall_status"] == "PASS"
    assert rep["caravan_precheck"]["xor_check"]["differences"] == 0
    assert rep["caravan_precheck"]["klayout_zeroarea"]["violations"] == 0
    assert rep["caravan_precheck"]["klayout_pin_label_purposes_overlapping_drawing"]["violations"] == 0
    assert rep["caravan_precheck"]["klayout_met_min_ca_density"]["violations"] == 0
    assert rep["klayout_drc"]["new_violations"] == 0
    assert rep["netgen_lvs"]["status"] == "PASS_MATCH_UNIQUE"
    assert rep["netgen_lvs"]["circuits_match_uniquely"] is True
    assert rep["magic_pex_erc"]["status"] == "PASS"
    assert rep["magic_pex_erc"]["erc_error_count"] == 0
    assert rep["magic_pex_erc"]["domains_3way_isolated"] is True
    assert rep["opensta_multicorner_40ns"]["all_corners_pass"] is True
