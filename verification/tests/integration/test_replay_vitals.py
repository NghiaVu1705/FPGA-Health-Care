"""Replay refresh integration with explicitly injected millisecond tick edges.

Actual top counters, timestamps and core receivers run on real 50MHz clocks.
This compresses the idle 49999 divider cycles per millisecond; it is not a
wall-time, physical input, or sustained whole-top throughput measurement.
"""
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, First, RisingEdge, Timer
from tests.integration.test_top_health import deposit_checked

@cocotb.test()
async def replay_vitals_refresh_once_per_second_and_return_to_live(dut):
    dut.rst_n.value=0; dut.case_next_n.value=1
    dut.uart_rx_emg.value=1; dut.spi_cs_n.value=1
    dut.spi_sck.value=0; dut.spi_mosi.value=0; dut.i2c_scl.value=1
    cocotb.start_soon(Clock(dut.clk,20,unit="ns").start())
    await Timer(400,unit="ns"); dut.rst_n.value=1
    if not int(dut.boot_run_enable.value):
        await First(RisingEdge(dut.boot_run_enable), RisingEdge(dut.weight_load_error), Timer(15, unit="ms"))
    assert int(dut.sys_rst_n.value)==1
    assert int(dut.boot_run_enable.value)==1
    # Explicit producer-state injection; buttons are separately wire-tested.
    await FallingEdge(dut.clk)
    await deposit_checked(dut.timestamp_ms,dut.timestamp_ms,50_000)
    dut.hw_replay_case.value = 1
    await RisingEdge(dut.clk); await RisingEdge(dut.clk); await Timer(1,unit="ns")
    assert int(dut.mode_replay.value) == 1
    assert int(dut.vitals_updated_rep.value)==1
    assert int(dut.replay_vitals_timestamp.value)==int(dut.timestamp_ms.value), "replay pulse exposes an old timestamp"
    assert int(dut.u_shared_ai.spo2_timestamp.value)==int(dut.timestamp_ms.value)
    await RisingEdge(dut.clk); await Timer(1,unit="ns")
    assert int(dut.vitals_updated_rep.value)==0
    timestamp=int(dut.timestamp_ms.value)
    assert int(dut.replay_vitals_timestamp.value)==timestamp
    base=timestamp
    pulses=[]
    for tick in range(1,4501):
        await FallingEdge(dut.clk)
        await deposit_checked(dut.millis_divider,dut.millis_divider,49999)
        await RisingEdge(dut.clk); await Timer(1,unit="ns")
        timestamp=(base+tick)&0xffffffff
        assert int(dut.timestamp_ms.value)==timestamp
        due=(tick%1000)==0
        assert int(dut.vitals_updated_rep.value)==int(due)
        assert int(dut.replay_vital_ms.value)==tick%1000
        if due:
            pulses.append(tick)
            assert int(dut.replay_vitals_timestamp.value)==timestamp, "periodic pulse exposes an old timestamp"
        await RisingEdge(dut.clk); await Timer(1,unit="ns")
        assert int(dut.vitals_updated_rep.value)==0
        assert int(dut.replay_vitals_timestamp.value)==(base+tick//1000*1000)&0xffffffff
        assert int(dut.u_shared_ai.spo2_timestamp.value)==int(dut.replay_vitals_timestamp.value)
        assert int(dut.u_shared_ai.temp_timestamp.value)==int(dut.replay_vitals_timestamp.value)
        assert int(dut.u_shared_ai.spo2_valid.value)==1
        assert int(dut.u_shared_ai.temp_valid.value)==1
        # The actual core ages these two observations, despite no EEG frame yet.
        assert int(dut.source_stale.value)&3==0
    assert pulses==[1000,2000,3000,4000]
    await FallingEdge(dut.clk)
    dut.hw_replay_case.value = 0
    await RisingEdge(dut.clk); await RisingEdge(dut.clk); await Timer(1,unit="ns")
    assert int(dut.mode_replay.value)==0
    assert int(dut.vitals_updated_rep.value)==0
    assert int(dut.replay_vital_ms.value)==0
    assert int(dut.u_shared_ai.spo2_valid.value)==0
    assert int(dut.u_shared_ai.temp_valid.value)==0
    assert int(dut.u_shared_ai.spo2_timestamp.value)==int(dut.spo2_timestamp_live.value)
    assert int(dut.u_shared_ai.temp_timestamp.value)==int(dut.temp_timestamp_live.value)
    dut._log.info("PASS 4500 injected ms ticks: 4 periodic atomic refreshes, no stale replay vitals; live receiver returns to uninitialized real I2C values")
