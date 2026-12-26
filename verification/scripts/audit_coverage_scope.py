"""Account for all deployment sources without converting absent lines to PASS."""
import argparse,json,re
from pathlib import Path
from evidence import sha256,write_json
from owned_source_inventory import inventory
STATIC=['rtl/ip/pll/TMDS_PLL_60HZ.v','rtl/ip/pll/TMDS_PLL_60HZ_mod.v','rtl/ip/pll/gowin_pll_400M.v','rtl/ip/pll/gowin_pll_400M_mod.v']
ROMS=['rtl/ip/bsram/gowin_bsram_hamming.v','rtl/ip/bsram/gowin_bsram_twiddle.v']
def audit(root):
 root=Path(root).resolve();inv=inventory(root);records=[]
 for source in inv['owned_sources']:
  p=source['path'];s=(root/p).read_text();code=re.sub(r'/\*.*?\*/|//[^\n]*','',s,flags=re.S);flows=len(re.findall(r'\b(always(?:_ff|_comb|_latch)?|initial)\b',code))
  item=dict(source,retained_in_owned_denominator=True,procedural_blocks=flows,line_coverage_status='NOT_MEASURED_CURRENT_CAMPAIGN',classification='OWNED_EXECUTABLE_RTL',alternative_check=None)
  if p in ROMS:
   item.update(classification='OWNED_ROM_PRIMITIVE_WIRING',alternative_check='run_demo_primitive_rom.py: actual installed GW5A SP,64/32address fullword+one-edge checks; actualprimitive STFT3072byte+FFT320complex oracle. No line percentage for purewiring.')
  elif p in STATIC and not flows:
   item.update(classification='OWNED_PLL_CONFIGURATION_WRAPPER',alternative_check='Actual-source divider/enable/reset/configuration checks plus tested vendor primitive and physical implementation. Static wiring is not analog PLL proof. No automatic coverage waiver.')
  elif p in STATIC or p=='rtl/ip/pll/pll_init.v':item.update(alternative_check='run_pll_control_check.py actual V3 controller plus PLL_INIT CLK_PERIOD20 MULTI_FAC37,32 directed reset/lock checks; retains executable line and untested lock-vector obligations. Analog PLL lock is a test input.')
  records.append(item)
 return {'status':'NOT_RUN','scope':'Full owned source inventory retained. Classification explains applicable evidence; it neither changes coverage_gate.py nor waives missing line/physical evidence. Prior95.56%instrumented report is historical, not currentchanged-source credit.','top':inv['top'],'owned_sources':len(records),'owned_modules':sum(len(x['modules']) for x in records),'sources':records,'vendor_boundaries':inv['vendor_boundaries'],'external_primitives':[{'name':'SP','role':'Vendor digital BSRAM model; source/ROM inputs hashed in testmanifest','physical_verified':False},{'name':'PLL/CLKDIV','role':'Actual configured primitive and generated clocks require owner/vendor test; analog/STA separate','physical_verified':False}],'missing_previous_eight_still_accounted':ROMS+STATIC+['rtl/ip/pll/pll_init.v'],'inventory':inv}
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[2]);p.add_argument('--out',type=Path,required=True);a=p.parse_args()
 if a.out.exists():raise RuntimeError('fresh output required')
 write_json(a.out,audit(a.root));print('NOT_RUN full coverage; source classification written',a.out)
