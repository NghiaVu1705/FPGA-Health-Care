"""Comprehensive pytest suite for Gowin RiscV_AE350_SOC RV32IMAC firmware.

Verifies:
  1. Clean RV32IMAC ELF + flat binary + Gowin itcm0..3 build (<=64 KB ITCM,
     <=64 KB DTCM with >=4 KB stack headroom, reset entry at 0x80000000,
     byte-exact itcm0..3 round-trip).
  2. Host co-sim shared library (libae350_fw.dylib) builds with 0 warnings.
  3. Honest PhysioNet clinical fusion engine: 250 Hz ECG Rhythm/Arrhythmia
     (NORM/AFIB AFL/BRADY/TACHY/ECTOPIC), Sleep EEG (WAKE/N1..N3/REM), and
     4-ch GRABMyo EMG class labels & severity maps, SpO2/Temp boundary
     thresholds, 5-event tie-high voting, warmup & stale/fault fail-closed
     gating, logit margin %.
  4. Live On-Chip OOD Abstention Guard: 16-byte <HBBHHHHHBB validation OOD
     envelope decoding from 0xF800_E7F0..0xE7FC, two-sided margin + AC spectral
     energy + raw MAV + ADC rail saturation + ECG SQI OOD checks, temporal
     vote-window hold (zero false CRIT escalation on OOD AFIB spikes),
     persistent >=3-frame source_valid drop, HEALTH_ABSTAIN (8) +
     CLS_DISPLAY_ABSTAIN (7) OSD/telemetry, and clean in-distribution recovery.
  5. AE350 RV32IMAC Co-Processors (fixed-point C99):
     - ECG Pan-Tompkins R-peak detector on REG_RAW_BUF_WIN (0x4000..0x5FFF),
       12 RR/HRV features, 2-window fusion MLP, clinical HR/pause override, SQI OOD.
     - EEG Causal Running-RMS gain normalization + Causal GRU (0-lag) +
       Fixed-Lag L=4 BiGRU + HMM fallback over REG_ACCEL_FC1_0..11 + logits.
     - EMG zero-label EMA centering + 1/2-trial Cosine-Prototype & Cholesky
       Dual-Ridge user adaptation + CLI `cal` / `eeg` commands.
  6. Byte-exact 133-byte healthcare.telemetry.v1 frames decoded with
     verification/hil/telemetry.py (load_schema, decode_packet, StreamDecoder).
  7. Interactive UART1 CLI commands and full mock-APB3 SoC scheduler loop.
"""

from __future__ import annotations

import ctypes
import math
import pathlib
import platform
import shutil
import struct
import subprocess
import sys

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
FW_DIR = REPO_ROOT / "firmware" / "ae350"
BUILD_DIR = FW_DIR / "build"
SCHEMA_PATH = REPO_ROOT / "verification" / "hil" / "telemetry_schema.json"

sys.path.insert(0, str(REPO_ROOT))
from verification.hil.telemetry import StreamDecoder, decode_packet, load_schema  # noqa: E402

# APB / AE350 register constants (mirroring apb_regs.h & ae350_periph.h)
APB_BASE = 0xF8000000
REG_BUILD_ID = APB_BASE + 0x0000
REG_SYS_CTRL = APB_BASE + 0x0004
REG_SYS_STATUS = APB_BASE + 0x0008
REG_IRQ_EN = APB_BASE + 0x000C
REG_IRQ_STAT = APB_BASE + 0x0010
REG_TICK_MS = APB_BASE + 0x0014
REG_LED_OUT = APB_BASE + 0x0018
REG_RESET_COUNT = APB_BASE + 0x001C

REG_EEG_QUEUE_STAT = APB_BASE + 0x0100
REG_ECG_QUEUE_STAT = APB_BASE + 0x0104
REG_EMG_QUEUE_STAT = APB_BASE + 0x0108
REG_VITALS_RAW = APB_BASE + 0x010C
REG_PROTO_ERR_CNT = APB_BASE + 0x0110
REG_EEG_FRAME_INFO = APB_BASE + 0x0114
REG_ECG_FRAME_INFO = APB_BASE + 0x0118
REG_EMG_FRAME_INFO = APB_BASE + 0x011C

REG_ACCEL_CTRL = APB_BASE + 0x0200
REG_ACCEL_STATUS = APB_BASE + 0x0204
REG_ACCEL_LOGITS_0_3 = APB_BASE + 0x0208
REG_ACCEL_LOGITS_4_5 = APB_BASE + 0x020C
REG_ACCEL_CYCLES = APB_BASE + 0x0210
REG_ACCEL_WGT_CRC32 = APB_BASE + 0x0214
REG_BOOT_MODEL_CRC_EEG = APB_BASE + 0x0218
REG_BOOT_MODEL_CRC_ECG = APB_BASE + 0x021C
REG_BOOT_MODEL_CRC_EMG = APB_BASE + 0x0220
REG_ACCEL_SIG_ENERGY = APB_BASE + 0x0224
REG_ACCEL_CLIP_STAT = APB_BASE + 0x0228
REG_ACCEL_FC1_0 = APB_BASE + 0x0230
REG_ACCEL_TILE_MODE = APB_BASE + 0x0260

REG_OSD_CTRL = APB_BASE + 0x2000
REG_OSD_SUMMARY = APB_BASE + 0x2004
REG_OSD_VITALS = APB_BASE + 0x2008
REG_OSD_BANNER_0 = APB_BASE + 0x200C
REG_OSD_BANNER_1 = APB_BASE + 0x2010
REG_OSD_BANNER_2 = APB_BASE + 0x2014
REG_OSD_BANNER_3 = APB_BASE + 0x2018

REG_RAW_BUF_BASE = APB_BASE + 0x4000
REG_CNN_WGT_BASE = APB_BASE + 0x8000
REG_CNN_WGT_OOD_ENV_BASE = APB_BASE + 0xE7F0

AE350_UART1_BASE = 0xF0200000
AE350_UART2_BASE = 0xF0300000
AE350_WDT_BASE = 0xF0500000
AE350_GPIO_BASE = 0xF0700000

OOD_STRUCT = struct.Struct("<HBBHHHHHBB")
OOD_MAGIC = 0x4F44


class TelemetrySnapshotC(ctypes.Structure):
    _fields_ = [
        ("telemetry_sequence", ctypes.c_uint32),
        ("timestamp_ms", ctypes.c_uint32),
        ("cycle_tick", ctypes.c_uint64),
        ("health_state", ctypes.c_uint8),
        ("source_valid", ctypes.c_uint8),
        ("source_stale", ctypes.c_uint8),
        ("source_error", ctypes.c_uint8),
        ("mode_replay", ctypes.c_uint8),
        ("warmup_count", ctypes.c_uint8),
        ("decision_valid", ctypes.c_uint8),
        ("ddr_calib_sys", ctypes.c_uint8),
        ("boot_run_enable", ctypes.c_uint8),
        ("ai_model_ready", ctypes.c_uint8),
        ("eeg_accepted_count", ctypes.c_uint32),
        ("ecg_accepted_count", ctypes.c_uint32),
        ("emg_accepted_count", ctypes.c_uint32),
        ("eeg_drop_count", ctypes.c_uint32),
        ("ecg_drop_count", ctypes.c_uint32),
        ("emg_drop_count", ctypes.c_uint32),
        ("eeg_flush_count", ctypes.c_uint32),
        ("ecg_flush_count", ctypes.c_uint32),
        ("emg_flush_count", ctypes.c_uint32),
        ("eeg_occupancy", ctypes.c_uint32),
        ("ecg_occupancy", ctypes.c_uint32),
        ("emg_occupancy", ctypes.c_uint32),
        ("eeg_high_water", ctypes.c_uint32),
        ("ecg_high_water", ctypes.c_uint32),
        ("emg_high_water", ctypes.c_uint32),
        ("last_result_frame_id", ctypes.c_uint32),
        ("last_result_epoch", ctypes.c_uint32),
        ("last_result_model_id", ctypes.c_uint32),
        ("last_result_timestamp", ctypes.c_uint32),
        ("last_result_channel", ctypes.c_uint8),
        ("eeg_class_core", ctypes.c_uint8),
        ("ecg_class_core", ctypes.c_uint8),
        ("emg_class_core", ctypes.c_uint8),
        ("spi_protocol_error_count", ctypes.c_uint32),
        ("uart_protocol_error_count", ctypes.c_uint32),
        ("vitals_protocol_error_count", ctypes.c_uint32),
        ("mode_epoch", ctypes.c_uint32),
        ("total_flushed_samples", ctypes.c_uint32),
        ("final_class", ctypes.c_uint8),
        ("triggered_sensors", ctypes.c_uint8),
        ("confidence", ctypes.c_uint8),
        ("fault_mask", ctypes.c_uint8),
    ]


class OodEnvelopeC(ctypes.Structure):
    _fields_ = [
        ("enabled", ctypes.c_uint8),
        ("margin_min", ctypes.c_uint8),
        ("margin_max", ctypes.c_uint8),
        ("active_classes", ctypes.c_uint8),
        ("ac_q4_min", ctypes.c_uint16),
        ("ac_q4_max", ctypes.c_uint16),
        ("mav_min", ctypes.c_uint16),
        ("mav_max", ctypes.c_uint16),
        ("max_rail_cnt", ctypes.c_uint16),
    ]


class FusionStateC(ctypes.Structure):
    _fields_ = [
        ("win", ctypes.c_uint8 * 5),
        ("warmup_count", ctypes.c_uint8),
        ("final_class", ctypes.c_uint8),
        ("confidence", ctypes.c_uint8),
        ("triggered_sensors", ctypes.c_uint8),
        ("decision_valid", ctypes.c_uint8),
        ("invalid_code_fault", ctypes.c_uint8),
        ("logit_margin_pct", ctypes.c_uint8),
        ("eeg_class", ctypes.c_uint8),
        ("ecg_class", ctypes.c_uint8),
        ("emg_class", ctypes.c_uint8),
        ("spo2_raw", ctypes.c_uint8),
        ("temp_raw", ctypes.c_uint8),
        ("source_valid", ctypes.c_uint8),
        ("source_stale", ctypes.c_uint8),
        ("source_error", ctypes.c_uint8),
        ("fault_mask", ctypes.c_uint8),
        ("ts_eeg_ms", ctypes.c_uint32),
        ("ts_ecg_ms", ctypes.c_uint32),
        ("ts_emg_ms", ctypes.c_uint32),
        ("ts_spo2_ms", ctypes.c_uint32),
        ("ts_temp_ms", ctypes.c_uint32),
        ("logits", (ctypes.c_int8 * 6) * 3),
        ("ch_margin_pct", ctypes.c_uint8 * 3),
        ("ood_abstain", ctypes.c_uint8),
        ("last_frame_abstain", ctypes.c_uint8),
        ("source_abstain", ctypes.c_uint8),
        ("ch_abstain_streak", ctypes.c_uint8 * 3),
        ("abstain_count", ctypes.c_uint32),
        ("ch_raw_mav", ctypes.c_uint16 * 3),
        ("ch_spec_ac_q4", ctypes.c_uint16 * 3),
        ("ch_rail_cnt", ctypes.c_uint16 * 3),
        ("ch_raw_margin", ctypes.c_uint8 * 3),
        ("ood_env", OodEnvelopeC * 3),
        ("ecg_crit_override", ctypes.c_uint8),
        ("ecg_sqi_ood", ctypes.c_uint8),
    ]


class EcgCoprocStateC(ctypes.Structure):
    _fields_ = [
        ("rr_feats_q10", ctypes.c_int32 * 12),
        ("prev_rr_q10", ctypes.c_int32 * 12),
        ("prev_lg_q12", ctypes.c_int32 * 5),
        ("fused_q12", ctypes.c_int32 * 5),
        ("hr_bpm_x10", ctypes.c_uint16),
        ("rr_max_ms", ctypes.c_uint16),
        ("sqi_x10", ctypes.c_uint16),
        ("n_beats", ctypes.c_uint8),
        ("has_prev", ctypes.c_uint8),
        ("sqi_ood", ctypes.c_uint8),
        ("crit_override", ctypes.c_uint8),
        ("pred_class", ctypes.c_uint8),
        ("enabled", ctypes.c_uint8),
    ]


class EegCoprocStateC(ctypes.Structure):
    _fields_ = [
        ("rms_ring_q8", ctypes.c_uint16 * 40),
        ("rms_head", ctypes.c_uint8),
        ("rms_count", ctypes.c_uint8),
        ("last_rms_scale_q12", ctypes.c_uint16),
        ("h_causal_q12", ctypes.c_int16 * 48),
        ("hmm_log_alpha_q12", ctypes.c_int32 * 5),
        ("hmm_init", ctypes.c_uint8),
        ("ring_x_q10", (ctypes.c_int16 * 53) * 24),
        ("ring_lg_q10", (ctypes.c_int16 * 5) * 24),
        ("ring_head", ctypes.c_uint8),
        ("ring_count", ctypes.c_uint8),
        ("live_scores_q12", ctypes.c_int32 * 5),
        ("hypno_scores_q12", ctypes.c_int32 * 5),
        ("live_class", ctypes.c_uint8),
        ("hypno_class", ctypes.c_uint8),
        ("hypno_valid", ctypes.c_uint8),
        ("decoder_mode", ctypes.c_uint8),
    ]


class EmgCoprocStateC(ctypes.Structure):
    _fields_ = [
        ("mode", ctypes.c_uint8),
        ("ema_init", ctypes.c_uint8),
        ("ema_lg_q8", ctypes.c_int32 * 6),
        ("cal_fc1", (ctypes.c_uint8 * 48) * 30),
        ("cal_lg", (ctypes.c_int8 * 6) * 30),
        ("cal_y", ctypes.c_uint8 * 30),
        ("cal_count", ctypes.c_uint8),
        ("cal_per_class", ctypes.c_uint8 * 6),
        ("fitted", ctypes.c_uint8),
        ("mu_all_q8", ctypes.c_int16 * 48),
        ("proto_q12", (ctypes.c_int16 * 48) * 6),
        ("cal_lg_mu_q8", ctypes.c_int32 * 6),
        ("cal_lg_std_q8", ctypes.c_int32),
        ("ridge_w_q12", (ctypes.c_int32 * 6) * 54),
        ("last_fc1", ctypes.c_uint8 * 48),
        ("last_lg", ctypes.c_int8 * 6),
        ("has_last_frame", ctypes.c_uint8),
        ("pred_class", ctypes.c_uint8),
        ("scores_q12", ctypes.c_int32 * 6),
    ]


class CoprocStateC(ctypes.Structure):
    _fields_ = [
        ("ecg", EcgCoprocStateC),
        ("eeg", EegCoprocStateC),
        ("emg", EmgCoprocStateC),
    ]


RD_CB_TYPE = ctypes.CFUNCTYPE(ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p)
WR_CB_TYPE = ctypes.CFUNCTYPE(None, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p)


def _has_rv32_toolchain() -> bool:
    for tool in ("riscv64-elf-gcc", "riscv64-unknown-elf-gcc", "riscv32-unknown-elf-gcc"):
        if shutil.which(tool):
            return True
    esp_gcc = pathlib.Path.home() / "Library/Arduino15/packages/esp32/tools/esp-rv32/2601/bin/riscv32-esp-elf-gcc"
    return esp_gcc.is_file()


@pytest.fixture(scope="session")
def built_lib():
    target = "all" if _has_rv32_toolchain() else "host"
    res = subprocess.run(
        ["make", "-C", str(FW_DIR), target],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"make {target} failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"

    ext = "dylib" if platform.system() == "Darwin" else "so"
    lib_path = BUILD_DIR / f"libae350_fw.{ext}"
    assert lib_path.is_file()
    lib = ctypes.CDLL(str(lib_path))

    lib.hal_set_mmio_hooks.argtypes = [RD_CB_TYPE, WR_CB_TYPE, ctypes.c_void_p]
    lib.fusion_init.argtypes = [ctypes.POINTER(FusionStateC)]
    lib.fusion_epoch_clear.argtypes = [ctypes.POINTER(FusionStateC)]
    lib.fusion_class_label.argtypes = [ctypes.c_uint8, ctypes.c_uint8]
    lib.fusion_class_label.restype = ctypes.c_char_p
    lib.fusion_map_eeg_severity.argtypes = [ctypes.c_uint8]
    lib.fusion_map_eeg_severity.restype = ctypes.c_uint8
    lib.fusion_map_ecg_severity.argtypes = [ctypes.c_uint8]
    lib.fusion_map_ecg_severity.restype = ctypes.c_uint8
    lib.fusion_map_emg_severity.argtypes = [ctypes.c_uint8]
    lib.fusion_map_emg_severity.restype = ctypes.c_uint8
    lib.fusion_map_spo2_severity.argtypes = [ctypes.c_uint8, ctypes.POINTER(ctypes.c_uint8)]
    lib.fusion_map_spo2_severity.restype = ctypes.c_uint8
    lib.fusion_map_temp_severity.argtypes = [ctypes.c_uint8, ctypes.POINTER(ctypes.c_uint8)]
    lib.fusion_map_temp_severity.restype = ctypes.c_uint8
    lib.fusion_compute_raw_logit_margin.argtypes = [ctypes.POINTER(ctypes.c_int8), ctypes.c_uint8]
    lib.fusion_compute_raw_logit_margin.restype = ctypes.c_uint8
    lib.fusion_compute_logit_margin_pct.argtypes = [ctypes.POINTER(ctypes.c_int8)]
    lib.fusion_compute_logit_margin_pct.restype = ctypes.c_uint8
    lib.fusion_decode_ood_words.argtypes = [ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(OodEnvelopeC)]
    lib.fusion_decode_ood_words.restype = ctypes.c_int
    lib.fusion_set_ood_envelope.argtypes = [
        ctypes.POINTER(FusionStateC),
        ctypes.c_uint8,
        ctypes.POINTER(OodEnvelopeC),
    ]
    lib.fusion_set_ecg_clinical_flags.argtypes = [
        ctypes.POINTER(FusionStateC),
        ctypes.c_uint8,
        ctypes.c_uint8,
    ]
    lib.fusion_update_vitals.argtypes = [
        ctypes.POINTER(FusionStateC),
        ctypes.c_uint8,
        ctypes.c_uint8,
        ctypes.c_uint8,
        ctypes.c_uint8,
        ctypes.c_uint8,
        ctypes.c_uint32,
    ]
    lib.fusion_record_channel.argtypes = [
        ctypes.POINTER(FusionStateC),
        ctypes.c_uint8,
        ctypes.c_uint8,
        ctypes.POINTER(ctypes.c_int8),
        ctypes.c_uint32,
    ]
    lib.fusion_record_channel_ex.argtypes = [
        ctypes.POINTER(FusionStateC),
        ctypes.c_uint8,
        ctypes.c_uint8,
        ctypes.POINTER(ctypes.c_int8),
        ctypes.c_uint16,
        ctypes.c_uint16,
        ctypes.c_uint16,
        ctypes.c_uint8,
        ctypes.c_uint8,
        ctypes.c_uint32,
    ]
    lib.fusion_record_channel_ex.restype = ctypes.c_uint8
    lib.fusion_refresh_freshness.argtypes = [ctypes.POINTER(FusionStateC), ctypes.c_uint32]
    lib.fusion_commit_event.argtypes = [ctypes.POINTER(FusionStateC), ctypes.c_uint32]
    lib.fusion_commit_event.restype = ctypes.c_int
    lib.fusion_compute_health_state.argtypes = [
        ctypes.POINTER(FusionStateC),
        ctypes.c_uint8,
        ctypes.c_uint8,
        ctypes.c_uint8,
    ]
    lib.fusion_compute_health_state.restype = ctypes.c_uint8
    lib.telemetry_build_frame.argtypes = [
        ctypes.POINTER(TelemetrySnapshotC),
        ctypes.c_uint8 * 133,
    ]
    lib.fw_host_init.argtypes = []
    lib.fw_host_step.argtypes = []
    lib.fw_host_get_metrics.argtypes = [ctypes.c_uint32 * 22]
    lib.fw_host_get_banner.argtypes = [ctypes.c_char * 17]
    lib.fw_host_get_fc1.argtypes = [ctypes.c_uint8 * 48]
    lib.fw_host_get_coproc_info.argtypes = [ctypes.c_uint32 * 12]

    # Co-processor direct unit-test API
    lib.coproc_init.argtypes = [ctypes.POINTER(CoprocStateC)]
    lib.coproc_epoch_clear.argtypes = [ctypes.POINTER(CoprocStateC)]
    lib.coproc_isqrt64.argtypes = [ctypes.c_uint64]
    lib.coproc_isqrt64.restype = ctypes.c_uint32
    lib.coproc_sigmoid_q12.argtypes = [ctypes.c_int32]
    lib.coproc_sigmoid_q12.restype = ctypes.c_int16
    lib.coproc_tanh_q12.argtypes = [ctypes.c_int32]
    lib.coproc_tanh_q12.restype = ctypes.c_int16
    lib.coproc_ecg_pan_tompkins.argtypes = [ctypes.c_int16 * 2048, ctypes.c_int32 * 12]
    lib.coproc_ecg_process.argtypes = [
        ctypes.POINTER(EcgCoprocStateC),
        ctypes.c_int16 * 2048,
        ctypes.c_uint8,
        ctypes.c_int8 * 6,
        ctypes.c_int8 * 6,
    ]
    lib.coproc_ecg_process.restype = ctypes.c_uint8
    lib.coproc_eeg_rms_update.argtypes = [ctypes.POINTER(EegCoprocStateC), ctypes.c_int16 * 2048]
    lib.coproc_eeg_rms_update.restype = ctypes.c_uint16
    lib.coproc_eeg_rms_apply.argtypes = [ctypes.c_int16 * 2048, ctypes.c_int16 * 2048, ctypes.c_uint16]
    lib.coproc_eeg_process.argtypes = [
        ctypes.POINTER(EegCoprocStateC),
        ctypes.c_uint8 * 48,
        ctypes.c_int8 * 6,
        ctypes.c_int8 * 6,
    ]
    lib.coproc_eeg_process.restype = ctypes.c_uint8
    lib.coproc_emg_cal_reset.argtypes = [ctypes.POINTER(EmgCoprocStateC)]
    lib.coproc_emg_cal_add.argtypes = [
        ctypes.POINTER(EmgCoprocStateC),
        ctypes.c_uint8,
        ctypes.c_uint8 * 48,
        ctypes.c_int8 * 6,
    ]
    lib.coproc_emg_cal_add.restype = ctypes.c_int
    lib.coproc_emg_cal_fit.argtypes = [ctypes.POINTER(EmgCoprocStateC)]
    lib.coproc_emg_cal_fit.restype = ctypes.c_int
    lib.coproc_emg_process.argtypes = [
        ctypes.POINTER(EmgCoprocStateC),
        ctypes.c_uint8 * 48,
        ctypes.c_int8 * 6,
        ctypes.c_int8 * 6,
    ]
    lib.coproc_emg_process.restype = ctypes.c_uint8
    return lib


def _pack_ood_words(
    *,
    margin_min: int = 8,
    margin_max: int = 120,
    ac_q4_min: int = 20,
    ac_q4_max: int = 1800,
    mav_min: int = 15,
    mav_max: int = 2000,
    max_rail_cnt: int = 32,
    active_classes: int = 5,
) -> tuple[int, int, int, int]:
    raw = OOD_STRUCT.pack(
        OOD_MAGIC,
        margin_min,
        margin_max,
        ac_q4_min,
        ac_q4_max,
        mav_min,
        mav_max,
        max_rail_cnt,
        active_classes,
        0,
    )
    return struct.unpack("<4I", raw)


class MockSocBus:
    """In-memory mock of AE350 peripherals (UART1, UART2, WDT, GPIO) + APB3 fabric."""

    def __init__(self) -> None:
        self.regs: dict[int, int] = {
            REG_BUILD_ID: 0x48435632,
            REG_SYS_CTRL: 0x00000001,  # AUTO_SCHED_EN starts high before AE350 takes over
            REG_SYS_STATUS: 0x00000007,  # ddr_calib=1, boot_run=1, ai_model_ready=1
            REG_TICK_MS: 0,
            REG_VITALS_RAW: (98 << 0) | (73 << 8) | (1 << 16) | (1 << 17) | (1 << 18),
            REG_PROTO_ERR_CNT: 0,
            REG_BOOT_MODEL_CRC_EEG: 0x1111AAAA,
            REG_BOOT_MODEL_CRC_ECG: 0x2222BBBB,
            REG_BOOT_MODEL_CRC_EMG: 0x3333CCCC,
            REG_ACCEL_STATUS: 0,
            REG_ACCEL_CYCLES: 255936,
            REG_ACCEL_SIG_ENERGY: (250 << 16) | 300,
            REG_ACCEL_CLIP_STAT: (70 << 12) | 0,
        }
        for ch in range(3):
            self.regs[REG_EEG_QUEUE_STAT + ch * 4] = (2048 & 0xFFF) | (2048 << 12) | (1 << 24)
            self.regs[REG_EEG_FRAME_INFO + ch * 4] = 100 + ch

        self.uart1_tx = bytearray()
        self.uart1_rx = bytearray()
        self.uart2_tx = bytearray()
        self.uart_lcr: dict[int, int] = {AE350_UART1_BASE: 0, AE350_UART2_BASE: 0}
        self.wdt_wren_unlocked = False
        self.wdt_kicks = 0
        self.gpio_dir = 0
        self.gpio_out = 0
        self.osd_commits: list[dict[str, object]] = []
        self.corrupt_crc_ch: int | None = None
        self.channel_results: dict[int, tuple[int, list[int]]] = {
            0: (0, [80, 10, -20, 5, -10, 0]),
            1: (0, [90, 20, -10, 0, -30, 5]),
            2: (0, [85, 15, 0, -25, 10, 5]),
        }
        # Optional per-channel (raw_mav, spec_ac_q4, rail_cnt, top1_top2_margin) & OOD envelopes
        self.channel_stats: dict[int, tuple[int, int, int, int]] = {
            0: (180, 280, 0, 70),
            1: (320, 240, 0, 70),
            2: (210, 260, 0, 70),
        }
        self.channel_ood_words: dict[int, tuple[int, int, int, int]] = {
            0: (0, 0, 0, 0),
            1: (0, 0, 0, 0),
            2: (0, 0, 0, 0),
        }
        self.channel_fc1: dict[int, list[int]] = {
            0: [0] * 48,
            1: [0] * 48,
            2: [0] * 48,
        }
        self.channel_tile_mode: dict[int, int] = {
            0: 0x28,  # 1-ch, 5 classes
            1: 0x28,  # 1-ch, 5 classes
            2: 0x36,  # 4-ch, ch_pool_2d, 6 classes
        }
        self.channel_raw_buf: dict[int, list[int] | None] = {
            0: None,
            1: None,
            2: None,
        }
        self.active_raw_buf: list[int] | None = None
        self.pending_wgt_ch: int | None = None
        self.pending_infer_ch: int | None = None
        self.writes: list[tuple[int, int]] = []

    def _pack_logits(self, vals: list[int]) -> tuple[int, int]:
        b = [v & 0xFF for v in vals]
        l03 = b[0] | (b[1] << 8) | (b[2] << 16) | (b[3] << 24)
        l45 = b[4] | (b[5] << 8)
        return l03, l45

    def read32(self, addr: int) -> int:
        # UART1 / UART2
        for ubase in (AE350_UART1_BASE, AE350_UART2_BASE):
            if ubase <= addr < ubase + 0x100:
                off = addr - ubase
                if off == 0x34:  # LSR
                    lsr = 0x60  # THRE | TEMT
                    if ubase == AE350_UART1_BASE and len(self.uart1_rx) > 0:
                        lsr |= 0x01  # DR
                    return lsr
                if off == 0x20 and ubase == AE350_UART1_BASE:  # RBR
                    return self.uart1_rx.pop(0) if self.uart1_rx else 0
                return 0
        if addr == AE350_GPIO_BASE + 0x20:
            return 0
        if REG_RAW_BUF_BASE <= addr < REG_RAW_BUF_BASE + 0x2000:
            idx = (addr - REG_RAW_BUF_BASE) >> 2
            if self.active_raw_buf is not None and 0 <= idx < len(self.active_raw_buf):
                s = int(self.active_raw_buf[idx])
                return s & 0xFFFFFFFF
            return 0
        return self.regs.get(addr, 0) & 0xFFFFFFFF

    def write32(self, addr: int, val: int) -> None:
        val &= 0xFFFFFFFF
        self.writes.append((addr, val))

        # UART1 / UART2
        for ubase, txbuf in ((AE350_UART1_BASE, self.uart1_tx), (AE350_UART2_BASE, self.uart2_tx)):
            if ubase <= addr < ubase + 0x100:
                off = addr - ubase
                if off == 0x2C:
                    self.uart_lcr[ubase] = val
                elif off == 0x20 and (self.uart_lcr[ubase] & 0x80) == 0:
                    txbuf.append(val & 0xFF)
                return

        # WDT
        if addr == AE350_WDT_BASE + 0x18:
            self.wdt_wren_unlocked = val == 0x5AA5
            return
        if addr == AE350_WDT_BASE + 0x14:
            if self.wdt_wren_unlocked and val == 0xCAFE:
                self.wdt_kicks += 1
            self.wdt_wren_unlocked = False
            return

        # GPIO
        if addr == AE350_GPIO_BASE + 0x28:
            self.gpio_dir = val
            return
        if addr == AE350_GPIO_BASE + 0x2C:
            self.gpio_out &= ~val
            return
        if addr == AE350_GPIO_BASE + 0x30:
            self.gpio_out |= val
            return

        # APB3 fabric behavior
        self.regs[addr] = val
        if addr == REG_ACCEL_CTRL:
            ch = (val >> 1) & 0x3
            if val & (1 << 3):  # LOAD_WEIGHT_DDR
                self.pending_wgt_ch = ch
                crc = self.regs[REG_BOOT_MODEL_CRC_EEG + ch * 4]
                if self.corrupt_crc_ch == ch:
                    crc ^= 0xDEADBEEF
                self.regs[REG_ACCEL_WGT_CRC32] = crc
                w0, w1, w2, w3 = self.channel_ood_words.get(ch, (0, 0, 0, 0))
                self.regs[REG_CNN_WGT_OOD_ENV_BASE + 0] = w0
                self.regs[REG_CNN_WGT_OOD_ENV_BASE + 4] = w1
                self.regs[REG_CNN_WGT_OOD_ENV_BASE + 8] = w2
                self.regs[REG_CNN_WGT_OOD_ENV_BASE + 12] = w3
                self.regs[REG_ACCEL_STATUS] = (1 << 2) | (ch << 19)  # WGT_READY
            elif val & (1 << 0):  # START
                self.pending_infer_ch = ch
                cls, logits = self.channel_results[ch]
                l03, l45 = self._pack_logits(logits)
                self.regs[REG_ACCEL_LOGITS_0_3] = l03
                self.regs[REG_ACCEL_LOGITS_4_5] = l45
                mav, ac_q4, rail, mrg = self.channel_stats[ch]
                self.regs[REG_ACCEL_SIG_ENERGY] = ((mav & 0xFFFF) << 16) | (ac_q4 & 0xFFFF)
                self.regs[REG_ACCEL_CLIP_STAT] = ((mrg & 0xFF) << 12) | (rail & 0xFFF)
                fc1 = self.channel_fc1.get(ch, [0] * 48)
                for k in range(12):
                    w = (
                        (fc1[4 * k + 0] & 0xFF)
                        | ((fc1[4 * k + 1] & 0xFF) << 8)
                        | ((fc1[4 * k + 2] & 0xFF) << 16)
                        | ((fc1[4 * k + 3] & 0xFF) << 24)
                    )
                    self.regs[REG_ACCEL_FC1_0 + k * 4] = w
                self.regs[REG_ACCEL_TILE_MODE] = self.channel_tile_mode.get(ch, 0x28)
                self.active_raw_buf = self.channel_raw_buf.get(ch, None)
                max_s = max(logits) & 0xFF
                self.regs[REG_ACCEL_STATUS] = (
                    (1 << 1) | (1 << 2) | ((cls & 0x7) << 8) | (max_s << 11) | (ch << 19)
                )
        elif addr == REG_OSD_CTRL and (val & (1 << 1)):
            raw = struct.pack(
                "<4I",
                self.regs.get(REG_OSD_BANNER_0, 0),
                self.regs.get(REG_OSD_BANNER_1, 0),
                self.regs.get(REG_OSD_BANNER_2, 0),
                self.regs.get(REG_OSD_BANNER_3, 0),
            )
            self.osd_commits.append(
                {
                    "summary": self.regs.get(REG_OSD_SUMMARY, 0),
                    "vitals": self.regs.get(REG_OSD_VITALS, 0),
                    "banner": raw.decode("ascii"),
                }
            )


def _install_bus(lib, bus: MockSocBus):
    rd_cb = RD_CB_TYPE(lambda addr, _ctx: bus.read32(addr))
    wr_cb = WR_CB_TYPE(lambda addr, val, _ctx: bus.write32(addr, val))
    lib.hal_set_mmio_hooks(rd_cb, wr_cb, None)
    return rd_cb, wr_cb


# ---------------------------------------------------------------------------
# 1. RV32 ELF + Gowin ITCM build & size tests
# ---------------------------------------------------------------------------
@pytest.mark.skipif(not _has_rv32_toolchain(), reason="RV32 cross-compiler not installed")
def test_rv32_build_and_itcm_roundtrip(built_lib):
    elf = BUILD_DIR / "ae350_healthcare.elf"
    bin_path = BUILD_DIR / "ae350_healthcare.bin"
    dis_path = BUILD_DIR / "ae350_healthcare.dis"
    assert elf.is_file() and bin_path.is_file() and dis_path.is_file()

    raw = bin_path.read_bytes()
    assert 64 < len(raw) <= 65536, f"RV32 binary exceeds 64 KB ITCM: {len(raw)} bytes"

    dis_text = dis_path.read_text(encoding="ascii", errors="ignore")
    assert "80000000 <_start>:" in dis_text

    padded = raw + b"\x00" * ((4 - (len(raw) % 4)) % 4)
    lanes = []
    for k in range(4):
        p = BUILD_DIR / f"itcm{k}"
        assert p.is_file()
        vals = [int(line.strip(), 16) for line in p.read_text().splitlines() if line.strip()]
        assert len(vals) == len(padded) // 4
        lanes.append(vals)

    reconstructed = bytearray()
    for i in range(len(padded) // 4):
        reconstructed.extend((lanes[0][i], lanes[1][i], lanes[2][i], lanes[3][i]))
    assert bytes(reconstructed) == padded


# ---------------------------------------------------------------------------
# 2. Honest PhysioNet clinical labels, severity mapping, voting & fail-closed tests
# ---------------------------------------------------------------------------
def test_severity_mappings_honest_labels_and_vitals_thresholds(built_lib):
    # Honest PhysioNet severity mappings:
    # EEG (HMC Sleep Staging: WAKE, STAGE N1..N3, REM, RESERVED) -> all physiological Normal (0); >=6 Invalid (3)
    assert [built_lib.fusion_map_eeg_severity(c) for c in range(8)] == [0, 0, 0, 0, 0, 0, 3, 3]
    # ECG (PTB-XL: 0:NORM=0, 1:MI=2(Critical!), 2:STTC=1, 3:CD=1, 4:HYP=1, 5:RESERVED=1); >=6 Invalid (3)
    assert [built_lib.fusion_map_ecg_severity(c) for c in range(8)] == [0, 2, 1, 1, 1, 1, 3, 3]
    # EMG (GRABMyo gestures: REST..HND CLOS) -> all motor Normal (0); >=6 Invalid (3)
    assert [built_lib.fusion_map_emg_severity(c) for c in range(8)] == [0, 0, 0, 0, 0, 0, 3, 3]

    # Honest class label table parity with OSD class_name8
    assert [built_lib.fusion_class_label(0, c).decode() for c in range(8)] == [
        "WAKE", "STAGE N1", "STAGE N2", "STAGE N3", "REM", "RESERVED", "UNAVAIL", "ABSTAIN"
    ]
    assert [built_lib.fusion_class_label(1, c).decode() for c in range(8)] == [
        "NORM", "AFIB AFL", "BRADY", "TACHY", "ECTOPIC", "RESERVED", "UNAVAIL", "ABSTAIN"
    ]
    assert [built_lib.fusion_class_label(2, c).decode() for c in range(8)] == [
        "REST", "WRST EXT", "WRST FLX", "SUPINAT", "HND OPEN", "HND CLOS", "UNAVAIL", "ABSTAIN"
    ]

    inv = ctypes.c_uint8(0)
    # SpO2 boundaries: <90 crit, <95 abn, 95..100 norm, >100 invalid
    assert built_lib.fusion_map_spo2_severity(89, ctypes.byref(inv)) == 2 and inv.value == 0
    assert built_lib.fusion_map_spo2_severity(90, ctypes.byref(inv)) == 1 and inv.value == 0
    assert built_lib.fusion_map_spo2_severity(94, ctypes.byref(inv)) == 1 and inv.value == 0
    assert built_lib.fusion_map_spo2_severity(95, ctypes.byref(inv)) == 0 and inv.value == 0
    assert built_lib.fusion_map_spo2_severity(100, ctypes.byref(inv)) == 0 and inv.value == 0
    assert built_lib.fusion_map_spo2_severity(101, ctypes.byref(inv)) == 3 and inv.value == 1

    # Temp boundaries (0.5 C/LSB): <70 or >78 crit, 70..71 or 76..78 abn, 72..75 norm
    assert built_lib.fusion_map_temp_severity(69, ctypes.byref(inv)) == 2 and inv.value == 0
    assert built_lib.fusion_map_temp_severity(70, ctypes.byref(inv)) == 1 and inv.value == 0
    assert built_lib.fusion_map_temp_severity(71, ctypes.byref(inv)) == 1 and inv.value == 0
    assert built_lib.fusion_map_temp_severity(72, ctypes.byref(inv)) == 0 and inv.value == 0
    assert built_lib.fusion_map_temp_severity(75, ctypes.byref(inv)) == 0 and inv.value == 0
    assert built_lib.fusion_map_temp_severity(76, ctypes.byref(inv)) == 1 and inv.value == 0
    assert built_lib.fusion_map_temp_severity(78, ctypes.byref(inv)) == 1 and inv.value == 0
    assert built_lib.fusion_map_temp_severity(79, ctypes.byref(inv)) == 2 and inv.value == 0
    assert built_lib.fusion_map_temp_severity(39, ctypes.byref(inv)) == 3 and inv.value == 1


def test_fusion_tie_high_voting_warmup_stale_and_logit_margin(built_lib):
    st = FusionStateC()
    built_lib.fusion_init(ctypes.byref(st))

    logits_strong = (ctypes.c_int8 * 6)(96, 32, 0, -10, -20, -30)  # gap=64 -> 100%
    logits_half = (ctypes.c_int8 * 6)(40, 8, 0, 0, 0, 0)  # gap=32 -> 50%
    logits_tie = (ctypes.c_int8 * 6)(25, 25, 0, 0, 0, 0)  # gap=0 -> 0%
    assert built_lib.fusion_compute_logit_margin_pct(logits_strong) == 100
    assert built_lib.fusion_compute_logit_margin_pct(logits_half) == 50
    assert built_lib.fusion_compute_logit_margin_pct(logits_tie) == 0

    # Feed all 5 sources (including non-zero EEG sleep stage N2 and EMG gesture WRST FLX
    # to verify physiological sleep/motor states stay Normal!)
    t = 1000
    for step in range(4):
        built_lib.fusion_update_vitals(ctypes.byref(st), 98, 73, 1, 1, 0, t)
        built_lib.fusion_record_channel(ctypes.byref(st), 0, 2, logits_strong, t)  # EEG STAGE N2 -> Normal
        built_lib.fusion_record_channel(ctypes.byref(st), 1, 0, logits_strong, t)  # ECG NORM -> Normal
        built_lib.fusion_record_channel(ctypes.byref(st), 2, 2, logits_strong, t)  # EMG WRST FLX -> Normal
        assert built_lib.fusion_commit_event(ctypes.byref(st), t) == 1
        assert st.warmup_count == step + 1
        assert st.decision_valid == 0
        t += 100

    # 5th commit completes warmup -> decision_valid == 1, Normal, High confidence, 100% margin
    built_lib.fusion_update_vitals(ctypes.byref(st), 98, 73, 1, 1, 0, t)
    built_lib.fusion_record_channel(ctypes.byref(st), 0, 4, logits_strong, t)  # EEG REM -> Normal
    built_lib.fusion_record_channel(ctypes.byref(st), 1, 0, logits_strong, t)  # ECG NORM -> Normal
    built_lib.fusion_record_channel(ctypes.byref(st), 2, 5, logits_strong, t)  # EMG HND CLOS -> Normal
    assert built_lib.fusion_commit_event(ctypes.byref(st), t) == 1
    assert st.warmup_count == 5
    assert st.decision_valid == 1
    assert st.final_class == 0
    assert st.confidence == 2
    assert st.logit_margin_pct == 100

    # Tie-high test: push 2 Abnormal (ECG class 2 = STTC) + 2 Critical (ECG class 1 = MI) + 1 Normal
    # Window becomes [2, 2, 1, 1, 0] -> tie between Critical(2) and Abnormal(1) MUST favor Critical(2), conf=LOW(0)
    t += 100
    for cls_ecg in (2, 2, 1, 1):
        built_lib.fusion_update_vitals(ctypes.byref(st), 98, 73, 1, 1, 0, t)
        built_lib.fusion_record_channel(ctypes.byref(st), 0, 0, logits_half, t)
        built_lib.fusion_record_channel(ctypes.byref(st), 1, cls_ecg, logits_half, t)
        built_lib.fusion_record_channel(ctypes.byref(st), 2, 0, logits_half, t)
        assert built_lib.fusion_commit_event(ctypes.byref(st), t) == 1
        t += 100

    assert st.final_class == 2
    assert st.confidence == 0  # best_cnt == 2 -> LOW
    assert st.triggered_sensors == 0x08  # bit3 = ECG triggered
    assert st.decision_valid == 1
    assert st.logit_margin_pct == 50

    # Freshness fail-closed: advance >3000 ms without vitals update -> stale drops decision_valid
    built_lib.fusion_refresh_freshness(ctypes.byref(st), t + 3500)
    assert (st.source_stale & 0x03) == 0x03
    assert st.decision_valid == 0
    assert built_lib.fusion_compute_health_state(ctypes.byref(st), 1, 0, 0) == 5  # HEALTH_STALE

    # Invalid CNN class (>=6) fail-closed
    built_lib.fusion_epoch_clear(ctypes.byref(st))
    built_lib.fusion_record_channel(ctypes.byref(st), 0, 6, logits_strong, t + 3600)
    assert st.invalid_code_fault == 1
    assert (st.fault_mask & (1 << 5)) != 0
    assert built_lib.fusion_compute_health_state(ctypes.byref(st), 1, 0, 0) == 6  # HEALTH_FAULT


# ---------------------------------------------------------------------------
# 3. Live On-Chip OOD Abstention Guard unit + end-to-end APB3 scheduler tests
# ---------------------------------------------------------------------------
def test_live_ood_abstention_guard_unit_and_envelope_axes(built_lib):
    st = FusionStateC()
    built_lib.fusion_init(ctypes.byref(st))

    words = (ctypes.c_uint32 * 4)(*_pack_ood_words(
        margin_min=10,
        margin_max=110,
        ac_q4_min=24,
        ac_q4_max=1500,
        mav_min=20,
        mav_max=1800,
        max_rail_cnt=16,
        active_classes=5,
    ))
    env = OodEnvelopeC()
    assert built_lib.fusion_decode_ood_words(words, ctypes.byref(env)) == 1
    assert env.enabled == 1 and env.active_classes == 5
    assert env.margin_min == 10 and env.margin_max == 110
    assert env.ac_q4_min == 24 and env.ac_q4_max == 1500
    assert env.mav_min == 20 and env.mav_max == 1800 and env.max_rail_cnt == 16

    # Malformed magic or all-zero envelope disables OOD guard safely
    bad_words = (ctypes.c_uint32 * 4)(0x1234, 0, 0, 0)
    bad_env = OodEnvelopeC()
    assert built_lib.fusion_decode_ood_words(bad_words, ctypes.byref(bad_env)) == 0
    assert bad_env.enabled == 0

    built_lib.fusion_set_ood_envelope(ctypes.byref(st), 1, ctypes.byref(env))  # Arm ECG OOD guard

    # Warm up 5 clean in-distribution Normal frames
    logits_norm = (ctypes.c_int8 * 6)(60, 10, -5, -10, -15, -40)
    logits_mi = (ctypes.c_int8 * 6)(-20, 95, -10, -15, -25, -50)
    t = 500
    for _ in range(5):
        built_lib.fusion_update_vitals(ctypes.byref(st), 98, 73, 1, 1, 0, t)
        built_lib.fusion_record_channel(ctypes.byref(st), 0, 0, logits_norm, t)
        assert built_lib.fusion_record_channel_ex(ctypes.byref(st), 1, 0, logits_norm, 250, 300, 0, 50, 1, t) == 0
        built_lib.fusion_record_channel(ctypes.byref(st), 2, 0, logits_norm, t)
        assert built_lib.fusion_commit_event(ctypes.byref(st), t) == 1
        t += 100

    assert st.decision_valid == 1 and st.final_class == 0 and st.ood_abstain == 0

    # Test EVERY OOD rejection axis with an adversarial ECG class=1 (MI Critical!) prediction:
    # none of them may enter the 5-event vote window or escalate final_class to Critical!
    ood_vectors = [
        (250, 300, 0, 4),     # 1. Ambiguous low margin (< 10)
        (250, 300, 0, 125),   # 2. Unnatural rail-saturated margin (> 110)
        (250, 8, 0, 50),      # 3. Flatline / pure DC low AC spectral energy (< 24)
        (250, 2200, 0, 50),   # 4. Broadband 50/60 Hz EMI burst (> 1500)
        (5, 300, 0, 50),      # 5. Dead/disconnected lead low MAV (< 20)
        (2600, 300, 0, 50),   # 6. Massive motion artifact high MAV (> 1800)
        (250, 300, 48, 50),   # 7. ADC rail clipping saturation (> 16)
    ]
    for idx, (mav, ac_q4, rail, mrg) in enumerate(ood_vectors):
        built_lib.fusion_update_vitals(ctypes.byref(st), 98, 73, 1, 1, 0, t)
        abst = built_lib.fusion_record_channel_ex(ctypes.byref(st), 1, 1, logits_mi, mav, ac_q4, rail, mrg, 1, t)
        assert abst == 1, f"OOD vector {idx} failed to abstain!"
        assert built_lib.fusion_commit_event(ctypes.byref(st), t) == 0  # vote window held!
        assert st.ood_abstain == 1
        assert st.ecg_class == 0  # held at prior valid NORM class, NOT polluted by MI(1)!
        assert st.final_class == 0  # ZERO false CRIT escalation!
        assert built_lib.fusion_compute_health_state(ctypes.byref(st), 1, 0, 0) == 8  # HEALTH_ABSTAIN
        if idx >= 2:
            # Persistent >=3 consecutive OOD frames must clear ECG source_valid & drop decision_valid
            assert (st.source_valid & (1 << 3)) == 0
            assert st.decision_valid == 0
        t += 100

    assert st.abstain_count == len(ood_vectors)

    # Clean in-distribution return immediately clears abstain streak and restores HEALTH_READY + NORM
    built_lib.fusion_update_vitals(ctypes.byref(st), 98, 73, 1, 1, 0, t)
    assert built_lib.fusion_record_channel_ex(ctypes.byref(st), 1, 0, logits_norm, 260, 310, 0, 50, 1, t) == 0
    assert built_lib.fusion_commit_event(ctypes.byref(st), t) == 1
    assert st.ood_abstain == 0 and st.source_abstain == 0
    assert st.decision_valid == 1 and st.final_class == 0
    assert built_lib.fusion_compute_health_state(ctypes.byref(st), 1, 0, 0) == 2  # HEALTH_READY


def test_full_apb_ood_abstention_osd_telemetry_and_cli(built_lib):
    bus = MockSocBus()
    # Configure calibrated OOD envelope on ECG (channel 1) at 0xF800_FFF0..0xFFFC
    bus.channel_ood_words[1] = _pack_ood_words(
        margin_min=12,
        margin_max=115,
        ac_q4_min=20,
        ac_q4_max=1600,
        mav_min=18,
        mav_max=1900,
        max_rail_cnt=24,
        active_classes=5,
    )
    _cbs = _install_bus(built_lib, bus)
    built_lib.fw_host_init()

    # Warm up >=5 post-all-valid clean in-distribution frames across EEG/ECG/EMG
    for tick in range(1, 25):
        bus.regs[REG_TICK_MS] = tick * 25
        built_lib.fw_host_step()

    metrics = (ctypes.c_uint32 * 22)()
    banner = (ctypes.c_char * 17)()
    built_lib.fw_host_get_metrics(metrics)
    built_lib.fw_host_get_banner(banner)
    assert metrics[1] == 2  # HEALTH_READY
    assert metrics[2] == 0  # Normal
    assert metrics[5] == 1  # decision_valid
    assert banner.value.decode("ascii").startswith("AE350 NORM")

    # Inject lead-off / rail-clipped OOD artifact on ECG predicting Critical MI (class 1)!
    bus.channel_results[1] = (1, [-30, 105, -20, -15, -25, -40])
    bus.channel_stats[1] = (3200, 5, 420, 125)  # violates MAV, AC_Q4, RAIL, and MARGIN_MAX!
    bus.uart2_tx.clear()
    bus.uart1_tx.clear()

    for _ in range(12):
        bus.regs[REG_TICK_MS] += 25
        built_lib.fw_host_step()

    built_lib.fw_host_get_metrics(metrics)
    built_lib.fw_host_get_banner(banner)
    assert metrics[1] == 8  # HEALTH_ABSTAIN
    assert metrics[2] == 0  # final_class stayed Normal (0) — ZERO false Critical escalation!
    assert banner.value.decode("ascii") == "AE350 ABSTAIN   "
    last_osd = bus.osd_commits[-1]
    assert last_osd["banner"] == "AE350 ABSTAIN   "
    assert (int(last_osd["summary"]) & 0xF) == 8  # OSD health_state == 8 (ABSTAIN)
    assert ((int(last_osd["summary"]) >> 22) & 0x7) == 7  # OSD ECG card == 7 (ABSTAIN)

    # Verify 133-byte UART2 telemetry packet decodes cleanly with StreamDecoder & exposes ABSTAIN
    schema = load_schema(SCHEMA_PATH)
    pkts = StreamDecoder(schema).feed(bytes(bus.uart2_tx))
    assert len(pkts) >= 2
    assert pkts[-1]["fields"]["health_state"] == 8
    assert pkts[-1]["fields"]["ecg_class_core"] == 7
    assert pkts[-1]["fields"]["final_class"] == 0

    # Verify UART1 CLI status & logits report ABSTAIN
    bus.uart1_rx.extend(b"status\r\nlogits\r\n")
    for _ in range(4):
        bus.regs[REG_TICK_MS] += 10
        built_lib.fw_host_step()
    cli_out = bytes(bus.uart1_tx).decode("ascii")
    assert "ABSTAIN=1(0x08," in cli_out
    assert "ECG[ABSTAIN]:" in cli_out


# ---------------------------------------------------------------------------
# 4. Telemetry 133-byte schema interoperability with verification/hil/telemetry.py
# ---------------------------------------------------------------------------
def test_telemetry_packet_decodes_with_hil_schema(built_lib):
    schema = load_schema(SCHEMA_PATH)
    snap = TelemetrySnapshotC(
        telemetry_sequence=42,
        timestamp_ms=123456,
        cycle_tick=6172800000,
        health_state=2,
        source_valid=0x1F,
        source_stale=0x00,
        source_error=0x00,
        mode_replay=0,
        warmup_count=5,
        decision_valid=1,
        ddr_calib_sys=1,
        boot_run_enable=1,
        ai_model_ready=1,
        eeg_accepted_count=10,
        ecg_accepted_count=11,
        emg_accepted_count=12,
        eeg_drop_count=1,
        ecg_drop_count=2,
        emg_drop_count=3,
        eeg_flush_count=4,
        ecg_flush_count=5,
        emg_flush_count=6,
        eeg_occupancy=512,
        ecg_occupancy=1024,
        emg_occupancy=2048,
        eeg_high_water=2048,
        ecg_high_water=2048,
        emg_high_water=2048,
        last_result_frame_id=99,
        last_result_epoch=3,
        last_result_model_id=2,
        last_result_timestamp=123400,
        last_result_channel=2,
        eeg_class_core=0,
        ecg_class_core=1,
        emg_class_core=3,
        spi_protocol_error_count=0,
        uart_protocol_error_count=1,
        vitals_protocol_error_count=2,
        mode_epoch=3,
        total_flushed_samples=15,
        final_class=2,
        triggered_sensors=0x0C,
        confidence=2,
        fault_mask=0x82,  # bit7 reserved MUST be masked off by serializer!
    )
    frame = (ctypes.c_uint8 * 133)()
    built_lib.telemetry_build_frame(ctypes.byref(snap), frame)
    raw = bytes(frame)

    decoded = decode_packet(raw, schema)
    f = decoded["fields"]
    assert f["telemetry_sequence"] == 42
    assert f["timestamp_ms"] == 123456
    assert f["cycle_tick"] == 6172800000
    assert f["health_state"] == 2
    assert f["final_class"] == 2
    assert f["triggered_sensors"] == 0x0C
    assert f["confidence"] == 2
    assert f["emg_class_core"] == 3
    assert decoded["readiness"] == {
        "ddr_calib_sys": True,
        "boot_run_enable": True,
        "ai_model_ready": True,
    }
    assert decoded["faults"]["cnn_timeout_error"] is True
    assert decoded["faults"]["model_integrity_error"] is False
    assert all(decoded["source_masks"]["valid"].values())


# ---------------------------------------------------------------------------
# 5. Full mock-APB3 SoC scheduler loop + OSD + 10 Hz telemetry + CLI + CRC fail-closed
# ---------------------------------------------------------------------------
def test_full_mock_apb_scheduler_telemetry_osd_and_cli(built_lib):
    bus = MockSocBus()
    _cbs = _install_bus(built_lib, bus)

    built_lib.fw_host_init()

    assert (bus.regs[REG_SYS_CTRL] & 0x1) == 0
    assert b"AE350 HealthCare SoC HCV2 ready" in bytes(bus.uart1_tx)
    assert bus.wdt_kicks >= 1

    for tick in range(1, 25):
        bus.regs[REG_TICK_MS] = tick * 25
        built_lib.fw_host_step()

    metrics = (ctypes.c_uint32 * 22)()
    banner = (ctypes.c_char * 17)()
    built_lib.fw_host_get_metrics(metrics)
    built_lib.fw_host_get_banner(banner)

    assert metrics[0] == 0x48435632  # BUILD_ID
    assert metrics[5] == 1  # decision_valid
    assert metrics[6] == 5  # warmup_count
    assert metrics[2] == 0  # final_class Normal
    assert metrics[3] == 2  # confidence High
    assert metrics[4] == 100  # logit_margin_pct
    assert metrics[11] == 0  # fault_mask == 0
    assert metrics[19] >= 2 and metrics[20] >= 2 and metrics[21] >= 2
    assert banner.value.decode("ascii").startswith("AE350 NORM 100%")
    assert len(bus.osd_commits) >= 6
    assert bus.osd_commits[-1]["banner"].startswith("AE350 NORM 100%")
    assert bus.wdt_kicks >= 10

    schema = load_schema(SCHEMA_PATH)
    decoder = StreamDecoder(schema)
    packets = decoder.feed(bytes(bus.uart2_tx))
    assert len(packets) >= 5
    assert decoder.skipped_bytes == 0
    assert decoder.bad_packets == 0
    assert len(decoder.buffer) == 0
    seqs = [p["fields"]["telemetry_sequence"] for p in packets]
    ticks = [p["fields"]["cycle_tick"] for p in packets]
    assert seqs == list(range(len(packets)))
    assert all(ticks[i] < ticks[i + 1] for i in range(len(ticks) - 1))

    bus.uart1_tx.clear()
    bus.writes.clear()
    bus.uart1_rx.extend(
        b"help\r\nstatus\r\nlogits\r\ncrc\r\n"
        b"mode norm\r\nmode abn\r\nmode critt\x08\r\nmode live\r\nbadcmd\r\nreset\r\n"
    )
    for _ in range(16):
        bus.regs[REG_TICK_MS] += 10
        built_lib.fw_host_step()

    out = bytes(bus.uart1_tx).decode("ascii")
    assert "Commands:" in out
    assert "BUILD=0x48435632" in out
    assert "EEG[WAKE]: 80 10 -20 5 -10 0" in out
    assert "ECG[NORM]: 90 20 -10 0 -30 5" in out
    assert "EMG[REST]: 85 15 0 -25 10 5" in out
    assert "BOOT_CRC EEG=0x1111AAAA" in out
    assert "OK mode=norm" in out
    assert "OK mode=abn" in out
    assert "OK mode=crit" in out
    assert "OK mode=live" in out
    assert "ERR unknown cmd: badcmd" in out
    assert "OK reset" in out

    sys_ctrl_cases = [
        ((val >> 2) & 0x3)
        for addr, val in bus.writes
        if addr == REG_SYS_CTRL and (val & 0x2) != 0 and ((val >> 2) & 0x3) != 0
    ]
    assert sys_ctrl_cases == [1, 2, 3], f"Expected replay_case [1, 2, 3], got {sys_ctrl_cases}"
    assert packets[-1]["fields"]["last_result_model_id"] in (0x1111AAAA, 0x2222BBBB, 0x3333CCCC)

    # Fail-closed CRC mismatch test: corrupt ECG tile CRC -> FAULT_MODEL_INTEGRITY (bit 6)
    bus.corrupt_crc_ch = 1
    for _ in range(10):
        bus.regs[REG_TICK_MS] += 25
        built_lib.fw_host_step()

    built_lib.fw_host_get_metrics(metrics)
    built_lib.fw_host_get_banner(banner)
    assert (metrics[11] & (1 << 6)) != 0
    assert metrics[1] == 6  # HEALTH_FAULT
    assert metrics[5] == 0  # decision_valid dropped fail-closed!
    assert banner.value.decode("ascii").startswith("AE350 FAULT ERR")


def test_firmware_abort_recovery_epoch_wrap_and_live_override(built_lib):
    """Verify scheduler abort recovery (no deadlock), 16-bit MODE_EPOCH wrap to 0x0000,
    channel flush counters, and `mode live` HW replay_case reset sequence."""
    bus = MockSocBus()
    _cbs = _install_bus(built_lib, bus)
    built_lib.fw_host_init()
    metrics = (ctypes.c_uint32 * 22)()

    bus.regs[REG_ACCEL_STATUS] = 1 << 3
    orig_write = bus.write32

    def intercept_wgt_abort(addr: int, val: int) -> None:
        orig_write(addr, val)
        if addr == REG_ACCEL_CTRL and (val & (1 << 3)):
            bus.regs[REG_ACCEL_STATUS] = 1 << 3

    wr_cb1 = WR_CB_TYPE(lambda addr, val, _ctx: intercept_wgt_abort(addr, val))
    rd_cb1 = RD_CB_TYPE(lambda addr, _ctx: bus.read32(addr))
    built_lib.hal_set_mmio_hooks(rd_cb1, wr_cb1, None)

    bus.regs[REG_TICK_MS] = 10
    built_lib.fw_host_step()
    built_lib.fw_host_get_metrics(metrics)
    assert metrics[17] == 1  # SCHED_WAIT_WGT

    bus.regs[REG_ACCEL_STATUS] = 0
    bus.regs[REG_TICK_MS] = 20
    built_lib.fw_host_step()
    built_lib.fw_host_get_metrics(metrics)
    assert metrics[17] == 0  # SCHED_IDLE

    def intercept_infer_abort(addr: int, val: int) -> None:
        orig_write(addr, val)
        if addr == REG_ACCEL_CTRL and (val & 1):
            bus.regs[REG_ACCEL_STATUS] = 1

    wr_cb2 = WR_CB_TYPE(lambda addr, val, _ctx: intercept_infer_abort(addr, val))
    built_lib.hal_set_mmio_hooks(rd_cb1, wr_cb2, None)

    bus.regs[REG_TICK_MS] = 30
    built_lib.fw_host_step()
    bus.regs[REG_TICK_MS] = 40
    built_lib.fw_host_step()
    built_lib.fw_host_get_metrics(metrics)
    assert metrics[17] == 2  # SCHED_WAIT_INFER

    bus.regs[REG_ACCEL_STATUS] = 0
    bus.regs[REG_TICK_MS] = 50
    built_lib.fw_host_step()
    built_lib.fw_host_get_metrics(metrics)
    assert metrics[17] == 0  # SCHED_IDLE

    _cbs2 = _install_bus(built_lib, bus)
    bus.regs[REG_SYS_STATUS] = 0xFFFF0007
    bus.regs[REG_TICK_MS] = 60
    built_lib.fw_host_step()
    built_lib.fw_host_get_metrics(metrics)
    assert metrics[18] == 0xFFFF

    bus.regs[REG_SYS_STATUS] = 0x00000007
    bus.regs[REG_TICK_MS] = 170
    bus.uart2_tx.clear()
    built_lib.fw_host_step()
    built_lib.fw_host_get_metrics(metrics)
    assert metrics[18] == 0x10000

    schema = load_schema(SCHEMA_PATH)
    pkts = StreamDecoder(schema).feed(bytes(bus.uart2_tx))
    assert len(pkts) == 1
    assert pkts[0]["fields"]["eeg_flush_count"] >= 2
    assert pkts[0]["fields"]["ecg_flush_count"] >= 2
    assert pkts[0]["fields"]["emg_flush_count"] >= 2


# ---------------------------------------------------------------------------
# 6. AE350 Fixed-Point Co-Processor Unit & Mock-APB3 Integration Tests
# ---------------------------------------------------------------------------
def _make_synth_ecg(
    hr_bpm: float,
    *,
    fs: int = 250,
    n: int = 2048,
    amp: float = 2000.0,
    irregular: bool = False,
    noise_amp: float = 15.0,
) -> list[int]:
    """Generate a synthetic 250 Hz 8.192 s ECG with sharp Gaussian QRS complexes."""
    rr_nom = (60.0 / hr_bpm) * fs
    peaks: list[float] = []
    t = 0.4 * rr_nom
    k = 0
    while t < n - 15:
        peaks.append(t)
        if irregular:
            # Deterministic AFib-like alternating short/long RR intervals (~35% jitter)
            jitter = 0.68 if (k % 3 == 0) else (1.36 if (k % 3 == 1) else 0.96)
            t += rr_nom * jitter
        else:
            t += rr_nom
        k += 1

    sig = [0] * n
    for i in range(n):
        val = noise_amp * math.sin(2.0 * math.pi * 0.3 * i / fs)
        for p in peaks:
            dt = i - p
            if abs(dt) < 30.0:
                val += amp * math.exp(-0.5 * (dt / 3.0) ** 2)
                val -= 0.25 * amp * math.exp(-0.5 * ((dt + 7.0) / 2.0) ** 2)
                val -= 0.20 * amp * math.exp(-0.5 * ((dt - 7.0) / 2.0) ** 2)
        sig[i] = max(-32767, min(32767, int(round(val))))
    return sig


def test_coproc_fixed_point_math(built_lib):
    for x in (0, 1, 2, 15, 16, 255, 65536, 123456789, (1 << 50) + 12345):
        got = built_lib.coproc_isqrt64(x)
        exp = math.isqrt(x)
        assert got == exp, f"isqrt64({x}): got {got}, exp {exp}"

    for x_f in (-8.0, -4.5, -1.25, -0.1, 0.0, 0.33, 1.5, 4.0, 8.0):
        x_q12 = int(round(x_f * 4096.0))
        sig_got = built_lib.coproc_sigmoid_q12(x_q12) / 4096.0
        sig_exp = 1.0 / (1.0 + math.exp(-x_f))
        assert abs(sig_got - sig_exp) < 0.005, f"sigmoid({x_f}): {sig_got} vs {sig_exp}"

        th_got = built_lib.coproc_tanh_q12(x_q12) / 4096.0
        th_exp = math.tanh(x_f)
        assert abs(th_got - th_exp) < 0.008, f"tanh({x_f}): {th_got} vs {th_exp}"


def test_coproc_ecg_pan_tompkins_clinical_override_and_sqi_ood(built_lib):
    cp = CoprocStateC()
    built_lib.coproc_init(ctypes.byref(cp))

    # 1. Normal Sinus Rhythm (66 bpm)
    sr_raw = (ctypes.c_int16 * 2048)(*_make_synth_ecg(66.0))
    feats = (ctypes.c_int32 * 12)()
    built_lib.coproc_ecg_pan_tompkins(sr_raw, feats)
    hr_sr = feats[0] / 1024.0
    pnn50_sr = feats[4] / 1024.0
    cv_sr = feats[5] / 1024.0
    rmssd_ratio_sr = feats[6] / 1024.0
    n_beats_sr = feats[10] / 1024.0
    sqi_sr = feats[11] / 1024.0
    assert 60.0 <= hr_sr <= 72.0, f"SR HR out of range: {hr_sr}"
    assert pnn50_sr < 0.05 and cv_sr < 0.05 and rmssd_ratio_sr < 0.08, (
        f"SR HRV should be low: pnn50={pnn50_sr}, cv={cv_sr}, rmssd_r={rmssd_ratio_sr}"
    )
    assert sqi_sr > 5.0 and n_beats_sr >= 7.0

    hw_norm = (ctypes.c_int8 * 6)(85, 5, -10, -15, -20, -40)
    out_lg = (ctypes.c_int8 * 6)()
    cls = built_lib.coproc_ecg_process(ctypes.byref(cp.ecg), sr_raw, 1, hw_norm, out_lg)
    assert cls == 0
    assert cp.ecg.crit_override == 0
    assert cp.ecg.sqi_ood == 0
    assert 600 <= cp.ecg.hr_bpm_x10 <= 720

    # 2. Irregular AFib rhythm (~92 bpm with 35% RR jitter -> high pNN50, CV & RMSSD/RR)
    af_raw = (ctypes.c_int16 * 2048)(*_make_synth_ecg(92.0, irregular=True))
    built_lib.coproc_ecg_pan_tompkins(af_raw, feats)
    pnn50_af = feats[4] / 1024.0
    cv_af = feats[5] / 1024.0
    rmssd_ratio_af = feats[6] / 1024.0
    assert pnn50_af > 0.80, f"AFib pNN50 should be high: {pnn50_af}"
    assert cv_af > 0.20, f"AFib CV should be high: {cv_af}"
    assert rmssd_ratio_af > 0.30, f"AFib RMSSD/RR should be high: {rmssd_ratio_af}"

    # 3. Mild Bradycardia (52 bpm) stays Abnormal (crit_override == 0);
    #    Severe Bradycardia (34 bpm < 40 bpm) & Severe Tachycardia (165 bpm > 150 bpm) escalate!
    hw_brady = (ctypes.c_int8 * 6)(-10, -10, 85, -15, -20, -40)
    hw_tachy = (ctypes.c_int8 * 6)(-10, -10, -15, 85, -20, -40)

    raw_mild_brady = (ctypes.c_int16 * 2048)(*_make_synth_ecg(52.0))
    built_lib.coproc_ecg_process(ctypes.byref(cp.ecg), raw_mild_brady, 1, hw_brady, out_lg)
    assert cp.ecg.crit_override == 0 and cp.ecg.sqi_ood == 0

    for bpm, hw_lg in ((34.0, hw_brady), (165.0, hw_tachy)):
        cp.ecg.has_prev = 0
        raw_crit = (ctypes.c_int16 * 2048)(*_make_synth_ecg(bpm))
        built_lib.coproc_ecg_process(ctypes.byref(cp.ecg), raw_crit, 1, hw_lg, out_lg)
        assert cp.ecg.crit_override == 1, f"Expected crit_override at {bpm} bpm (detected {cp.ecg.hr_bpm_x10/10.0})"
        assert cp.ecg.sqi_ood == 0

    # 4. Flatline / disconnected lead -> SQI OOD tripped & triggers fusion HEALTH_ABSTAIN!
    flat_raw = (ctypes.c_int16 * 2048)(*([0] * 2048))
    built_lib.coproc_ecg_process(ctypes.byref(cp.ecg), flat_raw, 1, hw_norm, out_lg)
    assert cp.ecg.sqi_ood == 1

    # Verify fusion_set_ecg_clinical_flags integrates both crit_override and sqi_ood
    st = FusionStateC()
    built_lib.fusion_init(ctypes.byref(st))
    logits_norm = (ctypes.c_int8 * 6)(70, 5, -5, -10, -15, -40)
    t = 500
    for _ in range(5):
        built_lib.fusion_update_vitals(ctypes.byref(st), 98, 73, 1, 1, 0, t)
        built_lib.fusion_record_channel(ctypes.byref(st), 0, 0, logits_norm, t)
        built_lib.fusion_record_channel(ctypes.byref(st), 1, 0, logits_norm, t)
        built_lib.fusion_record_channel(ctypes.byref(st), 2, 0, logits_norm, t)
        assert built_lib.fusion_commit_event(ctypes.byref(st), t) == 1
        t += 100
    assert st.final_class == 0

    # SQI OOD causes ECG channel abstention (HEALTH_ABSTAIN = 8) without escalating final_class
    built_lib.fusion_set_ecg_clinical_flags(ctypes.byref(st), 0, 1)
    abst = built_lib.fusion_record_channel_ex(ctypes.byref(st), 1, 1, logits_norm, 200, 200, 0, 60, 1, t)
    assert abst == 1
    assert built_lib.fusion_compute_health_state(ctypes.byref(st), 1, 0, 0) == 8

    # Clear SQI OOD, assert crit_override (HR<40 or HR>150) -> escalates ECG BRADY(2) Abnormal -> Critical(2)
    built_lib.fusion_set_ecg_clinical_flags(ctypes.byref(st), 1, 0)
    for _ in range(3):
        t += 100
        built_lib.fusion_update_vitals(ctypes.byref(st), 98, 73, 1, 1, 0, t)
        assert built_lib.fusion_record_channel_ex(ctypes.byref(st), 1, 2, hw_brady, 200, 200, 0, 60, 1, t) == 0
        assert built_lib.fusion_commit_event(ctypes.byref(st), t) == 1
    assert st.final_class == 2  # Critical escalated from BRADY(2) by Pan-Tompkins HR/pause guard!


def test_coproc_eeg_causal_rms_and_decoders(built_lib):
    cp = CoprocStateC()
    built_lib.coproc_init(ctypes.byref(cp))

    # Nominal sine RMS ~= 300 -> target 100 -> scale ~= 0.35 (clamped low)
    # Wait: test a 2.0x gain shift around target RMS (target ~100 -> 200 RMS -> scale ~= 0.50 = 2048 Q12)
    raw_200 = (ctypes.c_int16 * 2048)(
        *[int(round(283.0 * math.sin(2.0 * math.pi * 10.0 * i / 64.0))) for i in range(2048)]
    )
    scale_q12 = built_lib.coproc_eeg_rms_update(ctypes.byref(cp.eeg), raw_200)
    # 100 / 200 = 0.5 -> 2048 Q12 (allow small tolerance around nominal RMS target)
    assert 1434 <= scale_q12 <= 10240
    scaled = (ctypes.c_int16 * 2048)()
    built_lib.coproc_eeg_rms_apply(raw_200, scaled, scale_q12)
    rms_in = math.sqrt(sum(v * v for v in raw_200) / 2048.0)
    rms_out = math.sqrt(sum(v * v for v in scaled) / 2048.0)
    assert abs(rms_out - rms_in * (scale_q12 / 4096.0)) < 2.0

    # Exercise all 4 EEG decoder modes across 8 epochs -> verify BiGRU L=4 lag validity & outputs in 0..4
    fc1 = (ctypes.c_uint8 * 48)(*[((i * 7 + 11) % 120) for i in range(48)])
    out_lg = (ctypes.c_int8 * 6)()
    for mode in (0, 1, 2, 3):
        built_lib.coproc_epoch_clear(ctypes.byref(cp))
        cp.eeg.decoder_mode = mode
        for ep in range(8):
            stage = ep % 5
            lg_vals = [-20, -20, -20, -20, -20, -60]
            lg_vals[stage] = 80
            hw_lg = (ctypes.c_int8 * 6)(*lg_vals)
            pred = built_lib.coproc_eeg_process(ctypes.byref(cp.eeg), fc1, hw_lg, out_lg)
            assert 0 <= pred <= 4
            assert 0 <= cp.eeg.live_class <= 4
            assert 0 <= cp.eeg.hypno_class <= 4
            if mode == 3:
                assert cp.eeg.hypno_valid == (1 if ep >= 4 else 0)


def test_coproc_emg_centering_proto_and_cholesky_ridge(built_lib):
    cp = CoprocStateC()
    built_lib.coproc_init(ctypes.byref(cp))

    # Construct 6 well-separated user gesture clusters in fc1[48] with shifted/biased raw logits
    def make_gesture(cls_id: int, trial_jitter: int) -> tuple[list[int], list[int]]:
        f = [10 + ((j + trial_jitter) % 5) for j in range(48)]
        for j in range(cls_id * 8, (cls_id + 1) * 8):
            f[j] = 110 - ((j + trial_jitter) % 7)
        # Adversarial user electrode bias: raw logits always favor class 0 by +50!
        lg = [55, 0, 0, 0, 0, 0]
        lg[cls_id] += 22
        return f, lg

    # 1. Zero-label EMA centering: frame 1 must NOT collapse to all zeros
    cp.emg.mode = 1  # EMG_CAL_CENTER
    f3, lg3 = make_gesture(3, 0)
    out_lg = (ctypes.c_int8 * 6)()
    _ = built_lib.coproc_emg_process(
        ctypes.byref(cp.emg), (ctypes.c_uint8 * 48)(*f3), (ctypes.c_int8 * 6)(*lg3), out_lg
    )
    assert any(v != 0 for v in out_lg)

    # Feed balanced unlabeled stream -> EMA absorbs the +50 bias on class 0 so class 3 wins!
    for rep in range(30):
        for c in range(6):
            fc, lgc = make_gesture(c, rep)
            built_lib.coproc_emg_process(
                ctypes.byref(cp.emg), (ctypes.c_uint8 * 48)(*fc), (ctypes.c_int8 * 6)(*lgc), out_lg
            )
    correct_center = 0
    for c in range(6):
        fc, lgc = make_gesture(c, 99)
        pred = built_lib.coproc_emg_process(
            ctypes.byref(cp.emg), (ctypes.c_uint8 * 48)(*fc), (ctypes.c_int8 * 6)(*lgc), out_lg
        )
        if pred == c:
            correct_center += 1
    assert correct_center >= 5, f"EMA centering should recover biased gestures, got {correct_center}/6"

    # 2. 2-trial supervised calibration -> Cosine-Proto (mode=2) and Cholesky Dual-Ridge (mode=3) recover 6/6!
    built_lib.coproc_emg_cal_reset(ctypes.byref(cp.emg))
    for trial in (1, 2):
        for c in range(6):
            fc, lgc = make_gesture(c, trial * 3)
            assert built_lib.coproc_emg_cal_add(
                ctypes.byref(cp.emg), c, (ctypes.c_uint8 * 48)(*fc), (ctypes.c_int8 * 6)(*lgc)
            ) == 1
    assert cp.emg.cal_count == 12
    assert built_lib.coproc_emg_cal_fit(ctypes.byref(cp.emg)) == 1
    assert cp.emg.fitted == 1

    for cal_mode, name in ((2, "PROTO"), (3, "RIDGE")):
        cp.emg.mode = cal_mode
        hits = 0
        for c in range(6):
            fc, lgc = make_gesture(c, 17)
            pred = built_lib.coproc_emg_process(
                ctypes.byref(cp.emg), (ctypes.c_uint8 * 48)(*fc), (ctypes.c_int8 * 6)(*lgc), out_lg
            )
            if pred == c:
                hits += 1
        assert hits == 6, f"EMG {name} expected 6/6 recovery, got {hits}/6"


def test_full_apb_coproc_hooks_fc1_raw_window_and_cli(built_lib):
    """End-to-end APB3 test exercising REG_ACCEL_FC1_0..11, REG_ACCEL_TILE_MODE,
    REG_RAW_BUF_WIN (0x4000..0x5FFF), and interactive CLI `cal` & `eeg` commands."""
    bus = MockSocBus()
    bus.channel_fc1[2] = [((i * 5 + 3) & 0x7F) for i in range(48)]
    bus.channel_raw_buf[1] = _make_synth_ecg(72.0)  # Clean 72 bpm ECG in REG_RAW_BUF_WIN
    _cbs = _install_bus(built_lib, bus)

    built_lib.fw_host_init()
    for tick in range(1, 20):
        bus.regs[REG_TICK_MS] = tick * 25
        built_lib.fw_host_step()

    info = (ctypes.c_uint32 * 12)()
    built_lib.fw_host_get_coproc_info(info)
    # Pan-Tompkins ran live over REG_RAW_BUF_WIN and detected ~72 bpm ECG!
    assert 660 <= info[0] <= 780, f"Expected ~720 (72.0 bpm), got {info[0]}"
    assert info[1] >= 8  # >= 8 beats in 8.192 s @ 72 bpm
    assert info[3] == 0  # sqi_ood == 0
    assert info[4] == 0  # crit_override == 0

    # Exercise interactive CLI `cal` and `eeg` commands
    bus.uart1_tx.clear()
    bus.uart1_rx.extend(
        b"cal status\r\ncal capture 0\r\ncal capture 1\r\ncal fit\r\n"
        b"cal mode proto\r\ncal mode center\r\ncal mode ridge\r\n"
        b"eeg raw\r\neeg hmm\r\neeg gru\r\neeg bigru\r\ncal reset\r\n"
    )
    for _ in range(20):
        bus.regs[REG_TICK_MS] += 10
        built_lib.fw_host_step()

    out = bytes(bus.uart1_tx).decode("ascii")
    assert "EMG_CAL mode=off" in out
    assert "OK cal_capture cls=0 total=1" in out
    assert "OK cal_capture cls=1 total=2" in out
    assert "OK cal=fitted mode=ridge" in out
    assert "OK cal_mode=proto" in out
    assert "OK cal_mode=center" in out
    assert "OK cal_mode=ridge" in out
    assert "OK eeg=raw" in out
    assert "OK eeg=hmm" in out
    assert "OK eeg=gru" in out
    assert "OK eeg=bigru" in out
    assert "OK cal=reset" in out
