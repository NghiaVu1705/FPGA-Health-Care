"""Reset_sync retains asynchronous assertion and parameterized local release."""
import cocotb
from cocotb.triggers import Timer, ReadOnly
from cocotb.utils import get_sim_time
from coverage.functional_coverage import cover


@cocotb.test()
async def asynchronous_assertion_and_exact_release(dut):
    dut.clk.value = 0
    dut.rst_async_n.value = 0
    await Timer(1, unit="ns")
    for pause in (0.1, 17, 123):
        for reset_level in (0, 1):
            dut.clk.value = reset_level
            await Timer(1, unit="ns")
            dut.rst_async_n.value = 0
            reset_time = get_sim_time(unit="ps")
            await ReadOnly()
            assert get_sim_time(unit="ps") == reset_time
            assert int(dut.released_2.value) == int(dut.released_3.value) == 0
            await Timer(1, unit="ps")
            dut.rst_async_n.value = 1
            await Timer(pause, unit="ns")
            assert int(dut.released_2.value) == int(dut.released_3.value) == 0
            for n in (1, 2, 3, 4):
                dut.clk.value = 0
                await Timer(1, unit="ns")
                dut.clk.value = 1
                await Timer(1, unit="ns")
                assert int(dut.released_2.value) == int(n >= 2)
                assert int(dut.released_3.value) == int(n >= 3)
            cover(f'continuous.reset_sync.pause.{pause}.level.{reset_level}')
