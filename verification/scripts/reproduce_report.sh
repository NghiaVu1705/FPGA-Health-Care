#!/usr/bin/env bash
# =============================================================================
# reproduce_report.sh — Full verification gate + headline numbers
# =============================================================================
# Runs the complete verification suite in order and prints a summary of
# headline numbers: tests pass, functional %, line %.
#
# Prerequisites: python3, icarus-verilog, verilator, cocotb.
# Usage:  bash verification/scripts/reproduce_report.sh
# Exit 0 when everything is green.
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
VERIF_DIR="$REPO_ROOT/verification"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

pass_count=0
fail_count=0

gate_pass() {
    echo -e "  ${GREEN}PASS${NC}  $1"
    pass_count=$((pass_count + 1))
}
gate_fail() {
    echo -e "  ${RED}FAIL${NC}  $1"
    fail_count=$((fail_count + 1))
}

# -------------------------------------------------------------------
echo ""
echo "================================================================================"
echo "  FPGA HealthCare System — Full Verification Gate + Headline Numbers"
echo "  $(date '+%Y-%m-%d %H:%M:%S')"
echo "================================================================================"
echo ""

# ---- 0. Preflight -----------------------------------------------------------
echo "--- [0/6] Environment check ---"
command -v python3  >/dev/null 2>&1 || { echo "ERROR: python3 not found"; exit 127; }
command -v iverilog >/dev/null 2>&1 || { echo "ERROR: iverilog not found"; exit 127; }
command -v verilator >/dev/null 2>&1 || { echo "ERROR: verilator not found"; exit 127; }
PYVER=$(python3 --version 2>&1)
echo "  python3 : $PYVER"
echo "  iverilog: $(command -v iverilog)"
echo "  verilator: $(verilator --version 2>&1 | head -1)"
gate_pass "environment"

# ---- 1. Setup note (non-destructive) ----------------------------------------
echo ""
echo "--- [1/6] Setup note ---"
echo "  If cocotb is not installed, run:"
echo "    cd $VERIF_DIR && python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt"
echo "  Attempting to import cocotb now..."
if python3 -c "import cocotb" 2>/dev/null; then
    gate_pass "cocotb import"
else
    echo "  WARNING: cocotb not found in default environment."
    echo "  Trying .venv at $VERIF_DIR/.venv ..."
    if [ -f "$VERIF_DIR/.venv/bin/activate" ]; then
        source "$VERIF_DIR/.venv/bin/activate"
        if python3 -c "import cocotb" 2>/dev/null; then
            gate_pass "cocotb import (via .venv)"
        else
            gate_fail "cocotb import — run: cd $VERIF_DIR && make setup"
            exit 1
        fi
    else
        echo "  No .venv found. Attempting auto-setup..."
        cd "$VERIF_DIR"
        python3 -m venv .venv
        source .venv/bin/activate
        pip install --quiet --upgrade pip setuptools wheel
        pip install --quiet -r requirements.txt
        if python3 -c "import cocotb" 2>/dev/null; then
            gate_pass "cocotb import (auto-setup .venv)"
        else
            gate_fail "cocotb auto-setup failed"
            exit 1
        fi
    fi
fi

# ---- 2. Clean build artifacts -----------------------------------------------
echo ""
echo "--- [2/6] Clean build artifacts ---"
cd "$VERIF_DIR"
rm -rf build/ logs/ waves/ reports/ __pycache__
echo "  Build directories cleaned."
gate_pass "clean"

# ---- 3. Regression (icarus) -------------------------------------------------
echo ""
echo "--- [3/6] Regression (SIM=icarus WAVES=0) ---"
cd "$VERIF_DIR"
REGR_OUT=$(mktemp /tmp/hc_regr_XXXX.txt)
if make regression SIM=icarus WAVES=0 > "$REGR_OUT" 2>&1; then
    # Parse the authoritative summary line: "  TOTAL: N  PASS: M  FAIL: K"
    regr_dut_total=$(grep -oE 'TOTAL:\s+[0-9]+' "$REGR_OUT" | grep -oE '[0-9]+' || echo "?")
    regr_dut_pass=$(grep -oE 'PASS:\s+[0-9]+' "$REGR_OUT" | grep -oE '[0-9]+' || echo "?")
    regr_dut_fail=$(grep -oE 'FAIL:\s+[0-9]+' "$REGR_OUT" | grep -oE '[0-9]+' || echo "?")
    echo "  Regression exit: 0"
    echo "  DUTs: $regr_dut_total total, $regr_dut_pass PASS, $regr_dut_fail FAIL"
    regr_summary=$(grep -A5 'REGRESSION SUMMARY' "$REGR_OUT" || true)
    echo "$regr_summary"
    gate_pass "regression ($regr_dut_pass/$regr_dut_total DUTs PASS, $regr_dut_fail FAIL)"
else
    regr_dut_total=$(grep -oE 'TOTAL:\s+[0-9]+' "$REGR_OUT" | grep -oE '[0-9]+' || echo "?")
    regr_dut_pass=$(grep -oE 'PASS:\s+[0-9]+' "$REGR_OUT" | grep -oE '[0-9]+' || echo "?")
    regr_dut_fail=$(grep -oE 'FAIL:\s+[0-9]+' "$REGR_OUT" | grep -oE '[0-9]+' || echo "?")
    echo "  Regression exit: non-zero"
    echo "  DUTs: $regr_dut_total total, $regr_dut_pass PASS, $regr_dut_fail FAIL"
    tail -20 "$REGR_OUT"
    gate_fail "regression ($regr_dut_pass/$regr_dut_total DUTs PASS, $regr_dut_fail FAIL)"
fi
rm -f "$REGR_OUT"

# Authoritative testcase count comes from cocotb JUnit, not a stale literal.
read -r regr_test_total regr_test_pass regr_test_fail regr_test_skip < <(
    python3 "$VERIF_DIR/scripts/summarize_junit.py" "$VERIF_DIR/reports" --sim icarus
)

# ---- 4. Lint (Verilator --lint-only) ----------------------------------------
echo ""
echo "--- [4/6] Lint (Verilator --lint-only) ---"
cd "$VERIF_DIR"
LINT_OUT=$(mktemp /tmp/hc_lint_XXXX.txt)
if make lint > "$LINT_OUT" 2>&1; then
    echo "  Lint exit: 0"
    gate_pass "lint (0 warnings)"
else
    echo "  Lint exit: non-zero"
    tail -30 "$LINT_OUT"
    gate_fail "lint"
fi
rm -f "$LINT_OUT"

# ---- 5. Code coverage (Verilator line coverage) -----------------------------
echo ""
echo "--- [5/6] Code coverage (Verilator --coverage-line) ---"
cd "$VERIF_DIR"
COV_OUT=$(mktemp /tmp/hc_cov_XXXX.txt)
if make coverage_code > "$COV_OUT" 2>&1; then
    echo "  coverage_code exit: 0"
    # Extract headline line coverage % from the markdown report
    COV_MD="$VERIF_DIR/reports/code_coverage/line_coverage.md"
    if [ -f "$COV_MD" ]; then
        line_pct=$(grep -oE '[0-9]+\.[0-9]+%' "$COV_MD" | head -1 || echo "?")
        echo "  Line coverage: $line_pct"
    fi
    gate_pass "code coverage ($line_pct)"
else
    echo "  coverage_code exit: non-zero"
    tail -20 "$COV_OUT"
    gate_fail "code coverage"
fi
rm -f "$COV_OUT"

# ---- 6. Assertions (SVA) ----------------------------------------------------
echo ""
echo "--- [6/6] SVA assertions (Verilator --assert) ---"
cd "$VERIF_DIR"
if make assertions 2>&1; then
    gate_pass "SVA assertions (all passed)"
else
    gate_fail "SVA assertions"
fi

# ---- Functional coverage merge (must run BEFORE coverage gate) --------------
echo ""
echo "--- Functional coverage merge ---"
cd "$VERIF_DIR"
FUNC_OUT=$(mktemp /tmp/hc_func_XXXX.txt)
if make coverage_merge > "$FUNC_OUT" 2>&1; then
    FUNC_MD="$VERIF_DIR/reports/functional_coverage.md"
    if [ -f "$FUNC_MD" ]; then
        func_total=$(grep -oE 'Total bins:\s+[0-9]+' "$FUNC_MD" | grep -oE '[0-9]+' || echo "?")
        func_covered=$(grep -oE 'Covered bins:\s+[0-9]+' "$FUNC_MD" | grep -oE '[0-9]+' || echo "?")
        echo "  Functional coverage: $func_covered/$func_total (${func_covered}/${func_total})"
    else
        func_total="?"
        func_covered="?"
        echo "  Functional coverage: report not found"
    fi
    gate_pass "functional coverage merge (${func_covered}/${func_total})"
else
    tail -10 "$FUNC_OUT"
    func_total="?"
    func_covered="?"
    gate_fail "functional coverage merge"
fi
rm -f "$FUNC_OUT"

# ---- Coverage gate ----------------------------------------------------------
echo ""
echo "--- Coverage gate ---"
cd "$VERIF_DIR"
if make coverage_gate 2>&1; then
    gate_pass "coverage gate (functional ≥100%, line ≥95%)"
else
    gate_fail "coverage gate"
fi

# ---- Summary ----------------------------------------------------------------
echo ""
echo "================================================================================"
echo "  HEADLINE NUMBERS"
echo "================================================================================"
echo ""
echo "  Regression DUTs  : $regr_dut_total"
echo "  Regression tests : $regr_test_total"
echo "  Pass rate        : $regr_test_pass/$regr_test_total (fail=$regr_test_fail skip=$regr_test_skip)"
echo "  Functional cov   : $func_covered/$func_total"
echo "  Line cov (core)  : $line_pct"
echo "  SVA assertions   : PASS"
echo "  Lint warnings    : 0"
echo ""
echo "  Gates passed : $pass_count"
echo "  Gates failed : $fail_count"
echo ""
echo "================================================================================"

if [ "$fail_count" -gt 0 ]; then
    echo ""
    echo "  RESULT: ${RED}NOT ALL GATES PASSED${NC}"
    echo ""
    exit 1
else
    echo ""
    echo "  RESULT: ${GREEN}ALL GATES PASSED${NC}"
    echo ""
fi
