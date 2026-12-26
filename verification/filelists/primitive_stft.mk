TOPLEVEL := primitive_stft_tb
COCOTB_TEST_MODULES := tests.release.primitive_stft
ifeq ($(strip $(DEMO_VENDOR_SP)),)
$(error DEMO_VENDOR_SP must name the run-local unmodified installed SP/GSR model)
endif
VERILOG_SOURCES := $(DEMO_VENDOR_SP)
VERILOG_SOURCES += $(RTL_ROOT)/common/sdp_ram.v
VERILOG_SOURCES += $(RTL_ROOT)/ip/bsram/gowin_bsram_twiddle.v
VERILOG_SOURCES += $(RTL_ROOT)/ip/bsram/gowin_bsram_hamming.v
VERILOG_SOURCES += $(RTL_ROOT)/dsp/stft_top.v
VERILOG_SOURCES += $(RTL_ROOT)/dsp/fft_radix2_64.v
VERILOG_SOURCES += $(VERIF_ROOT)/tests/release/primitive_stft_tb.sv
