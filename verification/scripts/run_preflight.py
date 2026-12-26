"""Configuration/image and whole-top strict lint evidence adapter."""
import argparse,sys,json,xml.etree.ElementTree as ET
from pathlib import Path
from evidence import EvidenceError,run_command,sha256,write_json
from check_configuration import configuration
from run_lint import audit
NAMES=['deployment_configuration_and_roms','canonical_weight_image_check','whole_top_strict_lint']
def main():
 p=argparse.ArgumentParser();p.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[2]);p.add_argument('--out',type=Path,required=True);a=p.parse_args();root=a.root.resolve();out=a.out.resolve();out.mkdir(parents=True,exist_ok=False);records=[];suite=ET.Element('testsuite',name='demo_preflight',tests='3')
 for name in NAMES:
  r={'name':name,'status':'FAIL'};case=ET.SubElement(suite,'testcase',classname='demo_preflight',name=name)
  try:
   if name==NAMES[0]:r['configuration']=configuration(root)
   else:
    argv=[sys.executable,str(root/'ml/quantization/pack_weight_image.py'),'--check'] if name==NAMES[1] else ['make','-C',str(root/'verification'),'lint_deployment','DUT=healthcare_soc_smoke','SIM=verilator','RUN_ROOT='+str(out/'lint_run')]
    r.update(run_command(argv,root,out/(name+'.log'),300))
    if r['exit_code']:raise EvidenceError('preflight command failure')
    if name==NAMES[2]:
     path=out/'lint_run/lint/healthcare_soc_top/lint.json';l=json.loads(path.read_text())
     if l['status']!='PASS':raise EvidenceError('strict lint report failure')
     for f,h in l['source_sha256'].items():
      if sha256(f)!=h:raise EvidenceError('lint source changed')
     r['lint_report']={'path':str(path),'sha256':sha256(path)}
   r['status']='PASS'
  except (OSError,ValueError,EvidenceError) as e:r['reason']=str(e);ET.SubElement(case,'failure',message=str(e))
  records.append(r)
 failed=sum(r['status']!='PASS' for r in records);suite.set('failures',str(failed));ET.ElementTree(suite).write(out/'results.xml',encoding='utf-8',xml_declaration=True);write_json(out/'manifest.json',{'status':'FAIL' if failed else 'PASS','scope':'Actual prebuild/transitiveROM/config/lint; physical package and hardware are separate.','records':records});return int(failed>0)
if __name__=='__main__':raise SystemExit(main())
