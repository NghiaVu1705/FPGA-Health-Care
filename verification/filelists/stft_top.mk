TOPLEVEL := stft_top
COCOTB_TEST_MODULES := tests.subsystem.test_stft_top

VERILOG_SOURCES := $(RTL_ROOT)/common/sdp_ram.v
VERILOG_SOURCES += $(RTL_ROOT)/dsp/fft_radix2_64.v
VERILOG_SOURCES += $(RTL_ROOT)/dsp/stft_top.v
