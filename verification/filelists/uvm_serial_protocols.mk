TOPLEVEL := serial_protocols_tb
COCOTB_TEST_MODULES := tests.uvm.test_uvm_serial_protocols

VERILOG_SOURCES := $(RTL_ROOT)/peripherals/spi_slave.v
VERILOG_SOURCES += $(RTL_ROOT)/peripherals/uart_rx.v
VERILOG_SOURCES += $(RTL_ROOT)/peripherals/uart_tx.v
VERILOG_SOURCES += $(RTL_ROOT)/peripherals/uart_top.v
VERILOG_SOURCES += $(RTL_ROOT)/peripherals/i2c_slave.v
VERILOG_SOURCES += $(VERIF_ROOT)/models/serial_protocols_tb.v
