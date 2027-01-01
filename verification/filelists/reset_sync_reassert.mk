TOPLEVEL := reset_sync_tb
COCOTB_TEST_MODULES := tests.unit.test_reset_sync_reassert
VERILOG_SOURCES := $(RTL_ROOT)/common/reset_sync.v $(VERIF_ROOT)/tests/unit/reset_sync_tb.v
