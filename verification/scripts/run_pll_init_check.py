"""Execute unchanged PLL_INIT digital controller at its actual target period."""
import argparse,xml.etree.ElementTree as ET
from pathlib import Path
from evidence import EvidenceError,nonempty,sha256,run_command,write_json
NAME='pll_init_actual_period_calibration_reset_lock_gate'
def main():
 p=argparse.ArgumentParser();p.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[2]);p.add_argument('--out',type=Path,required=True);a=p.parse_args();root=a.root.resolve();out=a.out.resolve();out.mkdir(parents=True,exist_ok=False)
 sources=[root/'rtl/ip/pll/pll_init.v',root/'verification/tests/release/pll_init_tb.sv'];before={str(f):sha256(nonempty(f)) for f in sources+[Path(__file__)]};r={'status':'FAIL','scope':'Actual PLL_INIT CLK_PERIOD20, MULTI_FAC22/24 same calibration bin. Digital raw-lock/reset test only; no analog PLL, physical timing, power-cycle or board claim.','inputs':before,'commands':[]}
 try:
  cmd=run_command(['iverilog','-g2012','-s','pll_init_tb','-o',str(out/'pll.vvp')]+list(map(str,sources)),out,out/'compile.log',60);r['commands'].append(cmd)
  if cmd['exit_code']:raise EvidenceError('PLL_INIT compile failure')
  cmd=run_command(['vvp',str(out/'pll.vvp')],out,out/'simulation.log',120);r['commands'].append(cmd)
  if cmd['exit_code'] or (out/'simulation.log').read_text().count('CHECK_PASS '+NAME)!=1:raise EvidenceError('PLL_INIT scoreboard failure/missing acceptance')
  if any(sha256(f)!=h for f,h in before.items()):raise EvidenceError('PLL_INIT test input changed during run')
  r['status']='PASS'
 except (OSError,ValueError,EvidenceError) as e:r['reason']=str(e)
 suite=ET.Element('testsuite',name='demo_pll_init',tests='1',failures=str(int(r['status']!='PASS')));case=ET.SubElement(suite,'testcase',classname='demo_pll_init',name=NAME)
 if r['status']!='PASS':ET.SubElement(case,'failure',message=r.get('reason','failed'))
 ET.ElementTree(suite).write(out/'results.xml',encoding='utf-8',xml_declaration=True);r['artifacts']={str(f):sha256(f) for f in out.iterdir() if f.is_file()};write_json(out/'manifest.json',r);print(r['status'],r.get('reason','digital calibration check complete'));return int(r['status']!='PASS')
if __name__=='__main__':raise SystemExit(main())
