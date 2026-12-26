TOPLEVEL := biomed_ai_full_pipeline_tb
COCOTB_TEST_MODULES := tests.integration.test_biomed_ai_full_pipeline

COMPILE_ARGS += -DCOCOTB_SIM -DUSE_GOWIN_IP_STUBS

VERILOG_SOURCES := $(VERIF_ROOT)/models/gowin_ip_models.v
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
VERILOG_SOURCES += $(RTL_ROOT)/display/vga_timing.v
VERILOG_SOURCES += $(RTL_ROOT)/display/waveform_display.v
VERILOG_SOURCES += $(RTL_ROOT)/display/text_renderer.v
VERILOG_SOURCES += $(RTL_ROOT)/display/osd_overlay.v
VERILOG_SOURCES += $(RTL_ROOT)/soc/biomed_ai_subsystem.v
VERILOG_SOURCES += $(VERIF_ROOT)/models/biomed_ai_full_pipeline_tb.v
