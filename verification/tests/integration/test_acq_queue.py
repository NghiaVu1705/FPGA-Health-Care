"""Target 4096/2048 queue; scoreboard uses pre-edge acceptance, never pop as valid."""
import random
import cocotb
from coverage.functional_coverage import cover
from cocotb.triggers import Timer

@cocotb.test()
async def complete_frame_registered_read_scoreboard(d):
    rng = random.Random(9401)
    d.clk.value=0;d.rst_n.value=0;d.flush.value=0;d.sample_valid.value=0
    d.sample_in.value=0;d.acquisition_timestamp.value=0;d.reserve.value=0;d.ready.value=0
    async def tick(**values):
        d.clk.value=0
        for k,v in values.items():getattr(d,k).value=v
        await Timer(5,unit='ns')
        pre = {k:int(getattr(d,k).value) for k in ('valid','data','queue_accept','occupancy','frame_ready')}
        d.clk.value=1
        await Timer(5,unit='ns')
        return pre
    async def preset_counter(name, value):
        # Deposit into the actual queue register, not a top-level output mirror.
        # Read back both the register and its public output before any clock edge.
        d.clk.value=0
        getattr(d.u_queue,name).value=value
        await Timer(1,unit='ns')
        assert int(getattr(d.u_queue,name).value)==value, (name,"register preset failed")
        assert int(getattr(d,name).value)==value, (name,"counter output disagrees")
    await tick();await tick(rst_n=1)
    expected=[]
    for i in range(2047):
        v=(i*73+0x1537)&65535;expected.append(v)
        pre=await tick(sample_valid=1,sample_in=v,acquisition_timestamp=i)
        assert pre['queue_accept'] and not pre['valid'] and not pre['frame_ready']
    for _ in range(50):
        await tick(sample_valid=0,reserve=1,ready=1)
        assert int(d.occupancy.value)==2047 and not int(d.valid.value)
    cover("completion.acq_queue.incomplete_no_pop", samples=2047)
    expected.append(0xe15a)
    await tick(sample_valid=1,sample_in=expected[-1],acquisition_timestamp=98765,reserve=0)
    assert int(d.frame_ready.value) and int(d.frame_timestamp.value)==98765
    cover("completion.acq_queue.last_acquisition_tag")
    await tick(sample_valid=0,reserve=1,ready=0)
    seen=[];held=None;directed_stalls={}
    for i in range(10000):
        ready=int(rng.random()>.3)
        if len(seen) in (0,1,63,64,2046,2047) and directed_stalls.get(len(seen),0)<3:
            directed_stalls[len(seen)]=directed_stalls.get(len(seen),0)+1;ready=0
        pre=await tick(reserve=0,ready=ready)
        if held is not None: assert pre['valid'] and pre['data']==held
        held=pre['data'] if pre['valid'] and not ready else None
        if pre['valid'] and ready:seen.append(pre['data'])
        if len(seen)==2048:break
    assert seen==expected and int(d.occupancy.value)==0 and not int(d.reserved.value)
    cover("completion.acq_queue.full_frame_scoreboard", samples=2048)
    for boundary in (0,1,63,64,2046,2047):
        assert directed_stalls[boundary]==3
        cover(f"completion.acq_queue.held_boundary.{boundary}")
    # Wrap and simultaneous producer/consumer; next complete frame retained.
    expected=[]
    for i in range(4096):
        v=(i*193+0xaaa1)&65535;expected.append(v)
        await tick(sample_valid=1,sample_in=v,acquisition_timestamp=i,ready=0)
    await tick(sample_valid=0)
    assert int(d.high_water.value)==4096
    cover("completion.acq_queue.target_capacity", high_water=4096)
    for frame in range(2):
        assert int(d.frame_timestamp.value)==2047+frame*2048
        await tick(sample_valid=0,reserve=1,ready=0)
        seen=[]
        while len(seen)<2048:
            pre=await tick(reserve=0,ready=1)
            if pre['valid']:seen.append(pre['data'])
        assert seen==expected[frame*2048:(frame+1)*2048]
    cover("completion.acq_queue.wrap_two_frames", samples=4096)
    # Full simultaneous read/write rejects new and flushes epoch, no stale valid.
    for i in range(4096):await tick(sample_valid=1,sample_in=i,ready=0)
    await tick(sample_valid=0,reserve=1)
    epoch=int(d.epoch.value)
    await tick(reserve=0,sample_valid=1,ready=1,sample_in=0xffff)
    assert int(d.overflow_error.value)==1 and int(d.drop_count.value)==1
    assert int(d.epoch.value)==epoch+1 and int(d.occupancy.value)==0 and not int(d.valid.value)
    assert int(d.flushed_samples.value)==4096
    cover("completion.acq_queue.full_read_write_drop_epoch", flushed=4096)
    # Explicit flush; subsequent full frame cannot splice old data.
    await tick(sample_valid=0,flush=1)
    await tick(flush=0)
    for i in range(2048):await tick(sample_valid=1,sample_in=65535-i,ready=0)
    await tick(sample_valid=0,reserve=1)
    seen=[]
    while len(seen)<2048:
        pre=await tick(reserve=0,ready=1)
        if pre['valid']:seen.append(pre['data'])
    assert seen==[65535-i for i in range(2048)]
    assert int(d.accepted_count.value)==12288
    assert int(d.overflow_error.value)==1

    cover("completion.acq_queue.flush_recovery_accounting", accepted=12288)
    # Account saturation with documented unit-only presets; target counters are 32 bits.
    await preset_counter("accepted_count",0xfffffffe)
    await tick(sample_valid=1,sample_in=1)
    await tick(sample_valid=1,sample_in=2)
    await tick(sample_valid=1,sample_in=3)
    assert int(d.accepted_count.value)==0xffffffff
    cover("completion.acq_queue.accepted_saturation", injection="counter preset")
    await preset_counter("flush_count",0xfffffffe)
    await tick(sample_valid=0,flush=1)
    await tick(flush=0)
    await tick(flush=1)
    assert int(d.flush_count.value)==0xffffffff
    cover("completion.acq_queue.flush_saturation", injection="counter preset")
