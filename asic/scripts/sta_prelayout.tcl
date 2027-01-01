# =============================================================================
# sta_prelayout.tcl — OpenSTA Pre-Layout Zero-Wireload Timing Analysis ONLY
# =============================================================================
# STRICTLY NO AUTO-LAYOUT / NO SPEF / NO P&R.
# Reads Yosys SKY130 gate-level netlist + Liberty + SDC, prints WNS, TNS,
# worst setup/hold paths, and reg-to-reg critical path / pre-layout Fmax.
# =============================================================================

set top_module   $::env(STA_TOP)
set netlist_file $::env(STA_NETLIST)
set liberty_file $::env(STA_LIBERTY)
set sdc_file     $::env(STA_SDC)

read_liberty $liberty_file
if {[info exists ::env(STA_EXTRA_VERILOG)] && $::env(STA_EXTRA_VERILOG) ne ""} {
    foreach ev [split $::env(STA_EXTRA_VERILOG) " "] {
        if {$ev ne ""} {
            read_verilog $ev
        }
    }
}
read_verilog $netlist_file
link_design $top_module
read_sdc $sdc_file

puts "=== STA_SUMMARY_BEGIN ==="
puts "DESIGN: $top_module"
puts "CLK_PERIOD_NS: $::env(ASIC_CLK_PERIOD_NS)"
puts "--- WNS ---"
report_wns
puts "--- TNS ---"
report_tns
puts "--- CLOCK_MIN_PERIOD ---"
report_clock_min_period
puts "--- WORST_SETUP_PATH ---"
report_checks -path_delay max -fields {slew cap input_pins fanout} -digits 4
puts "--- WORST_HOLD_PATH ---"
report_checks -path_delay min -digits 4
puts "--- WORST_REG2REG_PATH ---"
set reg_cells [all_registers]
if {[llength $reg_cells] > 0} {
    report_checks -from $reg_cells -to $reg_cells -path_delay max -digits 4
} else {
    puts "NO_INTERNAL_REG2REG_PATH"
}
puts "=== STA_SUMMARY_END ==="
exit 0
