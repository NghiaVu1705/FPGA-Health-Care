#!/usr/bin/env python3
"""Fail-closed functional and owned-top line gate, including under python -O."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from evidence import EvidenceError, nonempty, sha256


def check_functional(report, plan):
    expected = [x["id"] for x in json.loads(nonempty(plan).read_text())["bins"]]
    if not expected or len(set(expected)) != len(expected):
        raise EvidenceError("empty/duplicate mandatory functional bins")
    data = json.loads(nonempty(report).read_text())
    actual = data.get("bins", [])
    if len(actual) != len(expected) or {x["id"] for x in actual} != set(expected):
        raise EvidenceError("missing/unexpected functional bin roster")
    if any(not x.get("covered") or x.get("hit_count", 0) <= 0 for x in actual):
        raise EvidenceError("mandatory functional bin unhit")
    if data.get("plan_sha256") != sha256(plan):
        raise EvidenceError("stale/missing functional plan hash")
    if data.get("unknown_bins") or data.get("missing_bins"):
        raise EvidenceError("unknown/missing functional bins")
    if not data.get("raw_artifacts"):
        raise EvidenceError("missing functional raw evidence")
    raw_hits = {}
    for item in data["raw_artifacts"]:
        if sha256(nonempty(item["path"])) != item["sha256"]:
            raise EvidenceError("stale functional raw coverage")
        for line in Path(item["path"]).read_text().splitlines():
            if line.strip():
                record = json.loads(line)
                if record.get("bin_id") not in expected:
                    raise EvidenceError("unexpected raw functional bin")
                raw_hits[record["bin_id"]] = raw_hits.get(record["bin_id"], 0) + 1
    if any(raw_hits.get(x["id"], 0) != x["hit_count"] for x in actual):
        raise EvidenceError("functional report counts differ from raw evidence")
    return len(expected)


def check_line(report, root):
    root = Path(root).resolve()
    data = json.loads(nonempty(report).read_text())
    if data.get("top") != "healthcare_soc_top" or not data.get("denominator_complete"):
        raise EvidenceError("missing owned-top coverage denominator")
    sources = data.get("sources", [])
    if not sources or data.get("missing_sources"):
        raise EvidenceError("missing per-source coverage")
    inventory_path = nonempty(data["inventory_path"])
    if sha256(inventory_path) != data.get("inventory_sha256"):
        raise EvidenceError("stale coverage inventory")
    inventory = json.loads(inventory_path.read_text())
    expected = {x["path"] for x in inventory["owned_sources"]}
    if {x["path"] for x in sources} != expected:
        raise EvidenceError("coverage source roster differs from top inventory")
    expected_modules = {(x["path"], name) for x in inventory["owned_sources"] for name in x["modules"]}
    if {(x["path"], x["name"]) for x in data.get("modules", [])} != expected_modules or data.get("missing_modules"):
        raise EvidenceError("missing per-module coverage denominator")
    for item in inventory["owned_sources"]:
        if sha256(root / item["path"]) != item["sha256"]:
            raise EvidenceError(f"stale RTL coverage source: {item['path']}")
    paths = sorted((root / "rtl").rglob("*.v")) + sorted((root / "rtl").rglob("*.sv"))
    current = {str(p.relative_to(root)): sha256(p) for p in paths}
    if current != inventory.get("inventory_sources_sha256"):
        raise EvidenceError("stale transitive source inventory")
    info = nonempty(data["lcov_path"])
    if sha256(info) != data.get("lcov_sha256"):
        raise EvidenceError("stale/missing LCOV evidence")
    from run_code_coverage import read_lcov
    records = read_lcov(info, root)
    hit = total = 0
    for item in sources:
        found, covered = item["found"], item["hit"]
        if found <= 0 or covered < 0 or covered > found:
            raise EvidenceError("empty/invalid per-source line denominator")
        lines = records.get(item["path"], {})
        if found != len(lines) or covered != sum(x > 0 for x in lines.values()):
            raise EvidenceError("line report differs from LCOV source records")
        total += found
        hit += covered
    if total <= 0 or hit * 100 < total * 95:
        raise EvidenceError(f"owned line coverage below 95%: {hit}/{total}")
    uncovered = {(x["path"], n) for x in sources for n in x.get("uncovered_lines", [])}
    reviews = data.get("uncovered_line_reviews", [])
    review_keys = {(x.get("path"), x.get("line")) for x in reviews}
    if len(review_keys) != len(reviews) or not uncovered <= review_keys:
        raise EvidenceError("missing explicit uncovered-line review/critical-path waiver audit")
    for item in reviews:
        if (item.get("path"), item.get("line")) not in uncovered:
            continue
        if item.get("source_sha256") != sha256(root / item["path"]) or not item.get("reason"):
            raise EvidenceError("stale/unexplained uncovered-line review")
        if item.get("classification") not in {"noncritical", "specific_waiver"}:
            raise EvidenceError("invalid uncovered-line classification")
        if item["classification"] == "specific_waiver":
            if not item.get("evidence"):
                raise EvidenceError("critical-path waiver without evidence")
            for artifact in item["evidence"]:
                if sha256(nonempty(artifact["path"])) != artifact["sha256"]:
                    raise EvidenceError("stale waiver evidence")
    raw = data.get("raw_artifacts", [])
    if not raw or {x["dut"] for x in raw} != set(data.get("expected_duts", [])):
        raise EvidenceError("missing per-DUT coverage.dat roster")
    for item in raw:
        if sha256(nonempty(item["path"])) != item["sha256"]:
            raise EvidenceError("stale per-DUT coverage.dat")
    return hit, total


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--reports", required=True, type=Path)
    parser.add_argument("--plan", type=Path, default=Path(__file__).parent / "coverage_plan.json")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args()
    try:
        bins = check_functional(args.reports / "functional_coverage.json", args.plan)
        hit, total = check_line(args.reports / "code_coverage/line_coverage.json", args.root)
    except (EvidenceError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"FAIL: {exc}")
        return 1
    print(f"PASS: functional {bins}/{bins}; owned line {hit}/{total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
