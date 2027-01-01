"""Validation & real tool-smoke suite for Package G (100% manual layout verification prep).

Verifies:
1. All configs/JSON/CSV schemas under asic/manual_layout/.
2. Exact Caravel (38 digital GPIO) vs Caravan (27 digital GPIO + 11 bare analog pads) counts.
3. Shuttle cost provenance tagging (OFFICIAL_QUOTE with URL + checked_date vs ENGINEERING_ESTIMATE).
4. Zero forbidden auto-layout invocations (OpenLane / OpenROAD auto-place/CTS/route/GDS) in scripts.
5. REAL end-to-end execution of pdk_env.sh, Magic DRC (drc(full)), KLayout native DRC,
   Netgen LVS (sky130A_setup.tcl), and Magic PEX+ERC on sample_manual_cell.tcl
   strictly inside a scratch directory outside the repo.
"""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
MANUAL_DIR = REPO_ROOT / "asic" / "manual_layout"

FORBIDDEN_AUTO_LAYOUT_PATTERNS = [
    r"\bopenlane\b",
    r"\bglobal_placement\b",
    r"\bdetailed_placement\b",
    r"\bclock_tree_synthesis\b",
    r"\bglobal_route\b",
    r"\bdetailed_route\b",
    r"\binitialize_floorplan\b",
    r"\bauto_place\b",
    r"\bmake_tracks\b",
    r"\bplace_pins\b",
    r"\bopenroad\s+-",
]


def _read_json(path: Path) -> dict:
    assert path.is_file(), f"Missing JSON file: {path}"
    return json.loads(path.read_text(encoding="utf-8"))


def _get_scratch_dir(tmp_path: Path) -> Path:
    env_dir = os.environ.get("MANUAL_LAYOUT_SCRATCH") or os.environ.get("ASIC_LAYOUT_TEST_SCRATCH")
    if env_dir:
        d = Path(env_dir) / tmp_path.name
    else:
        d = tmp_path
    d.mkdir(parents=True, exist_ok=True)
    return d


def test_required_deliverables_exist():
    expected = [
        "pdk_env.sh",
        "run_magic_drc.tcl",
        "run_drc.sh",
        "run_lvs.sh",
        "run_pex_erc.tcl",
        "run_pex_erc.sh",
        "sample_manual_cell.tcl",
        "manual_layout_trial_spec.json",
        "floorplan_domains_spec.json",
        "caravel_caravan_pinout.csv",
        "shuttle_cost_analysis.json",
    ]
    for name in expected:
        assert (MANUAL_DIR / name).is_file(), f"Missing deliverable: {MANUAL_DIR / name}"


def test_no_forbidden_auto_layout_commands_in_scripts():
    script_files = [
        p for p in MANUAL_DIR.iterdir()
        if p.suffix in {".sh", ".tcl"} and p.is_file()
    ]
    assert len(script_files) >= 6
    hits = []
    for path in script_files:
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            for pat in FORBIDDEN_AUTO_LAYOUT_PATTERNS:
                if re.search(pat, stripped, flags=re.IGNORECASE):
                    hits.append(f"{path.name}:{lineno}: matches {pat!r}: {stripped}")
    assert not hits, "Forbidden auto-layout commands detected:\n" + "\n".join(hits)


def test_manual_layout_trial_spec_schema():
    data = _read_json(MANUAL_DIR / "manual_layout_trial_spec.json")
    assert data["auto_layout_permitted"] is False
    assert data["policy"] == "HUMAN_MANUAL_ONLY_NO_AUTO_LAYOUT"
    assert 400 <= data["trial_block"]["target_stdcell_count"]["nominal"] <= 600
    assert "wishbone_apb_bridge" in data["trial_block"]["included_modules"]
    layers = {entry["layer"] for entry in data["metal_layer_allocation"]}
    assert {"li1", "met1", "met2", "met3", "met4", "met5"}.issubset(layers)
    assert data["clock_tree_rules"]["primary_freq_mhz"] == 25.0
    assert data["power_grid_rules"]["tapcell_well_tie_rules"]["max_distance_to_any_fet_um"] <= 15.0
    gate_ids = {g["gate_id"] for g in data["signoff_gates"]}
    assert {"G1_MAGIC_DRC", "G2_KLAYOUT_DRC", "G3_NETGEN_LVS", "G4_MAGIC_PEX_ERC", "G5_PEX_BACKANNOTATED_STA"} == gate_ids


def test_floorplan_domains_spec_schema():
    data = _read_json(MANUAL_DIR / "floorplan_domains_spec.json")
    assert data["policy"] == "HUMAN_MANUAL_ONLY_NO_AUTO_LAYOUT"
    pwr_nets = {(d["pwr_net"], d["gnd_net"]) for d in data["power_domains"]}
    assert ("vccd1", "vssd1") in pwr_nets
    assert ("vdda1", "vssa1") in pwr_nets
    ai_part = next(p for p in data["partitions"] if p["partition_id"] == "P10_AI_BIOTF_MINGRU_BOUNDARY")
    assert ai_part["parameterized_contract"]["architecture_target"] == "BioTF-MinGRU"
    assert ai_part["parameterized_contract"]["ai_sram_tile_kib"] == 32
    assert ai_part["parameterized_contract"]["ai_macro_width_um"] == "PARAMETERIZED_TBD"


def test_caravel_caravan_pinout_counts_and_mapping():
    csv_path = MANUAL_DIR / "caravel_caravan_pinout.csv"
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))

    assert len(rows) == 38, f"Expected 38 user pad slots, got {len(rows)}"
    slots = [int(r["pad_slot"]) for r in rows]
    assert slots == list(range(38))

    caravel_digital = [r for r in rows if r["pad_type_caravel"] == "digital_gpio"]
    caravan_digital = [r for r in rows if r["pad_type_caravan"] == "digital_gpio"]
    caravan_analog = [r for r in rows if r["pad_type_caravan"] == "analog_bare_noesd"]

    assert len(caravel_digital) == 38
    assert len(caravan_digital) == 27
    assert len(caravan_analog) == 11
    assert len(caravan_digital) + len(caravan_analog) == 38

    caravan_analog_names = {r["caravan_pin"] for r in caravan_analog}
    assert caravan_analog_names == {f"io_analog[{i}]" for i in range(11)}
    assert all("NO_ONCHIP_ESD" in r["esd_notes"] for r in caravan_analog)

    subsystems = " ".join(r["subsystem"] for r in rows)
    for required_tok in ("SPI_Flash", "Sensor_SPI", "Sensor_I2C", "Sensor_Acq", "SPI_TFT", "UART_Streamer", "Boot_Diag_DFT", "AFE_Analog"):
        assert required_tok in subsystems, f"Missing subsystem {required_tok} in pinout CSV"


def test_shuttle_cost_analysis_provenance():
    data = _read_json(MANUAL_DIR / "shuttle_cost_analysis.json")
    assert data["checked_date"] == "2026-12-26"
    assert len(data["official_quotes"]) >= 5
    for q in data["official_quotes"]:
        assert q["provenance"] == "OFFICIAL_QUOTE"
        assert q["source_url"].startswith("https://")
        assert q["checked_date"] == "2026-12-26"
    for s in data["official_schedules"]:
        assert s["provenance"] == "OFFICIAL_QUOTE"
        assert s["source_url"].startswith("https://")
        assert s["checked_date"] == "2026-12-26"
    for e in data["engineering_estimates"]:
        assert e["provenance"] == "ENGINEERING_ESTIMATE"
        assert e["low_usd"] <= e["mid_usd"] <= e["high_usd"]

    quote_map = {q["item_id"]: q for q in data["official_quotes"]}
    assert quote_map["CF_CHIPIGNITE_STANDARD"]["unit_amount"] == 14950
    assert quote_map["TT_DIGITAL_TILE"]["currency"] == "EUR"


def test_pdk_env_auto_detection():
    res = subprocess.run(
        ["bash", str(MANUAL_DIR / "pdk_env.sh"), "--print-json"],
        check=True,
        capture_output=True,
        text=True,
    )
    env_info = json.loads(res.stdout)
    assert env_info["LAYOUT_FLOW_POLICY"] == "HUMAN_MANUAL_ONLY_NO_AUTO_LAYOUT"
    assert Path(env_info["MAGIC_BIN"]).is_file()
    assert Path(env_info["NETGEN_BIN"]).is_file()
    assert Path(env_info["KLAYOUT_BIN"]).is_file()
    assert Path(env_info["MAGIC_TECH"]).is_file()
    assert Path(env_info["MAGIC_RC"]).is_file()
    assert Path(env_info["NETGEN_SETUP"]).is_file()
    assert Path(env_info["KLAYOUT_DRC"]).is_file()
    assert env_info["KLAYOUT_MODE"] in {"native", "python_wrapper"}


def test_end_to_end_smoke_drc_lvs_pex_in_scratch(tmp_path: Path):
    scratch = _get_scratch_dir(tmp_path)
    if scratch.exists():
        shutil.rmtree(scratch)
    scratch.mkdir(parents=True, exist_ok=True)

    env_res = subprocess.run(
        ["bash", str(MANUAL_DIR / "pdk_env.sh"), "--print-json"],
        check=True,
        capture_output=True,
        text=True,
    )
    pdk = json.loads(env_res.stdout)

    # 1. Generate explicit manual 2T CMOS inverter smoke fixture (TOOL_SMOKE_FIXTURE_ONLY)
    cell_env = os.environ.copy()
    cell_env["OUT_DIR"] = str(scratch)
    cell_env["CELL_NAME"] = "smoke_inv_2t"
    gen = subprocess.run(
        [
            pdk["MAGIC_BIN"],
            "-noconsole",
            "-dnull",
            "-rcfile",
            pdk["MAGIC_RC"],
            str(MANUAL_DIR / "sample_manual_cell.tcl"),
        ],
        cwd=str(scratch),
        env=cell_env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "SMOKE_CELL_WRITTEN=" in gen.stdout
    mag_file = scratch / "smoke_inv_2t.mag"
    golden_spice = scratch / "smoke_inv_2t_golden.spice"
    assert mag_file.is_file()
    assert golden_spice.is_file()
    assert "TOOL_SMOKE_FIXTURE_ONLY" in golden_spice.read_text(encoding="utf-8")

    # 2. Magic DRC (full) + KLayout DRC
    drc_dir = scratch / "drc"
    drc = subprocess.run(
        [
            "bash",
            str(MANUAL_DIR / "run_drc.sh"),
            "--input",
            str(mag_file),
            "--cell",
            "smoke_inv_2t",
            "--out-dir",
            str(drc_dir),
            "--tool",
            "both",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert drc.returncode == 0, f"DRC failed:\nSTDOUT:\n{drc.stdout}\nSTDERR:\n{drc.stderr}"
    magic_drc = _read_json(drc_dir / "smoke_inv_2t_magic_drc.json")
    assert magic_drc["status"] == "PASS"
    assert magic_drc["total_violations"] == 0
    assert magic_drc["feol_included"] is True
    assert magic_drc["beol_included"] is True

    klayout_drc = _read_json(drc_dir / "smoke_inv_2t_klayout_drc.json")
    if pdk["KLAYOUT_MODE"] == "native":
        assert klayout_drc["status"] == "PASS"
        assert klayout_drc["total_violations"] == 0
        assert klayout_drc["beol_included"] is True
        assert klayout_drc["offgrid_included"] is True
    else:
        assert klayout_drc["status"] == "SKIPPED_PYTHON_WRAPPER_NO_RUBY_DRC"

    # 3. Netgen LVS
    lvs_dir = scratch / "lvs"
    lvs = subprocess.run(
        [
            "bash",
            str(MANUAL_DIR / "run_lvs.sh"),
            "--layout",
            str(mag_file),
            "--schematic",
            str(golden_spice),
            "--cell",
            "smoke_inv_2t",
            "--out-dir",
            str(lvs_dir),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert lvs.returncode == 0, f"LVS failed:\nSTDOUT:\n{lvs.stdout}\nSTDERR:\n{lvs.stderr}"
    lvs_summary = _read_json(lvs_dir / "smoke_inv_2t_lvs_summary.json")
    assert lvs_summary["status"] == "PASS_MATCH_UNIQUE"
    assert lvs_summary["pin_or_property_warning"] is False

    # 4. Magic PEX + ERC
    pex_dir = scratch / "pex"
    pex = subprocess.run(
        [
            "bash",
            str(MANUAL_DIR / "run_pex_erc.sh"),
            "--input",
            str(mag_file),
            "--cell",
            "smoke_inv_2t",
            "--out-dir",
            str(pex_dir),
            "--cthresh",
            "0.01",
            "--rthresh",
            "10",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert pex.returncode == 0, f"PEX/ERC failed:\nSTDOUT:\n{pex.stdout}\nSTDERR:\n{pex.stderr}"
    pex_summary = _read_json(pex_dir / "smoke_inv_2t_pex_erc.json")
    assert pex_summary["status"] == "PASS"
    assert pex_summary["extracted_device_count"] == 2
    assert pex_summary["extracted_cap_count"] > 0
    assert pex_summary["extracted_res_count"] > 0
    assert pex_summary["pwr_gnd_short"] is False
    assert pex_summary["erc_errors"] == []

    # 5. Verify zero stray artifacts dropped inside asic/manual_layout/
    repo_files = sorted(p.name for p in MANUAL_DIR.iterdir())
    assert not any(f.endswith((".ext", ".sim", ".nodes", ".gds", ".mag", ".spice", ".lyrdb")) for f in repo_files)
