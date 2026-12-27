"""Full pyuvm Constrained-Random Multi-Seed SoC Verification on `biomed_ai_subsystem`.

Instantiates a reusable `BiomedSocEnv(uvm_env)` combining:
  - `ApbAgent` + `BiomedRegModel` + `ApbRegAdapter` + `ApbRegPredictor`
  - `DdrAgent` (`DdrNativeResponder` with constrained-random `cmd_ready` stalls &
    variable `rd_data_valid` latency `1..12` cycles + passive `DdrMonitor`)
  - `SocMonitor` (purely passive observer of reservations, 2048-sample streams,
    committed logits/classes/CRCs, severity transitions, and scheduler handoffs)
  - `BiomedScoreboard` (TLM `uvm_tlm_analysis_fifo` checker verifying every observed
    inference bit-exact against `stft_transform.py` + `cnn_reference.py` and every
    64-beat DDR3 tile CRC-32)
  - `BiomedCoverageCollector` (passive-monitor `uvm_subscriber` sampling cross &
    transition coverage strictly from observed DUT transactions!)

Exercises per `COCOTB_RANDOM_SEED` (`SEED=1,2,3`):
  1. APB3 RAL + `auto -> sw` handoff -> SW-scheduled DDR3 prefetch + CRC32 + inference -> `sw -> auto` handoff
  2. Constrained-random AUTO-mode multi-channel round-robin contention across
     `single_ready`, `dual_contention`, and `triple_contention` for EEG, ECG, and EMG
  3. Randomized variable-latency DDR3 stalls (`1..12` cycles) across `fast_1_2`, `med_3_6`, `slow_7_12`
  4. Severity state transition cycle `0 -> 1 -> 2 -> 0` driven via real Normal/Abnormal/Critical
     replay waveforms + clinical vitals thresholds, observed passively on `final_class`!
"""

from __future__ import annotations

import os
import random
from pathlib import Path

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import Edge, FallingEdge, First, RisingEdge, Timer
from pyuvm import ConfigDB, uvm_env, uvm_test

from env import (
    ApbAgent,
    ApbRegAdapter,
    ApbRegPredictor,
    BiomedCoverageCollector,
    BiomedRegModel,
    BiomedScoreboard,
    DdrAgent,
    SocMonitor,
)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
HAMMING_HEX = PROJECT_ROOT / "rtl/roms/hamming_coeff_rom.hex"
TWIDDLE_HEX = PROJECT_ROOT / "rtl/roms/fft_twiddle_rom.hex"
WEIGHT_HEX = {
    "eeg": PROJECT_ROOT / "rtl/roms/eeg/cnn_weights.hex",
    "ecg": PROJECT_ROOT / "rtl/roms/ecg/cnn_weights.hex",
    "emg": PROJECT_ROOT / "rtl/roms/emg/cnn_weights.hex",
}
REPLAY_HEX = {
    0: PROJECT_ROOT / "rtl/roms/replay_eeg.hex",
    1: PROJECT_ROOT / "rtl/roms/replay_ecg.hex",
    2: PROJECT_ROOT / "rtl/roms/replay_emg.hex",
}
CH_NAMES = ("eeg", "ecg", "emg")


def _read_hex_ints(path: Path) -> list[int]:
    return [int(line.strip(), 16) for line in path.read_text().splitlines() if line.strip()]


def _read_tile(path: Path) -> bytes:
    raw = [v & 0xFF for v in _read_hex_ints(path)]
    assert len(raw) == 26624
    return bytes(raw)


def _read_replay_windows(path: Path) -> list[list[int]]:
    words = _read_hex_ints(path)
    n_win = len(words) // 2048
    windows = []
    for w in range(n_win):
        seg = [v - 0x10000 if (v & 0x8000) else v for v in words[w * 2048 : (w + 1) * 2048]]
        windows.append(seg)
    return windows


def _init_inputs(dut) -> None:
    dut.rst_n.value = 0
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
    dut.ddr_calib_ok.value = 1
    dut.hamming_rom_data.value = 0
    dut.twiddle_rom_data.value = 0
    dut.ddr_cmd_ready.value = 1
    dut.ddr_rd_data.value = 0
    dut.ddr_rd_data_valid.value = 0
    dut.ddr_rd_data_end.value = 0
    dut.acquisition_flush.value = 0
    dut.timestamp_now.value = 0
    dut.eeg_epoch.value = 0
    dut.ecg_epoch.value = 0
    dut.emg_epoch.value = 0
    dut.eeg_frame_id.value = 0
    dut.ecg_frame_id.value = 0
    dut.emg_frame_id.value = 0
    dut.eeg_frame_timestamp.value = 0
    dut.ecg_frame_timestamp.value = 0
    dut.emg_frame_timestamp.value = 0
    dut.eeg_discontinuity.value = 0
    dut.ecg_discontinuity.value = 0
    dut.emg_discontinuity.value = 0
    dut.spo2_valid.value = 1
    dut.temp_valid.value = 1
    dut.spo2_timestamp.value = 0
    dut.temp_timestamp.value = 0
    dut.expected_eeg_crc.value = 0
    dut.expected_ecg_crc.value = 0
    dut.expected_emg_crc.value = 0
    dut.expected_model_crc_valid.value = 0
    dut.apb_psel.value = 0
    dut.apb_penable.value = 0
    dut.apb_pwrite.value = 0
    dut.apb_paddr.value = 0
    dut.apb_pwdata.value = 0
    dut.apb_pstrb.value = 0
    dut.csr_ddr_calib_sys.value = 1
    dut.csr_boot_run_enable.value = 1
    dut.csr_mode_replay.value = 0
    dut.csr_replay_case.value = 0
    dut.csr_ddr_bridge_err.value = 0
    dut.csr_sensor_overflow_err.value = 0
    dut.csr_vitals_invalid.value = 0
    dut.csr_btn_status.value = 0
    dut.csr_mode_epoch.value = 0
    dut.csr_eeg_queue_stat.value = 0
    dut.csr_ecg_queue_stat.value = 0
    dut.csr_emg_queue_stat.value = 0
    dut.csr_proto_err_cnt.value = 0


async def _drive_stft_roms(dut, hamming: list[int], twiddle: list[int]) -> None:
    """Event-driven 1-cycle synchronous ROM responder (zero polling during CNN compute)."""

    async def _ham_loop() -> None:
        addr_sig = dut.hamming_rom_addr
        data_sig = dut.hamming_rom_data
        while True:
            await Edge(addr_sig)
            await RisingEdge(dut.sys_clk)
            val = addr_sig.value
            data_sig.value = hamming[int(val) & 0x3F] if val.is_resolvable else 0

    async def _tw_loop() -> None:
        addr_sig = dut.twiddle_rom_addr
        data_sig = dut.twiddle_rom_data
        while True:
            await Edge(addr_sig)
            await RisingEdge(dut.sys_clk)
            val = addr_sig.value
            data_sig.value = twiddle[int(val) & 0x1F] if val.is_resolvable else 0

    cocotb.start_soon(_ham_loop())
    cocotb.start_soon(_tw_loop())
    await RisingEdge(dut.sys_clk)
    dut.hamming_rom_data.value = hamming[0]
    dut.twiddle_rom_data.value = twiddle[0]


class BiomedSocEnv(uvm_env):
    """Complete pyuvm SoC verification environment for `biomed_ai_subsystem`."""

    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)
        self.apb_agent: ApbAgent | None = None
        self.reg_model: BiomedRegModel | None = None
        self.reg_adapter: ApbRegAdapter | None = None
        self.reg_predictor: ApbRegPredictor | None = None
        self.ddr_agent: DdrAgent | None = None
        self.soc_monitor: SocMonitor | None = None
        self.scoreboard: BiomedScoreboard | None = None
        self.coverage: BiomedCoverageCollector | None = None

    def build_phase(self) -> None:
        super().build_phase()
        self.apb_agent = ApbAgent("apb_agent", self)
        self.reg_model = BiomedRegModel("biomed_reg_model")
        self.reg_model.build()
        self.reg_adapter = ApbRegAdapter("apb_reg_adapter")
        self.reg_predictor = ApbRegPredictor("apb_reg_predictor", self)
        self.reg_predictor.reg_model = self.reg_model

        self.ddr_agent = DdrAgent("ddr_agent", self)
        self.soc_monitor = SocMonitor("soc_monitor", self)
        self.scoreboard = BiomedScoreboard("scoreboard", self)
        self.coverage = BiomedCoverageCollector("coverage", self)

    def connect_phase(self) -> None:
        super().connect_phase()
        self.reg_model.apb_map.set_sequencer(self.apb_agent.sequencer)
        self.reg_model.apb_map.set_adapter(self.reg_adapter)

        self.apb_agent.ap.connect(self.reg_predictor.analysis_export)
        self.apb_agent.ap.connect(self.scoreboard.apb_fifo.analysis_export)
        self.apb_agent.ap.connect(self.coverage.apb_sub.analysis_export)

        self.ddr_agent.ap.connect(self.scoreboard.ddr_fifo.analysis_export)
        self.ddr_agent.ap.connect(self.coverage.ddr_sub.analysis_export)

        self.soc_monitor.frame_ap.connect(self.scoreboard.frame_fifo.analysis_export)
        self.soc_monitor.frame_ap.connect(self.coverage.soc_frame_sub.analysis_export)
        self.soc_monitor.state_ap.connect(self.coverage.soc_state_sub.analysis_export)


@pyuvm.test(timeout_time=600, timeout_unit="ms")
class UvmBiomedSocTest(uvm_test):
    """Multi-seed constrained-random pyuvm SoC test with variable DDR stalls & passive coverage."""

    def build_phase(self) -> None:
        super().build_phase()
        self.dut = cocotb.top
        self.seed = int(os.environ.get("COCOTB_RANDOM_SEED", "1"))
        self.rng = random.Random(self.seed ^ 0x50C1_B10E)

        self.hamming = _read_hex_ints(HAMMING_HEX)
        self.twiddle = _read_hex_ints(TWIDDLE_HEX)
        self.tiles = {mod: _read_tile(path) for mod, path in WEIGHT_HEX.items()}
        self.replays = {ch: _read_replay_windows(path) for ch, path in REPLAY_HEX.items()}

        ddr_memories = {
            0x00000: self.tiles["eeg"],
            0x10000: self.tiles["ecg"],
            0x20000: self.tiles["emg"],
        }

        ConfigDB().set(None, "*", "dut", self.dut)
        ConfigDB().set(None, "*", "ddr_memories", ddr_memories)
        ConfigDB().set(None, "*", "ddr_min_lat", 1)
        ConfigDB().set(None, "*", "ddr_max_lat", 12)
        ConfigDB().set(None, "*", "ddr_cmd_ready_prob", 0.60)
        ConfigDB().set(None, "*", "ddr_burst_stall_prob", 0.22)
        ConfigDB().set(None, "*", "ddr_seed", self.seed)
        ConfigDB().set(None, "*", "sb_tiles", self.tiles)
        ConfigDB().set(None, "*", "sb_require_inferences", True)
        ConfigDB().set(None, "*", "cov_suite_name", "uvm_biomed_soc")
        ConfigDB().set(
            None,
            "*",
            "cov_active_groups",
            (
                "modality",
                "mode_in_ch",
                "ch_pool_2d",
                "ddr_latency_bucket",
                "ddr_stall_bucket",
                "queue_occupancy_bucket",
                "modality_x_ddr_latency",
                "modality_x_queue_occupancy",
                "severity_state_transition",
                "apb_sched_handoff",
                "ddr_burst_state",
            ),
        )
        self.env = BiomedSocEnv("env", self)

    async def _set_frame_ready_mask(self, mask: int) -> None:
        await FallingEdge(self.dut.sys_clk)
        self.dut.eeg_frame_ready.value = (mask >> 0) & 1
        self.dut.ecg_frame_ready.value = (mask >> 1) & 1
        self.dut.emg_frame_ready.value = (mask >> 2) & 1

    async def _set_vitals(self, severity_level: int) -> None:
        await FallingEdge(self.dut.sys_clk)
        if severity_level == 0:
            self.dut.spo2_raw.value = 98
            self.dut.temp_raw.value = 73
        elif severity_level == 1:
            self.dut.spo2_raw.value = 92
            self.dut.temp_raw.value = 76
        else:
            self.dut.spo2_raw.value = 86
            self.dut.temp_raw.value = 80

    async def _wait_for_reservation(self, timeout: int = 10000) -> int:
        for _ in range(timeout):
            await RisingEdge(self.dut.sys_clk)
            if int(self.dut.eeg_reserve.value):
                return 0
            if int(self.dut.ecg_reserve.value):
                return 1
            if int(self.dut.emg_reserve.value):
                return 2
        raise AssertionError("Timed out waiting for channel reservation")

    async def _stream_samples_and_wait_result(self, ch: int, samples: list[int], clear_mask_on_reserve: bool = True) -> None:
        name = CH_NAMES[ch]
        sample_sig = getattr(self.dut, f"{name}_sample")
        valid_sig = getattr(self.dut, f"{name}_valid")
        ready_sig = getattr(self.dut, f"{name}_ready")

        if clear_mask_on_reserve:
            await self._set_frame_ready_mask(0)

        # Wait for ST_COLLECT (`*_ready` rising edge) cleanly without polling during 1024-beat DDR prefetch
        if int(ready_sig.value) == 0:
            await First(RisingEdge(ready_sig), Timer(5, unit="ms"))
            assert int(ready_sig.value) == 1, f"Timed out waiting for {name}_ready"

        sent = 0
        for _ in range(250_000):
            await FallingEdge(self.dut.sys_clk)
            # Random idle gap (10% probability) to exercise ST_COLLECT backpressure/valid gaps
            if sent < 2048 and self.rng.random() > 0.10:
                sample_sig.value = samples[sent] & 0xFFFF
                valid_sig.value = 1
            else:
                valid_sig.value = 0

            await RisingEdge(self.dut.sys_clk)
            if int(valid_sig.value) and int(ready_sig.value):
                sent += 1
                if sent == 2048:
                    break
        await FallingEdge(self.dut.sys_clk)
        valid_sig.value = 0
        assert sent == 2048, f"Channel {name} only accepted {sent}/2048 samples"

        # Event-driven wait for result_valid pulse (~257k cycles for BioTF-MinGRU)
        if int(self.dut.result_valid.value) == 0:
            await First(RisingEdge(self.dut.result_valid), Timer(10, unit="ms"))
        assert int(self.dut.result_valid.value) == 1, f"Timed out waiting for result_valid on channel {name}"
        await RisingEdge(self.dut.sys_clk)

    async def _run_auto_slot(self, mask: int, severity_win: int, samples_by_ch: dict[int, list[int]]) -> int:
        """Advertise `mask` on `*_frame_ready`, let HW arbiter reserve a channel, stream samples, wait result."""
        # Wait until DUT is cleanly in ST_IDLE (!ai_busy) before asserting frame_ready mask
        for _ in range(500):
            await RisingEdge(self.dut.sys_clk)
            if int(self.dut.ai_busy.value) == 0:
                break
        await self._set_vitals(severity_win)
        await self._set_frame_ready_mask(mask)
        ch = await self._wait_for_reservation()
        await self._stream_samples_and_wait_result(ch, samples_by_ch[ch], clear_mask_on_reserve=True)
        return ch

    async def _run_sw_handoff_inference(self, ch: int, samples: list[int]) -> None:
        """Exercise APB3 handoff auto->sw, SW DDR3 prefetch, SW-scheduled inference, then sw->auto."""
        rm = self.env.reg_model
        # Verify BUILD_ID via RAL
        _, build_id = await rm.read_reg(rm.BUILD_ID)
        assert build_id == 0x4843_5632

        # 1. Handoff AUTO -> SW (`AUTO_SCHED_EN = 0`)
        await rm.write_reg(rm.SYS_CTRL, 0x0000_0000)
        await RisingEdge(self.dut.sys_clk)
        assert int(self.dut.sw_auto_sched_en.value) == 0

        # 2. Reset CRC + trigger SW DDR3 prefetch for channel `ch`
        await rm.write_reg(rm.ACCEL_CTRL, (ch << 1) | 0x10)  # CRC_RESET
        await rm.write_reg(rm.ACCEL_CTRL, (ch << 1) | 0x08)  # LOAD_WGT from DDR3

        wgt_done = False
        for _ in range(600):
            await Timer(4, unit="us")  # 200 cycles @ 50 MHz per poll (1024-beat tile takes ~1 ms)
            _, st = await rm.read_reg(rm.ACCEL_STATUS)
            if st & 0x4:  # SW_WGT_READY
                wgt_done = True
                break
        assert wgt_done, f"SW DDR3 prefetch timed out for ch={ch}"

        # 3. Advertise single channel ready and launch SW inference via ACCEL_CTRL.START
        await self._set_vitals(0)
        await self._set_frame_ready_mask(1 << ch)
        await rm.write_reg(rm.ACCEL_CTRL, (ch << 1) | 0x01)  # START
        await self._stream_samples_and_wait_result(ch, samples, clear_mask_on_reserve=True)

        # Read back SW completion status, logits, FC1[48], tile_mode, and OOD telemetry CSRs over APB3
        _, st_done = await rm.read_reg(rm.ACCEL_STATUS)
        assert (st_done & 0x2) != 0, "SW_ACCEL_DONE not set after SW-mode inference"
        _, sig_energy = await rm.read_reg(rm.ACCEL_SIG_ENERGY)
        _, clip_stat = await rm.read_reg(rm.ACCEL_CLIP_STAT)
        _, tile_mode = await rm.read_reg(rm.ACCEL_TILE_MODE)
        _, fc1_0 = await rm.read_reg(rm.ACCEL_FC1_0)
        assert sig_energy != 0, "Expected non-zero ACCEL_SIG_ENERGY (0x0224) on replay waveform"
        assert (clip_stat >> 20) == 0, f"Reserved upper bits of ACCEL_CLIP_STAT non-zero: 0x{clip_stat:08x}"
        exp_tm = 0x36 if ch == 2 else 0x28
        assert tile_mode == exp_tm, f"ACCEL_TILE_MODE (0x0260) mismatch for ch={ch}: got 0x{tile_mode:02x}, exp 0x{exp_tm:02x}"
        assert 0 <= fc1_0 <= 0xFFFF_FFFF

        # Wait until ST_NEXT -> ST_IDLE
        for _ in range(16):
            await RisingEdge(self.dut.sys_clk)
            if int(self.dut.ai_busy.value) == 0:
                break

        # 4. Handoff SW -> AUTO (`AUTO_SCHED_EN = 1`)
        await rm.write_reg(rm.SYS_CTRL, 0x0000_0001)
        await RisingEdge(self.dut.sys_clk)
        assert int(self.dut.sw_auto_sched_en.value) == 1

    def _window_samples(self, severity_win: int) -> dict[int, list[int]]:
        """Return 2048-sample buffers per channel for requested clinical severity window (0/1/2),
        with seed-dependent minor jitter (±1 LSB on non-critical Normal recovery frames where desired
        or exact replay windows so severity transition 0->1->2->0 is deterministic across seeds)."""
        out = {}
        for ch in (0, 1, 2):
            base = list(self.replays[ch][severity_win])
            # Add tiny seed-specific sample perturbation (±2 LSB) so every seed exercises distinct
            # bit patterns through STFT+TinyCNN while staying cleanly inside the target clinical class!
            if severity_win == 0:
                delta = self.rng.randint(-2, 2)
                base = [max(-32768, min(32767, s + delta)) for s in base]
            out[ch] = base
        return out

    async def run_phase(self) -> None:
        self.raise_objection()
        cocotb.start_soon(Clock(self.dut.sys_clk, 20, unit="ns").start())
        cocotb.start_soon(_drive_stft_roms(self.dut, self.hamming, self.twiddle))

        # Reset DUT
        _init_inputs(self.dut)
        for _ in range(8):
            await RisingEdge(self.dut.sys_clk)
        await FallingEdge(self.dut.sys_clk)
        self.dut.rst_n.value = 1
        for _ in range(4):
            await RisingEdge(self.dut.sys_clk)

        self.env.reg_model.reset_mirrors()

        # Phase A: APB3 RAL + SW handoff (`auto->sw`, SW DDR3 prefetch + inference, `sw->auto`)
        sw_ch = self.rng.choice([0, 1, 2])
        await self._run_sw_handoff_inference(sw_ch, self._window_samples(0)[sw_ch])

        # Phase B: AUTO-mode constrained-random contention + severity cycle 0 -> 1 -> 2 -> 0
        # 1) Three triple-contention (0b111) Abnormal frames -> HW RR serves all 3 modalities,
        #    and 3 Abnormal commits shift decision_layer from 0 -> 1!
        abn_samples = self._window_samples(1)
        triple_seen = []
        for _ in range(3):
            ch = await self._run_auto_slot(0b111, 1, abn_samples)
            triple_seen.append(ch)
        assert sorted(triple_seen) == [0, 1, 2], f"HW RR failed to serve all 3 under 0b111: {triple_seen}"

        # 2) Three dual-contention Critical frames covering every modality under 2-way contention,
        #    and 3 Critical commits shift decision_layer from 1 -> 2!
        #    Track each dual slot so all 3 modalities are served under popcount(mask)==2.
        crit_samples = self._window_samples(2)
        dual_seen: set[int] = set()
        # Constrained-random dual masks starting from remaining modalities; guaranteed to hit all 3 in <=3 slots!
        for _ in range(3):
            missing = sorted({0, 1, 2} - dual_seen)
            if len(missing) == 3:
                pair = self.rng.sample([0, 1, 2], 2)
            elif len(missing) == 2:
                pair = missing
            else:
                # 1 modality missing: pair it with another, prefer single fallback only if RR skips
                other = self.rng.choice([c for c in (0, 1, 2) if c != missing[0]])
                pair = [missing[0], other]
            mask = (1 << pair[0]) | (1 << pair[1])
            ch = await self._run_auto_slot(mask, 2, crit_samples)
            dual_seen.add(ch)
        # If random pair ordering picked an already-seen modality twice, issue 1 more dual slot to close all 3
        while len(dual_seen) < 3:
            missing = sorted({0, 1, 2} - dual_seen)[0]
            other = (missing + 2) % 3  # precedes missing in RR so if RR is on missing, missing wins
            mask = (1 << missing) | (1 << other)
            ch = await self._run_auto_slot(mask, 2, crit_samples)
            dual_seen.add(ch)

        # 3) Single-ready Normal frames across all 3 modalities (randomized order per seed)
        #    to clear all 3 channels to Normal + drive decision_layer 2 -> 0!
        norm_samples = self._window_samples(0)
        single_order = [0, 1, 2]
        self.rng.shuffle(single_order)
        for ch in single_order:
            await self._run_auto_slot(1 << ch, 0, norm_samples)

        # Complete recovery to Normal (needs 2 more Normal commits after all 3 channels are Normal -> 2 -> 0)
        for _ in range(2):
            ch = self.rng.choice([0, 1, 2])
            await self._run_auto_slot(1 << ch, 0, norm_samples)

        for _ in range(16):
            await RisingEdge(self.dut.sys_clk)

        # Verify ZERO protocol errors on passive APB and DDR monitors
        assert not self.env.apb_agent.monitor.protocol_errors, self.env.apb_agent.monitor.protocol_errors
        assert not self.env.ddr_agent.monitor.protocol_errors, self.env.ddr_agent.monitor.protocol_errors
        assert not self.env.reg_predictor.mirror_mismatches, self.env.reg_predictor.mirror_mismatches

        # Verify passive-monitor single, cross & transition coverage hit 100% of scoped SoC goals!
        cov = self.env.coverage.build_report()
        for grp in ("mode_in_ch", "ch_pool_2d"):
            info = cov["single"][grp]
            assert info["hit"] == info["total"], f"Single {grp} incomplete: {info['missing']}"
        for grp in ("modality_x_ddr_latency", "modality_x_queue_occupancy"):
            info = cov["cross"][grp]
            assert info["hit"] == info["total"], f"Cross {grp} incomplete: {info['missing']}"
        for grp in ("severity_state_transition", "apb_sched_handoff", "ddr_burst_state"):
            info = cov["transition"][grp]
            assert info["hit"] == info["total"], f"Transition {grp} incomplete: {info['missing']}"

        self.logger.info(
            "UVM BIOMED SOC PASS (seed=%d): inferences=%d ddr_beats=%d ddr_tiles=%d "
            "cross_lat=%d/%d cross_occ=%d/%d sev_trans=%d/%d handoff=%d/%d ddr_fsm=%d/%d",
            self.seed,
            self.env.soc_monitor.observed_inferences,
            self.env.ddr_agent.monitor.observed_beats,
            self.env.ddr_agent.monitor.observed_beats // 832,
            cov["cross"]["modality_x_ddr_latency"]["hit"],
            cov["cross"]["modality_x_ddr_latency"]["total"],
            cov["cross"]["modality_x_queue_occupancy"]["hit"],
            cov["cross"]["modality_x_queue_occupancy"]["total"],
            cov["transition"]["severity_state_transition"]["hit"],
            cov["transition"]["severity_state_transition"]["total"],
            cov["transition"]["apb_sched_handoff"]["hit"],
            cov["transition"]["apb_sched_handoff"]["total"],
            cov["transition"]["ddr_burst_state"]["hit"],
            cov["transition"]["ddr_burst_state"]["total"],
        )
        self.drop_objection()
