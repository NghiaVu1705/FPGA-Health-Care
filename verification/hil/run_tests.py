"""Run HIL tooling tests into a new directory with actual logs and source hashes."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import xml.etree.ElementTree as ET


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--python", default=sys.executable, help="Python with pytest and NumPy")
    p.add_argument("--compat-python", default="python3", help="stdlib compatibility runtime")
    p.add_argument("--out", type=Path, required=True, help="new, non-existing results directory")
    args = p.parse_args()
    root = Path(__file__).resolve().parents[2]
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    files = sorted((root / "verification/hil").glob("*.py")) + sorted((root / "verification/hil/tests").glob("*.py"))
    files += sorted((root / "verification/hil").glob("*.json"))
    files += [root / "verification/hil/telemetry_schema.json"]
    files += [root / n for n in ("ml/preprocess/stft_transform.py", "ml/common/cnn_reference.py",
                               "ml/common/weight_image.py", "rtl/roms/hamming_coeff_rom.hex",
                               "rtl/roms/fft_twiddle_rom.hex")]
    files += sorted((root / "ml/weights").glob("*weights.hex"))
    files = sorted(set(files))
    def hashes():
        return {str(f.relative_to(root)): hashlib.sha256(f.read_bytes()).hexdigest() for f in files}
    before = hashes()
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    command = [args.python, "-m", "pytest", "verification/hil/tests", "-q", "-p", "no:cacheprovider",
               "--junitxml=" + str(out / "pytest.xml")]
    start = datetime.now(timezone.utc).isoformat()
    t0 = time.monotonic_ns()
    tests = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True)
    elapsed = time.monotonic_ns() - t0
    (out / "pytest.log").write_text(tests.stdout + tests.stderr)
    # Independent stdlib smoke under Python3.9, without importing pytest/NumPy.
    smoke = '''import functools,json,operator,sys,tempfile
from pathlib import Path
from verification.hil.wire import encode_sample,decode_sample
from verification.hil.telemetry import decode_packet,load_schema
from verification.hil.measurements import power_summary
from verification.hil.compare import compare
from verification.hil.reset_journal import ResetJournal,classify_transition
for m in ('EEG','ECG','EMG'):
    for n in (-2048,-1,0,2047):
        if decode_sample(m,encode_sample(m,n)) != n: raise RuntimeError('wire failure')
body=bytearray.fromhex('c33c0180')+bytearray(128)
body[4+127]=96
packet=body+bytes([functools.reduce(operator.xor,body)])
decoded=decode_packet(packet,load_schema(Path('verification/hil/telemetry_schema.json')))
if not decoded['faults']['cnn_invalid_class_error']: raise RuntimeError('bit5 decode failure')
if not decoded['faults']['model_integrity_error']: raise RuntimeError('bit6 decode failure')
with tempfile.TemporaryDirectory(prefix='TEST_FIXTURE_journal_') as tmp:
    path=Path(tmp)/'TEST_FIXTURE.sqlite'
    j=ResetJournal(path,'TEST_FIXTURE','TEST_FIXTURE','TEST_FIXTURE')
    s=j.record(dict(event_id='gap',event_type='data_anomaly',run_id='TEST_FIXTURE',host_session_id='s',utc='2026-09-10T00:00:00Z',monotonic_ns=1,reason='synthetic gap'))
    journal_id=s['reset_journal_id']
    j.close()
    j=ResetJournal(path,'TEST_FIXTURE','TEST_FIXTURE','TEST_FIXTURE')
    s=j.summary()
    if s['host_observed_reset_count'] != 0 or s['reset_journal_id'] != journal_id: raise RuntimeError('persistent journal failure')
    if s['on_chip_retained_reset_count'] is not None: raise RuntimeError('false chip counter')
    j.close()
r=power_summary([dict(t_ns=0,voltage_v=2.,current_a=1.),dict(t_ns=1000000000,voltage_v=2.,current_a=1.)],.01,.01)
if r['energy_j'] != 2.: raise RuntimeError('power calculation failure')
try: compare({}, {})
except (KeyError,ValueError): pass
else: raise RuntimeError('empty comparison accepted')
print(sys.version)
print('STDLIB_SMOKE_PASS: wire roundtrip, telemetry bit5/6, persistent host journal, power integral, fail-closed empty comparison; TEST_FIXTURE only')
'''
    compat = subprocess.run([args.compat_python, "-c", smoke], cwd=root, env=env, capture_output=True, text=True)
    (out / "python39_smoke.log").write_text(compat.stdout + compat.stderr)
    versions = subprocess.run([args.python, "-c", "import sys,pytest,numpy;print(sys.version);print('pytest',pytest.__version__);print('numpy',numpy.__version__)"],
                              cwd=root, capture_output=True, text=True)
    after = hashes()
    roster = []
    xml_error = None
    try:
        for case in ET.parse(out / "pytest.xml").iter("testcase"):
            roster.append({"class": case.get("classname"), "name": case.get("name"),
                           "seconds": case.get("time"), "status": "FAIL" if any(case.find(x) is not None for x in ("error", "failure", "skipped")) else "PASS"})
    except (OSError, ET.ParseError) as e:
        xml_error = str(e)
    passed = tests.returncode == compat.returncode == 0 and before == after and bool(roster) and all(c["status"] == "PASS" for c in roster)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True).stdout.strip()
    diff = subprocess.run(["git", "diff", "--binary"], cwd=root, capture_output=True).stdout
    manifest = {"schema": "healthcare.hil-tool-tests.v1", "evidence_kind": "SOFTWARE_TEST_EXECUTION",
                "scope": "HIL preparation scripts and synthetic fixtures; not RTL regression or board measurements",
                "status": "PASS" if passed else "FAIL", "l3_signoff": False, "git_head": head,
                "tracked_workspace_diff_sha256_at_end": hashlib.sha256(diff).hexdigest(),
                "command": command, "pytest_exit_code": tests.returncode, "compat_exit_code": compat.returncode,
                "versions": versions.stdout.strip(), "start_utc": start, "end_utc": datetime.now(timezone.utc).isoformat(),
                "pytest_elapsed_ns": elapsed, "source_hashes_before": before, "source_hashes_after": after,
                "inputs_unchanged": before == after, "testcase_count": len(roster), "testcases": roster, "xml_error": xml_error,
                "artifacts_sha256": {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in out.iterdir() if f.is_file()}}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(tests.stdout, end="")
    print(compat.stdout, end="")
    print(json.dumps({"status": manifest["status"], "tests": len(roster), "manifest": str(out / "manifest.json")}))
    raise SystemExit(0 if passed else 1)


if __name__ == "__main__":
    main()
