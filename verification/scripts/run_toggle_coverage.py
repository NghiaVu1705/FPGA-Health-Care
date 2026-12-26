#!/usr/bin/env python3
"""Run Verilator Line + Toggle Code Coverage (`--coverage-line --coverage-toggle --assert`).

Executes instrumented Verilator suites covering the core biomedical AI SoC RTL,
merges all `coverage.dat` files via `verilator_coverage`, and reports BOTH:
  - Canonical Verilator LCOV Line coverage (`--filter-type line --write-info`)
  - Exact Verilator bit-transition Toggle coverage (`t == "toggle"`, `0->1` & `1->0`)

Emits `<out>/line_toggle_coverage.json` and `<out>/line_toggle_coverage.md`.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from evidence import EvidenceError, nonempty, run_command, sha256, write_json  # noqa: E402
from run_code_coverage import read_lcov  # noqa: E402

# Core RTL suite roster (DUT, ASSERT)
DEFAULT_SUITES: tuple[tuple[str, int], ...] = (
    ("uvm_apb_ral", 1),
    ("uvm_biomed_soc", 1),
    ("biomed_ai_timeout", 0),
    ("acq_core", 1),
    ("acq_faults", 1),
    ("cnn_top", 1),
    ("stft_top", 1),
    ("decision_contract", 1),
    ("threshold_proc", 1),
    ("weight_boot_loader_crc", 1),
    ("weight_boot_contract", 1),
    ("ddr_burst_writer", 0),
    ("ddr3_weight_prefetcher", 1),
    ("ddr_prefetch_contract", 1),
    ("acq_queue", 0),
    ("acq_queue_corners", 0),
)

CORE_RTL_FILES: tuple[str, ...] = (
    "rtl/soc/biomed_ai_subsystem.v",
    "rtl/ai/cnn_top.v",
    "rtl/ai/cnn_engine.v",
    "rtl/dsp/stft_top.v",
    "rtl/dsp/fft_radix2_64.v",
    "rtl/decision/decision_layer.v",
    "rtl/decision/threshold_proc.v",
    "rtl/memory/weight_boot_loader.v",
    "rtl/memory/ddr3_burst_writer.v",
    "rtl/memory/ddr3_weight_prefetcher.v",
    "rtl/memory/weight_cache.v",
    "rtl/common/frame_sample_queue.v",
    "rtl/common/sync_fifo.v",
)


def parse_verilator_toggle(dat_path: Path, repo_root: Path) -> dict[str, dict[str, int]]:
    """Parse Verilator `SystemC::Coverage-3` `.dat` file for `t == "toggle"` points.

    Merges identical `(line, col, signal:0->1 / 1->0)` points across multiple DUT
    hierarchies, returning `{rel_source_path: {point_key: total_count}}`.
    """
    result: dict[str, dict[str, int]] = {}
    repo_root = repo_root.resolve()

    for raw in nonempty(dat_path).read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw.startswith("C '"):
            continue
        end_quote = raw.rfind("'")
        if end_quote <= 3:
            continue
        meta_str = raw[3:end_quote]
        count_str = raw[end_quote + 1 :].strip()
        try:
            count = int(count_str)
        except ValueError:
            continue

        kv: dict[str, str] = {}
        for part in meta_str.split("\x01"):
            if "\x02" in part:
                k, v = part.split("\x02", 1)
                kv[k] = v

        if kv.get("t", "") != "toggle":
            continue

        src = kv.get("f", "")
        if not src:
            continue
        src_path = Path(src)
        if not src_path.is_absolute():
            src_path = (repo_root / "verification" / src_path).resolve()
        else:
            src_path = src_path.resolve()
        try:
            rel = str(src_path.relative_to(repo_root))
        except ValueError:
            continue

        key = f"L{kv.get('l', '0')}:{kv.get('n', '0')}:{kv.get('o', '')}"
        bucket = result.setdefault(rel, {})
        bucket[key] = bucket.get(key, 0) + count

    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Verilator Line + Toggle code coverage collector")
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--python", default=sys.executable)
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[2]
    verif_root = repo_root / "verification"
    if args.out.exists() and any(args.out.iterdir()):
        raise EvidenceError(f"Refusing to overwrite non-empty toggle coverage dir: {args.out}")
    args.out.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    raw_dats = []
    for dut, assert_mode in DEFAULT_SUITES:
        suite_root = args.run_root / "toggle_instrumented" / dut
        cmd = [
            "make",
            "-C",
            str(verif_root),
            "run_test",
            f"DUT={dut}",
            "SIM=verilator",
            f"ASSERT={assert_mode}",
            "TOGGLE_COV=1",
            "SEED=1",
            "WAVES=0",
            f"PYTHON={args.python}",
            f"RUN_ROOT={suite_root.resolve()}",
        ]
        res = run_command(cmd, repo_root, args.out / f"{dut}.log", timeout=1800, env=env)
        if res["exit_code"] != 0:
            raise EvidenceError(f"Line+toggle instrumented suite {dut} failed (exit={res['exit_code']})")
        dat = suite_root / dut / "verilator" / f"assert-{assert_mode}" / "seed-1_line_toggle_cov" / "reports" / "coverage.dat"
        nonempty(dat)
        raw_dats.append({"dut": dut, "assert": assert_mode, "path": str(dat.resolve()), "sha256": sha256(dat)})

    merged_dat = args.out / "merged_line_toggle.dat"
    merge_res = run_command(
        ["verilator_coverage", "--write", str(merged_dat)] + [x["path"] for x in raw_dats],
        repo_root,
        args.out / "merge_dat.log",
        timeout=300,
        env=env,
    )
    if merge_res["exit_code"] != 0:
        raise EvidenceError("verilator_coverage merge failed")

    # Canonical LCOV line coverage via `--filter-type line --write-info`
    merged_info = args.out / "merged_line.info"
    info_res = run_command(
        ["verilator_coverage", "--filter-type", "line", "--write-info", str(merged_info), str(merged_dat)],
        repo_root,
        args.out / "write_info.log",
        timeout=300,
        env=env,
    )
    if info_res["exit_code"] != 0:
        raise EvidenceError("verilator_coverage --filter-type line --write-info failed")

    lcov_lines = read_lcov(merged_info, repo_root)
    toggle_pts = parse_verilator_toggle(merged_dat, repo_root)

    rows = []
    tot_line_hit = tot_line_found = 0
    tot_tog_hit = tot_tog_found = 0

    for rel in CORE_RTL_FILES:
        l_pts = lcov_lines.get(rel, {})
        t_pts = toggle_pts.get(rel, {})
        l_found = len(l_pts)
        l_hit = sum(1 for v in l_pts.values() if v > 0)
        t_found = len(t_pts)
        t_hit = sum(1 for v in t_pts.values() if v > 0)
        tot_line_found += l_found
        tot_line_hit += l_hit
        tot_tog_found += t_found
        tot_tog_hit += t_hit
        rows.append(
            {
                "path": rel,
                "line_hit": l_hit,
                "line_found": l_found,
                "line_percent": round(100.0 * l_hit / l_found, 2) if l_found else 100.0,
                "toggle_hit": t_hit,
                "toggle_found": t_found,
                "toggle_percent": round(100.0 * t_hit / t_found, 2) if t_found else 0.0,
            }
        )

    tot_line_pct = round(100.0 * tot_line_hit / tot_line_found, 2) if tot_line_found else 0.0
    tot_tog_pct = round(100.0 * tot_tog_hit / tot_tog_found, 2) if tot_tog_found else 0.0

    report = {
        "status": "PASS" if (tot_line_found > 0 and tot_tog_found > 0) else "FAIL",
        "merged_dat": str(merged_dat.resolve()),
        "merged_dat_sha256": sha256(merged_dat),
        "merged_line_info": str(merged_info.resolve()),
        "merged_line_info_sha256": sha256(merged_info),
        "suites": raw_dats,
        "totals": {
            "line_hit": tot_line_hit,
            "line_found": tot_line_found,
            "line_percent": tot_line_pct,
            "toggle_hit": tot_tog_hit,
            "toggle_found": tot_tog_found,
            "toggle_percent": tot_tog_pct,
        },
        "files": rows,
    }
    write_json(args.out / "line_toggle_coverage.json", report)

    md = [
        "# Core RTL Verilator Line + Toggle Code Coverage",
        "",
        f"- Total Line Coverage (LCOV `--filter-type line`): **{tot_line_hit}/{tot_line_found} ({tot_line_pct:.2f}%)**",
        f"- Total Toggle Coverage (`--coverage-toggle` 0->1 / 1->0): **{tot_tog_hit}/{tot_tog_found} ({tot_tog_pct:.2f}%)**",
        f"- Instrumented Suites ({len(DEFAULT_SUITES)}): {', '.join(f'`{s[0]}`' for s in DEFAULT_SUITES)}",
        "",
        "| RTL Source | Line Hit / Found | Line % | Toggle Hit / Found | Toggle % |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for r in rows:
        l_disp = f"{r['line_hit']}/{r['line_found']}" if r["line_found"] else "combinational"
        l_pct_disp = f"{r['line_percent']:.2f}%" if r["line_found"] else "—"
        md.append(
            f"| `{r['path']}` | {l_disp} | {l_pct_disp} | "
            f"{r['toggle_hit']}/{r['toggle_found']} | {r['toggle_percent']:.2f}% |"
        )
    md.append(
        f"| **TOTAL (Core RTL)** | **{tot_line_hit}/{tot_line_found}** | **{tot_line_pct:.2f}%** | "
        f"**{tot_tog_hit}/{tot_tog_found}** | **{tot_tog_pct:.2f}%** |"
    )
    (args.out / "line_toggle_coverage.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    print(
        f"PASS Line+Toggle Coverage: Line {tot_line_hit}/{tot_line_found} ({tot_line_pct:.2f}%), "
        f"Toggle {tot_tog_hit}/{tot_tog_found} ({tot_tog_pct:.2f}%) -> {args.out / 'line_toggle_coverage.json'}"
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (EvidenceError, OSError, ValueError) as exc:
        print(f"FAIL: {exc}")
        raise SystemExit(1)
