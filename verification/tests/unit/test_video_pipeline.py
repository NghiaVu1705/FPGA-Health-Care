"""T-VID-02 digital pipeline/control and actual font pixels. No final-top claim.
All samples written through input ports; raster oracle is coordinate arithmetic.
"""
import os
from pathlib import Path
import random
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import Timer, FallingEdge
from coverage.functional_coverage import cover

BG, GRID = 0x111111, 0x222222
CHANNEL = (0x00FF88, 0xFF4444, 0x4488FF)


def wave(x,y,de,samples):
    if not de or y >= 600: return BG
    ch = y//200
    beam = ch*200+199-(samples[ch]*200//256)
    if abs(y-beam) <= 2: return CHANNEL[ch]
    if x%32 == 0 or y in (0,100,200,300,400,500,599): return GRID
    return BG


def raster(x,y,de,samples):
    if not de: return 0
    if y < 600: return wave(x,y,de,samples)
    if y < 602 or 654 <= y < 656 or (y < 656 and (400 <= x < 402 or 800 <= x < 802)) or (y >= 656 and 1024 <= x < 1026):
        return 0x0088CC
    if y < 656:
        return 0x00CC44 if x < 800 else 0x101820
    return 0x101820


async def tick(d, x=0,y=0,de=0,hs=0,vs=0):
    d.pixel_clk.value = 0
    d.x.value,d.y.value,d.de.value,d.hs.value,d.vs.value = x,y,de,hs,vs
    await Timer(5, unit="ns")
    d.pixel_clk.value = 1
    await Timer(5, unit="ns")
    return int(d.wave_rgb.value),int(d.rgb.value),int(d.de_out.value),int(d.hs_out.value),int(d.vs_out.value)


async def setup(d):
    d.rst_n.value = 0
    d.pixel_clk.value = 0
    d.samples_valid.value = 0
    d.eeg_sample.value = d.ecg_sample.value = d.emg_sample.value = 0
    d.health_state.value = 2
    d.source_valid.value = 31
    d.decision_valid.value = 1
    d.ai_ready.value = 1
    d.ai_error.value = 0
    d.class_out.value = 0
    d.confidence.value = 2
    # Use production font bits, not a mocked blank ROM.
    font = [int(s,16) for s in (Path(os.environ['RTL_ROOT'])/'roms/font8x16.hex').read_text().split()]
    for i,v in enumerate(font): d.u_osd.u_text.font_rom[i].value = v
    for _ in range(10): await tick(d)
    d.rst_n.value = 1
    return font


async def fill(d, samples):
    for name,sample in zip(('eeg','ecg','emg'),samples): getattr(d,name+'_sample').value=sample
    await FallingEdge(d.sys_clk)
    d.samples_valid.value=1
    for _ in range(2048): await FallingEdge(d.sys_clk)
    d.samples_valid.value=0
    for _ in range(15): await tick(d)


@cocotb.test()
async def measured_wave_osd_latency_and_boundaries(dut):
    cocotb.start_soon(Clock(dut.sys_clk, 13, unit="ns").start())
    await setup(dut)
    rng=random.Random(908)
    rows=(0,1,2,97,98,99,100,101,198,199,200,201,299,399,400,401,499,598,599,600,601,610,654,655,656,665,700,719)
    for samples in ((255,128,0),(0,255,255),(1,254,127)):
        await fill(dut,samples)
        history=[]
        vectors=[(x,y,de,rng.randrange(2),rng.randrange(2)) for y in rows for x in (0,1,31,32,399,400,401,767,799,800,801,1023,1024,1025,1278,1279) for de in (0,1)]
        vectors += [(rng.randrange(1280),rng.choice(rows),rng.randrange(2),rng.randrange(2),rng.randrange(2)) for _ in range(2000)]
        # Representative complete line/frame edges; text-free rows deliberately
        # isolate coordinate latency from glyphs tested separately below.
        vectors += [(max(0,x-370),y,int(x>=370),int(110<=x<150),int(y==0)) for y in (599,600,719,0) for x in range(1650)]
        for v in vectors:
            out=await tick(dut,*v)
            history.append(v)
            if len(history)>=5:
                x,y,de,hs,vs=history[-5]
                assert out[0]==wave(x,y,de,samples), ('wave',len(history),history[-5],hex(out[0]),hex(wave(x,y,de,samples)))
            if len(history)>=10:
                x,y,de,hs,vs=history[-10]
                assert out[1]==raster(x,y,de,samples), ('osd',len(history),history[-10],hex(out[1]),hex(raster(x,y,de,samples)))
                assert out[2:]==(de,hs,vs)
        cover('completion.video.wave_osd_control_latency')
        cover('completion.video.pixel_boundaries')
        cover('completion.video.amplitudes.'+'_'.join(str(s) for s in samples))
    dut._log.info('Measured: waveform=5 registers, OSD=5 registers, composed RGB/control=10 registers; exact per-pixel oracle passed.')


@cocotb.test()
async def health_states_and_real_font_pixels(dut):
    cocotb.start_soon(Clock(dut.sys_clk, 13, unit="ns").start())
    font=await setup(dut)
    await fill(dut,(128,128,128))
    labels=['STATUS: BOOT    ','STATUS: WARMUP  ','STATUS: READY   ','STATUS: BUSY    ',
            'STATUS: PARTIAL ','STATUS: STALE   ','STATUS: ERROR   ','STATUS: DEMO    ']
    dut.decision_valid.value=0
    dut.source_valid.value=0
    dut.ai_ready.value=0
    for state,label in enumerate(labels):
        dut.health_state.value=state
        for i,ch in enumerate(label):
            for _ in range(7): await tick(dut,i*16,612,1)
            assert int(dut.selected_char.value)==ord(ch)
        # Compare a complete raster slice against font contents (scale2).
        history=[]
        for x in range(256+9):
            _,actual,*_=await tick(dut,x,620,1)
            history.append(x)
            if len(history)>=10:
                px=history[-10]
                ch=label[px//16]
                bits=font[(ord(ch)-32)*16+4]
                on=(bits>>(7-(px%16)//2))&1
                assert actual==(0xFFFFFF if on else 0x444444), (state,px,hex(actual))
        cover(f'completion.video.health.{state}')
        cover('completion.video.actual_font_raster')
    # Fault wins over a purported READY state and over ai_ready=1.
    dut.health_state.value=2
    dut.ai_ready.value=1
    dut.ai_error.value=1
    for i,ch in enumerate('STATUS: ERROR   '):
        for _ in range(7): await tick(dut,i*16,612,1)
        assert int(dut.selected_char.value)==ord(ch)
    cover('completion.video.error_over_ready')
    dut.ai_error.value=0
    dut.health_state.value=7
    dut.ai_ready.value=0
    for i,ch in enumerate('DEMO / AI UNAVAILABLE'):
        for _ in range(7): await tick(dut,800+i*16,612,1)
        assert int(dut.selected_char.value)==ord(ch)
    cover('completion.video.demo_unavailable')
    for start,label in ((0,'EEG: UNAVAIL '),(256,'ECG: UNAVAIL '),(512,'EMG: UNAVAIL ')):
        for i,ch in enumerate(label):
            for _ in range(7): await tick(dut,start+i*8,680,1)
            assert int(dut.selected_char.value)==ord(ch)
        cover(f'completion.video.source_unavailable.{start//256}')
    for x in (816,824,832,840,1072,1080,1088,1096):
        for _ in range(7): await tick(dut,x,680,1)
        assert int(dut.selected_char.value)==ord('-')
    cover('completion.video.invalid_vitals_dashes')
