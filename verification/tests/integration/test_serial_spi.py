import cocotb
from coverage.functional_coverage import cover
from cocotb.clock import Clock
from cocotb.triggers import Timer, RisingEdge, ReadOnly

@cocotb.test()
async def exact_cs_types_lengths_phase(d):
    d.rst_n.value=0;d.spi_sck.value=0;d.spi_cs_n.value=1;d.spi_mosi.value=0
    cocotb.start_soon(Clock(d.sys_clk,20,unit='ns').start())
    seen=[]
    async def monitor():
        while True:
            await RisingEdge(d.sys_clk);await ReadOnly()
            if int(d.rx_valid.value):seen.append((int(d.channel.value),int(d.rx_data.value)))
    cocotb.start_soon(monitor())
    await Timer(200,unit='ns');d.rst_n.value=1
    good=bad=0
    async def frame(word,bits=16,half=500,phase=0):
        await Timer(200+phase,unit='ns');d.spi_cs_n.value=0
        await Timer(half,unit='ns')
        before=len(seen)
        for i in range(bits):
            d.spi_mosi.value=(word >> (15-i%16))&1
            await Timer(half,unit='ns');d.spi_sck.value=1
            await Timer(half,unit='ns');d.spi_sck.value=0
        assert len(seen)==before, 'must defer commit until CS end'
        await Timer(half,unit='ns');d.spi_cs_n.value=1
        await Timer(200,unit='ns')
    for half in (500,1000,5000):
        for phase in (0,5,10,15):
            for typ in (0,8):
                for adc in (0,2047,2048,4095):
                    await frame((typ<<12)|adc,half=half,phase=phase)
                    good+=1
                    assert len(seen)==good and seen[-1]==(typ>>3,(adc-2048)&65535)
                    cover(f"completion.serial_spi.type.{typ}")
                    cover(f"completion.serial_spi.adc.{adc}")
                    cover(f"completion.serial_spi.half_ns.{half}")
                    cover(f"completion.serial_spi.phase_ns.{phase}")
    for typ in range(16):
        if typ not in (0,8):
            await frame((typ<<12)|0x123);bad+=1
            assert len(seen)==good and int(d.protocol_error_count.value)==bad
            cover(f"completion.serial_spi.invalid_type.{typ}")
    for n in (0,1,7,15,17,32):
        await frame(0x8555,bits=n);bad+=1
        assert len(seen)==good and int(d.protocol_error_count.value)==bad
        cover(f"completion.serial_spi.invalid_length.{n}")
    assert len(seen)==good and int(d.accepted_count.value)==good
    assert int(d.protocol_error_count.value)==bad
    # Test-only direct counter preset checks saturation without 2^32 frames.
    d.protocol_error_count.value=0xfffffffe
    await frame(0x1234);await frame(0x1234);await frame(0x1234)
    assert int(d.protocol_error_count.value)==0xffffffff
    cover("completion.serial_spi.error_saturation", injection="counter preset")
    await frame(0x8000)
    assert len(seen)==good+1 and seen[-1]==(1,0xf800)
    cover("completion.serial_spi.recovery")
