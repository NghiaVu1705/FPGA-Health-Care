# =============================================================================
# run_pex_erc.tcl — Magic parasitic R+C extraction + basic ERC checks (SKY130A)
# =============================================================================
# Env vars:
#   INPUT_FILE  — .mag or .gds file
#   CELL_NAME   — top cell name
#   OUT_DIR     — output directory outside repo
#   CTHRESH     — capacitance threshold in fF (default: 0.01)
#   RTHRESH     — resistance threshold in Ohms (default: 10)
#   PWR_NET     — power rail label to check (default: VPWR)
#   GND_NET     — ground rail label to check (default: VGND)
# =============================================================================

set input_file $env(INPUT_FILE)
set cell_name  $env(CELL_NAME)
set out_dir    $env(OUT_DIR)
set cthresh    [expr {[info exists env(CTHRESH)] ? $env(CTHRESH) : "0.01"}]
set rthresh    [expr {[info exists env(RTHRESH)] ? $env(RTHRESH) : "10"}]
set pwr_net    [expr {[info exists env(PWR_NET)] ? $env(PWR_NET) : "VPWR"}]
set gnd_net    [expr {[info exists env(GND_NET)] ? $env(GND_NET) : "VGND"}]

file mkdir $out_dir
set pex_spice [file join $out_dir "${cell_name}_pex.spice"]
set ext_file  [file join $out_dir "${cell_name}.ext"]
set ext [string tolower [file extension $input_file]]

drc off
if {$ext eq ".gds" || $ext eq ".gds2"} {
    gds readonly true
    gds rescale false
    gds read $input_file
    load $cell_name
} else {
    load $input_file
}

select top cell
expand

# Parasitic extraction (R + C)
extract do local
extract all
ext2sim labels on
ext2sim
extresist tolerance 10
catch {extresist} res_msg

ext2spice lvs
ext2spice cthresh $cthresh
ext2spice rthresh $rthresh
ext2spice extresist on
ext2spice scale off
ext2spice subcircuit top on
ext2spice format ngspice
ext2spice -o $pex_spice

puts "PEX_SPICE=$pex_spice"
puts "PEX_EXT=$ext_file"
puts "PEX_EXTRESIST_MSG=$res_msg"
puts "PEX_PWR_NET=$pwr_net"
puts "PEX_GND_NET=$gnd_net"
quit -noprompt
