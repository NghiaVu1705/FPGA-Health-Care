"""Real 2048 sample STFT/CNN harness; DDR preloaded, explicitly not boot/top signoff."""
from pathlib import Path
import sys,json,zlib,os
import cocotb
from coverage.functional_coverage import cover
from cocotb.clock import Clock
from cocotb.triggers import Timer,RisingEdge,FallingEdge,ReadOnly
ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/'ml'))
from ml.preprocess.stft_transform import spectrogram
from ml.common.weight_image import decode_weight_image
from ml.common.cnn_reference import cnn_forward

async def setup(d):
    for n in ('rst_n','flush','samples','sample_valid','ddr_calib_ok','response_hold','vitals_updated','spo2_valid','temp_valid'):
        getattr(d,n).value=0
    d.expected_model_crc_valid.value=1;d.inject_prefetch_corruption.value=0
    for name in ('eeg','ecg','emg'):
        w=[int(x,16) for x in (ROOT/f'rtl/roms/{name}/cnn_weights.hex').read_text().split()]
        assert len(w)==32768
        getattr(d,f'expected_{name}_crc').value=zlib.crc32(bytes(w))
    d.timestamp_now.value=1000;d.spo2_timestamp.value=1000;d.temp_timestamp.value=1000;d.ddr_allow.value=1
    cocotb.start_soon(Clock(d.sys_clk,20,unit='ns').start())
    await Timer(200,unit='ns');await FallingEdge(d.sys_clk);d.rst_n.value=1

async def step(d,**values):
    await FallingEdge(d.sys_clk)
    for k,v in values.items():getattr(d,k).value=v
    await RisingEdge(d.sys_clk);await Timer(1,unit='ns')

@cocotb.test()
async def ready_only_rr_2048_bitexact_tags_and_freshness(d):
    await setup(d)
    samples=[[(i*(73+ch*2)+333+ch*71)%4096-2048 for i in range(2048)] for ch in range(3)]
    weights=[];golden_specs=[];golden_classes=[]
    for ch,name in enumerate(('eeg','ecg','emg')):
        w=[int(x,16) for x in (ROOT/f'rtl/roms/{name}/cnn_weights.hex').read_text().split()]
        assert len(w)==32768;weights.append(w)
        sp=spectrogram(samples[ch]);golden_specs.append(sp.flatten().tolist())
        golden_classes.append(int(cnn_forward(sp,decode_weight_image(w,6),raw_samples=samples[ch])['class']))
    seen=[[],[],[]];specs=[[],[],[]];results=[];reservations=[];last_pop={};sample_total=0
    async def monitor():
        nonlocal sample_total
        while True:
            await RisingEdge(d.sys_clk);await ReadOnly()
            if int(d.sample_fire_seen.value):
                ch=int(d.channel_seen.value);seen[ch].append(int(d.sample_seen.value));sample_total+=1
                last_pop[ch]=int(d.cycle_count.value)
                assert int(d.u_core.sample_count.value)<=2048
            if int(d.spec_valid_seen.value):specs[int(d.channel_seen.value)].append(int(d.spec_seen.value))
            if int(d.result_valid.value):
                ch=int(d.result_channel.value)
                results.append((ch,int(d.result_frame_id.value),int(d.result_epoch.value),int(d.result_timestamp.value),int(d.result_model_id.value),int(d.cycle_count.value)))
    cocotb.start_soon(monitor())
    for i in range(2047):
        await step(d,sample_valid=7,samples=sum((samples[ch][i]&65535)<<(ch*16) for ch in range(3)))
    await step(d,sample_valid=0,ddr_calib_ok=1)
    for _ in range(100):await step(d)
    assert int(d.read_commands.value)==0 and sample_total==0
    assert int(d.frame_ready.value)==0
    cover("completion.acq_core.incomplete_no_prefetch")
    await step(d,sample_valid=7,samples=sum((samples[ch][-1]&65535)<<(ch*16) for ch in range(3)))
    full_cycle=int(d.cycle_count.value)
    await step(d,sample_valid=0,spo2_valid=1,temp_valid=1,vitals_updated=1)
    await step(d,vitals_updated=0)
    # Continue live arrival at the fastest allowed 0.9 nominal periods while
    # all three complete frames wait for the shared lane. This exercises real
    # simultaneous-ready backlog/high-water, including scheduler wait.
    next_arrival=[full_cycle+175781,full_cycle+90000,full_cycle+45000]
    extras=[0,0,0]
    for _ in range(1200000):
        if len(results)==3:break
        mask=0
        for ch,period in enumerate((175781,90000,45000)):
            if int(d.cycle_count.value)>=next_arrival[ch]:
                mask|=1<<ch;extras[ch]+=1;next_arrival[ch]+=period
        await step(d,sample_valid=mask,samples=0x777777777777)
    await step(d,sample_valid=0)
    assert len(results)==3, (results,int(d.u_core.state.value),int(d.weight_prefetch_error.value),int(d.cnn_timeout_error.value))
    assert [r[0] for r in results]==[0,1,2]
    for ch in range(3):
        assert seen[ch]==[v&65535 for v in samples[ch]]
        assert specs[ch]==golden_specs[ch]
        assert ((int(d.classes.value)>>(3*ch))&7)==golden_classes[ch]
        assert results[ch][1:4]==(0,0,1000)
        assert results[ch][4]==zlib.crc32(bytes(weights[ch]))
        cover(f"completion.acq_core.bitexact_tags.{ch}", samples=2048, spec_bytes=1024, expected_class=golden_classes[ch])
    assert [int(d.queues[ch].q.occupancy.value) for ch in range(3)]==extras
    assert int(d.queues[2].q.high_water.value)>2048
    assert int(d.read_commands.value)==3072 and int(d.source_valid_out.value)==31
    cover("completion.acq_core.simultaneous_ready_live_arrivals", arrivals=extras)
    # Two more eligible vital events complete five-event warmup (only EMG commit
    # is eligible before all three CNN results exist).
    for _ in range(4):await step(d,vitals_updated=1);await step(d,vitals_updated=0)
    assert int(d.decision_valid.value)==1 and int(d.warmup_count.value)==5
    cover("completion.acq_core.metadata_warmup_five")
    await step(d,timestamp_now=4000)
    assert not(int(d.source_stale_out.value)&3)
    cover("completion.acq_core.fresh_at_deadline")
    await step(d,timestamp_now=4001)
    assert int(d.source_stale_out.value)&3==3 and not int(d.decision_valid.value)
    cover("completion.acq_core.stale_after_deadline")
    await step(d,timestamp_now=1000)
    assert int(d.source_stale_out.value)&3==3, 'expired data must not resurrect on timestamp rollover'
    cover("completion.acq_core.no_rollover_resurrection")
    await step(d,timestamp_now=1001,spo2_timestamp=1001,temp_timestamp=1001,vitals_updated=1)
    await step(d,vitals_updated=0)
    assert not int(d.source_stale_out.value)&3
    cover("completion.acq_core.fresh_new_timestamp")
    before=int(d.read_commands.value)
    for _ in range(20):await step(d)
    assert int(d.read_commands.value)==before and len(results)==3
    cover("completion.acq_core.no_duplicate_results")
    out=Path(os.environ['RUN_ROOT'])/'acq_core_metrics.json'
    out.write_text(json.dumps({'full_cycle':full_cycle,'last_pop':last_pop,'result_tags':results,'classes':golden_classes,'samples':list(map(len,seen)),'spec_bytes':list(map(len,specs)), 'simultaneous_ready_high_water':[int(d.queues[ch].q.high_water.value) for ch in range(3)], 'arrivals_during_processing':extras, 'retained_after_processing':[int(d.queues[ch].q.occupancy.value) for ch in range(3)]},indent=2))

@cocotb.test()
async def cancel_prefetch_then_new_epoch_and_calibration_loss(d):
    await setup(d)
    for i in range(2048):await step(d,sample_valid=1,samples=i)
    await step(d,sample_valid=0,ddr_calib_ok=1,response_hold=1)
    for _ in range(20):await step(d)
    assert int(d.read_commands.value)==1
    await step(d,flush=1)
    await step(d,flush=0,response_hold=0)
    for _ in range(60000):
        await step(d)
        if int(d.u_core.state.value)==6 and int(d.read_commands.value)==1024:
            for _ in range(8): await step(d)
            break
    assert int(d.occupancies.value)==0 and not int(d.result_valid.value) and not int(d.weights_ready.value)
    assert int(d.read_commands.value)==1024 and not int(d.weight_prefetch_error.value)
    cover("completion.acq_core.cancel_prefetch_drain", read_commands=1024)
    # New epoch full frame may reserve; model load/drain is then cancelled by calibration loss.
    for i in range(2048):await step(d,sample_valid=1,samples=0x1234)
    await step(d,sample_valid=0)
    for _ in range(60000):
        await step(d)
        if int(d.sample_fire_seen.value):break
    assert int(d.sample_fire_seen.value)==1 and int(d.u_core.tx_epoch.value)==1
    cover("completion.acq_core.new_epoch_recovery")
    await step(d,ddr_calib_ok=0)
    assert not int(d.weights_ready.value) and not int(d.result_valid.value)
    for _ in range(5):await step(d,ddr_calib_ok=1)
    assert int(d.u_core.calib_lost.value) and not int(d.weights_ready.value)
    assert not int(d.source_valid_out.value)&28
    cover("completion.acq_core.calibration_loss_sticky")
