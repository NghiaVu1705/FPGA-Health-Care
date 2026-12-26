import os
import random
from collections import deque
import cocotb
from cocotb.triggers import Timer
from coverage.functional_coverage import cover

async def step(d, **values):
    for name,value in values.items(): getattr(d,name).value=value
    await Timer(5,unit='ns')
    names=('stream_ready','ddr_cmd_en','ddr_cmd','ddr_addr','ddr_wr_data_en','ddr_wr_data','ddr_wr_data_end','ddr_wr_data_mask','done','error')
    before={n:int(getattr(d,n).value) for n in names}
    d.sys_clk.value=1
    await Timer(5,unit='ns')
    d.sys_clk.value=0
    await Timer(1,unit='ns')
    return before

async def reset(d):
    d.sys_clk.value=0
    await step(d,rst_n=0,start=0,base_addr=0,byte_count=0,stream_data=0,stream_valid=0,ddr_cmd_ready=0,ddr_wr_data_rdy=0)
    await step(d,rst_n=1)

@cocotb.test()
async def independent_acceptance_and_masked_memory(d):
    rng=random.Random(int(os.getenv('COCOTB_RANDOM_SEED','1')))
    directed_lengths=(0,1,2,31,32,33,63,64,511,512)
    patterns=('always_ready','alternating','offset_periodic','ready_drop','independent_random')
    cases=[(length,pattern,False) for pattern in patterns for length in directed_lengths]
    cases += [(rng.randrange(513),'independent_random',True) for _ in range(8)]
    random_checked=0
    for length,pattern,is_random_length in cases:
        await reset(d)
        base=0x2000
        payload=bytes(rng.randrange(256) for _ in range(length))
        memory=bytearray([0xA9]*608)
        cmds,data=deque(),deque();accepted=[];sent=0;done=False
        await step(d,start=1,base_addr=base,byte_count=length)
        cmd_stalled=data_stalled=None
        command_gap=data_gap=0
        for cycle in range(15000):
            if pattern=='always_ready':cr=dr=1
            elif pattern=='alternating':cr=int(cycle%2==0);dr=int(cycle%2==1)
            elif pattern=='offset_periodic':cr=int(cycle%7 in (0,2,4));dr=int(cycle%9 in (1,3,5,7))
            elif pattern=='ready_drop':cr=dr=int(cycle%5==0)
            else:
                # Separate PRNG decisions, each channel bounded to at most7
                # consecutive low edges, safely inside TIMEOUT_CYCLES16.
                cr=1 if command_gap>=7 else rng.getrandbits(1)
                dr=1 if data_gap>=7 else rng.getrandbits(1)
            command_gap=0 if cr else command_gap+1
            data_gap=0 if dr else data_gap+1
            b=await step(d,start=0,stream_valid=int(sent<length),stream_data=payload[sent] if sent<length else 0,ddr_cmd_ready=cr,ddr_wr_data_rdy=dr)
            if sent<length and b['stream_ready']:sent+=1
            if cmd_stalled is not None:assert (b['ddr_cmd_en'],b['ddr_addr'])==(1,cmd_stalled)
            if data_stalled is not None:assert (b['ddr_wr_data_en'],b['ddr_wr_data'],b['ddr_wr_data_mask'],b['ddr_wr_data_end'])==(1,*data_stalled)
            cmd_stalled=b['ddr_addr'] if b['ddr_cmd_en'] and not cr else None
            data_stalled=(b['ddr_wr_data'],b['ddr_wr_data_mask'],b['ddr_wr_data_end']) if b['ddr_wr_data_en'] and not dr else None
            if b['ddr_cmd_en'] and cr:
                assert b['ddr_cmd']==0
                cmds.append(b['ddr_addr']);accepted.append(b['ddr_addr'])
            if b['ddr_wr_data_en'] and dr:
                assert b['ddr_wr_data_end']==1
                data.append((b['ddr_wr_data'],b['ddr_wr_data_mask']))
            while cmds and data:
                addr=cmds.popleft();word,mask=data.popleft()
                for lane in range(32):
                    if not (mask>>lane)&1:memory[32+addr-base+lane]=(word>>(8*lane))&255
            assert not b['error']
            if b['done']:done=True;break
        assert done and sent==length and not cmds and not data
        assert accepted==list(range(base,base+length,32))
        assert memory[:32]==bytes([0xA9])*32
        assert memory[32:32+length]==payload
        assert memory[32+length:]==bytes([0xA9])*(608-32-length)
        if is_random_length:random_checked+=1
        else:cover(f'completion.ddr_writer.length.{length}', bytes_compared=length, guard_bytes=len(memory)-length)
        if length>0:cover(f'completion.ddr_writer.ready.{pattern}', length=length)
    assert random_checked==8
    cover('completion.ddr_writer.random_lengths', checked_cases=random_checked)
    cover('completion.ddr_writer.independent_stable_acceptance')

@cocotb.test()
async def watchdogs_and_sticky_partial_acceptance(d):
    for phase in ('stream','command','data'):
        await reset(d)
        await step(d,start=1,base_addr=0x1000,byte_count=1)
        for cycle in range(50):
            b=await step(d,start=0,stream_data=0x83,stream_valid=phase!='stream',ddr_cmd_ready=phase!='command',ddr_wr_data_rdy=phase!='data')
            if b['error']:break
        assert int(d.error.value)==1 and not int(d.done.value)
        for _ in range(8):
            b=await step(d,start=1,ddr_cmd_ready=1,ddr_wr_data_rdy=1)
            assert b['error'] and not b['done'] and not b['ddr_cmd_en'] and not b['ddr_wr_data_en']
        cover(f'completion.ddr_writer.timeout.{phase}')
    for addr,count in [(1,1),(0x1fffffe0,33)]:
        await reset(d);await step(d,start=1,base_addr=addr,byte_count=count)
        assert int(d.error.value)
        cover('completion.ddr_writer.address_reject')

@cocotb.test()
async def deadline_acceptance_wins_on_sixteenth_stall_edge(d):
    # N consecutive missed handshakes fault. Handshake on edge N wins.
    for phase in ('stream','command','data'):
        for stalls in (14,15,16):
            await reset(d)
            await step(d,start=1,base_addr=0x1000,byte_count=1)
            if phase!='stream':await step(d,start=0,stream_valid=1,stream_data=0x51)
            for _ in range(stalls):
                await step(d,start=0,stream_valid=0,ddr_cmd_ready=phase!='command',ddr_wr_data_rdy=phase!='data')
            await step(d,stream_valid=1,stream_data=0x51,ddr_cmd_ready=1,ddr_wr_data_rdy=1)
            if stalls==16:
                assert int(d.error.value) and not int(d.done.value)
            else:
                for _ in range(5):await step(d,stream_valid=0)
                assert not int(d.error.value), (phase,stalls)

    cover('completion.ddr_writer.deadline_matrix')
