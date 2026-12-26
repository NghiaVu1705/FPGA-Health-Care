"""Actual owned ROM wrappers with unmodified installed GW5A SP model.

This tests vendor digital primitive semantics, not placed RAM or board behavior.
The primitive model is extracted verbatim into output and hashed, never installed.
"""
import argparse,json,re,shutil,sys,xml.etree.ElementTree as ET
from pathlib import Path
from evidence import EvidenceError,nonempty,run_command,sha256,write_json
ROOT=Path(__file__).resolve().parents[2]
VENDOR=Path('/Applications/GowinIDE.app/Contents/Resources/Gowin_EDA/IDE/simlib/gw5a/prim_sim.v')
NAME='actual_primitive_rom_all_words_and_registered_latency'
def main():
 p=argparse.ArgumentParser();p.add_argument('--root',type=Path,default=ROOT);p.add_argument('--out',type=Path,required=True);p.add_argument('--vendor-model',type=Path,default=VENDOR);p.add_argument('--expected-latency',type=int,choices=[1,2],default=1);a=p.parse_args();root=a.root.resolve();out=a.out.resolve();out.mkdir(parents=True,exist_ok=False)
 inputs=[root/'rtl/ip/bsram/gowin_bsram_hamming.v',root/'rtl/ip/bsram/gowin_bsram_twiddle.v',root/'verification/tests/release/primitive_rom_tb.sv',root/'rtl/roms/hamming_coeff_rom.hex',root/'rtl/roms/fft_twiddle_rom.hex',a.vendor_model,Path(__file__)]
 report={'scope':'Actual RTL+unmodified installed GW5A SP digital model, all64 Hamming/32 twiddle addresses,three orderings and full32bit packing/registered latency. No physical RAM or full-STFT claim.','status':'FAIL','commands':[],'inputs':{str(f):sha256(nonempty(f)) for f in inputs}}
 try:
  source=a.vendor_model.read_text();blocks=[]
  for module in ['SP','GSR']:
   matches=re.findall(r'^module '+module+r'\s*\(.*?^endmodule',source,re.M|re.S)
   if len(matches)!=1:raise EvidenceError('vendor primitive missing/ambiguous '+module)
   blocks.append(matches[0])
  model=out/'vendor_sp_exact.v';model.write_text('`timescale 1ns/1ps\n'+'\n'.join(blocks)+'\n')
  shutil.copyfile(inputs[3],out/'hamming.hex');shutil.copyfile(inputs[4],out/'twiddle.hex')
  compile=run_command(['iverilog','-g2012','-s','primitive_rom_tb',f'-Pprimitive_rom_tb.EXPECTED_LATENCY={a.expected_latency}','-o',str(out/'rom.vvp')]+[str(x) for x in inputs[:3]]+[str(model)],out,out/'compile.log',60);report['commands'].append(compile)
  if compile['exit_code']:raise EvidenceError('primitive compile failure')
  run=run_command(['vvp',str(out/'rom.vvp')],out,out/'simulation.log',60);report['commands'].append(run)
  if run['exit_code'] or (out/'simulation.log').read_text().count('CHECK_PASS '+NAME)!=1:raise EvidenceError('ROM scoreboard failure or missing acceptance')
  if any(sha256(f)!=h for f,h in report['inputs'].items()):raise EvidenceError('source changed during check')
  report.update(status='PASS',vendor_extracted_sha256=sha256(model),checked_output_latency_clock_edges=a.expected_latency)
 except (EvidenceError,OSError,ValueError) as e:report['reason']=str(e)
 suite=ET.Element('testsuite',name='demo_primitive_rom',tests='1',failures=str(int(report['status']!='PASS')));case=ET.SubElement(suite,'testcase',classname='demo_primitive_rom',name=NAME)
 if report['status']!='PASS':ET.SubElement(case,'failure',message=report.get('reason','failed'))
 ET.ElementTree(suite).write(out/'results.xml',encoding='utf-8',xml_declaration=True);report['artifacts']={str(f):sha256(f) for f in out.iterdir() if f.is_file()};write_json(out/'manifest.json',report);print(report['status'],report.get('reason','all words checked'));return int(report['status']!='PASS')
if __name__=='__main__':raise SystemExit(main())
