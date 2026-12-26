"""Actual top control with reduced watchdog and injected external IP status.

No core/sample/class injection. Calibration and PLL lock are behavioral vendor
boundary fault inputs. This proves the parameterized digital control boundary,
not analog lock behavior or a one-second physical calibration measurement.
"""
import cocotb
from cocotb.clock import Clock
from cocotb.handle import Force, Release
from cocotb.triggers import Timer, RisingEdge, FallingEdge

LIMIT = 1024


async def start(dut):
    dut.rst_n.value = 0
    dut.case_next_n.value = 1
    dut.uart_rx_emg.value = 1
    dut.spi_cs_n.value = 1
    dut.spi_sck.value = 0
    dut.spi_mosi.value = 0
    dut.i2c_scl.value = 1
    dut.ddr_init_calib_complete.value = Force(0)
    cocotb.start_soon(Clock(dut.clk, 20, unit="ns").start())
    await Timer(400, unit="ns")
    dut.rst_n.value = 1
    for _ in range(100):
        await FallingEdge(dut.clk)
        if int(dut.sys_rst_n.value):
            return
    assert False, "system reset failed to release"


def unavailable(dut):
    assert not int(dut.boot_run_enable.value)
    assert not int(dut.ai_model_ready.value)
    assert not int(dut.boot_model_crc_valid.value)
    assert not int(dut.ddr_cmd_en_native.value)


@cocotb.test()
async def calibration_never_ready_deadline_and_sticky_reset(dut):
    await start(dut)
    seen = set()
    previous_count = None
    for _ in range(LIMIT + 20):
        await FallingEdge(dut.clk)
        count = int(dut.boot_watchdog.value)
        error = int(dut.weight_load_error.value)
        unavailable(dut)
        assert count <= LIMIT
        if count < LIMIT:
            assert not error, f"early timeout at {count}"
        if count in (LIMIT - 1, LIMIT):
            seen.add(count)
        if count == LIMIT and previous_count == LIMIT:
            assert error, "timeout did not latch on first edge seeing deadline"
            break
        previous_count = count
    else:
        assert False, "deadline did not terminate"
    assert seen == {LIMIT - 1, LIMIT}
    # A late calibration indication cannot reopen a failed boot.
    dut.ddr_init_calib_complete.value = Force(1)
    for _ in range(64):
        await FallingEdge(dut.clk)
        assert int(dut.weight_load_error.value)
        unavailable(dut)
    dut.rst_n.value = 0
    await Timer(1, unit="ns")
    assert int(dut.boot_watchdog.value) == 0
    assert not int(dut.weight_load_error.value)
    assert not int(dut.boot_run_enable.value)
    dut.ddr_init_calib_complete.value = Release()
    dut._log.info("Actual top calibration-never-ready reduced deadline1024: N-1/N/N+1, late-calib sticky fault, coordinated reset PASS")


@cocotb.test()
async def digital_pll_lock_loss_resets_both_domains(dut):
    await start(dut)
    for _ in range(64):
        await FallingEdge(dut.clk)
    assert int(dut.boot_watchdog.value) > 0
    assert int(dut.pixel_rst_n.value)
    # HDMI PLL lock loss resets pixel domain without disturbing system domain;
    # system PLL lock loss resets system domain (boot_watchdog, mode_epoch).
    dut.pll_hdmi_lock.value = Force(0)
    await Timer(1, unit="ns")
    assert not int(dut.pixel_rst_n.value)
    assert int(dut.sys_rst_n.value)
    dut.pll_sys_lock.value = Force(0)
    await Timer(1, unit="ns")
    assert not int(dut.sys_rst_n.value)
    assert not int(dut.pixel_rst_n.value)
    assert int(dut.boot_watchdog.value) == 0
    assert int(dut.mode_epoch.value) == 0
    for _ in range(10):
        await FallingEdge(dut.clk)
        unavailable(dut)
        assert not int(dut.sys_rst_n.value)
        assert not int(dut.pixel_rst_n.value)
    dut.pll_hdmi_lock.value = Release()
    dut.pll_sys_lock.value = Release()
    await Timer(1, unit="ns")
    assert not int(dut.sys_rst_n.value), "reset release must wait local edges"
    for _ in range(4):
        await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    assert int(dut.sys_rst_n.value) and int(dut.pixel_rst_n.value)
    assert not int(dut.weight_load_error.value)
    assert 0 <= int(dut.boot_watchdog.value) < 8
    unavailable(dut)
    dut.ddr_init_calib_complete.value = Release()
    dut._log.info("Injected external PLL lock loss: async cancellation both domains and local synchronized recovery PASS; no analog claim")
