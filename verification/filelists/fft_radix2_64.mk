TOPLEVEL := fft_radix2_64
COCOTB_TEST_MODULES := tests.unit.test_fft_radix2_64
VERILOG_SOURCES := $(RTL_ROOT)/common/sdp_ram.v
VERILOG_SOURCES += $(RTL_ROOT)/dsp/fft_radix2_64.v
