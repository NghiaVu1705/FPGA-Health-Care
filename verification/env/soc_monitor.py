"""Purely passive SoC frame, inference, and control-state monitor for `biomed_ai_subsystem`.

Event-driven passive monitoring (zero idle VPI polling during 127k-cycle CNN runs):
  - Dedicated `Edge(sw_auto_sched_en)` watcher emits `apb_sched_handoff` (`auto->sw`, `sw->auto`)
  - Dedicated `Edge(final_class)` watcher emits `severity_state_transition` (`0->1`, `1->2`, `2->0`)
  - Frame capture watcher wakes on `*_reserve` rising edge, captures the exact concurrent
    `frame_ready` mask (single / dual / triple contention), captures all 2,048 accepted samples
    on `*_valid && *_ready`, then wakes on `RisingEdge(result_valid)` to publish `SocInferenceObs`!
"""

from __future__ import annotations

import cocotb
from cocotb.triggers import Edge, First, RisingEdge
from cocotb.utils import get_sim_time
from pyuvm import ConfigDB, uvm_analysis_port, uvm_monitor, uvm_sequence_item

CHANNEL_NAMES = {0: "eeg", 1: "ecg", 2: "emg"}


def _sig_int(sig, default: int = 0) -> int:
    val = sig.value
    if not val.is_resolvable:
        return default
    return int(val)


def _to_int16(word: int) -> int:
    w = word & 0xFFFF
    return w - 0x10000 if (w & 0x8000) else w


def _to_int8(byte: int) -> int:
    b = byte & 0xFF
    return b - 256 if (b & 0x80) else b


def unpack_logits48(raw48: int) -> list[int]:
    return [_to_int8((raw48 >> (8 * i)) & 0xFF) for i in range(6)]


class SocInferenceObs(uvm_sequence_item):
    """Passively captured end-to-end STFT+TinyCNN inference transaction."""

    def __init__(self, name: str = "soc_infer_obs") -> None:
        super().__init__(name)
        self.channel: int = 0
        self.modality: str = "eeg"
        self.samples: list[int] = []
        self.frame_ready_mask: int = 0
        self.queue_occupancy_bucket: str = "single_ready"
        self.sw_mode: bool = False
        self.class_out: int = 0
        self.max_score: int = 0
        self.logits: list[int] = [0] * 6
        self.cycle_count: int = 0
        self.model_crc32: int = 0
        self.raw_mav_counts: int = 0
        self.spec_ac_mean_q4: int = 0
        self.adc_rail_count: int = 0
        self.top1_top2_margin: int = 0
        self.has_ood_stats: bool = False
        self.fc1: list[int] = [0] * 48
        self.tile_mode: int = 0
        self.mode_in_ch: int = 0
        self.ch_pool_2d: bool = False
        self.has_coproc_stats: bool = False
        self.final_class: int = 0
        self.confidence: int = 0
        self.timestamp_ns: int = 0


class SocStateObs(uvm_sequence_item):
    """Passively observed DUT state transition on severity or scheduler mode wires."""

    def __init__(self, name: str = "soc_state_obs") -> None:
        super().__init__(name)
        self.kind: str = ""  # "severity" | "sched_handoff"
        self.prev_state: str = ""
        self.curr_state: str = ""
        self.timestamp_ns: int = 0


class SocMonitor(uvm_monitor):
    """Purely passive event-driven observer of `biomed_ai_subsystem` pins."""

    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)
        self.frame_ap: uvm_analysis_port | None = None
        self.state_ap: uvm_analysis_port | None = None
        self.dut = None
        self.clk = None
        self.rst_n = None
        self.observed_inferences: int = 0
        self.observed_state_transitions: int = 0

    def _get_cfg(self, key: str, default):
        try:
            return ConfigDB().get(self, "", key)
        except Exception:
            return default

    def build_phase(self) -> None:
        super().build_phase()
        self.frame_ap = uvm_analysis_port("frame_ap", self)
        self.state_ap = uvm_analysis_port("state_ap", self)
        self.dut = ConfigDB().get(self, "", "dut")
        self.clk = getattr(self.dut, self._get_cfg("soc_clk_name", "sys_clk"))
        self.rst_n = getattr(self.dut, self._get_cfg("soc_rst_name", "rst_n"))

    async def _watch_sched_handoff(self) -> None:
        while _sig_int(self.rst_n, 0) == 0:
            await RisingEdge(self.rst_n)
        await RisingEdge(self.clk)
        prev = _sig_int(self.dut.sw_auto_sched_en, 1)
        while True:
            await Edge(self.dut.sw_auto_sched_en)
            if _sig_int(self.rst_n, 0) == 0:
                await RisingEdge(self.rst_n)
                await RisingEdge(self.clk)
                prev = _sig_int(self.dut.sw_auto_sched_en, 1)
                continue
            curr = _sig_int(self.dut.sw_auto_sched_en, 1)
            if curr != prev:
                ev = SocStateObs(f"sched_ev_{self.observed_state_transitions}")
                self.observed_state_transitions += 1
                ev.kind = "sched_handoff"
                ev.prev_state = "auto" if prev else "sw"
                ev.curr_state = "auto" if curr else "sw"
                ev.timestamp_ns = int(get_sim_time(unit="ns"))
                self.state_ap.write(ev)
                prev = curr

    async def _watch_severity(self) -> None:
        while _sig_int(self.rst_n, 0) == 0:
            await RisingEdge(self.rst_n)
        await RisingEdge(self.clk)
        prev = _sig_int(self.dut.final_class, 0)
        while True:
            await Edge(self.dut.final_class)
            if _sig_int(self.rst_n, 0) == 0:
                await RisingEdge(self.rst_n)
                await RisingEdge(self.clk)
                prev = _sig_int(self.dut.final_class, 0)
                continue
            curr = _sig_int(self.dut.final_class, 0)
            if curr != prev:
                ev = SocStateObs(f"sev_ev_{self.observed_state_transitions}")
                self.observed_state_transitions += 1
                ev.kind = "severity"
                ev.prev_state = str(prev)
                ev.curr_state = str(curr)
                ev.timestamp_ns = int(get_sim_time(unit="ns"))
                self.state_ap.write(ev)
                prev = curr

    async def run_phase(self) -> None:
        cocotb.start_soon(self._watch_sched_handoff())
        cocotb.start_soon(self._watch_severity())

        eeg_res = self.dut.eeg_reserve
        ecg_res = self.dut.ecg_reserve
        emg_res = self.dut.emg_reserve
        res_valid = self.dut.result_valid

        while True:
            if _sig_int(self.rst_n, 0) == 0:
                await RisingEdge(self.rst_n)
                await RisingEdge(self.clk)
                continue

            # 1. Wait passively for any channel reservation pulse
            if not (_sig_int(eeg_res, 0) or _sig_int(ecg_res, 0) or _sig_int(emg_res, 0)):
                await First(RisingEdge(eeg_res), RisingEdge(ecg_res), RisingEdge(emg_res))
            if _sig_int(self.rst_n, 0) == 0:
                continue

            active_ch = 0 if _sig_int(eeg_res, 0) else (1 if _sig_int(ecg_res, 0) else 2)
            active_mask = (
                (_sig_int(self.dut.eeg_frame_ready, 0) << 0)
                | (_sig_int(self.dut.ecg_frame_ready, 0) << 1)
                | (_sig_int(self.dut.emg_frame_ready, 0) << 2)
            )
            active_sw_mode = (_sig_int(self.dut.sw_auto_sched_en, 1) == 0)

            name = CHANNEL_NAMES[active_ch]
            sample_sig = getattr(self.dut, f"{name}_sample")
            valid_sig = getattr(self.dut, f"{name}_valid")
            ready_sig = getattr(self.dut, f"{name}_ready")

            # 2. Wait for ST_COLLECT (`*_ready` rising edge), then capture all 2,048 accepted samples
            if _sig_int(ready_sig, 0) == 0:
                await RisingEdge(ready_sig)

            active_samples: list[int] = []
            while len(active_samples) < 2048:
                await RisingEdge(self.clk)
                if _sig_int(self.rst_n, 0) == 0:
                    break
                if _sig_int(valid_sig, 0) and _sig_int(ready_sig, 0):
                    active_samples.append(_to_int16(_sig_int(sample_sig, 0)))

            if len(active_samples) != 2048:
                continue

            # 3. Event-driven wait for `result_valid` (0 VPI polling during ~127k CNN cycles!)
            if _sig_int(res_valid, 0) == 0:
                await RisingEdge(res_valid)
            await RisingEdge(self.clk)
            if _sig_int(self.rst_n, 0) == 0:
                continue

            res_ch = _sig_int(self.dut.result_channel, active_ch)
            obs = SocInferenceObs(f"soc_infer_{self.observed_inferences}")
            self.observed_inferences += 1
            obs.channel = res_ch
            obs.modality = CHANNEL_NAMES.get(res_ch, "eeg")
            obs.samples = active_samples
            obs.frame_ready_mask = active_mask
            pop = bin(active_mask).count("1")
            obs.queue_occupancy_bucket = (
                "triple_contention" if pop >= 3 else ("dual_contention" if pop == 2 else "single_ready")
            )
            obs.sw_mode = active_sw_mode
            obs.class_out = _sig_int(getattr(self.dut, f"{obs.modality}_class_out"), 0)
            obs.max_score = _to_int8(_sig_int(self.dut.cnn_max_score_out, 0))
            obs.logits = unpack_logits48(_sig_int(self.dut.cnn_logits_out, 0))
            obs.cycle_count = _sig_int(self.dut.cnn_cycle_count_out, 0)
            obs.model_crc32 = _sig_int(self.dut.result_model_id, 0) & 0xFFFFFFFF
            if hasattr(self.dut, "last_raw_mav_r") and hasattr(self.dut, "last_spec_ac_q4_r"):
                obs.raw_mav_counts = _sig_int(self.dut.last_raw_mav_r, 0)
                obs.spec_ac_mean_q4 = _sig_int(self.dut.last_spec_ac_q4_r, 0)
                obs.adc_rail_count = _sig_int(self.dut.last_rail_cnt_r, 0)
                obs.top1_top2_margin = _sig_int(self.dut.last_margin_r, 0)
                obs.has_ood_stats = True
            if hasattr(self.dut, "last_fc1_r") and hasattr(self.dut, "last_tile_mode_r"):
                fc1_raw = _sig_int(self.dut.last_fc1_r, 0)
                obs.fc1 = [(fc1_raw >> (8 * i)) & 0xFF for i in range(48)]
                obs.tile_mode = _sig_int(self.dut.last_tile_mode_r, 0) & 0xFF
                obs.mode_in_ch = obs.tile_mode & 0x3
                obs.ch_pool_2d = bool((obs.tile_mode >> 2) & 0x1)
                obs.has_coproc_stats = True
            obs.final_class = _sig_int(self.dut.final_class, 0)
            obs.confidence = _sig_int(self.dut.confidence, 0)
            obs.timestamp_ns = int(get_sim_time(unit="ns"))
            self.frame_ap.write(obs)
