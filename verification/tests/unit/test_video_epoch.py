"""Waveform initialized range/epoch and reset tests, actual pixel scoreboard.
No RAM clear/deposit; fill and overwrite only through sample input ports.
"""
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, Timer
from coverage.functional_coverage import cover

BG,GRID=0x111111,0x222222
COLORS=(0x00FF88,0xFF4444,0x4488FF)

class Bench:
    def __init__(self,d):
        self.d=d
        self.sys=cocotb.start_soon(Clock(d.sys_clk,10,unit='ns').start())
        self.pix=cocotb.start_soon(Clock(d.pixel_clk,14,unit='ns').start())

    async def reset(self,epoch=0):
        d=self.d
        d.rst_n.value=d.pixel_rst_n.value=0
        d.flush.value=0
        d.acquisition_epoch.value=d.display_epoch.value=epoch
        d.hcount.value=100;d.vcount.value=99;d.de.value=1
        for ch in ('eeg','ecg','emg'):
            getattr(d,ch+'_valid').value=0;getattr(d,ch+'_sample').value=128
        await Timer(100,unit='ns')
        await FallingEdge(d.sys_clk)
        d.rst_n.value=d.pixel_rst_n.value=1
        await self.ready()

    async def ready(self):
        for _ in range(400):
            await FallingEdge(self.d.sys_clk)
            if int(self.d.capture_ready.value): return
        raise AssertionError('waveform generation ACK never returned')

    async def fill(self,n,values=(128,128,128),channels=(1,1,1)):
        await self.ready()
        d=self.d
        for ch,val,en in zip(('eeg','ecg','emg'),values,channels):
            getattr(d,ch+'_sample').value=val;getattr(d,ch+'_valid').value=en
        for _ in range(n): await FallingEdge(d.sys_clk)
        for ch in ('eeg','ecg','emg'):getattr(d,ch+'_valid').value=0
        await Timer(1000,unit='ns')

    async def pixel(self,x,y,de=1):
        d=self.d
        await FallingEdge(d.pixel_clk)
        d.hcount.value=x;d.vcount.value=y;d.de.value=de
        await RisingEdge(d.pixel_clk)
        await Timer(0.1,unit='ns')
        return int(d.pixel_out.value)

    async def at(self,x,y,de=1):
        out=0
        for _ in range(7):out=await self.pixel(x,y,de)
        return out

    async def epoch(self,epoch):
        await FallingEdge(self.d.sys_clk)
        self.d.flush.value=1;self.d.acquisition_epoch.value=epoch
        await FallingEdge(self.d.sys_clk)
        self.d.flush.value=0
        await self.ready()
        await Timer(1000,unit='ns')


def expected(x,y,de,counts,pointers,values,epoch_match=True):
    if not de or y>=600:return BG
    ch=y//200
    idx=(pointers[ch]+1+x)%2048
    age=(pointers[ch]-1-idx)%2048
    beam=ch*200+199-values[ch]*200//256
    if epoch_match and age<counts[ch] and abs(y-beam)<=2:return COLORS[ch]
    return GRID if x%32==0 or y in (0,100,200,300,400,500,599) else BG


@cocotb.test()
async def initialized_range_reset_and_five_register_latency(dut):
    b=Bench(dut);await b.reset()
    await b.fill(2048)
    for ch in range(3):assert await b.at(100,ch*200+99)==COLORS[ch]
    cover('completion.video_epoch.full_initialized')
    await b.reset()
    for ch in range(3):assert await b.at(100,ch*200+99)==BG, 'retained RAM visible after reset'
    cover('completion.video_epoch.reset_hides_retained_ram')
    # Unequal counts catch accidental sharing or tearing of three descriptors.
    await b.fill(800,(255,0,128),(1,0,0))
    await b.fill(1024,(255,0,128),(0,1,0))
    await b.fill(2048,(255,0,128),(0,0,1))
    counts=(800,1024,2048);pointers=(800,1024,0);values=(255,0,128)
    history=[]
    rows=(0,1,2,99,199,200,398,399,400,499,500,599,600)
    for y in rows:
        for x in (0,1,31,32,100,1023,1246,1247,1278,1279):
            for de in (0,1):
                actual=await b.pixel(x,y,de);history.append((x,y,de))
                if len(history)>=5:
                    v=history[-5]
                    assert actual==expected(*v,counts,pointers,values), (v,hex(actual))
    assert int(dut.waveform_drop_count.value)==0
    cover('completion.video_epoch.partial_modulo_age')
    cover('completion.video_epoch.five_register_latency')
    cover('completion.video_epoch.no_handoff_drop_when_ready')
    dut._log.info('PASS unequal initialized ranges (800,1024,2048), clipped three-channel pixel oracle; latency=5 registers')


@cocotb.test()
async def mode_handoff_and_pixel_only_reset(dut):
    b=Bench(dut);await b.reset()
    await b.fill(2048)
    assert await b.at(100,99)==COLORS[0]
    await b.epoch(1)
    assert await b.at(100,99)==BG
    await b.fill(2048,(0,0,0))
    # Pixel frame still shows epoch0: all new-mode waveform must stay hidden.
    assert await b.at(100,199)==BG
    cover('completion.video_epoch.epoch_mismatch_hides_new')
    dut.display_epoch.value=1
    assert await b.at(100,199)==COLORS[0]
    cover('completion.video_epoch.display_epoch_reveals_new')

    # Destination paused during flush: source must not overwrite RAM before
    # pixel acknowledges empty/new generation. All attempted channel-samples
    # are observable in the saturating drop counter (12cycles x3channels).
    b.pix.cancel();dut.pixel_clk.value=0
    before=int(dut.waveform_drop_count.value)
    await FallingEdge(dut.sys_clk)
    dut.flush.value=1;dut.acquisition_epoch.value=2
    for ch in ('eeg','ecg','emg'):getattr(dut,ch+'_valid').value=1
    for n in range(12):
        await FallingEdge(dut.sys_clk)
        dut.flush.value=0
    for ch in ('eeg','ecg','emg'):getattr(dut,ch+'_valid').value=0
    assert int(dut.waveform_drop_count.value)==before+36
    assert int(dut.eeg_initialized.value)==0
    assert int(dut.capture_ready.value)==0
    cover('completion.video_epoch.paused_pixel_handoff_36_drops')
    b.pix=cocotb.start_soon(Clock(dut.pixel_clk,14,unit='ns').start())
    await b.ready();await Timer(1000,unit='ns')
    dut.display_epoch.value=2
    assert await b.at(100,199)==BG
    await b.fill(800,(64,64,64))
    assert await b.at(1247,149)==COLORS[0]
    assert await b.at(100,199)==BG, 'old/uninitialized range exposed'
    cover('completion.video_epoch.partial_new_epoch_no_old_ram')

    # Pixel-only reset cancels both descriptor mailboxes, inhibits writes, and
    # hides descriptor data. After a FRESH receipt, same-epoch initialized RAM
    # may resume; no claim that pixel reset erases source history.
    await FallingEdge(dut.sys_clk)
    dut.pixel_rst_n.value=0;dut.display_epoch.value=0
    await Timer(1,unit='ns')
    assert int(dut.capture_ready.value)==0
    await Timer(100,unit='ns')
    dut.pixel_rst_n.value=1
    await b.ready();await Timer(1000,unit='ns')
    assert await b.at(1247,149)==BG
    dut.display_epoch.value=2
    assert await b.at(1247,149)==COLORS[0]
    cover('completion.video_epoch.pixel_reset_fresh_descriptor_ack')
    # Same external epoch flush still requires a fresh internal generation.
    await b.epoch(2)
    assert await b.at(1247,149)==BG
    assert int(dut.eeg_initialized.value)==0
    cover('completion.video_epoch.same_epoch_flush')
    dut._log.info('PASS generation handoff,36 omitted channel-samples, epoch mismatch, pixel-only reset, same-epoch flush')


@cocotb.test()
async def source_reset_blocks_writes_and_counter_saturates(dut):
    b=Bench(dut);await b.reset()
    await b.fill(2048)
    assert await b.at(100,99)==COLORS[0]
    await FallingEdge(dut.sys_clk)
    dut.rst_n.value=0
    for ch in ('eeg','ecg','emg'):getattr(dut,ch+'_valid').value=1
    await Timer(100,unit='ns')
    assert int(dut.capture_ready.value)==0
    assert int(dut.eeg_initialized.value)==0
    assert await b.at(100,99)==BG
    # A paused pixel clock cannot acknowledge release: valid source samples
    # must be omitted, never written into the retained RAM under old metadata.
    b.pix.cancel();dut.pixel_clk.value=0
    await FallingEdge(dut.sys_clk)
    dut.rst_n.value=1
    for _ in range(8):await FallingEdge(dut.sys_clk)
    assert int(dut.eeg_initialized.value)==0
    assert int(dut.waveform_drop_count.value)==24
    cover('completion.video_epoch.source_reset_blocks_writes')
    # Icarus supports depositing the driven register for this boundary check.
    # Verilator's optimized public output is not the sequential storage; it
    # ignores this deposit. Its run checks ordinary counting, not saturation.
    if cocotb.SIM_NAME.lower().startswith('icarus'):
        dut.waveform_drop_count.value=0xfffffffe
        await FallingEdge(dut.sys_clk)
        assert int(dut.waveform_drop_count.value)==0xffffffff
        await FallingEdge(dut.sys_clk)
        assert int(dut.waveform_drop_count.value)==0xffffffff
        dut._log.info('Icarus counter saturation boundary PASS (register deposit)')
        cover('completion.video_epoch.drop_counter_saturation', simulator='icarus', register_boundary_deposit=True)
    else:
        await FallingEdge(dut.sys_clk)
        assert int(dut.waveform_drop_count.value)==27
        dut._log.info('Saturation boundary delegated to Icarus; ordinary counting PASS')
    for ch in ('eeg','ecg','emg'):getattr(dut,ch+'_valid').value=0
    b.pix=cocotb.start_soon(Clock(dut.pixel_clk,14,unit='ns').start())
    await b.ready();await Timer(1000,unit='ns')
    assert await b.at(100,99)==BG
    dut._log.info('PASS source-only reset cancels descriptor/ACK, paused destination blocks writes, drop count observable')
