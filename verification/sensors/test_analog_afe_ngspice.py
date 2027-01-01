"""
Pytest verification suite for Package F: Analog Biopotential AFE & ADC SPICE
Simulation + Datasheet Comparison (`asic/analog/`).

Invokes real `/opt/homebrew/bin/ngspice` simulations via `run_analog_sims.py`
into an out-of-repo scratch directory and asserts realistic engineering bounds
on every measured metric, netlist provenance labeling, and datasheet comparison.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ANALOG_DIR = REPO_ROOT / "asic" / "analog"

if str(ANALOG_DIR) not in sys.path:
    sys.path.insert(0, str(ANALOG_DIR))

import run_analog_sims  # noqa: E402


@pytest.fixture(scope="module")
def sim_results(tmp_path_factory: pytest.TempPathFactory) -> Dict[str, Any]:
    """Run all ngspice simulations once into scratch/tmp_path outside repo."""
    env_out = os.environ.get("ANALOG_SIM_OUT_DIR")
    if env_out:
        out_dir = Path(env_out) / "pytest_ngspice_run"
    else:
        out_dir = tmp_path_factory.mktemp("analog_afe_ngspice")
    return run_analog_sims.run_all(out_dir=out_dir, mc_runs=8)


def test_netlist_provenance_headers_and_safety_disclaimers(sim_results: Dict[str, Any]) -> None:
    """Every netlist and JSON output must explicitly declare provenance and safety limits."""
    ota_sp = (ANALOG_DIR / "afe_sky130_ota_core.sp").read_text(encoding="utf-8")
    afe_sp = (ANALOG_DIR / "afe_biopotential_chain.sp").read_text(encoding="utf-8")
    adc_sp = (ANALOG_DIR / "adc_sampling_compare.sp").read_text(encoding="utf-8")

    assert "PROVENANCE: transistor-level SKY130" in ota_sp
    assert "sky130_fd_pr__pfet_01v8" in ota_sp
    assert "sky130_fd_pr__nfet_01v8" in ota_sp
    assert "PROVENANCE: hybrid (transistor-level SKY130 LNA core + behavioral" in afe_sp
    assert "PROVENANCE: hybrid (behavioral discrete ADC" in adc_sp

    for txt in (ota_sp, afe_sp, adc_sp):
        assert "not physical silicon measurement" in txt.lower()
        assert "human" in txt.lower()

    assert sim_results["ota_core_sky130"]["provenance"] == "transistor-level SKY130"
    assert "behavioral" in sim_results["afe_biopotential_chain"]["provenance"]
    assert "transistor-level SKY130" in sim_results["afe_biopotential_chain"]["provenance"]
    assert "not physical silicon measurement" in sim_results["simulation_disclaimer"].lower()


@pytest.mark.parametrize("corner", ["tt", "ss", "ff"])
def test_sky130_ota_core_transistor_level_corners(
    sim_results: Dict[str, Any], corner: str
) -> None:
    """Real BSIM4 SKY130 1.8 V OTA must remain saturated, stable, low-noise, and low-power across TT/SS/FF."""
    m = sim_results["ota_core_sky130"]["corners"][corner]

    # DC bias & tail saturation headroom
    assert 0.60 <= m["vout_dc_v"] <= 0.70, f"{corner}: vout_dc_v={m['vout_dc_v']}"
    assert m["vsd_tail_v"] >= 0.15, f"{corner}: tail current source leaving saturation ({m['vsd_tail_v']} V)"

    # Power consumption from 1.8 V supply (wearable budget: < 200 uW)
    assert 50.0 <= m["power_uw"] <= 200.0, f"{corner}: power_uw={m['power_uw']}"

    # Open-loop gain, UGBW, and stability phase margin
    assert m["aol_dc_db"] >= 80.0, f"{corner}: Aol too low ({m['aol_dc_db']} dB)"
    assert 1.0e6 <= m["ugbw_hz"] <= 15.0e6, f"{corner}: UGBW out of expected range ({m['ugbw_hz']} Hz)"
    assert 55.0 <= m["phase_margin_deg"] <= 88.0, f"{corner}: PM={m['phase_margin_deg']} deg"

    # CMRR & PSRR at mains (50/60 Hz) and midband (100 Hz)
    assert m["cmrr_50_db"] >= 75.0, f"{corner}: CMRR@50Hz={m['cmrr_50_db']} dB"
    assert m["cmrr_60_db"] >= 75.0, f"{corner}: CMRR@60Hz={m['cmrr_60_db']} dB"
    assert m["cmrr_midband_db"] >= 75.0
    assert m["psrr_50_db"] >= 80.0, f"{corner}: PSRR@50Hz={m['psrr_50_db']} dB"
    assert m["psrr_60_db"] >= 80.0
    assert m["psrr_midband_db"] >= 80.0

    # Integrated input-referred noise (real unchopped SKY130 BSIM4 thermal + 1/f)
    assert 1.0 <= m["noise_0p5_150hz_uvrms"] <= 10.0, f"{corner}: noise150={m['noise_0p5_150hz_uvrms']}"
    assert m["noise_0p5_500hz_uvrms"] >= m["noise_0p5_150hz_uvrms"]
    assert m["noise_0p5_500hz_uvrms"] <= 12.0

    # Closed-loop 100 mV step settling (1% settling < 2 us, well-damped overshoot < 15%)
    assert 0.695 <= m["vstep_final"] <= 0.705
    assert 0.02 <= m["t_settle_1pct_us"] <= 2.0, f"{corner}: settle={m['t_settle_1pct_us']} us"
    assert -1.0 <= m["overshoot_pct"] <= 15.0


def test_afe_chain_ecg_emg_and_eeg_modes(sim_results: Dict[str, Any]) -> None:
    """Verify selectable PGA gain modes, HPF/LPF corners, noise, CMRR, PSRR, power, and step response."""
    modes = sim_results["afe_biopotential_chain"]["modes"]
    ecg = modes["ecg_emg"]
    eeg = modes["eeg_high_gain"]

    # ECG/EMG mode: ~40 dB (100 V/V), HPF ~0.5 Hz, LPF ~350 Hz
    assert 38.5 <= ecg["gain_midband_db"] <= 41.0
    assert 85.0 <= ecg["gain_midband_vv"] <= 112.0
    assert 0.35 <= ecg["f_hp_hz"] <= 0.65
    assert 300.0 <= ecg["f_lp_hz"] <= 420.0
    assert ecg["cmrr_50_db"] >= 50.0  # bounded realistically by 0.2% Cin mismatch (~54 dB)
    assert ecg["cmrr_60_db"] >= 50.0
    assert ecg["psrr_50_db"] >= 70.0
    assert ecg["psrr_60_db"] >= 70.0
    assert 2.0 <= ecg["noise_0p5_150hz_uvrms"] <= 12.0
    assert 2.5 <= ecg["noise_0p5_500hz_uvrms"] <= 14.0
    assert 80.0 <= ecg["power_uw"] <= 300.0
    assert 0.2 <= ecg["t_step_rise90_ms"] <= 5.0
    assert ecg["clip_flag_max_v"] < 0.2

    # EEG high-gain mode: ~60 dB (1000 V/V), HPF ~0.5 Hz, LPF ~150 Hz
    assert 58.5 <= eeg["gain_midband_db"] <= 61.0
    assert 850.0 <= eeg["gain_midband_vv"] <= 1120.0
    assert 0.35 <= eeg["f_hp_hz"] <= 0.65
    assert 125.0 <= eeg["f_lp_hz"] <= 185.0
    assert eeg["gain_midband_db"] - ecg["gain_midband_db"] == pytest.approx(20.0, abs=0.5)
    assert 2.0 <= eeg["noise_0p5_150hz_uvrms"] <= 12.0
    assert eeg["clip_flag_max_v"] < 0.2


def test_afe_headroom_dc_offset_clipping_and_bypass(sim_results: Dict[str, Any]) -> None:
    """Verify +/-300 mV electrode DC offset tolerance, overload rail clipping + flag, and 0 dB bypass."""
    modes = sim_results["afe_biopotential_chain"]["modes"]
    ecg = modes["ecg_emg"]

    # +/-300 mV electrode differential DC offset rejected without rail saturation or gain collapse
    for key in ("offset_pos_300mv", "offset_neg_300mv"):
        m = modes[key]
        assert abs(m["adc_in_dc_v"] - 0.90) <= 0.02, f"{key}: DC output drifted to {m['adc_in_dc_v']} V"
        assert abs(m["gain_midband_db"] - ecg["gain_midband_db"]) <= 0.5
        assert m["clip_flag_max_v"] < 0.2

    # Large differential overload (15 mV * 100 = 1.5 V > 0.9 V swing) clips inside 1.8 V rail and asserts clip_flag
    ov = modes["overload_clip"]
    assert 1.65 <= ov["vout_max_v"] <= 1.79
    assert 0.01 <= ov["vout_min_v"] <= 0.15
    assert ov["clip_flag_max_v"] >= 1.5, f"Clipping monitor failed to flag overload ({ov['clip_flag_max_v']} V)"

    # Bypass self-test mux delivers ~0 dB (unity gain) directly to ADC node
    byp = modes["bypass_self_test"]
    assert -0.5 <= byp["gain_midband_db"] <= 0.5
    assert 0.95 <= byp["gain_midband_vv"] <= 1.05


def test_afe_monte_carlo_parameter_variation(sim_results: Dict[str, Any]) -> None:
    """Monte Carlo R/C/mismatch + TT/SS/FF corner sweep must stay within realistic engineering bounds."""
    mc = sim_results["afe_biopotential_chain"]["monte_carlo_sweep"]
    assert mc["num_runs"] >= 8
    summary = mc["summary"]

    assert summary["gain_midband_db"]["min"] >= 38.0
    assert summary["gain_midband_db"]["max"] <= 41.5
    assert summary["f_hp_hz"]["min"] >= 0.35
    assert summary["f_hp_hz"]["max"] <= 0.65
    assert summary["f_lp_hz"]["min"] >= 300.0
    assert summary["f_lp_hz"]["max"] <= 410.0
    assert summary["cmrr_50_db"]["min"] >= 45.0
    assert summary["psrr_50_db"]["min"] >= 65.0
    assert summary["noise_0p5_150hz_uvrms"]["max"] <= 12.0
    # Verify non-zero variation actually occurred across runs (not mocked constants)
    assert summary["f_hp_hz"]["stdev"] > 0.0
    assert summary["f_lp_hz"]["stdev"] > 0.0
    assert summary["cmrr_50_db"]["stdev"] > 0.0


def test_adc_sampling_spice_comparison_and_datasheet_matrix(sim_results: Dict[str, Any]) -> None:
    """Verify real switched-cap kickback/settling SPICE comparison and datasheet matrix completeness."""
    adc_spice = sim_results["adc_comparison"]["spice_measured"]
    tradeoff = sim_results["adc_comparison"]["analytical_noise_tradeoff"]
    ds = sim_results["adc_comparison"]["datasheet_comparison"]

    # MCP3204: unbuffered 50 kOhm fails 12-bit settling drastically; buffered 100 Ohm settles < 0.1 LSB
    assert adc_spice["mcp_hi_err_mv"] >= 100.0
    assert adc_spice["mcp_hi_err_lsb"] >= 100.0
    assert adc_spice["mcp_lo_err_mv"] <= 0.1
    assert adc_spice["mcp_lo_err_lsb"] <= 0.15
    assert adc_spice["mcp_hi_kick_mv"] > adc_spice["mcp_lo_kick_mv"]

    # ADS131M04: modulator switching ripple buffered by 10 nF stays < 5 mV
    assert 0.05 <= adc_spice["ads131_ripple_mv"] <= 5.0
    assert adc_spice["ads131_droop_mv"] <= 5.0

    # ADS1299-4: continuous-time 1 GOhm / 300 pA PGA keeps 10 kOhm input error < 10 uV
    assert adc_spice["ads1299_err_uv"] <= 10.0

    # Integrated SKY130 1.8 V TG switch: real signal-dependent charge injection across 0.3 V vs 0.9 V
    assert adc_spice["sky90_settle_err_mv"] <= 0.5
    assert adc_spice["sky30_settle_err_mv"] <= 0.5
    assert adc_spice["sky_chginj_diff_mv"] >= 0.3, (
        "Expected real SKY130 BSIM4 signal-dependent charge injection between 0.3 V and 0.9 V"
    )
    assert 20.0 <= tradeoff["sky130_4pf_ktc_noise_uvrms"] <= 45.0

    # Verified datasheet JSON completeness
    ids = {entry["id"]: entry for entry in ds["adcs"]}
    for required_id in (
        "MCP3204",
        "ADS131M04",
        "ADS1299-4",
        "SKY130_1V8_INTEGRATED_SAR",
        "SKY130_1V8_INTEGRATED_DS",
    ):
        assert required_id in ids

    assert ids["MCP3204"]["resolution_bits"] == 12
    assert ids["MCP3204"]["max_sps_by_vdd"]["2.7V"] == 50000
    assert ids["MCP3204"]["max_sps_by_vdd"]["5.0V"] == 100000
    assert ids["ADS131M04"]["resolution_bits"] == 24
    assert ids["ADS131M04"]["channels"] == 4
    assert ids["ADS131M04"]["power_mw_typical"] == pytest.approx(3.3, abs=0.2)
    assert ids["ADS1299-4"]["resolution_bits"] == 24
    assert ids["ADS1299-4"]["channels"] == 4
    assert ids["ADS1299-4"]["input_referred_noise_uvpp_70hz"] == pytest.approx(1.0, abs=0.1)
    assert ids["ADS1299-4"]["cmrr_db_typical"] == 110
    assert "human" in ds["safety_disclaimer"].lower()
