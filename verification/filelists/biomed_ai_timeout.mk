TOPLEVEL := biomed_ai_subsystem
COCOTB_TEST_MODULES := tests.integration.test_biomed_ai_timeout

# Parameter override to make the ST_WAIT watchdog tractable in simulation.
ifeq ($(SIM),verilator)
COMPILE_ARGS += -GCNN_INFER_TIMEOUT=20
else
COMPILE_ARGS += -Pbiomed_ai_subsystem.CNN_INFER_TIMEOUT=20
endif

VERILOG_SOURCES := $(RTL_ROOT)/common/sdp_ram.v
VERILOG_SOURCES += $(RTL_ROOT)/memory/ddr3_weight_prefetcher.v
VERILOG_SOURCES += $(RTL_ROOT)/memory/weight_cache.v
VERILOG_SOURCES += $(RTL_ROOT)/decision/threshold_proc.v
VERILOG_SOURCES += $(RTL_ROOT)/decision/decision_layer.v
VERILOG_SOURCES += $(RTL_ROOT)/dsp/fft_radix2_64.v
VERILOG_SOURCES += $(RTL_ROOT)/dsp/stft_top.v
VERILOG_SOURCES += $(RTL_ROOT)/ai/cnn_engine.v
VERILOG_SOURCES += $(RTL_ROOT)/ai/cnn_top.v
VERILOG_SOURCES += $(RTL_ROOT)/soc/biomed_ai_subsystem.v
