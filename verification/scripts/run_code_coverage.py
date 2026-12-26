"""Execute isolated instrumented DUTs and account for the complete owned top."""
import argparse
import json
import sys
from pathlib import Path
from evidence import EvidenceError, nonempty, run_command, sha256, write_json
from owned_source_inventory import inventory


def read_lcov(path, root):
    result, current = {}, None
    for line in nonempty(path).read_text().splitlines():
        if line.startswith("SF:"):
            source = Path(line[3:])
            if not source.is_absolute():
                source = root / "verification" / source
            try:
                current = str(source.resolve().relative_to(root))
            except ValueError:
                current = None
            if current:
                result.setdefault(current, {})
        elif line.startswith("DA:") and current:
            number, count = (int(x) for x in line[3:].split(",")[:2])
            if number <= 0 or count < 0:
                raise EvidenceError("invalid LCOV line/count")
            result[current][number] = result[current].get(number, 0) + count
        elif line == "end_of_record":
            current = None
    return result


def summarize(info, inventory_path, root, raw, expected):
    data = json.loads(nonempty(inventory_path).read_text())
    records = read_lcov(info, root)
    sources, missing, modules, missing_modules = [], [], [], []
    for entry in data["owned_sources"]:
        lines = records.get(entry["path"], {})
        if not lines:
            missing.append(entry["path"])
        sources.append({"path": entry["path"], "modules": entry["modules"],
                        "found": len(lines), "hit": sum(v > 0 for v in lines.values()),
                        "uncovered_lines": sorted(n for n, v in lines.items() if v == 0)})
        for module in entry["module_ranges"]:
            points = {n: v for n, v in lines.items() if module["start_line"] <= n <= module["end_line"]}
            modules.append(dict(module, path=entry["path"], found=len(points), hit=sum(v > 0 for v in points.values()),
                                uncovered_lines=sorted(n for n, v in points.items() if v == 0)))
            if not points:
                missing_modules.append(module["name"])
    reviews_path = root / "verification/coverage/uncovered_reviews.json"
    reviews = json.loads(reviews_path.read_text())["reviews"] if reviews_path.exists() else []
    return {"top": data["top"], "sources": sources, "missing_sources": missing,
            "lcov_path": str(info.resolve()), "lcov_sha256": sha256(info),
            "modules": modules, "missing_modules": missing_modules,
            "denominator_complete": bool(sources) and not missing and not missing_modules,
            "inventory_path": str(inventory_path.resolve()), "inventory_sha256": sha256(inventory_path),
            "expected_duts": expected, "raw_artifacts": raw,
            "excluded_records": sorted(set(records) - {x["path"] for x in sources}),
            "uncovered_line_reviews": reviews, "scope": data["scope"]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--duts", nargs="+", required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    args.out.mkdir(parents=True, exist_ok=False)
    inv_path = args.out / "owned_source_inventory.json"
    write_json(inv_path, inventory(root))
    raw = []
    for dut in args.duts:
        suite = args.run_root / "instrumented" / dut
        cmd = ["make", "-C", str(root / "verification"), "run_test", f"DUT={dut}", "SIM=verilator", "CODE_COV=1", "SEED=1", f"RUN_ROOT={suite}"]
        result = run_command(cmd, root, args.out / f"{dut}.log", 7200)
        write_json(args.out / f"{dut}.command.json", result)
        if result["exit_code"]:
            raise EvidenceError(f"instrumented {dut} failed")
        dat = suite / dut / "verilator/assert-0/seed-1_cov/reports/coverage.dat"
        nonempty(dat)
        raw.append({"dut": dut, "path": str(dat.resolve()), "sha256": sha256(dat)})
    info = args.out / "merged.info"
    result = run_command(["verilator_coverage", "--annotate", str(args.out / "annotated"), "--write-info", str(info)] + [x["path"] for x in raw], root, args.out / "merge.log")
    if result["exit_code"]:
        raise EvidenceError("Verilator coverage merge failed")
    report = summarize(info, inv_path, root, raw, args.duts)
    write_json(args.out / "line_coverage.json", report)
    hit, total = sum(x["hit"] for x in report["sources"]), sum(x["found"] for x in report["sources"])
    md = ["# Owned deployment-top line coverage", "", f"Known lines: {hit}/{total}.",
          f"Denominator complete: {report['denominator_complete']}. Missing sources: {len(report['missing_sources'])}.",
          "", "| Source | Hit / found |", "| --- | ---: |"]
    md += [f"| {x['path']} | {x['hit']} / {x['found']} |" for x in report["sources"]]
    md += ["", "| Module | Source | Hit / found |", "| --- | --- | ---: |"]
    md += [f"| {x['name']} | {x['path']} | {x['hit']} / {x['found']} |" for x in report["modules"]]
    (args.out / "line_coverage.md").write_text("\n".join(md) + "\n")
    if not report["denominator_complete"]:
        raise EvidenceError("owned top sources absent from LCOV: " + ", ".join(report["missing_sources"]))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (EvidenceError, OSError, ValueError) as exc:
        print(f"FAIL: {exc}")
        raise SystemExit(1)
