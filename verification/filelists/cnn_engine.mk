TOPLEVEL := cnn_engine
COCOTB_TEST_MODULES := tests.unit.test_cnn_engine

VERILOG_SOURCES := $(RTL_ROOT)/common/sdp_ram.v
VERILOG_SOURCES += $(RTL_ROOT)/ai/cnn_engine.v
