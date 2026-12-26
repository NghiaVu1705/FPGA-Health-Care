"""T-ACQ-03 actual queues/core, idle-cycle compression, timed DSP abstraction.
20 frames/modality at 256/500/1000Hz ±10% periods, no catch-up bursts.
Absolute virtual times are 50MHz cycles. Only quiescent ST_IDLE cycles skip;
active acquisition/load/drain/inference clocks and asynchronous arrivals retain
real cycle distances. Scope is a control service proof for the declared model.
"""
import cocotb,random,os,json,math
from coverage.functional_coverage import cover
from pathlib import Path
from cocotb.clock import Clock
from cocotb.triggers import Timer,RisingEdge,FallingEdge,ReadOnly
from tests.integration.test_acq_core import setup,step

@cocotb.test()
async def twenty_frames_nominal_jitter_service_envelope(d):
    await setup(d)
    await step(d,ddr_calib_ok=1,spo2_valid=1,temp_valid=1)
    rng=random.Random(int(os.environ.get('COCOTB_RANDOM_SEED','1')))
    rates=(256,500,1000);period=[50_000_000/r for r in rates]
    produced=[0]*3;consumed=[0]*3;commits=[0]*3
    arrivals=[round(p*rng.uniform(.9,1.1)) for p in period]
    offset=0;virtual=int(d.cycle_count.value)
    ready_at={};reserved_at={};last_pop={};traces=[];active=None;old_ready=0
    reservation_order=[];result_order=[]
    async def ready_monitor(ch):
        while True:
            await RisingEdge(d.queues[ch].q.frame_ready);await ReadOnly()
            ready_at[ch]=int(d.cycle_count.value)+offset
    async def reserve_monitor():
        nonlocal active
        while True:
            await RisingEdge(d.u_core.prefetch_start);await ReadOnly()
            ch=int(d.u_core.active_channel.value)
            assert active is None
            active=ch;reserved_at[ch]=int(d.cycle_count.value)+offset-1
            reservation_order.append(ch)
    async def sample_monitor():
        while True:
            await RisingEdge(d.sample_fire_seen);await ReadOnly()
            while int(d.sample_fire_seen.value):
                ch=int(d.channel_seen.value)
                assert int(d.sample_seen.value)==(consumed[ch]+ch*17001)&65535
                consumed[ch]+=1;last_pop[ch]=int(d.cycle_count.value)+offset
                await RisingEdge(d.sys_clk);await ReadOnly()
    async def result_monitor():
        nonlocal active
        while True:
            await RisingEdge(d.result_valid);await ReadOnly()
            cyc=int(d.cycle_count.value)+offset
            ch=int(d.result_channel.value);commits[ch]+=1;result_order.append(ch)
            assert ch==active and consumed[ch]==commits[ch]*2048
            traces.append({'ch':ch,'frame':commits[ch]-1,'ready':ready_at[ch],
                'reserve':reserved_at[ch],'last_pop':last_pop[ch],'commit':cyc})
            assert cyc-reserved_at[ch]<=95000
            active=None
            if len(traces)%10==0:d._log.info('control frames=%s virtual_seconds=%.3f',commits,cyc/50e6)
    for ch in range(3):cocotb.start_soon(ready_monitor(ch))
    cocotb.start_soon(reserve_monitor());cocotb.start_soon(sample_monitor());cocotb.start_soon(result_monitor())
    # Event driver advances only to next arrival; active sections use all clocks.
    while min(commits)<20:
        await FallingEdge(d.sys_clk)
        virtual=int(d.cycle_count.value)+offset
        next_event=min(arrivals)
        if next_event==math.inf:
            advance=100000
        else:advance=max(0,int(next_event-virtual))
        idle=(int(d.u_core.state.value)==6 and int(d.frame_ready.value)==0 and not int(d.u_core.prefetch_busy.value))
        if idle and advance>1:
            offset+=advance-1
            advance=1
        if advance:
            await Timer(advance*20,unit='ns')
        virtual=int(d.cycle_count.value)+offset
        mask=0;words=0
        for ch in range(3):
            if arrivals[ch]<=virtual:
                mask|=1<<ch;words|=((produced[ch]+ch*17001)&65535)<<(16*ch)
                produced[ch]+=1
                if produced[ch]==20*2048:arrivals[ch]=math.inf
                else:arrivals[ch]+=round(period[ch]*rng.uniform(.9,1.1))
        d.sample_valid.value=mask;d.samples.value=words
        d.timestamp_now.value=(virtual//50000)&0xffffffff
        await RisingEdge(d.sys_clk);await Timer(1,unit='ns')
        await FallingEdge(d.sys_clk);d.sample_valid.value=0
        if len(traces)>60:raise AssertionError('duplicate frame')
    assert produced==consumed==[40960]*3 and commits==[20]*3
    high=[int(d.queues[ch].q.high_water.value) for ch in range(3)]
    assert all(int(d.queues[ch].q.drop_count.value)==0 for ch in range(3))
    assert int(d.occupancies.value)==0 and not int(d.weight_prefetch_error.value)
    maxwait=max(t['reserve']-t['ready'] for t in traces)
    maxlast=max(t['last_pop']-t['ready'] for t in traces)
    # Worst supported scheduler wait 2 other transactions + active transaction.
    bound_cycles=3*95000+5000
    required=[2048+math.ceil((r/.9)*(bound_cycles/50e6))+1 for r in rates]
    assert all(x<=4096 for x in required)
    assert maxlast<=bound_cycles and max(high)<=max(required)
    for ch in range(3):
        cover(f"completion.acq_control.twenty_frames.{ch}", samples=consumed[ch], high_water=high[ch])
    cover("completion.acq_control.service_envelope", ready_to_lastpop=maxlast, bound_cycles=bound_cycles)
    Path(os.environ['RUN_ROOT'],'acq_control_metrics.json').write_text(json.dumps({
        'profile':'SIMULATION_ONLY idle-compressed 50MHz control',
        'frames':commits,'samples':consumed,'rates':rates,'period_jitter':[-.1,.1],
        'real_core_measured_transaction_cycles':305000,'abstract_transaction_bound':95000,
        'load_cycles':35000,'real_measured_load_cycles':35000,'inference_cycles':47798,
        'high_water':high,'capacity_required':required,'max_ready_to_reserve':maxwait,
        'max_ready_to_lastpop':maxlast,'virtual_last_cycle':virtual,'traces':traces},indent=2))

@cocotb.test()
async def readiness_masks_and_simultaneous_fairness(d):
    await setup(d)
    # Every readiness mask for all three RR priorities. rr_next is a declared
    # unit state preset; readiness still derives only from 2048 real queued samples.
    observed=[]
    async def commits_monitor():
        while True:
            await RisingEdge(d.result_valid);await ReadOnly()
            observed.append(int(d.result_channel.value))
    cocotb.start_soon(commits_monitor())
    for priority in range(3):
        for mask in range(8):
            await step(d,rst_n=0,sample_valid=0,ddr_calib_ok=0)
            await step(d,rst_n=1)
            for i in range(2048):await step(d,sample_valid=mask,samples=i|(i<<16)|(i<<32))
            await step(d,sample_valid=0)
            assert int(d.frame_ready.value)==mask
            assert int(d.read_commands.value)==0
            await FallingEdge(d.sys_clk)
            d.u_core.rr_next.value=priority
            start=len(observed)
            await step(d,ddr_calib_ok=1)
            expected=[(priority+i)%3 for i in range(3) if mask&(1<<((priority+i)%3))]
            if mask:
                popcnt = bin(mask).count("1")
                assert int(d.u_core.active_channel.value)==expected[0]
                assert int(d.u_core.state.value)==0
                await Timer(95000*popcnt*20,unit='ns')
                assert observed[start:]==expected
                assert int(d.read_commands.value)==1024*popcnt
            else:
                await Timer(2000,unit='ns')
                assert int(d.read_commands.value)==0
            cover(f"completion.acq_control.rr_mask.{priority}.{mask}", committed=observed[start:])
    d._log.info('All 24 readiness-mask/RR-priority combinations PASS')
