TOPLEVEL := cnn_top
COCOTB_TEST_MODULES := tests.subsystem.test_unbiased_real_parity

VERILOG_SOURCES := $(RTL_ROOT)/common/sdp_ram.v
VERILOG_SOURCES += $(RTL_ROOT)/ai/cnn_engine.v
VERILOG_SOURCES += $(RTL_ROOT)/ai/cnn_top.v
