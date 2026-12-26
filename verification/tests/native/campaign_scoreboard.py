"""Independent real-pin missing-source and live/replay campaign scoreboards."""
import csv,json
from collections import defaultdict

MISSING_CASES=['native_missing_eeg_oracle','native_missing_partial_health','native_missing_no_empty_prefetch','native_missing_wave_continues']
MODE_CASES=['native_mode_button_epochs','native_mode_queue_flush_and_no_mix','native_mode_replay_oracles','native_mode_cancel_no_old_commit','native_mode_simultaneous_ready_fairness','native_mode_return_live','native_phase_observations']

def make_replay_golden(snap,out,golden,spectrogram,cnn_forward,decode_weight_image,ham,tw,np):
    result={}
    for ch,name in enumerate(['eeg','ecg','emg']):
        words=[int(line.split('//')[0].strip(),16) for line in (snap/f'rtl/roms/replay_{name}.hex').read_text().splitlines() if line.split('//')[0].strip()]
        if len(words)!=6144 or any(w<0 or w>65535 for w in words):raise RuntimeError('Replay ROM width/depth mismatch')
        signed=[w-65536 if w>=32768 else w for w in words]
        params=decode_weight_image(golden[str(ch)]['weights'],6)
        for case in range(1,4):
            wire=signed[(case-1)*2048:case*2048]
            spec=spectrogram(np.array(wire,dtype=np.int16),ham,tw);cnn=cnn_forward(spec,params)
            result[f'{case}:{ch}']={'samples':wire,'spec':spec.reshape(-1).tolist(),'class':int(cnn['class']),'logits':[int(v) for v in cnn['logits']]}
    (out/'replay_golden.json').write_text(json.dumps(result,indent=2)+'\n')

def check_campaign(profile,work,out,golden,summary,expect,rows):
    samples=rows(work/'samples.csv');specs=rows(work/'spectrogram.csv');results=rows(work/'results.csv');queues=rows(work/'queue.csv')
    control=rows(work/'control.csv');grants=rows(work/'reservations.csv');display=rows(work/'display_frames.csv')
    with (work/'ddr_events.csv').open() as f:ddr=list(csv.DictReader(f))
    cases=MISSING_CASES if profile=='missing' else MODE_CASES
    expect(cases[0],not summary['ai_error'] and not summary['boot_error'] and summary['drops']==[0,0,0] and summary['spi_errors']==0 and summary['uart_errors']==0,'Unexpected protocol, drop, boot or AI fault')
    if profile=='missing':
        g=golden['0'];r=results[0] if len(results)==1 else {}
        expect(cases[0],summary['counts']==[2112,0,0] and summary['occupancy']==[64,0,0],'Expected one EEG frame plus64-sample continuing waveform tail')
        expect(cases[0],[x['value'] for x in queues]==g['samples'][:2112] and all(x['channel']==0 for x in queues),'EEG queue differs from wire')
        expect(cases[0],[x['value'] for x in samples]==g['samples'][:2048] and all(x['channel']==0 for x in samples),'EEG consumed frame differs')
        expect(cases[0],[x['value'] for x in specs]==g['frames'][0]['spec'],'EEG spectrogram differs')
        expect(cases[0],len(results)==1 and r['channel']==0 and r['epoch']==0 and r['frame']==0 and r['class']==g['frames'][0]['class'] and r['model_id']==g['model_id'] and r['timestamp']==queues[2047]['timestamp'],'Expected exactly one independently matched EEG result/tag')
        after=[x for x in control if results and x['ps']>r['ps']+1000000]
        expect(cases[1],bool(after) and all(x['decision_valid']==0 and x['health']==4 and x['source_valid']==0b10011 and x['source_stale']==0 and x['source_error']==0 for x in after),'Missing ECG/EMG must remain invalid; EEG+vitals gives PARTIAL mask10011')
        expect(cases[1],summary['spo2_valid'] and summary['temp_valid'] and summary['spo2']==98 and summary['temp']==72 and summary['i2c_errors']==0,'Vitals did not arrive through I2C')
        addresses=[int(x['address']) for x in ddr if x['event']=='cmd' and int(x['cmd'])==1 and int(x['ps'])>summary['boot_ps']]
        expect(cases[2],addresses==list(range(0,512,32)) and len(grants)==1 and grants[0]['channel']==0,'Empty ECG/EMG prefetch or extra EEG prefetch occurred')
        before_tail=[x for x in control if 50000000000<=x['ps']<60000000000];after_tail=[x for x in control if x['ps']>63000000000]
        expect(cases[3],bool(before_tail) and bool(after_tail) and before_tail[-1]['wave_ptr']==0 and after_tail[-1]['wave_ptr']==64 and after_tail[-1]['wave_count']==2048 and after_tail[-1]['wave_drops']==0,'Waveform did not continue accepting the partial tail after result')
        expect(cases[3],summary['captured_rgb'] and any(x['health']==4 and x['sources']==0b10011 and not x['decision_valid'] for x in display),'Actual PARTIAL RGB/display snapshot missing')
        (out/'campaign_results.json').write_text(json.dumps({'profile':profile,'result_count':len(results),'after_result_mask':after[-1] if after else None,'read_addresses':addresses,'display':display},indent=2)+'\n')
        return cases

    replay=json.loads((out/'replay_golden.json').read_text())
    transitions=[]
    for x in control:
        if not transitions or x['epoch']!=transitions[-1]['epoch']:transitions.append(x)
    triggers=[x for x in control if x['trigger']]
    expect(cases[0],[(x['epoch'],x['replay_case']) for x in transitions]==[(0,0),(1,1),(2,2),(3,3),(4,0)] and len(triggers)==4,'Debounce must reject bounces and accept exactly four held presses')
    for i,x in enumerate(transitions[1:]):
        press=[5,13,21,29][i]*1000000000
        expect(cases[0],press+1300000000<=x['ps']<=press+1400000000,'Debounced mode transition outside expected1.3–1.4ms latency')
        expect(cases[1],all(x[f'{n}_flush']==i+1 and x[f'{n}_occ']==0 for n in ['eeg','ecg','emg']),'Mode flush did not clear all queue occupancies and increment counters')
    expect(cases[1],len(transitions)>1 and transitions[1]['eeg_flushed']==32,'Initial32 live samples were not flushed')
    by_queue=defaultdict(list);by_sample=defaultdict(list);by_spec=defaultdict(list)
    for x in queues:by_queue[x['epoch'],x['channel']].append(x)
    for x in samples:by_sample[x['epoch'],x['channel'],x['frame']].append(x)
    for x in specs:by_spec[x['epoch'],x['channel'],x['frame']].append(x)
    for (epoch,ch),qq in by_queue.items():
        wire=replay[f'{epoch}:{ch}']['samples'] if epoch in (1,2,3) else golden[str(ch)]['samples']
        expected=[wire[i%2048] for i in range(len(qq))] if epoch in (1,2,3) else wire[:len(qq)]
        expect(cases[1],[x['value'] for x in qq]==expected and all(x['replay_case']==(epoch if epoch in (1,2,3) else 0) for x in qq),f'Queue mixes/skips ROM or wire samples at epoch{epoch} ch{ch}')
    expect(cases[1],len(by_queue[0,0])==32 and len(by_queue[4,0])==2048 and not by_queue[4,1] and not by_queue[4,2],'Live initial/final input ownership mismatch')
    grant_map={};ordinal=defaultdict(int)
    for g in grants:
        key=(g['epoch'],g['channel'],g['frame']);grant_map[key]=g
        qq=by_queue[g['epoch'],g['channel']];index=ordinal[g['epoch'],g['channel']];ordinal[g['epoch'],g['channel']]+=1
        expect(cases[1],len(qq)>=(index+1)*2048 and g['timestamp']==qq[(index+1)*2048-1]['timestamp'],'Reservation acquisition timestamp differs from completed input frame')
    for key,ss in by_sample.items():
        epoch,ch,frame=key;expected=replay[f'{epoch}:{ch}']['samples'] if epoch in (1,2,3) else golden[str(ch)]['samples'][:2048]
        expect(cases[2],key in grant_map and len(ss)<=2048 and [x['value'] for x in ss]==expected[:len(ss)],f'Consumed mixed/incorrect frame {key}')
        expect(cases[2],key in grant_map and all(x['timestamp']==grant_map[key]['timestamp'] for x in ss),f'Consumed timestamp changed {key}')
    for key,sp in by_spec.items():
        epoch,ch,frame=key;expected=replay[f'{epoch}:{ch}']['spec'] if epoch in (1,2,3) else golden[str(ch)]['frames'][0]['spec']
        expect(cases[2],len(sp)<=1024 and [x['value'] for x in sp]==expected[:len(sp)],f'Spectrogram mismatch {key}')
    result_keys=set()
    for r in results:
        key=(r['epoch'],r['channel'],r['frame']);epoch,ch,frame=key
        expected=replay[f'{epoch}:{ch}'] if epoch in (1,2,3) else golden[str(ch)]['frames'][0]
        expect(cases[2],key not in result_keys and key in grant_map and len(by_sample[key])==2048 and len(by_spec[key])==1024 and r['class']==expected['class'] and r['model_id']==golden[str(ch)]['model_id'] and r['timestamp']==grant_map[key]['timestamp'],f'Result class/tag/oracle mismatch {key}')
        result_keys.add(key)
    expect(cases[2],all(any(r['epoch']==epoch and r['channel']==ch for r in results) for epoch in (1,2,3) for ch in range(3)),'Every replay case must commit all three independently checked modalities')
    for t in triggers:
        expect(cases[3],all(r['epoch']>t['epoch'] for r in results if r['ps']>=t['ps']),'Old-epoch result committed after cancellation')
    canceled=[key for key in grant_map if key not in result_keys and key[0] in (1,2,3)]
    expect(cases[3],bool(canceled) and any(x['ai_busy'] for x in triggers[1:]),'No in-flight replay transaction cancellation was exercised')
    # Independently reconstruct queue frame IDs from complete consumption and
    # external-button flushes. Reservations themselves do not increment IDs.
    events=[(g['ps'],0,'grant',g) for g in grants]+[(t['ps'],1,'flush',t) for t in triggers]
    events += [(ss[-1]['ps'],1,'pop',{'channel':key[1]}) for key,ss in by_sample.items() if len(ss)==2048]
    frame_ids=[0,0,0]
    for _,_,kind,x in sorted(events,key=lambda x:(x[0],x[1])):
        if kind=='flush':frame_ids=[v+1 for v in frame_ids]
        elif kind=='pop':frame_ids[x['channel']]+=1
        else:expect(cases[1],x['frame']==frame_ids[x['channel']],f'Queue frame ID not explained by last-pop/flush {x}')
    rr=0;all_ready=0
    for g in grants:
        mask=g['ready_mask'];expected=next((rr+i)%3 for i in range(3) if mask&(1<<((rr+i)%3)))
        expect(cases[4],g['channel']==expected,'Round-robin grant did not choose next ready channel')
        rr=(g['channel']+1)%3;all_ready+=mask==7
    expect(cases[4],all_ready>=3 and all(any(g['epoch']==epoch and g['ready_mask']==7 for g in grants) for epoch in (1,2,3)),'All-three-ready scenario missing from a replay case')
    final=[r for r in results if r['epoch']==4]
    expect(cases[5],len(final)==1 and final[0]['channel']==0 and summary['occupancy']==[0,0,0] and control[-1]['replay_case']==0 and all(control[-1][f'{n}_flush']==4 for n in ['eeg','ecg','emg']),'Return to live did not produce exactly one clean EEG frame')
    expect(cases[5],summary['captured_rgb'] and any(x['epoch']==4 and x['health']==4 for x in display),'Final live PARTIAL display frame missing')
    with (work/'phase_observations.csv').open() as f:phases=list(csv.DictReader(f))
    for name in ['frame_ready','cache_done','model_ready','decision_update','display_frame_latch']:
        expect(cases[6],any(x['phase']==name for x in phases),f'Missing observed phase {name}')
    transactions=[]
    for r in results:
        key=(r['epoch'],r['channel'],r['frame']);ss=by_sample[key];sp=by_spec[key];g=grant_map[key]
        found={name:[int(x['ps']) for x in phases if x['phase']==name and (int(x['epoch']),int(x['channel']),int(x['frame']))==key] for name in ['cache_done','model_ready']}
        valid=len(found['cache_done'])==1 and len(found['model_ready'])==1 and bool(ss) and bool(sp)
        expect(cases[6],valid,f'Missing unique cache/model phase for committed transaction {key}')
        if valid:
            t={'epoch':key[0],'channel':key[1],'frame':key[2],'reserve_ps':g['ps'],'cache_done_ps':found['cache_done'][0],'model_ready_ps':found['model_ready'][0],'sample_first_ps':ss[0]['ps'],'sample_last_ps':ss[-1]['ps'],'spec_first_ps':sp[0]['ps'],'spec_last_ps':sp[-1]['ps'],'result_ps':r['ps']}
            expect(cases[6],t['reserve_ps']<t['cache_done_ps']<t['model_ready_ps']<=t['sample_first_ps']<=t['sample_last_ps']<t['spec_first_ps']<=t['spec_last_ps']<t['result_ps'],f'Phase order invalid {key}')
            transactions.append(t)
    (out/'campaign_latency.json').write_text(json.dumps(transactions,indent=2)+'\n')
    (out/'campaign_results.json').write_text(json.dumps({'profile':profile,'transitions':transitions,'results':results,'all_three_ready_grants':all_ready,'canceled_transactions':canceled,'display':display,'phase_counts':{name:sum(x['phase']==name for x in phases) for name in set(x['phase'] for x in phases)}},indent=2)+'\n')
    return cases
