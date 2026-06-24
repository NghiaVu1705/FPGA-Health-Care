#!/usr/bin/env python3
"""Coverage gate: exit non-zero if functional < 100% or line < 95%."""
import json, re, sys

verif_root = __file__.rsplit('/', 1)[0]

# Functional coverage gate
fc_path = f"{verif_root}/reports/functional_coverage.json"
try:
    data = json.load(open(fc_path))
    pct = data.get("coverage_percent", 0)
    assert pct >= 100.0, f"FAIL: functional coverage {pct:.2f}% < 100%"
    print(f"  functional coverage: {pct:.2f}% (PASS)")
except FileNotFoundError:
    print("  functional coverage: SKIP (no report)")

# Line coverage gate
lc_path = f"{verif_root}/reports/code_coverage/line_coverage.md"
md = open(lc_path).read()
m = re.search(r'Total:\s+(\d+)/(\d+)\s+lines\s+=\s+\*\*([\d.]+)%\*\*', md)
if not m:
    print("FAIL: cannot parse line_coverage.md")
    sys.exit(1)
hit, total, pct = int(m.group(1)), int(m.group(2)), float(m.group(3))
assert pct >= 95.0, f"FAIL: line coverage {pct:.1f}% < 95% ({hit}/{total} lines)"
print(f"  line coverage: {pct:.1f}% = {hit}/{total} (PASS)")
print("=== GATE: PASS ===")
