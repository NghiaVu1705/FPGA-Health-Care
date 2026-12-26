"""Frame-parser deadline unit injection (not a substitute for wire UART tests)."""
import cocotb
from coverage.functional_coverage import cover
from cocotb.clock import Clock
from cocotb.handle import Force,Release
from cocotb.triggers import Timer,FallingEdge,RisingEdge

@cocotb.test()
async def exact_timeout_boundary_and_counter_saturation(d):
    d.rst_n.value=0;d.uart_rx.value=1;d.dbg_valid.value=0;d.dbg_data.value=0
    cocotb.start_soon(Clock(d.sys_clk,20,unit='ns').start())
    await Timer(200,unit='ns')
    async def edge(**values):
        await FallingEdge(d.sys_clk)
        for k,v in values.items():getattr(d,k).value=v
        await RisingEdge(d.sys_clk);await Timer(1,unit='ns')
    for gap in (99998,99999):
        await edge(rst_n=0);await edge(rst_n=1)
        # Checksum supplied before/on deadline. Initialized frame data is a
        # documented parser unit hook; physical byte assembly tested separately.
        await edge(frame_st=3,byte_hi=0x12,byte_lo_r=0x34,gap_count=gap,
                   rx_valid=Force(1),rx_data=Force(0x26))
        assert int(d.emg_valid.value) and int(d.emg_sample.value)==0x1234
        assert int(d.timeout_error_count.value)==0
        cover(f"completion.serial_uart_boundary.accept_gap.{gap}", injection="parser byte/counter preset")
        await edge(rx_valid=Release(),rx_data=Release())
    await edge(rst_n=0);await edge(rst_n=1)
    await edge(frame_st=3,byte_hi=0x12,byte_lo_r=0x34,gap_count=99998,rx_valid=Force(0))
    assert not int(d.protocol_error.value)
    await edge()
    assert int(d.timeout_error_count.value)==1 and int(d.frame_st.value)==0
    await edge(rx_valid=Force(1),rx_data=Force(0x26))
    assert not int(d.emg_valid.value) and int(d.accepted_count.value)==0
    cover("completion.serial_uart_boundary.reject_late", injection="parser byte/counter preset")
    await edge(rx_valid=Release(),rx_data=Release())
    await edge(timeout_error_count=0xfffffffe,protocol_error_count=0xfffffffe,
               frame_st=1,gap_count=99999,rx_valid=Force(0))
    await edge(frame_st=1,gap_count=99999)
    assert int(d.timeout_error_count.value)==int(d.protocol_error_count.value)==0xffffffff
    cover("completion.serial_uart_boundary.saturation", injection="parser counter preset")
    await edge(rx_valid=Release())
