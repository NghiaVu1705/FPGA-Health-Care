import os
import random
import cocotb
from cocotb.triggers import Timer
from coverage.functional_coverage import cover

async def step(d, **values):
    for name,value in values.items():getattr(d,name).value=value
    await Timer(5,unit='ns')
    names=('ddr_cmd_en','ddr_cmd','ddr_addr','cache_wr_en','cache_wr_addr','cache_wr_data','done','error')
    b={n:int(getattr(d,n).value) for n in names}
    d.sys_clk.value=1;await Timer(5,unit='ns');d.sys_clk.value=0;await Timer(1,unit='ns')
    return b
async def reset(d):
    d.sys_clk.value=0
    await step(d,rst_n=0,start=0,base_addr=0,ddr_cmd_ready=0,ddr_rd_data=0,ddr_rd_data_valid=0,ddr_rd_data_end=0)
    await step(d,rst_n=1)
def byte(addr):return ((addr*37)^(addr>>5)^(addr>>12)^0xA7)&255
def word(addr):return int.from_bytes(bytes(byte(addr+i) for i in range(32)),'little')

@cocotb.test()
async def complete_tile_latched_base_and_latency(d):
    rng=random.Random(int(os.getenv('COCOTB_RANDOM_SEED','1')))
    for base in (0,32,64,0x1000,0x2000,0x1ffe0):
        await reset(d);await step(d,start=1,base_addr=base)
        pending=None;cmds=[];writes=[];held=None
        for cycle in range(60000):
            cr=int(cycle%4!=0)
            valid=pending is not None and cycle==pending[0]
            b=await step(d,start=0,base_addr=0x8000,ddr_cmd_ready=cr,ddr_rd_data_valid=valid,ddr_rd_data_end=valid,ddr_rd_data=word(pending[1]) if valid else 0)
            if valid:pending=None
            if held is not None:assert b['ddr_cmd_en'] and b['ddr_addr']==held
            held=b['ddr_addr'] if b['ddr_cmd_en'] and not cr else None
            if b['ddr_cmd_en'] and cr:
                assert pending is None and b['ddr_cmd']==1
                cmds.append(b['ddr_addr']);pending=(cycle+rng.randrange(1,7),b['ddr_addr'])
            if b['cache_wr_en']:writes.append((b['cache_wr_addr'],b['cache_wr_data']))
            assert not b['error']
            if b['done']:break
        else:assert False,'no completion'
        assert cmds==[base+32*i for i in range(1024)]
        assert writes==[(i,byte(base+i)) for i in range(32768)]
        cover(f'completion.ddr_prefetch.base.{base}', bytes_compared=32768)

@cocotb.test()
async def framing_timeout_late_response_quarantine(d):
    for fault in ('missing_end','extra','command_timeout','response_timeout','unsolicited'):
        await reset(d)
        if fault!='unsolicited':await step(d,start=1,base_addr=0x1000)
        for cycle in range(70):
            valid=(fault=='unsolicited' and cycle==0) or (fault=='missing_end' and cycle==3) or (fault=='extra' and cycle in (3,5))
            b=await step(d,start=0,ddr_cmd_ready=fault!='command_timeout',ddr_rd_data_valid=valid,ddr_rd_data_end=fault!='missing_end',ddr_rd_data=word(0x1000))
            if b['error']:break
        assert int(d.error.value) and not int(d.done.value)
        for _ in range(40):
            b=await step(d,start=1,base_addr=0x2000,ddr_cmd_ready=1,ddr_rd_data_valid=1,ddr_rd_data_end=1)
            assert b['error'] and not b['cache_wr_en'] and not b['ddr_cmd_en'] and not b['done']
        cover(f'completion.ddr_prefetch.quarantine.{fault}')

@cocotb.test()
async def response_deadline_and_address_rejection(d):
    for stalls in (14,15,16):
        await reset(d);await step(d,start=1,base_addr=0)
        await step(d,start=0,ddr_cmd_ready=1)
        for _ in range(stalls):await step(d,ddr_rd_data_valid=0)
        await step(d,ddr_rd_data_valid=1,ddr_rd_data_end=1,ddr_rd_data=word(0))
        assert int(d.error.value)==(stalls==16)
    for addr in (1,0x1fffffe0):
        await reset(d);await step(d,start=1,base_addr=addr)
        assert int(d.error.value) and not int(d.ddr_cmd_en.value)

    cover('completion.ddr_prefetch.deadline_and_alignment')
