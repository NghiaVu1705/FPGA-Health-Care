#!/usr/bin/env python3
"""Merge passive-monitor `*_uvm_cov.json` files and enforce 100% cross & transition coverage."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

VERIF_ROOT = Path(__file__).resolve().parents[1]
if str(VERIF_ROOT) not in sys.path:
    sys.path.insert(0, str(VERIF_ROOT))

from env.coverage_subscriber import merge_uvm_coverage_files  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Merge passive-monitor UVM coverage reports")
    parser.add_argument("--reports", type=Path, required=True, help="Root directory containing *_uvm_cov.json files")
    parser.add_argument("--output", type=Path, required=True, help="Output directory for merged JSON/Markdown")
    parser.add_argument("--strict", action="store_true", help="Fail non-zero if any merged cross/transition bin is unhit")
    args = parser.parse_args()

    files = sorted(args.reports.rglob("*_uvm_cov.json"))
    if not files:
        print(f"FAIL: no *_uvm_cov.json files found under {args.reports}", file=sys.stderr)
        return 1

    report = merge_uvm_coverage_files(files, args.output)
    s = report["summary"]
    print(
        f"UVM Passive-Monitor Coverage Merged ({len(files)} runs, {report['total_sampled_transactions']} txns): "
        f"Single={s['single']['hit']}/{s['single']['total']} ({s['single']['percent']:.1f}%), "
        f"Cross={s['cross']['hit']}/{s['cross']['total']} ({s['cross']['percent']:.1f}%), "
        f"Transition={s['transition']['hit']}/{s['transition']['total']} ({s['transition']['percent']:.1f}%), "
        f"Overall={s['overall']['hit']}/{s['overall']['total']} ({s['overall']['percent']:.1f}%)"
    )

    if args.strict:
        missing = []
        for sec in ("single", "cross", "transition"):
            for grp, info in report[sec].items():
                if info["missing"]:
                    missing.append(f"{sec}.{grp}: {info['missing']}")
        if missing:
            print("FAIL: unhit passive-monitor UVM coverage bins:", file=sys.stderr)
            for m in missing:
                print(f"  - {m}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
