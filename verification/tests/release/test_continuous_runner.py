"""Strict new-demo runner negative fixtures; no DUT or historical edits."""
import copy,json,re,sys
from pathlib import Path
import pytest
ROOT=Path(__file__).resolve().parents[3];sys.path.insert(0,str(ROOT/'verification/scripts'))
from evidence import EvidenceError,source_snapshot
from run_continuous import campaign,validate_registry
@pytest.fixture(autouse=True)
def fixture_tool_inventory(monkeypatch):
 # These tests execute real command fixtures, not the host's FPGA tool campaign.
 monkeypatch.setattr('run_continuous.tool_inventory',lambda:{'scope':'runner fixture only'})
GOOD='<testsuite><testcase name="real_check"/></testsuite>'
def fixture(mode):
 code="from pathlib import Path; import time; "
 xml=GOOD
 if mode=='skip':xml='<testsuite><testcase name="real_check"><skipped/></testcase></testsuite>'
 if mode=='fail':xml='<testsuite><testcase name="real_check"><failure/></testcase></testsuite>'
 if mode=='empty':xml='<testsuite/>'
 if mode=='extra':xml='<testsuite><testcase name="real_check"/><testcase name="other"/></testsuite>'
 if mode!='missing':code+="Path(r'{run}/results.xml').write_text("+repr(xml)+"); "
 if mode=='timeout':code+='time.sleep(10); '
 if mode=='exit':code+='raise SystemExit(3); '
 if mode=='drift':code+="Path(r'{root}/rtl/a.v').write_text('changed'); "
 s={'implemented':True,'scope':'runner fixture','argv':[sys.executable,'-c',code],'timeout':.1 if mode=='timeout' else 10,'seeds':[1],'evidence':[{'kind':'junit','path':'results.xml','expected':['real_check']}]}
 if mode=='tool':s['argv']=['/missing/never_tool']
 return {'schema_version':1,'scope':'CONTINUOUS_DEMO_SIMULATION_ONLY','suites':{'fixture':s}}
@pytest.mark.parametrize('mode',['pass','missing','skip','fail','empty','extra','timeout','exit','drift','tool'])
def test_actual_execution_fail_closed(tmp_path,mode):
 (tmp_path/'rtl').mkdir();(tmp_path/'rtl/a.v').write_text('module a;endmodule');p=tmp_path/'profile.json';p.write_text('{}');r=campaign(fixture(mode),tmp_path/'out',p,root=tmp_path)
 assert r['status']==('PASS' if mode=='pass' else 'FAIL')
 assert r['full_L1_signoff']=='NOT_RUN' and r['board_demonstration']=='BLOCKED'
 assert (tmp_path/'out/manifest.json').is_file()
@pytest.mark.parametrize('change',['empty','scope','expected','timeout','seeds','placeholder'])
def test_registry_rejects_ambiguous_scope(change):
 r=fixture('pass');s=r['suites']['fixture']
 if change=='empty':r['suites']={}
 if change=='scope':r['scope']='PASS_ALL'
 if change=='expected':s['evidence'][0]['expected']=[]
 if change=='timeout':s['timeout']=0
 if change=='seeds':s['seeds']=[1,1]
 if change=='placeholder':s.update(implemented=False)
 with pytest.raises(EvidenceError):validate_registry(r)
def test_subset_retains_missing_and_freeze_guard(tmp_path):
 (tmp_path/'rtl').mkdir();(tmp_path/'rtl/a.v').write_text('module a;endmodule')
 p=tmp_path/'profile';p.write_text('{}');r=fixture('pass');r['suites']['pending']={'implemented':False,'scope':'continuous actualpins','remaining':'await frozen implementation'}
 out=campaign(r,tmp_path/'out',p,root=tmp_path,only=['fixture']);assert out['status']=='NOT_RUN';assert out['suites']['pending']['status']=='NOT_RUN'
 with pytest.raises(EvidenceError,match='freeze'):campaign(r,tmp_path/'other',p,root=tmp_path,expected_hash='wrong')
 with pytest.raises(FileExistsError):campaign(r,tmp_path/'out',p,root=tmp_path)

def test_lint_review_cannot_cover_extra_identical_diagnostic(tmp_path):
 from run_lint import audit
 from evidence import sha256
 source=tmp_path/'x.v';source.write_text('module x;endmodule')
 review={'id':'one-reviewed-warning','code':'SYNCASYNCNET','path':'x.v','line':1,'column':1,'message':'reviewed signal','reviewer':'DV fixture','reason':'test only','source_sha256':{'x.v':sha256(source)}}
 line=f'%Warning-SYNCASYNCNET: {source}:1:1: reviewed signal\n'
 assert len(audit(line,{'reviews':[review]},tmp_path))==1
 with pytest.raises(EvidenceError,match='count'):audit(line+line,{'reviews':[review]},tmp_path)

def test_source_snapshot_includes_arduino_and_detects_change(tmp_path):
 sketch=tmp_path/'firmware/esp32_stimulus/stimulus_node/stimulus_node.ino';sketch.parent.mkdir(parents=True)
 sketch.write_text('void setup() {}\nvoid loop() {}\n')
 before=source_snapshot(tmp_path)
 assert 'firmware/esp32_stimulus/stimulus_node/stimulus_node.ino' in before['files']
 sketch.write_text('void setup() {}\nvoid loop() { delay(1); }\n')
 assert source_snapshot(tmp_path)['sha256']!=before['sha256']

@pytest.mark.parametrize('mutation',['none','missing','duplicate','order','marker'])
def test_controller_acceptance_markers_fail_closed(mutation):
 from run_pll_control_check import checked_markers
 log='\n'.join(f'CHECK {i} PASS checked' for i in range(1,17))+'\nCONTROL_PASS checks=16 independent_init_clk=1 real_PLL_INIT=1 analog_stub=1\n'
 if mutation=='missing':log=log.replace('CHECK 8 PASS checked\n','')
 if mutation=='duplicate':log+='CHECK 16 PASS checked\n'
 if mutation=='order':log=log.replace('CHECK 8 PASS','CHECK 9 PASS')
 if mutation=='marker':log=log.replace('CONTROL_PASS','NO_ACCEPTANCE')
 if mutation=='none':checked_markers(log)
 else:
  with pytest.raises(EvidenceError):checked_markers(log)

@pytest.mark.parametrize('mutation',['none','sim_unit','physical_unit','physical_sim_flag','missing_define','wrong_vendor'])
def test_explicit_native_model_unit_binding(mutation):
 from check_configuration import native_model_profiles
 text=(ROOT/'rtl/top/healthcare_soc_top.v').read_text();smoke=(ROOT/'verification/filelists/healthcare_soc_smoke.mk').read_text()
 if mutation=='sim_unit':text=re.sub(r'DDR_NATIVE_ADDR_UNIT_BYTES\s*=\s*1,','DDR_NATIVE_ADDR_UNIT_BYTES = 4,',text,count=1)
 if mutation=='physical_unit':text=re.sub(r'DDR_NATIVE_ADDR_UNIT_BYTES\s*=\s*4,','DDR_NATIVE_ADDR_UNIT_BYTES = 1,',text,count=1)
 if mutation=='physical_sim_flag':text=re.sub(r'DDR_SIMULATION_ONLY\s*=\s*0,','DDR_SIMULATION_ONLY = 1,',text,count=1)
 if mutation=='missing_define':smoke=smoke.replace('-DUSE_GOWIN_IP_STUBS','')
 if mutation=='wrong_vendor':text=text.replace('DDR3_Memory_Interface_Top u_ddr3','DDR3MI u_ddr3')
 if mutation=='none':assert native_model_profiles(text,smoke)['physical']['unit_bytes']==4
 else:
  with pytest.raises(EvidenceError):native_model_profiles(text,smoke)

def clock_fixture(tmp_path):
 mod=tmp_path/'rtl/ip/pll/TMDS_PLL_60HZ_mod.v';mod.parent.mkdir(parents=True)
 values={'FCLKIN':50,'IDIV_SEL':2,'FBDIV_SEL':1,'MDIV_SEL':37,'MDIV_FRAC_SEL':1,'ODIV0_SEL':2,'ODIV0_FRAC_SEL':4,'ODIV1_SEL':8}
 mod.write_text('\n'.join(f'defparam PLL_inst.{k} = {v};' for k,v in values.items())+'\ndefparam PLL_inst.CLKOUT0_EN = "TRUE";\ndefparam PLL_inst.CLKOUT1_EN = "FALSE";\n')
 wrap=mod.with_name('TMDS_PLL_60HZ.v');wrap.write_text('PLL_INIT #(.CLK_PERIOD(20), .MULTI_FAC(37)) u_pll_init();\nCLKDIV #(.DIV_MODE("5")) u_div5(.HCLKIN(clkout0), .RESETN(~pll_rst), .CALIB(1\'b0), .CLKOUT(clkout1));\n')
 sdc=tmp_path/'fpga/constraints/tang_mega_138k_pro.sdc';sdc.parent.mkdir(parents=True);sdc.write_text('create_clock -name clk -period 20 -waveform {0 10} [get_ports {clk}]\ncreate_generated_clock -name clk_tmds_5x -source [get_ports {clk}] -divide_by 40 -multiply_by 297 [get_pins {u_tmds_pll/u_pll/PLL_inst/CLKOUT0}]\ncreate_generated_clock -name clk_pixel -source [get_pins {u_tmds_pll/u_pll/PLL_inst/CLKOUT0}] -edges {1 7 11} [get_pins {u_tmds_pll/u_div5/CLKOUT}]\n')
 return mod,wrap,sdc

@pytest.mark.parametrize('mutation',['none','duty40','reference','divider','miswire','disabled','serialratio','calibration'])
def test_fractional_pll_native_divider_checker(tmp_path,mutation):
 from run_clock_profile import evaluate
 mod,wrap,sdc=clock_fixture(tmp_path)
 if mutation=='duty40':sdc.write_text(sdc.read_text().replace('{1 7 11}','{1 5 11}'))
 if mutation=='reference':sdc.write_text(sdc.read_text().replace('-period 20','-period 25'))
 if mutation=='divider':wrap.write_text(wrap.read_text().replace('DIV_MODE("5")','DIV_MODE("4")'))
 if mutation=='miswire':wrap.write_text(wrap.read_text().replace('.HCLKIN(clkout0)','.HCLKIN(clkin)'))
 if mutation=='disabled':mod.write_text(mod.read_text().replace('CLKOUT0_EN = "TRUE"','CLKOUT0_EN = "FALSE"'))
 if mutation=='serialratio':sdc.write_text(sdc.read_text().replace('-multiply_by 297','-multiply_by 296'))
 if mutation=='calibration':wrap.write_text(wrap.read_text().replace('MULTI_FAC(37)','MULTI_FAC(22)'))
 if mutation=='none':
  r=evaluate(tmp_path);assert r['status']=='PASS' and r['pixel_mhz']==74.25 and r['serial_mhz']==371.25 and r['pixel_high_duty_percent']==60
 else:
  try:assert evaluate(tmp_path)['status']=='FAIL'
  except EvidenceError:pass
