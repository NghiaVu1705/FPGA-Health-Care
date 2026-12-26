TOPLEVEL := acq_queue_corners_tb
COCOTB_TEST_MODULES := tests.integration.test_acq_queue_corners
VERILOG_SOURCES := $(RTL_ROOT)/common/sync_fifo.v $(RTL_ROOT)/common/frame_sample_queue.v $(VERIF_ROOT)/models/acq_queue_corners_tb.v
