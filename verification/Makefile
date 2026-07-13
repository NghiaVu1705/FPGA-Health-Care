# Makefile - Unified cocotb test runner
.DEFAULT_GOAL := run_test

SIM ?= icarus
WAVES ?= 0
# CODE_COV=1 enables Verilator build-time code coverage (see coverage_code).
# NB: do NOT name this COVERAGE — that env var is reserved by cocotb for Python
# user-coverage and collides with this repo's local `coverage/` package.
CODE_COV ?= 0
DUT ?= threshold_proc
TOPLEVEL_LANG ?= verilog
# NOTE: asic_top is excluded — the asic/ wrapper + SRAM macro models are not part
# of this repo (Spec 5 documents them but the files are absent), so it cannot be
# elaborated here. Re-add it once asic/ is present.
DUTS ?= threshold_proc decision_layer stft_top stft_parity cnn_top cnn_submodules conv2d_engine_direct fft_radix2_64 severity_mapper uart_top spi_slave i2c_slave cdc_bus_handshake vga_timing waveform_display osd_overlay text_renderer weight_boot_loader weight_boot_loader_crc ddr3_weight_prefetcher weight_cache shared_ai_system shared_ai_timeout shared_ai_full_pipeline top_shared_ai_smoke vendor_boundary full_instance top_lite top_full_lint

VERIF_ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
RTL_ROOT   := $(abspath $(VERIF_ROOT)/../rtl)
# Code-coverage builds go to a separate dir so they never collide with (or skip
# rebuilding over) the normal non-instrumented Verilator/Icarus build.
COV_SUFFIX :=
ifeq ($(CODE_COV),1)
COV_SUFFIX := _cov
endif
BUILD_DIR  := $(VERIF_ROOT)/build/$(DUT)/$(SIM)$(COV_SUFFIX)
LOG_DIR    := $(VERIF_ROOT)/logs
REPORT_DIR := $(VERIF_ROOT)/reports
WAVE_DIR   := $(VERIF_ROOT)/waves

export PYTHONPATH := $(VERIF_ROOT):$(PYTHONPATH)
export RTL_ROOT
export TOPLEVEL_LANG
export FUNCTIONAL_COVERAGE_FILE := $(REPORT_DIR)/$(DUT)_$(SIM)_coverage.jsonl

# Create necessary directories
$(shell mkdir -p $(BUILD_DIR) $(LOG_DIR) $(REPORT_DIR) $(WAVE_DIR))

# Include filelist for the selected DUT
include $(VERIF_ROOT)/filelists/$(DUT).mk

# SVA assertions (Verilator only — Icarus 13 supports neither concurrent SVA nor
# bind). ASSERT=1 pulls in sva/$(DUT)_sva.sv (concurrent assert property + bind)
# and enables --assert so a violated property aborts the sim (test fails).
SVA_DIR := $(VERIF_ROOT)/sva
ifeq ($(ASSERT),1)
ifeq ($(SIM),verilator)
VERILOG_SOURCES += $(wildcard $(SVA_DIR)/$(DUT)_sva.sv)
COMPILE_ARGS += --assert
endif
endif

# Simulator settings
ifeq ($(SIM),verilator)
    EXTRA_ARGS += --trace-fst --trace-structs -Wno-fatal
    SIM_BUILD := $(BUILD_DIR)
    # Build-time LINE code-coverage instrumentation. Must be in COMPILE_ARGS
    # (verilate step), NOT EXTRA_ARGS (which also reaches the runtime executable).
    # cocotb's verilator.cpp writes coverage.dat on finish. Toggle coverage is
    # intentionally NOT enabled: this is a memory/bus-heavy DSP design (2048-deep
    # sample buffers, wide spectrogram/weight arrays), so toggle points are
    # dominated by data bits a directed test never fully exercises and are not a
    # meaningful gate. Line coverage measures "was the RTL executed".
    ifeq ($(CODE_COV),1)
        COMPILE_ARGS += --coverage-line
    endif
else
    COMPILE_ARGS += -g2005-sv
    SIM_BUILD := $(BUILD_DIR)
endif

ifeq ($(SIM),icarus)
    ifeq ($(shell command -v iverilog 2>/dev/null),)
        ICARUS_BIN_DIR := /__missing_icarus__
    endif
endif

COCOTB_RESULTS_FILE := $(REPORT_DIR)/$(DUT)_$(SIM)_results.xml

# Synthesizable owned-RTL DUTs that elaborate cleanly under Verilator for code
# (line + toggle) coverage. conv2d_engine_direct is excluded (its filelist uses
# the Icarus-only -P param override); conv2d is covered transitively via cnn_top.
COV_DUTS ?= threshold_proc decision_layer fft_radix2_64 severity_mapper stft_top cnn_top cnn_submodules weight_boot_loader ddr3_weight_prefetcher weight_cache shared_ai_system shared_ai_full_pipeline osd_overlay text_renderer waveform_display vga_timing spi_slave uart_top i2c_slave cdc_bus_handshake
COV_CODE_DIR := $(REPORT_DIR)/code_coverage

# DUTs carrying SVA bind checkers (sva/<dut>_sva.sv). Verilator-only.
SVA_DUTS ?= decision_layer weight_boot_loader ddr3_weight_prefetcher shared_ai_system stft_top cnn_top uart_top i2c_slave threshold_proc

# Random-stability: DUTs with constrained-random stimulus, swept over many seeds.
SEED_DUTS ?= threshold_proc decision_layer conv2d_engine_direct stft_top cnn_submodules fft_radix2_64
SEEDS     ?= 1 2 3 4 5 6 7 8 9 10

.PHONY: run_test preflight regression coverage coverage_merge coverage_code coverage_gate assertions regression_seeds clean lint formal setup

run_test: preflight
	@rm -f $(FUNCTIONAL_COVERAGE_FILE)
	@bash -o pipefail -c '$(MAKE) --no-print-directory sim DUT=$(DUT) SIM=$(SIM) SIM_BUILD=$(BUILD_DIR) COCOTB_RESULTS_FILE=$(COCOTB_RESULTS_FILE) 2>&1 | tee $(LOG_DIR)/$(DUT)_$(SIM).log'

regression: preflight
	@failed=""; \
	for dut in $(DUTS); do \
		printf '\n==== Running DUT=%s SIM=$(SIM) ====\n' "$$dut"; \
		if $(MAKE) --no-print-directory run_test DUT=$$dut SIM=$(SIM) WAVES=$(WAVES); then \
			printf '  => PASS\n'; \
		else \
			printf '  => FAIL\n'; \
			failed="$$failed $$dut"; \
		fi; \
	done; \
	printf '\n========================================\n'; \
	printf '        REGRESSION SUMMARY\n'; \
	printf '========================================\n'; \
	total=0; pass=0; fail=0; \
	for dut in $(DUTS); do \
		total=$$((total + 1)); \
		case " $$failed " in *" $$dut "*) fail=$$((fail + 1)); printf '  FAIL  %s\n' "$$dut";; \
		*) pass=$$((pass + 1)); printf '  PASS  %s\n' "$$dut";; esac; \
	done; \
	printf '%s\n' '----------------------------------------'; \
	printf '  TOTAL: %d  PASS: %d  FAIL: %d\n' "$$total" "$$pass" "$$fail"; \
	printf '========================================\n'; \
	if [ -n "$$failed" ]; then \
		printf '\nFAILING DUTs: %s\n' "$$failed"; \
		exit 1; \
	fi

coverage: regression coverage_merge

coverage_merge:
	@python -m coverage.functional_coverage merge --plan $(VERIF_ROOT)/coverage/coverage_plan.json --reports $(REPORT_DIR)

# Verilator line code coverage over the synthesizable owned-RTL DUTs.
# Each DUT is rebuilt instrumented (CODE_COV=1 -> separate _cov build dir),
# emits coverage.dat in the run cwd, which is collected per-DUT and merged.
coverage_code:
	@command -v verilator >/dev/null 2>&1 || { echo "ERROR: verilator not found"; exit 127; }
	@mkdir -p $(COV_CODE_DIR)
	@rm -f $(COV_CODE_DIR)/*.dat
	@set -e; for dut in $(COV_DUTS); do \
		printf '\n==== code coverage DUT=%s ====\n' "$$dut"; \
		rm -f $(VERIF_ROOT)/coverage.dat; \
		$(MAKE) --no-print-directory run_test DUT=$$dut SIM=verilator CODE_COV=1 WAVES=0; \
		if [ -f $(VERIF_ROOT)/coverage.dat ]; then \
			mv $(VERIF_ROOT)/coverage.dat $(COV_CODE_DIR)/$$dut.dat; \
		else \
			echo "WARN: no coverage.dat produced for $$dut"; \
		fi; \
	done
	@echo "\n---- merging code coverage ----"
	@verilator_coverage --annotate $(COV_CODE_DIR)/annotated --write-info $(COV_CODE_DIR)/merged.info $(COV_CODE_DIR)/*.dat > $(COV_CODE_DIR)/verilator_coverage.txt 2>&1
	@python -m coverage.code_cov_summary $(COV_CODE_DIR)/merged.info $(COV_CODE_DIR)/line_coverage.md
	@echo "Annotated sources + line_coverage.md in $(COV_CODE_DIR)"

# SVA assertion runs (Verilator --assert). A violated concurrent property aborts
# the sim, which surfaces as a failed cocotb test. All DUTs must report PASS.
assertions:
	@command -v verilator >/dev/null 2>&1 || { echo "ERROR: verilator not found"; exit 127; }
	@set -e; for dut in $(SVA_DUTS); do \
		printf '\n==== SVA DUT=%s ====\n' "$$dut"; \
		$(MAKE) --no-print-directory run_test DUT=$$dut SIM=verilator ASSERT=1 WAVES=0; \
	done
	@echo "\nAll SVA assertion runs passed (no property violated)."

# Multi-seed random stability: re-run the constrained-random DUTs across many
# cocotb seeds. Any seed-dependent failure (random instability) shows up as a
# non-PASS for that seed. Override with SEEDS="..." / SEED_DUTS="...".
regression_seeds: preflight
	@set -e; for s in $(SEEDS); do \
		for dut in $(SEED_DUTS); do \
			printf '\n==== seed=%s DUT=%s ====\n' "$$s" "$$dut"; \
			COCOTB_RANDOM_SEED=$$s $(MAKE) --no-print-directory run_test DUT=$$dut SIM=$(SIM) WAVES=0; \
		done; \
	done
	@echo "\nAll seeds passed for: $(SEED_DUTS)"

preflight:
	@if [ "$(SIM)" = "icarus" ]; then \
		command -v iverilog >/dev/null 2>&1 || { printf '%s\n' "ERROR: iverilog not found. Install simulator tools with: brew install icarus-verilog verilator gtkwave"; exit 127; }; \
		command -v vvp >/dev/null 2>&1 || { printf '%s\n' "ERROR: vvp not found. Install simulator tools with: brew install icarus-verilog verilator gtkwave"; exit 127; }; \
	fi
	@if [ "$(SIM)" = "verilator" ]; then \
		command -v verilator >/dev/null 2>&1 || { printf '%s\n' "ERROR: verilator not found. Install simulator tools with: brew install icarus-verilog verilator gtkwave"; exit 127; }; \
	fi

# ── Lint target: Verilator -Wall --lint-only over owned synthesizable RTL
# Warnings suppressed:
#   DECLFILENAME   — style (filenames differ from module names; intentional)
#   UNUSEDPARAM    — style (unused params in generic modules; intentional)
#   UNUSEDSIGNAL   — style (unused output ports on submodules; intentional)
# All other warnings must be zero (regression gate).
LINT_FLAGS := -Wall -Wno-DECLFILENAME -Wno-UNUSEDPARAM -Wno-UNUSEDSIGNAL
LINT_SHARED_AI_SRCS := $(RTL_ROOT)/memory/ddr3_weight_prefetcher.v \
                       $(RTL_ROOT)/memory/weight_cache_512x8.v \
                       $(RTL_ROOT)/healthcare_core/threshold/threshold_proc.v \
                       $(RTL_ROOT)/healthcare_core/decision/decision_layer.v \
                       $(RTL_ROOT)/healthcare_core/stft/fft_radix2_64.v \
                       $(RTL_ROOT)/healthcare_core/stft/stft_top.v \
                       $(RTL_ROOT)/healthcare_core/cnn_accelerator/mac_unit.v \
                       $(RTL_ROOT)/healthcare_core/cnn_accelerator/relu_unit.v \
                       $(RTL_ROOT)/healthcare_core/cnn_accelerator/maxpool_unit.v \
                       $(RTL_ROOT)/healthcare_core/cnn_accelerator/global_maxpool_unit.v \
                       $(RTL_ROOT)/healthcare_core/cnn_accelerator/conv2d_engine.v \
                       $(RTL_ROOT)/healthcare_core/cnn_accelerator/fc_layer.v \
                       $(RTL_ROOT)/healthcare_core/cnn_accelerator/cnn_top.v \
                       $(RTL_ROOT)/system/biomed_shared_ai_system.v
LINT_DISPLAY_SRCS := $(RTL_ROOT)/healthcare_core/threshold/threshold_proc.v \
                     $(RTL_ROOT)/display/vga_timing.v \
                     $(RTL_ROOT)/display/waveform_display.v \
                     $(RTL_ROOT)/display/osd_overlay.v \
                     $(RTL_ROOT)/display/text_renderer.v
LINT_SERIAL_SRCS  := $(RTL_ROOT)/serial_comm/uart/uart_rx.v \
                     $(RTL_ROOT)/serial_comm/uart/uart_tx.v \
                     $(RTL_ROOT)/serial_comm/uart/uart_top.v \
                     $(RTL_ROOT)/serial_comm/i2c_slave/i2c_slave.v \
                     $(RTL_ROOT)/serial_comm/spi_slave/spi_slave.v

lint:
	@echo "=== Lint: shared_ai_system (top=biomed_shared_ai_system) ==="
	@verilator --lint-only $(LINT_FLAGS) --top-module biomed_shared_ai_system $(LINT_SHARED_AI_SRCS)
	@echo "=== Lint: display modules ==="
	@for m in vga_timing waveform_display osd_overlay text_renderer; do \
		verilator --lint-only $(LINT_FLAGS) --top-module $$m $(LINT_DISPLAY_SRCS); \
	done
	@echo "=== Lint: serial_comm modules ==="
	@for m in uart_rx uart_tx uart_top i2c_slave spi_slave; do \
		verilator --lint-only $(LINT_FLAGS) --top-module $$m $(LINT_SERIAL_SRCS); \
	done
	@echo "=== Lint: all modules PASS (zero warnings) ==="

clean::
	rm -rf build/ logs/ waves/ reports/ __pycache__

# ── Coverage gate: fail build if functional < 100% or total line < 95% ──────
coverage_gate:
	@python3 $(VERIF_ROOT)/coverage_gate.py

# ── Formal verification harnesses (requires SymbiYosys / oss-cad-suite) ──────
# Target detects sby absence and skips gracefully (exit 0), printing a
# clear message.  All .sby files live under verification/formal/ and target
# bounded model checking of conservative properties for safety-critical
# small modules.
FORMAL_DIR := $(VERIF_ROOT)/formal
REQUIRE_FORMAL ?= 0

formal:
	@if command -v sby >/dev/null 2>&1; then \
		set -e; cd $(FORMAL_DIR); \
		for sbyfile in *.sby; do \
			printf '\n==== formal proof: %s ====\n' "$$(basename $$sbyfile)"; \
			sby -f "$$sbyfile"; \
		done; \
		echo "\nAll formal proofs completed."; \
	else \
		echo "------------------------------------------------------"; \
		echo "  SymbiYosys (sby) is not installed.                   "; \
		echo "  Install oss-cad-suite to run formal proofs:          "; \
		echo "    https://github.com/YosysHQ/oss-cad-suite-build     "; \
		echo "  Then re-run: make -C verification formal             "; \
		echo "------------------------------------------------------"; \
		if [ "$(REQUIRE_FORMAL)" = "1" ]; then exit 127; fi; \
	fi

# ── Setup: create a fresh virtualenv and install verification requirements ──
# NB: independent of any pre-existing broken .venv directories.
setup:
	@command -v python3 >/dev/null 2>&1 || { echo "ERROR: python3 not found"; exit 127; }
	@if command -v deactivate >/dev/null 2>&1; then deactivate 2>/dev/null || true; fi
	@VENV_DIR="$${VENV_DIR:-$$(mktemp -d /tmp/healthcare_venv_XXXX)}"; \
	echo "Creating virtualenv at $$VENV_DIR ..."; \
	python3 -m venv "$$VENV_DIR"; \
	. "$$VENV_DIR/bin/activate" && \
	pip install --upgrade pip setuptools wheel && \
	pip install -r "$(VERIF_ROOT)/requirements.txt" && \
	echo "Virtualenv ready at $$VENV_DIR"; \
	echo "Activate with: source $$VENV_DIR/bin/activate"

# Include cocotb makefiles
COCOTB_MAKEFILES := $(shell cocotb-config --makefiles 2>/dev/null)
ifeq ($(COCOTB_MAKEFILES),)
$(error "cocotb-config not found. Please install Python requirements: pip install -r requirements.txt")
endif
include $(COCOTB_MAKEFILES)/Makefile.sim
