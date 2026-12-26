#!/usr/bin/env python3
"""Summarize cocotb JUnit XML without hard-coded testcase counts."""

from __future__ import annotations

import argparse
import xml.etree.ElementTree as ET
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("report_dir", type=Path)
    parser.add_argument("--sim", default="icarus")
    args = parser.parse_args()

    total = failed = errors = skipped = 0
    for path in sorted(args.report_dir.rglob(f"*_{args.sim}_results.xml")):
        root = ET.parse(path).getroot()
        cases = root.findall(".//testcase")
        total += len(cases)
        failed += len(root.findall(".//failure"))
        errors += len(root.findall(".//error"))
        skipped += len(root.findall(".//skipped"))

    passed = total - failed - errors - skipped
    print(total, passed, failed + errors, skipped)
    return 0 if total > 0 and failed == 0 and errors == 0 and skipped == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
