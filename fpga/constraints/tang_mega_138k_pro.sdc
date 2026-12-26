# tang_mega_138k_pro.sdc - healthcare_soc_top (AE350 Hard-Core + STFT + BioTF-MinGRU + DDR3 + DVI),
# Tang Mega 138K Pro Dock GW5AST-138B FPG676A profile.
# Commands remain on single physical lines for the Gowin SDC parser.
#
# Clock tree strategy (empirically verified on Gowin V1.9.12.03):
#   - Base 50 MHz input clock on P16 (`clk`).
#   - AE350 PLL_R[0]: 50 MHz shared AHB/DDR/APB bus clock (`ae_bus_clk` -> AE350
#     APB_PCLK = fabric `sys_clk`, zero-CDC synchronous APB3) + 800 MHz dedicated
#     hard CORE_CLK.
#   - TMDS PLL: 371.25 MHz serial + auto-derived 74.25 MHz CLKDIV pixel_clk.
#   - DDR3 PLL_L[0]: 400 MHz memory_clk + auto-derived 100 MHz fclkdiv UI clock.
#   - No blanket set_clock_groups; only audited, object-scoped CDC & async-reset
#     synchronizer entry exceptions are declared below.

create_clock -name clk -period 20 -waveform {0 10} [get_ports {clk}]
create_generated_clock -name ae_core -source [get_ports {clk}] -master_clock clk -divide_by 1 -multiply_by 16 [get_pins {g_ae350.u_ae350/u_ae350_pll/PLL_inst/CLKOUT1}]
create_clock -name apb_pclk -period 20 -waveform {0 10} [get_nets {g_ae350.ae350_apb_pclk}]
create_clock -name rtc_clk -period 30517.578 -waveform {0 15258.789} [get_nets {g_ae350.u_ae350/rtc_clk_r}]
create_generated_clock -name clk_tmds_5x -source [get_ports {clk}] -master_clock clk -divide_by 40 -multiply_by 297 [get_pins {u_tmds_pll/u_pll/PLL_inst/CLKOUT0}]
create_generated_clock -name clk_ddr -source [get_ports {clk}] -master_clock clk -divide_by 1 -multiply_by 8 [get_pins {u_ddr_pll/u_pll/PLL_inst/CLKOUT2}]

# --- 1. Async reset synchronizer assertion inputs ---
set_false_path -to [get_pins {u_rst_sys/sync_ff_*/CLEAR}]
set_false_path -to [get_pins {u_rst_pix/sync_ff_*/CLEAR}]
set_false_path -to [get_pins {u_rst_ddr_ui/sync_ff_*/CLEAR}]
set_false_path -to [get_pins {u_tmds_pll/u_div5/RESETN}]
# DVI OSER10/RESET is driven by pixel_rst_n (74.25 MHz, released once after PLL lock);
# bound its recovery within 8.0 ns (< 1 pixel period) while keeping removal and all OSER10
# 5x serial data pins 100% synchronously timed.
set_max_delay -from [get_regs {u_rst_pix/sync_ff_1_*}] -to [get_pins {dvi_tx_i/rgb2dvi_inst/u_OSER10_*/RESET}] 8.0

# --- 2. Display CDC mailboxes (cdc_bus_handshake.v, BMC-32 verified) ---
set_false_path -to [get_pins {u_cdc_decision/src_release_*/CLEAR}]
set_false_path -to [get_pins {u_cdc_decision/dst_release_*/CLEAR}]
set_false_path -to [get_pins {u_wave/g_metadata.u_descriptor/src_release_*/CLEAR}]
set_false_path -to [get_pins {u_wave/g_metadata.u_descriptor/dst_release_*/CLEAR}]
set_false_path -to [get_pins {u_wave/g_metadata.u_generation_ack/src_release_*/CLEAR}]
set_false_path -to [get_pins {u_wave/g_metadata.u_generation_ack/dst_release_*/CLEAR}]

# 1-bit toggle/ack synchronizer first stages only (stage0->stage1 stays timed)
set_false_path -from [get_regs {u_cdc_decision/src_toggle_*}] -to [get_regs {u_cdc_decision/req_sync_0_*}]
set_false_path -from [get_regs {u_cdc_decision/dst_ack_*}] -to [get_regs {u_cdc_decision/ack_sync_0_*}]
set_false_path -from [get_regs {u_wave/g_metadata.u_descriptor/src_toggle_*}] -to [get_regs {u_wave/g_metadata.u_descriptor/req_sync_0_*}]
set_false_path -from [get_regs {u_wave/g_metadata.u_descriptor/dst_ack_*}] -to [get_regs {u_wave/g_metadata.u_descriptor/ack_sync_0_*}]
set_false_path -from [get_regs {u_wave/g_metadata.u_generation_ack/src_toggle_*}] -to [get_regs {u_wave/g_metadata.u_generation_ack/req_sync_0_*}]
set_false_path -from [get_regs {u_wave/g_metadata.u_generation_ack/dst_ack_*}] -to [get_regs {u_wave/g_metadata.u_generation_ack/ack_sync_0_*}]

# Held payload bundles bounded below 1 destination clock period (hold covered by 4-phase ACK)
set_max_delay -from [get_regs {u_cdc_decision/src_data_r_*}] -to [get_regs {u_cdc_decision/dst_data_storage_*}] 10.0
set_false_path -hold -from [get_regs {u_cdc_decision/src_data_r_*}] -to [get_regs {u_cdc_decision/dst_data_storage_*}]
set_max_delay -from [get_regs {u_wave/g_metadata.u_descriptor/src_data_r_*}] -to [get_regs {u_wave/g_metadata.u_descriptor/dst_data_storage_*}] 10.0
set_false_path -hold -from [get_regs {u_wave/g_metadata.u_descriptor/src_data_r_*}] -to [get_regs {u_wave/g_metadata.u_descriptor/dst_data_storage_*}]
set_max_delay -from [get_regs {u_wave/g_metadata.u_generation_ack/src_data_r_*}] -to [get_regs {u_wave/g_metadata.u_generation_ack/dst_data_storage_*}] 12.0
set_false_path -hold -from [get_regs {u_wave/g_metadata.u_generation_ack/src_data_r_*}] -to [get_regs {u_wave/g_metadata.u_generation_ack/dst_data_storage_*}]

# --- 3. DDR3 CDC bridge (ddr_native_cdc_adapter.v, BMC-32 verified) ---
set_false_path -to [get_pins {u_ddr_bridge/sys_release_*/CLEAR}]
set_false_path -to [get_pins {u_ddr_bridge/ui_release_*/CLEAR}]

set_false_path -from [get_regs {u_ddr_bridge/req_toggle_*}] -to [get_regs {u_ddr_bridge/req_sync_0_*}]
set_false_path -from [get_regs {u_ddr_bridge/ack_toggle_*}] -to [get_regs {u_ddr_bridge/ack_sync_0_*}]
set_false_path -from [get_regs {u_ddr_bridge/ui_calib_r_*}] -to [get_regs {u_ddr_bridge/calib_sync_0_*}]
set_false_path -from [get_regs {u_ddr_bridge/ui_fault_*}] -to [get_regs {u_ddr_bridge/error_sync_0_*}]
set_false_path -from [get_regs {u_ddr_bridge/sys_fault_s*}] -to [get_regs {u_ddr_bridge/sys_fault_sync_0_*}]

set_max_delay -from [get_regs {u_ddr_bridge/cmd_hold_*}] -to [get_regs {u_ddr_bridge/cmd_ui_*}] 9.0
set_false_path -hold -from [get_regs {u_ddr_bridge/cmd_hold_*}] -to [get_regs {u_ddr_bridge/cmd_ui_*}]
set_max_delay -from [get_regs {u_ddr_bridge/addr_hold_*}] -to [get_regs {u_ddr_bridge/addr_ui_*}] 9.0
set_false_path -hold -from [get_regs {u_ddr_bridge/addr_hold_*}] -to [get_regs {u_ddr_bridge/addr_ui_*}]
set_max_delay -from [get_regs {u_ddr_bridge/data_hold_*}] -to [get_regs {u_ddr_bridge/data_ui_*}] 9.0
set_false_path -hold -from [get_regs {u_ddr_bridge/data_hold_*}] -to [get_regs {u_ddr_bridge/data_ui_*}]
set_max_delay -from [get_regs {u_ddr_bridge/mask_hold_*}] -to [get_regs {u_ddr_bridge/mask_ui_*}] 9.0
set_false_path -hold -from [get_regs {u_ddr_bridge/mask_hold_*}] -to [get_regs {u_ddr_bridge/mask_ui_*}]
set_max_delay -from [get_regs {u_ddr_bridge/response_hold_*}] -to [get_regs {u_ddr_bridge/s_rd_data_*}] 12.0
set_false_path -hold -from [get_regs {u_ddr_bridge/response_hold_*}] -to [get_regs {u_ddr_bridge/s_rd_data_*}]
set_max_delay -from [get_regs {u_ddr_bridge/response_end_*}] -to [get_regs {u_ddr_bridge/s_rd_data_end_*}] 12.0
set_false_path -hold -from [get_regs {u_ddr_bridge/response_end_*}] -to [get_regs {u_ddr_bridge/s_rd_data_end_*}]

# --- 4. Encrypted Gowin DDR3 IP internal sys_clk<->PHY sync/reset & static calib entries ---
set_false_path -from [get_regs {u_ddr_pll/u_pll_init/*}] -to [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/ddr_sync/lock_syn_0_*}]
set_false_path -from [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/ddr_rsti_reg_2_*}] -to [get_pins {u_ddr3/gw3_top/u_ddr_phy_top/fclkdiv/RESETN}]
set_false_path -from [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/ddr_rsti_reg_2_*}] -to [get_pins {u_ddr3/gw3_top/u_ddr_phy_top/*/CLEAR}]
set_false_path -from [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/ddr_rsti_reg_2_*}] -to [get_pins {u_ddr3/gw3_top/u_ddr_phy_top/u_ddr_init/*/CLEAR}]
set_false_path -from [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/ddr_rsti_reg_2_*}] -to [get_pins {u_ddr3/gw3_top/u_ddr_phy_top/u_ddr_phy_wds/*/*/CLEAR}]
set_false_path -from [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/ddr_rsti_reg_2_*}] -to [get_pins {u_ddr3/gw3_top/u_ddr_phy_top/u_ddr_phy_wds/*/*/PRESET}]
set_false_path -from [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/ddr_rsti_reg_2_*}] -to [get_pins {u_ddr3/gw3_top/u_ddr_phy_top/*/RESET}]
set_false_path -from [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/ddr_rsti_reg_2_*}] -to [get_pins {u_ddr3/gw3_top/u_ddr_phy_top/u_ddr_phy_wds/*/u_dqs/RESET}]
set_false_path -from [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/ddr_rsti_reg_2_*}] -to [get_pins {u_ddr3/gw3_top/u_ddr_phy_top/u_ddr_phy_wds/*/*/RESET}]
set_false_path -from [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/u_init_rmove_mod/sys_reset_ch_*}] -to [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/ddr_sync/recalib_s_0_*}]
set_false_path -from [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/ddr_sync/ddr_init_st_*}] -to [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/ddr_init_st_r_*}]
set_false_path -from [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/ddr_sync/ddr_init_st_*}] -to [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/u_ddr_init/timer_cnt0_*}]
set_false_path -from [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/ddr_sync/ddr_init_st_*}] -to [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/u_ddr_init/init_state.*}]
set_false_path -from [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/wloadn_*}] -to [get_pins {u_ddr3/gw3_top/u_ddr_phy_top/u_ddr_phy_wds/*/u_dqs/WLOADN}]
set_max_delay -from [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/ddr_sync/cs_memsync_*}] -to [get_pins {u_ddr3/gw3_top/u_ddr_phy_top/u_ddr_phy_wds/*/u_dqs/RLOADN}] 10.0
set_false_path -hold -from [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/ddr_sync/cs_memsync_*}] -to [get_pins {u_ddr3/gw3_top/u_ddr_phy_top/u_ddr_phy_wds/*/u_dqs/RLOADN}]
set_max_delay -through [get_pins {u_ddr3/gw3_top/u_ddr_phy_top/u_dll/STEP*}] -to [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/dll_step_base_*}] 10.0
set_false_path -hold -through [get_pins {u_ddr3/gw3_top/u_ddr_phy_top/u_dll/STEP*}] -to [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/dll_step_base_*}]
set_max_delay -from [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/u_ddr_init/*}] -to [get_pins {u_ddr3/gw3_top/u_ddr_phy_top/u_ddr_phy_wds/*/u_dqs/HOLD}] 8.0
set_false_path -hold -from [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/u_ddr_init/*}] -to [get_pins {u_ddr3/gw3_top/u_ddr_phy_top/u_ddr_phy_wds/*/u_dqs/HOLD}]
# IDES8_MEM/CALIB feeds an internal 3-FF FCLK synchronizer (calib_0->calib_1->calib_2 in gw5a/prim_sim.v:9650).
set_false_path -from [get_regs {u_ddr3/gw3_top/u_ddr_phy_top/u_ddr_phy_wds/*/u_ddr_phy_data_io/ides_calib_d_*}] -to [get_pins {u_ddr3/gw3_top/u_ddr_phy_top/u_ddr_phy_wds/*/u_ddr_phy_data_io/*/CALIB}]
