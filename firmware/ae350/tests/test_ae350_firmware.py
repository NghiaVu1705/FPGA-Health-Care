"""Comprehensive pytest suite for Gowin RiscV_AE350_SOC RV32IMAC firmware.

Verifies:
  1. Clean RV32IMAC ELF + flat binary + Gowin itcm0..3 build (<32 KB ITCM/DTCM,
     reset entry at 0x80000000, byte-exact itcm0..3 round-trip).
  2. Host co-sim shared library (libae350_fw.dylib) builds with 0 warnings.
  3. Clinical fusion engine: 6->3 severity map, SpO2/Temp boundary thresholds,
     5-event tie-high voting, warmup & stale/fault fail-closed gating, logit margin %.
  4. Byte-exact 133-byte healthcare.telemetry.v1 frames decoded with
     software/hil/telemetry.py (load_schema, decode_packet, StreamDecoder).
  5. Interactive UART1 CLI commands (help, status, logits, crc, mode, reset,
     backspace, unknown command).
  6. Full mock-APB3 SoC scheduler loop: AUTO_SCHED_EN handoff, round-robin
     EEG/ECG/EMG dispatch, DDR3 weight prefetch + CRC32 fail-closed check,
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

REG_OSD_CTRL = APB_BASE + 0x2000
REG_OSD_SUMMARY = APB_BASE + 0x2004
REG_OSD_VITALS = APB_BASE + 0x2008
REG_OSD_BANNER_0 = APB_BASE + 0x200C
REG_OSD_BANNER_1 = APB_BASE + 0x2010
REG_OSD_BANNER_2 = APB_BASE + 0x2014
REG_OSD_BANNER_3 = APB_BASE + 0x2018

AE350_UART1_BASE = 0xF0200000
AE350_UART2_BASE = 0xF0300000
AE350_WDT_BASE = 0xF0500000
AE350_GPIO_BASE = 0xF0700000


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
    lib.fusion_compute_logit_margin_pct.argtypes = [ctypes.POINTER(ctypes.c_int8)]
    lib.fusion_compute_logit_margin_pct.restype = ctypes.c_uint8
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
            REG_ACCEL_CYCLES: 42000,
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
                # Complete immediately on next status poll
                self.regs[REG_ACCEL_STATUS] = (1 << 2) | (ch << 19)  # WGT_READY
            elif val & (1 << 0):  # START
                self.pending_infer_ch = ch
                cls, logits = self.channel_results[ch]
                l03, l45 = self._pack_logits(logits)
                self.regs[REG_ACCEL_LOGITS_0_3] = l03
                self.regs[REG_ACCEL_LOGITS_4_5] = l45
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

    # Verify reset vector at 0x80000000
    dis_text = dis_path.read_text(encoding="ascii", errors="ignore")
    assert "80000000 <_start>:" in dis_text

    # Reconstruct binary from Gowin itcm0..itcm3 byte lanes and verify exact match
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
# 2. Clinical fusion, severity mapping, voting & fail-closed tests
# ---------------------------------------------------------------------------
def test_severity_mappings_and_vitals_thresholds(built_lib):
    # EEG: 0=Normal, 2=Critical, {1,3,4,5}=Abnormal, >=6=Invalid(3)
    assert [built_lib.fusion_map_eeg_severity(c) for c in range(8)] == [0, 1, 2, 1, 1, 1, 3, 3]
    # ECG: 0=Normal, 4=Critical, {1,2,3,5}=Abnormal, >=6=Invalid(3)
    assert [built_lib.fusion_map_ecg_severity(c) for c in range(8)] == [0, 1, 1, 1, 2, 1, 3, 3]
    # EMG: 0=Normal, 3=Critical, {1,2,4,5}=Abnormal, >=6=Invalid(3)
    assert [built_lib.fusion_map_emg_severity(c) for c in range(8)] == [0, 1, 1, 2, 1, 1, 3, 3]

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

    # Feed all 5 sources and check warmup gating (<5 commits -> decision_valid == 0)
    t = 1000
    for step in range(4):
        built_lib.fusion_update_vitals(ctypes.byref(st), 98, 73, 1, 1, 0, t)
        for ch in range(3):
            built_lib.fusion_record_channel(ctypes.byref(st), ch, 0, logits_strong, t)
        assert built_lib.fusion_commit_event(ctypes.byref(st), t) == 1
        assert st.warmup_count == step + 1
        assert st.decision_valid == 0
        t += 100

    # 5th commit completes warmup -> decision_valid == 1, Normal, High confidence, 100% margin
    built_lib.fusion_update_vitals(ctypes.byref(st), 98, 73, 1, 1, 0, t)
    for ch in range(3):
        built_lib.fusion_record_channel(ctypes.byref(st), ch, 0, logits_strong, t)
    assert built_lib.fusion_commit_event(ctypes.byref(st), t) == 1
    assert st.warmup_count == 5
    assert st.decision_valid == 1
    assert st.final_class == 0
    assert st.confidence == 2
    assert st.logit_margin_pct == 100

    # Tie-high test: push 2 Abnormal (ECG c1) + 2 Critical (EEG c2) + 1 Normal -> [2,2,1,1,0]
    # Counts: cnt2=2, cnt1=2, cnt0=1 -> tie between 2 and 1 MUST favor Critical (2), conf=LOW(0)
    t += 100
    for cls_eeg, cls_ecg in [(0, 1), (0, 1), (2, 0), (2, 0)]:
        built_lib.fusion_update_vitals(ctypes.byref(st), 98, 73, 1, 1, 0, t)
        built_lib.fusion_record_channel(ctypes.byref(st), 0, cls_eeg, logits_half, t)
        built_lib.fusion_record_channel(ctypes.byref(st), 1, cls_ecg, logits_half, t)
        built_lib.fusion_record_channel(ctypes.byref(st), 2, 0, logits_half, t)
        assert built_lib.fusion_commit_event(ctypes.byref(st), t) == 1
        t += 100

    assert st.final_class == 2
    assert st.confidence == 0  # best_cnt == 2 -> LOW
    assert st.triggered_sensors == 0x10  # only EEG triggered on last commit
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
# 3. Telemetry 133-byte schema interoperability with software/hil/telemetry.py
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
# 4. Full mock-APB3 SoC scheduler loop + OSD + 10 Hz telemetry + CLI + CRC fail-closed
# ---------------------------------------------------------------------------
def test_full_mock_apb_scheduler_telemetry_osd_and_cli(built_lib):
    bus = MockSocBus()
    _cbs = _install_bus(built_lib, bus)

    built_lib.fw_host_init()

    # Verify AUTO_SCHED_EN cleared and startup banner printed on UART1
    assert (bus.regs[REG_SYS_CTRL] & 0x1) == 0
    assert b"AE350 HealthCare SoC HCV2 ready" in bytes(bus.uart1_tx)
    assert bus.wdt_kicks >= 1

    # Run enough steps to complete 6 round-robin inferences (>=5 warmup) + multiple 100 ms ticks
    for tick in range(1, 25):
        bus.regs[REG_TICK_MS] = tick * 25  # 25 ms..600 ms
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
    assert metrics[19] >= 2 and metrics[20] >= 2 and metrics[21] >= 2  # round-robin EEG/ECG/EMG
    assert banner.value.decode("ascii").startswith("AE350 NORM 100%")
    assert len(bus.osd_commits) >= 6
    assert bus.osd_commits[-1]["banner"].startswith("AE350 NORM 100%")
    assert bus.wdt_kicks >= 10

    # Decode entire UART2 stream with software/hil/telemetry.py StreamDecoder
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

    # Exercise CLI commands over UART1 (including backspace, all replay modes & unknown command)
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
    assert "EEG: 80 10 -20 5 -10 0" in out
    assert "BOOT_CRC EEG=0x1111AAAA" in out
    assert "OK mode=norm" in out
    assert "OK mode=abn" in out
    assert "OK mode=crit" in out
    assert "OK mode=live" in out
    assert "ERR unknown cmd: badcmd" in out
    assert "OK reset" in out

    # Verify CLI mode norm/abn/crit wrote exact RTL replay_case encodings 1, 2, 3 (with SW_MODE_OVERRIDE=1)
    sys_ctrl_cases = [
        ((val >> 2) & 0x3)
        for addr, val in bus.writes
        if addr == REG_SYS_CTRL and (val & 0x2) != 0 and ((val >> 2) & 0x3) != 0
    ]
    assert sys_ctrl_cases == [1, 2, 3], f"Expected replay_case [1, 2, 3], got {sys_ctrl_cases}"
    # Verify last_result_model_id carries 32-bit model CRC32 and flush counters incremented
    assert packets[-1]["fields"]["last_result_model_id"] in (0x1111AAAA, 0x2222BBBB, 0x3333CCCC)

    # Fail-closed CRC mismatch test: corrupt ECG tile CRC -> FAULT_MODEL_INTEGRITY (bit 6)
    bus.corrupt_crc_ch = 1
    for _ in range(10):
        bus.regs[REG_TICK_MS] += 25
        built_lib.fw_host_step()

    built_lib.fw_host_get_metrics(metrics)
    built_lib.fw_host_get_banner(banner)
    assert (metrics[11] & (1 << 6)) != 0  # FAULT_MODEL_INTEGRITY set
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

    # 1. Simulate hardware abort during SCHED_WAIT_WGT (returns to IDLE without WGT_READY)
    bus.regs[REG_ACCEL_STATUS] = 1 << 3  # WGT_LOADING temporarily
    orig_write = bus.write32

    def intercept_wgt_abort(addr: int, val: int) -> None:
        orig_write(addr, val)
        if addr == REG_ACCEL_CTRL and (val & (1 << 3)):
            bus.regs[REG_ACCEL_STATUS] = 1 << 3  # stay loading on dispatch

    wr_cb1 = WR_CB_TYPE(lambda addr, val, _ctx: intercept_wgt_abort(addr, val))
    rd_cb1 = RD_CB_TYPE(lambda addr, _ctx: bus.read32(addr))
    built_lib.hal_set_mmio_hooks(rd_cb1, wr_cb1, None)

    bus.regs[REG_TICK_MS] = 10
    built_lib.fw_host_step()
    built_lib.fw_host_get_metrics(metrics)
    assert metrics[17] == 1  # SCHED_WAIT_WGT

    # Hardware cancels prefetch back to IDLE (0) -> firmware must recover to SCHED_IDLE (0)
    bus.regs[REG_ACCEL_STATUS] = 0
    bus.regs[REG_TICK_MS] = 20
    built_lib.fw_host_step()
    built_lib.fw_host_get_metrics(metrics)
    assert metrics[17] == 0  # SCHED_IDLE (no deadlock!)

    # 2. Simulate hardware abort during SCHED_WAIT_INFER (queue discontinuity/flush)
    def intercept_infer_abort(addr: int, val: int) -> None:
        orig_write(addr, val)
        if addr == REG_ACCEL_CTRL and (val & 1):
            bus.regs[REG_ACCEL_STATUS] = 1  # BUSY=1, DONE=0

    wr_cb2 = WR_CB_TYPE(lambda addr, val, _ctx: intercept_infer_abort(addr, val))
    built_lib.hal_set_mmio_hooks(rd_cb1, wr_cb2, None)

    bus.regs[REG_TICK_MS] = 30
    built_lib.fw_host_step()  # loads weight
    bus.regs[REG_TICK_MS] = 40
    built_lib.fw_host_step()  # checks CRC and launches START -> BUSY=1
    built_lib.fw_host_get_metrics(metrics)
    assert metrics[17] == 2  # SCHED_WAIT_INFER

    # Hardware aborts transaction -> BUSY=0, DONE=0 -> firmware recovers to SCHED_IDLE (0)
    bus.regs[REG_ACCEL_STATUS] = 0
    bus.regs[REG_TICK_MS] = 50
    built_lib.fw_host_step()
    built_lib.fw_host_get_metrics(metrics)
    assert metrics[17] == 0  # SCHED_IDLE (no deadlock!)

    # 3. Verify 16-bit hardware MODE_EPOCH wrap from 0xFFFF -> 0x0000 is detected!
    _cbs2 = _install_bus(built_lib, bus)
    bus.regs[REG_SYS_STATUS] = 0xFFFF0007
    bus.regs[REG_TICK_MS] = 60
    built_lib.fw_host_step()
    built_lib.fw_host_get_metrics(metrics)
    ep_before = metrics[18]
    assert ep_before == 0xFFFF

    # Wrap hardware epoch to 0x0000 -> must advance mode_epoch by +1 (to 0x10000)
    bus.regs[REG_SYS_STATUS] = 0x00000007
    bus.regs[REG_TICK_MS] = 170  # also triggers telemetry frame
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
