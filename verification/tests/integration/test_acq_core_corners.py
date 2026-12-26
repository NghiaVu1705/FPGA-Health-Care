"""Full target2048 real-core incomplete channel and coordinated-reset corners."""
import cocotb
from cocotb.triggers import RisingEdge,ReadOnly,Timer
from coverage.functional_coverage import cover
from tests.integration.test_acq_core import setup,step

def packed(i):return sum((((i*71+ch*333)&4095)-2048 & 65535)<<(16*ch) for ch in range(3))
def expected_word(i,ch):return ((i*71+ch*333)&4095)-2048 &65535

@cocotb.test()
async def incomplete_occupancies_while_other_channels_run(d):
    await setup(d)
    seen=[[],[],[]];results=[];reserved=[]
    async def monitor():
        while True:
            await RisingEdge(d.sys_clk)
            accepted_reserve=int(d.reserve.value) if int(d.rst_n.value) else 0
            await ReadOnly()
            if accepted_reserve:
                assert accepted_reserve in (1,2,4)
                reserved.append(accepted_reserve.bit_length()-1)
            if int(d.sample_fire_seen.value):
                ch=int(d.channel_seen.value);seen[ch].append(int(d.sample_seen.value))
            if int(d.result_valid.value):
                results.append((int(d.result_channel.value),int(d.result_frame_id.value)))
    cocotb.start_soon(monitor())
    for n in (0,1,2,2047,2049):
        await step(d,rst_n=0,ddr_calib_ok=0,sample_valid=0)
        seen=[[],[],[]];results=[];reserved=[]
        await step(d,rst_n=1)
        # ECG and EMG each provide two complete frames. EEG remains incomplete,
        # except2049 which contains exactly one reservable frame plus one tail.
        for i in range(4096):await step(d,sample_valid=6|int(i<n),samples=packed(i))
        await step(d,sample_valid=0)
        assert int(d.queues[0].q.occupancy.value)==n
        await step(d,ddr_calib_ok=1)
        order=([0] if n==2049 else [])+[1,2,1,2]
        await Timer(350000*len(order)*20,unit='ns')
        assert [x[0] for x in results]==order and reserved==order
        for ch in (1,2):
            assert seen[ch]==[expected_word(i,ch) for i in range(4096)]
        if n!=2049:
            assert seen[0]==[] and int(d.queues[0].q.occupancy.value)==n
            assert not int(d.queues[0].q.reserved.value) and not int(d.queues[0].q.valid.value)
        else:
            assert seen[0]==[expected_word(i,0) for i in range(2048)]
            assert int(d.queues[0].q.occupancy.value)==1
            for i in range(2049,4096):await step(d,sample_valid=1,samples=packed(i))
            await step(d,sample_valid=0);await Timer(350000*20,unit='ns')
            assert seen[0]==[expected_word(i,0) for i in range(4096)]
            assert results[-1]==(0,1) and int(d.queues[0].q.occupancy.value)==0
        assert not int(d.weight_prefetch_error.value) and not int(d.cnn_timeout_error.value)
        cover(f'completion.acq_core_corners.incomplete.{n}',other_frames=4)

@cocotb.test()
async def reset_pending_held_and_last_sample(d):
    await setup(d)
    async def fill(offset):
        for i in range(2048):await step(d,sample_valid=1,samples=(offset+i)&65535)
        await step(d,sample_valid=0,ddr_calib_ok=1)
    for cut in ('pending','held','last_sample'):
        await step(d,rst_n=0,ddr_calib_ok=0,sample_valid=0)
        await step(d,rst_n=1)
        await fill(100)
        for _ in range(60000):
            q=d.queues[0].q
            if cut=='pending' and int(q.pop_request.value) and not int(q.valid.value):break
            if cut=='held' and int(q.valid.value) and not int(d.weights_ready.value):break
            if cut=='last_sample' and int(d.u_core.sample_count.value)==2047:break
            await step(d)
        else:raise AssertionError(('reset boundary not reached',cut))
        if cut=='last_sample':assert int(q.data.value)==2147 and int(q.valid.value)
        await step(d,rst_n=0,ddr_calib_ok=0,sample_valid=0)
        assert not int(d.result_valid.value) and not int(d.queue_valid.value)
        assert int(d.occupancies.value)==0 and not int(d.weights_ready.value)
        await step(d,rst_n=1)
        seen=[];tags=[]
        async def monitor():
            while True:
                await RisingEdge(d.sys_clk);await ReadOnly()
                if int(d.sample_fire_seen.value):seen.append(int(d.sample_seen.value))
                if int(d.result_valid.value):tags.append((int(d.result_frame_id.value),int(d.result_epoch.value)))
        task=cocotb.start_soon(monitor())
        await fill(1000);await Timer(350000*20,unit='ns')
        assert seen==list(range(1000,3048)) and tags==[(0,0)]
        assert not int(d.weight_prefetch_error.value) and not int(d.cnn_timeout_error.value)
        task.cancel()
        cover(f'completion.acq_core_corners.reset.{cut}',samples=2048)
