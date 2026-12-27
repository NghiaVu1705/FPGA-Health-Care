"""True Passive-Monitor Transaction-Sampled Functional, Cross, and Transition Coverage.

Implemented as genuine `pyuvm.uvm_subscriber` components attached ONLY to passive monitor
`uvm_analysis_port`s (`ApbMonitor.ap`, `DdrMonitor.ap`, `SocMonitor.frame_ap/state_ap`,
`SpiMonitor.ap`, `UartMonitor.ap`, `I2cMonitor.ap`). Test sequences NEVER call `cover()`.

Tracks:
  - Single Coverpoints: modality, ddr_latency_bucket, ddr_stall_bucket,
    queue_occupancy_bucket, apb_op, csr_block, serial_proto, fault_type
  - Cross-Coverage:
      * modality × ddr_latency_bucket (3 × 3 = 9 bins)
      * modality × queue_occupancy_bucket (3 × 3 = 9 bins)
      * apb_op × csr_block (2 × 6 = 12 bins)
      * serial_proto × fault_type (12 valid protocol×fault cross bins)
  - Transition Coverage:
      * severity_state_transition: 0->1, 1->2, 2->0 (+ full observed matrix)
      * apb_sched_handoff: auto->sw, sw->auto
      * ddr_burst_state: IDLE->CMD_WAIT, CMD_WAIT->RD_WAIT, IDLE->RD_WAIT,
                         RD_WAIT->COMPLETE, COMPLETE->IDLE

Emits machine-readable JSON and human-readable Markdown summaries in `report_phase()`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from pyuvm import ConfigDB, uvm_component, uvm_subscriber

from env.apb_agent import ApbSeqItem
from env.apb_ral import classify_csr_block
from env.ddr_agent import DdrTxnItem
from env.soc_monitor import SocInferenceObs, SocStateObs

# ── Declared Coverage Space (Single, Cross, Transition) ───────────────────────
MODALITIES = ("eeg", "ecg", "emg")
MODE_IN_CH_BINS = ("1ch", "4ch")
CH_POOL_2D_BINS = ("freq_pool", "ch_pool_2d")
DDR_LAT_BUCKETS = ("fast_1_2", "med_3_6", "slow_7_12")
DDR_STALL_BUCKETS = ("no_stall", "short_stall_1_3", "heavy_stall_4plus")
QUEUE_OCC_BUCKETS = ("single_ready", "dual_contention", "triple_contention")
APB_OPS = ("read", "write")
CSR_BLOCKS = ("sys", "acq", "accel", "raw_win", "weight_win", "osd", "reserved")

SERIAL_PROTO_FAULTS = (
    ("spi", "valid"),
    ("spi", "short_cs"),
    ("spi", "long_cs"),
    ("spi", "bad_header"),
    ("uart", "valid"),
    ("uart", "bad_xor"),
    ("uart", "bad_header"),
    ("uart", "framing_err"),
    ("i2c", "valid"),
    ("i2c", "bad_i2c_addr"),
    ("i2c", "bad_reg_addr"),
    ("i2c", "invalid_spo2"),
)

SEVERITY_TRANSITIONS = ("0->1", "1->2", "2->0")
SCHED_HANDOFF_TRANSITIONS = ("auto->sw", "sw->auto")
DDR_BURST_TRANSITIONS = (
    "IDLE->CMD_WAIT",
    "CMD_WAIT->RD_WAIT",
    "IDLE->RD_WAIT",
    "RD_WAIT->COMPLETE",
    "COMPLETE->IDLE",
)


def latency_bucket(cycles: int) -> str:
    if cycles <= 2:
        return "fast_1_2"
    if cycles <= 6:
        return "med_3_6"
    return "slow_7_12"


def stall_bucket(cycles: int) -> str:
    if cycles == 0:
        return "no_stall"
    if cycles <= 3:
        return "short_stall_1_3"
    return "heavy_stall_4plus"


class _DelegateSubscriber(uvm_subscriber):
    """Typed `uvm_subscriber` forwarding observed monitor transactions to collector callback."""

    def __init__(self, name: str, parent, callback) -> None:
        super().__init__(name, parent)
        self._callback = callback

    def write(self, tt) -> None:
        self._callback(tt)


class BiomedCoverageCollector(uvm_component):
    """Unified passive-monitor UVM coverage collector with JSON + Markdown reporting."""

    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)
        self.apb_sub: _DelegateSubscriber | None = None
        self.ddr_sub: _DelegateSubscriber | None = None
        self.soc_frame_sub: _DelegateSubscriber | None = None
        self.soc_state_sub: _DelegateSubscriber | None = None
        self.serial_sub: _DelegateSubscriber | None = None

        self.suite_name: str = "uvm_suite"
        self.active_groups: set[str] = set()
        self.output_dir: Path | None = None

        # Single coverpoints
        self.single: dict[str, dict[str, int]] = {
            "modality": {k: 0 for k in MODALITIES},
            "mode_in_ch": {k: 0 for k in MODE_IN_CH_BINS},
            "ch_pool_2d": {k: 0 for k in CH_POOL_2D_BINS},
            "ddr_latency_bucket": {k: 0 for k in DDR_LAT_BUCKETS},
            "ddr_stall_bucket": {k: 0 for k in DDR_STALL_BUCKETS},
            "queue_occupancy_bucket": {k: 0 for k in QUEUE_OCC_BUCKETS},
            "apb_op": {k: 0 for k in APB_OPS},
            "csr_block": {k: 0 for k in CSR_BLOCKS},
            "serial_proto": {k: 0 for k in ("spi", "uart", "i2c")},
        }

        # Cross coverpoints
        self.cross: dict[str, dict[str, int]] = {
            "modality_x_ddr_latency": {
                f"{m}*{b}": 0 for m in MODALITIES for b in DDR_LAT_BUCKETS
            },
            "modality_x_queue_occupancy": {
                f"{m}*{q}": 0 for m in MODALITIES for q in QUEUE_OCC_BUCKETS
            },
            "apb_op_x_csr_block": {
                f"{op}*{blk}": 0 for op in APB_OPS for blk in CSR_BLOCKS
            },
            "serial_proto_x_fault_type": {
                f"{p}*{f}": 0 for p, f in SERIAL_PROTO_FAULTS
            },
        }

        # Transition coverpoints (required goals + extra observed transitions)
        self.transitions: dict[str, dict[str, int]] = {
            "severity_state_transition": {k: 0 for k in SEVERITY_TRANSITIONS},
            "apb_sched_handoff": {k: 0 for k in SCHED_HANDOFF_TRANSITIONS},
            "ddr_burst_state": {k: 0 for k in DDR_BURST_TRANSITIONS},
        }
        self.extra_severity_transitions: dict[str, int] = {}

        self.total_sampled_txns: int = 0

    def _get_cfg(self, key: str, default):
        try:
            return ConfigDB().get(self, "", key)
        except Exception:
            return default

    def build_phase(self) -> None:
        super().build_phase()
        self.apb_sub = _DelegateSubscriber("apb_sub", self, self._sample_apb)
        self.ddr_sub = _DelegateSubscriber("ddr_sub", self, self._sample_ddr)
        self.soc_frame_sub = _DelegateSubscriber("soc_frame_sub", self, self._sample_soc_frame)
        self.soc_state_sub = _DelegateSubscriber("soc_state_sub", self, self._sample_soc_state)
        self.serial_sub = _DelegateSubscriber("serial_sub", self, self._sample_serial)

        self.suite_name = str(self._get_cfg("cov_suite_name", "uvm_suite"))
        self.active_groups = set(self._get_cfg("cov_active_groups", ()))
        out_cfg = self._get_cfg("cov_output_dir", None)
        if out_cfg is not None:
            self.output_dir = Path(out_cfg)
        elif os.environ.get("UVM_COV_OUT"):
            self.output_dir = Path(os.environ["UVM_COV_OUT"])
        elif os.environ.get("FUNCTIONAL_COVERAGE_FILE"):
            self.output_dir = Path(os.environ["FUNCTIONAL_COVERAGE_FILE"]).parent
        elif os.environ.get("RUN_ROOT"):
            self.output_dir = Path(os.environ["RUN_ROOT"]) / "coverage" / "uvm"

    # ── Passive sampling callbacks (invoked ONLY by monitor analysis ports) ───
    def _sample_apb(self, txn: ApbSeqItem) -> None:
        self.total_sampled_txns += 1
        op = "write" if txn.write else "read"
        blk = classify_csr_block(txn.addr)
        self.single["apb_op"][op] += 1
        self.single["csr_block"][blk] += 1
        self.cross["apb_op_x_csr_block"][f"{op}*{blk}"] += 1

    def _sample_ddr(self, txn: DdrTxnItem) -> None:
        self.total_sampled_txns += 1
        lb = latency_bucket(txn.rd_latency_cycles)
        sb = stall_bucket(txn.cmd_stall_cycles)
        self.single["ddr_latency_bucket"][lb] += 1
        self.single["ddr_stall_bucket"][sb] += 1
        if txn.modality in MODALITIES:
            self.single["modality"][txn.modality] += 1
            self.cross["modality_x_ddr_latency"][f"{txn.modality}*{lb}"] += 1
        for prev_st, curr_st in txn.state_transitions:
            key = f"{prev_st}->{curr_st}"
            if key in self.transitions["ddr_burst_state"]:
                self.transitions["ddr_burst_state"][key] += 1

    def _sample_soc_frame(self, obs: SocInferenceObs) -> None:
        self.total_sampled_txns += 1
        if obs.modality in MODALITIES:
            self.single["modality"][obs.modality] += 1
            q = obs.queue_occupancy_bucket
            if q in self.single["queue_occupancy_bucket"]:
                self.single["queue_occupancy_bucket"][q] += 1
                self.cross["modality_x_queue_occupancy"][f"{obs.modality}*{q}"] += 1
        if obs.has_coproc_stats:
            m_bin = "4ch" if obs.mode_in_ch == 2 else "1ch"
            p_bin = "ch_pool_2d" if obs.ch_pool_2d else "freq_pool"
            self.single["mode_in_ch"][m_bin] += 1
            self.single["ch_pool_2d"][p_bin] += 1

    def _sample_soc_state(self, ev: SocStateObs) -> None:
        self.total_sampled_txns += 1
        key = f"{ev.prev_state}->{ev.curr_state}"
        if ev.kind == "severity":
            if key in self.transitions["severity_state_transition"]:
                self.transitions["severity_state_transition"][key] += 1
            else:
                self.extra_severity_transitions[key] = self.extra_severity_transitions.get(key, 0) + 1
        elif ev.kind == "sched_handoff":
            if key in self.transitions["apb_sched_handoff"]:
                self.transitions["apb_sched_handoff"][key] += 1

    def _sample_serial(self, obs) -> None:
        self.total_sampled_txns += 1
        proto = getattr(obs, "proto", "")
        fault = getattr(obs, "fault_type", "")
        if proto in self.single["serial_proto"]:
            self.single["serial_proto"][proto] += 1
        ck = f"{proto}*{fault}"
        if ck in self.cross["serial_proto_x_fault_type"]:
            self.cross["serial_proto_x_fault_type"][ck] += 1

    # ── Summary & Export ──────────────────────────────────────────────────────
    @staticmethod
    def _group_stats(bins: dict[str, int]) -> dict[str, Any]:
        total = len(bins)
        hit = sum(1 for v in bins.values() if v > 0)
        pct = round((100.0 * hit / total), 2) if total else 100.0
        return {
            "hit": hit,
            "total": total,
            "percent": pct,
            "missing": [k for k, v in bins.items() if v == 0],
            "bins": dict(bins),
        }

    def build_report(self) -> dict[str, Any]:
        single_rep = {k: self._group_stats(v) for k, v in self.single.items()}
        cross_rep = {k: self._group_stats(v) for k, v in self.cross.items()}
        trans_rep = {k: self._group_stats(v) for k, v in self.transitions.items()}

        # Compute scoped totals across active_groups (if specified) and global totals
        def _tally(section_map: dict[str, dict[str, Any]], names: set[str] | None) -> tuple[int, int]:
            h = t = 0
            for k, v in section_map.items():
                if names is None or k in names:
                    h += v["hit"]
                    t += v["total"]
            return h, t

        scope = self.active_groups or None
        sh, st = _tally(single_rep, scope)
        ch, ct = _tally(cross_rep, scope)
        th, tt = _tally(trans_rep, scope)

        return {
            "suite": self.suite_name,
            "sampling_method": "passive_monitor_uvm_subscriber_only",
            "seed": os.environ.get("COCOTB_RANDOM_SEED", "1"),
            "total_sampled_transactions": self.total_sampled_txns,
            "active_groups": sorted(self.active_groups),
            "summary": {
                "single": {"hit": sh, "total": st, "percent": round(100.0 * sh / st, 2) if st else 100.0},
                "cross": {"hit": ch, "total": ct, "percent": round(100.0 * ch / ct, 2) if ct else 100.0},
                "transition": {"hit": th, "total": tt, "percent": round(100.0 * th / tt, 2) if tt else 100.0},
                "overall": {
                    "hit": sh + ch + th,
                    "total": st + ct + tt,
                    "percent": round(100.0 * (sh + ch + th) / (st + ct + tt), 2) if (st + ct + tt) else 100.0,
                },
            },
            "single": single_rep,
            "cross": cross_rep,
            "transition": trans_rep,
            "extra_severity_transitions": dict(self.extra_severity_transitions),
        }

    def format_markdown(self, report: dict[str, Any]) -> str:
        s = report["summary"]
        lines = [
            f"# Passive-Monitor UVM Functional Coverage — `{report['suite']}`",
            "",
            f"- Sampling method: `{report['sampling_method']}` (zero imperative `cover()` calls)",
            f"- Seed: `{report['seed']}`",
            f"- Sampled monitor transactions: **{report['total_sampled_transactions']}**",
            f"- Scoped Single bins: **{s['single']['hit']}/{s['single']['total']} ({s['single']['percent']:.2f}%)**",
            f"- Scoped Cross bins: **{s['cross']['hit']}/{s['cross']['total']} ({s['cross']['percent']:.2f}%)**",
            f"- Scoped Transition bins: **{s['transition']['hit']}/{s['transition']['total']} ({s['transition']['percent']:.2f}%)**",
            f"- Scoped Overall: **{s['overall']['hit']}/{s['overall']['total']} ({s['overall']['percent']:.2f}%)**",
            "",
        ]
        for section_title, section_key in (
            ("Cross-Coverage", "cross"),
            ("Transition Coverage", "transition"),
            ("Single Coverpoints", "single"),
        ):
            lines += [f"## {section_title}", "", "| Covergroup | Hit / Total | % | Missing |", "| --- | ---: | ---: | --- |"]
            for grp, info in report[section_key].items():
                if self.active_groups and grp not in self.active_groups:
                    continue
                miss = ", ".join(info["missing"]) if info["missing"] else "—"
                lines.append(f"| `{grp}` | {info['hit']}/{info['total']} | {info['percent']:.1f}% | {miss} |")
            lines.append("")
        return "\n".join(lines)

    def report_phase(self) -> None:
        super().report_phase()
        report = self.build_report()
        if self.output_dir is not None:
            self.output_dir.mkdir(parents=True, exist_ok=True)
            seed = report["seed"]
            json_path = self.output_dir / f"{self.suite_name}_seed{seed}_uvm_cov.json"
            md_path = self.output_dir / f"{self.suite_name}_seed{seed}_uvm_cov.md"
            json_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            md_path.write_text(self.format_markdown(report), encoding="utf-8")
            self.logger.info("Wrote passive-monitor UVM coverage: %s", json_path)


def merge_uvm_coverage_files(json_paths: list[Path], out_dir: Path) -> dict[str, Any]:
    """Merge multiple passive-monitor `*_uvm_cov.json` files into a unified report."""
    merged_single = {k: {b: 0 for b in bins} for k, bins in {
        "modality": MODALITIES,
        "mode_in_ch": MODE_IN_CH_BINS,
        "ch_pool_2d": CH_POOL_2D_BINS,
        "ddr_latency_bucket": DDR_LAT_BUCKETS,
        "ddr_stall_bucket": DDR_STALL_BUCKETS,
        "queue_occupancy_bucket": QUEUE_OCC_BUCKETS,
        "apb_op": APB_OPS,
        "csr_block": CSR_BLOCKS,
        "serial_proto": ("spi", "uart", "i2c"),
    }.items()}
    merged_cross = {
        "modality_x_ddr_latency": {f"{m}*{b}": 0 for m in MODALITIES for b in DDR_LAT_BUCKETS},
        "modality_x_queue_occupancy": {f"{m}*{q}": 0 for m in MODALITIES for q in QUEUE_OCC_BUCKETS},
        "apb_op_x_csr_block": {f"{op}*{blk}": 0 for op in APB_OPS for blk in CSR_BLOCKS},
        "serial_proto_x_fault_type": {f"{p}*{f}": 0 for p, f in SERIAL_PROTO_FAULTS},
    }
    merged_trans = {
        "severity_state_transition": {k: 0 for k in SEVERITY_TRANSITIONS},
        "apb_sched_handoff": {k: 0 for k in SCHED_HANDOFF_TRANSITIONS},
        "ddr_burst_state": {k: 0 for k in DDR_BURST_TRANSITIONS},
    }
    total_txns = 0
    sources = []

    for path in sorted(json_paths):
        data = json.loads(path.read_text(encoding="utf-8"))
        sources.append({"path": str(path.resolve()), "suite": data.get("suite"), "seed": data.get("seed")})
        total_txns += int(data.get("total_sampled_transactions", 0))
        for sec_name, target in (("single", merged_single), ("cross", merged_cross), ("transition", merged_trans)):
            for grp, info in data.get(sec_name, {}).items():
                if grp in target:
                    for b, cnt in info.get("bins", {}).items():
                        if b in target[grp]:
                            target[grp][b] += int(cnt)

    def _stats(d: dict[str, dict[str, int]]):
        rep = {}
        th = tt = 0
        for grp, bins in d.items():
            h = sum(1 for v in bins.values() if v > 0)
            t = len(bins)
            th += h
            tt += t
            rep[grp] = {
                "hit": h,
                "total": t,
                "percent": round(100.0 * h / t, 2) if t else 100.0,
                "missing": [k for k, v in bins.items() if v == 0],
                "bins": bins,
            }
        return rep, th, tt

    s_rep, sh, st = _stats(merged_single)
    c_rep, ch, ct = _stats(merged_cross)
    t_rep, th, tt = _stats(merged_trans)

    report = {
        "sampling_method": "passive_monitor_uvm_subscriber_only",
        "sources": sources,
        "total_sampled_transactions": total_txns,
        "summary": {
            "single": {"hit": sh, "total": st, "percent": round(100.0 * sh / st, 2) if st else 100.0},
            "cross": {"hit": ch, "total": ct, "percent": round(100.0 * ch / ct, 2) if ct else 100.0},
            "transition": {"hit": th, "total": tt, "percent": round(100.0 * th / tt, 2) if tt else 100.0},
            "overall": {
                "hit": sh + ch + th,
                "total": st + ct + tt,
                "percent": round(100.0 * (sh + ch + th) / (st + ct + tt), 2) if (st + ct + tt) else 100.0,
            },
        },
        "single": s_rep,
        "cross": c_rep,
        "transition": t_rep,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "uvm_coverage_merged.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    md = [
        "# Merged Passive-Monitor UVM Functional Coverage",
        "",
        f"- Sources merged: **{len(sources)}**",
        f"- Total sampled monitor transactions: **{total_txns}**",
        f"- Single bins: **{sh}/{st} ({report['summary']['single']['percent']:.2f}%)**",
        f"- Cross bins: **{ch}/{ct} ({report['summary']['cross']['percent']:.2f}%)**",
        f"- Transition bins: **{th}/{tt} ({report['summary']['transition']['percent']:.2f}%)**",
        f"- Overall: **{sh + ch + th}/{st + ct + tt} ({report['summary']['overall']['percent']:.2f}%)**",
        "",
        "## Cross-Coverage Breakdown",
        "",
        "| Cross Covergroup | Hit / Total | % | Missing |",
        "| --- | ---: | ---: | --- |",
    ]
    for grp, info in c_rep.items():
        miss = ", ".join(info["missing"]) if info["missing"] else "—"
        md.append(f"| `{grp}` | {info['hit']}/{info['total']} | {info['percent']:.1f}% | {miss} |")
    md += [
        "",
        "## Transition Coverage Breakdown",
        "",
        "| Transition Covergroup | Hit / Total | % | Missing |",
        "| --- | ---: | ---: | --- |",
    ]
    for grp, info in t_rep.items():
        miss = ", ".join(info["missing"]) if info["missing"] else "—"
        md.append(f"| `{grp}` | {info['hit']}/{info['total']} | {info['percent']:.1f}% | {miss} |")
    (out_dir / "uvm_coverage_merged.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    return report
