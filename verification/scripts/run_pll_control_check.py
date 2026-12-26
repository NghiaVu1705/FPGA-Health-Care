"""Execute the adopted PLL owner's two unchanged controller benches on live RTL.

Uses real PLL_INIT and vendor CLKDIV. The bench supplies analog lock and a slow
serial clock, so this is controller evidence, not frequency or physical proof.
"""
import argparse
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from evidence import EvidenceError, nonempty, run_command, sha256, write_json

ROOT = Path(__file__).resolve().parents[2]
VENDOR = Path('/Applications/GowinIDE.app/Contents/Resources/Gowin_EDA/IDE/simlib/gw5a/prim_sim.v')
CASES = {
    'pll_controller_reset_lock_requalification': 'pll_control_same_phase.sv',
    'pll_controller_first_ready_glitch_restarts_calibration': 'pll_control_first_ready.sv',
}


def checked_markers(log):
    numbers = re.findall(r'^CHECK (\d+) PASS ', log, re.M)
    if numbers != [str(i) for i in range(1, 17)]:
        raise EvidenceError('missing, duplicate, or out-of-order controller checks')
    marker = 'CONTROL_PASS checks=16 independent_init_clk=1 real_PLL_INIT=1 analog_stub=1'
    if log.count(marker) != 1:
        raise EvidenceError('missing or duplicate controller acceptance marker')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--vendor-model', type=Path, default=VENDOR)
    args = parser.parse_args()
    root, out = args.root.resolve(), args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    common = [root/'rtl/ip/pll/TMDS_PLL_60HZ.v',
              root/'rtl/ip/pll/pll_init.v', args.vendor_model.resolve()]
    suite = ET.Element('testsuite', name='demo_pll_control', tests=str(len(CASES)))
    records = []
    for name, bench in CASES.items():
        work = out/name
        work.mkdir()
        sources = common + [root/'verification/tests/release'/bench]
        record = {'name': name, 'status': 'FAIL', 'commands': []}
        case = ET.SubElement(suite, 'testcase', classname='demo_pll_control', name=name)
        try:
            before = {str(p): sha256(nonempty(p)) for p in sources+[Path(__file__)]}
            record['source_sha256'] = before
            command = run_command(['iverilog', '-g2012', '-s', 'control_tb', '-o', str(work/'test.vvp')]
                                  +list(map(str, sources)), work, work/'compile.log', 60)
            record['commands'].append(command)
            if command['exit_code']:
                raise EvidenceError('controller compilation failed')
            command = run_command(['vvp', str(work/'test.vvp')], work, work/'simulation.log', 120)
            record['commands'].append(command)
            if command['exit_code']:
                raise EvidenceError('controller simulation failed')
            checked_markers((work/'simulation.log').read_text())
            after = {p: sha256(p) for p in before}
            record['source_sha256_after'] = after
            if before != after:
                raise EvidenceError('controller source/model changed during run')
            record.update(status='PASS', checks=16)
        except (EvidenceError, OSError, ValueError) as exc:
            record['reason'] = str(exc)
            ET.SubElement(case, 'failure', message=str(exc))
        record['artifacts'] = {str(p): sha256(p) for p in work.iterdir() if p.is_file()}
        records.append(record)
    failures = sum(r['status'] != 'PASS' for r in records)
    suite.set('failures', str(failures))
    ET.ElementTree(suite).write(out/'results.xml', encoding='utf-8', xml_declaration=True)
    result = {'status': 'FAIL' if failures else 'PASS', 'records': records,
              'scope': 'Actual PLL wrapper/PLL_INIT37 and installed vendor CLKDIV. Two unchanged owner benches; analog lock and slow serial clock supplied by test. No analog frequency, STA, or board claim.',
              'passed_checks': sum(r.get('checks', 0) for r in records),
              'junit_sha256': sha256(out/'results.xml')}
    write_json(out/'manifest.json', result)
    print(result['status'], result['passed_checks'], 'controller checks', out/'manifest.json')
    return int(failures != 0)


if __name__ == '__main__':
    raise SystemExit(main())
