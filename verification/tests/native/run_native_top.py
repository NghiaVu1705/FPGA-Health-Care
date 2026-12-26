#!/usr/bin/env python3
"""Real-pin final-top native regression; all products live below --out.

This model profile is SIMULATION_ONLY, byte-addressed native DDR. Pixel clock
is nominal 74.25MHz for RTL video, not evidence for the physical PLL profile.
"""
from __future__ import annotations
import argparse,binascii,csv,hashlib,json,os,re,shutil,subprocess,sys,time,functools,operator,zipfile
from pathlib import Path
import xml.etree.ElementTree as ET

CASES=['native_boot_ddr_512_bytes','native_pin_samples_exact','native_spectrogram_1024_bytes','native_cnn_class_and_tags','native_i2c_vitals','native_rgb_frame']
FAULT_CASES=['native_postboot_corruption_observed','native_corrupt_prefetch_rejected']

def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def rows(p):
    with p.open() as f:return [{k:int(v) for k,v in row.items()} for row in csv.DictReader(f)]
def main():
    ap=argparse.ArgumentParser();ap.add_argument('--root',type=Path,required=True);ap.add_argument('--out',type=Path,required=True)
    ap.add_argument('--profile',choices=['benchmark','accelerated','nominal','fault','missing','mode','clocks','continuous'],required=True);ap.add_argument('--seed',type=int,default=1)
    ap.add_argument('--frames',type=int,default=20);ap.add_argument('--sample-rate',type=int,default=2800)
    ap.add_argument('--replay-frames',type=int,default=20);ap.add_argument('--max-sim-seconds',type=float,default=35)
    ap.add_argument('--timeout-seconds',type=int,default=2300);ap.add_argument('--baseline-archive',type=Path)
    ap.add_argument('--reuse',type=Path);ap.add_argument('--provisional',action='store_true');a=ap.parse_args();root=a.root.resolve();out=a.out.resolve();out.mkdir(parents=True,exist_ok=True)
    if (out/'snapshot').exists():raise RuntimeError('Use a fresh output directory')
    continuous=a.profile=='continuous'
    if continuous and not (1<=a.frames<=32 and 1000<=a.sample_rate<=2800 and 1<=a.replay_frames<=32 and 0<a.max_sim_seconds<=35 and 0<a.timeout_seconds<=2300):raise ValueError('Continuous profile exceeds declared CPU/output/duration limits')
    if a.baseline_archive and not a.provisional:raise ValueError('Baseline archive is eligible only for provisional development')
    archive=zipfile.ZipFile(a.baseline_archive) if a.baseline_archive else None
    def source_bytes(rel):
        if archive and not rel.startswith('verification/tests/native/') and rel in archive.namelist():return archive.read(rel)
        return (root/rel).read_bytes()
    filelist=root/'verification/filelists/healthcare_soc_smoke.mk'
    rels=[]
    for area,rel in re.findall(r'\$\((RTL_ROOT|VERIF_ROOT)\)/([^\s]+)',source_bytes(str(filelist.relative_to(root))).decode()):rels.append(('rtl/' if area=='RTL_ROOT' else 'verification/')+rel)
    extras=['verification/filelists/healthcare_soc_smoke.mk','verification/tests/native/native_top_tb.v','verification/tests/native/native_top.cpp','verification/tests/native/run_native_top.py','rtl/roms/font8x16.hex','ml/preprocess/stft_transform.py']
    extras += [str(p.relative_to(root)) for p in (root/'verification/tests/native').glob('*.py')]
    extras += [str(p.relative_to(root)) for p in (root/'verification/tests/native').glob('*.cpp')]
    schema='output/rtl_completion_20260910/integration/telemetry_schema.json'
    if (root/schema).exists():extras.append(schema)
    for folder in ['ml/common','rtl/gowin_bsram','rtl/top','ml/weights']:
        extras += [str(p.relative_to(root)) for p in (root/folder).rglob('*') if p.is_file() and p.suffix in ('.py','.hex','.json')]
    wanted=sorted(set(rels+extras));snap=out/'snapshot'
    for rel in wanted:
        dest=snap/rel;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(source_bytes(rel))
    manifest={'profile':a.profile,'seed':a.seed,'provisional':a.provisional,'created_utc':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),'sources':{rel:digest(snap/rel) for rel in wanted},'commands':[],'assumptions':{'sys_hz':50000000,'ui_hz':100000000,'pixel_hz':74250000,'native_address_unit_bytes':1,'SIMULATION_ONLY':True,'DVI_stub_serial_clock_static':True,'frame_samples':2048,'frames_per_channel':2,'SPI_sck_hz':1000000,'UART_baud':115200,'I2C_scl_hz':100000,'sample_rates_hz':[256,500,1000] if a.profile=='nominal' else [2500,2500,2500]}}
    manifest['tools']={'python_executable':sys.executable,'python_version':sys.version,'verilator':shutil.which('verilator')}
    if archive:manifest['baseline_archive']={'path':str(a.baseline_archive.resolve()),'sha256':digest(a.baseline_archive),'scope':'Archived RTL/oracles with current native harness; provisional only'};archive.close()
    manifest['assumptions']['REPLAY_FAST']=1
    if continuous:manifest['assumptions'].update(frames_per_channel=a.frames,sample_rates_hz=[a.sample_rate]*3,live_partial_tail_per_channel=64,replay_frames_min_per_case_channel=a.replay_frames,virtual_duration_cap_seconds=a.max_sim_seconds,simulation_timeout_seconds=a.timeout_seconds,fault_SPI_samples=4352,recovery_frames_per_channel=1,physical_8h_soak='NOT_RUN',output_cap='frames<=32/replay_frames<=32/virtual<=35s; raw traces bounded by campaign configuration')
    if a.profile=='fault':manifest['assumptions'].update(frames_per_channel=[1,0,0],sample_rates_hz=[50000,0,0],postboot_DDR_corruption={'byte_address':0,'xor':1,'injection_ps':1000000137})
    if a.profile=='benchmark':manifest['assumptions'].update(frames_per_channel=0,sample_rates_hz=[0,0,0])
    if a.profile=='clocks':manifest['assumptions'].update(frames_per_channel=0,sample_rates_hz=[0,0,0],DVI_stub_serial_clock_static=False,serial_hz=371250000,scope='Short explicit nominal clock-model probe; not vendor PLL configuration validation')
    if a.profile=='missing':manifest['assumptions'].update(frames_per_channel=[1,0,0],sample_rates_hz=[50000,0,0],partial_tail_samples=64)
    if a.profile=='mode':manifest['assumptions'].update(button_sequence='100us bounces; 2ms held presses at5/13/21/29ms; released2ms or longer',epochs=[0,1,2,3,4],replay_source='Actual 6144x16 top ROM, three2048 slices',live_initial_partial=32,live_final_samples=2048)
    (out/'manifest_before.json').write_text(json.dumps(manifest,indent=2)+'\n')
    (out/'simulation_profile.json').write_text(json.dumps({
        **manifest['assumptions'],
        'declared_model_pixel_hz':manifest['assumptions']['pixel_hz'],
        'physical_validation':False,
        'physical_configuration':{
            'status':'STATIC_CONFIG_VALIDATED_PHYSICAL_PENDING',
            'validation_owner':'parent physical/static checker; not this native simulator',
            'reference_scope':'Separate hardware configuration; not the native snapshot clock model',
            'source_paths':['rtl/ip/pll/TMDS_PLL_60HZ.v','rtl/ip/pll/TMDS_PLL_60HZ_mod.v'],
        },
        'model_limitations':['Behavioral DDR, byte address, always ready, read latency one UI edge','No physical PLL/DDR calibration/HDMI validation','DVI serializer stub; RGB observed before serializer'],
        'SPI_shared_bus':'Nominal deadlines serialized with 20us spacing; actual and requested times in wire_schedule.csv',
    },indent=2)+'\n')
    # Only clock sources are changed in the local copy of existing models.
    # DDR accepts every cycle in this profile; cmd/data share the accepted edge.
    models=out/'models';models.mkdir()
    model=(snap/'verification/models/gowin_ip_models.v').read_text()
    before,ddr=model.split('module DDR3MI (',1)
    ddr=ddr.replace('assign clk_out = clk;','assign clk_out = native_top_tb.ui_clk;').replace('always @(posedge clk or negedge rst_n)','always @(posedge clk_out or negedge rst_n)')
    # Explicit behavioral-memory fault input; no RTL state is forced. The input
    # remains low in every normal profile and toggles only for the fault case.
    ddr=ddr.replace('integer init_i;','reg native_corrupted;\ninteger init_i;')
    ddr=ddr.replace("rd_data <= 256'd0;","native_corrupted <= 1'b0;\n        rd_data <= 256'd0;")
    ddr=ddr.replace("end else begin\n        rd_data_valid", "end else begin\n        if (native_top_tb.corrupt_ddr && !native_corrupted) begin\n            mem[0] <= mem[0] ^ 8'h01;\n            native_corrupted <= 1'b1;\n        end\n        rd_data_valid")
    (models/'gowin_native_models.v').write_text(before+'module DDR3MI ('+ddr)
    tmds=(snap/'verification/models/tmds_pll_stub.v').read_text().replace('assign clkout0 = clkin;','assign clkout0 = native_top_tb.serial_clk;').replace('assign clkout1 = clkin;','assign clkout1 = native_top_tb.pixel_clk;')
    (models/'tmds_native.v').write_text(tmds)
    wrapper=(snap/'verification/tests/native/native_top_tb.v').read_text()
    if 'REPLAY_FAST' not in (snap/'rtl/top/healthcare_soc_top.v').read_text():
        if not a.baseline_archive:raise RuntimeError('Top REPLAY_FAST contract is not available; coordinate source freeze')
        wrapper=wrapper.replace(',.REPLAY_FAST(1)','')
        manifest['assumptions']['REPLAY_FAST']='legacy archived top is capacity-burst; parameter absent (provisional only)'
    (models/'native_observation_wrapper.v').write_text(wrapper)
    work=out/'work';work.mkdir()
    shutil.copytree(snap/'rtl/gowin_bsram',out/'rtl/gowin_bsram')
    for p in (snap/'rtl/top').glob('*.hex'):shutil.copy2(p,work/p.name)
    shutil.copy2(snap/'rtl/roms/font8x16.hex',work/'font8x16.hex')
    sys.dont_write_bytecode=True
    sys.path.insert(0,str(snap/'ml'))
    import numpy as np
    from preprocess.stft_transform import spectrogram,load_roms
    from common.cnn_reference import cnn_forward
    from common.weight_image import decode_weight_image,read_hex_image
    ham,tw=load_roms(snap/'rtl/roms/hamming_coeff_rom.hex',snap/'rtl/roms/fft_twiddle_rom.hex')
    golden={};rng=np.random.default_rng(a.seed)
    for ch,name in enumerate(['eeg','ecg','emg']):
        count=max(a.frames*2048+64,4352) if continuous else 4096
        x=np.arange(count);amp=1200 if ch<2 else 10000
        raw=np.rint(amp*np.sin(2*np.pi*x/(17+ch*11))+amp*.37*np.cos(2*np.pi*x/(7+ch*5))+rng.integers(-90,91,count)).astype(np.int32)
        raw[2048:]+=np.where((x[2048:]%41)<5,amp//3,-amp//9)
        wire=np.clip(raw,-2048 if ch<2 else -32768,2047 if ch<2 else 32767).astype(np.int16)
        wire[:4]=[-2048,-1,0,2047] if ch<2 else [-30000,-1,0,30000]
        (work/f'samples_{ch}.txt').write_text('\n'.join(map(str,wire.tolist()))+'\n')
        weights=read_hex_image(snap/f'rtl/roms/{name}/cnn_weights.hex');params=decode_weight_image(weights,6)
        frames=[]
        for f in range(a.frames if continuous else 2):
            spec=spectrogram(wire[f*2048:(f+1)*2048],ham,tw);result=cnn_forward(spec,params)
            frames.append({'spec':spec.reshape(-1).tolist(),'class':int(result['class']),'logits':[int(v) for v in result['logits']]})
        golden[str(ch)]={'samples':wire.tolist(),'weights':weights,'model_id':binascii.crc32(bytes(weights))&0xffffffff,'frames':frames}
    (out/'golden.json').write_text(json.dumps(golden,indent=2)+'\n')
    sys.path.insert(0,str(snap/'verification/tests/native'))
    if a.profile in ('mode','continuous'):
        from campaign_scoreboard import make_replay_golden
        make_replay_golden(snap,out,golden,spectrogram,cnn_forward,decode_weight_image,ham,tw,np)
    manifest['generated_model_sha256']={p.name:digest(p) for p in models.glob('*.v')}
    def run(cmd,cwd,log,timeout):
        t=time.monotonic()
        with (out/log).open('w') as f:
            try:rc=subprocess.run(cmd,cwd=cwd,stdout=f,stderr=subprocess.STDOUT,timeout=timeout).returncode
            except subprocess.TimeoutExpired:rc=124
        manifest['commands'].append({'argv':cmd,'cwd':str(cwd),'returncode':rc,'wall_seconds':time.monotonic()-t,'log':log})
        (out/'commands.json').write_text(json.dumps(manifest['commands'],indent=2)+'\n')
        return rc
    sources=[str(snap/rel) for rel in rels if not rel.endswith(('gowin_ip_models.v','tmds_pll_stub.v'))]
    sources += [str(models/'gowin_native_models.v'),str(models/'tmds_native.v'),str(models/'native_observation_wrapper.v')]
    exe=out/'obj/Vnative_top_tb'
    if a.reuse:
        previous=json.loads((a.reuse/'manifest_after.json').read_text())
        if previous['sources']!=manifest['sources'] or previous['generated_model_sha256']!=manifest['generated_model_sha256']:raise RuntimeError('Reuse source hash differs; recompile')
        exe.parent.mkdir();shutil.copy2(a.reuse.resolve()/'obj/Vnative_top_tb',exe)
    else:
        cpp='native_continuous.cpp' if continuous else 'native_top.cpp'
        cmd=['verilator','--cc','--exe','--build','-j','2','--top-module','native_top_tb','--Mdir',str(out/'obj'),'-O3','-CFLAGS','-O3','-Wno-fatal','--assert','-DCOCOTB_SIM','-DUSE_GOWIN_IP_STUBS',*sources,str(snap/'verification/tests/native'/cpp)]
        if run(cmd,work,'compile.log',600):raise RuntimeError('Verilator compile failed; inspect compile.log')
    # Freeze the compilation inputs. Runtime inputs are independently hashed too.
    for p in snap.rglob('*'):
        if p.is_file():p.chmod(0o444)
    manifest['runtime_inputs']={str(p.relative_to(out)):digest(p) for p in list(work.glob('*.hex'))+list(work.glob('samples_*.txt'))+list((out/'rtl').rglob('*.hex'))}
    manifest['executable_sha256']=digest(exe)
    manifest['golden_sha256']=digest(out/'golden.json')
    if (out/'replay_golden.json').exists():
        manifest['replay_golden_sha256']=digest(out/'replay_golden.json');(out/'replay_golden.json').chmod(0o444)
    for rel in manifest['runtime_inputs']:(out/rel).chmod(0o444)
    for p in models.glob('*.v'):p.chmod(0o444)
    (out/'golden.json').chmod(0o444);exe.chmod(0o555)
    (out/'manifest_before.json').write_text(json.dumps(manifest,indent=2)+'\n')
    sim_argv=[str(exe),str(a.seed),str(a.frames),str(a.sample_rate),str(a.replay_frames),str(int(a.max_sim_seconds*1e12))] if continuous else [str(exe),a.profile,str(a.seed)]
    rc=run(sim_argv,work,'simulation.log',a.timeout_seconds if continuous else 10800)
    manifest['timed_out']=rc==124
    if not (work/'native_summary.json').exists():
        # Preserve a fail-closed verdict and command evidence even if killed.
        (out/'manifest_after.json').write_text(json.dumps({**manifest,'semantic_failures':{'native_continuous_progress':['Native execution timed out or ended without summary']},'execution_incomplete':True},indent=2)+'\n')
        from continuous_scoreboard import CONTINUOUS_CASES
        tests=CONTINUOUS_CASES if continuous else CASES
        suite=ET.Element('testsuite',name='native_top_'+a.profile,tests=str(len(tests)),failures=str(len(tests)))
        for case in tests:ET.SubElement(ET.SubElement(suite,'testcase',name=case,classname='healthcare_soc_top.native.'+a.profile),'failure',message=f'Incomplete native execution exit {rc}')
        ET.ElementTree(suite).write(out/'results.xml',encoding='utf-8',xml_declaration=True)
        (out/'semantic_results.json').write_text(json.dumps({'profile':a.profile,'provisional':a.provisional,'timed_out':rc==124,'cases':{c:'FAIL' for c in tests},'failures':{'execution':f'No summary; exit {rc}'}},indent=2)+'\n')
        return 1
    summary=json.loads((work/'native_summary.json').read_text());failures={}
    def expect(case,condition,detail):
        if not condition:failures.setdefault(case,[]).append(detail)
    memory=rows(work/'ddr_memory.csv')
    for key,hz in [('sys_edges',50000000),('ui_edges',100000000),('pixel_edges',74250000)]:
        expect(CASES[0],abs(summary[key]-summary['sim_ps']*hz/1e12)<2, f'{key} clock count/frequency mismatch')
    expect(CASES[0],summary['boot_ps']>0 and not summary['boot_error'],'boot_run absent or boot error')
    for ch in range(3):
        expected_memory=golden[str(ch)]['weights'].copy()
        if a.profile=='fault' and ch==0:expected_memory[0]^=1
        expect(CASES[0],[r['value'] for r in memory if r['channel']==ch]==expected_memory,f'DDR tile {ch} differs')
    if a.profile in ('accelerated','nominal'):
        consumed=rows(work/'samples.csv');specs=rows(work/'spectrogram.csv');results=rows(work/'results.csv');queues=rows(work/'queue.csv')
        expect(CASES[1],summary['counts']==[4096]*3 and summary['drops']==[0]*3 and summary['occupancy']==[0]*3,'accept/drop/remaining counts mismatch')
        expect(CASES[1],summary['spi_errors']==0 and summary['uart_errors']==0,'serial protocol errors')
        expect(CASES[3],len(results)==6 and not summary['ai_error'],'not exactly six valid fault-free results')
        for ch in range(3):
            g=golden[str(ch)];ss=[r for r in consumed if r['channel']==ch];qq=[r for r in queues if r['channel']==ch];sp=[r for r in specs if r['channel']==ch]
            expect(CASES[1],[r['value'] for r in ss]==g['samples'],f'channel{ch} sample sequence differs')
            expect(CASES[1],[r['value'] for r in qq]==g['samples'],f'channel{ch} queue accepted sequence differs')
            expect(CASES[2],[r['value'] for r in sp]==g['frames'][0]['spec']+g['frames'][1]['spec'],f'channel{ch} spectrogram bytes differ')
            for f in range(2):
                rr=[r for r in results if r['channel']==ch and r['frame']==f]
                expected_stamp=qq[(f+1)*2048-1]['timestamp'] if len(qq)>=(f+1)*2048 else -1
                expect(CASES[3],len(rr)==1 and rr[0]['epoch']==0 and rr[0]['class']==g['frames'][f]['class'] and rr[0]['model_id']==g['model_id'] and rr[0]['timestamp']==expected_stamp,f'channel{ch} frame{f} class/tag/model/acquisition timestamp mismatch')
                expect(CASES[3],all(r['frame']==f and r['epoch']==0 and r['timestamp']==expected_stamp for r in ss[f*2048:(f+1)*2048]),f'channel{ch} frame{f} consumed sample tags differ')
        expect(CASES[4],summary['spo2']==98 and summary['temp']==72 and summary['spo2_valid'] and summary['temp_valid'] and summary['i2c_errors']==0,'I2C vitals invalid')
        acks=rows(work/'i2c_ack.csv');expect(CASES[4],bool(acks) and all(r['sda']==0 for r in acks),'I2C NACK observed')
        expect(CASES[5],summary['captured_rgb'] and (work/'rtl_frame.ppm').stat().st_size>1280*720*3,'complete final-top RGB capture missing')
        # Build latency evidence from accepted acquisition and consumed outputs,
        # independently of the core's internal latency counters.
        latency=[]
        for ch in range(3):
            qq=[r for r in queues if r['channel']==ch];ss=[r for r in consumed if r['channel']==ch];sp=[r for r in specs if r['channel']==ch]
            for frame in range(2):
                rr=[r for r in results if r['channel']==ch and r['frame']==frame]
                if len(qq)>=(frame+1)*2048 and len(ss)>=(frame+1)*2048 and len(sp)>=(frame+1)*1024 and rr:
                    entry={'channel':ch,'frame':frame,'acquisition_first_ps':qq[frame*2048]['ps'],'acquisition_complete_ps':qq[(frame+1)*2048-1]['ps'],'sample_first_ps':ss[frame*2048]['ps'],'sample_last_ps':ss[(frame+1)*2048-1]['ps'],'spec_first_ps':sp[frame*1024]['ps'],'spec_last_ps':sp[(frame+1)*1024-1]['ps'],'result_ps':rr[0]['ps']}
                    entry['complete_to_result_ps']=entry['result_ps']-entry['acquisition_complete_ps'];entry['complete_to_last_pop_ps']=entry['sample_last_ps']-entry['acquisition_complete_ps'];latency.append(entry)
        (out/'latency.json').write_text(json.dumps(latency,indent=2)+'\n')
        # Optional UART evidence: validate complete packets; a final partial
        # packet at simulation termination is retained but is not a failure.
        transmitted=rows(work/'uart_tx.csv');packets=[];i=0;checksum_errors=0
        while i+133<=len(transmitted):
            part=transmitted[i:i+133];bb=[r['byte'] for r in part]
            if bb[:4]!=[195,60,1,128]:i+=1;continue
            valid=functools.reduce(operator.xor,bb,0)==0 and all(r['stop_ok'] for r in part)
            checksum_errors+=not valid;payload=bytes(bb[4:132]);fields={}
            if (snap/schema).exists():
                fieldmap=json.loads((snap/schema).read_text())['fields_by_byte_offset'];offsets=sorted(map(int,fieldmap))
                for n,offset in enumerate(offsets):
                    width=(offsets[n+1] if n+1<len(offsets) else 128)-offset
                    fields[fieldmap[str(offset)]]=int.from_bytes(payload[offset:offset+width],'little')
            packets.append({'first_byte_ps':part[0]['ps'],'last_byte_ps':part[-1]['ps'],'valid_checksum_and_stop':valid,'payload_hex':payload.hex(),'fields':fields});i+=133
        (out/'telemetry.json').write_text(json.dumps({'complete_packets':len(packets),'checksum_or_stop_errors':checksum_errors,'packets':packets},indent=2)+'\n')
        if summary['captured_rgb']:
            rgb=np.frombuffer((work/'rtl_frame.ppm').read_bytes()[-1280*720*3:],dtype=np.uint8).reshape(720,1280,3)
            colors,counts=np.unique(rgb.reshape(-1,3),axis=0,return_counts=True)
            visual={'width':1280,'height':720,'unique_colors':len(colors),'most_common_color_fraction':float(max(counts)/921600),'sha256':digest(work/'rtl_frame.ppm'),'description':'Actual final-top RGB at 74.25MHz simulation pixel clock; not physical HDMI'}
            expect(CASES[5],len(colors)>4 and visual['most_common_color_fraction']<0.98,'RGB is empty or almost uniform')
            (out/'rgb.json').write_text(json.dumps(visual,indent=2)+'\n')
    tests=[CASES[0]] if a.profile in ('benchmark','clocks') else CASES
    if a.profile=='clocks':
        tests+=['native_nominal_pixel_serial_clock_model']
        clocks=json.loads((work/'clock_observations.json').read_text());periods=[]
        for c,hz in zip(clocks,[74250000,371250000]):
            period=c['sum_period_ps']/(c['rises']-1);periods.append(period)
            expect(tests[1],abs(c['rises']-summary['sim_ps']*hz/1e12)<2 and abs(period-1e12/hz)<0.01 and c['max_period_ps']-c['min_period_ps']<=1,f"{c['name']} measured nominal clock-model frequency/period mismatch")
        expect(tests[1],abs(periods[0]/periods[1]-5)<0.00001,'Observed pixel/serial ratio is not5:1')
        (out/'clock_profile_results.json').write_text(json.dumps({'scope':'SIMULATION_ONLY nominal clock model, not physical/vendor PLL','observations':clocks,'average_period_ps':periods,'pixel_to_serial_period_ratio':periods[0]/periods[1]},indent=2)+'\n')
    if a.profile=='fault':
        tests=FAULT_CASES
        summary.update(json.loads((work/'fault_observation.json').read_text()))
        if CASES[0] in failures:failures[FAULT_CASES[0]]=failures.pop(CASES[0])
        expect(FAULT_CASES[0],0<summary['boot_ps']<summary['injection_ps'] and summary['injection_before']==golden['0']['weights'][0] and summary['injection_after']==(golden['0']['weights'][0]^1),'Postboot single-byte corruption not observed')
        expect(FAULT_CASES[1],summary['ai_error'] and summary['model_integrity_error'] and summary['fault_ps']>summary['injection_ps'] and summary['results']==0 and not summary['ready_after_injection'],'Corruption was not rejected by CRC integrity check before model readiness/results')
        expect(FAULT_CASES[1],summary['counts']==[2048,0,0] and summary['drops']==[0,0,0] and summary['spi_errors']==0,'Fault profile did not accept exactly one valid EEG wire frame')
        with (work/'ddr_events.csv').open() as f:ddr_events=list(csv.DictReader(f))
        prefetch_addresses=[int(r['address']) for r in ddr_events if r['event']=='cmd' and int(r['cmd'])==1 and summary['injection_ps']<int(r['ps'])<summary['fault_ps']]
        expect(FAULT_CASES[1],prefetch_addresses==list(range(0,512,32)),'First complete weight prefetch after corruption not observed')
        consumed=rows(work/'samples.csv');specs=rows(work/'spectrogram.csv')
        expect(FAULT_CASES[1],not consumed and not specs,'Corrupt weights allowed datapath processing')
    if a.profile in ('missing','mode'):
        from campaign_scoreboard import check_campaign
        tests=[CASES[0]]+check_campaign(a.profile,work,out,golden,summary,expect,rows)
    if continuous:
        from continuous_scoreboard import check_continuous
        tests=check_continuous(work,out,golden,summary,expect,rows,a.frames,a.sample_rate,a.replay_frames)
    if rc:failures.setdefault(tests[0],[]).append(f'Native simulation exit{rc}')
    after={rel:digest(snap/rel) for rel in wanted};manifest['snapshot_unchanged']=after==manifest['sources']
    if not manifest['snapshot_unchanged']:failures.setdefault(tests[0],[]).append('Snapshot sources changed during execution')
    manifest['sources_after']=after;manifest['live_source_changed']=[rel for rel in wanted if not (root/rel).exists() or digest(root/rel)!=manifest['sources'][rel]]
    manifest['runtime_inputs_after']={rel:digest(out/rel) for rel in manifest['runtime_inputs']}
    manifest['generated_models_after']={p.name:digest(p) for p in models.glob('*.v')}
    manifest['executable_sha256_after']=digest(exe);manifest['golden_sha256_after']=digest(out/'golden.json')
    if 'replay_golden_sha256' in manifest:
        manifest['replay_golden_sha256_after']=digest(out/'replay_golden.json');expect(tests[0],manifest['replay_golden_sha256_after']==manifest['replay_golden_sha256'],'Replay independent golden changed')
    expect(tests[0],manifest['runtime_inputs_after']==manifest['runtime_inputs'] and manifest['generated_models_after']==manifest['generated_model_sha256'] and manifest['executable_sha256_after']==manifest['executable_sha256'] and manifest['golden_sha256_after']==manifest['golden_sha256'],'Runtime input, model, executable, or oracle artifact changed')
    manifest['semantic_failures']=failures;manifest['summary']=summary
    (out/'semantic_results.json').write_text(json.dumps({'profile':a.profile,'provisional':a.provisional,'summary':summary,'cases':{case:('FAIL' if case in failures else 'PASS') for case in tests},'failures':failures},indent=2)+'\n')
    (out/'manifest_after.json').write_text(json.dumps(manifest,indent=2)+'\n')
    suite=ET.Element('testsuite',name='native_top_'+a.profile,tests=str(len(tests)),failures=str(sum(c in failures for c in tests)),time=str(summary['wall_seconds']))
    for case in tests:
        element=ET.SubElement(suite,'testcase',name=case,classname='healthcare_soc_top.native.'+a.profile)
        if case in failures:ET.SubElement(element,'failure',message='; '.join(failures[case])).text=json.dumps(failures[case])
    ET.ElementTree(suite).write(out/'results.xml',encoding='utf-8',xml_declaration=True)
    print(json.dumps({'summary':summary,'failures':failures,'snapshot_unchanged':manifest['snapshot_unchanged']},indent=2))
    return 1 if failures else 0
if __name__=='__main__':raise SystemExit(main())
