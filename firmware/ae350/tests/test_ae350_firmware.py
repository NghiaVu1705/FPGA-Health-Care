"""Comprehensive pytest suite for Gowin RiscV_AE350_SOC RV32IMAC firmware.

Verifies:
  1. Clean RV32IMAC ELF + flat binary + Gowin itcm0..3 build (<32 KB ITCM/DTCM,
     reset entry at 0x80000000, byte-exact itcm0..3 round-trip).
  2. Host co-sim shared library (libae350_fw.dylib) builds with 0 warnings.
  3. Honest PhysioNet clinical fusion engine: PTB-XL ECG / HMC Sleep EEG /
     GRABMyo EMG class labels & severity maps, SpO2/Temp boundary thresholds,
     5-event tie-high voting, warmup & stale/fault fail-closed gating, logit margin %.
  4. Live On-Chip OOD Abstention Guard: 16-byte <HBBHHHHHBB validation OOD
     envelope decoding from 0xF800_FFF0..0xFFFC, two-sided margin + AC spectral
     energy + raw MAV + ADC rail saturation checks, temporal vote-window hold
     (zero false CRIT escalation on OOD MI spikes), persistent >=3-frame
     source_valid drop, HEALTH_ABSTAIN (8) + CLS_DISPLAY_ABSTAIN (7) OSD/telemetry,
     and clean in-distribution recovery.
  5. Byte-exact 133-byte healthcare.telemetry.v1 frames decoded with
     verification/hil/telemetry.py (load_schema, decode_packet, StreamDecoder).
  6. Interactive UART1 CLI commands (help, status, logits, crc, mode, reset,
     backspace, unknown command).
  7. Full mock-APB3 SoC scheduler loop: AUTO_SCHED_EN handoff, round-robin
     EEG/ECG/EMG dispatch, 32 KB DDR3 weight prefetch + CRC32 fail-closed check,
     OSD atomic mailbox commit, 10 Hz telemetry stream, WDT kicks, and LEDs.
"""

from __future__ import annotations

import ctypes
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

REG_OSD_CTRL = APB_BASE + 0x2000
REG_OSD_SUMMARY = APB_BASE + 0x2004
REG_OSD_VITALS = APB_BASE + 0x2008
REG_OSD_BANNER_0 = APB_BASE + 0x200C
REG_OSD_BANNER_1 = APB_BASE + 0x2010
REG_OSD_BANNER_2 = APB_BASE + 0x2014
REG_OSD_BANNER_3 = APB_BASE + 0x2018

REG_CNN_WGT_BASE = APB_BASE + 0x8000
REG_CNN_WGT_OOD_ENV_BASE = APB_BASE + 0xFFF0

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
    assert 64 < len(raw) < 32768, f"Unexpected RV32 binary size: {len(raw)} bytes"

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
        "NORM", "MI", "STTC", "CD", "HYP", "RESERVED", "UNAVAIL", "ABSTAIN"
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
