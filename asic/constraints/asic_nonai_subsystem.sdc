# =============================================================================
# asic_nonai_subsystem.sdc — Parameterized SKY130 Pre-Layout Timing Constraints
# =============================================================================
#
# SCOPE (EXPLICIT):
#   - Pre-layout zero-wireload / zero-interconnect STA ONLY (no auto-P&R, no
#     extracted SPEF parasitics). Post-manual-layout PEX back-annotated STA is
#     required before silicon signoff.
#   - Clock period is parameterized via environment variable ASIC_CLK_PERIOD_NS
#     (default: 40.0 ns = 25 MHz realistic SKY130 target; sensitivity check at
#     20.0 ns = 50 MHz). Does NOT freeze legacy 24 MHz FPGA assumptions.
#   - Liberty units (sky130_fd_sc_hd__tt_025C_1v80.lib): time = 1ns, cap = 1pF.
# =============================================================================

set clk_period_ns 40.0
if {[info exists ::env(ASIC_CLK_PERIOD_NS)] && $::env(ASIC_CLK_PERIOD_NS) ne ""} {
    set clk_period_ns [expr {double($::env(ASIC_CLK_PERIOD_NS))}]
}

# Detect primary clock port(s) cleanly across standalone blocks and top level
set clk_candidates {wb_clk_i pclk clk clk0 clk1}
set clk_ports {}
foreach cname $clk_candidates {
    set p [get_ports -quiet $cname]
    if {[llength $p] > 0} {
        lappend clk_ports $cname
    }
}

if {[llength $clk_ports] == 0} {
    error "asic_nonai_subsystem.sdc: No clock port found among {$clk_candidates}"
}

create_clock -name sys_clk -period $clk_period_ns [get_ports $clk_ports]
if {[info exists ::env(ASIC_POSTLAYOUT_PROPAGATED)] && $::env(ASIC_POSTLAYOUT_PROPAGATED) eq "1"} {
    set_propagated_clock [get_clocks sys_clk]
    set_clock_uncertainty -setup 0.30 [get_clocks sys_clk]
    set_clock_uncertainty -hold  0.15 [get_clocks sys_clk]
    set_input_transition 0.25 [get_ports $clk_ports]
} else {
    set_clock_uncertainty 0.25 [get_clocks sys_clk]
    set_clock_transition  0.15 [get_clocks sys_clk]
}

# Build list of non-clock inputs
set all_in_ports [all_inputs]
set non_clk_inputs {}
foreach inp $all_in_ports {
    set pname [get_name $inp]
    if {[lsearch -exact $clk_ports $pname] < 0} {
        lappend non_clk_inputs $inp
    }
}

# Realistic 20% I/O boundary budget relative to clock period
set io_delay_ns [expr {0.20 * $clk_period_ns}]
if {[llength $non_clk_inputs] > 0} {
    set_input_delay  $io_delay_ns -clock sys_clk $non_clk_inputs
    set_driving_cell -lib_cell sky130_fd_sc_hd__buf_2 $non_clk_inputs
}

set all_out_ports [all_outputs]
if {[llength $all_out_ports] > 0} {
    set_output_delay $io_delay_ns -clock sys_clk $all_out_ports
    set_load 0.05 $all_out_ports
}

# Genuine reset-synchronizer async entry (`tft_rst_q` -> `u_spi_tft.rst_pipe[1:0]/RESET_B`):
# `tft_rst_q` is a single glitch-free registered flop whose sole fanout is the
# async-assert / sync-deassert 2-FF reset release synchronizer inside `u_spi_tft`.
# Downstream synchronized reset release (`rst_pipe[1]` -> internal TFT flops)
# remains fully checked for synchronous recovery/removal/setup/hold.
set tft_rst_net [get_nets -quiet tft_rst_q]
if {[llength $tft_rst_net] > 0} {
    set_false_path -through $tft_rst_net
}

# Pre-layout timing derate/margins documented explicitly; wireload = 0
set_max_fanout 16 [current_design]
