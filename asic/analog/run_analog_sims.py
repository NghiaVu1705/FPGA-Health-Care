#!/usr/bin/env python3
"""
Automated ngspice simulation runner and metric extractor for HealthCare_System
Package F (Analog AFE & ADC SPICE Simulation + Datasheet Comparison).

All ngspice temporary netlists, .spiceinit, raw files, and logs are written
strictly into `--out-dir` (outside the repository).

PROVENANCE DISCIPLINE:
- `afe_sky130_ota_core.sp`: transistor-level SKY130 (real BSIM4 MOSFETs)
- `afe_biopotential_chain.sp`: hybrid (transistor-level SKY130 LNA core +
  behavioral ESD/PGA/AA-LPF/headroom/bypass)
- `adc_sampling_compare.sp`: hybrid (behavioral discrete ADC switched-cap
  models + transistor-level SKY130 1.8 V CMOS TG track-and-hold switch)
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional


REPO_ANALOG_DIR = Path(__file__).resolve().parent
DEFAULT_NGSPICE = "/opt/homebrew/bin/ngspice"
SKY130_LIB_PLACEHOLDER = "__SKY130_LIB_SPICE__"

SIMULATION_DISCLAIMER = (
    "Pre-silicon SPICE simulation ONLY (not physical silicon measurement). "
    "NEVER connect uncertified circuits or electrodes to a human subject."
)

PROVENANCE = {
    "afe_sky130_ota_core.sp": "transistor-level SKY130",
    "afe_biopotential_chain.sp": (
        "hybrid (transistor-level SKY130 LNA core + "
        "behavioral ESD/PGA/AA-LPF/headroom/bypass)"
    ),
    "adc_sampling_compare.sp": (
        "hybrid (behavioral discrete ADC models + "
        "transistor-level SKY130 1.8 V CMOS TG switch)"
    ),
}


def find_ngspice(explicit: Optional[str] = None) -> str:
    if explicit and Path(explicit).is_file():
        return explicit
    if Path(DEFAULT_NGSPICE).is_file():
        return DEFAULT_NGSPICE
    found = shutil.which("ngspice")
    if found:
        return found
    raise FileNotFoundError(
        f"ngspice executable not found (checked {DEFAULT_NGSPICE} and PATH)"
    )


def find_sky130_lib(explicit: Optional[str] = None) -> str:
    """Dynamically locate SKY130A ngspice model library without hardcoded user paths."""
    candidates: List[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    env_lib = os.environ.get("SKY130_LIB_SPICE")
    if env_lib:
        candidates.append(Path(env_lib))
    pdk_root = os.environ.get("PDK_ROOT")
    if pdk_root:
        candidates.append(
            Path(pdk_root) / "sky130A" / "libs.tech" / "ngspice" / "sky130.lib.spice"
        )
    home = Path.home()
    candidates.append(
        home / ".volare" / "sky130A" / "libs.tech" / "ngspice" / "sky130.lib.spice"
    )
    openroad_root = os.environ.get("OPENROAD_ROOT")
    if openroad_root:
        candidates.append(
            Path(openroad_root)
            / "open_pdks"
            / "sky130A"
            / "libs.tech"
            / "ngspice"
            / "sky130.lib.spice"
        )

    for cand in candidates:
        if cand.is_file():
            return str(cand.resolve())

    checked = ", ".join(str(c) for c in candidates)
    raise FileNotFoundError(
        "SKY130 SPICE library (sky130.lib.spice) not found. "
        f"Set SKY130_LIB_SPICE or PDK_ROOT. Checked: {checked}"
    )


def resolve_sky130_lib(netlist_text: str, sky130_lib: str) -> str:
    """Materialize the portable SKY130 library placeholder with a real path."""
    if SKY130_LIB_PLACEHOLDER in netlist_text:
        return netlist_text.replace(SKY130_LIB_PLACEHOLDER, sky130_lib)
    return netlist_text


def ensure_spiceinit(out_dir: Path) -> None:
    """Create local .spiceinit in out_dir so $HOME is never polluted."""
    out_dir.mkdir(parents=True, exist_ok=True)
    spiceinit = out_dir / ".spiceinit"
    spiceinit.write_text(
        "set ngbehavior=hsa\nset ng_nomodcheck\n", encoding="utf-8"
    )


def run_ngspice_netlist(
    ngspice_bin: str,
    netlist_text: str,
    run_name: str,
    out_dir: Path,
    timeout_s: int = 90,
) -> str:
    """Write netlist into out_dir, execute ngspice -b, and return log text."""
    ensure_spiceinit(out_dir)
    sp_path = out_dir / f"{run_name}.sp"
    log_path = out_dir / f"{run_name}.log"
    sp_path.write_text(netlist_text, encoding="utf-8")

    proc = subprocess.run(
        [ngspice_bin, "-b", str(sp_path), "-o", str(log_path)],
        cwd=str(out_dir),
        capture_output=True,
        text=True,
        timeout=timeout_s,
    )
    log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
    if proc.returncode != 0:
        raise RuntimeError(
            f"ngspice failed for {run_name} (rc={proc.returncode}).\n"
            f"STDERR:\n{proc.stderr}\nLOG TAIL:\n{log_text[-2000:]}"
        )
    if "Simulation interrupted due to error" in log_text:
        raise RuntimeError(
            f"ngspice reported simulation error in {run_name}:\n{log_text[-2000:]}"
        )
    return log_text


def parse_printed_scalars(log_text: str) -> Dict[str, float]:
    """Parse `name = value` lines printed by ngspice `.control` print/meas."""
    pattern = re.compile(
        r"^\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\b"
    )
    values: Dict[str, float] = {}
    for line in log_text.splitlines():
        m = pattern.match(line)
        if m:
            key = m.group(1).lower()
            val = float(m.group(2))
            if math.isfinite(val):
                values[key] = val
    return values


def override_params(netlist_text: str, overrides: Dict[str, Any]) -> str:
    """Replace `.param key=val` declarations in a SPICE netlist copy."""
    out = netlist_text
    for key, val in overrides.items():
        pat = re.compile(rf"(^\.param\s+{re.escape(key)}\s*=\s*)([^\s]+)", re.MULTILINE)
        if not pat.search(out):
            raise ValueError(f"Parameter `.param {key}=...` not found in netlist")
        out = pat.sub(rf"\g<1>{val}", out, count=1)
    return out


def override_corner(netlist_text: str, corner: str) -> str:
    """Replace SKY130 library corner (`tt`, `ss`, `ff`)."""
    pat = re.compile(
        r'(^\.lib\s+"(?:__SKY130_LIB_SPICE__|[^"]*sky130\.lib\.spice)"\s+)(\w+)',
        re.MULTILINE,
    )
    if not pat.search(netlist_text):
        raise ValueError("SKY130 `.lib ... sky130.lib.spice <corner>` line not found")
    return pat.sub(rf"\g<1>{corner}", netlist_text, count=1)


def run_ota_corner_suite(
    ngspice_bin: str, out_dir: Path, sky130_lib: Optional[str] = None
) -> Dict[str, Any]:
    lib_path = sky130_lib or find_sky130_lib()
    src = resolve_sky130_lib(
        (REPO_ANALOG_DIR / "afe_sky130_ota_core.sp").read_text(encoding="utf-8"),
        lib_path,
    )
    corners_out: Dict[str, Dict[str, float]] = {}
    required_keys = [
        "power_uw",
        "vsd_tail_v",
        "vsg_in_v",
        "vout_dc_v",
        "aol_dc_db",
        "ugbw_hz",
        "phase_margin_deg",
        "cmrr_50_db",
        "cmrr_60_db",
        "cmrr_midband_db",
        "psrr_50_db",
        "psrr_60_db",
        "psrr_midband_db",
        "noise_0p5_150hz_uvrms",
        "noise_0p5_500hz_uvrms",
        "vstep_final",
        "t_settle_1pct_us",
        "overshoot_pct",
    ]
    for corner in ("tt", "ss", "ff"):
        text = override_corner(src, corner)
        log = run_ngspice_netlist(ngspice_bin, text, f"ota_core_{corner}", out_dir)
        vals = parse_printed_scalars(log)
        missing = [k for k in required_keys if k not in vals]
        if missing:
            raise RuntimeError(f"OTA corner {corner} missing metrics: {missing}")
        corners_out[corner] = {k: round(vals[k], 6) for k in required_keys}

    return {
        "netlist": "asic/analog/afe_sky130_ota_core.sp",
        "provenance": PROVENANCE["afe_sky130_ota_core.sp"],
        "supply_v": 1.8,
        "temp_c": 27.0,
        "corners": corners_out,
    }


def _extract_afe_metrics(vals: Dict[str, float], expect_bandpass: bool = True) -> Dict[str, Optional[float]]:
    keys = [
        "power_uw",
        "lna_out_dc_v",
        "adc_in_dc_v",
        "clip_flag_dc_v",
        "gain_midband_db",
        "gain_midband_vv",
        "f_hp_hz",
        "f_lp_hz",
        "cmrr_midband_db",
        "cmrr_50_db",
        "cmrr_60_db",
        "psrr_midband_db",
        "psrr_50_db",
        "psrr_60_db",
        "noise_0p5_150hz_uvrms",
        "noise_0p5_500hz_uvrms",
        "vout_max_v",
        "vout_min_v",
        "clip_flag_max_v",
        "t_step_rise90_ms",
    ]
    required = [
        "power_uw",
        "adc_in_dc_v",
        "gain_midband_db",
        "gain_midband_vv",
        "vout_max_v",
        "vout_min_v",
        "clip_flag_max_v",
    ]
    if expect_bandpass:
        required += [
            "f_hp_hz",
            "f_lp_hz",
            "cmrr_50_db",
            "cmrr_60_db",
            "psrr_50_db",
            "psrr_60_db",
            "noise_0p5_150hz_uvrms",
            "noise_0p5_500hz_uvrms",
            "t_step_rise90_ms",
        ]
    missing = [k for k in required if k not in vals]
    if missing:
        raise RuntimeError(f"AFE chain run missing metrics: {missing}")
    return {k: (round(vals[k], 6) if k in vals else None) for k in keys}


def run_afe_chain_suite(
    ngspice_bin: str,
    out_dir: Path,
    mc_runs: int = 8,
    sky130_lib: Optional[str] = None,
) -> Dict[str, Any]:
    lib_path = sky130_lib or find_sky130_lib()
    src = resolve_sky130_lib(
        (REPO_ANALOG_DIR / "afe_biopotential_chain.sp").read_text(encoding="utf-8"),
        lib_path,
    )

    modes_cfg: Dict[str, Dict[str, Any]] = {
        "ecg_emg": {
            "params": {
                "pga_gain": 2.5,
                "c_aa1": "6.42n",
                "c_aa2": "3.21n",
                "bypass_en": 0,
                "voff_dc": 0.0,
                "vdiff_tran_amp": "1.0m",
            },
            "expect_bandpass": True,
        },
        "eeg_high_gain": {
            "params": {
                "pga_gain": 25.0,
                "c_aa1": "15.0n",
                "c_aa2": "7.5n",
                "bypass_en": 0,
                "voff_dc": 0.0,
                "vdiff_tran_amp": "0.1m",
            },
            "expect_bandpass": True,
        },
        "offset_pos_300mv": {
            "params": {
                "pga_gain": 2.5,
                "c_aa1": "6.42n",
                "c_aa2": "3.21n",
                "bypass_en": 0,
                "voff_dc": 0.30,
                "vdiff_tran_amp": "1.0m",
            },
            "expect_bandpass": True,
        },
        "offset_neg_300mv": {
            "params": {
                "pga_gain": 2.5,
                "c_aa1": "6.42n",
                "c_aa2": "3.21n",
                "bypass_en": 0,
                "voff_dc": -0.30,
                "vdiff_tran_amp": "1.0m",
            },
            "expect_bandpass": True,
        },
        "overload_clip": {
            "params": {
                "pga_gain": 2.5,
                "c_aa1": "6.42n",
                "c_aa2": "3.21n",
                "bypass_en": 0,
                "voff_dc": 0.0,
                "vdiff_tran_amp": "15.0m",
            },
            "expect_bandpass": True,
        },
        "bypass_self_test": {
            "params": {
                "pga_gain": 2.5,
                "bypass_en": 1,
                "voff_dc": 0.0,
                "vdiff_tran_amp": "100m",
            },
            "expect_bandpass": False,
        },
    }

    mode_results: Dict[str, Any] = {}
    for mode_name, cfg in modes_cfg.items():
        text = override_params(src, cfg["params"])
        log = run_ngspice_netlist(ngspice_bin, text, f"afe_chain_{mode_name}", out_dir)
        vals = parse_printed_scalars(log)
        mode_results[mode_name] = _extract_afe_metrics(
            vals, expect_bandpass=cfg["expect_bandpass"]
        )

    # Deterministic-seed Monte Carlo R/C/mismatch parameter variation sweep (ECG/EMG mode)
    rng = random.Random(42)
    mc_samples: List[Dict[str, float]] = []
    for idx in range(mc_runs):
        r_tol = round(rng.uniform(0.98, 1.02), 5)      # +/-2% resistor tolerance
        c_tol = round(rng.uniform(0.97, 1.03), 5)      # +/-3% capacitor tolerance
        rf_tol = round(rng.uniform(0.85, 1.15), 5)     # +/-15% pseudo-resistor spread
        c_mis = round(rng.uniform(0.0005, 0.005), 6)   # 0.05%-0.5% cap mismatch
        corner = ("tt", "ss", "ff")[idx % 3]
        text = override_corner(src, corner)
        text = override_params(
            text,
            {
                "pga_gain": 2.5,
                "c_aa1": "6.42n",
                "c_aa2": "3.21n",
                "bypass_en": 0,
                "r_tol": r_tol,
                "c_tol": c_tol,
                "rf_tol": rf_tol,
                "c_mis": c_mis,
            },
        )
        log = run_ngspice_netlist(ngspice_bin, text, f"afe_chain_mc_{idx}", out_dir)
        vals = parse_printed_scalars(log)
        mc_samples.append(
            {
                "run": idx,
                "corner": corner,
                "r_tol": r_tol,
                "c_tol": c_tol,
                "rf_tol": rf_tol,
                "c_mis": c_mis,
                "gain_midband_db": round(vals["gain_midband_db"], 4),
                "f_hp_hz": round(vals["f_hp_hz"], 5),
                "f_lp_hz": round(vals["f_lp_hz"], 3),
                "cmrr_50_db": round(vals["cmrr_50_db"], 3),
                "psrr_50_db": round(vals["psrr_50_db"], 3),
                "noise_0p5_150hz_uvrms": round(vals["noise_0p5_150hz_uvrms"], 4),
                "power_uw": round(vals["power_uw"], 3),
            }
        )

    mc_summary: Dict[str, Dict[str, float]] = {}
    for metric in (
        "gain_midband_db",
        "f_hp_hz",
        "f_lp_hz",
        "cmrr_50_db",
        "psrr_50_db",
        "noise_0p5_150hz_uvrms",
        "power_uw",
    ):
        series = [float(s[metric]) for s in mc_samples]
        mc_summary[metric] = {
            "min": round(min(series), 5),
            "max": round(max(series), 5),
            "mean": round(statistics.mean(series), 5),
            "stdev": round(statistics.stdev(series), 5) if len(series) > 1 else 0.0,
        }

    return {
        "netlist": "asic/analog/afe_biopotential_chain.sp",
        "provenance": PROVENANCE["afe_biopotential_chain.sp"],
        "supply_v": 1.8,
        "modes": mode_results,
        "monte_carlo_sweep": {
            "seed": 42,
            "num_runs": mc_runs,
            "scope": (
                "Simulated R(+/-2%), C(+/-3%), pseudo-R(+/-15%), "
                "Cin mismatch(0.05-0.5%), and SKY130 TT/SS/FF corners"
            ),
            "summary": mc_summary,
            "samples": mc_samples,
        },
    }


def run_adc_compare_suite(
    ngspice_bin: str, out_dir: Path, sky130_lib: Optional[str] = None
) -> Dict[str, Any]:
    lib_path = sky130_lib or find_sky130_lib()
    src = resolve_sky130_lib(
        (REPO_ANALOG_DIR / "adc_sampling_compare.sp").read_text(encoding="utf-8"),
        lib_path,
    )
    log = run_ngspice_netlist(ngspice_bin, src, "adc_sampling_compare", out_dir)
    vals = parse_printed_scalars(log)

    keys = [
        "mcp_hi_kick_mv",
        "mcp_hi_err_mv",
        "mcp_hi_err_lsb",
        "mcp_lo_kick_mv",
        "mcp_lo_err_mv",
        "mcp_lo_err_lsb",
        "ads131_ripple_mv",
        "ads131_droop_mv",
        "ads1299_err_uv",
        "sky90_settle_err_mv",
        "sky90_chginj_mv",
        "sky90_kick_mv",
        "sky30_settle_err_mv",
        "sky30_chginj_mv",
        "sky_chginj_diff_mv",
    ]
    missing = [k for k in keys if k not in vals]
    if missing:
        raise RuntimeError(f"ADC comparison netlist missing metrics: {missing}")

    # Analytical physics checks (kT/C and quantization noise floors)
    k_b = 1.380649e-23
    temp_k = 300.15
    c_dac_sky130 = 4.0e-12
    ktc_sky130_uvrms = math.sqrt(k_b * temp_k / c_dac_sky130) * 1e6
    lsb_mcp3204_3v3_uv = (3.3 / 4096.0) * 1e6
    qnoise_mcp3204_uvrms = lsb_mcp3204_3v3_uv / math.sqrt(12.0)
    lsb_sky130_12b_1v8_uv = (1.8 / 4096.0) * 1e6
    qnoise_sky130_12b_uvrms = lsb_sky130_12b_1v8_uv / math.sqrt(12.0)

    datasheet_path = REPO_ANALOG_DIR / "adc_datasheet_comparison.json"
    datasheet_matrix = json.loads(datasheet_path.read_text(encoding="utf-8"))

    return {
        "netlist": "asic/analog/adc_sampling_compare.sp",
        "provenance": PROVENANCE["adc_sampling_compare.sp"],
        "spice_measured": {k: round(vals[k], 6) for k in keys},
        "analytical_noise_tradeoff": {
            "mcp3204_1lsb_3v3_uv": round(lsb_mcp3204_3v3_uv, 3),
            "mcp3204_quant_noise_uvrms": round(qnoise_mcp3204_uvrms, 3),
            "sky130_12b_1v8_1lsb_uv": round(lsb_sky130_12b_1v8_uv, 3),
            "sky130_12b_quant_noise_uvrms": round(qnoise_sky130_12b_uvrms, 3),
            "sky130_4pf_ktc_noise_uvrms": round(ktc_sky130_uvrms, 3),
            "sky130_chginj_span_12b_lsb": round(
                vals["sky_chginj_diff_mv"] / (1800.0 / 4096.0), 3
            ),
        },
        "datasheet_comparison": datasheet_matrix,
    }


def run_all(
    out_dir: Path,
    ngspice_path: Optional[str] = None,
    mc_runs: int = 8,
    json_out: Optional[Path] = None,
    sky130_lib_path: Optional[str] = None,
) -> Dict[str, Any]:
    out_dir = out_dir.resolve()
    if REPO_ANALOG_DIR in out_dir.parents or out_dir == REPO_ANALOG_DIR:
        raise ValueError(
            f"Refusing to place ngspice scratch outputs inside repo directory: {out_dir}"
        )

    ngspice_bin = find_ngspice(ngspice_path)
    sky130_lib = find_sky130_lib(sky130_lib_path)

    ver_proc = subprocess.run(
        [ngspice_bin, "--version"], capture_output=True, text=True, timeout=15
    )
    ngspice_ver = (
        next((ln.strip() for ln in ver_proc.stdout.splitlines() if "ngspice" in ln), "ngspice")
    )

    results: Dict[str, Any] = {
        "schema_version": "1.0",
        "tool": {
            "ngspice_bin": ngspice_bin,
            "ngspice_version": ngspice_ver,
            "sky130_lib": sky130_lib,
        },
        "simulation_disclaimer": SIMULATION_DISCLAIMER,
        "provenance_summary": PROVENANCE,
        "ota_core_sky130": run_ota_corner_suite(
            ngspice_bin, out_dir, sky130_lib=sky130_lib
        ),
        "afe_biopotential_chain": run_afe_chain_suite(
            ngspice_bin, out_dir, mc_runs=mc_runs, sky130_lib=sky130_lib
        ),
        "adc_comparison": run_adc_compare_suite(
            ngspice_bin, out_dir, sky130_lib=sky130_lib
        ),
    }

    target_json = json_out if json_out else (out_dir / "analog_sim_results.json")
    target_json.parent.mkdir(parents=True, exist_ok=True)
    target_json.write_text(json.dumps(results, indent=2), encoding="utf-8")
    return results


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run HealthCare_System analog AFE & ADC ngspice simulations."
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Scratch directory for all ngspice logs/tmp files (NEVER inside repo).",
    )
    parser.add_argument(
        "--ngspice",
        type=str,
        default=None,
        help="Path to ngspice binary (auto-detected by default).",
    )
    parser.add_argument(
        "--mc-runs",
        type=int,
        default=8,
        help="Number of deterministic Monte Carlo parameter variation runs (default: 8).",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="Output JSON summary path (defaults to <out-dir>/analog_sim_results.json).",
    )
    parser.add_argument(
        "--sky130-lib",
        type=str,
        default=None,
        help="Path to sky130.lib.spice (auto-discovered via env/PDK_ROOT/$HOME/.volare by default).",
    )
    args = parser.parse_args(argv)

    out_dir = (
        args.out_dir
        if args.out_dir is not None
        else Path(tempfile.mkdtemp(prefix="analog_afe_sims_"))
    )
    results = run_all(
        out_dir=out_dir,
        ngspice_path=args.ngspice,
        mc_runs=args.mc_runs,
        json_out=args.json_out,
        sky130_lib_path=args.sky130_lib,
    )

    ota_tt = results["ota_core_sky130"]["corners"]["tt"]
    ecg = results["afe_biopotential_chain"]["modes"]["ecg_emg"]
    eeg = results["afe_biopotential_chain"]["modes"]["eeg_high_gain"]
    adc = results["adc_comparison"]["spice_measured"]
    print(f"[analog-sim] ngspice: {results['tool']['ngspice_version']}")
    print(
        f"[analog-sim] SKY130 OTA (TT): Aol={ota_tt['aol_dc_db']:.2f} dB, "
        f"UGBW={ota_tt['ugbw_hz']/1e6:.2f} MHz, PM={ota_tt['phase_margin_deg']:.1f} deg, "
        f"CMRR@50Hz={ota_tt['cmrr_50_db']:.1f} dB, PSRR@50Hz={ota_tt['psrr_50_db']:.1f} dB, "
        f"Noise(0.5-150Hz)={ota_tt['noise_0p5_150hz_uvrms']:.2f} uVrms, "
        f"Pwr={ota_tt['power_uw']:.1f} uW"
    )
    print(
        f"[analog-sim] AFE ECG/EMG: Gain={ecg['gain_midband_db']:.2f} dB, "
        f"BW={ecg['f_hp_hz']:.3f}-{ecg['f_lp_hz']:.1f} Hz, "
        f"CMRR@50Hz={ecg['cmrr_50_db']:.1f} dB, Noise(0.5-150Hz)={ecg['noise_0p5_150hz_uvrms']:.2f} uVrms"
    )
    print(
        f"[analog-sim] AFE EEG: Gain={eeg['gain_midband_db']:.2f} dB, "
        f"BW={eeg['f_hp_hz']:.3f}-{eeg['f_lp_hz']:.1f} Hz, "
        f"CMRR@50Hz={eeg['cmrr_50_db']:.1f} dB, Noise(0.5-150Hz)={eeg['noise_0p5_150hz_uvrms']:.2f} uVrms"
    )
    print(
        f"[analog-sim] ADC Compare: MCP3204 hi-Z err={adc['mcp_hi_err_mv']:.1f} mV "
        f"vs buffered={adc['mcp_lo_err_mv']:.4f} mV | SKY130 TG chg-inj span={adc['sky_chginj_diff_mv']:.3f} mV"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
