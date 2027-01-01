# =============================================================================
# user_analog_project_wrapper.sdc — Top-Level Post-Layout Propagated-Clock SDC
# Target: SKY130A Caravan Non-AI Mixed-Signal SoC @ 25 MHz (40.0 ns)
# =============================================================================
#
# Policy & Scope:
#   - Uses PROPAGATED clocks (`set_propagated_clock [all_clocks]`) across the
#     real top-level distributed RC network AND all 10 L2 macros' internal
#     clock trees (NO ideal zero-skew shortcut!).
#   - Covers primary Wishbone/APB clock (`wb_clk`), SRAM port clock(s)
#     (direct `wb_clk` or generated `sram_clk0/1`), and registered divider
#     SAR ADC clock (`adc_clk` from `u_analog_ctrl_if/adc_clk_o`).
#   - Every false path / async clock-group is backed by an explicit 2-FF
#     synchronizer in RTL (`spi_tft_ctrl` reset sync, `analog_ctrl_if` status
#     and SAR EOC synchronizers).
# =============================================================================

set clk_period_ns 40.0
if {[info exists ::env(ASIC_CLK_PERIOD_NS)] && $::env(ASIC_CLK_PERIOD_NS) ne ""} {
    set clk_period_ns [expr {double($::env(ASIC_CLK_PERIOD_NS))}]
}

# 1. Primary System / Wishbone Clock (Caravan wb_clk_i -> 25 MHz = 40.0 ns)
create_clock -name wb_clk -period $clk_period_ns [get_ports wb_clk_i]

set sys_clk_group [list wb_clk]

# 2. SRAM Clock(s):
#    - If SRAM clk0/clk1 is routed through a glue buffer (legacy baseline), define
#      divide-by-1 generated clock(s) so OpenSTA times SRAM paths cleanly.
#    - If SRAM clk0/CLKin connects directly to wb_clk_i/pclk H-tree (candidate),
#      wb_clk propagates directly to the SRAM clock pin without an extra gen-clock!
set glue_sram_clk0 [get_pins -quiet u_asic_top_glue/sram_clk0_o]
if {[llength $glue_sram_clk0] > 0} {
    set sram_c0_pin [get_pins -quiet u_openram_2kb/clk0]
    if {[llength $sram_c0_pin] > 0} {
        create_generated_clock -name sram_clk0 -source [get_ports wb_clk_i] -divide_by 1 $sram_c0_pin
        lappend sys_clk_group sram_clk0
    }
    set sram_c1_pin [get_pins -quiet u_openram_2kb/clk1]
    if {[llength $sram_c1_pin] > 0} {
        create_generated_clock -name sram_clk1 -source [get_ports wb_clk_i] -divide_by 1 $sram_c1_pin
        lappend sys_clk_group sram_clk1
    }
}

# 3. Registered SAR ADC Clock Divider (u_analog_ctrl_if/adc_clk_o):
#    Minimum programmable divider = 2 (adc_clk_div_r clamped >= 1 -> toggle every 1 cycle = /2),
#    reset default = /8 (3.125 MHz @ 25 MHz pclk). Constrain at fastest legal rate (/2 = 80 ns).
set adc_clk_pin [get_pins -quiet u_analog_ctrl_if/adc_clk_o]
set adc_src_pin [get_pins -quiet u_analog_ctrl_if/pclk]
if {[llength $adc_clk_pin] > 0 && [llength $adc_src_pin] > 0} {
    create_generated_clock -name adc_clk -source $adc_src_pin -divide_by 2 $adc_clk_pin
}

# 4. MANDATORY PROPAGATED CLOCKS (real top RC + real macro clock buffer trees)
set_propagated_clock [all_clocks]

# Realistic SKY130A clock jitter/margin & Caravan clock pad slew
set_clock_uncertainty -setup 0.30 [all_clocks]
set_clock_uncertainty -hold  0.15 [all_clocks]
set_input_transition 0.25 [get_ports wb_clk_i]

# 5. Digital Caravan Boundary I/O Constraints (active Wishbone, GPIO, IRQ, LA[31:0])
#    Note: Unused spare Caravan ports (gpio_analog[17:0], gpio_noesd[17:0], io_analog[10:0],
#    io_clamp_high/low[2:0], io_in_3v3[26:0], la_oenb[127:0], la_data_in[127:32], user_clock2)
#    are intentionally excluded and documented in the unconstrained-endpoint audit report.
set dig_in_names {
    wb_rst_i wbs_stb_i wbs_cyc_i wbs_we_i
    wbs_sel_i[*] wbs_dat_i[*] wbs_adr_i[*]
    io_in[*]
}
for {set i 0} {$i < 32} {incr i} {
    lappend dig_in_names "la_data_in\[$i\]"
}
set dig_inputs [get_ports -quiet $dig_in_names]

set dig_out_names {
    wbs_ack_o wbs_dat_o[*]
    io_out[*] io_oeb[*]
    user_irq[*]
}
for {set i 0} {$i < 32} {incr i} {
    lappend dig_out_names "la_data_out\[$i\]"
}
set dig_outputs [get_ports -quiet $dig_out_names]

set io_max_delay [expr {0.15 * $clk_period_ns}]
if {[llength $dig_inputs] > 0} {
    set_input_delay  -clock wb_clk -max $io_max_delay $dig_inputs
    set_input_delay  -clock wb_clk -min 1.0           $dig_inputs
    set_driving_cell -lib_cell sky130_fd_sc_hd__buf_8 $dig_inputs
}
if {[llength $dig_outputs] > 0} {
    set_output_delay -clock wb_clk -max $io_max_delay $dig_outputs
    set_output_delay -clock wb_clk -min 0.5           $dig_outputs
    set_load 0.05 $dig_outputs
}

# 6. Verified CDC / Reset Synchronizer Exceptions (every exception backed by 2-FF sync in RTL)
#    6a. Registered glitch-free TFT soft reset entering 2-FF async-assert / sync-deassert sync
set tft_rst_pin [get_pins -quiet u_asic_top_glue/tft_rst_o]
if {[llength $tft_rst_pin] > 0} {
    set_false_path -through $tft_rst_pin
}

#    6b. Asynchronous analog comparator/supervisor flags entering 2-FF synchronizers in u_analog_ctrl_if
foreach ana_flag {clip_flag lead_off_flag por_ok bgr_ok} {
    set fp [get_pins -quiet "u_sky130_analog_subsystem_top/$ana_flag"]
    if {[llength $fp] > 0} {
        set_false_path -through $fp
    }
}

#    6c. Asynchronous SAR ADC return signals ONLY (`adc_eoc` enters 2-FF sync in `u_analog_ctrl_if`;
#        `adc_data[11:0]` is held stable by SAR until `adc_eoc_rise` latches it).
#        Do NOT use blanket `set_clock_groups -asynchronous` between `wb_clk` and `adc_clk`, so
#        synchronous `wb_clk -> adc_clk` control paths (`adc_en`, `adc_start`) remain timed in STA!
foreach adc_ret {adc_eoc adc_data[*]} {
    set fp [get_pins -quiet "u_sky130_analog_subsystem_top/$adc_ret"]
    if {[llength $fp] > 0} {
        set_false_path -through $fp
    }
}

#    6d. Asynchronous external sensor-cable-detect GPIO (`io_in[23]` -> `u_sensor_acq_ctrl/sensor_connected_i`)
#        entering explicit 2-FF synchronizer `conn_sync1_r -> conn_sync2_r`
#        (verified in rtl/peripherals/sensor_acq_ctrl.v:86-88, 284-286).
set sens_conn_pin [get_pins -quiet u_sensor_acq_ctrl/sensor_connected_i]
if {[llength $sens_conn_pin] > 0} {
    set_false_path -from [get_ports -quiet {io_in[23]}] -through $sens_conn_pin
}
