TOPLEVEL := healthcare_telemetry
COCOTB_TEST_MODULES := tests.unit.test_telemetry_framing
VERILOG_SOURCES := $(RTL_ROOT)/common/healthcare_telemetry.v
ifeq ($(SIM),verilator)
COMPILE_ARGS += -GPERIOD_CYCLES=400
else
COMPILE_ARGS += -Phealthcare_telemetry.PERIOD_CYCLES=400
endif
