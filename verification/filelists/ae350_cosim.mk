TOPLEVEL := ae350_cosim_tb
COCOTB_TEST_MODULES := tests.integration.test_ae350_cosim

COMPILE_ARGS += -DCOCOTB_SIM -DUSE_GOWIN_IP_STUBS

VERILOG_SOURCES := $(VERIF_ROOT)/models/gowin_ip_models.v
VERILOG_SOURCES += $(VERIF_ROOT)/models/ae350_apb_bfm.v
VERILOG_SOURCES += $(RTL_ROOT)/common/sdp_ram.v
VERILOG_SOURCES += $(RTL_ROOT)/memory/ddr3_burst_writer.v
VERILOG_SOURCES += $(RTL_ROOT)/memory/weight_boot_loader.v
VERILOG_SOURCES += $(RTL_ROOT)/memory/ddr3_weight_prefetcher.v
VERILOG_SOURCES += $(RTL_ROOT)/memory/weight_cache.v
VERILOG_SOURCES += $(RTL_ROOT)/decision/threshold_proc.v
VERILOG_SOURCES += $(RTL_ROOT)/decision/decision_layer.v
VERILOG_SOURCES += $(RTL_ROOT)/dsp/fft_radix2_64.v
VERILOG_SOURCES += $(RTL_ROOT)/dsp/stft_top.v
VERILOG_SOURCES += $(RTL_ROOT)/ai/cnn_engine.v
VERILOG_SOURCES += $(RTL_ROOT)/ai/cnn_top.v
VERILOG_SOURCES += $(RTL_ROOT)/soc/biomed_ai_subsystem.v
VERILOG_SOURCES += $(VERIF_ROOT)/models/ae350_cosim_tb.v
