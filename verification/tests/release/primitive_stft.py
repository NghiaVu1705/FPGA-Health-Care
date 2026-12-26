"""No ROM driver: actual wrapper/SP data goes through real STFT and oracle."""
import sys,random
from pathlib import Path
import cocotb
from cocotb.triggers import Timer
R=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(R/'ml'))
from preprocess.stft_transform import spectrogram,load_roms
async def tick(d,pre_settled=0):
 d.sys_clk.value=0;await Timer(10-pre_settled,unit='ns');d.sys_clk.value=1;await Timer(10,unit='ns');d.sys_clk.value=0
async def reset(d):
 d.rst_n.value=0;d.sample_valid.value=0;d.sample_in.value=0;d.spec_ready.value=0
 for _ in range(5):await tick(d)
 d.rst_n.value=1
 for _ in range(3):await tick(d)
@cocotb.test()
async def primitive_stft_2048_samples_exact_1024_bytes_stalled_drain(d):
 h,t=load_roms();rng=random.Random(914);frames=[[((i*173)%4096)-2048 for i in range(2048)],[rng.randint(-32768,32767) for _ in range(2048)],[32767 if i%64==0 else -32768 if i%64==63 else 0 for i in range(2048)]]
 for frame_id,values in enumerate(frames):
  await reset(d)
  for value in values:d.sample_in.value=value;d.sample_valid.value=1;await tick(d)
  d.sample_valid.value=0;out=[];held=None
  for cycle in range(200000):
   # Sample acceptance from stable pre-edge signals; drive ready before edge.
   d.spec_ready.value=int(cycle%7 not in (0,1));await Timer(1,unit='ns')
   valid=int(d.spec_valid.value);data=int(d.spec_out.value) if valid else 0;ready=int(d.spec_ready.value)
   if held is not None:assert valid and data==held,'stalled byte changed'
   held=data if valid and not ready else None
   if valid and ready:out.append(data)
   await tick(d,pre_settled=1)
   if len(out)==1024:break
  expected=spectrogram(values,h,t).reshape(-1).tolist()
  assert len(out)==1024,f'frame{frame_id} missing output {len(out)}'
  assert out==expected,f'frame{frame_id} first mismatch '+str(next((i,x,y) for i,(x,y) in enumerate(zip(out,expected)) if x!=y))
  for _ in range(5):
   assert not int(d.spec_valid.value),'extra output'
   await tick(d)
