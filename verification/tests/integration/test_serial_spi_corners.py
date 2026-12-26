"""Physical-wire random payloads and reset at every bit position; no RTL force."""
import os,random
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import Timer,RisingEdge,ReadOnly
from coverage.functional_coverage import cover

@cocotb.test()
async def seeded_random_and_reset_each_bit(d):
    d.rst_n.value=0;d.spi_sck.value=0;d.spi_cs_n.value=1;d.spi_mosi.value=0
    cocotb.start_soon(Clock(d.sys_clk,20,unit='ns').start())
    seen=[]
    async def monitor():
        while True:
            await RisingEdge(d.sys_clk);await ReadOnly()
            if int(d.rx_valid.value):seen.append((int(d.channel.value),int(d.rx_data.value)))
    cocotb.start_soon(monitor())
    await Timer(200,unit='ns');d.rst_n.value=1
    async def frame(word,cut=None,half=500,phase=0):
        await Timer(200+phase,unit='ns');d.spi_cs_n.value=0;await Timer(half,unit='ns')
        for i in range(16):
            d.spi_mosi.value=(word>>(15-i))&1;await Timer(half,unit='ns')
            d.spi_sck.value=1;await Timer(half//2,unit='ns')
            if cut==i:d.rst_n.value=0
            await Timer(half-half//2,unit='ns');d.spi_sck.value=0
            if cut==i:
                await Timer(200,unit='ns');d.rst_n.value=1;await Timer(200,unit='ns')
        await Timer(half,unit='ns');d.spi_cs_n.value=1;await Timer(200,unit='ns')
    rng=random.Random(int(os.environ.get('COCOTB_RANDOM_SEED','1')))
    expected=[]
    for i in range(128):
        typ=rng.choice((0,8));adc=rng.randrange(4096)
        await frame((typ<<12)|adc,half=rng.choice((500,1000,5000)),phase=rng.choice((0,5,10,15)))
        expected.append((typ>>3,(adc-2048)&65535))
        assert seen==expected
    assert int(d.accepted_count.value)==128 and int(d.protocol_error_count.value)==0
    cover('completion.serial_spi_corners.seeded_random',frames=128)
    for bit in range(16):
        before=len(seen)
        await frame(0x8123,cut=bit)
        assert len(seen)==before and int(d.accepted_count.value)==0
        assert not int(d.rx_valid.value)
        await frame(0x0456)
        assert seen[before:]==[(0,(0x456-2048)&65535)]
        assert int(d.accepted_count.value)==1
        cover(f'completion.serial_spi_corners.reset_bit.{bit}')
