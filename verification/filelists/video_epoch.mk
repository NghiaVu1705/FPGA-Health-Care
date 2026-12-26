TOPLEVEL := waveform_display
COCOTB_TEST_MODULES := tests.unit.test_video_epoch
VERILOG_SOURCES := $(RTL_ROOT)/common/cdc_bus_handshake.v $(RTL_ROOT)/display/waveform_display.v
ifeq ($(SIM),verilator)
COMPILE_ARGS += -GREQUIRE_METADATA=1
else
COMPILE_ARGS += -Pwaveform_display.REQUIRE_METADATA=1
endif
