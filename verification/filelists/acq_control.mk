TOPLEVEL := acq_core_tb
COCOTB_TEST_MODULES := tests.integration.test_acq_control
COMPILE_ARGS += -DUSE_GOWIN_IP_STUBS
VERILOG_SOURCES := $(RTL_ROOT)/common/sdp_ram.v $(RTL_ROOT)/common/sync_fifo.v $(RTL_ROOT)/common/frame_sample_queue.v
VERILOG_SOURCES += $(RTL_ROOT)/memory/ddr3_weight_prefetcher.v $(RTL_ROOT)/memory/weight_cache.v
VERILOG_SOURCES += $(RTL_ROOT)/decision/threshold_proc.v $(RTL_ROOT)/decision/decision_layer.v
VERILOG_SOURCES += $(RTL_ROOT)/soc/biomed_ai_subsystem.v
VERILOG_SOURCES += $(VERIF_ROOT)/models/gowin_ip_models.v $(VERIF_ROOT)/models/acq_control_stubs.v $(VERIF_ROOT)/models/acq_core_tb.v
