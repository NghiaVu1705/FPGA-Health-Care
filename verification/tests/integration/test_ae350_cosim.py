"""C-Firmware <-> RTL APB3 Co-Simulation testbench (`ae350_cosim`).

Loads the ACTUAL compiled AE350 C firmware (`firmware/ae350/build/libae350_fw.{dylib,so}`)
via `ctypes` and bridges every C `mmio_read32()` / `mmio_write32()` to `0xF800_0000`
directly into live AMBA APB3 bus cycles on `ae350_apb_bfm` -> `biomed_ai_subsystem`
inside Verilator / Icarus Verilog!

Verifies end-to-end BioTF-MinGRU HW/SW parity:
  1. `test_ae350_c_firmware_rtl_apb3_cosim`:
     - Real `BMEDWGT1` v4 (112 KB, 3x32 KB tiles) boot into DDR3 with verified CRCs.
     - Firmware schedules EEG, ECG, EMG replay window 2 (Critical: EEG c3=N3, ECG c1=MI,
       EMG c5=HND CLOS) over APB3 (1024-beat DDR3 prefetch + HW CRC32 + 16 B OOD envelope
       read at `0xF800_FFF0..0xFFFC` + cache hit + `ACCEL_CTRL.START`).
     - Bit-exact 6 signed INT8 logits, class, `REG_ACCEL_SIG_ENERGY (0x0224)` and
       `REG_ACCEL_CLIP_STAT (0x0228)` match `stft_transform.py` + `cnn_reference.py`.
     - Atomic OSD HUD commit (`AE350 CRIT ...`), interactive UART1 CLI (`status` & `logits`),
       and byte-exact 133-byte UART2 `healthcare.telemetry.v1` decode.
  2. `test_ae350_honest_clinical_severity_normal`:
     - Proves EEG Sleep (`STAGE N3`, class 3) + EMG Gesture (`HND CLOS`, class 5) + Normal ECG
       (`NORM`, class 0) + Normal Vitals stay `final_class == 0 (Normal)`, `triggered_sensors == 0`,
       and OSD `"AE350 NORM ..."`.
     - Proves switching ONLY ECG to `MI` (class 1) escalates `final_class == 2 (Critical)` with
       ONLY ECG bit `[3]` set in `triggered_sensors`.
  3. `test_ae350_live_ood_abstention_flatline_rail_lowmargin`:
     - Proves live on-chip OOD abstention (`HEALTH_ABSTAIN = 8`, OSD `"AE350 ABSTAIN   "`,
       `CLS_DISPLAY_ABSTAIN = 7` on OSD & UART2 telemetry, CLI `ABSTAIN=1`, vote-window hold,
       persistent 3-frame `decision_valid=0` drop, and clean in-distribution recovery) across
       all 3 live fault modes: Flatline (zero energy/MAV), ADC Rail Clipping (`rail_cnt=2048`),
       and Low Logit Margin (`margin=0 < margin_min=1` inside energy/MAV/rail envelope).
"""

from __future__ import annotations

import ctypes
import platform
import queue
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, First, RisingEdge, Timer

PROJECT_ROOT = Path(__file__).resolve().parents[3]
FW_DIR = PROJECT_ROOT / "firmware" / "ae350"
WEIGHT_IMAGE = PROJECT_ROOT / "rtl" / "roms" / "biomed_weights.hex"
SCHEMA_PATH = PROJECT_ROOT / "verification" / "hil" / "telemetry_schema.json"
REPLAY_HEX = {
    0: PROJECT_ROOT / "rtl" / "roms" / "replay_eeg.hex",
    1: PROJECT_ROOT / "rtl" / "roms" / "replay_ecg.hex",
    2: PROJECT_ROOT / "rtl" / "roms" / "replay_emg.hex",
}
WEIGHT_TILE_HEX = {
    0: PROJECT_ROOT / "rtl" / "roms" / "eeg" / "cnn_weights.hex",
    1: PROJECT_ROOT / "rtl" / "roms" / "ecg" / "cnn_weights.hex",
    2: PROJECT_ROOT / "rtl" / "roms" / "emg" / "cnn_weights.hex",
}

sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "ml"))
from common.cnn_reference import cnn_forward  # noqa: E402
from common.weight_image import decode_weight_image, read_hex_image  # noqa: E402
from preprocess.stft_transform import signal_quality_stats, spectrogram  # noqa: E402
from verification.hil.telemetry import StreamDecoder, load_schema  # noqa: E402

# AE350 peripheral windows handled locally by the CPU model
AE350_UART1_BASE = 0xF0200000
AE350_UART2_BASE = 0xF0300000
AE350_WDT_BASE = 0xF0500000
AE350_GPIO_BASE = 0xF0700000
APB_EXT_BASE = 0xF8000000
APB_EXT_END = 0xFC000000

REG_SYS_CTRL = APB_EXT_BASE + 0x0004
REG_ACCEL_SIG_ENERGY = APB_EXT_BASE + 0x0224
REG_ACCEL_CLIP_STAT = APB_EXT_BASE + 0x0228
REG_OSD_CTRL = APB_EXT_BASE + 0x2000
REG_OSD_SUMMARY = APB_EXT_BASE + 0x2004
REG_OSD_VITALS = APB_EXT_BASE + 0x2008
REG_OSD_BANNER_0 = APB_EXT_BASE + 0x200C
REG_OSD_BANNER_1 = APB_EXT_BASE + 0x2010
REG_OSD_BANNER_2 = APB_EXT_BASE + 0x2014
REG_OSD_BANNER_3 = APB_EXT_BASE + 0x2018

HEALTH_ABSTAIN = 8
CLS_DISPLAY_ABSTAIN = 7

RD_CB_TYPE = ctypes.CFUNCTYPE(ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p)
WR_CB_TYPE = ctypes.CFUNCTYPE(None, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p)


def _load_fw_library() -> ctypes.CDLL:
    ext = "dylib" if platform.system() == "Darwin" else "so"
    lib_path = FW_DIR / "build" / f"libae350_fw.{ext}"
    if not lib_path.is_file():
        res = subprocess.run(["make", "-C", str(FW_DIR), "host"], capture_output=True, text=True)
        assert res.returncode == 0, f"Failed to build host firmware lib:\n{res.stderr}"
    lib = ctypes.CDLL(str(lib_path))
    lib.hal_set_mmio_hooks.argtypes = [RD_CB_TYPE, WR_CB_TYPE, ctypes.c_void_p]
    lib.fw_host_init.argtypes = []
    lib.fw_host_step.argtypes = []
    lib.fw_host_get_metrics.argtypes = [ctypes.c_uint32 * 22]
    lib.fw_host_get_banner.argtypes = [ctypes.c_char * 17]
    lib.fw_host_get_logits.argtypes = [ctypes.c_int8 * 18]
    return lib


def _read_i16_window(path: Path, window: int) -> list[int]:
    vals = []
    for raw in path.read_text().splitlines():
        s = raw.strip()
        if not s:
            continue
        w = int(s, 16) & 0xFFFF
        vals.append(w - 0x10000 if (w & 0x8000) else w)
    assert len(vals) >= (window + 1) * 2048
    return vals[window * 2048 : (window + 1) * 2048]


class Ae350CosimDriver:
    """Lockstep bridge from synchronous C MMIO callbacks to async cocotb APB3 BFM."""

    def __init__(self, dut, lib: ctypes.CDLL) -> None:
        self.dut = dut
        self.lib = lib
        self.uart1_tx = bytearray()
        self.uart1_rx = bytearray()
        self.uart2_tx = bytearray()
        self.uart_lcr = {AE350_UART1_BASE: 0, AE350_UART2_BASE: 0}
        self.wdt_unlocked = False
        self.wdt_kicks = 0
        self.gpio_dir = 0
        self.gpio_out = 0
        self.apb_reads = 0
        self.apb_writes = 0
        self.apb_shadow: dict[int, int] = {}
        self.apb_last_read: dict[int, int] = {}
        self.osd_commits: list[dict[str, object]] = []

        self._cmd_q: queue.Queue[str | None] = queue.Queue(maxsize=1)
        self._bus_req_q: queue.Queue[tuple[str, int, int]] = queue.Queue(maxsize=1)
        self._bus_rsp_q: queue.Queue[int] = queue.Queue(maxsize=1)
        self._step_done_q: queue.Queue[Exception | None] = queue.Queue(maxsize=1)

        self._rd_cb = RD_CB_TYPE(self._c_read32)
        self._wr_cb = WR_CB_TYPE(self._c_write32)
        self.lib.hal_set_mmio_hooks(self._rd_cb, self._wr_cb, None)

        self._thread = threading.Thread(target=self._worker, name="ae350-fw-thread", daemon=True)
        self._thread.start()

    def _c_read32(self, addr: int, _ctx) -> int:
        if APB_EXT_BASE <= addr < APB_EXT_END:
            self._bus_req_q.put(("R", addr, 0))
            return self._bus_rsp_q.get(timeout=60.0) & 0xFFFFFFFF

        for ubase in (AE350_UART1_BASE, AE350_UART2_BASE):
            if ubase <= addr < ubase + 0x100:
                off = addr - ubase
                if off == 0x34:
                    lsr = 0x60
                    if ubase == AE350_UART1_BASE and self.uart1_rx:
                        lsr |= 0x01
                    return lsr
                if off == 0x20 and ubase == AE350_UART1_BASE:
                    return self.uart1_rx.pop(0) if self.uart1_rx else 0
                return 0
        if addr == AE350_GPIO_BASE + 0x20:
            return 0
        return 0

    def _c_write32(self, addr: int, val: int, _ctx) -> None:
        val &= 0xFFFFFFFF
        if APB_EXT_BASE <= addr < APB_EXT_END:
            self._bus_req_q.put(("W", addr, val))
            _ = self._bus_rsp_q.get(timeout=60.0)
            return

        for ubase, txbuf in ((AE350_UART1_BASE, self.uart1_tx), (AE350_UART2_BASE, self.uart2_tx)):
            if ubase <= addr < ubase + 0x100:
                off = addr - ubase
                if off == 0x2C:
                    self.uart_lcr[ubase] = val
                elif off == 0x20 and (self.uart_lcr[ubase] & 0x80) == 0:
                    txbuf.append(val & 0xFF)
                return

        if addr == AE350_WDT_BASE + 0x18:
            self.wdt_unlocked = val == 0x5AA5
        elif addr == AE350_WDT_BASE + 0x14:
            if self.wdt_unlocked and val == 0xCAFE:
                self.wdt_kicks += 1
            self.wdt_unlocked = False
        elif addr == AE350_GPIO_BASE + 0x28:
            self.gpio_dir = val
        elif addr == AE350_GPIO_BASE + 0x2C:
            self.gpio_out &= ~val
        elif addr == AE350_GPIO_BASE + 0x30:
            self.gpio_out |= val

    def _worker(self) -> None:
        while True:
            op = self._cmd_q.get()
            if op is None:
                return
            try:
                if op == "init":
                    self.lib.fw_host_init()
                elif op == "step":
                    self.lib.fw_host_step()
                self._step_done_q.put(None)
            except Exception as exc:  # pragma: no cover
                self._step_done_q.put(exc)

    async def _exec_apb(self, is_write: bool, addr: int, wdata: int) -> int:
        while int(self.dut.apb_cmd_ready.value) == 0:
            await RisingEdge(self.dut.sys_clk)
        await FallingEdge(self.dut.sys_clk)
        self.dut.apb_cmd_valid.value = 1
        self.dut.apb_cmd_write.value = 1 if is_write else 0
        self.dut.apb_cmd_addr.value = addr & 0xFFFFFFFF
        self.dut.apb_cmd_wdata.value = wdata & 0xFFFFFFFF
        self.dut.apb_cmd_strb.value = 0xF if is_write else 0x0
        await RisingEdge(self.dut.sys_clk)
        await FallingEdge(self.dut.sys_clk)
        self.dut.apb_cmd_valid.value = 0

        for _ in range(256):
            await RisingEdge(self.dut.sys_clk)
            if int(self.dut.apb_rsp_valid.value) == 1:
                rdata = int(self.dut.apb_rsp_rdata.value) & 0xFFFFFFFF
                assert int(self.dut.apb_rsp_slverr.value) == 0, f"APB SLVERR on addr=0x{addr:08x}"
                if is_write:
                    self.apb_writes += 1
                    self.apb_shadow[addr] = wdata & 0xFFFFFFFF
                    if addr == REG_OSD_CTRL and (wdata & 0x2):
                        raw = struct.pack(
                            "<4I",
                            self.apb_shadow.get(REG_OSD_BANNER_0, 0),
                            self.apb_shadow.get(REG_OSD_BANNER_1, 0),
                            self.apb_shadow.get(REG_OSD_BANNER_2, 0),
                            self.apb_shadow.get(REG_OSD_BANNER_3, 0),
                        )
                        self.osd_commits.append(
                            {
                                "summary": self.apb_shadow.get(REG_OSD_SUMMARY, 0),
                                "vitals": self.apb_shadow.get(REG_OSD_VITALS, 0),
                                "banner": raw.decode("ascii", errors="replace"),
                            }
                        )
                else:
                    self.apb_reads += 1
                    self.apb_last_read[addr] = rdata
                return rdata
        raise AssertionError(f"APB transaction timed out on addr=0x{addr:08x}")

    async def _run_fw_op(self, op: str) -> None:
        self._cmd_q.put(op)
        while True:
            try:
                kind, addr, val = self._bus_req_q.get_nowait()
                rdata = await self._exec_apb(kind == "W", addr, val)
                self._bus_rsp_q.put(rdata)
                continue
            except queue.Empty:
                pass
            try:
                err = self._step_done_q.get_nowait()
                if err is not None:
                    raise err
                return
            except queue.Empty:
                time.sleep(0.00005)

    async def init_fw(self) -> None:
        await self._run_fw_op("init")

    async def step_fw(self) -> None:
        await self._run_fw_op("step")

    async def send_cli(self, cmd: str, now_ms: int) -> str:
        before = len(self.uart1_tx)
        self.uart1_rx.extend((cmd + "\r\n").encode("ascii"))
        # cli_poll drains 16 chars/step, so step enough times for long commands
        steps = max(1, (len(cmd) + 18) // 16)
        for _ in range(steps):
            self.dut.timestamp_now.value = now_ms
            await self.step_fw()
        return bytes(self.uart1_tx[before:]).decode("ascii", errors="replace")

    def get_metrics(self) -> list[int]:
        out = (ctypes.c_uint32 * 22)()
        self.lib.fw_host_get_metrics(out)
        return [int(out[i]) for i in range(22)]

    def get_banner(self) -> str:
        buf = (ctypes.c_char * 17)()
        self.lib.fw_host_get_banner(buf)
        return buf.value.decode("ascii")

    def get_logits(self) -> list[list[int]]:
        buf = (ctypes.c_int8 * 18)()
        self.lib.fw_host_get_logits(buf)
        return [[int(buf[ch * 6 + k]) for k in range(6)] for ch in range(3)]

    def close(self) -> None:
        self._cmd_q.put(None)
        self._thread.join(timeout=2.0)


async def _reset_dut(dut) -> None:
    dut.rst_n.value = 0
    dut.boot_start.value = 0
    dut.flash_data.value = 0
    dut.flash_valid.value = 0
    dut.apb_cmd_valid.value = 0
    dut.apb_cmd_write.value = 0
    dut.apb_cmd_addr.value = 0
    dut.apb_cmd_wdata.value = 0
    dut.apb_cmd_strb.value = 0
    dut.eeg_sample.value = 0
    dut.eeg_valid.value = 0
    dut.eeg_frame_ready.value = 0
    dut.ecg_sample.value = 0
    dut.ecg_valid.value = 0
    dut.ecg_frame_ready.value = 0
    dut.emg_sample.value = 0
    dut.emg_valid.value = 0
    dut.emg_frame_ready.value = 0
    dut.spo2_raw.value = 98
    dut.temp_raw.value = 73
    dut.vitals_updated.value = 0
    dut.spo2_valid.value = 1
    dut.temp_valid.value = 1
    dut.timestamp_now.value = 0

    for _ in range(8):
        await RisingEdge(dut.sys_clk)
    await FallingEdge(dut.sys_clk)
    dut.rst_n.value = 1
    for _ in range(4):
        await RisingEdge(dut.sys_clk)


async def _boot_weights(dut) -> None:
    rom = bytes(int(tok, 16) for tok in WEIGHT_IMAGE.read_text().split())
    assert rom[:8] == b"BMEDWGT1"
    image_len = int.from_bytes(rom[16:20], "little")
    image = rom[:image_len]

    await FallingEdge(dut.sys_clk)
    dut.boot_start.value = 1
    await FallingEdge(dut.sys_clk)
    dut.boot_start.value = 0

    idx = 0
    for _ in range(300000):
        dut.flash_data.value = image[idx] if idx < len(image) else 0
        dut.flash_valid.value = int(idx < len(image))
        await RisingEdge(dut.sys_clk)
        accepted = idx < len(image) and int(dut.flash_ready.value) == 1
        await FallingEdge(dut.sys_clk)
        if accepted:
            idx += 1
        if idx == len(image) or int(dut.weight_load_error.value) == 1:
            break
    dut.flash_valid.value = 0
    assert idx == len(image), f"BMEDWGT1 v4 flash boot stalled at byte {idx}"

    if int(dut.weight_load_done.value) == 0 and int(dut.weight_load_error.value) == 0:
        await First(RisingEdge(dut.weight_load_done), RisingEdge(dut.weight_load_error), Timer(8, unit="ms"))
    assert int(dut.weight_load_error.value) == 0, "Weight boot loader CRC/format error"
    assert int(dut.weight_load_done.value) == 1, "Weight boot loader did not finish"


async def _stream_channel_frame(dut, channel: int, samples: list[int]) -> None:
    sample_sig = getattr(dut, ["eeg_sample", "ecg_sample", "emg_sample"][channel])
    valid_sig = getattr(dut, ["eeg_valid", "ecg_valid", "emg_valid"][channel])
    ready_sig = getattr(dut, ["eeg_ready", "ecg_ready", "emg_ready"][channel])
    fready_sig = getattr(dut, ["eeg_frame_ready", "ecg_frame_ready", "emg_frame_ready"][channel])

    fready_sig.value = 1
    sent = 0
    await FallingEdge(dut.sys_clk)
    for _ in range(300000):
        sample_sig.value = samples[sent] & 0xFFFF
        valid_sig.value = 1
        await RisingEdge(dut.sys_clk)
        accepted = int(ready_sig.value) == 1
        await FallingEdge(dut.sys_clk)
        if accepted:
            sent += 1
            if sent == len(samples):
                break
    valid_sig.value = 0
    fready_sig.value = 0
    assert sent == 2048, f"Channel {channel} stopped at sample {sent}/2048"


async def _dispatch_one_frame(
    dut,
    drv: Ae350CosimDriver,
    ch: int,
    samples: list[int],
    now_ms: int,
    *,
    expect_prefetch: bool | None = None,
) -> tuple[int, int]:
    """Run one complete AE350-scheduled frame (prefetch if miss -> stream 2048 -> infer -> latch).

    Returns `(updated_now_ms, ddr_beats_consumed)`.
    """
    prev_ai_reads = int(dut.ai_read_count.value)
    prev_acc = drv.get_metrics()[19 + ch]
    dut.timestamp_now.value = now_ms
    getattr(dut, ["eeg_frame_ready", "ecg_frame_ready", "emg_frame_ready"][ch]).value = 1

    await drv.step_fw()
    m = drv.get_metrics()
    assert m[11] == 0, f"Unexpected fault before prefetch ch={ch}: fault_mask=0x{m[11]:02x}"

    if expect_prefetch is True:
        assert m[17] == 1, f"Expected SCHED_WAIT_WGT (1) for ch={ch}, got sched_state={m[17]}"
    elif expect_prefetch is False:
        assert m[17] == 2, f"Expected cache-hit SCHED_WAIT_INFER (2) for ch={ch}, got sched_state={m[17]}"

    if m[17] == 1:
        started = False
        for _ in range(25):
            await Timer(200, unit="us")  # 10,000 cycles @ 50 MHz (1024-beat tile ~= 35k cycles = 700 us)
            dut.timestamp_now.value = now_ms
            await drv.step_fw()
            m = drv.get_metrics()
            assert m[11] == 0, f"Fault during 32 KB prefetch/CRC check ch={ch}: fault_mask=0x{m[11]:02x}"
            if m[17] == 2:
                started = True
                break
        assert started, f"Firmware did not transition to SCHED_WAIT_INFER for ch={ch} (state={m[17]})"
        beats = int(dut.ai_read_count.value) - prev_ai_reads
        assert beats == 1024, f"Expected 1024 DDR3 beats (32768 B) for ch={ch}, got {beats}"
    else:
        beats = int(dut.ai_read_count.value) - prev_ai_reads
        assert beats == 0, f"Cache-hit dispatch issued {beats} redundant DDR3 reads"

    await _stream_channel_frame(dut, ch, samples)

    # BioTF-MinGRU takes ~256,837 cycles = 5.14 ms @ 50 MHz
    done_seen = False
    for _ in range(14):
        await Timer(1, unit="ms")
        now_ms += 1
        dut.timestamp_now.value = now_ms
        await drv.step_fw()
        m = drv.get_metrics()
        assert m[11] == 0, f"Unexpected fault during inference ch={ch}: fault_mask=0x{m[11]:02x}"
        if m[19 + ch] >= prev_acc + 1:
            done_seen = True
            break
    assert done_seen, f"Firmware did not latch BioTF-MinGRU completion for channel {ch}"
    return now_ms, beats


@cocotb.test()
async def test_ae350_c_firmware_rtl_apb3_cosim(dut):
    """Critical ECG MI end-to-end C-firmware + BioTF-MinGRU RTL APB3 co-sim (cache hit, OOD CSRs, OSD, CLI, UART2)."""
    cocotb.start_soon(Clock(dut.sys_clk, 20, unit="ns").start())
    await _reset_dut(dut)
    await _boot_weights(dut)

    # Window 2 (Critical): EEG c3=STAGE N3 (Normal), ECG c1=MI (Critical), EMG c5=HND CLOS (Normal)
    samples = {ch: _read_i16_window(REPLAY_HEX[ch], 2) for ch in range(3)}
    golden = {}
    for ch in range(3):
        spec = spectrogram(samples[ch])
        stats = signal_quality_stats(samples[ch], spec)
        params = decode_weight_image(read_hex_image(WEIGHT_TILE_HEX[ch]), n_classes=6)
        ref = cnn_forward(spec, params, raw_samples=samples[ch])
        golden[ch] = {
            "class": int(ref["class"]),
            "logits": [int(x) for x in ref["logits"]],
            "margin": int(ref["top1_top2_margin"]),
            "raw_mav": int(stats["raw_mav_counts"]),
            "ac_q4": int(stats["spec_ac_mean_q4"]),
            "rail": int(stats["adc_rail_count"]),
        }
    assert (golden[0]["class"], golden[1]["class"], golden[2]["class"]) == (3, 1, 5)

    lib = _load_fw_library()
    drv = Ae350CosimDriver(dut, lib)
    try:
        assert int(dut.sw_auto_sched_en.value) == 1, "AUTO_SCHED_EN must default to 1 on reset"
        await drv.init_fw()
        await RisingEdge(dut.sys_clk)
        assert drv.apb_reads > 0 and drv.apb_writes > 0
        assert int(dut.apb_txn_count.value) == (drv.apb_reads + drv.apb_writes)
        assert int(dut.sw_auto_sched_en.value) == 0, "Firmware must clear AUTO_SCHED_EN in RTL"
        assert int(dut.osd_sw_override.value) == 1, "Firmware must enable OSD_SW_OVERRIDE in RTL"
        assert int(dut.osd_commit_count.value) >= 1
        assert b"AE350 HealthCare SoC HCV2 ready" in bytes(drv.uart1_tx)

        dut.spo2_raw.value = 88  # Critical SpO2 (<90)
        dut.temp_raw.value = 79  # Critical Temp (>39.0 C)
        dut.vitals_updated.value = 1

        schedule_seq = [0, 1, 2, 2, 0, 1, 2]
        now_ms = 100
        for step_idx, ch in enumerate(schedule_seq):
            expect_prefetch = step_idx != 3  # step 3 repeats EMG (32 KB weight cache hit!)
            now_ms, _ = await _dispatch_one_frame(
                dut, drv, ch, samples[ch], now_ms, expect_prefetch=expect_prefetch
            )
            # Check exact RTL OOD CSRs read by AE350 firmware on every completed inference
            sig_e = drv.apb_last_read[REG_ACCEL_SIG_ENERGY]
            clip_s = drv.apb_last_read[REG_ACCEL_CLIP_STAT]
            assert ((sig_e >> 16) & 0xFFFF) == golden[ch]["raw_mav"]
            assert (sig_e & 0xFFFF) == golden[ch]["ac_q4"]
            assert (clip_s & 0xFFF) == golden[ch]["rail"]
            assert ((clip_s >> 12) & 0xFF) == golden[ch]["margin"]
            now_ms += 100

        # Exercise interactive USB-UART1 CLI (`status` & `logits`) over live RTL
        status_out = await drv.send_cli("status", now_ms)
        assert (
            "BUILD=0x48435632" in status_out
            and "HEALTH=" in status_out
            and "CLASS=2" in status_out
            and "CONF=2" in status_out
            and "DVAL=1" in status_out
            and "ABSTAIN=0" in status_out
            and "CH[EEG,ECG,EMG]=3,1,5" in status_out
        ), f"Unexpected CLI status:\n{status_out}"

        logits_out = await drv.send_cli("logits", now_ms)
        assert (
            "EEG[STAGE N3]:" in logits_out
            and "ECG[MI]:" in logits_out
            and "EMG[HND CLOS]:" in logits_out
            and f"mav={golden[1]['raw_mav']} ac_q4={golden[1]['ac_q4']} rail={golden[1]['rail']}" in logits_out
        ), f"Unexpected CLI logits:\n{logits_out}"

        metrics = drv.get_metrics()
        fw_logits = drv.get_logits()
        assert metrics[0] == 0x48435632
        assert metrics[11] == 0
        assert metrics[5] == 1 and metrics[6] == 5
        assert metrics[2] == 2 and metrics[3] == 2
        # Honest clinical severity: ECG MI (bit 3) + SpO2 (bit 0) + Temp (bit 1); EEG (bit 2) & EMG (bit 4) CLEAR!
        assert (metrics[7] & 0b11100) == 0b01000, f"EEG/EMG falsely triggered severity: 0b{metrics[7]:05b}"
        assert int(dut.ai_read_count.value) == 6 * 1024, (
            f"Expected 6144 DDR3 beats (6 misses, 1 cache hit), got {int(dut.ai_read_count.value)}"
        )
        for ch in range(3):
            assert metrics[12 + ch] == golden[ch]["class"]
            assert fw_logits[ch] == golden[ch]["logits"]

        await RisingEdge(dut.sys_clk)
        assert len(drv.osd_commits) >= 8
        assert int(dut.osd_commit_count.value) == len(drv.osd_commits)
        rtl_banner = int(dut.osd_sw_banner.value).to_bytes(16, "little").decode("ascii", errors="replace")
        assert rtl_banner == drv.get_banner()
        assert rtl_banner.startswith("AE350 CRIT"), f"Expected Critical OSD banner, got '{rtl_banner}'"

        schema = load_schema(SCHEMA_PATH)
        decoder = StreamDecoder(schema)
        packets = decoder.feed(bytes(drv.uart2_tx))
        assert len(packets) >= 7
        assert decoder.skipped_bytes == 0 and decoder.bad_packets == 0 and len(decoder.buffer) == 0
        last_pkt = packets[-1]
        fields = last_pkt["fields"]
        assert fields["decision_valid"] == 1 and fields["warmup_count"] == 5
        assert fields["final_class"] == 2 and fields["confidence"] == 2
        assert (fields["triggered_sensors"] & 0b11100) == 0b01000
        assert not any(last_pkt["faults"].values())
        assert all(last_pkt["readiness"].values())
        assert all(last_pkt["source_masks"]["valid"].values())
        assert fields["eeg_class_core"] == 3
        assert fields["ecg_class_core"] == 1
        assert fields["emg_class_core"] == 5

        dut._log.info(
            "AE350 CRIT COSIM PASS: apb_txns=%d ddr_beats=%d osd_commits=%d banner='%s' telem_pkts=%d",
            int(dut.apb_txn_count.value),
            int(dut.ai_read_count.value),
            int(dut.osd_commit_count.value),
            rtl_banner,
            len(packets),
        )
    finally:
        drv.close()


@cocotb.test()
async def test_ae350_honest_clinical_severity_normal(dut):
    """EEG Sleep (N3) + EMG Gesture (HND CLOS) + Normal ECG stay Normal; ECG MI alone escalates Critical."""
    cocotb.start_soon(Clock(dut.sys_clk, 20, unit="ns").start())
    await _reset_dut(dut)
    await _boot_weights(dut)

    eeg_n3 = _read_i16_window(REPLAY_HEX[0], 2)       # EEG class 3 (STAGE N3 -> Normal)
    ecg_norm = _read_i16_window(REPLAY_HEX[1], 0)     # ECG class 0 (NORM -> Normal)
    ecg_mi = _read_i16_window(REPLAY_HEX[1], 2)       # ECG class 1 (MI -> Critical)
    emg_close = _read_i16_window(REPLAY_HEX[2], 2)    # EMG class 5 (HND CLOS -> Normal)

    lib = _load_fw_library()
    drv = Ae350CosimDriver(dut, lib)
    try:
        await drv.init_fw()
        dut.spo2_raw.value = 98  # Normal SpO2
        dut.temp_raw.value = 73  # Normal Temp (36.5 C)
        dut.vitals_updated.value = 1

        now_ms = 100
        # 7 frames: populate EEG=3, ECG=0, EMG=5 then repeat EMG (cache hit) x4 for fast 5-event warmup
        frames = [
            (0, eeg_n3),
            (1, ecg_norm),
            (2, emg_close),
            (2, emg_close),
            (2, emg_close),
            (2, emg_close),
            (2, emg_close),
        ]
        for ch, wav in frames:
            now_ms, _ = await _dispatch_one_frame(dut, drv, ch, wav, now_ms)
            now_ms += 100

        m = drv.get_metrics()
        assert m[5] == 1 and m[6] == 5, f"Expected warmed-up valid decision: {m[5:7]}"
        assert (m[12], m[13], m[14]) == (3, 0, 5), f"Unexpected classes: {m[12:15]}"
        assert m[2] == 0, f"EEG Sleep + EMG Gesture MUST stay Normal (0), got final_class={m[2]}"
        assert m[7] == 0, f"Expected triggered_sensors=0, got 0b{m[7]:05b}"
        assert drv.get_banner().startswith("AE350 NORM"), f"Expected Normal banner, got '{drv.get_banner()}'"

        # Now inject ECG MI (class 1) while keeping vitals Normal and EEG/EMG at Sleep/Gesture:
        # 3 consecutive MI frames shift 5-event majority vote (3 Critical vs 2 Normal) -> Critical!
        for _ in range(3):
            now_ms, _ = await _dispatch_one_frame(dut, drv, 1, ecg_mi, now_ms)
            now_ms += 100

        m2 = drv.get_metrics()
        assert m2[13] == 1, f"Expected ECG class 1 (MI), got {m2[13]}"
        assert m2[2] == 2, f"ECG MI must escalate to Critical (2), got {m2[2]}"
        assert m2[7] == 0b01000, f"Expected ONLY ECG bit [3] triggered, got 0b{m2[7]:05b}"
        assert drv.get_banner().startswith("AE350 CRIT"), f"Expected Critical banner on ECG MI, got '{drv.get_banner()}'"

        dut._log.info(
            "AE350 HONEST SEVERITY PASS: sleep(c3)+gesture(c5)+norm_ecg(c0) -> NORM(trig=0), ecg_mi(c1) -> CRIT(trig=0x08)"
        )
    finally:
        drv.close()


@cocotb.test()
async def test_ae350_live_ood_abstention_flatline_rail_lowmargin(dut):
    """Live AE350 OOD abstention on Flatline, ADC Rail Clipping, and Low-Margin, plus 3-frame drop & recovery."""
    cocotb.start_soon(Clock(dut.sys_clk, 20, unit="ns").start())
    await _reset_dut(dut)
    await _boot_weights(dut)

    eeg_w0 = _read_i16_window(REPLAY_HEX[0], 0)
    ecg_w0 = _read_i16_window(REPLAY_HEX[1], 0)
    ecg_w1 = _read_i16_window(REPLAY_HEX[1], 1)
    emg_w0 = _read_i16_window(REPLAY_HEX[2], 0)

    # Construct the 3 live OOD fault waveforms for ECG:
    # 1) Flatline: zero amplitude -> raw_mav=0 (<7), spec_ac_q4=0 (<74)
    ood_flatline = [0] * 2048
    # 2) ADC Rail Clipping: alternating +/-2047 -> adc_rail_count=2048 (> max_rail_cnt=64)
    ood_rail = [2047 if (i & 1) == 0 else -2047 for i in range(2048)]
    # 3) Low Margin (inside MAV [7..123], AC_Q4 [74..235], Rail <= 64, ONLY margin=0 < margin_min=1)
    ood_low_margin = [int(round((30 * a + 70 * b) / 100.0)) for a, b in zip(ecg_w0, ecg_w1)]

    # Pre-verify low-margin vector isolates the margin OOD condition
    lm_spec = spectrogram(ood_low_margin)
    lm_stats = signal_quality_stats(ood_low_margin, lm_spec)
    lm_ref = cnn_forward(lm_spec, decode_weight_image(read_hex_image(WEIGHT_TILE_HEX[1]), 6), raw_samples=ood_low_margin)
    assert 7 <= lm_stats["raw_mav_counts"] <= 123
    assert 74 <= lm_stats["spec_ac_mean_q4"] <= 235
    assert lm_stats["adc_rail_count"] == 0
    assert int(lm_ref["top1_top2_margin"]) == 0

    lib = _load_fw_library()
    drv = Ae350CosimDriver(dut, lib)
    try:
        await drv.init_fw()
        dut.spo2_raw.value = 98
        dut.temp_raw.value = 73
        dut.vitals_updated.value = 1

        # Establish valid Normal baseline ending with ECG cached (ch=1 loaded in 32 KB weight cache)
        now_ms = 100
        for ch, wav in [(0, eeg_w0), (2, emg_w0), (1, ecg_w0), (1, ecg_w0), (1, ecg_w0), (1, ecg_w0), (1, ecg_w0)]:
            now_ms, _ = await _dispatch_one_frame(dut, drv, ch, wav, now_ms)
            now_ms += 100

        m0 = drv.get_metrics()
        assert m0[5] == 1 and m0[2] == 0 and m0[1] != HEALTH_ABSTAIN
        assert drv.get_banner().startswith("AE350 NORM")

        # ── Fault 1: Flatline on ECG (1st OOD frame -> ABSTAIN banner, vote window held, dval stays 1) ──
        now_ms, _ = await _dispatch_one_frame(dut, drv, 1, ood_flatline, now_ms, expect_prefetch=False)
        sig_e_flat = drv.apb_last_read[REG_ACCEL_SIG_ENERGY]
        assert sig_e_flat == 0, f"Flatline must produce raw_mav=0, ac_q4=0; got 0x{sig_e_flat:08x}"
        m1 = drv.get_metrics()
        assert m1[1] == HEALTH_ABSTAIN, f"Flatline did not enter HEALTH_ABSTAIN(8): health={m1[1]}"
        assert m1[2] == 0 and m1[5] == 1, "Transient 1st OOD frame must hold vote window & decision_valid"
        assert drv.get_banner() == "AE350 ABSTAIN   ", f"Unexpected flatline banner: '{drv.get_banner()}'"
        osd_ecg_cls = (drv.osd_commits[-1]["summary"] >> 22) & 0x7
        assert osd_ecg_cls == CLS_DISPLAY_ABSTAIN, f"OSD ECG class must be ABSTAIN(7), got {osd_ecg_cls}"
        st1 = await drv.send_cli("status", now_ms)
        assert "ABSTAIN=1(0x08,cnt=1)" in st1, f"Unexpected flatline CLI status:\n{st1}"
        now_ms += 100

        # ── Fault 2: ADC Rail Clipping on ECG (2nd OOD frame -> rail_cnt=2048, cnt=2) ──
        now_ms, _ = await _dispatch_one_frame(dut, drv, 1, ood_rail, now_ms, expect_prefetch=False)
        clip_rail = drv.apb_last_read[REG_ACCEL_CLIP_STAT]
        assert (clip_rail & 0xFFF) == 2048, f"Expected adc_rail_count=2048, got {clip_rail & 0xFFF}"
        m2 = drv.get_metrics()
        assert m2[1] == HEALTH_ABSTAIN and m2[5] == 1
        assert drv.get_banner() == "AE350 ABSTAIN   "
        st2 = await drv.send_cli("status", now_ms)
        assert "ABSTAIN=1(0x08,cnt=2)" in st2, f"Unexpected rail CLI status:\n{st2}"
        lg2 = await drv.send_cli("logits", now_ms)
        assert "ECG[ABSTAIN]:" in lg2 and "rail=2048" in lg2, f"Unexpected rail CLI logits:\n{lg2}"
        now_ms += 100

        # ── Fault 3: Low Margin on ECG (3rd consecutive OOD frame -> persistent drop: source_valid & dval=0!) ──
        now_ms, _ = await _dispatch_one_frame(dut, drv, 1, ood_low_margin, now_ms, expect_prefetch=False)
        clip_lm = drv.apb_last_read[REG_ACCEL_CLIP_STAT]
        sig_lm = drv.apb_last_read[REG_ACCEL_SIG_ENERGY]
        assert ((clip_lm >> 12) & 0xFF) == 0, f"Expected top1_top2_margin=0, got {(clip_lm >> 12) & 0xFF}"
        assert (clip_lm & 0xFFF) == 0
        assert ((sig_lm >> 16) & 0xFFFF) == lm_stats["raw_mav_counts"]
        assert (sig_lm & 0xFFFF) == lm_stats["spec_ac_mean_q4"]
        m3 = drv.get_metrics()
        assert m3[1] == HEALTH_ABSTAIN
        assert (m3[8] & 0x08) == 0, f"3rd consecutive OOD must clear ECG source_valid bit: mask=0x{m3[8]:02x}"
        assert m3[5] == 0, f"3rd consecutive OOD must drop decision_valid=0, got {m3[5]}"
        assert drv.get_banner() == "AE350 ABSTAIN   "
        st3 = await drv.send_cli("status", now_ms)
        assert "ABSTAIN=1(0x08,cnt=3)" in st3 and "DVAL=0" in st3, f"Unexpected low-margin CLI status:\n{st3}"

        # Advance 100 ms and step firmware so the 10 Hz telemetry packet captures the persistent OOD state
        now_ms += 100
        dut.timestamp_now.value = now_ms
        await drv.step_fw()

        # Decode UART2 telemetry emitted at the persistent OOD frame
        schema = load_schema(SCHEMA_PATH)
        decoder = StreamDecoder(schema)
        pkts = decoder.feed(bytes(drv.uart2_tx))
        assert decoder.bad_packets == 0 and len(pkts) >= 1
        ood_pkt = pkts[-1]
        assert ood_pkt["fields"]["health_state"] == HEALTH_ABSTAIN
        assert ood_pkt["fields"]["ecg_class_core"] == CLS_DISPLAY_ABSTAIN
        assert ood_pkt["fields"]["decision_valid"] == 0
        assert not ood_pkt["source_masks"]["valid"]["ECG"]

        # ── Recovery: clean in-distribution ECG win0 clears ABSTAIN & restores decision_valid=1 ──
        now_ms, _ = await _dispatch_one_frame(dut, drv, 1, ecg_w0, now_ms, expect_prefetch=False)
        m4 = drv.get_metrics()
        assert m4[1] != HEALTH_ABSTAIN, f"Clean ECG frame did not clear HEALTH_ABSTAIN: {m4[1]}"
        assert (m4[8] & 0x08) == 0x08 and m4[5] == 1 and m4[2] == 0
        assert drv.get_banner().startswith("AE350 NORM"), f"Recovery banner mismatch: '{drv.get_banner()}'"

        dut._log.info(
            "AE350 LIVE OOD ABSTENTION PASS: flatline(mav=0,ac=0) + rail(2048) + low_margin(0) -> "
            "HEALTH_ABSTAIN(8) + 3-frame drop(dval=0) + clean recovery(NORM)"
        )
    finally:
        drv.close()
