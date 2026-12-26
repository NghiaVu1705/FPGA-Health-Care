TOPLEVEL := ddr3_burst_writer
COCOTB_TEST_MODULES := tests.memory.test_ddr_burst_writer
VERILOG_SOURCES := $(RTL_ROOT)/memory/ddr3_burst_writer.v
ifeq ($(SIM),icarus)
COMPILE_ARGS += -Pddr3_burst_writer.TIMEOUT_CYCLES=16
else
COMPILE_ARGS += -GTIMEOUT_CYCLES=16
endif
