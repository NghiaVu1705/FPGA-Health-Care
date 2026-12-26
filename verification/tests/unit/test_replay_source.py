"""Actual 50 MHz rate generator, synchronous-ROM ordering and cancellation."""
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, FallingEdge, Timer


def word(address):
    return (0xA800 | (address & 2047)) ^ 0x1357

async def reset(dut):
    dut.enable.value=0; dut.flush.value=0; dut.rst_n.value=0
    await Timer(45, unit="ns")
    await FallingEdge(dut.clk)
    dut.rst_n.value=1
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.enable.value=1

@cocotb.test()
async def nominal_rates_have_exact_fractional_cadence(dut):
    cocotb.start_soon(Clock(dut.clk,20,unit="ns").start())
    await reset(dut)
    # Sparse check at independently computed event edges: no DUT phase/counter oracle.
    events={}
    for ch,rate in enumerate((256,500,1000)):
        for sample in range(1,rate+1):
            cycle=(sample*50_000_000+rate-1)//rate
            events.setdefault(cycle,[]).append((ch,sample-1))
    edge=0
    # enable was driven at a falling edge; next rising edge is cycle 1.
    await Timer(10,unit="ns")
    await Timer(1,unit="ns")
    edge=1
    seen=[0,0,0]
    for cycle,checks in sorted(events.items()):
        await Timer((cycle-edge)*20,unit="ns")
        edge=cycle
        mask=int(dut.valid.value); payload=int(dut.data.value)
        for ch,index in checks:
            assert (mask>>ch)&1, (cycle,ch,index,mask)
            assert (payload>>(ch*16))&65535 == word(index), (ch,index)
            seen[ch]+=1
        # At this edge the other nominal channels must not emit unless their
        # independent rational event schedule contains the same cycle.
        expected=sum(1<<ch for ch,_ in checks)
        assert mask&7 == expected, (cycle,mask,expected)
        await Timer(20,unit="ns"); edge+=1
        assert int(dut.valid.value)&7 == 0
    assert seen==[256,500,1000]
    dut._log.info("PASS 50MHz / 1 second: EEG256 ECG500 EMG1000, exact ceil(n*50M/rate) cadence and ROM words")

@cocotb.test()
async def address_wrap_flush_disable_and_reset_restart_at_zero(dut):
    cocotb.start_soon(Clock(dut.clk,20,unit="ns").start())
    await reset(dut)
    for campaign in range(4):
        # Fast instance is a declared parameter boundary (CLOCK_HZ/4), sharing
        # the exact RTL with the three nominal instances. Check every edge.
        for cycle in range(1,4*4100+1):
            await RisingEdge(dut.clk); await Timer(1,unit="ns")
            valid=(int(dut.valid.value)>>3)&1
            assert valid == int(cycle%4==0), (campaign,cycle,valid)
            if valid:
                index=cycle//4-1
                assert (int(dut.data.value)>>48)&65535 == word(index)
                assert (int(dut.address.value)>>33)&2047 == (index+1)&2047
        await FallingEdge(dut.clk)
        if campaign==0: dut.flush.value=1
        elif campaign==1: dut.enable.value=0
        else: dut.rst_n.value=0
        for _ in range(7):
            await RisingEdge(dut.clk); await Timer(1,unit="ns")
            assert int(dut.valid.value)==0
            assert int(dut.address.value)==0
        await FallingEdge(dut.clk)
        dut.flush.value=0; dut.enable.value=1; dut.rst_n.value=1
