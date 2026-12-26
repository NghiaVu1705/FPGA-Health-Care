TOPLEVEL := weight_cache
COCOTB_TEST_MODULES := tests.unit.test_weight_cache
VERILOG_SOURCES := $(RTL_ROOT)/common/sdp_ram.v
VERILOG_SOURCES += $(RTL_ROOT)/memory/weight_cache.v
