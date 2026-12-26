TOPLEVEL := weight_cache
COCOTB_TEST_MODULES := tests.memory.test_weight_cache_contract
VERILOG_SOURCES := $(RTL_ROOT)/common/sdp_ram.v
VERILOG_SOURCES += $(RTL_ROOT)/memory/weight_cache.v
