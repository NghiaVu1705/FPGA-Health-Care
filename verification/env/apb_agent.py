"""Reusable pyuvm AMBA APB3 Agent (Driver, Passive Monitor, Sequencer, Agent).

Supports 0-wait and multi-cycle PREADY wait states, byte write strobes (PSTRB),
configurable inter-transaction idle cycles, and strict race-free driving
(drives on FallingEdge, samples completed ACCESS beats on RisingEdge).
"""

from __future__ import annotations

import cocotb
from cocotb.triggers import FallingEdge, First, RisingEdge
from cocotb.utils import get_sim_time
from pyuvm import (
    ConfigDB,
    uvm_active_passive_enum,
    uvm_agent,
    uvm_analysis_port,
    uvm_driver,
    uvm_monitor,
    uvm_sequence_item,
    uvm_sequencer,
)


def _sig_int(sig, default: int = 0) -> int:
    val = sig.value
    if not val.is_resolvable:
        return default
    return int(val)


class ApbSeqItem(uvm_sequence_item):
    """AMBA APB3 bus transaction item."""

    def __init__(
        self,
        name: str = "apb_item",
        addr: int = 0,
        write: bool = False,
        wdata: int = 0,
        pstrb: int = 0xF,
        pre_delay: int = 0,
    ) -> None:
        super().__init__(name)
        self.addr: int = addr & 0xFFFFFFFF
        self.write: bool = bool(write)
        self.wdata: int = wdata & 0xFFFFFFFF
        self.pstrb: int = pstrb & 0xF
        self.pre_delay: int = max(0, int(pre_delay))
        self.rdata: int = 0
        self.slverr: int = 0
        self.wait_cycles: int = 0
        self.timestamp_ns: int = 0

    def do_copy(self, rhs: ApbSeqItem) -> None:
        super().do_copy(rhs)
        self.addr = rhs.addr
        self.write = rhs.write
        self.wdata = rhs.wdata
        self.pstrb = rhs.pstrb
        self.pre_delay = rhs.pre_delay
        self.rdata = rhs.rdata
        self.slverr = rhs.slverr
        self.wait_cycles = rhs.wait_cycles
        self.timestamp_ns = rhs.timestamp_ns

    def do_compare(self, rhs: ApbSeqItem, comparer=None) -> bool:
        return (
            self.addr == rhs.addr
            and self.write == rhs.write
            and self.wdata == rhs.wdata
            and self.pstrb == rhs.pstrb
            and self.rdata == rhs.rdata
            and self.slverr == rhs.slverr
        )

    def convert2string(self) -> str:
        op = "WR" if self.write else "RD"
        data = self.wdata if self.write else self.rdata
        return (
            f"APB {op} addr=0x{self.addr:08X} data=0x{data:08X} "
            f"strb=0x{self.pstrb:X} wait={self.wait_cycles} slverr={self.slverr}"
        )


class ApbSequencer(uvm_sequencer):
    """pyuvm APB3 sequencer."""

    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)


class ApbDriver(uvm_driver):
    """Active AMBA APB3 master driver supporting 0-wait and multi-cycle PREADY."""

    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)
        self.dut = None
        self.clk = None
        self.rst_n = None
        self.prefix: str = "apb_"
        self.timeout_cycles: int = 256

    def build_phase(self) -> None:
        super().build_phase()
        self.dut = ConfigDB().get(self, "", "dut")
        clk_name = ConfigDB().get(self, "", "apb_clk_name") if self._has_cfg("apb_clk_name") else "sys_clk"
        rst_name = ConfigDB().get(self, "", "apb_rst_name") if self._has_cfg("apb_rst_name") else "rst_n"
        self.prefix = ConfigDB().get(self, "", "apb_prefix") if self._has_cfg("apb_prefix") else "apb_"
        self.clk = getattr(self.dut, clk_name)
        self.rst_n = getattr(self.dut, rst_name)

    def _has_cfg(self, key: str) -> bool:
        try:
            ConfigDB().get(self, "", key)
            return True
        except Exception:
            return False

    def _sig(self, suffix: str):
        return getattr(self.dut, f"{self.prefix}{suffix}")

    def _drive_idle(self) -> None:
        self._sig("psel").value = 0
        self._sig("penable").value = 0
        self._sig("pwrite").value = 0
        self._sig("paddr").value = 0
        self._sig("pwdata").value = 0
        self._sig("pstrb").value = 0

    async def run_phase(self) -> None:
        self._drive_idle()
        while True:
            item: ApbSeqItem = await self.seq_item_port.get_next_item()
            await self._drive_transaction(item)
            self.seq_item_port.item_done()

    async def _drive_transaction(self, item: ApbSeqItem) -> None:
        # Ensure reset is deasserted before initiating a bus cycle.
        while _sig_int(self.rst_n, 0) == 0:
            await RisingEdge(self.clk)

        # Optional constrained-random inter-transaction idle cycles.
        for _ in range(item.pre_delay):
            await FallingEdge(self.clk)
            self._drive_idle()
            await RisingEdge(self.clk)

        # SETUP phase: drive address/control on FallingEdge before RisingEdge.
        await FallingEdge(self.clk)
        self._sig("psel").value = 1
        self._sig("penable").value = 0
        self._sig("pwrite").value = 1 if item.write else 0
        self._sig("paddr").value = item.addr & 0xFFFFFFFF
        self._sig("pwdata").value = item.wdata & 0xFFFFFFFF
        self._sig("pstrb").value = (item.pstrb & 0xF) if item.write else 0
        await RisingEdge(self.clk)

        # ACCESS phase: assert PENABLE and hold until PREADY == 1.
        await FallingEdge(self.clk)
        self._sig("penable").value = 1
        wait_cycles = 0
        while True:
            await RisingEdge(self.clk)
            pready = _sig_int(self._sig("pready"), 0)
            if pready:
                item.rdata = _sig_int(self._sig("prdata"), 0) & 0xFFFFFFFF
                item.slverr = _sig_int(self._sig("pslverr"), 0)
                item.wait_cycles = wait_cycles
                item.timestamp_ns = int(get_sim_time(unit="ns"))
                break
            wait_cycles += 1
            if wait_cycles >= self.timeout_cycles:
                raise TimeoutError(
                    f"APB3 PREADY stalled > {self.timeout_cycles} cycles on addr=0x{item.addr:08X}"
                )

        # Return to IDLE cleanly on the next FallingEdge.
        await FallingEdge(self.clk)
        self._drive_idle()


class ApbMonitor(uvm_monitor):
    """Purely passive AMBA APB3 bus monitor with protocol stability checks."""

    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)
        self.ap: uvm_analysis_port | None = None
        self.dut = None
        self.clk = None
        self.rst_n = None
        self.prefix: str = "apb_"
        self.protocol_errors: list[str] = []
        self.observed_count: int = 0

    def build_phase(self) -> None:
        super().build_phase()
        self.ap = uvm_analysis_port("ap", self)
        self.dut = ConfigDB().get(self, "", "dut")
        clk_name = self._get_cfg("apb_clk_name", "sys_clk")
        rst_name = self._get_cfg("apb_rst_name", "rst_n")
        self.prefix = self._get_cfg("apb_prefix", "apb_")
        self.clk = getattr(self.dut, clk_name)
        self.rst_n = getattr(self.dut, rst_name)

    def _get_cfg(self, key: str, default):
        try:
            return ConfigDB().get(self, "", key)
        except Exception:
            return default

    def _sig(self, suffix: str):
        return getattr(self.dut, f"{self.prefix}{suffix}")

    async def run_phase(self) -> None:
        in_setup = False
        in_access = False
        held_addr = 0
        held_write = 0
        held_wdata = 0
        held_pstrb = 0
        wait_cycles = 0

        psel_sig = self._sig("psel")
        penable_sig = self._sig("penable")
        pwrite_sig = self._sig("pwrite")
        paddr_sig = self._sig("paddr")
        pwdata_sig = self._sig("pwdata")
        pstrb_sig = self._sig("pstrb")
        pready_sig = self._sig("pready")
        prdata_sig = self._sig("prdata")
        pslverr_sig = self._sig("pslverr")

        while True:
            # Event-driven idle wait: sleep until PSEL or PENABLE asserts (zero polling overhead during compute).
            if not in_setup and not in_access and _sig_int(psel_sig, 0) == 0 and _sig_int(penable_sig, 0) == 0:
                await First(RisingEdge(psel_sig), RisingEdge(penable_sig))
            await RisingEdge(self.clk)
            if _sig_int(self.rst_n, 0) == 0:
                in_setup = False
                in_access = False
                wait_cycles = 0
                continue

            psel = _sig_int(psel_sig, 0)
            penable = _sig_int(penable_sig, 0)
            pwrite = _sig_int(pwrite_sig, 0)
            paddr = _sig_int(paddr_sig, 0) & 0xFFFFFFFF
            pwdata = _sig_int(pwdata_sig, 0) & 0xFFFFFFFF
            pstrb = _sig_int(pstrb_sig, 0) & 0xF
            pready = _sig_int(pready_sig, 0)
            prdata = _sig_int(prdata_sig, 0) & 0xFFFFFFFF
            pslverr = _sig_int(pslverr_sig, 0)

            if psel and not penable:
                if in_access:
                    self.protocol_errors.append(
                        f"APB protocol violation: SETUP entered while ACCESS unfinished at addr=0x{held_addr:08X}"
                    )
                in_setup = True
                in_access = False
                held_addr = paddr
                held_write = pwrite
                held_wdata = pwdata
                held_pstrb = pstrb
                wait_cycles = 0
            elif psel and penable:
                if not in_setup and not in_access:
                    self.protocol_errors.append(
                        f"APB protocol violation: PENABLE asserted without preceding SETUP at addr=0x{paddr:08X}"
                    )
                else:
                    if (paddr, pwrite, pwdata, pstrb) != (held_addr, held_write, held_wdata, held_pstrb):
                        self.protocol_errors.append(
                            f"APB protocol violation: control/data mutated during ACCESS "
                            f"(expected addr=0x{held_addr:08X} wr={held_write} wdata=0x{held_wdata:08X} strb=0x{held_pstrb:X}, "
                            f"got addr=0x{paddr:08X} wr={pwrite} wdata=0x{pwdata:08X} strb=0x{pstrb:X})"
                        )
                in_setup = False
                if pready:
                    txn = ApbSeqItem(
                        name=f"apb_obs_{self.observed_count}",
                        addr=paddr,
                        write=bool(pwrite),
                        wdata=pwdata,
                        pstrb=pstrb,
                    )
                    txn.rdata = prdata
                    txn.slverr = pslverr
                    txn.wait_cycles = wait_cycles
                    txn.timestamp_ns = int(get_sim_time(unit="ns"))
                    self.observed_count += 1
                    self.ap.write(txn)
                    in_access = False
                    wait_cycles = 0
                else:
                    in_access = True
                    wait_cycles += 1
            else:
                if in_setup or in_access:
                    self.protocol_errors.append(
                        f"APB protocol violation: PSEL dropped before transfer completed at addr=0x{held_addr:08X}"
                    )
                in_setup = False
                in_access = False
                wait_cycles = 0


class ApbAgent(uvm_agent):
    """Reusable AMBA APB3 Agent supporting ACTIVE and PASSIVE modes."""

    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)
        self.driver: ApbDriver | None = None
        self.sequencer: ApbSequencer | None = None
        self.monitor: ApbMonitor | None = None
        self.ap: uvm_analysis_port | None = None

    def build_phase(self) -> None:
        super().build_phase()
        self.ap = uvm_analysis_port("ap", self)
        try:
            self.is_active = ConfigDB().get(self, "", "apb_is_active")
        except Exception:
            self.is_active = uvm_active_passive_enum.UVM_ACTIVE

        self.monitor = ApbMonitor("monitor", self)
        if self.is_active == uvm_active_passive_enum.UVM_ACTIVE:
            self.sequencer = ApbSequencer("sequencer", self)
            self.driver = ApbDriver("driver", self)

    def connect_phase(self) -> None:
        super().connect_phase()
        self.monitor.ap.connect(self.ap)
        if self.is_active == uvm_active_passive_enum.UVM_ACTIVE:
            self.driver.seq_item_port.connect(self.sequencer.seq_item_export)
