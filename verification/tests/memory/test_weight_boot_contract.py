"""Independent container builder and accepted-event DDR byte memory scoreboard."""
import binascii
import struct
from pathlib import Path
from collections import deque
import cocotb
from cocotb.triggers import Timer
from coverage.functional_coverage import cover
ROOT=Path(__file__).resolve().parents[2]

def fixture():
    image=bytearray(98816)
    image[:64]=struct.pack('<8sHHIII40s',b'BMEDWGT1',4,3,256,98816,0,b'\0'*40)
    for i,mod in enumerate(('eeg','ecg','emg')):
        payload=bytes(((j*37)^(j>>3)^(i*91))&255 for j in range(32768))
        off=512+32768*i
        image[64+64*i:128+64*i]=struct.pack('<16sHHIIII28s',(mod+'_cnn').encode(),1,0,off,0x10000*i,32768,binascii.crc32(payload),b'\0'*28)
        image[off:off+32768]=payload
    return image

def entries(image):
    result=[]
    for i in range(struct.unpack_from('<H',image,10)[0]):
        _,kind,_,off,addr,size,crc,_=struct.unpack_from('<16sHHIIII28s',image,64+i*64)
        result.append((kind,off,addr,size,crc))
    return result

async def step(d,**values):
    for n,v in values.items():getattr(d,n).value=v
    await Timer(5,unit='ns')
    names=('flash_ready','ddr_cmd_en','ddr_cmd','ddr_addr','ddr_wr_data_en','ddr_wr_data','ddr_wr_data_end','ddr_wr_data_mask','done','error','crc_error','model_crc_valid','eeg_model_crc','ecg_model_crc','emg_model_crc')
    b={n:int(getattr(d,n).value) for n in names}
    d.sys_clk.value=1;await Timer(5,unit='ns');d.sys_clk.value=0;await Timer(1,unit='ns')
    return b

async def reset(d):
    d.sys_clk.value=0
    await step(d,rst_n=0,start=0,flash_data=0,flash_valid=0,ddr_cmd_ready=0,ddr_wr_data_rdy=0,ddr_rd_data=0,ddr_rd_data_valid=0,ddr_rd_data_end=0)
    await step(d,rst_n=1)

async def run(d,image,storage_fault=False,hang=None,pauses=None,stop_at=None,trace=None):
    await reset(d);await step(d,start=1)
    pointer=0;cmdq=deque();dataq=deque();pending=None;mem={};writes=[];reads=[]
    pause_left=0;paused=set()
    if trace is not None:trace.update(header_seen=False,validated_entries=0,paused_cycles=0)
    s_clk=d.sys_clk;s_fval=d.flash_valid;s_fdata=d.flash_data;s_fready=d.flash_ready
    s_crdy=d.ddr_cmd_ready;s_drdy=d.ddr_wr_data_rdy;s_rval=d.ddr_rd_data_valid
    s_rend=d.ddr_rd_data_end;s_rdata=d.ddr_rd_data;s_cmd_en=d.ddr_cmd_en;s_cmd=d.ddr_cmd
    s_addr=d.ddr_addr;s_wen=d.ddr_wr_data_en;s_wdata=d.ddr_wr_data;s_wend=d.ddr_wr_data_end
    s_wmask=d.ddr_wr_data_mask;s_done=d.done;s_err=d.error;s_mcrc=d.model_crc_valid
    s_hval=d.header_valid;s_eval=d.entry_valid
    t5=Timer(5,unit='ns');t1=Timer(1,unit='ns')
    img_len=len(image)
    d.start.value=0
    for cycle in range(450000):
        cr=int(cycle%5!=0 and hang!='command');dr=int(cycle%7 not in (1,3) and hang!='data')
        valid=pending is not None and pending[0]==cycle
        if pauses and pointer in pauses and pointer not in paused:
            pause_left=pauses[pointer];paused.add(pointer)
        flash_valid=pointer<img_len and pause_left==0
        s_fval.value=1 if flash_valid else 0
        s_fdata.value=image[pointer] if pointer<img_len else 0
        s_crdy.value=cr;s_drdy.value=dr
        s_rval.value=1 if valid else 0
        s_rend.value=1 if (valid and hang!='end') else 0
        s_rdata.value=pending[1] if valid else 0
        await t5
        fready=int(s_fready.value);cmd_en=int(s_cmd_en.value);wen=int(s_wen.value)
        done=int(s_done.value);err=int(s_err.value);mcrc=int(s_mcrc.value)
        cmd_op=int(s_cmd.value) if cmd_en else 0
        cmd_addr=int(s_addr.value) if cmd_en else 0
        wdata=int(s_wdata.value) if wen else 0
        wmask=int(s_wmask.value) if wen else 0
        wend=int(s_wend.value) if wen else 0
        if trace is not None:
            trace['header_seen'] |= bool(int(s_hval.value))
            trace['validated_entries'] += int(s_eval.value)
            trace['paused_cycles'] += int(pause_left>0)
        if done or err or (stop_at is not None and pointer+(1 if (fready and flash_valid) else 0)>=stop_at):
            b={n:int(getattr(d,n).value) for n in ('flash_ready','ddr_cmd_en','ddr_cmd','ddr_addr','ddr_wr_data_en','ddr_wr_data','ddr_wr_data_end','ddr_wr_data_mask','done','error','crc_error','model_crc_valid','eeg_model_crc','ecg_model_crc','emg_model_crc')}
        s_clk.value=1;await t5;s_clk.value=0;await t1
        if pause_left:pause_left-=1
        if fready and flash_valid:pointer+=1
        if valid:pending=None
        if cmd_en and cr:
            if cmd_op==0:cmdq.append(cmd_addr)
            else:
                assert cmd_op==1 and pending is None and not cmdq and not dataq
                addr=cmd_addr;reads.append(addr)
                val=int.from_bytes(bytes(mem.get(addr+k,0xD7) for k in range(32)),'little')
                if storage_fault and addr==0x10000+32:val^=1<<87
                if hang!='read':pending=(cycle+3,val)
        if wen and dr:
            assert wend
            dataq.append((wdata,wmask))
        while cmdq and dataq:
            addr=cmdq.popleft();val,mask=dataq.popleft()
            writes.append(addr)
            for k in range(32):
                if not (mask>>k)&1:mem[addr+k]=(val>>(8*k))&255
        if not done:assert not mcrc,'expected CRC cannot be valid before all readbacks'
        if err:assert not mcrc,'fault must invalidate expected CRCs'
        if stop_at is not None and pointer>=stop_at:
            assert not err and not done and not mcrc
            return b,mem,writes,reads,pointer
        if done or err:
            return b,mem,writes,reads,pointer
    raise AssertionError('boot failed to terminate')

@cocotb.test()
async def rom_to_ddr_readback_and_guards(d):
    actual=bytes(int(x,16) for x in (ROOT.parent/'rtl/roms/biomed_weights.hex').read_text().split())
    for image in (fixture(),actual):
        b,mem,writes,reads,pointer=await run(d,image)
        assert b['done'] and not b['error'] and not b['crc_error']
        expected={};expect_reads=[]
        for kind,off,addr,size,_ in entries(image):
            expected.update({addr+i:image[off+i] for i in range(size)})
            if kind==1:expect_reads.extend(range(addr,addr+32768,32))
        assert mem==expected,'all payload bytes and all untouched guard bytes'
        assert len(writes)==sum((r[3]+31)//32 for r in entries(image))
        assert reads==expect_reads and len(reads)==3072
        assert pointer==struct.unpack_from('<I',image,16)[0]
        assert int(d.entries_loaded.value)==len(entries(image))
        assert b['model_crc_valid']
        for _,off,addr,size,crc in entries(image):
            if addr in (0,0x10000,0x20000):
                key={0:'eeg_model_crc',0x10000:'ecg_model_crc',0x20000:'emg_model_crc'}[addr]
                assert b[key]==binascii.crc32(image[off:off+size])==crc
        for _ in range(4):
            held=await step(d,flash_valid=0,ddr_rd_data_valid=0)
            assert held['model_crc_valid'] and not held['error']
        await reset(d)
        assert not int(d.model_crc_valid.value)
        assert int(d.eeg_model_crc.value)==int(d.ecg_model_crc.value)==int(d.emg_model_crc.value)==0
    cover('completion.weight_boot.rom_readback_48_reads')

@cocotb.test()
async def input_crc_and_storage_crc_faults(d):
    for off in (512,16896,33279):
        image=fixture();image[off]^=1
        b,*_=await run(d,image)
        assert b['error'] and b['crc_error'] and not b['done']
    b,mem,writes,reads,_=await run(d,fixture(),storage_fault=True)
    assert b['error'] and b['crc_error'] and len(writes)==3072 and len(reads)==2048
    cover('completion.weight_boot.input_and_storage_crc')
    for _ in range(10):
        b=await step(d,start=1,ddr_rd_data_valid=1,ddr_rd_data_end=1)
        assert b['error'] and not b['done'] and not b['ddr_cmd_en'] and not b['ddr_wr_data_en']

@cocotb.test()
async def parser_negative_matrix_no_writes(d):
    cases=[]
    def mutation(name,offset,fmt,value):
        image=fixture();struct.pack_into(fmt,image,offset,value);cases.append((name,image))
    mutation('magic',0,'B',0)
    mutation('version',8,'H',3)
    for count in (0,1,8,9):mutation(f'count{count}',10,'H',count)
    mutation('tablelength',12,'I',114689)
    mutation('image_small',16,'I',255)
    mutation('image_large',16,'I',114689)
    mutation('image_trailing_declared',16,'I',98817)
    mutation('header_reserved',24,'B',1)
    mutation('kind',80,'H',99)
    mutation('entry_reserved',82,'H',1)
    mutation('zero_offset',84,'I',0)
    mutation('payload_unaligned',84,'I',257)
    mutation('payload_overlap',148,'I',512)
    mutation('range_wrap',84,'I',0xffffff00)
    mutation('dest_high',88,'I',0x20000000)
    mutation('dest_unaligned',88,'I',1)
    mutation('dest_wrong',88,'I',0x5000)
    mutation('zero_size',92,'I',0)
    mutation('size_wrong',92,'I',32767)
    mutation('size_wrap',92,'I',0xffffffff)
    mutation('entry_tail',100,'B',1)
    mutation('wrong_name',64,'B',ord('x'))
    image=fixture();image[128:192]=image[64:128];struct.pack_into('<I',image,148,33280);cases.append(('duplicate_model',image))
    image=fixture();struct.pack_into('<H',image,10,2);struct.pack_into('<I',image,12,192);cases.append(('missing_model',image))
    cases.append(('truncated_header',fixture()[:20]));cases.append(('truncated_table',fixture()[:170]))
    for name,image in cases:
        b,_,writes,reads,_=await run(d,image)
        assert b['error'] and not b['done'],name
        assert writes==[] and reads==[],name
        cover(f'completion.weight_boot.parser.{name}')

@cocotb.test()
async def finite_stream_write_read_watchdogs(d):
    for hang in ('command','data','read','end'):
        b,*_=await run(d,fixture(),hang=hang)
        assert b['error'] and not b['done'],hang
        cover(f'completion.weight_boot.watchdog.{hang}')
    b,*_=await run(d,fixture()[:600])
    assert b['error'] and not b['done']

@cocotb.test()
async def hardware_crc_known_answer_descriptor(d):
    image=fixture()+b'123456789'
    struct.pack_into('<H',image,10,4);struct.pack_into('<I',image,12,320);struct.pack_into('<I',image,16,len(image))
    image[256:320]=struct.pack('<16sHHIIII28s',b'image_meta',4,0,98816,0x32000,9,0xcbf43926,b'\0'*28)
    b,mem,writes,reads,_=await run(d,image)
    assert b['done'] and not b['error'] and len(reads)==3072
    assert bytes(mem[0x32000+i] for i in range(9))==b'123456789'
    cover('completion.weight_boot.crc_known_answer')

@cocotb.test()
async def isolated_parser_boundaries_and_partial_payload(d):
    original=fixture();cases=[]
    # A complete one-entry table and complete EEG payload. Only the required
    # three-model system policy prevents this otherwise valid image loading.
    one=bytearray(256+32768);one[:128]=original[:128]
    struct.pack_into('<HII',one,10,1,128,len(one))
    struct.pack_into('<I',one,84,256);one[256:]=original[512:512+32768]
    cases.append(('count1_matching_table',one,True,1))
    # Eight entries are legal at the HEADER boundary (MAX_ENTRIES=8).
    eight=bytearray(114688);eight[:256]=original[:256]
    struct.pack_into('<HII',eight,10,8,576,len(eight))
    for i,off in enumerate((768,768+32768,768+65536)):struct.pack_into('<I',eight,84+64*i,off)
    struct.pack_into('<H',eight,144,99)
    cases.append(('count8_matching_table',eight,True,1))
    header=fixture();struct.pack_into('<I',header,84,0)
    cases.append(('overlap_header',header,True,0))
    table=fixture();struct.pack_into('<HI',table,10,7,512)
    struct.pack_into('<I',table,84,256)
    cases.append(('overlap_table',table,True,0))
    payload=fixture();struct.pack_into('<I',payload,148,16896)
    cases.append(('overlap_payload_distinct',payload,True,1))
    # The strict destination allowlist makes an isolated overlap checker
    # unreachable: aliasing ECG onto EEG also violates ECG's allowed address.
    destination=fixture();struct.pack_into('<I',destination,152,0)
    cases.append(('overlap_destination_allowlist',destination,True,1))
    for name,image,header_seen,validated in cases:
        trace={};b,mem,writes,reads,_=await run(d,image,trace=trace)
        assert b['error'] and not b['crc_error'] and not b['done'] and not b['model_crc_valid'],name
        assert not mem and not writes and not reads,name
        assert trace['header_seen']==header_seen and trace['validated_entries']==validated,(name,trace)
        cover(f'completion.weight_boot.corner.{name}',validated_entries=validated)
    for cut,expected_beats in ((600,2),(98815,3071)):
        b,mem,writes,reads,pointer=await run(d,original[:cut])
        assert b['error'] and not b['crc_error'] and not b['done'] and not b['model_crc_valid']
        assert pointer==cut and len(writes)==expected_beats and not reads
        allowed={addr+i:original[off+i] for _,off,addr,size,_ in entries(original) for i in range(size)}
        assert mem and all(addr in allowed and value==allowed[addr] for addr,value in mem.items())
        assert len(mem)==expected_beats*32
        cover('completion.weight_boot.corner.truncated_payload',cut=cut,accepted_beats=len(writes))

@cocotb.test()
async def declared_crc_pause_and_coordinated_partial_reset(d):
    image=fixture();struct.pack_into('<I',image,96,struct.unpack_from('<I',image,96)[0]^1)
    b,mem,writes,reads,pointer=await run(d,image)
    assert b['error'] and b['crc_error'] and not b['done'] and not b['model_crc_valid']
    assert writes==list(range(0,32768,32)) and not reads and pointer==33280
    assert bytes(mem[i] for i in range(32768))==image[512:33280]
    for _ in range(5):
        held=await step(d,start=1,flash_valid=1,ddr_rd_data_valid=0)
        assert held['error'] and held['crc_error'] and not held['model_crc_valid'] and not held['ddr_cmd_en'] and not held['ddr_wr_data_en']
    cover('completion.weight_boot.corner.wrong_declared_crc')
    trace={};image=fixture();pauses={20:7,170:11,400:13,600:15}
    b,mem,writes,reads,pointer=await run(d,image,pauses=pauses,trace=trace)
    assert b['done'] and b['model_crc_valid'] and not b['error'] and not b['crc_error']
    assert trace['paused_cycles']==sum(pauses.values()) and pointer==len(image)
    assert len(writes)==len(reads)==3072
    expected={addr+i:image[off+i] for _,off,addr,size,_ in entries(image) for i in range(size)}
    assert mem==expected
    cover('completion.weight_boot.corner.bounded_rom_pause',pause_cycles=list(pauses.values()))
    for cut in (20,170,600):
        b,mem,writes,reads,pointer=await run(d,image,stop_at=cut)
        assert pointer==cut and not reads
        assert all(addr in expected and value==expected[addr] for addr,value in mem.items())
        # This is a coordinated loader/writer/controller-model reset: the
        # following fresh run also discards model queues and pending responses.
        await reset(d)
        for _ in range(5):
            idle=await step(d,start=0,flash_valid=0,ddr_cmd_ready=1,ddr_wr_data_rdy=1)
            assert not any(idle[key] for key in ('error','crc_error','done','model_crc_valid','ddr_cmd_en','ddr_wr_data_en'))
        assert int(d.entries_loaded.value)==0
        b,mem,writes,reads,pointer=await run(d,image)
        assert b['done'] and b['model_crc_valid'] and not b['error'] and not b['crc_error']
        assert mem==expected and len(writes)==len(reads)==3072 and pointer==len(image)
        cover('completion.weight_boot.corner.coordinated_partial_reset',cut=cut)
