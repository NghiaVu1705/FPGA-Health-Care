include $(VERIF_ROOT)/filelists/healthcare_soc_smoke.mk
COCOTB_TEST_MODULES := tests.integration.test_top_boot_timeout
ifeq ($(SIM),verilator)
COMPILE_ARGS += -GBOOT_TIMEOUT_CYCLES=1024
else
COMPILE_ARGS += -Phealthcare_soc_top.BOOT_TIMEOUT_CYCLES=1024
endif
