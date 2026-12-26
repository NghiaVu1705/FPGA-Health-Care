#!/usr/bin/env python3
"""Execute the signed-pooling HDL regression and produce genuine JUnit evidence."""
import argparse
import xml.etree.ElementTree as ET
from pathlib import Path
from evidence import EvidenceError, run_command, write_json


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    args.out.mkdir(parents=True, exist_ok=False)
    binary = args.out / "pool.vvp"
    compile_run = run_command(["iverilog", "-g2012", "-s", "pool_tb", "-o", str(binary),
        str(root / "rtl/ai/global_maxpool_unit.v"),
        str(root / "verification/models/pool_tb.v")], root, args.out / "compile.log")
    simulation = None
    success = False
    if compile_run["exit_code"] == 0:
        simulation = run_command(["vvp", str(binary)], root, args.out / "simulation.log", 30)
        success = simulation["exit_code"] == 0 and "PASS signed global max: all-negative, mixed, consecutive start+valid" in (args.out / "simulation.log").read_text()
    suite = ET.Element("testsuite", name="completion_pool", tests="1", failures="0" if success else "1")
    case = ET.SubElement(suite, "testcase", classname="completion_pool", name="signed_zero_init_mixed_and_consecutive_frames")
    if not success:
        ET.SubElement(case, "failure", message="HDL compile/simulation/final semantic marker failed")
    ET.ElementTree(suite).write(args.out / "results.xml", encoding="utf-8", xml_declaration=True)
    write_json(args.out / "commands.json", {"compile": compile_run, "simulation": simulation,
        "status": "PASS" if success else "FAIL", "scope": "C2/H2/W2 operator directed regression; target network parity remains separate"})
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
