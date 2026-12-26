TOPLEVEL := acq_queue_tb
COCOTB_TEST_MODULES := tests.integration.test_acq_queue
VERILOG_SOURCES := $(RTL_ROOT)/common/sync_fifo.v $(RTL_ROOT)/common/frame_sample_queue.v
VERILOG_SOURCES += $(VERIF_ROOT)/models/acq_queue_tb.v
