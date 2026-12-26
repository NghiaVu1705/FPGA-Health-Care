"""C-Firmware <-> RTL APB3 Co-Simulation testbench (`ae350_cosim`).

Loads the ACTUAL compiled AE350 C firmware (`firmware/ae350/build/libae350_fw.{dylib,so}`)
via `ctypes` and bridges every C `mmio_read32()` / `mmio_write32()` to `0xF800_0000`
directly into live AMBA APB3 bus cycles on `ae350_apb_bfm` -> `biomed_ai_subsystem`
inside Verilator / Icarus Verilog!

Verifies end-to-end HW/SW parity:
  1. `fw_init()` reads `BUILD_ID` (`0x48435632`) and clears `SYS_CTRL.AUTO_SCHED_EN`.
  2. Real `BMEDWGT1` v3 weight image boots into behavioral DDR3 with verified CRCs.
  3. Firmware schedules EEG, ECG, and EMG replay frames (window 2 = Critical case)
     over APB3 (`LOAD_WEIGHT_DDR` -> hardware CRC32 check -> `ACCEL_CTRL.START`).
  4. Firmware reads back the 6 signed INT8 logits + class from `ACCEL_LOGITS_*` /
     `ACCEL_STATUS` and matches `ml/common/cnn_reference.py` bit-for-bit.
  5. Firmware commits atomic OSD HUD mailbox (`OSD_SUMMARY`, `OSD_VITALS`,
     `OSD_BANNER_0..3`, `OSD_CTRL.OSD_COMMIT`).
  6. Firmware emits byte-exact 133-byte `healthcare.telemetry.v1` packets over
     UART2 that decode cleanly with `verification/hil/telemetry.py` (`StreamDecoder`).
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
from cocotb.triggers import FallingEdge, RisingEdge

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
from preprocess.stft_transform import spectrogram  # noqa: E402
from verification.hil.telemetry import StreamDecoder, load_schema  # noqa: E402

# AE350 peripheral windows handled locally by the CPU model
AE350_UART1_BASE = 0xF0200000
AE350_UART2_BASE = 0xF0300000
AE350_WDT_BASE = 0xF0500000
AE350_GPIO_BASE = 0xF0700000
APB_EXT_BASE = 0xF8000000
APB_EXT_END = 0xFC000000

REG_SYS_CTRL = APB_EXT_BASE + 0x0004
REG_OSD_CTRL = APB_EXT_BASE + 0x2000
REG_OSD_SUMMARY = APB_EXT_BASE + 0x2004
REG_OSD_VITALS = APB_EXT_BASE + 0x2008
REG_OSD_BANNER_0 = APB_EXT_BASE + 0x200C
REG_OSD_BANNER_1 = APB_EXT_BASE + 0x2010
REG_OSD_BANNER_2 = APB_EXT_BASE + 0x2014
REG_OSD_BANNER_3 = APB_EXT_BASE + 0x2018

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


def _read_tile_bytes(path: Path) -> bytes:
    return bytes(int(s.strip(), 16) & 0xFF for s in path.read_text().splitlines() if s.strip())


class Ae350CosimDriver:
    """Lockstep bridge from synchronous C MMIO callbacks to async cocotb APB3 BFM.

    Runs C `fw_host_init()` / `fw_host_step()` in a dedicated daemon thread.
    Every C MMIO access to `0xF800_0000..0xFBFF_FFFF` blocks the C thread on a
    1-slot queue while the main cocotb coroutine drives a real multi-cycle
    SETUP->ACCESS APB3 transaction through `ae350_apb_bfm` and returns the live
    RTL `apb_rsp_rdata`.
    """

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
            return self._bus_rsp_q.get(timeout=30.0) & 0xFFFFFFFF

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
            _ = self._bus_rsp_q.get(timeout=30.0)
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
        # Wait until BFM is ready on a clean falling edge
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
    for _ in range(150000):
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
    assert idx == len(image), f"BMEDWGT1 flash boot stalled at byte {idx}"

    for _ in range(40000):
        await RisingEdge(dut.sys_clk)
        if int(dut.weight_load_done.value) == 1 or int(dut.weight_load_error.value) == 1:
            break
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


@cocotb.test()
async def test_ae350_c_firmware_rtl_apb3_cosim(dut):
    """Run real AE350 C firmware over live APB3 BFM against biomed_ai_subsystem."""
    cocotb.start_soon(Clock(dut.sys_clk, 20, unit="ns").start())
    await _reset_dut(dut)
    await _boot_weights(dut)

    # Golden Python references for replay window 2 (Critical case: EEG c2, ECG c4, EMG c3)
    window = 2
    samples = {ch: _read_i16_window(REPLAY_HEX[ch], window) for ch in range(3)}
    golden = {}
    for ch in range(3):
        spec = spectrogram(samples[ch])
        params = decode_weight_image(read_hex_image(WEIGHT_TILE_HEX[ch]), n_classes=6)
        ref = cnn_forward(spec, params)
        golden[ch] = (int(ref["class"]), [int(x) for x in ref["logits"]])

    lib = _load_fw_library()
    drv = Ae350CosimDriver(dut, lib)
    try:
        # 1. Boot C firmware over live APB3
        assert int(dut.sw_auto_sched_en.value) == 1, "AUTO_SCHED_EN must default to 1 on reset"
        await drv.init_fw()
        await RisingEdge(dut.sys_clk)
        assert drv.apb_reads > 0 and drv.apb_writes > 0
        assert int(dut.apb_txn_count.value) == (drv.apb_reads + drv.apb_writes)
        assert int(dut.sw_auto_sched_en.value) == 0, "Firmware must clear AUTO_SCHED_EN in RTL"
        assert int(dut.osd_sw_override.value) == 1, "Firmware must enable OSD_SW_OVERRIDE in RTL"
        assert int(dut.osd_commit_count.value) >= 1, "Firmware must pulse OSD_COMMIT on init"
        assert b"AE350 HealthCare SoC HCV2 ready" in bytes(drv.uart1_tx)

        # 2. Drive 7 frames (EEG, ECG, EMG, EMG cache-hit, EEG, ECG, EMG) under AE350 firmware control
        #    - First 3 frames populate all 5 sources (EEG/ECG/EMG + SpO2/Temp) -> warmup=1
        #    - 4th frame (EMG again) exercises weight-cache hit (skips DDR3 prefetch) -> warmup=2
        #    - Frames 5..7 complete 5-event fusion warmup -> decision_valid=1, HIGH conf, Critical banner
        dut.spo2_raw.value = 88  # Critical SpO2 (<90)
        dut.temp_raw.value = 79  # Critical Temp (>39.0 C)
        dut.vitals_updated.value = 1

        schedule_seq = [0, 1, 2, 2, 0, 1, 2]
        expected_accepted = [0, 0, 0]
        now_ms = 100
        for step_idx, ch in enumerate(schedule_seq):
            prev_ai_reads = int(dut.ai_read_count.value)
            expect_prefetch = (step_idx != 3)  # step 3 repeats EMG (cache hit)
            dut.timestamp_now.value = now_ms
            getattr(dut, ["eeg_frame_ready", "ecg_frame_ready", "emg_frame_ready"][ch]).value = 1

            # Step firmware: either triggers LOAD_WEIGHT_DDR (SCHED_WAIT_WGT=1) or direct START (SCHED_WAIT_INFER=2)
            await drv.step_fw()
            m = drv.get_metrics()
            assert m[11] == 0, f"Unexpected fault before prefetch ch={ch}: fault_mask=0x{m[11]:02x}"
            if expect_prefetch:
                assert m[17] == 1, f"Expected SCHED_WAIT_WGT (1) for ch={ch}, got sched_state={m[17]}"
                # Poll until 2,048 B DDR3 prefetch (64x32B, ~2177 cycles) completes,
                # firmware verifies HW CRC32 against boot CRC, and asserts ACCEL_CTRL.START
                started = False
                for _ in range(25):
                    for _ in range(250):
                        await RisingEdge(dut.sys_clk)
                    dut.timestamp_now.value = now_ms
                    await drv.step_fw()
                    m = drv.get_metrics()
                    assert m[11] == 0, (
                        f"Fault during weight prefetch/CRC check ch={ch}: fault_mask=0x{m[11]:02x}"
                    )
                    if m[17] == 2:
                        started = True
                        break
                assert started, f"Firmware did not transition to SCHED_WAIT_INFER for ch={ch} (state={m[17]})"
                assert int(dut.ai_read_count.value) - prev_ai_reads == 64, (
                    f"Expected 64 DDR3 beats (2048 B) for ch={ch}, got {int(dut.ai_read_count.value) - prev_ai_reads}"
                )
            else:
                assert m[17] == 2, f"Expected immediate cache-hit SCHED_WAIT_INFER (2) for ch={ch}, got {m[17]}"
                assert int(dut.ai_read_count.value) == prev_ai_reads, (
                    "Cache-hit dispatch should not issue redundant DDR3 reads"
                )

            # Stream 2048 samples into STFT -> TinyCNN-v2
            await _stream_channel_frame(dut, ch, samples[ch])
            expected_accepted[ch] += 1

            # Wait for TinyCNN-v2 (~127,337 cycles = 2.55 ms @ 50 MHz) + poll firmware until completion latched
            done_seen = False
            for poll_i in range(360):
                for _ in range(500):
                    await RisingEdge(dut.sys_clk)
                if poll_i > 0 and (poll_i % 100) == 0:
                    now_ms += 1  # 50,000 cycles = 1 ms @ 50 MHz
                dut.timestamp_now.value = now_ms
                await drv.step_fw()
                m = drv.get_metrics()
                assert m[11] == 0, f"Unexpected fault during inference ch={ch}: fault_mask=0x{m[11]:02x}"
                if m[19 + ch] >= expected_accepted[ch]:
                    done_seen = True
                    break
            assert done_seen, f"Firmware did not latch inference completion for channel {ch} (step {step_idx})"
            # Advance 100 ms between frames so 10 Hz telemetry emits a packet per frame
            # while all 5 clinical sources remain fresh well inside stale windows.
            now_ms += 100

        # Exercise interactive USB-UART1 CLI over live RTL
        drv.uart1_rx.extend(b"status\r\n")
        dut.timestamp_now.value = now_ms
        await drv.step_fw()
        uart1_text = bytes(drv.uart1_tx).decode("ascii", errors="replace")
        assert (
            "BUILD=0x48435632" in uart1_text
            and "HEALTH=" in uart1_text
            and "CLASS=2" in uart1_text
            and "CONF=2" in uart1_text
            and "DVAL=1" in uart1_text
            and "CH[EEG,ECG,EMG]=2,4,3" in uart1_text
        ), f"Expected CLI status response on UART1, got:\n{uart1_text}"

        # 3. Verify bit-exact class, 6 signed INT8 logits, and 5-event fusion decision
        metrics = drv.get_metrics()
        fw_logits = drv.get_logits()
        assert metrics[0] == 0x48435632, f"Unexpected BUILD_ID: 0x{metrics[0]:08x}"
        assert metrics[11] == 0, f"Unexpected fault_mask: 0x{metrics[11]:02x}"
        assert metrics[5] == 1, f"Expected decision_valid=1 after 5 full-source frames, got {metrics[5]}"
        assert metrics[6] == 5, f"Expected warmup_count=5, got {metrics[6]}"
        assert metrics[2] == 2, f"Expected Critical final_class=2, got {metrics[2]}"
        assert metrics[3] == 2, f"Expected HIGH confidence=2, got {metrics[3]}"
        assert int(dut.ai_read_count.value) == 6 * 64, (
            f"Expected 384 total DDR3 beats (6 misses, 1 cache hit), got {int(dut.ai_read_count.value)}"
        )
        for ch in range(3):
            assert metrics[12 + ch] == golden[ch][0], (
                f"Channel {ch} class mismatch: fw={metrics[12 + ch]} golden={golden[ch][0]}"
            )
            assert fw_logits[ch] == golden[ch][1], (
                f"Channel {ch} logits mismatch: fw={fw_logits[ch]} golden={golden[ch][1]}"
            )

        # 4. Verify OSD atomic commit occurred in real RTL registers with Critical banner
        await RisingEdge(dut.sys_clk)
        assert len(drv.osd_commits) >= 8, f"Expected >=8 OSD mailbox commits, got {len(drv.osd_commits)}"
        assert int(dut.osd_commit_count.value) == len(drv.osd_commits)
        rtl_banner_int = int(dut.osd_sw_banner.value)
        rtl_banner = rtl_banner_int.to_bytes(16, "little").decode("ascii", errors="replace")
        assert rtl_banner == drv.get_banner(), f"RTL OSD banner '{rtl_banner}' != fw '{drv.get_banner()}'"
        assert rtl_banner.startswith("AE350 CRIT"), f"Expected Critical OSD banner, got '{rtl_banner}'"

        # 5. Verify UART2 telemetry stream decodes cleanly via verification/hil/telemetry.py
        schema = load_schema(SCHEMA_PATH)
        decoder = StreamDecoder(schema)
        packets = decoder.feed(bytes(drv.uart2_tx))
        assert len(packets) >= 7, f"Expected >=7 telemetry packets, got {len(packets)}"
        assert decoder.skipped_bytes == 0
        assert decoder.bad_packets == 0
        assert len(decoder.buffer) == 0
        last_pkt = packets[-1]
        fields = last_pkt["fields"]
        assert fields["decision_valid"] == 1
        assert fields["warmup_count"] == 5
        assert fields["final_class"] == 2
        assert fields["confidence"] == 2
        assert not any(last_pkt["faults"].values()), f"Telemetry faults: {last_pkt['faults']}"
        assert all(last_pkt["readiness"].values()), f"Telemetry readiness: {last_pkt['readiness']}"
        assert all(last_pkt["source_masks"]["valid"].values())
        assert not any(last_pkt["source_masks"]["stale"].values())
        assert not any(last_pkt["source_masks"]["error"].values())
        assert fields["eeg_class_core"] == golden[0][0]
        assert fields["ecg_class_core"] == golden[1][0]
        assert fields["emg_class_core"] == golden[2][0]

        dut._log.info(
            "AE350 C-RTL COSIM PASS: apb_txns=%d (rd=%d wr=%d) ddr_beats=%d osd_commits=%d "
            "banner='%s' telemetry_pkts=%d classes=[%d,%d,%d] margin=%d%%",
            int(dut.apb_txn_count.value),
            drv.apb_reads,
            drv.apb_writes,
            int(dut.ai_read_count.value),
            int(dut.osd_commit_count.value),
            rtl_banner,
            len(packets),
            metrics[12],
            metrics[13],
            metrics[14],
            metrics[4],
        )
    finally:
        drv.close()
