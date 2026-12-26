"""Fresh ROM primitive extraction plus exact actual-primitive DSP checks."""
import argparse,sys,xml.etree.ElementTree as ET
from pathlib import Path
from evidence import EvidenceError,run_command,junit,sha256,source_snapshot,write_json
NAMES=['actual_primitive_rom_all_words_and_registered_latency','primitive_stft_2048_samples_exact_1024_bytes_stalled_drain','primitive_fft_exact_complex_all64_bins']
def main():
 p=argparse.ArgumentParser();p.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[2]);p.add_argument('--out',type=Path,required=True);p.add_argument('--sim',choices=['icarus','verilator'],default='icarus');p.add_argument('--coverage',action='store_true');a=p.parse_args();root=a.root.resolve();out=a.out.resolve();out.mkdir(parents=True,exist_ok=False);records=[]
 jobs=[(NAMES[0],[sys.executable,str(root/'verification/scripts/run_primitive_rom_check.py'),'--root',str(root),'--out',str(out/'rom')],out/'rom/results.xml')]
 for kind,name in zip(['stft','fft'],NAMES[1:]):
  dut='primitive_'+kind;cov='1' if a.coverage else '0';suffix='_cov' if a.coverage else ''
  argv=['make','-C',str(root/'verification'),'run_test','DUT='+dut,'SIM='+a.sim,'SEED=1','CODE_COV='+cov,'RUN_ROOT='+str(out/'runs'),'DEMO_VENDOR_SP='+str(out/'rom/vendor_sp_exact.v')]
  jobs.append((name,argv,out/f'runs/{dut}/{a.sim}/assert-0/seed-1{suffix}/reports/{dut}_{a.sim}_results.xml'))
 suite=ET.Element('testsuite',name='demo_primitive_dsp',tests=str(len(jobs)))
 for name,argv,xml in jobs:
  r=run_command(argv,root,out/(name+'.log'),300);r.update(name=name,status='FAIL');case=ET.SubElement(suite,'testcase',classname='demo_primitive_dsp',name=name)
  try:
   if r['exit_code']:raise EvidenceError('actual command failed')
   r['junit']=dict(junit(xml,[name]),path=str(xml));r['status']='PASS'
  except (OSError,ValueError,EvidenceError) as e:r['reason']=str(e);ET.SubElement(case,'failure',message=str(e))
  records.append(r)
 failed=sum(r['status']!='PASS' for r in records);suite.set('failures',str(failed));ET.ElementTree(suite).write(out/'results.xml',encoding='utf-8',xml_declaration=True);write_json(out/'manifest.json',{'status':'FAIL' if failed else 'PASS','scope':'Actual installedSP + ownedROM + unchanged DSP/math oracle, currenttarget2048. No finaltop or physicalclaim.','records':records});return int(failed>0)
if __name__=='__main__':raise SystemExit(main())
