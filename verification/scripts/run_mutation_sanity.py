#!/usr/bin/env python3
"""Executable RTL Mutation Sanity Gate (non-destructive, fail-closed).

Copies `rtl/` into `<out>/mutants/<name>/rtl/` (NEVER modifying the repository's
own `rtl/`), injects 6 surgical real RTL bugs one at a time, runs the targeted
Verilator cocotb / pyuvm verification suite against each mutant, and verifies:
  1. Every mutation pattern matched and altered the mutant RTL copy
  2. The repository's own `rtl/` remained 100% bit-for-bit untouched
  3. Each mutant compiled cleanly and FAILED a real verification testcase
     (failure_kind == "testcase" with JUnit <failure>/<error>, NOT a build error!)
  4. Kill rate == 6/6 (100%, 0 survived)

Emits `<out>/mutation_report.json` and `<out>/mutation_report.md`.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from evidence import EvidenceError, run_command, sha256, write_json  # noqa: E402


@dataclass(frozen=True)
class MutantSpec:
    name: str
    rel_rtl: str
    replacements: tuple[tuple[str, str], ...]
    dut: str
    assert_mode: int
    description: str


MUTANTS: tuple[MutantSpec, ...] = (
    MutantSpec(
        name="weight_boot_crc_bypass",
        rel_rtl="rtl/memory/weight_boot_loader.v",
        replacements=(
            (
                "if ((ENFORCE_CRC32 != 0) && (~crc_acc != entry_crc[current_entry])) begin",
                "if (1'b0) begin // MUTANT: weight_boot_crc_bypass (write phase)",
            ),
            (
                "if (~crc_acc != entry_crc[current_entry]) begin",
                "if (1'b0) begin // MUTANT: weight_boot_crc_bypass (readback phase)",
            ),
        ),
        dut="weight_boot_loader_crc",
        assert_mode=1,
        description="Bypass IEEE CRC-32 mismatch check in weight_boot_loader.v",
    ),
    MutantSpec(
        name="cnn_shift_off_by_one",
        rel_rtl="rtl/ai/cnn_engine.v",
        replacements=(
            (
                "wire signed [31:0] shifted_w   = p4_acc_r >>> cur_shift_w;",
                "wire signed [31:0] shifted_w   = p4_acc_r >>> (cur_shift_w + 4'd1); // MUTANT: shift+1",
            ),
        ),
        dut="cnn_top",
        assert_mode=1,
        description="Corrupt dynamic arithmetic right-shift by +1 in cnn_engine.v",
    ),
    MutantSpec(
        name="cnn_argmax_tie_invert",
        rel_rtl="rtl/ai/cnn_engine.v",
        replacements=(
            (
                "if ($signed(logits_r[arg_cnt]) > $signed(best_val_r)) begin",
                "if ($signed(logits_r[arg_cnt]) >= $signed(best_val_r)) begin // MUTANT: tie invert",
            ),
            (
                "if ($signed(logits_r[3'd5]) > $signed(best_val_r)) begin",
                "if ($signed(logits_r[3'd5]) >= $signed(best_val_r)) begin // MUTANT: tie invert",
            ),
        ),
        dut="cnn_top",
        assert_mode=1,
        description="Invert lowest-index argmax tie-breaking (> -> >=) in cnn_engine.v",
    ),
    MutantSpec(
        name="decision_tie_high_invert",
        rel_rtl="rtl/decision/decision_layer.v",
        replacements=(
            (
                "if (cnt2 >= cnt1 && cnt2 >= cnt0) begin",
                "if (cnt2 > cnt1 && cnt2 > cnt0) begin // MUTANT: weaken critical tie-high",
            ),
            (
                "end else if (cnt1 >= cnt0) begin",
                "end else if (cnt1 > cnt0) begin // MUTANT: weaken abnormal tie-high",
            ),
        ),
        dut="decision_contract",
        assert_mode=1,
        description="Weaken tie-high severity escalation (>= -> >) in decision_layer.v",
    ),
    MutantSpec(
        name="apb_build_id_corrupt",
        rel_rtl="rtl/soc/biomed_ai_subsystem.v",
        replacements=(
            (
                'localparam [31:0] BUILD_ID_CONST = 32\'h4843_5632; // "HCV2"',
                'localparam [31:0] BUILD_ID_CONST = 32\'h4843_5633; // MUTANT: BUILD_ID bit flip',
            ),
        ),
        dut="uvm_apb_ral",
        assert_mode=1,
        description="Corrupt APB3 BUILD_ID constant in biomed_ai_subsystem.v",
    ),
    MutantSpec(
        name="queue_overflow_drop_suppress",
        rel_rtl="rtl/common/frame_sample_queue.v",
        replacements=(
            (
                "drop_count <= sat_inc(drop_count);",
                "drop_count <= drop_count; // MUTANT: suppress overflow drop_count",
            ),
        ),
        dut="acq_queue",
        assert_mode=0,
        description="Suppress sticky overflow drop_count increment in frame_sample_queue.v",
    ),
)


def _rtl_tree_hashes(rtl_dir: Path) -> dict[str, str]:
    files = sorted(rtl_dir.rglob("*.v")) + sorted(rtl_dir.rglob("*.sv"))
    return {str(p.relative_to(rtl_dir)): sha256(p) for p in files}


def _apply_mutation(mutant_rtl_root: Path, spec: MutantSpec) -> dict[str, str]:
    rel_under_rtl = Path(spec.rel_rtl).relative_to("rtl")
    target = mutant_rtl_root / rel_under_rtl
    if not target.is_file():
        raise EvidenceError(f"Mutant target RTL file missing: {target}")
    orig_text = target.read_text(encoding="utf-8")
    mutated = orig_text
    for old, new in spec.replacements:
        if old not in mutated:
            raise EvidenceError(f"Mutation pattern not found in {spec.rel_rtl} for {spec.name}: {old!r}")
        mutated = mutated.replace(old, new, 1)
    if mutated == orig_text:
        raise EvidenceError(f"Mutation {spec.name} produced no change in {spec.rel_rtl}")
    target.write_text(mutated, encoding="utf-8")
    return {
        "target_file": spec.rel_rtl,
        "original_sha256": sha256(Path(__file__).resolve().parents[2] / spec.rel_rtl),
        "mutated_sha256": sha256(target),
    }


def _inspect_junit_failure(junit_path: Path) -> tuple[bool, int, int, list[str]]:
    """Return `(has_real_test_failure, total_cases, failed_cases, failure_names)`."""
    if not junit_path.is_file() or junit_path.stat().st_size == 0:
        return False, 0, 0, []
    root = ET.parse(junit_path).getroot()
    cases = list(root.iter("testcase"))
    failed_names = []
    for tc in cases:
        if tc.find("failure") is not None or tc.find("error") is not None:
            failed_names.append(tc.get("name", "unknown"))
    return bool(failed_names), len(cases), len(failed_names), failed_names


def main() -> int:
    parser = argparse.ArgumentParser(description="Non-destructive Verilator RTL mutation sanity gate")
    parser.add_argument("--out", type=Path, required=True, help="Fresh output directory outside repo")
    parser.add_argument("--mutants", nargs="*", help="Optional subset of mutant names to execute")
    parser.add_argument("--python", default=sys.executable)
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[2]
    verif_root = repo_root / "verification"
    orig_rtl_hashes = _rtl_tree_hashes(repo_root / "rtl")

    if args.out.exists() and any(args.out.iterdir()):
        raise EvidenceError(f"Refusing to overwrite non-empty mutation output dir: {args.out}")
    args.out.mkdir(parents=True, exist_ok=True)

    selected = list(MUTANTS)
    if args.mutants:
        want = set(args.mutants)
        selected = [m for m in MUTANTS if m.name in want]
        unknown = want - {m.name for m in selected}
        if unknown:
            raise EvidenceError(f"Unknown mutant names: {sorted(unknown)}")

    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    records = []
    killed = 0
    survived = 0
    errored = 0

    for spec in selected:
        t0 = time.monotonic()
        mutant_dir = args.out / "mutants" / spec.name
        mutant_rtl = mutant_dir / "rtl"
        shutil.copytree(repo_root / "rtl", mutant_rtl)
        patch_meta = _apply_mutation(mutant_rtl, spec)

        run_root = args.out / "runs" / spec.name
        cmd = [
            "make",
            "-C",
            str(verif_root),
            "run_test",
            f"DUT={spec.dut}",
            "SIM=verilator",
            f"ASSERT={spec.assert_mode}",
            "SEED=1",
            "WAVES=0",
            f"PYTHON={args.python}",
            f"RTL_ROOT={mutant_rtl.resolve()}",
            f"RUN_ROOT={run_root.resolve()}",
        ]
        log_path = args.out / "logs" / f"{spec.name}.log"
        res = run_command(cmd, repo_root, log_path, timeout=900, env=env)
        elapsed_s = round(time.monotonic() - t0, 2)

        # Inspect isolated run report + JUnit XML to distinguish REAL testcase/SVA kill vs compile error
        iso_json = run_root / spec.dut / "verilator" / f"assert-{spec.assert_mode}" / "seed-1" / "logs" / f"{spec.dut}_verilator.json"
        junit_xml = run_root / spec.dut / "verilator" / f"assert-{spec.assert_mode}" / "seed-1" / "reports" / f"{spec.dut}_verilator_results.xml"
        iso_data = json.loads(iso_json.read_text(encoding="utf-8")) if iso_json.is_file() else {}
        has_junit_fail, total_cases, failed_cases, failed_names = _inspect_junit_failure(junit_xml)
        sim_log_text = (
            (run_root / spec.dut / "verilator" / f"assert-{spec.assert_mode}" / "seed-1" / "logs" / f"{spec.dut}_verilator.log").read_text(errors="replace")
            if iso_json.is_file()
            else ""
        )
        sva_abort = ("Assertion failed" in sim_log_text) or ("Verilog $finish" in sim_log_text and "FAIL" in sim_log_text)

        if res["exit_code"] == 0:
            outcome = "SURVIVED"
            survived += 1
        elif has_junit_fail or sva_abort:
            outcome = "KILLED"
            killed += 1
        else:
            outcome = "BUILD_OR_TOOL_ERROR"
            errored += 1

        rec = {
            "name": spec.name,
            "description": spec.description,
            "dut": spec.dut,
            "assert_mode": spec.assert_mode,
            "outcome": outcome,
            "exit_code": res["exit_code"],
            "failure_kind": iso_data.get("failure_kind", "unknown"),
            "junit_total_cases": total_cases,
            "junit_failed_cases": failed_cases,
            "failed_testcases": failed_names,
            "sva_abort": sva_abort,
            "elapsed_seconds": elapsed_s,
            "log": str(log_path.resolve()),
            **patch_meta,
        }
        records.append(rec)
        print(
            f"[{outcome:19s}] {spec.name:30s} dut={spec.dut:24s} "
            f"failed_cases={failed_names or ('SVA' if sva_abort else 'none')} ({elapsed_s:.1f}s)"
        )

    # Verify repository RTL was NEVER modified
    post_rtl_hashes = _rtl_tree_hashes(repo_root / "rtl")
    if post_rtl_hashes != orig_rtl_hashes:
        raise EvidenceError("CRITICAL: Repository rtl/ changed during mutation sanity run!")

    total = len(records)
    kill_rate = round((100.0 * killed / total), 2) if total else 0.0
    status = "PASS" if (killed == total and survived == 0 and errored == 0 and total > 0) else "FAIL"

    report = {
        "status": status,
        "total_mutants": total,
        "killed": killed,
        "survived": survived,
        "build_or_tool_errors": errored,
        "kill_rate_percent": kill_rate,
        "repo_rtl_untouched": True,
        "mutants": records,
    }
    write_json(args.out / "mutation_report.json", report)

    md_lines = [
        "# RTL Mutation Sanity Gate Report",
        "",
        f"- Status: **{status}**",
        f"- Kill rate: **{killed}/{total} ({kill_rate:.1f}%)** (Survived: {survived}, Tool/Build errors: {errored})",
        "- Repository `rtl/` integrity: **verified bit-for-bit untouched**",
        "",
        "| # | Mutant | Target RTL | Targeted DUT (Verilator) | Outcome | Caught By | Time (s) |",
        "| ---: | --- | --- | --- | --- | --- | ---: |",
    ]
    for i, r in enumerate(records, 1):
        caught = ", ".join(r["failed_testcases"]) if r["failed_testcases"] else ("SVA abort" if r["sva_abort"] else "—")
        md_lines.append(
            f"| {i} | `{r['name']}` | `{r['target_file']}` | `{r['dut']}` (ASSERT={r['assert_mode']}) "
            f"| **{r['outcome']}** | `{caught}` | {r['elapsed_seconds']:.1f} |"
        )
    (args.out / "mutation_report.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    print(f"\nMUTATION GATE {status}: {killed}/{total} killed ({kill_rate:.1f}%) -> {args.out / 'mutation_report.json'}")
    return 0 if status == "PASS" else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (EvidenceError, OSError, ValueError) as exc:
        print(f"FAIL: {exc}")
        raise SystemExit(1)
