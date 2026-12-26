"""pyuvm Constrained-Random Serial Protocols & Negative Fault-Injection Suite.

Runs SPI (`spi_slave`), UART (`uart_top`), and I2C (`i2c_slave`) concurrently
through reusable `pyuvm` agents (`SpiAgent`, `UartAgent`, `I2cAgent`), verified
by an independent `SerialScoreboard` (`uvm_scoreboard` + `uvm_tlm_analysis_fifo`s)
and a purely passive `BiomedCoverageCollector` (`serial_proto × fault_type`).
"""

from __future__ import annotations

import os
import random

import cocotb
import pyuvm
from cocotb.clock import Clock
from cocotb.triggers import Combine, FallingEdge, RisingEdge
from pyuvm import ConfigDB, uvm_env, uvm_sequence, uvm_test

from env import (
    BiomedCoverageCollector,
    I2cAgent,
    I2cSeqItem,
    SerialScoreboard,
    SpiAgent,
    SpiSeqItem,
    UartAgent,
    UartSeqItem,
)


class SpiRandomFaultSeq(uvm_sequence):
    """Constrained-random SPI sequence mixing valid EEG/ECG samples + all negative faults."""

    def __init__(self, name: str, seed: int) -> None:
        super().__init__(name)
        self.rng = random.Random(seed ^ 0x5110_0001)

    async def body(self) -> None:
        plan = (
            ["valid"] * 12
            + ["short_cs"] * 4
            + ["long_cs"] * 4
            + ["bad_header"] * 4
            + ["valid"] * 6
        )
        self.rng.shuffle(plan)
        # Ensure we end with a clean valid recovery transaction
        plan.append("valid")

        for idx, fault in enumerate(plan):
            ch = idx & 1
            adc = self.rng.choice([0, 1, 2048, 4095, self.rng.randint(0, 4095)])
            item = SpiSeqItem(
                name=f"spi_item_{idx}",
                channel=ch,
                adc_code=adc,
                fault_type=fault,
                sck_half_cycles=self.rng.randint(3, 6),
                inter_frame_gap=self.rng.randint(6, 14),
                bad_prefix=self.rng.choice([1, 2, 3, 4, 5, 7, 9, 10, 15]),
                fault_bits=self.rng.randint(4, 15) if fault == "short_cs" else self.rng.randint(17, 20),
            )
            await self.start_item(item)
            await self.finish_item(item)


class UartRandomFaultSeq(uvm_sequence):
    """Constrained-random UART EMG RX sequence + TX debug byte verification + negative faults."""

    def __init__(self, name: str, seed: int, expected_tx_out: list[int]) -> None:
        super().__init__(name)
        self.rng = random.Random(seed ^ 0x0A17_0002)
        self.expected_tx_out = expected_tx_out

    async def body(self) -> None:
        plan = (
            ["valid"] * 10
            + ["bad_xor"] * 4
            + ["bad_header"] * 4
            + ["framing_err"] * 3
            + ["valid"] * 5
        )
        self.rng.shuffle(plan)
        plan.append("valid")

        for idx, fault in enumerate(plan):
            hi = self.rng.randint(0, 255)
            lo = self.rng.randint(0, 255)
            item = UartSeqItem(
                name=f"uart_rx_{idx}",
                hi=hi,
                lo=lo,
                fault_type=fault,
                inter_byte_gap=self.rng.randint(0, 5),
                inter_frame_gap=self.rng.randint(12, 24),
            )
            await self.start_item(item)
            await self.finish_item(item)

        # Also exercise UART TX debug/telemetry path and verify passively decoded wire bytes
        for idx, b in enumerate((0x5A, 0xA5, self.rng.randint(0, 255), 0x0D, 0x0A)):
            self.expected_tx_out.append(b)
            tx_item = UartSeqItem(name=f"uart_tx_{idx}", tx_byte=b)
            await self.start_item(tx_item)
            await self.finish_item(tx_item)


class I2cRandomFaultSeq(uvm_sequence):
    """Constrained-random I2C SpO2/Temp sequence + negative address/reg/range fault injection."""

    def __init__(self, name: str, seed: int) -> None:
        super().__init__(name)
        self.rng = random.Random(seed ^ 0x12C0_0003)

    async def body(self) -> None:
        plan = (
            ["valid"] * 10
            + ["bad_i2c_addr"] * 3
            + ["bad_reg_addr"] * 3
            + ["invalid_spo2"] * 3
            + ["valid"] * 4
        )
        self.rng.shuffle(plan)
        plan.append("valid")

        for idx, fault in enumerate(plan):
            reg = idx & 1
            if fault == "invalid_spo2":
                reg = 0
                data = self.rng.randint(101, 255)
            elif reg == 0:
                data = self.rng.choice([0, 85, 92, 98, 100, self.rng.randint(50, 100)])
            else:
                data = self.rng.choice([68, 72, 74, 77, 82, self.rng.randint(60, 90)])

            item = I2cSeqItem(
                name=f"i2c_item_{idx}",
                slave_addr=0x48,
                reg_addr=reg,
                data=data,
                fault_type=fault,
                scl_half_cycles=self.rng.randint(4, 7),
                inter_frame_gap=self.rng.randint(12, 20),
            )
            await self.start_item(item)
            await self.finish_item(item)


class SerialProtocolsEnv(uvm_env):
    """Reusable pyuvm multi-protocol serial verification environment."""

    def __init__(self, name: str, parent) -> None:
        super().__init__(name, parent)
        self.spi_agent: SpiAgent | None = None
        self.uart_agent: UartAgent | None = None
        self.i2c_agent: I2cAgent | None = None
        self.scoreboard: SerialScoreboard | None = None
        self.coverage: BiomedCoverageCollector | None = None

    def build_phase(self) -> None:
        super().build_phase()
        self.spi_agent = SpiAgent("spi_agent", self)
        self.uart_agent = UartAgent("uart_agent", self)
        self.i2c_agent = I2cAgent("i2c_agent", self)
        self.scoreboard = SerialScoreboard("scoreboard", self)
        self.coverage = BiomedCoverageCollector("coverage", self)

    def connect_phase(self) -> None:
        super().connect_phase()
        self.spi_agent.ap.connect(self.scoreboard.spi_fifo.analysis_export)
        self.uart_agent.ap.connect(self.scoreboard.uart_fifo.analysis_export)
        self.i2c_agent.ap.connect(self.scoreboard.i2c_fifo.analysis_export)

        self.spi_agent.ap.connect(self.coverage.serial_sub.analysis_export)
        self.uart_agent.ap.connect(self.coverage.serial_sub.analysis_export)
        self.i2c_agent.ap.connect(self.coverage.serial_sub.analysis_export)


@pyuvm.test(timeout_time=30, timeout_unit="ms")
class UvmSerialProtocolsTest(uvm_test):
    """Concurrent constrained-random SPI + UART + I2C protocol & negative fault-injection test."""

    def build_phase(self) -> None:
        super().build_phase()
        self.dut = cocotb.top
        self.seed = int(os.environ.get("COCOTB_RANDOM_SEED", "1"))

        ConfigDB().set(None, "*", "dut", self.dut)
        ConfigDB().set(
            None,
            "*",
            "spi_sig_map",
            {
                "spi_cs_n": "spi_cs_n",
                "spi_sck": "spi_sck",
                "spi_mosi": "spi_mosi",
                "rx_data": "spi_rx_data",
                "rx_valid": "spi_rx_valid",
                "channel": "spi_channel",
                "protocol_error": "spi_protocol_error",
            },
        )
        ConfigDB().set(
            None,
            "*",
            "uart_sig_map",
            {
                "uart_rx": "uart_rx",
                "uart_tx": "uart_tx",
                "emg_sample": "uart_emg_sample",
                "emg_valid": "uart_emg_valid",
                "dbg_data": "uart_dbg_data",
                "dbg_valid": "uart_dbg_valid",
                "dbg_ready": "uart_dbg_ready",
                "protocol_error": "uart_protocol_error",
            },
        )
        ConfigDB().set(None, "*", "i2c_prefix", "i2c_")
        ConfigDB().set(None, "*", "uart_bit_cycles", 10)
        ConfigDB().set(None, "*", "cov_suite_name", "uvm_serial_protocols")
        ConfigDB().set(
            None,
            "*",
            "cov_active_groups",
            ("serial_proto", "serial_proto_x_fault_type"),
        )
        self.env = SerialProtocolsEnv("env", self)

    async def run_phase(self) -> None:
        self.raise_objection()

        cocotb.start_soon(Clock(self.dut.sys_clk, 20, unit="ns").start())

        self.dut.rst_n.value = 0
        self.dut.spi_cs_n.value = 1
        self.dut.spi_sck.value = 0
        self.dut.spi_mosi.value = 0
        self.dut.uart_rx.value = 1
        self.dut.uart_dbg_data.value = 0
        self.dut.uart_dbg_valid.value = 0
        self.dut.i2c_scl.value = 1
        self.dut.i2c_sda_drive_low.value = 0
        for _ in range(10):
            await RisingEdge(self.dut.sys_clk)
        await FallingEdge(self.dut.sys_clk)
        self.dut.rst_n.value = 1
        for _ in range(10):
            await RisingEdge(self.dut.sys_clk)

        # Launch all three serial protocol sequences concurrently!
        spi_seq = SpiRandomFaultSeq("spi_seq", self.seed)
        uart_seq = UartRandomFaultSeq("uart_seq", self.seed, self.env.scoreboard.expected_tx_bytes)
        i2c_seq = I2cRandomFaultSeq("i2c_seq", self.seed)

        t_spi = cocotb.start_soon(spi_seq.start(self.env.spi_agent.sequencer))
        t_uart = cocotb.start_soon(uart_seq.start(self.env.uart_agent.sequencer))
        t_i2c = cocotb.start_soon(i2c_seq.start(self.env.i2c_agent.sequencer))
        await Combine(t_spi, t_uart, t_i2c)

        # Flush monitor sync pipelines
        for _ in range(40):
            await RisingEdge(self.dut.sys_clk)

        cov = self.env.coverage.build_report()
        sc = cov["cross"]["serial_proto_x_fault_type"]
        assert sc["hit"] == sc["total"], (
            f"Incomplete serial_proto x fault_type coverage ({sc['hit']}/{sc['total']}): "
            f"missing={sc['missing']}"
        )

        self.logger.info(
            "UVM SERIAL PROTOCOLS PASS (seed=%d): spi=%d uart=%d i2c=%d cross=%d/%d",
            self.seed,
            self.env.spi_agent.monitor.obs_count,
            self.env.uart_agent.monitor.obs_count,
            self.env.i2c_agent.monitor.obs_count,
            sc["hit"],
            sc["total"],
        )
        self.drop_objection()
