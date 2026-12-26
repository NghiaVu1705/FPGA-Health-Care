TOPLEVEL := uart_top
COCOTB_TEST_MODULES := tests.integration.test_serial_uart
VERILOG_SOURCES := $(RTL_ROOT)/peripherals/uart_rx.v $(RTL_ROOT)/peripherals/uart_tx.v $(RTL_ROOT)/peripherals/uart_top.v
