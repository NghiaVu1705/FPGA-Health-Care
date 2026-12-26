TOPLEVEL := ddr_native_cdc_adapter
COCOTB_TEST_MODULES := tests.memory.test_ddr_cdc_adapter
VERILOG_SOURCES := $(RTL_ROOT)/common/ddr_native_cdc_adapter.v
COMPLETION_NATIVE_UNIT ?= 1
export COMPLETION_NATIVE_UNIT
ifeq ($(SIM),icarus)
COMPILE_ARGS += -Pddr_native_cdc_adapter.TIMEOUT_CYCLES=256 -Pddr_native_cdc_adapter.NATIVE_ADDR_UNIT_BYTES=$(COMPLETION_NATIVE_UNIT)
else
COMPILE_ARGS += -GTIMEOUT_CYCLES=256 -GNATIVE_ADDR_UNIT_BYTES=$(COMPLETION_NATIVE_UNIT)
endif
