TOPLEVEL := spi_tft_waveform_bfm
COCOTB_TEST_MODULES := tests.unit.test_spi_tft_ctrl

ifeq ($(SIM),verilator)
COMPILE_ARGS += -GSPI_DIV=2 -GRESET_ASSERT_CYCLES=3 -GRESET_RELEASE_CYCLES=3 -GSLPOUT_WAIT_CYCLES=8
else
COMPILE_ARGS += -Pspi_tft_waveform_bfm.SPI_DIV=2 -Pspi_tft_waveform_bfm.RESET_ASSERT_CYCLES=3 -Pspi_tft_waveform_bfm.RESET_RELEASE_CYCLES=3 -Pspi_tft_waveform_bfm.SLPOUT_WAIT_CYCLES=8
endif

VERILOG_SOURCES := $(VERIF_ROOT)/tests/unit/spi_tft_waveform_bfm.v $(RTL_ROOT)/display/spi_tft_ctrl.v $(RTL_ROOT)/display/spi_tft_waveform.v
