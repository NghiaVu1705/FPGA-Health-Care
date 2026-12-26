"""UART reset mid-byte for every frame byte, seeded signed samples and noise."""
import os,random
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import Timer,RisingEdge,ReadOnly
from coverage.functional_coverage import cover

@cocotb.test()
async def reset_each_byte_noise_and_random_signed(d):
    d.rst_n.value=0;d.uart_rx.value=1;d.dbg_valid.value=0;d.dbg_data.value=0
    cocotb.start_soon(Clock(d.sys_clk,20,unit='ns').start())
    seen=[]
    async def monitor():
        while True:
            await RisingEdge(d.sys_clk);await ReadOnly()
            if int(d.emg_valid.value):seen.append(int(d.emg_sample.value))
    cocotb.start_soon(monitor());await Timer(200,unit='ns');d.rst_n.value=1
    async def byte(v,reset=False):
        bit=8680;d.uart_rx.value=0;await Timer(bit,unit='ns')
        for i in range(8):
            d.uart_rx.value=(v>>i)&1
            if reset and i==3:
                await Timer(bit//2,unit='ns');d.rst_n.value=0
                d.uart_rx.value=1;await Timer(bit*2,unit='ns')
                d.rst_n.value=1;await Timer(bit*2,unit='ns');return
            await Timer(bit,unit='ns')
        d.uart_rx.value=1;await Timer(bit*2,unit='ns')
    async def frame(v):
        for b in (0xaa,v>>8,v&255,(v>>8)^(v&255)):await byte(b)
    packet=(0xaa,0x12,0x56,0x44)
    for pos in range(4):
        before=len(seen)
        for i,b in enumerate(packet):await byte(b,reset=i==pos)
        assert len(seen)==before and int(d.accepted_count.value)==0
        await frame(0x1234)
        assert seen[before:]==[0x1234] and int(d.accepted_count.value)==1
        cover(f'completion.serial_uart_corners.reset_byte.{pos}')
    rng=random.Random(int(os.environ.get('COCOTB_RANDOM_SEED','1')))
    before=len(seen)
    for _ in range(64):
        b=rng.randrange(255)
        if b>=0xaa:b+=1
        await byte(b)
    assert len(seen)==before
    expected=[]
    for _ in range(64):
        v=rng.randrange(65536);await frame(v);expected.append(v)
        assert seen[before:]==expected
    cover('completion.serial_uart_corners.seeded_signed_noise',samples=64,noise_bytes=64)
