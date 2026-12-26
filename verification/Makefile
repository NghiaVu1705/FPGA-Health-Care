# Makefile - Unified cocotb test runner
.DEFAULT_GOAL := run_test

SIM ?= icarus
PYTHON ?= python3
ASSERT ?= 0
SEED ?= $(if $(COCOTB_RANDOM_SEED),$(COCOTB_RANDOM_SEED),1)
WAVES ?= 0
# CODE_COV=1 enables Verilator build-time line coverage (see coverage_code).
# TOGGLE_COV=1 enables Verilator build-time line + toggle coverage (see coverage_toggle).
# NB: do NOT name this COVERAGE — that env var is reserved by cocotb for Python
# user-coverage and collides with this repo's local `coverage/` package.
CODE_COV ?= 0
TOGGLE_COV ?= 0
DUT ?= threshold_proc
TOPLEVEL_LANG ?= verilog
# NOTE: asic_top is excluded — the asic/ wrapper + SRAM macro models are not part
# of this repo (Spec 5 documents them but the files are absent), so it cannot be
# elaborated here. Re-add it once asic/ is present.
DUTS ?= threshold_proc decision_layer stft_top stft_parity cnn_engine cnn_top fft_radix2_64 severity_mapper uart_top spi_slave i2c_slave cdc_bus_handshake vga_timing waveform_display osd_overlay text_renderer weight_boot_loader weight_boot_loader_crc ddr3_weight_prefetcher weight_cache biomed_ai_subsystem biomed_ai_timeout biomed_ai_full_pipeline ae350_cosim healthcare_soc_smoke vendor_boundary

VERIF_ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
RTL_ROOT   ?= $(abspath $(VERIF_ROOT)/../rtl)
RTL_ROOT   := $(abspath $(RTL_ROOT))
# Code-coverage builds go to a separate dir so they never collide with (or skip
# rebuilding over) the normal non-instrumented Verilator/Icarus build.
COV_SUFFIX :=
ifeq ($(TOGGLE_COV),1)
COV_SUFFIX := _line_toggle_cov
else ifeq ($(CODE_COV),1)
COV_SUFFIX := _cov
endif
ifeq ($(origin RUN_ROOT),undefined)
RUN_ROOT := $(abspath $(VERIF_ROOT)/../output/verification_runs/$(shell date -u +%Y%m%dT%H%M%S)-$(shell $(PYTHON) -c 'import uuid; print(uuid.uuid4().hex[:8])'))
endif
RUN_ROOT := $(abspath $(RUN_ROOT))
export RUN_ROOT
RUN_DIR := $(RUN_ROOT)/$(DUT)/$(SIM)/assert-$(ASSERT)/seed-$(SEED)$(COV_SUFFIX)
BUILD_DIR  ?= $(RUN_DIR)/build
LOG_DIR    ?= $(RUN_DIR)/logs
REPORT_DIR ?= $(RUN_DIR)/reports
WAVE_DIR   ?= $(RUN_DIR)/waves
RUN_CWD := $(RUN_DIR)/work
export COCOTB_RANDOM_SEED := $(SEED)

export PYTHONPATH := $(VERIF_ROOT):$(PYTHONPATH)
export RTL_ROOT
export TOPLEVEL_LANG
export FUNCTIONAL_COVERAGE_FILE := $(abspath $(REPORT_DIR))/$(DUT)_$(SIM)_coverage.jsonl

# Create necessary directories
$(shell mkdir -p "$(BUILD_DIR)" "$(LOG_DIR)" "$(REPORT_DIR)" "$(WAVE_DIR)")

# Include filelist for the selected DUT
include $(VERIF_ROOT)/filelists/$(DUT).mk

# SVA assertions (Verilator only — Icarus 13 supports neither concurrent SVA nor
# bind). ASSERT=1 pulls in sva/$(DUT)_sva.sv (concurrent assert property + bind)
# and enables --assert so a violated property aborts the sim (test fails).
SVA_DIR := $(VERIF_ROOT)/sva
SVA_ALIAS_cdc_protocol := cdc_bus_handshake
SVA_ALIAS_decision_contract := decision_layer
SVA_ALIAS_acq_core := biomed_ai_subsystem
SVA_ALIAS_acq_faults := biomed_ai_subsystem
SVA_ALIAS_acq_control := biomed_ai_subsystem
SVA_ALIAS_ddr_prefetch_contract := ddr3_weight_prefetcher
SVA_ALIAS_weight_boot_contract := weight_boot_loader
SVA_ALIAS_serial_i2c := i2c_slave
SVA_ALIAS_serial_uart := uart_top
SVA_ALIAS_uvm_apb_ral := biomed_ai_subsystem
SVA_ALIAS_uvm_biomed_soc := biomed_ai_subsystem
SVA_ALIAS_unbiased_real_parity := biomed_ai_subsystem
SVA_ALIAS_weight_boot_loader_crc := weight_boot_loader
SVA_FILE := $(SVA_DIR)/$(or $(SVA_ALIAS_$(DUT)),$(DUT))_sva.sv
ifeq ($(ASSERT),1)
ifeq ($(SIM),verilator)
VERILOG_SOURCES += $(wildcard $(SVA_FILE))
COMPILE_ARGS += --assert
endif
endif

# Simulator settings
ifeq ($(SIM),verilator)
    # Homebrew's FST runtime links liblz4; clang does not search this prefix.
    ifneq ($(wildcard /opt/homebrew/include/lz4.h),)
        export CPATH := /opt/homebrew/include$(if $(CPATH),:$(CPATH),)
        export LIBRARY_PATH := /opt/homebrew/lib$(if $(LIBRARY_PATH),:$(LIBRARY_PATH),)
    endif
    EXTRA_ARGS += --trace-fst --trace-structs -Wno-fatal
    SIM_BUILD := $(BUILD_DIR)
    # Build-time code-coverage instrumentation. Must be in COMPILE_ARGS
    # (verilate step), NOT EXTRA_ARGS (which also reaches the runtime executable).
    # cocotb's verilator.cpp writes coverage.dat on finish.
    ifeq ($(TOGGLE_COV),1)
        COMPILE_ARGS += --coverage-line --coverage-toggle
        SIM_ARGS += +verilator+coverage+file+$(abspath $(REPORT_DIR))/coverage.dat
    else ifeq ($(CODE_COV),1)
        COMPILE_ARGS += --coverage-line
        SIM_ARGS += +verilator+coverage+file+$(abspath $(REPORT_DIR))/coverage.dat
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

COCOTB_RESULTS_FILE := $(abspath $(REPORT_DIR))/$(DUT)_$(SIM)_results.xml
SIM_CMD_PREFIX := $(PYTHON) $(VERIF_ROOT)/scripts/sim_cwd.py $(RUN_CWD)

# Synthesizable owned-RTL DUTs that elaborate cleanly under Verilator for code
# line coverage.
COV_DUTS ?= threshold_proc decision_layer fft_radix2_64 severity_mapper stft_top cnn_engine cnn_top weight_boot_loader weight_boot_loader_crc ddr3_weight_prefetcher weight_cache biomed_ai_subsystem biomed_ai_timeout biomed_ai_full_pipeline ae350_cosim uvm_apb_ral uvm_biomed_soc uvm_serial_protocols osd_overlay text_renderer waveform_display vga_timing spi_slave uart_top i2c_slave serial_i2c serial_uart serial_uart_corners cdc_bus_handshake acq_queue acq_queue_corners acq_core acq_faults ddr_burst_writer ddr_prefetch_contract ddr_cdc_adapter weight_boot_contract cdc_protocol decision_contract video_pipeline video_timing replay_source top_health healthcare_soc_smoke
COV_CODE_DIR ?= $(RUN_ROOT)/coverage/code_coverage

# DUTs carrying SVA bind checkers (sva/<dut>_sva.sv). Verilator-only.
SVA_DUTS ?= decision_layer weight_boot_loader ddr3_weight_prefetcher biomed_ai_subsystem stft_top cnn_top uart_top i2c_slave threshold_proc cdc_protocol decision_contract

# Random-stability: DUTs with constrained-random stimulus, swept over many seeds.
SEED_DUTS ?= threshold_proc decision_layer stft_top cnn_engine fft_radix2_64
SEEDS     ?= 1 2 3 4 5 6 7 8 9 10
UVM_SEEDS ?= 1 2 3

.PHONY: run_test preflight regression uvm_regression mutation_gate coverage coverage_merge coverage_code coverage_toggle coverage_gate assertions regression_seeds clean lint formal setup

run_test: preflight
	@$(PYTHON) $(VERIF_ROOT)/scripts/run_isolated_test.py --cwd "$(RUN_CWD)" --log "$(LOG_DIR)/$(DUT)_$(SIM).log" --junit "$(COCOTB_RESULTS_FILE)" --functional "$(FUNCTIONAL_COVERAGE_FILE)" $(if $(filter 1,$(CODE_COV) $(TOGGLE_COV)),--coverage "$(REPORT_DIR)/coverage.dat",) $(if $(filter 1,$(ASSERT)),--assertions "$(SVA_FILE)" --build "$(BUILD_DIR)",) --filelist "$(VERIF_ROOT)/filelists/$(DUT).mk" --module "$(COCOTB_TEST_MODULES)" --sources $(VERILOG_SOURCES) -- $(MAKE) --no-print-directory sim DUT=$(DUT) SIM=$(SIM) SIM_BUILD="$(abspath $(BUILD_DIR))" COCOTB_RESULTS_FILE="$(COCOTB_RESULTS_FILE)"

regression: preflight
	@test -n "$(strip $(DUTS))" || { echo "ERROR: empty regression roster"; exit 1; }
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
	@$(PYTHON) -m coverage.functional_coverage merge --plan $(VERIF_ROOT)/coverage/coverage_plan.json --reports $(RUN_ROOT) --output $(RUN_ROOT)/coverage

# Verilator line code coverage over the synthesizable owned-RTL DUTs.
# Each DUT is rebuilt instrumented (CODE_COV=1 -> separate _cov build dir),
# emits coverage.dat in the run cwd, which is collected per-DUT and merged.
coverage_code:
	@$(PYTHON) $(VERIF_ROOT)/scripts/run_code_coverage.py --run-root "$(RUN_ROOT)" --out "$(COV_CODE_DIR)" --duts $(COV_DUTS)

# Verilator Line + Toggle code coverage with SVA assertions over core RTL.
coverage_toggle:
	@$(PYTHON) $(VERIF_ROOT)/scripts/run_toggle_coverage.py --run-root "$(RUN_ROOT)" --out "$(RUN_ROOT)/coverage/toggle_coverage" --python "$(PYTHON)"

# Genuine pyuvm verification regression (Verilator + SVA + passive-monitor coverage merge).
uvm_regression: preflight
	@command -v verilator >/dev/null 2>&1 || { echo "ERROR: verilator not found"; exit 127; }
	@set -e; \
	printf '\n==== pyuvm APB3 RAL (Verilator + SVA) ====\n'; \
	$(MAKE) --no-print-directory run_test DUT=uvm_apb_ral SIM=verilator ASSERT=1 SEED=1 WAVES=0 RUN_ROOT="$(RUN_ROOT)"; \
	for s in $(UVM_SEEDS); do \
		printf '\n==== pyuvm Biomed SoC (Verilator + SVA, SEED=%s) ====\n' "$$s"; \
		$(MAKE) --no-print-directory run_test DUT=uvm_biomed_soc SIM=verilator ASSERT=1 SEED=$$s WAVES=0 RUN_ROOT="$(RUN_ROOT)"; \
	done; \
	printf '\n==== pyuvm Serial Protocols SPI+UART+I2C (Verilator) ====\n'; \
	$(MAKE) --no-print-directory run_test DUT=uvm_serial_protocols SIM=verilator ASSERT=0 SEED=1 WAVES=0 RUN_ROOT="$(RUN_ROOT)"; \
	printf '\n==== Unbiased Real-Data RTL Parity (Verilator + SVA) ====\n'; \
	$(MAKE) --no-print-directory run_test DUT=unbiased_real_parity SIM=verilator ASSERT=1 SEED=1 WAVES=0 RUN_ROOT="$(RUN_ROOT)"; \
	$(PYTHON) $(VERIF_ROOT)/scripts/merge_uvm_coverage.py --reports "$(RUN_ROOT)" --output "$(RUN_ROOT)/coverage/uvm" --strict

# Executable non-destructive RTL mutation sanity gate (6 surgical bugs, 100% kill gate).
mutation_gate:
	@command -v verilator >/dev/null 2>&1 || { echo "ERROR: verilator not found"; exit 127; }
	@$(PYTHON) $(VERIF_ROOT)/scripts/run_mutation_sanity.py --out "$(RUN_ROOT)/mutation_gate" --python "$(PYTHON)"

# SVA assertion runs (Verilator --assert). A violated concurrent property aborts
# the sim, which surfaces as a failed cocotb test. All DUTs must report PASS.
assertions:
	@test -n "$(strip $(SVA_DUTS))" || { echo "ERROR: empty assertion roster"; exit 1; }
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
	@test -n "$(strip $(SEEDS))" && test -n "$(strip $(SEED_DUTS))" || { echo "ERROR: empty seed roster"; exit 1; }
	@set -e; for s in $(SEEDS); do \
		for dut in $(SEED_DUTS); do \
			printf '\n==== seed=%s DUT=%s ====\n' "$$s" "$$dut"; \
			$(MAKE) --no-print-directory run_test DUT=$$dut SIM=$(SIM) SEED=$$s WAVES=0; \
		done; \
	done
	@echo "\nAll seeds passed for: $(SEED_DUTS)"

preflight:
	@$(PYTHON) -c 'import cocotb; print("Python/cocotb:", __import__("sys").executable, cocotb.__version__)'
	@$(PYTHON) $(VERIF_ROOT)/scripts/check_configuration.py
	@$(PYTHON) $(VERIF_ROOT)/../ml/quantization/pack_weight_image.py --check
	@if [ "$(ASSERT)" = 1 ]; then test "$(SIM)" = verilator && test -s "$(SVA_FILE)" && $(PYTHON) $(VERIF_ROOT)/scripts/check_properties.py "$(SVA_FILE)" || { echo "ERROR: assertions requested without supported simulator/nonempty property set"; exit 1; }; fi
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
LINT_SHARED_AI_SRCS := $(RTL_ROOT)/common/sdp_ram.v \
                       $(RTL_ROOT)/memory/ddr3_weight_prefetcher.v \
                       $(RTL_ROOT)/common/frame_sample_queue.v \
                       $(RTL_ROOT)/common/ddr_native_cdc_adapter.v \
                       $(RTL_ROOT)/common/healthcare_telemetry.v \
                       $(RTL_ROOT)/memory/weight_cache.v \
                       $(RTL_ROOT)/decision/threshold_proc.v \
                       $(RTL_ROOT)/decision/decision_layer.v \
                       $(RTL_ROOT)/dsp/fft_radix2_64.v \
                       $(RTL_ROOT)/dsp/stft_top.v \
                       $(RTL_ROOT)/ai/cnn_engine.v \
                       $(RTL_ROOT)/ai/cnn_top.v \
                       $(RTL_ROOT)/soc/biomed_ai_subsystem.v
LINT_DISPLAY_SRCS := $(RTL_ROOT)/decision/threshold_proc.v \
                     $(RTL_ROOT)/display/vga_timing.v \
                     $(RTL_ROOT)/display/waveform_display.v \
                     $(RTL_ROOT)/display/osd_overlay.v \
                     $(RTL_ROOT)/display/text_renderer.v
LINT_SERIAL_SRCS  := $(RTL_ROOT)/peripherals/uart_rx.v \
                     $(RTL_ROOT)/peripherals/uart_tx.v \
                     $(RTL_ROOT)/peripherals/uart_top.v \
                     $(RTL_ROOT)/peripherals/i2c_slave.v \
                     $(RTL_ROOT)/peripherals/spi_slave.v

lint:
	@echo "=== Lint: biomed_ai_subsystem (top=biomed_ai_subsystem) ==="
	@$(PYTHON) $(VERIF_ROOT)/scripts/run_lint.py --out "$(RUN_ROOT)/lint/biomed_ai_subsystem" -- verilator --lint-only $(LINT_FLAGS) --top-module biomed_ai_subsystem $(LINT_SHARED_AI_SRCS)
	@echo "=== Lint: display modules ==="
	@set -e; for m in vga_timing waveform_display osd_overlay text_renderer; do \
		$(PYTHON) $(VERIF_ROOT)/scripts/run_lint.py --out "$(RUN_ROOT)/lint/$$m" -- verilator --lint-only $(LINT_FLAGS) --top-module $$m $(LINT_DISPLAY_SRCS); \
	done
	@echo "=== Lint: peripherals modules ==="
	@set -e; for m in uart_rx uart_tx uart_top i2c_slave spi_slave; do \
		$(PYTHON) $(VERIF_ROOT)/scripts/run_lint.py --out "$(RUN_ROOT)/lint/$$m" -- verilator --lint-only $(LINT_FLAGS) --top-module $$m $(LINT_SERIAL_SRCS); \
	done
	@echo "=== Lint: ae350_apb_bfm ==="
	@$(PYTHON) $(VERIF_ROOT)/scripts/run_lint.py --out "$(RUN_ROOT)/lint/ae350_apb_bfm" -- verilator --lint-only $(LINT_FLAGS) --top-module ae350_apb_bfm $(VERIF_ROOT)/models/ae350_apb_bfm.v
	@$(MAKE) --no-print-directory lint_deployment DUT=healthcare_soc_smoke SIM=verilator
	@echo "=== Lint: all modules PASS (remaining warnings explicitly reviewed) ==="

lint_deployment:
	@$(PYTHON) $(VERIF_ROOT)/scripts/run_lint.py --out "$(RUN_ROOT)/lint/healthcare_soc_top" -- verilator --lint-only --timing $(LINT_FLAGS) $(filter -D%,$(COMPILE_ARGS)) --top-module healthcare_soc_top $(VERILOG_SOURCES)

clean::
	@echo "ERROR: destructive clean disabled; choose a fresh RUN_ROOT to preserve evidence."; exit 1

# ── Coverage gate: fail build if functional < 100% or total line < 95% ──────
coverage_gate:
	@$(PYTHON) $(VERIF_ROOT)/coverage/coverage_gate.py --reports "$(RUN_ROOT)/coverage"

# ── Formal verification harnesses (requires SymbiYosys / oss-cad-suite) ──────
# Missing tools/configs/properties/status/covers fail closed. All output goes
# below RUN_ROOT/formal; declared bounded scope and raw artifacts are retained.
FORMAL_DIR := $(VERIF_ROOT)/formal
REQUIRE_FORMAL ?= 1
FORMAL_HARNESSES ?= threshold_proc decision_layer cdc_bus_handshake acq_queue ddr_adapter_dynamic32 ddr_prefetch_dynamic scheduler_safety scheduler_liveness

formal:
	@$(PYTHON) $(VERIF_ROOT)/scripts/run_formal.py --completion --out "$(RUN_ROOT)/formal" --harnesses $(FORMAL_HARNESSES)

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

# Include cocotb only in the inner simulation invocation. Its own regression
# target has a default-DUT prerequisite and must not contaminate our roster.
ifneq ($(filter sim $(COCOTB_RESULTS_FILE),$(MAKECMDGOALS)),)
COCOTB_MAKEFILES := $(shell cocotb-config --makefiles 2>/dev/null)
ifeq ($(COCOTB_MAKEFILES),)
$(error "cocotb-config not found. Please install Python requirements: pip install -r requirements.txt")
endif
include $(COCOTB_MAKEFILES)/Makefile.sim
endif
