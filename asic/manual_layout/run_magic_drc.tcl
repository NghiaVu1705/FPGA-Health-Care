# =============================================================================
# run_magic_drc.tcl — Headless Magic DRC runner for human-drawn SKY130A cells
# =============================================================================
# Env vars:
#   INPUT_FILE   — path to .mag or .gds layout file
#   CELL_NAME    — top cell name
#   OUT_DIR      — output directory (outside repo)
#   MAGIC_STYLE  — drc(full) | drc(fast) | drc(routing) (default: full)
#   FAIL_ON_DRC  — 1 to exit non-zero on violations (default: 1)
# =============================================================================

set input_file  $env(INPUT_FILE)
set cell_name   $env(CELL_NAME)
set out_dir     $env(OUT_DIR)
set magic_style [expr {[info exists env(MAGIC_STYLE)] ? $env(MAGIC_STYLE) : "full"}]
set fail_on_drc [expr {[info exists env(FAIL_ON_DRC)] ? $env(FAIL_ON_DRC) : "1"}]

file mkdir $out_dir
set rpt_file  [file join $out_dir "${cell_name}_magic_drc.rpt"]
set json_file [file join $out_dir "${cell_name}_magic_drc.json"]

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
drc euclidean on
drc style "drc(${magic_style})"
drc on
drc check
drc catchup

set total_count [drc list count total]
set reasons [drc listall why]

set fh [open $rpt_file "w"]
puts $fh "Magic DRC Report"
puts $fh "input_file: $input_file"
puts $fh "cell_name: $cell_name"
puts $fh "drc_style: drc(${magic_style})"
puts $fh "total_violations: $total_count"
puts $fh "----------------------------------------"

set rule_entries {}
foreach {why boxes} $reasons {
    set box_count [llength $boxes]
    puts $fh "RULE: $why (count=$box_count)"
    foreach b $boxes {
        puts $fh "  BOX_INTERNAL: $b"
    }
    lappend rule_entries [list $why $box_count]
}
close $fh

proc json_escape {s} {
    set s [string map {"\\" "\\\\" "\"" "\\\"" "\n" "\\n" "\r" "\\r" "\t" "\\t"} $s]
    return $s
}

set jh [open $json_file "w"]
puts $jh "\{"
puts $jh "  \"tool\": \"magic\","
puts $jh "  \"input_file\": \"[json_escape $input_file]\","
puts $jh "  \"cell_name\": \"[json_escape $cell_name]\","
puts $jh "  \"drc_style\": \"drc([json_escape $magic_style])\","
puts $jh "  \"feol_included\": true,"
puts $jh "  \"beol_included\": true,"
puts $jh "  \"total_violations\": $total_count,"
puts $jh "  \"status\": \"[expr {$total_count == 0 ? "PASS" : "FAIL"}]\","
puts $jh "  \"rules\": \["
set idx 0
set n [llength $rule_entries]
foreach entry $rule_entries {
    set why [lindex $entry 0]
    set cnt [lindex $entry 1]
    set comma [expr {$idx + 1 < $n ? "," : ""}]
    puts $jh "    {\"rule\": \"[json_escape $why]\", \"count\": $cnt}${comma}"
    incr idx
}
puts $jh "  \]"
puts $jh "\}"
close $jh

puts "MAGIC_DRC_TOTAL=$total_count"
puts "MAGIC_DRC_RPT=$rpt_file"
puts "MAGIC_DRC_JSON=$json_file"

if {$fail_on_drc eq "1" && $total_count > 0} {
    exit 2
}
quit -noprompt
