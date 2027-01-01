"""Independent reset_sync coverage: asynchronous re-assertion mid-release.

Complements tests.unit.test_reset_sync without modifying it: async assertion
must clear the chain immediately (no clock edge), release must still take
STAGES rising edges, and a clock held high without a rising edge must not
advance release.
"""
import cocotb
from cocotb.triggers import Timer, ReadOnly
from cocotb.utils import get_sim_time


async def pulse_clk(dut):
    """One clean rising edge: low, high, low, each 1 ns."""
    dut.clk.value = 0
    await Timer(1, unit="ns")
    dut.clk.value = 1
    await Timer(1, unit="ns")
    dut.clk.value = 0
    await Timer(1, unit="ns")


@cocotb.test()
async def async_reassert_during_partial_release(dut):
    dut.clk.value = 0
    dut.rst_async_n.value = 0
    await Timer(1, unit="ns")

    # Release: stage 2 needs 2 rising edges, stage 3 needs 3 rising edges.
    dut.rst_async_n.value = 1
    await Timer(0.1, unit="ns")
    assert int(dut.released_2.value) == 0
    assert int(dut.released_3.value) == 0

    await pulse_clk(dut)
    assert int(dut.released_2.value) == 0
    assert int(dut.released_3.value) == 0

    await pulse_clk(dut)
    assert int(dut.released_2.value) == 1
    assert int(dut.released_3.value) == 0

    # Re-assert reset asynchronously while clock is stopped low.
    dut.clk.value = 0
    await Timer(0.2, unit="ns")
    reset_time = get_sim_time(unit="ps")
    dut.rst_async_n.value = 0
    await ReadOnly()
    assert get_sim_time(unit="ps") == reset_time
    assert int(dut.released_2.value) == 0
    assert int(dut.released_3.value) == 0

    # Reset held across clock edges keeps both chains cleared.
    await Timer(1, unit="ps")
    for _ in range(2):
        await pulse_clk(dut)
        assert int(dut.released_2.value) == 0
        assert int(dut.released_3.value) == 0

    # Fresh release after pause still follows exact edge count.
    dut.rst_async_n.value = 1
    await Timer(5, unit="ns")
    assert int(dut.released_2.value) == 0
    assert int(dut.released_3.value) == 0
    await pulse_clk(dut)
    assert int(dut.released_2.value) == 0
    assert int(dut.released_3.value) == 0
    await pulse_clk(dut)
    assert int(dut.released_2.value) == 1
    assert int(dut.released_3.value) == 0
    await pulse_clk(dut)
    assert int(dut.released_2.value) == 1
    assert int(dut.released_3.value) == 1


@cocotb.test()
async def async_assert_from_released_with_clock_static_high(dut):
    dut.clk.value = 0
    dut.rst_async_n.value = 0
    await Timer(1, unit="ns")
    dut.rst_async_n.value = 1
    for _ in range(3):
        await pulse_clk(dut)
    assert int(dut.released_2.value) == 1
    assert int(dut.released_3.value) == 1

    # Assert reset with clk static high: both released outputs drop at once.
    dut.clk.value = 1
    await Timer(1, unit="ns")
    assert int(dut.released_2.value) == 1
    assert int(dut.released_3.value) == 1
    reset_time = get_sim_time(unit="ps")
    dut.rst_async_n.value = 0
    await ReadOnly()
    assert get_sim_time(unit="ps") == reset_time
    assert int(dut.released_2.value) == 0
    assert int(dut.released_3.value) == 0

    # Release while clk stays high: no rising edge, so no release advance.
    await Timer(1, unit="ps")
    dut.rst_async_n.value = 1
    await Timer(5, unit="ns")
    assert int(dut.released_2.value) == 0
    assert int(dut.released_3.value) == 0

    # Falling then rising edge counts once.
    dut.clk.value = 0
    await Timer(1, unit="ns")
    dut.clk.value = 1
    await Timer(1, unit="ns")
    assert int(dut.released_2.value) == 0
    assert int(dut.released_3.value) == 0
    dut.clk.value = 0
    await Timer(1, unit="ns")
    dut.clk.value = 1
    await Timer(1, unit="ns")
    assert int(dut.released_2.value) == 1
    assert int(dut.released_3.value) == 0
    dut.clk.value = 0
    await Timer(1, unit="ns")
    dut.clk.value = 1
    await Timer(1, unit="ns")
    assert int(dut.released_2.value) == 1
    assert int(dut.released_3.value) == 1
