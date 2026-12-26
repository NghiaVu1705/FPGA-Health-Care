"""Real independent clocks. Model commits only actual native handshakes."""
import os
import random
from collections import deque
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge,RisingEdge,Timer
from coverage.functional_coverage import cover

class Native:
    def __init__(self,d,seed=1,unit=1):
        self.d=d;self.rng=random.Random(seed);self.unit=unit
        self.mem={};self.commands=[];self.accepted_data=[];self.cmdq=deque();self.dataq=deque();self.pending=None
        self.cycle=0;self.error=None;self.stall=False;self.unsolicited=False;self.drop_reads=False;self.end_bad=False;self.instant=False
    async def run(self):
        d=self.d
        while True:
            await FallingEdge(d.ui_clk)
            self.cycle+=1
            if not int(d.rst_n.value):
                self.cmdq.clear();self.dataq.clear();self.pending=None
            cr=0 if self.stall else int(self.cycle%5 in (0,2,4))
            dr=0 if self.stall else int(self.cycle%7 in (1,3,5))
            valid=self.unsolicited or (self.pending is not None and self.pending[0]<=self.cycle)
            value=self.pending[1] if self.pending else 0x8179
            instant=self.instant and cr and int(d.m_cmd_en.value) and int(d.m_cmd.value)==1
            if instant:
                valid=True
                address=int(d.m_addr.value)*self.unit
                value=int.from_bytes(bytes(self.mem.get(address+i,0xC5) for i in range(32)),'little')
            d.m_cmd_ready.value=cr;d.m_wr_data_rdy.value=dr
            d.m_rd_data_valid.value=valid;d.m_rd_data_end.value=valid and not self.end_bad;d.m_rd_data.value=value
            await Timer(1,unit='ns')
            c=int(d.m_cmd_en.value) and cr;w=int(d.m_wr_data_en.value) and dr
            cmd=int(d.m_cmd.value);addr=int(d.m_addr.value)*self.unit
            data=int(d.m_wr_data.value);mask=int(d.m_wr_data_mask.value)
            await RisingEdge(d.ui_clk)
            if valid:self.pending=None
            if c:
                self.commands.append((cmd,addr))
                if cmd==0:self.cmdq.append(addr)
                else:
                    assert cmd==1 and self.pending is None and not self.cmdq and not self.dataq
                    val=int.from_bytes(bytes(self.mem.get(addr+i,0xC5) for i in range(32)),'little')
                    if not self.drop_reads and not instant:self.pending=(self.cycle+self.rng.randrange(1,5),val)
            if w:
                assert int(d.m_wr_data_end.value)
                self.accepted_data.append((data,mask));self.dataq.append((data,mask))
            while self.cmdq and self.dataq:
                addr=self.cmdq.popleft();data,mask=self.dataq.popleft()
                for i in range(32):
                    if not (mask>>i)&1:self.mem[addr+i]=(data>>(8*i))&255

async def sysstep(d,**values):
    await FallingEdge(d.sys_clk)
    for n,v in values.items():getattr(d,n).value=v
    await Timer(1,unit='ns')
    b={n:int(getattr(d,n).value) for n in ('s_cmd_ready','s_wr_data_rdy','s_rd_data_valid','s_rd_data','s_rd_data_end','busy','error','calib_complete_sys')}
    await RisingEdge(d.sys_clk);await Timer(1,unit='ns')
    return b
async def reset(d):
    await sysstep(d,rst_n=0,ui_rst_n=0,ui_calib_complete=0,s_cmd=0,s_cmd_en=0,s_addr=0,s_wr_data=0,s_wr_data_en=0,s_wr_data_end=0,s_wr_data_mask=0)
    for _ in range(4):await sysstep(d)
    await sysstep(d,rst_n=1,ui_rst_n=1,ui_calib_complete=1)
    for _ in range(12):await sysstep(d)
    assert int(d.calib_complete_sys.value)
async def transact(d,cmd,addr,data=0,mask=0,order=0):
    ca=da=False;resp=None
    for cycle in range(240):
        ce=not ca and (order!=1 or cycle>=4)
        de=cmd==0 and not da and (order!=2 or cycle>=4)
        b=await sysstep(d,s_cmd=cmd,s_addr=addr,s_cmd_en=ce,s_wr_data=data,s_wr_data_mask=mask,s_wr_data_end=1,s_wr_data_en=de)
        if ce and b['s_cmd_ready']:ca=True
        if de and b['s_wr_data_rdy']:da=True
        if b['s_rd_data_valid']:
            assert resp is None and b['s_rd_data_end'];resp=b['s_rd_data']
        assert not b['error']
        if ca and (cmd==1 or da) and not int(d.busy.value):
            # response valid is registered on this completion edge
            if int(d.s_rd_data_valid.value):
                assert resp is None;resp=int(d.s_rd_data.value);assert int(d.s_rd_data_end.value)
            await sysstep(d,s_cmd_en=0,s_wr_data_en=0)
            return resp
    raise AssertionError('bridge transaction did not finish')

@cocotb.test()
async def asynchronous_clock_sweep_lossless_transactions(d):
    d.rst_n.value=0;d.ui_rst_n.value=0;d.ui_calib_complete.value=0
    seed=int(os.getenv('COCOTB_RANDOM_SEED','1'))
    unit=int(os.getenv('COMPLETION_NATIVE_UNIT','1'))
    sysclock=cocotb.start_soon(Clock(d.sys_clk,20,unit='ns').start())
    for period in (13,17,31):
        ui=cocotb.start_soon(Clock(d.ui_clk,period,unit='ns').start())
        model=Native(d,seed,unit)
        driver=cocotb.start_soon(model.run())
        await reset(d)
        expected={}
        for k,addr in enumerate((0,32,64,0x1000,0x2000,0x1ffe0,0x20000,0x3ffe0)):
            word=bytes(((addr+i)*29^(addr>>8)^k*41)&255 for i in range(32))
            mask=(1<<k)-1
            await transact(d,0,addr,int.from_bytes(word,'little'),mask,k%3)
            expected.update({addr+i:v for i,v in enumerate(word) if not (mask>>i)&1})
            read=await transact(d,1,addr)
            assert read==int.from_bytes(bytes(expected.get(addr+i,0xC5) for i in range(32)),'little')
        assert model.mem==expected and len(model.commands)==16 and len(model.accepted_data)==8
        assert not model.cmdq and not model.dataq
        cover(f'completion.ddr_cdc.period.{period}')
        cover(f'completion.ddr_cdc.native_unit.{unit}')
        driver.cancel();ui.cancel()
    sysclock.cancel()

@cocotb.test()
async def one_sided_reset_calibration_loss_and_late_quarantine(d):
    d.rst_n.value=0;d.ui_rst_n.value=0;d.ui_calib_complete.value=0
    sc=cocotb.start_soon(Clock(d.sys_clk,20,unit='ns').start())
    uc=cocotb.start_soon(Clock(d.ui_clk,13,unit='ns').start())
    model=Native(d);driver=cocotb.start_soon(model.run())
    for fault in ('ui_reset','calib_loss','timeout','unsolicited'):
        model.stall=False;model.unsolicited=False
        await reset(d)
        if fault in ('ui_reset','calib_loss','timeout'):
            model.stall=True
            await sysstep(d,s_cmd_en=1,s_cmd=1,s_addr=0x2000)
            await sysstep(d,s_cmd_en=0)
        if fault=='ui_reset':d.ui_rst_n.value=0
        if fault=='calib_loss':d.ui_calib_complete.value=0
        if fault=='unsolicited':model.unsolicited=True
        for _ in range(300):
            b=await sysstep(d)
            if b['error']:break
        assert int(d.error.value),fault
        d.ui_rst_n.value=1;d.ui_calib_complete.value=1
        model.stall=False;model.unsolicited=True
        for _ in range(10):
            b=await sysstep(d,s_cmd_en=1,s_wr_data_en=1,s_cmd=0,s_wr_data_end=1)
            assert b['error'] and not b['s_cmd_ready'] and not b['s_wr_data_rdy'] and not b['s_rd_data_valid']
            assert not int(d.m_cmd_en.value) and not int(d.m_wr_data_en.value)
        cover(f'completion.ddr_cdc.quarantine.{fault}')
    driver.cancel();uc.cancel();sc.cancel()

@cocotb.test()
async def bounded_ui_clock_pause_preserves_transaction(d):
    d.rst_n.value=0;d.ui_rst_n.value=0;d.ui_calib_complete.value=0
    sc=cocotb.start_soon(Clock(d.sys_clk,20,unit='ns').start())
    uc=cocotb.start_soon(Clock(d.ui_clk,17,unit='ns').start())
    model=Native(d,unit=int(os.getenv('COMPLETION_NATIVE_UNIT','1')))
    driver=cocotb.start_soon(model.run())
    await reset(d)
    model.stall=True
    transfer=cocotb.start_soon(transact(d,0,0x3000,int.from_bytes(bytes(range(32)),'little')))
    await Timer(180,unit='ns')
    uc.cancel()
    await Timer(800,unit='ns')
    assert int(d.busy.value) and not int(d.error.value)
    uc=cocotb.start_soon(Clock(d.ui_clk,17,unit='ns').start())
    model.stall=False
    await transfer
    assert model.commands==[(0,0x3000)] and len(model.accepted_data)==1
    assert bytes(model.mem[0x3000+i] for i in range(32))==bytes(range(32))
    cover('completion.ddr_cdc.bounded_clock_pause')
    driver.cancel();uc.cancel();sc.cancel()

@cocotb.test()
async def malformed_source_partial_mailbox_and_read_watchdogs(d):
    d.rst_n.value=0;d.ui_rst_n.value=0;d.ui_calib_complete.value=0
    sc=cocotb.start_soon(Clock(d.sys_clk,20,unit='ns').start())
    uc=cocotb.start_soon(Clock(d.ui_clk,13,unit='ns').start())
    model=Native(d);driver=cocotb.start_soon(model.run())
    for fault in ('opcode','unaligned','read_with_data','bad_write_end','cmd_only','data_only','read_timeout','missing_end'):
        model.drop_reads=False;model.end_bad=False
        await reset(d)
        cmd=7 if fault=='opcode' else (1 if fault in ('read_with_data','read_timeout','missing_end') else 0)
        addr=1 if fault=='unaligned' else 0x2000
        de=fault in ('read_with_data','bad_write_end','data_only')
        model.drop_reads=fault=='read_timeout';model.end_bad=fault=='missing_end'
        await sysstep(d,s_cmd=cmd,s_addr=addr,s_cmd_en=fault!='data_only',s_wr_data_en=de,s_wr_data_end=fault!='bad_write_end')
        await sysstep(d,s_cmd_en=0,s_wr_data_en=0)
        for _ in range(300):
            b=await sysstep(d)
            if b['error']:break
        assert int(d.error.value),fault
        cover(f'completion.ddr_cdc.reject.{fault}')
    model.drop_reads=False;model.end_bad=False;model.instant=True
    await reset(d)
    assert await transact(d,1,0x2000)==int.from_bytes(bytes([0xC5])*32,'little')
    cover('completion.ddr_cdc.zero_latency_read')
    driver.cancel();uc.cancel();sc.cancel()
