"""Reusable pyuvm DDR3 Native Responder & Passive Monitor.

Models realistic non-ideal Gowin DDR3 native memory interface behavior:
  - Constrained-random `ddr_cmd_ready` backpressure (bursty multi-cycle stalls + 0-stall cycles)
  - Constrained-random per-beat `ddr_rd_data_valid` read latency (`min_lat..max_lat`)
  - Purely passive `DdrMonitor` verifying command-hold stability during `!ddr_cmd_ready`,
    measuring true observed stall/latency cycles, tracking burst FSM states, and emitting
    `DdrTxnItem` transactions on its TLM `uvm_analysis_port`.
"""

from __future__ import annotations

import random

from cocotb.triggers import FallingEdge, First, RisingEdge
from cocotb.utils import get_sim_time
from pyuvm import (
    ConfigDB,
    uvm_active_passive_enum,
    uvm_agent,
    uvm_analysis_port,
    uvm_component,
    uvm_monitor,
    uvm_sequence_item,
)


def _sig_int(sig, default: int = 0) -> int:
    val = sig.value
    if not val.is_resolvable:
        return default
    return int(val)


def pack_256(payload: bytes | list[int]) -> int:
    val = 0
    for idx, b in enumerate(payload[:32]):
        val |= (int(b) & 0xFF) << (idx * 8)
    return val


def unpack_256(word: int) -> bytes:
    return bytes((word >> (8 * i)) & 0xFF for i in range(32))


def addr_to_modality(addr: int) -> str:
    """Map canonical DDR3 26,624 B weight tile address region (BMEDWGT1 v5) to modality name."""
    if 0 <= addr < 0x10000:
        return "eeg"
    if 0x10000 <= addr < 0x20000:
        return "ecg"
    if 0x20000 <= addr < 0x30000:
        return "emg"
    return "other"


class DdrTxnItem(uvm_sequence_item):
    """Observed DDR3 native read/write 32-byte beat transaction."""

    def __init__(self, name: str = "ddr_txn") -> None:
        super().__init__(name)
        self.cmd: int = 1
        self.addr: int = 0
        self.modality: str = "other"
        self.beat_idx: int = 0
        self.cmd_stall_cycles: int = 0
        self.rd_latency_cycles: int = 0
        self.data_bytes: bytes = b""
        self.state_transitions: list[tuple[str, str]] = []
        self.timestamp_ns: int = 0

    def convert2string(self) -> str:
        return (
            f"DDR cmd={self.cmd} addr=0x{self.addr:08X} mod={self.modality} "
            f"beat={self.beat_idx} stall={self.cmd_stall_cycles} lat={self.rd_latency_cycles}"
        )


class DdrNativeResponder(uvm_component):
    """Active DDR3 native responder with constrained-random stalls & variable read latency."""

    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)
        self.dut = None
        self.clk = None
        self.rst_n = None
        self.memories: dict[int, bytes] = {}
        self.min_lat: int = 1
        self.max_lat: int = 12
        self.cmd_ready_prob: float = 0.65
        self.burst_stall_prob: float = 0.18
        self.seed: int = 1
        self.rng: random.Random = random.Random(1)
        self.served_beats: int = 0

    def _get_cfg(self, key: str, default):
        try:
            return ConfigDB().get(self, "", key)
        except Exception:
            return default

    def build_phase(self) -> None:
        super().build_phase()
        self.dut = ConfigDB().get(self, "", "dut")
        self.clk = getattr(self.dut, self._get_cfg("ddr_clk_name", "sys_clk"))
        self.rst_n = getattr(self.dut, self._get_cfg("ddr_rst_name", "rst_n"))
        self.memories = dict(self._get_cfg("ddr_memories", {}))
        self.min_lat = max(1, int(self._get_cfg("ddr_min_lat", 1)))
        self.max_lat = max(self.min_lat, int(self._get_cfg("ddr_max_lat", 12)))
        self.cmd_ready_prob = float(self._get_cfg("ddr_cmd_ready_prob", 0.65))
        self.burst_stall_prob = float(self._get_cfg("ddr_burst_stall_prob", 0.18))
        self.seed = int(self._get_cfg("ddr_seed", 1))
        self.rng = random.Random(self.seed ^ 0xD331_CAFE)

    def _read_32b(self, addr: int) -> bytes:
        for base, buf in self.memories.items():
            if base <= addr < base + len(buf):
                off = addr - base
                chunk = buf[off : off + 32]
                if len(chunk) < 32:
                    chunk += bytes(32 - len(chunk))
                return chunk
        return bytes(32)

    def _sample_latency(self) -> int:
        """Stratified constrained-random latency across [min_lat..max_lat] so fast/med/slow buckets are all exercised."""
        lo, hi = self.min_lat, self.max_lat
        if hi <= lo:
            return lo
        # Choose a bucket uniformly among available fast (1..2), med (3..6), slow (7..12) bands
        buckets = []
        for a, b in ((1, 2), (3, 6), (7, 12)):
            ba, bb = max(lo, a), min(hi, b)
            if ba <= bb:
                buckets.append((ba, bb))
        if buckets:
            ba, bb = self.rng.choice(buckets)
            return self.rng.randint(ba, bb)
        return self.rng.randint(lo, hi)

    async def run_phase(self) -> None:
        # Pending read responses: list of (deliver_cycle, payload_int)
        pending: list[tuple[int, int]] = []
        cycle = 0
        stall_remaining = 0

        cmd_en_sig = self.dut.ddr_cmd_en
        cmd_rdy_sig = self.dut.ddr_cmd_ready
        addr_sig = self.dut.ddr_addr
        rd_data_sig = self.dut.ddr_rd_data
        rd_valid_sig = self.dut.ddr_rd_data_valid
        rd_end_sig = self.dut.ddr_rd_data_end

        cmd_rdy_sig.value = 1
        rd_data_sig.value = 0
        rd_valid_sig.value = 0
        rd_end_sig.value = 0
        idle_cycles = 0

        while True:
            # Sleep on RisingEdge(ddr_cmd_en) when DDR3 bus has been completely idle (>40 cycles)
            if not pending and _sig_int(cmd_en_sig, 0) == 0 and idle_cycles > 40:
                rd_valid_sig.value = 0
                rd_end_sig.value = 0
                # Randomize initial cmd_ready so beat 0 also experiences both 0-stall and stalled entry!
                r0 = self.rng.random()
                if r0 < self.burst_stall_prob:
                    stall_remaining = self.rng.randint(3, 6)
                    cmd_rdy_sig.value = 0
                elif r0 < (1.0 - self.cmd_ready_prob):
                    stall_remaining = self.rng.randint(0, 2)
                    cmd_rdy_sig.value = 0
                else:
                    stall_remaining = 0
                    cmd_rdy_sig.value = 1
                await RisingEdge(cmd_en_sig)
                idle_cycles = 0

            await RisingEdge(self.clk)
            cycle += 1

            if _sig_int(self.rst_n, 0) == 0:
                pending.clear()
                stall_remaining = 0
                idle_cycles = 0
                await FallingEdge(self.clk)
                cmd_rdy_sig.value = 1
                rd_data_sig.value = 0
                rd_valid_sig.value = 0
                rd_end_sig.value = 0
                continue

            # Sample command handshake that occurred on this RisingEdge
            cmd_en = _sig_int(cmd_en_sig, 0)
            cmd_rdy = _sig_int(cmd_rdy_sig, 0)
            if cmd_en and cmd_rdy:
                addr = _sig_int(addr_sig, 0)
                lat = self._sample_latency()
                deliver_edge = cycle + lat
                payload = pack_256(self._read_32b(addr))
                pending.append((deliver_edge, payload))
                idle_cycles = 0
            elif cmd_en or pending:
                idle_cycles = 0
            else:
                idle_cycles += 1

            # Drive next-cycle outputs cleanly on FallingEdge
            await FallingEdge(self.clk)
            next_edge = cycle + 1

            # Deliver at most one read response whose scheduled edge has arrived
            due_idx = None
            for idx, (edge_no, _) in enumerate(pending):
                if edge_no <= next_edge:
                    due_idx = idx
                    break

            if due_idx is not None:
                _, payload = pending.pop(due_idx)
                rd_data_sig.value = payload
                rd_valid_sig.value = 1
                rd_end_sig.value = 1
                self.served_beats += 1
            else:
                rd_data_sig.value = 0
                rd_valid_sig.value = 0
                rd_end_sig.value = 0

            # Constrained-random cmd_ready backpressure (includes 0-stall, short 1..3, heavy 4..7 stalls)
            if stall_remaining > 0:
                cmd_rdy_sig.value = 0
                stall_remaining -= 1
            else:
                r = self.rng.random()
                if r < self.burst_stall_prob:
                    stall_remaining = self.rng.randint(3, 6)
                    cmd_rdy_sig.value = 0
                elif r < (1.0 - self.cmd_ready_prob):
                    stall_remaining = self.rng.randint(0, 2)
                    cmd_rdy_sig.value = 0
                else:
                    cmd_rdy_sig.value = 1


class DdrMonitor(uvm_monitor):
    """Purely passive DDR3 native protocol & latency monitor."""

    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)
        self.ap: uvm_analysis_port | None = None
        self.dut = None
        self.clk = None
        self.rst_n = None
        self.protocol_errors: list[str] = []
        self.observed_beats: int = 0

    def _get_cfg(self, key: str, default):
        try:
            return ConfigDB().get(self, "", key)
        except Exception:
            return default

    def build_phase(self) -> None:
        super().build_phase()
        self.ap = uvm_analysis_port("ap", self)
        self.dut = ConfigDB().get(self, "", "dut")
        self.clk = getattr(self.dut, self._get_cfg("ddr_clk_name", "sys_clk"))
        self.rst_n = getattr(self.dut, self._get_cfg("ddr_rst_name", "rst_n"))

    async def run_phase(self) -> None:
        state = "IDLE"
        stalled_cmd = False
        held_cmd = 0
        held_addr = 0
        stall_cycles = 0
        in_flight = False
        active_cmd = 0
        active_addr = 0
        active_stalls = 0
        rd_lat = 0
        transitions: list[tuple[str, str]] = []

        def _transition(nxt: str) -> None:
            nonlocal state
            if nxt != state:
                transitions.append((state, nxt))
                state = nxt

        cmd_en_sig = self.dut.ddr_cmd_en
        cmd_rdy_sig = self.dut.ddr_cmd_ready
        cmd_sig = self.dut.ddr_cmd
        addr_sig = self.dut.ddr_addr
        rd_valid_sig = self.dut.ddr_rd_data_valid
        rd_end_sig = self.dut.ddr_rd_data_end
        rd_data_sig = self.dut.ddr_rd_data

        while True:
            # Event-driven idle sleep: wake immediately on any cmd_en or unsolicited rd_data_valid!
            if (
                not stalled_cmd
                and not in_flight
                and _sig_int(cmd_en_sig, 0) == 0
                and _sig_int(rd_valid_sig, 0) == 0
            ):
                await First(RisingEdge(cmd_en_sig), RisingEdge(rd_valid_sig))
            await RisingEdge(self.clk)
            if _sig_int(self.rst_n, 0) == 0:
                state = "IDLE"
                stalled_cmd = False
                stall_cycles = 0
                in_flight = False
                rd_lat = 0
                transitions = []
                continue

            cmd_en = _sig_int(cmd_en_sig, 0)
            cmd_rdy = _sig_int(cmd_rdy_sig, 0)
            cmd = _sig_int(cmd_sig, 0)
            addr = _sig_int(addr_sig, 0)
            rd_valid = _sig_int(rd_valid_sig, 0)
            rd_end = _sig_int(rd_end_sig, 0)
            rd_data = _sig_int(rd_data_sig, 0)

            # Protocol stability check: cmd_en / cmd / addr must hold steady while !cmd_ready
            if stalled_cmd:
                if not cmd_en or cmd != held_cmd or addr != held_addr:
                    self.protocol_errors.append(
                        f"DDR3 cmd mutated while !cmd_ready: expected en=1 cmd={held_cmd} addr=0x{held_addr:08X}, "
                        f"got en={cmd_en} cmd={cmd} addr=0x{addr:08X}"
                    )

            if cmd_en and not cmd_rdy:
                if not stalled_cmd:
                    _transition("CMD_WAIT")
                    stalled_cmd = True
                    held_cmd = cmd
                    held_addr = addr
                    stall_cycles = 1
                else:
                    stall_cycles += 1
            elif cmd_en and cmd_rdy:
                active_cmd = cmd
                active_addr = addr
                active_stalls = stall_cycles if stalled_cmd else 0
                stalled_cmd = False
                stall_cycles = 0
                in_flight = True
                rd_lat = 0
                _transition("RD_WAIT")

                # Handle 0-cycle same-edge response if ever driven
                if rd_valid:
                    if not rd_end:
                        self.protocol_errors.append(f"DDR3 rd_data_valid without rd_data_end at addr=0x{active_addr:08X}")
                    _transition("COMPLETE")
                    _transition("IDLE")
                    txn = DdrTxnItem(f"ddr_obs_{self.observed_beats}")
                    txn.cmd = active_cmd
                    txn.addr = active_addr
                    txn.modality = addr_to_modality(active_addr)
                    txn.beat_idx = (active_addr & 0x7FFF) >> 5
                    txn.cmd_stall_cycles = active_stalls
                    txn.rd_latency_cycles = 0
                    txn.data_bytes = unpack_256(rd_data)
                    txn.state_transitions = list(transitions)
                    txn.timestamp_ns = int(get_sim_time(unit="ns"))
                    self.observed_beats += 1
                    self.ap.write(txn)
                    in_flight = False
                    transitions = []
                continue

            if in_flight:
                rd_lat += 1
                if rd_valid:
                    if not rd_end:
                        self.protocol_errors.append(
                            f"DDR3 rd_data_valid without rd_data_end at addr=0x{active_addr:08X}"
                        )
                    _transition("COMPLETE")
                    _transition("IDLE")
                    txn = DdrTxnItem(f"ddr_obs_{self.observed_beats}")
                    txn.cmd = active_cmd
                    txn.addr = active_addr
                    txn.modality = addr_to_modality(active_addr)
                    txn.beat_idx = (active_addr & 0x7FFF) >> 5
                    txn.cmd_stall_cycles = active_stalls
                    txn.rd_latency_cycles = rd_lat
                    txn.data_bytes = unpack_256(rd_data)
                    txn.state_transitions = list(transitions)
                    txn.timestamp_ns = int(get_sim_time(unit="ns"))
                    self.observed_beats += 1
                    self.ap.write(txn)
                    in_flight = False
                    transitions = []
            elif rd_valid:
                self.protocol_errors.append("Unsolicited DDR3 rd_data_valid with no in-flight read command")


class DdrAgent(uvm_agent):
    """Reusable DDR3 native agent combining responder (when active) and passive monitor."""

    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)
        self.responder: DdrNativeResponder | None = None
        self.monitor: DdrMonitor | None = None
        self.ap: uvm_analysis_port | None = None

    def build_phase(self) -> None:
        super().build_phase()
        self.ap = uvm_analysis_port("ap", self)
        try:
            self.is_active = ConfigDB().get(self, "", "ddr_is_active")
        except Exception:
            self.is_active = uvm_active_passive_enum.UVM_ACTIVE

        self.monitor = DdrMonitor("monitor", self)
        if self.is_active == uvm_active_passive_enum.UVM_ACTIVE:
            self.responder = DdrNativeResponder("responder", self)

    def connect_phase(self) -> None:
        super().connect_phase()
        self.monitor.ap.connect(self.ap)
