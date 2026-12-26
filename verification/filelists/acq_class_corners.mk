include $(VERIF_ROOT)/filelists/biomed_ai_subsystem.mk
TOPLEVEL := acq_core_tb
COCOTB_TEST_MODULES := tests.integration.test_acq_class_corners
COMPILE_ARGS += -DUSE_GOWIN_IP_STUBS
VERILOG_SOURCES += $(RTL_ROOT)/common/sync_fifo.v $(RTL_ROOT)/common/frame_sample_queue.v
VERILOG_SOURCES += $(VERIF_ROOT)/models/gowin_ip_models.v $(VERIF_ROOT)/models/acq_core_tb.v
