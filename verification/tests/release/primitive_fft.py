"""Actual SP twiddle wrapper, independent unchanged bit-exact FFT oracle."""
import sys,random
from pathlib import Path
import cocotb
from cocotb.triggers import Timer
R=Path(__file__).resolve().parents[3];sys.path.insert(0,str(R/'ml'))
from preprocess.stft_transform import fft64,load_roms
async def tick(d):
 d.sys_clk.value=0;await Timer(10,unit='ns');d.sys_clk.value=1;await Timer(10,unit='ns');d.sys_clk.value=0
@cocotb.test()
async def primitive_fft_exact_complex_all64_bins(d):
 _,t=load_roms();r=random.Random(915)
 frames=[[1024]+[0]*63,[1024]*64,[32767 if i%2 else -32768 for i in range(64)],[r.randint(-32768,32767) for _ in range(64)],[i*53-1700 for i in range(64)]]
 for values in frames:
  d.rst_n.value=0;d.x_in.value=0;d.x_valid.value=0;d.frame_start.value=0
  for _ in range(5):await tick(d)
  d.rst_n.value=1;await tick(d);d.frame_start.value=1;await tick(d);d.frame_start.value=0
  for v in values:d.x_in.value=v;d.x_valid.value=1;await tick(d)
  d.x_valid.value=0;out=[]
  for _ in range(2000):
   if int(d.bin_valid.value):out.append((d.re_out.value.to_signed(),d.im_out.value.to_signed()))
   done=int(d.frame_done.value);await tick(d)
   if done:break
  assert len(out)==64,f'missing bins {len(out)}'
  assert out==list(zip(*fft64(values,t))),'actual primitive complex FFT mismatch'
