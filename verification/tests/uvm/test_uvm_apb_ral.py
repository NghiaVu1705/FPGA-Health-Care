"""pyuvm APB3 RAL Test Suite for `biomed_ai_subsystem`.

Instantiates a full `uvm_env` (`ApbRalEnv`) containing:
  - `ApbAgent` (active APB3 master driver + purely passive APB3 protocol monitor)
  - `BiomedRegModel` (`uvm_reg_block` covering every CSR 0x0000..0x2018)
  - `ApbRegAdapter` + explicit `ApbRegPredictor` (`uvm_subscriber` on `ApbMonitor.ap`)
  - `BiomedScoreboard` (`uvm_scoreboard` consuming `ApbMonitor.ap` via `uvm_tlm_analysis_fifo`)
  - `BiomedCoverageCollector` (passive-monitor `uvm_subscriber` tracking `apb_op × csr_block`)

Executes reusable RAL sequences:
  1. `ResetValueSeq` (verifies reset defaults across all CSRs)
  2. `RwWalkBitSeq` (walking-1/0 bit-bash, W1P SOFT_RESET/OSD_COMMIT, W1C IRQ_STAT, reserved-alias safety)
  3. `RoProtectionSeq` (verifies RO CSRs resist illegal writes without aliasing/error)
  4. `WeightWindowCrcSeq` (PSTRB partial write + full 2,048 B EEG/ECG/EMG tile uploads, 512-word BSRAM readback, SW_WGT_READY, and HW IEEE CRC-32 verification)
"""

from __future__ import annotations

import os
import random
from pathlib import Path

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge
from pyuvm import ConfigDB, uvm_env, uvm_test

from env import (
    ApbAgent,
    ApbRegAdapter,
    ApbRegPredictor,
    BiomedCoverageCollector,
    BiomedRegModel,
    BiomedScoreboard,
    ResetValueSeq,
    RoProtectionSeq,
    RwWalkBitSeq,
    WeightWindowCrcSeq,
)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
TILE_HEX = {
    "eeg": PROJECT_ROOT / "rtl/roms/eeg/cnn_weights.hex",
    "ecg": PROJECT_ROOT / "rtl/roms/ecg/cnn_weights.hex",
    "emg": PROJECT_ROOT / "rtl/roms/emg/cnn_weights.hex",
}


def _read_tile(path: Path) -> bytes:
    raw = [int(line.strip(), 16) & 0xFF for line in path.read_text().splitlines() if line.strip()]
    assert len(raw) == 26624, f"{path}: expected 26624 bytes, got {len(raw)}"
    return bytes(raw)


def _init_idle_inputs(dut) -> None:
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
    dut.timestamp_now.value = 0x0001_2345
    dut.eeg_epoch.value = 0x11
    dut.ecg_epoch.value = 0x22
    dut.emg_epoch.value = 0x33
    dut.eeg_frame_id.value = 0x101
    dut.ecg_frame_id.value = 0x202
    dut.emg_frame_id.value = 0x303
    dut.eeg_frame_timestamp.value = 100
    dut.ecg_frame_timestamp.value = 200
    dut.emg_frame_timestamp.value = 300
    dut.eeg_discontinuity.value = 0
    dut.ecg_discontinuity.value = 0
    dut.emg_discontinuity.value = 0
    dut.spo2_valid.value = 1
    dut.temp_valid.value = 1
    dut.spo2_timestamp.value = 50
    dut.temp_timestamp.value = 60
    dut.expected_eeg_crc.value = 0x1111_AAAA
    dut.expected_ecg_crc.value = 0x2222_BBBB
    dut.expected_emg_crc.value = 0x3333_CCCC
    dut.expected_model_crc_valid.value = 1
    dut.apb_psel.value = 0
    dut.apb_penable.value = 0
    dut.apb_pwrite.value = 0
    dut.apb_paddr.value = 0
    dut.apb_pwdata.value = 0
    dut.apb_pstrb.value = 0
    dut.csr_ddr_calib_sys.value = 1
    dut.csr_boot_run_enable.value = 1
    dut.csr_mode_replay.value = 1
    dut.csr_replay_case.value = 2
    dut.csr_ddr_bridge_err.value = 0
    dut.csr_sensor_overflow_err.value = 0
    dut.csr_vitals_invalid.value = 0
    dut.csr_btn_status.value = 0x5
    dut.csr_mode_epoch.value = 0x0042
    dut.csr_eeg_queue_stat.value = 0x0102_0304
    dut.csr_ecg_queue_stat.value = 0x0506_0708
    dut.csr_emg_queue_stat.value = 0x090A_0B0C
    dut.csr_proto_err_cnt.value = 0x0000_0007


class ApbRalEnv(uvm_env):
    """Reusable pyuvm APB3 RAL verification environment."""

    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)
        self.apb_agent: ApbAgent | None = None
        self.reg_model: BiomedRegModel | None = None
        self.reg_adapter: ApbRegAdapter | None = None
        self.reg_predictor: ApbRegPredictor | None = None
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
        self.scoreboard = BiomedScoreboard("scoreboard", self)
        self.coverage = BiomedCoverageCollector("coverage", self)

    def connect_phase(self) -> None:
        super().connect_phase()
        self.reg_model.apb_map.set_sequencer(self.apb_agent.sequencer)
        self.reg_model.apb_map.set_adapter(self.reg_adapter)
        self.apb_agent.ap.connect(self.reg_predictor.analysis_export)
        self.apb_agent.ap.connect(self.scoreboard.apb_fifo.analysis_export)
        self.apb_agent.ap.connect(self.coverage.apb_sub.analysis_export)


@pyuvm.test(timeout_time=200, timeout_unit="ms")
class UvmApbRalTest(uvm_test):
    """Full APB3 RAL verification (reset, RW walk, W1P/W1C, RO protect, 32KB weight window + CRC32 + OOD CSRs)."""

    def build_phase(self) -> None:
        super().build_phase()
        self.dut = cocotb.top
        self.seed = int(os.environ.get("COCOTB_RANDOM_SEED", "1"))
        self.tiles = {mod: _read_tile(path) for mod, path in TILE_HEX.items()}

        ConfigDB().set(None, "*", "dut", self.dut)
        ConfigDB().set(None, "*", "sb_tiles", self.tiles)
        ConfigDB().set(None, "*", "sb_require_inferences", False)
        ConfigDB().set(None, "*", "cov_suite_name", "uvm_apb_ral")
        ConfigDB().set(
            None,
            "*",
            "cov_active_groups",
            ("apb_op", "csr_block", "apb_op_x_csr_block"),
        )
        self.env = ApbRalEnv("env", self)

    async def run_phase(self) -> None:
        self.raise_objection()
        cocotb.start_soon(Clock(self.dut.sys_clk, 20, unit="ns").start())

        # Synchronous reset sequence
        _init_idle_inputs(self.dut)
        for _ in range(8):
            await RisingEdge(self.dut.sys_clk)
        await FallingEdge(self.dut.sys_clk)
        self.dut.rst_n.value = 1
        for _ in range(4):
            await RisingEdge(self.dut.sys_clk)

        self.env.reg_model.reset_mirrors()

        # 1. Reset value verification across all deterministic CSRs
        reset_seq = ResetValueSeq("reset_value_seq", self.env.reg_model)
        await reset_seq.start(self.env.apb_agent.sequencer)

        # 2. RO protection check (verify RO registers resist illegal writes across sys/acq/accel)
        ro_seq = RoProtectionSeq("ro_protect_seq", self.env.reg_model)
        await ro_seq.start(self.env.apb_agent.sequencer)

        # 3. RW walking-1/0 bit-bash + W1P SOFT_RESET/OSD_COMMIT + W1C IRQ_STAT + reserved alias safety
        rw_seq = RwWalkBitSeq("rw_walk_seq", self.env.reg_model, dut=self.dut)
        await rw_seq.start(self.env.apb_agent.sequencer)

        # 4. 26,624 B v5 weight-window PSTRB + real EEG/ECG/EMG + random tile streaming CRC-32 & OOD envelope verification
        rng = random.Random(self.seed ^ 0xA9B3_2026)
        rand_tile = bytes(rng.getrandbits(8) for _ in range(26624))
        wgt_seq = WeightWindowCrcSeq(
            "weight_window_crc_seq",
            self.env.reg_model,
            tiles=[
                ("eeg", self.tiles["eeg"]),
                ("ecg", self.tiles["ecg"]),
                ("emg", self.tiles["emg"]),
                (f"random_seed{self.seed}", rand_tile),
            ],
        )
        await wgt_seq.start(self.env.apb_agent.sequencer)

        for _ in range(4):
            await RisingEdge(self.dut.sys_clk)

        # Verify passive monitor had zero APB protocol violations and predictor had zero mirror mismatches
        assert not self.env.apb_agent.monitor.protocol_errors, (
            f"APB monitor protocol errors: {self.env.apb_agent.monitor.protocol_errors}"
        )
        assert not self.env.reg_predictor.mirror_mismatches, (
            f"RAL predictor mirror mismatches: {self.env.reg_predictor.mirror_mismatches}"
        )

        # Verify passive-monitor cross-coverage reached 100% of apb_op x csr_block (14/14, incl. raw_win)
        cov_rep = self.env.coverage.build_report()
        apb_cross = cov_rep["cross"]["apb_op_x_csr_block"]
        assert apb_cross["hit"] == apb_cross["total"], (
            f"Incomplete APB cross coverage ({apb_cross['hit']}/{apb_cross['total']}): "
            f"missing={apb_cross['missing']}"
        )

        self.logger.info(
            "UVM APB RAL PASS: reset_regs=%d ro_regs=%d rw_ops=%d tiles=%d apb_txns=%d cross=%d/%d",
            reset_seq.checked_regs,
            ro_seq.checked_regs,
            rw_seq.checked_ops,
            len(wgt_seq.verified_tiles),
            self.env.apb_agent.monitor.observed_count,
            apb_cross["hit"],
            apb_cross["total"],
        )
        self.drop_objection()
