TOPLEVEL := serial_i2c_tb
COCOTB_TEST_MODULES := tests.integration.test_serial_i2c_corners
VERILOG_SOURCES := $(RTL_ROOT)/peripherals/i2c_slave.v $(VERIF_ROOT)/models/serial_i2c_tb.v
