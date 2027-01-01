# =============================================================================
# synth_sky130.tcl — Yosys Pre-Layout SKY130 Standard-Cell Synthesis ONLY
# =============================================================================
# STRICTLY NO AUTO-LAYOUT / NO PLACEMENT / NO ROUTING / NO GDS.
# Reads RTL sources from env vars and writes mapped netlist + JSON/text stats
# strictly into caller-specified output paths (inside SCRATCH).
# =============================================================================

yosys -import

set top_module    $::env(SYNTH_TOP)
set rtl_files     $::env(SYNTH_RTL_FILES)
set liberty_file  $::env(SYNTH_LIBERTY)
set out_netlist   $::env(SYNTH_OUT_NETLIST)
set out_stat_json $::env(SYNTH_OUT_STAT_JSON)
set out_stat_txt  $::env(SYNTH_OUT_STAT_TXT)
set abc_period_ps $::env(SYNTH_ABC_PERIOD_PS)

set extra_defines ""
if {[info exists ::env(SYNTH_DEFINES)] && $::env(SYNTH_DEFINES) ne ""} {
    set extra_defines $::env(SYNTH_DEFINES)
}

set extra_params ""
if {[info exists ::env(SYNTH_PARAMS)] && $::env(SYNTH_PARAMS) ne ""} {
    set extra_params $::env(SYNTH_PARAMS)
}

foreach f [split $rtl_files " "] {
    if {$f eq ""} { continue }
    set cmd [list read_verilog -sv]
    foreach d [split $extra_defines " "] {
        if {$d ne ""} {
            lappend cmd "-D$d"
        }
    }
    lappend cmd $f
    eval $cmd
}

if {$extra_params ne ""} {
    foreach kv [split $extra_params " "] {
        if {$kv eq ""} { continue }
        set pair [split $kv "="]
        set pname [lindex $pair 0]
        set pval  [lindex $pair 1]
        chparam -set $pname $pval $top_module
    }
}

yosys hierarchy -check -top $top_module
yosys proc
yosys flatten
yosys opt_expr
yosys opt_clean
yosys check
yosys opt -nodffe -nosdff
yosys fsm
yosys opt
yosys wreduce
yosys peepopt
yosys opt_clean
yosys memory -nomap
yosys opt_clean
yosys memory_map
yosys opt -full
yosys techmap
yosys opt -fast
yosys dfflibmap -liberty $liberty_file
if {[info exists ::env(SYNTH_ABC_CONSTR)] && $::env(SYNTH_ABC_CONSTR) ne ""} {
    yosys abc -liberty $liberty_file -D $abc_period_ps -constr $::env(SYNTH_ABC_CONSTR)
} else {
    yosys abc -liberty $liberty_file -D $abc_period_ps
}
yosys splitnets -ports
yosys opt_clean -purge
yosys hilomap -hicell sky130_fd_sc_hd__conb_1 HI -locell sky130_fd_sc_hd__conb_1 LO
yosys insbuf -buf sky130_fd_sc_hd__buf_2 A X
yosys check -mapped

yosys tee -o $out_stat_txt stat -liberty $liberty_file
yosys tee -o $out_stat_json stat -json -liberty $liberty_file

yosys write_verilog -noattr -noexpr -nohex -nodec $out_netlist
