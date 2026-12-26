import cocotb
from coverage.functional_coverage import cover
from cocotb.clock import Clock
from cocotb.triggers import Timer,RisingEdge,ReadOnly

@cocotb.test()
async def wire_framing_checksum_timeout_baud(d):
    d.rst_n.value=0;d.uart_rx.value=1;d.dbg_valid.value=0;d.dbg_data.value=0
    cocotb.start_soon(Clock(d.sys_clk,20,unit='ns').start())
    seen=[]
    async def monitor():
        while True:
            await RisingEdge(d.sys_clk);await ReadOnly()
            if int(d.emg_valid.value):seen.append(int(d.emg_sample.value))
    cocotb.start_soon(monitor())
    await Timer(200,unit='ns');d.rst_n.value=1
    async def byte(v,bit=8680,stop=1):
        d.uart_rx.value=0;await Timer(bit,unit='ns')
        for i in range(8):d.uart_rx.value=(v>>i)&1;await Timer(bit,unit='ns')
        d.uart_rx.value=stop;await Timer(bit,unit='ns')
        d.uart_rx.value=1;await Timer(bit,unit='ns')
    async def frame(v,bit=8680,wrong=False):
        for b in (0xaa,v>>8,v&255,((v>>8)^(v&255))^int(wrong)):await byte(b,bit)
    expected=[]
    for bit in (8506,8680,8854):
        for v in (0x8000,0xffff,0,0x7fff,0xaaaa,0xaa55):
            await frame(v,bit);expected.append(v)
            assert seen==expected
            cover(f"completion.serial_uart.bit_ns.{bit}")
            cover(f"completion.serial_uart.value.{v}")
    assert seen==expected
    await frame(0x5555,wrong=True)
    assert int(d.checksum_error_count.value)==1 and seen==expected
    cover("completion.serial_uart.bad_checksum")
    await byte(0xaa);await byte(0x33,stop=0)
    await byte(0x66);await byte(0x55) # damaged transaction tail cannot commit
    assert int(d.framing_error_count.value)==1 and seen==expected
    cover("completion.serial_uart.framing_reject_tail")
    await byte(0xaa);await byte(0x12)
    await Timer(2100000,unit='ns')
    await byte(0x34);await byte(0x26)
    assert int(d.timeout_error_count.value)==1 and seen==expected
    cover("completion.serial_uart.missing_byte_timeout")
    # Start glitch is not a byte.
    d.uart_rx.value=0;await Timer(1000,unit='ns');d.uart_rx.value=1;await Timer(9000,unit='ns')
    await frame(0x1234);expected.append(0x1234)
    assert seen==expected and int(d.accepted_count.value)==len(expected)
    assert int(d.protocol_error_count.value)==3
    cover("completion.serial_uart.start_glitch_recovery")
