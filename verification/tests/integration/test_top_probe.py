import cocotb
from cocotb.clock import Clock
from cocotb.triggers import First, Timer, RisingEdge, ReadOnly

@cocotb.test()
async def incomplete_live_frame_is_retained(dut):
    cocotb.start_soon(Clock(dut.clk,20,unit='ns').start())
    dut.rst_n.value=0;dut.case_next_n.value=1;dut.uart_rx_emg.value=1
    dut.spi_sck.value=0;dut.spi_mosi.value=0;dut.spi_cs_n.value=1;dut.i2c_scl.value=1
    await Timer(400,unit='ns');dut.rst_n.value=1
    if not int(dut.weight_load_done.value):
        await First(RisingEdge(dut.weight_load_done), RisingEdge(dut.weight_load_error), Timer(15, unit='ms'))
    assert int(dut.weight_load_done.value)==1 and int(dut.weight_load_error.value)==0
    await Timer(400,unit='ns');dut.spi_cs_n.value=0
    for bit in range(15,-1,-1):
        dut.spi_mosi.value=(0x0801>>bit)&1
        await Timer(500,unit='ns');dut.spi_sck.value=1
        await Timer(500,unit='ns');dut.spi_sck.value=0
    await Timer(500,unit='ns');dut.spi_cs_n.value=1
    await Timer(200,unit='us');await ReadOnly()
    assert int(dut.eeg_accepted_count.value)==1
    assert int(dut.eeg_occupancy.value)==1
    assert int(dut.u_fifo_eeg.u_fifo.rd_ptr.value)==0
    assert int(dut.u_shared_ai.sample_count.value)==0
    assert int(dut.weights_ready.value)==0
    dut._log.info('LIVE_PROBE_AFTER: accepted=1 retained=1 reads=0 sample_count=0 no_empty_prefetch=1')
