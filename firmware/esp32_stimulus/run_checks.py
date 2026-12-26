#!/usr/bin/env python3
"""Run scoped host checks into a fresh directory with commands, exits and hashes."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
def inputs():
    paths = [p for p in HERE.rglob("*") if p.is_file() and p.suffix in (".py", ".cpp", ".h", ".ino", ".json", ".md", ".txt") and "__pycache__" not in p.parts]
    paths += [ROOT/f"rtl/roms/replay_{name}.hex" for name in ("eeg","ecg","emg")]
    return {str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(paths)}
def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument("--out",required=True,type=Path)
    a=p.parse_args(); out=a.out.resolve(); out.mkdir(parents=True,exist_ok=False)
    compiler=shutil.which("clang++")
    if not compiler: p.error("clang++ required")
    before=inputs()
    commands=[
      [sys.executable,str(HERE/"generate_samples.py"),"--check"],
      [compiler,"-std=c++17","-O2","-Wall","-Wextra","-Werror","-pedantic",str(HERE/"tests/host_test.cpp"),"-o",str(out/"host_test")],
      [str(out/"host_test"),str(out/"embedded_samples.bin")],
      [sys.executable,str(HERE/"host/check_dump.py"),str(out/"embedded_samples.bin")],
      [sys.executable,"-m","unittest","discover","-s",str(HERE/"tests"),"-v"],
      [sys.executable,str(HERE/"host/capture.py"),"--help"]]
    ledger=dict(scope="HOST_PURE_CODE_ONLY",hardware_tested=False,source_inputs=before,commands=[])
    for index,cmd in enumerate(commands):
        log=out/f"{index+1:02}.log"
        with log.open("xb") as f:
            result=subprocess.run(cmd,cwd=ROOT,stdout=f,stderr=subprocess.STDOUT)
        ledger["commands"].append(dict(argv=cmd,exit_code=result.returncode,log=str(log),log_sha256=hashlib.sha256(log.read_bytes()).hexdigest()))
        if result.returncode: break
    ledger["source_unchanged"]=before==inputs()
    passed=len(ledger["commands"])==len(commands) and all(c["exit_code"]==0 for c in ledger["commands"]) and ledger["source_unchanged"]
    ledger["status"]="PASS" if passed else "FAIL"
    (out/"ledger.json").write_text(json.dumps(ledger,indent=2)+"\n")
    print(ledger["status"],out/"ledger.json"); return 0 if passed else 1
if __name__=="__main__":sys.exit(main())
