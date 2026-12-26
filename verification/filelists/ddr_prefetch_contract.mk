TOPLEVEL := ddr3_weight_prefetcher
COCOTB_TEST_MODULES := tests.memory.test_ddr_prefetch_contract
VERILOG_SOURCES := $(RTL_ROOT)/memory/ddr3_weight_prefetcher.v
ifeq ($(SIM),icarus)
COMPILE_ARGS += -Pddr3_weight_prefetcher.TIMEOUT_CYCLES=16
else
COMPILE_ARGS += -GTIMEOUT_CYCLES=16
endif
