"""Actual parameter instances DEPTH2/4/8,FRAME2; target is checked separately."""
import cocotb
from cocotb.triggers import Timer
from coverage.functional_coverage import cover

@cocotb.test()
async def depths_simultaneous_and_pending_held_last_reset(d):
    d.clk.value=0;d.rst_n.value=0;d.flush.value=0;d.sample_valid.value=0
    d.sample_in.value=0;d.acquisition_timestamp.value=0;d.reserve.value=0;d.ready.value=0;d.select_queue.value=0
    async def tick(**values):
        d.clk.value=0
        for k,v in values.items():getattr(d,k).value=v
        await Timer(5,unit='ns')
        pre={k:int(getattr(d,k).value) for k in ('valid','data','queue_accept','occupancy')}
        d.clk.value=1;await Timer(5,unit='ns');return pre
    async def reset():
        await tick(rst_n=0,sample_valid=0,reserve=0,ready=0)
        assert int(d.occupancy.value)==0 and int(d.accepted_count.value)==0
        assert not int(d.valid.value) and not int(d.reserved.value)
        await tick(rst_n=1)
    async def fill(a):
        await tick(sample_valid=1,sample_in=a,acquisition_timestamp=100)
        assert int(d.occupancy.value)==1 and not int(d.frame_ready.value)
        await tick(sample_valid=1,sample_in=a+1,acquisition_timestamp=101)
        await tick(sample_valid=0)
        assert int(d.frame_timestamp.value)==101 and int(d.frame_ready.value)
        await tick(sample_valid=0,reserve=1,ready=0)
    async def drain():
        seen=[]
        for _ in range(8):
            p=await tick(sample_valid=0,reserve=0,ready=1)
            if p['valid']:seen.append(p['data'])
            if len(seen)==2:return seen
        raise AssertionError('missing full frame')
    for idx,depth in enumerate((2,4,8)):
        d.select_queue.value=idx;await reset()
        for turn in range(6):
            a=100+turn*4;await fill(a)
            await tick(reserve=0,ready=0)
            assert int(d.valid.value) and int(d.data.value)==a
            for _ in range(3):
                p=await tick(ready=0)
                assert p['valid'] and p['data']==a
            p=await tick(ready=1);assert p['valid'] and p['data']==a
            assert int(d.occupancy.value)==1
            # True non-full simultaneous read/write accepts both; held Q still
            # denotes the old last sample, never the same-edge new write.
            p=await tick(sample_valid=1,sample_in=a+2,ready=1,acquisition_timestamp=102)
            assert p['valid'] and p['data']==a+1 and p['queue_accept']
            assert int(d.occupancy.value)==1 and not int(d.reserved.value)
            await tick(sample_valid=1,sample_in=a+3,ready=0,acquisition_timestamp=103)
            await tick(sample_valid=0)
            assert int(d.frame_timestamp.value)==103
            await tick(sample_valid=0,reserve=1)
            assert await drain()==[a+2,a+3]
            assert int(d.occupancy.value)==0
        cover(f'completion.acq_queue_corners.depth.{depth}',frames=12,simultaneous_push_pop=True)
        for cut in ('pending','held','last_sample'):
            await reset();await fill(200)
            q=d.queues[idx].q
            if cut=='pending':
                assert int(q.pop_request.value) and not int(d.valid.value)
            else:
                await tick(reserve=0,ready=0)
                assert int(d.valid.value) and int(d.data.value)==200
                if cut=='last_sample':
                    await tick(ready=1)
                    assert int(d.valid.value) and int(d.data.value)==201
            await reset()
            for _ in range(3):
                await tick(ready=1)
                assert not int(d.valid.value)
            await fill(300)
            assert await drain()==[300,301] and int(d.occupancy.value)==0
            cover(f'completion.acq_queue_corners.reset.{depth}.{cut}')
