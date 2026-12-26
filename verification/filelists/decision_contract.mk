TOPLEVEL := decision_layer
COCOTB_TEST_MODULES := tests.unit.test_decision_contract
VERILOG_SOURCES := $(RTL_ROOT)/decision/decision_layer.v
ifeq ($(SIM),verilator)
COMPILE_ARGS += -GREQUIRE_METADATA=1
else
COMPILE_ARGS += -Pdecision_layer.REQUIRE_METADATA=1
endif
