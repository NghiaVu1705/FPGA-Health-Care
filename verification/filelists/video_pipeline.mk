TOPLEVEL := video_tb
COCOTB_TEST_MODULES := tests.unit.test_video_pipeline
COMPILE_ARGS += -DCOCOTB_SIM
VERILOG_SOURCES := $(VERIF_ROOT)/tests/unit/video_tb.v \
 $(RTL_ROOT)/display/waveform_display.v $(RTL_ROOT)/display/osd_overlay.v \
 $(RTL_ROOT)/display/text_renderer.v $(RTL_ROOT)/decision/threshold_proc.v
