TOPLEVEL := weight_boot_loader
COCOTB_TEST_MODULES := tests.memory.test_weight_boot_contract
VERILOG_SOURCES := $(RTL_ROOT)/memory/ddr3_burst_writer.v $(RTL_ROOT)/memory/weight_boot_loader.v
ifeq ($(SIM),icarus)
COMPILE_ARGS += -Pweight_boot_loader.TIMEOUT_CYCLES=64
else
COMPILE_ARGS += -GTIMEOUT_CYCLES=64
endif
