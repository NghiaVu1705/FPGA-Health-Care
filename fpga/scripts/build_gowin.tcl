# =============================================================================
# build_gowin.tcl — Automated Synthesis + PnR + Bitstream Flow for healthcare_soc_top
#                   (Tang Mega 138K Pro Dock: GW5AST-LV138FPG676AC1/I0 Device B,
#                    Hardened RiscV_AE350_SOC + BSRAM STFT + TinyCNN + DDR3 + DVI)
# =============================================================================
# Usage:
#   GOWIN_BUILD_ROOT=/abs/fresh/dir GOWIN_RUN_STAGE=all ./fpga/scripts/build_gowin.sh
#   GOWIN_RUN_STAGE = prepare | syn | all
# =============================================================================

set SCRIPT_DIR [file dirname [file normalize [info script]]]
set REPO [file dirname [file dirname $SCRIPT_DIR]]
if {[info exists ::env(ROOT)] && $::env(ROOT) ne ""} {
    set REPO [file dirname [file normalize [file join $::env(ROOT) _]]]
}
set REPO [file dirname [file normalize [file join $REPO _]]]
set RTL  $REPO/rtl
set FPGA $REPO/fpga
set BUILD_ROOT [file join $REPO output gowin_[clock format [clock seconds] -gmt 1 -format %Y%m%dT%H%M%SZ]_[pid]]
if {[info exists ::env(GOWIN_BUILD_ROOT)] && $::env(GOWIN_BUILD_ROOT) ne ""} {
    set BUILD_ROOT [file normalize $::env(GOWIN_BUILD_ROOT)]
}
set RUN_STAGE prepare
if {[info exists ::env(GOWIN_RUN_STAGE)]} { set RUN_STAGE $::env(GOWIN_RUN_STAGE) }
if {$RUN_STAGE ni {prepare syn all}} { error "GOWIN_RUN_STAGE must be prepare, syn, or all" }

set LEGACY_BUILD [file normalize [file join $REPO build_gowin]]
if {$BUILD_ROOT eq $LEGACY_BUILD || [string first "$LEGACY_BUILD/" "$BUILD_ROOT/"] == 0} {
    error "Refusing to overwrite historical build_gowin; choose a fresh GOWIN_BUILD_ROOT"
}
if {[file exists $BUILD_ROOT]} {
    error "Output already exists; choose a fresh GOWIN_BUILD_ROOT: $BUILD_ROOT"
}

# Locate Gowin IDE installation for hardened RiscV_AE350_SOC stock IP files
set GOWIN_IDE "/Applications/GowinIDE.app/Contents/Resources/Gowin_EDA/IDE"
if {[info exists ::env(GOWIN_IDE_DIR)] && $::env(GOWIN_IDE_DIR) ne ""} {
    set GOWIN_IDE [file normalize $::env(GOWIN_IDE_DIR)]
}
set AE350_DATA [file join $GOWIN_IDE ipcore RiscV_AE350_SOC data]

# ── 1. Repo RTL filelist (kept in strict 1-to-1 lockstep with fpga/healthcare_soc.gprj) ─
set RTL_FILES [list \
    $RTL/common/sdp_ram.v \
    $RTL/common/sync_fifo.v \
    $RTL/common/frame_sample_queue.v \
    $RTL/common/replay_sample_source.v \
    $RTL/common/ddr_native_cdc_adapter.v \
    $RTL/common/healthcare_telemetry.v \
    $RTL/common/cdc_bus_handshake.v \
    $RTL/common/reset_sync.v \
    $RTL/display/osd_overlay.v \
    $RTL/display/text_renderer.v \
    $RTL/display/vga_timing.v \
    $RTL/display/waveform_display.v \
    $RTL/ip/ae350/ae350_pll.v \
    $RTL/ip/ae350/ae350_soc_wrapper.v \
    $RTL/ip/ddr3/ddr3_memory_interface.v \
    $RTL/ip/dvi_tx/DVI_TX_Top.v \
    $RTL/ip/bsram/gowin_bsram_hamming.v \
    $RTL/ip/bsram/gowin_bsram_twiddle.v \
    $RTL/ip/pll/TMDS_PLL_60HZ.v \
    $RTL/ip/pll/TMDS_PLL_60HZ_mod.v \
    $RTL/ip/pll/gowin_pll_400M.v \
    $RTL/ip/pll/gowin_pll_400M_mod.v \
    $RTL/ip/pll/pll_init.v \
    $RTL/ai/cnn_engine.v \
    $RTL/ai/cnn_top.v \
    $RTL/decision/decision_layer.v \
    $RTL/dsp/fft_radix2_64.v \
    $RTL/dsp/stft_top.v \
    $RTL/decision/threshold_proc.v \
    $RTL/memory/ddr3_burst_writer.v \
    $RTL/memory/ddr3_weight_prefetcher.v \
    $RTL/memory/weight_boot_loader.v \
    $RTL/memory/weight_cache.v \
    $RTL/peripherals/i2c_slave.v \
    $RTL/peripherals/spi_slave.v \
    $RTL/peripherals/uart_rx.v \
    $RTL/peripherals/uart_top.v \
    $RTL/peripherals/uart_tx.v \
    $RTL/soc/biomed_ai_subsystem.v \
    $RTL/top/healthcare_soc_top.v \
]

set AE350_IP_FILES [list \
    $AE350_DATA/riscv_ae350_top.v \
    $AE350_DATA/riscv_ae350_soc.v \
    $AE350_DATA/gw_itcm.v \
    $AE350_DATA/gw_dtcm.v \
]

set CST_FILE $FPGA/constraints/tang_mega_138k_pro.cst
set SDC_FILE $FPGA/constraints/tang_mega_138k_pro.sdc

# Verify every repo source, constraint, AE350 IP file, and compiled ITCM hex lane exists
set SOURCE_FILES [concat $RTL_FILES [list $CST_FILE $SDC_FILE]]
foreach f $SOURCE_FILES {
    if {![file isfile $f]} { error "Missing build input: $f" }
}
foreach f $AE350_IP_FILES {
    if {![file isfile $f]} { error "Missing Gowin AE350 IP file: $f" }
}
foreach lane {itcm0 itcm1 itcm2 itcm3} {
    set lf [file join $REPO firmware ae350 build $lane]
    if {![file isfile $lf]} {
        error "Missing compiled AE350 firmware lane: $lf (run 'make -C firmware/ae350 all')"
    }
}

# Enforce exact lockstep between build_gowin.tcl and fpga/healthcare_soc.gprj
set fh [open [file join $FPGA healthcare_soc.gprj] r]
set project_xml [read $fh]
close $fh
set PROJECT_FILES {}
foreach entry [regexp -all -inline {<File\s[^>]+/>} $project_xml] {
    if {[regexp {enable="1"} $entry] && [regexp {path="([^"]+)"} $entry -> rel]} {
        lappend PROJECT_FILES [file normalize [file join $FPGA $rel]]
    }
}
set SOURCE_FILES_NORM {}
foreach f $SOURCE_FILES {
    lappend SOURCE_FILES_NORM [file normalize $f]
}
if {[lsort $SOURCE_FILES_NORM] ne [lsort $PROJECT_FILES]} {
    error "Enabled healthcare_soc.gprj filelist differs from build_gowin.tcl; synchronize before build"
}

set PYTHON python3
if {[info exists ::env(PYTHON)] && $::env(PYTHON) ne ""} { set PYTHON $::env(PYTHON) }
set PYTHON_CMD [list /usr/bin/env -u PYTHONHOME -u PYTHONPATH -u DYLD_LIBRARY_PATH -u DYLD_FRAMEWORK_PATH PYTHONDONTWRITEBYTECODE=1 $PYTHON -B]

if {[catch {exec {*}$PYTHON_CMD [file join $REPO ml quantization pack_weight_image.py] --check 2>@1} rom_check]} {
    error "ROM/provenance pre-build check failed (PYTHON=$PYTHON):\n$rom_check"
}

file mkdir $BUILD_ROOT

if {![info exists ::env(GOWIN_SKIP_CFG_CHECK)] || $::env(GOWIN_SKIP_CFG_CHECK) ne "1"} {
    if {[catch {exec {*}$PYTHON_CMD [file join $REPO verification scripts check_configuration.py] --root $REPO --out [file join $BUILD_ROOT configuration.json] 2>@1} configuration_check]} {
        error "Source/profile pre-build check failed:\n$configuration_check"
    }
    puts $configuration_check
}

set fh [open [file join $BUILD_ROOT rom_prebuild.json] w]
puts $fh $rom_check
close $fh
puts "ROM/provenance pre-build check passed; full result: $BUILD_ROOT/rom_prebuild.json"

# ── 2. Create Gowin Project & Add Sources ────────────────────────────────────
create_project -name healthcare -dir $BUILD_ROOT -pn GW5AST-LV138FPG676AC1/I0 -device_version B
foreach f $RTL_FILES      { add_file -type verilog $f }
foreach f $AE350_IP_FILES { add_file -type verilog $f }
add_file -type cst $CST_FILE
add_file -type sdc $SDC_FILE

# ── 3. Synthesis & PnR Options ───────────────────────────────────────────────
set_option -top_module healthcare_soc_top
set_option -verilog_std v2001
set_option -include_path "$RTL/ip/ae350;$AE350_DATA"
set_option -use_cpu_as_gpio 1
set_option -gen_text_timing_rpt 1
set_option -show_all_warn 1
set_option -timing_driven 1
set_option -ireg_in_iob 1
set_option -oreg_in_iob 1
set_option -place_option 1
set_option -route_option 2
set_option -replicate_resources 0
set_option -route_maxfan 23
set_option -correct_hold_violation 1

# ── 4. Run Synthesis (with Fail-Closed EX3988 & IF0007 Guard) ────────────────
if {$RUN_STAGE in {syn all}} {
    run syn
    set syn_log [file join $BUILD_ROOT healthcare impl gwsynthesis healthcare.log]
    if {[file isfile $syn_log]} {
        set lfh [open $syn_log r]
        set log_txt [read $lfh]
        close $lfh
        if {[regexp {EX3988} $log_txt]} {
            error "FAIL-CLOSED: Synthesis emitted WARN (EX3988) — missing ROM/ITCM initialization file! Check $syn_log"
        }
        if {[regexp {IF0007} $log_txt]} {
            error "FAIL-CLOSED: Synthesis emitted WARN (IF0007) — uninferred BSRAM detected! Check $syn_log"
        }
        puts "Post-synthesis guard PASSED: EX3988=0, IF0007=0"
    }
}

# ── 5. Run PnR & Bitstream Generation ────────────────────────────────────────
if {$RUN_STAGE eq "all"} {
    run pnr
}

puts "Gowin stage $RUN_STAGE complete; outputs: $BUILD_ROOT/healthcare"
