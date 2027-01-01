# =============================================================================
# sample_manual_cell.tcl — TOOL_SMOKE_FIXTURE_ONLY
# =============================================================================
# Explicitly hand-drawn 2-transistor CMOS inverter (smoke_inv_2t) for verifying
# the Magic DRC, KLayout DRC, Netgen LVS, and Magic PEX/ERC tool pipelines in a
# scratch directory.
#
# PROVENANCE: TOOL_SMOKE_FIXTURE_ONLY (NOT a production cell, NOT auto-layout).
# All geometry is placed via explicit manual box/paint commands on the SKY130A
# manufacturing grid (lambda = 0.01 um).
#
# Expected env vars:
#   OUT_DIR   — writable scratch directory outside the repo
#   CELL_NAME — optional cell name (default: smoke_inv_2t)
# =============================================================================

set out_dir [expr {[info exists env(OUT_DIR)] ? $env(OUT_DIR) : "/tmp/smoke_manual_cell"}]
set cell_name [expr {[info exists env(CELL_NAME)] ? $env(CELL_NAME) : "smoke_inv_2t"}]
file mkdir $out_dir

units microns
drc euclidean on
drc style drc(full)
drc off

load $cell_name -silent
cellname rename [cellname list top] $cell_name

# Footprint: 3.60 um wide x 4.80 um tall (generous manual spacing for DRC=0)
#   y = 0.25..0.55 : P-substrate tap (VGND)
#   y = 1.00..1.65 : NMOS ndiff (W=0.65 um)
#   y = 2.00..2.70 : Gate input A contact & output Y met1 landing area
#   y = 3.00..4.00 : PMOS pdiff (W=1.00 um)
#   y = 4.30..4.55 : N-well tap (VPWR)

# --- 1. N-well for PMOS & N-tap (encloses ntap by >= 0.20 um on all sides) ---
box 0.20 2.75 3.40 4.78
paint nwell

# --- 2. Active diffusion & taps ---
# Substrate P-tap (ptap in pwell) — x in [0.50, 3.10], y in [0.22, 0.52]
box 0.50 0.22 3.10 0.52
paint psubstratepdiff

# NMOS ndiff (W = 0.65 um) — x in [1.10, 2.50], y in [1.00, 1.65]
box 1.10 1.00 2.50 1.65
paint ndiff

# PMOS pdiff (W = 1.00 um) — x in [1.10, 2.50], y in [3.00, 4.00]
box 1.10 3.00 2.50 4.00
paint pdiff

# N-well N-tap (ntap in nwell) — x in [0.50, 3.10], y in [4.30, 4.56]
# Spacing to PMOS pdiff = 0.30 um (>= 0.27 um diff/tap.3 & >= 0.13 um nsd.5)
# N-well overlap = 0.22..0.30 um (>= 0.18 um diff/tap.10)
box 0.50 4.30 3.10 4.56
paint nsubstratendiff

# --- 3. Polysilicon gate (L = 0.15 um, x in [1.72, 1.87]) ---
# Poly endcaps: below NMOS = 1.00-0.80 = 0.20 um (>=0.13); above PMOS = 4.18-4.00 = 0.18 um (>=0.13)
# Poly-to-ptap spacing = 0.80-0.52 = 0.28 um (>=0.06); poly-to-ntap spacing = 4.30-4.18 = 0.12 um (>=0.06)
box 1.72 0.80 1.87 4.18
paint poly

# Poly input contact pad on left (spacing to ndiff/pdiff >= 0.35 um)
box 0.56 2.18 1.24 2.54
paint poly
box 1.24 2.28 1.72 2.44
paint poly
# Poly contact pc (0.17 x 0.17 um; poly overlap >= 0.10 um)
box 0.72 2.28 0.89 2.45
paint pc

# --- 4. Tap & diffusion contacts (0.17 x 0.17 um, spacing >= 0.20 um) ---
# P-tap contacts (psc) — x overlap >= 0.20 um on ends (>= 0.12 um licon.7)
box 0.72 0.28 0.89 0.45
paint psc
box 1.32 0.28 1.49 0.45
paint psc
box 2.71 0.28 2.88 0.45
paint psc

# N-tap contacts (nsc) — x overlap >= 0.20 um on ends (>= 0.12 um licon.7)
box 0.72 4.34 0.89 4.51
paint nsc
box 1.32 4.34 1.49 4.51
paint nsc
box 2.71 4.34 2.88 4.51
paint nsc

# NMOS source contact (left -> VGND) — spacing to poly = 1.72-1.49 = 0.23 um
box 1.32 1.24 1.49 1.41
paint ndc

# NMOS drain contact (right -> Y) — spacing to poly = 2.11-1.87 = 0.24 um
box 2.11 1.24 2.28 1.41
paint ndc

# PMOS source contacts (left -> VPWR) — vertical spacing = 0.32 um (>=0.17)
box 1.32 3.16 1.49 3.33
paint pdc
box 1.32 3.65 1.49 3.82
paint pdc

# PMOS drain contacts (right -> Y)
box 2.11 3.16 2.28 3.33
paint pdc
box 2.11 3.65 2.28 3.82
paint pdc

# --- 5. Local interconnect (li1, min width >= 0.17 um, li.5 contact overlap >= 0.08 um) ---
# P-tap li1 bar (extends >= 0.08 um left/right of contacts)
box 0.60 0.26 3.00 0.47
paint li1

# N-tap li1 bar
box 0.60 4.32 3.00 4.53
paint li1

# Input A li1 pad (extends >= 0.09 um around pc)
box 0.62 2.26 0.99 2.47
paint li1

# NMOS source li1 strap down to P-tap bar (extends 0.09 um past ndc & psc)
box 1.30 0.26 1.51 1.52
paint li1

# PMOS source li1 strap up to N-tap bar (extends 0.09 um past pdc & nsc)
box 1.30 3.05 1.51 4.53
paint li1

# Output Y li1 strap connecting NMOS drain and PMOS drain (extends >= 0.09 um past contacts)
box 2.09 1.13 2.30 3.93
paint li1

# --- 6. mcon (li1 -> met1, 0.17 x 0.17 um) ---
# VGND rail mcons
box 0.72 0.28 0.89 0.45
paint mcon
box 2.71 0.28 2.88 0.45
paint mcon

# VPWR rail mcons
box 0.72 4.34 0.89 4.51
paint mcon
box 2.71 4.34 2.88 4.51
paint mcon

# Input A mcon
box 0.72 2.28 0.89 2.45
paint mcon

# Output Y mcon
box 2.11 2.28 2.28 2.45
paint mcon

# --- 7. Metal1 rails & pins (met1 overlap >= 0.06 um around mcon, width >= 0.14 um) ---
# VGND rail
box 0.10 0.18 3.50 0.56
paint met1
box 0.10 0.18 3.50 0.56
label VGND FreeSans 0.18 0 0 0 center met1
port make 1
port class inout
port use ground

# VPWR rail
box 0.10 4.24 3.50 4.62
paint met1
box 0.10 4.24 3.50 4.62
label VPWR FreeSans 0.18 0 0 0 center met1
port make 2
port class inout
port use power

# Input A pin on met1
box 0.58 2.20 1.03 2.53
paint met1
box 0.58 2.20 1.03 2.53
label A FreeSans 0.14 0 0 0 center met1
port make 3
port class input
port use signal

# Output Y pin on met1
box 1.97 2.20 2.42 2.53
paint met1
box 1.97 2.20 2.42 2.53
label Y FreeSans 0.14 0 0 0 center met1
port make 4
port class output
port use signal

# Save Magic database and stream GDS
save [file join $out_dir "${cell_name}.mag"]
gds noduplicates yes
gds write [file join $out_dir "${cell_name}.gds"]
feedback why

# Emit matching golden schematic SPICE netlist for LVS smoke verification
set sp_path [file join $out_dir "${cell_name}_golden.spice"]
set fh [open $sp_path "w"]
puts $fh "* TOOL_SMOKE_FIXTURE_ONLY — Golden schematic for manual 2T SKY130A inverter"
puts $fh ".subckt ${cell_name} A Y VGND VPWR"
puts $fh "XMN0 Y A VGND VGND sky130_fd_pr__nfet_01v8 ad=0.45 pd=2.8 as=0.45 ps=2.8 w=0.65 l=0.15"
puts $fh "XMP0 Y A VPWR VPWR sky130_fd_pr__pfet_01v8 ad=0.45 pd=2.8 as=0.45 ps=2.8 w=1.00 l=0.15"
puts $fh ".ends"
close $fh

puts "SMOKE_CELL_WRITTEN=${out_dir}/${cell_name}.mag"
puts "SMOKE_GDS_WRITTEN=${out_dir}/${cell_name}.gds"
puts "SMOKE_SPICE_WRITTEN=${sp_path}"
quit -noprompt
