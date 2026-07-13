# Reproducibility Guide — FPGA HealthCare System

This document describes how to reproduce all verification and coverage numbers
reported in `docs/Spec.md` §11–§12 and `README.md`.

## Prerequisites

- **Python 3.12+** with pip
- **Icarus Verilog** (`brew install icarus-verilog`)
- **Verilator** (`brew install verilator`)
- **cocotb** (installed via `pip install -r verification/requirements.txt`)
- macOS, Linux, or WSL2

## Quick Start (one command)

```bash
bash verification/scripts/reproduce_report.sh
```

This runs the full verification gate and prints the headline numbers.
Exit code 0 means everything is green.

## Step-by-step

### 1. Environment setup

```bash
cd verification
python3 -m venv /tmp/hc_venv
source /tmp/hc_venv/bin/activate
pip install -r requirements.txt
cd ..
```

### 2. Regression (all 29 DUTs, 55 tests)

```bash
cd verification
make regression SIM=icarus WAVES=0
```

Expected: 29 PASS, 0 FAIL.

### 3. Lint (Verilator --lint-only, zero warnings)

```bash
make lint
```

Expected: all modules PASS, zero warnings.

### 4. Code coverage (Verilator line coverage)

```bash
make coverage_code
```

Expected: total line coverage ≥ 95.0%.

### 5. SVA assertions (Verilator concurrent assertions)

```bash
make assertions
```

Expected: 9 SVA assertion runs pass (no property violated).

### 6. Formal bounded proofs

Install Yosys, Z3, and SymbiYosys, then run:

```bash
make formal REQUIRE_FORMAL=1
```

Expected: CDC handshake, CRC32, decision layer, and threshold processor PASS.

### 7. Coverage gate

```bash
make coverage_gate
```

Expected: exit 0 (functional ≥ 100%, line ≥ 95%).

### 8. Functional coverage merge

First run a regression (step 2), then:

```bash
make coverage_merge
```

Expected: 170/170 bins hit (100%).

## Expected headline numbers

| Metric | Value |
|--------|-------|
| Regression DUTs | 29 |
| Regression tests | 55 |
| Pass rate | 100% (55/55) |
| Functional coverage | 170/170 = 100% |
| Line coverage (Verilator, core RTL) | ≥ 95.0% |
| SVA assertions | 9 PASS |
| Formal BMC | 4 PASS |
| Lint warnings | 0 |

## Reproducing specific numbers

### Per-channel latency estimates (analytical)

The performance numbers in `docs/Spec.md` §12 are derived from RTL parameters
documented inline in the source code.  Key parameters:

| Parameter | Value | Source |
|-----------|-------|--------|
| `sys_clk` | 50 MHz | `top_shared_ai.v` |
| `PIPELINE_FLUSH_CYCLES` | 15 | `biomed_shared_ai_system.v:19` |
| `CNN_CACHE_LOAD_CYCLES` | 512 | `biomed_shared_ai_system.v:20` |
| `CNN_INFER_TIMEOUT` | 1,000,000 | `biomed_shared_ai_system.v:21` |
| STFT collection | 2048 samples | `stft_top.v` |
| CNN layers | 6 (DW1→PW1→MP1→DW2→PW2→MP2→GAP→FC) | `cnn_top.v` |

Formula: `Latency = (PREFETCH + RESET + CNN_LOAD + COLLECT + INFERENCE + NEXT) × 20 ns`

See §12.1–§12.2 in `docs/Spec.md` for the full derivation.

### Synthesis & P&R numbers

The FPGA resource and timing numbers in `docs/Spec.md` §11 were produced by
**Gowin IDE V1.9.11 Education** on a Gowin GW5AST-LV138PG484AC1/I0 device.
The checked release evidence is stored under `artifacts/pnr/latest/`. Re-run
the complete synthesis, place-and-route, timing analysis, and bitstream flow
from the repository root with:

```bash
# macOS application bundle (sets the required DYLD paths)
./run_gowin_macos.sh

# Linux/Windows shell with gw_sh already on PATH
gw_sh run_gowin.tcl
```

Transient tool output is written to `build_gowin/healthcare/impl/` and is
ignored by Git; the selected reports and bitstream are copied into the release
evidence directory after a successful build.

## Notes

- The script `verification/scripts/reproduce_report.sh` runs steps 1–7 in order
  and prints a summary.  You can run individual steps as needed.
- All commands must be run from the repository root.
- The `full_instance` test exercises the 3-lane `biomed_full_system` wrapper
  (study-only — not the Final build target).
- `asic_top` is NOT in this repo (future work / external).  No synthesis or
  simulation of it is possible without the missing `asic/` wrapper and SRAM
  macro models.
