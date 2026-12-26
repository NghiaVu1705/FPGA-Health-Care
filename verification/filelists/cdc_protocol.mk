TOPLEVEL := cdc_bus_handshake
COCOTB_TEST_MODULES := tests.unit.test_cdc_protocol
VERILOG_SOURCES := $(RTL_ROOT)/common/cdc_bus_handshake.v
ifeq ($(SIM),verilator)
COMPILE_ARGS += -GWIDTH=64
else
COMPILE_ARGS += -Pcdc_bus_handshake.WIDTH=64
endif
